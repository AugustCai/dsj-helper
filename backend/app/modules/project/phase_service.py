"""专项「期 / 里程碑」业务层（docs/20 §3.2 / §7.2 / §7.3）。

设计要点（改代码前必读）：

1. **期是任务汇总门槛，不是工单实施步骤**。粒度不同（docs/20 §3.2 末注）：
   里程碑 = 一段时间内几十上百个任务的"全部闭环"判定；实施步骤是单张工单内的执行拆解。

2. **任务可见性维持"参与口径"（用户决策 D2）**：本期**不改** `task.service.scope_clause()` /
   `can_view()` 一行。所以：
   - 期详情里的任务列表只给**调用者可见**的那部分（内部走 `task_service.list_tasks(project_id=...)`）；
   - 计数（`task_total/task_done`）是**聚合数字**，对全成员可见也不泄露任务细节；
   - 达成通知**只含聚合信息**，绝不带任务标题 / 处理人 / 问题描述（带标题 = 绕过可见性）。

3. **钩子失败不得影响主流程**：`on_task_closed` / `on_task_phase_changed` 是给任务流转接入的，
   任务确认完成是业务主线，里程碑判定只是副作用——内部 try/except + `logger.warning`，
   **永不向上抛**；worker 的 `recalc_all_phases` 每日兜底重算。

4. **权限双闸门**：路由层 `require_action("proj.phase.manage")`（角色级）+
   本文件 `assert_can_manage(db, project, user)`（人级：负责人 / 专项管理员 / 管理员）。
"""
from __future__ import annotations

from datetime import date
from typing import Any, Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError, forbidden, not_found, validation_error
from app.core.logging import get_logger
from app.core.permissions import SCOPE_ALL, CurrentUser, team_user_ids
from app.core.timeutil import as_iso, now_utc
from app.modules.project.phase_models import (
    ACHIEVED_SOURCE_AUTO,
    ACHIEVED_SOURCE_MANUAL,
    PHASE_KIND_EXECUTION,
    PHASE_KIND_MAINTENANCE,
    PHASE_KINDS,
    PHASE_STATUS_ACHIEVED,
    PHASE_STATUS_ACTIVE,
    PHASE_STATUS_CLOSED,
    PHASE_STATUS_FINISHED,
    PHASE_STATUS_PLANNED,
    PHASE_STATUSES,
    ProjectPhase,
)

logger = get_logger(__name__)

#: 通知里跳转的目标（前端 hash 路由：专项详情的「期与里程碑」tab）
PHASE_LINK = "/project/{project_id}?tab=phases"


# ====================================================================== 小工具
def _err(code: str, msg: str, status: int, detail: dict[str, Any] | None = None) -> AppError:
    """自定义错误码（docs/20 §9.7）：`conflict()` 只能给 409，这里需要 422/410 等。"""
    return AppError(code, msg, status, detail)


def _d(v: Any) -> date | None:
    """把入参归一成 `date`（接受 date / 'YYYY-MM-DD' / 空）。"""
    if v is None or v == "":
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError as exc:
        raise validation_error(f"日期格式应为 YYYY-MM-DD：{v}") from exc


def _text(v: Any, limit: int | None = None) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    return s[:limit] if limit else s


# ====================================================================== 权限 / 能力
def _project_or_404(db: Session, project_id: int, user: CurrentUser | None = None):
    """专项可见性判定复用 `project.service.get_project`（不可见抛 404，防探测）。"""
    from app.modules.project.service import get_project

    return get_project(db, project_id, user)


def _caps(db: Session, project, user: CurrentUser) -> set[str] | None:
    """取专项能力集（`project.service._capability`）。

    返回 None 表示**能力判定不可用**（同伴实现未就绪/异常）：调用方据此降级为
    "负责人 + 管理员"的旧口径。降级只用于兼容，**不得**因此放宽到普通成员。
    """
    try:
        from app.modules.project.service import _capability  # type: ignore[attr-defined]

        return set(_capability(db, project, user) or set())
    except (ImportError, AttributeError):
        return None
    except Exception as exc:  # noqa: BLE001 - 能力判定异常不能变成 500
        logger.warning("专项能力判定失败，降级为负责人口径：%s", type(exc).__name__)
        return None


def _effective_status(db: Session, project) -> str:
    """专项**生效状态**（含 `expired` 惰性派生）。

    优先用同伴 A 的 `service.effective_status`（它是唯一口径）；没有时退回 DB 的 `status`。
    """
    try:
        from app.modules.project.service import effective_status  # type: ignore[attr-defined]

        return str(effective_status(project) or getattr(project, "status", "active"))
    except Exception:  # noqa: BLE001
        return str(getattr(project, "status", "active") or "active")


def _is_owner_or_admin(db: Session, project, user: CurrentUser) -> bool:
    if getattr(user, "is_admin", False):
        return True
    return project.owner_id == user.id


def assert_can_manage(db: Session, project, user: CurrentUser) -> None:
    """期与里程碑的**人级**写权限：负责人 / 专项管理员 / 系统管理员（双闸门下闸）。

    角色级（`proj.phase.manage`）由路由层的 `require_action` 判定；这里只看"这个人对这张专项"。
    能力集口径见 docs/20 §4.3：`manage_phase` 只给 owner/manager/管理员；
    **归档/到期**的专项在能力层已被砍掉 `manage_phase`（只读），所以此处会 403——
    对"发起期"这类动作，调用方在此之前会先给出更明确的 `PROJECT_ARCHIVED`。
    """
    caps = _caps(db, project, user)
    if caps is not None and "manage_phase" in caps:
        return
    if caps is None and _is_owner_or_admin(db, project, user):
        return
    raise forbidden("仅专项负责人或专项管理员可维护期与里程碑")


