"""看板业务层（docs/08）：看板 CRUD、从模板复制、批量布局、组件 CRUD、首页概览/趋势。"""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import forbidden, not_found, validation_error
from app.core.logging import get_logger
from app.core.timeutil import as_iso, local_date_of, local_day_start_utc, now_utc, today_local
from app.core.permissions import CurrentUser, SCOPE_ALL
from app.db.seed_templates import BOARD_TEMPLATES
from app.modules.dashboard import datasets
from app.modules.dashboard.models import BOARD_GLOBAL, BOARD_PERSONAL, BOARD_PROJECT, BOARD_TEMPLATE, Board, BoardWidget
from app.modules.dashboard.registry import default_config, default_layout, get_widget_type

logger = get_logger(__name__)


# ====================================================================== 序列化
def serialize_widget(w: BoardWidget) -> dict[str, Any]:
    return {
        "id": w.id,
        "board_id": w.board_id,
        "widget_type": w.widget_type,
        "title": w.title,
        "config": w.config_json or {},
        "layout": w.layout_json or {},
        "sort": w.sort,
        "auto_refresh": w.auto_refresh,
    }


def serialize_board(board: Board, *, widgets: list[BoardWidget] | None = None, user: CurrentUser | None = None) -> dict[str, Any]:
    out = {
        "id": board.id,
        "name": board.name,
        "board_type": board.board_type,
        "scope_type": board.scope_type,
        "scope_id": board.scope_id,
        "owner_id": board.owner_id,
        "template_id": board.template_id,
        "is_default": bool(board.is_default),
        "visibility": board.visibility,
        "collapse": board.collapse,
        "updated_at": as_iso(board.updated_at),
        "created_at": as_iso(board.created_at),
    }
    if widgets is not None:
        out["widgets"] = [serialize_widget(w) for w in widgets]
        out["widget_count"] = len(widgets)
    if user is not None:
        out["editable"] = can_edit_board(board, user)
    return out


def can_edit_board(board: Board, user: CurrentUser) -> bool:
    if user.is_admin:
        return True
    if board.board_type == BOARD_GLOBAL:
        return user.has("board:global:edit")
    if board.board_type == BOARD_TEMPLATE:
        return user.has("board:global:edit")
    return board.owner_id == user.id


def _get_board(db: Session, board_id: int, user: CurrentUser, *, need_edit: bool = False) -> Board:
    board = db.get(Board, board_id)
    if board is None:
        raise not_found("看板")
    if board.board_type == BOARD_TEMPLATE:
        if not (user.is_admin or user.has("board:global:edit")):
            raise not_found("看板")
    elif board.visibility == "private" and board.owner_id != user.id and not user.is_admin:
        raise not_found("看板")
    if need_edit and not can_edit_board(board, user):
        raise forbidden("无权编辑该看板")
    return board


def list_boards(db: Session, user: CurrentUser, *, board_type: str | None = None, scope_id: int | None = None) -> list[dict[str, Any]]:
    stmt = select(Board)
    if board_type:
        stmt = stmt.where(Board.board_type == board_type)
    if scope_id:
        stmt = stmt.where(Board.scope_id == scope_id)
    if not user.is_admin:
        visible = [Board.owner_id == user.id, Board.visibility.in_(["team", "public"])]
        if user.has("board:global:edit"):
            visible.append(Board.board_type.in_([BOARD_GLOBAL, BOARD_TEMPLATE]))
        stmt = stmt.where(Board.board_type != BOARD_TEMPLATE) if not user.has("board:global:edit") else stmt
        from sqlalchemy import or_

        stmt = stmt.where(or_(*visible))
    boards = list(db.execute(stmt.order_by(Board.board_type.asc(), Board.id.asc())).scalars().all())
    counts = dict(
        db.execute(select(BoardWidget.board_id, func.count()).group_by(BoardWidget.board_id)).all()
    )
    return [serialize_board(b, user=user) | {"widget_count": int(counts.get(b.id, 0))} for b in boards]


def _template_defs() -> dict[str, dict[str, Any]]:
    return {t["key"]: t for t in BOARD_TEMPLATES}


