"""0022：天算台账（docs/23a §13 新增台账 SOP）

Revision ID: 0022_ledger_tiansuan
Revises: 0021_ledger_dynamic
Create Date: 2026-12-15

## 背景

「台账管理」菜单下新增第二张台账「天算台账」，按 `docs/23a` §13 的 7 步 SOP 接入
平台化框架。数据模型与业务字段由 `app/modules/ledger/specs/tiansuan.py` 的
`TIANSUAN_SPEC` 声明；本迁移**只建表 + 建索引**，不含任何数据搬迁（纯新建）。

## 本迁移做什么

1. `ledger_tiansuan`（主表）
   - 业务列 11 个：涉及单位 / 工作内容 / 涉及资源 / 资源数量 / 退回数量 /
     申请时间 / 授权时间 / 状态 / 申请人 / 审核人 / 备注
   - 审计列 4 个：`created_by` / `created_at` / `updated_by` / `updated_at`（来自 `LedgerBase`）
   - 索引：`applied_at`（默认排序 + 区间筛选）、`involved_unit`、`status`、`updated_at`
2. `ledger_tiansuan_task`（关联表，1 : N，只允许挂「数据授权」`ops_auth` 分类任务）
   - `PRIMARY KEY (ledger_id, task_id)`；`idx_..._task` 反查「任务挂在哪些台账」
   - **不建物理外键**（全项目惯例）

## 幂等性

建表前先 `_has_table()` 判断，重复执行不会报错（与 `0015` 同口径）。

## downgrade

删关联表 → 删主表（先子后父，MySQL/SQLite 都安全；缺表则跳过）。
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0022_ledger_tiansuan"
down_revision = "0021_ledger_dynamic"
branch_labels = None
depends_on = None

MAIN_TABLE = "ledger_tiansuan"
LINK_TABLE = "ledger_tiansuan_task"

IDX_APPLIED = "idx_ledger_tiansuan_applied"
IDX_UNIT = "idx_ledger_tiansuan_unit"
IDX_STATUS = "idx_ledger_tiansuan_status"
IDX_UPDATED = "idx_ledger_tiansuan_updated"
IDX_LINK_TASK = "idx_ledger_tiansuan_task_task"


def _offline() -> bool:
    """是否在 `alembic upgrade --sql` 离线模式（离线模式不能反射查表，一律按不存在处理）。"""
    try:
        from alembic import context

        return context.is_offline_mode()
    except Exception:  # pragma: no cover - 防御性
        return False


def _has_table(bind, name: str) -> bool:
    if _offline():
        return False
    return name in sa.inspect(bind).get_table_names()


def _pk_type(bind):
    """主键类型：MySQL BIGINT / SQLite INTEGER（SQLite 下 BIGINT 主键不会自增）。"""
    return sa.BigInteger().with_variant(sa.Integer, "sqlite")


# ====================================================================== upgrade
def upgrade() -> None:
    bind = op.get_bind()

    # ---------------------------------------------------------------- 1) 主表
    if not _has_table(bind, MAIN_TABLE):
        op.create_table(
            MAIN_TABLE,
            sa.Column("id", _pk_type(bind), primary_key=True, autoincrement=True, comment="主键"),
            # ---- 业务列（顺序与 TIANSUAN_SPEC.fields 保持一致，便于对照）----
            sa.Column("involved_unit", sa.String(255), nullable=False, comment="涉及单位"),
            sa.Column("work_content", sa.String(2000), nullable=False, comment="工作内容"),
            sa.Column("involved_resources", sa.String(2000), nullable=False, comment="涉及资源（多行文本）"),
            sa.Column("resource_count", sa.BigInteger(), nullable=True, comment="资源数量"),
            sa.Column("returned_count", sa.BigInteger(), nullable=True, comment="退回数量"),
            sa.Column("applied_at", sa.DateTime(), nullable=False, comment="申请时间(UTC，只到日：北京时间当日 00:00)"),
            sa.Column("authorized_at", sa.DateTime(), nullable=True, comment="授权时间(UTC，只到日；未授权为空)"),
            sa.Column(
                "status",
                sa.String(32),
                nullable=False,
                server_default="not_started",
                comment="状态 not_started(未开始,默认)/in_progress(进行中)/completed(已完成)",
            ),
            sa.Column("applicant", sa.String(128), nullable=False, comment="申请人"),
            sa.Column("reviewer", sa.String(128), nullable=True, comment="审核人"),
            sa.Column("remark", sa.String(2000), nullable=True, comment="备注"),
            # ---- 审计列（LedgerBase）----
            sa.Column("created_by", sa.BigInteger(), nullable=True, comment="创建人"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
            sa.Column("updated_by", sa.BigInteger(), nullable=True, comment="最后更新人"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="最后更新时间(UTC)"),
            comment="天算台账",
        )
        op.create_index(IDX_APPLIED, MAIN_TABLE, ["applied_at"])
        op.create_index(IDX_UNIT, MAIN_TABLE, ["involved_unit"])
        op.create_index(IDX_STATUS, MAIN_TABLE, ["status"])
        op.create_index(IDX_UPDATED, MAIN_TABLE, ["updated_at"])

    # ---------------------------------------------------------------- 2) 关联表
    if not _has_table(bind, LINK_TABLE):
        op.create_table(
            LINK_TABLE,
            sa.Column("ledger_id", sa.BigInteger(), primary_key=True, autoincrement=False, comment="台账 id"),
            sa.Column("task_id", sa.BigInteger(), primary_key=True, autoincrement=False, comment="挂接的 task.id"),
            sa.Column("created_by", sa.BigInteger(), nullable=True, comment="挂接人"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="挂接时间(UTC)"),
            comment="天算台账 ↔ 任务关联表（1:N，不分主次，不建物理外键）",
        )
        op.create_index(IDX_LINK_TASK, LINK_TABLE, ["task_id"])


# ====================================================================== downgrade
def downgrade() -> None:
    bind = op.get_bind()
    # 先子后父
    if _has_table(bind, LINK_TABLE):
        op.drop_table(LINK_TABLE)
    if _has_table(bind, MAIN_TABLE):
        op.drop_table(MAIN_TABLE)
