"""0002：告警合并批次 + 运维日历与排班 + 异步导入

Revision ID: 0002_ops_calendar_batch
Revises: 0001_initial
Create Date: 2026-12-05

变更（docs/04 §6/§9、docs/17、docs/10 §14）：
- 新增表：`alert_event_batch`、`ops_calendar`、`ops_holiday_import`、
  `ops_leave_request`、`ops_duty_shift`、`category_owner`、`import_job`
- 变更表 `alert`：新增 `batch_id`（所属合并批次）、`notify_targets`（通知对象快照）+ 索引 `idx_alert_batch`

**向后兼容原则**：只增表/只增列，不改不删已有列与索引（AGENTS.md §6.2 升级约定）。
"""
from alembic import op

revision = "0002_ops_calendar_batch"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

# 本版新增的整表（顺序无关：均无物理外键）
NEW_TABLES = [
    "alert_event_batch",
    "ops_holiday_import",
    "ops_calendar",
    "ops_leave_request",
    "ops_duty_shift",
    "category_owner",
    "import_job",
]

# 本版给已有表新增的列：(表名, 列名)
NEW_COLUMNS = [
    ("alert", "batch_id"),
    ("alert", "notify_targets"),
]


def upgrade() -> None:
    bind = op.get_bind()
    tables = metadata_holder()

    # 1) 新建整表
    for name in NEW_TABLES:
        table = tables.get(name)
        if table is None:  # 模型未登记（分阶段开发）→ 跳过，不阻塞其它迁移
            continue
        table.create(bind, checkfirst=True)

    # 2) 已有表补列（用 Alembic 反射拿到现有表结构再 add_column，避免 drop/create）
    from sqlalchemy import inspect

    insp = inspect(bind)
    existing_tables = set(insp.get_table_names())
    for table_name, col_name in NEW_COLUMNS:
        if table_name not in existing_tables:
            continue
        target = tables.get(table_name)
        if target is None or col_name not in target.c:
            continue
        existing_cols = {c["name"] for c in insp.get_columns(table_name)}
        if col_name in existing_cols:
            continue
        col = target.c[col_name]
        op.add_column(table_name, col)

    # 3) alert 表补索引（若列已存在）
    if "alert" in existing_tables:
        existing_idx = {i["name"] for i in insp.get_indexes("alert")}
        if "idx_alert_batch" not in existing_idx and "batch_id" in {
            c["name"] for c in insp.get_columns("alert")
        }:
            op.create_index("idx_alert_batch", "alert", ["batch_id", "status"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    from sqlalchemy import inspect

    insp = inspect(bind)
    existing_tables = set(insp.get_table_names())
    existing_idx = {i["name"] for i in insp.get_indexes("alert")} if "alert" in existing_tables else set()
    if "idx_alert_batch" in existing_idx:
        op.drop_index("idx_alert_batch", table_name="alert")
    for table_name, col_name in reversed(NEW_COLUMNS):
        if table_name not in existing_tables:
            continue
        existing_cols = {c["name"] for c in insp.get_columns(table_name)}
        if col_name in existing_cols:
            op.drop_column(table_name, col_name)
    tables = metadata_holder()
    for name in reversed(NEW_TABLES):
        table = tables.get(name)
        if table is not None:
            table.drop(bind, checkfirst=True)


def metadata_holder():
    """延迟导入：避免 Alembic 启动时循环依赖，并保证模型已注册。"""
    from app.db.base_import import metadata as _m

    return _m().tables
