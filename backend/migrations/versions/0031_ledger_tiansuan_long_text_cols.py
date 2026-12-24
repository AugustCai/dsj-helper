"""0031：天算台账 涉及资源 / 备注列放宽为 LONGTEXT

Revision ID: 0031_ledger_tiansuan_long_text_cols
Revises: 0030_erratum_long_text_cols
Create Date: 2026-12-22

## 背景

正式环境导入天算台账时，「涉及资源」「备注」文本偏长导致导入失败：
`0022` 建表时两列为 `VARCHAR(2000)`，且 `specs/tiansuan.py` 的 `FieldDef.max_len=2000`
会在应用层（导入 / 新建 / 编辑）先拦截。本迁移按业务要求把两列在 MySQL 上改为 `LONGTEXT`，
同时 spec 中的 `max_len` 放宽为 1_000_000（应用层保守上限，足以承接 Excel 单元格 32767 字上限
与长文本粘贴）。

- `involved_resources` 涉及资源：`LONGTEXT NOT NULL`（保持非空）
- `remark` 备注：`LONGTEXT NULL`（保持可空）

## 说明

- 仅 MySQL 执行 `MODIFY COLUMN`；SQLite 本身不校验 VARCHAR 长度，类型为 TEXT，跳过即可。
- `MODIFY COLUMN ... LONGTEXT` 幂等：重复执行无副作用；正式环境若已手工改过 LONGTEXT 也不受影响。
- downgrade 改回 `VARCHAR(2000)`；若库里已有超过 2000 字符的数据，MySQL 严格模式下会失败，
  属于数据不可回退，降级前需先清理超长数据。
"""
from __future__ import annotations

from alembic import op

revision = "0031_ledger_tiansuan_long_text_cols"
down_revision = "0030_erratum_long_text_cols"
branch_labels = None
depends_on = None

MAIN_TABLE = "ledger_tiansuan"

#: (列名, 注释, 是否可空, 降级列类型)
COLUMNS = (
    ("involved_resources", "涉及资源（多行文本）", False, "VARCHAR(2000) NOT NULL"),
    ("remark", "备注", True, "VARCHAR(2000) NULL"),
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    for column, comment, nullable, _old in COLUMNS:
        null_sql = "NULL" if nullable else "NOT NULL"
        op.execute(f"ALTER TABLE {MAIN_TABLE} MODIFY COLUMN {column} LONGTEXT {null_sql} COMMENT '{comment}'")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    for column, comment, _nullable, old_sql in COLUMNS:
        op.execute(f"ALTER TABLE {MAIN_TABLE} MODIFY COLUMN {column} {old_sql} COMMENT '{comment}'")
