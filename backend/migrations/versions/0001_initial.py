"""initial schema：全部业务表（由模型 metadata 生成，MySQL 8.4）

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-04
"""
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

TABLES = [
    "sys_notify_config",
    "ai_call_log",
    "alert",
    "alert_event",
    "alert_rule",
    "alert_rule_template",
    "app_link",
    "audit_log",
    "board",
    "board_widget",
    "ds_datasource",
    "file_object",
    "inspect_job",
    "inspect_plan",
    "inspect_snapshot",
    "notify_log",
    "project",
    "project_member",
    "project_resource",
    "report",
    "resource",
    "resource_category",
    "resource_daily_metric",
    "resource_owner",
    "resource_state_event",
    "resource_tag",
    "sys_heartbeat",
    "sys_organization",
    "sys_permission",
    "sys_refresh_token",
    "sys_role",
    "sys_role_permission",
    "sys_user",
    "sys_user_role",
    "system_config",
    "tag",
    "task",
    "task_activity",
    "task_alert",
    "task_comment",
    "task_edit_lock",
    "task_edit_log",
    "task_member",
    "task_share",
    "task_template",
    "task_version",
]


def upgrade() -> None:
    bind = op.get_bind()
    for name in TABLES:
        table = metadata_holder()["tables"].get(name)
        if table is None:
            continue
        table.create(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    for name in reversed(TABLES):
        table = metadata_holder()["tables"].get(name)
        if table is not None:
            table.drop(bind, checkfirst=True)


def metadata_holder():
    """延迟导入：避免 Alembic 启动时循环依赖，并保证模型已注册。"""
    from app.db.base_import import metadata as _m

    return {"tables": _m().tables}


def _tables() -> list:
    return TABLES
