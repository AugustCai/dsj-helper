"""审计日志 / 系统配置（key-value）ORM。

表（docs/04 §8）：
- audit_log      审计日志（所有写操作）
- system_config  全局配置 key-value（含 `/system/preferences`）
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.modules.user.pk import PkMixin


class AuditLog(PkMixin, Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("idx_audit_user_time", "user_id", "created_at"),
        Index("idx_audit_target", "target_type", "target_id"),
        Index("idx_audit_action", "action"),
    )

    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="操作人")
    username: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="操作人账号（冗余）")
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="客户端 IP")
    method: Mapped[str | None] = mapped_column(String(8), nullable=True, comment="HTTP 方法")
    path: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="请求路径")
    action: Mapped[str] = mapped_column(String(64), nullable=False, comment="动作码 user.create/resource.update ...")
    target_type: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="对象类型")
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="对象 id（字符串）")
    before_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="变更前（摘要，不含正文全文）")
    after_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="变更后（摘要）")
    extra_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="额外信息")
    result: Mapped[str] = mapped_column(String(16), nullable=False, default="success", server_default="success", comment="success/failed")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True, comment="发生时间(UTC)")


class SystemConfig(Base):
    __tablename__ = "system_config"

    config_key: Mapped[str] = mapped_column(String(64), primary_key=True, comment="配置键")
    config_value: Mapped[str | None] = mapped_column(Text, nullable=True, comment="配置值（字符串/JSON 文本）")
    encrypted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否加密存储")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="更新人")
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="更新时间(UTC)")
