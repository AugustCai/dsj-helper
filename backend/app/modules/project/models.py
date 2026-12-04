"""专项 ORM（docs/04 §4）。

`app/core/permissions.py` 的 `resource_scope_clause` 会 import `ProjectMember` / `ProjectResource`，
**类名不可改**（专项内资源对成员可见）。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Date, DateTime, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.modules.user.pk import PkMixin
from app.core.dbtypes import PK_TYPE

PROJECT_STATUS = ("active", "archived")
MEMBER_ROLES = ("owner", "member")


class Project(PkMixin, TimestampMixin, Base):
    __tablename__ = "project"
    __table_args__ = (
        UniqueConstraint("code", name="uk_project_code"),
        Index("idx_project_owner", "owner_id"),
        Index("idx_project_status", "status"),
    )

    code: Mapped[str] = mapped_column(String(32), nullable=False, comment="专项编码 special-2026-xxx")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="专项名称")
    description: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="说明")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="专项负责人")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", server_default="active", comment="active/archived")
    templates_json: Mapped[Any | None] = mapped_column(JSON, nullable=True, comment="默认看板/规则模板/任务模板")
    start_at: Mapped[date | None] = mapped_column(Date, nullable=True, comment="开始日期")
    end_at: Mapped[date | None] = mapped_column(Date, nullable=True, comment="结束日期")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")


class ProjectMember(Base):
    __tablename__ = "project_member"
    __table_args__ = (Index("idx_pm_user", "user_id"),)

    project_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="专项 id")
    user_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="用户 id")
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="member", server_default="member", comment="owner/member")
    joined_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="加入时间(UTC)")


class ProjectResource(Base):
    __tablename__ = "project_resource"
    __table_args__ = (Index("idx_pr_resource", "resource_id"),)

    project_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="专项 id")
    resource_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="资源 id")
