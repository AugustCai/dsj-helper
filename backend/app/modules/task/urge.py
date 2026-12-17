"""任务催办（手动催办 + 超期自动催办）。

规则（用户确认版）：
- **只能任务负责人**（`task.received_by`，接收人/责任人）催办；管理员/组长非负责人也不能绕过；
- 每个任务每个自然日（Asia/Shanghai）**最多催办 1 次**，手动与系统自动**共用额度**
  （`task_urge_log` 唯一键 `(task_id, urge_date)` 兜底并发/重跑）；
- 收件人 = 处理人（`assignee_id`）∪ 协作人（`task_member.role='collaborator'`）
  ∪ 未完成（todo/doing）实施步骤的 `assignee_ids`（为空回退 `assignee_id`）；
- **同一人多角色只发一条通知**（角色合并进正文「你的角色：处理人、步骤实施人」）；
  剔除催办人本人（手动时）与已停用/不存在的账号；
- 系统自动催办：超期（`due_at < now`）且状态为已接收/已派发/处理中（含历史进行态），
  排除待接收/待确认/已挂起/已关闭；每天 08:00 后由 worker 执行一次（补当天、不补历史）。

通知统一走站内信（`biz_type=task`、`biz_id=任务id`、`level=warning`、链接 `/task/{id}`），
与现有任务通知同一套铃铛/卡片/桌面提醒。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import conflict, forbidden, validation_error
from app.core.logging import get_logger
from app.core.permissions import CurrentUser
from app.core.timeutil import as_iso, local_date_of, now_utc, to_local
from app.modules.task.models import (
    MEMBER_ROLE_COLLABORATOR,
    SUBTASK_STATUS_DOING,
    SUBTASK_STATUS_TODO,
    TASK_STATUS_ASSIGNED,
    TASK_STATUS_CLOSED,
    TASK_STATUS_DRAFT,
    TASK_STATUS_IN_PROGRESS,
    TASK_STATUS_OPEN,
    TASK_STATUS_PENDING,
    TASK_STATUS_PENDING_RECEIVE,
    TASK_STATUS_PROCESSING,
    TASK_STATUS_RECEIVED,
    TASK_STATUS_RESOLVED,
    TASK_STATUS_SUSPENDED,
    URGE_SOURCE_AUTO,
    URGE_SOURCE_MANUAL,
    Task,
    TaskMember,
    TaskSubtask,
    TaskUrgeLog,
)

logger = get_logger(__name__)

# 收件人角色（按固定顺序合并展示；文案与用户审核稿一致）
URGE_ROLE_ASSIGNEE = "处理人"
URGE_ROLE_COLLABORATOR = "协作人"
URGE_ROLE_SUBTASK = "步骤实施人"
_ROLE_ORDER = (URGE_ROLE_ASSIGNEE, URGE_ROLE_COLLABORATOR, URGE_ROLE_SUBTASK)

# 状态中文（与详情页一致）
STATUS_LABELS: dict[str, str] = {
    TASK_STATUS_PENDING_RECEIVE: "待接收",
    TASK_STATUS_RECEIVED: "已接收",
    TASK_STATUS_ASSIGNED: "已派发",
    TASK_STATUS_PROCESSING: "处理中",
    TASK_STATUS_SUSPENDED: "已挂起",
    TASK_STATUS_RESOLVED: "待确认",
    TASK_STATUS_CLOSED: "已关闭",
    TASK_STATUS_DRAFT: "草稿",
    TASK_STATUS_OPEN: "待处理",
    TASK_STATUS_IN_PROGRESS: "处理中",
    TASK_STATUS_PENDING: "待处理",
}

# 手动催办：这些状态直接拒绝（其余未闭环状态可催办）
_MANUAL_BLOCK_REASONS: dict[str, str] = {
    TASK_STATUS_CLOSED: "任务已关闭，不能催办",
    TASK_STATUS_RESOLVED: "任务待确认，请及时确认或打回，无需催办",
    TASK_STATUS_SUSPENDED: "任务已挂起，恢复后再催办",
    TASK_STATUS_PENDING_RECEIVE: "任务待接收，尚未确定负责人，无法催办",
    TASK_STATUS_DRAFT: "草稿任务不能催办",
}

# 系统超期自动催办：只覆盖"已有人负责推进"的进行态
AUTO_URGE_STATUSES: tuple[str, ...] = (
    TASK_STATUS_RECEIVED,
    TASK_STATUS_ASSIGNED,
    TASK_STATUS_PROCESSING,
    # 历史/旧流程进行态（两类任务流程统一前的存量数据）
    TASK_STATUS_OPEN,
    TASK_STATUS_IN_PROGRESS,
    TASK_STATUS_PENDING,
)

ERR_NOT_RESPONSIBLE = "仅任务负责人可催办"
ERR_URGED_TODAY_CODE = "TASK_URGED_TODAY"
ERR_URGED_TODAY_MSG = "该任务今日已催办，每个任务每天只能催办一次"
ERR_NOT_URGEABLE_CODE = "TASK_NOT_URGEABLE"
ERR_NO_RECIPIENTS_MSG = "当前任务没有可催办的处理人、协作人或步骤实施人"


# ====================================================================== 小工具
def _status_label(status: str | None) -> str:
    return STATUS_LABELS.get(status or "", status or "未知")


def _fmt_due(dt: datetime | None) -> str:
    if dt is None:
        return "未设置"
    return to_local(dt).strftime("%Y-%m-%d %H:%M")


def _overdue_days(row: Task, now: datetime) -> int:
    """超期天数：按北京时间自然日差，最小 1。"""
    today = local_date_of(now)
    due_day = local_date_of(row.due_at)
    if today is None or due_day is None:
        return 1
    return max(1, (today - due_day).days)


def _due_text(row: Task, now: datetime) -> str:
    """手动催办里的「截止时间」：已超期时附「（已超期 N 天）」。"""
    if row.due_at is None:
        return "未设置"
    text = _fmt_due(row.due_at)
    if row.due_at < now:
        return f"{text}（已超期 {_overdue_days(row, now)} 天）"
    return text


def _today_log(db: Session, task_id: int, day: date) -> TaskUrgeLog | None:
    return (
        db.execute(select(TaskUrgeLog).where(TaskUrgeLog.task_id == int(task_id), TaskUrgeLog.urge_date == day))
        .scalars()
        .first()
    )


def _urged_today_error(log: TaskUrgeLog, names: dict[int, str]) -> Any:
    label = "系统自动" if log.source == URGE_SOURCE_AUTO else (names.get(int(log.operator_id or 0)) or "负责人")
    local_at = to_local(log.created_at).strftime("%H:%M") if log.created_at else ""
    return conflict(
        ERR_URGED_TODAY_CODE,
        f"该任务今日已催办（{local_at}，{label}），每个任务每天只能催办一次",
        {
            "source": log.source,
            "operator_id": log.operator_id,
            "operator_name": names.get(int(log.operator_id)) if log.operator_id else None,
            "urged_at": as_iso(log.created_at),
            "recipient_count": int(log.recipient_count or 0),
        },
    )


# ====================================================================== 收件人
def collect_recipients(db: Session, row: Task, *, exclude_user_id: int | None = None) -> list[dict[str, Any]]:
    """解析去重后的收件人列表（含合并后的角色）。

    返回按 user_id 升序：`[{user_id, name, roles: [角色...], role_text: "处理人、步骤实施人"}]`。
    - 处理人：`task.assignee_id`；
    - 协作人：`task_member` 中 `role='collaborator'`（不含 owner/follower/viewer）；
    - 步骤实施人：未取消且未完成（todo/doing）实施步骤的 `assignee_ids`，为空回退 `assignee_id`；
    - 剔除催办人本人（`exclude_user_id`，仅手动）与停用/不存在的账号。
    """
    roles: dict[int, list[str]] = {}

    def _put(uid: Any, role: str) -> None:
        try:
            uid_int = int(uid)
        except (TypeError, ValueError):
            return
        if uid_int <= 0 or (exclude_user_id is not None and uid_int == int(exclude_user_id)):
            return
        bucket = roles.setdefault(uid_int, [])
        if role not in bucket:
            bucket.append(role)

    if row.assignee_id:
        _put(row.assignee_id, URGE_ROLE_ASSIGNEE)

    try:
        member_ids = (
            db.execute(
                select(TaskMember.user_id).where(
                    TaskMember.task_id == int(row.id), TaskMember.role == MEMBER_ROLE_COLLABORATOR
                )
            )
            .scalars()
            .all()
        )
        for uid in member_ids:
            _put(uid, URGE_ROLE_COLLABORATOR)
    except Exception as exc:  # noqa: BLE001 - 表缺失等降级为没有协作人，不阻塞催办
        logger.debug("催办读取协作人失败（task=%s）：%s", getattr(row, "id", "?"), exc)

    try:
        sub_rows = db.execute(
            select(TaskSubtask.assignee_id, TaskSubtask.assignee_ids).where(
                TaskSubtask.task_id == int(row.id),
                TaskSubtask.status.in_([SUBTASK_STATUS_TODO, SUBTASK_STATUS_DOING]),
            )
        ).all()
        for aid, aids in sub_rows:
            ids = [i for i in (aids or []) if i] or ([aid] if aid else [])
            for uid in ids:
                _put(uid, URGE_ROLE_SUBTASK)
    except Exception as exc:  # noqa: BLE001 - 同上
        logger.debug("催办读取步骤实施人失败（task=%s）：%s", getattr(row, "id", "?"), exc)

    if not roles:
        return []

    try:
        from app.modules.user.models import SysUser

        user_rows = db.execute(
            select(SysUser.id, SysUser.display_name).where(
                SysUser.id.in_(list(roles)), SysUser.status == 1
            )
        ).all()
        names = {int(uid): (name or f"#{int(uid)}") for uid, name in user_rows}
    except Exception as exc:  # noqa: BLE001 - 用户表不可用时不能盲发给未知账号
        logger.warning("催办解析收件人失败（task=%s）：%s", getattr(row, "id", "?"), exc)
        return []

    out: list[dict[str, Any]] = []
    for uid in sorted(roles):
        if uid not in names:
            continue
        ordered = [r for r in _ROLE_ORDER if r in roles[uid]]
        out.append(
            {
                "user_id": uid,
                "name": names[uid],
                "roles": ordered,
                "role_text": "、".join(ordered),
            }
        )
    return out


# ====================================================================== 通知文案
def _title_manual(row: Task) -> str:
    return f"任务催办：{row.task_no}"


def _title_auto(row: Task) -> str:
    return f"任务超期催办：{row.task_no}"


def content_manual(row: Task, operator_name: str, due_text: str, role_text: str) -> str:
    """手动催办正文（单段、分号分隔：站内信抽屉不保留换行，桌面通知截取前 160 字）。"""
    return (
        f"任务「{row.title}」已被 {operator_name} 催办，请尽快跟进处理。"
        f"当前状态：{_status_label(row.status)}；截止时间：{due_text}；你的角色：{role_text}。"
    )


def content_auto(row: Task, due_at_text: str, overdue_days: int, role_text: str) -> str:
    """系统超期催办正文。"""
    return (
        f"任务「{row.title}」已超期 {int(overdue_days)} 天（截止时间 {due_at_text}），系统自动催办，请尽快推进处理。"
        f"当前状态：{_status_label(row.status)}；你的角色：{role_text}。"
    )


def _send(db: Session, row: Task, recipients: list[dict[str, Any]], *, title: str, content_of: Any) -> int:
    """按角色文案分组发送站内信；每人只发 1 条（recipients 已按 user_id 去重）。"""
    from app.modules.task import service as task_service  # noqa: PLC0415 - 避免循环导入

    groups: dict[str, list[int]] = {}
    for r in recipients:
        groups.setdefault(r["role_text"], []).append(int(r["user_id"]))
    for role_text, ids in groups.items():
        task_service._notify(  # noqa: SLF001 - 复用任务通知唯一出口（带试运行静默/异常隔离）
            db,
            user_ids=ids,
            title=title,
            content=content_of(role_text),
            biz_type="task",
            biz_id=int(row.id),
            link=f"/task/{int(row.id)}",
            level="warning",
        )
    return sum(len(ids) for ids in groups.values())


# ====================================================================== 详情状态块
def urge_brief(db: Session, row: Task, user: CurrentUser | None, *, now: datetime | None = None) -> dict[str, Any]:
    """详情页 `urge` 状态块（后端算好，前端只渲染）。

    返回：
    ```
    {
      "is_responsible": bool,   # 当前人是否任务负责人（前端据此决定按钮显隐）
      "allowed": bool,          # 现在能否催办
      "reason": str,            # 不可用原因（allowed=False 时给 tooltip）
      "today": {source, operator_id, operator_name, urged_at, recipient_count} | None,
      "recipient_count": int,   # 现在催办会通知的人数（用于二次确认）
    }
    ```
    """
    from app.modules.task import service as task_service  # noqa: PLC0415

    now = now or now_utc()
    today = local_date_of(now)
    log = _today_log(db, int(row.id), today) if today else None
    names = task_service.user_name_map(db, [log.operator_id]) if log and log.operator_id else {}
    today_block: dict[str, Any] | None = None
    if log is not None:
        today_block = {
            "source": log.source,
            "operator_id": log.operator_id,
            "operator_name": names.get(int(log.operator_id)) if log.operator_id else None,
            "urged_at": as_iso(log.created_at),
            "recipient_count": int(log.recipient_count or 0),
        }

    is_responsible = bool(
        user is not None and row.received_by is not None and int(row.received_by) == int(user.id)
    )
    allowed = True
    reason = ""
    recipient_count = 0

    if not is_responsible:
        allowed = False
        reason = ERR_NOT_RESPONSIBLE
    else:
        block_reason = _MANUAL_BLOCK_REASONS.get(str(row.status or ""))
        if block_reason:
            allowed = False
            reason = block_reason
        elif log is not None:
            allowed = False
            label = "系统自动" if log.source == URGE_SOURCE_AUTO else (names.get(int(log.operator_id or 0)) or "负责人")
            local_at = to_local(log.created_at).strftime("%H:%M") if log.created_at else ""
            reason = f"该任务今日已催办（{local_at}，{label}），每个任务每天只能催办一次"
        else:
            recipients = collect_recipients(db, row, exclude_user_id=int(user.id))
            recipient_count = len(recipients)
            if recipient_count == 0:
                allowed = False
                reason = ERR_NO_RECIPIENTS_MSG

    return {
        "is_responsible": is_responsible,
        "allowed": allowed,
        "reason": reason,
        "today": today_block,
        "recipient_count": recipient_count,
    }


# ====================================================================== 手动催办
def urge_task(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """任务负责人手动催办（仅负责人；每任务每天一次，与系统自动共用额度）。"""
    from app.modules.task import service as task_service  # noqa: PLC0415

    row = task_service.get_task_or_404(db, task_id, user)
    if row.received_by is None or int(row.received_by) != int(user.id):
        raise forbidden(ERR_NOT_RESPONSIBLE)

    block_reason = _MANUAL_BLOCK_REASONS.get(str(row.status or ""))
    if block_reason:
        raise conflict(ERR_NOT_URGEABLE_CODE, block_reason, {"status": row.status})

    now = now or now_utc()
    today = local_date_of(now)
    if today is None:  # pragma: no cover - timezone 异常兜底
        raise conflict(ERR_NOT_URGEABLE_CODE, "无法确定当前业务日期，请稍后重试")

    existing = _today_log(db, int(row.id), today)
    if existing is not None:
        raise _urged_today_error(existing, task_service.user_name_map(db, [existing.operator_id] if existing.operator_id else []))

    recipients = collect_recipients(db, row, exclude_user_id=int(user.id))
    if not recipients:
        raise validation_error(ERR_NO_RECIPIENTS_MSG, {"reason": "NO_URGE_RECIPIENTS"})

    log = TaskUrgeLog(
        task_id=int(row.id),
        urge_date=today,
        source=URGE_SOURCE_MANUAL,
        operator_id=int(user.id),
        recipient_ids=[r["user_id"] for r in recipients],
        recipient_count=len(recipients),
        created_at=now,
    )
    try:
        with db.begin_nested():
            db.add(log)
            db.flush()
    except IntegrityError:
        # 并发双击 / 与 08:00 自动任务撞车：唯一键兜底，回读已有记录报 409
        existing = _today_log(db, int(row.id), today)
        names = task_service.user_name_map(db, [existing.operator_id] if existing and existing.operator_id else [])
        if existing is not None:
            raise _urged_today_error(existing, names) from None
        raise conflict(ERR_URGED_TODAY_CODE, ERR_URGED_TODAY_MSG) from None

    due_text = _due_text(row, now)
    notified = _send(
        db,
        row,
        recipients,
        title=_title_manual(row),
        content_of=lambda role_text: content_manual(row, user.display_name, due_text, role_text),
    )
    task_service._audit(  # noqa: SLF001
        db,
        user,
        "task.urge",
        "task",
        int(row.id),
        after={
            "source": URGE_SOURCE_MANUAL,
            "recipient_count": len(recipients),
            "recipient_ids": [r["user_id"] for r in recipients],
        },
    )
    return {
        "ok": True,
        "task_id": int(row.id),
        "urged_at": as_iso(now),
        "source": URGE_SOURCE_MANUAL,
        "notified_count": notified,
        "recipient_ids": [r["user_id"] for r in recipients],
        "recipients": [
            {"user_id": r["user_id"], "name": r["name"], "roles": r["roles"]} for r in recipients
        ],
    }


# ====================================================================== 系统超期自动催办
def auto_urge_tick(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """扫描超期任务并自动催办（每任务当天最多 1 次，手动已催过的跳过）。

    返回 `{scanned, urged, notified, skipped_today, skipped_no_recipient, errors}`。
    不在此处 commit（由 worker 周期提交，测试自行 commit）。
    """
    from app.modules.task import service as task_service  # noqa: PLC0415

    now = now or now_utc()
    today = local_date_of(now)
    stats: dict[str, Any] = {
        "scanned": 0,
        "urged": 0,
        "notified": 0,
        "skipped_today": 0,
        "skipped_no_recipient": 0,
        "errors": 0,
    }
    if today is None:  # pragma: no cover
        return stats

    try:
        rows = list(
            db.execute(
                select(Task).where(
                    Task.due_at.isnot(None),
                    Task.due_at < now,
                    Task.status.in_(list(AUTO_URGE_STATUSES)),
                )
            )
            .scalars()
            .all()
        )
    except Exception as exc:  # noqa: BLE001 - 表缺失等不让 worker 挂掉
        logger.warning("task_urge 扫描失败：%s", exc)
        stats["errors"] = 1
        return stats

    stats["scanned"] = len(rows)
    for row in rows:
        try:
            if _today_log(db, int(row.id), today) is not None:
                stats["skipped_today"] += 1
                continue
            recipients = collect_recipients(db, row)
            if not recipients:
                stats["skipped_no_recipient"] += 1
                continue

            due_at_text = _fmt_due(row.due_at)
            overdue_days = _overdue_days(row, now)
            title = _title_auto(row)
            try:
                with db.begin_nested():
                    log = TaskUrgeLog(
                        task_id=int(row.id),
                        urge_date=today,
                        source=URGE_SOURCE_AUTO,
                        operator_id=None,
                        recipient_ids=[r["user_id"] for r in recipients],
                        recipient_count=len(recipients),
                        created_at=now,
                    )
                    db.add(log)
                    db.flush()
                    # 写入占位成功后才发通知；若发送过程抛异常，savepoint 回滚后下个周期可重试
                    notified = _send(
                        db,
                        row,
                        recipients,
                        title=title,
                        content_of=lambda role_text: content_auto(row, due_at_text, overdue_days, role_text),
                    )
            except IntegrityError:
                # 手动催办/另一实例已先占位 → 跳过，绝不重复通知
                stats["skipped_today"] += 1
                continue

            stats["urged"] += 1
            stats["notified"] += notified
            task_service._audit(  # noqa: SLF001
                db,
                None,
                "task.urge_auto",
                "task",
                int(row.id),
                after={
                    "source": URGE_SOURCE_AUTO,
                    "recipient_count": len(recipients),
                    "recipient_ids": [r["user_id"] for r in recipients],
                },
            )
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响其它任务
            stats["errors"] += 1
            logger.warning("task_urge 自动催办失败（task=%s）：%s", getattr(row, "id", "?"), exc)
    return stats


__all__ = [
    "URGE_ROLE_ASSIGNEE",
    "URGE_ROLE_COLLABORATOR",
    "URGE_ROLE_SUBTASK",
    "STATUS_LABELS",
    "AUTO_URGE_STATUSES",
    "collect_recipients",
    "content_manual",
    "content_auto",
    "urge_brief",
    "urge_task",
    "auto_urge_tick",
]
