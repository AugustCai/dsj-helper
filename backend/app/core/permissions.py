"""权限与数据范围（RBAC + Data Scope）。

角色：admin(ALL) / leader(TEAM) / operator(SELF)
- 功能权限：role -> permission（种子化，见 app/db/seed.py）
- 数据范围：在 repository 层通过 `apply_resource_scope` / `apply_task_scope` 注入
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from app.core.errors import forbidden, unauthorized
from app.core.security import decode_token
from app.db.session import get_db

SCOPE_SELF = "SELF"
SCOPE_TEAM = "TEAM"
SCOPE_ALL = "ALL"


@dataclass
class CurrentUser:
    id: int
    username: str
    display_name: str
    org_id: int | None
    is_admin: bool
    roles: list[str]
    permissions: set[str] = field(default_factory=set)
    data_scope: str = SCOPE_SELF
    team_user_ids: list[int] | None = None  # leader: 本组及子组成员 id（懒加载）

    def has(self, perm: str) -> bool:
        return self.is_admin or "*" in self.permissions or perm in self.permissions

    def all_permissions(self) -> set[str]:
        return {"*"} if self.is_admin else set(self.permissions)


_bearer = HTTPBearer(auto_error=False)


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> CurrentUser:
    if credentials is None or not credentials.credentials:
        raise unauthorized()
    payload = decode_token(credentials.credentials, expected_type="access")
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise unauthorized() from exc
    user = _load_user(db, user_id)
    if user is None:
        raise unauthorized("用户不存在或已禁用")
    request.state.current_user = user
    return user


def _load_user(db: Session, user_id: int) -> CurrentUser | None:
    from app.modules.user.models import SysRole, SysUser, SysUserRole, SysRolePermission  # 延迟导入避免循环

    user = db.get(SysUser, user_id)
    if user is None or user.status != 1:
        return None
    rows = db.execute(
        select(SysRole.code, SysRole.data_scope)
        .join(SysUserRole, SysUserRole.role_id == SysRole.id)
        .where(SysUserRole.user_id == user_id)
    ).all()
    roles = [r[0] for r in rows]
    scopes = [r[1] for r in rows]
    perms = set(
        db.execute(
            select(SysRolePermission.permission_id)
            .join(SysUserRole, SysUserRole.role_id == SysRolePermission.role_id)
            .where(SysUserRole.user_id == user_id)
        ).scalars().all()
    )
    from app.modules.user.models import SysPermission

    perm_codes: set[str] = set()
    if perms:
        perm_codes = set(
            db.execute(select(SysPermission.code).where(SysPermission.id.in_(perms))).scalars().all()
        )
    scope = SCOPE_ALL if user.is_admin else (SCOPE_TEAM if SCOPE_TEAM in scopes else SCOPE_SELF)
    return CurrentUser(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        org_id=user.org_id,
        is_admin=bool(user.is_admin),
        roles=roles,
        permissions=perm_codes,
        data_scope=scope,
    )


def require_perm(*perms: str):
    """依赖：要求拥有其中任意一个权限点。"""

    def _dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if not any(user.has(p) for p in perms):
            raise forbidden(f"缺少权限：{'/'.join(perms)}")
        return user

    return _dep


def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not user.is_admin:
        raise forbidden("仅管理员可操作")
    return user


# ---------------------------------------------------------------- 数据范围
def team_user_ids(db: Session, user: CurrentUser) -> list[int]:
    """TEAM 范围：本组及子孙组成员 id（含自己）。ALL 范围返回 None 表示不过滤。"""
    if user.id is None:
        return []
    if user.is_admin or user.data_scope == SCOPE_ALL:
        return None  # type: ignore[return-value]
    ids: set[int] = {user.id}
    if user.data_scope == SCOPE_TEAM and user.org_id is not None:
        from app.modules.user.models import SysOrganization, SysUser

        orgs = db.execute(select(SysOrganization.id, SysOrganization.parent_id)).all()
        children: dict[int, list[int]] = {}
        for oid, pid in orgs:
            children.setdefault(pid, []).append(oid)
        stack = [user.org_id]
        reachable: set[int] = set()
        while stack:
            oid = stack.pop()
            if oid in reachable:
                continue
            reachable.add(oid)
            stack.extend(children.get(oid, []))
        ids.update(
            db.execute(select(SysUser.id).where(SysUser.org_id.in_(list(reachable) | {user.org_id}))).scalars().all()
        )
    return list(ids)


def resource_scope_clause(db: Session, user: CurrentUser):
    """返回 (资源可见 SQL 子查询 or None)。None 表示可见全部。

    可见性：本人负责的资源 ∪ 参与的专项内资源。
    """
    from app.modules.project.models import ProjectMember, ProjectResource
    from app.modules.resource.models import Resource, ResourceOwner

    scope_ids = team_user_ids(db, user)
    if scope_ids is None:
        return None
    owned = select(ResourceOwner.resource_id).where(ResourceOwner.user_id.in_(scope_ids))
    project_ids = select(ProjectMember.project_id).where(ProjectMember.user_id.in_(scope_ids))
    in_project = select(ProjectResource.resource_id).where(ProjectResource.project_id.in_(project_ids))
    return or_(Resource.id.in_(owned), Resource.id.in_(in_project))


def visible_resource_ids_subquery(db: Session, user: CurrentUser):
    """资源可见范围子查询（select(Resource.id)）；返回 None 表示不过滤。"""
    from app.modules.resource.models import Resource

    clause = resource_scope_clause(db, user)
    if clause is None:
        return None
    return select(Resource.id).where(clause)


def apply_resource_scope(query, db: Session, user: CurrentUser, column=None):
    """给查询追加资源范围过滤。`column` 为用于比对的 resource id 列（默认 Resource.id）。

    用法：
        apply_resource_scope(select(Alert), db, user, Alert.resource_id)
    """
    sub = visible_resource_ids_subquery(db, user)
    if sub is None:
        return query
    if column is not None:
        return query.where(column.in_(sub))
    return query.where(sub)


def combine(*clauses: ColumnElement | None):
    parts = [c for c in clauses if c is not None]
    if not parts:
        return None
    result = parts[0]
    for c in parts[1:]:
        result = result & c
    return result


def expand_perms(user: CurrentUser) -> list[str]:
    return sorted(user.all_permissions())


def perm_list_for(user: CurrentUser) -> Iterable[str]:
    return expand_perms(user)
