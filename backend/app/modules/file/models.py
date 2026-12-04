"""附件/图片对象 ORM（docs/04 §8）。

表：file_object —— 实际字节存 `get_store()`（本地 StubFileStore / 生产 MinIO），这里只存元数据。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base
from app.modules.user.pk import PkMixin  # SQLite 兼容自增主键

BIZ_TASK = "task"


class FileObject(PkMixin, Base):
    __tablename__ = "file_object"
    __table_args__ = (
        Index("idx_file_object_biz", "biz_type", "biz_id"),
        Index("idx_file_object_key", "object_key"),
    )

    object_key: Mapped[str] = mapped_column(String(255), nullable=False, comment="对象存储 key")
    filename: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="原始文件名")
    mime: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="MIME")
    size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, comment="字节数")
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="内容指纹")
    is_image: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否图片")
    biz_type: Mapped[str | None] = mapped_column(String(24), nullable=True, comment="业务类型 task/report")
    biz_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="业务 id")
    uploaded_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="上传人")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="上传时间(UTC)")
