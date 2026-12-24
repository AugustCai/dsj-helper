"""看板路由（docs/10 §9）：`/api/v1/boards*`、`/api/v1/home/*`。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.permissions import CurrentUser, get_current_user, require_action, require_any_page, require_page
from app.db.session import get_db
from app.modules.dashboard import datasets, home_view, service
from app.modules.dashboard import task_board as task_board_service
from app.modules.dashboard.registry import list_widget_types

router = APIRouter()

BOARD_PERMS = ("board.mine.layout", "board.mine.create", "board.mine.delete", "board.global.edit")


class BoardCreateIn(BaseModel):
    name: str | None = None
    board_type: str = "personal"
    template_id: int | None = None
    template_key: str | None = Field(default=None, description="内置模板 key：personal_default/project_default/global_tv/alert_ops")
    scope_type: str | None = None
    scope_id: int | None = None
    visibility: str = "private"
    is_default: bool = False


class BoardUpdateIn(BaseModel):
    name: str | None = None
    visibility: str | None = None
    collapse: int | None = None


class LayoutItem(BaseModel):
    id: int | str | None = None
    layout: dict[str, Any] | None = None
    sort: int | None = None
    widget_type: str | None = None
    title: str | None = None
    config: dict[str, Any] | None = None


class LayoutIn(BaseModel):
    widgets: list[LayoutItem] = Field(default_factory=list)


class WidgetCreateIn(BaseModel):
    widget_type: str
    title: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    layout: dict[str, Any] | None = None
    sort: int | None = None
    auto_refresh: int | None = None


class WidgetUpdateIn(BaseModel):
    title: str | None = None
    config: dict[str, Any] | None = None
    layout: dict[str, Any] | None = None
    sort: int | None = None
    auto_refresh: int | None = None


class WidgetQueryIn(BaseModel):
    widget_type: str
    config: dict[str, Any] = Field(default_factory=dict)
    scope: dict[str, Any] | None = Field(default=None, description="参考值，服务端按角色重算")
    time_range: dict[str, Any] | None = None
    no_cache: bool = False


# ====================================================================== 看板
@router.get("/boards")
def list_boards(
    board_type: str | None = None,
    scope_id: int | None = None,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action(*BOARD_PERMS)),
):
    return service.list_boards(db, current, board_type=board_type, scope_id=scope_id)


@router.post("/boards", status_code=201)
def create_board(payload: BoardCreateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action(*BOARD_PERMS))):
    board = service.create_board(
        db,
        current,
        name=payload.name or "未命名看板",
        board_type=payload.board_type,
        template_id=payload.template_id,
        template_key=payload.template_key,
        scope_type=payload.scope_type,
        scope_id=payload.scope_id,
        visibility=payload.visibility,
        is_default=payload.is_default,
    )
    db.commit()
    return service.get_board(db, current, board.id)


@router.get("/boards/widget-types")
def widget_types(_: CurrentUser = Depends(require_any_page("board.mine", "board.project", "board.global"))):
    return list_widget_types()


@router.get("/boards/templates")
def board_templates(
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_any_page("board.mine", "board.project", "board.global")),
):
    return service.list_templates(db, current)


@router.post("/boards/widgets/query")
def query_widget(
    payload: WidgetQueryIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_any_page("board.mine", "board.project", "board.global")),
):
    return datasets.query_widget(
        db,
        current,
        widget_type=payload.widget_type,
        config=payload.config or {},
        time_range=payload.time_range,
        use_cache=not payload.no_cache,
    )


@router.get("/boards/ensure-default")
def ensure_default(db: Session = Depends(get_db), current: CurrentUser = Depends(require_action(*BOARD_PERMS))):
    board = service.ensure_default_board(db, current)
    db.commit()
    return service.get_board(db, current, board.id)


# ====================================================================== 任务看板（docs/24）
# ⚠️ **必须定义在 `/boards/{board_id}` 之前**（AGENTS.md 路由约定）：`/boards/task-board`
# 是静态子路径，放在后面会被当成 board_id 解析 → 422。
@router.get("/boards/task-board")
def task_board(
    scope: str = Query(default="team", pattern="^(team|mine)$", description="team=团队(管理视角) / mine=只看与我有关的"),
    range: str = Query(default="month", description="week / month / quarter / custom（北京时间自然日）"),
    start: str | None = Query(default=None, description="range=custom 时的起始日 YYYY-MM-DD"),
    end: str | None = Query(default=None, description="range=custom 时的结束日 YYYY-MM-DD"),
    category_id: int | None = Query(default=None, description="任务二级分类"),
    project_id: int | None = Query(default=None, description="所属专项"),
    priority: str | None = Query(default=None, description="优先级（支持内部码 P1,P2,P3 或展示名 高,中,低，可逗号分隔）"),
    member_id: int | None = Query(default=None, description="只看某个成员"),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_page("board.task")),
):
    """**任务看板**（管理视角）：一次请求给全「谁在干什么 / 谁超期 / 完成了多少」。

    **口径见 `app/modules/dashboard/task_board.py` 顶部**（C 口径：承办人 / 决策人 / 无主清单）。
    `scope=team` 需要组内或全部数据范围（`can_see_all_tasks`），**不静默降级**——否则组长
    会以为自己看到的就是全组，实际只看到自己。
    """
    return task_board_service.build_task_board(
        db,
        current,
        scope=scope,
        range_key=range,
        start=start,
        end=end,
        category_id=category_id,
        project_id=project_id,
        priority=priority,
        member_id=member_id,
    )


@router.get("/boards/{board_id}")
def get_board(
    board_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_any_page("board.mine", "board.project", "board.global")),
):
    return service.get_board(db, current, board_id)


@router.put("/boards/{board_id}")
def update_board(board_id: int, payload: BoardUpdateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action(*BOARD_PERMS))):
    out = service.update_board(db, current, board_id, name=payload.name, visibility=payload.visibility, collapse=payload.collapse)
    db.commit()
    return out


@router.delete("/boards/{board_id}")
def delete_board(board_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action(*BOARD_PERMS))):
    out = service.delete_board(db, current, board_id)
    db.commit()
    return out


@router.put("/boards/{board_id}/layout")
def save_layout(board_id: int, payload: LayoutIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action(*BOARD_PERMS))):
    out = service.save_layout(db, current, board_id, [item.model_dump() for item in payload.widgets])
    db.commit()
    return out


# ====================================================================== 组件 CRUD
@router.post("/boards/{board_id}/widgets", status_code=201)
def create_widget(board_id: int, payload: WidgetCreateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action(*BOARD_PERMS))):
    widget = service.create_widget(
        db,
        current,
        board_id,
        widget_type=payload.widget_type,
        title=payload.title,
        config=payload.config,
        layout=payload.layout,
        sort=payload.sort,
        auto_refresh=payload.auto_refresh,
    )
    db.commit()
    return service.serialize_widget(widget)


@router.put("/boards/{board_id}/widgets/{widget_id}")
def update_widget(
    board_id: int,
    widget_id: int,
    payload: WidgetUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action(*BOARD_PERMS)),
):
    widget = service.update_widget(
        db,
        current,
        board_id,
        widget_id,
        title=payload.title,
        config=payload.config,
        layout=payload.layout,
        sort=payload.sort,
        auto_refresh=payload.auto_refresh,
    )
    db.commit()
    return service.serialize_widget(widget)


@router.delete("/boards/{board_id}/widgets/{widget_id}")
def delete_widget(board_id: int, widget_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action(*BOARD_PERMS))):
    out = service.delete_widget(db, current, board_id, widget_id)
    db.commit()
    return out


# ====================================================================== 首页
@router.get("/home/overview")
def home_overview(db: Session = Depends(get_db), current: CurrentUser = Depends(get_current_user)):
    return service.home_overview(db, current)


@router.get("/home/board")
def home_board(
    scope: str = Query(default="mine", pattern="^(mine|team)$", description="mine=我的 / team=团队（按角色能力自动降级）"),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(get_current_user),
):
    """工作台聚合（重设计版）：任务主导 KPI + 状态漏斗 + 专项进展 + 预警降权摘要。

    **接口文档见 `app/modules/dashboard/home_view.py` 顶部**（返回结构、口径、降级策略）。
    与 `/home/overview` 的关系：overview 保留（老前端/看板组件在用），本接口是工作台专用，
    一次请求给全；分块失败只降级该块，不整页 500。
    """
    return home_view.home_board(db, current, scope)


@router.get("/home/trend")
def home_trend(days: int = Query(default=30, ge=7, le=180), db: Session = Depends(get_db), current: CurrentUser = Depends(get_current_user)):
    return service.home_trend(db, current, days)


__all__ = ["router"]
