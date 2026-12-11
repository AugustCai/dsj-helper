"""报告业务层（docs/07 §8）：先统计后叙述。

- 统计直接查已有表（`alert`、`task`、`resource_daily_metric`、`inspect_job`、`resource`），
  用 `has_table` 守卫：表不存在时输出 0 而不是报错；
- AI 不可用：只输出数据统计部分（`ai_generated=false`，叙述段为空）；
- 导出：`md` / `html`（HTML 复用任务模块的安全 Markdown 渲染器 + 水印）。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import forbidden, not_found, validation_error
from app.core.logging import get_logger
from app.core.pagination import PageParams, apply_sort, make_page
from app.core.timeutil import as_iso, local_day_start_utc, now_utc, today_local
from app.core.permissions import CurrentUser, SCOPE_ALL
from app.modules.dashboard.datasets import has_table
from app.modules.report.models import (
    REPORT_MONTHLY,
    REPORT_TYPES,
    REPORT_WEEKLY,
    SCOPE_ALL,
    SCOPE_PROJECT,
    SCOPE_TEAM,
    SCOPE_USER,
    STATUS_FAILED,
    STATUS_SUCCESS,
    Report,
)

logger = get_logger(__name__)

SCOPE_LABELS = {SCOPE_USER: "个人", SCOPE_TEAM: "团队", SCOPE_PROJECT: "专项", SCOPE_ALL: "全体"}
STATUS_LABELS = {
    "draft": "草稿",
    # 旧 6 态（专项任务）
    "open": "待处理",
    "in_progress": "进行中",
    "pending": "等待中",
    # 运维任务 7 态（docs/18 §4.1）
    "pending_receive": "待接收",
    "received": "已接收",
    "assigned": "已派发",
    "processing": "处理中",
    # 挂起（第 13 轮需求 5）：未闭环，报表统计里必须能认出来
    "suspended": "已挂起",
    "resolved": "待确认",
    "closed": "已关闭",
}


# ====================================================================== 周期
def default_period(report_type: str, ref: date | None = None) -> tuple[date, date]:
    """默认周期：周报=上一个自然周（周一~周日）；月报=上一个自然月。"""
    ref = ref or today_local()
    if report_type == REPORT_WEEKLY:
        this_monday = ref - timedelta(days=ref.weekday())
        start = this_monday - timedelta(days=7)
        return start, start + timedelta(days=6)
    if report_type == REPORT_MONTHLY:
        first = ref.replace(day=1)
        end = first - timedelta(days=1)
        return end.replace(day=1), end
    raise validation_error(f"非法的报告类型：{report_type}")


def resolve_period(report_type: str, period_start: date | None, period_end: date | None) -> tuple[date, date]:
    if period_start and period_end:
        if period_end < period_start:
            raise validation_error("period_end 不能早于 period_start")
        if (period_end - period_start).days > 400:
            raise validation_error("统计周期过长")
        return period_start, period_end
    return default_period(report_type)


def _scope_clause_for_tasks(db: Session, user: CurrentUser, scope_type: str, scope_id: int | None):
    """报告的任务范围条件。

    ⚠️ **口径修正（docs/24 §3，C 口径）**：个人 / 团队报告历史按 `Task.owner_id` 过滤，
    而 `owner_id` 在建单后基本不变（= 建单时的 `assignee_id or 建单人`）。运维任务普遍由
    接收人建单、再拆步骤派给多人，于是**给组员出的个人周报里没有他干的活**。
    现在个人报告按「承办人 ∪ 决策人」取并集（既算他干的，也算他负责推进的）。
    """
    from app.modules.task.models import Task
    from app.modules.task import service as task_service

    if scope_type == SCOPE_USER:
        uid = int(scope_id or user.id)
        return or_(task_service.task_host_clause(db, uid), task_service.task_decider_clause(uid))
    if scope_type == SCOPE_TEAM:
        from app.core.permissions import team_user_ids

        ids = team_user_ids(db, user)
        if ids is None:
            return None
        id_list = sorted({int(i) for i in ids})
        if not id_list:
            return Task.id.is_(None)
        # 团队 = 这些人的「承办 ∪ 决策」并集（同一口径，不因人数变多而换写法）
        return or_(
            *[task_service.task_host_clause(db, i) for i in id_list],
            *[task_service.task_decider_clause(i) for i in id_list],
        )
    if scope_type == SCOPE_PROJECT:
        return Task.project_id == scope_id if scope_id else None
    clause = task_service.scope_clause(db, user)
    return clause


def check_scope_permission(user: CurrentUser, scope_type: str, scope_id: int | None) -> None:
    """范围权限：admin 全部；leader 可看团队与组员个人；operator 只能看自己。"""
    if user.is_admin:
        return
    if scope_type == SCOPE_ALL:
        raise forbidden("仅管理员可生成全体报告")
    if scope_type == SCOPE_TEAM:
        if not (user.data_scope == SCOPE_TEAM or user.has("report:view:team")):
            raise forbidden("无权生成团队报告")
        return
    if scope_type == SCOPE_USER:
        if scope_id and scope_id != user.id and user.data_scope != SCOPE_TEAM:
            raise forbidden("无权查看他人报告")
        return
    if scope_type == SCOPE_PROJECT:
        return


# ====================================================================== 统计
def collect_stats(db: Session, user: CurrentUser, *, scope_type: str, scope_id: int | None, start: date, end: date) -> dict[str, Any]:
    start_utc = local_day_start_utc(start)
    end_utc = local_day_start_utc(end + timedelta(days=1))
    stats: dict[str, Any] = {
        "period": {"from": start.isoformat(), "to": end.isoformat(), "days": (end - start).days + 1},
        "scope": {"type": scope_type, "id": scope_id, "label": SCOPE_LABELS.get(scope_type, scope_type)},
    }
    stats.update(_stats_resources(db, user, scope_type, scope_id))
    stats.update(_stats_inspect(db, scope_type, scope_id, start_utc, end_utc))
    stats.update(_stats_alerts(db, user, scope_type, scope_id, start_utc, end_utc))
    stats.update(_stats_tasks(db, user, scope_type, scope_id, start_utc, end_utc))
    stats.update(_stats_metrics(db, user, scope_type, scope_id, start, end))
    return stats


def _stats_resources(db: Session, user: CurrentUser, scope_type: str, scope_id: int | None) -> dict[str, Any]:
    if not has_table(db, "resource"):
        return {"resource_total": 0, "important_total": 0, "inspect_cov": 0.0}
    try:
        from app.modules.resource.models import Resource

        from app.modules.dashboard.datasets import resource_scope_ids

        scope = resource_scope_ids(db, user)
        stmt = select(func.count()).select_from(Resource)
        imp = select(func.count()).select_from(Resource).where(Resource.resource_level == "important")
        if scope is not None:
            if not scope:
                return {"resource_total": 0, "important_total": 0, "inspect_cov": 0.0}
            stmt = stmt.where(Resource.id.in_(scope))
            imp = imp.where(Resource.id.in_(scope))
        total = int(db.execute(stmt).scalar() or 0)
        important = int(db.execute(imp).scalar() or 0)
        with_plan = important
        if has_table(db, "inspect_plan") and important:
            try:
                from app.modules.inspect.models import InspectPlan

                plan_stmt = select(func.count(func.distinct(InspectPlan.resource_id))).where(InspectPlan.enabled.is_(True))
                if scope is not None:
                    plan_stmt = plan_stmt.where(InspectPlan.resource_id.in_(scope))
                with_plan = int(db.execute(plan_stmt).scalar() or 0)
            except Exception:  # noqa: BLE001
                with_plan = important
        return {
            "resource_total": total,
            "important_total": important,
            "inspect_cov": round(min(with_plan / important, 1.0), 4) if important else 0.0,
        }
    except Exception as exc:  # noqa: BLE001
        logger.debug("report resource stats failed: %s", exc)
        return {"resource_total": 0, "important_total": 0, "inspect_cov": 0.0}


def _stats_inspect(db: Session, scope_type: str, scope_id: int | None, start_utc: datetime, end_utc: datetime) -> dict[str, Any]:
    if not has_table(db, "inspect_job"):
        return {"check_total": 0, "check_success": 0, "check_success_rate": 0.0, "check_p95_ms": 0}
    try:
        from sqlalchemy import text

        row = db.execute(
            text(
                "SELECT COUNT(*), SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) "
                "FROM inspect_job WHERE due_at >= :s AND due_at < :e"
            ),
            {"s": start_utc, "e": end_utc},
        ).first()
        total = int(row[0] or 0) if row else 0
        ok = int(row[1] or 0) if row else 0
        p95 = 0
        if has_table(db, "inspect_snapshot"):
            try:
                p95 = int(db.execute(text("SELECT MAX(duration_ms) FROM inspect_snapshot WHERE checked_at >= :s AND checked_at < :e"), {"s": start_utc, "e": end_utc}).scalar() or 0)
            except Exception:  # noqa: BLE001
                p95 = 0
        return {"check_total": total, "check_success": ok, "check_success_rate": round(ok / total, 4) if total else 0.0, "check_p95_ms": p95}
    except Exception as exc:  # noqa: BLE001
        logger.debug("report inspect stats failed: %s", exc)
        return {"check_total": 0, "check_success": 0, "check_success_rate": 0.0, "check_p95_ms": 0}


def _stats_alerts(db: Session, user: CurrentUser, scope_type: str, scope_id: int | None, start_utc: datetime, end_utc: datetime) -> dict[str, Any]:
    empty = {
        "alert_new": 0,
        "alert_by_category": [],
        "alert_by_severity": [],
        "alert_closed": 0,
        "alert_close_rate": 0.0,
        "mtta_minutes": None,
        "mttr_minutes": None,
        "top_resources": [],
    }
    if not has_table(db, "alert"):
        return empty
    try:
        from app.modules.alert.models import Alert
        from app.modules.dashboard.datasets import resource_scope_ids

        scope = resource_scope_ids(db, user)
        base = select(Alert).where(Alert.first_fired_at >= start_utc, Alert.first_fired_at < end_utc)
        if scope is not None:
            if not scope:
                return empty
            base = base.where(Alert.resource_id.in_(scope))
        alerts = list(db.execute(base).scalars().all())
        total = len(alerts)
        by_cat: dict[str, int] = {}
        by_sev: dict[str, int] = {}
        by_res: dict[int, int] = {}
        ack_deltas: list[float] = []
        resolve_deltas: list[float] = []
        closed = 0
        for a in alerts:
            by_cat[a.category or "UNKNOWN"] = by_cat.get(a.category or "UNKNOWN", 0) + 1
            by_sev[a.severity or "-"] = by_sev.get(a.severity or "-", 0) + 1
            by_res[a.resource_id] = by_res.get(a.resource_id, 0) + 1
            if a.status in ("resolved", "closed") or a.resolved_at is not None:
                closed += 1
            if getattr(a, "acknowledged_at", None) and a.first_fired_at:
                ack_deltas.append((a.acknowledged_at - a.first_fired_at).total_seconds() / 60)
            if a.resolved_at and a.first_fired_at:
                resolve_deltas.append((a.resolved_at - a.first_fired_at).total_seconds() / 60)
        top = sorted(by_res.items(), key=lambda x: -x[1])[:10]
        names = _resource_names(db, [r for r, _ in top])
        return {
            "alert_new": total,
            "alert_by_category": [{"name": k, "value": v} for k, v in sorted(by_cat.items(), key=lambda x: -x[1])],
            "alert_by_severity": [{"name": k, "value": v} for k, v in sorted(by_sev.items())],
            "alert_closed": closed,
            "alert_close_rate": round(closed / total, 4) if total else 0.0,
            "mtta_minutes": round(sum(ack_deltas) / len(ack_deltas), 1) if ack_deltas else None,
            "mttr_minutes": round(sum(resolve_deltas) / len(resolve_deltas), 1) if resolve_deltas else None,
            "top_resources": [{"resource_id": rid, "name": names.get(rid) or f"资源{rid}", "count": cnt} for rid, cnt in top],
        }
    except Exception as exc:  # noqa: BLE001
        logger.debug("report alert stats failed: %s", exc)
        return empty


def _stats_tasks(db: Session, user: CurrentUser, scope_type: str, scope_id: int | None, start_utc: datetime, end_utc: datetime) -> dict[str, Any]:
    """任务统计（docs/18 §16.3 口径修正）。

    **修正前**：只按 `created_at ∈ [start, end)` 过滤 → 上期创建、本期关闭的任务不计入本期完成数，
    周报出现"本周完成 0 单"却实际干了 5 单。

    **修正后**：覆盖「在该周期内有过工作发生的任务」，即三者并集：
    1. 新建：`created_at ∈ [start, end)` —— 本期新增了多少问题；
    2. 完成：`closed_at ∈ [start, end)` —— 本期关掉了多少单（**跨期任务也算**）；
    3. 有处理动作：`id IN (SELECT task_id FROM task_progress WHERE created_at ∈ [start,end))`。

    另增加「运维任务专项」口径（§16.4）：平均响应/处理时长、打回率、反馈来源分布。
    """
    empty = {
        "task_created": 0,
        "task_done": 0,
        "task_open": 0,
        "task_overdue": 0,
        "task_by_status": [],
        "by_category": [],
        "contributors": [],
        "task_list": [],
        "ops_task": {},
    }
    if not has_table(db, "task"):
        return empty
    try:
        from app.modules.task.models import Task
        from app.modules.task.service import task_in_period_clause, user_name_map

        clause = _scope_clause_for_tasks(db, user, scope_type, scope_id)
        # 三路并集（新建 ∪ 本期关闭 ∪ 本期有处理动作）抽到 task.service，与任务导图共用同一口径
        # （docs/21 §5.3.2：不能在两处各写一份 OR 条件，否则汇报数字对不上）
        stmt = select(Task).where(task_in_period_clause(db, start_utc, end_utc))
        if clause is not None:
            stmt = stmt.where(clause)
        tasks = list(db.execute(stmt.order_by(Task.updated_at.desc())).scalars().all())

        # 本期关闭的任务（跨期也算，供"完成"口径）
        closed_ids = {int(t.id) for t in tasks if t.closed_at is not None and start_utc <= t.closed_at < end_utc}
        created_ids = {int(t.id) for t in tasks if start_utc <= t.created_at < end_utc}

        now = now_utc()
        by_status: dict[str, int] = {}
        contributors: dict[int, dict[str, int]] = {}
        overdue = 0
        done = 0
        for t in tasks:
            by_status[t.status] = by_status.get(t.status, 0) + 1
            is_done = int(t.id) in closed_ids
            if is_done:
                done += 1
            if t.due_at is not None and t.due_at < now and t.status not in ("resolved", "closed"):
                overdue += 1
            owner = getattr(t, "assignee_id", None) or t.owner_id
            item = contributors.setdefault(int(owner), {"done": 0, "total": 0})
            item["total"] += 1
            if is_done:
                item["done"] += 1
        names = user_name_map(db, contributors.keys())
        contrib_list = sorted(
            [{"user_id": uid, "name": names.get(uid) or f"#{uid}", **v} for uid, v in contributors.items()],
            key=lambda x: (-x["done"], -x["total"]),
        )
        task_list = [
            {
                "id": t.id,
                "task_no": t.task_no,
                "title": t.title,
                "status": t.status,
                "priority": t.priority,
                "owner_id": t.owner_id,
                "is_created": int(t.id) in created_ids,
                "is_closed": int(t.id) in closed_ids,
            }
            for t in tasks[:50]
        ]

        return {
            "task_created": len(created_ids),
            "task_done": done,
            "task_open": len(tasks) - done,
            "task_overdue": overdue,
            "task_total_involved": len(tasks),
            "task_by_status": [{"name": STATUS_LABELS.get(k, k), "value": v} for k, v in by_status.items()],
            # 按任务分类分布（docs/22 §4.5.2「三个落点」之二：报告中心）
            "by_category": _stats_tasks_by_category(db, tasks, closed_ids),
            "contributors": contrib_list[:10],
            "task_list": task_list,
            "ops_task": _stats_ops_tasks(db, tasks, created_ids, closed_ids),
        }
    except Exception as exc:  # noqa: BLE001
        logger.debug("report task stats failed: %s", exc)
        return empty


def _stats_tasks_by_category(db: Session, tasks: list[Any], closed_ids: set[int]) -> list[dict[str, Any]]:
    """报告「按任务分类分布」章节（docs/22 §4.5.2）。

    **口径与 §4.5.1 一致**，且必须建立在 `_stats_tasks()` 已经算好的「本期新建 ∪ 本期关闭 ∪
    本期有处理动作」任务集合上（传入的 `tasks` 就是这个**去重后**的集合），
    不能自己再按 `created_at` 查一遍——否则会退化成"只统计本期新建"，
    跨期关闭的任务在分布里消失，与 `test_report_task_scope.py` 守的口径打架。

    每行::

        {category_path, category_name, task_type, total, active, closed, overdue, ratio, avg_hours}

    | 字段 | 口径 |
    |---|---|
    | `total` | 该分类在集合里的任务数 |
    | `active` | `status != 'closed'`（`resolved` 待确认也算未闭环，与列表 KPI 一致） |
    | `closed` | `status == 'closed'` |
    | `overdue` | `closed_at IS NULL AND due_at < now` |
    | `ratio` | `total / 集合总任务数`，保留 3 位 |
    | `avg_hours` | 已关闭任务的 `AVG(closed_at - created_at)`，保留 1 位；无已关闭任务时 null |

    **分类信息一次批量查**（`_category_map`），不逐任务查库；分类被删/脏数据落到「未分类」桶。
    """
    if not tasks:
        return []
    out: list[dict[str, Any]] = []
    try:
        from app.modules.task.service import _category_map

        cat_map = _category_map(db, [getattr(t, "category_id", None) for t in tasks])
        now = now_utc()
        buckets: dict[Any, dict[str, Any]] = {}
        for t in tasks:
            cid = getattr(t, "category_id", None)
            key = int(cid) if cid else None
            info = cat_map.get(key) or {}
            bucket = buckets.setdefault(
                key,
                {
                    "category_path": info.get("category_path") or "未分类",
                    "category_name": info.get("category_name") or "未分类",
                    "task_type": info.get("category_type"),
                    "total": 0,
                    "active": 0,
                    "closed": 0,
                    "overdue": 0,
                    "_hours": [],
                },
            )
            bucket["total"] += 1
            if t.status == "closed":
                bucket["closed"] += 1
                if getattr(t, "closed_at", None) and getattr(t, "created_at", None):
                    bucket["_hours"].append((t.closed_at - t.created_at).total_seconds() / 3600.0)
            else:
                bucket["active"] += 1
                if getattr(t, "closed_at", None) is None and getattr(t, "due_at", None) is not None and t.due_at < now:
                    bucket["overdue"] += 1
        total_all = len(tasks) or 1
        for bucket in buckets.values():
            hours = bucket.pop("_hours")
            bucket["avg_hours"] = round(sum(hours) / len(hours), 1) if hours else None
            bucket["ratio"] = round(bucket["total"] / total_all, 3)
            out.append(bucket)
        # 任务数多的在前；同数量按分类路径保证顺序稳定（报告每次生成结果可复现）
        out.sort(key=lambda x: (-x["total"], x["category_path"]))
    except Exception as exc:  # noqa: BLE001 - 分布算不出来不应让整份报告失败
        logger.debug("report task by_category failed: %s", exc)
        return []
    return out


def _stats_ops_tasks(db: Session, tasks: list[Any], created_ids: set[int], closed_ids: set[int]) -> dict[str, Any]:
    """运维任务专项章节（docs/18 §16.4）：平均响应/处理时长、打回率、反馈来源分布、超期未关闭。"""
    out: dict[str, Any] = {
        "reported": len(created_ids),
        "closed": len(closed_ids),
        "open": 0,
        "avg_response_hours": None,
        "avg_handle_hours": None,
        "reject_rate": 0.0,
        "rejected_total": 0,
        "by_reporter_org": [],
        "closed_list": [],
        "overdue_list": [],
    }
    try:
        ops = [t for t in tasks if (getattr(t, "task_type", None) or "ops") == "ops"]
        if not ops:
            return out
        now = now_utc()
        resp: list[float] = []
        handle: list[float] = []
        rejected_total = 0
        by_org: dict[str, int] = {}
        overdue_list: list[dict[str, Any]] = []
        closed_list: list[dict[str, Any]] = []
        from app.modules.task.service import user_name_map

        names = user_name_map(db, {getattr(t, "received_by", None) for t in ops} | {getattr(t, "assignee_id", None) for t in ops})
        for t in ops:
            org = (getattr(t, "reporter_org", None) or "未填").strip() or "未填"
            by_org[org] = by_org.get(org, 0) + 1
            rejected_total += int(getattr(t, "rejected_count", 0) or 0)
            received_at = getattr(t, "received_at", None)
            submitted_at = getattr(t, "submitted_at", None)
            closed_at = getattr(t, "closed_at", None)
            if received_at is not None and t.created_at is not None:
                resp.append(max((received_at - t.created_at).total_seconds(), 0) / 3600.0)
            if submitted_at is not None and received_at is not None:
                handle.append(max((submitted_at - received_at).total_seconds(), 0) / 3600.0)
            if int(t.id) in closed_ids:
                closed_list.append(
                    {
                        "task_no": t.task_no,
                        "title": t.title,
                        "reporter": getattr(t, "reporter_name", "") or "-",
                        "assignee": names.get(getattr(t, "assignee_id", None)) or "-",
                        "hours": round((closed_at - t.created_at).total_seconds() / 3600.0, 1) if closed_at and t.created_at else None,
                    }
                )
            if t.status not in ("resolved", "closed"):
                if t.due_at is not None and t.due_at < now:
                    overdue_list.append(
                        {
                            "task_no": t.task_no,
                            "title": t.title,
                            "status": STATUS_LABELS.get(t.status, t.status),
                            "hours": round((now - t.due_at).total_seconds() / 3600.0, 1),
                        }
                    )
        out["open"] = len([t for t in ops if t.status not in ("resolved", "closed")])
        out["avg_response_hours"] = round(sum(resp) / len(resp), 2) if resp else None
        out["avg_handle_hours"] = round(sum(handle) / len(handle), 2) if handle else None
        out["rejected_total"] = rejected_total
        out["reject_rate"] = round(rejected_total / len(ops), 3) if ops else 0.0
        total_org = sum(by_org.values()) or 1
        out["by_reporter_org"] = sorted(
            [{"org": k, "count": v, "ratio": round(v / total_org, 3)} for k, v in by_org.items()],
            key=lambda x: -x["count"],
        )[:10]
        out["closed_list"] = closed_list[:20]
        out["overdue_list"] = sorted(overdue_list, key=lambda x: -x["hours"])[:10]
        return out
    except Exception as exc:  # noqa: BLE001
        logger.debug("ops task stats failed: %s", exc)
        return out


def _stats_metrics(db: Session, user: CurrentUser, scope_type: str, scope_id: int | None, start: date, end: date) -> dict[str, Any]:
    if not has_table(db, "resource_daily_metric"):
        return {"daily_total": [], "metric_days": 0}
    try:
        from app.modules.dashboard.datasets import resource_scope_ids
        from app.modules.inspect.models import ResourceDailyMetric as Metric

        scope = resource_scope_ids(db, user)
        stmt = select(Metric.stat_date, func.sum(Metric.delta_rows)).where(Metric.stat_date >= start, Metric.stat_date <= end).group_by(Metric.stat_date).order_by(Metric.stat_date)
        if scope is not None:
            if not scope:
                return {"daily_total": [], "metric_days": 0}
            stmt = stmt.where(Metric.resource_id.in_(scope))
        rows = db.execute(stmt).all()
        return {
            "daily_total": [{"date": str(r[0])[:10], "value": int(r[1] or 0)} for r in rows],
            "metric_days": len(rows),
        }
    except Exception as exc:  # noqa: BLE001
        logger.debug("report metric stats failed: %s", exc)
        return {"daily_total": [], "metric_days": 0}


def _resource_names(db: Session, ids: list[int]) -> dict[int, str]:
    if not ids or not has_table(db, "resource"):
        return {}
    try:
        from app.modules.resource.models import Resource

        rows = db.execute(select(Resource.id, Resource.schema_name, Resource.object_name, Resource.display_name).where(Resource.id.in_(ids))).all()
        return {r[0]: (r[3] or f"{r[1] + '.' if r[1] else ''}{r[2]}") for r in rows}
    except Exception:  # noqa: BLE001
        return {}


# ====================================================================== 渲染
def render_stats_md(stats: dict[str, Any], title: str) -> str:
    lines = [f"# {title}", "", f"> 统计周期：{stats['period']['from']} ~ {stats['period']['to']}（{stats['period']['days']} 天）"]

    def pct(v: Any) -> str:
        return f"{v * 100:.1f}%" if isinstance(v, (int, float)) else "-"

    lines += ["", "## 一、总体概览", "", "| 指标 | 数值 |", "|------|------|"]
    lines += [
        f"| 资源总数 | {stats.get('resource_total', 0)} |",
        f"| 重点资源 | {stats.get('important_total', 0)} |",
        f"| 巡检覆盖率 | {pct(stats.get('inspect_cov'))} |",
        f"| 采集成功次数 / 总次数 | {stats.get('check_success', 0)} / {stats.get('check_total', 0)} |",
        f"| 采集成功率 | {pct(stats.get('check_success_rate'))} |",
        f"| 新增预警 | {stats.get('alert_new', 0)} |",
        f"| 已闭环预警 | {stats.get('alert_closed', 0)}（闭环率 {pct(stats.get('alert_close_rate'))}） |",
        f"| MTTA / MTTR | {_fmt_min(stats.get('mtta_minutes'))} / {_fmt_min(stats.get('mttr_minutes'))} |",
        f"| 新建任务 / 完成 / 未完成 / 超期 | {stats.get('task_created', 0)} / {stats.get('task_done', 0)} / {stats.get('task_open', 0)} / {stats.get('task_overdue', 0)} |",
    ]

    lines += ["", "## 二、预警分析", ""]
    if stats.get("alert_by_category"):
        lines += ["| 类型 | 数量 |", "|------|------|"]
        lines += [f"| {i['name']} | {i['value']} |" for i in stats["alert_by_category"]]
    else:
        lines.append("- 本期无新增预警")
    if stats.get("top_resources"):
        lines += ["", "### 预警最多资源 Top", "", "| 资源 | 预警数 |", "|------|--------|"]
        lines += [f"| {i['name']} | {i['count']} |" for i in stats["top_resources"]]

    lines += ["", "## 三、任务进展", ""]
    if stats.get("task_by_status"):
        lines += ["| 状态 | 数量 |", "|------|------|"]
        lines += [f"| {i['name']} | {i['value']} |" for i in stats["task_by_status"]]
    else:
        lines.append("- 本期无新建任务")
    # 按任务分类分布（docs/22 §4.5.2）：口径同 §4.5.1，任务集合 = 本期新建 ∪ 本期关闭 ∪ 有处理动作
    by_category = stats.get("by_category") or []
    if by_category:
        lines += [
            "",
            "### 按任务分类分布",
            "",
            "| 任务分类 | 任务数 | 占比 | 未闭环 | 已关闭 | 超期 | 平均处理时长(h) |",
            "|----------|-------:|-----:|-------:|-------:|-----:|----------------:|",
        ]
        for item in by_category:
            lines.append(
                f"| {item.get('category_path') or '-'} | {item.get('total', 0)} | {pct(item.get('ratio'))} | "
                f"{item.get('active', 0)} | {item.get('closed', 0)} | {item.get('overdue', 0)} | "
                f"{_fmt_hours(item.get('avg_hours'))} |"
            )
    if stats.get("contributors"):
        lines += ["", "### 协作者贡献", "", "| 成员 | 完成 | 总计 |", "|------|------|------|"]
        lines += [f"| {c['name']} | {c['done']} | {c['total']} |" for c in stats["contributors"]]

    # ---- 运维任务专项（docs/18 §16.4）
    ops = stats.get("ops_task") or {}
    if ops.get("reported") or ops.get("closed") or ops.get("open"):
        lines += ["", "### 运维任务专项", ""]
        lines += [
            "| 指标 | 数值 |",
            "|------|------|",
            f"| 本期新提出 | {ops.get('reported', 0)} |",
            f"| 本期已关闭 | {ops.get('closed', 0)} |",
            f"| 期末未关闭 | {ops.get('open', 0)} |",
            f"| 平均响应时长 | {_fmt_hours(ops.get('avg_response_hours'))} |",
            f"| 平均处理时长 | {_fmt_hours(ops.get('avg_handle_hours'))} |",
            f"| 打回率 | {ops.get('reject_rate', 0) * 100:.1f}%（打回 {ops.get('rejected_total', 0)} 次） |",
        ]
        if ops.get("by_reporter_org"):
            lines += ["", "#### 按反馈来源", "", "| 反馈人所属 | 数量 | 占比 |", "|-----------|------|------|"]
            lines += [f"| {i['org']} | {i['count']} | {i['ratio'] * 100:.0f}% |" for i in ops["by_reporter_org"]]
        if ops.get("closed_list"):
            lines += ["", "#### 本期关闭清单", "", "| 单号 | 标题 | 提出人 | 处理人 | 用时(h) |", "|------|------|--------|--------|---------|"]
            lines += [
                f"| {i['task_no']} | {i['title']} | {i['reporter']} | {i['assignee']} | {i['hours'] if i['hours'] is not None else '-'} |"
                for i in ops["closed_list"]
            ]
        if ops.get("overdue_list"):
            lines += ["", "#### 超期未关闭（需关注）", "", "| 单号 | 标题 | 状态 | 已超期(h) |", "|------|------|------|-----------|"]
            lines += [f"| {i['task_no']} | {i['title']} | {i['status']} | {i['hours']} |" for i in ops["overdue_list"]]

    lines += ["", "## 四、数据健康", ""]
    if stats.get("daily_total"):
        lines += ["| 日期 | 日增量合计 |", "|------|-----------|"]
        lines += [f"| {i['date']} | {i['value']:,} |" for i in stats["daily_total"]]
    else:
        lines.append("- 本期无日增量数据")
    return "\n".join(lines) + "\n"


def _fmt_hours(v: Any) -> str:
    if v is None:
        return "-"
    return f"{float(v):.1f} 小时"


def _fmt_min(v: Any) -> str:
    if v is None:
        return "-"
    return f"{v} 分钟"


def render_report_md(stats: dict[str, Any], title: str, narrative: str | None) -> str:
    base = render_stats_md(stats, title)
    if narrative and narrative.strip():
        return base + "\n## 五、结论与建议\n\n" + narrative.strip() + "\n"
    return base + "\n> 本期未生成 AI 叙述（AI 不可用时仅输出统计部分）。\n"


# ====================================================================== 生成
async def create_report(
    db: Session,
    user: CurrentUser,
    *,
    report_type: str,
    scope_type: str = SCOPE_USER,
    scope_id: int | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
    title: str | None = None,
) -> Report:
    if report_type not in REPORT_TYPES:
        raise validation_error("报告类型只能是 weekly / monthly")
    check_scope_permission(user, scope_type, scope_id)
    start, end = resolve_period(report_type, period_start, period_end)
    if scope_type == SCOPE_USER and not scope_id:
        scope_id = user.id
    effective_id = scope_id if scope_id is not None else 0

    stats = collect_stats(db, user, scope_type=scope_type, scope_id=scope_id, start=start, end=end)
    scope_label = SCOPE_LABELS.get(scope_type, scope_type)
    label = "周报" if report_type == REPORT_WEEKLY else "月报"
    title = title or f"{start.isoformat()} ~ {end.isoformat()} {scope_label}{label}"

    narrative = ""
    ai_generated = False
    try:
        from app.modules.ai import service as ai_service

        result = await ai_service.write_report_narrative(
            db, report_id=None, stats=stats, task_list=stats.get("task_list") or [], title=title, user_id=user.id
        )
        narrative = result.get("narrative") or ""
        ai_generated = bool(narrative) and not result.get("degraded")
    except Exception as exc:  # noqa: BLE001 - AI 失败只影响叙述段
        logger.warning("report narrative failed: %s", exc)

    content_md = render_report_md(stats, title, narrative)

    existing = db.execute(
        select(Report).where(
            Report.report_type == report_type,
            Report.period_start == start,
            Report.scope_type == scope_type,
            Report.scope_id == effective_id,
        )
    ).scalars().first()
    if existing is not None:
        existing.period_end = end
        existing.title = title
        existing.content_md = content_md
        existing.stats_json = stats
        existing.status = STATUS_SUCCESS
        existing.ai_generated = ai_generated
        existing.created_by = user.id
        existing.created_at = now_utc()
        row = existing
    else:
        row = Report(
            report_type=report_type,
            period_start=start,
            period_end=end,
            scope_type=scope_type,
            scope_id=effective_id,
            title=title,
            content_md=content_md,
            stats_json=stats,
            status=STATUS_SUCCESS,
            ai_generated=ai_generated,
            created_by=user.id,
            created_at=now_utc(),
        )
        db.add(row)
    db.flush()

    try:
        from app.modules.audit.service import record as audit_record

        audit_record(db, user=user, action="report.generate", target_type="report", target_id=row.id, after={"type": report_type, "scope": scope_type, "title": title})
    except Exception:  # noqa: BLE001
        pass
    return row


# ====================================================================== 查询
def serialize(row: Report, *, with_content: bool = True) -> dict[str, Any]:
    out = {
        "id": row.id,
        "report_type": row.report_type,
        "period_start": row.period_start.isoformat() if row.period_start else None,
        "period_end": row.period_end.isoformat() if row.period_end else None,
        "scope_type": row.scope_type,
        "scope_id": row.scope_id,
        "scope_label": SCOPE_LABELS.get(row.scope_type),
        "title": row.title,
        "status": row.status,
        "ai_generated": bool(row.ai_generated),
        "created_by": row.created_by,
        "created_at": as_iso(row.created_at),
    }
    if with_content:
        out["content_md"] = row.content_md
        out["stats"] = row.stats_json
    return out


def list_reports(
    db: Session,
    user: CurrentUser,
    *,
    params: PageParams,
    report_type: str | None = None,
    scope_type: str | None = None,
) -> dict[str, Any]:
    stmt = select(Report)
    if report_type:
        stmt = stmt.where(Report.report_type == report_type)
    if scope_type:
        stmt = stmt.where(Report.scope_type == scope_type)
    if not user.is_admin:
        scope_ids = {user.id}
        if user.data_scope == SCOPE_TEAM:
            from app.core.permissions import team_user_ids

            ids = team_user_ids(db, user)
            scope_ids = set(ids or [user.id])
        stmt = stmt.where(
            Report.created_by == user.id
            if user.data_scope != SCOPE_TEAM
            else (Report.scope_id.in_(scope_ids) | (Report.created_by == user.id))
        )
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    stmt = apply_sort(stmt, Report, params.sort or "-created_at", allowed={"id", "created_at", "period_start"}).offset(params.offset).limit(params.limit)
    rows = list(db.execute(stmt).scalars().all())
    return make_page([serialize(r, with_content=False) for r in rows], total, params)


def get_report(db: Session, user: CurrentUser, report_id: int) -> dict[str, Any]:
    row = db.get(Report, report_id)
    if row is None:
        raise not_found("报告")
    if not user.is_admin and row.created_by != user.id and not (user.data_scope == SCOPE_TEAM):
        raise not_found("报告")
    return serialize(row)


def delete_report(db: Session, user: CurrentUser, report_id: int) -> dict[str, Any]:
    row = db.get(Report, report_id)
    if row is None:
        raise not_found("报告")
    if not user.is_admin and row.created_by != user.id:
        raise forbidden("只能删除自己生成的报告")
    db.delete(row)
    db.flush()
    return {"ok": True, "id": report_id}


def export_report(db: Session, user: CurrentUser, report_id: int, fmt: str = "md") -> tuple[str, str, str]:
    """返回 (content, media_type, filename)。"""
    from app.modules.task.markdown_render import html_page, render_markdown

    data = get_report(db, user, report_id)
    title = data.get("title") or f"报告-{report_id}"
    safe_title = title.replace("/", "-").replace(" ", "_")
    if fmt == "html":
        body = render_markdown(data.get("content_md") or "")
        html = html_page(title, body, watermark_text="内部资料 · 请勿外传")
        return html, "text/html; charset=utf-8", f"{safe_title}.html"
    return (data.get("content_md") or ""), "text/markdown; charset=utf-8", f"{safe_title}.md"


__all__ = [
    "create_report",
    "collect_stats",
    "default_period",
    "delete_report",
    "export_report",
    "get_report",
    "list_reports",
    "render_report_md",
    "resolve_period",
]
