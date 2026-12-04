"""报告 ORM（docs/04 §8、docs/07 §8）。

表：report —— 周报/月报（先统计后叙述；AI 不可用时只输出数据统计部分）。
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base
from app.modules.user.pk import PkMixin  # SQLite 兼容自增主键

REPORT_WEEKLY = "weekly"
REPORT_MONTHLY = "monthly"
REPORT_TYPES = [REPORT_WEEKLY, REPORT_MONTHLY]

SCOPE_USER = "user"
SCOPE_TEAM = "team"
SCOPE_PROJECT = "project"
SCOPE_ALL = "all"  # noqa: F811 - 报告范围（与看板 scope 常量同名字符串）
SCOPE_TYPES = [SCOPE_USER, SCOPE_TEAM, SCOPE_PROJECT, SCOPE_ALL]

STATUS_GENERATING = "generating"
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_DRAFT = "draft"


class Report(PkMixin, Base):
    __tablename__ = "report"
    __table_args__ = (
        UniqueConstraint("report_type", "period_start", "scope_type", "scope_id", name="uk_report_period_scope"),
        Index("idx_report_created", "created_at"),
    )

    report_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="weekly/monthly")
    period_start: Mapped[date] = mapped_column(Date, nullable=False, comment="统计周期开始（自然日，Asia/Shanghai）")
    period_end: Mapped[date] = mapped_column(Date, nullable=False, comment="统计周期结束（含）")
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="user/team/project/all")
    scope_id: Mapped[int | None] = mapped_column(BigInteger, nullable=False, default=0, comment="user_id/org_id/project_id；all=0")
    title: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="标题")
    content_md: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="Markdown 正文")
    stats_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="结构化统计")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=STATUS_SUCCESS, server_default=STATUS_SUCCESS, comment="generating/success/failed/draft"
    )
    ai_generated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="叙述段是否 AI 生成")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")
