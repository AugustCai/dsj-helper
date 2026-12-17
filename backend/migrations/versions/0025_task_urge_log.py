"""0025：任务催办记录表（手动催办 + 超期自动催办共用额度）

Revision ID: 0025_task_urge_log
Revises: 0024_user_token_version
Create Date: 2026-12-17

背景（需求）：
- 任务详情新增「催办」，仅任务负责人（`task.received_by`，接收人/责任人）可点，
  每个任务每天只能催办一次，通知处理人 / 协作人 / 未完成实施步骤的实施人；
- 超期任务由系统每天 08:00 自动催办一次；
- 同一任务同一自然日（Asia/Shanghai）最多催办一次，手动与系统自动共用额度；
  并发双击、worker 多实例/重跑均由唯一键 `(task_id, urge_date)` 兜住。

变更（纯建表，幂等）：
- 新建 `task_urge_log`：
  `id / task_id / urge_date DATE / source(manual|auto) / operator_id NULL /
   recipient_ids JSON / recipient_count / created_at(UTC)`
- 唯一约束 `uk_task_urge_task_date(task_id, urge_date)`；
- 索引 `idx_task_urge_task_created(task_id, created_at)`；
- 不建物理外键（全项目惯例）。

downgrade：删表（缺表跳过）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision = "0025_task_urge_log"
down_revision = "0024_user_token_version"
branch_labels = None
depends_on = None

TABLE = "task_urge_log"


def _has_table(bind, table: str) -> bool:
    try:
        return table in set(sa_inspect(bind).get_table_names())
    except Exception:  # noqa: BLE001 - 离线/无法反射时按"不存在"处理
        return False


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, comment="主键"),
        sa.Column("task_id", sa.BigInteger(), nullable=False, comment="任务 id"),
        sa.Column("urge_date", sa.Date(), nullable=False, comment="催办业务日（Asia/Shanghai 自然日）"),
        sa.Column("source", sa.String(16), nullable=False, server_default="manual", comment="manual/auto"),
        sa.Column("operator_id", sa.BigInteger(), nullable=True, comment="手动催办人；系统自动为空"),
        sa.Column("recipient_ids", sa.JSON(), nullable=True, comment="实际通知的收件人 id（去重后）"),
        sa.Column("recipient_count", sa.Integer(), nullable=False, server_default="0", comment="实际通知人数"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="催办时间(UTC)"),
        sa.UniqueConstraint("task_id", "urge_date", name="uk_task_urge_task_date"),
        comment="任务催办记录（每任务每日一条，手动/自动共用额度）",
    )
    op.create_index("idx_task_urge_task_created", TABLE, ["task_id", "created_at"])


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, TABLE):
        op.drop_table(TABLE)
