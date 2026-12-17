"""0027：内置台账自定义字段（docs/33 P2）

Revision ID: 0027_ledger_custom_fields
Revises: 0026_ledger_builtin_config
Create Date: 2026-12-17

变更（纯建表 + 索引，幂等）：
- `ledger_custom_field`：自定义字段定义（`ledger_code + field_key` 唯一，`field_key` 自动 `cf_*` 不可改）；
- `ledger_custom_value`：自定义字段值（带类型键值表；`ledger_code + row_id + field_key` 唯一；按 `(ledger_code, field_key, val_*)` 建索引）；
- 无新增权限码（复用 `sys.ledger_setting.builtin_write` → `ledger_builtin:write`）；
- 不改主表结构、不建物理外键。
downgrade：删两张表。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision = "0027_ledger_custom_fields"
down_revision = "0026_ledger_builtin_config"
branch_labels = None
depends_on = None

TABLE_FIELD = "ledger_custom_field"
TABLE_VALUE = "ledger_custom_value"


def _has_table(bind, table: str) -> bool:
    try:
        return table in set(sa_inspect(bind).get_table_names())
    except Exception:  # noqa: BLE001
        return False


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, TABLE_FIELD):
        op.create_table(
            TABLE_FIELD,
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, comment="主键"),
            sa.Column("ledger_code", sa.String(48), nullable=False, comment="台账编码 LedgerSpec.code"),
            sa.Column("field_key", sa.String(48), nullable=False, comment="字段标识 cf_*（创建后不可改）"),
            sa.Column("label", sa.String(64), nullable=False, comment="显示名"),
            sa.Column("kind", sa.String(16), nullable=False, comment="str/int/date/datetime/choice/bool/text"),
            sa.Column("required", sa.Boolean(), nullable=False, server_default="0", comment="是否必填"),
            sa.Column("visible", sa.Boolean(), nullable=False, server_default="1", comment="是否显示"),
            sa.Column("sort", sa.Integer(), nullable=False, server_default="0", comment="显示顺序"),
            sa.Column("sortable", sa.Boolean(), nullable=False, server_default="1", comment="可排序"),
            sa.Column("filterable", sa.Boolean(), nullable=False, server_default="1", comment="可筛选"),
            sa.Column("searchable", sa.Boolean(), nullable=False, server_default="0", comment="进关键词搜索"),
            sa.Column("max_len", sa.Integer(), nullable=True, comment="str/text 最大长度"),
            sa.Column("min_value", sa.BigInteger(), nullable=True, comment="int 最小值"),
            sa.Column("max_value", sa.BigInteger(), nullable=True, comment="int 最大值"),
            sa.Column("pattern", sa.String(255), nullable=True, comment="str 正则"),
            sa.Column("choices_json", sa.Text(), nullable=True, comment="choice 选项 JSON"),
            sa.Column("hint", sa.String(200), nullable=True, comment="提示/说明"),
            sa.Column("default_value", sa.String(2000), nullable=True, comment="默认值（规范化文本）"),
            sa.Column("created_by", sa.BigInteger(), nullable=True, comment="创建人"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
            sa.Column("updated_by", sa.BigInteger(), nullable=True, comment="最后更新人"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="更新时间(UTC)"),
            sa.UniqueConstraint("ledger_code", "field_key", name="uk_ledger_custom_field_key"),
            comment="自定义字段定义（docs/33）",
        )
        op.create_index("idx_ledger_custom_field_ledger", TABLE_FIELD, ["ledger_code", "sort"])

    if not _has_table(bind, TABLE_VALUE):
        op.create_table(
            TABLE_VALUE,
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, comment="主键"),
            sa.Column("ledger_code", sa.String(48), nullable=False, comment="台账编码 LedgerSpec.code"),
            sa.Column("row_id", sa.BigInteger(), nullable=False, comment="主表记录 id（无物理外键）"),
            sa.Column("field_key", sa.String(48), nullable=False, comment="自定义字段标识 cf_*"),
            sa.Column("val_str", sa.String(2000), nullable=True, comment="str/text/choice 码值"),
            sa.Column("val_int", sa.BigInteger(), nullable=True, comment="int 数值 / bool 0|1"),
            sa.Column("val_dt", sa.DateTime(), nullable=True, comment="date/datetime UTC"),
            sa.UniqueConstraint("ledger_code", "row_id", "field_key", name="uk_ledger_custom_value_row"),
            comment="自定义字段值（带类型键值表，docs/33）",
        )
        op.create_index("idx_ledger_custom_value_lookup", TABLE_VALUE, ["ledger_code", "field_key"])
        op.create_index("idx_ledger_custom_value_int", TABLE_VALUE, ["ledger_code", "field_key", "val_int"])
        op.create_index("idx_ledger_custom_value_dt", TABLE_VALUE, ["ledger_code", "field_key", "val_dt"])


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, TABLE_VALUE):
        op.drop_table(TABLE_VALUE)
    if _has_table(bind, TABLE_FIELD):
        op.drop_table(TABLE_FIELD)
