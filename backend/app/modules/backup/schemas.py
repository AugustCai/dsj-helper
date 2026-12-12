"""备份接口的入参/出参模型。

⚠️ 编辑类入参一律 `extra="forbid"`（项目强制约定，见 AGENTS.md）：
Pydantic 默认 `extra="ignore"` 会把后端不认识的字段**静默丢弃**，
接口照样 200、界面提示"保存成功"，但实际没改 —— 本项目因此连踩三次。
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class BackupCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=255, description="备注，如'升级到 1.0.16 前'")


class BackupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    filename: str
    status: str
    size_bytes: int | None = None
    duration_ms: int | None = None
    error_msg: str | None = None
    triggered_by: int | None = None
    trigger_source: str
    note: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime | None = None


class BackupListOut(BaseModel):
    items: list[BackupOut]
    total: int
    page: int
    page_size: int


class ScheduleOut(BaseModel):
    enabled: bool
    freq: str
    freq_label: str
    time: str
    dow: int
    dom: int
    keep: int
    catchup_hours: int
    cron_label: str
    # 由后端 `config_service.next_run_at()` 计算，**前端不自己算**
    next_run_at: datetime | None = None
    max_dom: int = 28


class ScheduleUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    freq: str | None = Field(default=None, description="daily / weekly / monthly")
    time: str | None = Field(default=None, description="HH:MM，北京时间")
    dow: int | None = Field(default=None, ge=0, le=6, description="每周几（0=周一 … 6=周日）")
    dom: int | None = Field(default=None, ge=1, le=28, description="每月几号，上限 28 避免 2 月不触发")
    keep: int | None = Field(default=None, ge=1, le=100, description="保留份数")
    catchup_hours: int | None = Field(default=None, ge=1, le=168, description="错过后仍补跑的小时数")

    @field_validator("freq")
    @classmethod
    def _freq_ok(cls, v: str | None) -> str | None:
        if v is not None and v not in ("daily", "weekly", "monthly"):
            raise ValueError("freq 必须是 daily / weekly / monthly")
        return v

    @field_validator("time")
    @classmethod
    def _time_ok(cls, v: str | None) -> str | None:
        if v is None:
            return v
        import re

        if not re.match(r"^([01]\d|2[0-3]):([0-5]\d)$", v.strip()):
            raise ValueError("time 必须是 HH:MM（00:00–23:59）")
        return v.strip()


class BackupMetaOut(BaseModel):
    disk_total_bytes: int
    disk_free_bytes: int
    counts: dict[str, int]
    keep: int
    last_success: dict | None = None
    next_scheduled_at: datetime | None = None
