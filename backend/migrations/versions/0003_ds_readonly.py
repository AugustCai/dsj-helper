"""0003：数据源「只读账号」开关落库

Revision ID: 0003_ds_readonly
Revises: 0002_ops_calendar_batch
Create Date: 2026-12-07

背景：前端数据源表单早有「只读账号」开关（`form.readonly`），但后端 `ds_datasource` 没有该列，
请求体里的 `readonly` 被 Pydantic/SQLAlchemy 丢弃——开关保存后再打开永远是关的，配置不生效。

变更（**只增列**，向后兼容）：
- `ds_datasource.readonly` BOOLEAN NOT NULL DEFAULT 1：
  True → 巡检 / 连接测试 / 方言探测 / 对象列举 一律使用**只读会话**；
  False → 使用读写会话（仅运维明确声明该账号可写时关闭）。

存量数据取默认 1（只读）：安全侧收紧，不改变现有巡检结果（本系统生成的 SQL 本来就只读）。
`0001` 用模型 metadata `create(checkfirst=True)` 建表，新装库会自动带上该列；本迁移只服务已存在的库。
"""
from sqlalchemy import Boolean, Column

from alembic import op

revision = "0003_ds_readonly"
down_revision = "0002_ops_calendar_batch"
branch_labels = None
depends_on = None

TABLE = "ds_datasource"
COLUMN = "readonly"


def _has_column(bind, table: str, column: str) -> bool:
    from sqlalchemy import inspect as sa_inspect

    return any(c["name"] == column for c in sa_inspect(bind).get_columns(table))


def upgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, TABLE, COLUMN):
        return  # 新装库在 0001 建表时已带该列
    # server_default="1" 保证存量行取 1（只读）
    op.add_column(TABLE, Column(COLUMN, Boolean(), nullable=False, server_default="1"))


def downgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, TABLE, COLUMN):
        op.drop_column(TABLE, COLUMN)
