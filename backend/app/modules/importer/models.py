"""异步导入任务 ORM（docs/10 §14）。

台账 Excel 最大 500MB，**必须异步**：API 只负责流式落盘 + 建 queued 记录，
由 worker 的 importer 线程逐行消费并更新进度。全局并发 1（`settings.IMPORT_CONCURRENCY`）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, PkMixin, utcnow_default

BIZ_RESOURCE = "resource"
BIZ_HOLIDAY = "holiday"
IMPORT_BIZ_TYPES = [BIZ_RESOURCE, BIZ_HOLIDAY]

ST_QUEUED = "queued"
ST_RUNNING = "running"
ST_SUCCESS = "success"
ST_FAILED = "failed"
ST_CANCELLED = "cancelled"
IMPORT_STATUSES = [ST_QUEUED, ST_RUNNING, ST_SUCCESS, ST_FAILED, ST_CANCELLED]
ACTIVE_IMPORT_STATUSES = [ST_QUEUED, ST_RUNNING]


class ImportJob(PkMixin, Base):
    """导入任务（台账 / 节假日）。"""

    __tablename__ = "import_job"
    __table_args__ = (
        Index("idx_import_job_status", "status", "created_at"),
        Index("idx_import_job_creator", "created_by", "created_at"),
    )

    biz_type: Mapped[str] = mapped_column(String(24), nullable=False, comment="resource/holiday")
    file_name: Mapped[str] = mapped_column(String(255), nullable=False, comment="原始文件名")
    file_key: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="临时对象 key")
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0", comment="文件大小")
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="总行数")
    processed_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="已处理行数")
    success_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="成功行数")
    failed_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="失败行数")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ST_QUEUED, server_default=ST_QUEUED, comment="queued/running/success/failed/cancelled"
    )
    error_msg: Mapped[str | None] = mapped_column(String(2000), nullable=True, comment="失败原因")
    result_file_key: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="失败行明细文件")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="发起人")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_default, server_default=text("CURRENT_TIMESTAMP"), comment="创建(UTC)"
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="开始处理(UTC)")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="完成(UTC)")


__all__ = [
    "ImportJob",
    "BIZ_RESOURCE",
    "BIZ_HOLIDAY",
    "IMPORT_BIZ_TYPES",
    "ST_QUEUED",
    "ST_RUNNING",
    "ST_SUCCESS",
    "ST_FAILED",
    "ST_CANCELLED",
    "IMPORT_STATUSES",
    "ACTIVE_IMPORT_STATUSES",
]
