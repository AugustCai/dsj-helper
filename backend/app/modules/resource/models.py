"""资源台账 ORM（docs/04 §3）。

- `resource_category` 资源分类（树）
- `tag` / `resource_tag` 标签
- `resource` 资源（表/视图）
- `resource_owner` 负责人（主备）

**"最新状态"字段由 backend-2 采集更新**（`state/last_update_time/last_check_time/...`），
本模块只负责 CRUD 与展示，不写这些字段。

`app/core/permissions.py` 的 `resource_scope_clause` 会 import `Resource` / `ResourceOwner`，**类名不可改**。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.modules.user.pk import PkMixin
from app.core.dbtypes import PK_TYPE

# 更新模式（docs/01 §3）
UPDATE_MODES = ("A", "B", "C")
UPDATE_MODE_LABELS = {
    "A": "只关注更新",
    "B": "持续更新",
    "C": "存量更新",
}
# 资源级别
RESOURCE_LEVELS = ("important", "normal", "project")
RESOURCE_LEVEL_LABELS = {"important": "重要", "normal": "普通", "project": "专项"}
# 状态（由采集更新）
RESOURCE_STATES = ("ok", "warn", "alert", "unknown")
# 对象类型
OBJECT_TYPES = ("TABLE", "VIEW")
# 时间列类型
TIME_COLUMN_KINDS = ("updated_at", "id", "biz_time")
# 计数策略
COUNT_STRATEGIES = ("auto", "exact", "estimate", "partition", "none")
# 负责人角色
OWNER_ROLES = ("primary", "secondary")


class ResourceCategory(PkMixin, TimestampMixin, Base):
    __tablename__ = "resource_category"
    __table_args__ = (
        UniqueConstraint("code", "parent_id", "name", name="uk_rc_code_parent_name"),
        Index("idx_rc_parent", "parent_id"),
    )

    code: Mapped[str] = mapped_column(String(32), nullable=False, default="domain", server_default="domain", comment="语义分组：domain/system/layer")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="分类名称")
    parent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="上级分类")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="排序")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")


class Tag(PkMixin, Base):
    __tablename__ = "tag"
    __table_args__ = (UniqueConstraint("name", name="uk_tag_name"),)

    name: Mapped[str] = mapped_column(String(32), nullable=False, comment="标签名")
    color: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="颜色 #RRGGBB")
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="创建时间(UTC)")


class Resource(PkMixin, TimestampMixin, Base):
    __tablename__ = "resource"
    __table_args__ = (
        UniqueConstraint("ds_id", "schema_name", "object_name", name="uk_resource_ds_obj"),
        Index("idx_resource_mode_level", "update_mode", "resource_level"),
        Index("idx_resource_state", "state"),
        Index("idx_resource_category", "category_id"),
    )

    ds_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="所属数据源 ds_datasource.id")
    category_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="资源分类（数据域/系统/层级）")
    schema_name: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="库/schema")
    object_name: Mapped[str] = mapped_column(String(255), nullable=False, comment="表名/主题名")
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="展示名")
    object_type: Mapped[str] = mapped_column(String(16), nullable=False, default="TABLE", server_default="TABLE", comment="TABLE/VIEW")
    update_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="A", server_default="A", comment="A/B/C")
    resource_level: Mapped[str] = mapped_column(String(16), nullable=False, default="important", server_default="important", comment="important/normal/project")
    time_column: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="业务时间列/更新时间列/自增列")
    time_column_kind: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="updated_at/id/biz_time")
    count_strategy: Mapped[str] = mapped_column(String(16), nullable=False, default="auto", server_default="auto", comment="exact/estimate/partition/none")
    inspect_interval_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=3600, server_default="3600", comment="巡检周期（秒）")
    timeout_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=10, server_default="10", comment="单次采集超时（秒）")
    maintenance_window: Mapped[Any | None] = mapped_column(JSON, nullable=True, comment="维护窗口 [{cron, reason}]")
    # ---- 最新状态（backend-2 采集写入，本模块只读展示）----
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown", server_default="unknown", comment="ok/warn/alert/unknown")
    last_update_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近更新时间(UTC)")
    last_check_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近巡检时间(UTC)")
    last_check_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="最近巡检耗时(ms)")
    alert_rule_template_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="继承的规则模板")
    # ---- 台账属性 ----
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否启用巡检")
    description: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="说明")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="乐观锁版本")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")


class ResourceOwner(PkMixin, Base):
    __tablename__ = "resource_owner"
    __table_args__ = (UniqueConstraint("resource_id", "user_id", name="uk_ro_res_user"),)

    resource_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="资源 id")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="用户 id")
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="primary", server_default="primary", comment="primary/secondary")


class ResourceTag(Base):
    __tablename__ = "resource_tag"

    resource_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="资源 id")
    tag_id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, comment="标签 id")
