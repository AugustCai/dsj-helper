"""权限与数据范围（RBAC + Data Scope）。

角色：admin(ALL) / leader(TEAM) / operator(SELF)
- 功能权限：role -> permission（种子化，见 app/db/seed.py）；权限码分三层，
  见 `app/modules/user/permission_def.py`：**菜单码** `menu:<menu_key>`、
  **页面码** `menu:<page_key>`、**操作码** `<module>:<verb>`。
- 数据范围：在 repository 层通过 `apply_resource_scope` / `apply_task_scope` 注入
- 接口鉴权统一入口：
    * `require_page("task.list")`  —— 页面级（列表/详情 GET、导航数据）
    * `require_action("task.detail.confirm")` —— 操作级（按钮背后的写接口）
    * `require_any_page("a", "b")` —— 多页面共用的字典接口
  **不要再写 `require_perm("某个读码")`**：读码语义已统一到页面码。
- 操作权限**只管"这个角色能不能做这个动作"**；"这个人能不能对这张单做"仍由业务层
  （如 `task/flow.py` 的 `_may_confirm`）判定 —— 双闸门，见 docs 方案 §3。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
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
    # ---- 三层权限视图（`_load_user` 一次性装载）----
    menu_codes: set[str] = field(default_factory=set)    # menu:menu.task ...
    page_codes: set[str] = field(default_factory=set)    # menu:task.list ...
    action_codes: set[str] = field(default_factory=set)  # task:create ...
    # 令牌版本（来自 sys_user.token_version，鉴权时与 JWT 的 `tv` 声明比对）
    token_version: int = 0

    def has(self, perm: str) -> bool:
        """是否拥有权限码（管理员恒真）。

        **别名只在"角色一个菜单/页面新码都没有"时才参与判定**（即真正未迁移的老库角色）。
        一旦该角色持有任意新码，说明它已在三层模型下被授权过，此时**严格按新码判定**。

        ⚠️ 为什么必须这样（v1.12 踩坑）：别名原本是双向无条件回退，导致
        **「取消某个菜单权限」根本不生效** —— 例如取消 `menu:task.template` 后，
        角色仍持有老码 `task:edit`，`aliases_of()` 又把它放行，于是侧栏照样显示「任务模板」，
        点进去却 403（菜单与接口口径打架）。别名是升级过渡手段，不该覆盖管理员的显式取舍。
        """
        if self.is_admin or "*" in self.permissions:
            return True
        if perm in self.permissions:
            return True
        # 只要持有任意"新码"（menu:* 前缀），就认为已迁移 → 不做别名回退
        if self._has_new_model_codes():
            return False
        from app.modules.user.permission_def import _REVERSE_ALIASES, aliases_of

        for alias in aliases_of(perm):  # 正向：请求新码 → 命中老授权
            if alias and alias in self.permissions:
                return True
        for legacy in _REVERSE_ALIASES.get(perm, ()):  # 反向：请求老码 → 命中新授权
            if legacy in self.permissions:
                return True
        return False

    def _has_new_model_codes(self) -> bool:
        """角色是否已经在新三层模型下被授权过（持有任意 `menu:*` 码）。"""
        cache = getattr(self, "_new_model", None)
        if cache is None:
            cache = any(str(p).startswith("menu:") for p in self.permissions)
            object.__setattr__(self, "_new_model", cache)
        return cache

    def has_page(self, page_key: str) -> bool:
        """页面访问权。

        - 无页面码的页面（工作台/个人中心）→ 人人可进；
        - **Tab 页**（第 17 轮：系统设置下的通知配置 / AI 配置 / 系统偏好）→ 跟随宿主页面，
          这不是"人人可进"，见 `PageDef.is_tab` 的说明。
        """
        if self.is_admin:
            return True
        from app.modules.user.permission_def import PAGE_BY_KEY, PAGE_TAB_OF

        page = PAGE_BY_KEY.get(page_key)
        if page is None:
            return False
        if page.is_tab:
            host = PAGE_TAB_OF.get(page_key)
            return self.has_page(host) if host else False
        if not page.page_code:  # 无码页面
            return True
        return self.has(page.page_code)

    def has_action(self, action_key: str) -> bool:
        """操作权限（角色级）。业务资格请另判，不要用它替代 `_may_confirm` 之类。"""
        if self.is_admin:
            return True
        from app.modules.user.permission_def import ACTION_BY_KEY

        action = ACTION_BY_KEY.get(action_key)
        if action is None:
            return False
        return self.has(action.code)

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
    # 版本更新：旧版本签发的令牌一律失效，强制重新登录
    if str(payload.get("ver") or "") != settings.APP_VERSION:
        raise unauthorized("系统已更新，请重新登录")
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise unauthorized() from exc
    user = _load_user(db, user_id)
    if user is None:
        raise unauthorized("用户不存在或已禁用")
    # 强制下线：管理员 +1 token_version 后，旧令牌的 tv 与库中不一致
    if int(payload.get("tv") or 0) != int(user.token_version or 0):
        raise unauthorized("您已被强制下线，请重新登录")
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
        token_version=int(user.token_version or 0),
        **_split_codes(perm_codes),
    )


def _split_codes(codes: set[str]) -> dict[str, set[str]]:
    """把权限码拆成 菜单 / 页面 / 操作 三组（页面码与菜单码都是 `menu:` 前缀，靠定义区分）。"""
    from app.modules.user.permission_def import (
        ACTION_BY_KEY,
        DEFAULT_NAV,
        PAGES,
        menu_code,
    )

    menu_keys = {menu_code(m.key) for m in DEFAULT_NAV}
    page_keys = {p.page_code for p in PAGES if p.page_code}
    action_codes = {a.code for a in ACTION_BY_KEY.values()}
    menu_codes: set[str] = set()
    page_codes: set[str] = set()
    acts: set[str] = set()
    for code in codes:
        if code in page_keys:
            page_codes.add(code)
        elif code in menu_keys:
            menu_codes.add(code)
        elif code in action_codes:
            acts.add(code)
        elif code.startswith("menu:"):
            # 既不是定义里的页面码也不是菜单码：当作菜单码（管理员自建菜单位于 sys_menu 表里）
            menu_codes.add(code)
        else:
            acts.add(code)
    return {"menu_codes": menu_codes, "page_codes": page_codes, "action_codes": acts}


# ---------------------------------------------------------------- 接口鉴权依赖
def _strict() -> bool:
    from app.core.config import settings

    return bool(getattr(settings, "ACCESS_STRICT", True))


def require_perm(*perms: str):
    """**兼容旧代码**：要求拥有其中任意一个权限码（按 `CurrentUser.has`，含老码别名）。

    新代码请用 `require_page` / `require_action`；本函数保留给无法立刻改写的调用点。
    """

    def _dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if not _strict():
            return user
        if not any(user.has(p) for p in perms):
            raise forbidden(f"缺少权限：{'/'.join(perms)}", {"required_perms": list(perms)})
        return user

    return _dep


def require_page(page_key: str):
    """页面访问权限（列表/详情 GET 等"看这个页面"的接口用它）。"""

    def _dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if not _strict():
            return user
        from app.modules.user.permission_def import PAGE_BY_KEY

        page = PAGE_BY_KEY.get(page_key)
        if page is None:
            raise forbidden(f"页面 {page_key} 未定义", {"page_key": page_key})
        if not user.has_page(page_key):
            raise forbidden(
                f"无页面访问权限：{page.name}",
                {"page_key": page_key, "required_perms": [page.page_code]},
            )
        return user

    return _dep


def require_any_page(*page_keys: str):
    """多个页面共用的字典接口：任意一个页面有权限即可。"""

    def _dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if not _strict():
            return user
        if not any(user.has_page(k) for k in page_keys):
            raise forbidden("无页面访问权限", {"page_keys": list(page_keys)})
        return user

    return _dep


def require_action(*action_keys: str):
    """操作权限（角色级）。**业务资格（谁能对哪张单做）仍由 service 层判定**。

    `action_key` 可以是操作 key（`task.detail.confirm`）或直接给权限码（`task:confirm`），
    后者用于历史调用点平滑迁移。
    """

    def _dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if not _strict():
            return user
        from app.modules.user.permission_def import ACTION_BY_KEY, ACTION_KEYS_BY_CODE

        ok = False
        for key in action_keys:
            if key in ACTION_BY_KEY:
                ok = ok or user.has_action(key)
            else:  # 直接给了权限码
                ok = ok or user.has(key)
            if ok:
                break
        if not ok:
            names = "/".join(action_keys)
            raise forbidden(f"缺少权限：{names}", {"required_actions": list(action_keys)})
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
            db.execute(select(SysUser.id).where(SysUser.org_id.in_(list(reachable | {user.org_id})))).scalars().all()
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
