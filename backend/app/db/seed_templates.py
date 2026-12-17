"""种子模板（由 `app/db/seed.py` 调用，root 合并进全量种子）。

提供三类模板数据，**幂等**（按 code/key upsert，已存在则跳过或按需更新）：
1. `TASK_CATEGORIES`：13 条内置**任务分类**（docs/22：9 运维 + 4 专项，含后增「数据勘误」）
   —— 权威内容来自 `app.modules.task.categories.BUILTIN_TASK_CATEGORIES`。
2. `ALERT_RULE_TEMPLATES`：5 类规则模板默认参数（docs/06）。
3. `BOARD_TEMPLATES`：4 套看板模板（个人默认 / 专项默认 / 全体大板 / 预警态势）。

用法（root 在 `app/db/seed.py` 中）：
```python
from app.db.seed_templates import seed_task_categories, seed_alert_rule_templates, seed_board_templates
seed_task_categories(db)
seed_alert_rule_templates(db)     # 需要 alert 模块模型就绪；未就绪返回 0
seed_board_templates(db)
```
"""
from __future__ import annotations

from typing import Any

from app.core.logging import get_logger
from app.core.timeutil import now_utc

logger = get_logger(__name__)


# ====================================================================== 1) 任务分类（docs/22 §3.2）
def task_categories() -> list[dict[str, Any]]:
    """内置任务分类（13 条）的权威来源，返回深拷贝。"""
    from app.modules.task.categories import builtin_categories

    return builtin_categories()


def seed_task_categories(db: Any, *, overwrite: bool = False) -> int:
    """写入 13 条内置任务分类（幂等，按 `(task_type, code)` 判断）。返回新增/更新条数。

    **默认只补不覆盖**：已存在的分类（管理员可能改过模板/说明/启用/排序）一律不动——
    否则每次 `init-db` / 重启种子都会把管理员调好的模板打回出厂值（与菜单 `is_dirty` 同一道理）。
    传 `overwrite=True` 才会按代码常量回写（仅测试/运维显式重置用）。

    分类若被人工改过 code（理论上不允许），按 `(task_type, code)` 找不到时会**再按 code 全局找**，
    找到就只补 `task_type`（防御性，避免同一条内置分类被静默插成两条）。
    """
    from sqlalchemy import select

    from app.modules.task.models import TaskCategory

    count = 0
    for item in task_categories():
        row = db.execute(
            select(TaskCategory).where(TaskCategory.task_type == item["task_type"], TaskCategory.code == item["code"])
        ).scalars().first()
        if row is None:
            row = db.execute(select(TaskCategory).where(TaskCategory.code == item["code"])).scalars().first()
        if row is None:
            db.add(
                TaskCategory(
                    task_type=item["task_type"],
                    code=item["code"],
                    name=item["name"],
                    description=item["description"],
                    content_template=item["content_template"],
                    variables_json=item["variables"] or None,
                    is_system=True,
                    enabled=True,
                    sort=item["sort"],
                )
            )
            count += 1
        elif overwrite:
            row.task_type = item["task_type"]
            row.name = item["name"]
            row.description = item["description"]
            row.content_template = item["content_template"]
            row.variables_json = item["variables"] or None
            row.is_system = True
            row.sort = item["sort"]
            row.enabled = True
            count += 1
    db.flush()
    logger.info("task categories seeded: %s", count)
    return count


