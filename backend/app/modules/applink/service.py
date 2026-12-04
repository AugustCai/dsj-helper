"""外部系统跳转业务（列表按角色过滤；写操作仅管理员权限点 applink:manage）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import not_found
from app.core.permissions import CurrentUser
from app.modules.applink.models import AppLink

ROLE_LABELS = {"admin": "管理员", "leader": "组长", "operator": "运维人员"}


def _roles_of(link: AppLink) -> list[str]:
    raw = (link.visible_roles or "").strip()
    if not raw:
        return []
    return [r.strip() for r in raw.split(",") if r.strip()]


def _mounts_of(link: AppLink) -> list[str]:
    return [m.strip() for m in (link.mount_points or "nav").split(",") if m.strip()]


def serialize(link: AppLink) -> dict[str, Any]:
    return {
        "id": link.id,
        "name": link.name,
        "icon": link.icon,
        "url": link.url,
        "open_mode": link.open_mode,
        "description": link.description,
        "visible_roles": _roles_of(link),
        "mount_points": _mounts_of(link),
        "sort": link.sort,
        "enabled": bool(link.enabled),
    }


def can_see(link: AppLink, user: CurrentUser) -> bool:
    roles = _roles_of(link)
    if not roles:
        return True
    if user.is_admin and "admin" in roles:
        return True
    return bool(set(user.roles) & set(roles))


def list_links(db: Session, user: CurrentUser, *, mount: str | None = None) -> list[dict[str, Any]]:
    stmt = select(AppLink).where(AppLink.enabled == 1).order_by(AppLink.sort.asc(), AppLink.id.asc())
    rows = db.execute(stmt).scalars().all()
    out: list[dict[str, Any]] = []
    for link in rows:
        if not can_see(link, user):
            continue
        if mount and mount not in _mounts_of(link):
            continue
        out.append(serialize(link))
    return out


def get_link(db: Session, link_id: int) -> AppLink:
    link = db.get(AppLink, link_id)
    if link is None:
        raise not_found("外部系统")
    return link


def _apply(link: AppLink, data: dict[str, Any]) -> None:
    if "name" in data:
        link.name = data["name"]
    if "icon" in data:
        link.icon = data["icon"]
    if "url" in data:
        link.url = data["url"]
    if "open_mode" in data and data["open_mode"]:
        link.open_mode = data["open_mode"]
    if "description" in data:
        link.description = data["description"]
    if "visible_roles" in data:
        roles = [r for r in (data["visible_roles"] or []) if r in ROLE_LABELS]
        link.visible_roles = ",".join(roles) if roles else None
    if "mount_points" in data and data["mount_points"]:
        link.mount_points = ",".join(data["mount_points"])
    if "sort" in data and data["sort"] is not None:
        link.sort = int(data["sort"])
    if "enabled" in data and data["enabled"] is not None:
        link.enabled = 1 if data["enabled"] else 0


def create_link(db: Session, data: dict[str, Any], user: CurrentUser) -> AppLink:
    link = AppLink(created_by=user.id, sort=0, enabled=1, open_mode="new_tab", mount_points="nav")
    _apply(link, data)
    db.add(link)
    db.flush()
    return link


def update_link(db: Session, link_id: int, data: dict[str, Any]) -> AppLink:
    link = get_link(db, link_id)
    _apply(link, data)
    db.flush()
    return link


def delete_link(db: Session, link_id: int) -> None:
    link = get_link(db, link_id)
    db.delete(link)
    db.flush()
