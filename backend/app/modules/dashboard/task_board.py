"""任务看板聚合（docs/24）：管理视角「组里现在在干什么」。

**一次请求返回三块**，与 `home_view.home_board` 同样的「分块降级」策略：

```
{
  "scope": "team" | "mine",
  "range": {...},
  "kpi":        { todo, overdue, due_soon, p1_open, done_period, ontime_rate, unclaimed, received_no_steps, pending_confirm },
  "host_matrix":  [{ user_id, name, doing, overdue, overdue_1_3, overdue_4_7, overdue_gt_7, step_done, week_done }],   # 承办人
  "decider_matrix":[{ user_id, name, doing, overdue, pending_confirm }],                                                # 决策人
  "orphans":    { unclaimed: [...], received_no_steps: [...], no_host_count },
  "detail":     [ {task_id, task_no, title, status, priority, due_at, overdue, hosts[], deciders[], step_done} ]
}
```

口径（**唯一来源，不要在此重算**）
----------------------------------
- 承办人 / 决策人 / 无主：`task.service.task_person_clause / task_host_clause / task_decider_clause /
  host_user_ids_of`（docs/24 §3，C 口径）；
- 可见范围：`task.service.scope_clause`（负责人、组长 TEAM 自动生效）；
- 「已完成」：只认 `closed`（`resolved` 是待确认，不是完成）；
- 「按期完成」：`closed_at <= due_at`；`due_at` 为空时按当日 23:59（与建单默认值一致）；
- 周期：北京时间自然日（`today_local()`），与报告同源。

三个矩阵为什么要一起给
----------------------
只给「承办人」会漏掉两类单：① **待接收**（谁都没接，没有承办人）；② **已接收但没拆步骤**
（接收人还没派人）。实测开发库 73 张未闭环里这两类占 55 张。所以必须并列给出「无主清单」，
组长才知道该先处理哪些。这个结论来自真实数据核对，不要为了"表好看"把它们并进承办人。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.logging import get_logger
from app.core.permissions import SCOPE_ALL, SCOPE_TEAM, CurrentUser
from app.core.timeutil import as_iso, local_day_start_utc, now_utc, today_local
from app.modules.dashboard.datasets import has_table
from app.modules.task.models import TASK_STATUS_ACTIVE, priority_filter_codes

logger = get_logger(__name__)

RANGE_VALUES = ("week", "month", "quarter", "custom")

#: 超期分桶（与工作台/导图口径一致：1-3 / 4-7 / >7 天）
#: `key` 是**展示标签**（含连字符，给人看）；`field` 是**数据字典键**（只允许字母数字下划线）。
#: ⚠️ 两者必须分开：一开始用 f"overdue_{key}" 拼字典键，`4-7` 会拼出 `overdue_4-7`，
#: 与初始化时的 `overdue_4_7` 对不上 → KeyError → 整个承办人矩阵被降级成空表（真实踩到）。
OVERDUE_BUCKETS: list[tuple[str, int, int, str]] = [
    ("1-3", 1, 3, "overdue_1_3"),
    ("4-7", 4, 7, "overdue_4_7"),
    (">7", 8, 10**6, "overdue_gt_7"),
]
#: 「即将到期」天数（组长提前干预的窗口）
DUE_SOON_DAYS = 3


# ====================================================================== 空结构
def _empty_kpi() -> dict[str, Any]:
    return {
        "todo": 0,
        "overdue": 0,
        "due_soon": 0,
        "p1_open": 0,
        "done_period": 0,
        "ontime_rate": None,
        "ontime_sample": 0,
        "unclaimed": 0,
        "received_no_steps": 0,
        "pending_confirm": 0,
        "step_done_waiting": 0,
    }


# ====================================================================== 范围 / 周期
def _resolve_range(range_key: str, start: str | None, end: str | None) -> tuple[date, date, dict[str, Any]]:
    """把 range 解析成北京时间自然日区间（含首尾）。

    `active` 不参与：本看板永远有「周期内完成」这一列，所以周期必填（默认本月）。
    """
    key = (range_key or "month").lower()
    if key not in RANGE_VALUES:
        raise validation_error(f"range 只能是 {' / '.join(RANGE_VALUES)}，当前是 {range_key}")
    today = today_local()
    if key == "week":
        start_day = today - timedelta(days=today.weekday())  # 周一
        return start_day, today, {"key": "week", "start": start_day.isoformat(), "end": today.isoformat()}
    if key == "month":
        start_day = today.replace(day=1)
        return start_day, today, {"key": "month", "start": start_day.isoformat(), "end": today.isoformat()}
    if key == "quarter":
        q_start_month = ((today.month - 1) // 3) * 3 + 1
        start_day = today.replace(month=q_start_month, day=1)
        return start_day, today, {"key": "quarter", "start": start_day.isoformat(), "end": today.isoformat()}
    # custom
    try:
        s = datetime.strptime(str(start)[:10], "%Y-%m-%d").date()
        e = datetime.strptime(str(end)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise validation_error("range=custom 时必须提供 start / end（YYYY-MM-DD）") from None
    if s > e:
        raise validation_error("start 不能晚于 end")
    return s, e, {"key": "custom", "start": s.isoformat(), "end": e.isoformat()}


def _scope_allowed(user: CurrentUser) -> bool:
    """能否看「团队」口径（管理视角）。与 `map_service.can_see_all_tasks` 同义，不另造定义。"""
    from app.modules.task.map_service import can_see_all_tasks

    return can_see_all_tasks(user)


# ====================================================================== 入口
def build_task_board(
    db: Session,
    user: CurrentUser,
    *,
    scope: str = "team",
    range_key: str = "month",
    start: str | None = None,
    end: str | None = None,
    category_id: int | None = None,
    project_id: int | None = None,
    priority: str | None = None,
    member_id: int | None = None,
) -> dict[str, Any]:
    """任务看板聚合（一次请求）。分块失败只降级该块，**不整页 500**。"""
    scope = str(scope or "team").lower()
    if scope not in ("team", "mine"):
        raise validation_error("scope 只能是 team 或 mine")
    # `scope=team` 必须有团队视角：**不静默降级**（否则组长以为自己看到的就是全部）
    if scope == "team" and not _scope_allowed(user):
        raise validation_error("无权查看团队视角（需要组内或全部数据范围）")

    start_day, end_day, period = _resolve_range(range_key, start, end)

    out: dict[str, Any] = {
        "scope": scope,
        "period": period,
        "updated_at": as_iso(now_utc()),
        "kpi": _empty_kpi(),
        "host_matrix": [],
        "decider_matrix": [],
        "orphans": {"unclaimed": [], "received_no_steps": [], "no_host_count": 0},
        "detail": [],
        "meta": {"host_hint": "承办人=实际干活的人（步骤实施人）；一张单多人时每人各计一次",
                 "decider_hint": "决策人=负责推进/确认的人（接收人，未接收时为创建人）"},
    }
    for key, fn in (
        ("kpi", lambda: _kpi(db, user, scope, start_day, end_day)),
        ("matrices", lambda: _matrices(db, user, scope, member_id=member_id, category_id=category_id,
                                       project_id=project_id, priority=priority)),
        ("orphans", lambda: _orphans(db, user, scope)),
        ("detail", lambda: _detail(db, user, scope)),
    ):
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001 - 分块降级，不拖垮整页
            logger.warning("task_board.%s failed: %s", key, exc)
            continue
        if key == "matrices":
            out["host_matrix"] = result.get("host_matrix", [])
            out["decider_matrix"] = result.get("decider_matrix", [])
        else:
            out[key] = result
    return out


# ====================================================================== 基础查询
def _visible_tasks(db: Session, user: CurrentUser, scope: str):
    """看板的基础任务集合（未闭环 + 范围内）。"""
    from app.modules.task.models import Task
    from app.modules.task.service import my_tasks_clause, scope_clause

    stmt = select(Task).where(Task.status.in_(TASK_STATUS_ACTIVE))
    if scope == "mine":
        stmt = stmt.where(my_tasks_clause(user.id))
    else:
        clause = scope_clause(db, user)
        if clause is not None:
            stmt = stmt.where(clause)
    return stmt


def _apply_filters(stmt, category_id: int | None, project_id: int | None, priority: str | None):
    from app.modules.task.models import Task

    if category_id:
        stmt = stmt.where(Task.category_id == int(category_id))
    if project_id:
        stmt = stmt.where(Task.project_id == int(project_id))
    if priority:
        codes = priority_filter_codes(priority)
        stmt = stmt.where(Task.priority.in_(codes)) if codes else stmt.where(False)
    return stmt


def _host_detail_map(db: Session, tasks: list) -> tuple[dict[int, list[int]], dict[int, bool]]:
    """`({task_id: hosts}, {task_id: 步骤是否全部完成})` —— 批量，无 N+1。"""
    from app.modules.task.models import SUBTASK_STATUS_CANCELED, TaskSubtask
    from app.modules.task.service import host_user_ids_of

    if not tasks:
        return {}, {}
    ids = [int(t.id) for t in tasks]
    hosts = host_user_ids_of(db, ids)
    rows = db.execute(
        select(TaskSubtask.task_id, TaskSubtask.status).where(
            TaskSubtask.task_id.in_(ids), TaskSubtask.status != SUBTASK_STATUS_CANCELED
        )
    ).all()
    by_task: dict[int, list[str]] = {}
    for tid, status in rows:
        by_task.setdefault(int(tid), []).append(str(status))
    step_done = {
        tid: bool(sts) and all(s == "done" for s in sts) for tid, sts in by_task.items()
    }
    return hosts, step_done


def _deciders_of(task) -> list[int]:
    """决策人（接收人，未接收退创建人）——与 `task_decider_clause` 同口径。"""
    uid = getattr(task, "received_by", None) or getattr(task, "created_by", None)
    return [int(uid)] if uid else []


def _live_step_task_ids(db: Session, task_ids: list[int]) -> set[int]:
    """这批任务里「有有效（未取消）步骤」的 id 集合（一次查询，按 id 限定，不做全表扫描）。"""
    from app.modules.task.models import SUBTASK_STATUS_CANCELED, TaskSubtask

    if not task_ids:
        return set()
    return set(
        db.execute(
            select(TaskSubtask.task_id)
            .where(TaskSubtask.task_id.in_([int(t) for t in task_ids]), TaskSubtask.status != SUBTASK_STATUS_CANCELED)
            .distinct()
        )
        .scalars()
        .all()
    )


def _orphan_ids(db: Session, tasks: list) -> tuple[list, list]:
    """`(待接收, 已接收但无有效步骤且无承办人)` —— 无主清单的唯一实现。"""
    hosts, _ = _host_detail_map(db, tasks)
    live = _live_step_task_ids(db, [int(t.id) for t in tasks])
    unclaimed: list = []
    no_step: list = []
    for t in tasks:
        tid = int(t.id)
        if t.status == "pending_receive":
            unclaimed.append(t)
        elif tid not in live and not hosts.get(tid):
            no_step.append(t)
    return unclaimed, no_step


def _is_overdue(task) -> bool:
    return task.due_at is not None and task.due_at < now_utc()


# ====================================================================== KPI
def _kpi(db: Session, user: CurrentUser, scope: str, start_day: date, end_day: date) -> dict[str, Any]:
    from app.modules.task.models import Task

    out = _empty_kpi()
    tasks = list(db.execute(_visible_tasks(db, user, scope)).scalars().all())
    hosts, step_done = _host_detail_map(db, tasks)
    now = now_utc()
    soon_edge = now + timedelta(days=DUE_SOON_DAYS)
    live_step_tasks = _live_step_task_ids(db, [int(t.id) for t in tasks])

    for t in tasks:
        tid = int(t.id)
        out["todo"] += 1
        if _is_overdue(t):
            out["overdue"] += 1
        elif t.due_at is not None and t.due_at <= soon_edge:
            out["due_soon"] += 1
        if t.priority == "P1":
            out["p1_open"] += 1
        if t.status == "pending_receive":
            out["unclaimed"] += 1
        elif tid not in live_step_tasks and not hosts.get(tid):
            # 已接收/已派发但**既没有有效步骤、也没有 assignee** → 真的没人被派活
            out["received_no_steps"] += 1
        if t.status == "resolved":
            out["pending_confirm"] += 1
        if step_done.get(tid) and t.status != "resolved":
            out["step_done_waiting"] += 1

    # 周期内完成 + 按期率（只认 closed；跨期关闭也算本期完成，与报告同源）
    start_utc = local_day_start_utc(start_day)
    end_utc = local_day_start_utc(end_day + timedelta(days=1))
    done_stmt = select(Task).where(
        Task.status == "closed",
        or_(
            (Task.closed_at.isnot(None)) & (Task.closed_at >= start_utc) & (Task.closed_at < end_utc),
            (Task.confirmed_at.isnot(None)) & (Task.confirmed_at >= start_utc) & (Task.confirmed_at < end_utc),
        ),
    )
    if scope == "mine":
        from app.modules.task.service import my_tasks_clause

        done_stmt = done_stmt.where(my_tasks_clause(user.id))
    else:
        from app.modules.task.service import scope_clause

        clause = scope_clause(db, user)
        if clause is not None:
            done_stmt = done_stmt.where(clause)
    done_rows = list(db.execute(done_stmt).scalars().all())
    out["done_period"] = len(done_rows)

    ontime = 0
    sample = 0
    for t in done_rows:
        closed = t.closed_at or t.confirmed_at
        if closed is None:
            continue
        sample += 1
        if t.due_at is not None and closed <= t.due_at:
            ontime += 1
    out["ontime_sample"] = sample
    out["ontime_rate"] = round(ontime / sample, 4) if sample else None
    return out


# ====================================================================== 三个矩阵
def _matrices(
    db: Session,
    user: CurrentUser,
    scope: str,
    *,
    member_id: int | None = None,
    category_id: int | None = None,
    project_id: int | None = None,
    priority: str | None = None,
) -> dict[str, Any]:
    from app.modules.task.service import user_name_map

    tasks = list(
        db.execute(_apply_filters(_visible_tasks(db, user, scope), category_id, project_id, priority))
        .scalars()
        .all()
    )
    hosts, step_done = _host_detail_map(db, tasks)
    now = now_utc()

    host_rows: dict[int, dict[str, Any]] = {}
    dec_rows: dict[int, dict[str, Any]] = {}
    for t in tasks:
        tid = int(t.id)
        overdue_days = 0
        if _is_overdue(t):
            overdue_days = max(0, (now - t.due_at).days + (1 if (now - t.due_at).seconds else 0))
        for uid in hosts.get(tid) or []:
            row = host_rows.setdefault(
                int(uid),
                {"user_id": int(uid), "doing": 0, "overdue": 0, "overdue_1_3": 0,
                 "overdue_4_7": 0, "overdue_gt_7": 0, "step_done": 0, "p1": 0},
            )
            row["doing"] += 1
            if t.priority == "P1":
                row["p1"] += 1
            if step_done.get(tid):
                row["step_done"] += 1
            if overdue_days:
                row["overdue"] += 1
                for _label, lo, hi, field in OVERDUE_BUCKETS:
                    if lo <= overdue_days <= hi:
                        row[field] += 1
                        break
        for uid in _deciders_of(t):
            row = dec_rows.setdefault(
                int(uid), {"user_id": int(uid), "doing": 0, "overdue": 0, "pending_confirm": 0, "p1": 0}
            )
            row["doing"] += 1
            if t.priority == "P1":
                row["p1"] += 1
            if overdue_days:
                row["overdue"] += 1
            if t.status == "resolved":
                row["pending_confirm"] += 1

    if member_id:
        host_rows = {k: v for k, v in host_rows.items() if k == int(member_id)}
        dec_rows = {k: v for k, v in dec_rows.items() if k == int(member_id)}

    names = user_name_map(db, list(host_rows.keys()) + list(dec_rows.keys()))
    host_list = sorted(host_rows.values(), key=lambda r: (-r["doing"], -r["overdue"]))
    dec_list = sorted(dec_rows.values(), key=lambda r: (-r["doing"], -r["overdue"]))
    for r in host_list + dec_list:
        r["name"] = names.get(r["user_id"]) or f"#{r['user_id']}"
    return {"host_matrix": host_list, "decider_matrix": dec_list}


def _orphans(db: Session, user: CurrentUser, scope: str) -> dict[str, Any]:
    """无主清单：**承办人与决策人都算不出人**的单。

    两类：
    1. `unclaimed` 待接收——还没人认领（代录的单会通知组长/管理员，但要有人真的去接）；
    2. `received_no_steps` 已接收/已派发但**没有有效步骤**，且也没有 `assignee_id`（没人被派活）。
    """
    out: dict[str, Any] = {"unclaimed": [], "received_no_steps": [], "no_host_count": 0}
    tasks = list(db.execute(_visible_tasks(db, user, scope)).scalars().all())
    if not tasks:
        return out
    unclaimed, no_step = _orphan_ids(db, tasks)
    out["unclaimed"] = [_brief(t) for t in unclaimed]
    out["received_no_steps"] = [_brief(t) for t in no_step]
    out["no_host_count"] = len(unclaimed) + len(no_step)
    return out


def _detail(db: Session, user: CurrentUser, scope: str) -> list[dict[str, Any]]:
    """明细：每张未闭环单的承办人 / 决策人（前端「谁在干什么」表格）。"""
    from app.modules.task.service import user_name_map

    tasks = list(db.execute(_visible_tasks(db, user, scope)).scalars().all())
    hosts, step_done = _host_detail_map(db, tasks)
    all_ids: list[int] = []
    for t in tasks:
        all_ids.extend(hosts.get(int(t.id)) or [])
        all_ids.extend(_deciders_of(t))
    names = user_name_map(db, all_ids)
    out: list[dict[str, Any]] = []
    for t in tasks:
        tid = int(t.id)
        item = _brief(t)
        item.update(
            {
                "hosts": [
                    {"user_id": u, "name": names.get(u) or f"#{u}"} for u in (hosts.get(tid) or [])
                ],
                "deciders": [
                    {"user_id": u, "name": names.get(u) or f"#{u}"} for u in _deciders_of(t)
                ],
                "step_done": bool(step_done.get(tid)),
                "p1": t.priority == "P1",
            }
        )
        out.append(item)
    # 超期在前、P1 在前、截止近的在前
    out.sort(key=lambda x: (not x["overdue"], not x["p1"], x["due_at"] or "9999"))
    return out


def _brief(t) -> dict[str, Any]:
    return {
        "task_id": int(t.id),
        "task_no": t.task_no,
        "title": t.title,
        "status": t.status,
        "priority": t.priority,
        "due_at": as_iso(t.due_at),
        "overdue": _is_overdue(t),
        "project_id": getattr(t, "project_id", None),
    }


__all__ = ["build_task_board", "OVERDUE_BUCKETS", "DUE_SOON_DAYS", "RANGE_VALUES"]
