"""专项请求/响应模型（docs/10 §5、docs/20 §9.1/§9.2）。

字段口径（docs/20 §3.1）：
- `duration_type`：`ongoing`（长期，`end_at` 必须为空）/ `fixed`（有期限，`end_at` 必填）。
  两者的交叉校验**不在 pydantic 里做**（PATCH 时只传了 `end_at` 一个字段也要校验，
  需要 DB 里的现有值参与判定），统一放 `service._normalize_duration()`，错误码 `DURATION_MISMATCH`。
- `status` 只允许人工指定 `active / archived`；`expired` 是**派生态**，传进来一律 422。
"""
from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DurationType = Literal["ongoing", "fixed"]
LeaderPolicy = Literal["supervise", "assist"]
MemberRole = Literal["owner", "manager", "member", "viewer"]
MemberStatus = Literal["active", "pending", "left"]


# ---------------------------------------------------------------------- 专项
class ProjectCreateIn(BaseModel):
    code: str | None = Field(default=None, max_length=32, description="留空自动生成")
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    owner_id: int | None = Field(default=None, gt=0, description="留空为当前用户")
    status: str | None = Field(default=None, description="active/archived（expired 由日期派生，不接受）")
    start_at: date | None = None
    end_at: date | None = Field(default=None, description="duration_type=fixed 时必填")
    duration_type: DurationType = Field(default="ongoing", description="ongoing 长期 / fixed 有期限")
    leader_policy: LeaderPolicy = Field(default="supervise", description="supervise 只读监督 / assist 可传文档")
    member_invite: bool | None = Field(default=True, description="成员是否可拉人（默认 true）")
    templates_json: dict[str, Any] | None = None
    member_ids: list[int] = Field(default_factory=list)


class ProjectUpdateIn(BaseModel):
    # 字段名不匹配要 422，不能静默忽略（v1.12，与 user 模块同口径）
    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    owner_id: int | None = Field(default=None, gt=0)
    # 只允许人工置 active/archived；expired 是派生态 → 422（见 service._assert_user_status）
    status: str | None = None
    start_at: date | None = None
    # ⚠️ 注意：`end_at=None` 与"未传该字段"必须区分（长期专项要能清空结束日期），
    #    因此 service 一律用 `model_dump(exclude_unset=True)` 判断字段是否出现。
    end_at: date | None = None
    duration_type: DurationType | None = None
    leader_policy: LeaderPolicy | None = None
    member_invite: bool | None = None
    templates_json: dict[str, Any] | None = None


class ProjectOut(BaseModel):
    id: int
    code: str
    name: str
    description: str | None = None
    owner_id: int
    owner_name: str | None = None
    status: str = "active"
    # 实际状态（按日期派生，见 Project.derive_status）；`status` 是 DB 值，两者一般相同
    effective_status: str = "active"
    duration_type: str = "ongoing"
    leader_policy: str = "supervise"
    member_invite: bool = True
    archived_at: str | None = None
    archived_by: int | None = None
    archive_note: str | None = None
    start_at: date | None = None
    end_at: date | None = None
    days_left: int | None = None
    resource_count: int = 0
    member_count: int = 0
    pending_member_count: int = 0
    my_capabilities: list[str] = Field(default_factory=list)
    templates_json: dict[str, Any] | None = None
    created_at: str | None = None
    updated_at: str | None = None


class ArchiveIn(BaseModel):
    note: str | None = Field(default=None, max_length=255, description="归档原因（组长归档必填 ≥5 字）")


class RenewIn(BaseModel):
    end_at: date = Field(description="新结束日期，必须 > 今天")


# ---------------------------------------------------------------------- 成员（docs/20 §9.2）
class MemberAddIn(BaseModel):
    user_ids: list[int] = Field(min_length=1)
    role: MemberRole = Field(default="member", description="owner/manager/member/viewer")
    # 保留兼容字段：老前端不传 role 时会带 `role='member'`，语义未变
    note: str | None = Field(default=None, max_length=128)


class MemberUpdateIn(BaseModel):
    role: MemberRole | None = None
    status: MemberStatus | None = None
    note: str | None = Field(default=None, max_length=128)


class MemberOut(BaseModel):
    user_id: int
    username: str | None = None
    display_name: str | None = None
    role: str = "member"
    status: str = "active"
    joined_at: str | None = None
    invited_by: int | None = None
    invited_by_name: str | None = None
    left_at: str | None = None
    note: str | None = None


class MemberCapabilitiesOut(BaseModel):
    project_id: int
    role: str | None = None  # owner/manager/member/viewer；非成员（管理员/组长）为 None
    member_status: str | None = None  # active/pending/left；非成员为 None
    is_admin: bool = False
    is_leader: bool = False
    leader_policy: str = "supervise"
    capabilities: list[str] = Field(default_factory=list)


class ResourceIdsIn(BaseModel):
    resource_ids: list[int] = Field(min_length=1)