# ====================================================================== 成员 / 通知
def project_active_member_ids(db: Session, project_id: int) -> set[int]:
    """专项 **active** 成员的 id 集合。

    `project_member.status` 是同伴 A 本次新增列（docs/20 §3.10）：旧库行回填 `active`；
    若列尚不存在（实现未就绪），退化为"全部成员"（旧语义就是全量，不会多算别人）。
    """
    from app.modules.project.models import Project, ProjectMember

    cols = {c.name for c in ProjectMember.__table__.columns}
    stmt = select(ProjectMember.user_id).where(ProjectMember.project_id == project_id)
    if "status" in cols:
        stmt = stmt.where(ProjectMember.status == "active")
    ids = {int(u) for u in db.execute(stmt).scalars().all() if u}
    owner = db.execute(select(Project.owner_id).where(Project.id == project_id)).scalar()
    if owner:
        ids.add(int(owner))
    return ids


def _notify_achieved(db: Session, phase: ProjectPhase, project, *, revoked: int = 0) -> None:
    """里程碑达成通知：**一条**站内信发给全专项 active 成员 + 负责人。

    ⚠️ 内容**只含聚合信息**：不得出现任何任务标题 / 处理人 / 问题描述——任务按参与口径可见，
    通知带标题等于绕过可见性（docs/20 §3.2 / §7.1 第 3 条）。
    """
    try:
        from app.modules.notify.service import send_inapp

        recipients = project_active_member_ids(db, project.id)
        if not recipients:
            return
        label = f"{project.name} {phase.name}"
        total = int(phase.task_total or 0)
        done = int(phase.task_done or 0)
        content = f"{label}已达成，{done}/{total} 任务闭环"
        if revoked:
            content += f"（含撤销 {revoked} 条）"
        if phase.goal:
            content += f"。里程碑目标：{phase.goal[:120]}"
        send_inapp(
            db,
            sorted(recipients),
            title=f"里程碑达成：{project.name} {phase.name}",
            content=content,
            link=PHASE_LINK.format(project_id=project.id),
            biz_id=phase.id,
        )
    except Exception as exc:  # noqa: BLE001 - 通知失败不影响达成判定
        logger.warning("里程碑达成通知发送失败（phase=%s）：%s", getattr(phase, "id", None), type(exc).__name__)


