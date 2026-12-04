"""看板 ORM（docs/04 §8、docs/08）。

表：
- board         看板实例（个人/专项/全体/模板）
- board_widget  看板组件（widget_type + config_json + layout_json）

组件注册表在 `app/modules/dashboard/registry.py`，数据集查询在 `app/modules/dashboard/datasets.py`。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base, TimestampMixin
from app.modules.user.pk import PkMixin  # SQLite 兼容自增主键

BOARD_PERSONAL = "personal"
BOARD_PROJECT = "project"
BOARD_GLOBAL = "global"
BOARD_TEMPLATE = "template"
BOARD_TYPES = [BOARD_PERSONAL, BOARD_PROJECT, BOARD_GLOBAL, BOARD_TEMPLATE]

SCOPE_SELF = "self"
SCOPE_PROJECT = "project"
SCOPE_TEAM = "team"
SCOPE_ALL = "all"
SCOPE_TYPES = [SCOPE_SELF, SCOPE_PROJECT, SCOPE_TEAM, SCOPE_ALL]

VISIBILITY_PRIVATE = "private"
VISIBILITY_TEAM = "team"
VISIBILITY_PUBLIC = "public"


class Board(PkMixin, TimestampMixin, Base):
    __tablename__ = "board"
    __table_args__ = (
        Index("idx_board_owner", "owner_id"),
        Index("idx_board_scope", "scope_type", "scope_id"),
        Index("idx_board_type", "board_type"),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="看板名称")
    board_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="personal/project/global/template")
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False, default=SCOPE_SELF, comment="self/project/team/all")
    scope_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="project_id/org_id/user_id")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="所有者")
    template_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="来源模板看板 id")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否默认看板")
    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, default=VISIBILITY_PRIVATE, server_default=VISIBILITY_PRIVATE, comment="private/team/public"
    )
    collapse: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="展示模式：0 普通 1 大屏(tv)")


class BoardWidget(PkMixin, Base):
    __tablename__ = "board_widget"
    __table_args__ = (Index("idx_board_widget_board", "board_id", "sort"),)

    board_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="看板 id")
    widget_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="组件类型 trend.delta / dist.state ...")
    title: Mapped[str] = mapped_column(String(128), nullable=False, comment="组件标题")
    config_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="组件配置（数据集参数）")
    layout_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="{x,y,w,h,minW,minH,i}")
    auto_refresh: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="自动刷新分钟，0=关闭")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")
