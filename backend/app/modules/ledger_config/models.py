"""内置台账配置 ORM（docs/33 §3.1 / §3.2，P1）。

两张表：
- `ledger_view_cfg`  —— 台账级显示配置：Tab 文案（仅 Tab）、默认排序覆盖；
- `ledger_field_cfg` —— 内置字段显示/行为覆盖：显示名、显隐、顺序、排序/筛选/搜索开关。

没有配置行 = 完全沿用 `LedgerSpec` 默认值（零配置零差异）。
字段覆盖只允许白名单列：`kind / required / max_len / pattern / normalize / choices`
等契约层属性**不可配置**（编辑 schema `extra="forbid"` 在 schemas.py 守住）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base, PkMixin

TABLE_VIEW = "ledger_view_cfg"
TABLE_FIELD = "ledger_field_cfg"
TABLE_CUSTOM_FIELD = "ledger_custom_field"
TABLE_CUSTOM_VALUE = "ledger_custom_value"


class LedgerViewCfg(PkMixin, Base):
    """台账级显示配置（每张内置台账最多一行；无配置行 = 沿用 spec 默认）。"""

    __tablename__ = TABLE_VIEW
    __table_args__ = (
        UniqueConstraint("ledger_code", name="uk_ledger_view_cfg_code"),
        Index("idx_ledger_view_cfg_updated", "updated_at"),
    )

    ledger_code: Mapped[str] = mapped_column(
        String(48), nullable=False, comment="台账编码 = LedgerSpec.code（如 ledger_delivery）"
    )
    tab_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="Tab 文案覆盖（NULL = 用 spec.title；仅影响 Tab）"
    )
    default_sort: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="默认排序覆盖（NULL = 用 spec.default_sort）"
    )
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后更新人")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc, onupdate=now_utc, comment="更新时间(UTC)"
    )


class LedgerFieldCfg(PkMixin, Base):
    """内置字段显示/行为覆盖（每张台账每个内置字段最多一行）。"""

    __tablename__ = TABLE_FIELD
    __table_args__ = (
        UniqueConstraint("ledger_code", "field_key", name="uk_ledger_field_cfg_key"),
        Index("idx_ledger_field_cfg_ledger", "ledger_code"),
    )

    ledger_code: Mapped[str] = mapped_column(String(48), nullable=False, comment="台账编码 = LedgerSpec.code")
    field_key: Mapped[str] = mapped_column(String(64), nullable=False, comment="内置字段 key（spec.fields[].key）")
    label: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="显示名覆盖（NULL = 用 spec FieldDef.label）"
    )
    visible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1", comment="显示开关（0=界面/导入/导出隐藏）"
    )
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="显示顺序")
    sortable: Mapped[bool | None] = mapped_column(Boolean, nullable=True, comment="可排序覆盖（NULL = 跟随 spec）")
    filterable: Mapped[bool | None] = mapped_column(Boolean, nullable=True, comment="可筛选覆盖（NULL = 跟随 spec）")
    searchable: Mapped[bool | None] = mapped_column(Boolean, nullable=True, comment="可搜索覆盖（NULL = 跟随 spec）")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后更新人")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc, onupdate=now_utc, comment="更新时间(UTC)"
    )


class LedgerCustomField(PkMixin, Base):
    """自定义字段定义（docs/33 §3.3，P2 迁移 0027）：`field_key` 自动生成 `cf_*`，创建后不可改。"""

    __tablename__ = TABLE_CUSTOM_FIELD
    __table_args__ = (
        UniqueConstraint("ledger_code", "field_key", name="uk_ledger_custom_field_key"),
        Index("idx_ledger_custom_field_ledger", "ledger_code", "sort"),
    )

    ledger_code: Mapped[str] = mapped_column(String(48), nullable=False, comment="台账编码 LedgerSpec.code")
    field_key: Mapped[str] = mapped_column(
        String(48), nullable=False, comment="字段标识（cf_ 前缀，创建后不可改）"
    )
    label: Mapped[str] = mapped_column(String(64), nullable=False, comment="显示名")
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="str/int/date/datetime/choice/bool/text（不可改）"
    )
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="是否必填")
    visible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="是否显示")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="显示顺序")
    sortable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="可排序")
    filterable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1", comment="可筛选")
    searchable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0", comment="进关键词搜索")
    max_len: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="str/text 最大长度")
    min_value: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="int 最小值")
    max_value: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="int 最大值")
    pattern: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="str 正则校验")
    choices_json: Mapped[str | None] = mapped_column(Text, nullable=True, comment="choice 选项 JSON：[[码值,中文],...]")
    hint: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="术语自解释 / 选项说明")
    default_value: Mapped[str | None] = mapped_column(String(2000), nullable=True, comment="默认值（规范化文本）")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)"
    )
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后更新人")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc, onupdate=now_utc, comment="更新时间(UTC)"
    )


class LedgerCustomValue(PkMixin, Base):
    """自定义字段值（带类型键值表，docs/33 §3.4）：一行 = 一条台账记录的一个自定义字段值。

    - 行由服务层显式清理（主表删行 / 清空字段值 / 删除字段前检查）；
    - 只存非空值：空值不建行（查询缺失即无值）；
    - 类型列：`val_str`(str/text/choice 码值) / `val_int`(int/bool 0|1) / `val_dt`(date/datetime UTC naive)。
    """

    __tablename__ = TABLE_CUSTOM_VALUE
    __table_args__ = (
        UniqueConstraint("ledger_code", "row_id", "field_key", name="uk_ledger_custom_value_row"),
        Index("idx_ledger_custom_value_lookup", "ledger_code", "field_key"),
        Index("idx_ledger_custom_value_int", "ledger_code", "field_key", "val_int"),
        Index("idx_ledger_custom_value_dt", "ledger_code", "field_key", "val_dt"),
    )

    ledger_code: Mapped[str] = mapped_column(String(48), nullable=False, comment="台账编码 LedgerSpec.code")
    row_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="主表记录 id（无物理外键）")
    field_key: Mapped[str] = mapped_column(String(48), nullable=False, comment="自定义字段标识 cf_*")
    val_str: Mapped[str | None] = mapped_column(String(2000), nullable=True, comment="str/text/choice 码值")
    val_int: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="int 数值 / bool 0|1")
    val_dt: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="date/datetime UTC")


__all__ = [
    "TABLE_CUSTOM_FIELD",
    "TABLE_CUSTOM_VALUE",
    "TABLE_FIELD",
    "TABLE_VIEW",
    "LedgerCustomField",
    "LedgerCustomValue",
    "LedgerFieldCfg",
    "LedgerViewCfg",
]
