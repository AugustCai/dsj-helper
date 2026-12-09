"""用户/角色/组织/认证 的 Pydantic 入参出参。"""
from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

PASSWORD_RULE_MSG = "密码至少 8 位，且必须同时包含字母和数字"
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,63}$")


def validate_password_strength(raw: str) -> str:
    """密码策略（docs/09 §4）：长度 ≥ 8，含字母 + 数字。"""
    if len(raw or "") < 8 or not re.search(r"[A-Za-z]", raw) or not re.search(r"\d", raw):
        raise ValueError(PASSWORD_RULE_MSG)
    return raw


# ------------------------------------------------------------------ auth
class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    remember: bool = False
    # 图形验证码：失败 >= CAPTCHA_TRIGGER_FAILS 次后必填（docs/09 §登录）
    captcha_id: str | None = Field(default=None, max_length=64)
    captcha: str | None = Field(default=None, max_length=16)


class CaptchaOut(BaseModel):
    captcha_id: str
    image: str = Field(description="SVG data URI，可直接作为 <img src>")
    expires_in: int = Field(description="有效期（秒）")


class RefreshIn(BaseModel):
    refresh_token: str | None = Field(default=None, description="未使用 HttpOnly Cookie 时由前端传入")


class LogoutIn(BaseModel):
    refresh_token: str | None = None


class ChangePasswordIn(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _check(cls, v: str) -> str:
        return validate_password_strength(v)


class MeOut(BaseModel):
    id: int
    username: str
    display_name: str
    email: str | None = None
    phone: str | None = None
    org_id: int | None = None
    org_name: str | None = None
    is_admin: bool = False
    roles: list[str] = Field(default_factory=list)
    role_names: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    data_scope: str = "SELF"
    must_change_password: bool = False
    last_login_at: str | None = None
    #: 是否是**任意专项**的 active 成员/负责人。
    #: 前端路由守卫用它放行 `/project/:id`（专项详情页）：成员身份本身就是"能进专项"的凭据，
    #: 不该要求管理员额外给角色勾 `proj.detail`（详见 `project/access.py` 的说明）。
    is_project_member: bool = False


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    must_change_password: bool = False
    user: MeOut | None = None


# ------------------------------------------------------------------ user
class UserOrgBrief(BaseModel):
    id: int
    name: str


class UserBase(BaseModel):
    display_name: str = Field(min_length=1, max_length=64)
    email: str | None = Field(default=None, max_length=128)
    phone: str | None = Field(default=None, max_length=32)
    org_id: int | None = None
    remark: str | None = Field(default=None, max_length=255)


class UserCreateIn(UserBase):
    # 同 UserUpdateIn：字段名不匹配要 422，不能静默忽略（v1.12）
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=64)
    password: str | None = Field(default=None, max_length=128, description="留空则自动生成随机密码并返回一次")
    role_codes: list[str] = Field(default_factory=lambda: ["operator"])
    is_admin: bool = False
    status: int = 1
    must_change_password: bool = True

    @field_validator("username")
    @classmethod
    def _check_username(cls, v: str) -> str:
        if not _USERNAME_RE.match(v):
            raise ValueError("用户名需以字母开头，3~64 位，仅允许字母/数字/下划线/点/连字符")
        return v

    @field_validator("password")
    @classmethod
    def _check_password(cls, v: str | None) -> str | None:
        if v:
            return validate_password_strength(v)
        return v

    @field_validator("status")
    @classmethod
    def _check_status(cls, v: int) -> int:
        if v not in (0, 1):
            raise ValueError("status 仅支持 0/1")
        return v


class PermissionCodesIn(BaseModel):
    """角色权限点整体覆盖入参。"""

    permission_codes: list[str] = Field(default_factory=list)


class ResetPasswordIn(BaseModel):
    """管理员重置密码入参。"""

    password: str = Field(min_length=8, max_length=128)

    @field_validator("password")
    @classmethod
    def _check_password(cls, v: str) -> str:
        return validate_password_strength(v)


