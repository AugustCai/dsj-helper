"""备份任务表 `sys_backup_job`。

一张表同时承担「队列」与「结果」两个角色（与 `report` 的 `queue_status` 同款做法）：
- `queued`：管理员点了「立即备份」或定时到点，等 worker 领；
- `running`：worker 正在跑 `mysqldump`；
- `success`：`.sql.gz` 已落盘，`filename/size_bytes/duration_ms` 齐全，可下载；
- `failed`：`error_msg` 说明原因（不改动任何已有文件）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.dbtypes import PK_TYPE
from app.db.base import Base, PkMixin, TimestampMixin

# ---- 队列状态 ----
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
BACKUP_STATUSES = (STATUS_QUEUED, STATUS_RUNNING, STATUS_SUCCESS, STATUS_FAILED)

# ---- 触发来源 ----
SOURCE_MANUAL = "manual"        # 管理员点「立即备份」
SOURCE_SCHEDULED = "scheduled"  # 定时自动备份（docs/29 §4.3）
SOURCE_UPGRADE = "upgrade"      # 升级脚本 `cli backup --wait`
SOURCE_CLI = "cli"              # 其它命令行调用
BACKUP_SOURCES = (SOURCE_MANUAL, SOURCE_SCHEDULED, SOURCE_UPGRADE, SOURCE_CLI)


class SysBackupJob(PkMixin, TimestampMixin, Base):
    """一次数据库备份的执行记录。"""

    __tablename__ = "sys_backup_job"
    __table_args__ = (
        # 列表页默认按「状态 + 时间」筛（最近成功/失败），保留策略按 created_at 排序删除
        Index("idx_sys_backup_status_created", "status", "created_at"),
    )

    filename: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="产物文件名 db_YYYYMMDD_HHMMSS.sql.gz（相对备份目录）"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=STATUS_QUEUED, comment="queued/running/success/failed"
    )
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="产物大小（完成后回填）")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="耗时（毫秒）")
    error_msg: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="失败原因")

    triggered_by: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="触发人 user_id；空=系统/脚本触发"
    )
    trigger_source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=SOURCE_MANUAL, comment="manual/scheduled/upgrade/cli"
    )
    note: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="管理员备注（如'升级到 1.0.16 前'）")

    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="开始时间(UTC)")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="结束时间(UTC)")
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="执行实例 host:pid")
