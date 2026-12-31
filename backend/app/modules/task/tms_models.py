"""三方任务系统（TMS）对接相关表（docs/34）。

- `task_tms_sync_log`：业务级同步日志 + outbox（一次逻辑操作一行，重试只更新本行）
- `task_tms_user_map`：本地用户 ↔ TMS 显示名映射（TMS 用名称区分人）
- `task_tms_api_log`：TMS 接口调用日志（每次 HTTP 尝试一行，append-only，供「系统日志 → 三方接口日志」排查）
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base
from app.modules.user.pk import PkMixin  # SQLite 兼容自增主键


class TaskTmsSyncLog(PkMixin, Base):
    __tablename__ = "task_tms_sync_log"
    __table_args__ = (
        Index("idx_tms_log_task", "task_id", "created_at"),
        Index("idx_tms_log_status", "status", "next_retry_at"),
        Index("idx_tms_log_time", "created_at"),
        Index("idx_tms_log_trace", "trace_id"),
    )

    direction: Mapped[str] = mapped_column(String(8), nullable=False, comment="in 拉取入库 / out 推送汇报")
    action: Mapped[str] = mapped_column(String(24), nullable=False, comment="pull/task_create/task_update/progress/config_test")
    task_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="本地任务 id")
    tms_task_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="TMS 任务 id")
    trigger: Mapped[str] = mapped_column(String(8), nullable=False, default="manual", server_default="manual", comment="manual/auto/hook/test")
    local_action: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="触发本次进度汇报的本地动作 process/submit/...")
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending", server_default="pending", comment="pending/success/failed/skipped/duplicate/conflict")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="已尝试次数（上限 5）")
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="下次重试时间(UTC)")
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="TMS HTTP 状态码")
    biz_code: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="响应信封 code")
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="TMS traceId")
    request_payload: Mapped[str | None] = mapped_column(Text, nullable=True, comment="请求体摘要（脱敏，截断 4000）")
    response_summary: Mapped[str | None] = mapped_column(Text, nullable=True, comment="响应摘要（截断 4000）")
    error_msg: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="中文错误（翻译后）")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="耗时")
    operator_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="触发人；worker 为空")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, onupdate=now_utc, comment="更新时间(UTC)")


class TaskTmsUserMap(PkMixin, Base):
    __tablename__ = "task_tms_user_map"
    __table_args__ = (
        UniqueConstraint("user_id", name="uk_tms_user_map_user"),
        UniqueConstraint("tms_name", name="uk_tms_user_map_name"),
        Index("idx_tms_user_map_tms_name", "tms_name"),
    )

    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="本地 sys_user.id")
    tms_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="TMS 显示名（全表唯一）")
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否在 TMS 已知名单中命中")
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近验证时间(UTC)")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="更新人")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, onupdate=now_utc, comment="更新时间(UTC)")


class TaskTmsApiLog(PkMixin, Base):
    __tablename__ = "task_tms_api_log"
    __table_args__ = (
        Index("idx_tms_api_log_time", "created_at"),
        Index("idx_tms_api_log_trace", "trace_id"),
        Index("idx_tms_api_log_task", "task_id", "created_at"),
        Index("idx_tms_api_log_sync", "sync_log_id"),
    )

    endpoint: Mapped[str] = mapped_column(String(16), nullable=False, comment="query/save/progress")
    method: Mapped[str] = mapped_column(String(8), nullable=False, default="POST", server_default="POST", comment="GET/POST")
    url: Mapped[str] = mapped_column(String(512), nullable=False, default="", server_default="", comment="请求 URL（不含 secret）")
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="HTTP 状态码；超时/网络为 NULL")
    biz_code: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="信封 code")
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="http 2xx 且 biz_code==0")
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="TMS traceId")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="耗时")
    request_body: Mapped[str | None] = mapped_column(Text, nullable=True, comment="请求体（脱敏，截断 4000；不含请求头）")
    response_body: Mapped[str | None] = mapped_column(Text, nullable=True, comment="响应体（截断 4000）")
    error_msg: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="传输层/解析错误摘要")
    error_kind: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="ok/auth/biz/param/not_found/duplicate/http/timeout/network/parse")
    sync_log_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="关联 task_tms_sync_log.id")
    task_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="本地任务 id")
    operator_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="触发人")
    trigger: Mapped[str] = mapped_column(String(8), nullable=False, default="manual", server_default="manual", comment="manual/auto/hook/test")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="调用时间(UTC)")
