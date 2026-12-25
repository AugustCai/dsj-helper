"""运维任务子任务 / 实施步骤（docs/19）。

能力：
- **AI 拆解**：接收人一键把「问题描述」拆成 3~8 个可执行步骤（AI 不可用时用规则拆分，绝不阻塞）；
- **增删改指派**：接收人（或组长/管理员）可添加、编辑、删除、指派子任务；
- **指派联动主任务**：被指派的人自动加入主任务协作者（能看、能收通知），并写处理记录 + 通知；
- **完成度**：子任务自身有 todo/doing/done/canceled，不直接驱动主任务 7 态。

权限口径（与主任务一致）：
- **可管理**（增删改）：接收人本人 / 组长 / 管理员（`_can_manage_subtasks`）；
- **可更新状态**：子任务处理人本人 + 上述管理者。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.errors import conflict, forbidden, not_found, validation_error
from app.core.logging import get_logger
from app.core.permissions import CurrentUser, team_user_ids
from app.core.timeutil import as_iso, now_utc
from app.modules.task import service as task_service
from app.modules.ai.prompt_registry import get_prompt
from app.modules.task.models import (
    ACT_MEMBER,
    MEMBER_ROLE_COLLABORATOR,
    SUBTASK_SOURCE_AI,
    SUBTASK_SOURCE_MANUAL,
    SUBTASK_STATUS_CANCELED,
    SUBTASK_STATUS_DOING,
    SUBTASK_STATUS_DONE,
    SUBTASK_STATUS_TODO,
    SUBTASK_STATUSES,
    TASK_STATUS_PENDING_RECEIVE,
    TASK_TYPE_OPS,
    Task,
    TaskMember,
    TaskProgress,
    TaskSubtask,
)

logger = get_logger(__name__)

BIZ_SUBTASK_SPLIT = "task_subtask_split"

MAX_SUBTASKS = 20
MIN_TITLE = 2
MAX_TITLE = 255
MAX_DETAIL = 2000
MAX_NOTE = 5000
# 与 `service.MAX_PROGRESS_ATTACHMENTS` 同口径（第 14 轮统一为 10）。
# ⚠️ 不要再单独调这个数：改附件上限只改 service 里的那一个常量，这里跟随。
MAX_FILES = 10
MAX_ASSIGNEES = 10


# ====================================================================== 序列化
def edge_assignee_names(db: Session, task_id: int) -> list[str]:
    """首/末子任务实施人的姓名（拼错误提示用，让用户知道现在该谁点完成）。"""
    from app.modules.task.models import SUBTASK_STATUS_CANCELED, TaskSubtask

    rows = (
        db.execute(select(TaskSubtask).where(TaskSubtask.task_id == task_id).order_by(TaskSubtask.sort.asc(), TaskSubtask.id.asc()))
        .scalars()
        .all()
    )
    rows = [r for r in rows if r.status != SUBTASK_STATUS_CANCELED]
    if not rows:
        return []
    ids: list[int] = []
    for r in (rows[0], rows[-1]):
        for i in _assignee_ids_of(r):
            if i not in ids:
                ids.append(i)
    return list(task_service.user_name_map(db, ids).values())


def _assignee_ids_of(row: TaskSubtask) -> list[int]:
    """取子任务实施人列表：优先 assignee_ids，回退兼容旧的单个 assignee_id。"""
    ids = [int(i) for i in (getattr(row, "assignee_ids", None) or []) if i]
    if ids:
        return ids
    return [int(row.assignee_id)] if row.assignee_id else []


def _normalize_assignees(db: Session, assignee_ids: list[int] | None) -> list[int]:
    """校验并去重实施人（最多 10 人，必须真实存在）。"""
    ids: list[int] = []
    for i in assignee_ids or []:
        if i is None:
            continue
        n = int(i)
        if n not in ids:
            ids.append(n)
    if len(ids) > MAX_ASSIGNEES:
        raise validation_error(f"单个子任务最多 {MAX_ASSIGNEES} 个实施人")
    for n in ids:
        task_service._ensure_user(db, n)
    return ids


def _set_assignees(db: Session, row: TaskSubtask, ids: list[int]) -> None:
    """双写：assignee_ids 权威 + assignee_id 取首个（兼容旧口径）。"""
    row.assignee_ids = ids or None
    row.assignee_id = ids[0] if ids else None


def serialize_subtask(row: TaskSubtask, name_map: dict[int, str] | None = None) -> dict[str, Any]:
    names = name_map or {}
    return {
        "id": row.id,
        "task_id": row.task_id,
        "title": row.title,
        "detail": row.detail,
        "note": row.note,
        "file_ids": row.file_ids or [],
        "assignee_id": row.assignee_id,
        "assignee_name": names.get(row.assignee_id) if row.assignee_id else None,
        # 多实施人（v1.4）：assignee_ids 是权威字段，assignee_id 只是第一个
        "assignee_ids": _assignee_ids_of(row),
        "assignee_names": [names.get(i) or f"#{i}" for i in _assignee_ids_of(row)],
        "status": row.status,
        "sort": row.sort,
        "source": row.source,
        "created_by": row.created_by,
        "created_by_name": names.get(row.created_by) if row.created_by else None,
        "finished_at": as_iso(row.finished_at),
        "created_at": as_iso(row.created_at),
        "updated_at": as_iso(row.updated_at),
    }


def file_brief(db: Session, file_ids: list[int] | None) -> list[dict[str, Any]]:
    """把 file_id 列表解析成前端可直接渲染的附件信息（缺失的文件自动跳过）。"""
    ids = [int(f) for f in (file_ids or []) if f]
    if not ids:
        return []
    try:
        from app.modules.file.models import FileObject
    except ImportError:  # pragma: no cover
        return [{"id": i, "name": f"#{i}", "size": None, "is_image": False, "url": f"/api/v1/files/{i}"} for i in ids]
    try:
        rows = db.execute(select(FileObject).where(FileObject.id.in_(ids))).scalars().all()
    except Exception:  # noqa: BLE001
        return []
    by_id = {f.id: f for f in rows}
    out: list[dict[str, Any]] = []
    for fid in ids:  # 保持用户上传顺序
        f = by_id.get(fid)
        if f is None:
            continue
        out.append(
            {
                "id": f.id,
                "name": getattr(f, "filename", None) or f"#{f.id}",
                "size": getattr(f, "size", None),
                "is_image": bool(getattr(f, "is_image", False)),
                "mime": getattr(f, "mime", None),
                "url": f"/api/v1/files/{f.id}",
                "created_at": as_iso(getattr(f, "created_at", None)),
            }
        )
    return out


def _one(db: Session, subtask_id: int) -> dict[str, Any]:
    """取单条（含 files 解析），复用 list_subtasks 以保证返回结构一致。"""
    row = db.get(TaskSubtask, int(subtask_id))
    if row is None:
        raise not_found("实施步骤")
    for item in list_subtasks(db, row.task_id):
        if item["id"] == row.id:
            return item
    raise not_found("实施步骤")


def list_subtasks(db: Session, task_id: int) -> list[dict[str, Any]]:
    rows = list(
        db.execute(
            select(TaskSubtask).where(TaskSubtask.task_id == task_id).order_by(TaskSubtask.sort.asc(), TaskSubtask.id.asc())
        )
        .scalars()
        .all()
    )
    # 名字映射必须覆盖**全部**实施人（多人时 assignee_id 只是第一个），否则会显示 #1
    ids = {r.created_by for r in rows}
    for r in rows:
        ids.update(_assignee_ids_of(r))
    names = task_service.user_name_map(db, [i for i in ids if i])
    items = []
    for r in rows:
        item = serialize_subtask(r, names)
        item["files"] = file_brief(db, r.file_ids)
        items.append(item)
    return items


def subtask_stats(items: list[dict[str, Any]]) -> dict[str, int]:
    """完成度统计（详情页/流程图展示用）。已取消的步骤不计入总数。"""
    active = [i for i in items if i["status"] != SUBTASK_STATUS_CANCELED]
    done = [i for i in active if i["status"] == SUBTASK_STATUS_DONE]
    return {
        "total": len(active),
        "done": len(done),
        "doing": len([i for i in active if i["status"] == SUBTASK_STATUS_DOING]),
        "todo": len([i for i in active if i["status"] == SUBTASK_STATUS_TODO]),
        "canceled": len([i for i in items if i["status"] == SUBTASK_STATUS_CANCELED]),
        "percent": round(len(done) / len(active) * 100) if active else 0,
    }


# ====================================================================== 权限
def _can_manage_subtasks(db: Session, user: CurrentUser, row: Task) -> bool:
    """增删改 + 指派：接收人本人 / 组长 / 管理员（与「确认完成」同口径，D1）。"""
    from app.modules.task import flow as flow_service

    if user.is_admin:
        return True
    if row.received_by is not None and int(row.received_by) == int(user.id):
        return True
    # 尚未接收时（理论上不应出现），创建人先兜住
    if row.received_by is None and row.created_by is not None and int(row.created_by) == int(user.id):
        return True
    # 组长：必须有 task:edit 且属于同组（**不能**用「是该任务处理人」冒充组长——
    # 处理人只是被指派干活的人，不该拿到改标题/改指派的结构性权限）
    if not user.has("task:edit"):
        return False
    ids = set(team_user_ids(db, user) or [])
    if not ids:
        return False
    return bool({row.owner_id, row.created_by, row.received_by} & ids)


def _assert_ops(row: Task) -> None:
    """实施步骤闸门。

    ⚠️ v1.17：专项任务与运维任务**流程统一**（同为 7 态闭环），因此专项任务同样支持实施步骤。
    函数名保留（各调用点都在用），当前不拦截任何任务类型。
    """
    return None


def _assert_can_manage(db: Session, user: CurrentUser, row: Task) -> None:
    if not _can_manage_subtasks(db, user, row):
        raise forbidden("仅接收人、组长或管理员可管理实施步骤")


def _assert_not_suspended(row: Task) -> None:
    """挂起中不允许改动实施步骤（第 13 轮需求 5）。

    与「挂起期间不能补记处理记录」同一口径：挂起 = 静止，否则界面上看起来它还在推进，
    "挂起"就失去了"暂时停下、排在最后不打扰人"的意义。恢复后一切照常。
    """
    if row.status == "suspended":
        raise conflict(
            "INVALID_TRANSITION",
            "任务已挂起，请先「恢复」后再调整实施步骤",
            {"from": row.status, "hint": "resume"},
        )


def _assert_received(row: Task) -> None:
    """任务必须已被接收（待接收时还没有责任人，不允许拆步骤）。挂起中同样不允许。"""
    _assert_not_suspended(row)
    if row.status == TASK_STATUS_PENDING_RECEIVE:
        raise validation_error("任务尚未被接收，请先「接收」再拆分实施步骤")


def _get_subtask_or_404(db: Session, task_id: int, subtask_id: int) -> TaskSubtask:
    row = db.get(TaskSubtask, int(subtask_id))
    if row is None or int(row.task_id) != int(task_id):
        raise not_found("实施步骤")
    return row


def _clean_text(value: str | None, *, field: str, limit: int, required: bool = True) -> str | None:
    text = (value or "").strip()
    if not text:
        if required:
            raise validation_error(f"{field}不能为空")
        return None
    if len(text) > limit:
        raise validation_error(f"{field}不能超过 {limit} 字")
    return text


def _clean_files(db: Session, file_ids: list[int] | None) -> list[int] | None:
    """校验附件：最多 10 个，必须真实存在。空列表存 None。"""
    ids = [int(f) for f in (file_ids or []) if f]
    if not ids:
        return None
    if len(ids) > MAX_FILES:
        raise validation_error(f"单个子任务最多 {MAX_FILES} 个附件")
    try:
        from app.modules.file.models import FileObject

        found = set(db.execute(select(FileObject.id).where(FileObject.id.in_(ids))).scalars().all())
    except Exception:  # noqa: BLE001 - 表缺失时放行，不阻断业务
        return ids
    missing = [i for i in ids if i not in found]
    if missing:
        raise validation_error(f"附件不存在：{missing}")
    return ids


def _next_sort(db: Session, task_id: int) -> int:
    current = db.execute(select(TaskSubtask.sort).where(TaskSubtask.task_id == task_id).order_by(TaskSubtask.sort.desc()).limit(1)).scalar()
    return int(current or 0) + 10


def _assert_capacity(db: Session, task_id: int) -> None:
    count = len(db.execute(select(TaskSubtask.id).where(TaskSubtask.task_id == task_id)).scalars().all())
    if count >= MAX_SUBTASKS:
        raise validation_error(f"单个任务最多 {MAX_SUBTASKS} 个实施步骤")


# ====================================================================== 指派联动
def _touch_task(main: Task) -> None:
    """子任务变了，主任务也算「有更新」：刷新列表排序/详情"已刷新"时间都要跟着动。"""
    main.updated_at = now_utc()


def _hard_identity_ids(main: Task, *, explicit_assignee: int | None = None) -> set[int]:
    """**流程身份**人员：他们的可见性不来自"子任务指派"，因此**永不由同步逻辑移除**。

    - `owner_id`          主责人（`task_member.role='owner'`，另有保护）
    - `created_by`        创建人
    - `received_by`       责任人（接收人）
    - `reporter_user_id`  反馈人（三方人员为 None）
    - `explicit_assignee` **人工派发**的主任务处理人（`flow_assign` 给的 `assignee_id`）

    ⚠️ **绝不能**直接取 `main.assignee_id`：那个字段**本身就是跟随子任务计算的**
    （子任务全改派后它会被改成新实施人）。若把它当"硬性身份"，刚被改派掉的人
    会因"他曾是 assignee_id"而永远留在协作者里 —— 正是本轮要修的 bug。
    因此调用方要把"调用本函数**之前**的原始 assignee_id"作为 `explicit_assignee` 传进来。

    ⚠️ 刻意**不含** `confirmed_by`：确认人通常是接收人（已在上面）；写进来会让"确认过的人"
    永远留在协作者里，与"不干活就该退出"冲突。
    """
    out: set[int] = set()
    for val in (
        getattr(main, "owner_id", None),
        getattr(main, "created_by", None),
        getattr(main, "received_by", None),
        getattr(main, "reporter_user_id", None),
        explicit_assignee,
    ):
        if val:
            out.add(int(val))
    return out


def _has_manual_assign(db: Session, task_id: int) -> bool:
    """这张任务有没有被**人工派发**过（`flow_assign` 动作）。

    为什么需要它：`_sync_main_assignees` 旧注释写着「人工派发优先」，但旧代码只判断
    "当前 `assignee_id` 是否仍在子任务实施人里" —— 人工派给 C、子任务派给 B 时，
    C 不在 `all_ids` 里，于是 `assignee_id` 被**静默改成 B**，人工派发被冲掉。

    这里用 `task_activity` 里的 `status` 事件 + `detail.action == 'assign'` 作为"派发过"的证据
    （`flow.flow_assign` 经 `_apply_status` 写入）。**不改表结构**就能区分"人工派发"与"子任务推导"。

    ⚠️ **必须排除 `detail.auto == True`**：`_auto_advance_main` 在子任务指派/开工时也会写一条
    `action='assign'` 的活动（带 `auto: True`、`by_subtask`），那是**系统自动流转**，不是人工派发。
    不排除的话，只要建过子任务就会被误判为"人工派发过"，导致 `assignee_id` 永远不再跟随子任务
    （实测复现：建 2 个步骤再改派，主任务处理人卡在旧值、旧协作者也删不掉）。
    """
    from app.modules.task.models import TaskActivity

    try:
        events = db.execute(
            select(TaskActivity.detail).where(
                TaskActivity.task_id == task_id,
                TaskActivity.action == "status",
            )
        ).scalars().all()
    except Exception:  # noqa: BLE001 - 活动表异常时按"没派发过"处理，退化为旧行为
        return False
    return any(
        isinstance(d, dict) and d.get("action") == "assign" and not d.get("auto")
        for d in events
    )


def _sync_main_assignees(db: Session, main: Task) -> None:
    """主任务「实施人」与「协作者」都跟随子任务实施人（v1.4 / 第 16 轮改为**双向同步**）。

    规则（按顺序）：
    1. `all_ids` = 所有子任务实施人（去重保序）；
    2. **主任务实施人**：若当前 `assignee_id` 在 `all_ids` 里、或它是**人工派发**的值，就不动；
       否则取 `all_ids[0]`。没有任何实施人时**不动**（可能是人工派的整单处理人，不该被清空）；
    3. **加入**：`all_ids` 全部进 `task_member`（否则看不到任务、收不到通知）；
    4. **移除**（第 16 轮新增）：`task_member` 里 `role=collaborator`、且既不在 `all_ids`、
       也不是流程身份的人，移出协作者。

    为什么必须能移除：旧实现只增不减，把某人的步骤改派给别人后，他**仍然是协作者**，
    仍能看到任务、仍收到全部通知，且界面无处可移除 —— 协作者退化成只增不减的垃圾堆。

    **口径取舍**：协作者 = "当前干活的人"，由子任务指派**权威决定**。
    因此**手动加进来的旁观者也会被同步移除**（只要他不再担任任何步骤）。
    需要长期旁观请用「编辑协作人」重新加，或给 TA 派一个步骤。
    若将来要支持"手动旁观者独立存在"，正确做法是给 `task_member` 加来源字段
    （`source='manual'|'subtask'`）并在移除条件里判它，**而不是**在这里放宽整体条件。
    """
    from app.modules.task.models import TaskSubtask

    # 同步前的 assignee_id 可能是人工派发值
    assignee_before = int(main.assignee_id) if main.assignee_id else None
    manual_assigned = _has_manual_assign(db, main.id)
    # ⚠️ 只有**人工派发**的处理人才能进"硬性身份"保护：
    # `assignee_id` 本身就是跟随子任务计算的，把它无条件当"身份"会让每个曾当过处理人的人
    # 永远留在协作者里（实测：改派后旧人删不掉，S2/S3 用例红）。
    hard = _hard_identity_ids(main, explicit_assignee=assignee_before if manual_assigned else None)

    rows = db.execute(select(TaskSubtask).where(TaskSubtask.task_id == main.id)).scalars().all()
    all_ids: list[int] = []
    for r in rows:
        for i in _assignee_ids_of(r):
            if i not in all_ids:
                all_ids.append(i)

    # ---- 1) 主任务实施人：**人工派发优先**
    # 旧实现只判"是否仍在 all_ids 里"，导致人工派给 C、子任务派给 B 时 C 被静默改掉。
    # 现在：人工派发过且当前处理人有效 → 绝不动它；否则才跟随子任务取第一个。
    if all_ids:
        if manual_assigned and assignee_before is not None:
            pass  # 尊重人工派发（即使当前处理人不是任何步骤的实施人）
        elif assignee_before is None or assignee_before not in all_ids:
            main.assignee_id = all_ids[0]
            main.assigned_at = main.assigned_at or now_utc()

    # ---- 2) 加入协作者
    if all_ids:
        task_service._insert_members(db, main.id, all_ids, role=MEMBER_ROLE_COLLABORATOR)

    # ---- 3) 移除"由子任务派生、但已不干活"的人
    keep = set(all_ids) | hard
    stale = [
        int(m.user_id)
        for m in db.execute(select(TaskMember).where(TaskMember.task_id == main.id)).scalars().all()
        if m.role == MEMBER_ROLE_COLLABORATOR and int(m.user_id) not in keep
    ]
    if stale:
        db.execute(delete(TaskMember).where(TaskMember.task_id == main.id, TaskMember.user_id.in_(stale)))
        task_service.add_activity(db, main.id, None, ACT_MEMBER, {"action": "unassign_sync", "removed": stale})
        logger.info("任务 %s：子任务改派后移出协作者 %s", main.id, stale)
    db.flush()
    main.updated_at = now_utc()
    db.flush()


def _auto_advance_main(db: Session, user: CurrentUser, main: Task, sub: TaskSubtask, *, reason: str) -> None:
    """子任务被**派发**或**开始处理**时，自动推进主任务状态（docs/19 v1.2 / 需求 3）。

    规则（只在主任务"还停留在前段"时推进，**绝不回退、绝不越过处理中**）：
    - 子任务被指派给人：主任务 `received → assigned`（已有个主责处理人 = 已派发）；
    - 子任务进入 `doing`（进行中）：主任务 `received/assigned → processing`（已经开干了）；
    - 主任务已是 `processing`/`resolved`/`closed` 时**不动**（respect 7 态，不倒退）；
    - `pending_receive` 不动（还没人接单，责任未落）。
    状态变更走与手工动作**同一套副作用**：写 task_progress + task_activity + 审计 + 通知。
    """
    from app.modules.task.models import (
        ACT_ASSIGN,
        ACT_START,
        TASK_STATUS_ASSIGNED,
        TASK_STATUS_PENDING_RECEIVE,
        TASK_STATUS_PROCESSING,
        TASK_STATUS_RECEIVED,
        TASK_STATUS_RESOLVED,
        TASK_STATUS_CLOSED,
    )

    cur = main.status
    if cur in (TASK_STATUS_PENDING_RECEIVE, TASK_STATUS_PROCESSING, TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED):
        return  # 不接管：待接收无人负责 / 已在处理或更后段

    target = None
    if reason == "assigned" and sub.assignee_id and cur == TASK_STATUS_RECEIVED:
        target = TASK_STATUS_ASSIGNED
    elif reason == "doing" and cur in (TASK_STATUS_RECEIVED, TASK_STATUS_ASSIGNED):
        target = TASK_STATUS_PROCESSING
    if target is None:
        return

    now = now_utc()
    old = main.status
    main.status = target
    main.updated_at = now
    main.received_by = main.received_by or user.id
    main.received_at = main.received_at or now
    if target == TASK_STATUS_ASSIGNED:
        main.assignee_id = sub.assignee_id
        main.assigned_at = now
    else:  # processing
        main.assignee_id = main.assignee_id or sub.assignee_id or user.id
        main.assigned_at = main.assigned_at or now

    action = ACT_ASSIGN if target == TASK_STATUS_ASSIGNED else ACT_START
    label = "派发" if target == TASK_STATUS_ASSIGNED else "开始处理"
    task_service.add_activity(
        db, main.id, user.id, "status", {"from": old, "to": target, "action": action, "auto": True, "by_subtask": sub.id}
    )
    task_service._audit(
        db,
        user,
        f"task.{action}",
        "task",
        main.id,
        after={"from": old, "to": target, "auto_by_subtask": sub.id},
    )
    db.add(
        TaskProgress(
            task_id=main.id,
            actor_id=user.id,
            action=action,
            from_status=old,
            to_status=target,
            content=f"【自动流转】子任务「{sub.title}」{label}，主任务随之进入「{label}」",
            created_at=now,
        )
    )
    db.flush()
    # 通知：接收人 + 处理人 + 创建人（排除操作人）
    targets = {main.received_by, main.created_by, main.assignee_id, sub.assignee_id}
    targets = sorted({int(t) for t in targets if t} - {int(user.id)})
    if targets:
        task_service._notify(
            db,
            user_ids=targets,
            title=f"任务状态自动更新：{main.task_no}",
            content=f"子任务「{sub.title}」{label}，主任务已自动进入「{label}」。",
            biz_id=main.id,
            link=f"/task/{main.id}",
        )


def _assign_side_effects(
    db: Session, user: CurrentUser, main: Task, sub: TaskSubtask, *, notify: bool = True, extra_uids: list[int] | None = None
) -> None:
    """指派后：把实施人加入主任务协作者 + 写处理记录 + 通知。

    `extra_uids` 增量传入本次**新增加**的实施人（改派/多人时只处理新增的，避免重复通知）。
    """
    uids = list(extra_uids) if extra_uids is not None else _assignee_ids_of(sub)
    if not uids:
        return
    uid = int(uids[0])
    # 主任务自动添加该成员（否则他看不到主任务、也收不到后续通知）
    task_service._insert_members(db, main.id, uids, role=MEMBER_ROLE_COLLABORATOR)
    names = task_service.user_name_map(db, uids)
    db.add(
        TaskProgress(
            task_id=main.id,
            actor_id=user.id,
            action="process",
            from_status=main.status,
            to_status=main.status,
            content=f"【实施步骤】「{sub.title}」指派给 {'、'.join(names.get(u) or f'#{u}' for u in uids)}",
            file_ids=None,
            created_at=now_utc(),
        )
    )
    db.flush()
    if notify:
        task_service._notify(
            db,
            user_ids=uids,
            title=f"任务步骤指派给你：{main.task_no}",
            content=f"{user.display_name} 在任务「{main.title}」里给你指派了步骤：{sub.title}",
            biz_id=main.id,
            link=f"/task/{main.id}",
        )
    # 子任务派发 → 主任务自动进入「已派发」
    _auto_advance_main(db, user, main, sub, reason="assigned")


#: 子任务状态的中文名（写处理记录用；F1：不把 done/doing 这种代号甩给用户）
_SUBTASK_STATUS_LABELS = {
    SUBTASK_STATUS_TODO: "待处理",
    SUBTASK_STATUS_DOING: "进行中",
    SUBTASK_STATUS_DONE: "已完成",
    SUBTASK_STATUS_CANCELED: "已取消",
}

#: 子任务状态机（任务详情优化）：
#: - 未开始 → 进行中（开始）/ 已完成（兼容老接口直接勾完成）/ 已取消
#: - 进行中 → 已完成 / 已取消
#: - 已完成 → 进行中（任务可能重新开始）/ 已取消
#: - 已取消 → 进行中（取消后可重新开始，避免误点取消无法恢复）
#: 非法跳转一律 409 INVALID_TRANSITION，避免前端/脚本把状态改成"倒流"或跳过必要环节。
SUBTASK_STATUS_TRANSITIONS: dict[str, set[str]] = {
    SUBTASK_STATUS_TODO: {SUBTASK_STATUS_DOING, SUBTASK_STATUS_DONE, SUBTASK_STATUS_CANCELED},
    SUBTASK_STATUS_DOING: {SUBTASK_STATUS_DONE, SUBTASK_STATUS_CANCELED},
    SUBTASK_STATUS_DONE: {SUBTASK_STATUS_DOING, SUBTASK_STATUS_CANCELED},
    SUBTASK_STATUS_CANCELED: {SUBTASK_STATUS_DOING},
}


def _diff_note(old: str | None, new: str | None) -> str:
    """备注变更的一句话描述：简短直接把内容贴出来，太长只标"已修改"。"""
    new = (new or "").strip()
    if not new:
        return "清空了备注"
    if not (old or "").strip():
        return f"补充了备注「{new if len(new) <= 40 else new[:40] + '…'}」"
    return f"修改了备注「{new if len(new) <= 40 else new[:40] + '…'}」"


def _write_subtask_change(
    db: Session,
    user: CurrentUser,
    main: Task,
    sub: TaskSubtask,
    parts: list[str],
    *,
    file_ids: list[int] | None = None,
    notify_uids: list[int] | None = None,
) -> TaskProgress | None:
    """把**子任务上的变更**记进主任务处理记录（第 12 轮）。

    用户反馈：子任务里上传的附件、改的状态/备注在「处理记录」里看不到，等于干完没痕迹。
    口径（每一项都对应用户诉求）：
    - **一条子任务操作 = 一条 `task_progress`**，`action='process'`（沿用「补记」的语义，不推进状态机）；
    - `from_status == to_status == 主任务当前状态`：这不是主任务流转，时间线里显示为"补记"；
    - **附件进 `file_ids`**：所以记录里能直接预览图片、下载其它文件（与流转记录的附件同一套渲染）；
    - `content` 以「【实施步骤】」开头并用书名号包住步骤，前端/日志一眼能分清是步骤级的动作；
    - **没东西可记就什么都不写**（`parts` 为空），避免状态与备注都没变时刷一条空记录。
    """
    if not parts:
        return None
    fids = [int(f) for f in (file_ids or []) if f][: task_service.MAX_PROGRESS_ATTACHMENTS]
    # 与 flow._write_progress 同口径：写入处理记录的附件必须带上任务归属，
    # 否则除上传者本人/管理员外，任务其他可见人（被指派实施人等）预览、下载 403。
    for fid in fids:
        task_service._attach_file_to_task(db, fid, main.id, user.id)
    rec = TaskProgress(
        task_id=main.id,
        actor_id=user.id,
        action="process",
        from_status=main.status,
        to_status=main.status,
        content=f"【实施步骤】「{sub.title}」" + "；".join(parts),
        # 与流转记录同口径：附件上限取 service.MAX_PROGRESS_ATTACHMENTS（第 13 轮起为 20）
        file_ids=fids or None,
        created_at=now_utc(),
    )
    db.add(rec)
    db.flush()
    # 有附件或状态变化时通知相关人（纯备注修改不打扰别人，与"补记"口径一致）
    if notify_uids:
        uids = sorted({int(u) for u in notify_uids if u and int(u) != int(user.id)})
        if uids:
            task_service._notify(
                db,
                user_ids=uids,
                title=f"任务步骤有更新：{main.task_no}",
                content=f"{user.display_name} 在「{main.title}」里更新了步骤「{sub.title}」：" + "；".join(parts),
                biz_id=main.id,
                link=f"/task/{main.id}",
            )
    return rec


# ====================================================================== 增删改
def create_subtask(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    title: str,
    detail: str | None = None,
    note: str | None = None,
    file_ids: list[int] | None = None,
    assignee_id: int | None = None,
    assignee_ids: list[int] | None = None,
    source: str = SUBTASK_SOURCE_MANUAL,
) -> dict[str, Any]:
    """新增一个实施步骤（接收人手工添加）。`assignee_ids` 优先于 `assignee_id`。"""
    main = task_service.get_task_or_404(db, task_id, user)
    _assert_ops(main)
    _assert_received(main)
    _assert_can_manage(db, user, main)
    _assert_capacity(db, task_id)

    clean_title = _clean_text(title, field="步骤标题", limit=MAX_TITLE)
    if len(clean_title) < MIN_TITLE:  # type: ignore[arg-type]
        raise validation_error(f"步骤标题至少 {MIN_TITLE} 个字")
    # 多实施人（v1.4）：assignee_ids 优先，兼容只传 assignee_id 的老调用
    wanted = list(assignee_ids) if assignee_ids is not None else ([assignee_id] if assignee_id else [])
    final_ids = _normalize_assignees(db, wanted)

    row = TaskSubtask(
        task_id=main.id,
        title=clean_title,
        detail=_clean_text(detail, field="步骤说明", limit=MAX_DETAIL, required=False),
        note=_clean_text(note, field="备注", limit=MAX_NOTE, required=False),
        file_ids=_clean_files(db, file_ids),
        assignee_id=final_ids[0] if final_ids else None,
        assignee_ids=final_ids or None,
        status=SUBTASK_STATUS_TODO,
        sort=_next_sort(db, main.id),
        source=source if source in (SUBTASK_SOURCE_AI, SUBTASK_SOURCE_MANUAL) else SUBTASK_SOURCE_MANUAL,
        created_by=user.id,
    )
    db.add(row)
    db.flush()
    # 步骤附件随建步骤一起认领任务归属（旧客户端不带 biz_* 时也能被任务可见人预览）
    for fid in (row.file_ids or []):
        task_service._attach_file_to_task(db, int(fid), main.id, user.id)
    _assign_side_effects(db, user, main, row)
    _sync_main_assignees(db, main)
    _touch_task(main)
    task_service._audit(db, user, "task.subtask_create", "task", main.id, after={"subtask_id": row.id, "title": clean_title})
    db.flush()
    return _one(db, row.id)


def update_subtask(
    db: Session,
    user: CurrentUser,
    task_id: int,
    subtask_id: int,
    *,
    title: str | None = None,
    detail: str | None = None,
    note: str | None = None,
    note_provided: bool = False,
    file_ids: list[int] | None = None,
    files_provided: bool = False,
    assignee_id: int | None = None,
    assignee_provided: bool = False,
    assignee_ids: list[int] | None = None,
    assignees_provided: bool = False,
    status: str | None = None,
    sort: int | None = None,
) -> dict[str, Any]:
    """修改步骤（标题/说明/实施人/状态/排序）。"""
    main = task_service.get_task_or_404(db, task_id, user)
    _assert_ops(main)
    # 挂起中不允许动步骤（第 13 轮需求 5：挂起 = 静止）；`_assert_received` 只拦挂起，
    # 这里**不能**用它拦 pending_receive —— 历史上待接收状态的步骤是可以改的，别顺带改掉。
    _assert_not_suspended(main)
    row = _get_subtask_or_404(db, task_id, subtask_id)

    # 状态更新允许处理人本人；其它字段只允许管理者
    # 权限分三档（docs/19 v1.2）：
    # ① 该步骤处理人本人：可改**状态 / 备注 / 附件**（干这活的人要能记录进展、传证据）
    # ② 接收人 / 组长 / 管理员：全部字段（含标题、说明、指派、排序）
    # 实施人（多人任一人）才能改这条：**只能改自己被指派的部分**（docs/19 v1.5）
    is_step_assignee = int(user.id) in _assignee_ids_of(row)
    structural = title is not None or detail is not None or assignee_provided or assignees_provided or sort is not None
    if structural:
        _assert_can_manage(db, user, main)
    elif not (is_step_assignee or _can_manage_subtasks(db, user, main)):
        raise forbidden("仅该步骤的处理人、接收人、组长或管理员可更新状态、备注与附件")

    # ---------------- 变更留痕（第 12 轮）：收集"这次到底改了什么"，最后写**一条**处理记录
    # 为什么要在改之前取旧值：备注/附件/状态都是覆盖式赋值，改完就分不清"变没变"了。
    change_parts: list[str] = []
    added_files: list[int] = []
    if files_provided:
        old_files = [int(f) for f in (row.file_ids or []) if f]
        new_files = [int(f) for f in (_clean_files(db, file_ids) or []) if f]
        added_files = [f for f in new_files if f not in old_files]
        removed = [f for f in old_files if f not in new_files]
        if added_files:
            change_parts.append(f"上传了 {len(added_files)} 个附件")
        if removed:
            change_parts.append(f"移除了 {len(removed)} 个附件")
    if title is not None:
        clean = _clean_text(title, field="步骤标题", limit=MAX_TITLE)
        if len(clean) < MIN_TITLE:  # type: ignore[arg-type]
            raise validation_error(f"步骤标题至少 {MIN_TITLE} 个字")
        row.title = clean
    if detail is not None:
        row.detail = _clean_text(detail, field="步骤说明", limit=MAX_DETAIL, required=False)
    if note_provided:
        old_note = row.note
        row.note = _clean_text(note, field="备注", limit=MAX_NOTE, required=False)
        if (old_note or "").strip() != (row.note or "").strip():
            change_parts.append(_diff_note(old_note, row.note))
    if files_provided:
        row.file_ids = _clean_files(db, file_ids)
    status_became_doing = False
    if status is not None:
        if status not in SUBTASK_STATUSES:
            raise validation_error(f"非法步骤状态：{status}")
        if status != row.status:
            allowed = SUBTASK_STATUS_TRANSITIONS.get(row.status, set())
            if status not in allowed:
                raise conflict(
                    "INVALID_TRANSITION",
                    f"步骤状态不能从「{_SUBTASK_STATUS_LABELS.get(row.status, row.status)}」直接变为"
                    f"「{_SUBTASK_STATUS_LABELS.get(status, status)}」",
                    {"from": row.status, "to": status, "allowed": sorted(allowed)},
                )
            change_parts.append(f"步骤状态 {_SUBTASK_STATUS_LABELS.get(row.status, row.status)} → {_SUBTASK_STATUS_LABELS.get(status, status)}")
            row.status = status
            row.finished_at = now_utc() if status == SUBTASK_STATUS_DONE else None
            status_became_doing = status == SUBTASK_STATUS_DOING
    if sort is not None:
        row.sort = int(sort)
    if assignees_provided or assignee_provided:
        old_ids = _assignee_ids_of(row)
        if assignees_provided:
            wanted = list(assignee_ids or [])
        else:  # 兼容老接口：只传 assignee_id
            wanted = [assignee_id] if assignee_id else []
        new_ids = _normalize_assignees(db, wanted)
        _set_assignees(db, row, new_ids)
        added = [i for i in new_ids if i not in old_ids]
        if added:
            _assign_side_effects(db, user, main, row, extra_uids=added)
    row.updated_at = now_utc()
    _sync_main_assignees(db, main)
    _touch_task(main)
    db.flush()
    # 变更留痕：状态/备注/附件的变化写进主任务处理记录（附件一并挂上，时间线里可预览可下载）。
    # 通知对象 = 主任务相关人（接收人/处理人/协作者），**排除操作人自己**（`_write_subtask_change` 内已过滤）。
    # 只有"上传附件 / 改状态"才通知；纯备注修改留痕但**不打扰别人**（与「补记」口径一致）。
    try:
        from app.modules.task.flow import _flow_notify_targets

        notify_uids = _flow_notify_targets(db, main, {int(user.id)}) if (added_files or status is not None) else None
    except Exception:  # noqa: BLE001 - 通知对象解析失败不能影响保存
        notify_uids = None
    _write_subtask_change(db, user, main, row, change_parts, file_ids=added_files, notify_uids=notify_uids)
    # 子任务开始处理 → 主任务自动进入「处理中」
    if status_became_doing:
        _auto_advance_main(db, user, main, row, reason="doing")
    task_service._audit(db, user, "task.subtask_update", "task", main.id, after={"subtask_id": row.id})
    db.flush()
    return _one(db, row.id)



# ====================================================================== 批量指派（需求 v2.3）
#: 单次批量指派的步骤上限（与任务批量一致）
BATCH_ASSIGN_MAX = 100


def batch_assign(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    subtask_ids: list[int],
    assignee_ids: list[int],
) -> dict[str, Any]:
    """**批量指派实施步骤**（把多个步骤一次性指派给同一批实施人）。

    设计要点：
    - **逐条独立**：单条失败不影响其它条，回传 `succeeded` / `failed_items{code,message}`。
      和任务批量一致 —— 一批里可能混着已取消/已完成的步骤，整批回滚会让用户一条都改不了。
    - **通知合并**：整批只发**一条**通知给每个实施人（`指派了 N 个步骤`），
      否则一次指派 10 个步骤会把人的消息中心刷满（沿用 `_assign_side_effects` 的既有约定）。
    - **已取消的步骤跳过**（`canceled`），已完成的（`done`）允许改派但会提示。
    - 权限：与单条改派同口径（接收人 / 组长 / 管理员），由 `_assert_can_manage` 判定。
    """
    main = task_service.get_task_or_404(db, task_id, user)
    _assert_ops(main)
    _assert_received(main)
    _assert_can_manage(db, user, main)

    ids: list[int] = []
    seen: set[int] = set()
    for i in subtask_ids or []:
        n = int(i)
        if n not in seen:
            seen.add(n)
            ids.append(n)
    if not ids:
        raise validation_error("请至少选择一个实施步骤")
    if len(ids) > BATCH_ASSIGN_MAX:
        raise validation_error(f"单次最多批量指派 {BATCH_ASSIGN_MAX} 个步骤，请分批处理", {"max": BATCH_ASSIGN_MAX})

    wanted = _normalize_assignees(db, assignee_ids)
    if not wanted:
        raise validation_error("请至少选择一名实施人")

    rows = {r.id: r for r in db.execute(select(TaskSubtask).where(TaskSubtask.task_id == task_id, TaskSubtask.id.in_(ids))).scalars().all()}

    succeeded: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    # 汇总所有本次**新增**的实施人，用于合并成一条通知
    all_added: list[int] = []
    assigned_titles: list[str] = []

    for sid in ids:
        row = rows.get(sid)
        if row is None:
            failed.append({"id": sid, "code": "NOT_FOUND", "message": "步骤不存在或不属于该任务"})
            continue
        if row.status == SUBTASK_STATUS_CANCELED:
            failed.append({"id": sid, "title": row.title, "code": "SUBTASK_CANCELED", "message": "已取消的步骤不能指派"})
            continue
        try:
            old_ids = _assignee_ids_of(row)
            _set_assignees(db, row, wanted)
            row.updated_at = now_utc()
            added = [i for i in wanted if i not in old_ids]
            all_added.extend(added)
            assigned_titles.append(row.title)
            # 副作用里要发通知；这里先不发，循环结束后合并成一条（见下）
            _assign_side_effects(db, user, main, row, notify=False, extra_uids=added)
            succeeded.append({"id": row.id, "title": row.title, "assignee_ids": wanted, "added": added})
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响整批
            logger.warning("批量指派步骤 %s 失败：%s", sid, exc)
            failed.append({"id": sid, "code": "INTERNAL_ERROR", "message": f"指派失败：{exc.__class__.__name__}"})

    # 合并通知：每个新实施人一条（不是每个步骤一条）
    uniq_added = sorted(set(all_added))
    if uniq_added and assigned_titles:
        names = task_service.user_name_map(db, uniq_added)
        preview = "、".join(f"「{t}」" for t in assigned_titles[:3])
        more = "" if len(assigned_titles) <= 3 else f" 等 {len(assigned_titles)} 个步骤"
        task_service._notify(
            db,
            user_ids=uniq_added,
            title=f"任务步骤指派给你：{main.task_no}",
            content=f"{user.display_name} 在任务「{main.title}」里给你指派了 {len(assigned_titles)} 个步骤：{preview}{more}",
            biz_id=main.id,
            link=f"/task/{main.id}",
        )
        logger.info("批量指派通知：步骤 %d 个 -> 新实施人 %s", len(assigned_titles), uniq_added)

    _sync_main_assignees(db, main)
    _touch_task(main)
    db.flush()
    task_service._audit(
        db,
        user,
        "task.subtask_batch_assign",
        "task",
        main.id,
        after={"subtask_ids": ids, "assignee_ids": wanted, "success": len(succeeded), "failed": len(failed)},
    )
    db.flush()
    return {
        "total": len(ids),
        "success": len(succeeded),
        "failed": len(failed),
        "assignee_ids": wanted,
        "succeeded": succeeded,
        "failed_items": failed,
        "stats": subtask_stats(list_subtasks(db, task_id)),
    }


# ====================================================================== 排序（需求 v2.6）
#: 重排后的 sort 步长（10/20/30…，留出插入空间，与 `_next_sort()` 的 +10 口径一致）
REORDER_STEP = 10


def reorder_subtasks(db: Session, user: CurrentUser, task_id: int, *, ordered_ids: list[int]) -> dict[str, Any]:
    """**整体重排实施步骤顺序**（拖拽 / 上移下移）。

    契约（`PUT /tasks/{id}/subtasks/reorder`，body `{"ordered_ids": [...]}`）：
    - **全量幂等**：`ordered_ids` 必须是该任务**现有子任务 id 的完整集合**，多一个、少一个、重复都 422。
      只传"变动的两条"会在并发下把别人的顺序挤乱，故要求整体顺序，服务端按列表位置重写 `sort`。
    - 重写为 `10/20/30…`（`REORDER_STEP`），与 `_next_sort()` 的 `max(sort)+10` 天然衔接，
      新步骤仍会排到末尾，且后续单条 `PATCH {sort}` 仍能插进空隙。
    - 只改 `sort`，**不动状态/实施人/标题**——因此不影响"进度阶梯"（`compute_progress` 只看 done/total）
      与「首/末子任务实施人可提交」的判定（判定按 `sort.asc(), id.asc()` 现算，重排后自然跟随新顺序）。
    - 权限：与增删改**完全同口径**（接收人 / 组长 / 管理员，`_assert_can_manage`），
      不额外放宽给"步骤实施人本人"——排序是结构性变更。
    - 副作用：写 `task.subtask_reorder` 审计 + touch 主任务 `updated_at`；
      **不发通知**（谁点谁自己知道，多步拖一次一条通知即可），**不写 `task_progress`**（时间线只记处理动作）。
    - 顺序未变时直接返回、不写审计（前端松手在同一位置不该留痕）。
    """
    main = task_service.get_task_or_404(db, task_id, user)
    _assert_ops(main)
    _assert_not_suspended(main)  # 挂起 = 静止（第 13 轮需求 5）
    _assert_can_manage(db, user, main)

    ids: list[int] = []
    for raw in ordered_ids or []:
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            raise validation_error(f"非法的步骤 id：{raw!r}") from None
    # 重复 id：同一 id 出现两次说明请求有误（否则会被写两次 sort，结果不确定）
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise validation_error(f"步骤 id 重复：{dup}", {"duplicate_ids": dup})

    rows = list(db.execute(select(TaskSubtask).where(TaskSubtask.task_id == main.id)).scalars().all())
    existing = {int(r.id) for r in rows}
    current_order = [int(r.id) for r in _sorted_rows(rows)]

    unknown = [i for i in ids if i not in existing]
    if unknown:
        # 跨任务 id 与"压根不存在"的 id 一样处理：不透露别的任务有没有这条步骤
        logger.info("拒绝重排：任务 %s 收到未知/跨任务的步骤 id %s", main.id, unknown)
        raise not_found("实施步骤")
    missing = [i for i in current_order if i not in set(ids)]
    if missing:
        raise validation_error(
            "排序必须提交该任务全部步骤（顺序未变也要带上），请刷新后重试",
            {"missing_ids": missing, "expected_ids": current_order},
        )

    if ids == current_order:
        out = subtask_summary(db, main.id)
        out.update({"reordered": False, "changed": 0})
        return out

    by_id = {int(r.id): r for r in rows}
    now = now_utc()
    for idx, sid in enumerate(ids):
        row = by_id[sid]
        row.sort = (idx + 1) * REORDER_STEP
        row.updated_at = now
    _touch_task(main)
    db.flush()
    task_service._audit(
        db,
        user,
        "task.subtask_reorder",
        "task",
        main.id,
        after={"ordered_ids": ids, "before": current_order, "step": REORDER_STEP},
    )
    db.flush()
    logger.info("任务 %s 实施步骤重排：%s -> %s", main.id, current_order, ids)
    out = subtask_summary(db, main.id)
    out.update({"reordered": True, "changed": len(ids)})
    return out


def _sorted_rows(rows: list[TaskSubtask]) -> list[TaskSubtask]:
    """与 `list_subtasks()` 完全一致的排序口径（sort 升序，id 兜底保证稳定）。"""
    return sorted(rows, key=lambda r: (int(r.sort or 0), int(r.id)))


def delete_subtask(db: Session, user: CurrentUser, task_id: int, subtask_id: int) -> dict[str, Any]:
    """删除步骤（物理删除；想保留痕迹可改状态为 canceled）。"""
    main = task_service.get_task_or_404(db, task_id, user)
    _assert_ops(main)
    _assert_not_suspended(main)  # 挂起 = 静止（第 13 轮需求 5）
    _assert_can_manage(db, user, main)
    row = _get_subtask_or_404(db, task_id, subtask_id)
    title = row.title
    db.delete(row)
    db.flush()
    _sync_main_assignees(db, main)
    _touch_task(main)
    db.flush()
    task_service._audit(db, user, "task.subtask_delete", "task", main.id, after={"subtask_id": subtask_id, "title": title})
    db.flush()
    return {"ok": True, "id": subtask_id}


# ====================================================================== AI 拆解
# 提示词已迁到 prompt_registry.PROMPT_SUBTASK_SPLIT（docs/26）


def _rule_split(main: Task, problem: str) -> list[dict[str, str]]:
    """AI 不可用时的规则拆分（兜底，绝不阻塞）。

    策略（比"每句话套一个确认"更有用）：
    1. 「问题描述」里若出现**明确的待办诉求**（联系/开通/重跑/重启/补齐/核对…），提取成独立步骤；
    2. 其余描述**合并**成一条「确认问题现象」，不逐句堆「确认：xxx」；
    3. 再补上标准运维闭环：定位 → 处置 → 验证 → 回访，凑到至少 3 步；
    4. 总步骤控制在 3~8 个。
    """
    import re

    text = " ".join((problem or "").split()).strip()
    steps: list[dict[str, str]] = []

    # ---- 1) 显式动作诉求 → 独立步骤（动词开头，直接可执行）
    ACTION_PATTERNS = [
        (r"联系|对接|沟通|通知", "联系相关方", "联系问题相关方（业务/DBA/上游系统）并同步进展"),
        (r"开通|申请|授权|权限|白名单", "申请所需权限", "提交权限/资源申请并跟进审批进度"),
        (r"重跑|补数|补跑|回补|刷新", "重跑数据", "确认补数范围后重跑对应任务，核对产出"),
        (r"重启|重启节点|重启服务", "重启相关服务", "在低峰窗口重启异常节点/服务并观察指标"),
        (r"扩容|加资源|提配额", "扩容/调整资源", "按评估结果扩容或调整配额，观察资源水位"),
        (r"核对|比对|校验", "核对数据", "与源端/上游比对口径与总量，确认差异范围"),
        (r"升级|补丁|修复代码|发版", "修复并发布", "修复问题（代码/配置/补丁）并按流程发布验证"),
    ]
    used_titles: set[str] = set()
    for pattern, title, detail in ACTION_PATTERNS:
        m = re.search(pattern, text)
        if not m or title in used_titles:
            continue
        used_titles.add(title)
        # 把诉求附近的片段作为说明，增强可读性
        snippet = text[max(0, m.start() - 12) : m.start() + 24].strip()
        steps.append({"title": title, "detail": f"{detail}（依据：…{snippet}…）"})
        if len(steps) >= 4:
            break

    # ---- 2) 其余描述合并为一条「确认问题现象」（不逐句堆砌）
    headline = text[:40].strip(" 　，。；;")
    if headline:
        steps.insert(
            0,
            {
                "title": "确认问题现象" if len(headline) > 20 else f"确认：{headline}",
                "detail": f"核实问题是否如描述一致，记录影响范围与起始时间 —— {text[:120]}",
            },
        )

    # ---- 3) 补标准运维闭环，凑够至少 3 步
    standard = [
        ("排查根因", "定位问题发生的环节（数据源、调度、下游依赖或权限）并记录结论"),
        ("执行修复", "按排查结论实施修复（重跑/重配/提单），并记录操作与结果"),
        ("验证结果", "确认问题现象消失（数据已更新 / 指标恢复正常），留存截图或查询结果"),
        ("回访反馈人", "向提出人确认问题已解决，必要时说明后续改进措施"),
    ]
    for title, detail in standard:
        if len(steps) >= 3:
            break
        if title in {x["title"] for x in steps}:
            continue
        steps.append({"title": title, "detail": detail})

    # ---- 4) 去重 + 限长
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for st in steps:
        if st["title"] in seen:
            continue
        seen.add(st["title"])
        out.append({"title": st["title"][:255], "detail": st["detail"][:2000]})
    return out[:8]


def _normalize_steps(raw: Any) -> list[dict[str, str]]:
    """把 AI 返回的 steps 归一成 [{title, detail}]，容错各种形状。"""
    if isinstance(raw, dict):
        raw = raw.get("steps") or raw.get("items") or raw.get("subtasks") or []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, str):
            title, detail = item, ""
        elif isinstance(item, dict):
            title = item.get("title") or item.get("name") or item.get("step") or ""
            detail = item.get("detail") or item.get("description") or item.get("content") or ""
        else:
            continue
        title = str(title).strip()[:300]
        if len(title) < 2:
            continue
        out.append({"title": title[:255], "detail": str(detail).strip()[:2000]})
    return out[:8]


async def ai_split_steps(db: Session, main: Task, *, user_id: int | None = None) -> dict[str, Any]:
    """AI 拆解「问题描述」为实施步骤；AI 不可用/失败时用规则拆分（degraded=true）。"""
    from app.modules.ai import provider as ai_provider

    problem = (main.content_md or "").strip()
    # 问题描述也可能只在首条处理记录里
    if not problem:
        first = db.execute(
            select(TaskProgress.content)
            .where(TaskProgress.task_id == main.id, TaskProgress.action == "process")
            .order_by(TaskProgress.created_at.asc())
            .limit(1)
        ).scalar()
        problem = (first or "").strip()

    fallback_steps = _rule_split(main, problem)
    messages = [
        # docs/26：提示词走注册表（管理员可在「AI 配置 → 提示词」改）
        {"role": "system", "content": get_prompt(db, BIZ_SUBTASK_SPLIT)},
        {"role": "user", "content": f"任务标题：{main.title}\n问题描述：{problem[:4000] or '（未填写）'}"},
    ]
    import json

    result = await ai_provider.call_ai(
        db,
        biz_type=BIZ_SUBTASK_SPLIT,
        biz_id=main.id,
        user_id=user_id,
        messages=messages,
        temperature=None,
        max_tokens=1200,
        json_schema=None,
        fallback=lambda: json.dumps({"steps": fallback_steps}, ensure_ascii=False),
    )
    steps: list[dict[str, str]] = []
    try:
        steps = _normalize_steps(json.loads(result.content or ""))
    except (TypeError, ValueError):
        steps = []
    if not steps:
        steps = fallback_steps
    return {
        "steps": steps,
        "degraded": bool(result.degraded) or not steps,
        "model": result.model,
        "ai_status": result.status,
        "problem": problem,
    }


async def split_into_subtasks(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    replace: bool = False,
    assignee_id: int | None = None,
    assignee_ids: list[int] | None = None,
) -> dict[str, Any]:
    """把 AI 拆解结果**落库**为子任务（接收人操作）。

    - `replace=True` 时先清掉尚未开始的 `todo` 步骤（已开始的保留），避免重复拆分堆叠；
    - `assignee_id` / `assignee_ids` 显式传入时优先用它；
    - **未显式传入时，默认沿用主任务已有的实施人**（`task.assignee_id`）——任务已经派给某人后，
      AI 拆出来的步骤本就该由他执行，让用户每条再点一次指派没有意义。
      主任务未派发（`assignee_id` 为空）时保持不指派，由接收人手工分配。
    """
    main = task_service.get_task_or_404(db, task_id, user)
    _assert_ops(main)
    _assert_received(main)
    _assert_can_manage(db, user, main)
    wanted = list(assignee_ids) if assignee_ids is not None else ([assignee_id] if assignee_id else [])
    inherited = False
    if not wanted and main.assignee_id:
        # 继承主任务实施人（需求：已派发任务的 AI 子任务默认指派给该实施人）
        wanted = [int(main.assignee_id)]
        inherited = True
    final_ids = _normalize_assignees(db, wanted)

    removed = 0
    if replace:
        existing = list(db.execute(select(TaskSubtask).where(TaskSubtask.task_id == main.id)).scalars().all())
        for row in existing:
            if row.status == SUBTASK_STATUS_TODO and row.assignee_id is None:
                db.delete(row)
                removed += 1
        db.flush()

    split = await ai_split_steps(db, main, user_id=user.id)
    created: list[dict[str, Any]] = []
    sort = _next_sort(db, main.id)
    for step in split["steps"]:
        row = TaskSubtask(
            task_id=main.id,
            title=step["title"],
            detail=step.get("detail") or None,
            assignee_id=final_ids[0] if final_ids else None,
            assignee_ids=final_ids or None,
            status=SUBTASK_STATUS_TODO,
            sort=sort,
            source=SUBTASK_SOURCE_AI,
            created_by=user.id,
        )
        db.add(row)
        db.flush()
        sort += 10
        created.append(row)

    # 批量指派时只发一次通知（避免 N 条轰炸），并统一加入协作者
    if final_ids and created:
        task_service._insert_members(db, main.id, final_ids, role=MEMBER_ROLE_COLLABORATOR)
        _names = "、".join(task_service.user_name_map(db, final_ids).get(u) or f"#{u}" for u in final_ids)
        task_service._notify(
            db,
            user_ids=final_ids,
            title=f"任务步骤指派给你：{main.task_no}",
            content=f"{user.display_name} 在任务「{main.title}」里给你指派了 {len(created)} 个实施步骤",
            biz_id=main.id,
            link=f"/task/{main.id}",
        )
        db.add(
            TaskProgress(
                task_id=main.id,
                actor_id=user.id,
                action="process",
                from_status=main.status,
                to_status=main.status,
                content=(
                    f"【实施步骤】AI 拆分出 {len(created)} 个步骤，"
                    + ("按任务实施人指派给 " if inherited else "统一指派给 ")
                    + f"{_names}"
                ),
                created_at=now_utc(),
            )
        )
    else:
        db.add(
            TaskProgress(
                task_id=main.id,
                actor_id=user.id,
                action="process",
                from_status=main.status,
                to_status=main.status,
                content=f"【实施步骤】AI 拆分出 {len(created)} 个步骤",
                created_at=now_utc(),
            )
        )
    _sync_main_assignees(db, main)
    _touch_task(main)
    db.flush()
    task_service._audit(
        db,
        user,
        "task.subtask_split",
        "task",
        main.id,
        after={
            "created": len(created),
            "replace": replace,
            "degraded": split["degraded"],
            "assignee_ids": final_ids,
            "assignee_inherited": inherited,
        },
    )
    db.flush()

    items = list_subtasks(db, main.id)
    names = task_service.user_name_map(db, final_ids) if final_ids else {}
    return {
        "created": len(created),
        "removed": removed,
        "degraded": split["degraded"],
        "model": split.get("model"),
        "ai_status": split.get("ai_status"),
        # 指派信息同时给出 id 与姓名，供前端提示「已指派给 X」
        "assignee_ids": final_ids,
        "assignee_names": [names.get(u) or f"#{u}" for u in final_ids],
        # 是否「继承主任务实施人」（未显式传指派时自动带上的）
        "assignee_inherited": inherited,
        "items": items,
        "stats": subtask_stats(items),
    }


# ====================================================================== 汇总
def subtask_summary(db: Session, task_id: int) -> dict[str, Any]:
    """详情页/流程图用的汇总：步骤列表 + 完成度。"""
    items = list_subtasks(db, task_id)
    return {"items": items, "stats": subtask_stats(items)}
