"""巡检模块入参/出参 schema（docs/10 §6）。出参时间统一为 `as_iso()` 字符串。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator


class PlanCreate(BaseModel):
    resource_id: int
    name: str | None = Field(default=None, max_length=128)
    cron_expr: str | None = Field(default=None, max_length=64)
    timezone: str = "Asia/Shanghai"
    enabled: bool = True
    params_json: dict[str, Any] | None = None


class PlanUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    cron_expr: str | None = Field(default=None, max_length=64)
    timezone: str | None = None
    enabled: bool | None = None
    params_json: dict[str, Any] | None = None


class PlanOut(BaseModel):
    id: int
    resource_id: int
    resource_name: str | None = None
    name: str
    cron_expr: str
    timezone: str
    enabled: bool
    next_run_at: str | None = None
    last_run_at: str | None = None
    consecutive_fail: int = 0
    last_error_type: str | None = None
    params_json: dict[str, Any] = Field(default_factory=dict)
    created_by: int | None = None
    created_at: str | None = None
    updated_at: str | None = None


class JobOut(BaseModel):
    id: int
    plan_id: int | None = None
    resource_id: int
    ds_id: int | None = None
    resource_name: str | None = None
    trigger_type: str | None = None
    due_at: str | None = None
    status: str
    worker_id: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    error_type: str | None = None
    error_msg: str | None = None
    skip_reason: str | None = None
    attempt: int = 0
    snapshot_id: int | None = None
    created_at: str | None = None


class TimelineItem(BaseModel):
    id: int
    job_id: int | None = None
    resource_id: int
    checked_at: str | None = None
    check_date: str | None = None
    row_count: int | None = None
    row_count_exact: bool | None = None
    max_value: str | None = None
    max_value_kind: str | None = None
    min_value: str | None = None
    changed: bool = False
    delta_rows: int | None = None
    delta_max: int | None = None
    partition_count: int | None = None
    newest_partition: str | None = None
    duration_ms: int | None = None
    error_type: str | None = None
    error_msg: str | None = None


class SeriesOut(BaseModel):
    dates: list[str] = Field(default_factory=list)
    row_count: list[int | None] = Field(default_factory=list)
    delta: list[int | None] = Field(default_factory=list)
    resource_id: int | None = None


class PartitionItem(BaseModel):
    name: str
    rows: int | None = None
    max_value: str | None = None
    min_value: str | None = None
    updated_at: str | None = None
    latest: bool = False


class PartitionsOut(BaseModel):
    supported: bool = False
    partitions: list[PartitionItem] = Field(default_factory=list)
    newest: str | None = None
    missing: list[str] = Field(default_factory=list)
    stale: bool = False
    source: str | None = None
    checked_at: str | None = None
    error_type: str | None = None
    error_msg: str | None = None


class CheckNowOut(BaseModel):
    job_id: int
    status: str = "queued"
    resource_id: int
    plan_id: int | None = None


class OverviewOut(BaseModel):
    window_hours: int
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None
    total: int
    success: int
    failed: int
    timeout: int
    skipped: int
    success_rate: float
    p50_duration_ms: int | None = None
    p95_duration_ms: int | None = None
    avg_duration_ms: int | None = None
    error_distribution: list[dict[str, Any]] = Field(default_factory=list)
    status_distribution: list[dict[str, Any]] = Field(default_factory=list)
    hourly_trend: list[dict[str, Any]] = Field(default_factory=list)
    queue: dict[str, Any] = Field(default_factory=dict)
    resource_state: list[dict[str, Any]] = Field(default_factory=list)
    heartbeats: list[dict[str, Any]] = Field(default_factory=list)

    model_config = {"populate_by_name": True}


class CronPreviewIn(BaseModel):
    cron_expr: str
    count: int = 5

    @field_validator("count")
    @classmethod
    def _clamp(cls, v: int) -> int:
        return max(1, min(int(v), 20))
