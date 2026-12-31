"""运维任务业务层：CRUD / 编辑锁 / 自动保存 / 版本 / 编辑记录 / 状态机 / 成员 / 评论 / 活动 / 分享。

设计要点（docs/07 §5）：
- **独占写**：编辑锁 `task_edit_lock`（一任务一把，90s 心跳续期，过期可抢占）；
- **保存版本**：`PUT /tasks/{id}` 需 `lock_token` + `base_version`，写 `task_version` + `task_edit_log(manual)` + `activity` + `audit`；
- **自动保存**：只更新 `task.content_md`（版本号不变），写 `task_edit_log(autosave)` 的 unified diff 与 ±行数；
- **编辑记录**：每次正文变化（自动/手动/AI/恢复）都写一条 `task_edit_log`（操作人/时间/IP/类型/±行数/摘要/diff）。
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import and_, case, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, conflict, forbidden, not_found, validation_error
from app.core.ids import next_no
from app.core.logging import get_logger
from app.core.pagination import PageParams, apply_sort, make_page
from app.core.timeutil import as_iso, now_utc
from app.core.permissions import SCOPE_ALL, SCOPE_TEAM, CurrentUser, team_user_ids
from app.modules.task import categories as cat
from app.modules.task.models import (
    ACT_AI_GENERATE,
    ACT_TMS_IMPORT,
    ACT_TMS_PROGRESS,
    ACT_COMMENT,
    ACT_CREATE,
    ACT_EDIT,
    ACT_MEMBER,
    ACT_RESTORE,
    ACT_SAVE_VERSION,
    ACT_SHARE,
    ACT_STATUS,
    MEMBER_ROLE_COLLABORATOR,
    MEMBER_ROLE_OWNER,
    PRIORITIES,
    parse_priority,
    priority_filter_codes,
    priority_label,
    SAVE_TYPE_AI_GENERATE,
    SAVE_TYPE_AI_POLISH,
    SAVE_TYPE_AUTOSAVE,
    SAVE_TYPE_MANUAL,
    SAVE_TYPE_RESTORE,
    ACT_ASSIGN,
    ACT_CANCEL,
    ACT_CONFIRM,
    ACT_PROCESS,
    ACT_RECEIVE,
    ACT_REJECT,
    ACT_REOPEN,
    ACT_RESUME,
    ACT_START,
    ACT_STOP,
    ACT_SUBMIT,
    ACT_SUSPEND,
    FLOW_ACTIONS,
    LEGACY_TASK_STATUSES,
    OPS_STATUSES,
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
    TASK_STATUSES,
    TASK_TYPE_OPS,
    TASK_TYPE_PROJECT,
    TASK_TYPES,
    Task,
    TaskActivity,
    TaskAlert,
    TaskCategory,
    TaskComment,
    TaskEditLock,
    TaskEditLog,
    TaskMember,
    TaskProgress,
    TaskShare,
    TaskVersion,
)

logger = get_logger(__name__)

ERR_LOCK_HELD = "LOCK_HELD"
ERR_LOCK_LOST = "LOCK_LOST"
ERR_VERSION_CONFLICT = "VERSION_CONFLICT"

# ====================================================================== 状态机
# 专项任务沿用旧 6 态（docs/07 §7）：draft→open→in_progress→pending→in_progress→resolved→closed
LEGACY_TRANSITIONS: dict[str, list[str]] = {
    TASK_STATUS_DRAFT: [TASK_STATUS_OPEN],
    TASK_STATUS_OPEN: [TASK_STATUS_IN_PROGRESS, TASK_STATUS_PENDING, TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED],
    TASK_STATUS_IN_PROGRESS: [TASK_STATUS_PENDING, TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED],
    TASK_STATUS_PENDING: [TASK_STATUS_IN_PROGRESS, TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED],
    TASK_STATUS_RESOLVED: [TASK_STATUS_CLOSED, TASK_STATUS_IN_PROGRESS],
    TASK_STATUS_CLOSED: [TASK_STATUS_IN_PROGRESS, TASK_STATUS_RESOLVED],  # 可重新打开（docs/07 §7）
}

# 兼容别名（历史调用方/测试引用 `service.TRANSITIONS`）
TRANSITIONS = LEGACY_TRANSITIONS

# 运维任务 7 态（docs/18 §4.4 状态转移表，权威定义）
# 关键约束（对应差距 G5）：pending_receive / received 不允许直接跳到 resolved 或 closed
# （唯一例外：创建人对 pending_receive 执行 cancel）。
OPS_TRANSITIONS: dict[str, list[str]] = {
    TASK_STATUS_PENDING_RECEIVE: [TASK_STATUS_RECEIVED, TASK_STATUS_PROCESSING, TASK_STATUS_CLOSED],
    TASK_STATUS_RECEIVED: [TASK_STATUS_ASSIGNED, TASK_STATUS_PROCESSING, TASK_STATUS_CLOSED],
    TASK_STATUS_ASSIGNED: [TASK_STATUS_PROCESSING, TASK_STATUS_CLOSED],
    TASK_STATUS_PROCESSING: [TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED, TASK_STATUS_SUSPENDED],
    # 挂起（第 13 轮需求 5）：唯一出口是「恢复」；恢复回到 `task.resume_status`（见 flow.flow_resume），
    # 因此这里不列具体目标状态，仅作可读性说明。
    TASK_STATUS_SUSPENDED: [TASK_STATUS_PENDING_RECEIVE, TASK_STATUS_RECEIVED, TASK_STATUS_ASSIGNED, TASK_STATUS_PROCESSING],
    TASK_STATUS_RESOLVED: [TASK_STATUS_CLOSED, TASK_STATUS_PROCESSING],  # 确认通过 / 打回
    TASK_STATUS_CLOSED: [TASK_STATUS_PROCESSING],                         # 重新打开
}

# 动作 → (允许的起状态集合, 目标状态)。`None` 目标表示动作不改变状态（补记、cancel 由专门逻辑处理）。
# 起状态是元组的元组：(from_status, to_status)
OPS_ACTIONS: dict[str, tuple[tuple[tuple[str, str], ...], bool]] = {
    # 动作: ([(from, to), ...], 是否必填说明)
    ACT_RECEIVE: (((TASK_STATUS_PENDING_RECEIVE, TASK_STATUS_RECEIVED),), False),
    ACT_ASSIGN: (((TASK_STATUS_RECEIVED, TASK_STATUS_ASSIGNED),), False),
    ACT_START: (
        (
            (TASK_STATUS_RECEIVED, TASK_STATUS_PROCESSING),   # 接收人自处理
            (TASK_STATUS_ASSIGNED, TASK_STATUS_PROCESSING),   # 处理人开始
        ),
        False,
    ),
    ACT_PROCESS: (((TASK_STATUS_PROCESSING, TASK_STATUS_PROCESSING),), False),  # 纯补记
    ACT_SUBMIT: (((TASK_STATUS_PROCESSING, TASK_STATUS_RESOLVED),), True),      # 必填处理说明
    ACT_CONFIRM: (((TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED),), False),
    ACT_REJECT: (((TASK_STATUS_RESOLVED, TASK_STATUS_PROCESSING),), True),      # 必填打回理由
    ACT_REOPEN: (((TASK_STATUS_CLOSED, TASK_STATUS_PROCESSING),), False),
    ACT_CANCEL: (((TASK_STATUS_PENDING_RECEIVE, TASK_STATUS_CLOSED),), True),   # 必填撤销理由
    # 停止（第 13 轮需求 4）：责任人或创建人随时可直接关闭；理由是**必填**的
    # （停止 = 不做了，必须留下为什么不做，否则事后无从追溯）。
    ACT_STOP: (
        (
            (TASK_STATUS_PENDING_RECEIVE, TASK_STATUS_CLOSED),
            (TASK_STATUS_RECEIVED, TASK_STATUS_CLOSED),
            (TASK_STATUS_ASSIGNED, TASK_STATUS_CLOSED),
            (TASK_STATUS_PROCESSING, TASK_STATUS_CLOSED),
            (TASK_STATUS_SUSPENDED, TASK_STATUS_CLOSED),
            (TASK_STATUS_DRAFT, TASK_STATUS_CLOSED),
            (TASK_STATUS_OPEN, TASK_STATUS_CLOSED),
            (TASK_STATUS_IN_PROGRESS, TASK_STATUS_CLOSED),
            (TASK_STATUS_PENDING, TASK_STATUS_CLOSED),
        ),
        True,
    ),
    # 挂起（需求 5）：仅可"正在做/待做"的状态挂起；待确认(resolved) 不能挂起——
    # 那时活已经干完，只剩确认，挂起没有意义且会让确认人无法闭环。挂起后进 `suspended`。
    ACT_SUSPEND: (
        (
            (TASK_STATUS_PENDING_RECEIVE, TASK_STATUS_SUSPENDED),
            (TASK_STATUS_RECEIVED, TASK_STATUS_SUSPENDED),
            (TASK_STATUS_ASSIGNED, TASK_STATUS_SUSPENDED),
            (TASK_STATUS_PROCESSING, TASK_STATUS_SUSPENDED),
        ),
        True,  # 挂起理由必填：之后恢复的人要知道为什么停了
    ),
    # 恢复：目标状态由 `task.resume_status` 决定（不回落到固定值），这里只登记"从 suspended 出发"。
    ACT_RESUME: (((TASK_STATUS_SUSPENDED, TASK_STATUS_PROCESSING),), False),
}

# 动作中文名（流程图 / 处理记录展示，遵守 AGENTS.md §4.0 F1：代号必须配中文）
ACTION_LABELS: dict[str, str] = {
    ACT_RECEIVE: "接收",
    ACT_ASSIGN: "派发",
    ACT_START: "开始处理",
    ACT_PROCESS: "处理记录",
    ACT_SUBMIT: "提交完成",
    ACT_CONFIRM: "确认完成",
    ACT_REJECT: "打回",
    ACT_REOPEN: "重新打开",
    ACT_CANCEL: "撤销",
    ACT_STOP: "停止任务",
    ACT_SUSPEND: "挂起",
    ACT_RESUME: "恢复",
    ACT_TMS_PROGRESS: "三方进度",
    ACT_TMS_IMPORT: "三方导入",
}

# 动作的权限点（`permission_def.ACTIONS` 里的权限码）。**只有一处口径**：
# 路由层 `require_action(key)` 与流程层 `flow_*` 的资格判定都从这张表读，避免两边漂移。
ACTION_PERM_CODES: dict[str, str] = {
    ACT_RECEIVE: "task:receive",
    ACT_ASSIGN: "task:assign",
    ACT_START: "task:start",
    ACT_PROCESS: "task:progress",
    ACT_SUBMIT: "task:submit",
    ACT_CONFIRM: "task:confirm",
    ACT_REJECT: "task:reject",
    ACT_REOPEN: "task:reopen",
    ACT_CANCEL: "task:cancel",
    ACT_STOP: "task:stop",
    ACT_SUSPEND: "task:suspend",
    ACT_RESUME: "task:suspend",  # 恢复到同一操作码：能挂起就能恢复
}

ERR_INVALID_TRANSITION = "INVALID_TRANSITION"


def transitions_for(task_type: str | None) -> dict[str, list[str]]:
    """取状态机。

    ⚠️ v1.17 起**两类任务统一走 7 态闭环**：`task_type` 只影响"归属/分类语义"
    （是否算专项、正文模板来源），**不再影响流程**。保留 `task_type` 形参是为了
    兼容既有调用点签名，避免大范围改动；历史 6 态任务已由迁移 `0015` 映射到 7 态。
    """
    return OPS_TRANSITIONS


def is_ops_task(row: Task) -> bool:
    """是否运维任务。⚠️ 只用于**语义展示/统计口径**，不要再用它决定"能不能走流程"。"""
    return (getattr(row, "task_type", None) or TASK_TYPE_OPS) == TASK_TYPE_OPS

STATUS_ACTIVE = [TASK_STATUS_OPEN, TASK_STATUS_IN_PROGRESS, TASK_STATUS_PENDING]


# ====================================================================== 工具
def _audit(db: Session, user: Any, action: str, target_type: str, target_id: Any, after: Any = None, extra: Any = None, ip: str | None = None) -> None:
    """审计双写（任务正文变更只写 hash/长度/摘要）。失败不影响业务。"""
    try:
        from app.modules.audit.service import record as audit_record
    except ImportError:  # pragma: no cover - 审计模块未就绪
        return
    try:
        audit_record(db, user=user, action=action, target_type=target_type, target_id=target_id, after=after, extra=extra, ip=ip)
    except Exception as exc:  # noqa: BLE001
        logger.debug("audit record failed: %s", exc)


def _notify(
    db: Session,
    *,
    user_ids: Iterable[int],
    title: str,
    content: str,
    biz_type: str = "task",
    biz_id: int | None = None,
    link: str | None = None,
    level: str = "info",
) -> None:
    """站内通知（docs/18 §6.2：通知失败只记 warning，绝不回滚业务，也绝不静默吞掉）。

    历史缺陷：这里曾从 `app.modules.notify.service` 导入 `notify_inapp`（该函数不存在，
    实际导出名是 `send_inapp`），ImportError 被 `except ImportError: return` 吞掉，导致
    **全部任务通知从未真正发出**。修复后：导入失败/发送失败一律 `logger.warning`。
    """
    targets = [int(u) for u in user_ids if u]
    if not targets:
        return
    try:
        from app.modules.notify.service import send_inapp
    except Exception as exc:  # noqa: BLE001 - 模块导入期异常
        logger.warning("任务通知不可用（notify 模块导入失败）：%s", exc)
        return
    try:
        send_inapp(
            db,
            user_ids=targets,
            title=title,
            content=content,
            biz_type=biz_type,
            biz_id=biz_id,
            link=link,
            level=level,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("任务通知发送失败（task=%s）：%s", biz_id, exc)


def user_name_map(db: Session, user_ids: Iterable[int | None]) -> dict[int, str]:
    ids = {int(u) for u in user_ids if u}
    if not ids:
        return {}
    try:
        from app.modules.user.models import SysUser
    except ImportError:  # pragma: no cover
        return {}
    try:
        rows = db.execute(select(SysUser.id, SysUser.display_name).where(SysUser.id.in_(list(ids)))).all()
    except Exception:  # noqa: BLE001
        return {}
    return {r[0]: r[1] for r in rows}


def _client_ip_ipinfo(request: Any | None) -> str | None:
    if request is None:
        return None
    try:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()[:64]
        return (request.client.host if request.client else None)
    except Exception:  # noqa: BLE001
        return None


# ====================================================================== 数据范围
def scope_clause(db: Session, user: CurrentUser):
    """任务可见范围：admin/ALL=全部；TEAM=组内成员负责或参与；SELF=自己负责或参与。"""
    if user.is_admin or user.data_scope == SCOPE_ALL:
        return None
    ids = team_user_ids(db, user) or [user.id]
    member_task_ids = select(TaskMember.task_id).where(TaskMember.user_id.in_(ids))
    return or_(
        Task.owner_id.in_(ids),
        Task.id.in_(member_task_ids),
        Task.created_by.in_(ids),
        Task.received_by.in_(ids),
        Task.assignee_id.in_(ids),
    )


def my_tasks_clause(user_id: int):
    """「我的任务」条件（docs/18 §6.4 / R1）：接收人 / 处理人 / 创建人 / 负责人 / 协作者 五者并集。

    **所有「我的待办」口径都必须用它**（工作台 KPI、`/home/overview`、`/tasks?mine=true`），
    否则会出现"卡片说 3 个待办、列表一条都没有"这类前后矛盾。
    """
    member_ids = select(TaskMember.task_id).where(TaskMember.user_id == user_id)
    return or_(
        Task.received_by == user_id,
        Task.assignee_id == user_id,
        Task.created_by == user_id,
        Task.owner_id == user_id,
        Task.reporter_user_id == user_id,
        Task.id.in_(member_ids),
    )


def my_active_tasks_clause(user_id: int):
    """「我的待办」= 我的任务 ∧ 未闭环（`TASK_STATUS_ACTIVE`）。

    工作台 KPI 的 `my_open_tasks` 用它计算；列表页 `/tasks?mine=true&status=<未闭环>` 必须得到同一个数字。
    注意不要用 `owner_id = 我` 单独判断——运维任务普遍没有 `owner_id`（责任人记在 `received_by`），
    过去工作台按 `owner_id` 统计，导致管理员/处理人的待办恒为 0。
    """
    from app.modules.task.models import TASK_STATUS_ACTIVE

    return and_(Task.status.in_(TASK_STATUS_ACTIVE), my_tasks_clause(user_id))


# ====================================================================== 人员归属口径（docs/24 §3，C 口径）
# 背景（2026-12-12 实测）：一条任务上挂着 6 个「人」的字段，含义各不相同，但历史上
# 各处统计各挑一个用，导致同一份数据在不同页面出现不同数字：
#   - `datasets._ds_rank_tasks` 用 `owner_id` → 运维任务的 owner 恒等于建单人，**干活的人全被漏掉**；
#   - `dashboard.service._team_load` 「未闭环」三列 OR、「超期」只按 `received_by` → 出现「超期 > 未闭环」；
#   - `report.service._scope_clause_for_tasks` 用 `owner_id` → 给组员出的周报里没有他干的活。
#
# 因此这里定义**唯一口径**（C 口径），供看板 / 人员负载 / 报告共用：
#   **承办人（host）**：实际干活的人 —— 未取消步骤的实施人；没有步骤时退化为 `assignee_id`。
#   **决策人（decider）**：负责推进/拍板的人 —— `received_by`，未接收时退化为 `created_by`。
#   **无主（orphan）**：两个口径都算不出人的单 —— 待接收（没人接）+ 已接收但没拆步骤。
#
# ⚠️ **禁止再在别处另写一份「谁在做这个任务」**：那正是上面三个 bug 的成因。

#: 承办人角色码（用于 `task_person_clause(role=...)`）
PERSON_ROLE_HOST = "host"
PERSON_ROLE_DECIDER = "decider"
PERSON_ROLES = (PERSON_ROLE_HOST, PERSON_ROLE_DECIDER)


def hosting_subtask_clause(user_id: int):
    """该用户**作为承办人**承担的子任务条件：未取消 + 不是本人没分到的。

    - `assignee_ids`（JSON 多实施人）是权威字段；`assignee_id` 只是首个实施人的兼容列。
    - 已取消（`canceled`）的步骤**不算**：那件事不做了，算进去会让"在我身上但没活"的假象。
    - 已完成（`done`）的步骤**仍然算**：人还挂在这张单上推进，只是不欠活了
      （看板用 `step_done` 标记区分，见 `task_board._host_detail`）。
    """
    from app.modules.task.models import SUBTASK_STATUS_CANCELED, TaskSubtask

    return and_(
        TaskSubtask.status != SUBTASK_STATUS_CANCELED,
        or_(TaskSubtask.assignee_id == int(user_id), _json_has_int(TaskSubtask.assignee_ids, user_id)),
    )


def _json_has_int(column, value: int):
    """`JSON` 列里是否包含整数 `value`（MySQL / SQLite 都可用的宽松匹配）。

    为什么不用 `JSON_CONTAINS`：SQLite 单测不支持；用 `LIKE '%\"id\"%'` 在 id 是 10 与 100
    时不会误判（数字两侧有引号），但 10 会命中 101 —— 所以前缀加 `"`、后缀不加，
    再用 `,` / `]` 兜住右边界。这是**只读统计**用，不进写路径。
    """
    from sqlalchemy import cast, String

    text = cast(column, String)
    return text.like(f'%"{int(value)}"%')


def task_decider_expr():
    """决策人表达式：`received_by` 优先，未接收退回 `created_by`。

    ⚠️ 与 `flow._may_confirm` 的兜底口径一致（`received_by` 为空时创建人可确认），
    不要改成「只认 received_by」——否则代录待认领的单会整批消失。
    """
    return func.coalesce(Task.received_by, Task.created_by)


def task_host_clause(db: Session, user_id: int):
    """该用户**作为承办人**的任务条件（C 口径的 SQL 形态）。

    两条并集：
    1. 他在某个**未取消步骤**里是实施人；
    2. 任务**没有任何有效步骤**（全被取消 = 视同没有）且 `assignee_id` 是他 —— 整单派发的兜底。
    """
    from app.modules.task.models import SUBTASK_STATUS_CANCELED, TaskSubtask

    has_live_step = (
        select(TaskSubtask.task_id)
        .where(TaskSubtask.task_id == Task.id, TaskSubtask.status != SUBTASK_STATUS_CANCELED)
        .exists()
    )
    his_step = select(TaskSubtask.task_id).where(hosting_subtask_clause(user_id))
    return or_(
        Task.id.in_(his_step),
        and_(Task.assignee_id == int(user_id), ~has_live_step),
    )


def task_decider_clause(user_id: int):
    """该用户作为**决策人**的任务条件（`received_by` → `created_by` 兜底）。"""
    return task_decider_expr() == int(user_id)


def task_person_clause(db: Session, user_id: int, role: str = PERSON_ROLE_HOST):
    """统一入口：按角色取「这个人的任务」条件。

    `role="host"` → 承办人（谁在干活）；`role="decider"` → 决策人（谁负责推进）。
    """
    if role == PERSON_ROLE_DECIDER:
        return task_decider_clause(user_id)
    if role == PERSON_ROLE_HOST:
        return task_host_clause(db, user_id)
    raise validation_error(f"未知的人员角色：{role}（可选 host / decider）")


def hosted_task_ids(db: Session, user_id: int) -> list[int]:
    """某人为承办人的任务 id 列表（小规模场景用；大批量统计请用 `task_host_clause` 做子查询）。"""
    return list(db.execute(select(Task.id).where(task_host_clause(db, user_id))).scalars().all())


def host_user_ids_of(db: Session, task_ids: list[int]) -> dict[int, list[int]]:
    """批量取「一批任务的承办人名单」`{task_id: [user_id, ...]}`（**禁止 N+1**）。

    与 `task_host_clause` 同口径：先算每个人的步骤实施人并集，再对「没有有效步骤」的任务
    补上 `assignee_id`。看板 / 人员负载 / 列表页都调它，保证数字一致。
    """
    from app.modules.task.models import SUBTASK_STATUS_CANCELED, TaskSubtask

    if not task_ids:
        return {}
    ids = [int(t) for t in task_ids]
    rows = db.execute(
        select(TaskSubtask.task_id, TaskSubtask.assignee_id, TaskSubtask.assignee_ids).where(
            TaskSubtask.task_id.in_(ids), TaskSubtask.status != SUBTASK_STATUS_CANCELED
        )
    ).all()
    out: dict[int, list[int]] = {tid: [] for tid in ids}
    for task_id, single, multi in rows:
        got = [int(i) for i in (multi or []) if i] or ([int(single)] if single else [])
        bucket = out.setdefault(int(task_id), [])
        for u in got:
            if u not in bucket:
                bucket.append(u)
    # 没有有效步骤的单：退化为 assignee_id（整单派发 / 单步骤删除后）
    fallback = db.execute(select(Task.id, Task.assignee_id).where(Task.id.in_(ids))).all()
    for tid, assignee in fallback:
        if not out.get(int(tid)) and assignee:
            out[int(tid)] = [int(assignee)]
    return out


def can_view(row: Task, db: Session, user: CurrentUser, member_ids: set[int] | None = None) -> bool:
    if user.is_admin or user.data_scope == SCOPE_ALL:
        return True
    if user.data_scope == SCOPE_TEAM:
        ids = set(team_user_ids(db, user) or [user.id])
    else:
        ids = {user.id}
    if row.owner_id in ids or row.created_by in ids:
        return True
    if getattr(row, "received_by", None) in ids or getattr(row, "assignee_id", None) in ids:
        return True
    if member_ids is None:
        member_ids = set(db.execute(select(TaskMember.user_id).where(TaskMember.task_id == row.id)).scalars().all())
    return bool(member_ids & ids)


def member_ids_of(db: Session, task_id: int) -> set[int]:
    return set(db.execute(select(TaskMember.user_id).where(TaskMember.task_id == task_id)).scalars().all())


def get_task_or_404(db: Session, task_id: int, user: CurrentUser, *, require_view: bool = True) -> Task:
    row = db.get(Task, task_id)
    if row is None:
        raise not_found("任务")
    if require_view and not can_view(row, db, user):
        raise not_found("任务")
    return row


# ====================================================================== 序列化
def _category_map(db: Session, category_ids: Iterable[int | None]) -> dict[int, dict[str, Any]]:
    """**一次**批量取任务分类信息（docs/22 §4.4 / §4.5.3「禁止 N+1」）。

    列表页一屏 20 条任务如果逐行 `db.get(TaskCategory, ...)` 就是 20 条 SQL；
    这里一次 `SELECT ... WHERE id IN (...)` 取回，`serialize_brief` 只查字典。

    返回 `{category_id: {category_id, category_code, category_name, category_type, category_path, category_enabled}}`。

    **停用分类照常返回**（`category_enabled=false`）：存量任务必须能显示自己的分类，
    前端据 `enabled` 只做灰显、不隐藏（§4.5.3）。
    找不到的分类（历史脏数据 / 分类被物理删掉）**不抛错**，返回空字典由调用方给 None。
    """
    ids = {int(i) for i in category_ids if i}
    if not ids:
        return {}
    try:
        rows = db.execute(
            select(
                TaskCategory.id,
                TaskCategory.code,
                TaskCategory.name,
                TaskCategory.task_type,
                TaskCategory.enabled,
            ).where(TaskCategory.id.in_(list(ids)))
        ).all()
    except Exception as exc:  # noqa: BLE001 - 分类表缺失（老库未迁移）不应让列表 500
        logger.warning("批量读取任务分类失败：%s", exc)
        return {}
    out: dict[int, dict[str, Any]] = {}
    for cid, code, name, task_type, enabled in rows:
        item = {"id": int(cid), "code": code or "", "name": name or "", "task_type": task_type or TASK_TYPE_OPS}
        out[int(cid)] = {
            "category_id": int(cid),
            "category_code": code or "",
            "category_name": name or "",
            "category_type": task_type or TASK_TYPE_OPS,
            "category_path": cat.category_path(item),
            "category_enabled": bool(enabled),
        }
    return out


def serialize_brief(
    db: Session,
    row: Task,
    *,
    name_map: dict[int, str] | None = None,
    members: dict[int, list[dict]] | None = None,
    progress_stats: dict[int, dict[str, Any]] | None = None,
    last_progress: dict[int, dict[str, Any]] | None = None,
    category_map: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    # 注意要把 **接收人 / 处理人** 也算进名字映射：详情页「责任人」「实施人」靠它显示，
    # 漏了会出现"派发后实施人显示为空"（只解析 owner_id/created_by 是不够的）
    names = (
        name_map
        if name_map is not None
        else user_name_map(
            db,
            [
                row.owner_id,
                row.created_by,
                getattr(row, "received_by", None),
                getattr(row, "assignee_id", None),
                getattr(row, "suspended_by", None),
            ],
        )
    )
    if members is not None:
        member_list = members.get(row.id, [])
    else:
        member_list = _member_list(db, [row.id]).get(row.id, [])
    # 任务分类（docs/22 §4.4）：列表页由 `list_tasks` 一次批量查好传进来；
    # 单独序列化（详情/分享/单条）时这里补一次，保证任何入口都返回同样的 5 个字段。
    if category_map is None:
        category_map = _category_map(db, [getattr(row, "category_id", None)])
    category_info = category_map.get(int(getattr(row, "category_id", 0) or 0)) or {}
    return {
        "id": row.id,
        "task_no": row.task_no,
        "title": row.title,
        "status": row.status,
        "priority": row.priority,
        # 旧 `category`（incident/inspect/optimize/special 4 值）已在迁移 0013 删除，
        # 统一换成 5 个 `category_*` 字段；`template_code` 降级为审计快照（§3.3）
        "category_id": category_info.get("category_id", getattr(row, "category_id", None)),
        "category_code": category_info.get("category_code"),
        "category_name": category_info.get("category_name"),
        "category_type": category_info.get("category_type"),
        "category_path": category_info.get("category_path"),
        "category_enabled": category_info.get("category_enabled"),
        "template_code": row.template_code,
        "resource_id": row.resource_id,
        "project_id": row.project_id,
        "source": row.source,
        "task_type": getattr(row, "task_type", None) or TASK_TYPE_OPS,
        "owner_id": row.owner_id,
        "owner_name": names.get(row.owner_id) if names else None,
        # 置顶（用户维度）：前端据此显示"置顶/取消置顶"按钮与列表里的钉标
        "pinned": getattr(row, "pinned_at", None) is not None,
        "pinned_at": as_iso(getattr(row, "pinned_at", None)),
        "pinned_by": getattr(row, "pinned_by", None),
        "created_by": row.created_by,
        "created_by_name": names.get(row.created_by) if names else None,
        "reporter": _reporter_dict(row),
        "received_by": getattr(row, "received_by", None),
        "received_by_name": (names or {}).get(getattr(row, "received_by", None)),
        "assignee_id": getattr(row, "assignee_id", None),
        "assignee_name": (names or {}).get(getattr(row, "assignee_id", None)),
        "rejected_count": int(getattr(row, "rejected_count", 0) or 0),
        # 总体进度（docs/19 v1.1）：列表页由 list_tasks 批量传入子任务完成度
        # ⚠️ 字段名必须是 progress_info：`progress` 已是「处理记录时间线」的既有字段
        # docs/21 §3.6.1：统一走 progress_of_task()，专项任务按 6 态映射而非恒为 0
        "progress_info": progress_of_task(row, (progress_stats or {}).get(row.id)),
        # 有无实施步骤（需求 v2.4）：决定「派发」按钮是否显示 ——
        # 有子任务时实施人由步骤指派决定，主线不再允许整单派发（避免双重派发）。
        # 列表页由 list_tasks 批量传入（`_subtask_stats_map` 的 `total`），不要逐行查。
        # 注意 `total` 只算**未取消**的步骤：全部取消 = 视同没有子任务，可整单派发。
        "has_subtasks": bool(((progress_stats or {}).get(row.id) or {}).get("total", 0)),
        # 最近进展（v1.4）：列表列 + 悬停详情
        "last_progress": (last_progress or {}).get(row.id),
        "members": member_list,
        "due_at": as_iso(row.due_at),
        "resolved_at": as_iso(row.resolved_at),
        "closed_at": as_iso(row.closed_at),
        # 挂起 / 停止（第 13 轮）：列表要显示「挂起」徽标与挂起时间，详情要显示挂起人与原因
        "suspended": row.status == TASK_STATUS_SUSPENDED,
        "suspended_at": as_iso(getattr(row, "suspended_at", None)),
        "suspended_by": getattr(row, "suspended_by", None),
        "suspended_by_name": (names or {}).get(getattr(row, "suspended_by", None)),
        "resume_status": getattr(row, "resume_status", None),
        "stop_reason": getattr(row, "stop_reason", None),
        # 三方任务系统（docs/34）：列表徽标/筛选用（不触发额外查询）
        "tms_task_id": getattr(row, "tms_task_id", None),
        "tms_sync_state": getattr(row, "tms_sync_state", "") or "",
        "tms_status": getattr(row, "tms_status", None),
        "tms_progress_percent": getattr(row, "tms_progress_percent", None),
        "tms_origin": getattr(row, "tms_origin", "") or "",
        "tms_sync_error": getattr(row, "tms_sync_error", None),
        "ai_generated": bool(row.ai_generated),
        "updated_at": as_iso(row.updated_at),
        "created_at": as_iso(row.created_at),
    }


def _member_list(db: Session, task_ids: list[int]) -> dict[int, list[dict]]:
    if not task_ids:
        return {}
    rows = db.execute(select(TaskMember.task_id, TaskMember.user_id, TaskMember.role).where(TaskMember.task_id.in_(task_ids))).all()
    names = user_name_map(db, [r[1] for r in rows])
    out: dict[int, list[dict]] = {}
    for task_id, user_id, role in rows:
        out.setdefault(task_id, []).append({"id": user_id, "user_id": user_id, "name": names.get(user_id) or f"#{user_id}", "role": role})
    return out


def _resource_names(db: Session, ids: Iterable[int | None]) -> dict[int, str]:
    rid = {int(i) for i in ids if i}
    if not rid:
        return {}
    try:
        from app.modules.resource.models import Resource
    except ImportError:  # pragma: no cover
        return {}
    try:
        rows = db.execute(
            select(Resource.id, Resource.schema_name, Resource.object_name, Resource.display_name).where(Resource.id.in_(list(rid)))
        ).all()
    except Exception:  # noqa: BLE001
        return {}
    return {r[0]: (r[3] or f"{r[1] + '.' if r[1] else ''}{r[2]}") for r in rows}


# ------------------------------------------------------------------ 提出人历史候选（建单复用）
def reporter_history(
    db: Session,
    user: CurrentUser | None = None,
    *,
    keyword: str | None = None,
    limit: int = 20,
    scope: str = "mine",
) -> list[dict[str, Any]]:
    """建单时「提出人」的历史候选（第 11 轮）：按 `reporter_name` 聚合**最近用过**的反馈人。

    产品口径（用户原话）：「任务的提出人优化，加载之前任务填过的反馈人，可以选可以填」——
    支持自由输入，但把历史填过的名字列成下拉候选，减少每次重新敲字。

    - 聚合键是 `reporter_name`（三方人员没有 `reporter_user_id`，只能按姓名去重）；
    - 同一姓名取**最新一次**的 `reporter_org` / `reporter_contact` / `reporter_user_id` 作为推荐值，
      这样选了「张伟（交易组）」之后联系方式也能一起带出来；
    - `scope=mine`（默认）：只统计当前用户**创建过**的任务（提出人通常就是自己团队对接的人）；
      `scope=all`：全量历史（需要能看全部任务的 `data_scope`，由路由层用 `can_see_all_tasks` 把闸）；
    - `keyword` 关键字过滤（姓名/所属/联系方式 模糊），供 `el-select` 的 `remote` 搜索用；
    - **永不抛异常**：历史候选只是辅助，挂了也不该阻止建单（返回空列表）。
    """
    try:
        name_col = func.coalesce(Task.reporter_name, "")
        stmt = (
            select(
                name_col.label("name"),
                func.max(Task.id).label("last_id"),
                func.count().label("times"),
            )
            .where(name_col != "")
            .group_by(name_col)
        )
        if scope != "all" and user is not None:
            stmt = stmt.where(Task.created_by == int(user.id))
        kw = (keyword or "").strip()
        if kw:
            like = f"%{kw}%"
            conds = [Task.reporter_name.like(like), Task.reporter_org.like(like), Task.reporter_contact.like(like)]
            if kw.isdigit():
                conds.append(Task.reporter_user_id == int(kw))
            stmt = stmt.where(or_(*conds))
        # 最近的在前：按"该姓名最近一次出现的任务 id"倒序，次数作为第二排序
        stmt = stmt.order_by(func.max(Task.id).desc()).limit(min(max(int(limit or 20), 1), 100))
        rows = db.execute(stmt).all()
        if not rows:
            return []
        last_ids = [int(r[1]) for r in rows if r[1]]
        latest: dict[int, Task] = {}
        if last_ids:
            for row in db.execute(select(Task).where(Task.id.in_(last_ids))).scalars().all():
                latest[int(row.id)] = row
        out: list[dict[str, Any]] = []
        for name, last_id, times in rows:
            src = latest.get(int(last_id or 0))
            if src is None:
                continue
            out.append(
                {
                    "name": name,
                    "org": getattr(src, "reporter_org", None),
                    "contact": getattr(src, "reporter_contact", None),
                    "user_id": getattr(src, "reporter_user_id", None),
                    "times": int(times or 0),
                    "last_used_at": as_iso(getattr(src, "created_at", None)),
                    "last_task_id": int(last_id or 0),
                }
            )
        return out
    except Exception as exc:  # noqa: BLE001 - 候选只是辅助，绝不阻塞建单
        logger.warning("提出人历史候选查询失败：%s", type(exc).__name__)
        return []


def _reporter_dict(row: Task) -> dict[str, Any]:
    """反馈人结构化对象（docs/18 §4.6）：三方人员无 reporter_user_id，仍可完整使用。"""
    return {
        "name": getattr(row, "reporter_name", "") or "",
        "org": getattr(row, "reporter_org", None),
        "contact": getattr(row, "reporter_contact", None),
        "user_id": getattr(row, "reporter_user_id", None),
        "is_internal": bool(getattr(row, "reporter_user_id", None)),
    }


def serialize_detail(db: Session, row: Task, user: CurrentUser | None = None) -> dict[str, Any]:
    base = serialize_brief(db, row)
    base.update(
        {
            "submitted_at": as_iso(getattr(row, "submitted_at", None)),
            "confirmed_by": getattr(row, "confirmed_by", None),
            "confirmed_at": as_iso(getattr(row, "confirmed_at", None)),
            "assigned_at": as_iso(getattr(row, "assigned_at", None)),
            "received_at": as_iso(getattr(row, "received_at", None)),
            "reminder_sent_at": as_iso(getattr(row, "reminder_sent_at", None)),
            "content_md": row.content_md or "",
            "content_version": row.content_version,
            "ai_model": row.ai_model,
            "risk_level": row.risk_level,
            "resource_name": _resource_names(db, [row.resource_id]).get(row.resource_id) if row.resource_id else None,
            "alerts": _task_alerts(db, row.id),
            "activity": list_activity(db, row.id, limit=20)["items"],
            "edit_lock": lock_state(db, row.id),
            "comments_count": int(
                db.execute(select(func.count()).select_from(TaskComment).where(TaskComment.task_id == row.id)).scalar() or 0
            ),
            "shares_count": int(
                db.execute(
                    select(func.count()).select_from(TaskShare).where(TaskShare.task_id == row.id, TaskShare.revoked_at.is_(None))
                ).scalar()
                or 0
            ),
            "flow": build_flow(db, row),
            "progress": list_progress(db, row.id),
            "screenshots": _task_screenshots(db, row),
            "subtasks": _subtask_summary(db, row),
            # 协作与责任人（第 13 轮需求 2）：协作者**显示到详情**且可编辑。
            # `members`（brief 里那份扁平列表）保留给列表页头像，这里给详情页的完整结构。
            "members_detail": member_overview(db, row, user),
            # 挂起 / 停止的可操作性（第 13 轮）：**后端算好**，前端只按 allowed 显隐按钮，
            # 与 `flow_suspend / flow_resume / flow_stop` 的资格判定同一函数（不会表里不一）。
            "actions": task_action_capability(db, row, user),
            # AI 评审问题描述（docs/19 §3.7.1）：是否可评审由后端判定，前端不自行猜
            "review": _problem_review(db, row, user),
            # 变更分类的可用性（docs/22 §4.6 / §5.4）：**判定全在后端**，前端只按它显隐按钮，
            # 不自行推断「单向规则」——否则前后端各写一份口径必然漂移。
            "can_change_category": can_change_category_flag(db, row, user),
            # 催办状态（第 18 轮）：是否负责人 / 现在能否催办 / 今日是否已催办（每任务每天 1 次，手动与系统自动共用）
            "urge": _urge_brief(db, row, user),
        }
    )
    # 三方任务系统（docs/34）：判定全在后端（同 urge 口径），前端只显隐
    try:
        from app.modules.task import tms_hooks as _tms_hooks

        base["tms"] = _tms_hooks.tms_brief(db, row, user)
    except Exception as exc:  # noqa: BLE001 - 绝不弄挂详情
        logger.warning("组装 tms 状态块失败（task=%s）：%s", getattr(row, "id", None), exc)
        base["tms"] = {"enabled": False, "linked": False, "can_push": False, "can_push_reason": "状态读取失败"}
    # 详情用精确进度（带子任务完成度），覆盖 brief 里按状态粗算的值
    sub_summary = base.get("subtasks") or {}
    base["progress_info"] = progress_of_task(row, sub_summary.get("stats"))
    # 有无实施步骤（需求 v2.4）：详情页据此隐藏「派发」按钮并提示去步骤里指派。
    # 详情页是单条查询，直接用已算好的 subtasks 汇总，不额外查库。
    base["has_subtasks"] = bool((sub_summary.get("stats") or {}).get("total", 0))
    return base


def _urge_brief(db: Session, row: Task, user: CurrentUser | None) -> dict[str, Any]:
    """详情页 `urge` 状态块；读取失败降级成「不可催办」，绝不让详情接口 500。"""
    try:
        from app.modules.task import urge as urge_service

        return urge_service.urge_brief(db, row, user)
    except Exception as exc:  # noqa: BLE001
        logger.debug("urge brief failed: %s", exc)
        return {"is_responsible": False, "allowed": False, "reason": "催办状态读取失败", "today": None, "recipient_count": 0}


def _problem_review(db: Session, row: Task, user: CurrentUser | None) -> dict[str, Any]:
    """详情页 `review` 块（失败一律降级成"不可评审"，绝不让详情接口 500）。"""
    try:
        from app.modules.task import problem_review as review_service

        return review_service.review_brief(db, row, user)
    except Exception as exc:  # noqa: BLE001
        logger.debug("problem review brief failed: %s", exc)
        return {"status": "none", "can_review": False, "can_review_reason": "评审状态读取失败", "session": None, "max_turns": 6}


def can_change_category_flag(db: Session, row: Task, user: CurrentUser | None) -> dict[str, Any]:
    """详情页「变更分类」按钮的可用性（**后端算，前端只渲染**）。

    返回 `{allowed, reason}`：

    | 场景 | allowed | reason |
    |---|---|---|
    | 已关闭 | false | 已关闭的任务不能变更分类 |
    | 无编辑权限 | false | 仅任务成员可变更分类 |
    | 其余 | true | "" |

    ⚠️ v1.17：**不再有按任务类型的方向限制**。旧口径禁止「专项 → 运维」（挂在专项下 / 已进过 7 态），
    两类任务流程统一后这些限制全部取消——必须与 `change_task_category()` 的实际放行规则保持一致，
    否则会出现"按钮置灰但接口其实允许"（或反之）的表里不一。

    权限口径与 `_assert_can_edit` 一致（创建人/接收人/负责人/协作者/管理员），
    这里**不抛错**、只返回判定；真正执行时 `change_task_category()` 会再校验一遍。
    """
    if str(getattr(row, "status", "")) == TASK_STATUS_CLOSED:
        return {"allowed": False, "reason": "已关闭的任务不能变更分类"}
    if user is not None:
        try:
            _assert_can_edit(db, row, user)
        except AppError:
            return {"allowed": False, "reason": "只有任务成员（创建人/接收人/负责人/协作者）可以变更分类"}
    return {"allowed": True, "reason": ""}


# ====================================================================== 停止 / 挂起 / 恢复的资格判定（第 13 轮）
# **唯一口径**：详情页 `actions`（前端按钮显隐）与 `flow.flow_stop/flow_suspend/flow_resume`
# （真正执行）都调用下面三个函数，绝不在两处各写一份判定，否则必然出现
# "按钮能点但 403"（或"该点却灰掉"）。判定是**双闸门**的第二道：
# 第一道是路由层的 `require_action()`（角色有没有这个操作码），这里判"这个人对这张单能不能做"。
def _actor_id_of(user: CurrentUser | None) -> int | None:
    try:
        return int(user.id) if user is not None else None  # type: ignore[union-attr]
    except (TypeError, ValueError):  # pragma: no cover - 防御
        return None


def can_stop_task(db: Session, row: Task, user: CurrentUser | None) -> tuple[bool, str]:
    """能否「停止任务」：**责任人（接收人）或创建人**可直接关闭，组长/管理员兜底（第 13 轮需求 4）。

    返回 `(allowed, reason)`，reason 是给用户看的中文原因（allowed=True 时为空串）。

    口径细节：
    - **已关闭**不能再停止（闭环了，要重开请用「重新打开」）；
    - 未被接收的单（`received_by` 为空）由**创建人**兜底——否则代录的误报单没人能停；
    - `task:edit`（组长）可代停止：责任人休假时总得有人能收拾；
    - **处理人（assignee）不在其中**：停止等于放弃这件事，责任归属仍是责任人/提出人。
    """
    if row.status == TASK_STATUS_CLOSED:
        return False, "任务已关闭，如需继续请使用「重新打开」"
    uid = _actor_id_of(user)
    if uid is None:
        return False, "未登录"
    if user is not None and user.is_admin:
        return True, ""
    if (row.received_by is not None and int(row.received_by) == uid) or (
        row.created_by is not None and int(row.created_by) == uid
    ):
        return True, ""
    if user is not None and user.has("task:edit"):
        # 组长（TEAM 数据范围且是这张单的相关人）可代停止，与 flow._can_manage 同口径
        from app.modules.task import flow as flow_service

        if flow_service._can_manage(db, user, row):  # noqa: SLF001 - 资格判定复用同一实现
            return True, ""
    return False, "仅责任人（接收人）、创建人、组长或管理员可停止任务"


def can_suspend_task(db: Session, row: Task, user: CurrentUser | None) -> tuple[bool, str]:
    """能否「挂起」：**责任人可挂起**，创建人/组长/管理员兜底（第 13 轮需求 5）。

    为什么创建人也能挂起：需求原文是「责任人可以挂起任务」，但实际场景里提出人常常
    先发现"这事得等外部条件"（等上游重跑、等厂商回复），等他找责任人转达反而误事；
    且挂起是**可逆**动作（恢复即可），风险远低于停止，所以放开给创建人。
    - 已关闭 / 待确认（resolved）不能挂起：前者已闭环，后者活已干完只剩确认；
    - 已经挂起时不再提示"可挂起"（`allowed=False`，改用「恢复」）。
    """
    if row.status == TASK_STATUS_SUSPENDED:
        return False, "任务已挂起，如需继续请点「恢复」"
    if row.status == TASK_STATUS_CLOSED:
        return False, "任务已关闭，不能挂起"
    if row.status == TASK_STATUS_RESOLVED:
        return False, "任务已提交处理结果、等待确认，不能挂起"
    uid = _actor_id_of(user)
    if uid is None:
        return False, "未登录"
    if user is not None and user.is_admin:
        return True, ""
    if (row.received_by is not None and int(row.received_by) == uid) or (
        row.created_by is not None and int(row.created_by) == uid
    ):
        return True, ""
    if user is not None and user.has("task:edit"):
        from app.modules.task import flow as flow_service

        if flow_service._can_manage(db, user, row):  # noqa: SLF001
            return True, ""
    return False, "仅责任人（接收人）、创建人、组长或管理员可挂起任务"


def can_resume_task(db: Session, row: Task, user: CurrentUser | None) -> tuple[bool, str]:
    """能否「恢复」：只有挂起中的任务可恢复；资格与挂起同口径（能挂就能恢复）。"""
    if row.status != TASK_STATUS_SUSPENDED:
        return False, "任务未挂起"
    uid = _actor_id_of(user)
    if uid is None:
        return False, "未登录"
    if user is not None and user.is_admin:
        return True, ""
    if (row.received_by is not None and int(row.received_by) == uid) or (
        row.created_by is not None and int(row.created_by) == uid
    ):
        return True, ""
    if user is not None and user.has("task:edit"):
        from app.modules.task import flow as flow_service

        if flow_service._can_manage(db, user, row):  # noqa: SLF001
            return True, ""
    return False, "仅责任人（接收人）、创建人、组长或管理员可恢复任务"


def task_action_capability(db: Session, row: Task, user: CurrentUser | None) -> dict[str, Any]:
    """详情页 `actions` 块：停止 / 挂起 / 恢复的可用性（**后端算，前端只按它显隐**）。

    返回：
        {
          "stop":   {"allowed": true,  "reason": ""},
          "suspend":{"allowed": false, "reason": "任务已挂起，如需继续请点「恢复」"},
          "resume": {"allowed": true,  "reason": ""},
        }
    """
    def _one(fn) -> dict[str, Any]:
        try:
            allowed, reason = fn(db, row, user)
        except Exception as exc:  # noqa: BLE001 - 判定失败按"不可用"处理，绝不让详情 500
            logger.debug("task action capability failed: %s", exc)
            return {"allowed": False, "reason": "当前不可用"}
        return {"allowed": bool(allowed), "reason": reason}

    return {
        "stop": _one(can_stop_task),
        "suspend": _one(can_suspend_task),
        "resume": _one(can_resume_task),
    }


def _task_alerts(db: Session, task_id: int) -> list[dict[str, Any]]:
    pairs = db.execute(select(TaskAlert.alert_id).where(TaskAlert.task_id == task_id)).scalars().all()
    if not pairs:
        return []
    try:
        from app.modules.alert.models import Alert
    except ImportError:  # pragma: no cover
        return [{"id": aid, "alert_no": None, "title": None, "status": None, "severity": None} for aid in pairs]
    try:
        rows = db.execute(select(Alert).where(Alert.id.in_(list(pairs)))).scalars().all()
    except Exception:  # noqa: BLE001 - alert 表不存在
        return [{"id": aid, "alert_no": None, "title": None, "status": None, "severity": None} for aid in pairs]
    return [
        {
            "id": a.id,
            "alert_no": getattr(a, "alert_no", None),
            "title": getattr(a, "title", None),
            "status": getattr(a, "status", None),
            "severity": getattr(a, "severity", None),
            "category": getattr(a, "category", None),
            "resource_id": getattr(a, "resource_id", None),
            "first_fired_at": as_iso(getattr(a, "first_fired_at", None)),
        }
        for a in rows
    ]


# ====================================================================== 处理记录与流程图（docs/18 §5 / §13.3）
def list_progress(db: Session, task_id: int) -> list[dict[str, Any]]:
    """节点处理记录时间线（按时间正序）。

    **附件必须带元信息**（第 12 轮）：每条记录除了 `file_ids`，还返回 `files[]`
    （`id/name/size/is_image/mime/download_url`）。历史实现只给 `file_ids`，前端只能
    逐个再请求 `GET /files/{id}/meta`（N 条记录 × M 个附件 = N×M 个请求，且任一个失败整块渲染异常），
    而且拿不到文件名时界面上只剩 `附件 #123`。这里一次性 join 出来，前端直接渲染
    「图片预览 / 文件下载」，**处理记录里的附件（含子任务里上传的）都能预览与下载**。
    """
    try:
        rows = (
            db.execute(
                select(TaskProgress).where(TaskProgress.task_id == task_id).order_by(TaskProgress.created_at.asc(), TaskProgress.id.asc())
            )
            .scalars()
            .all()
        )
    except Exception:  # noqa: BLE001 - 表不存在时退化为空
        return []
    names = user_name_map(db, [r.actor_id for r in rows])
    # 一次性把整条时间线上出现过的附件都查出来（同一个附件可被多条记录引用）
    meta = _progress_file_meta(db, [fid for r in rows for fid in (r.file_ids or [])])
    out: list[dict[str, Any]] = []
    for r in rows:
        file_ids = [int(f) for f in (r.file_ids or []) if f]
        out.append(
            {
                "id": r.id,
                "action": r.action,
                "action_label": ACTION_LABELS.get(r.action, r.action),
                "actor_id": r.actor_id,
                "actor_name": names.get(r.actor_id) or f"#{r.actor_id}",
                "from_status": r.from_status,
                "to_status": r.to_status,
                "content": r.content,
                "file_ids": file_ids,
                # 附件元信息（缺失的文件自动跳过，不出现 `附件 #id` 这种空壳）
                "files": [meta[f] for f in file_ids if f in meta],
                "rejected_from": r.rejected_from,
                "source": getattr(r, "source", "local") or "local",
                "tms_author": getattr(r, "tms_author", None),
                "tms_percent": getattr(r, "tms_percent", None),
                "created_at": as_iso(r.created_at),
            }
        )
    return out


def _progress_file_meta(db: Session, file_ids: list[int | None]) -> dict[int, dict[str, Any]]:
    """处理记录附件的元信息（id → {id,name,size,is_image,mime,download_url}）。

    **永不抛异常**：文件表不可用时返回空字典，记录本身照常返回（附件退化为只有 id）。
    统一复用 `subtasks.file_brief()` 的字段口径，前端只需要一套渲染逻辑。
    """
    wanted = sorted({int(f) for f in file_ids if f})
    if not wanted:
        return {}
    try:
        from app.modules.task.subtasks import file_brief

        items = file_brief(db, wanted)
    except Exception as exc:  # noqa: BLE001 - 附件元信息缺失不能拖垮时间线
        logger.warning("处理记录附件元信息查询失败：%s", type(exc).__name__)
        return {}
    out: dict[int, dict[str, Any]] = {}
    for it in items:
        out[int(it["id"])] = {
            "id": int(it["id"]),
            "name": it.get("name") or f"#{it['id']}",
            "size": it.get("size"),
            "is_image": bool(it.get("is_image")),
            "mime": it.get("mime"),
            # 前端下载统一走 `downloadFile(id)`（要带 Bearer），这里给的是**接口路径**仅供参考
            "download_url": f"/api/v1/files/{it['id']}",
        }
    return out


def _first_progress(progress: list[dict[str, Any]], action: str) -> dict[str, Any] | None:
    for item in progress:
        if item.get("action") == action:
            return item
    return None


def _last_progress(progress: list[dict[str, Any]], action: str) -> dict[str, Any] | None:
    found = None
    for item in progress:
        if item.get("action") == action:
            found = item
    return found


def _seconds_between(start_iso: str | None, end_iso: str | None) -> int | None:
    if not start_iso:
        return None
    if end_iso is None:
        return None
    from datetime import datetime as _dt

    def _parse(v: str) -> datetime | None:
        try:
            return _dt.fromisoformat(str(v).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None

    a, b = _parse(start_iso), _parse(end_iso)
    if a is None or b is None:
        return None
    return max(int((b - a).total_seconds()), 0)


def build_flow(db: Session, row: Task) -> dict[str, Any]:
    """流程图数据（docs/18 §5.4）：**所有判定由后端算好，前端只渲染**。

    6 帧：提出 / 接收 / 派发 / 处理 / 确认 / 关闭；「谁创建谁负责」时 ①与② 合并为同一帧（§5.2.1）。
    """
    from app.core.timeutil import to_local

    now = now_utc()
    progress = list_progress(db, row.id)
    names = user_name_map(db, [row.received_by, row.assignee_id, row.confirmed_by, row.created_by])
    status = row.status
    is_ops = (getattr(row, "task_type", None) or TASK_TYPE_OPS) == TASK_TYPE_OPS

    def _step(key: str, label: str, state: str, **extra: Any) -> dict[str, Any]:
        base = {
            "key": key,
            "label": label,
            "state": state,  # done / current / pending / skipped
            "actor_id": None,
            "actor_name": None,
            "actor_org": None,
            "at": None,
            "duration_seconds": None,
            "skipped": False,
            "timeout": False,
            "detail": {},
            "records": [],
        }
        base.update(extra)
        return base

    # ---- ① 提出（反馈人不一定是系统用户，取结构化 reporter）
    reporter_name = (getattr(row, "reporter_name", "") or "").strip() or (names.get(row.created_by) if row.created_by else None)
    submit_step = _step(
        "submit",
        "提出",
        "done",
        actor_name=reporter_name or "未记录",
        actor_org=getattr(row, "reporter_org", None),
        at=as_iso(row.created_at),
        detail={"source": row.source, "created_by": row.created_by, "created_by_name": names.get(row.created_by)},
    )

    # ---- ② 接收
    merged = bool(row.received_by) and row.created_by is not None and int(row.received_by or 0) == int(row.created_by)
    receive_done = status not in (TASK_STATUS_PENDING_RECEIVE,) if is_ops else True
    receive_step = _step(
        "receive",
        "接收",
        "done" if receive_done else "current",
        actor_id=row.received_by,
        actor_name=names.get(row.received_by) if row.received_by else None,
        at=as_iso(getattr(row, "received_at", None)),
        duration_seconds=_seconds_between(as_iso(row.created_at), as_iso(getattr(row, "received_at", None))),
    )
    if merged:
        # 合并帧：标题「提出·接收」，信息不丢失（records 分别列出）
        submit_step["label"] = "提出·接收"
        submit_step["detail"]["merged_with"] = "receive"
        submit_step["records"] = [
            {"key": "submit", "label": "提出", "actor_name": reporter_name or "未记录", "actor_org": getattr(row, "reporter_org", None), "at": as_iso(row.created_at), "detail": {"source": row.source}},
            {"key": "receive", "label": "接收", "actor_name": names.get(row.received_by) or f"#{row.received_by}", "at": as_iso(getattr(row, "received_at", None)), "detail": {}},
        ]
        receive_step["skipped"] = True
        receive_step["detail"]["merged_into"] = "submit"

    # ---- ③ 派发（接收人自处理时跳过，用虚线「自处理」）
    recv_by, assignee = row.received_by, row.assignee_id
    assigned_at = getattr(row, "assigned_at", None)
    self_processing = bool(recv_by) and bool(assignee) and int(recv_by) == int(assignee)
    assign_done = status in (TASK_STATUS_ASSIGNED, TASK_STATUS_PROCESSING, TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED)
    assign_step = _step(
        "assign",
        "派发",
        "done" if assign_done else ("pending" if status in (TASK_STATUS_RECEIVED, TASK_STATUS_PENDING_RECEIVE) else "pending"),
        actor_id=recv_by,
        actor_name=names.get(recv_by) if recv_by else None,
        target_id=assignee,
        target_name=names.get(assignee) if assignee else None,
        at=as_iso(assigned_at),
        duration_seconds=_seconds_between(as_iso(getattr(row, "received_at", None)), as_iso(assigned_at)),
        detail={"self": self_processing},
    )
    if self_processing:
        assign_step["label"] = "自处理"
        assign_step["skipped"] = True
        assign_step["detail"]["self"] = True

    # ---- ④ 处理
    start_rec = _first_progress(progress, ACT_START)
    current_step_key = {
        TASK_STATUS_PENDING_RECEIVE: "receive",
        TASK_STATUS_RECEIVED: "assign",
        TASK_STATUS_ASSIGNED: "process",
        TASK_STATUS_PROCESSING: "process",
        TASK_STATUS_SUSPENDED: "process",  # 挂起：仍停在第④段，只是暂停（需求 5）
        TASK_STATUS_RESOLVED: "confirm",
        TASK_STATUS_CLOSED: "close",
    }.get(status, "process")
    if status == TASK_STATUS_PROCESSING:
        process_state = "current"
    elif status in (TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED):
        process_state = "done"
    else:
        process_state = "pending"
    overdue = bool(row.due_at) and status not in (TASK_STATUS_CLOSED,) and row.due_at < now
    proc_step = _step(
        "process",
        "处理",
        process_state,
        actor_id=assignee,
        actor_name=names.get(assignee) if assignee else None,
        at=(start_rec or {}).get("created_at") or as_iso(assigned_at),
        rejected_count=int(getattr(row, "rejected_count", 0) or 0),
        timeout=overdue,
        skipped=status == TASK_STATUS_PENDING_RECEIVE,
        detail={"records": [p for p in progress if p["action"] in (ACT_START, ACT_PROCESS, ACT_REJECT)], "due_at": as_iso(row.due_at)},
    )
    if status == TASK_STATUS_SUSPENDED:
        # 挂起帧：把「处理」标成"已挂起"（灰色，不再显示为进行中的蓝点）
        suspend_rec = _last_progress(progress, ACT_SUSPEND)
        proc_step["state"] = "suspended"
        proc_step["detail"]["suspended"] = True
        proc_step["detail"]["suspended_at"] = as_iso(getattr(row, "suspended_at", None))
        proc_step["detail"]["suspended_by_name"] = names.get(getattr(row, "suspended_by", None))
        proc_step["detail"]["suspend_record"] = suspend_rec
    if status == TASK_STATUS_PROCESSING:
        anchor_at = (start_rec or {}).get("created_at") or as_iso(assigned_at) or as_iso(getattr(row, "received_at", None))
        proc_step["duration_seconds"] = _seconds_between(anchor_at, as_iso(now))

    # ---- ⑤ 确认（含 7 天兜底提醒标记，§5.2）
    submit_rec = _last_progress(progress, ACT_SUBMIT)
    confirm_state = "done" if status == TASK_STATUS_CLOSED else ("current" if status == TASK_STATUS_RESOLVED else "pending")
    remind_days = _confirm_reminder_days(db)
    waited = _seconds_between(as_iso(getattr(row, "submitted_at", None)), as_iso(getattr(row, "confirmed_at", None)))
    if status == TASK_STATUS_RESOLVED:
        waited = _seconds_between(as_iso(getattr(row, "submitted_at", None)), as_iso(now))
    overlooked = bool(status == TASK_STATUS_RESOLVED and row.submitted_at and (now - row.submitted_at) >= timedelta(days=remind_days))
    confirm_step = _step(
        "confirm",
        "确认",
        confirm_state,
        actor_id=getattr(row, "confirmed_by", None),
        actor_name=names.get(getattr(row, "confirmed_by", None)) if getattr(row, "confirmed_by", None) else None,
        at=as_iso(getattr(row, "submitted_at", None)),
        duration_seconds=waited,
        detail={
            "reminded": bool(getattr(row, "reminder_sent_at", None)),
            "overdue_reminder": overlooked,
            "remind_days": remind_days,
            "submit_record": submit_rec,
        },
    )

    # ---- ⑥ 关闭
    close_step = _step(
        "close",
        "关闭",
        "done" if status == TASK_STATUS_CLOSED else "pending",
        at=as_iso(row.closed_at),
        duration_seconds=_seconds_between(as_iso(row.created_at), as_iso(row.closed_at)),
    )

    steps = [submit_step, receive_step, assign_step, proc_step, confirm_step, close_step]
    # 合并帧时前端按 records 渲染，隐藏被合并帧（保持 6 帧结构稳定，便于定位 index）
    current_index = next((i for i, st in enumerate(steps) if st["key"] == current_step_key), 0)
    total = None
    if status == TASK_STATUS_CLOSED:
        total = _seconds_between(as_iso(row.created_at), as_iso(row.closed_at))
    elif status in (TASK_STATUS_PROCESSING, TASK_STATUS_RESOLVED, TASK_STATUS_SUSPENDED):
        total = _seconds_between(as_iso(row.created_at), as_iso(now))
    return {
        "current_step": current_index,
        "current_step_key": current_step_key,
        "merged_receive": merged,
        "suspended": status == TASK_STATUS_SUSPENDED,
        "stop_reason": getattr(row, "stop_reason", None),
        "steps": steps,
        "total_duration_seconds": total,
        "local_now": to_local(now).isoformat(),
    }


def _confirm_reminder_days(db: Session) -> int:
    """兜底提醒阈值（docs/18 §4.8.3）：`system_config: task.confirm_reminder_days`，默认 7。"""
    try:
        from app.modules.audit.router import get_config

        raw = get_config(db, "task.confirm_reminder_days")
    except Exception:  # noqa: BLE001
        raw = None
    try:
        days = int(raw) if raw not in (None, "") else 7
    except (TypeError, ValueError):
        days = 7
    return max(days, 1)


# ====================================================================== 总体进度（docs/19 v1.1）
# 进度口径（**后端唯一真相**，前端只渲染）：
#   提出 = 0%            任务刚创建（pending_receive，还没人接）
#   接收 = 10%           已接收（received）
#   派发 = 20%           已派发（assigned）
#   处理中 = 40% 起       processing：按子任务完成度在 **40% → 80%** 之间线性插值
#                        40 + (完成率 × 40)，完成率 = done/total；无子任务固定 40%
#                        —— 拆了子任务后每完成一个都上涨，且拆分瞬间**不会倒退**
#   待确认 = 90%         resolved（处理人已提交，等接收人确认）
#   关闭 = 100%          closed
PROGRESS_BASE = {
    "pending_receive": 0,
    "received": 10,
    "assigned": 20,
    "processing": 40,
    "resolved": 90,
    "closed": 100,
}
# 处理中阶段的浮动区间：40%（0% 子任务）→ 80%（100% 子任务）
PROGRESS_PROCESSING_SPAN = 40


def compute_progress(row: Task, subtask_stats: dict[str, Any] | None = None) -> dict[str, Any]:
    """计算任务总体进度（0~100）与当前阶段名。

    - `closed` → 100；`resolved` → 90；
    - `processing` → 40 + 子任务完成率 × 40（无子任务时固定 40）；
    - `suspended` → **沿用挂起前的状态口径**（第 13 轮需求 5）。
      为什么：挂起不是流程前进，进度不该因"暂停"而倒退或跳变；
      挂起中的单显示"处理中 55%"比"0% 待接收"更符合直觉，恢复后数字也连续。
      `stage` 仍标成「已挂起」并在前端打挂起徽标，避免误读成正在推进；
    - 其余按 `PROGRESS_BASE` 取值（提出 0 / 接收 10 / 派发 20）。
    """
    status = (getattr(row, "status", "") or "").strip()
    stats = subtask_stats or {}
    total = int(stats.get("total") or 0)
    done = int(stats.get("done") or 0)

    if status == TASK_STATUS_SUSPENDED:
        # 用挂起前的状态重算一次，progress 数字保持与挂起前一致
        prev = (getattr(row, "resume_status", None) or TASK_STATUS_PROCESSING) or TASK_STATUS_PROCESSING

        class _Prev:  # 轻量代理：只给 compute_progress 读 status
            status = prev

        inner = compute_progress(_Prev(), subtask_stats)  # type: ignore[arg-type]
        return {
            "percent": inner["percent"],
            "stage": "已挂起",
            "suspended": True,
            "resume_status": prev,
            "subtask_total": inner["subtask_total"],
            "subtask_done": inner["subtask_done"],
        }

    if status == TASK_STATUS_CLOSED:
        percent, stage = 100, "已关闭"
    elif status == TASK_STATUS_RESOLVED:
        percent, stage = 90, "待确认"
    elif status == TASK_STATUS_PROCESSING:
        if total > 0:
            ratio = min(done / total, 1.0)
            # 用 Decimal 做四舍五入（内置 round 是银行家舍入，42.5 会变 42，不符合直觉）
            from decimal import ROUND_HALF_UP, Decimal

            raw = Decimal(str(PROGRESS_BASE["processing"] + ratio * PROGRESS_PROCESSING_SPAN))
            percent = int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            stage = "处理中"
        else:
            percent, stage = PROGRESS_BASE["processing"], "处理中"
        # 保护：处理中不越过待确认的 90
        percent = min(percent, 89)
    elif status == TASK_STATUS_ASSIGNED:
        percent, stage = PROGRESS_BASE["assigned"], "已派发"
    elif status == TASK_STATUS_RECEIVED:
        percent, stage = PROGRESS_BASE["received"], "已接收"
    else:  # pending_receive / 其它
        percent, stage = PROGRESS_BASE["pending_receive"], "待接收"

    return {
        "percent": percent,
        "stage": stage,
        "subtask_total": total,
        "subtask_done": done,
    }


# 专项任务（project，旧 6 态）的进度基准值（docs/21 §3.6.1）。
# 为什么单列一张表：`compute_progress()` 只认 ops 的 7 态，project 的
# draft/open/in_progress/pending 会全部落进 else 分支被算成 0/"待接收"；
# 而 `_progress_of()` 原来干脆对 project 直接返回 0。两者都错，故由
# `progress_of_task()` 按任务类型分派。**三处（列表/详情/导图）必须都走它**。
PROJECT_PROGRESS_BASE: dict[str, int] = {
    "draft": 0,
    "open": 10,
    "in_progress": 50,
    "pending": 40,  # 等待外部条件：略低于 in_progress，体现"有推进但被阻塞"
    "resolved": 90,  # 与 ops 共用语义
    "closed": 100,  # 与 ops 共用语义
}

# 专项任务状态 → 中文阶段名（与前端 utils/constants.ts 的 TASK_STATUS 口径一致，不要新造）
PROJECT_STAGE_LABELS: dict[str, str] = {
    "draft": "草稿",
    "open": "待处理",
    "in_progress": "进行中",
    "pending": "等待中",
    "resolved": "待确认",
    "closed": "已关闭",
}


def progress_of_task(row: Task, subtask_stats: dict[str, Any] | None = None) -> dict[str, Any]:
    """任务总体进度的**唯一入口**（docs/21 §3.6.1；导图 / 列表 / 详情三处同源）。

    - `ops`：委托 `compute_progress()`（7 态 + 子任务加权，行为完全不变）；
    - `project`：v1.17 起同样走 `compute_progress()`（流程已统一）。

    ⚠️ v1.17：**两类任务流程已统一**（同为 7 态闭环），因此 project 也走 `compute_progress()`，
    与 ops 完全同口径（含实施步骤加权）。原先按 `PROJECT_PROGRESS_BASE` 取固定值的分支已删除——
    那套映射只认旧 6 态，对 7 态会全部落到 0 并把 `pending_receive` 原样当 stage 显示。
    """
    return compute_progress(row, subtask_stats)


def task_in_period_clause(db: Session, start_utc: Any, end_utc: Any):
    """「本期有动作」的三路并集条件（docs/18 §16.3 / docs/21 §5.3.2）。

    满足任一即算"本期发生过工作"：
    1. **新建**：`created_at ∈ [start, end)`；
    2. **关闭**：`closed_at ∈ [start, end)`（**跨期任务也算**，否则周报出现"本周完成 0 单"）；
    3. **有处理动作**：`id IN (SELECT task_id FROM task_progress WHERE created_at ∈ [start, end))`。

    ⚠️ **报告中心与任务导图必须共用本函数**（同一口径），不要各写一份 OR 条件。
    `task_progress` 表不可用（老库未迁移）时自动退化为前两路，不抛错。
    """
    from app.modules.task.models import Task

    # 局部导入：避免 task 模块顶层依赖 dashboard（report 也从 dashboard 取 has_table）
    from app.modules.dashboard.datasets import has_table

    created_clause = and_(Task.created_at >= start_utc, Task.created_at < end_utc)
    closed_clause = and_(Task.closed_at.isnot(None), Task.closed_at >= start_utc, Task.closed_at < end_utc)
    id_clauses = [created_clause, closed_clause]
    if has_table(db, "task_progress"):
        try:
            from app.modules.task.models import TaskProgress

            progress_ids = select(TaskProgress.task_id).where(
                TaskProgress.created_at >= start_utc, TaskProgress.created_at < end_utc
            )
            id_clauses.append(Task.id.in_(progress_ids))
        except Exception:  # noqa: BLE001 - 表存在但模型不可用时退化为两维
            pass
    return or_(*id_clauses)


def _last_progress_map(db: Session, task_ids: list[int]) -> dict[int, dict[str, Any]]:
    """批量取每个任务的**最后一条处理记录**（列表「最近进展」列用，docs/19 v1.4）。

    用 `id IN (...) ORDER BY id DESC` 一次查完再按 task 分组，避免 N+1。
    """
    if not task_ids:
        return {}
    try:
        rows = (
            db.execute(
                select(TaskProgress)
                .where(TaskProgress.task_id.in_(task_ids))
                .order_by(TaskProgress.id.desc())
            )
            .scalars()
            .all()
        )
    except Exception:  # noqa: BLE001 - 表缺失时退化为空
        return {}
    out: dict[int, TaskProgress] = {}
    for r in rows:  # 已按 id 倒序，第一次见到的就是最新
        out.setdefault(int(r.task_id), r)
    names = user_name_map(db, [r.actor_id for r in out.values()])
    return {
        tid: {
            "id": r.id,
            "action": r.action,
            "action_label": ACTION_LABELS.get(r.action, r.action),
            "actor_id": r.actor_id,
            "actor_name": names.get(r.actor_id) or f"#{r.actor_id}",
            "content": r.content,
            "created_at": as_iso(r.created_at),
        }
        for tid, r in out.items()
    }


def _subtask_stats_map(db: Session, task_ids: list[int]) -> dict[int, dict[str, int]]:
    """批量取一组任务的子任务完成度，避免列表页 N+1 查询。"""
    if not task_ids:
        return {}
    try:
        from app.modules.task import subtasks as subtask_service
        from app.modules.task.models import TaskSubtask

        rows = db.execute(select(TaskSubtask.task_id, TaskSubtask.status).where(TaskSubtask.task_id.in_(task_ids))).all()
    except Exception:  # noqa: BLE001 - 表未迁移等情况退化为无子任务
        return {}
    grouped: dict[int, list[dict[str, Any]]] = {}
    for task_id, status in rows:
        grouped.setdefault(int(task_id), []).append({"status": status})
    return {tid: subtask_service.subtask_stats(items) for tid, items in grouped.items()}


def _progress_of(db: Session, row: Task) -> dict[str, Any]:
    """单个任务的进度（详情页用；列表页请用 `_subtask_stats_map` 批量算）。

    docs/21 §3.6.1：统一委托 `progress_of_task()`——专项任务不再恒为 0。
    """
    stats = _subtask_stats_map(db, [row.id]).get(row.id) or {}
    return progress_of_task(row, stats)


def _subtask_summary(db: Session, row: Task) -> dict[str, Any]:
    """实施步骤（docs/19）：详情页直接消费，失败不影响详情返回。

    ⚠️ v1.17：专项任务同样支持实施步骤（流程与运维任务统一），不再按 task_type 返回空。
    """
    try:
        from app.modules.task import subtasks as subtask_service

        return subtask_service.subtask_summary(db, row.id)
    except Exception as exc:  # noqa: BLE001 - 表未迁移等情况下退化为空
        logger.debug("subtask summary failed: %s", exc)
        return {"items": [], "stats": {"total": 0, "done": 0, "doing": 0, "todo": 0, "percent": 0}}


def _task_screenshots(db: Session, row: Task) -> list[dict[str, Any]]:
    """问题截图（建单时上传，docs/18 §13.2）：取任务关联的 file_object（非处理记录内截图）。"""
    try:
        from app.modules.file.models import FileObject
    except ImportError:  # pragma: no cover
        return []
    try:
        rows = (
            db.execute(
                select(FileObject)
                .where(FileObject.biz_type == "task", FileObject.biz_id == row.id)
                .order_by(FileObject.id.asc())
            )
            .scalars()
            .all()
        )
    except Exception:  # noqa: BLE001
        return []
    out = []
    for f in rows:
        out.append(
            {
                "id": f.id,
                "name": getattr(f, "filename", None),
                "size": getattr(f, "size", None),
                # 前端靠 is_image 决定「在线预览」还是「下载」（v1.8 附件化后必须有）
                "is_image": bool(getattr(f, "is_image", False)),
                # mime 供前端选文件类型图标（docs/19 §3.23.4）：无扩展名/扩展名不认识时按 MIME 兜底；
                # 与 progress[].files[] / subtasks[].files[] 同名字段保持一致，前端一处代码吃三处数据
                "mime": getattr(f, "mime", None),
                "url": f"/api/v1/files/{f.id}",
                "created_at": as_iso(getattr(f, "created_at", None)),
            }
        )
    return out


# ====================================================================== 问题描述（可编辑 + 附件）
MAX_PROBLEM_LEN = 20000
# 附件上限（第 14 轮统一）：**任务类附件的唯一口径 = 10 个**。
#
# 为什么统一成一个常量并收敛到 10：
# - 历史上三处不同（处理记录 5 张截图 / 问题描述 10 / 子任务 10、后端 service 又是 20），
#   前端按一个渲染、后端按另一个校验，必然"选多了才报错"；
# - 第 13 轮一度抬到 20，但产品口径回到 **10**：附件是"证据补充"不是"文件柜"，
#   单次处理记录挂 20 个文件既拖慢详情接口，也让人不看。
# - 前端 PDF/Excel 预览与大图打开在高附件数下明显变慢，10 是可接受的交互上限。
#
# **唯一事实来源是这里**：`subtasks.MAX_FILES`、`schemas.*.file_ids` 的 `max_length`、
# 前端 `constants.ts` 的 `ATTACHMENT_LIMIT.task` 都必须等于本值。改上限只改这一处 + 镜像。
# 例外：图片识别建单仍是 5 张（Vision 输入限制，不是"附件"语义）。
MAX_PROGRESS_ATTACHMENTS = 10
MAX_TASK_ATTACHMENTS = 10


def update_problem(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    content: str | None = None,
    file_ids: list[int] | None = None,
    files_provided: bool = False,
    remove_file_ids: list[int] | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """修改运维任务的「问题描述」（`task.content_md`）+ 管理附件。

    权限：**接收人 / 组长 / 管理员**（与确认完成同口径）；未被接收时创建人可改。
    每次修改都写一条 `task_progress`（action=process），保证可追溯。
    """
    from app.modules.task import flow as flow_service

    row = get_task_or_404(db, task_id, user)
    # v1.17：专项任务也走「问题描述」编辑（不再用正文编辑器），因此不再按 task_type 拒绝

    if not (user.is_admin or (row.received_by and int(row.received_by) == user.id) or (
        row.received_by is None and row.created_by and int(row.created_by) == user.id
    ) or flow_service._can_manage(db, user, row)):
        raise forbidden("仅接收人、组长或管理员可修改问题描述")

    changed: list[str] = []
    old_text = row.content_md or ""

    if content is not None:
        text = (content or "").strip()
        if len(text) > MAX_PROBLEM_LEN:
            raise validation_error(f"问题描述不能超过 {MAX_PROBLEM_LEN} 字")
        if text != old_text.strip():
            row.content_md = text
            changed.append("内容")

    # 附件：追加 / 删除
    if remove_file_ids:
        _detach_files(db, row.id, remove_file_ids)
        changed.append(f"删除附件 {len(remove_file_ids)} 个")
    if files_provided and file_ids:
        attached = _assert_files_attachable(db, file_ids)
        for fid in attached:
            _attach_file_to_task(db, fid, row.id, user.id)
        changed.append(f"新增附件 {len(attached)} 个")

    if changed:
        now = now_utc()
        row.updated_at = now
        db.add(
            TaskProgress(
                task_id=row.id,
                actor_id=user.id,
                action=ACT_PROCESS,
                from_status=row.status,
                to_status=row.status,
                content=f"【问题描述】{user.display_name} 修改了问题描述（{'、'.join(changed)}）",
                created_at=now,
            )
        )
        add_activity(db, row.id, user.id, "update", {"fields": ["problem"]})
        _audit(db, user, "task.problem_update", "task", row.id, after={"changed": changed}, ip=_client_ip_ipinfo(request))
    db.flush()
    return {
        "id": row.id,
        "content_md": row.content_md or "",
        "screenshots": _task_screenshots(db, row),
        "progress_info": _progress_of(db, row),
    }


def _detach_files(db: Session, task_id: int, file_ids: list[int]) -> None:
    """把附件从任务上摘掉（不删文件本体，避免影响其它引用）。"""
    try:
        from app.modules.file.models import FileObject
    except ImportError:  # pragma: no cover
        return
    ids = [int(f) for f in file_ids if f]
    if not ids:
        return
    rows = db.execute(select(FileObject).where(FileObject.id.in_(ids), FileObject.biz_type == "task", FileObject.biz_id == task_id)).scalars().all()
    for f in rows:
        f.biz_type = None
        f.biz_id = None
    db.flush()


# ====================================================================== 列表 / 创建
# ---------------------------------------------------------------- 排序口径（需求 v2.1）
# 任务列表的排序是**业务语义**，不能直接丢给 apply_sort 按字符串排：
# - 优先级内部码 P1 < P2 < P3（展示为 高/中/低）是自定义顺序（字符串序碰巧对，但语义脆弱、将来加 P0 就错）
# - 截止日期为空表示"未设置"，必须固定排在**最后**（否则 NULL 在 MySQL 排最前，
#   会让一堆"没设截止"的任务顶到列表头）
# - 置顶优先于一切：置顶的任务永远在最前，置顶内部再按同样的业务顺序
SORT_PRIORITY = "priority"
SORT_DUE_AT = "due_at"
SORT_UPDATED = "updated_at"
SORT_CREATED = "created_at"
#: 允许的排序键（前端下拉与后端校验同一份）
TASK_SORT_FIELDS: tuple[str, ...] = (SORT_PRIORITY, SORT_DUE_AT, SORT_UPDATED, SORT_CREATED)
#: 默认排序：先优先级、再截止日期（用户需求原文）
DEFAULT_TASK_SORT = f"{SORT_PRIORITY},{SORT_DUE_AT}"

_PRIORITY_RANK = case({p: i for i, p in enumerate(PRIORITIES)}, value=Task.priority, else_=len(PRIORITIES))


def _parse_sort_specs(sort: str | None) -> list[tuple[str, bool]]:
    """把 `"priority,-due_at"` 解析成 `[("priority", False), ("due_at", True)]`。

    只接受 `TASK_SORT_FIELDS` 里的字段（白名单），非法项静默忽略（与 apply_sort 一致）。
    返回空列表时调用方使用 `DEFAULT_TASK_SORT`。
    """
    out: list[tuple[str, bool]] = []
    for part in [p.strip() for p in (sort or "").split(",") if p.strip()]:
        desc_flag = part.startswith("-")
        name = part.lstrip("-").strip()
        if name in TASK_SORT_FIELDS and name not in {f for f, _ in out}:
            out.append((name, desc_flag))
    return out


def _order_clauses(specs: list[tuple[str, bool]], me_id: int | None) -> list[Any]:
    """业务排序表达式。

    `me_id` 用于"置顶"判定：**置顶是用户维度的**（`task.pinned_by = 当前用户`），
    所以排序里必须带它，否则别人置顶的任务会排到你列表最前面。

    **挂起的任务永远排在最后**（第 13 轮需求 5「挂起后任务自动排到列表最后」）：
    优先于置顶、优先于优先级/截止日期。理由：挂起 = 暂时不做了，用户扫列表时
    希望"还在跑的单"一眼可见，而不是被一堆暂停单挡住。挂起内部仍按业务顺序（优先级 → 截止）。
    """
    clauses: list[Any] = []
    # 0) 挂起恒排最后（未挂起 = 0，挂起 = 1）。用 CASE 而不是 status 排序，
    #    这样它只影响"挂不挂起"，不影响其它状态之间的既有顺序。
    clauses.append(case((Task.status == TASK_STATUS_SUSPENDED, 1), else_=0).asc())
    # 1) 置顶永远最前：**我**置顶的排 0，其余（含别人置顶的）一律排 1
    if me_id is not None:
        mine = and_(Task.pinned_at.isnot(None), Task.pinned_by == me_id)
        clauses.append(case((mine, 0), else_=1).asc())
        # 置顶内部：最近置顶的靠前。⚠️ **必须带 `mine` 条件**，否则别人置顶的任务
        # 会因 pinned_at 非空而在"未置顶"分组里也被提前（踩过：A 置顶影响了 B 的列表）。
        clauses.append(case((mine, Task.pinned_at), else_=None).desc())
        # 同一毫秒内置顶两条时 pinned_at 相同，用 id 兜底保证顺序稳定
        clauses.append(case((mine, Task.id), else_=None).desc())
    # 2) 业务排序字段
    for name, desc_flag in specs:
        if name == SORT_PRIORITY:
            col = _PRIORITY_RANK.desc() if desc_flag else _PRIORITY_RANK.asc()
            clauses.append(col)
        elif name == SORT_DUE_AT:
            # 截止日期：**未设置恒排最后**（升序=最早在前，降序=最晚在前）
            # 先按"是否有值"分组（有值=0、空=1），再按时间本身排序
            clauses.append(Task.due_at.is_(None).asc())
            clauses.append(Task.due_at.desc() if desc_flag else Task.due_at.asc())
        else:
            column = getattr(Task, name)
            clauses.append(column.desc() if desc_flag else column.asc())
    # 2.5) 挂起内部再排一次"挂起时间**倒序**"：刚挂起的在前，方便确认「我刚挂的那张去哪了」。
    #      仍在最末分组内，不会跑到未挂起任务前面。
    clauses.append(case((Task.status == TASK_STATUS_SUSPENDED, Task.suspended_at), else_=None).desc())
    # 3) 稳定兜底：业务顺序相同时按创建时间倒序，避免分页翻页时行序抖动
    clauses.append(Task.id.desc())
    return clauses


def list_tasks(
    db: Session,
    user: CurrentUser,
    *,
    params: PageParams,
    status: str | None = None,
    priority: str | None = None,
    owner_id: int | None = None,
    member: bool | None = None,
    mine: bool | None = None,
    project_id: int | None = None,
    resource_id: int | None = None,
    keyword: str | None = None,
    category_id: int | None = None,
    category_type: str | None = None,
    task_type: str | None = None,
    reporter_org: str | None = None,
    reporter_name: str | None = None,
    assignee_id: int | None = None,
    received_by: int | None = None,
    my_role: str | None = None,
) -> dict[str, Any]:
    stmt = select(Task)
    clause = scope_clause(db, user)
    if clause is not None:
        stmt = stmt.where(clause)

    if task_type and task_type.strip() not in ("", "all"):
        stmt = stmt.where(Task.task_type == task_type.strip())
    if reporter_org:
        stmt = stmt.where(Task.reporter_org.like(f"%{reporter_org.strip()}%"))
    if reporter_name:
        stmt = stmt.where(Task.reporter_name.like(f"%{reporter_name.strip()}%"))
    if assignee_id:
        stmt = stmt.where(Task.assignee_id == int(assignee_id))
    if received_by:
        stmt = stmt.where(Task.received_by == int(received_by))
    if my_role:
        # docs/18 §6.4：按「我在任务里的角色」筛选
        role = my_role.strip()
        if role == "receiver":
            stmt = stmt.where(Task.received_by == user.id)
        elif role == "assignee":
            stmt = stmt.where(Task.assignee_id == user.id)
        elif role == "creator":
            stmt = stmt.where(Task.created_by == user.id)
        elif role == "reporter":
            stmt = stmt.where(Task.reporter_user_id == user.id)

    statuses = [s.strip() for s in (status or "").split(",") if s.strip()]
    if statuses:
        stmt = stmt.where(Task.status.in_(statuses))
    if priority:
        codes = priority_filter_codes(priority)
        stmt = stmt.where(Task.priority.in_(codes)) if codes else stmt.where(False)
    if owner_id:
        stmt = stmt.where(Task.owner_id == owner_id)
    if project_id:
        stmt = stmt.where(Task.project_id == project_id)
    if resource_id:
        stmt = stmt.where(Task.resource_id == resource_id)
    # 任务分类筛选（docs/22 §4.4）：`category_id` 精确筛二级分类；`category_type` 按**分类的一级**
    # 过滤（join task_category 查 `task_category.task_type`，不是 task.task_type —— 后者是任务自己的
    # 一级，两者跨一级变更期间可能短暂不一致，分类筛选项必须以分类为准）
    if category_id:
        stmt = stmt.where(Task.category_id == int(category_id))
    if category_type and category_type.strip() not in ("", "all"):
        ct = category_type.strip()
        if ct not in TASK_TYPES:
            raise validation_error(f"category_type 只能是 ops / project（或 all），当前是 {ct}")
        matched = select(TaskCategory.id).where(TaskCategory.task_type == ct)
        stmt = stmt.where(Task.category_id.in_(matched))
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(Task.title.like(like), Task.task_no.like(like), Task.content_md.like(like)))
    if mine:
        stmt = stmt.where(my_tasks_clause(user.id))
    elif member:
        stmt = stmt.where(Task.id.in_(select(TaskMember.task_id).where(TaskMember.user_id == user.id)))
    elif member is False:
        stmt = stmt.where(Task.id.notin_(select(TaskMember.task_id).where(TaskMember.user_id == user.id)))

    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    # 排序口径（需求 1）：默认「优先级 → 截止日期」；置顶恒在最前。
    # 入参 `params.sort` 由路由层从 `?sort=` 透传；不是白名单字段时退回默认。
    specs = _parse_sort_specs(params.sort) or _parse_sort_specs(DEFAULT_TASK_SORT)
    for clause in _order_clauses(specs, user.id):
        stmt = stmt.order_by(clause)
    rows = list(db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all())

    names = user_name_map(db, [r.owner_id for r in rows] + [r.created_by for r in rows])
    members = _member_list(db, [r.id for r in rows])
    progress_stats = _subtask_stats_map(db, [r.id for r in rows])
    last_progress = _last_progress_map(db, [r.id for r in rows])
    # 分类信息**一次批量查**（docs/22 §4.5.3 禁止 N+1）；传进来后 serialize_brief 不再逐行查
    category_map = _category_map(db, [r.category_id for r in rows])
    items = [
        serialize_brief(
            db,
            r,
            name_map=names,
            members=members,
            progress_stats=progress_stats,
            last_progress=last_progress,
            category_map=category_map,
        )
        for r in rows
    ]
    return make_page(items, total, params)


def create_task(
    db: Session,
    user: CurrentUser,
    *,
    title: str,
    priority: str = "P2",
    category_id: int | None = None,
    resource_id: int | None = None,
    project_id: int | None = None,
    phase_id: int | None = None,
    owner_id: int | None = None,
    collaborator_ids: list[int] | None = None,
    due_at: datetime | None = None,
    source: str = "manual",
    from_alert_id: int | None = None,
    description: str | None = None,
    status: str | None = None,
    content_md: str | None = None,
    ai_generate: bool = False,
    # ---------------- docs/18 流程改造入参
    task_type: str = TASK_TYPE_OPS,
    reporter_name: str = "",
    reporter_org: str | None = None,
    reporter_contact: str | None = None,
    reporter_user_id: int | None = None,
    receive_by_self: bool = True,
    assignee_id: int | None = None,
    file_ids: list[int] | None = None,
    # ---------------- docs/22 任务分类
    category_template_values: dict[str, Any] | None = None,
    allow_default_category: bool = True,
    category: TaskCategory | None = None,
    sync_to_tms: bool = False,
) -> Task:
    """建任务（docs/18 §4.2 / §6.5，分类改造见 docs/22 §4.4）。

    **「谁创建谁负责」（D5，ops 与 project 两类任务统一）**：
    - `receive_by_self=True`（默认）→ 创建人即接收人，初始 `received`；
      若同时 `assignee_id` 指定：自己 → 直接 `processing`；他人 → 直接 `assigned`
      （处理人自动加协作者并收到派发通知）；
    - `receive_by_self=False` → `pending_receive`（代录待认领）。
    - 仅当调用方**显式传入 `status`**（老调用方兼容）时不按上述口径改写状态。

    **任务分类（docs/22 §4.4）**：
    - `category_id` 校验三项：存在（否则 422 `CATEGORY_NOT_FOUND`）、启用（422 `CATEGORY_DISABLED`）、
      与 `task_type` 一致（422 `CATEGORY_TYPE_MISMATCH`）；
    - `allow_default_category=True`（内部调用方：预警转任务 / 图片识别 / 脚本）时空 id 落到兜底分类；
      前端建单必须传（`TaskCreateIn.category_id` 无默认值 → 缺字段直接 422）；
    - 写 `row.category_id` 与 `row.template_code = category.code`（后者是审计快照，NOT NULL 列）；
    - **模板正文的落点**：ops 任务合并进「问题描述」（`description`，即 `content_md` 兼容字段 +
      首条处理记录）；project 任务作为 `content_md` 初值（Markdown 编辑器打开即是模板）。
    """
    priority = parse_priority(priority, default="P3") or "P3"
    task_type = task_type if task_type in TASK_TYPES else TASK_TYPE_OPS
    # 兼容旧调用方 / 专项任务：显式传了旧 6 态之一时按 project 处理（docs/18 §6.3「对 task_type=project 仍走旧逻辑」）
    if status in LEGACY_TASK_STATUSES:
        task_type = TASK_TYPE_PROJECT
    is_ops = task_type == TASK_TYPE_OPS
    # 分类解析（§4.4 必填校验第 2 处）：必须在 task_type 定下来之后做，才能查 CATEGORY_TYPE_MISMATCH
    category_row = category or _resolve_category(db, category_id, task_type, allow_default=allow_default_category)
    # **专项归属不再限制任务类型**（v1.16）：`project_id` 表示"这条任务挂在哪个专项下"，
    # 与 `task_type`（走哪套状态机/正文形态）是正交的两件事，**允许 project 类任务归属专项**。
    # 历史约束（`project_id IS NOT NULL → task_type == ops`，docs/20 §3.11）已随
    # 「专项内建单」产品口径调整而取消：专项里既可能有工单（ops），也可能有长文档协作任务（project）。
    # 期的计数 `phase_stats` 只读 `task_phase_id + status`，两种类型的终态都是 `closed`，口径不受影响。
    # v1.17：两类任务流程统一，默认状态也用同一套 7 态规则（不再给 project 旧的 `open`）。
    # `receive_by_self=True` → 直接 `received`；否则 `pending_receive` 等人认领。
    _LEGACY_STATUS_ALIAS = {"open": TASK_STATUS_PENDING_RECEIVE, "draft": TASK_STATUS_PENDING_RECEIVE,
                            "in_progress": TASK_STATUS_PROCESSING, "pending": TASK_STATUS_PROCESSING}
    explicit_status = status is not None
    if status is not None:
        # 兼容老前端/老调用方仍传旧 6 态：**显式映射**到 7 态，而不是让任务卡在 `open`
        # （否则建出来的任务不属于任何合法状态，后续所有流转都会 INVALID_TRANSITION）
        status = _LEGACY_STATUS_ALIAS.get(status, status)
    if status is None:
        status = TASK_STATUS_PENDING_RECEIVE if not receive_by_self else TASK_STATUS_RECEIVED
    if status not in TASK_STATUSES:
        raise validation_error(f"非法状态：{status}")
    # D10：运维任务截止时间必填（默认当日 23:59，由 router 兜底，这里再校验一次）
    if is_ops and due_at is None:
        due_at = default_due_at()
    # 反馈人：手工建 ops 任务必填（docs/18 §4.6.1）；预警转任务 / 图片识别可留空待人工补全，
    # 不在此拦截（它们由调用方从预警负责人、识别结果填充）。
    if is_ops and source == "manual" and not (reporter_name or "").strip():
        raise validation_error("反馈人不能为空（三方人员可直接输入姓名）")
    if assignee_id and int(assignee_id) != int(user.id):
        _ensure_user(db, int(assignee_id))
    title = (title or "").strip()
    if not title:
        if from_alert_id:
            alert = _load_alert(db, from_alert_id)
            title = (getattr(alert, "title", None) or f"预警 {from_alert_id} 处置") if alert else f"预警 {from_alert_id} 处置"
        else:
            raise validation_error("标题不能为空")
    title = title[:255]

    # 分类模板渲染（系统变量自动带入、业务变量留空/按入参填）——**永不抛错**
    rendered = cat.render_for_task(
        category_row,
        title=title,
        reporter_name=(reporter_name or "").strip(),
        due_at=due_at,
        values=category_template_values or {},
    )
    template_text = (rendered.get("content") or "").strip()

    row = Task(
        task_no=next_no(db, Task, Task.task_no, "TSK"),
        title=title,
        status=status,
        priority=priority,
        category_id=int(category_row.id),
        template_code=(category_row.code or "")[:32],
        resource_id=resource_id,
        project_id=project_id,
        task_phase_id=int(phase_id) if phase_id else None,
        source=source if source in ("manual", "alert", "ai") else "manual",
        owner_id=owner_id or assignee_id or user.id,
        due_at=due_at,
        created_by=user.id,
        content_md=content_md or "",
        content_version=0,
        task_type=task_type,
        reporter_name=(reporter_name or "").strip()[:64],
        reporter_org=(reporter_org or "").strip() or None,
        reporter_contact=(reporter_contact or "").strip() or None,
        reporter_user_id=reporter_user_id,
        rejected_count=0,
    )
    db.add(row)
    db.flush()

    # 协作者 + 主责人
    _insert_members(db, row.id, [row.owner_id], role=MEMBER_ROLE_OWNER)
    if collaborator_ids:
        _insert_members(db, row.id, collaborator_ids, role=MEMBER_ROLE_COLLABORATOR)

    # 关联预警
    if from_alert_id:
        db.add(TaskAlert(task_id=row.id, alert_id=from_alert_id))
        db.flush()
        _mark_alert_tasked(db, from_alert_id, row.id)

    # 「谁创建谁负责 / 建单即指派」（D5）：ops 与 project 两类任务同一口径。
    # 仅显式传入 status 的老调用方（历史专项任务传 open/draft）保留其状态映射结果。
    now = now_utc()
    if is_ops or not explicit_status:
        if receive_by_self:
            row.received_by = user.id
            row.received_at = now
            if assignee_id:
                row.assignee_id = int(assignee_id)
                row.assigned_at = now
                row.status = TASK_STATUS_PROCESSING if int(assignee_id) == int(user.id) else TASK_STATUS_ASSIGNED
            else:
                row.status = TASK_STATUS_RECEIVED
        else:
            row.status = TASK_STATUS_PENDING_RECEIVE
    # 指派给他人：自动加入协作者（否则对方看不到任务，也收不到下方派发通知）
    if assignee_id and int(assignee_id) != int(user.id):
        _insert_members(db, row.id, [int(assignee_id)], role=MEMBER_ROLE_COLLABORATOR)

    # 运维任务（D13）：不再生成 Markdown 正文，问题描述落到结构化字段 + 首条处理记录
    # 分类模板正文（docs/22 §4.4）：ops 任务**合并进问题描述**（description 为空则直接用渲染结果，
    # 否则 description + "\n\n" + 渲染正文，保住用户手写内容在前）；project 任务作为 content_md 初值。
    problem = (description or "").strip()
    if is_ops:
        row.due_at = due_at or default_due_at()
        problem = _merge_problem_with_template(problem, template_text)
        if problem:
            # 兼容只读旧字段：问题描述即纯文本，不渲染 Markdown 模板（content_md 与处理记录同源）
            row.content_md = problem
        # 问题描述附件（建单上传，独立于处理记录，§13.2 / v1.8 附件化：≤10 个，不限图片）
        for fid in _assert_files_attachable(db, file_ids, limit=MAX_TASK_ATTACHMENTS, label="问题描述"):
            _attach_file_to_task(db, fid, row.id, user.id)
    elif not row.content_md:
        # 专项任务：分类模板渲染（无 AI），AI 生成在调用方异步补全
        row.content_md = template_text
    db.flush()

    if is_ops and problem:
        # 首条处理记录 = 问题描述（docs/18 §13.3.1）；直接建行，不依赖 flow 模块（避免循环导入）
        db.add(
            TaskProgress(
                task_id=row.id,
                actor_id=user.id,
                action=ACT_PROCESS,
                from_status=row.status,
                to_status=row.status,
                content=problem,
                file_ids=[int(f) for f in (file_ids or []) if f][:MAX_TASK_ATTACHMENTS] or None,
                created_at=now_utc(),
            )
        )
        db.flush()
    add_activity(db, row.id, user.id, ACT_CREATE, {"title": row.title, "status": row.status, "source": row.source})
    if from_alert_id:
        add_activity(db, row.id, user.id, "link_alert", {"alert_id": from_alert_id})
    _audit(
        db,
        user,
        "task.create",
        "task",
        row.id,
        after={"task_no": row.task_no, "title": row.title, "status": row.status, "priority": row.priority},
    )
    db.flush()
    notify_ids = {row.owner_id, *(collaborator_ids or [])}
    if row.assignee_id and int(row.assignee_id) != int(user.id):
        notify_ids.add(int(row.assignee_id))
        _notify(
            db,
            user_ids=[int(row.assignee_id)],
            title=f"新任务派发给你：{row.task_no}",
            content=f"{user.display_name} 创建任务「{row.title}」并指派给你处理。",
            biz_id=row.id,
            link=f"/task/{row.id}",
        )
    if row.status == TASK_STATUS_PENDING_RECEIVE:
        # 代录待认领：通知组长/管理员有单待接收
        for uid in _pending_receive_recipients(db, user):
            notify_ids.add(uid)
    if notify_ids - {user.id}:
        _notify(
            db,
            user_ids=[u for u in notify_ids if u],
            title=f"新任务：{row.title}",
            content=f"{user.display_name} 创建了任务 {row.task_no}（{ACTION_LABELS.get(ACT_RECEIVE)}待办），请及时跟进。"
            if row.status == TASK_STATUS_PENDING_RECEIVE
            else f"{user.display_name} 创建了任务 {row.task_no}，请及时跟进。",
            biz_id=row.id,
            link=f"/task/{row.id}",
        )
    if sync_to_tms:
        # 三方任务系统（docs/34）：同事务写 outbox（不做网络请求；提交后由 router 触发投递）
        try:
            from app.modules.task import tms_hooks as _tms_hooks

            lid = _tms_hooks.enqueue_task_create(db, row, user)
            if lid:
                setattr(row, "_tms_log_id", lid)
        except Exception as exc:  # noqa: BLE001 - 钩子失败绝不影响建单
            logger.warning("TMS 建单 outbox 写入失败（task=%s）：%s", getattr(row, "id", None), exc)
    return row


def _assert_files_attachable(
    db: Session, file_ids: list[int] | None, *, limit: int | None = None, label: str = "单条处理记录"
) -> list[int]:
    """附件数量与存在性校验（file 模块缺失时放行，不阻断业务）。

    `limit` 按场景区分（**默认值统一取 `MAX_PROGRESS_ATTACHMENTS`，第 13 轮起为 20**）：
    - 处理记录：附件化后不再只限截图，图片/日志/Excel/SQL 文件都能传，上限 20；
    - 建单 / 问题描述附件：同样是 20（`MAX_TASK_ATTACHMENTS`），三处口径一致。

    ⚠️ 历史上限是「5 张截图」，第 13 轮需求 1 改为附件上传后提升到 20。
    调用方**不要**再传 5（那会让前端能选 20 个、后端只收 5 个）。
    """
    ids = [int(f) for f in (file_ids or []) if f]
    if not ids:
        return []
    cap = int(limit if limit is not None else MAX_PROGRESS_ATTACHMENTS)
    if len(ids) > cap:
        raise validation_error(f"{label}最多上传 {cap} 个附件")
    try:
        from app.modules.file.models import FileObject
    except ImportError:  # pragma: no cover
        return ids
    try:
        found = set(db.execute(select(FileObject.id).where(FileObject.id.in_(ids))).scalars().all())
    except Exception:  # noqa: BLE001 - 表缺失时放行
        return ids
    missing = [i for i in ids if i not in found]
    if missing:
        raise validation_error(f"附件不存在：{missing}")
    return ids


def _ensure_user(db: Session, user_id: int) -> None:
    from app.modules.user.models import SysUser

    row = db.get(SysUser, int(user_id))
    if row is None:
        raise validation_error(f"用户不存在：{user_id}")


def default_due_at() -> datetime:
    """截止时间默认值 = **当日 23:59**（北京时间，D10）。存 UTC。"""
    from app.core.timeutil import to_local

    local = to_local(now_utc())
    end = local.replace(hour=23, minute=59, second=0, microsecond=0)
    from app.core.timeutil import to_utc

    return to_utc(end)


def _attach_file_to_task(db: Session, file_id: int, task_id: int, user_id: int) -> None:
    """把已上传文件挂到任务（file_object.biz_type/biz_id），并**搬进任务的存储目录**。

    两步流程：附件在**建单前**上传（那时还没有 task_id，只能落在临时/根目录），
    建单后由本函数完成"认领"。既然这一刻才知道归属，就顺手把字节 `relocate` 到
    `projects/<pid>/task-<tid>/` 或 `tasks/<tid>/`（见 `core/storage_paths`），
    这样数据卷里每个任务的附件各自成目录，便于定位、备份与按任务清理。

    **失败不阻塞建单**：搬不动（存储异常）只 `logger.warning`，文件仍挂在任务上（key 不变、可正常下载），
    只是没享受到目录隔离——不能因为"整理目录"把建单弄挂。
    """
    try:
        from app.modules.file.models import FileObject
    except ImportError:  # pragma: no cover
        return
    row = db.get(FileObject, int(file_id))
    if row is None:
        return
    row.biz_type = "task"
    row.biz_id = task_id
    db.flush()
    _relocate_task_file(db, row, task_id)


def _relocate_task_file(db: Session, row: Any, task_id: int) -> None:
    """把某个 file_object 的字节搬进它所属任务的目录（幂等；异常只 warn）。"""
    try:
        from app.core import storage_paths
        from app.core.storage import get_store

        project_id = None
        try:
            task = db.get(Task, int(task_id))
            project_id = getattr(task, "project_id", None) if task is not None else None
        except Exception:  # noqa: BLE001
            project_id = None
        prefix = storage_paths.project_task(project_id, task_id)
        if not prefix:
            return
        new_key = get_store().relocate(row.object_key, prefix)
        if new_key and new_key != row.object_key:
            row.object_key = new_key
            db.flush()
    except Exception as exc:  # noqa: BLE001 - 整理目录失败不得影响业务
        logger.warning("任务附件迁移到任务目录失败（file=%s task=%s）：%s", getattr(row, "id", "?"), task_id, exc)


def _pending_receive_recipients(db: Session, user: CurrentUser) -> list[int]:
    """代录待认领时的通知对象：本组组长 + 管理员（取不到就空，绝不报错）。"""
    ids: set[int] = set()
    try:
        from app.modules.user.models import SysUser

        rows = db.execute(select(SysUser.id).where(SysUser.is_admin.is_(True), SysUser.status == 1)).all()
        ids.update(int(r[0]) for r in rows)
    except Exception:  # noqa: BLE001 - 字段名不同/表缺失时忽略
        pass
    if user.org_id:
        try:
            from app.modules.ops.leave_service import org_leader_id

            leader = org_leader_id(db, user.org_id)
            if leader:
                ids.add(int(leader))
        except Exception:  # noqa: BLE001
            pass
    return sorted(ids - {user.id})


def create_task_from_recognized(
    db: Session,
    user: CurrentUser,
    *,
    title: str,
    info: dict[str, Any],
    file_ids: list[int] | None = None,
    priority: str | None = None,
    category_id: int | None = None,
    resource_id: int | None = None,
    project_id: int | None = None,
    collaborator_ids: list[int] | None = None,
    due_at: datetime | None = None,
    task_type: str = TASK_TYPE_OPS,
    receive_by_self: bool = True,
) -> Any:
    """由图片识别结果创建任务（docs/07 新增能力；分类见 docs/22 §4.4）。

    - **分类默认「运维任务 / 其他工作」**（`ops_other`）：识别结果判断不了分类，
      不让用户在"识别完还得再想分类"这一步卡住，事后可在详情页改；
    - 正文优先用 AI 润色后的 `info["content_md"]`，否则用 `image_recognize.build_task_content` 渲染定式；
    - 把上传的图片挂到任务（`file_object.biz_type=task, biz_id=task_id`），并在正文末尾追加图片引用；
    - 记录活动 `create_from_image` 并写审计（只存摘要，不存图片内容）。
    """
    from app.modules.ai.image_recognize import build_task_content

    title = (title or "").strip()[:255]
    if not title:
        raise validation_error("标题不能为空")
    content_md = (info.get("content_md") or "").strip() or build_task_content(info, title=title)

    file_ids = [int(f) for f in (file_ids or [])][:5]
    if file_ids:
        content_md = content_md.rstrip() + "\n\n## 六、问题反馈截图\n" + "\n".join(
            f"![反馈截图 {i + 1}](/api/v1/files/{fid})" for i, fid in enumerate(file_ids)
        ) + "\n"

    # docs/18 §6.5：图片识别建任务 → 操作人即接收人（received），reporter_name 取识别结果落库
    reporter = (info.get("reporter") or "").strip()
    row = create_task(
        db,
        user,
        title=title,
        priority=priority or info.get("priority") or "P2",
        category_id=category_id,
        resource_id=resource_id,
        project_id=project_id,
        collaborator_ids=collaborator_ids or [],
        due_at=due_at,
        source="ai",
        description=info.get("problem"),
        content_md=content_md,
        reporter_name=reporter,
        reporter_org=(info.get("reporter_org") or "").strip() or None,
        reporter_contact=(info.get("reporter_contact") or "").strip() or None,
        receive_by_self=receive_by_self,
        file_ids=file_ids,
        task_type=task_type,
    )

    if file_ids:
        from app.modules.file.models import FileObject

        for fid in file_ids:
            f = db.get(FileObject, fid)
            if f is not None:
                f.biz_type = "task"
                f.biz_id = row.id
        db.flush()

    add_activity(
        db,
        row.id,
        user.id,
        "create_from_image",
        {
            "reporter": info.get("reporter"),
            "reported_at": info.get("reported_at"),
            "kind": info.get("kind"),
            "confidence": info.get("confidence"),
            "file_ids": file_ids,
        },
    )
    db.flush()
    return row


def _resolve_category(
    db: Session,
    category_id: int | None,
    task_type: str,
    *,
    allow_default: bool = True,
) -> TaskCategory:
    """建单链路解析分类并做三项校验（docs/22 §4.4 R5），转调 `category_service`。

    `service` 里保留一层薄封装，是为了让**建单主流程不 import `category_service`**——
    后者会反过来 import `service`（复用 `_assert_can_edit` / `_notify` / `add_activity`），
    模块级互相 import 会成环；函数内 import 规避。
    """
    from app.modules.task import category_service

    return category_service.resolve_category_for_create(
        db, category_id=category_id, task_type=task_type, allow_default=allow_default
    )


def _merge_problem_with_template(problem: str, template_text: str) -> str:
    """运维任务的「问题描述」= 用户手写的 `description` + 分类模板渲染正文（docs/22 §4.4）。

    - 用户没写 → 直接用渲染结果（选完分类就有一份可填空的正文，这是本方案的核心收益）；
    - 用户写了 → **用户内容在前、模板在后**（`description + "\\n\\n" + 渲染正文`）：
      模板里的「待填空位」跟着用户描述走，用户不会觉得自己的字被模板顶掉了；
    - 模板为空（如「其他工作」兜底分类）→ 原样返回用户内容（不做多余的换行拼装）。
    """
    problem = (problem or "").strip()
    template_text = (template_text or "").strip()
    if not template_text:
        return problem
    if not problem:
        return template_text
    return f"{problem}\n\n{template_text}"


def _insert_members(db: Session, task_id: int, user_ids: Iterable[int], *, role: str) -> int:
    existing = member_ids_of(db, task_id)
    added = 0
    for uid in {int(u) for u in user_ids if u}:
        if uid in existing:
            continue
        db.add(TaskMember(task_id=task_id, user_id=uid, role=role))
        added += 1
    db.flush()
    return added


def _load_alert(db: Session, alert_id: int):
    try:
        from app.modules.alert.models import Alert
    except ImportError:  # pragma: no cover
        return None
    try:
        return db.get(Alert, alert_id)
    except Exception:  # noqa: BLE001
        return None


def _mark_alert_tasked(db: Session, alert_id: int, task_id: int) -> None:
    """预警 → 任务联动：调 backend-2 的 service（未就绪则直接发通知跳过）。"""
    try:
        from app.modules.alert import service as alert_service
    except ImportError:
        return
    fn = getattr(alert_service, "mark_task_created", None) or getattr(alert_service, "link_task", None)
    if fn is None:
        return
    try:
        fn(db, alert_id=alert_id, task_id=task_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("mark alert tasked failed: %s", exc)


def get_task(db: Session, user: CurrentUser, task_id: int) -> dict[str, Any]:
    row = get_task_or_404(db, task_id, user)
    return serialize_detail(db, row, user)


PRIORITY_RANK: dict[str, int] = {p: i for i, p in enumerate(PRIORITIES)}  # 内部码 P1=0 < P2=1 < P3=2（展示为 高 < 中 < 低）


def _priority_rank(value: str | None) -> int:
    return PRIORITY_RANK.get(str(value or ""), len(PRIORITIES))


def update_task_meta(db: Session, user: CurrentUser, task_id: int, payload: dict[str, Any]) -> Task:
    """元信息更新（标题/优先级/负责人/截止时间/关联资源/专项/分类）。正文走 save_version。

    **`category_id` 不走简单 setattr**：委托 `category_service.change_task_category()`——
    那里有单向约束（§4.6）、状态映射、活动流、审计与通知，缺一项就会出现
    "改了分类但没记一笔"或"专项任务被直接改成运维任务"的脏数据。

    **第 13 轮新增两条硬规则**：

    1. **标题可改**（需求 2）：`title` 非空、≤255 字；改标题写活动流 + 审计，
       并通知相关人（"任务被改名为 X"），否则别人的列表里会突然出现一个不认识的名字。
    2. **优先级只能升不能降**（需求 3：中 → 高 允许，高 → 中 拒绝，只能越来越紧急；内部码 P2→P1 允许、P1→P2 拒绝）：
       返回 422 `PRIORITY_DOWNGRADE`，`detail` 带 `from/to/allowed`。
       为什么不允许降级：优先级决定了 SLA 与排期，事后"降级"等于把已经承诺的紧急度
       悄悄撤掉；确实不紧急了应该是停止/关闭，而不是偷偷改优先级。
    """
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    for field in ("title", "priority", "resource_id", "project_id", "risk_level"):
        if field in payload and payload[field] is not None:
            old = getattr(row, field)
            new = payload[field]
            if field == "priority":
                code = parse_priority(new)
                if not code:
                    raise validation_error("优先级只能是 高/中/低")
                new = code
                # 只能越来越紧急（rank 越小越紧急）：new_rank 必须 <= old_rank
                if _priority_rank(new) > _priority_rank(old):
                    raise validation_error(
                        f"优先级只能升级不能降级（当前 {priority_label(old)}，请求改为 {priority_label(new)}）。"
                        f"如已不紧急，请使用「停止任务」关闭或用「挂起」暂时搁置",
                        {"error": "PRIORITY_DOWNGRADE", "from": old, "to": new, "allowed": [p for p in PRIORITIES if _priority_rank(p) <= _priority_rank(old)]},
                    )
            if field == "title":
                new = str(new).strip()
                if not new:
                    raise validation_error("标题不能为空")
                new = new[:255]
            if old != new:
                before[field] = old
                after[field] = new
                setattr(row, field, new)
    # 任务分类（docs/22 §4.4）：旧 4 值 `category` 已随迁移删除，统一改 `category_id`
    if payload.get("category_id") is not None:
        from app.modules.task import category_service

        category_service.change_task_category(db, user, task_id, int(payload["category_id"]), skip_permission=True)
        after["category_id"] = int(payload["category_id"])
    if "owner_id" in payload and payload["owner_id"] and payload["owner_id"] != row.owner_id:
        before["owner_id"] = row.owner_id
        after["owner_id"] = payload["owner_id"]
        row.owner_id = int(payload["owner_id"])
        _insert_members(db, row.id, [row.owner_id], role=MEMBER_ROLE_OWNER)
        add_activity(db, row.id, user.id, ACT_MEMBER, {"action": "change_owner", "owner_id": row.owner_id})
    if "due_at" in payload:
        due = payload["due_at"]
        if isinstance(due, str):
            due = _parse_dt(due)
        # docs/18 §18.3：只能改，不能清空（历史空值仍可保持为空，不强行补）
        if due is None and row.due_at is not None:
            raise validation_error("截止时间不能清空")
        if row.due_at != due:
            before["due_at"] = as_iso(row.due_at)
            after["due_at"] = as_iso(due)
            row.due_at = due
    if after:
        row.updated_at = now_utc()
        add_activity(db, row.id, user.id, "update", {"fields": list(after.keys()), **{k: after[k] for k in ("title", "priority") if k in after}})
        _audit(db, user, "task.update", "task", row.id, after={"fields": after})
        _notify_meta_change(db, row, user, before, after)
    db.flush()
    return row


def _notify_meta_change(db: Session, row: Task, user: CurrentUser, before: dict[str, Any], after: dict[str, Any]) -> None:
    """改名 / 升级优先级后通知相关人（第 13 轮需求 2、3）。

    为什么必须通知：标题与优先级都是**列表里一眼看到**的属性，被别人悄悄改掉会造成
    "我明明看的是这张单，怎么名字变了 / 怎么忽然变成 P1"。规则：
    - **改名**：通知所有相关人（责任人/处理人/创建人/协作者），排除操作人自己；
    - **升优先级**：额外把新优先级写进通知标题，最高优先级（高）时加「【高优先级】」前缀；
    - 一次操作两张都改时**只发一条**（合并），避免同一件事刷两条消息。
    """
    parts: list[str] = []
    title_extra = ""
    if "title" in after:
        parts.append(f"任务已改名为「{after['title']}」（原名「{before.get('title')}」）")
        title_extra = "任务已改名"
    if "priority" in after:
        parts.append(f"优先级由 {priority_label(before.get('priority'))} 升级为 {priority_label(after['priority'])}")
        title_extra = "任务优先级已升级"
    if not parts:
        return
    from app.modules.task import flow as flow_service

    targets = flow_service._flow_notify_targets(db, row, {int(user.id)})  # noqa: SLF001 - 通知对象口径复用
    if not targets:
        return
    prefix = "【高优先级】" if after.get("priority") == "P1" else ""
    _notify(
        db,
        user_ids=targets,
        title=f"{prefix}{title_extra}：{row.task_no}",
        content=f"{user.display_name} 修改了任务「{row.task_no}」：" + "；".join(parts),
        biz_id=row.id,
        link=f"/task/{row.id}",
    )


# ====================================================================== 协作者（整体设置，第 13 轮需求 2）
def set_members(
    db: Session,
    user: CurrentUser,
    task_id: int,
    user_ids: Iterable[int],
    *,
    notify_new: bool = True,
) -> list[dict[str, Any]]:
    """**整体设置**协作人（`PUT /tasks/{id}/members`，前端「编辑协作者」弹窗用）。

    为什么需要整接口而不是前端"差量调增删"：增删两个接口各自发通知、各自写活动，
    一次"把 A 换成 B"会留下两条互不相干的活动记录，用户看到的处理记录像被拆成了两件事。
    这里一次算清差集，**只写一条活动 / 一条审计 / 一条通知**。

    规则：
    - **保留 `owner` 角色的成员**（主责人不能通过"编辑协作者"被顺手删掉）；
      若 `task.owner_id` 不在传入列表里，会被**自动保留**并在返回值中体现；
    - **保留「来自步骤指派」的成员**（被指派到任一实施步骤的人，`from_subtask`）：
      这类协作人的来源是子任务指派，前端「编辑协作人」里也只读展示、不可移除
      （要减少请到「实施步骤」里改派）。此前这里按整表差集把它们一起删掉，
      导致"只想加一个协作人，原来的协作人却全没了"（前端保存时只回传手动列表 + 新增）。
    - **保留操作人自己**吗？不保留——用户有权限把自己移出协作者（"我不想再跟这张单了"），
      但创建人/责任人不在此列（他们本来就不只靠 `task_member` 才可见）；
    - 新增的人发通知（"你被加入任务"），被移除的人发通知（"你已被移出任务"）；
    - 幂等：传同样的列表不产生任何活动/通知。
    """
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    want: set[int] = {int(i) for i in (user_ids or []) if i}
    # 校验目标用户真实存在（避免写进脏 id，之后列表里出现 `#9999`）
    for uid in want:
        _ensure_user(db, uid)
    rows = db.execute(select(TaskMember).where(TaskMember.task_id == task_id)).scalars().all()
    current = {int(r.user_id) for r in rows}
    owners = {int(r.user_id) for r in rows if r.role == MEMBER_ROLE_OWNER}
    if row.owner_id:
        owners.add(int(row.owner_id))
    # 主责人不可被"编辑协作者"移除；步骤派生的协作人同理（只能改派步骤移出）
    derived = _subtask_assignee_ids(db, task_id)
    keep = want | owners | derived
    if len(keep) > MAX_COLLABORATORS:
        raise validation_error(f"协作人最多 {MAX_COLLABORATORS} 人", {"max": MAX_COLLABORATORS})
    to_add = sorted(keep - current)
    to_remove = sorted(current - keep)
    if not to_add and not to_remove:
        return list_members(db, user, task_id)

    for uid in to_remove:
        db.execute(delete(TaskMember).where(TaskMember.task_id == task_id, TaskMember.user_id == uid))
    if to_add:
        _insert_members(db, row.id, to_add, role=MEMBER_ROLE_COLLABORATOR)
    db.flush()
    row.updated_at = now_utc()
    add_activity(
        db,
        row.id,
        user.id,
        ACT_MEMBER,
        {"action": "set", "added": to_add, "removed": to_remove},
    )
    _audit(db, user, "task.member_set", "task", row.id, after={"added": to_add, "removed": to_remove})
    if notify_new and to_add:
        _notify(
            db,
            user_ids=to_add,
            title=f"你被加入任务：{row.task_no}",
            content=f"{user.display_name} 把你加为协作人：任务「{row.title}」",
            biz_id=row.id,
            link=f"/task/{row.id}",
        )
    # 被移除的人也要知道（否则他会在列表里"任务突然消失"，以为是故障）
    if to_remove:
        _notify(
            db,
            user_ids=to_remove,
            title=f"你已被移出任务：{row.task_no}",
            content=f"{user.display_name} 把你从任务「{row.title}」的协作人里移除",
            biz_id=row.id,
            link=f"/task/{row.id}",
        )
    db.flush()
    return list_members(db, user, task_id)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        from app.core.timeutil import to_utc

        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return to_utc(dt)
    except ValueError as exc:
        raise validation_error(f"时间格式不正确：{value}") from exc


def _assert_can_edit(db: Session, row: Task, user: CurrentUser) -> None:
    """编辑权限：管理员 / 主责人 / **接收人** / 创建人 / 协作者 / 处理人。

    ⚠️ v1.18：**纳入「接收人」与「处理人」**（用户反馈"负责人和接收人要可以修改任务分类"）：
    7 态闭环里真正对这张单负责的是 `received_by`（接收人/责任人）与被指派的 `assignee_id`（处理人），
    他们能确认/打回、能改问题描述，却改不了分类——权限口径不一致。补齐后与
    `update_problem` / 流程动作的判定口径对齐。

    组长需先成为协作者才能编辑（docs/07 §5.1）。
    """
    if user.is_admin:
        return
    if row.owner_id == user.id or row.created_by == user.id:
        return
    # 接收人（责任人）与处理人：闭环里对这张单负责的人
    if getattr(row, "received_by", None) and int(row.received_by) == user.id:
        return
    if getattr(row, "assignee_id", None) and int(row.assignee_id) == user.id:
        return
    if user.id in member_ids_of(db, row.id):
        return
    raise forbidden("仅任务成员（创建人/接收人/处理人/负责人/协作者）可编辑")


# ====================================================================== 编辑锁
def lock_state(db: Session, task_id: int) -> dict[str, Any] | None:
    """当前锁状态（已过期的锁视为无锁，返回 None）。"""
    lock = db.get(TaskEditLock, task_id)
    if lock is None:
        return None
    if lock.expire_at <= now_utc():
        return None
    names = user_name_map(db, [lock.user_id])
    return {
        "user_id": lock.user_id,
        "user_name": names.get(lock.user_id) or f"#{lock.user_id}",
        "acquired_at": as_iso(lock.acquired_at),
        "heartbeat_at": as_iso(lock.heartbeat_at),
        "expire_at": as_iso(lock.expire_at),
    }


def _lock_ttl() -> int:
    return max(int(settings.TASK_LOCK_TTL_SECONDS or 90), 15)


def _held_error(db: Session, lock: TaskEditLock) -> AppError:
    names = user_name_map(db, [lock.user_id])
    holder = {
        "user_id": lock.user_id,
        "user_name": names.get(lock.user_id) or f"#{lock.user_id}",
        "acquired_at": as_iso(lock.acquired_at),
        "expire_at": as_iso(lock.expire_at),
    }
    return AppError(ERR_LOCK_HELD, f"{holder['user_name']} 正在编辑该任务", 409, {"holder": holder})


def acquire_lock(db: Session, user: CurrentUser, task_id: int) -> dict[str, Any]:
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    now = now_utc()
    lock = db.execute(select(TaskEditLock).where(TaskEditLock.task_id == task_id)).scalars().first()
    if lock is not None and lock.user_id == user.id:
        lock.heartbeat_at = now
        lock.expire_at = now + timedelta(seconds=_lock_ttl())
        db.flush()
        return {"lock_token": lock.lock_token, "expire_at": as_iso(lock.expire_at), "user_name": user.display_name}
    if lock is not None and lock.expire_at > now:
        raise _held_error(db, lock)
    token = secrets.token_urlsafe(24)
    if lock is None:
        # 并发首握：两个请求都查到"无锁"、都尝试 INSERT，task_id 是主键 → 后者必触发
        # IntegrityError（2026-12-06 实测 4 并发有 3 个 500）。用 SAVEPOINT 兜住，
        # 回滚到插入前再重新读一次锁，按"已被他人持有"处理，而不是抛 500。
        try:
            with db.begin_nested():
                db.add(
                    TaskEditLock(
                        task_id=task_id,
                        user_id=user.id,
                        lock_token=token,
                        acquired_at=now,
                        heartbeat_at=now,
                        expire_at=now + timedelta(seconds=_lock_ttl()),
                    )
                )
                db.flush()
        except IntegrityError:
            # savepoint 已回滚，会话仍可用；重新读锁判断归属
            again = db.execute(select(TaskEditLock).where(TaskEditLock.task_id == task_id)).scalars().first()
            if again is not None and again.user_id == user.id:
                # 同一个人并发重复获取：复用已写入的令牌，保证幂等
                return {
                    "lock_token": again.lock_token,
                    "expire_at": as_iso(again.expire_at),
                    "user_name": user.display_name,
                }
            if again is not None:
                raise _held_error(db, again)
            raise conflict(ERR_LOCK_HELD, "编辑锁正在被其他人获取，请稍后重试")
    else:  # 抢占过期锁
        lock.user_id = user.id
        lock.lock_token = token
        lock.acquired_at = now
        lock.heartbeat_at = now
        lock.expire_at = now + timedelta(seconds=_lock_ttl())
        db.flush()
    if row.status == TASK_STATUS_DRAFT:
        row.status = TASK_STATUS_DRAFT  # 保持草稿，状态流转仍走显式接口
    return {"lock_token": token, "expire_at": as_iso(now + timedelta(seconds=_lock_ttl())), "user_name": user.display_name}


def heartbeat_lock(db: Session, user: CurrentUser, task_id: int, lock_token: str | None) -> dict[str, Any]:
    lock = db.get(TaskEditLock, task_id)
    if lock is None or not lock_token or lock.lock_token != lock_token:
        raise conflict(ERR_LOCK_LOST, "编辑锁已失效，请重新获取")
    if lock.expire_at <= now_utc():
        db.delete(lock)
        db.flush()
        raise conflict(ERR_LOCK_LOST, "编辑锁已过期，请重新获取")
    if lock.user_id != user.id:
        raise conflict(ERR_LOCK_LOST, "编辑锁已被他人持有")
    lock.heartbeat_at = now_utc()
    lock.expire_at = now_utc() + timedelta(seconds=_lock_ttl())
    db.flush()
    return {"expire_at": as_iso(lock.expire_at)}


def release_lock(db: Session, user: CurrentUser, task_id: int, lock_token: str | None = None) -> dict[str, Any]:
    lock = db.get(TaskEditLock, task_id)
    if lock is None:
        return {"ok": True}
    if lock.user_id != user.id and not user.is_admin:
        raise forbidden("不能释放他人的编辑锁")
    if lock_token and lock.lock_token != lock_token and not user.is_admin:
        raise conflict(ERR_LOCK_LOST, "编辑锁已失效")
    db.delete(lock)
    db.flush()
    return {"ok": True}


def request_lock(db: Session, user: CurrentUser, task_id: int) -> dict[str, Any]:
    """请求移交编辑权：给持锁人发站内通知。"""
    row = get_task_or_404(db, task_id, user)
    lock = db.get(TaskEditLock, task_id)
    if lock is None or lock.expire_at <= now_utc() or lock.user_id == user.id:
        return {"requested": False, "reason": "当前无人编辑，可直接获取编辑权"}
    add_activity(db, task_id, user.id, "lock_request", {"holder_id": lock.user_id})
    _notify(
        db,
        user_ids=[lock.user_id],
        title=f"编辑权申请：{row.task_no}",
        content=f"{user.display_name} 请求编辑任务「{row.title}」，请保存并释放编辑权。",
        biz_id=row.id,
        link=f"/task/{row.id}",
    )
    db.flush()
    return {"requested": True, "holder": (lock_state(db, task_id) or {}).get("user_name")}


def _verify_lock(db: Session, user: CurrentUser, task_id: int, lock_token: str | None) -> TaskEditLock:
    lock = db.get(TaskEditLock, task_id)
    if lock is None or not lock_token or lock.lock_token != lock_token:
        raise conflict(ERR_LOCK_LOST, "编辑锁已失效，请重新获取编辑权")
    if lock.expire_at <= now_utc():
        raise conflict(ERR_LOCK_LOST, "编辑锁已过期，请重新获取编辑权")
    if lock.user_id != user.id:
        raise conflict(ERR_LOCK_LOST, "编辑权已被他人收回")
    return lock


# ====================================================================== 编辑记录
def _write_edit_log(
    db: Session,
    row: Task,
    *,
    user_id: int,
    save_type: str,
    old_md: str,
    new_md: str,
    ip: str | None,
    new_version: int | None = None,
    summary: str | None = None,
) -> TaskEditLog:
    from app.core.security import sha256_text
    from app.core.textdiff import diff_stats, make_summary, unified_diff

    added, removed = diff_stats(old_md, new_md)
    diff_text = unified_diff(old_md, new_md)
    if summary is None:
        summary = make_summary(old_md, new_md)
    log = TaskEditLog(
        task_id=row.id,
        user_id=user_id,
        save_type=save_type,
        new_version=new_version,
        old_sha256=sha256_text(old_md or ""),
        new_sha256=sha256_text(new_md or ""),
        old_len=len(old_md or ""),
        new_len=len(new_md or ""),
        added_lines=added,
        removed_lines=removed,
        summary=(summary or "")[:255],
        diff_text=diff_text,
        ip=(ip or "")[:64] or None,
        created_at=now_utc(),
    )
    db.add(log)
    db.flush()
    return log


def autosave(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    content_md: str,
    lock_token: str | None,
    request: Any | None = None,
) -> dict[str, Any]:
    """自动保存：只更新正文（版本号不变），每次写一条 edit_log（save_type=autosave, diff）。"""
    row = get_task_or_404(db, task_id, user)
    _verify_lock(db, user, task_id, lock_token)
    old_md = row.content_md or ""
    new_md = content_md if content_md is not None else ""
    if old_md == new_md:
        return {"added_lines": 0, "removed_lines": 0, "saved_at": as_iso(row.updated_at), "changed": False}
    row.content_md = new_md
    row.updated_at = now_utc()
    log = _write_edit_log(db, row, user_id=user.id, save_type=SAVE_TYPE_AUTOSAVE, old_md=old_md, new_md=new_md, ip=_client_ip_ipinfo(request))
    _audit(
        db,
        user,
        "task.autosave",
        "task",
        row.id,
        after={"sha256": log.new_sha256, "len": log.new_len, "added": log.added_lines, "removed": log.removed_lines, "summary": log.summary},
        ip=_client_ip_ipinfo(request),
    )
    db.flush()
    return {"added_lines": log.added_lines, "removed_lines": log.removed_lines, "saved_at": as_iso(row.updated_at), "changed": True, "log_id": log.id}


def save_version(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    content_md: str,
    lock_token: str | None,
    base_version: int | None,
    summary: str | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """保存版本：乐观锁（base_version）+ 编辑锁校验 → 写 task_version + edit_log(manual) + activity + audit。"""
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    _verify_lock(db, user, task_id, lock_token)
    if base_version is not None and int(base_version) != int(row.content_version or 0):
        raise AppError(
            ERR_VERSION_CONFLICT,
            "内容已被他人更新，请对比后合并",
            409,
            {"base_version": base_version, "current_version": row.content_version},
        )
    old_md = row.content_md or ""
    new_md = content_md if content_md is not None else ""
    new_version = int(row.content_version or 0) + 1
    if old_md == new_md and not summary:
        # 内容无变化：仍然生成版本（用户显式保存），但 edit_log 的 ±行数为 0
        pass

    from app.core.textdiff import diff_stats, make_summary

    added, removed = diff_stats(old_md, new_md)
    change_summary = summary or make_summary(old_md, new_md)
    db.add(
        TaskVersion(
            task_id=row.id,
            version=new_version,
            content_md=new_md,
            editor_id=user.id,
            summary=(change_summary or "")[:255],
            diff_json={"added": added, "removed": removed, "summary": change_summary},
            created_at=now_utc(),
        )
    )
    row.content_md = new_md
    row.content_version = new_version
    row.updated_at = now_utc()
    log = _write_edit_log(
        db,
        row,
        user_id=user.id,
        save_type=SAVE_TYPE_MANUAL,
        old_md=old_md,
        new_md=new_md,
        ip=_client_ip_ipinfo(request),
        new_version=new_version,
        summary=change_summary,
    )
    add_activity(db, row.id, user.id, ACT_SAVE_VERSION, {"version": new_version, "summary": change_summary, "added": added, "removed": removed})
    _audit(
        db,
        user,
        "task.save_version",
        "task",
        row.id,
        after={"version": new_version, "sha256": log.new_sha256, "len": log.new_len, "added": added, "removed": removed, "summary": change_summary},
        ip=_client_ip_ipinfo(request),
    )
    db.flush()
    # 通知协作者"文档已更新"
    others = [u for u in member_ids_of(db, row.id) if u != user.id]
    if others:
        _notify(
            db,
            user_ids=others,
            title=f"任务文档已更新：{row.task_no}",
            content=f"{user.display_name} 保存了版本 v{new_version}（{change_summary or '内容变更'}）",
            biz_id=row.id,
            link=f"/task/{row.id}",
        )
    return {"id": row.id, "content_version": new_version, "edit_log_id": log.id, "summary": change_summary, "added_lines": added, "removed_lines": removed}


def list_edit_logs(db: Session, user: CurrentUser, task_id: int, params: PageParams, save_type: str | None = None) -> dict[str, Any]:
    get_task_or_404(db, task_id, user)
    stmt = select(TaskEditLog).where(TaskEditLog.task_id == task_id)
    if save_type:
        stmt = stmt.where(TaskEditLog.save_type == save_type)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(stmt, TaskEditLog, params.sort or "-created_at", allowed={"id", "created_at"}).offset(params.offset).limit(params.limit)
    rows = list(db.execute(stmt).scalars().all())
    names = user_name_map(db, [r.user_id for r in rows])
    items = [_serialize_log(r, names, with_diff=False) for r in rows]
    return make_page(items, total, params)


def _serialize_log(log: TaskEditLog, names: dict[int, str], *, with_diff: bool) -> dict[str, Any]:
    out = {
        "id": log.id,
        "task_id": log.task_id,
        "user_id": log.user_id,
        "user_name": names.get(log.user_id) or f"#{log.user_id}",
        "save_type": log.save_type,
        "new_version": log.new_version,
        "old_sha256": log.old_sha256,
        "new_sha256": log.new_sha256,
        "old_len": log.old_len,
        "new_len": log.new_len,
        "added_lines": log.added_lines,
        "removed_lines": log.removed_lines,
        "summary": log.summary,
        "ip": _mask_ip(log.ip),
        "created_at": as_iso(log.created_at),
    }
    if with_diff:
        out["diff_text"] = log.diff_text
    return out


def _mask_ip(ip: str | None) -> str | None:
    """IP 脱敏展示：192.168.1.23 → 192.168.*.*"""
    if not ip:
        return None
    parts = ip.split(".")
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.*.*"
    return ip[:20] + "…" if len(ip) > 20 else ip


def get_edit_log(db: Session, user: CurrentUser, task_id: int, log_id: int) -> dict[str, Any]:
    get_task_or_404(db, task_id, user)
    log = db.get(TaskEditLog, log_id)
    if log is None or log.task_id != task_id:
        raise not_found("编辑记录")
    names = user_name_map(db, [log.user_id])
    return _serialize_log(log, names, with_diff=True)


# ====================================================================== 版本
def list_versions(db: Session, user: CurrentUser, task_id: int) -> list[dict[str, Any]]:
    row = get_task_or_404(db, task_id, user)
    rows = db.execute(select(TaskVersion).where(TaskVersion.task_id == task_id).order_by(TaskVersion.version.desc())).scalars().all()
    names = user_name_map(db, [r.editor_id for r in rows])
    items = [
        {
            "version": r.version,
            "editor_id": r.editor_id,
            "editor_name": names.get(r.editor_id),
            "summary": r.summary,
            "len": len(r.content_md or ""),
            "diff": r.diff_json,
            "created_at": as_iso(r.created_at),
            "is_current": r.version == row.content_version,
        }
        for r in rows
    ]
    if not items:  # 兼容：未保存版本时把当前正文当 v0 展示
        items.append(
            {
                "version": row.content_version or 0,
                "editor_id": row.created_by,
                "editor_name": None,
                "summary": "当前内容（尚未保存版本）",
                "len": len(row.content_md or ""),
                "diff": None,
                "created_at": as_iso(row.updated_at),
                "is_current": True,
            }
        )
    return items


def create_version(db: Session, user: CurrentUser, task_id: int, summary: str | None, request: Any | None = None) -> dict[str, Any]:
    """显式保存版本：以当前正文快照为新版本（需持有编辑锁时由前端一并调用 PUT /tasks/{id}）。"""
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    new_version = int(row.content_version or 0) + 1
    db.add(
        TaskVersion(
            task_id=row.id,
            version=new_version,
            content_md=row.content_md or "",
            editor_id=user.id,
            summary=(summary or "快照")[:255],
            diff_json={"added": 0, "removed": 0, "summary": summary or "快照"},
            created_at=now_utc(),
        )
    )
    row.content_version = new_version
    row.updated_at = now_utc()
    _write_edit_log(
        db, row, user_id=user.id, save_type=SAVE_TYPE_MANUAL, old_md=row.content_md or "", new_md=row.content_md or "",
        ip=_client_ip_ipinfo(request), new_version=new_version, summary=summary or "保存版本快照",
    )
    add_activity(db, row.id, user.id, ACT_SAVE_VERSION, {"version": new_version, "summary": summary})
    _audit(db, user, "task.save_version", "task", row.id, after={"version": new_version})
    db.flush()
    return {"version": new_version}


def _get_version(db: Session, task_id: int, version: int) -> TaskVersion:
    row = db.execute(select(TaskVersion).where(TaskVersion.task_id == task_id, TaskVersion.version == version)).scalars().first()
    if row is None:
        raise not_found(f"版本 v{version}")
    return row


def diff_versions(db: Session, user: CurrentUser, task_id: int, v1: int, v2: int) -> dict[str, Any]:
    from app.core.textdiff import diff_stats, unified_diff

    get_task_or_404(db, task_id, user)
    left = _get_version(db, task_id, v1)
    right = _get_version(db, task_id, v2)
    added, removed = diff_stats(left.content_md or "", right.content_md or "")
    return {
        "task_id": task_id,
        "from_version": v1,
        "to_version": v2,
        "added_lines": added,
        "removed_lines": removed,
        "diff_text": unified_diff(left.content_md or "", right.content_md or ""),
        "left": {"version": v1, "summary": left.summary, "created_at": as_iso(left.created_at), "len": len(left.content_md or "")},
        "right": {"version": v2, "summary": right.summary, "created_at": as_iso(right.created_at), "len": len(right.content_md or "")},
        "left_content": left.content_md or "",
        "right_content": right.content_md or "",
    }


def log_diff(db: Session, user: CurrentUser, task_id: int, log_id: int) -> dict[str, Any]:
    log = get_edit_log(db, user, task_id, log_id)
    return {"log_id": log_id, "save_type": log["save_type"], "diff_text": log.get("diff_text"), "added_lines": log["added_lines"], "removed_lines": log["removed_lines"]}


def restore_version(db: Session, user: CurrentUser, task_id: int, version: int, *, lock_token: str | None, request: Any | None = None) -> dict[str, Any]:
    """恢复到某版本：生成**新版本**（不删除历史），写 edit_log(save_type=restore)。"""
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    _verify_lock(db, user, task_id, lock_token)
    old = _get_version(db, task_id, version)
    old_md = row.content_md or ""
    new_md = old.content_md or ""
    new_version = int(row.content_version or 0) + 1
    from app.core.textdiff import diff_stats

    added, removed = diff_stats(old_md, new_md)
    summary = f"恢复至 v{version}"
    db.add(
        TaskVersion(
            task_id=row.id,
            version=new_version,
            content_md=new_md,
            editor_id=user.id,
            summary=summary,
            diff_json={"added": added, "removed": removed, "restored_from": version},
            created_at=now_utc(),
        )
    )
    row.content_md = new_md
    row.content_version = new_version
    row.updated_at = now_utc()
    log = _write_edit_log(
        db, row, user_id=user.id, save_type=SAVE_TYPE_RESTORE, old_md=old_md, new_md=new_md,
        ip=_client_ip_ipinfo(request), new_version=new_version, summary=summary,
    )
    add_activity(db, row.id, user.id, ACT_RESTORE, {"from_version": version, "new_version": new_version})
    _audit(db, user, "task.restore_version", "task", row.id, after={"restored_from": version, "new_version": new_version, "sha256": log.new_sha256})
    db.flush()
    return {"content_version": new_version, "restored_from": version, "edit_log_id": log.id, "added_lines": added, "removed_lines": removed}


# ====================================================================== 状态机
def change_status(
    db: Session,
    user: CurrentUser,
    task_id: int,
    status: str,
    note: str | None = None,
    request: Any | None = None,
    action: str | None = None,
) -> dict[str, Any]:
    """状态流转兼容入口（docs/18 §6.3「保留 PUT /tasks/{id}/status，内部转译为对应动作」）。

    v1.17：**两类任务统一**，都按 7 态动作转译（不再有 project 的旧 6 态分支）。
    """
    row = get_task_or_404(db, task_id, user)
    from app.modules.task import flow as flow_service

    act = action or _infer_action_for_status(row.status, status)
    if act is None:
        raise conflict(
            ERR_INVALID_TRANSITION,
            f"运维任务不支持直接流转到 {status}，请使用流程动作",
            {"from": row.status, "to": status},
        )
    if act == ACT_RECEIVE:
        return flow_service.flow_receive(db, user, task_id, content=note, request=request)
    if act == ACT_START:
        return flow_service.flow_start(db, user, task_id, content=note, request=request)
    if act == ACT_SUBMIT:
        return flow_service.flow_submit(db, user, task_id, summary=note, request=request)
    if act == ACT_CONFIRM:
        return flow_service.flow_confirm(db, user, task_id, comment=note, request=request)
    if act == ACT_REJECT:
        return flow_service.flow_reject(db, user, task_id, reason=note, request=request)
    if act == ACT_REOPEN:
        return flow_service.flow_reopen(db, user, task_id, reason=note, request=request)
    if act == ACT_CANCEL:
        return flow_service.flow_cancel(db, user, task_id, reason=note, request=request)
    if act == ACT_STOP:
        return flow_service.flow_stop(db, user, task_id, reason=note, request=request)
    if act == ACT_SUSPEND:
        return flow_service.flow_suspend(db, user, task_id, reason=note, request=request)
    if act == ACT_RESUME:
        return flow_service.flow_resume(db, user, task_id, reason=note, request=request)
    raise conflict(ERR_INVALID_TRANSITION, f"未知流程动作：{act}", {"action": act})


_ACTION_BY_PAIR: dict[tuple[str, str], str] = {
    (TASK_STATUS_PENDING_RECEIVE, TASK_STATUS_RECEIVED): ACT_RECEIVE,
    (TASK_STATUS_PENDING_RECEIVE, TASK_STATUS_CLOSED): ACT_CANCEL,
    (TASK_STATUS_RECEIVED, TASK_STATUS_ASSIGNED): ACT_ASSIGN,
    (TASK_STATUS_RECEIVED, TASK_STATUS_PROCESSING): ACT_START,
    (TASK_STATUS_ASSIGNED, TASK_STATUS_PROCESSING): ACT_START,
    (TASK_STATUS_PROCESSING, TASK_STATUS_RESOLVED): ACT_SUBMIT,
    (TASK_STATUS_RESOLVED, TASK_STATUS_CLOSED): ACT_CONFIRM,
    (TASK_STATUS_RESOLVED, TASK_STATUS_PROCESSING): ACT_REJECT,
    (TASK_STATUS_CLOSED, TASK_STATUS_PROCESSING): ACT_REOPEN,
    # 第 13 轮：停止（→ closed）与挂起/恢复
    (TASK_STATUS_PROCESSING, TASK_STATUS_CLOSED): ACT_STOP,
    (TASK_STATUS_PROCESSING, TASK_STATUS_SUSPENDED): ACT_SUSPEND,
    # 挂起的恢复目标由 resume_status 决定，(suspended, X) 一律推断为 resume
    (TASK_STATUS_SUSPENDED, TASK_STATUS_PENDING_RECEIVE): ACT_RESUME,
    (TASK_STATUS_SUSPENDED, TASK_STATUS_RECEIVED): ACT_RESUME,
    (TASK_STATUS_SUSPENDED, TASK_STATUS_ASSIGNED): ACT_RESUME,
    (TASK_STATUS_SUSPENDED, TASK_STATUS_PROCESSING): ACT_RESUME,
}


def _infer_action_for_status(from_status: str, to_status: str) -> str | None:
    """按 (起状态, 目标状态) 推断动作名词；不可推断时返回 None。"""
    return _ACTION_BY_PAIR.get((from_status, to_status))


def _auto_resolve_alerts(db: Session, row: Task) -> None:
    """任务 resolved → 关联预警可选自动 resolved（调用 backend-2 service，缺失则跳过）。"""
    try:
        from app.modules.alert import service as alert_service
    except ImportError:
        return
    fn = getattr(alert_service, "auto_resolve_by_task", None)
    if fn is None:
        return
    try:
        fn(db, task_id=row.id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("auto resolve alert failed: %s", exc)


# ====================================================================== 成员
# ⚠️ `task_member` 只是「协作者」记录，**责任人/处理人/创建人并不自动是协作者**：
# 编辑协作者弹窗必须把这两类人单独展示出来（否则用户会以为"责任人不见了"，
# 也可能误以为把他移出协作者就能换责任人——那要走「停止/重开」或改 `received_by`）。
MEMBER_ROLE_LABELS: dict[str, str] = {
    MEMBER_ROLE_OWNER: "主责人",
    MEMBER_ROLE_COLLABORATOR: "协作者",
    "follower": "关注者",
    "viewer": "只读",
}

#: 单任务协作者上限。为什么不设 0/无限制：协作者会进可见范围与通知对象，
#: 几十人的"全员协作"既没意义又会把通知刷屏；50 足够覆盖一个小组。
MAX_COLLABORATORS = 50


def list_members(db: Session, user: CurrentUser, task_id: int) -> list[dict[str, Any]]:
    get_task_or_404(db, task_id, user)
    rows = db.execute(select(TaskMember).where(TaskMember.task_id == task_id)).scalars().all()
    names = user_name_map(db, [r.user_id for r in rows])
    return [
        {
            "id": r.user_id,
            "user_id": r.user_id,
            "name": names.get(r.user_id) or f"#{r.user_id}",
            "role": r.role,
            "role_label": MEMBER_ROLE_LABELS.get(r.role, r.role),
            "joined_at": as_iso(r.joined_at),
        }
        for r in rows
    ]


def _subtask_assignee_ids(db: Session, task_id: int) -> set[int]:
    """该任务**所有实施步骤的实施人** id 集合（去重）。

    用于 `member_overview` 标注"这个协作者是不是因为被派了步骤才进来的"（第 16 轮）。
    表缺失/异常时返回空集合（退化为"都不是步骤派生"，不阻塞详情接口）。
    """
    try:
        from app.modules.task.models import TaskSubtask

        rows = db.execute(select(TaskSubtask).where(TaskSubtask.task_id == task_id)).scalars().all()
    except Exception:  # noqa: BLE001 - 表未迁移等情况下退化为空
        return set()
    out: set[int] = set()
    for r in rows:
        got = [int(i) for i in (getattr(r, "assignee_ids", None) or []) if i]
        if not got and getattr(r, "assignee_id", None):
            got = [int(r.assignee_id)]
        out.update(got)
    return out


def member_overview(db: Session, row: Task, user: CurrentUser | None = None) -> dict[str, Any]:
    """详情页「协作与责任人」块（第 13 轮需求 2）。

    返回 `{collaborators[], responsible[], can_edit, max}`：
    - `collaborators`：`task_member` 里的协作者（可编辑的那部分）；
    - `responsible`：责任人 / 处理人 / 创建人 / 主责人（**只读展示**，不在这块里改），
      用于回答用户的原问题「任务的协作者没有显示到详情」——现在协作人与责任人都能看到，
      而且能分清"谁是干活的、谁是盯结果的"。
    - `can_edit`：当前用户能否编辑协作者（`_assert_can_edit` 的口径，**不抛错只判定**）。
    """
    rows = db.execute(select(TaskMember).where(TaskMember.task_id == row.id)).scalars().all()
    collab_ids = {int(m.user_id) for m in rows}
    responsible: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()

    def _push(uid: Any, role: str, label: str) -> None:
        if not uid:
            return
        key = (int(uid), role)
        if key in seen:
            return
        seen.add(key)
        responsible.append({"user_id": int(uid), "role": role, "label": label})

    _push(row.received_by, "received_by", "责任人（接收人）")
    _push(row.assignee_id, "assignee", "处理人")
    _push(row.created_by, "created_by", "创建人")
    _push(row.owner_id, "owner", "主责人")
    # 名字一次性取全（协作者 + 责任人），避免 N+1
    names = user_name_map(db, collab_ids | {int(r["user_id"]) for r in responsible})
    for r in responsible:
        r["name"] = names.get(int(r["user_id"])) or f"#{r['user_id']}"
        # 同一个人既是责任人又是协作者时，前端只在他的责任人卡片上标一次
        r["also_collaborator"] = int(r["user_id"]) in collab_ids
    collaborators = [
        {
            "user_id": int(m.user_id),
            "name": names.get(int(m.user_id)) or f"#{m.user_id}",
            "role": m.role,
            "role_label": MEMBER_ROLE_LABELS.get(m.role, m.role),
            "joined_at": as_iso(m.joined_at),
            "is_owner": m.role == MEMBER_ROLE_OWNER or (row.owner_id is not None and int(m.user_id) == int(row.owner_id)),
            # 来源（第 16 轮）：这个人是因为**被指派了实施步骤**才成为协作者的（`from_subtask=True`）
            # 还是被手动加进来的（`False`）。
            # 前端据此在该人身上标「来自步骤指派」并**禁用移除**：
            # 由子任务派生的人若手动删掉，下次改任何步骤又会被 `_sync_main_assignees` 加回来，
            # 用户会看到"删了又出现"的诡异现象。要移出他，正确做法是**改派他的步骤**。
            "from_subtask": int(m.user_id) in _subtask_assignee_ids(db, row.id),
        }
        for m in rows
    ]
    can_edit = False
    if user is not None:
        try:
            _assert_can_edit(db, row, user)
            can_edit = True
        except AppError:
            can_edit = False
    return {
        "collaborators": collaborators,
        "responsible": responsible,
        "can_edit": can_edit,
        "max": MAX_COLLABORATORS,
    }


def add_members(db: Session, user: CurrentUser, task_id: int, user_ids: list[int]) -> list[dict[str, Any]]:
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    if not user_ids:
        raise validation_error("user_ids 不能为空")
    new_ids = {int(u) for u in user_ids if u} - member_ids_of(db, row.id)
    if len(member_ids_of(db, row.id)) + len(new_ids) > MAX_COLLABORATORS:
        raise validation_error(f"协作人最多 {MAX_COLLABORATORS} 人", {"max": MAX_COLLABORATORS})
    added = _insert_members(db, row.id, user_ids, role=MEMBER_ROLE_COLLABORATOR)
    add_activity(db, row.id, user.id, ACT_MEMBER, {"action": "add", "user_ids": list(user_ids)})
    _audit(db, user, "task.member_add", "task", row.id, after={"user_ids": list(user_ids)})
    if added:
        _notify(db, user_ids=user_ids, title=f"你被加入任务：{row.task_no}", content=f"{user.display_name} 邀请你协作任务「{row.title}」", biz_id=row.id, link=f"/task/{row.id}")
    db.flush()
    return list_members(db, user, task_id)


def remove_member(db: Session, user: CurrentUser, task_id: int, member_user_id: int) -> list[dict[str, Any]]:
    row = get_task_or_404(db, task_id, user)
    _assert_can_edit(db, row, user)
    if member_user_id == row.owner_id:
        raise conflict("OWNER_REQUIRED", "不能移除主责人，请先变更负责人")
    db.execute(delete(TaskMember).where(TaskMember.task_id == task_id, TaskMember.user_id == member_user_id))
    add_activity(db, row.id, user.id, ACT_MEMBER, {"action": "remove", "user_id": member_user_id})
    _audit(db, user, "task.member_remove", "task", row.id, after={"user_id": member_user_id})
    db.flush()
    return list_members(db, user, task_id)


# ====================================================================== 预警 → 任务（backend-2 调用入口）
def _alert_owner_name(db: Session, alert: Any) -> str | None:
    """预警负责人姓名（作为反馈人显示，docs/18 §4.7）。"""
    uid = getattr(alert, "assignee_id", None) or getattr(alert, "owner_id", None)
    if not uid:
        return None
    return user_name_map(db, [int(uid)]).get(int(uid))


def _alert_resource_category(db: Session, alert: Any) -> str | None:
    """预警资源所属分类名（作为反馈人所属，docs/18 §4.7）。"""
    rid = getattr(alert, "resource_id", None)
    if not rid:
        return None
    try:
        from app.modules.resource.models import Resource, ResourceCategory

        row = db.execute(
            select(ResourceCategory.name)
            .join(Resource, Resource.category_id == ResourceCategory.id)
            .where(Resource.id == int(rid))
        ).scalar()
        return row
    except Exception:  # noqa: BLE001 - 表/字段缺失时留空，不伪造
        return None


def create_task_from_alert(
    db: Session,
    alert: Any,
    user: CurrentUser | None = None,
    *,
    category_id: int | None = None,
    priority: str | None = None,
    collaborator_ids: list[int] | None = None,
    due_at: datetime | None = None,
    title: str | None = None,
    ai_generate: bool = False,
    source: str = "alert",
    task_type: str = TASK_TYPE_OPS,
) -> Task:
    """**预警转任务**：供 backend-2 的 `POST /alerts/{id}/to-task` 调用（docs/10 §7、§11.1）。

    约定（backend-2 只需按这个签名调用，不需要了解任务模块内部）::

        from app.modules.task.service import create_task_from_alert
        task = create_task_from_alert(
            db, alert, current_user,          # alert: alert.models.Alert 实例
            category_id=None,                 # 可选，不传按预警类别映射（docs/22 §4.4）
            priority="P2",                    # 可选，默认按预警级别映射
            collaborator_ids=[12, 15],        # 可选
            due_at=None,                      # 可选，aware/naive UTC 均可（内部统一转 UTC）
            ai_generate=True,                 # 可选：建单后调用方再补 AI（本函数**不发网络请求**）
        )
        db.commit()                           # 事务边界由调用方控制（本函数只 flush）

    行为：
    - 标题默认取 `alert.title`，主责人默认 `alert.owner_id / assignee_id`（都没有则用 `user.id`）；
    - **分类**：显式 `category_id` 优先；否则按预警类别映射（`CATEGORY_FOR_ALERT_CATEGORY`，
      如 `VOLUME_ABNORMAL → 运维/数据治理`、`SPECIAL → 专项/其他工作`）；
    - 正文由**分类模板渲染**生成（即使 AI 不可用也一定有初稿），`from_alert_id=alert.id`；
    - 同时写 `task_alert` 关联、活动流、审计，并回调 backend-2 的 `mark_task_created`（存在则调用）；
    - 幂等：若该预警已转过任务（`task_alert` 已有记录且任务未关闭），直接返回已有任务。
    - **不**发起 AI 调用；需要 AI 初稿时调用方在事务内 `await ai_service.generate_task_draft(...)`
      并写回正文（参考 `app.modules.task.router.create_task` 的实现）。
    """
    alert_id = int(getattr(alert, "id", 0) or 0)
    if not alert_id:
        raise validation_error("alert.id 不能为空")

    existing = _task_of_alert(db, alert_id)
    if existing is not None and existing.status != TASK_STATUS_CLOSED:
        return existing

    # 注意：这里的 `alert_category` 是**预警类别**（alert.category，属 alert 模块），
    # 不是任务分类（task.category_id）。docs/22 §7.2 明确要求改名以免与新口径混淆。
    alert_category = _alert_category_of(alert)
    # 预警类别映射出来的分类可能是一级 project（SPECIAL → 专项/其他工作），因此必须在
    # task_type 定稿之后再解析分类；显式 category_id 时同样以分类的一级为准（建单一致性）
    resolved_category_id = category_id
    if not resolved_category_id:
        code = cat.alert_default_category_code(alert_category)
        mapped = cat.get_category_by_code_any(db, code)
        if mapped is not None:
            resolved_category_id = int(mapped.id)
    # 分类一级与任务类型必须一致（docs/22 §4.4）：无论分类是「按预警类别映射」还是「调用方显式传入」，
    # 不一致都必须**由分类一级决定 task_type**，否则 `create_task()` 会抛 422 `CATEGORY_TYPE_MISMATCH`。
    # 本函数的调用方（alert 的 to-task、worker）并不了解分类一级，传入的 `task_type` 默认值
    # (`TASK_TYPE_OPS`) 不该压过用户选的专项分类——这正是"SPECIAL 预警必须建专项任务"的落点。
    if resolved_category_id:
        picked = cat.get_category(db, int(resolved_category_id))
        if picked is not None:
            task_type = picked.task_type or TASK_TYPE_OPS
    prio = priority or _alert_severity_priority(alert)
    # alert 模型的负责人字段是 assignee_id（docs/04）；这里兼容 owner_id 命名
    owner_id = getattr(alert, "owner_id", None) or getattr(alert, "assignee_id", None) or (user.id if user else None)
    if user is None:
        user = _system_user(owner_id)
        if not owner_id:
            raise validation_error("预警未指定处理人，且调用方未传 current_user，无法确定任务主责人")

    # docs/18 §4.7：操作人优先作为接收人；预警原 assignee_id 落到处理人，状态直接 assigned
    alert_assignee = getattr(alert, "assignee_id", None) or getattr(alert, "owner_id", None)
    reporter_name = _alert_owner_name(db, alert) or (getattr(alert, "assignee_name", None) or "") or "预警"
    reporter_org = _alert_resource_category(db, alert)
    task = create_task(
        db,
        user,
        title=title or getattr(alert, "title", None) or f"预警 {alert_id} 处置",
        priority=prio,
        category_id=resolved_category_id,
        resource_id=getattr(alert, "resource_id", None),
        owner_id=owner_id,
        collaborator_ids=collaborator_ids or [],
        due_at=_parse_dt(due_at) if isinstance(due_at, str) else due_at,
        source=source,
        from_alert_id=alert_id,
        description=getattr(alert, "message", None),
        reporter_name=str(reporter_name),
        reporter_org=reporter_org,
        receive_by_self=True,
        assignee_id=int(alert_assignee) if alert_assignee else None,
        task_type=task_type,
    )
    add_activity(
        db,
        task.id,
        user.id,
        "from_alert",
        {
            "alert_id": alert_id,
            "alert_no": getattr(alert, "alert_no", None),
            # activity 里仍记**预警类别**（alert.category），与新任务分类（category_id）不是一回事
            "category": alert_category,
            "severity": getattr(alert, "severity", None),
        },
    )
    db.flush()
    return task


def _task_of_alert(db: Session, alert_id: int) -> Task | None:
    task_id = db.execute(select(TaskAlert.task_id).where(TaskAlert.alert_id == alert_id).order_by(TaskAlert.task_id.desc())).scalars().first()
    if task_id is None:
        return None
    return db.get(Task, task_id)


def _alert_category_of(alert: Any) -> str:
    value = getattr(alert, "category", None) or getattr(alert, "rule_type", None) or ""
    if isinstance(value, str):
        return value.upper()
    return str(value)


def _alert_severity_priority(alert: Any) -> str:
    sev = getattr(alert, "severity", None)
    code = parse_priority(sev)
    if code in PRIORITIES:
        return code
    return "P2"


def _system_user(owner_id: int | None) -> CurrentUser:
    """无登录用户时（worker 建单）构造一个"系统"身份；`owner_id` 为空时退化为 0。"""
    return CurrentUser(
        id=int(owner_id or 0),
        username="system",
        display_name="系统",
        org_id=None,
        is_admin=True,
        roles=[],
        permissions={"*"},
        data_scope="ALL",
    )


# ====================================================================== 评论 / 活动
def list_comments(db: Session, user: CurrentUser, task_id: int, params: PageParams) -> dict[str, Any]:
    get_task_or_404(db, task_id, user)
    stmt = select(TaskComment).where(TaskComment.task_id == task_id)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(stmt, TaskComment, params.sort or "created_at", allowed={"id", "created_at"}).offset(params.offset).limit(params.limit)
    rows = list(db.execute(stmt).scalars().all())
    names = user_name_map(db, [r.user_id for r in rows])
    return make_page(
        [
            {
                "id": r.id,
                "task_id": r.task_id,
                "user_id": r.user_id,
                "user_name": names.get(r.user_id) or f"#{r.user_id}",
                "content": r.content,
                "parent_id": r.parent_id,
                "created_at": as_iso(r.created_at),
            }
            for r in rows
        ],
        total,
        params,
    )


def add_comment(db: Session, user: CurrentUser, task_id: int, content: str, parent_id: int | None = None) -> dict[str, Any]:
    row = get_task_or_404(db, task_id, user)
    content = (content or "").strip()
    if not content:
        raise validation_error("评论内容不能为空")
    comment = TaskComment(task_id=task_id, user_id=user.id, content=content[:5000], parent_id=parent_id, created_at=now_utc())
    db.add(comment)
    db.flush()
    add_activity(db, row.id, user.id, ACT_COMMENT, {"comment_id": comment.id, "excerpt": content[:60]})
    db.flush()
    # @成员 通知
    mentioned = _parse_mentions(db, content)
    targets = set(mentioned) | (member_ids_of(db, row.id) - {user.id})
    if targets:
        _notify(db, user_ids=list(targets), title=f"任务评论：{row.task_no}", content=f"{user.display_name}：{content[:80]}", biz_id=row.id, link=f"/task/{row.id}")
    return {
        "id": comment.id,
        "task_id": task_id,
        "user_id": user.id,
        "user_name": user.display_name,
        "content": comment.content,
        "parent_id": parent_id,
        "created_at": as_iso(comment.created_at),
    }


def delete_comment(db: Session, user: CurrentUser, task_id: int, comment_id: int) -> dict[str, Any]:
    """删除评论（前端「评论」页签的删除按钮）。

    口径：评论作者本人可删；任务管理员 / 主责人 / 创建人可删（协同治理）。
    """
    row = get_task_or_404(db, task_id, user)
    comment = db.get(TaskComment, comment_id)
    if comment is None or comment.task_id != task_id:
        raise not_found("评论")
    may_manage = user.is_admin or row.owner_id == user.id or row.created_by == user.id
    if comment.user_id != user.id and not may_manage:
        raise forbidden("只能删除自己的评论")
    db.delete(comment)
    db.flush()
    add_activity(db, row.id, user.id, ACT_COMMENT, {"deleted_comment_id": comment_id})
    db.flush()
    return {"ok": True, "id": comment_id}


def _parse_mentions(db: Session, content: str) -> set[int]:
    """解析 `@张三 李四` 形式的提及（按显示名匹配）。"""
    import re

    found: set[int] = set()
    try:
        from app.modules.user.models import SysUser
    except ImportError:  # pragma: no cover
        return found
    for m in re.finditer(r"@([\u4e00-\u9fa5A-Za-z0-9_\-]{2,20})", content or ""):
        name = m.group(1)
        uid = db.execute(select(SysUser.id).where(SysUser.display_name == name).limit(1)).scalar()
        if uid:
            found.add(int(uid))
    return found


def add_activity(db: Session, task_id: int, user_id: int | None, action: str, detail: dict | None = None) -> TaskActivity:
    act = TaskActivity(task_id=task_id, user_id=user_id, action=action, detail=detail or {}, created_at=now_utc())
    db.add(act)
    db.flush()
    return act


def list_activity(db: Session, task_id: int, *, params: PageParams | None = None, limit: int = 50) -> dict[str, Any]:
    stmt = select(TaskActivity).where(TaskActivity.task_id == task_id)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    if params is not None:
        stmt = stmt.offset(params.offset).limit(params.limit)
        page_params = params
    else:
        stmt = stmt.limit(limit)
        page_params = PageParams(page=1, page_size=limit, sort="created_at")
    rows = list(db.execute(stmt.order_by(TaskActivity.created_at.desc(), TaskActivity.id.desc())).scalars().all())
    names = user_name_map(db, [r.user_id for r in rows])
    items = [
        {
            "id": r.id,
            "user_id": r.user_id,
            "user_name": names.get(r.user_id) if r.user_id else "系统",
            "action": r.action,
            "detail": r.detail,
            "created_at": as_iso(r.created_at),
        }
        for r in rows
    ]
    return make_page(items, total, page_params)


# ====================================================================== 分享
def create_share(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    expire_hours: int | None = None,
    passcode: str | None = None,
    mask_sensitive: bool = True,
    watermark: bool = True,
    allow_download: bool = False,
    include_comments: bool = False,
    max_views: int | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    from app.core.security import hash_password, new_share_token

    row = get_task_or_404(db, task_id, user)
    if not user.has("task:share") and not user.is_admin:
        raise forbidden("缺少权限：task:share")
    if expire_hours is None:
        expire_hours = int(settings.SHARE_DEFAULT_EXPIRE_HOURS or 168)
    expire_hours = int(expire_hours)
    if expire_hours < 0:
        raise validation_error("有效期不能为负")
    expire_at = (now_utc() + timedelta(hours=expire_hours)) if expire_hours > 0 else None
    token, token_hash = new_share_token()
    share = TaskShare(
        task_id=task_id,
        token_hash=token_hash,
        token_prefix=token[:8],
        passcode_hash=hash_password(passcode) if passcode else None,
        include_comments=bool(include_comments),
        mask_sensitive=bool(mask_sensitive),
        watermark=bool(watermark),
        allow_download=bool(allow_download),
        expire_at=expire_at,
        max_views=max_views,
        view_count=0,
        visit_log=True,
        created_by=user.id,
        created_at=now_utc(),
    )
    db.add(share)
    db.flush()
    add_activity(db, task_id, user.id, ACT_SHARE, {"share_id": share.id, "expire_at": as_iso(expire_at), "passcode": bool(passcode)})
    _audit(db, user, "task.share", "task", task_id, after={"share_id": share.id, "expire_at": as_iso(expire_at), "mask": mask_sensitive})
    db.flush()
    base = (base_url or settings.APP_BASE_URL or "").rstrip("/")
    return {
        "id": share.id,
        "token": token,
        # 前端使用 hash 路由：/s/{token} 对应 `#/s/{token}`（Nginx 无需 try_files 也能直接打开）
        "url": f"{base}/#/s/{token}",
        "token_prefix": share.token_prefix,
        "expire_at": as_iso(share.expire_at),
        "view_count": 0,
        "has_passcode": bool(passcode),
        "mask_sensitive": share.mask_sensitive,
        "watermark": share.watermark,
        "allow_download": share.allow_download,
        "created_at": as_iso(share.created_at),
    }


def list_shares(db: Session, user: CurrentUser, task_id: int) -> list[dict[str, Any]]:
    get_task_or_404(db, task_id, user)
    rows = db.execute(select(TaskShare).where(TaskShare.task_id == task_id).order_by(TaskShare.created_at.desc())).scalars().all()
    names = user_name_map(db, [r.created_by for r in rows])
    now = now_utc()
    return [
        {
            "id": r.id,
            "token_prefix": r.token_prefix,
            "url": None,  # 明文 token 只在创建时返回一次
            "has_passcode": bool(r.passcode_hash),
            "mask_sensitive": bool(r.mask_sensitive),
            "watermark": bool(r.watermark),
            "allow_download": bool(r.allow_download),
            "include_comments": bool(r.include_comments),
            "expire_at": as_iso(r.expire_at),
            "view_count": r.view_count,
            "max_views": r.max_views,
            "created_by": r.created_by,
            "created_by_name": names.get(r.created_by),
            "created_at": as_iso(r.created_at),
            "revoked_at": as_iso(r.revoked_at),
            "status": "revoked"
            if r.revoked_at
            else ("expired" if (r.expire_at and r.expire_at <= now) else "active"),
        }
        for r in rows
    ]


def revoke_share(db: Session, user: CurrentUser, share_id: int) -> dict[str, Any]:
    share = db.get(TaskShare, share_id)
    if share is None:
        raise not_found("分享链接")
    row = db.get(Task, share.task_id)
    if row is None:
        raise not_found("任务")
    if share.created_by != user.id and row.owner_id != user.id and not user.is_admin:
        raise forbidden("只能撤销自己创建或管理范围内的分享链接")
    if share.revoked_at is None:
        share.revoked_at = now_utc()
        db.flush()
        add_activity(db, share.task_id, user.id, ACT_SHARE, {"action": "revoke", "share_id": share_id})
        _audit(db, user, "task.share_revoke", "task", share.task_id, after={"share_id": share_id})
        db.flush()
    return {"ok": True, "id": share_id, "revoked_at": as_iso(share.revoked_at)}


# ------------------------------------------------------------------ 免登录访问
PASSCODE_RATE_LIMIT = 5  # 次 / 分钟（docs/07 §6.2）
PASSCODE_WINDOW_SEC = 60


def _find_share(db: Session, token: str) -> TaskShare:
    from app.core.security import sha256_text

    if not token:
        raise AppError("SHARE_NOT_FOUND", "分享链接不存在", 404)
    share = db.execute(select(TaskShare).where(TaskShare.token_hash == sha256_text(token))).scalars().first()
    if share is None:
        raise AppError("SHARE_NOT_FOUND", "分享链接不存在或已失效", 404)
    return share


def _assert_share_alive(share: TaskShare) -> None:
    now = now_utc()
    if share.revoked_at is not None:
        raise AppError("SHARE_EXPIRED", "分享链接已被撤销", 410, {"reason": "revoked"})
    if share.expire_at is not None and share.expire_at <= now:
        raise AppError("SHARE_EXPIRED", "分享链接已过期", 410, {"reason": "expired", "expire_at": as_iso(share.expire_at)})
    if share.max_views is not None and share.view_count >= share.max_views:
        raise AppError("SHARE_EXPIRED", "分享链接访问次数已达上限", 410, {"reason": "max_views"})


def public_share_view(
    db: Session,
    token: str,
    *,
    passcode: str | None = None,
    increase_view: bool = True,
    visitor_ip: str | None = None,
    verify_only: bool = False,
) -> dict[str, Any]:
    """免登录查看分享内容。口令校验（限速 5 次/分钟）→ 脱敏 → Markdown 渲染。"""
    from app.core.cache import incr_window
    from app.core.security import verify_password
    from app.modules.task.markdown_render import mask_sensitive_text, render_markdown

    share = _find_share(db, token)
    _assert_share_alive(share)
    if share.passcode_hash:
        if not passcode:
            raise AppError("PASSCODE_REQUIRED", "该分享需要访问口令", 401, {"has_passcode": True})
        bucket = f"share:pass:{share.id}:{visitor_ip or '-'}"
        count = incr_window(bucket, PASSCODE_WINDOW_SEC)
        if count > PASSCODE_RATE_LIMIT:
            raise AppError("RATE_LIMITED", "口令尝试过于频繁，请稍后再试", 429, {"retry_after": PASSCODE_WINDOW_SEC})
        if not verify_password(passcode, share.passcode_hash):
            raise AppError("PASSCODE_INVALID", "访问口令不正确", 403, {"remain": max(PASSCODE_RATE_LIMIT - count, 0)})

    task = db.get(Task, share.task_id)
    if task is None:
        raise AppError("SHARE_EXPIRED", "关联任务已不存在", 410)

    if increase_view:
        share.view_count = int(share.view_count or 0) + 1
        db.flush()

    source = task.content_md or ""
    html = render_markdown(source, mask=bool(share.mask_sensitive))
    if share.mask_sensitive:
        # 标题/元信息也脱敏
        title = mask_sensitive_text(task.title)
    else:
        title = task.title

    names = user_name_map(db, [task.owner_id, share.created_by])
    category_info = _category_map(db, [task.category_id]).get(int(task.category_id or 0)) or {}
    data = {
        "task_no": task.task_no,
        "title": title,
        "status": task.status,
        "priority": task.priority,
        # 旧 `category` 已删除（docs/22 §7.2），分享页展示「运维任务 / 数据接入」分类路径
        "category_id": category_info.get("category_id"),
        "category_name": category_info.get("category_name"),
        "category_path": category_info.get("category_path"),
        "owner_name": names.get(task.owner_id),
        "created_by_name": names.get(share.created_by),
        "created_at": as_iso(task.created_at),
        "updated_at": as_iso(task.updated_at),
        "expire_at": as_iso(share.expire_at),
        "content_version": task.content_version,
        "content_html": html,
        "watermark": bool(share.watermark),
        "watermark_text": "内部资料 · 请勿外传",
        "mask_sensitive": bool(share.mask_sensitive),
        "allow_download": bool(share.allow_download),
        "include_comments": bool(share.include_comments),
        "view_count": share.view_count,
        "notice": "内网链接，请勿外传",
    }
    if verify_only:
        data["ok"] = True
    if share.include_comments:
        data["comments"] = _public_comments(db, task.id)
    if share.allow_download:
        data["download_md"] = task.content_md or ""
    return data


def _public_comments(db: Session, task_id: int) -> list[dict[str, Any]]:
    rows = db.execute(select(TaskComment).where(TaskComment.task_id == task_id).order_by(TaskComment.created_at.asc()).limit(100)).scalars().all()
    names = user_name_map(db, [r.user_id for r in rows])
    return [
        {"id": r.id, "user_name": names.get(r.user_id), "content": r.content, "created_at": as_iso(r.created_at)}
        for r in rows
    ]



# ====================================================================== 置顶（需求 1）
def set_pin(db: Session, user: CurrentUser, task_id: int, *, pinned: bool) -> dict[str, Any]:
    """置顶 / 取消置顶（**用户维度**）。

    - `task.pinned_by` 记录"谁置顶的"，列表排序只把 `pinned_by == 当前用户` 的排最前，
      因此 A 置顶不会影响 B 的列表；
    - 同一条任务**只有一个置顶人**：B 置顶时改 `pinned_by = B`，A 的置顶随之失效
      （单字段实现的取舍：需求是"置顶某条任务"，不是"每人各自置顶同一任务"）。
    - 权限：能看见这条任务就能置顶（`can_view`），不需要额外的操作权限 ——
      置顶只是个人视图偏好，不改任务数据、不发通知、不写处理记录。
    """
    row = get_task_or_404(db, task_id, user)
    if pinned:
        row.pinned_at = now_utc()
        row.pinned_by = user.id
    else:
        # 取消置顶：只有置顶人本人（或管理员）能取消，避免把别人的置顶干掉
        if row.pinned_by is not None and row.pinned_by != user.id and not user.is_admin:
            raise forbidden("只有置顶人可以取消置顶")
        row.pinned_at = None
        row.pinned_by = None
    db.flush()
    return {"id": row.id, "task_no": row.task_no, "pinned": pinned, "pinned_at": as_iso(row.pinned_at)}


# ====================================================================== 批量处理（需求 2）
#: 允许批量的动作（与 flow.flow_<action> 一一对应）
#: ⚠️ 第 13 轮新增的 stop / suspend / resume **不进批量**：批量表要求"单一前置状态"，
#: 而挂起/停止跨多个起状态；且这三个都是"整张单定性"的操作，逐张确认更稳妥。
BATCH_ACTIONS: tuple[str, ...] = ("receive", "assign", "confirm", "reject")
#: 单次批量上限：太多会让"逐单事务 + 逐单通知"耗时过长，且前端勾选超过一屏也没意义
BATCH_MAX_ITEMS = 100

#: **每个批量动作要求的前置状态**（需求 v2.2）。
#: 批量操作的前提是"勾选的任务处于同一状态、且该状态能执行这个动作"——
#: 混合状态里一定有一部分会失败，与其让用户提交后看一堆失败原因，不如**提交前就拦住**。
#: 这里的值与 `flow.py` 里各动作的 `if row.status != X` 判定必须一致（有测试守）。
BATCH_ACTION_FROM_STATUS: dict[str, str] = {
    "receive": TASK_STATUS_PENDING_RECEIVE,  # 待接收 → 批量接收
    "assign": TASK_STATUS_RECEIVED,  # 已接收 → 批量派发
    "confirm": TASK_STATUS_RESOLVED,  # 待确认 → 批量确认
    "reject": TASK_STATUS_RESOLVED,  # 待确认 → 批量打回
    # 挂起/恢复（第 13 轮）：挂起跨多个起状态（见 flow.flow_suspend），因此**不进**批量表——
    # 批量只接受"单一前置状态"的动作，硬塞进这里会让 precheck 误判。
    # 批量挂起不是高频需求，单张操作即可。
}
#: 状态的中文名（报错要用，别让用户看到 pending_receive）
BATCH_STATUS_LABELS: dict[str, str] = {
    TASK_STATUS_PENDING_RECEIVE: "待接收",
    TASK_STATUS_RECEIVED: "已接收",
    TASK_STATUS_ASSIGNED: "已派发",
    TASK_STATUS_PROCESSING: "处理中",
    TASK_STATUS_SUSPENDED: "已挂起",
    TASK_STATUS_RESOLVED: "待确认",
    TASK_STATUS_CLOSED: "已关闭",
}


def batch_capability(status: str | None) -> list[str]:
    """某个任务状态下**允许**的批量动作（前端据此禁用按钮）。"""
    if not status:
        return []
    return [a for a, need in BATCH_ACTION_FROM_STATUS.items() if need == status]


def batch_precheck(db: Session, user: CurrentUser, *, task_ids: list[int]) -> dict[str, Any]:
    """勾选任务的**批量可操作性预检**（需求 v2.2，前端据此启用/禁用按钮）。

    返回：
        {
          "same_status": true,          # 勾选的任务是否同一状态
          "status": "resolved",         # 同一状态时的状态值（不一致时为 null）
          "status_label": "待确认",
          "statuses": {"待确认": 3, "处理中": 1},   # 不一致时各状态的条数分布
          "available_actions": ["confirm", "reject"],  # 同一状态时该状态允许的批量动作
          "blocked_reason": "",         # 不可批量时的中文原因（直接可展示）
          "total": 4
        }
    """
    ids = [int(i) for i in (task_ids or []) if i]
    if not ids:
        return {
            "same_status": False,
            "status": None,
            "status_label": "",
            "statuses": {},
            "available_actions": [],
            "blocked_reason": "请先勾选任务",
            "total": 0,
        }
    rows = db.execute(select(Task.id, Task.status).where(Task.id.in_(ids))).all()
    found = {r[0]: r[1] for r in rows}
    if len(found) != len(set(ids)):
        return {
            "same_status": False,
            "status": None,
            "status_label": "",
            "statuses": {},
            "available_actions": [],
            "blocked_reason": "有任务已被删除或你无权查看，请刷新后重试",
            "total": len(ids),
        }
    dist: dict[str, int] = {}
    for st in found.values():
        label = BATCH_STATUS_LABELS.get(st, st)
        dist[label] = dist.get(label, 0) + 1
    if len(dist) > 1:
        return {
            "same_status": False,
            "status": None,
            "status_label": "",
            "statuses": dist,
            "available_actions": [],
            "blocked_reason": f"勾选的任务状态不一致（{'、'.join(f'{k} {v} 条' for k, v in dist.items())}），批量操作要求同一状态",
            "total": len(ids),
        }
    only = next(iter(found.values()))
    actions = batch_capability(only)
    label = BATCH_STATUS_LABELS.get(only, only)
    # 批量派发额外排除"已有实施步骤"的任务（需求 v2.4）：这类任务的实施人由步骤指派决定，
    # 整单派发会与步骤指派冲突。若勾选里**全部**都有子任务，就不提供批量派发。
    with_sub = 0
    if "assign" in actions:
        stats = _subtask_stats_map(db, list(ids))
        with_sub = sum(1 for i in ids if int((stats.get(int(i)) or {}).get("total", 0) or 0) > 0)
        if with_sub >= len(ids):
            actions = [a for a in actions if a != "assign"]
    return {
        "same_status": True,
        "status": only,
        "status_label": label,
        "statuses": dist,
        "available_actions": actions,
        "blocked_reason": "" if actions else f"「{label}」状态的任务没有可用的批量操作",
        "has_subtasks": with_sub,
        "total": len(ids),
    }


def batch_flow(
    db: Session,
    user: CurrentUser,
    *,
    action: str,
    task_ids: list[int],
    assignee_id: int | None = None,
    reason: str | None = None,
    comment: str | None = None,
    request: Any | None = None,
) -> dict[str, Any]:
    """批量执行流程动作（接收 / 派发 / 确认 / 打回）。

    **核心原则：逐单独立处理，单条失败不影响其它条。**

    为什么不能整批一个事务：任务流程是"双闸门"设计（角色级操作权限 ∩ 任务级资格判定），
    一批里必然混着"我没资格处理的单"（状态不对、不是接收人、处理人想确认自己的单）。
    整批回滚会让用户一条都办不成，还得逐条试错才知道哪条不行。
    因此这里对每条任务单独 try + 独立 savepoint，**逐单提交并回传结果**，
    前端按"成功 N 条 / 失败 M 条 + 每条的失败原因"展示。

    返回：
        {
          "action": "receive",
          "total": 10, "success": 7, "failed": 3,
          "succeeded": [{"id":1,"task_no":"TSK-...","status":"received"}],
          "failed_items": [{"id":2,"task_no":"TSK-...","code":"INVALID_TRANSITION","message":"..."}]
        }
    """
    from app.modules.task import flow as flow_service

    if action not in BATCH_ACTIONS:
        raise validation_error(f"不支持的批量动作：{action}（仅支持 {'/'.join(BATCH_ACTIONS)}）")
    ids = [int(i) for i in (task_ids or []) if i]
    # 去重但保序
    seen: set[int] = set()
    ids = [i for i in ids if not (i in seen or seen.add(i))]
    if not ids:
        raise validation_error("请至少选择一条任务")
    if len(ids) > BATCH_MAX_ITEMS:
        raise validation_error(f"单次最多批量 {BATCH_MAX_ITEMS} 条，请分批处理", {"max": BATCH_MAX_ITEMS})
    if action == "assign" and not assignee_id:
        raise validation_error("批量派发需要指定处理人")

    # ---- 状态闸门（需求 v2.2）：勾选的任务必须**同一状态**，且该状态能执行本动作 ----
    # 注意：**只对存在的任务做状态判定**；不存在的 id 交给下面的逐单处理报 NOT_FOUND，
    # 否则一条脏 id 会让整批 422（用户在界面上勾的都是列表里的行，理论上不会出现，
    # 但并发删除/跨页勾选可能造成，不该因此废掉整批）。
    required = BATCH_ACTION_FROM_STATUS[action]
    status_map = dict(db.execute(select(Task.id, Task.status).where(Task.id.in_(ids))).all())
    existing = [i for i in ids if i in status_map]
    statuses = {status_map[i] for i in existing}
    if len(statuses) > 1:
        detail = {}
        for st in sorted(statuses):
            detail[BATCH_STATUS_LABELS.get(st, st)] = [i for i in ids if status_map[i] == st]
        raise validation_error(
            f"勾选的任务状态不一致（{'、'.join(BATCH_STATUS_LABELS.get(s, s) for s in sorted(statuses))}），"
            "批量操作要求勾选的任务处于同一状态，请只勾选同状态的任务",
            {"statuses": detail, "action": action},
        )
    actual = statuses.pop() if statuses else None
    if actual is not None and actual != required:
        raise validation_error(
            f"当前选中任务的状态是「{BATCH_STATUS_LABELS.get(actual, actual)}」，"
            f"不能执行「{ACTION_LABELS.get(action, action)}」——"
            f"该操作只适用于「{BATCH_STATUS_LABELS.get(required, required)}」状态的任务",
            {"status": actual, "required": required, "action": action},
        )

    # 预取任务号，便于失败时也回传可读的单号
    no_map = dict(db.execute(select(Task.id, Task.task_no).where(Task.id.in_(ids))).all())

    succeeded: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for tid in ids:
        task_no = no_map.get(tid)
        try:
            # 每条一个 savepoint：失败的改动随 savepoint 回滚，不影响已成功的以及后续的
            with db.begin_nested():
                if action == "receive":
                    out = flow_service.flow_receive(db, user, tid, request=request)
                elif action == "assign":
                    # 有子任务的任务不允许整单派发（需求 v2.4），单条拒绝、不拖垮整批
                    out = flow_service.flow_assign(db, user, tid, assignee_id=int(assignee_id or 0), request=request)
                elif action == "confirm":
                    out = flow_service.flow_confirm(db, user, tid, comment=comment, request=request)
                else:  # reject
                    out = flow_service.flow_reject(db, user, tid, reason=reason, request=request)
            succeeded.append({"id": tid, "task_no": out.get("task_no", task_no), "status": out.get("status")})
        except AppError as exc:
            failed.append(
                {
                    "id": tid,
                    "task_no": task_no,
                    "code": exc.code,
                    "message": exc.message,
                    "detail": exc.detail,
                }
            )
        except Exception as exc:  # noqa: BLE001 - 单条异常不能拖垮整批
            logger.warning("批量 %s 处理任务 %s 失败：%s", action, tid, exc)
            failed.append(
                {"id": tid, "task_no": task_no, "code": "INTERNAL_ERROR", "message": f"处理失败：{exc.__class__.__name__}"}
            )
    db.flush()
    return {
        "action": action,
        "total": len(ids),
        "success": len(succeeded),
        "failed": len(failed),
        "succeeded": succeeded,
        "failed_items": failed,
    }


__all__ = [
    "ACTION_LABELS",
    "ACTION_PERM_CODES",
    "LEGACY_TRANSITIONS",
    "OPS_ACTIONS",
    "OPS_TRANSITIONS",
    "TRANSITIONS",
    "build_flow",
    "delete_template",
    "flow_assign",
    "flow_add_progress",
    "flow_cancel",
    "flow_confirm",
    "flow_receive",
    "flow_reject",
    "flow_reopen",
    "flow_start",
    "flow_stop",
    "flow_submit",
    "flow_suspend",
    "flow_resume",
    "can_stop_task",
    "can_suspend_task",
    "can_resume_task",
    "task_action_capability",
    "member_overview",
    "set_members",
    "list_progress",
    "transitions_for",
    "acquire_lock",
    "create_task_from_alert",
    "add_comment",
    "add_members",
    "autosave",
    "change_status",
    "create_share",
    "create_task",
    "create_version",
    "diff_versions",
    "get_edit_log",
    "get_task",
    "heartbeat_lock",
    "list_edit_logs",
    "list_tasks",
    "list_versions",
    "public_share_view",
    "release_lock",
    "request_lock",
    "restore_version",
    "revoke_share",
    "save_version",
    "scope_clause",
    "set_pin",
    "batch_flow",
    "batch_precheck",
    "batch_capability",
    "BATCH_ACTION_FROM_STATUS",
    "BATCH_STATUS_LABELS",
    "BATCH_ACTIONS",
    "BATCH_MAX_ITEMS",
    "MAX_PROGRESS_ATTACHMENTS",
    "MAX_TASK_ATTACHMENTS",
    "MAX_COLLABORATORS",
    "TASK_SORT_FIELDS",
    "DEFAULT_TASK_SORT",
]
