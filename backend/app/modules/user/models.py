"""组织 / 用户 / 角色 / 权限 / 刷新令牌 ORM。

表（docs/04 §2）：
- sys_organization  组织（树）
- sys_user          用户
- sys_role          角色（admin/leader/operator，data_scope = ALL/TEAM/SELF）
- sys_permission    权限点（代码常量，见 permissions_def.py）
- sys_role_permission / sys_user_role   关联
- sys_role_permission_revoked            管理员显式撤销的默认授权（seed 不再补回，迁移 0023）
- sys_refresh_token 刷新令牌（支持旋转与吊销）

注意：`app/core/permissions.py` 直接 import 这些类名，**类名不可改**。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.modules.user.pk import PkMixin
from app.core.dbtypes import PK_TYPE

STATUS_ENABLED = 1
STATUS_DISABLED = 0


class SysOrganization(PkMixin, TimestampMixin, Base):
    __tablename__ = "sys_organization"
    __table_args__ = (Index("idx_sys_org_parent", "parent_id"),)

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="组织名称")
    parent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="上级组织")
    leader_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="组长")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="描述")


class SysUser(PkMixin, TimestampMixin, Base):
    __tablename__ = "sys_user"
    __table_args__ = (
        UniqueConstraint("username", name="uk_sys_user_username"),
        Index("idx_sys_user_org", "org_id"),
    )

    username: Mapped[str] = mapped_column(String(64), nullable=False, comment="登录名")
    display_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="显示名")
    email: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="邮箱")
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="手机")
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False, comment="bcrypt 哈希")
    org_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="所属组织")
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否管理员")
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=STATUS_ENABLED, server_default="1", comment="1正常 0禁用")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最后登录(UTC)")
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="密码最后修改(UTC)")
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", comment="首次登录/管理员重置后强制改密"
    )
    # 令牌版本：JWT 里写入 `tv`，鉴权时与库中值比对；强制下线/重置密码/禁用时 +1，
    # 该用户已签发的 access/refresh 令牌立即失效（无需等 7 天过期）。
    token_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="令牌版本（强制下线时 +1）"
    )
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="备注")


class SysRole(PkMixin, TimestampMixin, Base):
    __tablename__ = "sys_role"
    __table_args__ = (UniqueConstraint("code", name="uk_sys_role_code"),)

    code: Mapped[str] = mapped_column(String(32), nullable=False, comment="admin/leader/operator")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="角色名")
    data_scope: Mapped[str] = mapped_column(
        String(16), nullable=False, default="SELF", server_default="SELF", comment="SELF/TEAM/ALL"
    )
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="内置角色不可删")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序")


class SysPermission(PkMixin, Base):
    __tablename__ = "sys_permission"
    __table_args__ = (UniqueConstraint("code", name="uk_sys_permission_code"),)

    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="权限点编码 resource:read ...")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="权限点名称")
    module: Mapped[str] = mapped_column(String(32), nullable=False, comment="所属模块")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")
    # ---- 三层权限（菜单 / 页面 / 操作），见 DSJ_PERMISSION_REDESIGN_PLAN.md ----
    perm_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="action", server_default="action", comment="menu/page/action"
    )
    deprecated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", comment="已下线（保留老授权，界面隐藏）"
    )
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序")


class SysMenu(PkMixin, TimestampMixin, Base):
    """菜单（分组或叶子）。叶子通过 page_key 指向页面。

    **数据来源**：`permission_def.DEFAULT_NAV`（出厂默认树，seed 首次落库）+ 管理员在界面上增删改。
    侧栏一律由本表渲染（前端不再有 menuTree 常量）。
    """

    __tablename__ = "sys_menu"
    __table_args__ = (
        UniqueConstraint("menu_key", name="uk_sys_menu_key"),
        Index("idx_sys_menu_parent", "parent_menu_key"),
    )

    menu_key: Mapped[str] = mapped_column(String(64), nullable=False, comment="如 menu.task / menu.task.list")
    parent_menu_key: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="上级分组；空=顶层")
    title: Mapped[str] = mapped_column(String(64), nullable=False, comment="菜单文字")
    icon: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="Element Plus 图标名")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序")
    is_group: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="1=分组")
    page_key: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="叶子指向的页面")
    perm_code: Mapped[str] = mapped_column(String(64), nullable=False, comment="menu:<menu_key>，冗余便于查询")
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1", comment="1启用 0停用")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="code", server_default="code", comment="code/ui")
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="内置不可删")
    is_dirty: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", comment="管理员改过→seed 不再覆盖"
    )


class SysPage(PkMixin, TimestampMixin, Base):
    """页面：被菜单指向，也是操作的宿主。"""

    __tablename__ = "sys_page"
    __table_args__ = (
        UniqueConstraint("page_key", name="uk_sys_page_key"),
        Index("idx_sys_page_menu", "menu_key"),
    )

    page_key: Mapped[str] = mapped_column(String(64), nullable=False, comment="如 task.list")
    menu_key: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="对应菜单；空=不进侧栏")
    path: Mapped[str] = mapped_column(String(128), nullable=False, comment="前端路由路径，如 /task/list")
    route_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="前端路由名")
    module_key: Mapped[str] = mapped_column(String(32), nullable=False, comment="所属模块")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="页面名称")
    icon: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="图标名")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1", comment="1启用 0停用")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="code", server_default="code", comment="code/ui")
    is_dirty: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="管理员改过")


class SysAction(PkMixin, TimestampMixin, Base):
    """操作：挂在页面上的可配置功能，权限码 = code。"""

    __tablename__ = "sys_action"
    __table_args__ = (
        UniqueConstraint("action_key", name="uk_sys_action_key"),
        Index("idx_sys_action_page", "page_key"),
    )

    action_key: Mapped[str] = mapped_column(String(64), nullable=False, comment="如 task.create")
    page_key: Mapped[str] = mapped_column(String(64), nullable=False, comment="宿主页面")
    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="权限码，如 task:create")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="操作名称")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="code", server_default="code", comment="code/ui")


class SysRolePermission(Base):
    __tablename__ = "sys_role_permission"
    __table_args__ = (Index("idx_sys_rp_role", "role_id"),)

    role_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="角色 id")
    permission_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="权限点 id")


class SysRolePermissionRevoked(Base):
    """管理员显式撤销的内置默认授权（seed 的「墓碑」）。

    背景：`seed_roles()` 每次部署都会把内置角色缺失的 `ROLE_DEFAULT_CODES` 补回去，
    导致管理员在「权限配置」取消掉的默认菜单/页面/操作下次启动又被授予。
    这里按 `(role_id, permission_code)` 记录**经 `set_role_permissions` 显式取消**的码：
    - `seed_roles()` 补齐时跳过墓碑里的码；
    - 管理员重新勾选 → 删除对应墓碑；
    - 新增版本的新权限码不在墓碑里 → 仍会自动下发给内置角色；
    - `seed_roles(reset_role_perms=True)` 会清空墓碑（恢复出厂默认）。
    """

    __tablename__ = "sys_role_permission_revoked"
    __table_args__ = (Index("idx_sys_rpr_role", "role_id"),)

    role_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="角色 id")
    permission_code: Mapped[str] = mapped_column(String(64), primary_key=True, comment="被管理员显式撤销的权限码")


class SysUserRole(Base):
    __tablename__ = "sys_user_role"
    __table_args__ = (Index("idx_sys_ur_user", "user_id"),)

    user_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="用户 id")
    role_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="角色 id")


class SysRefreshToken(PkMixin, Base):
    __tablename__ = "sys_refresh_token"
    __table_args__ = (
        UniqueConstraint("jti", name="uk_sys_refresh_jti"),
        Index("idx_sys_refresh_user", "user_id"),
    )

    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="用户 id")
    jti: Mapped[str] = mapped_column(String(64), nullable=False, comment="令牌唯一标识")
    issued_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="签发时间(UTC)")
    expire_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="过期时间(UTC)")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="吊销时间(UTC)")
    replaced_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="旋转后的新 jti")
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="客户端 UA")
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="客户端 IP")