def create_board(
    db: Session,
    user: CurrentUser,
    *,
    name: str,
    board_type: str = BOARD_PERSONAL,
    template_id: int | None = None,
    template_key: str | None = None,
    scope_type: str | None = None,
    scope_id: int | None = None,
    visibility: str = "private",
    is_default: bool = False,
) -> Board:
    if board_type not in (BOARD_PERSONAL, BOARD_PROJECT, BOARD_GLOBAL):
        raise validation_error("非法的看板类型")
    if board_type == BOARD_GLOBAL and not (user.is_admin or user.has("board:global:edit")):
        raise forbidden("无权创建全体大板")
    board = Board(
        name=(name or "未命名看板")[:128],
        board_type=board_type,
        scope_type=scope_type or ("project" if board_type == BOARD_PROJECT else ("all" if board_type == BOARD_GLOBAL else "self")),
        scope_id=scope_id if scope_id is not None else (user.id if board_type == BOARD_PERSONAL else None),
        owner_id=user.id,
        template_id=template_id,
        is_default=is_default,
        visibility=visibility,
        created_at=now_utc(),
        updated_at=now_utc(),
    )
    db.add(board)
    db.flush()

    template_widgets: list[dict[str, Any]] = []
    if template_id:
        src = db.get(Board, template_id)
        if src is None:
            raise not_found("看板模板")
        rows = db.execute(select(BoardWidget).where(BoardWidget.board_id == src.id).order_by(BoardWidget.sort.asc())).scalars().all()
        template_widgets = [
            {
                "widget_type": w.widget_type,
                "title": w.title,
                "config": json.loads(json.dumps(w.config_json or {})),
                "layout": json.loads(json.dumps(w.layout_json or {})),
                "auto_refresh": w.auto_refresh,
            }
            for w in rows
        ]
        board.template_id = src.id
    elif template_key:
        tpl = _template_defs().get(template_key)
        if tpl is None:
            raise not_found("看板模板")
        template_widgets = _widgets_from_template(tpl)
    elif not template_id:
        template_widgets = _widgets_from_template(_template_defs().get("personal_default", {}))

    _insert_widgets(db, board.id, template_widgets)
    db.flush()
    return board


