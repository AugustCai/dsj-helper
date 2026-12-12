"""0016：任务停止 / 挂起 + 处理记录附件化（第 13 轮）

Revision ID: 0016_task_stop_suspend
Revises: 0015_ledger_delivery
Create Date: 2026-12-11

背景（用户需求原文）：
4. 添加任务停止功能，责任人或创建人可以直接关闭任务；
5. 添加任务挂起功能（添加挂起状态），责任人可以挂起任务，挂起后任务自动排到列表最后。

变更（**只增列**，向后兼容；无数据回填）：
- `task.suspended_at`  DATETIME NULL —— 挂起时间；空 = 未挂起
- `task.suspended_by`  BIGINT   NULL —— 挂起人
- `task.resume_status` VARCHAR(16) NULL —— 挂起前的状态（恢复时回到它；空按 processing）
- `task.stop_reason`   VARCHAR(16) NULL —— 本次闭环的来源：
    `confirm` 确认完成 / `stop` 直接停止 / `cancel` 创建人撤销。
    **历史数据保持 NULL**（= 未知来源），不应回填——2016 之前的 confirmed_at 非空即 confirm，
    但回填会改动大量行且对报告口径没有收益，故留空由读取方按"有 confirmed_at 则 confirm"兜底。

状态枚举新增 `suspended`（**不需要 DDL**：`task.status` 本来就是 VARCHAR(16)，
其它枚举类字段同理；`task_progress.action` 也是 VARCHAR(16)，新动作 stop/suspend/resume
均不超过 16 字符，无需扩容）。

索引：
- `idx_task_suspended`（status, suspended_at）—— 列表"挂起的恒排最后"排序与挂起池筛选用。

> 处理记录附件上限从 5 提到 20 是**纯业务常量**（`service.MAX_PROGRESS_ATTACHMENTS`），
> `task_progress.file_ids` 是 JSON 列，不需要迁移。
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Column, DateTime, Index, String, inspect as sa_inspect

from alembic import op

revision = "0016_task_stop_suspend"
down_revision = "0015_ledger_delivery"
branch_labels = None
depends_on = None

TABLE = "task"
INDEX_NAME = "idx_task_suspended"


def _columns(bind, table: str) -> set[str]:
    if table not in set(sa_inspect(bind).get_table_names()):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(table)}


def upgrade() -> None:
    cols = _columns(op.get_bind(), TABLE)
    if not cols:  # pragma: no cover - task 表不存在时不处理
        return
    if "suspended_at" not in cols:
        op.add_column(TABLE, Column("suspended_at", DateTime(), nullable=True, comment="挂起时间(UTC)，空=未挂起"))
    if "suspended_by" not in cols:
        op.add_column(TABLE, Column("suspended_by", BigInteger(), nullable=True, comment="挂起人"))
    if "resume_status" not in cols:
        op.add_column(
            TABLE,
            Column("resume_status", String(16), nullable=True, comment="挂起前的状态（恢复时回到这里；空=processing）"),
        )
    if "stop_reason" not in cols:
        op.add_column(
            TABLE,
            Column("stop_reason", String(16), nullable=True, comment="closed 来源：confirm/stop/cancel（空=历史数据）"),
        )
    existing_idx = {i["name"] for i in sa_inspect(op.get_bind()).get_indexes(TABLE)}
    if INDEX_NAME not in existing_idx:
        op.create_index(INDEX_NAME, TABLE, ["status", "suspended_at"])


def downgrade() -> None:
    cols = _columns(op.get_bind(), TABLE)
    existing_idx = {i["name"] for i in sa_inspect(op.get_bind()).get_indexes(TABLE)} if cols else set()
    if INDEX_NAME in existing_idx:
        op.drop_index(INDEX_NAME, table_name=TABLE)
    for name in ("stop_reason", "resume_status", "suspended_by", "suspended_at"):
        if name in cols:
            op.drop_column(TABLE, name)
