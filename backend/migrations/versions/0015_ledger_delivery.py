"""0015：下发台账（docs/23 / docs/23a S2 首张台账）

Revision ID: 0015_ledger_delivery
Revises: 0014_unify_task_flow
Create Date: 2026-12-11

## 背景

`docs/23` 的「下发台账」是「台账管理」菜单下的第一张台账，也是
`docs/23a` 台账平台化框架（S1 已实施）的**首个真实业务**。

数据模型与业务字段由 `app/modules/ledger/specs/delivery.py` 的 `DELIVERY_SPEC` 声明；
本迁移**只建表 + 建索引**，不含任何数据搬迁（纯新建，风险最低）。

## 本迁移做什么

1. `ledger_delivery`（主表）
   - 业务列 10 个：主题 / 接收方 / 接收方联系人 / 中文名称 / 英文名称 / 文件目录 /
     数据量 / 数据量单位 / 下发时间 / 备注
   - 审计列 4 个：`created_by` / `created_at` / `updated_by` / `updated_at`（来自 `LedgerBase`）
   - 索引：`delivered_at`（默认排序 + 区间筛选）、`subject`、`receiver`、`updated_at`
2. `ledger_delivery_task`（关联表，1 : N）
   - `PRIMARY KEY (ledger_id, task_id)`；`idx_..._task` 反查「任务挂在哪些台账」
   - **不建物理外键**（全项目惯例）：任务被业务删除时关联行保留，渲染时 join 不到 → 显示「任务已删除」；
     台账删除由 `service_base.delete_one()` 服务层显式清关联。

## 不做什么

- **不加软删除列**：docs/23 §1 R2 定案"删除即真删，靠审计留痕"；
- **不加 `is_primary` / `sort` 列**：docs/23 §10 Q4 定案"不分主次"，按 `created_at` 升序；
- **不加下发批次号**：docs/23 §10 Q5 定案本期不加。

## 幂等性

建表前先 `_has_table()` 判断，重复执行不会报错（与 `0013` 同口径）。

## downgrade

删关联表 → 删主表（先子后父，MySQL/SQLite 都安全；缺表则跳过）。
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0015_ledger_delivery"
down_revision = "0014_unify_task_flow"
branch_labels = None
depends_on = None

MAIN_TABLE = "ledger_delivery"
LINK_TABLE = "ledger_delivery_task"

IDX_DELIVERED = "idx_ledger_delivery_delivered"
IDX_SUBJECT = "idx_ledger_delivery_subject"
IDX_RECEIVER = "idx_ledger_delivery_receiver"
IDX_UPDATED = "idx_ledger_delivery_updated"
IDX_LINK_TASK = "idx_ledger_delivery_task_task"


def _offline() -> bool:
    """是否在 `alembic upgrade --sql` 离线模式（此时 bind 是 MockConnection，不能反射查表）。

    离线模式只用于"生成 SQL 冒烟检查方言语法"，**不能**做存在性判断（`sa.inspect` 会抛
    `NoInspectionAvailable`）。判据与 `0013` 完全一致。
    """
    try:
        from alembic import context

        return context.is_offline_mode()
    except Exception:  # pragma: no cover - 防御性
        return False


def _has_table(bind, name: str) -> bool:
    """表是否存在（离线模式下一律按"不存在"处理 = 全部建表，便于生成完整 DDL）。"""
    if _offline():
        return False
    return name in sa.inspect(bind).get_table_names()


def _pk_type(bind):
    """主键类型：MySQL BIGINT / SQLite INTEGER（与 `PkMixin` 的 `PK_TYPE` 口径一致）。

    直接写 `BigInteger` 时 SQLite 主键不会自增（项目已踩过，见 AGENTS.md §4.1）。
    """
    return sa.BigInteger().with_variant(sa.Integer, "sqlite")


# ====================================================================== upgrade
def upgrade() -> None:
    bind = op.get_bind()

    # ---------------------------------------------------------------- 1) 主表
    if not _has_table(bind, MAIN_TABLE):
        op.create_table(
            MAIN_TABLE,
            sa.Column("id", _pk_type(bind), primary_key=True, autoincrement=True, comment="主键"),
            # ---- 业务列（顺序与 DELIVERY_SPEC.fields 保持一致，便于对照）----
            sa.Column("subject", sa.String(255), nullable=False, comment="主题（台账行标题）"),
            sa.Column("receiver", sa.String(255), nullable=False, comment="接收方（外部单位，自由文本）"),
            sa.Column("receiver_contact", sa.String(128), nullable=True, comment="接收方联系人（姓名/电话/群名，自由文本）"),
            sa.Column("source_cn_name", sa.String(255), nullable=False, comment="推送数据源中文名称"),
            sa.Column("source_en_name", sa.String(128), nullable=False, comment="英文名称（库表/接口标识）"),
            sa.Column("file_path", sa.String(1024), nullable=False, comment="文件目录（下发落盘目录）"),
            sa.Column("volume", sa.BigInteger(), nullable=True, comment="数据量（数值）"),
            sa.Column(
                "volume_unit",
                sa.String(8),
                nullable=False,
                server_default="count",
                comment="数据量单位 count(条,默认)/wan(万条)/mb/gb/other",
            ),
            sa.Column("delivered_at", sa.DateTime(), nullable=False, comment="下发时间(UTC，只到日：北京时间当日 00:00)"),
            sa.Column("remark", sa.String(2000), nullable=True, comment="备注"),
            # ---- 审计列（LedgerBase）----
            sa.Column("created_by", sa.BigInteger(), nullable=True, comment="创建人"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
            sa.Column("updated_by", sa.BigInteger(), nullable=True, comment="最后更新人"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="最后更新时间(UTC)"),
            comment="下发台账（docs/23）",
        )
        op.create_index(IDX_DELIVERED, MAIN_TABLE, ["delivered_at"])
        op.create_index(IDX_SUBJECT, MAIN_TABLE, ["subject"])
        op.create_index(IDX_RECEIVER, MAIN_TABLE, ["receiver"])
        op.create_index(IDX_UPDATED, MAIN_TABLE, ["updated_at"])

    # ---------------------------------------------------------------- 2) 关联表
    if not _has_table(bind, LINK_TABLE):
        op.create_table(
            LINK_TABLE,
            sa.Column("ledger_id", sa.BigInteger(), primary_key=True, autoincrement=False, comment="台账 id"),
            sa.Column("task_id", sa.BigInteger(), primary_key=True, autoincrement=False, comment="挂接的 task.id"),
            sa.Column("created_by", sa.BigInteger(), nullable=True, comment="挂接人"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="挂接时间(UTC)"),
            comment="下发台账 ↔ 任务关联表（1:N，不分主次，不建物理外键）",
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
