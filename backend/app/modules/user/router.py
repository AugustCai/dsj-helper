"""认证 / 用户 / 角色 / 组织 / 权限点 HTTP 接口（docs/10 §2）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.errors import unauthorized
from app.core.config import settings
from app.core.security import hash_password
from app.core.pagination import make_page, parse_page
from app.core.timeutil import now_utc
from app.core.permissions import CurrentUser, get_current_user, require_action, require_page
from app.db.session import get_db
from app.modules.audit.service import record
from app.modules.user import service
from app.modules.user.models import SysUser
from app.modules.user.schemas import (
    CaptchaOut,
    PermissionCodesIn,
    ResetPasswordIn,
    ChangePasswordIn,
    LoginIn,
    LogoutIn,
    MeOut,
    OrgCreateIn,
    OrgOut,
    OrgUpdateIn,
    PermissionOut,
    RefreshIn,
    RoleCreateIn,
    RoleOut,
    RoleUpdateIn,
    TokenOut,
    UserCreateIn,
    UserCreatedOut,
    UserOptionOut,
    UserOut,
    UserUpdateIn,
    HandoverIn,
    HandoverOut,
)

router = APIRouter()


def _client_ip(request: Request) -> str | None:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return request.client.host if request.client else None


async def _read_json(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - 空 body / 非 JSON 一律视为空
        return {}
    return body if isinstance(body, dict) else {}


# ====================================================================== auth
@router.get("/auth/captcha", response_model=CaptchaOut, tags=["auth"])
def auth_captcha() -> dict:
    """发放图形验证码（登录页拉取）。

    免鉴权：登录前没有 token。返回 SVG data URI，前端直接作为 <img src> 渲染，
    无需再发一次图片请求。验证码 3 分钟过期，且校验一次即失效。
    """
    from app.core import captcha as captcha_core

    issued = captcha_core.issue()
    return {
        "captcha_id": issued.captcha_id,
        "image": captcha_core.to_data_uri(issued.svg),
        "expires_in": settings.CAPTCHA_TTL_SECONDS,
    }


@router.post("/auth/login", response_model=TokenOut, tags=["auth"])
def login(payload: LoginIn, request: Request, db: Session = Depends(get_db)):
    result = service.login(
        db,
        payload.username,
        payload.password,
        user_agent=request.headers.get("user-agent"),
        ip=_client_ip(request),
        captcha_id=payload.captcha_id,
        captcha=payload.captcha,
    )
    record(
        db,
        user={"id": result["user"]["id"], "username": result["user"]["username"]},
        action="auth.login",
        target_type="user",
        target_id=str(result["user"]["id"]),
        ip=_client_ip(request),
        method="POST",
        path="/api/v1/auth/login",
    )
    return result


@router.post("/auth/refresh", response_model=TokenOut)
async def refresh_token(request: Request, payload: RefreshIn | None = None, db: Session = Depends(get_db)):
    token = (payload.refresh_token if payload else None) or request.cookies.get("refresh_token")
    if not token:
        token = (await _read_json(request)).get("refresh_token")
    if not token:
        raise unauthorized("缺少刷新令牌")
    return service.refresh(db, token)


@router.post("/auth/logout")
async def logout(request: Request, payload: LogoutIn | None = None, db: Session = Depends(get_db)):
    token = (payload.refresh_token if payload else None) or request.cookies.get("refresh_token")
    if not token:
        token = (await _read_json(request)).get("refresh_token")
    revoked = service.revoke_refresh_token(db, token)
    return {"ok": True, "revoked": revoked}


@router.get("/auth/me", response_model=MeOut)
def me(db: Session = Depends(get_db), current: CurrentUser = Depends(get_current_user)):
    user = db.get(SysUser, current.id)
    if user is None:
        raise unauthorized()
    return service.build_me(db, user)


@router.post("/auth/password")
def change_password(payload: ChangePasswordIn, db: Session = Depends(get_db), current: CurrentUser = Depends(get_current_user)):
    user = db.get(SysUser, current.id)
    if user is None:
        raise unauthorized()
    service.change_password(db, user, payload.old_password, payload.new_password)
    record(
        db,
        user=current,
        action="auth.password",
        target_type="user",
        target_id=str(current.id),
    )
    return {"ok": True, "message": "密码已修改，请重新登录"}


# ====================================================================== users
@router.get("/users")
def list_users(
    keyword: str | None = None,
    org_id: int | None = None,
    role_code: str | None = None,
    status: int | None = None,
    include_descendants: bool = False,
    page: int = 1,
    page_size: int = 20,
    sort: str = "id",
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_action("sys.user.manage")),
):
    params = parse_page(page, page_size, sort)
    items, total = service.list_users(
        db,
        keyword=keyword,
        org_id=org_id,
        role_code=role_code,
        status=status,
        include_descendants=include_descendants,
        page=params.page,
        page_size=params.page_size,
        sort=params.sort,
    )
    return make_page(items, total, params)


@router.get("/users/options", response_model=list[UserOptionOut])
def user_options(
    keyword: str | None = None,
    org_id: int | None = None,
    limit: int = 200,
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(get_current_user),
):
    return service.list_user_options(db, keyword=keyword, org_id=org_id, limit=limit)


@router.post("/users", response_model=UserCreatedOut, status_code=201)
def create_user(payload: UserCreateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.user.manage"))):
    user, initial_password = service.create_user(db, payload)
    db.commit()
    db.refresh(user)
    out = service.serialize_user(db, user)
    out["initial_password"] = initial_password
    record(db, user=current, action="user.create", target_type="user", target_id=str(user.id), after={"username": user.username})
    return out


@router.get("/users/{user_id}", response_model=UserOut)
def get_user(user_id: int, db: Session = Depends(get_db), _: CurrentUser = Depends(require_action("sys.user.manage"))):
    return service.serialize_user(db, service.get_user_or_404(db, user_id))


@router.put("/users/{user_id}", response_model=UserOut)
def update_user(user_id: int, payload: UserUpdateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.user.manage"))):
    before = service.serialize_user(db, service.get_user_or_404(db, user_id))
    user = service.update_user(db, user_id, payload, operator_id=current.id)
    db.commit()
    db.refresh(user)
    after = service.serialize_user(db, user)
    record(db, user=current, action="user.update", target_type="user", target_id=str(user_id), before=before, after=after)
    return after


@router.post("/users/{user_id}/reset-password")
def reset_password(
    user_id: int,
    payload: ResetPasswordIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.user.manage")),
):
    """管理员重置他人密码（不要求旧密码；重置后吊销令牌，需用新密码重新登录）。"""
    user = service.get_user_or_404(db, user_id)
    user.password_hash = hash_password(payload.password)
    user.must_change_password = True
    user.password_changed_at = now_utc()
    service.bump_token_version(user)
    service.revoke_all_for_user(db, user.id)
    db.commit()
    record(db, user=current, action="user.reset_password", target_type="user", target_id=str(user_id), after={"reset": True})
    return {"ok": True, "user_id": user_id}


@router.post("/users/{user_id}/force-logout")
def force_logout(
    user_id: int,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.user.manage")),
):
    """强制指定用户下线：令牌版本 +1 并吊销刷新令牌，该用户下次请求需重新登录。"""
    from app.core.errors import validation_error

    if user_id == current.id:
        raise validation_error("不能对当前登录账号执行强制下线，请使用退出登录")
    service.force_logout(db, user_id)
    db.commit()
    record(db, user=current, action="user.force_logout", target_type="user", target_id=str(user_id))
    return {"ok": True, "user_id": user_id}


@router.delete("/users/{user_id}")
def delete_user(user_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.user.manage"))):
    before = service.serialize_user(db, service.get_user_or_404(db, user_id))
    service.delete_user(db, user_id, operator_id=current.id)
    db.commit()
    record(db, user=current, action="user.delete", target_type="user", target_id=str(user_id), before=before)
    return {"ok": True}


@router.post("/users/{user_id}/handover", response_model=HandoverOut)
def handover(user_id: int, payload: HandoverIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.user.manage"))):
    result = service.handover(
        db, user_id, payload.to_user_id, resources=payload.resources, tasks=payload.tasks, projects=payload.projects
    )
    db.commit()
    record(
        db,
        user=current,
        action="user.handover",
        target_type="user",
        target_id=str(user_id),
        extra={"to_user_id": payload.to_user_id, **result},
    )
    return result


# ====================================================================== roles
@router.get("/roles", response_model=list[RoleOut])
def list_roles(db: Session = Depends(get_db), _: CurrentUser = Depends(require_action("sys.role.manage"))):
    return service.list_roles(db)


@router.get("/roles/permissions", response_model=list[PermissionOut])
def list_permissions(db: Session = Depends(get_db), _: CurrentUser = Depends(require_action("sys.role.manage"))):
    return service.list_permissions(db)


@router.post("/roles", response_model=RoleOut, status_code=201)
def create_role(payload: RoleCreateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.role.manage"))):
    """新建自定义角色（前端「角色与权限 → 新建」）。"""
    result = service.create_role(
        db,
        code=payload.code,
        name=payload.name.strip(),
        data_scope=payload.data_scope,
        description=payload.description,
        permission_codes=payload.permission_codes,
        sort=payload.sort,
    )
    db.commit()
    record(db, user=current, action="role.create", target_type="role", target_id=str(result["id"]), after=result)
    return result


@router.get("/roles/{role_id}/permissions")
def get_role_permissions(role_id: int, db: Session = Depends(get_db), _: CurrentUser = Depends(require_action("sys.role.manage"))):
    """角色已分配的权限点 code 列表（前端权限矩阵回显用）。"""
    from sqlalchemy import select as _select

    from app.modules.user.models import SysPermission, SysRolePermission

    rows = db.execute(
        _select(SysPermission.code)
        .join(SysRolePermission, SysRolePermission.permission_id == SysPermission.id)
        .where(SysRolePermission.role_id == role_id)
    ).scalars().all()
    return {"role_id": role_id, "permission_codes": list(rows)}


@router.put("/roles/{role_id}/permissions")
def set_role_permissions(
    role_id: int,
    payload: PermissionCodesIn,
    db: Session = Depends(get_db),
    current: CurrentUser = Depends(require_action("sys.role.manage")),
):
    """整体覆盖角色权限点（**与 `PUT /access/roles/{id}/permissions` 等价**）。

    两者都走 `access_service.set_role_permissions`：勾操作自动补「页面码 + 菜单码」、
    取消页面/菜单级联清理下级、并带「最后一个权限管理员不可剥夺」守卫。
    保留本接口只为兼容旧调用方；**新代码请用 `/access/roles/{id}/permissions`**，
    它的返回体额外带 `auto_checked` / `removed` 便于提示。

    响应在 `RoleOut` 之外追加 `auto_checked` / `removed` 两个字段（旧客户端会忽略）。
    """
    from app.modules.user import access_service
    from app.modules.user.models import SysRole

    before = {"permission_codes": sorted(access_service._role_codes(db, role_id))}
    cascade = access_service.set_role_permissions(db, role_id, payload.permission_codes)
    db.commit()
    record(
        db,
        user=current,
        action="role.permissions",
        target_type="role",
        target_id=str(role_id),
        before=before,
        after={"permission_codes": cascade["permission_codes"]},
    )
    db.commit()
    out = service.serialize_role(db, db.get(SysRole, role_id))
    out["auto_checked"] = cascade["auto_checked"]
    out["removed"] = cascade["removed"]
    if cascade.get("warning"):
        out["warning"] = cascade["warning"]
    return out


@router.put("/roles/{role_id}", response_model=RoleOut)
def update_role(role_id: int, payload: RoleUpdateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.role.manage"))):
    from app.modules.user.models import SysRole

    role = db.get(SysRole, role_id)
    before = service.serialize_role(db, role) if role is not None else None
    result = service.update_role(
        db,
        role_id,
        name=payload.name,
        description=payload.description,
        data_scope=payload.data_scope,
        permission_codes=payload.permission_codes,
    )
    db.commit()
    record(db, user=current, action="role.update", target_type="role", target_id=str(role_id), before=before, after=result)
    return result


@router.delete("/roles/{role_id}", status_code=204)
def delete_role(role_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.role.manage"))):
    """删除自定义角色（内置角色 / 仍有用户绑定 → 409）。"""
    from app.modules.user.models import SysRole

    role = db.get(SysRole, role_id)
    before = service.serialize_role(db, role) if role is not None else None
    service.delete_role(db, role_id)
    db.commit()
    record(db, user=current, action="role.delete", target_type="role", target_id=str(role_id), before=before)
    return None


@router.get("/roles/{role_id}", response_model=RoleOut)
def get_role(role_id: int, db: Session = Depends(get_db), _: CurrentUser = Depends(require_action("sys.role.manage"))):
    from app.core.errors import not_found
    from app.modules.user.models import SysRole

    role = db.get(SysRole, role_id)
    if role is None:
        raise not_found("角色")
    return service.serialize_role(db, role)


# ====================================================================== orgs
@router.get("/orgs", response_model=dict)
def orgs(tree: bool = True, db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    """组织树（GET /orgs?tree=true）；登录即可获取，供用户选择/组树展示。"""
    if tree:
        return {"items": service.org_tree(db)}
    return {"items": service.org_flat(db)}


@router.post("/orgs", response_model=OrgOut, status_code=201)
def create_org(payload: OrgCreateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.user.manage"))):
    org = service.create_org(
        db,
        name=payload.name,
        parent_id=payload.parent_id,
        leader_id=payload.leader_id,
        sort=payload.sort,
        description=payload.description,
    )
    db.commit()
    db.refresh(org)
    record(db, user=current, action="org.create", target_type="org", target_id=str(org.id), after={"name": org.name})
    return _org_out(db, org)


@router.put("/orgs/{org_id}", response_model=OrgOut)
def update_org(org_id: int, payload: OrgUpdateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.user.manage"))):
    data = payload.model_dump(exclude_unset=True)
    org = service.update_org(
        db,
        org_id,
        name=data.get("name"),
        parent_id=data.get("parent_id"),
        leader_id=data.get("leader_id"),
        sort=data.get("sort"),
        description=data.get("description"),
    )
    db.commit()
    db.refresh(org)
    record(db, user=current, action="org.update", target_type="org", target_id=str(org_id), after=data)
    return _org_out(db, org)


@router.delete("/orgs/{org_id}")
def delete_org(org_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_action("sys.user.manage"))):
    service.delete_org(db, org_id)
    db.commit()
    record(db, user=current, action="org.delete", target_type="org", target_id=str(org_id))
    return {"ok": True}


def _org_out(db: Session, org) -> dict:
    from app.core.timeutil import as_iso
    from app.modules.user.models import SysOrganization, SysUser

    leader = db.get(SysUser, org.leader_id) if org.leader_id else None
    return {
        "id": org.id,
        "name": org.name,
        "parent_id": org.parent_id,
        "leader_id": org.leader_id,
        "leader_name": leader.display_name if leader else None,
        "sort": org.sort,
        "description": org.description,
        "user_count": 0,
        "children": [],
        "created_at": as_iso(org.created_at),
        "updated_at": as_iso(org.updated_at),
    }
