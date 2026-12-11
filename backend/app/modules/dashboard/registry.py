"""看板组件注册表（docs/08 §2）：`widget_type → dataset → 渲染形态 + config_schema`。

前端 `web/src/api/board.ts` 的 `WidgetTypeMeta` 形状：
`{type, name, dataset, render_type, description, category, boards, default_size, default_title, config_schema, defaults}`
（同时保留 `label` 字段以兼容任务书要求的 `type,label,dataset,config_schema`）。
"""
from __future__ import annotations

from typing import Any


def _f(key: str, label: str, type_: str, default: Any = None, *, options: list[dict] | None = None, help_: str = "", group: str | None = None, min_: int | None = None, max_: int | None = None) -> dict:
    field = {"key": key, "label": label, "type": type_, "default": default}
    if options:
        field["options"] = options
    if help_:
        field["help"] = help_
    if group:
        field["group"] = group
    if min_ is not None:
        field["min"] = min_
    if max_ is not None:
        field["max"] = max_
    return field


TIME_WINDOW = _f("time_window", "时间范围", "time_window", {"type": "relative", "days": 30}, help_="相对天数或绝对区间")
TOP_N = _f("top_n", "Top N", "number", 10, min_=3, max_=50)
GRANULARITY = _f(
    "granularity",
    "聚合粒度",
    "select",
    "day",
    options=[{"label": "日", "value": "day"}, {"label": "周", "value": "week"}, {"label": "月", "value": "month"}],
)
UPDATE_MODE = _f(
    "update_mode",
    "更新模式",
    "multi_select",
    None,
    options=[{"label": "A", "value": "A"}, {"label": "B", "value": "B"}, {"label": "C", "value": "C"}],
    group="filters",
)
CATEGORY = _f("category_id", "资源分类", "category", None, group="filters")
PROJECT = _f("project_id", "专项", "project", None, group="filters")
SEVERITY = _f(
    "severity",
    "预警级别",
    "multi_select",
    None,
    options=[{"label": "P1", "value": "P1"}, {"label": "P2", "value": "P2"}, {"label": "P3", "value": "P3"}],
    group="filters",
)
RESOURCE_IDS = _f("resource_ids", "资源", "resource_multi", [], help_="空=范围内全部")


