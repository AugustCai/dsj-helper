# ====================================================================== 运维任务流程（docs/18）
"""运维任务 7 态流转（docs/18 §4、§6.3、§13.3）。

设计原则：
- **每个动作有名字**（`receive/assign/start/submit/confirm/reject/reopen/cancel`），不再裸传状态；
- 每个动作固定一套副作用：校验状态 → 校验权限 → 写 `task_progress` → 写 `task_activity` → 通知 → 审计；
- 「谁创建谁负责」（D5）：创建人默认即接收人；确认责任永远在接收人（D1），处理人不能自己关自己的单；
- 「待接收 / 已接收不允许直接到 resolved/closed」是流程有效性的底线（差距 G5）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError, conflict, forbidden, validation_error
from app.core.logging import get_logger
from app.core.permissions import CurrentUser, team_user_ids
from app.core.timeutil import as_iso, now_utc
from app.modules.task import service as _svc
from app.modules.task.models import (
    MEMBER_ROLE_COLLABORATOR,
    ACT_ASSIGN,
    ACT_CANCEL,
    ACT_CONFIRM,
    ACT_PROCESS,
    ACT_RECEIVE,
    ACT_REJECT,
    ACT_REOPEN,
    ACT_RESUME,
    ACT_START,
    ACT_STATUS,
    ACT_STOP,
    ACT_SUBMIT,
    ACT_SUSPEND,
    TASK_STATUS_ASSIGNED,
    TASK_STATUS_CLOSED,
    TASK_STATUS_PENDING_RECEIVE,
    TASK_STATUS_PROCESSING,
    TASK_STATUS_RECEIVED,
    TASK_STATUS_RESOLVED,
    TASK_STATUS_SUSPENDED,
    TASK_TYPE_OPS,
    Task,
    TaskProgress,
)

logger = get_logger(__name__)

# 动作中文名与错误码在 service 里定义（flow 单向依赖 service）
ACTION_LABELS = _svc.ACTION_LABELS
OPS_ACTIONS = _svc.OPS_ACTIONS
ERR_INVALID_TRANSITION = _svc.ERR_INVALID_TRANSITION


# ------------------------------------------------------------------ 复用 service 的工具（单向依赖 service，无循环）
_member_ids_of = _svc.member_ids_of
_insert_members = _svc._insert_members
_add_activity = _svc.add_activity
_audit = _svc._audit
_notify = _svc._notify
_client_ip_ipinfo = _svc._client_ip_ipinfo
_user_name_map = _svc.user_name_map
_assert_files_attachable = _svc._assert_files_attachable
_ensure_user = _svc._ensure_user
_auto_resolve_alerts = _svc._auto_resolve_alerts
get_task_or_404 = _svc.get_task_or_404
serialize_detail = _svc.serialize_detail
build_flow = _svc.build_flow
list_progress = _svc.list_progress


def _invalid_transition(row: Task, action: str) -> AppError:
    allowed = sorted({to for (frm, to) in OPS_ACTIONS.get(action, ((),))[0] if frm == row.status})
    return conflict(
        ERR_INVALID_TRANSITION,
        f"当前状态「{row.status}」不允许执行「{ACTION_LABELS.get(action, action)}」",
        {"action": action, "from": row.status, "to": allowed[0] if allowed else None, "allowed": allowed},
    )


def _assert_no_subtasks_for_assign(db: Session, row: Task) -> None:
    """有实施步骤时禁止整单派发（需求 v2.4）。

    为什么：子任务指派才是"把活分给谁"的正式方式，主线再派一次形成**双重派发**——
    两处都写 `task.assignee_id`（只有一个值），后操作的会覆盖前面的，
    而列表「实施人」列读的就是它，结果是谁最后点的谁生效，语义混乱。

    取的是**未取消**的步骤数（与 `subtask_stats` 的 `total` 同口径）：
    步骤全被取消 = 视同没有步骤，允许整单派发作为兜底。

    ⚠️ v1.17 两类任务流程统一后，**专项任务同样支持实施步骤**，所以这里**不再按 task_type 放行**。
    早先写着 `if task_type != "ops": return  # 专项任务没有实施步骤`，统一流程后该前提已不成立，
    专项任务会绕过这道校验、重新出现双重派发（真实漏洞，`test_project_task_also_blocked_by_subtasks` 守）。
    现在唯一例外只有"确实没有任何步骤"——由下面的 total == 0 分支自然覆盖。
    """
    try:
        from app.modules.task import subtasks as subtask_service

        stats = subtask_service.subtask_stats(subtask_service.list_subtasks(db, row.id))
    except Exception as exc:  # noqa: BLE001 - 表未迁移等情况按"没有子任务"处理，不阻塞派发
        logger.debug("subtask check failed, allow assign: %s", exc)
        return
    total = int(stats.get("total", 0) or 0)
    if total > 0:
        raise validation_error(
            f"该任务已有 {total} 个实施步骤，请在「实施步骤」里指派给对应的人，不要整单派发",
            {
                "reason": "HAS_SUBTASKS",
                "subtask_total": total,
                "hint": "有实施步骤时，实施人由步骤指派决定；如需整单派发请先删除所有步骤",
            },
        )


def _is_team_leader(db: Session, user: CurrentUser, row: Task) -> bool:
    """组内处理人（TEAM 数据范围且属于同组）——用于「组长可代处理/代确认」判定。

    口径与 `core.permissions.team_user_ids` 一致（组长能看到的范围），不作为角色码判定。
    """
    if user.is_admin:
        return True
    if not user.has("task:edit"):
        return False
    ids = set(team_user_ids(db, user) or [])
    return bool({row.owner_id, row.created_by, row.received_by, row.assignee_id} & ids)


def _can_manage(db: Session, user: CurrentUser, row: Task) -> bool:
    """组长 / 管理员代操作权（派发、开始、提交、确认、打回、重开）。"""
    return user.is_admin or (user.has("task:edit") and _is_team_leader(db, user, row))


def _may_confirm(db: Session, user: CurrentUser, row: Task) -> bool:
    """确认/打回：**只有负责人（接收人）**，组长/管理员可兜底（docs/19 v1.5 / 需求）。

    ⚠️ **处理人/实施人永远不在其中**——自己确认自己做的 = 闭环失效（差距 G4）。
    这条比 `_can_manage` 更严：`_can_manage` 会因为"是任务处理人"命中组长口径，
    所以这里**不能用它兜底**，必须显式排除处理人。
    """
    uid = int(user.id)
    if row.received_by is not None and int(row.received_by) == uid:
        return True
    if row.received_by is None and row.created_by is not None and int(row.created_by) == uid:
        return True
    # 处理人 / 实施人一律不可确认（含不可能被误判为组长的被指派人）
    if row.assignee_id is not None and int(row.assignee_id) == uid:
        return False
    if user.is_admin:
        return True
    # 组长：有 task:edit 且同组（不含"我是这个任务的处理人"这种自证）
    if not user.has("task:edit"):
        return False
    ids = set(team_user_ids(db, user) or [])
    return bool(ids and {row.owner_id, row.created_by, row.received_by} & ids)


def _may_receive(user: CurrentUser) -> bool:
    """接收：`task:create` 且属于运维人员/组长/管理员（docs/18 §4.5）。"""
    return user.has("task:create") or user.has("task:edit")


def _may_process(db: Session, user: CurrentUser, row: Task) -> bool:
    """开始处理：处理人本人，或组长/管理员。"""
    if user.is_admin:
        return True
    if row.assignee_id is not None and int(row.assignee_id) == int(user.id):
        return True
    return _can_manage(db, user, row)


def _may_submit(db: Session, user: CurrentUser, row: Task) -> bool:
    """**提交完成（点完成）的权限（docs/19 v1.5 / 需求）**——只允许四类人：

    1. **出现最早**（seq=0）子任务的实施人 → 由他代表把整单结果提交上去；
    2. **最后一个**子任务的实施人；
    3. **负责人**（receiver，即 `received_by`）；
    4. **被指派人**（`assignee_id`，人工派发的主责处理人）。

    另外组长/管理员保留代操作权（`_can_manage`）——现实中有人休假时要能兜底。

    - 没有子任务时退化为「被指派人 / 接收人」，与旧行为一致；
    - **不在上述名单里的人不能点完成**（403），避免任意协作者把单关掉。
    """
    if user.is_admin:
        return True
    uid = int(user.id)
    if row.received_by is not None and int(row.received_by) == uid:
        return True  # 负责人
    if row.assignee_id is not None and int(row.assignee_id) == uid:
        return True  # 被指派人
    if _subtask_edger_ids(db, row.id) & {uid}:
        return True  # 首/末子任务实施人
    return _can_manage(db, user, row)


def _subtask_edger_ids(db: Session, task_id: int) -> set[int]:
    """取**首、末**子任务的全部实施人 id（按 sort 排序，忽略已取消）。"""
    from app.modules.task.models import SUBTASK_STATUS_CANCELED, TaskSubtask

    rows = (
        db.execute(
            select(TaskSubtask)
            .where(TaskSubtask.task_id == task_id)
            .order_by(TaskSubtask.sort.asc(), TaskSubtask.id.asc())
        )
        .scalars()
        .all()
    )
    rows = [r for r in rows if r.status != SUBTASK_STATUS_CANCELED]
    if not rows:
        return set()
    ids: set[int] = set()
    for r in (rows[0], rows[-1]):
        got = [int(i) for i in (getattr(r, "assignee_ids", None) or []) if i]
        if not got and r.assignee_id:
            got = [int(r.assignee_id)]
        ids.update(got)
    return ids


def _may_reopen(db: Session, user: CurrentUser, row: Task) -> bool:
    if user.is_admin:
        return True
    if {row.received_by, row.assignee_id, row.created_by} & {user.id}:
        return True
    return _can_manage(db, user, row)


def _write_progress(
    db: Session,
    row: Task,
    user: CurrentUser,
    action: str,
    *,
    from_status: str | None,
    to_status: str | None,
    content: str | None = None,
    file_ids: list[int] | None = None,
    rejected_from: int | None = None,
) -> TaskProgress:
    """写一条节点处理记录（运维任务的核心内容载体，docs/18 §13.3）。

    ⚠️ **附件必须挂到任务上**（`_attach_file_to_task` 写 `biz_type=task / biz_id=row.id`）：
    弹窗上传走 `POST /files` 时任务还不一定被带上归属（历史 `AddProgressDialog` / 派发弹窗
    都不带 biz），若这里只把 file_id 写进 `task_progress.file_ids`，除上传者与管理员外
    任何人（包括被指派的子任务实施人）预览/下载都会 **403**。新写入在这里统一认领归属；
    历史数据由 `file/service._owning_task_ids` 反查 `task_progress.file_ids` 兜底。
    """
    fids = [int(f) for f in (file_ids or []) if f][: _svc.MAX_PROGRESS_ATTACHMENTS]
    for fid in fids:
        _svc._attach_file_to_task(db, fid, row.id, user.id)
    rec = TaskProgress(
        task_id=row.id,
        actor_id=user.id,
        action=action,
        from_status=from_status,
        to_status=to_status,
        content=(content or "").strip() or None,
        file_ids=fids or None,
        rejected_from=rejected_from,
        created_at=now_utc(),
    )
    db.add(rec)
    db.flush()
    return rec




def _tms_after(db: Session, row: Task, action: str, user: CurrentUser, **kw: Any) -> int | None:
    """三方任务系统（TMS）进度汇报钩子：只写本地 outbox（pending）+ 安排异步投递，任何异常都吞掉。"""
    try:
        from app.modules.task import tms_hooks

        lid = tms_hooks.enqueue_progress(db, row, action, user, **kw)
        if lid:
            from app.modules.task.tms_sync import kick_deliver_async

            kick_deliver_async(lid)
        return lid
    except Exception as exc:  # noqa: BLE001 - 三方钩子绝不能反噬本地流转
        import logging

        logging.getLogger(__name__).warning("TMS 进度钩子失败（task=%s action=%s）：%s", getattr(row, "id", None), action, exc)
        return None

def _require_text(value: str | None, label: str) -> str:
    text = (value or "").strip()
    if not text:
        raise validation_error(f"{label}不能为空")
    return text


def _actor_name(db: Session, user: CurrentUser) -> str:
    return user.display_name or user.username or f"#{user.id}"


def _flow_notify_targets(db: Session, row: Task, exclude: set[int]) -> list[int]:
    """流转通知对象：创建人 + 接收人 + 处理人 + 主责人 + 协作者（排除操作人自己与空值）。

    注意：**创建人通常就是操作人**（D5 谁创建谁负责），此时被排除是正常的——
    对应动作（如 receive）会另外单独通知创建人，确保"我接的单被谁动了"有迹可循。
    """
    targets = {
        row.created_by,
        row.received_by,
        row.assignee_id,
        row.owner_id,
        row.reporter_user_id,
        *_member_ids_of(db, row.id),
    }
    return sorted({int(u) for u in targets if u} - set(exclude))


def _notify_creator_activity(db: Session, row: Task, user: CurrentUser, title: str, content: str) -> None:
    """创建人被他人推进流程时通知他（D5：创建人天然关注自己经手的反馈）。"""
    if row.created_by and int(row.created_by) != int(user.id):
        _notify(db, user_ids=[int(row.created_by)], title=title, content=content, biz_id=row.id, link=f"/task/{row.id}")


def _last_submit_actor_id(db: Session, task_id: int) -> int | None:
    """取**最近一次提交完成**（`ACT_SUBMIT`）的处理记录作者 id（`task_progress.actor_id`）。

    `task_progress` 记操作人的字段名是 **`actor_id`**（不是 created_by / user_id），
    写入口是 `_write_progress()`，其 `actor_id=user.id`。
    排序与 `flow_reject` 里定位 `rejected_from` 的口径保持一致（`created_at desc, id desc`）。
    """
    from app.modules.task.models import TaskProgress

    row = (
        db.execute(
            select(TaskProgress)
            .where(TaskProgress.task_id == task_id, TaskProgress.action == ACT_SUBMIT)
            .order_by(TaskProgress.created_at.desc(), TaskProgress.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    if row is None or not row.actor_id:
        return None
    return int(row.actor_id)


def _reject_target_id(db: Session, row: Task, user: CurrentUser) -> int:
    """**打回给谁**——打回后任务应该挂在哪个「处理人」上（docs/19 v1.6 / 本任务）。

    判定规则（按优先级，**先命中先返回**）：

    1. **最近一次「提交完成」的处理记录作者**（`task_progress` 里最后一条 `ACT_SUBMIT` 的
       `actor_id`）—— 真正的"实际处理人"。打回是"我不认可你交上来的结果"，责任就该回到
       **交结果的那个人**身上，让他接着改，而不是回到负责人重新分派一圈。
    2. 没有提交记录时（理论上不该出现：`resolved` 状态之前必经 `submit`，
       但历史数据/直改状态可能留下空洞）→ **降级为原处理人 `row.assignee_id`**，
       记一条 warning，不抛错（打回这个动作本身不应因数据脏而失败）。
    3. 再兜底 → **操作人自己**（能走到确认/打回说明他是接收人/组长/管理员，责任至少有人扛）。

    ⚠️ **绝不等于 `received_by`**：`received_by` 是"接收人/负责人（确认人）"，
    `assignee_id` 才是"处理人"。把任务退回负责人会让「负责人确认打回 → 又回到负责人 →
    负责人再派发」多绕一圈，这正是本任务要修的问题。
    """
    actor = _last_submit_actor_id(db, row.id)
    if actor is not None:
        return actor
    if row.assignee_id:
        logger.warning(
            "任务 %s 打回时找不到 submit 处理记录，降级为原处理人 assignee_id=%s",
            getattr(row, "id", "?"),
            row.assignee_id,
        )
        return int(row.assignee_id)
    logger.warning(
        "任务 %s 打回时既无 submit 记录也无 assignee_id，降级为当前操作人 %s",
        getattr(row, "id", "?"),
        getattr(user, "id", "?"),
    )
    return int(user.id)


def _reject_reset_subtasks(db: Session, row: Task) -> list[int]:
    """打回时把**已完成**的实施步骤退回到「进行中」，返回被退回的步骤 id 列表。

    为什么必须联动（否则数据自相矛盾）：
    - 主任务被打回 → `resolved → processing`，但子任务若全是 `done`，
      `compute_progress()` 会算出 `40 + 完成率×40 = 80`（"处理中却已 80%"），
      详情页出现"主任务被打回、子任务全打勾"的矛盾画面；
    - 被退回的步骤正是"提交人自认为做完了、负责人不认可"的那部分，让它们回到 `doing`
      才能表达"这些活得返工"。

    口径（**保守，只退不回进**）：
    - **只退 `done`**，`todo` / `doing` / `canceled` 一律不动（canceled 是"这条不做了"，不能复活）；
    - **不清 `finished_at` 以外的任何数据**（标题/说明/备注/附件/实施人全部保留）；
    - 不写 `task_progress`（一条主任务的 reject 记录已足够，逐步骤再写会刷屏）；
      也不调 `_auto_advance_main()`（主任务已由 reject 推进，不需要再推）。
    """
    from app.modules.task.models import SUBTASK_STATUS_DOING, SUBTASK_STATUS_DONE, TaskSubtask

    rows = (
        db.execute(select(TaskSubtask).where(TaskSubtask.task_id == row.id))
        .scalars()
        .all()
    )
    reverted: list[int] = []
    for sub in rows:
        if sub.status != SUBTASK_STATUS_DONE:
            continue
        sub.status = SUBTASK_STATUS_DOING
        sub.finished_at = None
        reverted.append(int(sub.id))
    if reverted:
        logger.info("任务 %s 打回：%d 个已完成步骤退回进行中 %s", getattr(row, "id", "?"), len(reverted), reverted)
    return reverted


def _apply_status(
    db: Session,
    row: Task,
    user: CurrentUser,
    *,
    action: str,
    to_status: str,
    now: datetime,
    request: Any | None = None,
) -> None:
    """落地状态与流程时间戳（不动 content_md——运维任务不再用 Markdown，D13）。"""
    from_status = row.status
    row.status = to_status
    row.updated_at = now
    if action == ACT_RECEIVE:  # receive / receive_and_start（后者由 _do_start 再补 assignee）
        row.received_by = row.received_by or user.id
        row.received_at = row.received_at or now
    elif action == ACT_START:
        row.assignee_id = user.id
        row.assigned_at = row.assigned_at or now
        row.received_by = row.received_by or user.id
        row.received_at = row.received_at or now
    elif action == ACT_SUBMIT:
        row.resolved_at = now
        row.submitted_at = now
    elif action == ACT_CONFIRM:
        row.confirmed_by = user.id
        row.confirmed_at = now
        row.closed_at = now
        row.stop_reason = "confirm"  # closed 的来源（报告里「确认完成」才算做完的事）
    elif action == ACT_STOP:
        # 停止（第 13 轮需求 4）：责任人/创建人直接关闭。**不清 confirmed_by**
        # （没人"确认"过），但同样写 closed_at 并按 closed 口径闭环。
        row.closed_at = now
        row.stop_reason = "stop"
        row.reminder_sent_at = None  # 已闭环，不必再提醒组长
    elif action == ACT_REJECT:
        row.rejected_count = int(row.rejected_count or 0) + 1
        row.resolved_at = None
        row.submitted_at = None
        # 打回 → 退给**实际处理人**（docs/19 v1.6 / 本任务；旧口径 v1.4 是退回 received_by，已废弃）：
        # 判定见 `_reject_target_id()`——优先"最近一次 submit 的提交人"，**绝不用 received_by**，
        # 否则「负责人确认打回 → 又退给负责人 → 负责人重新派发」多绕一圈。
        row.assignee_id = _reject_target_id(db, row, user)
        row.assigned_at = now
    elif action == ACT_SUSPEND:
        # 挂起（第 13 轮需求 5）：记住挂起前的状态，恢复时回到它（而不是固定回 assigned）。
        # 若从 `pending_receive` 挂起，恢复后仍应回 `pending_receive`——责任尚未落，不能凭空派发。
        row.suspended_at = now
        row.suspended_by = user.id
        row.resume_status = from_status
    elif action == ACT_RESUME:
        row.suspended_at = None
        row.suspended_by = None
        row.resume_status = None
    elif action in (ACT_REOPEN, ACT_CANCEL):
        row.closed_at = None
        row.resolved_at = None
        row.submitted_at = None
        row.confirmed_by = None
        row.confirmed_at = None
        row.stop_reason = None
    _add_activity(db, row.id, user.id, ACT_STATUS, {"from": from_status, "to": to_status, "action": action})
    _audit(db, user, f"task.{action}", "task", row.id, after={"from": from_status, "to": to_status}, ip=_client_ip_ipinfo(request))


# ------------------------------------------------------------------ 动作实现
def flow_receive(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    receive_and_start: bool = False,
    content: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """接收（`pending_receive → received`）或接收并处理（`→ processing`）。"""
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status != TASK_STATUS_PENDING_RECEIVE:
        raise _invalid_transition(row, ACT_RECEIVE)
    if not _may_receive(user):
        raise forbidden("无接收权限（需要 task:create）")
    now = now_utc()
    files = _assert_files_attachable(db, file_ids)
    to_status = TASK_STATUS_PROCESSING if receive_and_start else TASK_STATUS_RECEIVED
    _apply_status(db, row, user, action=ACT_RECEIVE, to_status=to_status, now=now, request=request)
    if receive_and_start:
        row.assignee_id = user.id
        row.assigned_at = now
    _write_progress(db, row, user, ACT_RECEIVE, from_status=TASK_STATUS_PENDING_RECEIVE, to_status=to_status, content=content, file_ids=files)
    _notify(
        db,
        user_ids=_flow_notify_targets(db, row, {user.id}),
        title=f"任务已接收：{row.task_no}",
        content=f"{_actor_name(db, user)} 接收了任务「{row.title}」" + ("并开始处理" if receive_and_start else ""),
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    _notify_creator_activity(
        db, row, user, f"任务已接收：{row.task_no}", f"{_actor_name(db, user)} 接收了你录入的任务「{row.title}」"
    )
    db.flush()
    return flow_snapshot(db, row, user)


def flow_assign(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    assignee_id: int,
    due_at: datetime | None = None,
    content: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """派发（`received → assigned`）：接收人/组长/管理员选定处理人。

    ⚠️ **有实施步骤时不允许整单派发（需求 v2.4）**：步骤的指派才是分配实施人的方式，
    再允许主线派发就变成"双重派发"——两处都能设定处理人，互相覆盖，
    且 `task.assignee_id` 只有一个值，会被最后一次操作冲掉。
    这种情况引导用户去步骤面板指派（每个步骤可以给不同的人）。
    """
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status != TASK_STATUS_RECEIVED:
        raise _invalid_transition(row, ACT_ASSIGN)
    if not _may_confirm(db, user, row):  # 派发权 = 接收人本人 / 组长 / 管理员
        raise forbidden("仅接收人、组长或管理员可派发任务")
    # 有子任务 → 拒绝整单派发，提示去实施步骤里指派
    _assert_no_subtasks_for_assign(db, row)
    if not assignee_id:
        raise validation_error("请选择处理人")
    _ensure_user(db, int(assignee_id))
    now = now_utc()
    files = _assert_files_attachable(db, file_ids)
    row.received_by = row.received_by or user.id
    row.received_at = row.received_at or now
    row.assignee_id = int(assignee_id)
    row.assigned_at = now
    if due_at is not None:
        row.due_at = due_at
    _apply_status(db, row, user, action=ACT_ASSIGN, to_status=TASK_STATUS_ASSIGNED, now=now, request=request)
    _insert_members(db, row.id, [int(assignee_id)], role=MEMBER_ROLE_COLLABORATOR)
    rec = _write_progress(db, row, user, ACT_ASSIGN, from_status=TASK_STATUS_RECEIVED, to_status=TASK_STATUS_ASSIGNED, content=content, file_ids=files)
    _notify(
        db,
        user_ids=[int(assignee_id)],
        title=f"任务已派发给你：{row.task_no}",
        content=f"{_actor_name(db, user)} 将任务「{row.title}」派发给你处理。",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    _notify(
        db,
        user_ids=_flow_notify_targets(db, row, {user.id, int(assignee_id)}),
        title=f"任务已派发：{row.task_no}",
        content=f"{_actor_name(db, user)} 将任务「{row.title}」派发处理。",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    db.flush()
    return flow_snapshot(db, row, user)


def flow_start(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    content: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """开始处理（`received` 自处理 / `assigned` 处理人开始 → `processing`）。"""
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status not in (TASK_STATUS_RECEIVED, TASK_STATUS_ASSIGNED):
        raise _invalid_transition(row, ACT_START)
    if row.status == TASK_STATUS_ASSIGNED and not _may_process(db, user, row):
        raise forbidden("仅处理人、组长或管理员可开始处理")
    if row.status == TASK_STATUS_RECEIVED and row.received_by is not None and int(row.received_by) != int(user.id):
        if not _can_manage(db, user, row):
            raise forbidden("仅接收人、组长或管理员可将任务转为自己处理")
    now = now_utc()
    files = _assert_files_attachable(db, file_ids)
    from_status = row.status
    _apply_status(db, row, user, action=ACT_START, to_status=TASK_STATUS_PROCESSING, now=now, request=request)
    _insert_members(db, row.id, [user.id], role=MEMBER_ROLE_COLLABORATOR)
    _write_progress(db, row, user, ACT_START, from_status=from_status, to_status=TASK_STATUS_PROCESSING, content=content, file_ids=files)
    _notify(
        db,
        user_ids=_flow_notify_targets(db, row, {user.id}),
        title=f"任务处理中：{row.task_no}",
        content=f"{_actor_name(db, user)} 开始处理任务「{row.title}」。",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    db.flush()
    _tms_after(db, row, "start", user, content=content)
    return flow_snapshot(db, row, user)


def flow_add_progress(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    content: str,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """补记（不改状态，docs/18 §13.3.3）：`POST /tasks/{id}/progress`。"""
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status in (TASK_STATUS_CLOSED, TASK_STATUS_PENDING_RECEIVE):
        raise conflict(ERR_INVALID_TRANSITION, f"当前状态「{ACTION_LABELS.get(row.status, row.status)}」不能添加处理记录", {"from": row.status, "action": ACT_PROCESS})
    if row.status == TASK_STATUS_SUSPENDED:
        # 挂起中的单只能「恢复」后再补记：挂起的语义就是"静止"，允许写记录会让它看起来还在推进
        raise conflict(
            ERR_INVALID_TRANSITION,
            "任务已挂起，请先「恢复」后再添加处理记录",
            {"from": row.status, "action": ACT_PROCESS, "hint": ACT_RESUME},
        )
    if not (user.id in {row.received_by, row.assignee_id} or _can_manage(db, user, row)):
        raise forbidden("仅接收人、处理人、组长或管理员可添加处理记录")
    text = _require_text(content, "处理说明")
    files = _assert_files_attachable(db, file_ids)
    now = now_utc()
    rec = _write_progress(db, row, user, ACT_PROCESS, from_status=row.status, to_status=row.status, content=text, file_ids=files)
    row.updated_at = now
    _add_activity(db, row.id, user.id, ACT_PROCESS, {"progress_id": rec.id})
    _audit(db, user, "task.progress", "task", row.id, after={"progress_id": rec.id}, ip=_client_ip_ipinfo(request))
    _notify(
        db,
        user_ids=_flow_notify_targets(db, row, {user.id}),
        title=f"任务新进展：{row.task_no}",
        content=f"{_actor_name(db, user)} 在「{row.title}」下添加了处理记录：{text[:80]}",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    db.flush()
    _tms_after(db, row, "process", user, content=text)
    return flow_snapshot(db, row, user)


def flow_submit(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    summary: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """提交完成（`processing → resolved`），**处理说明必填**（docs/18 §4.4）。"""
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status != TASK_STATUS_PROCESSING:
        raise _invalid_transition(row, ACT_SUBMIT)
    if not _may_submit(db, user, row):
        from app.modules.task import subtasks as _sub
        names = _sub.edge_assignee_names(db, row.id)
        raise forbidden(
            f"仅「首个/最后一个子任务的实施人」「负责人」「被指派人」或组长/管理员可提交完成"
            + (f"（当前可提交：{'、'.join(names)}）" if names else "")
        )
    text = _require_text(summary, "处理说明")
    files = _assert_files_attachable(db, file_ids)
    now = now_utc()
    _apply_status(db, row, user, action=ACT_SUBMIT, to_status=TASK_STATUS_RESOLVED, now=now, request=request)
    _write_progress(db, row, user, ACT_SUBMIT, from_status=TASK_STATUS_PROCESSING, to_status=TASK_STATUS_RESOLVED, content=text, file_ids=files)
    _notify(
        db,
        user_ids=[u for u in [row.received_by, *_flow_notify_targets(db, row, {user.id})] if u],
        title=f"任务待确认：{row.task_no}",
        content=f"{_actor_name(db, user)} 提交了任务「{row.title}」的处理结果，请确认。",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    _auto_resolve_alerts(db, row)
    db.flush()
    _tms_after(db, row, "submit", user, content=text)
    return flow_snapshot(db, row, user)


def flow_confirm(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    comment: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """确认完成（`resolved → closed`）：**接收人本人 / 组长 / 管理员**（D1）。"""
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status != TASK_STATUS_RESOLVED:
        raise _invalid_transition(row, ACT_CONFIRM)
    if not _may_confirm(db, user, row):
        raise forbidden("仅接收人、组长或管理员可确认完成（处理人不能确认自己提交的结果）")
    files = _assert_files_attachable(db, file_ids)
    now = now_utc()
    _apply_status(db, row, user, action=ACT_CONFIRM, to_status=TASK_STATUS_CLOSED, now=now, request=request)
    row.reminder_sent_at = None  # 已闭环，清掉兜底提醒标记
    _write_progress(db, row, user, ACT_CONFIRM, from_status=TASK_STATUS_RESOLVED, to_status=TASK_STATUS_CLOSED, content=comment, file_ids=files)
    _notify(
        db,
        user_ids=[u for u in [row.assignee_id, *_flow_notify_targets(db, row, {user.id})] if u],
        title=f"任务已关闭：{row.task_no}",
        content=f"{_actor_name(db, user)} 已确认任务「{row.title}」处理完成，任务关闭。",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    db.flush()
    # 专项里程碑副作用（docs/20 §7.1）：任务闭环后重算所属期进度并尝试自动达成。
    # 放在 flush 之后、与任务状态**同一事务**内；钩子内部**不 rollback、不抛异常**，
    # 失败只 warn（worker 每日兜底重算），因此不会反噬任务确认。
    _project_phase_hook(db, row.id)
    _tms_after(db, row, "confirm", user, content=comment, reason=comment)
    return flow_snapshot(db, row, user)


def _project_phase_hook(db: Session, task_id: int) -> None:
    """调用专项里程碑钩子；**任何情况都不影响主流程**（两层保护：钩子内部吞 + 这里再兜一层）。"""
    try:
        from app.modules.project.phase_service import on_task_closed

        on_task_closed(db, task_id)
    except Exception as exc:  # noqa: BLE001 - 导入失败/模块缺失都不该弄挂任务流转
        logger.warning("专项里程碑钩子不可用（task=%s）：%s", task_id, exc)


def flow_reject(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    reason: str | None = None,
    content: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """打回（`resolved → processing`）：**打回理由必填**，`rejected_count + 1`（docs/18 §4.4）。

    **打回后任务退回「实际处理人」而不是负责人**（本任务）：具体目标由 `_reject_target_id()`
    判定（优先最近一次 submit 的提交人），落库在 `_apply_status` 的 `ACT_REJECT` 分支。
    """
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status != TASK_STATUS_RESOLVED:
        raise _invalid_transition(row, ACT_REJECT)
    if not _may_confirm(db, user, row):
        raise forbidden("仅接收人、组长或管理员可打回")
    text = _require_text(reason or content, "打回理由")
    files = _assert_files_attachable(db, file_ids)
    last_submit = db.execute(
        select(TaskProgress)
        .where(TaskProgress.task_id == row.id, TaskProgress.action == ACT_SUBMIT)
        .order_by(TaskProgress.created_at.desc(), TaskProgress.id.desc())
        .limit(1)
    ).scalars().first()
    now = now_utc()
    assignee_before = row.assignee_id  # 打回前的处理人（用于日志与"处理人变了"提示）
    _apply_status(db, row, user, action=ACT_REJECT, to_status=TASK_STATUS_PROCESSING, now=now, request=request)
    target_id = int(row.assignee_id) if row.assignee_id else None  # 打回后应处理的人
    _write_progress(
        db,
        row,
        user,
        ACT_REJECT,
        from_status=TASK_STATUS_RESOLVED,
        to_status=TASK_STATUS_PROCESSING,
        content=text,
        file_ids=files,
        rejected_from=last_submit.id if last_submit is not None else None,
    )
    # 子任务联动：已完成步骤退回「进行中」，避免"主任务被打回但子任务全打勾 / 进度显示 80%"的矛盾
    _reject_reset_subtasks(db, row)
    # 打回通知：**打回后的处理人**（真正要返工的人）+ 接收人（负责人要知道被打回了）。
    # 刻意也带上打回前的处理人：当时的 assignee 与 submit 人可能不同，别让他"莫名其妙就没了通知"。
    _notify(
        db,
        user_ids=sorted(
            {u for u in [target_id, row.received_by, assignee_before] if u} - {user.id}
        ),
        title=f"任务被打回：{row.task_no}",
        content=(
            f"{_actor_name(db, user)} 打回了任务「{row.title}」的处理结果，"
            f"已退回处理人 {_user_name_map(db, [target_id]).get(target_id, f'#{target_id}')} 处理：{text[:120]}"
        ),
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    db.flush()
    _tms_after(db, row, "reject", user, reason=text, content=text)
    return flow_snapshot(db, row, user)


def flow_reopen(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    reason: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """重新打开（`closed → processing`）：保留原 `rejected_count`（docs/18 §4.4）。"""
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status != TASK_STATUS_CLOSED:
        raise _invalid_transition(row, ACT_REOPEN)
    if not _may_reopen(db, user, row):
        raise forbidden("仅接收人/处理人本人、组长或管理员可重新打开")
    text = (reason or "").strip() or None
    files = _assert_files_attachable(db, file_ids)
    now = now_utc()
    _apply_status(db, row, user, action=ACT_REOPEN, to_status=TASK_STATUS_PROCESSING, now=now, request=request)
    row.assignee_id = row.assignee_id or user.id
    row.assigned_at = row.assigned_at or now
    _write_progress(db, row, user, ACT_REOPEN, from_status=TASK_STATUS_CLOSED, to_status=TASK_STATUS_PROCESSING, content=text, file_ids=files)
    _notify(
        db,
        user_ids=_flow_notify_targets(db, row, {user.id}),
        title=f"任务重新打开：{row.task_no}",
        content=f"{_actor_name(db, user)} 重新打开了任务「{row.title}」" + (f"：{text[:80]}" if text else ""),
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    db.flush()
    _project_phase_hook(db, row.id)  # 重开：该期从"全部闭环"退回未闭环，计数需重算
    _tms_after(db, row, "reopen", user, reason=text)
    return flow_snapshot(db, row, user)


def flow_cancel(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    reason: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """撤销（`pending_receive → closed`）：**仅创建人**，仅待接收（docs/18 §4.4），用于误报。

    `file_ids`：撤销同样可以带附件（第 13 轮补充）——例如"误报"的证明材料（重复单截图、
    另一张单的链接截图），没有附件的撤销记录事后无法自证为什么撤。
    """
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status != TASK_STATUS_PENDING_RECEIVE:
        raise _invalid_transition(row, ACT_CANCEL)
    if row.created_by is None or int(row.created_by) != int(user.id):
        raise forbidden("仅创建人可撤销待接收任务")
    text = _require_text(reason, "撤销理由")
    files = _assert_files_attachable(db, file_ids)
    now = now_utc()
    _apply_status(db, row, user, action=ACT_CANCEL, to_status=TASK_STATUS_CLOSED, now=now, request=request)
    _write_progress(
        db,
        row,
        user,
        ACT_CANCEL,
        from_status=TASK_STATUS_PENDING_RECEIVE,
        to_status=TASK_STATUS_CLOSED,
        content=text,
        file_ids=files,
    )
    db.flush()
    _project_phase_hook(db, row.id)  # 撤销也是"closed"，期内计数要重算（docs/20 §7.1）
    _tms_after(db, row, "cancel", user, reason=text)
    return flow_snapshot(db, row, user)


# ------------------------------------------------------------------ 停止 / 挂起 / 恢复（第 13 轮需求 4、5）
def flow_stop(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    reason: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """**停止任务**（`任何未闭环状态 → closed`）：责任人 / 创建人可直接关闭（需求 4）。

    与「确认完成」（confirm）的区别：
    - confirm：处理人提交结果 → 负责人**确认通过** → 关闭（闭环的正经路径，算"做完了"）；
    - stop：不需要走确认，责任人/创建人**直接叫停**（误报、重复单、外部条件变化…），
      落库 `stop_reason="stop"`，报告里不会算成"确认完成"。

    资格判定**复用 `service.can_stop_task`**（详情页 `actions.stop` 用的是同一个函数），
    避免"按钮能点但 403"。理由必填（停止 = 不做了，必须留下为什么不做）。
    """
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    tex = _require_text(reason, "停止原因")
    can, why = _svc.can_stop_task(db, row, user)
    if not can:
        # 状态不对 → 409 INVALID_TRANSITION（与其它动作一致）；纯资格不足 → 403
        if row.status == TASK_STATUS_CLOSED:
            raise _invalid_transition(row, ACT_STOP)
        raise forbidden(why or "无权停止该任务")
    files = _assert_files_attachable(db, file_ids)
    now = now_utc()
    from_status = row.status
    _apply_status(db, row, user, action=ACT_STOP, to_status=TASK_STATUS_CLOSED, now=now, request=request)
    _write_progress(db, row, user, ACT_STOP, from_status=from_status, to_status=TASK_STATUS_CLOSED, content=tex, file_ids=files)
    _notify(
        db,
        user_ids=[u for u in [row.assignee_id, *_flow_notify_targets(db, row, {user.id})] if u],
        title=f"任务已停止：{row.task_no}",
        content=f"{_actor_name(db, user)} 停止了任务「{row.title}」：{tex[:120]}",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    db.flush()
    # 停止也是"closed"：专项期内计数要重算（docs/20 §7.1），与 confirm 同口径
    _project_phase_hook(db, row.id)
    _tms_after(db, row, "stop", user, reason=tex)
    return flow_snapshot(db, row, user)


def flow_suspend(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    reason: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """**挂起任务**（`pending_receive/received/assigned/processing → suspended`，需求 5）。

    - 资格：`service.can_suspend_task`（责任人 / 创建人 / 组长 / 管理员）；
    - 理由**必填**：之后要恢复的人得知道当初为什么停；
    - 挂起后列表里**自动排到最后**（`service._order_clauses` 的 CASE 0/1），
      但仍是"未闭环"（`TASK_STATUS_ACTIVE` 含 suspended），待办/漏斗都还看得见。
    - 挂起前状态记进 `task.resume_status`，恢复时回到它。
    """
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status not in (TASK_STATUS_PENDING_RECEIVE, TASK_STATUS_RECEIVED, TASK_STATUS_ASSIGNED, TASK_STATUS_PROCESSING):
        raise _invalid_transition(row, ACT_SUSPEND)
    can, why = _svc.can_suspend_task(db, row, user)
    if not can:
        raise forbidden(why or "无权挂起该任务")
    tex = _require_text(reason, "挂起原因")
    files = _assert_files_attachable(db, file_ids)
    now = now_utc()
    from_status = row.status
    _apply_status(db, row, user, action=ACT_SUSPEND, to_status=TASK_STATUS_SUSPENDED, now=now, request=request)
    _write_progress(
        db, row, user, ACT_SUSPEND, from_status=from_status, to_status=TASK_STATUS_SUSPENDED, content=tex, file_ids=files
    )
    _notify(
        db,
        user_ids=_flow_notify_targets(db, row, {user.id}),
        title=f"任务已挂起：{row.task_no}",
        content=f"{_actor_name(db, user)} 挂起了任务「{row.title}」：{tex[:120]}",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    db.flush()
    _tms_after(db, row, "suspend", user, reason=tex)
    return flow_snapshot(db, row, user)


def flow_resume(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    reason: str | None = None,
    file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """**恢复任务**（`suspended → 挂起前的状态`，需求 5）。

    目标状态读 `task.resume_status`（挂起时记录），兜底 `processing`：
    - 从 `pending_receive` 挂起的，恢复后仍是 `pending_receive`（不该凭空变成"有人认领"）；
    - 从 `received/assigned` 挂起的回到原状态，处理人指派关系**全程保留**
      （挂起不清 `assignee_id`，恢复后谁处理还是谁）。
    """
    row = get_task_or_404(db, task_id, user)
    _assert_flow_task(row)
    if row.status != TASK_STATUS_SUSPENDED:
        raise _invalid_transition(row, ACT_RESUME)
    can, why = _svc.can_resume_task(db, row, user)
    if not can:
        raise forbidden(why or "无权恢复该任务")
    target = (getattr(row, "resume_status", None) or TASK_STATUS_PROCESSING)
    # 白名单：只允许回到挂起前可能出现的 4 个状态（防止脏数据把任务恢复成 resolved/closed）
    if target not in (TASK_STATUS_PENDING_RECEIVE, TASK_STATUS_RECEIVED, TASK_STATUS_ASSIGNED, TASK_STATUS_PROCESSING):
        target = TASK_STATUS_PROCESSING
    tex = (reason or "").strip() or None
    files = _assert_files_attachable(db, file_ids)
    now = now_utc()
    _apply_status(db, row, user, action=ACT_RESUME, to_status=target, now=now, request=request)
    _write_progress(db, row, user, ACT_RESUME, from_status=TASK_STATUS_SUSPENDED, to_status=target, content=tex, file_ids=files)
    _notify(
        db,
        user_ids=_flow_notify_targets(db, row, {user.id}),
        title=f"任务已恢复：{row.task_no}",
        content=f"{_actor_name(db, user)} 恢复了任务「{row.title}」，当前状态「{_svc.BATCH_STATUS_LABELS.get(target, target)}」",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    db.flush()
    _tms_after(db, row, "resume", user, content=tex)
    return flow_snapshot(db, row, user)


# ------------------------------------------------------------------ 辅助
def _assert_flow_task(row: Task) -> None:
    """流程闸门。

    ⚠️ v1.17：**两类任务统一走 7 态闭环**，不再按 `task_type` 拒绝专项任务。
    保留下这个函数是因为各 `flow_*` 入口都在调用它（将来若要加"已归档专项不可流转"
    之类的新闸门，加在这里一处即可），但当前**不拦截任何任务类型**。
    """
    return None


def flow_snapshot(db: Session, row: Task, user: CurrentUser) -> dict[str, Any]:
    """动作执行后的统一返回：状态 + 流程图 + 处理记录（前端行内刷新用）。"""
    return {
        "id": row.id,
        "task_no": row.task_no,
        "status": row.status,
        "task_type": row.task_type,
        "received_by": row.received_by,
        "assignee_id": row.assignee_id,
        "rejected_count": int(row.rejected_count or 0),
        "resolved_at": as_iso(row.resolved_at),
        "closed_at": as_iso(row.closed_at),
        "flow": build_flow(db, row),
        "progress": list_progress(db, row.id),
        "detail": serialize_detail(db, row, user),
    }