class UserUpdateIn(BaseModel):
    """更新用户。

    ⚠️ **`extra="forbid"` 是强制约定（v1.12）**：Pydantic 默认 `ignore`，字段名写错/后端不支持的字段
    会被**静默丢弃**，接口照样回 200，前端提示"保存成功"但实际没改。
    本项目已因此踩过两次：`role_ids`（应为 role_codes）、`enabled`（应为 status）。
    宁可 422 报错让人当场发现，也不要静默不生效。
    新增可编辑字段时必须同步这里与前端，否则请求会被拒。
    """

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    email: str | None = Field(default=None, max_length=128)
    phone: str | None = Field(default=None, max_length=32)
    org_id: int | None = None
    remark: str | None = Field(default=None, max_length=255)
    role_codes: list[str] | None = None
    # 兼容字段：前端历史版本提交的是角色 **id 列表**（role_ids）。
    # 收到时由 service 换成 code —— 否则"改了角色却保存成功"且实际没变（真实踩到）。
    role_ids: list[int] | None = None
    is_admin: bool | None = None
    status: int | None = None
    password: str | None = Field(default=None, max_length=128, description="管理员重置密码（留空不变）")

    @field_validator("password")
    @classmethod
    def _check_password(cls, v: str | None) -> str | None:
        if v:
            return validate_password_strength(v)
        return v

    @field_validator("status")
    @classmethod
    def _check_status(cls, v: int | None) -> int | None:
        if v is not None and v not in (0, 1):
            raise ValueError("status 仅支持 0/1")
        return v


class UserOut(BaseModel):
    id: int
    username: str
    display_name: str
    email: str | None = None
    phone: str | None = None
    org_id: int | None = None
    org_name: str | None = None
    is_admin: bool = False
    status: int = 1
    roles: list[dict] = Field(default_factory=list)  # [{id, code, name}]
    last_login_at: str | None = None
    must_change_password: bool = False
    remark: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class UserOptionOut(BaseModel):
    id: int
    display_name: str
    username: str
    org_id: int | None = None


class UserCreatedOut(UserOut):
    initial_password: str | None = None


class HandoverIn(BaseModel):
    to_user_id: int = Field(gt=0)
    resources: bool = True
    tasks: bool = True
    projects: bool = True


class HandoverOut(BaseModel):
    resource_count: int = 0
    project_count: int = 0
    task_count: int = 0
    skipped: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------ role
class RoleOut(BaseModel):
    id: int
    code: str
    name: str
    data_scope: str
    is_builtin: bool
    description: str | None = None
    sort: int = 0
    permission_codes: list[str] = Field(default_factory=list)
    # 绑定该角色的用户数（前端「角色与权限 → 角色」列表右侧的「N 人」）
    user_count: int = 0


class RoleCreateIn(BaseModel):
    """新建自定义角色（内置 admin/leader/operator 由种子维护，不走此接口）。"""

    code: str = Field(min_length=2, max_length=32)
    name: str = Field(min_length=1, max_length=64)
    data_scope: str = "SELF"
    description: str | None = Field(default=None, max_length=255)
    permission_codes: list[str] | None = None
    sort: int = 100

    @field_validator("code")
    @classmethod
    def _check_code(cls, v: str) -> str:
        import re

        code = v.strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,31}", code):
            raise ValueError("标识仅支持小写字母开头，含小写字母/数字/下划线，长度 2-32")
        if code in ("admin", "leader", "operator"):
            raise ValueError("admin/leader/operator 为内置角色标识，请换一个")
        return code

    @field_validator("data_scope")
    @classmethod
    def _check_scope(cls, v: str) -> str:
        if v not in ("SELF", "TEAM", "ALL"):
            raise ValueError("data_scope 仅支持 SELF/TEAM/ALL")
        return v


class RoleUpdateIn(BaseModel):
    # 同 UserUpdateIn：字段名不匹配要 422（v1.12）
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=255)
    data_scope: str | None = None
    permission_codes: list[str] | None = None

    @field_validator("data_scope")
    @classmethod
    def _check_scope(cls, v: str | None) -> str | None:
        if v is not None and v not in ("SELF", "TEAM", "ALL"):
            raise ValueError("data_scope 仅支持 SELF/TEAM/ALL")
        return v


class PermissionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int | None = None
    code: str
    name: str
    module: str
    description: str | None = None
    # 权限矩阵分组标题（前端按此分组渲染，AGENTS.md §4.1：前端不得硬编码权限目录）
    group: str = "其他"


# ------------------------------------------------------------------ org
class OrgOptionOut(BaseModel):
    id: int
    name: str
    parent_id: int | None = None
    user_count: int = 0


class OrgOut(BaseModel):
    id: int
    name: str
    parent_id: int | None = None
    leader_id: int | None = None
    leader_name: str | None = None
    sort: int = 0
    description: str | None = None
    user_count: int = 0
    children: list["OrgOut"] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class OrgCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    parent_id: int | None = None
    leader_id: int | None = None
    sort: int = 0
    description: str | None = Field(default=None, max_length=255)


class OrgUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    parent_id: int | None = None
    leader_id: int | None = None
    sort: int | None = None
    description: str | None = Field(default=None, max_length=255)


OrgOut.model_rebuild()