def _audit(db: Session, user: CurrentUser | None, action: str, phase: ProjectPhase, extra: dict[str, Any] | None = None) -> None:
    """写审计（`audit.service.record` 自身吞异常）。"""
    try:
        from app.modules.audit.service import record

        record(
            db,
            user,
            f"project_phase.{action}",
            target_type="project_phase",
            target_id=phase.id,
            extra={"project_id": phase.project_id, "phase_no": phase.phase_no, "status": phase.status, **(extra or {})},
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("期审计写入失败（phase=%s）：%s", getattr(phase, "id", None), type(exc).__name__)


# ====================================================================== 序列化
def _user_names(db: Session, ids: Iterable[int | None]) -> dict[int, str]:
    rid = {int(i) for i in ids if i}
    if not rid:
        return {}
    from app.modules.user.models import SysUser

    rows = db.execute(select(SysUser.id, SysUser.display_name, SysUser.username).where(SysUser.id.in_(rid))).all()
    return {r[0]: (r[1] or r[2]) for r in rows}


def serialize_phase(db: Session, ph: ProjectPhase, *, names: dict[int, str] | None = None) -> dict[str, Any]:
    names = names if names is not None else _user_names(db, [ph.achieved_by, ph.created_by])
    return {
        "id": ph.id,
        "project_id": ph.project_id,
        "phase_no": ph.phase_no,
        "name": ph.name,
        "goal": ph.goal,
        "acceptance": ph.acceptance,
        "start_at": ph.start_at.isoformat() if isinstance(ph.start_at, date) else ph.start_at,
        "end_at": ph.end_at.isoformat() if isinstance(ph.end_at, date) else ph.end_at,
        "status": ph.status,
        "kind": ph.kind,
        "task_total": int(ph.task_total or 0),
        "task_done": int(ph.task_done or 0),
        "progress": int(ph.progress or 0),
        "achieved_at": as_iso(ph.achieved_at),
        "achieved_by": ph.achieved_by,
        "achieved_by_name": names.get(ph.achieved_by) if ph.achieved_by else None,
        "achieved_source": ph.achieved_source,
        "summary_md": ph.summary_md,
        "created_by": ph.created_by,
        "created_by_name": names.get(ph.created_by) if ph.created_by else None,
        "created_at": as_iso(ph.created_at),
        "updated_at": as_iso(ph.updated_at),
    }


# ====================================================================== 计数 / 自动达成
def _phase_task_rows(db: Session, phase_id: int):
    """期内任务（只取判定需要的列，不加载正文，避免计数时读大字段）。"""
    from app.modules.task.models import Task

    if not hasattr(Task, "task_phase_id"):
        return []
    return db.execute(select(Task.id, Task.status).where(Task.task_phase_id == phase_id)).all()


def _is_closed(status: str | None) -> bool:
    """终态判定：只有 `closed`。创建人撤销（`pending_receive → closed`）同样是 `closed`，
    按口径**计入已完成**（docs/20 §7.3 / 决策 Q5）。"""
    from app.modules.task.models import TASK_STATUS_CLOSED

    return (status or "") == TASK_STATUS_CLOSED


def phase_stats(db: Session, phase_id: int) -> dict[str, int]:
    rows = _phase_task_rows(db, phase_id)
    total = len(rows)
    done = sum(1 for _tid, st in rows if _is_closed(st))
    progress = 0 if total <= 0 else min(100, int(round(done * 100 / total)))
    return {"task_total": total, "task_done": done, "progress": progress}


def recalc_phase(db: Session, phase_id: int) -> dict[str, int] | None:
    """重算期的 `task_total / task_done / progress` 并写回（不提交事务，随调用方提交）。

    返回统计结果；期不存在返回 None。**不抛业务异常**——调用方多是任务流转的副作用。
    """
    ph = db.get(ProjectPhase, phase_id)
    if ph is None:
        return None
    stats = phase_stats(db, phase_id)
    ph.task_total = stats["task_total"]
    ph.task_done = stats["task_done"]
    ph.progress = stats["progress"]
    db.flush()
    return stats


def _mark_achieved(db: Session, ph: ProjectPhase, project, *, source: str, user: CurrentUser | None, revoked: int = 0) -> bool:
    """把期置为 achieved 并落达成信息 + 通知 + 审计。返回是否**发生了状态变化**。"""
    now = now_utc()
    ph.status = PHASE_STATUS_ACHIEVED
    ph.achieved_at = now
    ph.achieved_by = user.id if user is not None else None
    ph.achieved_source = source
    db.flush()
    _notify_achieved(db, ph, project, revoked=revoked)
    _audit(db, user, "achieve" if user is not None else "auto_achieve", ph, {"source": source})
    return True


def try_auto_achieve(db: Session, phase_id: int) -> bool:
    """自动达成判定：`active` ∧ `kind=phase` ∧ 有任务 ∧ 全部 `closed` → `achieved`。

    不成立的条件（都**不自动达成**）：
    - 期不在 `active`（`planned/achieved/closed` 不重复判定）；
    - `kind=maintenance`（维护期长期挂着，不参与"必须达成"，docs/20 §7.3）；
    - `task_total=0`（避免建空期秒达成，须人工 `achieve`）。
    返回是否达成。
    """
    ph = db.get(ProjectPhase, phase_id)
    if ph is None or ph.status != PHASE_STATUS_ACTIVE or ph.kind != PHASE_KIND_EXECUTION:
        return False
    stats = phase_stats(db, phase_id)
    ph.task_total = stats["task_total"]
    ph.task_done = stats["task_done"]
    ph.progress = stats["progress"]
    if stats["task_total"] <= 0 or stats["task_done"] < stats["task_total"]:
        db.flush()
        return False
    project = _project_or_404(db, ph.project_id)
    _mark_achieved(db, ph, project, source=ACHIEVED_SOURCE_AUTO, user=None)
    return True


def recalc_all_phases(db: Session, *, limit: int | None = None) -> dict[str, int]:
    """worker 每日兜底：重算全部未结束期的计数并尝试自动达成（防事务内异常 / 手工改库）。

    只处理 `planned/active`（已达成/已关闭的期计数冻结，避免"达成后又被重算改回去"）。
    返回 `{"scanned": n, "recalculated": n, "achieved": n}`。
    """
    stmt = select(ProjectPhase.id).where(ProjectPhase.status.in_([PHASE_STATUS_PLANNED, PHASE_STATUS_ACTIVE])).order_by(ProjectPhase.id.asc())
    if limit:
        stmt = stmt.limit(int(limit))
    ids = list(db.execute(stmt).scalars().all())
    achieved = 0
    for pid in ids:
        try:
            if try_auto_achieve(db, pid):
                achieved += 1
        except Exception as exc:  # noqa: BLE001 - 单期失败不影响其它期
            logger.warning("期兜底重算失败（phase=%s）：%s", pid, type(exc).__name__)
    return {"scanned": len(ids), "recalculated": len(ids), "achieved": achieved}


# ====================================================================== 任务侧钩子
def on_task_closed(db: Session, task_id: int) -> None:
    """钩子：任务**进入/离开 `closed`** 之后调用（确认完成、创建人撤销、重开）。

    由根在 `task/flow.py` 的 `flow_confirm` / `flow_cancel` / `flow_reopen` 成功后各加一行：

        from app.modules.project.phase_service import on_task_closed
        on_task_closed(db, row.id)

    行为：找出任务所属期 → 重算计数 → 尝试自动达成。
    ⚠️ **任何异常都被吞掉**（`logger.warning`），绝不让人为的里程碑判定弄挂任务确认。
    """
    try:
        from app.modules.task.models import Task

        if not hasattr(Task, "task_phase_id"):
            return
        phase_id = db.execute(select(Task.task_phase_id).where(Task.id == task_id)).scalar()
        if not phase_id:
            return
        recalc_phase(db, int(phase_id))
        try_auto_achieve(db, int(phase_id))
    except Exception as exc:  # noqa: BLE001 - 主流程（任务确认）优先
        # ⚠️ **这里绝不 rollback**：钩子被接在 `flow_confirm` / `flow_cancel` 的事务末尾，
        # 回滚会把同事务内已 flush 的任务状态一并抹掉——那才是真正"影响主流程"。
        # 钩子只做"读 + 重算 + flush"，异常后由调用方的 commit/rollback 与 worker 兜底接管。
        logger.warning("里程碑钩子执行失败（task=%s，不影响任务流转）：%s: %s", task_id, type(exc).__name__, exc)


def on_task_phase_changed(db: Session, task_id: int) -> None:
    """钩子：任务**归属期变更**之后调用（落入期 / 移出期 / 改挂专项）。

    由根在任务更新接口（`PATCH /tasks/{id}`）的 `project_id` / `task_phase_id` 变更之后加一行：

        from app.modules.project.phase_service import on_task_phase_changed
        on_task_phase_changed(db, row.id)

    行为：重算任务**当前所属期**的计数并尝试自动达成。移出期时旧期已无该任务，
    其计数由本函数的调用方（`remove_phase_tasks` 等）就地重算；这里只保证新归属期正确。
    同样**不抛异常**。
    """
    try:
        from app.modules.task.models import Task

        if not hasattr(Task, "task_phase_id"):
            return
        phase_id = db.execute(select(Task.task_phase_id).where(Task.id == task_id)).scalar()
        if not phase_id:
            return
        recalc_phase(db, int(phase_id))
        try_auto_achieve(db, int(phase_id))
    except Exception as exc:  # noqa: BLE001
        # 同 `on_task_closed`：不 rollback，异常不能反噬调用方事务
        logger.warning("任务归期钩子执行失败（task=%s，不影响主流程）：%s", task_id, type(exc).__name__)


# ====================================================================== 查询
def list_phases(db: Session, project_id: int, user: CurrentUser) -> list[dict[str, Any]]:
    project = _project_or_404(db, project_id, user)
    rows = (
        db.execute(select(ProjectPhase).where(ProjectPhase.project_id == project.id).order_by(ProjectPhase.phase_no.asc()))
        .scalars()
        .all()
    )
    names = _user_names(db, [uid for r in rows for uid in (r.achieved_by, r.created_by)])
    # 列表接口保持数组（与 /projects/{id}/members 一致）；当前期就是 status=active 的那一行
    return [serialize_phase(db, r, names=names) for r in rows]


def get_phase_or_404(db: Session, phase_id: int, user: CurrentUser | None = None) -> ProjectPhase:
    ph = db.get(ProjectPhase, phase_id)
    if ph is None:
        raise not_found("期")
    # 期详情跟随专项可见性：专项不可见 → 404（防探测）
    project = _project_or_404(db, ph.project_id, user)
    del project  # 只为触发可见性校验（不可见时 get_project 已抛 404）
    return ph


def get_phase_detail(db: Session, phase_id: int, user: CurrentUser) -> dict[str, Any]:
    ph = get_phase_or_404(db, phase_id, user)
    project = _project_or_404(db, ph.project_id, user)
    data = serialize_phase(db, ph)
    # 能力（前端据此显示/隐藏按钮；后端仍二次校验）
    try:
        assert_can_manage(db, project, user)
        data["can_manage"] = True
    except AppError:
        data["can_manage"] = False
    data["project_name"] = project.name
    return data


# ====================================================================== 建期
def _next_phase_no(db: Session, project_id: int) -> int:
    cur = db.execute(select(func.max(ProjectPhase.phase_no)).where(ProjectPhase.project_id == project_id)).scalar()
    return int(cur or 0) + 1


def _assert_single_active(db: Session, project_id: int, *, kind: str, exclude: int | None = None) -> None:
    """**同一时间只有一个 `active` 且 `kind=phase` 的期**（docs/20 §3.2）。

    维护期不受约束（可长期挂着）；只检查 `kind=phase` 的 active 行。
    """
    if kind != PHASE_KIND_EXECUTION:
        return
    stmt = select(ProjectPhase.id).where(
        ProjectPhase.project_id == project_id,
        ProjectPhase.status == PHASE_STATUS_ACTIVE,
        ProjectPhase.kind == PHASE_KIND_EXECUTION,
    )
    if exclude:
        stmt = stmt.where(ProjectPhase.id != exclude)
    if db.execute(stmt).scalars().first() is not None:
        raise AppError("PHASE_ACTIVE_EXISTS", "已有进行中的期，请先达成或关闭", 409, {"project_id": project_id})


def create_phase(db: Session, project_id: int, data: dict[str, Any], user: CurrentUser) -> ProjectPhase:
    project = _project_or_404(db, project_id, user)
    assert_can_manage(db, project, user)
    kind = (data.get("kind") or PHASE_KIND_EXECUTION).strip()
    if kind not in PHASE_KINDS:
        raise validation_error("kind 仅支持 phase/maintenance")
    if kind == PHASE_KIND_EXECUTION:
        _assert_single_active(db, project.id, kind=kind)
    start_at = _d(data.get("start_at"))
    end_at = _d(data.get("end_at"))
    if start_at and end_at and end_at < start_at:
        raise validation_error("结束日期不能早于开始日期")
    phase_no = _next_phase_no(db, project.id)
    name = _text(data.get("name"), 64) or f"第 {phase_no} 期"
    ph = ProjectPhase(
        project_id=project.id,
        phase_no=phase_no,
        name=name,
        goal=_text(data.get("goal"), 512),
        acceptance=_text(data.get("acceptance")),
        start_at=start_at,
        end_at=end_at,
        status=PHASE_STATUS_PLANNED,
        kind=kind,
        task_total=0,
        task_done=0,
        progress=0,
        created_by=user.id,
    )
    db.add(ph)
    db.flush()
    _audit(db, user, "create", ph, {"kind": kind, "name": name})
    return ph


# ====================================================================== 改期
def update_phase(db: Session, phase_id: int, data: dict[str, Any], user: CurrentUser) -> ProjectPhase:
    ph = get_phase_or_404(db, phase_id, user)
    project = _project_or_404(db, ph.project_id, user)
    assert_can_manage(db, project, user)
    before = {"name": ph.name, "goal": ph.goal, "acceptance": ph.acceptance, "start_at": str(ph.start_at), "end_at": str(ph.end_at), "summary_md": (ph.summary_md or "")[:200]}

    # 已达成 / 已关闭的期：只能改 `summary_md`（docs/20 §7.2）
    if ph.status in (PHASE_STATUS_ACHIEVED, PHASE_STATUS_CLOSED):
        locked = [k for k in ("name", "goal", "acceptance", "start_at", "end_at", "kind") if k in data]
        if locked:
            raise _err("PHASE_LOCKED", "该期已结束，只能编辑总结", 422, {"fields": locked, "status": ph.status})

    if "name" in data:
        name = _text(data.get("name"), 64)
        if not name:
            raise validation_error("期名称不能为空")
        ph.name = name
    if "goal" in data:
        ph.goal = _text(data.get("goal"), 512)
    if "acceptance" in data:
        ph.acceptance = _text(data.get("acceptance"))
    if "start_at" in data:
        ph.start_at = _d(data.get("start_at"))
    if "end_at" in data:
        ph.end_at = _d(data.get("end_at"))
    if "summary_md" in data:
        ph.summary_md = _text(data.get("summary_md"))
    if "kind" in data:
        kind = (data.get("kind") or "").strip()
        if kind not in PHASE_KINDS:
            raise validation_error("kind 仅支持 phase/maintenance")
        if kind != ph.kind:
            if ph.status != PHASE_STATUS_PLANNED:
                raise _err("PHASE_LOCKED", "只有未开始的期可以修改类型", 422, {"status": ph.status})
            ph.kind = kind
    if ph.start_at and ph.end_at and ph.end_at < ph.start_at:
        raise validation_error("结束日期不能早于开始日期")
    db.flush()
    _audit(db, user, "update", ph, {"before": before, "after": {"name": ph.name, "status": ph.status}})
    return ph


# ====================================================================== 状态动作
def start_phase(db: Session, phase_id: int, user: CurrentUser) -> ProjectPhase:
    """`planned → active`。专项必须 `status=active`（归档/到期的专项不能发起新期）。"""
    ph = get_phase_or_404(db, phase_id, user)
    project = _project_or_404(db, ph.project_id, user)
    # 先给"专项已归档/到期"的准确错误（能力层对归档专项砍掉了 manage_phase，
    # 若先判能力只会得到笼统的 403，前端无法区分"没人权"和"专项只读"）
    eff = _effective_status(db, project)
    if eff != "active":
        code = "PROJECT_ARCHIVED" if eff == "archived" else "PROJECT_EXPIRED"
        raise _err(code, "专项已归档或已到期，不能发起新期", 422, {"project_status": eff})
    assert_can_manage(db, project, user)
    if ph.status != PHASE_STATUS_PLANNED:
        raise _err("PHASE_INVALID_STATUS", f"只有未开始的期可以发起（当前：{ph.status}）", 409, {"status": ph.status})
    _assert_single_active(db, ph.project_id, kind=ph.kind, exclude=ph.id)
    ph.status = PHASE_STATUS_ACTIVE
    db.flush()
    recalc_phase(db, ph.id)
    _audit(db, user, "start", ph)
    try_auto_achieve(db, ph.id)
    return ph


def _open_tasks(db: Session, phase_id: int) -> list[dict[str, Any]]:
    """期内**未闭环**任务（供 409 `PHASE_HAS_OPEN_TASKS` 的 `detail.tasks`）。

    ⚠️ 只返回聚合识别信息（id / 单号 / 状态），**不返回标题**——这条列表可能出现在
    达成接口的 409 里，而调用者未必是任务参与人（任务按参与口径可见，见 docs/20 §7.1）。
    """
    from app.modules.task.models import Task

    if not hasattr(Task, "task_phase_id"):
        return []
    rows = db.execute(
        select(Task.id, Task.task_no, Task.status).where(Task.task_phase_id == phase_id).order_by(Task.id.asc())
    ).all()
    return [{"id": int(r[0]), "task_no": r[1], "status": r[2]} for r in rows if not _is_closed(r[2])]


def achieve_phase(db: Session, phase_id: int, data: dict[str, Any], user: CurrentUser) -> dict[str, Any]:
    """人工达成。

    - 有未闭环任务 → 409 `PHASE_HAS_OPEN_TASKS`，`detail.tasks` 带列表；
      `force=true` 允许强制达成（`achieved_source=manual` + 审计留痕 `forced=true`）。
    - `task_total=0` → 422 `PHASE_NOT_ACHIEVABLE`（空期不能算里程碑达成）；
      `force=true` 同样不放开——没有任务的"达成"没有业务含义。
    - 已 `achieved` → 幂等返回（不重复发通知）；已 `closed` → 409。
    """
    ph = get_phase_or_404(db, phase_id, user)
    project = _project_or_404(db, ph.project_id, user)
    assert_can_manage(db, project, user)
    force = bool(data.get("force"))
    if ph.status == PHASE_STATUS_ACHIEVED:
        if "summary_md" in data:
            ph.summary_md = _text(data.get("summary_md"))
            db.flush()
        return {"phase": serialize_phase(db, ph), "forced": False, "already": True}
    if ph.status == PHASE_STATUS_CLOSED:
        raise _err("PHASE_INVALID_STATUS", "该期已关闭，不能再达成", 409, {"status": ph.status})
    stats = phase_stats(db, ph.id)
    ph.task_total, ph.task_done, ph.progress = stats["task_total"], stats["task_done"], stats["progress"]
    if stats["task_total"] <= 0:
        db.flush()
        raise _err("PHASE_NOT_ACHIEVABLE", "该期没有任务，无法达成", 422, {"phase_id": ph.id})
    open_tasks = _open_tasks(db, ph.id)
    if open_tasks and not force:
        db.flush()
        raise AppError(
            "PHASE_HAS_OPEN_TASKS",
            f"仍有 {len(open_tasks)} 个未闭环任务，无法达成（可勾选强制达成）",
            409,
            {"tasks": open_tasks, "open_count": len(open_tasks)},
        )
    if "summary_md" in data:
        ph.summary_md = _text(data.get("summary_md"))
    _mark_achieved(db, ph, project, source=ACHIEVED_SOURCE_MANUAL, user=user)
    if open_tasks and force:
        _audit(db, user, "achieve_forced", ph, {"forced": True, "open_count": len(open_tasks)})
    return {"phase": serialize_phase(db, ph), "forced": bool(open_tasks), "already": False}


def close_phase(db: Session, phase_id: int, data: dict[str, Any], user: CurrentUser) -> dict[str, Any]:
    """关闭期：`planned/active → closed`。**遗留任务不删**（只提示数量）。"""
    ph = get_phase_or_404(db, phase_id, user)
    project = _project_or_404(db, ph.project_id, user)
    assert_can_manage(db, project, user)
    if ph.status == PHASE_STATUS_CLOSED:
        return {"phase": serialize_phase(db, ph), "already": True, "open_count": len(_open_tasks(db, ph.id))}
    if ph.status == PHASE_STATUS_ACHIEVED:
        raise _err("PHASE_INVALID_STATUS", "该期已达成，无需关闭（可直接开启下一期）", 409, {"status": ph.status})
    open_tasks = _open_tasks(db, ph.id)
    recalc_phase(db, ph.id)
    reason = _text(data.get("reason"))
    ph.status = PHASE_STATUS_CLOSED
    if reason:
        note = f"\n\n> 关闭原因：{reason}"
        ph.summary_md = ((ph.summary_md or "") + note).strip()
    db.flush()
    _audit(db, user, "close", ph, {"reason": reason, "open_count": len(open_tasks)})
    return {"phase": serialize_phase(db, ph), "already": False, "open_count": len(open_tasks)}


def next_phase(db: Session, phase_id: int, data: dict[str, Any], user: CurrentUser) -> ProjectPhase:
    """开启下一期：当前期必须 `achieved` 或 `closed`。

    - `phase_no = 当前 + 1`；`acceptance` **留空**（新一期的验收标准要重写）；
    - 复制 `goal`（可覆盖）、`kind` 默认沿用当前期（可改成 `maintenance` 回维护期，反之亦然）；
    - `name` 默认「第 N 期」，`maintenance` 默认「维护期」。
    """
    ph = get_phase_or_404(db, phase_id, user)
    project = _project_or_404(db, ph.project_id, user)
    assert_can_manage(db, project, user)
    if ph.status not in PHASE_STATUS_FINISHED:
        raise _err(
            "PHASE_NOT_FINISHED",
            "当前期尚未达成或关闭，不能开启下一期",
            409,
            {"status": ph.status, "allowed": list(PHASE_STATUS_FINISHED)},
        )
    kind = (_text(data.get("kind")) or ph.kind or PHASE_KIND_EXECUTION)
    if kind not in PHASE_KINDS:
        raise validation_error("kind 仅支持 phase/maintenance")
    if kind == PHASE_KIND_EXECUTION:
        _assert_single_active(db, project.id, kind=kind)
    phase_no = _next_phase_no(db, project.id)
    start_at = _d(data.get("start_at"))
    end_at = _d(data.get("end_at"))
    if start_at and end_at and end_at < start_at:
        raise validation_error("结束日期不能早于开始日期")
    default_name = "维护期" if kind == PHASE_KIND_MAINTENANCE else f"第 {phase_no} 期"
    nxt = ProjectPhase(
        project_id=project.id,
        phase_no=phase_no,
        name=_text(data.get("name"), 64) or default_name,
        goal=_text(data.get("goal"), 512) if "goal" in data else ph.goal,
        acceptance=None,  # 刻意留空：新期的验收标准不能照抄
        start_at=start_at,
        end_at=end_at,
        status=PHASE_STATUS_PLANNED,
        kind=kind,
        task_total=0,
        task_done=0,
        progress=0,
        created_by=user.id,
    )
    db.add(nxt)
    db.flush()
    _audit(db, user, "next", nxt, {"from_phase": ph.id, "kind": kind})
    return nxt


# ====================================================================== 任务归期
def _task_ids_for_phase(db: Session, phase: ProjectPhase, task_ids: Iterable[int], user: CurrentUser) -> list[int]:
    """批量归期：只能把**本专项、且我可见**的任务归入该期。

    可见性走 `task.service.scope_clause`（**参与口径，不放宽**）：不可见 = 不存在 → 420 汇总报错。
    """
    from app.modules.task.models import Task
    from app.modules.task.service import scope_clause

    ids = list(dict.fromkeys(int(t) for t in task_ids))
    if not ids:
        raise validation_error("task_ids 不能为空")
    if len(ids) > 200:
        raise validation_error("单次批量归期不能超过 200 条")
    stmt = select(Task.id, Task.project_id).where(Task.id.in_(ids))
    clause = scope_clause(db, user)
    if clause is not None:
        stmt = stmt.where(clause)
    found = {int(r[0]): r[1] for r in db.execute(stmt).all()}
    invalid = [i for i in ids if i not in found]
    if invalid:
        raise _err("TASK_NOT_VISIBLE", "部分任务不存在或无权操作", 422, {"task_ids": invalid})
    foreign = [i for i in ids if found[i] != phase.project_id]
    if foreign:
        raise _err("TASK_NOT_IN_PROJECT", "这些任务不属于本专项", 422, {"task_ids": foreign})
    return ids


def add_phase_tasks(db: Session, phase_id: int, task_ids: list[int], user: CurrentUser) -> dict[str, Any]:
    """批量归期。**只能归入进行中（active）的期**（docs/20 §7.2）。"""
    from app.modules.task.models import Task

    ph = get_phase_or_404(db, phase_id, user)
    project = _project_or_404(db, ph.project_id, user)
    assert_can_manage(db, project, user)
    if ph.status != PHASE_STATUS_ACTIVE:
        raise _err("PHASE_NOT_ACTIVE", "只能把任务归入进行中的期", 422, {"status": ph.status})
    if not hasattr(Task, "task_phase_id"):
        raise _err("PHASE_NOT_AVAILABLE", "任务归期能力尚未就绪（缺少 task.task_phase_id 列）", 422)
    ids = _task_ids_for_phase(db, ph, task_ids, user)
    added = 0
    moved = 0
    touched_phases: set[int] = set()
    for tid in ids:
        row = db.get(Task, tid)
        if row is None:
            continue
        old = getattr(row, "task_phase_id", None)
        if old == ph.id:
            continue
        if old:
            touched_phases.add(int(old))
            moved += 1
        row.task_phase_id = ph.id
        added += 1
    db.flush()
    # 旧期计数同步（任务被挪走）——只重算计数，不触发自动达成（避免"移出任务反而达成"的错觉）
    for old_id in touched_phases:
        recalc_phase(db, old_id)
    recalc_phase(db, ph.id)
    _audit(db, user, "task_link", ph, {"task_ids": ids, "added": added, "moved": moved})
    try_auto_achieve(db, ph.id)
    return {"phase_id": ph.id, "added": added, "moved": moved, "skipped": len(ids) - added, "stats": phase_stats(db, ph.id)}


def remove_phase_task(db: Session, phase_id: int, task_id: int, user: CurrentUser) -> dict[str, Any]:
    """把任务移出期（`task_phase_id` 置空）。任务本身**不删**。"""
    from app.modules.task.models import Task
    from app.modules.task.service import can_view

    ph = get_phase_or_404(db, phase_id, user)
    project = _project_or_404(db, ph.project_id, user)
    assert_can_manage(db, project, user)
    row = db.get(Task, task_id)
    if row is None or not can_view(row, db, user):
        raise not_found("任务")
    if not hasattr(Task, "task_phase_id") or getattr(row, "task_phase_id", None) != ph.id:
        raise _err("TASK_NOT_IN_PHASE", "该任务不在此期", 404, {"phase_id": ph.id, "task_id": task_id})
    row.task_phase_id = None
    db.flush()
    recalc_phase(db, ph.id)
    _audit(db, user, "task_unlink", ph, {"task_id": task_id})
    return {"phase_id": ph.id, "task_id": task_id, "stats": phase_stats(db, ph.id)}


def list_phase_tasks(db: Session, phase_id: int, user: CurrentUser, *, params=None) -> dict[str, Any]:
    """期内的任务列表——**走 `task_service.list_tasks(project_id=...)` 的参与口径**。

    期只是再加一个 `task_phase_id` 过滤；`total` 也是"我可见 ∩ 本期"的条数（docs/20 §7.1 第 2 条：
    禁止分页数用全量、列表用可见集）。非参与成员看到空列表 + 聚合数字，这是**预期**行为。
    """
    from app.core.pagination import PageParams, make_page
    from app.modules.task.models import Task
    from app.modules.task.service import DEFAULT_TASK_SORT, scope_clause

    ph = get_phase_or_404(db, phase_id, user)
    params = params or PageParams(page=1, page_size=20, sort=DEFAULT_TASK_SORT)
    if not hasattr(Task, "task_phase_id"):
        return make_page([], 0, params)
    # 先取"本期 ∩ 我可见 ∩ 本专项"的任务 id，再交给 list_tasks 统一过滤/排序/序列化，
    # 避免另写一套口径（也避免 list_tasks 不认识 task_phase_id 参数）
    id_stmt = select(Task.id).where(Task.task_phase_id == ph.id, Task.project_id == ph.project_id)
    clause = scope_clause(db, user)
    if clause is not None:
        id_stmt = id_stmt.where(clause)
    visible_ids = [int(i) for i in db.execute(id_stmt).scalars().all()]
    if not visible_ids:
        return make_page([], 0, params)
    # list_tasks 没有 id 白名单参数：在其内部流程（排序/序列化）上做窄包装，口径不复制
    return _list_tasks_by_ids(db, user, visible_ids, params=params)


def _list_tasks_by_ids(db: Session, user: CurrentUser, ids: list[int], *, params) -> dict[str, Any]:
    """`task_service.list_tasks` 的窄包装：在"我已可见"的 id 集合上分页排序。

    复用 `task.service` 的排序/序列化（`_parse_sort_specs` / `_order_clauses` / `serialize_brief`），
    不复制口径；`ids` 已由调用方按 `scope_clause` 过滤过，这里不再放宽。
    """
    from app.core.pagination import make_page
    from app.modules.task.models import Task
    from app.modules.task.service import (
        DEFAULT_TASK_SORT,
        _last_progress_map,
        _member_list,
        _order_clauses,
        _parse_sort_specs,
        _subtask_stats_map,
        serialize_brief,
        user_name_map,
    )

    stmt = select(Task).where(Task.id.in_(ids))
    specs = _parse_sort_specs(params.sort) or _parse_sort_specs(DEFAULT_TASK_SORT)
    for clause in _order_clauses(specs, user.id):
        stmt = stmt.order_by(clause)
    total = len(ids)
    rows = list(db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all())
    names = user_name_map(db, [r.owner_id for r in rows] + [r.created_by for r in rows])
    members = _member_list(db, [r.id for r in rows])
    progress_stats = _subtask_stats_map(db, [r.id for r in rows])
    last_progress = _last_progress_map(db, [r.id for r in rows])
    items = [
        serialize_brief(db, r, name_map=names, members=members, progress_stats=progress_stats, last_progress=last_progress)
        for r in rows
    ]
    return make_page(items, total, params)


# ====================================================================== 专项任务（联动）
def list_project_tasks(db: Session, project_id: int, user: CurrentUser, *, params, **filters) -> dict[str, Any]:
    """专项任务列表：**转调 `task_service.list_tasks(project_id=...)`**，自然遵守参与口径。"""
    from app.modules.task.service import list_tasks

    project = _project_or_404(db, project_id, user)
    return list_tasks(db, user, params=params, project_id=project.id, **filters)


#: 允许把任务挂到专项 / 改归属的角色（docs/20 §7.1：「我可见且我有权编辑归属」）
def _may_edit_task_ownership(db: Session, row, user: CurrentUser) -> bool:
    from app.core.permissions import SCOPE_TEAM, team_user_ids

    if user.is_admin or user.data_scope == SCOPE_ALL:
        return True
    if row.created_by == user.id or row.received_by == user.id or row.owner_id == user.id:
        return True
    if user.data_scope == SCOPE_TEAM:
        ids = set(team_user_ids(db, user) or [user.id])
        if {row.created_by, row.received_by, row.owner_id, row.assignee_id} & ids:
            return True
    return False


def link_project_tasks(db: Session, project_id: int, task_ids: list[int], user: CurrentUser) -> dict[str, Any]:
    """把已有任务**关联进专项**（`POST /projects/{id}/tasks/link`）。

    规则（docs/20 §3.11 / §7.1）：
    - 只能关联"我可见且我有权编辑归属"的任务（创建人/接收人/负责人，或组长/管理员）；
    - `task_type=project` 的任务**不能**挂专项 → 422 `PROJECT_TASK_TYPE`（专项任务必须 `ops`）；
    - 已属于本专项的幂等跳过；属于**其它**专项 → 422 `TASK_IN_OTHER_PROJECT`（转移归属要显式做，防误操作）。
    """
    from app.modules.task.models import TASK_TYPE_OPS, Task
    from app.modules.task.service import can_view

    project = _project_or_404(db, project_id, user)
    # 能力闸门：有 `link_task` 能力才可关联（同伴 A 未就绪时降级为负责人/成员判定，见下）
    _assert_can_link(db, project, user)
    ids = list(dict.fromkeys(int(t) for t in task_ids))
    if not ids:
        raise validation_error("task_ids 不能为空")
    if len(ids) > 200:
        raise validation_error("单次最多关联 200 条任务")
    linked: list[int] = []
    skipped: list[int] = []
    type_error: list[int] = []
    other_project: list[int] = []
    invisible: list[int] = []
    denied: list[int] = []
    for tid in ids:
        row = db.get(Task, tid)
        if row is None or not can_view(row, db, user):
            invisible.append(tid)
            continue
        if not _may_edit_task_ownership(db, row, user):
            denied.append(tid)
            continue
        if (getattr(row, "task_type", None) or TASK_TYPE_OPS) != TASK_TYPE_OPS:
            type_error.append(tid)
            continue
        if row.project_id == project.id:
            skipped.append(tid)
            continue
        if row.project_id:
            other_project.append(tid)
            continue
        row.project_id = project.id
        linked.append(tid)
    # 错误码优先级：类型错 > 其它专项 > 不可见 > 无归属权（都汇总在 detail 里，前端逐条展示）
    if type_error:
        raise _err("PROJECT_TASK_TYPE", "专项任务必须使用运维任务类型（ops）", 422, {"task_ids": type_error})
    if other_project:
        raise _err("TASK_IN_OTHER_PROJECT", "这些任务已属于其它专项", 422, {"task_ids": other_project})
    if invisible:
        raise _err("TASK_NOT_VISIBLE", "部分任务不存在或无权访问", 422, {"task_ids": invisible})
    if denied:
        raise forbidden("部分任务无权修改归属", {"task_ids": denied})
    db.flush()
    return {"linked": linked, "skipped": skipped, "total": len(ids)}


def _assert_can_link(db: Session, project, user: CurrentUser) -> None:
    """关联任务的人级闸门：`link_task` 能力 / 负责人 / 管理员。

    能力口径（docs/20 §4.3）：普通成员**有** `link_task`（可在专项里建/关联任务），
    只读成员、组长（监督态）没有；归档/到期专项能力层已收回。
    """
    if getattr(user, "is_admin", False):
        return
    caps = _caps(db, project, user)
    if caps is not None and "link_task" in caps:
        return
    if caps is None:  # 能力判定不可用：降级为"负责人 / 管理员 / active 成员"
        if project.owner_id == user.id or user.id in project_active_member_ids(db, project.id):
            return
    raise forbidden("无关联任务的权限")
