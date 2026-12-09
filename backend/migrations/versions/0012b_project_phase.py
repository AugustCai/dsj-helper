"""0012b：专项「期 / 里程碑」表（docs/20 §3.2）

Revision ID: 0012b_project_phase
Revises: 0012a_project_docs
Create Date: 2026-12-09

背景：专项中心一期（docs/20）引入「期（Phase）」——一段时间的任务**汇总门槛**
（不是工单内的实施步骤，粒度不同，见 docs/20 §3.2 末注）。

变更（**只增表**，向后兼容、**可重复执行**）：
- 新建 `project_phase`（同专项内 `phase_no` 唯一）。

说明：
- `0001_initial` 用模型 metadata 建表，新装库会自动带上本表；本迁移只服务已有库，
  因此**先判断表是否存在**再建，重复执行不会报错（与 `0006/0011` 同风格）。
- 不建外键（与 task 模块一致）；`task.task_phase_id` 由同批次的任务侧迁移负责，
  本迁移**不碰 task 表**。
- downgrade 只删表，不动任何业务数据（任务上的 `task_phase_id` 由任务侧迁移回滚）。
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Column, Date, DateTime, Index, Integer, MetaData, String, Table, Text, UniqueConstraint, inspect as sa_inspect

from alembic import op

revision = "0012b_project_phase"
down_revision = "0012a_project_docs"
branch_labels = None
depends_on = None

TABLE = "project_phase"


def _metadata() -> MetaData:
    # 只声明本表需要的最小列定义；主键类型统一 BigInteger（MySQL/SQLite 均可，SQLite 下 INTEGER PRIMARY KEY 自增由 Alembic 生成）
    md = MetaData()
    Table(
        TABLE,
        md,
        Column("id", BigInteger(), primary_key=True, autoincrement=True, comment="主键"),
        Column("project_id", BigInteger(), nullable=False, comment="所属专项"),
        Column("phase_no", Integer(), nullable=False, comment="期号（同专项内唯一，从 1 起）"),
        Column("name", String(64), nullable=False, comment="期名称"),
        Column("goal", String(512), nullable=True, comment="里程碑目标"),
        Column("acceptance", Text(), nullable=True, comment="验收标准/达成条件"),
        Column("start_at", Date(), nullable=True, comment="计划开始日期"),
        Column("end_at", Date(), nullable=True, comment="计划结束日期"),
        Column("status", String(16), nullable=False, server_default="planned", comment="planned/active/achieved/closed"),
        Column("kind", String(16), nullable=False, server_default="phase", comment="phase/maintenance"),
        Column("task_total", Integer(), nullable=False, server_default="0", comment="期内任务总数（冗余）"),
        Column("task_done", Integer(), nullable=False, server_default="0", comment="期内已闭环任务数（冗余）"),
        Column("progress", Integer(), nullable=False, server_default="0", comment="进度 0~100"),
        Column("achieved_at", DateTime(), nullable=True, comment="达成时间(UTC)"),
        Column("achieved_by", BigInteger(), nullable=True, comment="达成操作人"),
        Column("achieved_source", String(16), nullable=True, comment="auto/manual"),
        Column("summary_md", Text(), nullable=True, comment="期总结"),
        Column("created_by", BigInteger(), nullable=True, comment="创建人"),
        Column("created_at", DateTime(), nullable=True, comment="创建时间(UTC)"),
        Column("updated_at", DateTime(), nullable=True, comment="更新时间(UTC)"),
        UniqueConstraint("project_id", "phase_no", name="uk_project_phase_no"),
        Index("idx_project_phase_project", "project_id", "status", "phase_no"),
    )
    return md


def _table_exists(bind) -> bool:
    return TABLE in set(sa_inspect(bind).get_table_names())


def upgrade() -> None:
    bind = op.get_bind()
    if _table_exists(bind):
        return
    _metadata().create_all(bind=bind, tables=[_metadata().tables[TABLE]])


def downgrade() -> None:
    if _table_exists(op.get_bind()):
        op.drop_table(TABLE)
