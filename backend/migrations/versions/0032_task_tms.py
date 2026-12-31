"""0032：工作任务对接第三方 TMS 任务管理系统（docs/34）

Revision ID: 0032_task_tms
Revises: 0031_tiansuan_longtext
Create Date: 2026-12-31

变更（全部幂等：列/表已存在则跳过）：
- `task` 新增 11 列（tms_task_id 唯一、tms_origin、tms_sync_state、tms_status、
  tms_progress_percent、tms_synced_at、tms_sync_hash、tms_snapshot、tms_sync_error、tms_received_date）
- `task_progress` 新增 source / tms_ref / tms_author / tms_percent
- 新建 `task_tms_sync_log`（业务同步日志 + outbox）
- 新建 `task_tms_user_map`（用户名称映射）
- 新建 `task_tms_api_log`（三方接口调用日志，append-only）

downgrade：删新增列与三张表（缺则跳过）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision = "0032_task_tms"
down_revision = "0031_tiansuan_longtext"
branch_labels = None
depends_on = None

TASK_COLS = [
    ("tms_task_id", sa.BigInteger()),
    ("tms_seq_no", sa.String(32)),
    ("tms_origin", sa.String(8)),
    ("tms_sync_state", sa.String(16)),
    ("tms_status", sa.String(24)),
    ("tms_progress_percent", sa.Integer()),
    ("tms_synced_at", sa.DateTime()),
    ("tms_sync_hash", sa.String(64)),
    ("tms_snapshot", sa.JSON()),
    ("tms_sync_error", sa.String(500)),
    ("tms_received_date", sa.Date()),
]
PROGRESS_COLS = [
    ("source", sa.String(8)),
    ("tms_ref", sa.String(64)),
    ("tms_author", sa.String(64)),
    ("tms_percent", sa.Integer()),
]


def _tables(bind) -> set[str]:
    try:
        return set(sa_inspect(bind).get_table_names())
    except Exception:  # noqa: BLE001
        return set()


def _cols(bind, table: str) -> set[str]:
    try:
        return {c["name"] for c in sa_inspect(bind).get_columns(table)}
    except Exception:  # noqa: BLE001
        return set()


def _idx(bind, table: str) -> set[str]:
    try:
        return {i["name"] for i in sa_inspect(bind).get_indexes(table)}
    except Exception:  # noqa: BLE001
        return set()


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)
    if "task" in tables:
        existing = _cols(bind, "task")
        for name, typ in TASK_COLS:
            if name in existing:
                continue
            not_null = name in ("tms_origin", "tms_sync_state")
            op.add_column(
                "task",
                sa.Column(
                    name,
                    typ,
                    nullable=not not_null,
                    server_default=sa.text("''") if not_null else None,
                ),
            )
        # 补 NOT NULL 默认值语义（新列允许 NULL 兜底历史行，但业务 new row 写 ''；MySQL 无法直接改 NOT NULL 安全→保留 nullable）
        idx = _idx(bind, "task")
        if "uk_task_tms_task_id" not in idx:
            try:
                op.create_index("uk_task_tms_task_id", "task", ["tms_task_id"], unique=True)
            except Exception:  # noqa: BLE001 - 重复索引 / 方言差异
                pass
        if "idx_task_tms_state" not in idx:
            op.create_index("idx_task_tms_state", "task", ["tms_sync_state"])

    if "task_progress" in tables:
        existing = _cols(bind, "task_progress")
        for name, typ in PROGRESS_COLS:
            if name in existing:
                continue
            if name == "source":
                op.add_column("task_progress", sa.Column("source", sa.String(8), nullable=False, server_default="local"))
            else:
                op.add_column("task_progress", sa.Column(name, typ, nullable=True))
        if "idx_task_progress_tms_ref" not in _idx(bind, "task_progress"):
            op.create_index("idx_task_progress_tms_ref", "task_progress", ["task_id", "tms_ref"])

    tables = _tables(bind)
    if "task_tms_sync_log" not in tables:
        op.create_table(
            "task_tms_sync_log",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("direction", sa.String(8), nullable=False),
            sa.Column("action", sa.String(24), nullable=False),
            sa.Column("task_id", sa.BigInteger(), nullable=True),
            sa.Column("tms_task_id", sa.BigInteger(), nullable=True),
            sa.Column("trigger", sa.String(8), nullable=False, server_default="manual"),
            sa.Column("local_action", sa.String(16), nullable=True),
            sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("next_retry_at", sa.DateTime(), nullable=True),
            sa.Column("http_status", sa.Integer(), nullable=True),
            sa.Column("biz_code", sa.Integer(), nullable=True),
            sa.Column("trace_id", sa.String(64), nullable=True),
            sa.Column("request_payload", sa.Text(), nullable=True),
            sa.Column("response_summary", sa.Text(), nullable=True),
            sa.Column("error_msg", sa.String(500), nullable=True),
            sa.Column("duration_ms", sa.Integer(), nullable=True),
            sa.Column("operator_id", sa.BigInteger(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            comment="三方任务系统同步日志（兼 outbox）",
        )
        op.create_index("idx_tms_log_task", "task_tms_sync_log", ["task_id", "created_at"])
        op.create_index("idx_tms_log_status", "task_tms_sync_log", ["status", "next_retry_at"])
        op.create_index("idx_tms_log_time", "task_tms_sync_log", ["created_at"])
        op.create_index("idx_tms_log_trace", "task_tms_sync_log", ["trace_id"])

    tables = _tables(bind)
    if "task_tms_user_map" not in tables:
        op.create_table(
            "task_tms_user_map",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.BigInteger(), nullable=False),
            sa.Column("tms_name", sa.String(64), nullable=False),
            sa.Column("verified", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("verified_at", sa.DateTime(), nullable=True),
            sa.Column("updated_by", sa.BigInteger(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("user_id", name="uk_tms_user_map_user"),
            sa.UniqueConstraint("tms_name", name="uk_tms_user_map_name"),
            comment="本地用户 ↔ TMS 显示名映射",
        )
        op.create_index("idx_tms_user_map_tms_name", "task_tms_user_map", ["tms_name"])

    tables = _tables(bind)
    if "task_tms_api_log" not in tables:
        op.create_table(
            "task_tms_api_log",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("endpoint", sa.String(16), nullable=False),
            sa.Column("method", sa.String(8), nullable=False, server_default="POST"),
            sa.Column("url", sa.String(512), nullable=False, server_default=""),
            sa.Column("http_status", sa.Integer(), nullable=True),
            sa.Column("biz_code", sa.Integer(), nullable=True),
            sa.Column("ok", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("trace_id", sa.String(64), nullable=True),
            sa.Column("duration_ms", sa.Integer(), nullable=True),
            sa.Column("request_body", sa.Text(), nullable=True),
            sa.Column("response_body", sa.Text(), nullable=True),
            sa.Column("error_msg", sa.String(500), nullable=True),
            sa.Column("error_kind", sa.String(16), nullable=True),
            sa.Column("sync_log_id", sa.BigInteger(), nullable=True),
            sa.Column("task_id", sa.BigInteger(), nullable=True),
            sa.Column("operator_id", sa.BigInteger(), nullable=True),
            sa.Column("trigger", sa.String(8), nullable=False, server_default="manual"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            comment="TMS 开放接口调用日志",
        )
        op.create_index("idx_tms_api_log_time", "task_tms_api_log", ["created_at"])
        op.create_index("idx_tms_api_log_trace", "task_tms_api_log", ["trace_id"])
        op.create_index("idx_tms_api_log_task", "task_tms_api_log", ["task_id", "created_at"])
        op.create_index("idx_tms_api_log_sync", "task_tms_api_log", ["sync_log_id"])


def downgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)
    for t in ("task_tms_api_log", "task_tms_user_map", "task_tms_sync_log"):
        if t in tables:
            op.drop_table(t)
    if "task_progress" in tables:
        existing = _cols(bind, "task_progress")
        with op.batch_alter_table("task_progress") as batch:
            for name, _ in PROGRESS_COLS:
                if name in existing:
                    batch.drop_column(name)
    if "task" in tables:
        existing = _cols(bind, "task")
        idx = _idx(bind, "task")
        for name in ("uk_task_tms_task_id", "idx_task_tms_state"):
            if name in idx:
                try:
                    op.drop_index(name, table_name="task")
                except Exception:  # noqa: BLE001
                    pass
        with op.batch_alter_table("task") as batch:
            for name, _ in TASK_COLS:
                if name in existing:
                    batch.drop_column(name)
