"""0006：运维任务子任务（实施步骤）

Revision ID: 0006_task_subtask
Revises: 0005_ops_task_flow
Create Date: 2026-12-08

背景（docs/19）：运维任务被接收后，接收人需要把「问题描述」拆成若干**实施步骤**分别指派与跟进。
AI 可从问题描述自动拆分，也可由接收人手工增删改指派。

变更（**只增表**，向后兼容）：
- 新增 `task_subtask`：主任务 id / 标题 / 说明 / 处理人 / 状态（todo/doing/done/canceled）/ 排序 / 来源（ai/manual）/ 完成时间
- 索引：`idx_task_subtask_task (task_id, sort)`、`idx_task_subtask_assignee (assignee_id, status)`

`0001` 用模型 metadata `create(checkfirst=True)` 建表，新装库会自动带上该表；本迁移只服务已存在的库，
因此先检查存在性，可重复执行。
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Column, DateTime, Index, Integer, String, Text

from alembic import op

revision = "0006_task_subtask"
down_revision = "0005_ops_task_flow"
branch_labels = None
depends_on = None

TABLE = "task_subtask"

COLUMNS = [
    ("id", BigInteger().with_variant(Integer, "sqlite"), False, None),
    ("task_id", BigInteger(), False, None),
    ("title", String(255), False, None),
    ("detail", Text(), True, None),
    ("assignee_id", BigInteger(), True, None),
    ("status", String(16), False, "todo"),
    ("sort", Integer(), False, "0"),
    ("source", String(16), False, "manual"),
    ("created_by", BigInteger(), True, None),
    ("finished_at", DateTime(), True, None),
    ("created_at", DateTime(), False, None),
    ("updated_at", DateTime(), False, None),
]

INDEXES = [
    ("idx_task_subtask_task", ["task_id", "sort"]),
    ("idx_task_subtask_assignee", ["assignee_id", "status"]),
]

COMMENTS = {
    "task_id": "主任务 id",
    "title": "步骤标题",
    "detail": "步骤说明（可空）",
    "assignee_id": "子任务处理人（可空=未指派）",
    "status": "todo/doing/done/canceled",
    "sort": "排序（升序）",
    "source": "ai/manual",
    "created_by": "创建人",
    "finished_at": "完成时间(UTC)",
}


def _table_names(bind) -> set[str]:
    from sqlalchemy import inspect as sa_inspect

    return set(sa_inspect(bind).get_table_names())


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE in _table_names(bind):
        return
    op.create_table(
        TABLE,
        *[
            Column(
                name,
                type_,
                primary_key=(name == "id"),
                autoincrement=(name == "id"),
                nullable=nullable,
                server_default=default,
                comment=COMMENTS.get(name),
            )
            for name, type_, nullable, default in COLUMNS
        ],
        comment="运维任务子任务（实施步骤，docs/19）",
    )
    for index_name, columns in INDEXES:
        op.create_index(index_name, TABLE, columns)


def downgrade() -> None:
    bind = op.get_bind()
    if TABLE not in _table_names(bind):
        return
    from sqlalchemy import inspect as sa_inspect

    existing = {i["name"] for i in sa_inspect(bind).get_indexes(TABLE)}
    for index_name, _cols in INDEXES:
        if index_name in existing:
            op.drop_index(index_name, table_name=TABLE)
    op.drop_table(TABLE)
