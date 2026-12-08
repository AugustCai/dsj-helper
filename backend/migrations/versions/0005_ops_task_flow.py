"""0005：运维任务流程改造（docs/18）

Revision ID: 0005_ops_task_flow
Revises: 0004_ai_call_log_detail
Create Date: 2026-12-08

背景：`docs/18-运维任务流程改造方案.md` 把「运维任务」从协作文档升级为**工单闭环**：

- 任务分两类（`task_type = ops / project`），只有 `ops` 走 7 态流程；
- 反馈人结构化（三方人员无账号，用自由输入 + 可选 `reporter_user_id`）；
- 接收（`received`）与派发（`assign`）拆开，「谁创建谁负责」（D5）；
- `resolved` 超 7 天未确认自动通知组长兜底（D6，靠 `reminder_sent_at` 幂等）；
- 运维任务不再用 Markdown 正文，改为**节点处理记录**（`task_progress`，D13）。

变更：

## 1. `task` 表新增列（14 个，全部可空/带默认值，向后兼容）

| 列 | 类型 | 默认 | 说明 |
|----|------|------|------|
| task_type | VARCHAR(16) | 'ops' | 任务分类 ops/project |
| reporter_name | VARCHAR(64) | '' | 反馈人（三方支持，自由输入） |
| reporter_org | VARCHAR(128) | NULL | 反馈人所属 |
| reporter_contact | VARCHAR(128) | NULL | 联系方式 |
| reporter_user_id | BIGINT | NULL | 系统内用户可选关联 |
| received_by | BIGINT | NULL | 接收人（负责最终确认） |
| received_at | DATETIME | NULL | 接收时间 |
| assignee_id | BIGINT | NULL | 处理人 |
| assigned_at | DATETIME | NULL | 派发时间 |
| submitted_at | DATETIME | NULL | 提交完成时间 |
| confirmed_by | BIGINT | NULL | 确认人 |
| confirmed_at | DATETIME | NULL | 确认时间 |
| rejected_count | INT | 0 | 被打回次数 |
| reminder_sent_at | DATETIME | NULL | 超期兜底提醒已发送时间（D6 幂等） |

索引：`idx_task_status_submitted (status, submitted_at)` —— 兜底提醒按此扫描。

## 2. `task_progress` 新表（D13）

节点处理记录：每个流转动作自动生成一条，另有不改状态的「补记」（`action='process'`）。

## 3. `task_template.task_type`

VARCHAR(16) 默认 'project'（现有 3 个内置模板都是专项任务用的 Markdown 骨架）。

## 4. 历史状态映射（D3）

- `open` → `pending_receive`
- `in_progress` / `pending` → `processing`
- `draft` / `resolved` / `closed` 保持不变

## 5. 历史数据回填（尽力而为，取不到留空，**不伪造**）

- `assignee_id = owner_id`（历史上 owner_id 即主责/处理人），`assigned_at = updated_at`
- `received_by = COALESCE(created_by, owner_id)`（按「谁创建谁负责」D5 口径）
- `reminder_sent_at` **不回填**——历史超期 resolved 上线后会被提醒一次（预期行为，见 docs/18 §6.1 注意 2）

`0001` 用模型 metadata `create(checkfirst=True)` 建表，新装库会自动带上新列/新表；本迁移只服务已存在的库，
因此每一步都先检查存在性，可重复执行。
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Column, DateTime, Index, Integer, String, Text
from sqlalchemy.dialects.mysql import JSON as MySQLJSON

from alembic import op

revision = "0005_ops_task_flow"
down_revision = "0004_ai_call_log_detail"
branch_labels = None
depends_on = None

TASK_TABLE = "task"
PROGRESS_TABLE = "task_progress"
TEMPLATE_TABLE = "task_template"

TASK_TYPE_OPS = "ops"
TASK_TYPE_PROJECT = "project"

# (列名, 类型, 是否可空, server_default)
TASK_NEW_COLUMNS = [
    ("task_type", String(16), False, TASK_TYPE_OPS),
    ("reporter_name", String(64), False, ""),
    ("reporter_org", String(128), True, None),
    ("reporter_contact", String(128), True, None),
    ("reporter_user_id", BigInteger(), True, None),
    ("received_by", BigInteger(), True, None),
    ("received_at", DateTime(), True, None),
    ("assignee_id", BigInteger(), True, None),
    ("assigned_at", DateTime(), True, None),
    ("submitted_at", DateTime(), True, None),
    ("confirmed_by", BigInteger(), True, None),
    ("confirmed_at", DateTime(), True, None),
    ("rejected_count", Integer(), False, "0"),
    ("reminder_sent_at", DateTime(), True, None),
]

TASK_NEW_INDEXES = [
    ("idx_task_status_submitted", ["status", "submitted_at"]),
]

# 旧状态 → 新状态（docs/18 §6.1）
STATUS_MAP = {
    "open": "pending_receive",
    "in_progress": "processing",
    "pending": "processing",
}


def _table_names(bind) -> set[str]:
    from sqlalchemy import inspect as sa_inspect

    return set(sa_inspect(bind).get_table_names())


def _columns(bind, table: str) -> set[str]:
    from sqlalchemy import inspect as sa_inspect

    if table not in _table_names(bind):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(table)}


def _index_names(bind, table: str) -> set[str]:
    from sqlalchemy import inspect as sa_inspect

    if table not in _table_names(bind):
        return set()
    return {i["name"] for i in sa_inspect(bind).get_indexes(table)}


def _json_type():
    """JSON 列：MySQL 用原生 JSON，其余（SQLite）用通用 JSON。"""
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        return MySQLJSON()
    from sqlalchemy import JSON

    return JSON()


def _add_task_columns(bind) -> None:
    existing = _columns(bind, TASK_TABLE)
    if not existing:
        return
    for name, type_, nullable, server_default in TASK_NEW_COLUMNS:
        if name in existing:
            continue
        op.add_column(
            TASK_TABLE,
            Column(name, type_, nullable=nullable, server_default=server_default),
        )


def _create_progress_table(bind) -> None:
    if PROGRESS_TABLE in _table_names(bind):
        return
    op.create_table(
        PROGRESS_TABLE,
        Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True, comment="主键"),
        Column("task_id", BigInteger(), nullable=False, comment="任务 id"),
        Column("actor_id", BigInteger(), nullable=False, comment="操作人"),
        Column(
            "action",
            String(16),
            nullable=False,
            comment="receive/assign/start/process/submit/confirm/reject/reopen/cancel",
        ),
        Column("from_status", String(16), nullable=True, comment="动作前状态"),
        Column("to_status", String(16), nullable=True, comment="动作后状态（补记为 NULL）"),
        Column("content", Text(), nullable=True, comment="处理说明"),
        Column("file_ids", _json_type(), nullable=True, comment="本条记录截图 file_id 列表（≤5）"),
        Column("rejected_from", BigInteger(), nullable=True, comment="仅 reject：被打回的上一条记录 id"),
        Column("created_at", DateTime(), nullable=False, server_default=None, comment="创建时间(UTC)"),
        comment="运维任务节点处理记录（docs/18 §13.3）",
    )
    op.create_index("idx_task_progress_task_created", PROGRESS_TABLE, ["task_id", "created_at"])
    op.create_index("idx_task_progress_action", PROGRESS_TABLE, ["task_id", "action"])


def _add_template_task_type(bind) -> None:
    if "task_type" in _columns(bind, TEMPLATE_TABLE):
        return
    op.add_column(
        TEMPLATE_TABLE,
        Column("task_type", String(16), nullable=False, server_default=TASK_TYPE_PROJECT),
    )


def _migrate_status(bind) -> None:
    """旧 6 态 → 新 7 态（只动 open/in_progress/pending，其余保持不变）。"""
    for old, new in STATUS_MAP.items():
        op.execute(f"UPDATE {TASK_TABLE} SET status='{new}' WHERE status='{old}'")  # noqa: S608 - 内部常量


def _backfill(bind) -> None:
    """尽力而为回填（docs/18 §6.1）：取不到就留空，不伪造。"""
    existing = _columns(bind, TASK_TABLE)
    if "assignee_id" in existing:
        op.execute(
            f"UPDATE {TASK_TABLE} SET assignee_id=owner_id, assigned_at=updated_at "
            "WHERE status IN ('processing','resolved','closed') AND assignee_id IS NULL AND owner_id IS NOT NULL"  # noqa: S608
        )
    if "received_by" in existing:
        op.execute(
            f"UPDATE {TASK_TABLE} SET received_by=COALESCE(created_by, owner_id), received_at=created_at "
            "WHERE status IN ('received','assigned','processing','resolved','closed') AND received_by IS NULL"  # noqa: S608
        )
    # 注意：reminder_sent_at 故意不回填（docs/18 §6.1 注意 2）


def upgrade() -> None:
    bind = op.get_bind()
    _add_task_columns(bind)
    for index_name, columns in TASK_NEW_INDEXES:
        if index_name in _index_names(bind, TASK_TABLE):
            continue
        op.create_index(index_name, TASK_TABLE, columns)
    _create_progress_table(bind)
    _add_template_task_type(bind)
    if TASK_TABLE in _table_names(bind):
        _migrate_status(bind)
        _backfill(bind)


def downgrade() -> None:
    bind = op.get_bind()
    for index_name, _cols in TASK_NEW_INDEXES:
        if index_name in _index_names(bind, TASK_TABLE):
            op.drop_index(index_name, table_name=TASK_TABLE)
    if "task_type" in _columns(bind, TEMPLATE_TABLE):
        op.drop_column(TEMPLATE_TABLE, "task_type")
    if PROGRESS_TABLE in _table_names(bind):
        for index_name in ("idx_task_progress_action", "idx_task_progress_task_created"):
            if index_name in _index_names(bind, PROGRESS_TABLE):
                op.drop_index(index_name, table_name=PROGRESS_TABLE)
        op.drop_table(PROGRESS_TABLE)
    # 状态映射不可逆（processing 的来源 in_progress/pending 已无法区分），仅按 D3 声明保留新状态
    existing = _columns(bind, TASK_TABLE)
    for name, *_rest in reversed(TASK_NEW_COLUMNS):
        if name in existing:
            op.drop_column(TASK_TABLE, name)
