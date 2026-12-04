"""组织 / 用户 / 角色 / 权限 / 刷新令牌 ORM。

表（docs/04 §2）：
- sys_organization  组织（树）
- sys_user          用户
- sys_role          角色（admin/leader/operator，data_scope = ALL/TEAM/SELF）
- sys_permission    权限点（代码常量，见 permissions_def.py）
- sys_role_permission / sys_user_role   关联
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


class SysRolePermission(Base):
    __tablename__ = "sys_role_permission"
    __table_args__ = (Index("idx_sys_rp_role", "role_id"),)

    role_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="角色 id")
    permission_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="权限点 id")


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