# ====================================================================== 2) 规则模板（docs/06）
# 结构对齐 `alert_rule_template.rules_json`：数组，每项 {type, sub_type?, params, severity, ...}
ALERT_RULE_TEMPLATES: list[dict[str, Any]] = [
    {
        "name": "默认·未更新检测",
        "scope": "global",
        "description": "按更新模式判断资源是否超期未更新",
        "rules_json": [
            {
                "type": "NO_UPDATE",
                "params": {
                    "by_mode": {
                        "A": {"expected_interval_minutes": 1440, "grace_minutes": 120},
                        "B": {"expected_interval_minutes": 1440, "grace_minutes": 180},
                        "C": {"expected_interval_minutes": 10080, "grace_minutes": 720},
                    },
                    "work_hours_only": False,
                },
                "severity": "P2",
                "enabled": True,
            }
        ],
        "notify_json": {"channels": ["inapp", "wecom"], "escalate_after_minutes": 60, "silence_minutes": 0},
    },
    {
        "name": "默认·同比波动检测",
        "scope": "global",
        "description": "日增量与基线比较，骤降/骤增告警",
        "rules_json": [
            {
                "type": "VOLUME_ABNORMAL",
                "sub_type": "drop",
                "params": {"compare_unit": "day", "offset_days": 7, "ratio_low": 0.5, "min_baseline_rows": 1000, "window_days": 7, "use_median": True},
                "severity": "P2",
                "enabled": True,
            },
            {
                "type": "VOLUME_ABNORMAL",
                "sub_type": "spike",
                "params": {"compare_unit": "day", "offset_days": 7, "ratio_high": 3.0, "min_baseline_rows": 1000, "window_days": 7},
                "severity": "P3",
                "enabled": True,
            },
            {
                "type": "VOLUME_ABNORMAL",
                "sub_type": "drop_zero",
                "params": {"zero_alert": True, "ignore_weekend": False},
                "severity": "P1",
                "enabled": True,
            },
        ],
        "notify_json": {"channels": ["inapp", "wecom"], "escalate_after_minutes": 30},
    },
    {
        "name": "默认·采集失败检测",
        "scope": "global",
        "description": "连续采集失败触发告警（区分连接/认证/权限/超时）",
        "rules_json": [
            {
                "type": "CHECK_FAILED",
                "params": {
                    "consecutive_failures": 3,
                    "error_types": ["conn", "auth", "permission", "timeout", "sql"],
                    "count_sql_error": False,
                },
                "severity": "P2",
                "enabled": True,
            }
        ],
        "notify_json": {"channels": ["inapp"], "group_by": "datasource", "escalate_after_minutes": 120},
    },
    {
        "name": "默认·状态恢复检测",
        "scope": "global",
        "description": "资源恢复更新/恢复连接后自动关闭未闭环预警",
        "rules_json": [
            {
                "type": "STATE_RECOVERED",
                "params": {"auto_resolve": True, "auto_resolve_after_success_count": 2},
                "severity": "P3",
                "enabled": True,
            }
        ],
        "notify_json": {"channels": ["inapp"], "notify_on_recover": True},
    },
    {
        "name": "重点资源·严格阈值",
        "scope": "resource_default",
        "description": "重点资源使用更严格的阈值（示例，可在资源级覆盖）",
        "rules_json": [
            {
                "type": "NO_UPDATE",
                "params": {"by_mode": {"A": {"expected_interval_minutes": 720, "grace_minutes": 60}, "B": {"expected_interval_minutes": 720, "grace_minutes": 90}}},
                "severity": "P1",
                "enabled": True,
            },
            {
                "type": "VOLUME_ABNORMAL",
                "sub_type": "drop",
                "params": {"compare_unit": "day", "offset_days": 1, "ratio_low": 0.7, "window_days": 14},
                "severity": "P2",
                "enabled": True,
            },
        ],
        "notify_json": {"channels": ["inapp", "wecom", "email"], "escalate_after_minutes": 15},
    },
]

# 兼容命名（docs/04 §10 提到"5 类规则模板默认参数"）
RULES_TEMPLATES = ALERT_RULE_TEMPLATES


def seed_alert_rule_templates(db: Any, *, overwrite: bool = False) -> int:
    """写入规则模板（幂等，按 name 判断）。alert 模块未就绪时安全返回 0。"""
    try:
        from sqlalchemy import select

        from app.modules.alert.models import AlertRuleTemplate
    except ImportError:  # alert 模块未实现
        logger.info("alert 模块未就绪，跳过规则模板种子")
        return 0
    if not _has_table(db, "alert_rule_template"):
        logger.info("alert_rule_template 表不存在，跳过规则模板种子")
        return 0
    count = 0
    try:
        for item in ALERT_RULE_TEMPLATES:
            row = db.execute(select(AlertRuleTemplate).where(AlertRuleTemplate.name == item["name"])).scalars().first()
            if row is None:
                kwargs: dict[str, Any] = {
                    "name": item["name"],
                    "scope": item["scope"],
                    "rules_json": item["rules_json"],
                    "notify_json": item["notify_json"],
                    "enabled": True,
                }
                # 兼容不同实现的字段名（description/enabled 可选）
                model_cols = {c.name for c in AlertRuleTemplate.__table__.columns}
                if "description" in model_cols:
                    kwargs["description"] = item["description"]
                db.add(AlertRuleTemplate(**kwargs))
                count += 1
            elif overwrite:
                row.rules_json = item["rules_json"]
                row.notify_json = item["notify_json"]
                count += 1
        db.flush()
    except Exception as exc:  # noqa: BLE001 - 字段不匹配时不阻塞整体种子
        logger.warning("规则模板种子写入失败（已跳过）：%s", exc)
        return count
    logger.info("alert rule templates seeded: %s", count)
    return count


# ====================================================================== 3) 看板模板（docs/08 §1、§5~§7）
def _w(widget_type: str, title: str, config: dict[str, Any] | None = None, layout: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"widget_type": widget_type, "title": title, "config": config or {}, "layout": layout or {}}


