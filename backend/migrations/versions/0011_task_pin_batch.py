"""0011：任务置顶 + 批量处理

Revision ID: 0011_task_pin_batch
Revises: 0010_access_control
Create Date: 2026-12-09

背景（需求）：
1. 任务列表要能**置顶**某条任务，并支持按「优先级 / 截止日期」排序（默认按这两项）；
2. 支持**批量处理**（接收 / 派发 / 确认 / 打回）勾选的任务。

变更（**只增**，向后兼容）：
- `task.pinned_at` DATETIME NULL —— 置顶时间；空=未置顶
- `task.pinned_by` BIGINT NULL  —— 置顶人（**置顶是用户维度**：每人置顶自己关心的任务，
  不影响别人的列表）
- 索引 `idx_task_pin`（pinned_at, pinned_by）便于"先按置顶再按其它字段"排序

> 排序本身（优先级/截止日期）不需要新列：`priority`(P1/P2/P3) 与 `due_at` 已存在，
> 本期在 service 层用 CASE 表达式把 P1<P2<P3 映射成可排序键（原来按字符串排，
> "P1" < "P2" 恰好成立但语义脆弱，且 null 截止时间需要固定放最后）。
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Column, DateTime, Index, inspect as sa_inspect

from alembic import op

revision = "0011_task_pin_batch"
down_revision = "0010_access_control"
branch_labels = None
depends_on = None

TABLE = "task"
INDEX_NAME = "idx_task_pin"


def _columns(bind, table: str) -> set[str]:
    if table not in set(sa_inspect(bind).get_table_names()):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(table)}


def upgrade() -> None:
    cols = _columns(op.get_bind(), TABLE)
    if not cols:  # pragma: no cover - task 表不存在时不处理
        return
    if "pinned_at" not in cols:
        op.add_column(TABLE, Column("pinned_at", DateTime(), nullable=True, comment="置顶时间(UTC)，空=未置顶"))
    if "pinned_by" not in cols:
        op.add_column(TABLE, Column("pinned_by", BigInteger(), nullable=True, comment="置顶人（用户维度置顶）"))
    existing_idx = {i["name"] for i in sa_inspect(op.get_bind()).get_indexes(TABLE)}
    if INDEX_NAME not in existing_idx:
        op.create_index(INDEX_NAME, TABLE, ["pinned_by", "pinned_at"])


def downgrade() -> None:
    cols = _columns(op.get_bind(), TABLE)
    existing_idx = {i["name"] for i in sa_inspect(op.get_bind()).get_indexes(TABLE)} if cols else set()
    if INDEX_NAME in existing_idx:
        op.drop_index(INDEX_NAME, table_name=TABLE)
    for name in ("pinned_by", "pinned_at"):
        if name in cols:
            op.drop_column(TABLE, name)