def _widgets_from_template(tpl: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(tpl.get("widgets") or []):
        widget_type = item.get("widget_type")
        meta = get_widget_type(widget_type)
        if meta is None:
            continue
        layout = dict(item.get("layout") or default_layout(widget_type, idx))
        layout.setdefault("i", f"w_{idx}")
        out.append(
            {
                "widget_type": widget_type,
                "title": item.get("title") or meta.get("default_title") or widget_type,
                "config": {**default_config(widget_type), **(item.get("config") or {})},
                "layout": layout,
                "auto_refresh": int(item.get("auto_refresh") or 0),
            }
        )
    return out


def _insert_widgets(db: Session, board_id: int, widgets: list[dict[str, Any]]) -> None:
    for idx, item in enumerate(widgets):
        db.add(
            BoardWidget(
                board_id=board_id,
                widget_type=item["widget_type"],
                title=(item.get("title") or "")[:128],
                config_json=item.get("config") or {},
                layout_json=item.get("layout") or {},
                auto_refresh=int(item.get("auto_refresh") or 0),
                sort=int(item.get("sort", idx)),
                created_at=now_utc(),
            )
        )


def get_board(db: Session, user: CurrentUser, board_id: int) -> dict[str, Any]:
    board = _get_board(db, board_id, user)
    widgets = db.execute(select(BoardWidget).where(BoardWidget.board_id == board.id).order_by(BoardWidget.sort.asc(), BoardWidget.id.asc())).scalars().all()
    return serialize_board(board, widgets=list(widgets), user=user)


def update_board(db: Session, user: CurrentUser, board_id: int, *, name: str | None = None, visibility: str | None = None, collapse: int | None = None) -> dict[str, Any]:
    board = _get_board(db, board_id, user, need_edit=True)
    if name:
        board.name = name[:128]
    if visibility in ("private", "team", "public"):
        board.visibility = visibility
    if collapse is not None:
        board.collapse = int(collapse)
    board.updated_at = now_utc()
    db.flush()
    return get_board(db, user, board_id)


def delete_board(db: Session, user: CurrentUser, board_id: int) -> dict[str, Any]:
    board = _get_board(db, board_id, user, need_edit=True)
    from sqlalchemy import delete as sqla_delete

    db.execute(sqla_delete(BoardWidget).where(BoardWidget.board_id == board.id))
    db.delete(board)
    db.flush()
    return {"ok": True, "id": board_id}


def save_layout(db: Session, user: CurrentUser, board_id: int, widgets: list[dict[str, Any]]) -> dict[str, Any]:
    board = _get_board(db, board_id, user, need_edit=True)
    existing = {w.id: w for w in db.execute(select(BoardWidget).where(BoardWidget.board_id == board.id)).scalars().all()}
    index_by_layout = {str((w.layout_json or {}).get("i", f"w_{w.id}")): w for w in existing.values()}
    for idx, item in enumerate(widgets or []):
        wid = item.get("id")
        widget = existing.get(int(wid)) if wid is not None and str(wid).isdigit() else None
        if widget is None:
            widget = index_by_layout.get(str(wid)) if wid is not None else None
        if widget is None:
            continue
        if item.get("layout") is not None:
            widget.layout_json = item["layout"]
        if item.get("sort") is not None:
            widget.sort = int(item["sort"])
        else:
            widget.sort = idx
    board.updated_at = now_utc()
    db.flush()
    return {"ok": True, "updated": len(widgets or [])}


def create_widget(
    db: Session,
    user: CurrentUser,
    board_id: int,
    *,
    widget_type: str,
    title: str | None = None,
    config: dict[str, Any] | None = None,
    layout: dict[str, Any] | None = None,
    sort: int | None = None,
    auto_refresh: int | None = None,
) -> BoardWidget:
    board = _get_board(db, board_id, user, need_edit=True)
    meta = get_widget_type(widget_type)
    if meta is None:
        raise validation_error(f"未知的组件类型：{widget_type}")
    count = int(db.execute(select(func.count()).select_from(BoardWidget).where(BoardWidget.board_id == board.id)).scalar() or 0)
    widget = BoardWidget(
        board_id=board.id,
        widget_type=widget_type,
        title=(title or meta.get("default_title") or widget_type)[:128],
        config_json={**default_config(widget_type), **(config or {})},
        layout_json=layout or default_layout(widget_type, count),
        sort=int(sort if sort is not None else count),
        auto_refresh=int(auto_refresh or 0),
        created_at=now_utc(),
    )
    db.add(widget)
    board.updated_at = now_utc()
    db.flush()
    return widget


def _get_widget(db: Session, board_id: int, widget_id: int) -> BoardWidget:
    widget = db.get(BoardWidget, widget_id)
    if widget is None or widget.board_id != board_id:
        raise not_found("组件")
    return widget


def update_widget(
    db: Session,
    user: CurrentUser,
    board_id: int,
    widget_id: int,
    *,
    title: str | None = None,
    config: dict[str, Any] | None = None,
    layout: dict[str, Any] | None = None,
    sort: int | None = None,
    auto_refresh: int | None = None,
) -> BoardWidget:
    _get_board(db, board_id, user, need_edit=True)
    widget = _get_widget(db, board_id, widget_id)
    if title is not None:
        widget.title = title[:128]
    if config is not None:
        existing = widget.config_json or {}
        widget.config_json = {**(existing if isinstance(existing, dict) else {}), **config}
    if layout is not None:
        existing_layout = widget.layout_json or {}
        widget.layout_json = {**(existing_layout if isinstance(existing_layout, dict) else {}), **layout}
    if sort is not None:
        widget.sort = int(sort)
    if auto_refresh is not None:
        widget.auto_refresh = int(auto_refresh)
    db.flush()
    return widget


def delete_widget(db: Session, user: CurrentUser, board_id: int, widget_id: int) -> dict[str, Any]:
    _get_board(db, board_id, user, need_edit=True)
    widget = _get_widget(db, board_id, widget_id)
    db.delete(widget)
    db.flush()
    return {"ok": True, "id": widget_id}


def list_templates(db: Session, user: CurrentUser) -> list[dict[str, Any]]:
    """系统看板模板：库里的 board_type=template 记录 + 内置定义（种子未跑时兜底）。"""
    rows = db.execute(select(Board).where(Board.board_type == BOARD_TEMPLATE)).scalars().all()
    out: list[dict[str, Any]] = []
    if rows:
        ids = [r.id for r in rows]
        widgets = db.execute(select(BoardWidget).where(BoardWidget.board_id.in_(ids)).order_by(BoardWidget.sort.asc())).scalars().all()
        by_board: dict[int, list[BoardWidget]] = {}
        for w in widgets:
            by_board.setdefault(w.board_id, []).append(w)
        for r in rows:
            item = serialize_board(r, widgets=by_board.get(r.id, []), user=user)
            item["key"] = r.name
            out.append(item)
        return out
    for tpl in BOARD_TEMPLATES:
        out.append(
            {
                "id": None,
                "key": tpl["key"],
                "name": tpl["name"],
                "board_type": BOARD_TEMPLATE,
                "description": tpl.get("description"),
                "widget_count": len(tpl.get("widgets") or []),
                "widgets": _widgets_from_template(tpl),
                "editable": user.is_admin,
            }
        )
    return out


def ensure_default_board(db: Session, user: CurrentUser) -> Board:
    """个人默认看板：不存在时从"个人默认"模板创建。"""
    board = db.execute(
        select(Board)
        .where(Board.board_type == BOARD_PERSONAL, Board.owner_id == user.id)
        .order_by(Board.is_default.desc(), Board.id.asc())
    ).scalars().first()
    if board is not None:
        return board
    return create_board(db, user, name="我的看板", board_type=BOARD_PERSONAL, template_key="personal_default", is_default=True, visibility="private")


# ====================================================================== 首页概览 / 趋势
def home_overview(db: Session, user: CurrentUser) -> dict[str, Any]:
    """首页概览（一次请求）：「我的」KPI + 团队概览 + 今日提示。

    **前端字段约定**（`web/src/views/workbench/WorkbenchView.vue`）：
    - 我的：`resource_total / my_resource_total / today_alert / open_alert / check_success_rate / check_count_today /
      my_open_tasks / my_overdue_tasks`；
    - 团队（组长/管理员才会有值）：`team_resource_total / team_today_alert / team_open_alert / team_open_tasks /
      team_overdue_tasks / team_load`；
    - 提示条：`p1_open / check_failed_today / stale_unknown`。

    **任务口径（本轮修正）**：`my_open_tasks` 取「我在任务里的任一角色 ∧ 未闭环」，与 `/tasks?mine=true&status=<未闭环>`
    同一条件（`task.service.my_active_tasks_clause`）。历史实现只按 `owner_id = 我` 统计，而运维任务普遍不写 `owner_id`
    （责任人记在 `received_by`）→ 工作台「我的待办任务」恒为 0，而任务列表却有数据。
    """
    kpi = datasets.query_widget(db, user, widget_type="kpi", config={}, use_cache=False)
    dist = datasets.query_widget(db, user, widget_type="dist.state", config={}, use_cache=False)
    items = {i["key"]: i.get("value") for i in kpi.get("items") or []}
    is_all = bool(user.is_admin or user.data_scope == SCOPE_ALL)

    my_open_tasks = int(items.get("my_todo_tasks") or 0)
    my_overdue = int(items.get("my_overdue_tasks") or 0)
    scoped_open = int(items.get("todo_tasks") or 0)
    scoped_overdue = int(items.get("overdue_tasks") or 0)

    out: dict[str, Any] = {
        "resource_total": items.get("resource_total") or 0,
        "my_resource_total": items.get("resource_total") or 0,
        "important_total": items.get("important_total") or 0,
        "today_alert": items.get("today_alert") or 0,
        "open_alert": items.get("open_alert") or 0,
        "today_new_alert": items.get("today_alert_new") or 0,
        "check_success_rate": items.get("check_success_rate"),
        "check_count_today": items.get("check_count_today"),
        "my_open_tasks": my_open_tasks,
        "my_overdue_tasks": my_overdue,
        # 团队维度：管理员/ALL 口径即全量；组长口径由 KPI 的 `team_*` 给出（组内可见范围）
        "team_open_tasks": items.get("team_open_tasks", scoped_open) or 0,
        "team_overdue_tasks": items.get("team_overdue_tasks", scoped_overdue) or 0,
        "team_resource_total": items.get("resource_total") or 0,
        "team_today_alert": items.get("team_today_alert", items.get("today_alert")) or 0,
        "team_open_alert": items.get("team_open_alert", items.get("open_alert")) or 0,
        "owner_count": None,
        "state_dist": dist.get("data") or [],
        "updated_at": as_iso(now_utc()),
    }
    out.update(_home_tips(db, user))
    team_load = _team_load(db, user) if is_all or user.data_scope != "SELF" else []
    out["team_load"] = team_load
    out["owner_count"] = len(team_load) or None
    return out


def _home_tips(db: Session, user: CurrentUser) -> dict[str, Any]:
    """今日提示条用的三个数字：P1 未处理 / 今日采集失败 / 首次采集未成功的资源。"""
    p1_open = check_failed_today = stale_unknown = 0
    try:
        from app.modules.dashboard.datasets import has_table
        from app.core.permissions import apply_resource_scope
        from sqlalchemy import func as _func, select as _select

        if has_table(db, "alert"):
            from app.modules.alert.models import Alert

            stmt = _select(_func.count()).select_from(Alert).where(
                Alert.status.in_(["open", "acknowledged"]), Alert.severity == "P1"
            )
            stmt = apply_resource_scope(stmt, db, user, Alert.resource_id)
            p1_open = int(db.execute(stmt).scalar() or 0)
        if has_table(db, "inspect_job"):
            from app.modules.inspect.models import InspectJob

            start_utc = local_day_start_utc(today_local())
            check_failed_today = int(
                db.execute(
                    _select(_func.count()).select_from(InspectJob).where(InspectJob.status == "failed", InspectJob.due_at >= start_utc)
                ).scalar()
                or 0
            )
        if has_table(db, "resource"):
            from app.modules.resource.models import Resource

            stmt = _select(_func.count()).select_from(Resource).where(Resource.state == "unknown")
            stmt = apply_resource_scope(stmt, db, user, Resource.id)
            stale_unknown = int(db.execute(stmt).scalar() or 0)
    except Exception as exc:  # noqa: BLE001 - 首页提示条失败不影响主指标
        logger.debug("home tips failed: %s", exc)
    return {"p1_open": p1_open, "check_failed_today": check_failed_today, "stale_unknown": stale_unknown}


def _team_load(db: Session, user: CurrentUser, limit: int = 12) -> list[dict[str, Any]]:
    """人员负载（工作台「团队概览」）。

    列含义（docs/24 §3，C 口径）：
    - `open`     **承办中**——他实际在干的未闭环单（步骤实施人；无步骤时 assignee_id）；
    - `overdue`  **承办中且已超期**（与 `open` 同一口径，绝不出现超期 > open）；
    - `deciding` **决策中**——他是接收人（未接收时为创建人）的未闭环单，即「要他拍板/确认的单」；
    - `unclosed` 上面两者的并集（"落在他身上的单"，用于排行与直觉一致）。

    ⚠️ 为什么必须区分 `open` / `deciding`：运维任务普遍是「A 接收建单 → 拆步骤派给 B/C」，
    历史实现只按 `received_by/assignee_id/owner_id` 三列 OR，把「谁负责」和「谁在干」混成一个数：
    既看不到只做中间步骤的 B/C，又让 A 的数字虚高；`overdue` 还只按 `received_by` 单独算，
    出现「超期 5 > 未闭环 3」。分离后两列各自自洽，并集才是「这个人身上有多少事」。
    """
    try:
        from sqlalchemy import func as _func, select as _select

        from app.core.permissions import team_user_ids
        from app.modules.task.models import TASK_STATUS_ACTIVE, Task
        from app.modules.task.service import task_person_clause
        from app.modules.user.models import SysUser

        # team_user_ids 对管理员/ALL 返回 None（= 不过滤），不要用 `or [user.id]` —— 那样会把团队缩成自己一个人
        ids = team_user_ids(db, user)
        members = db.execute(_select(SysUser.id, SysUser.display_name, SysUser.username)).all()
        if ids is not None:
            allowed = {int(i) for i in ids}
            members = [m for m in members if int(m[0]) in allowed]

        now = now_utc()
        out: list[dict[str, Any]] = []
        for uid, name, uname in members:
            uid = int(uid)
            host = task_person_clause(db, uid, role="host")
            decider = task_person_clause(db, uid, role="decider")

            def _count(clause) -> int:
                return int(
                    db.execute(
                        _select(_func.count()).select_from(Task).where(Task.status.in_(TASK_STATUS_ACTIVE), clause)
                    ).scalar()
                    or 0
                )

            open_cnt = _count(host)
            overdue_cnt = int(
                db.execute(
                    _select(_func.count())
                    .select_from(Task)
                    .where(
                        Task.status.in_(TASK_STATUS_ACTIVE),
                        Task.due_at.isnot(None),
                        Task.due_at < now,
                        host,
                    )
                ).scalar()
                or 0
            )
            deciding_cnt = _count(decider)
            out.append(
                {
                    "id": uid,
                    "name": name or uname,
                    "open": open_cnt,
                    "overdue": overdue_cnt,
                    "deciding": deciding_cnt,
                    "unclosed": _count(or_(host, decider)),
                }
            )

        # 负责资源数 / 近 7 天完成数：前端「人员负载」表格的列，缺失会整列空白
        resource_counts = _resource_counts(db, user)
        done_counts = _task_done_counts(db, user)
        for item in out:
            item["resources"] = int(resource_counts.get(item["id"]) or 0)
            item["week_done"] = int(done_counts.get(item["id"]) or 0)
        out.sort(key=lambda m: (-m["unclosed"], -m["overdue"], m["name"]))
        return out[:limit]
    except Exception as exc:  # noqa: BLE001
        logger.debug("team load failed: %s", exc)
        return []


def _resource_counts(db: Session, user: CurrentUser) -> dict[int, int]:
    """每人「负责资源」数：`resource_owner` 里 owner_id → 资源数（表不存在返回 {}）。"""
    try:
        from sqlalchemy import func as _func, select as _select

        from app.modules.dashboard.datasets import has_table, resource_scope_ids

        if not has_table(db, "resource_owner"):
            return {}
        from app.modules.resource.models import ResourceOwner

        stmt = _select(ResourceOwner.user_id, _func.count(_func.distinct(ResourceOwner.resource_id))).group_by(
            ResourceOwner.user_id
        )
        # 数据范围：组长只看本组可见资源（管理员/ALL 不过滤）
        scope = resource_scope_ids(db, user)
        if scope is not None:
            stmt = stmt.where(ResourceOwner.resource_id.in_(scope)) if scope else stmt.where(ResourceOwner.resource_id.is_(None))
        return dict(db.execute(stmt).all())
    except Exception as exc:  # noqa: BLE001
        logger.debug("resource counts failed: %s", exc)
        return {}


def _task_done_counts(db: Session, user: CurrentUser, days: int = 7) -> dict[int, int]:
    """每人「近 N 天完成」数：以接收人 `received_by` 归集 `closed` 且 `confirmed_at` 在窗口内。"""
    try:
        from datetime import timedelta

        from sqlalchemy import func as _func, select as _select

        from app.modules.dashboard.datasets import has_table

        if not has_table(db, "task"):
            return {}
        from app.modules.task.models import TASK_STATUS_CLOSED, Task

        since = now_utc() - timedelta(days=days)
        return dict(
            db.execute(
                _select(Task.received_by, _func.count())
                .where(
                    Task.status == TASK_STATUS_CLOSED,
                    Task.received_by.isnot(None),
                    or_(Task.confirmed_at.is_(None), Task.confirmed_at >= since),
                )
                .group_by(Task.received_by)
            ).all()
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("task done counts failed: %s", exc)
        return {}


def home_trend(db: Session, user: CurrentUser, days: int = 30) -> dict[str, Any]:
    """首页趋势：`{dates, series:[{name,data}]}`（日增量 + 预警数）。"""
    days = max(7, min(int(days or 30), 180))
    end = today_local()
    start = end - timedelta(days=days - 1)
    delta = datasets.query_widget(
        db, user, widget_type="trend.delta", config={"granularity": "day", "show_baseline": False}, time_range={"from": start.isoformat(), "to": end.isoformat()}, use_cache=False
    )
    alert = datasets._ds_trend_alert(db, user, {"granularity": "day", "dimension": "total"}, start, end)  # noqa: SLF001
    dates = delta.get("x_axis") or datasets._date_list(start, end)  # noqa: SLF001
    series = list(delta.get("series") or [])
    if alert.get("series"):
        alert_data = alert["series"][0]["data"]
        series.append({"name": "新增预警", "data": alert_data})
    return {"dates": dates, "series": series}


__all__ = [
    "create_board",
    "create_widget",
    "delete_board",
    "delete_widget",
    "ensure_default_board",
    "get_board",
    "home_overview",
    "home_trend",
    "list_boards",
    "list_templates",
    "save_layout",
    "serialize_board",
    "serialize_widget",
    "update_board",
    "update_widget",
]
