"""任务导图聚合服务（docs/21）。

**纯查询 + 内存聚合，不写库。**

口径铁律（改代码前必读）：
1. **scope 复用** `service.my_tasks_clause` / `service.scope_clause`，**禁止**在本文件另写 OR 条件
   （历史上工作台就是因为另写了一份 `owner_id = 我`，导致待办恒为 0）；
2. **进度**统一走 `service.progress_of_task()`（ops 7 态 + 子任务加权 / project 6 态映射），
   前端与详情页同源，**不得**在这里重算；
3. **逾期**判定与 `build_flow()` 一致：`due_at 非空 and status != closed and due_at < now`；
4. **时间窗**的「本期有动作」三路并集必须复用 `service.task_in_period_clause()`（与报告中心同口径）；
5. **分类**是二级表：`task.category_id` → join `task_category`（`task.category` 旧枚举列已删除）。

层级（L1~L5）：
    一级分类(task_type) → 二级分类(task_category.name) → 优先级 → 状态 → 任务
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import forbidden, validation_error
from app.core.logging import get_logger
from app.core.permissions import SCOPE_ALL, SCOPE_TEAM, CurrentUser
from app.core.timeutil import as_iso, now_utc, today_local
from app.modules.task import categories as cat
from app.modules.task import service
from app.modules.task.models import (
    PRIORITIES,
    priority_label as task_priority_label,
    LEGACY_TASK_STATUSES,
    OPS_STATUSES,
    TASK_STATUS_ACTIVE,
    TASK_STATUS_CLOSED,
    TASK_STATUS_RESOLVED,
    TASK_TYPE_OPS,
    TASK_TYPE_PROJECT,
    Task,
    TaskCategory,
)

logger = get_logger(__name__)

# ---------------------------------------------------------------- 常量
#: 一级分类固定顺序（运维在前、专项在后）——与菜单/列表的「任务类型」口径一致
TYPE_ORDER: tuple[str, ...] = (TASK_TYPE_OPS, TASK_TYPE_PROJECT)

#: 状态节点顺序：ops 7 态在前，project 旧态在后（前端图例按这个顺序取色）
STATUS_ORDER: tuple[str, ...] = tuple(dict.fromkeys([*OPS_STATUSES, *LEGACY_TASK_STATUSES]))

#: 优先级内部码顺序（与 models.PRIORITIES 一致：P1 → P3；界面展示为 高/中/低）
PRIORITY_ORDER: tuple[str, ...] = tuple(PRIORITIES)

#: 截断硬上限（docs/21 §5.2）
LEAF_LIMIT_MAX = 100
MAX_TASKS_MAX = 2000
LEAF_LIMIT_DEFAULT = 30
MAX_TASKS_DEFAULT = 500

#: 中文名（F1：代号必须带中文；与前端 utils/constants.ts 的 TASK_STATUS 对齐）
STATUS_LABELS: dict[str, str] = {
    "pending_receive": "待接收",
    "received": "已接收",
    "assigned": "已派发",
    "processing": "处理中",
    "suspended": "已挂起",
    "resolved": "待确认",
    "closed": "已关闭",
    "draft": "草稿",
    "open": "待处理",
    "in_progress": "进行中",
    "pending": "等待中",
}
STATUS_HELP: dict[str, str] = {
    "pending_receive": "已反馈，等运维接单",
    "received": "有人认领，待决定谁处理",
    "assigned": "已指派给处理人，等待开始",
    "processing": "处理人正在处理",
    "suspended": "暂时停下，等待外部条件或人（可恢复）",
    "resolved": "处理人已提交结果，等接收人确认",
    "closed": "确认通过或已停止，闭环结束",
    "draft": "专项任务草稿",
    "open": "专项任务：待开始",
    "in_progress": "专项任务：正在推进",
    "pending": "专项任务：等待外部条件",
}

RANGE_VALUES = ("active", "month", "quarter", "custom")
SCOPE_VALUES = ("mine", "all")


def can_see_all_tasks(user: CurrentUser) -> bool:
    """「看全部任务」的**唯一口径**（docs/21 §5.5，D3 拍板）。

    管理员，或角色数据范围为 TEAM/ALL。

    ⚠️ 不要用 `user.has("task:edit")` 代替：「能编辑任务」≠「能看全部任务」。
    前端 `TaskListView.vue` 的历史实现用的是 `auth.isAdmin || auth.has('task:edit')`，
    与后端 data_scope 口径不一致（能编辑但 data_scope=SELF 的角色，列表能切"全部"、导图会 403）。
    """
    return bool(getattr(user, "is_admin", False)) or getattr(user, "data_scope", None) in (SCOPE_TEAM, SCOPE_ALL)


# ====================================================================== 参数解析
def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        out = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(out, hi))


def _period_of(range_key: str, start: str | None, end: str | None) -> tuple[datetime | None, datetime | None, dict[str, Any] | None]:
    """把 range 参数解析成 UTC 区间（None 表示不按时间过滤）。

    日期一律按**北京时间自然日**（`today_local()` 口径）解释，再转 UTC ——
    直接用 UTC 日期会让北京时间 00:00–08:00 落在前一天（报告区间踩过这个坑）。
    """
    from app.core.timeutil import local_day_start_utc

    today = today_local()
    if range_key == "active":
        return None, None, None
    if range_key == "month":
        first = today.replace(day=1)
        start_day, end_day = first, today
        # 本月区间取「月初 ~ 今天」（汇报语境：本月已发生的事，不含未来）
        start_utc = local_day_start_utc(start_day)
        end_utc = local_day_start_utc(end_day) + _one_day()
        return start_utc, end_utc, {"start": start_day.isoformat(), "end": end_day.isoformat()}
    if range_key == "quarter":
        q = (today.month - 1) // 3
        first = today.replace(month=q * 3 + 1, day=1)
        start_utc = local_day_start_utc(first)
        end_utc = local_day_start_utc(today) + _one_day()
        return start_utc, end_utc, {"start": first.isoformat(), "end": today.isoformat()}
    # custom
    if not start or not end:
        raise validation_error("range=custom 时必须同时提供 start 与 end（YYYY-MM-DD）")
    try:
        s = datetime.strptime(start.strip(), "%Y-%m-%d").date()
        e = datetime.strptime(end.strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise validation_error("start / end 必须是 YYYY-MM-DD 格式") from exc
    if e < s:
        raise validation_error("end 不能早于 start")
    start_utc = local_day_start_utc(s)
    end_utc = local_day_start_utc(e) + _one_day()
    return start_utc, end_utc, {"start": s.isoformat(), "end": e.isoformat()}


def _one_day():
    from datetime import timedelta

    return timedelta(days=1)


# ====================================================================== 节点组装
def _new_node(node_id: str, label: str, **extra: Any) -> dict[str, Any]:
    node = {
        "id": node_id,
        "label": label,
        "total": 0,
        "open": 0,
        "resolved": 0,
        "done": 0,
        "overdue": 0,
        "progress": 0,
        "children": [],
    }
    node.update(extra)
    return node


def _finish_node(node: dict[str, Any], percents: list[int]) -> dict[str, Any]:
    """算 `progress`（**算术平均**，不是求和）并裁掉空分支。

    已关闭任务视为 100% 参与平均（它们确实是"完成的活"），否则 9 单干完、剩 1 单 0%
    会显示 0%，汇报彻底失真。`total=0` 的节点由调用方裁掉，不会走到除零。
    """
    total = len(percents)
    node["progress"] = int(round(sum(percents) / total)) if total else 0
    node["children"] = [c for c in node["children"] if c.get("total", 0) > 0 or c.get("children")]
    return node


def build_map(
    db: Session,
    user: CurrentUser,
    *,
    scope: str = "mine",
    range_key: str = "active",
    start: str | None = None,
    end: str | None = None,
    task_type: str | None = "all",
    leaf_limit: int = LEAF_LIMIT_DEFAULT,
    max_tasks: int = MAX_TASKS_DEFAULT,
) -> dict[str, Any]:
    """构建任务导图数据（docs/21 §5.2 / §5.3）。

    一次查询 + 内存聚合，**禁止 N+1**（子任务统计走 `_subtask_stats_map` 批量取）。
    """
    scope = (scope or "mine").strip()
    if scope not in SCOPE_VALUES:
        raise validation_error(f"scope 只能是 mine / all，当前是 {scope}")
    range_key = (range_key or "active").strip()
    if range_key not in RANGE_VALUES:
        raise validation_error(f"range 只能是 {'/'.join(RANGE_VALUES)}，当前是 {range_key}")

    # scope=all 必须显式有权限 -> 403，**不能静默降级为 mine**（否则组长以为"全部就这么多"）
    if scope == "all" and not can_see_all_tasks(user):
        raise forbidden("无权查看全部任务（需要管理员或数据范围为组内/全部）")

    leaf_limit = _clamp_int(leaf_limit, LEAF_LIMIT_DEFAULT, 1, LEAF_LIMIT_MAX)
    max_tasks = _clamp_int(max_tasks, MAX_TASKS_DEFAULT, 1, MAX_TASKS_MAX)

    start_utc, end_utc, period = _period_of(range_key, start, end)

    tt = (task_type or "all").strip()
    if tt not in ("all", TASK_TYPE_OPS, TASK_TYPE_PROJECT):
        raise validation_error("task_type 只能是 ops / project / all")

    # ---- 1) 一次查出任务行（join task_category 取分类名/排序，避免二次查）
    stmt = select(Task, TaskCategory.name, TaskCategory.code, TaskCategory.sort).outerjoin(
        TaskCategory, TaskCategory.id == Task.category_id
    )
    clauses = []
    if scope == "all":
        sc = service.scope_clause(db, user)
        if sc is not None:
            clauses.append(sc)
    else:
        clauses.append(service.my_tasks_clause(user.id))
    if range_key == "active":
        clauses.append(or_(Task.status.in_(TASK_STATUS_ACTIVE), Task.status == TASK_STATUS_RESOLVED))
    else:
        # 三路并集：新建 ∪ 本期关闭 ∪ 本期有处理动作（与报告中心同口径）
        clauses.append(service.task_in_period_clause(db, start_utc, end_utc))
    if tt != "all":
        clauses.append(Task.task_type == tt)
    stmt = stmt.where(and_(*clauses))
    # 叶序与任务列表**严格同源**（置顶 → 优先级 → 截止空值最后 → id 倒序），
    # 内存分组时按此顺序 append 即可继承，无需另写排序。
    for clause in service._order_clauses(service._parse_sort_specs(service.DEFAULT_TASK_SORT), user.id):
        stmt = stmt.order_by(clause)
    stmt = stmt.limit(max_tasks + 1)  # 多取 1 条判断 truncated

    rows = db.execute(stmt).all()
    truncated = len(rows) > max_tasks
    rows = rows[:max_tasks]

    task_ids = [int(r[0].id) for r in rows]
    subtask_stats = service._subtask_stats_map(db, task_ids)
    name_map = service.user_name_map(db, [r[0].assignee_id for r in rows])

    now = now_utc()

    # ---- 2) 逐行算进度 / 逾期，并按 (type, category, priority, status) 分组
    # 分组维度是动态的（二级分类可自定义），用 dict 累加，不预分配数组
    root = _new_node("root", "我的任务" if scope == "mine" else "团队任务")
    type_nodes: dict[str, dict[str, Any]] = {}
    cat_nodes: dict[tuple[str, int], dict[str, Any]] = {}
    prio_nodes: dict[tuple[str, int, str], dict[str, Any]] = {}
    status_nodes: dict[tuple[str, int, str, str], dict[str, Any]] = {}
    # 进度均值用的百分数收集（每个节点各收一份）
    root_pct: list[int] = []
    type_pct: dict[str, list[int]] = {}
    cat_pct: dict[tuple[str, int], list[int]] = {}
    prio_pct: dict[tuple[str, int, str], list[int]] = {}
    status_pct: dict[tuple[str, int, str, str], list[int]] = {}

    kpi = {"total": 0, "open": 0, "resolved": 0, "closed": 0, "overdue": 0, "p1_open": 0, "progress": 0}
    all_pct: list[int] = []

    for row, cat_name, cat_code, cat_sort in rows:
        row: Task
        type_key = (row.task_type or TASK_TYPE_OPS).strip() or TASK_TYPE_OPS
        cat_id = int(row.category_id or 0)
        prio = (row.priority or "P3").strip()
        status = (row.status or "").strip()

        info = service.progress_of_task(row, subtask_stats.get(int(row.id)))
        percent = int(info.get("percent") or 0)
        overdue = bool(row.due_at) and status != TASK_STATUS_CLOSED and row.due_at < now
        is_closed = status == TASK_STATUS_CLOSED
        is_resolved = status == TASK_STATUS_RESOLVED

        # ---- KPI
        kpi["total"] += 1
        if status in TASK_STATUS_ACTIVE:
            kpi["open"] += 1
            if prio == "P1":
                kpi["p1_open"] += 1
        if is_resolved:
            kpi["resolved"] += 1
        if is_closed:
            kpi["closed"] += 1
        if overdue:
            kpi["overdue"] += 1
        all_pct.append(percent)

        # ---- L1 一级分类
        if type_key not in type_nodes:
            type_nodes[type_key] = _new_node(f"type:{type_key}", cat.TYPE_LABELS.get(type_key, type_key))
            type_pct[type_key] = []
        t_node = type_nodes[type_key]
        type_pct[type_key].append(percent)

        # ---- L2 二级分类
        cat_key = (type_key, cat_id)
        if cat_key not in cat_nodes:
            label = cat_name or f"未分类({cat_id})"
            c_node = _new_node(f"cat:{type_key}:{cat_id}", label, code=cat_code or "")
            c_node["_sort"] = int(cat_sort or 0)
            cat_nodes[cat_key] = c_node
            cat_pct[cat_key] = []
            t_node["children"].append(c_node)
        c_node = cat_nodes[cat_key]
        cat_pct[cat_key].append(percent)

        # ---- L3 优先级
        prio_key = (type_key, cat_id, prio)
        if prio_key not in prio_nodes:
            p_node = _new_node(f"prio:{type_key}:{cat_id}:{prio}", _priority_label(prio), priority=prio)
            prio_nodes[prio_key] = p_node
            prio_pct[prio_key] = []
            c_node["children"].append(p_node)
        p_node = prio_nodes[prio_key]
        prio_pct[prio_key].append(percent)

        # ---- L4 状态
        status_key = (type_key, cat_id, prio, status)
        if status_key not in status_nodes:
            s_node = _new_node(
                f"status:{type_key}:{cat_id}:{prio}:{status}",
                STATUS_LABELS.get(status, status),
                help=STATUS_HELP.get(status, ""),
                status=status,
                leaf_truncated=False,
                leaf_total=0,
                children=[],
            )
            status_nodes[status_key] = s_node
            status_pct[status_key] = []
            p_node["children"].append(s_node)
        s_node = status_nodes[status_key]
        status_pct[status_key].append(percent)
        s_node["leaf_total"] += 1

        # ---- L5 叶子（超 leaf_limit 只统计不渲染）
        if s_node["leaf_total"] <= leaf_limit:
            s_node["children"].append(
                {
                    "id": f"task:{int(row.id)}",
                    "label": (row.title or "").strip() or f"任务 {int(row.id)}",
                    "task_id": int(row.id),
                    "task_no": row.task_no or "",
                    "status": status,
                    "status_label": STATUS_LABELS.get(status, status),
                    "help": STATUS_HELP.get(status, ""),
                    "priority": prio,
                    "progress": percent,
                    "due_at": as_iso(row.due_at) if row.due_at else None,
                    "overdue": overdue,
                    "pinned": bool(row.pinned_at is not None and row.pinned_by == user.id),
                    "assignee_name": name_map.get(row.assignee_id) or "",
                    "category_path": cat.category_path({"task_type": type_key, "name": cat_name or ""}),
                    "done": is_closed,
                }
            )
        else:
            s_node["leaf_truncated"] = True

    # ---- 3) 挂上 root 的子节点（**必须在 _apply_counts 之前**：
    #        root 的统计是从 children 求和的，先算后挂会得到 total=0）
    root["children"] = list(type_nodes.values())

    # ---- 4) 自底向上累加统计 + 算均值（状态 → 优先级 → 分类 → 一级 → root）
    for key, node in status_nodes.items():
        _apply_counts(node, status_pct[key])
    for key, node in prio_nodes.items():
        _apply_counts(node, prio_pct[key])
    for key, node in cat_nodes.items():
        _apply_counts(node, cat_pct[key])
    for key, node in type_nodes.items():
        _apply_counts(node, type_pct[key])
    _apply_counts(root, all_pct)

    # ---- 5) 排序 + 裁剪
    def _sort_children(node: dict[str, Any]) -> None:
        kids = node.get("children") or []
        if not kids:
            return
        # L5 叶子已在 SQL 侧排好序，不要重排（叶序必须与任务列表同源）
        if kids and kids[0].get("task_id") is not None:
            return
        kids.sort(key=_child_sort_key)
        for k in kids:
            _sort_children(k)

    def _child_sort_key(n: dict[str, Any]) -> tuple:
        nid = n.get("id", "")
        if nid.startswith("type:"):
            t = nid.split(":", 1)[1]
            return (0, TYPE_ORDER.index(t) if t in TYPE_ORDER else 99, 0, 0)
        if nid.startswith("cat:"):
            return (1, 0, n.get("_sort", 0), 0)
        if nid.startswith("prio:"):
            p = n.get("priority", "")
            return (2, PRIORITY_ORDER.index(p) if p in PRIORITY_ORDER else 99, 0, 0)
        if nid.startswith("status:"):
            s = n.get("status", "")
            return (3, STATUS_ORDER.index(s) if s in STATUS_ORDER else 99, 0, 0)
        return (9, 0, 0, 0)

    _sort_children(root)
    # 裁掉空分支（根治：只保留 total>0 或仍有子节点的）
    root["children"] = [c for c in root["children"] if c.get("total", 0) > 0 or c.get("children")]

    kpi["progress"] = int(round(sum(all_pct) / len(all_pct))) if all_pct else 0

    # 清理内部临时键，避免泄漏到响应
    _strip_internal(root)

    return {
        "scope": scope,
        "range": range_key,
        "period": period or {},
        "generated_at": as_iso(now),
        "truncated": truncated,
        "kpi": kpi,
        "root": root,
    }


def _priority_label(prio: str) -> str:
    """优先级展示名：高 / 中 / 低（F1：不向用户暴露内部代号）。"""
    return task_priority_label(prio) or prio


def _apply_counts(node: dict[str, Any], percents: list[int]) -> None:
    """给节点补齐 `total / open / resolved / done / overdue / progress`。

    - **total**：状态节点取 `leaf_total`（含被 `leaf_limit` 截断、未渲染的叶子），
      其余节点取子节点求和 —— 这样 `leaf_limit` 只影响**渲染条数**，不影响统计，
      「子节点 total 之和 == 父节点 total」与「open+resolved+done == total」同时成立；
    - **progress**：算术平均（**不是求和**），已关闭任务按 100% 参与（见 §3.6）。
    """
    kids = node.get("children") or []
    is_status_level = "leaf_total" in node

    if is_status_level:
        # 状态节点的叶子可能被截断：统计用全量 percents 长度，而不是渲染出来的 kids 数
        node["total"] = int(node.get("leaf_total") or 0)
        node["open"] = sum(1 for k in kids if k.get("status") in TASK_STATUS_ACTIVE)
        node["resolved"] = sum(1 for k in kids if k.get("status") == TASK_STATUS_RESOLVED)
        node["done"] = sum(1 for k in kids if k.get("status") == TASK_STATUS_CLOSED)
        node["overdue"] = sum(1 for k in kids if k.get("overdue"))
        if node["total"] > len(kids):
            # 被截断：未渲染的叶子同样是"本状态、本优先级"，按状态归类补齐计数
            missing = node["total"] - len(kids)
            status = node.get("status")
            if status in TASK_STATUS_ACTIVE:
                node["open"] += missing
            elif status == TASK_STATUS_RESOLVED:
                node["resolved"] += missing
            elif status == TASK_STATUS_CLOSED:
                node["done"] += missing
    else:
        node["total"] = sum(int(k.get("total", 0)) for k in kids)
        node["open"] = sum(int(k.get("open", 0)) for k in kids)
        node["resolved"] = sum(int(k.get("resolved", 0)) for k in kids)
        node["done"] = sum(int(k.get("done", 0)) for k in kids)
        node["overdue"] = sum(int(k.get("overdue", 0)) for k in kids)

    node["progress"] = int(round(sum(percents) / len(percents))) if percents else 0


def _strip_internal(node: dict[str, Any]) -> None:
    for k in ("_sort", "_drop_sort", "_key_cat", "_key_prio"):
        node.pop(k, None)
    for child in node.get("children") or []:
        _strip_internal(child)
