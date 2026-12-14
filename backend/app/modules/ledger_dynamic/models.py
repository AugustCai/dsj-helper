"""动态台账 ORM（docs/31 §5.1 / §5.2）。

两张表，**没有物理外键**（与全项目一致；级联删除、数据源引用检查都在服务层）：

    ledger_dynamic_def   一张台账的定义（含 `host_ledger_code` —— 挂到哪个已有台账页面）
    ledger_dynamic_col   它的列映射（`def_id` 关联，整体替换式更新）

⚠️ `host_ledger_code` 的值域是**代码里的 `ledger.spec.REGISTRY`**（`LedgerSpec.code`），不是一张表。
   因此它不可能是外键，也不该是：spec 被下线后库里会留下"孤儿"行 —— 服务层跳过并记 warning
   （Tab 栏不显示、配置页高亮"所属台账已下线"），**不 500**（§5.1 注）。

⚠️ `ledger_dynamic_col` **不带审计时间列**：它只在台账保存时整体替换（没有独立生命周期），
   审计记录写在 `ledger_dynamic_def` 的 before/after 里（§14）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, PkMixin, TimestampMixin
from app.modules.ledger_dynamic.constants import DEFAULT_MAX_ROWS, FILTER_NONE


class LedgerDynamicDef(PkMixin, TimestampMixin, Base):
    """一张动态台账的定义（= 宿主页面里的一个 Tab）。"""

    __tablename__ = "ledger_dynamic_def"
    __table_args__ = (
        # 编码进 API 路径，全局唯一
        UniqueConstraint("code", name="uk_ledger_dynamic_code"),
        # **同一宿主页面内 Tab 名不重名**；不同页面可以各有一个「订单台账」
        UniqueConstraint("host_ledger_code", "name", name="uk_ledger_dynamic_host_name"),
        # 数据源删除时的引用检查
        Index("idx_ledger_dynamic_ds", "ds_id"),
        # 每次进页面拉 Tab 栏的查询路径
        Index("idx_ledger_dynamic_host", "host_ledger_code", "enabled", "sort"),
    )

    code: Mapped[str] = mapped_column(
        String(48), nullable=False, comment="台账编码 dl_xxx（API 路径 / Tab key，创建后不可改）"
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="中文 Tab 名")
    host_ledger_code: Mapped[str] = mapped_column(
        String(48), nullable=False, comment="挂到哪个台账页面（= LedgerSpec.code，决定可见性）"
    )
    ds_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="绑定的 ds_datasource.id（无物理外键）")
    sql_text: Mapped[str] = mapped_column(
        Text(20000), nullable=False, comment="只读查询语句（首尾已归一、至多去掉一个结尾分号）"
    )
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")
    default_sort: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="默认排序列（别名，可带 - 前缀；空=按源库返回顺序）"
    )
    max_rows: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_MAX_ROWS,
        server_default=str(DEFAULT_MAX_ROWS),
        comment="单页行数上限（100~50000，生效值还要取 min(全局硬顶)）",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1", comment="停用后 Tab 不出现（配置页仍可见）"
    )
    sort: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="宿主页面 Tab 栏内顺序"
    )
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="最近一次试跑时间(UTC)"
    )
    last_verified_ok: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, comment="最近一次试跑是否成功（NULL=从未试跑）"
    )
    last_verified_msg: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="最近一次试跑错误摘要")
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建人")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="最后更新人")

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<LedgerDynamicDef {self.code} host={self.host_ledger_code} ds={self.ds_id}>"


class LedgerDynamicCol(PkMixin, Base):
    """列映射：SQL 结果列 → 中文表头 / 类型 / 显示 / 导出 / 排序 / 筛选。"""

    __tablename__ = "ledger_dynamic_col"
    __table_args__ = (
        UniqueConstraint("def_id", "alias", name="uk_ledger_dynamic_col_alias"),
        Index("idx_ledger_dynamic_col_def", "def_id"),
    )

    def_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="所属台账 ledger_dynamic_def.id")
    alias: Mapped[str] = mapped_column(String(64), nullable=False, comment="SQL 结果里的列名（原样匹配）")
    label: Mapped[str] = mapped_column(String(64), nullable=False, comment="中文标题（表头/导出/筛选项）")
    kind: Mapped[str] = mapped_column(String(16), nullable=False, comment="str/int/decimal/date/datetime/bool")
    visible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1", comment="列表是否显示（0=只导出）"
    )
    exportable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1", comment="是否导出"
    )
    sortable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", comment="是否可排序（进排序白名单）"
    )
    filter_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default=FILTER_NONE, server_default=FILTER_NONE, comment="none/exact/like"
    )
    sort: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="列顺序（前端/导出同源）"
    )
    hint: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="表头 tooltip（术语自解释）")

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<LedgerDynamicCol {self.alias} kind={self.kind}>"


#: 建表时给迁移/测试共用的表名（避免字符串散落）
TABLE_DEF = LedgerDynamicDef.__tablename__
TABLE_COL = LedgerDynamicCol.__tablename__


__all__ = ["TABLE_COL", "TABLE_DEF", "LedgerDynamicCol", "LedgerDynamicDef"]
