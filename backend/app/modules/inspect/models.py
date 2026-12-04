"""巡检与采集结果 ORM（docs/04 §5）。

表：
- `inspect_plan`           巡检计划（cron；`next_run_at` 是调度器的唯一事实来源）
- `inspect_job`            检查任务（也是 worker 队列：`claim_jobs` 用 FOR UPDATE SKIP LOCKED）
- `inspect_snapshot`       每次检查明细（生产按 `check_date` RANGE 分区，见模块文档）
- `resource_daily_metric`  日聚合（自然日按 Asia/Shanghai）
- `resource_state_event`   资源更新轨迹/状态变化事件

时间列全部存 UTC naive；`stat_date` 是"业务自然日"（Asia/Shanghai）。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Index,
    Integer,
    JSON,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, PkMixin, TimestampMixin, utcnow_default
from app.core.dbtypes import PK_TYPE

# ---- inspect_job.status ----
JOB_QUEUED = "queued"
JOB_RUNNING = "running"
JOB_SUCCESS = "success"
JOB_FAILED = "failed"
JOB_TIMEOUT = "timeout"
JOB_SKIPPED = "skipped"

JOB_STATUSES = [JOB_QUEUED, JOB_RUNNING, JOB_SUCCESS, JOB_FAILED, JOB_TIMEOUT, JOB_SKIPPED]
JOB_FINISHED_STATUSES = [JOB_SUCCESS, JOB_FAILED, JOB_TIMEOUT, JOB_SKIPPED]

# ---- inspect_job.trigger_type ----
TRIGGER_SCHEDULE = "schedule"
TRIGGER_MANUAL_PLAN = "manual_plan"  # 计划"立即执行"
TRIGGER_MANUAL_RESOURCE = "manual"  # 资源"立即巡检"（check-now）

# ---- resource_state_event.event_type ----
EVENT_UPDATE_DETECTED = "update_detected"
EVENT_STATE_CHANGE = "state_change"
EVENT_CHECK_FAILED = "check_failed"
EVENT_RECOVERED = "recovered"
EVENT_RULE_HIT = "rule_hit"
EVENT_BACKOFF = "backoff"
EVENT_PARTITION_CHANGE = "partition_change"

# ---- resource.state ----
STATE_OK = "ok"
STATE_WARN = "warn"
STATE_ALERT = "alert"
STATE_UNKNOWN = "unknown"


class InspectPlan(PkMixin, TimestampMixin, Base):
    __tablename__ = "inspect_plan"
    __table_args__ = (
        UniqueConstraint("resource_id", "name", name="uk_inspect_plan_res_name"),
        Index("idx_inspect_plan_next_run", "enabled", "next_run_at"),
        Index("idx_inspect_plan_resource", "resource_id"),
    )

    resource_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="资源 id")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="计划名（同资源内唯一）")
    cron_expr: Mapped[str] = mapped_column(String(64), nullable=False, comment="cron 表达式（5 段）")
    timezone: Mapped[str] = mapped_column(
        String(32), nullable=False, default="Asia/Shanghai", server_default="Asia/Shanghai", comment="时区"
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否启用")
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="下次执行(UTC)，调度器扫描依据")
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近入队(UTC)")
    consecutive_fail: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="连续失败次数（用于退避）"
    )
    last_error_type: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="最近一次错误类型")
    params_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="计划参数（timeout/window 等）")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")


class InspectJob(PkMixin, Base):
    """检查任务 = worker 队列。`status=queued` 且 `due_at<=now` 即可被 claim。"""

    __tablename__ = "inspect_job"
    __table_args__ = (
        Index("idx_inspect_job_status_due", "status", "due_at"),
        Index("idx_inspect_job_res_time", "resource_id", "due_at"),
        Index("idx_inspect_job_plan", "plan_id"),
        Index("idx_inspect_job_created", "created_at"),
    )

    plan_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="巡检计划 id（临时巡检为 NULL）")
    resource_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="资源 id")
    ds_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="数据源 id（冗余，便于按源限流）")
    trigger_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default=TRIGGER_SCHEDULE, server_default=TRIGGER_SCHEDULE, comment="schedule/manual_plan/manual"
    )
    due_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_default, comment="计划执行时间(UTC)")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=JOB_QUEUED, server_default=JOB_QUEUED, comment="queued/running/success/failed/timeout/skipped"
    )
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="执行 worker")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="开始执行(UTC)")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="结束执行(UTC)")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="耗时(ms)")
    error_type: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="conn/auth/permission/timeout/sql/unsupported"
    )
    error_msg: Mapped[str | None] = mapped_column(String(2000), nullable=True, comment="错误信息（已脱敏）")
    skip_reason: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="跳过原因（维护窗口/停用等）")
    attempt: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0, server_default="0", comment="尝试次数")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="触发人（手工触发时）")
    snapshot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="结果快照 id（有结果时）")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_default, server_default=text("CURRENT_TIMESTAMP"), comment="创建时间(UTC)"
    )


class InspectSnapshot(Base):
    """每次检查明细。

    **生产按 `check_date` 做 RANGE 分区**（docs/04 §5 / docs/13）：
        PARTITION BY RANGE COLUMNS(check_date) (... p202612 VALUES LESS THAN ('2027-01-01') ...)
    SQLite/测试库与 V1 开发库使用普通表（无分区），清理由 `app.worker.retention` 批量 DELETE 完成。
    因此 ORM 主键只是 `id`（无复合主键），避免非分区表与分区表在 ORM 层差异。
    """

    __tablename__ = "inspect_snapshot"
    __table_args__ = (
        Index("idx_inspect_snapshot_res_time", "resource_id", "checked_at"),
        Index("idx_inspect_snapshot_date", "check_date"),
        Index("idx_inspect_snapshot_job", "job_id"),
    )

    id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, autoincrement=True, comment="主键")
    job_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="检查任务 id")
    resource_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="资源 id")
    check_date: Mapped[date] = mapped_column(Date, nullable=False, comment="业务自然日（分区键）")
    checked_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_default, comment="检查时刻(UTC，即测量时刻)"
    )
    row_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="全表(或分区合计)数据量")
    row_count_exact: Mapped[bool | None] = mapped_column(Boolean, nullable=True, comment="是否精确计数")
    max_value: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="时间列/自增列最大值（字符串化）")
    max_value_kind: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="datetime/date/id/int/str")
    min_value: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="最小值")
    changed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="相比上次是否有更新")
    delta_rows: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="相比上次行数变化")
    delta_max: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="相比上次 MAX 增量")
    signature: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="内容指纹（可选）")
    partition_count: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="分区数")
    newest_partition: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="最新分区名")
    partition_summary: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True, comment="[{name,rows,max_value,...}]")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="耗时(ms)")
    sampling: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否为降采样行")
    error_type: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="采集错误类型")
    error_msg: Mapped[str | None] = mapped_column(String(1000), nullable=True, comment="采集错误信息（已脱敏）")
    extra_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="附加信息（计数来源等）")


class ResourceDailyMetric(Base):
    """日聚合：一个资源一个自然日一行（模式 B 核心，所有资源都汇总）。"""

    __tablename__ = "resource_daily_metric"
    __table_args__ = (
        UniqueConstraint("resource_id", "stat_date", name="uk_daily_metric_res_date"),
        Index("idx_daily_metric_date", "stat_date"),
    )

    id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, autoincrement=True, comment="主键")
    resource_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="资源 id")
    stat_date: Mapped[date] = mapped_column(Date, nullable=False, comment="自然日（Asia/Shanghai）")
    delta_rows: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0", comment="当日更新量")
    row_count_end: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="当日末数据量")
    row_count_start: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="当日首条数据量")
    first_update_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="当日首次更新(UTC)")
    last_update_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="当日最后更新(UTC)")
    check_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="检查次数")
    changed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="有变化的次数")
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="失败次数")
    max_value: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="当日最后 MAX 值")
    partition_changed: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="分区数量变化")
    status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="ok/late/missed/nodata")
    extra_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="附加（finalize 标记等）")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_default, onupdate=utcnow_default, comment="更新时间(UTC)"
    )


class ResourceStateEvent(Base):
    """资源轨迹事件：更新、状态变化、采集失败/恢复、规则命中、退避等。"""

    __tablename__ = "resource_state_event"
    __table_args__ = (Index("idx_state_event_res_time", "resource_id", "occurred_at"),)

    id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, autoincrement=True, comment="主键")
    resource_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="资源 id")
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="事件类型")
    from_state: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="原状态")
    to_state: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="新状态")
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="明细")
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_default, comment="发生时刻(UTC)"
    )
