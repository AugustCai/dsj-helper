"""0007：子任务备注与附件 + 主任务进度相关

Revision ID: 0007_subtask_note_files
Revises: 0006_task_subtask
Create Date: 2026-12-08

背景（docs/19 v1.1）：
- 子任务需要能写**备注**（处理过程补充说明）和**上传附件**（截图/日志等）；
- 「问题描述」改为可编辑 + 可加附件（复用 `file_object`，无需新列）。

变更（**只增列**，向后兼容）：
- `task_subtask.note` TEXT NULL —— 备注
- `task_subtask.file_ids` JSON NULL —— 附件 file_id 列表（≤10）

`0001` 用模型 metadata `create(checkfirst=True)` 建表，新装库自动带列；本迁移只服务已存在的库，可重复执行。
"""
from __future__ import annotations

from sqlalchemy import Column, Text

from alembic import op

revision = "0007_subtask_note_files"
down_revision = "0006_task_subtask"
branch_labels = None
depends_on = None

TABLE = "task_subtask"


def _columns(bind) -> set[str]:
    from sqlalchemy import inspect as sa_inspect

    if TABLE not in set(sa_inspect(bind).get_table_names()):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(TABLE)}


def _json_type():
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        from sqlalchemy.dialects.mysql import JSON as MySQLJSON

        return MySQLJSON()
    from sqlalchemy import JSON

    return JSON()


def upgrade() -> None:
    bind = op.get_bind()
    existing = _columns(bind)
    if not existing:
        return
    if "note" not in existing:
        op.add_column(TABLE, Column("note", Text(), nullable=True, comment="备注（处理过程中的补充说明）"))
    if "file_ids" not in existing:
        op.add_column(TABLE, Column("file_ids", _json_type(), nullable=True, comment="附件 file_id 列表（≤10）"))


def downgrade() -> None:
    bind = op.get_bind()
    existing = _columns(bind)
    for name in ("file_ids", "note"):
        if name in existing:
            op.drop_column(TABLE, name)
