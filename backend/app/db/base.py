"""SQLAlchemy 基础与公共 Mixin。

约定：
- 所有表用 `BigInteger` 自增主键 `id`；
- 时间列 `created_at/updated_at` 存 UTC naive，由应用层/serverside 默认值维护；
- 不使用物理外键（应用层保证一致性，便于分区与归档）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.dbtypes import PK_TYPE
from app.core.timeutil import now_utc


class Base(DeclarativeBase):
    """全局 ORM 基类。所有 model 从这里继承。"""

    def to_dict(self, exclude: set[str] | None = None) -> dict[str, Any]:
        exclude = exclude or set()
        return {c.name: getattr(self, c.name) for c in self.__table__.columns if c.name not in exclude}


class PkMixin:
    # 主键类型见 app/core/dbtypes.py：MySQL 用 BIGINT，SQLite（单元测试）用 INTEGER 以支持自增
    id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, autoincrement=True, comment="主键")


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc, server_default=func.now(), comment="创建时间(UTC)"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc, onupdate=now_utc, server_default=func.now(), comment="更新时间(UTC)"
    )


def utcnow_default() -> datetime:
    return now_utc()
