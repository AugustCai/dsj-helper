"""数据源 Pydantic 模型。密码只进不出。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.datasource.models import DS_TYPES


class DatasourceBase(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    type: str = Field(description="mysql/pgsql/doris/libra")
    host: str = Field(min_length=1, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    database_name: str | None = Field(default=None, max_length=128)
    username: str | None = Field(default=None, max_length=128)
    extra_json: dict[str, Any] | None = None
    dialect_json: dict[str, Any] | None = None
    conn_options: dict[str, Any] | None = None
    description: str | None = Field(default=None, max_length=255)
    enabled: bool = True
    # 只读账号：True（默认）→ 巡检/连接测试/探测全部强制只读会话；False → 使用读写会话
    readonly: bool = True

    @field_validator("type")
    @classmethod
    def _check_type(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if v not in DS_TYPES:
            raise ValueError(f"不支持的数据源类型 {v!r}，仅支持：{', '.join(DS_TYPES)}（kafka 为 V2 预留，V1 不开放）")
        return v


class DatasourceCreateIn(DatasourceBase):
    # 字段名不匹配要 422，不能静默忽略（v1.12）
    model_config = ConfigDict(extra="forbid")

    password: str | None = Field(default=None, max_length=512, description="留空则为无密码")


class DatasourceUpdateIn(BaseModel):
    # 字段名不匹配要 422，不能静默忽略（v1.12）
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=64)
    type: str | None = None
    host: str | None = Field(default=None, min_length=1, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    database_name: str | None = Field(default=None, max_length=128)
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=512, description="留空=不修改")
    extra_json: dict[str, Any] | None = None
    dialect_json: dict[str, Any] | None = None
    conn_options: dict[str, Any] | None = None
    description: str | None = Field(default=None, max_length=255)
    enabled: bool | None = None
    readonly: bool | None = None

    @field_validator("type")
    @classmethod
    def _check_type(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip().lower()
        if v not in DS_TYPES:
            raise ValueError(f"不支持的数据源类型 {v!r}，仅支持：{', '.join(DS_TYPES)}")
        return v


class DatasourceTestIn(BaseModel):
    """连接测试：可传未保存配置；传 `id` + 不传 password 时复用已存密码。"""

    id: int | None = None
    type: str | None = None
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    database_name: str | None = Field(default=None, max_length=128)
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=512)
    conn_options: dict[str, Any] | None = None
    readonly: bool | None = None


class DatasourceOut(BaseModel):
    id: int
    name: str
    type: str
    type_label: str | None = None
    host: str
    port: int
    database_name: str | None = None
    username: str | None = None
    has_password: bool = False
    extra_json: dict | None = None
    dialect_json: dict | None = None
    conn_options: dict | None = None
    status: str = "unknown"
    last_check_at: str | None = None
    last_check_msg: str | None = None
    server_version: str | None = None
    pg_dialect: str | None = None
    description: str | None = None
    enabled: bool = True
    readonly: bool = True
    resource_count: int = 0
    created_at: str | None = None
    updated_at: str | None = None


class ConnectionTestOut(BaseModel):
    ok: bool
    latency_ms: int | None = None
    server_version: str | None = None
    message: str = ""
    error_type: str | None = None


class ProbeOut(BaseModel):
    ok: bool
    server_version: str | None = None
    server_version_num: int | None = None
    dialect: str | None = None
    latency_ms: int | None = None
    message: str = ""
    capabilities: dict[str, Any] = Field(default_factory=dict)


class DsObjectOut(BaseModel):
    schema_name: str | None = None
    object_name: str
    object_type: str = "TABLE"
    comment: str | None = None