WIDGET_TYPES: list[dict[str, Any]] = [
    # ---------------------------------------------------------------- KPI
    {
        "type": "kpi",
        "label": "指标卡",
        "name": "指标卡",
        "dataset": "kpi.metrics",
        "render_type": "kpi",
        "category": "kpi",
        "description": "资源总数/今日异常/未闭环预警/今日新增预警/巡检成功率/待办任务",
        "boards": ["personal", "project", "global"],
        "default_title": "关键指标",
        "default_size": {"w": 12, "h": 4, "minW": 6, "minH": 3},
        "config_schema": {
            "fields": [
                _f(
                    "metrics",
                    "指标",
                    "multi_select",
                    ["resource_total", "today_alert", "open_alert", "check_success_rate", "todo_tasks"],
                    options=[
                        {"label": "资源总数", "value": "resource_total"},
                        {"label": "今日异常资源", "value": "today_alert"},
                        {"label": "未闭环预警", "value": "open_alert"},
                        {"label": "今日新增预警", "value": "today_alert_new"},
                        {"label": "巡检成功率", "value": "check_success_rate"},
                        {"label": "待办任务", "value": "todo_tasks"},
                        {"label": "超期任务", "value": "overdue_tasks"},
                    ],
                )
            ]
        },
        "defaults": {"metrics": ["resource_total", "today_alert", "open_alert", "check_success_rate", "todo_tasks"]},
    },
    # ---------------------------------------------------------------- 趋势 / 排行
    {
        "type": "trend.delta",
        "label": "更新趋势",
        "name": "更新趋势折线",
        "dataset": "trend.delta",
        "render_type": "line",
        "category": "trend",
        "description": "日增量趋势（可叠加基线与异常打点）",
        "boards": ["personal", "project", "global"],
        "default_title": "近 30 天日增量趋势",
        "default_size": {"w": 8, "h": 6, "minW": 4, "minH": 4},
        "config_schema": {
            "fields": [
                RESOURCE_IDS,
                TIME_WINDOW,
                GRANULARITY,
                _f("series_mode", "聚合方式", "select", "aggregate", options=[{"label": "汇总", "value": "aggregate"}, {"label": "按资源（≤5）", "value": "by_resource"}]),
                _f("show_baseline", "显示基线", "switch", True),
                _f("show_alert_marks", "标记异常日", "switch", True),
                UPDATE_MODE,
                CATEGORY,
                PROJECT,
            ]
        },
        "defaults": {"resource_ids": [], "time_window": {"type": "relative", "days": 30}, "granularity": "day", "series_mode": "aggregate", "show_baseline": True},
    },
    {
        "type": "rank.delta",
        "label": "更新量排行",
        "name": "更新量排行",
        "dataset": "rank.delta",
        "render_type": "bar",
        "category": "rank",
        "description": "按资源/分类统计更新量 Top N",
        "boards": ["personal", "global"],
        "default_title": "更新量 Top 10",
        "default_size": {"w": 6, "h": 6, "minW": 4, "minH": 4},
        "config_schema": {"fields": [TIME_WINDOW, TOP_N, _f("dimension", "维度", "select", "resource", options=[{"label": "资源", "value": "resource"}, {"label": "分类", "value": "category"}]), UPDATE_MODE, CATEGORY]},
        "defaults": {"top_n": 10, "dimension": "resource", "time_window": {"type": "relative", "days": 7}},
    },
    # ---------------------------------------------------------------- 分布
    {
        "type": "dist.state",
        "label": "资源状态分布",
        "name": "资源状态分布",
        "dataset": "dist.state",
        "render_type": "pie",
        "category": "dist",
        "description": "正常/预警/未知/停用",
        "boards": ["personal", "project", "global"],
        "default_title": "资源状态构成",
        "default_size": {"w": 4, "h": 6, "minW": 3, "minH": 4},
        "config_schema": {"fields": [CATEGORY, PROJECT]},
        "defaults": {},
    },
    {
        "type": "dist.category",
        "label": "分类分布",
        "name": "分类健康分布",
        "dataset": "dist.category",
        "render_type": "pie",
        "category": "dist",
        "description": "按资源分类统计数量/异常数",
        "boards": ["global"],
        "default_title": "按分类统计",
        "default_size": {"w": 6, "h": 6, "minW": 4, "minH": 4},
        "config_schema": {"fields": [_f("metric", "度量", "select", "count", options=[{"label": "资源数", "value": "count"}, {"label": "异常数", "value": "alert"}])]},
        "defaults": {"metric": "count"},
    },
    {
        "type": "dist.alert_type",
        "label": "预警类型占比",
        "name": "预警类型占比",
        "dataset": "dist.alert_type",
        "render_type": "pie",
        "category": "dist",
        "description": "未更新/波动/采集异常",
        "boards": ["global", "project"],
        "default_title": "预警类型占比",
        "default_size": {"w": 4, "h": 6, "minW": 3, "minH": 4},
        "config_schema": {"fields": [TIME_WINDOW, SEVERITY]},
        "defaults": {"time_window": {"type": "relative", "days": 30}},
    },
    {
        "type": "dist.task",
        "label": "任务状态分布",
        "name": "任务状态分布",
        "dataset": "dist.task",
        "render_type": "pie",
        "category": "dist",
        "description": "按状态/优先级/任务分类统计任务",
        "boards": ["personal", "global"],
        "default_title": "任务状态分布",
        "default_size": {"w": 4, "h": 6, "minW": 3, "minH": 4},
        "config_schema": {
            "fields": [
                _f("dimension", "维度", "select", "status", options=[{"label": "状态", "value": "status"}, {"label": "优先级", "value": "priority"}, {"label": "任务分类", "value": "category"}]),
                TIME_WINDOW,
            ]
        },
        "defaults": {"dimension": "status", "time_window": {"type": "relative", "days": 30}},
    },
    # 任务分类分布（docs/22 §4.5.2 看板落点）：按分类的堆叠柱——未闭环 + 已关闭
    {
        "type": "task.category_stats",
        "label": "任务分类分布",
        "name": "任务分类分布（未闭环/已关闭）",
        "dataset": "dist.task_category",
        "render_type": "bar",
        "category": "task",
        "description": "按任务分类统计未闭环与已关闭数量（口径同任务列表 KPI：待确认算未闭环）",
        "boards": ["personal", "global"],
        "default_title": "按任务分类统计",
        "default_size": {"w": 6, "h": 6, "minW": 4, "minH": 4},
        "config_schema": {
            "fields": [
                _f("top_n", "显示分类数", "number", 12, help_="默认 12（内置分类条数），按任务数降序取前 N"),
            ]
        },
        "defaults": {"top_n": 12},
    },
    # ---------------------------------------------------------------- 预警
    {
        "type": "trend.alert",
        "label": "预警趋势",
        "name": "预警趋势",
        "dataset": "trend.alert",
        "render_type": "line",
        "category": "alert",
        "description": "按类型/级别统计预警趋势",
        "boards": ["global", "project"],
        "default_title": "预警趋势",
        "default_size": {"w": 8, "h": 6, "minW": 4, "minH": 4},
        "config_schema": {
            "fields": [
                TIME_WINDOW,
                _f("dimension", "拆分维度", "select", "category", options=[{"label": "类型", "value": "category"}, {"label": "级别", "value": "severity"}, {"label": "汇总", "value": "total"}]),
                GRANULARITY,
                SEVERITY,
            ]
        },
        "defaults": {"dimension": "category", "granularity": "day", "time_window": {"type": "relative", "days": 30}},
    },
    {
        "type": "trend.alert_close",
        "label": "预警闭环效率",
        "name": "预警处理效率",
        "dataset": "trend.alert_close",
        "render_type": "line",
        "category": "alert",
        "description": "MTTA/MTTR/闭环率",
        "boards": ["global"],
        "default_title": "预警处理效率",
        "default_size": {"w": 6, "h": 6, "minW": 4, "minH": 4},
        "config_schema": {"fields": [TIME_WINDOW, GRANULARITY]},
        "defaults": {"time_window": {"type": "relative", "days": 30}, "granularity": "day"},
    },
    {
        "type": "list.alert",
        "label": "最新预警列表",
        "name": "最新预警",
        "dataset": "list.alert",
        "render_type": "table",
        "category": "list",
        "description": "最新预警 5~10 行",
        "boards": ["personal", "global"],
        "default_title": "最新预警",
        "default_size": {"w": 6, "h": 6, "minW": 4, "minH": 4},
        "config_schema": {"fields": [_f("limit", "行数", "number", 8, min_=3, max_=20), SEVERITY, _f("only_open", "仅未处理", "switch", True)]},
        "defaults": {"limit": 8, "only_open": True},
    },
    # ---------------------------------------------------------------- 热力 / 状态墙
    {
        "type": "heat.calendar",
        "label": "更新热力日历",
        "name": "更新热力日历",
        "dataset": "heat.calendar",
        "render_type": "heatmap",
        "category": "heat",
        "description": "近 12 周日增量热力（GitHub 风格）",
        "boards": ["personal", "project"],
        "default_title": "更新热力（近 12 周）",
        "default_size": {"w": 8, "h": 5, "minW": 4, "minH": 4},
        "config_schema": {"fields": [RESOURCE_IDS, _f("weeks", "周数", "number", 12, min_=4, max_=52), _f("metric", "指标", "select", "delta", options=[{"label": "更新量", "value": "delta"}, {"label": "是否更新", "value": "changed"}])]},
        "defaults": {"weeks": 12, "metric": "delta", "resource_ids": []},
    },
    {
        "type": "status.grid",
        "label": "资源状态墙",
        "name": "资源状态墙",
        "dataset": "status.grid",
        "render_type": "grid",
        "category": "status",
        "description": "格子矩阵（●正常 ○预警 ×未知）",
        "boards": ["global", "project"],
        "default_title": "资源状态墙",
        "default_size": {"w": 12, "h": 6, "minW": 6, "minH": 4},
        "config_schema": {"fields": [CATEGORY, PROJECT, _f("limit", "最多资源数", "number", 200, min_=20, max_=1000)]},
        "defaults": {"limit": 200},
    },
    # ---------------------------------------------------------------- 任务 / 质量
    {
        "type": "rank.tasks",
        "label": "任务进度榜",
        "name": "任务进度榜",
        "dataset": "rank.tasks",
        "render_type": "table",
        "category": "task",
        "description": "成员完成数/超期数",
        "boards": ["global"],
        "default_title": "任务进度榜",
        "default_size": {"w": 6, "h": 6, "minW": 4, "minH": 4},
        "config_schema": {"fields": [TIME_WINDOW, TOP_N]},
        "defaults": {"time_window": {"type": "relative", "days": 30}, "top_n": 10},
    },
    {
        "type": "list.task",
        "label": "待办任务列表",
        "name": "待办任务",
        "dataset": "list.task",
        "render_type": "table",
        "category": "task",
        "description": "我的待办任务",
        "boards": ["personal", "project"],
        "default_title": "我的待办任务",
        "default_size": {"w": 6, "h": 6, "minW": 4, "minH": 4},
        "config_schema": {
            "fields": [
                _f("limit", "行数", "number", 8, min_=3, max_=20),
                _f("only_mine", "仅我的", "switch", True),
                _f(
                    "statuses",
                    "状态",
                    "multi_select",
                    ["pending_receive", "received", "assigned", "processing"],
                    options=[
                        {"label": "待接收", "value": "pending_receive"},
                        {"label": "已接收", "value": "received"},
                        {"label": "已派发", "value": "assigned"},
                        {"label": "处理中", "value": "processing"},
                        {"label": "已挂起", "value": "suspended"},
                        {"label": "待确认", "value": "resolved"},
                    ],
                ),
            ]
        },
        # 默认勾选**不含** suspended（第 13 轮）：挂起是用户主动"先不看了"的状态，
        # 默认塞进待办列表会违背挂起的本意；需要时手动勾上即可。
        "defaults": {"limit": 8, "only_mine": True, "statuses": ["pending_receive", "received", "assigned", "processing"]},
    },
    {
        "type": "trend.check_quality",
        "label": "巡检执行质量",
        "name": "巡检执行质量",
        "dataset": "trend.check_quality",
        "render_type": "line",
        "category": "quality",
        "description": "采集成功率与耗时 P95",
        "boards": ["global"],
        "default_title": "巡检执行质量",
        "default_size": {"w": 8, "h": 6, "minW": 4, "minH": 4},
        "config_schema": {"fields": [TIME_WINDOW, GRANULARITY]},
        "defaults": {"time_window": {"type": "relative", "days": 14}, "granularity": "day"},
    },
]

WIDGET_BY_TYPE: dict[str, dict[str, Any]] = {w["type"]: w for w in WIDGET_TYPES}
DEFAULT_WIDGET_TYPE = "kpi"


def list_widget_types() -> list[dict[str, Any]]:
    return WIDGET_TYPES


def get_widget_type(widget_type: str) -> dict[str, Any] | None:
    return WIDGET_BY_TYPE.get(widget_type)


def default_config(widget_type: str) -> dict[str, Any]:
    meta = WIDGET_BY_TYPE.get(widget_type) or {}
    return dict(meta.get("defaults") or {})


def default_layout(widget_type: str, index: int = 0) -> dict[str, Any]:
    meta = WIDGET_BY_TYPE.get(widget_type) or {}
    size = meta.get("default_size") or {"w": 6, "h": 6, "minW": 4, "minH": 4}
    return {
        "i": f"w_{widget_type.replace('.', '_')}_{index}",
        "x": 0,
        "y": index * 6,
        "w": size["w"],
        "h": size["h"],
        "minW": size.get("minW", 3),
        "minH": size.get("minH", 3),
    }
