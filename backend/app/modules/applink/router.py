"""外部系统跳转 HTTP 路由。

原则（用户已确认）：**只做跳转，不带任何参数**；地址由管理员在后台自行配置（内网地址不集中维护）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.permissions import CurrentUser, get_current_user, require_perm
from app.db.session import get_db
from app.modules.applink import service
from app.modules.applink.schemas import AppLinkIn, AppLinkOut, AppLinkUpdateIn

router = APIRouter()


@router.get("/app-links", response_model=list[AppLinkOut])
def list_app_links(
    mount: str | None = Query(default=None, description="nav/resource/task"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> list[dict]:
    return service.list_links(db, user, mount=mount)


@router.post("/app-links", response_model=AppLinkOut, status_code=201)
def create_app_link(
    data: AppLinkIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("applink:manage")),
) -> dict:
    link = service.create_link(db, data.model_dump(), user)
    db.commit()
    return service.serialize(link)


@router.put("/app-links/{link_id}", response_model=AppLinkOut)
def update_app_link(
    link_id: int,
    data: AppLinkUpdateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("applink:manage")),
) -> dict:
    link = service.update_link(db, link_id, data.model_dump(exclude_unset=True))
    db.commit()
    return service.serialize(link)


@router.delete("/app-links/{link_id}")
def delete_app_link(
    link_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_perm("applink:manage")),
) -> dict:
    service.delete_link(db, link_id)
    db.commit()
    return {"ok": True}
