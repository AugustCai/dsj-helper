"""资源台账/分类/标签 Pydantic 模型。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.resource.models import (
    COUNT_STRATEGIES,
    OBJECT_TYPES,
    OWNER_ROLES,
    RESOURCE_LEVELS,
    TIME_COLUMN_KINDS,
    UPDATE_MODES,
)


# ------------------------------------------------------------------ category
class CategoryOut(BaseModel):
    id: int
    code: str = "domain"
    name: str
    parent_id: int | None = None
    parent_name: str | None = None
    sort: int = 0
    description: str | None = None
    resource_count: int = 0
    children: list["CategoryOut"] = Field(default_factory=list)


class CategoryCreateIn(BaseModel):
    # 字段名不匹配要 422，不能静默忽略（v1.12）
    model_config = ConfigDict(extra="forbid")

    code: str = Field(default="domain", max_length=32)
    name: str = Field(min_length=1, max_length=64)
    parent_id: int | None = None
    sort: int = 0
    description: str | None = Field(default=None, max_length=255)


class CategoryUpdateIn(BaseModel):
    # 字段名不匹配要 422，不能静默忽略（v1.12）
    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=64)
    parent_id: int | None = None
    sort: int | None = None
    description: str | None = Field(default=None, max_length=255)


# ------------------------------------------------------------------ tag
class TagOut(BaseModel):
    id: int
    name: str
    color: str | None = None
    resource_count: int = 0


class TagCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    color: str | None = Field(default=None, max_length=16)


class TagUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=32)
    color: str | None = Field(default=None, max_length=16)


# ------------------------------------------------------------------ owner
class OwnerIn(BaseModel):
    user_id: int = Field(gt=0)
    role: str = "primary"

    @field_validator("role")
    @classmethod
    def _check_role(cls, v: str) -> str:
        if v not in OWNER_ROLES:
            raise ValueError("role 仅支持 primary/secondary")
        return v


class OwnerOut(BaseModel):
    user_id: int
    username: str | None = None
    display_name: str | None = None
    role: str = "primary"


# ------------------------------------------------------------------ resource
def _check_enum(v: str | None, allowed: tuple[str, ...], label: str) -> str | None:
    if v is None:
        return v
    if v not in allowed:
        raise ValueError(f"{label} 仅支持：{', '.join(allowed)}")
    return v


class ResourceCreateIn(BaseModel):
    ds_id: int = Field(gt=0)
    schema_name: str | None = Field(default=None, max_length=128)
    object_name: str = Field(min_length=1, max_length=255)
    display_name: str | None = Field(default=None, max_length=255)
    object_type: str = "TABLE"
    update_mode: str = "A"
    resource_level: str = "important"
    category_id: int | None = None
    time_column: str | None = Field(default=None, max_length=128)
    time_column_kind: str | None = None
    count_strategy: str = "auto"
    inspect_interval_sec: int = Field(default=3600, ge=60, le=86400 * 7)
    timeout_sec: int = Field(default=10, ge=1, le=300)
    maintenance_window: list[dict[str, Any]] | None = None
    alert_rule_template_id: int | None = None
    enabled: bool = True
    description: str | None = Field(default=None, max_length=512)
    owners: list[OwnerIn] = Field(default_factory=list)
    tag_ids: list[int] = Field(default_factory=list)

    @field_validator("object_type")
    @classmethod
    def _v_type(cls, v: str) -> str:
        return _check_enum(v, OBJECT_TYPES, "object_type") or "TABLE"

    @field_validator("update_mode")
    @classmethod
    def _v_mode(cls, v: str) -> str:
        return _check_enum(v, UPDATE_MODES, "update_mode") or "A"

    @field_validator("resource_level")
    @classmethod
    def _v_level(cls, v: str) -> str:
        return _check_enum(v, RESOURCE_LEVELS, "resource_level") or "important"

    @field_validator("count_strategy")
    @classmethod
    def _v_count(cls, v: str) -> str:
        return _check_enum(v, COUNT_STRATEGIES, "count_strategy") or "auto"

    @field_validator("time_column_kind")
    @classmethod
    def _v_kind(cls, v: str | None) -> str | None:
        return _check_enum(v, TIME_COLUMN_KINDS, "time_column_kind")


class ResourceUpdateIn(BaseModel):
    ds_id: int | None = Field(default=None, gt=0)
    schema_name: str | None = Field(default=None, max_length=128)
    object_name: str | None = Field(default=None, min_length=1, max_length=255)
    display_name: str | None = Field(default=None, max_length=255)
    object_type: str | None = None
    update_mode: str | None = None
    resource_level: str | None = None
    category_id: int | None = None
    time_column: str | None = Field(default=None, max_length=128)
    time_column_kind: str | None = None
    count_strategy: str | None = None
    inspect_interval_sec: int | None = Field(default=None, ge=60, le=86400 * 7)
    timeout_sec: int | None = Field(default=None, ge=1, le=300)
    maintenance_window: list[dict[str, Any]] | None = None
    alert_rule_template_id: int | None = None
    enabled: bool | None = None
    description: str | None = Field(default=None, max_length=512)
    owners: list[OwnerIn] | None = None
    tag_ids: list[int] | None = None
    version: int | None = Field(default=None, description="乐观锁：与当前版本不一致返回 409 VERSION_CONFLICT")

    @field_validator("object_type")
    @classmethod
    def _v_type(cls, v: str | None) -> str | None:
        return _check_enum(v, OBJECT_TYPES, "object_type")

    @field_validator("update_mode")
    @classmethod
    def _v_mode(cls, v: str | None) -> str | None:
        return _check_enum(v, UPDATE_MODES, "update_mode")

    @field_validator("resource_level")
    @classmethod
    def _v_level(cls, v: str | None) -> str | None:
        return _check_enum(v, RESOURCE_LEVELS, "resource_level")

    @field_validator("count_strategy")
    @classmethod
    def _v_count(cls, v: str | None) -> str | None:
        return _check_enum(v, COUNT_STRATEGIES, "count_strategy")

    @field_validator("time_column_kind")
    @classmethod
    def _v_kind(cls, v: str | None) -> str | None:
        return _check_enum(v, TIME_COLUMN_KINDS, "time_column_kind")


class ResourceOut(BaseModel):
    id: int
    ds_id: int
    ds_name: str | None = None
    ds_type: str | None = None
    schema_name: str | None = None
    object_name: str
    display_name: str | None = None
    object_type: str = "TABLE"
    update_mode: str = "A"
    update_mode_label: str | None = None
    resource_level: str = "important"
    resource_level_label: str | None = None
    category_id: int | None = None
    category_name: str | None = None
    time_column: str | None = None
    time_column_kind: str | None = None
    count_strategy: str = "auto"
    inspect_interval_sec: int = 3600
    timeout_sec: int = 10
    maintenance_window: list[dict] | None = None
    alert_rule_template_id: int | None = None
    # 最新状态（backend-2 维护）
    state: str = "unknown"
    last_update_time: str | None = None
    last_check_time: str | None = None
    last_check_duration_ms: int | None = None
    # 展示字段（daily metric 可选导入）
    today_delta: int | None = None
    row_count: int | None = None
    row_count_exact: bool | None = None
    # 台账属性
    enabled: bool = True
    description: str | None = None
    version: int = 0
    owners: list[OwnerOut] = Field(default_factory=list)
    owner_name: str | None = None
    tags: list[TagOut] = Field(default_factory=list)
    project_ids: list[int] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class BatchResourceIn(BaseModel):
    action: str = Field(description="enable / disable / set_owner / set_category")
    ids: list[int] = Field(default_factory=list)
    owner_ids: list[int] = Field(default_factory=list, description="set_owner：新的主责人列表（第一个为主）")
    category_id: int | None = Field(default=None, description="set_category")


class BatchResourceOut(BaseModel):
    success: int = 0
    failed: int = 0
    errors: list[dict[str, Any]] = Field(default_factory=list)


class ImportErrorItem(BaseModel):
    row: int
    error: str


class ImportResultOut(BaseModel):
    success: int = 0
    failed: int = 0
    errors: list[ImportErrorItem] = Field(default_factory=list)


class CheckNowOut(BaseModel):
    ok: bool = True
    message: str = ""
    job_id: int | None = None
    state: str | None = None
    raw: dict[str, Any] | None = None


CategoryOut.model_rebuild()
