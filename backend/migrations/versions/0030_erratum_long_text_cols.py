"""0030：勘误台账人员编号 / 案件编号列放宽为 TEXT（其余 4 列）

Revision ID: 0030_erratum_long_text_cols
Revises: 0029_erratum_jz_case_text
Create Date: 2026-12-17

## 背景

业务要求 JS人员编号、JZ人员编号、JZ案件编号、DZ人员编号、DZ案件编号 全部改为 TEXT。
JZ案件编号（`jz_case_no`）已在 `0029_erratum_jz_case_text` 改为 TEXT；本迁移补齐其余 4 列：

- `js_person_no`  JS人员编号
- `jz_person_no`  JZ人员编号
- `dz_person_no`  DZ人员编号
- `dz_case_no`    DZ案件编号

同时 `specs/erratum.py` 中这 5 个字段的 `FieldDef.max_len` 统一放宽为 16000
（utf8mb4 下 TEXT 64KB 的保守字符上限），否则导入 / 新建 / 编辑仍会被应用层 255 拦截。

## 说明

- 仅 MySQL 执行 `MODIFY COLUMN`；SQLite 本身不校验 VARCHAR 长度，类型为 TEXT，跳过即可。
- `MODIFY COLUMN ... TEXT` 幂等：重复执行无副作用。
- downgrade 改回 `VARCHAR(255)`；若库里已有超过 255 字符的数据，MySQL 严格模式下会失败，
  属于数据不可回退，降级前需先清理超长数据。
"""
from __future__ import annotations

from alembic import op

revision = "0030_erratum_long_text_cols"
down_revision = "0029_erratum_jz_case_text"
branch_labels = None
depends_on = None

MAIN_TABLE = "ledger_erratum"
COLUMNS = (
    ("js_person_no", "JS人员编号"),
    ("jz_person_no", "JZ人员编号"),
    ("dz_person_no", "DZ人员编号"),
    ("dz_case_no", "DZ案件编号"),
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    for column, comment in COLUMNS:
        op.execute(f"ALTER TABLE {MAIN_TABLE} MODIFY COLUMN {column} TEXT NULL COMMENT '{comment}'")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    for column, comment in COLUMNS:
        op.execute(f"ALTER TABLE {MAIN_TABLE} MODIFY COLUMN {column} VARCHAR(255) NULL COMMENT '{comment}'")
