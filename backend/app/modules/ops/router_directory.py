"""分类 A/B 角 + 通讯录 HTTP 路由（docs/10 §13.4、docs/17 §7）。

路由顺序：`/directory/on-duty` 是静态子路径，必须定义在 `/directory/{...}` 之前
（本模块暂无 `/directory/{id}`，但保持约定，后续加动态路径不会踩坑）。

**通讯录不提供导出**（docs/17 §7.2：避免通讯录扩散到部门外）——本文件刻意不实现任何
`/directory/export`，前端也不应提供导出入口。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.pagination import parse_page
from app.core.permissions import CurrentUser, require_action, require_page
from app.db.session import get_db
from app.modules.audit.service import record
from app.modules.ops import directory_service

router = APIRouter()

_VIEW = "directory:view"
_OWNER = "category:owner"


def _parse_date(value: str | None, field: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise validation_error(f"{field} 必须是 YYYY-MM-DD 格式：{value}") from exc


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.client.host if request.client else None


# ================================================================== 通讯录（静态路径在前）
@router.get("/directory/on-duty", response_model=dict)
def directory_on_duty(
    date_: str | None = Query(default=None, alias="date", description="日期 YYYY-MM-DD，默认今天"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("ops.directory")),
) -> dict[str, Any]:
    """某日值班人 + 当日休假人 + 冲突提示（日历右侧面板用）。"""
    return directory_service.on_duty_panel(db, _parse_date(date_, "date"))


@router.get("/directory", response_model=dict)
def list_directory(
    keyword: str | None = Query(default=None, description="按姓名 / 手机号 / 用户名搜索"),
    org_id: int | None = Query(default=None),
    on_duty: bool = Query(default=False, description="只看今日值班"),
    on_leave: bool = Query(default=False, description="只看今日休假"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    sort: str = Query(default="display_name"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("ops.directory")),
) -> dict[str, Any]:
    """部门通讯录：**全员可见、含手机号、分页 + 搜索、禁用账号不返回**、**不提供导出**。"""
    return directory_service.directory(
        db,
        parse_page(page, page_size, sort),
        keyword=keyword,
        org_id=org_id,
        on_duty_only=on_duty,
        on_leave_only=on_leave,
    )


# ================================================================== 分类 A/B 角
@router.get("/categories/owners", response_model=dict)
def list_category_owners(
    only_incomplete: bool = Query(default=False, description="只看未配置完整的分类"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("ops.directory")),
) -> dict[str, Any]:
    """全部分类的 A/B 角（管理页表格）。**静态路径必须在 `/categories/{category_id}/...` 之前定义。**"""
    items = directory_service.categories_with_owners(db, only_incomplete=only_incomplete)
    return {"items": items, "total": len(items), "incomplete": sum(1 for i in items if not i["complete"])}


@router.get("/categories/{category_id}/owners", response_model=dict)
def get_category_owners(
    category_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_page("ops.directory")),
) -> dict[str, Any]:
    """分类 A/B 角 `{category_id, category_name, a, b, complete, issue}`。"""
    return directory_service.owner_snapshot(db, category_id)


@router.put("/categories/{category_id}/owners", response_model=dict)
def set_category_owners(
    category_id: int,
    request: Request,
    data: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("ops.directory.owner")),
) -> dict[str, Any]:
    """设置 A/B 角 `{a_user_id, b_user_id}`（也可用 `{a: id, b: id}`）。

    **校验：两人必填、不能同一人、账号均启用**；不满足 → 422 `CATEGORY_OWNER_INVALID`。
    """
    body = data or {}
    a_user_id = body.get("a_user_id", body.get("a"))
    b_user_id = body.get("b_user_id", body.get("b"))
    before = directory_service.owner_snapshot(db, category_id)
    after = directory_service.set_owners(
        db, category_id, a_user_id=a_user_id, b_user_id=b_user_id, operator=user
    )
    record(
        db,
        user=user,
        action="category.set_owners",
        target_type="resource_category",
        target_id=category_id,
        before=before,
        after=after,
        ip=_client_ip(request),
        method=request.method,
        path=request.url.path,
    )
    db.commit()
    return after


__all__ = ["router"]
