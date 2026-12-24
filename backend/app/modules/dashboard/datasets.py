"""看板数据集查询（docs/08 §3）：`POST /boards/widgets/query` 的唯一入口。

**关键约束**
- 跨模块只读（alert / inspect / resource / project 表由其他 agent 拥有）必须用
  `sqlalchemy.inspect(db.get_bind()).has_table()` 守卫：表不存在时返回**空结构**而不是报错，
  保证本模块单独跑测试时可用。
- 所有查询都叠加角色数据范围（resource scope / task scope），前端传入的 `scope` 只作参考。
- 缓存：`key = md5(widget_type+config+scope+time_range)`，TTL 30~60s。

返回统一结构（前端 `WidgetQueryResult`）：
`{type: 'line'|'pie'|'bar'|'kpi'|'table'|'grid'|'heatmap', series|data|value|items|rows|cells|heatmap, meta:{unit, updated_at}}`
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta
from typing import Any, Callable

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.cache import get_json, set_json
from app.core.errors import validation_error
from app.core.logging import get_logger
from app.core.timeutil import as_iso, local_date_of, local_day_start_utc, now_utc, today_local
from app.core.permissions import CurrentUser, SCOPE_ALL, SCOPE_TEAM
from app.modules.dashboard.registry import default_config, get_widget_type

logger = get_logger(__name__)

CACHE_TTL = 45


# ====================================================================== 工具
def has_table(db: Session, name: str) -> bool:
    """跨模块表存在性判断（未建表时数据查询返回空结构）。"""
    try:
        from sqlalchemy import inspect

        return bool(inspect(db.get_bind()).has_table(name))
    except Exception:  # noqa: BLE001 - 引擎差异/连接异常一律视为不存在
        return False


def _parse_range(time_range: dict[str, Any] | None, config: dict[str, Any] | None = None) -> tuple[date, date]:
    """解析时间范围：优先 body.time_range，其次 config.time_window（relative days）。"""
    today = today_local()
    if time_range and time_range.get("from") and time_range.get("to"):
        try:
            return _to_date(time_range["from"]), _to_date(time_range["to"])
        except ValueError:
            pass
    tw = (config or {}).get("time_window") or {}
    days = int(tw.get("days") or 30)
    days = max(1, min(days, 366))
    end = today
    return end - timedelta(days=days - 1), end


def _to_date(value: Any) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return local_date_of(value) or value.date()
    s = str(value)[:10]
    return datetime.strptime(s, "%Y-%m-%d").date()


def _date_list(start: date, end: date) -> list[str]:
    days = (end - start).days + 1
    return [(start + timedelta(days=i)).isoformat() for i in range(max(days, 1))]


def _granularity_labels(dates: list[str], granularity: str) -> list[str]:
    if granularity == "day" or not dates:
        return dates
    out: list[str] = []
    for d in dates:
        dt = datetime.strptime(d, "%Y-%m-%d").date()
        if granularity == "week":
            iso = dt.isocalendar()
            label = f"{iso.year}-W{iso.week:02d}"
        else:
            label = d[:7]
        if not out or out[-1] != label:
            out.append(label)
    return out


def _cache_key(widget_type: str, config: dict, time_range: dict | None, scope_key: str) -> str:
    raw = json.dumps({"t": widget_type, "c": config, "r": time_range, "s": scope_key}, sort_keys=True, default=str)
    return "board:query:" + hashlib.md5(raw.encode("utf-8")).hexdigest()


def cache_key_for(user: CurrentUser, widget_type: str, config: dict, time_range: dict | None) -> str:
    scope_key = f"{user.id}:{user.data_scope}:{user.org_id or 0}"
    return _cache_key(widget_type, config, time_range, scope_key)


def _meta(unit: str | None = None, note: str | None = None, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"updated_at": as_iso(now_utc())}
    if unit:
        out["unit"] = unit
    if note:
        out["note"] = note
    out.update(extra)
    return out


EMPTY_BY_TYPE: dict[str, dict[str, Any]] = {
    "kpi": {"type": "kpi", "items": [], "value": None},
    "line": {"type": "line", "series": [], "x_axis": []},
    "bar": {"type": "bar", "series": [], "categories": []},
    "pie": {"type": "pie", "data": []},
    "table": {"type": "table", "columns": [], "rows": []},
    "grid": {"type": "grid", "cells": []},
    "heatmap": {"type": "heatmap", "heatmap": [], "calendar": [], "max": 0},
}


def empty_result(render_type: str, note: str = "") -> dict[str, Any]:
    out = json.loads(json.dumps(EMPTY_BY_TYPE.get(render_type, EMPTY_BY_TYPE["table"])))
    out["meta"] = _meta(note=note or "暂无数据")
    return out


# ====================================================================== 数据范围
def resource_scope_ids(db: Session, user: CurrentUser) -> list[int] | None:
    """资源可见 id 列表；None 表示全部。表不存在时返回 []（空范围）。"""
    if user.is_admin or user.data_scope == SCOPE_ALL:
        return None
    if not (has_table(db, "resource") and has_table(db, "resource_owner")):
        return []
    try:
        from app.core.permissions import visible_resource_ids_subquery

        sub = visible_resource_ids_subquery(db, user)
        if sub is None:
            return None
        return list(db.execute(sub).scalars().all())
    except Exception as exc:  # noqa: BLE001
        logger.debug("resource scope failed: %s", exc)
        return []


def _task_scope_ids(db: Session, user: CurrentUser) -> list[int] | None:
    if user.is_admin or user.data_scope == SCOPE_ALL:
        return None
    try:
        from app.modules.task.models import Task
        from app.modules.task.service import scope_clause

        clause = scope_clause(db, user)
        stmt = select(Task.id)
        if clause is not None:
            stmt = stmt.where(clause)
        return list(db.execute(stmt).scalars().all())
    except Exception:  # noqa: BLE001
        return []


def _scope_user_ids(db: Session, user: CurrentUser) -> list[int] | None:
    if user.is_admin or user.data_scope == SCOPE_ALL:
        return None
    try:
        from app.core.permissions import team_user_ids

        ids = team_user_ids(db, user)
        return ids if ids is not None else None
    except Exception:  # noqa: BLE001
        return [user.id]


def _apply_resource_filter(stmt, db: Session, user: CurrentUser, config: dict, column):
    """叠加角色范围与组件筛选（分类/模式/资源 id/专项）。"""
    scope = resource_scope_ids(db, user)
    if scope is not None:
        if not scope:
            return stmt.where(column.is_(None) & (column.isnot(None)))  # 永远为空
        stmt = stmt.where(column.in_(scope))
    resource_ids = [int(r) for r in (config.get("resource_ids") or []) if str(r).isdigit()]
    if resource_ids:
        stmt = stmt.where(column.in_(resource_ids))
    return stmt


# ====================================================================== 数据集实现
def _ds_kpi(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    metrics = list(config.get("metrics") or default_config("kpi")["metrics"])
    # 首页概览（home_overview）要取「今日检查次数」，即使模板没勾选也要算出来（不影响看板展示）
    for extra in ("check_count_today", "my_todo_tasks", "my_overdue_tasks", "team_open_tasks", "team_overdue_tasks", "team_today_alert", "team_open_alert"):
        if extra not in metrics:
            metrics.append(extra)
    values: dict[str, Any] = {}
    scope = resource_scope_ids(db, user)

    resource_total = important_total = 0
    if has_table(db, "resource"):
        try:
            from app.modules.resource.models import Resource

            stmt = select(func.count()).select_from(Resource)
            stmt_imp = select(func.count()).select_from(Resource).where(Resource.resource_level == "important")
            if scope is not None:
                stmt = stmt.where(Resource.id.in_(scope)) if scope else stmt.where(Resource.id.is_(None))
                stmt_imp = stmt_imp.where(Resource.id.in_(scope)) if scope else stmt_imp.where(Resource.id.is_(None))
            resource_total = int(db.execute(stmt).scalar() or 0)
            important_total = int(db.execute(stmt_imp).scalar() or 0)
        except Exception as exc:  # noqa: BLE001
            logger.debug("kpi resource failed: %s", exc)
    values["resource_total"] = {"label": "资源总数", "value": resource_total, "unit": "个"}
    values["important_total"] = {"label": "重点资源", "value": important_total, "unit": "个"}

    today = today_local()
    open_alert = today_alert = today_new = None
    if has_table(db, "alert"):
        try:
            from app.modules.alert.models import Alert

            base = select(func.count()).select_from(Alert)
            if scope is not None:
                base = base.where(Alert.resource_id.in_(scope)) if scope else base.where(Alert.id.is_(None))
            open_alert = int(
                db.execute(base.where(Alert.status.in_(["open", "acknowledged", "tasked"]))).scalar() or 0
            )
            start_utc = local_day_start_utc(today)
            end_utc = local_day_start_utc(today + timedelta(days=1))
            day_stmt = select(func.count()).select_from(Alert).where(Alert.first_fired_at >= start_utc, Alert.first_fired_at < end_utc)
            if scope is not None:
                day_stmt = day_stmt.where(Alert.resource_id.in_(scope)) if scope else day_stmt.where(Alert.id.is_(None))
            today_new = int(db.execute(day_stmt).scalar() or 0)
            # 今日异常资源数（有 open 预警的不同资源数）
            uniq = select(func.count(func.distinct(Alert.resource_id))).where(Alert.status.in_(["open", "acknowledged"]))
            if scope is not None:
                uniq = uniq.where(Alert.resource_id.in_(scope)) if scope else uniq.where(Alert.id.is_(None))
            today_alert = int(db.execute(uniq).scalar() or 0)
        except Exception as exc:  # noqa: BLE001
            logger.debug("kpi alert failed: %s", exc)
    values["open_alert"] = {"label": "未闭环预警", "value": open_alert, "unit": "条"}
    values["today_alert"] = {"label": "今日异常资源", "value": today_alert, "unit": "个"}
    values["today_alert_new"] = {"label": "今日新增预警", "value": today_new, "unit": "条"}

    success_rate = None
    check_total = None
    if has_table(db, "inspect_job"):
        try:
            start_utc = local_day_start_utc(today)
            sql = text(
                "SELECT SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS ok, COUNT(*) AS total "
                "FROM inspect_job WHERE due_at >= :start"
            )
            row = db.execute(sql, {"start": start_utc}).first()
            ok, total = int(row[0] or 0), int(row[1] or 0) if row else 0
            success_rate = round(ok / total, 4) if total else None
            check_total = total
        except Exception as exc:  # noqa: BLE001
            logger.debug("kpi check quality failed: %s", exc)
    values["check_success_rate"] = {"label": "巡检成功率", "value": success_rate, "unit": "%", "pct": True}
    values["check_count_today"] = {"label": "今日检查次数", "value": check_total, "unit": "次"}

    todo = overdue = my_todo = my_overdue = None
    if has_table(db, "task"):
        try:
            from app.modules.task.models import TASK_STATUS_ACTIVE, Task
            from app.modules.task.service import my_active_tasks_clause, scope_clause

            # 「有无任务」只做一次 COUNT（避免主查询影响性能），再用同一口径做具体条件判断
            total_all = int(
                db.execute(select(func.count()).select_from(Task).where(Task.status.in_(TASK_STATUS_ACTIVE))).scalar() or 0
            )
            todo = total_all
            clause = scope_clause(db, user)
            if clause is not None:
                todo = int(
                    db.execute(
                        select(func.count()).select_from(Task).where(Task.status.in_(TASK_STATUS_ACTIVE), clause)
                    ).scalar()
                    or 0
                )
            overdue_stmt = select(func.count()).select_from(Task).where(
                Task.status.in_(TASK_STATUS_ACTIVE), Task.due_at.isnot(None), Task.due_at < now_utc()
            )
            if clause is not None:
                overdue_stmt = overdue_stmt.where(clause)
            overdue = int(db.execute(overdue_stmt).scalar() or 0)

            # 我的待办：与 `/tasks?mine=true&status=<未闭环>` 同一口径（见 my_active_tasks_clause）
            mine_clause = my_active_tasks_clause(user.id)
            my_todo = int(
                db.execute(select(func.count()).select_from(Task).where(Task.status.in_(TASK_STATUS_ACTIVE), mine_clause)).scalar()
                or 0
            )
            my_overdue = int(
                db.execute(
                    select(func.count())
                    .select_from(Task)
                    .where(
                        Task.status.in_(TASK_STATUS_ACTIVE),
                        Task.due_at.isnot(None),
                        Task.due_at < now_utc(),
                        mine_clause,
                    )
                ).scalar()
                or 0
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("kpi task failed: %s", exc)
    values["team_today_alert"] = {"label": "团队今日异常资源", "value": today_alert, "unit": "个"}
    values["team_open_alert"] = {"label": "团队未闭环预警", "value": open_alert, "unit": "条"}
    values["todo_tasks"] = {"label": "待办任务", "value": todo, "unit": "个"}
    values["my_todo_tasks"] = {"label": "我的待办任务", "value": my_todo, "unit": "个"}
    values["my_overdue_tasks"] = {"label": "我的超期任务", "value": my_overdue, "unit": "个"}
    # 团队待办 = 本组可见范围内的未闭环任务（管理员/ALL 即全量）
    values["team_open_tasks"] = {"label": "团队待办任务", "value": todo, "unit": "个"}
    values["team_overdue_tasks"] = {"label": "团队超期任务", "value": overdue, "unit": "个"}
    values["overdue_tasks"] = {"label": "超期任务", "value": overdue, "unit": "个"}

    items = []
    for key in metrics:
        info = values.get(key) or {"label": key, "value": None}
        items.append({"key": key, "label": info.get("label"), "value": info.get("value"), "unit": info.get("unit")})
    value = next((i["value"] for i in items if i["value"] is not None), None)
    return {"type": "kpi", "items": items, "value": value, "meta": _meta()}


def _metric_rows(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> list[tuple]:
    """读取 resource_daily_metric 聚合行（表不存在返回 []）。"""
    if not has_table(db, "resource_daily_metric"):
        return []
    scope = resource_scope_ids(db, user)
    if scope is not None and not scope:
        return []
    try:
        from app.modules.inspect.models import ResourceDailyMetric as Metric

        stmt = select(Metric.stat_date, Metric.resource_id, Metric.delta_rows, Metric.row_count_end, Metric.status).where(
            Metric.stat_date >= start, Metric.stat_date <= end
        )
        if scope is not None:
            stmt = stmt.where(Metric.resource_id.in_(scope))
        resource_ids = [int(r) for r in (config.get("resource_ids") or []) if str(r).isdigit()]
        if resource_ids:
            stmt = stmt.where(Metric.resource_id.in_(resource_ids))
        return list(db.execute(stmt).all())
    except Exception as exc:  # noqa: BLE001 - 模型字段可能不同
        logger.debug("metric query failed: %s", exc)
        return []


def _resource_names(db: Session, ids: list[int]) -> dict[int, str]:
    if not ids or not has_table(db, "resource"):
        return {}
    try:
        from app.modules.resource.models import Resource

        rows = db.execute(select(Resource.id, Resource.schema_name, Resource.object_name, Resource.display_name).where(Resource.id.in_(ids))).all()
        return {r[0]: (r[3] or f"{r[1] + '.' if r[1] else ''}{r[2]}") for r in rows}
    except Exception:  # noqa: BLE001
        return {}


def _ds_trend_delta(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    granularity = config.get("granularity") or "day"
    dates = _date_list(start, end)
    labels = _granularity_labels(dates, granularity) if granularity != "day" else dates
    rows = _metric_rows(db, user, config, start, end)
    if not rows:
        out = empty_result("line")
        out["x_axis"] = dates
        out["series"] = [{"name": "日增量", "data": []}]
        return out

    by_day: dict[str, float] = {d: 0.0 for d in dates}
    by_res: dict[int, dict[str, float]] = {}
    for stat_date, resource_id, delta_rows, _row_count, _status in rows:
        d = stat_date.isoformat() if hasattr(stat_date, "isoformat") else str(stat_date)[:10]
        by_day[d] = by_day.get(d, 0.0) + float(delta_rows or 0)
        by_res.setdefault(resource_id, {}).setdefault(d, 0.0)
        by_res[resource_id][d] += float(delta_rows or 0)

    if granularity != "day":
        agg: dict[str, float] = {label: 0.0 for label in labels}
        for d in dates:
            label = _granularity_labels([d], granularity)[0]
            agg[label] = agg.get(label, 0.0) + by_day.get(d, 0.0)
        x_axis = labels
        series = [{"name": "日增量", "data": [round(agg.get(lbl, 0.0), 2) for lbl in labels]}]
    else:
        x_axis = dates
        series = [{"name": "日增量", "data": [round(by_day.get(d, 0.0), 2) for d in dates]}]

    if (config.get("series_mode") or "aggregate") == "by_resource":
        names = _resource_names(db, list(by_res.keys())[:5])
        for rid in list(by_res.keys())[:5]:
            values = [round(by_res[rid].get(d, 0.0), 2) for d in dates]
            series.append({"name": names.get(rid) or f"资源{rid}", "data": values})

    if config.get("show_baseline"):
        values = series[0]["data"]
        valid = [v for v in values if v is not None]
        if valid:
            avg = sum(valid) / len(valid)
            series.append({"name": "基线(均值)", "data": [round(avg, 2)] * len(values), "baseline": True})

    return {"type": "line", "x_axis": x_axis, "series": series, "meta": _meta(unit="行")}


def _ds_rank_delta(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    rows = _metric_rows(db, user, config, start, end)
    if not rows:
        return empty_result("bar")
    top_n = int(config.get("top_n") or 10)
    dimension = config.get("dimension") or "resource"
    totals: dict[Any, float] = {}
    for _stat_date, resource_id, delta_rows, _rc, _st in rows:
        totals[resource_id] = totals.get(resource_id, 0.0) + float(delta_rows or 0)
    names = _resource_names(db, list(totals.keys()))
    if dimension == "category":
        totals = {"全部": sum(totals.values())}
        names = {0: "全部"}
    ranked = sorted(totals.items(), key=lambda x: x[1], reverse=True)[:top_n]
    categories = [names.get(k) or f"资源{k}" for k, _ in ranked]
    data = [round(v, 2) for _, v in ranked]
    return {"type": "bar", "categories": categories, "series": [{"name": "更新量", "data": data}], "meta": _meta(unit="行")}


def _ds_dist_state(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    if not has_table(db, "resource"):
        return empty_result("pie")
    try:
        from app.modules.resource.models import Resource

        stmt = select(Resource.state, func.count()).group_by(Resource.state)
        scope = resource_scope_ids(db, user)
        if scope is not None:
            stmt = stmt.where(Resource.id.in_(scope)) if scope else stmt.where(Resource.id.is_(None))
        rows = db.execute(stmt).all()
    except Exception as exc:  # noqa: BLE001
        logger.debug("dist.state failed: %s", exc)
        return empty_result("pie")
    label_map = {"ok": "正常", "warn": "预警", "alert": "严重", "unknown": "未知", "disabled": "停用"}
    data = [{"name": label_map.get(r[0], r[0] or "未知"), "value": int(r[1])} for r in rows]
    return {"type": "pie", "data": data, "meta": _meta(unit="个")}


def _ds_dist_category(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    if not (has_table(db, "resource") and has_table(db, "resource_category")):
        return empty_result("pie")
    try:
        from app.modules.resource.models import Resource, ResourceCategory

        stmt = (
            select(ResourceCategory.name, func.count(Resource.id))
            .join(Resource, Resource.category_id == ResourceCategory.id, isouter=True)
            .group_by(ResourceCategory.name)
        )
        scope = resource_scope_ids(db, user)
        if scope is not None:
            stmt = stmt.where(Resource.id.in_(scope)) if scope else stmt.where(Resource.id.is_(None))
        rows = db.execute(stmt).all()
    except Exception as exc:  # noqa: BLE001
        logger.debug("dist.category failed: %s", exc)
        return empty_result("pie")
    data = [{"name": r[0] or "未分类", "value": int(r[1])} for r in rows]
    return {"type": "pie", "data": data, "meta": _meta(unit="个")}


def _ds_dist_alert_type(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    rows = _alert_rows(db, user, start, end, columns=("category",), severity=config.get("severity"))
    if rows is None:
        return empty_result("pie")
    label_map = {"NO_UPDATE": "未更新", "VOLUME_ABNORMAL": "数据波动", "CHECK_FAILED": "采集异常", "RECOVERED": "已恢复", "STATE_RECOVERED": "已恢复"}
    counts: dict[str, int] = {}
    for (category,) in rows:
        counts[category or "UNKNOWN"] = counts.get(category or "UNKNOWN", 0) + 1
    data = [{"name": label_map.get(k, k), "value": v} for k, v in sorted(counts.items(), key=lambda x: -x[1])]
    return {"type": "pie", "data": data, "meta": _meta(unit="条")}


def _alert_rows(db: Session, user: CurrentUser, start: date, end: date, *, columns: tuple[str, ...] = ("id",), severity: Any = None, status: Any = None):
    """读取预警（表不存在返回 None 区分"空"）。"""
    if not has_table(db, "alert"):
        return None
    try:
        from app.modules.alert.models import Alert

        start_utc = local_day_start_utc(start)
        end_utc = local_day_start_utc(end + timedelta(days=1))
        cols = [getattr(Alert, c) for c in columns]
        stmt = select(*cols).where(Alert.first_fired_at >= start_utc, Alert.first_fired_at < end_utc)
        scope = resource_scope_ids(db, user)
        if scope is not None:
            stmt = stmt.where(Alert.resource_id.in_(scope)) if scope else stmt.where(Alert.id.is_(None))
        if severity:
            sev_list = severity if isinstance(severity, list) else [severity]
            stmt = stmt.where(Alert.severity.in_(sev_list))
        if status:
            st_list = status if isinstance(status, list) else [status]
            stmt = stmt.where(Alert.status.in_(st_list))
        return list(db.execute(stmt).all())
    except Exception as exc:  # noqa: BLE001
        logger.debug("alert query failed: %s", exc)
        return None


def _ds_trend_alert(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    if not has_table(db, "alert"):
        return empty_result("line")
    granularity = config.get("granularity") or "day"
    dimension = config.get("dimension") or "category"
    cols = ("first_fired_at",)
    if dimension in ("category", "severity"):
        cols = ("first_fired_at", dimension)
    rows = _alert_rows(db, user, start, end, columns=cols, severity=config.get("severity"))
    if rows is None:
        return empty_result("line")
    dates = _date_list(start, end)
    labels = _granularity_labels(dates, granularity) if granularity != "day" else dates
    series_map: dict[str, list[float]] = {}
    label_index = {lbl: i for i, lbl in enumerate(labels)}
    for row in rows:
        fired = row[0]
        d = (local_date_of(fired) or fired.date()) if isinstance(fired, datetime) else _to_date(fired)
        if isinstance(d, date):
            d = (local_date_of(datetime.combine(d, datetime.min.time())) or d) if isinstance(d, datetime) else d
        day_key = (d.isoformat() if hasattr(d, "isoformat") else str(d)[:10])
        lbl = _granularity_labels([day_key], granularity)[0]
        idx = label_index.get(lbl)
        if idx is None:
            continue
        name = row[1] if len(row) > 1 else "预警数"
        series_map.setdefault(str(name or "未知"), [0.0] * len(labels))[idx] += 1
    if not series_map:
        series_map["预警数"] = [0.0] * len(labels)
    series = [{"name": k, "data": [int(v) for v in vals]} for k, vals in series_map.items()]
    return {"type": "line", "x_axis": labels, "series": series, "meta": _meta(unit="条")}


def _ds_trend_alert_close(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    if not has_table(db, "alert"):
        return empty_result("line")
    rows = _alert_rows(db, user, start, end, columns=("first_fired_at", "status", "resolved_at", "acknowledged_at"))
    if rows is None:
        return empty_result("line")
    granularity = config.get("granularity") or "day"
    dates = _date_list(start, end)
    labels = _granularity_labels(dates, granularity) if granularity != "day" else dates
    label_index = {lbl: i for i, lbl in enumerate(labels)}
    total = [0.0] * len(labels)
    closed = [0.0] * len(labels)
    for fired, status, resolved_at, _ack in rows:
        d = local_date_of(fired) if isinstance(fired, datetime) else _to_date(fired)
        if not isinstance(d, date):
            continue
        lbl = _granularity_labels([d.isoformat()], granularity)[0]
        i = label_index.get(lbl)
        if i is None:
            continue
        total[i] += 1
        if status in ("resolved", "closed") or resolved_at is not None:
            closed[i] += 1
    rate = [round(closed[i] / total[i], 4) if total[i] else None for i in range(len(labels))]
    return {
        "type": "line",
        "x_axis": labels,
        "series": [
            {"name": "新增预警", "data": [int(v) for v in total]},
            {"name": "闭环数", "data": [int(v) for v in closed]},
            {"name": "闭环率", "data": rate, "type": "line"},
        ],
        "meta": _meta(note="闭环率 = 已解决 / 新增"),
    }


def _ds_list_alert(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    columns = [
        {"key": "alert_no", "label": "单号", "type": "text", "width": 150},
        {"key": "resource_name", "label": "资源", "type": "text"},
        {"key": "category", "label": "类型", "type": "tag", "width": 100},
        {"key": "severity", "label": "级别", "type": "tag", "width": 80},
        {"key": "first_fired_at", "label": "发生时间", "type": "time", "width": 160},
    ]
    if not has_table(db, "alert"):
        return {"type": "table", "columns": columns, "rows": [], "meta": _meta(note="预警模块未就绪")}
    try:
        from app.modules.alert.models import Alert

        limit = int(config.get("limit") or 8)
        stmt = select(Alert)
        scope = resource_scope_ids(db, user)
        if scope is not None:
            stmt = stmt.where(Alert.resource_id.in_(scope)) if scope else stmt.where(Alert.id.is_(None))
        if config.get("only_open", True):
            stmt = stmt.where(Alert.status.in_(["open", "acknowledged", "tasked"]))
        if config.get("severity"):
            sev = config["severity"]
            stmt = stmt.where(Alert.severity.in_(sev if isinstance(sev, list) else [sev]))
        rows = db.execute(stmt.order_by(Alert.first_fired_at.desc()).limit(limit)).scalars().all()
    except Exception as exc:  # noqa: BLE001
        logger.debug("list.alert failed: %s", exc)
        return {"type": "table", "columns": columns, "rows": [], "meta": _meta()}
    names = _resource_names(db, [r.resource_id for r in rows])
    out_rows = [
        {
            "id": r.id,
            "alert_no": r.alert_no,
            "resource_name": names.get(r.resource_id),
            "category": r.category,
            "severity": r.severity,
            "status": r.status,
            "first_fired_at": as_iso(r.first_fired_at),
        }
        for r in rows
    ]
    return {"type": "table", "columns": columns, "rows": out_rows, "meta": _meta()}


def _ds_heat_calendar(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    weeks = int(config.get("weeks") or 12)
    today = today_local()
    start = today - timedelta(days=weeks * 7 - 1)
    rows = _metric_rows(db, user, {"resource_ids": config.get("resource_ids") or []}, start, today)
    per_day: dict[str, float] = {}
    for stat_date, _rid, delta_rows, _rc, _st in rows:
        d = stat_date.isoformat() if hasattr(stat_date, "isoformat") else str(stat_date)[:10]
        per_day[d] = per_day.get(d, 0.0) + float(delta_rows or 0)
    dates = _date_list(start, today)
    heatmap = [{"date": d, "value": round(per_day[d], 2) if d in per_day else None} for d in dates]
    max_value = max([v for v in per_day.values()] or [0])
    # 前端 ECharts calendar 需要一个连续日期轴（从本周周一倒数 N 周），
    # 否则日历会从任意一天开始、最后一行残缺；这里补齐 date_range 供前端对齐。
    first = dates[0] if dates else None
    if isinstance(first, str):
        try:
            first = date.fromisoformat(first[:10])
        except ValueError:
            first = None
    offset = first.weekday() if first else 0
    axis_start = (first - timedelta(days=offset)).isoformat() if first else None
    axis_end = today.isoformat()
    return {
        "type": "heatmap",
        "heatmap": heatmap,
        "calendar": [[h["date"], h["value"]] for h in heatmap],
        "max": max_value,
        "date_range": [axis_start, axis_end],
        "meta": _meta(unit="行", weeks=weeks),
    }


def _ds_status_grid(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    if not has_table(db, "resource"):
        return empty_result("grid")
    try:
        from app.modules.resource.models import Resource

        limit = int(config.get("limit") or 200)
        stmt = select(Resource.id, Resource.object_name, Resource.display_name, Resource.state, Resource.category_id)
        scope = resource_scope_ids(db, user)
        if scope is not None:
            stmt = stmt.where(Resource.id.in_(scope)) if scope else stmt.where(Resource.id.is_(None))
        rows = db.execute(stmt.limit(limit)).all()
    except Exception as exc:  # noqa: BLE001
        logger.debug("status.grid failed: %s", exc)
        return empty_result("grid")
    cells = [
        {
            "id": r[0],
            "name": r[2] or r[1],
            "state": r[3] or "unknown",
            "group": str(r[4]) if r[4] else None,
            "detail": None,
        }
        for r in rows
    ]
    return {"type": "grid", "cells": cells, "meta": _meta(unit="个", note="●正常 ●预警 ×未知")}


def _ds_dist_task(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    """任务分布（按状态 / 优先级 / **任务分类**）。

    docs/22 §7.2：「分类」维度原来按已删除的 `task.category`（旧 4 值）统计，桶永远只有"故障处置"一个；
    改为 **join `task_category` 按 `name` 分组**（语义从旧 4 值换成新两级分类的二级名称）。
    空分类不出现（分布图只看有任务的），分类被删/脏数据落到「未分类」桶。
    """
    if not has_table(db, "task"):
        return empty_result("pie")
    try:
        from app.modules.task.models import Task

        try:
            from app.modules.task.models import TaskCategory
        except ImportError:  # pragma: no cover - 老库未迁移
            TaskCategory = None  # noqa: N806
        from app.modules.task.service import scope_clause

        dimension = config.get("dimension") or "status"
        clause = scope_clause(db, user)
        if dimension == "category" and TaskCategory is not None:
            stmt = select(TaskCategory.name, func.count()).select_from(Task).outerjoin(
                TaskCategory, TaskCategory.id == Task.category_id
            )
            if clause is not None:
                stmt = stmt.where(clause)
            stmt = stmt.group_by(TaskCategory.name)
        else:
            column = {"status": Task.status, "priority": Task.priority}.get(dimension, Task.status)
            stmt = select(column, func.count()).group_by(column)
            if clause is not None:
                stmt = stmt.where(clause)
        rows = db.execute(stmt).all()
    except Exception as exc:  # noqa: BLE001
        logger.debug("dist.task failed: %s", exc)
        return empty_result("pie")
    label_map = {
        "draft": "草稿",
        "open": "待处理",
        "in_progress": "进行中",
        "pending": "等待中",
        "pending_receive": "待接收",
        "received": "已接收",
        "assigned": "已派发",
        "processing": "处理中",
        "suspended": "已挂起",
        "resolved": "待确认",
        "closed": "已关闭",
        # 任务优先级：内部码 P1/P2/P3，分布图展示为 高/中/低
        "P1": "高",
        "P2": "中",
        "P3": "低",
    }
    data = [{"name": label_map.get(r[0], r[0]) or "未分类", "value": int(r[1])} for r in rows]
    return {"type": "pie", "data": data, "meta": _meta(unit="个")}


def _ds_dist_task_category(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    """任务分类分布（docs/22 §4.5.2「三个落点」之三：看板 `task.category_stats` 组件）。

    **按任务分类的堆叠条形图**：每个分类两根柱——「未闭环」+「已关闭」。
    与 `GET /task-categories/stats` 同口径（§4.5.1）：未闭环 = `status != closed`
    （`resolved` 待确认也算未闭环）；数据范围走 `scope_clause`。

    `config.top_n`（默认 12 = 内置分类条数）控制显示多少个分类，按任务总数降序取 Top N；
    返回的 `x_axis` 顺序与 `series[].data` 一一对应（前端 ECharts 直接消费）。
    """
    if not has_table(db, "task"):
        return empty_result("bar")
    try:
        from sqlalchemy import case

        from app.modules.task.models import Task, TaskCategory
        from app.modules.task.service import scope_clause

        top_n = max(int(config.get("top_n") or 12), 1)
        active_expr = func.sum(case((Task.status != "closed", 1), else_=0))
        closed_expr = func.sum(case((Task.status == "closed", 1), else_=0))
        total_expr = func.count(Task.id)
        stmt = (
            select(TaskCategory.name, total_expr.label("total"), active_expr.label("active"), closed_expr.label("closed"))
            .select_from(Task)
            .join(TaskCategory, TaskCategory.id == Task.category_id)
            .group_by(TaskCategory.id, TaskCategory.name)
        )
        clause = scope_clause(db, user)
        if clause is not None:
            stmt = stmt.where(clause)
        rows = db.execute(stmt).all()
    except Exception as exc:  # noqa: BLE001
        logger.debug("dist.task_category failed: %s", exc)
        return empty_result("bar")
    ranked = sorted(rows, key=lambda r: (-int(r[1] or 0), r[0] or ""))[:top_n]
    categories = [r[0] or "未分类" for r in ranked]
    return {
        "type": "bar",
        "categories": categories,
        "series": [
            {"name": "未闭环", "data": [int(r[2] or 0) for r in ranked]},
            {"name": "已关闭", "data": [int(r[3] or 0) for r in ranked]},
        ],
        "meta": _meta(unit="个", note="未闭环含待确认；数据范围按当前用户"),
    }


def _ds_rank_tasks(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    """任务进度榜（按人）。

    ⚠️ **口径修正（docs/24 §3，C 口径）**：历史实现按 `task.owner_id` 归集，而 `owner_id` 在建单时
    等于 `assignee_id or 建单人`、之后基本不变 —— 运维任务普遍由「接收人建单、再拆步骤派给多人」，
    于是这个榜统计的是**谁建的单**，真正干活的实施人（王五这类只做中间步骤的人）**完全不在榜上**，
    完成数/超期数大面积失真。现在改为**承办人**归集（`host_user_ids_of`），一张单多人时每人各记一笔。
    """
    columns = [
        {"key": "user_name", "label": "成员", "type": "text"},
        {"key": "total", "label": "任务数", "type": "number", "align": "right"},
        {"key": "done", "label": "已完成", "type": "number", "align": "right"},
        {"key": "overdue", "label": "超期", "type": "number", "align": "right"},
    ]
    if not has_table(db, "task"):
        return {"type": "table", "columns": columns, "rows": [], "meta": _meta(note="任务模块未就绪")}
    try:
        from app.modules.task.models import Task
        from app.modules.task.service import host_user_ids_of, user_name_map

        start_utc = local_day_start_utc(start)
        top_n = int(config.get("top_n") or 10)
        scope_ids = _scope_user_ids(db, user)
        stmt = select(Task.id, Task.status, Task.due_at).where(Task.created_at >= start_utc)
        if scope_ids is not None:
            stmt = stmt.where(_task_scope_owner_clause(scope_ids)) if scope_ids else stmt.where(Task.id.is_(None))
        rows = db.execute(stmt).all()
        hosts = host_user_ids_of(db, [int(r[0]) for r in rows])
    except Exception as exc:  # noqa: BLE001
        logger.debug("rank.tasks failed: %s", exc)
        return {"type": "table", "columns": columns, "rows": [], "meta": _meta()}
    now = now_utc()
    agg: dict[int, dict[str, int]] = {}
    for task_id, status, due_at in rows:
        people = hosts.get(int(task_id)) or []
        for uid in people:
            item = agg.setdefault(int(uid), {"total": 0, "done": 0, "overdue": 0})
            item["total"] += 1
            if status in ("resolved", "closed"):
                item["done"] += 1
            elif due_at is not None and due_at < now:
                item["overdue"] += 1
    names = {}
    try:
        names = user_name_map(db, agg.keys())
    except Exception:  # noqa: BLE001
        pass
    ranked = sorted(agg.items(), key=lambda x: (-x[1]["done"], x[1]["overdue"]))[:top_n]
    out_rows = [{"user_id": uid, "user_name": names.get(uid) or f"#{uid}", **v} for uid, v in ranked]
    return {"type": "table", "columns": columns, "rows": out_rows, "meta": _meta(note="按承办人统计；多人协作的任务每人各计一次")}


def _task_scope_owner_clause(scope_ids: list[int]):
    """成员范围内的任务（责任人/处理人/主责/协作者任一命中）。

    与 `task.service.scope_clause` 同义，但这里只需要「这些人的任务」这一个方向。
    """
    from app.modules.task.models import Task, TaskMember

    member_ids = select(TaskMember.task_id).where(TaskMember.user_id.in_(scope_ids))
    return or_(
        Task.owner_id.in_(scope_ids),
        Task.created_by.in_(scope_ids),
        Task.received_by.in_(scope_ids),
        Task.assignee_id.in_(scope_ids),
        Task.id.in_(member_ids),
    )


def _ds_list_task(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    columns = [
        {"key": "task_no", "label": "单号", "type": "text", "width": 150},
        {"key": "title", "label": "标题", "type": "link"},
        {"key": "status", "label": "状态", "type": "tag", "width": 100},
        {"key": "priority", "label": "优先级", "type": "tag", "width": 80},
        {"key": "due_at", "label": "截止", "type": "time", "width": 160},
    ]
    if not has_table(db, "task"):
        return {"type": "table", "columns": columns, "rows": [], "meta": _meta(note="任务模块未就绪")}
    try:
        from app.modules.task.models import Task
        from app.modules.task.service import scope_clause

        limit = int(config.get("limit") or 8)
        try:
            from app.modules.task.models import TASK_STATUS_ACTIVE as _active

            default_statuses = list(_active)
        except Exception:  # noqa: BLE001
            default_statuses = ["open", "in_progress", "pending"]
        statuses = config.get("statuses") or default_statuses
        stmt = select(Task).where(Task.status.in_(statuses))
        if config.get("only_mine", True):
            stmt = stmt.where(Task.owner_id == user.id)
        else:
            clause = scope_clause(db, user)
            if clause is not None:
                stmt = stmt.where(clause)
        rows = db.execute(stmt.order_by(Task.due_at.asc().nullslast(), Task.updated_at.desc()).limit(limit)).scalars().all()
    except Exception as exc:  # noqa: BLE001
        logger.debug("list.task failed: %s", exc)
        return {"type": "table", "columns": columns, "rows": [], "meta": _meta()}
    out_rows = [
        {"id": r.id, "task_no": r.task_no, "title": r.title, "status": r.status, "priority": r.priority, "due_at": as_iso(r.due_at)}
        for r in rows
    ]
    return {"type": "table", "columns": columns, "rows": out_rows, "meta": _meta()}


def _ds_trend_check_quality(db: Session, user: CurrentUser, config: dict, start: date, end: date) -> dict[str, Any]:
    if not has_table(db, "inspect_job"):
        return empty_result("line")
    dates = _date_list(start, end)
    try:
        rows = db.execute(
            text(
                "SELECT DATE(due_at) AS d, "
                "SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS ok, "
                "COUNT(*) AS total "
                "FROM inspect_job WHERE due_at >= :s AND due_at < :e GROUP BY DATE(due_at) ORDER BY d"
            ),
            {"s": local_day_start_utc(start), "e": local_day_start_utc(end + timedelta(days=1))},
        ).all()
    except Exception as exc:  # noqa: BLE001
        logger.debug("trend.check_quality failed: %s", exc)
        return empty_result("line")
    by_day = {}
    for d, ok, total in rows:
        key = str(d)[:10]
        by_day[key] = (int(ok or 0), int(total or 0))
    rate = []
    counts = []
    for d in dates:
        ok, total = by_day.get(d, (0, 0))
        rate.append(round(ok / total, 4) if total else None)
        counts.append(total)
    return {
        "type": "line",
        "x_axis": dates,
        "series": [{"name": "巡检成功率", "data": rate}, {"name": "检查次数", "data": counts}],
        "meta": _meta(note="成功率按当日检查记录计算"),
    }


DATASETS: dict[str, Callable[..., dict[str, Any]]] = {
    "kpi.metrics": _ds_kpi,
    "trend.delta": _ds_trend_delta,
    "rank.delta": _ds_rank_delta,
    "dist.state": _ds_dist_state,
    "dist.category": _ds_dist_category,
    "dist.alert_type": _ds_dist_alert_type,
    "trend.alert": _ds_trend_alert,
    "trend.alert_close": _ds_trend_alert_close,
    "heat.calendar": _ds_heat_calendar,
    "dist.task": _ds_dist_task,
    "dist.task_category": _ds_dist_task_category,
    "rank.tasks": _ds_rank_tasks,
    "status.grid": _ds_status_grid,
    "list.alert": _ds_list_alert,
    "list.task": _ds_list_task,
    "trend.check_quality": _ds_trend_check_quality,
}


# ====================================================================== 统一入口
def query_widget(
    db: Session,
    user: CurrentUser,
    *,
    widget_type: str,
    config: dict[str, Any] | None = None,
    time_range: dict[str, Any] | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    config = config or {}
    meta = get_widget_type(widget_type)
    if meta is None:
        raise validation_error(f"未知的组件类型：{widget_type}")
    dataset = meta["dataset"]
    start, end = _parse_range(time_range, config)

    key = cache_key_for(user, widget_type, config, {"from": start.isoformat(), "to": end.isoformat()})
    if use_cache:
        cached = get_json(key)
        if cached:
            return cached

    fn = DATASETS.get(dataset)
    if fn is None:  # pragma: no cover - 注册表与数据集不一致
        out = empty_result(meta.get("render_type") or "table", note="数据集未实现")
    else:
        try:
            out = fn(db, user, config, start, end)
        except Exception as exc:  # noqa: BLE001 - 任何数据错误都不应让看板白屏
            logger.warning("widget %s query failed: %s", widget_type, exc)
            out = empty_result(meta.get("render_type") or "table", note="数据查询失败")
    out.setdefault("meta", _meta())
    out["meta"].setdefault("widget_type", widget_type)
    out["meta"]["from"] = start.isoformat()
    out["meta"]["to"] = end.isoformat()
    if use_cache:
        set_json(key, out, CACHE_TTL)
    return out


__all__ = ["query_widget", "DATASETS", "has_table", "empty_result", "resource_scope_ids"]
