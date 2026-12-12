"""工作台聚合（第二轮重设计，`GET /home/board`）。

设计目标
--------
用户要求：「**任务订单权重放高，预警权重放低，并根据新增功能增加看板**」。

因此本模块只做一件事：**一次请求**返回工作台重排后所需的全部数字与分布，
让前端只负责渲染（不在前端拼口径、不在前端做多次串行请求）。

返回结构（前端 `web/src/views/workbench/WorkbenchView.vue` 依赖，改动须同步）：

```
{
  "scope": "mine" | "team",
  "updated_at": ISO8601,
  "task_kpi": {                       # 任务主区 KPI（权重最高，放最上）
    "todo": 12,                       # 未闭环任务数（7 态口径，见 TASK_STATUS_ACTIVE）
    "mine_doing": 3,                  # 其中「我处理中」
    "overdue": 4,                     # 未闭环且已过截止
    "due_today": 2,                   # 今天 23:59 前到期（未闭关）
    "p1_open": 1,                     # P1 未闭环
    "pending_confirm": 5,             # 待我确认（resolved）
    "week_closed": 7,                 # 近 7 天关闭（按 closed_at）
    "rejected_waiting": 2             # 被打回且仍在处理中的单（rejected_count>0）
  },
  "funnel": {                         # 看板①：任务状态漏斗 / 进度分布
    "stages": [{ "key","label","count","help" }],   # 按 7 态顺序，count 为该状态全部任务数（含已关闭）
    "active_percent": [{ "key","label","bucket","count" }],  # 未闭环任务的进度分桶
    "avg_handle_hours": 18.5,         # 近 30 天关闭单的平均处理时长（接收→关闭；样本 0 时 null）
    "handle_sample": 7                # 上面这个数字的样本量（避免「1 单平均」被当成全局）
  },
  "project_board": {                  # 看板②：专项任务进展
    "projects": [{
      "id","name","code","status","status_label","owner_name","duration_type","end_at",
      "days_left",                    # 有期限时剩余天数（负数=已过期）
      "task_total","task_done","task_active","overdue","progress",
      "phases": [{ "id","name","status","status_label","task_total","task_done","progress" }]
    }],
    "summary": { "active_projects": 1, "active_tasks": 6, "overdue": 2, "expiring": 0 }
  },
  "alert_brief": {                    # 预警（**降权**：只给摘要，不给长列表）
    "open": 0, "p1": 0, "today_new": 0, "ack_rate": null,
    "trend": { "dates": [...], "counts": [...] }   # 近 7 天新增预警
  },
  "ops_aux": {                        # 其它辅助区（资源/巡检/日历），前端放最底部小卡
    "resource_total": 0, "resource_unknown": 0,
    "check_success_rate": null, "check_count_today": 0,
    "on_duty": [...], "on_leave_today": [...]
  }
}
```

口径约定（与其它模块保持一致，**不要在这里另发明**）
------------------------------------------------------
- 「待办 / 未闭环」= `task.models.TASK_STATUS_ACTIVE`（7 态里除 resolved/closed）；
- 「我的任务」= `task.service.my_tasks_clause`（接收人/处理人/创建人/负责人/反馈人/协作者并集）；
- 「团队可见范围」= `task.service.scope_clause`；管理员与 `data_scope=ALL` 即全量；
- 进度 = `task.service.progress_of_task`（ops 7 态 + 子任务加权 / project 6 态），**不在本模块重算**；
- 专项派生状态 = `Project.derive_status()`（`expired` 是派生态，DB 值滞后时要以它为准）；
- 日历值班/请假 = `ops.leave_service` / `ops.duty_service`（与首页提示条同一口径）。

失败降级
--------
任何分块（漏斗/专项/预警/辅助）单独失败都只返回空结构 + `logger.warning`，
**不让整页 500**——工作台是登录后的第一个页面，宁可少一块也不能白屏。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.permissions import SCOPE_ALL, CurrentUser
from app.core.timeutil import as_iso, local_day_start_utc, now_utc, today_local
from app.modules.dashboard.datasets import has_table

logger = get_logger(__name__)

# 漏斗阶段顺序（与 task/service.py 的 OPS_TRANSITIONS 一致；前端只按这个顺序渲染）
# 挂起（第 13 轮需求 5）排在「处理中」之后、「待确认」之前：它仍是未闭环的活，只是暂停了。
# 为什么必须放进漏斗：否则挂起的单从漏斗里"消失"，而 KPI 待办里还算着它 → 数字对不上，
# 用户会以为挂起把任务弄丢了。
FUNNEL_STAGES: list[tuple[str, str, str]] = [
    ("pending_receive", "待接收", "已反馈，等运维接单"),
    ("received", "已接收", "有人认领，待决定谁处理"),
    ("assigned", "已派发", "已指派给处理人，等待开始"),
    ("processing", "处理中", "处理人正在处理"),
    ("suspended", "已挂起", "暂时停下，等待外部条件或人（可恢复）"),
    ("resolved", "待确认", "处理人已提交结果，等接收人确认"),
    ("closed", "已关闭", "确认通过或已停止，闭环结束"),
]

# 进度分桶（未闭环任务）。边界与 `compute_progress()` 的阶梯一致：
# 提出 0 / 接收 10 / 派发 20 / 处理中 40~89 / 待确认 90
PROGRESS_BUCKETS: list[tuple[str, str, int, int]] = [
    ("0-19", "刚提出/已接收", 0, 19),
    ("20-49", "已派发/开始处理", 20, 49),
    ("50-89", "处理推进中", 50, 89),
    ("90-99", "待确认", 90, 99),
]

# 预警「未闭环」口径：与 datasets._ds_kpi 的 open_alert 一致（不含 silenced/closed/resolved）
ALERT_OPEN_STATUSES = ("open", "acknowledged", "tasked")

ALERT_TREND_DAYS = 7


# ====================================================================== 入口
def home_board(db: Session, user: CurrentUser, scope: str = "mine") -> dict[str, Any]:
    """工作台聚合（一次请求）。`scope=mine|team`，服务端按角色重算，不信任前端。"""
    scope = "team" if str(scope).lower() == "team" else "mine"
    out: dict[str, Any] = {
        "scope": scope,
        "updated_at": as_iso(now_utc()),
        "task_kpi": _empty_task_kpi(),
        "funnel": _empty_funnel(),
        "project_board": {"projects": [], "summary": _empty_project_summary()},
        "alert_brief": _empty_alert_brief(),
        "ops_aux": _empty_ops_aux(),
        # 团队概览「人员负载」：只给 team 口径（mine 下前端不渲染），复用 service._team_load
        "team_load": [],
    }
    for key, fn in (
        ("task_kpi", lambda: _task_kpi(db, user, scope)),
        ("funnel", lambda: _funnel(db, user, scope)),
        ("project_board", lambda: _project_board(db, user, scope)),
        ("alert_brief", lambda: _alert_brief(db, user, scope)),
        ("ops_aux", lambda: _ops_aux(db, user, scope)),
        ("team_load", lambda: _team_load_for(db, user, scope)),
    ):
        try:
            out[key] = fn()
        except Exception as exc:  # noqa: BLE001 - 分块降级，不拖垮整页
            logger.warning("home_board.%s failed: %s", key, exc)
    return out


# ====================================================================== 空结构
def _empty_task_kpi() -> dict[str, Any]:
    return {
        "todo": 0,
        "mine_doing": 0,
        "overdue": 0,
        "due_today": 0,
        "p1_open": 0,
        "pending_confirm": 0,
        "week_closed": 0,
        "rejected_waiting": 0,
    }


def _empty_funnel() -> dict[str, Any]:
    return {
        "stages": [{"key": k, "label": lbl, "help": h, "count": 0} for k, lbl, h in FUNNEL_STAGES],
        "active_percent": [{"key": k, "label": lbl, "bucket": k, "count": 0} for k, lbl, _, _ in PROGRESS_BUCKETS],
        "avg_handle_hours": None,
        "handle_sample": 0,
    }


def _empty_project_summary() -> dict[str, int]:
    return {"active_projects": 0, "active_tasks": 0, "overdue": 0, "expiring": 0}


def _empty_alert_brief() -> dict[str, Any]:
    return {"open": 0, "p1": 0, "today_new": 0, "ack_rate": None, "trend": {"dates": [], "counts": []}}


def _empty_ops_aux() -> dict[str, Any]:
    return {
        "resource_total": 0,
        "resource_unknown": 0,
        "check_success_rate": None,
        "check_count_today": 0,
        "on_duty": [],
        "on_leave_today": [],
    }


# ====================================================================== 范围条件
def _scope_clause(db: Session, user: CurrentUser, scope: str):
    """任务可见范围：mine=我的任务（未闭环由调用方叠加）；team=角色可见范围。

    不开新口径：分别复用 `task.service.my_tasks_clause` 与 `task.service.scope_clause`，
    与任务列表 `/tasks?mine=true` / `?scope=team` 得到同一批单（否则会出现
    「卡片说 3 个、点进去 0 条」）。
    """
    from app.modules.task.service import my_tasks_clause, scope_clause

    if scope == "mine":
        return my_tasks_clause(user.id)
    return scope_clause(db, user)


# ====================================================================== 任务 KPI
def _task_kpi(db: Session, user: CurrentUser, scope: str) -> dict[str, Any]:
    """任务主区 KPI（工作台权重最高的区域）。"""
    from app.modules.task.models import TASK_STATUS_ACTIVE, TASK_STATUS_PROCESSING, TASK_STATUS_RESOLVED, Task

    if not has_table(db, "task"):
        return _empty_task_kpi()

    out = _empty_task_kpi()
    base = _scope_clause(db, user, scope)
    now = now_utc()
    today_start = local_day_start_utc(today_local())
    tomorrow_start = local_day_start_utc(today_local() + timedelta(days=1))

    def _count(*conds) -> int:
        stmt = select(func.count()).select_from(Task).where(*conds)
        if base is not None:
            stmt = stmt.where(base)
        return int(db.execute(stmt).scalar() or 0)

    active = Task.status.in_(TASK_STATUS_ACTIVE)
    out["todo"] = _count(active)
    out["overdue"] = _count(active, Task.due_at.isnot(None), Task.due_at < now)
    # 「今天到期」：截止在今天 23:59 之前（含已过期的今天到期单，与列表里红色截止一致）
    out["due_today"] = _count(active, Task.due_at.isnot(None), Task.due_at >= today_start, Task.due_at < tomorrow_start)
    out["p1_open"] = _count(active, Task.priority == "P1")
    out["rejected_waiting"] = _count(active, Task.rejected_count > 0)

    # 待我确认：无论 mine 还是 team，都是「当前用户作为接收人」的单最有意义
    out["pending_confirm"] = int(
        db.execute(
            select(func.count())
            .select_from(Task)
            .where(Task.status == TASK_STATUS_RESOLVED, or_(Task.received_by == user.id, Task.confirmed_by == user.id))
        ).scalar()
        or 0
    ) if scope == "mine" else _count(Task.status == TASK_STATUS_RESOLVED)

    # 我处理中：只对 mine 有意义（team 口径下退化为范围内处理中总数，由前端标「团队」）
    out["mine_doing"] = _count(Task.status == TASK_STATUS_PROCESSING)

    # 近 7 天关闭：以 closed_at 为准（confirmed_at 可能为空的历史数据用 closed_at）
    since = now - timedelta(days=7)
    out["week_closed"] = _count(Task.status == "closed", or_(Task.closed_at >= since, Task.confirmed_at >= since))
    return out


# ====================================================================== 看板① 漏斗 / 进度
def _funnel(db: Session, user: CurrentUser, scope: str) -> dict[str, Any]:
    """任务状态漏斗 + 未闭环任务的进度分桶 + 平均处理时长。"""
    from app.modules.task.models import TASK_STATUS_ACTIVE, Task
    from app.modules.task.service import progress_of_task

    if not has_table(db, "task"):
        return _empty_funnel()

    out = _empty_funnel()
    base = _scope_clause(db, user, scope)

    # ---- 各状态计数（一次 group by，不做 6 次 COUNT）
    stmt = select(Task.status, func.count()).group_by(Task.status)
    if base is not None:
        stmt = stmt.where(base)
    counts = {str(k): int(v or 0) for k, v in db.execute(stmt).all()}
    for stage in out["stages"]:
        stage["count"] = counts.get(stage["key"], 0)
    # ops 的 7 态与 project 旧 6 态有交集（resolved/closed 共用），上面已直接按 status 统计

    # ---- 进度分桶：只取未闭环且**未关闭**的单（已关闭的不需要「推进中」视角）
    active_stmt = select(Task).where(Task.status.in_(TASK_STATUS_ACTIVE))
    if base is not None:
        active_stmt = active_stmt.where(base)
    active_rows = db.execute(active_stmt).scalars().all()
    if active_rows:
        # 子任务完成度批量取（与列表页同源，避免 N+1）
        sub_stats: dict[int, dict[str, Any]] = {}
        try:
            from app.modules.task.service import _subtask_stats_map  # noqa: PLC2701 - 复用唯一口径

            sub_stats = _subtask_stats_map(db, [r.id for r in active_rows]) or {}
        except Exception as exc:  # noqa: BLE001 - 子任务统计失败时退化为「无步骤」口径
            logger.debug("funnel subtask stats failed: %s", exc)
        for row in active_rows:
            pct = int((progress_of_task(row, sub_stats.get(row.id)) or {}).get("percent") or 0)
            for key, _label, lo, hi in PROGRESS_BUCKETS:
                if lo <= pct <= hi:
                    for b in out["active_percent"]:
                        if b["key"] == key:
                            b["count"] += 1
                    break

    # ---- 平均处理时长（近 30 天关闭单：接收 → 关闭）
    since = now_utc() - timedelta(days=30)
    dur_stmt = select(Task.received_at, Task.closed_at, Task.confirmed_at, Task.created_at).where(
        Task.status == "closed",
        or_(Task.closed_at >= since, Task.confirmed_at >= since),
    )
    if base is not None:
        dur_stmt = dur_stmt.where(base)
    hours: list[float] = []
    for received_at, closed_at, confirmed_at, created_at in db.execute(dur_stmt).all():
        start = received_at or created_at
        end = closed_at or confirmed_at
        if start and end and end >= start:
            hours.append((end - start).total_seconds() / 3600.0)
    out["handle_sample"] = len(hours)
    out["avg_handle_hours"] = round(sum(hours) / len(hours), 1) if hours else None
    return out


# ====================================================================== 看板② 专项进展
def _project_board(db: Session, user: CurrentUser, scope: str) -> dict[str, Any]:
    """专项任务进展：每个专项的任务总数/完成数/未闭环/超期/进度，以及各期（里程碑）进度。"""
    from app.modules.project.models import Project, ProjectMember
    from app.modules.task.models import TASK_STATUS_ACTIVE, Task, TaskMember

    if not (has_table(db, "project") and has_table(db, "task")):
        return {"projects": [], "summary": _empty_project_summary()}

    # ---- 可见专项：管理员/ALL 全量；其余 = 我负责 ∪ 我是成员（active/pending）
    proj_stmt = select(Project).where(Project.status != "archived")
    if not (user.is_admin or user.data_scope == SCOPE_ALL):
        member_ids = select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)
        proj_stmt = proj_stmt.where(or_(Project.owner_id == user.id, Project.id.in_(member_ids)))
    projects = db.execute(proj_stmt.order_by(Project.id.desc())).scalars().all()

    # ---- 挂到专项的任务（一次取，内存聚合成 {project_id: stats}）
    task_stats: dict[int, dict[str, Any]] = {}
    if projects and scope == "mine":
        # 「我的」口径：专项下**我参与**的任务才算（否则会把别人干的活算进我的进展）
        from app.modules.task.service import my_tasks_clause

        task_stmt = select(Task).where(Task.project_id.in_([p.id for p in projects]), my_tasks_clause(user.id))
        task_rows = db.execute(task_stmt).scalars().all()
    else:
        task_stmt = select(Task).where(Task.project_id.in_([p.id for p in projects]))
        if scope == "team":
            clause = _scope_clause(db, user, "team")
            if clause is not None:
                task_stmt = task_stmt.where(clause)
        task_rows = db.execute(task_stmt).scalars().all()

    now = now_utc()
    active_set = set(TASK_STATUS_ACTIVE)
    for t in task_rows:
        agg = task_stats.setdefault(
            int(t.project_id), {"total": 0, "done": 0, "active": 0, "overdue": 0, "phases": {}}
        )
        agg["total"] += 1
        if t.status == "closed":
            agg["done"] += 1
        if t.status in active_set:
            agg["active"] += 1
            if t.due_at is not None and t.due_at < now:
                agg["overdue"] += 1
        if getattr(t, "task_phase_id", None):
            ph = agg["phases"].setdefault(int(t.task_phase_id), {"total": 0, "done": 0})
            ph["total"] += 1
            if t.status == "closed":
                ph["done"] += 1

    # ---- 期（里程碑）
    phases_by_project: dict[int, list[dict[str, Any]]] = {}
    try:
        from app.modules.project.phase_models import ProjectPhase

        if has_table(db, "project_phase") and projects:
            rows = db.execute(
                select(ProjectPhase)
                .where(ProjectPhase.project_id.in_([p.id for p in projects]))
                .order_by(ProjectPhase.project_id.asc(), ProjectPhase.phase_no.asc())
            ).scalars().all()
            for ph in rows:
                phases_by_project.setdefault(int(ph.project_id), []).append(
                    {
                        "id": ph.id,
                        "name": ph.name,
                        "status": ph.status,
                        "task_total": int(ph.task_total or 0),
                        "task_done": int(ph.task_done or 0),
                        "progress": int(ph.progress or 0),
                    }
                )
    except Exception as exc:  # noqa: BLE001 - 期表不存在/字段缺失时不影响专项主数据
        logger.debug("project board phases failed: %s", exc)

    from app.modules.task.service import user_name_map

    names = user_name_map(db, [p.owner_id for p in projects])
    today = today_local()
    items: list[dict[str, Any]] = []
    summary = _empty_project_summary()
    for p in projects:
        # 派生状态：`expired` 是纯派生结论（DB 值可能滞后），必须以 derive_status 为准（docs/20 §4）
        derived = p.derive_status(today)
        st = task_stats.get(int(p.id)) or {"total": 0, "done": 0, "active": 0, "overdue": 0, "phases": {}}
        progress = int(round(st["done"] / st["total"] * 100)) if st["total"] else 0
        days_left = (p.end_at - today).days if getattr(p, "end_at", None) else None
        items.append(
            {
                "id": p.id,
                "name": p.name,
                "code": p.code,
                "status": derived,
                "owner_name": names.get(p.owner_id),
                "duration_type": p.duration_type,
                "end_at": p.end_at.isoformat() if getattr(p, "end_at", None) else None,
                "days_left": days_left,
                "task_total": st["total"],
                "task_done": st["done"],
                "task_active": st["active"],
                "overdue": st["overdue"],
                "progress": progress,
                "phases": phases_by_project.get(int(p.id), []),
            }
        )
        if derived == "active":
            summary["active_projects"] += 1
            summary["active_tasks"] += st["active"]
            summary["overdue"] += st["overdue"]
            if days_left is not None and 0 <= days_left <= 7:
                summary["expiring"] += 1
    # 进展靠后的专项排前面（用户先看「有风险/没推进的」）；同进度按超期数降序
    items.sort(key=lambda x: (x["progress"], -x["overdue"], -x["task_active"]))
    return {"projects": items, "summary": summary}


# ====================================================================== 预警（降权摘要）
def _alert_brief(db: Session, user: CurrentUser, scope: str) -> dict[str, Any]:
    """预警**只给摘要**（不拉列表）：未闭环数 / P1 / 今日新增 / 确认率 / 近 7 天趋势。"""
    from app.core.permissions import apply_resource_scope

    if not has_table(db, "alert"):
        return _empty_alert_brief()
    from app.modules.alert.models import Alert

    out = _empty_alert_brief()
    now = now_utc()

    def _scoped(stmt):
        # 预警没有「我的」口径（它挂在资源上），mine/team 都按资源数据范围过滤，
        # 与 `/home/overview` 的 open_alert 完全一致
        return apply_resource_scope(stmt, db, user, Alert.resource_id)

    out["open"] = int(db.execute(_scoped(select(func.count()).select_from(Alert).where(Alert.status.in_(ALERT_OPEN_STATUSES)))).scalar() or 0)
    out["p1"] = int(
        db.execute(
            _scoped(
                select(func.count())
                .select_from(Alert)
                .where(Alert.status.in_(ALERT_OPEN_STATUSES), Alert.severity == "P1")
            )
        ).scalar()
        or 0
    )

    today = today_local()
    day_start = local_day_start_utc(today)
    day_end = local_day_start_utc(today + timedelta(days=1))
    out["today_new"] = int(
        db.execute(
            _scoped(
                select(func.count())
                .select_from(Alert)
                .where(Alert.first_fired_at >= day_start, Alert.first_fired_at < day_end)
            )
        ).scalar()
        or 0
    )

    # 近 30 天确认率：已出了 open 的占已产生（非 handled 视为已处理）
    since = now - timedelta(days=30)
    handled = int(
        db.execute(
            _scoped(
                select(func.count())
                .select_from(Alert)
                .where(Alert.first_fired_at >= since, Alert.status.in_(("acknowledged", "tasked", "resolved", "closed", "silenced")))
            )
        ).scalar()
        or 0
    )
    total30 = int(db.execute(_scoped(select(func.count()).select_from(Alert).where(Alert.first_fired_at >= since))).scalar() or 0)
    out["ack_rate"] = round(handled / total30, 4) if total30 else None

    # 近 7 天趋势（一天一条，空天补 0）
    start = today - timedelta(days=ALERT_TREND_DAYS - 1)
    start_utc = local_day_start_utc(start)
    rows = db.execute(
        _scoped(select(Alert.first_fired_at).where(Alert.first_fired_at >= start_utc))
    ).scalars().all()
    counts: dict[str, int] = {}
    for fired in rows:
        if not fired:
            continue
        from app.core.timeutil import to_local

        key = to_local(fired).date().isoformat()
        counts[key] = counts.get(key, 0) + 1
    dates = [(start + timedelta(days=i)).isoformat() for i in range(ALERT_TREND_DAYS)]
    out["trend"] = {"dates": dates, "counts": [counts.get(d, 0) for d in dates]}
    return out


# ====================================================================== 辅助区
def _ops_aux(db: Session, user: CurrentUser, scope: str) -> dict[str, Any]:
    """资源 / 巡检 / 今日值班与请假（放在工作台最底部的辅助小卡）。"""
    from app.core.permissions import apply_resource_scope

    out = _empty_ops_aux()

    if has_table(db, "resource"):
        from app.modules.resource.models import Resource

        total = int(
            db.execute(apply_resource_scope(select(func.count()).select_from(Resource), db, user, Resource.id)).scalar() or 0
        )
        unknown = int(
            db.execute(
                apply_resource_scope(
                    select(func.count()).select_from(Resource).where(Resource.state == "unknown"), db, user, Resource.id
                )
            ).scalar()
            or 0
        )
        out["resource_total"] = total
        out["resource_unknown"] = unknown

    if has_table(db, "inspect_job"):
        from app.modules.inspect.models import InspectJob

        start_utc = local_day_start_utc(today_local())
        sql_row = db.execute(
            select(
                func.sum(case((InspectJob.status == "success", 1), else_=0)),
                func.count(),
            ).where(InspectJob.due_at >= start_utc)
        ).first()
        ok = int((sql_row[0] if sql_row else 0) or 0)
        total = int((sql_row[1] if sql_row else 0) or 0)
        out["check_count_today"] = total
        out["check_success_rate"] = round(ok / total, 4) if total else None

    # 今日值班 / 请假（日历模块；失败静默，不影响主区）
    try:
        from app.modules.ops import duty_service, leave_service
        from app.modules.user.models import SysUser

        if has_table(db, "ops_duty_shift"):
            ids = duty_service.on_duty_user_ids(day=today_local(), db=db) or []
            if ids:
                names = dict(db.execute(select(SysUser.id, SysUser.display_name).where(SysUser.id.in_(ids))).all())
                out["on_duty"] = [{"id": i, "name": names.get(i) or str(i)} for i in ids]
        if has_table(db, "ops_leave_request"):
            from app.modules.ops.models import LeaveRequest  # noqa: F401 - 存在性由 has_table 判断

            # 今天在休假的账号：复用 leave_service 的公共判定，避免另写一套日期区间逻辑
            users = db.execute(select(SysUser.id, SysUser.display_name)).all()
            on_leave = []
            for uid, name in users:
                try:
                    if leave_service.is_on_leave(uid, at=None, db=db):
                        on_leave.append({"id": uid, "name": name or str(uid)})
                except Exception:  # noqa: BLE001 - 单个账号判定失败跳过
                    continue
            out["on_leave_today"] = on_leave[:20]
    except Exception as exc:  # noqa: BLE001
        logger.debug("ops aux failed: %s", exc)
    return out


# ====================================================================== 团队负载
def _team_load_for(db: Session, user: CurrentUser, scope: str) -> list[dict[str, Any]]:
    """团队概览「人员负载」（仅 `scope=team` 且账号有团队视角时返回）。

    直接复用 `service._team_load`：它是既有实现（负责资源 / 进行中 / 超期 / 本周完成 四列都在），
    调用方（`/home/overview`）的「人员负载」表格已经验证过口径，再写一份必然分叉。
    """
    if scope != "team":
        return []
    if not (user.is_admin or user.data_scope in (SCOPE_ALL, "TEAM")):
        return []
    from app.modules.dashboard.service import _team_load

    return _team_load(db, user)


__all__ = ["home_board", "FUNNEL_STAGES", "PROGRESS_BUCKETS"]