BOARD_TEMPLATES: list[dict[str, Any]] = [
    {
        "key": "personal_default",
        "name": "个人默认",
        "description": "我的数据资源：KPI + 趋势 + 状态构成 + 最新预警 + 待办任务",
        "board_type": "personal",
        "scope_type": "self",
        "widgets": [
            _w("kpi", "我的数据资源", {"metrics": ["resource_total", "today_alert", "todo_tasks", "check_success_rate"]}, {"x": 0, "y": 0, "w": 12, "h": 4, "minW": 6, "minH": 4}),
            _w("trend.delta", "近 30 天日增量趋势", {"time_window": {"type": "relative", "days": 30}, "show_baseline": True}, {"x": 0, "y": 4, "w": 8, "h": 6, "minW": 4, "minH": 4}),
            _w("dist.state", "资源状态构成", {}, {"x": 8, "y": 4, "w": 4, "h": 6, "minW": 3, "minH": 4}),
            _w("rank.delta", "更新量 Top 10", {"top_n": 10}, {"x": 0, "y": 10, "w": 6, "h": 6, "minW": 4, "minH": 4}),
            _w("list.alert", "最新预警", {"limit": 8}, {"x": 6, "y": 10, "w": 6, "h": 6, "minW": 4, "minH": 4}),
            _w("heat.calendar", "更新热力（近 12 周）", {"weeks": 12}, {"x": 0, "y": 16, "w": 8, "h": 6, "minW": 4, "minH": 4}),
            _w("list.task", "我的待办任务", {"limit": 8}, {"x": 8, "y": 16, "w": 4, "h": 6, "minW": 4, "minH": 4}),
        ],
    },
    {
        "key": "project_default",
        "name": "专项默认",
        "description": "专项纳管资源状态墙 + 趋势 + 预警 + 任务进展",
        "board_type": "project",
        "scope_type": "project",
        "widgets": [
            _w("kpi", "专项概览", {"metrics": ["resource_total", "today_alert", "open_alert", "todo_tasks"]}, {"x": 0, "y": 0, "w": 12, "h": 4, "minW": 6, "minH": 4}),
            _w("status.grid", "专项资源状态墙", {"limit": 200}, {"x": 0, "y": 4, "w": 12, "h": 6, "minW": 6, "minH": 4}),
            _w("trend.delta", "专项日增量趋势", {"time_window": {"type": "relative", "days": 30}, "show_baseline": True, "show_alert_marks": True}, {"x": 0, "y": 10, "w": 8, "h": 6, "minW": 4, "minH": 4}),
            _w("dist.alert_type", "预警类型占比", {}, {"x": 8, "y": 10, "w": 4, "h": 6, "minW": 3, "minH": 4}),
            _w("dist.task", "任务进展", {"dimension": "status"}, {"x": 0, "y": 16, "w": 4, "h": 6, "minW": 3, "minH": 4}),
            _w("list.task", "专项待办任务", {"only_mine": False, "limit": 8}, {"x": 4, "y": 16, "w": 8, "h": 6, "minW": 4, "minH": 4}),
        ],
    },
    {
        "key": "global_tv",
        "name": "全体大板",
        "description": "大屏：全量资源 KPI + 分类统计 + 状态墙 + 预警滚动（管理员/组长）",
        "board_type": "global",
        "scope_type": "all",
        "widgets": [
            _w("kpi", "全局态势", {"metrics": ["resource_total", "today_alert", "open_alert", "check_success_rate", "todo_tasks"]}, {"x": 0, "y": 0, "w": 12, "h": 4, "minW": 6, "minH": 4}),
            _w("dist.category", "按资源分类统计", {"metric": "count"}, {"x": 0, "y": 4, "w": 4, "h": 6, "minW": 3, "minH": 4}),
            _w("trend.alert", "预警趋势", {"dimension": "category"}, {"x": 4, "y": 4, "w": 8, "h": 6, "minW": 4, "minH": 4}),
            _w("status.grid", "资源状态墙", {"limit": 500}, {"x": 0, "y": 10, "w": 8, "h": 6, "minW": 6, "minH": 4}),
            _w("list.alert", "最新预警", {"limit": 10}, {"x": 8, "y": 10, "w": 4, "h": 6, "minW": 4, "minH": 4}),
            _w("rank.delta", "更新量 Top 10", {"top_n": 10}, {"x": 0, "y": 16, "w": 6, "h": 6, "minW": 4, "minH": 4}),
            _w("trend.check_quality", "巡检执行质量", {}, {"x": 6, "y": 16, "w": 6, "h": 6, "minW": 4, "minH": 4}),
        ],
    },
    {
        "key": "alert_ops",
        "name": "预警态势",
        "description": "整体告警量与闭环：类型占比 + 趋势 + 处理效率 + 最新预警",
        "board_type": "global",
        "scope_type": "all",
        "widgets": [
            _w("kpi", "预警态势", {"metrics": ["open_alert", "today_alert_new", "check_success_rate"]}, {"x": 0, "y": 0, "w": 12, "h": 4, "minW": 6, "minH": 4}),
            _w("dist.alert_type", "预警类型占比", {"time_window": {"type": "relative", "days": 30}}, {"x": 0, "y": 4, "w": 4, "h": 6, "minW": 3, "minH": 4}),
            _w("trend.alert", "预警趋势（按级别）", {"dimension": "severity"}, {"x": 4, "y": 4, "w": 8, "h": 6, "minW": 4, "minH": 4}),
            _w("trend.alert_close", "预警处理效率", {}, {"x": 0, "y": 10, "w": 6, "h": 6, "minW": 4, "minH": 4}),
            _w("list.alert", "最新预警", {"limit": 10, "only_open": True}, {"x": 6, "y": 10, "w": 6, "h": 6, "minW": 4, "minH": 4}),
            _w("rank.tasks", "任务进度榜", {}, {"x": 0, "y": 16, "w": 6, "h": 6, "minW": 4, "minH": 4}),
            _w("dist.task", "任务状态分布", {"dimension": "status"}, {"x": 6, "y": 16, "w": 6, "h": 6, "minW": 3, "minH": 4}),
        ],
    },
]


