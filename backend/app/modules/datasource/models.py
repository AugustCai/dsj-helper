"""数据源 ORM（表 `ds_datasource`，docs/04 §3）。

安全约定：`password_enc` 为 Fernet 密文（`app.core.security.encrypt_secret`），**接口永不回显密码**，
只返回 `has_password`。V1 类型仅 `mysql / pgsql / doris / libra`（kafka 不开放）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Index, Integer, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.modules.user.pk import PkMixin

# 支持的数据源类型（V1）；kafka 为 V2 预留，不开放
DS_TYPES = ("mysql", "pgsql", "doris", "libra")
DS_TYPE_LABELS = {
    "mysql": "MySQL",
    "pgsql": "PostgreSQL",
    "doris": "Doris",
    "libra": "Libra(PG 内核)",
}
DEFAULT_PORTS = {"mysql": 3306, "pgsql": 5432, "doris": 9030, "libra": 5432}

STATUS_OK = "ok"
STATUS_FAIL = "fail"
STATUS_UNKNOWN = "unknown"


class Datasource(PkMixin, TimestampMixin, Base):
    __tablename__ = "ds_datasource"
    __table_args__ = (
        UniqueConstraint("name", name="uk_ds_name"),
        Index("idx_ds_type", "type"),
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="数据源名称")
    type: Mapped[str] = mapped_column(String(16), nullable=False, comment="mysql/pgsql/doris/libra")
    host: Mapped[str] = mapped_column(String(255), nullable=False, comment="主机")
    port: Mapped[int] = mapped_column(Integer, nullable=False, comment="端口")
    database_name: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="默认库/schema")
    username: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="用户名")
    password_enc: Mapped[bytes | None] = mapped_column(LargeBinary(512), nullable=True, comment="密码密文（永不回显）")
    extra_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="扩展参数（少）")
    dialect_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="方言覆盖：llm 命令、系统表、计数策略")
    conn_options: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="超时/SSL/只读/并发上限")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=STATUS_UNKNOWN, server_default="unknown", comment="ok/fail/unknown")
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近连通检测时间(UTC)")
    last_check_msg: Mapped[str | None] = mapped_column(String(1024), nullable=True, comment="最近检测结果")
    server_version: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="服务端版本（探测结果）")
    pg_dialect: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="pgsql/libra 方言：pg_legacy(<10)/pg10")
    readonly: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
        comment="只读账号：巡检会话强制只读（默认 1；关闭则使用读写会话，仅在有『可写』特需时关闭）",
    )
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否启用")
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="创建人")
