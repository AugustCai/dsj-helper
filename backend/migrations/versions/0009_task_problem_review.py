"""0009：AI 评审问题描述（docs/19 §3.15）

Revision ID: 0009_task_problem_review
Revises: 0008_subtask_multi_assignee
Create Date: 2026-12-08

背景：
- 「问题描述」常常只有一句话，接单人拿到后缺影响范围/报错原文/期望结果，只能反复沟通；
- 本期在「问题描述」卡片右上角加**可选**的「AI 评审」：AI 逐条反问 → 用户逐条作答 → 直到 AI 判定清晰
  （或达 6 轮上限）→ 用户点「一键并入问题描述」才写回 `task.content_md`。

变更（**只增**，向后兼容）：
- 新表 `task_problem_review`：问答会话（每任务同时最多 1 条 active）；
- `task.problem_review_status` VARCHAR(16) NULL —— none/completed（历史数据回填为 none）；
- `task.problem_review_applied_at` DATETIME NULL —— 最近一次并入时间。

`0001` 用模型 metadata `create(checkfirst=True)` 建表，新装库自动带表与列；本迁移只服务已存在的库，可重复执行。
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, Column, DateTime, Integer, String, Text, inspect as sa_inspect, text

from alembic import op

revision = "0009_task_problem_review"
down_revision = "0008_subtask_multi_assignee"
branch_labels = None
depends_on = None

TABLE = "task_problem_review"
TASK_TABLE = "task"

COLUMNS = [
    ("id", BigInteger().with_variant(Integer, "sqlite"), False, None),
    ("task_id", BigInteger(), False, None),
    ("status", String(16), False, "active"),
    ("turn", Integer(), False, "0"),
    ("original_text", Text(), True, None),
    ("turns", None, True, None),  # JSON，类型按方言在 upgrade 里决定
    ("summary", Text(), True, None),
    ("merged_text", Text(), True, None),
    ("ai_model", String(64), True, None),
    ("degraded", Boolean(), False, "0"),
    ("created_by", BigInteger(), True, None),
    ("closed_at", DateTime(), True, None),
    ("created_at", DateTime(), False, None),
    ("updated_at", DateTime(), False, None),
]

INDEXES = [
    ("idx_problem_review_task", ["task_id", "created_at"]),
    ("idx_problem_review_status", ["task_id", "status"]),
]

COMMENTS = {
    "task_id": "主任务 id",
    "status": "active/done/applied/canceled",
    "turn": "已完成的问答轮次",
    "original_text": "评审开始时的问题描述快照",
    "turns": "问答记录 JSON",
    "summary": "AI 给出的澄清摘要",
    "merged_text": "建议的新问题描述全文",
    "ai_model": "最后一次调用的模型",
    "degraded": "是否曾降级",
    "created_by": "发起人",
    "closed_at": "结束时间(UTC)",
}


def _json_type():
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        from sqlalchemy.dialects.mysql import JSON as MySQLJSON

        return MySQLJSON()
    if bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import JSONB

        return JSONB()
    from sqlalchemy import JSON

    return JSON()


def _table_names(bind) -> set[str]:
    return set(sa_inspect(bind).get_table_names())


def _columns(bind, table: str) -> set[str]:
    if table not in _table_names(bind):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()

    # 1) 新表
    if TABLE not in _table_names(bind):
        op.create_table(
            TABLE,
            *[
                Column(
                    name,
                    (_json_type() if type_ is None else type_),
                    primary_key=(name == "id"),
                    autoincrement=(name == "id"),
                    nullable=nullable,
                    server_default=default,
                    comment=COMMENTS.get(name),
                )
                for name, type_, nullable, default in COLUMNS
            ],
            comment="AI 评审问题描述的问答会话（docs/19 §3.15）",
        )
        for index_name, columns in INDEXES:
            op.create_index(index_name, TABLE, columns)

    # 2) task 两列（只增）
    existing = _columns(bind, TASK_TABLE)
    if not existing:
        return
    if "problem_review_status" not in existing:
        op.add_column(
            TASK_TABLE,
            Column("problem_review_status", String(16), nullable=True, comment="问题描述澄清状态 none/completed"),
        )
    if "problem_review_applied_at" not in existing:
        op.add_column(TASK_TABLE, Column("problem_review_applied_at", DateTime(), nullable=True, comment="最近一次并入问题描述时间(UTC)"))

    # 3) 历史数据回填（只改 NULL，可重复执行）
    try:
        bind.execute(text(f"UPDATE {TASK_TABLE} SET problem_review_status = 'none' WHERE problem_review_status IS NULL"))
    except Exception:  # noqa: BLE001 - 回填失败不影响可用性（读取端已做空值兜底）
        pass


def downgrade() -> None:
    bind = op.get_bind()
    existing = _columns(bind, TASK_TABLE)
    for name in ("problem_review_applied_at", "problem_review_status"):
        if name in existing:
            op.drop_column(TASK_TABLE, name)
    if TABLE in _table_names(bind):
        db_indexes = {i["name"] for i in sa_inspect(bind).get_indexes(TABLE)}
        for index_name, _cols in INDEXES:
            if index_name in db_indexes:
                op.drop_index(index_name, table_name=TABLE)
        op.drop_table(TABLE)
