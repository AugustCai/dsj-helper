"""0008：子任务多实施人

Revision ID: 0008_subtask_multi_assignee
Revises: 0007_subtask_note_files
Create Date: 2026-12-08

背景（docs/19 v1.4）：子任务的一个步骤常常需要多人协作（如"联系 DBA"要 DBA + 运维一起跟），
原 `assignee_id` 只能填 1 人。

变更（**只增列 + 回填**，向后兼容）：
- `task_subtask.assignee_ids` JSON NULL —— 实施人 id 列表
- 回填：`assignee_ids = [assignee_id]`（有单人的老数据）

约定：
- `assignee_ids` 是**权威字段**；`assignee_id` 保留为**首个实施人**（兼容旧代码/旧接口/报表按单人统计）；
- 两者由 service 层双写，**不要只写其中一个**。
"""
from __future__ import annotations

import json

from sqlalchemy import Column, text

from alembic import op

revision = "0008_subtask_multi_assignee"
down_revision = "0007_subtask_note_files"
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
    if "assignee_ids" not in existing:
        op.add_column(TABLE, Column("assignee_ids", _json_type(), nullable=True, comment="子任务实施人 id 列表（多选）"))
        # 回填：把原来的单个 assignee_id 包成数组
        rows = bind.execute(text(f"SELECT id, assignee_id FROM {TABLE} WHERE assignee_id IS NOT NULL")).fetchall()  # noqa: S608
        for sid, aid in rows:
            payload = json.dumps([int(aid)])
            bind.execute(
                text(f"UPDATE {TABLE} SET assignee_ids = :v WHERE id = :i"),  # noqa: S608
                {"v": payload, "i": int(sid)},
            )


def downgrade() -> None:
    bind = op.get_bind()
    if "assignee_ids" in _columns(bind):
        op.drop_column(TABLE, "assignee_ids")
