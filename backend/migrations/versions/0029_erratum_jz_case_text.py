"""0029：勘误台账 JZ案件编号列放宽为 TEXT

Revision ID: 0029_erratum_jz_case_text
Revises: 0028_ledger_erratum
Create Date: 2026-12-17

## 背景

正式环境 `ledger_erratum.jz_case_no` 存在 1800+ 字符的数据（多个案件编号拼接）。
`0028` 建表时该列为 `VARCHAR(255)`，同时 `specs/erratum.py` 的 `FieldDef.max_len=255` 会在
应用层（导入 / 新建 / 编辑）先拦截；仅把数据库改成 TEXT 不够。本迁移把列类型改成 TEXT，
spec 中的 `max_len` 同步放宽到 16000（utf8mb4 下 TEXT 64KB 的保守字符上限）。

## 说明

- 仅 MySQL 执行 `MODIFY COLUMN`；SQLite 本身不校验 VARCHAR 长度，类型为 TEXT，跳过即可。
- `MODIFY COLUMN ... TEXT` 幂等：正式环境若已手工改过 TEXT，重复执行无副作用。
- downgrade 改回 `VARCHAR(255)`；若库里已有超过 255 字符的数据，MySQL 严格模式下会失败，
  属于数据不可回退，降级前需先清理超长数据。
"""
from __future__ import annotations

from alembic import op

revision = "0029_erratum_jz_case_text"
down_revision = "0028_ledger_erratum"
branch_labels = None
depends_on = None

MAIN_TABLE = "ledger_erratum"
COLUMN = "jz_case_no"
COMMENT = "JZ案件编号"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    op.execute(f"ALTER TABLE {MAIN_TABLE} MODIFY COLUMN {COLUMN} TEXT NULL COMMENT '{COMMENT}'")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    op.execute(f"ALTER TABLE {MAIN_TABLE} MODIFY COLUMN {COLUMN} VARCHAR(255) NULL COMMENT '{COMMENT}'")
