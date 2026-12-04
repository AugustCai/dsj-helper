"""审计与系统配置 的 Pydantic 模型。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class AuditLogOut(BaseModel):
    id: int
    user_id: int | None = None
    username: str | None = None
    ip: str | None = None
    method: str | None = None
    path: str | None = None
    action: str
    target_type: str | None = None
    target_id: str | None = None
    before: Any = None
    after: Any = None
    extra: Any = None
    result: str = "success"
    created_at: str | None = None


class PreferencesOut(BaseModel):
    """全局偏好（system_config，key 前缀 `pref.`）。"""

    brand_name: str = "运维支撑平台"
    logo_url: str = ""
    timezone: str = "Asia/Shanghai"
    retain_snapshot_days: int = 90
    retain_job_days: int = 30
    retain_audit_days: int = 365
    retain_notify_days: int = 90
    default_page_size: int = 20
    resources_page_size: int = 50


class PreferencesIn(BaseModel):
    brand_name: str | None = Field(default=None, max_length=64)
    logo_url: str | None = Field(default=None, max_length=512)
    timezone: str | None = Field(default=None, max_length=64)
    retain_snapshot_days: int | None = Field(default=None, ge=1, le=3650)
    retain_job_days: int | None = Field(default=None, ge=1, le=3650)
    retain_audit_days: int | None = Field(default=None, ge=1, le=3650)
    retain_notify_days: int | None = Field(default=None, ge=1, le=3650)
    default_page_size: int | None = Field(default=None, ge=1, le=200)
    resources_page_size: int | None = Field(default=None, ge=1, le=200)


class ConfigItemOut(BaseModel):
    key: str
    value: Any = None
    description: str | None = None
    updated_at: str | None = None
