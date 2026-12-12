"""审计日志 / 系统配置（key-value）/ 运行日志 ORM。

表（docs/04 §8、docs/25 P3）：
- audit_log      审计日志（所有写操作）
- system_config  全局配置 key-value（含 `/system/preferences`）
- sys_log        运行日志（WARNING+ 落库，按 trace_id 检索，用于排查问题）
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Index, Integer, String, Text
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

class SysLog(PkMixin, Base):
    """运行日志（docs/25 P3）：只存 **WARNING 及以上**，按 `trace_id` 检索。

    为什么单独建表而不复用 `audit_log`：
    - `audit_log` 记的是**业务动作**（谁改了什么），有明确语义与保留期（365 天）；
    - `sys_log` 记的是**运行异常/慢请求**，量大、保留期短（7 天）、检索方式是 trace_id。
      混在一起会让审计查询变慢，也会让"谁改了什么"被海量堆栈淹没。

    写入入口只有 `core/log_db.DBLogHandler`（attach 在 root logger 上），
    **业务代码不要直接写这张表**——否则会出现"这个异常日志里查不到"的空洞。
    """

    __tablename__ = "sys_log"
    __table_args__ = (
        Index("idx_sys_log_trace", "trace_id"),
        Index("idx_sys_log_created", "created_at"),
        Index("idx_sys_log_level_created", "level", "created_at"),
    )

    trace_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="请求链路 id；worker/定时任务为空（非请求驱动）"
    )
    level: Mapped[str] = mapped_column(String(16), nullable=False, comment="WARNING/ERROR/CRITICAL")
    logger: Mapped[str] = mapped_column(String(128), nullable=False, comment="模块名 app.modules.task.flow")
    message: Mapped[str] = mapped_column(Text, nullable=False, comment="消息（**已脱敏**）")
    exc_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="异常堆栈（**已脱敏**）")
    path: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="请求路径")
    method: Mapped[str | None] = mapped_column(String(8), nullable=True, comment="HTTP 方法")
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="HTTP 状态码")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="请求耗时(ms)")
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="触发用户")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="发生时间(UTC)")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<SysLog {self.id} {self.level} {self.logger} trace={self.trace_id}>"