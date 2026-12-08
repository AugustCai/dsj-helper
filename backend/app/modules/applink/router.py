"""外部系统跳转 HTTP 路由。

原则（用户已确认）：**只做跳转，不带任何参数**；地址由管理员在后台自行配置（内网地址不集中维护）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.permissions import CurrentUser, require_action, require_page, require_any_page
from app.db.session import get_db
from app.modules.applink import service
from app.modules.applink.schemas import AppLinkIn, AppLinkOut, AppLinkUpdateIn

router = APIRouter()


@router.get("/app-links", response_model=list[AppLinkOut])
def list_app_links(
    mount: str | None = Query(default=None, description="nav/resource/task"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_any_page("app.home", "proj.list")),
) -> list[dict]:
    # 顶栏「应用」下拉与专项/资源页的"相关系统"入口都会调这个接口：
    # 任意具备应用导航或专项页面权限即可读（前端顶栏请求是 silent 的，无权限不弹错）
    return service.list_links(db, user, mount=mount)


@router.post("/app-links", response_model=AppLinkOut, status_code=201)
def create_app_link(
    data: AppLinkIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("app.manage")),
) -> dict:
    link = service.create_link(db, data.model_dump(), user)
    db.commit()
    return service.serialize(link)


@router.put("/app-links/{link_id}", response_model=AppLinkOut)
def update_app_link(
    link_id: int,
    data: AppLinkUpdateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("app.manage")),
) -> dict:
    link = service.update_link(db, link_id, data.model_dump(exclude_unset=True))
    db.commit()
    return service.serialize(link)


@router.delete("/app-links/{link_id}")
def delete_app_link(
    link_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_action("app.manage")),
) -> dict:
    service.delete_link(db, link_id)
    db.commit()
    return {"ok": True}