def seed_board_templates(db: Any, *, overwrite: bool = False) -> int:
    """写入 4 套看板模板（`board(board_type='template')` + `board_widget`，幂等按 name）。"""
    try:
        from sqlalchemy import delete, select

        from app.modules.dashboard.models import BOARD_TEMPLATE, Board, BoardWidget
    except ImportError:  # pragma: no cover
        return 0
    if not _has_table(db, "board"):
        logger.info("board 表不存在，跳过看板模板种子")
        return 0
    count = 0
    for tpl in BOARD_TEMPLATES:
        row = db.execute(select(Board).where(Board.board_type == BOARD_TEMPLATE, Board.name == tpl["name"])).scalars().first()
        if row is None:
            row = Board(
                name=tpl["name"],
                board_type=BOARD_TEMPLATE,
                scope_type="self",
                scope_id=None,
                owner_id=None,
                template_id=None,
                is_default=False,
                visibility="public",
                created_at=now_utc(),
                updated_at=now_utc(),
            )
            db.add(row)
            db.flush()
            _write_widgets(db, row.id, tpl["widgets"])
            count += 1
        elif overwrite:
            db.execute(delete(BoardWidget).where(BoardWidget.board_id == row.id))
            _write_widgets(db, row.id, tpl["widgets"])
            count += 1
    db.flush()
    logger.info("board templates seeded: %s", count)
    return count


def _write_widgets(db: Any, board_id: int, widgets: list[dict[str, Any]]) -> None:
    from app.modules.dashboard.models import BoardWidget

    for idx, item in enumerate(widgets):
        layout = dict(item.get("layout") or {})
        layout.setdefault("i", f"w_{idx}")
        layout.setdefault("minW", 3)
        layout.setdefault("minH", 3)
        db.add(
            BoardWidget(
                board_id=board_id,
                widget_type=item["widget_type"],
                title=item["title"],
                config_json=item.get("config") or {},
                layout_json=layout,
                sort=idx,
                created_at=now_utc(),
            )
        )
    db.flush()


def _has_table(db: Any, name: str) -> bool:
    """表是否存在。

    ⚠️ **不要用 `inspect(bind).has_table()`**：反射会另开一条连接，在 SQLite 内存库（`StaticPool`）
    下这条连接结束时的 `close()` 会走 `rollback`，而 StaticPool 只有**一条**底层连接 →
    **把调用方当前事务里尚未提交的数据（权限点 / 内置角色 / 模板）一起回滚掉**，
    表现为"seed 报告 created=3，但查库一条都没有"。改为直接读已加载的 metadata。
    """
    try:
        from app.db.base import Base

        if name in Base.metadata.tables:
            return True
    except Exception:  # noqa: BLE001 - metadata 不可用时退回反射
        pass
    try:
        from sqlalchemy import inspect

        return bool(inspect(db.get_bind()).has_table(name))
    except Exception:  # noqa: BLE001
        return False


# ====================================================================== 统一入口
def seed_all_templates(db: Any, *, overwrite: bool = False) -> dict[str, int]:
    """root 调用：一次写入全部模板种子（哪类模块未就绪就跳过哪类）。"""
    return {
        "task_categories": seed_task_categories(db, overwrite=overwrite),
        "alert_rule_templates": seed_alert_rule_templates(db, overwrite=overwrite),
        "board_templates": seed_board_templates(db, overwrite=overwrite),
    }


__all__ = [
    "ALERT_RULE_TEMPLATES",
    "RULES_TEMPLATES",
    "BOARD_TEMPLATES",
    "task_categories",
    "seed_task_categories",
    "seed_alert_rule_templates",
    "seed_board_templates",
    "seed_all_templates",
]
