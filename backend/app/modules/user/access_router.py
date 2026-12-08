"""导航与权限配置接口（三层权限模型的 HTTP 层）。

- `GET  /nav/menu`                      当前用户可见菜单树（侧栏唯一数据源，登录即可）
- `GET  /access/catalog`                菜单/页面/操作全量目录（权限配置页左侧树与中间表格）
- `GET  /access/menus`                  菜单树（含停用项，管理视图）
- `POST /access/menus` / `PUT /access/menus/{menu_key}` / `DELETE /access/menus/{menu_key}`  菜单维护（access:menu_manage）
- `PUT  /access/pages/{page_key}/menu`  把页面挂到某个菜单（access:catalog_manage）
- `GET  /access/preview`                以某个角色的视角渲染菜单树（access:preview）
- `GET  /access/roles/{role_id}/permissions` / `PUT ...`  角色授权（读取 role:manage，保存 role:manage）
- `POST /access/sync`                   代码 → 库 同步（仅管理员）：新页面/操作上线后立即生效

**权限改动立即生效**：`CurrentUser` 每次都从库里实时读取权限码，不做缓存。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.errors import forbidden
from app.core.permissions import CurrentUser, get_current_user, require_action
from app.db.session import get_db
from app.modules.audit.service import record
from app.modules.user import access_service

router = APIRouter()


# ====================================================================== 导航
@router.get("/nav/menu")
def nav_menu(
    preview_role_id: int | None = Query(default=None, description="仅 access:preview 用户可用"),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """侧栏菜单树（按当前用户权限实时过滤）。

    前端 `stores/menu.ts` 拉这个接口渲染侧栏；**不再使用前端硬编码的 menuTree**。
    """
    from app.core.config import settings

    preview = None
    if preview_role_id is not None:
        if not current.has_action("sys.perm.preview"):
            raise forbidden("缺少权限：角色预览", {"required_actions": ["sys.perm.preview"]})
        preview = preview_role_id
    return {
        "items": access_service.build_nav(db, current, preview_role_id=preview),
        "strict": bool(getattr(settings, "ACCESS_STRICT", True)),
    }


# ====================================================================== 目录（权限配置页）
@router.get("/access/catalog")
def access_catalog(
    include_deprecated: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.perm.grant")),
) -> dict[str, Any]:
    """菜单 + 页面 + 操作 全量目录（含每个码的 id / 中文名 / 类型）。"""
    data = access_service.list_catalog(db, include_deprecated=include_deprecated)
    data["stats"] = access_service.catalog_stats(db)
    return data


@router.get("/access/status")
def access_status(
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """轻量状态：本用户是否可维护权限 + 是否已同步（前端「权限配置」入口显隐用）。"""
    from app.core.config import settings

    stats = access_service.catalog_stats(db)
    return {
        "strict": bool(getattr(settings, "ACCESS_STRICT", True)),
        "can_manage_grant": current.has_action("sys.perm.grant"),
        "can_manage_menu": current.has_action("sys.perm.menu_edit"),
        "can_manage_catalog": current.has_action("sys.perm.catalog_edit"),
        "can_preview": current.has_action("sys.perm.preview"),
        "stats": stats,
    }


@router.get("/access/menus")
def list_menus(
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.perm.menu_edit")),
) -> list[dict[str, Any]]:
    return access_service.list_catalog(db)["menus"]


class MenuIn(BaseModel):
    menu_key: str = Field(min_length=2, max_length=64)
    title: str = Field(min_length=1, max_length=64)
    parent_menu_key: str | None = None
    page_key: str | None = None
    icon: str | None = Field(default=None, max_length=32)
    sort: int = 0
    is_group: bool = False
    status: int = 1


class MenuUpdateIn(BaseModel):
    title: str | None = Field(default=None, max_length=64)
    parent_menu_key: str | None = None
    page_key: str | None = None
    icon: str | None = Field(default=None, max_length=32)
    sort: int | None = None
    status: int | None = None


@router.post("/access/menus", status_code=201)
def create_menu(
    payload: MenuIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.perm.menu_edit")),
) -> dict[str, Any]:
    data = payload.model_dump()
    data.pop("source", None)
    row = access_service.upsert_menu(db, data, is_new=True)
    db.commit()
    record(db, user=current, action="access.menu.create", target_type="menu", target_id=row.menu_key, after=data)
    return {"menu_key": row.menu_key, "title": row.title, "perm_code": row.perm_code}


@router.put("/access/menus/{menu_key}")
def update_menu(
    menu_key: str,
    payload: MenuUpdateIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.perm.menu_edit")),
) -> dict[str, Any]:
    data = payload.model_dump(exclude_unset=True)
    data["menu_key"] = menu_key
    row = access_service.upsert_menu(db, data, is_new=False)
    db.commit()
    record(db, user=current, action="access.menu.update", target_type="menu", target_id=menu_key, after=data)
    return {"menu_key": row.menu_key, "title": row.title, "perm_code": row.perm_code}


@router.delete("/access/menus/{menu_key}")
def delete_menu(
    menu_key: str,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.perm.menu_edit")),
) -> dict[str, Any]:
    access_service.delete_menu(db, menu_key)
    db.commit()
    record(db, user=current, action="access.menu.delete", target_type="menu", target_id=menu_key)
    return {"ok": True}


class AssignMenuIn(BaseModel):
    menu_key: str | None = Field(default=None, description="null=不挂到侧栏（详情页）")


@router.put("/access/pages/{page_key}/menu")
def assign_page_menu(
    page_key: str,
    payload: AssignMenuIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.perm.catalog_edit")),
) -> dict[str, Any]:
    access_service.assign_page_menu(db, page_key, payload.menu_key)
    db.commit()
    record(db, user=current, action="access.page.assign_menu", target_type="page", target_id=page_key,
           after={"menu_key": payload.menu_key})
    return {"ok": True, "page_key": page_key, "menu_key": payload.menu_key}


@router.get("/access/preview")
def preview_nav(
    role_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.perm.preview")),
) -> dict[str, Any]:
    """以某角色的视角渲染菜单树（权限配置页「预览」）。"""
    return {
        "items": access_service.build_nav(db, current, preview_role_id=role_id),
        "permission_codes": sorted(access_service._role_codes(db, role_id)),
    }


# ====================================================================== 角色授权
@router.get("/access/roles/{role_id}/permissions")
def get_role_permissions(
    role_id: int,
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.perm.grant")),
) -> dict[str, Any]:
    """角色已授权的权限码（权限配置页回显）。"""
    codes = sorted(access_service._role_codes(db, role_id))
    from app.modules.user.permission_def import ACTION_KEYS_BY_CODE

    groups: dict[str, list[str]] = {"menu": [], "page": [], "action": []}
    from app.modules.user.permission_def import PERMISSION_DEF_BY_CODE

    for code in codes:
        defn = PERMISSION_DEF_BY_CODE.get(code)
        kind = defn.perm_type if defn else ("menu" if code.startswith("menu:") else "action")
        groups.setdefault(kind, []).append(code)
    return {"role_id": role_id, "permission_codes": codes, "by_type": groups, "action_keys": ACTION_KEYS_BY_CODE}


class PermissionCodesIn(BaseModel):
    permission_codes: list[str] = Field(default_factory=list)


@router.put("/access/roles/{role_id}/permissions")
def set_role_permissions(
    role_id: int,
    payload: PermissionCodesIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.perm.grant")),
) -> dict[str, Any]:
    """整体覆盖角色授权（Q2 级联 + Q4 防锁死）。

    返回 `auto_checked`（自动补上的页面/菜单码）与 `removed`（被级联移除的下级码），
    前端据此 toast「已自动勾选所属页面 …」。
    """
    before = {"permission_codes": sorted(access_service._role_codes(db, role_id))}
    result = access_service.set_role_permissions(db, role_id, payload.permission_codes)
    db.commit()
    record(
        db,
        user=current,
        action="access.role.permissions",
        target_type="role",
        target_id=str(role_id),
        before=before,
        after={"permission_codes": result["permission_codes"]},
    )
    db.commit()
    return result


# ====================================================================== 代码 → 库 同步
@router.post("/access/sync")
def sync_access(
    dry_run: bool = Query(default=False),
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.perm.catalog_edit")),
) -> dict[str, Any]:
    """把代码里新增的权限码/页面/操作/菜单补进库（只增不删）。仅 access:catalog_manage 可执行。"""
    from app.modules.user.access_service import sync_catalog, sync_permission_codes

    if dry_run:
        from app.modules.user.permission_def import ACTIONS, DEFAULT_NAV, PAGES, PERMISSION_CODES_DEF
        from app.modules.user.models import SysAction, SysMenu, SysPage, SysPermission
        from sqlalchemy import select

        db_codes = {c for c in db.execute(select(SysPermission.code)).scalars().all()}
        db_menus = {m for m in db.execute(select(SysMenu.menu_key)).scalars().all()}
        db_pages = {p for p in db.execute(select(SysPage.page_key)).scalars().all()}
        db_actions = {a for a in db.execute(select(SysAction.action_key)).scalars().all()}
        return {
            "dry_run": True,
            "new_perm_codes": sorted({p.code for p in PERMISSION_CODES_DEF} - db_codes),
            "new_menus": sorted({m.key for m in DEFAULT_NAV} - db_menus),
            "new_pages": sorted({p.key for p in PAGES} - db_pages),
            "new_actions": sorted({a.key for a in ACTIONS} - db_actions),
        }
    stats = sync_permission_codes(db)
    catalog = sync_catalog(db)
    db.commit()
    record(db, user=current, action="access.sync", target_type="system", target_id="access", after={**stats, **catalog})
    db.commit()
    return {"dry_run": False, "permission_codes": stats, "catalog": catalog}
