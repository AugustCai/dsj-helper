"""0023：角色授权撤销记录表（seed 不再重置管理员取消的默认菜单）

Revision ID: 0023_role_perm_revoked
Revises: 0022_ledger_tiansuan
Create Date: 2026-12-15

## 背景

api 容器每次启动都会执行 `alembic upgrade head && python -m app.cli seed`，
`seed_roles()` 会按 `ROLE_DEFAULT_CODES` 把内置角色（admin/leader/operator）
缺失的默认权限码重新补授（`want - current`）。因此管理员在「权限配置」里
取消勾选的默认菜单/页面/操作，下次部署会被重新加回来。

## 本迁移做什么

新建表 `sys_role_permission_revoked`：
- `(role_id, permission_code)` 联合主键：记录**经 `set_role_permissions` 显式撤销**的码；
- `idx_sys_rpr_role(role_id)`；
- 不建物理外键（全项目惯例）。

之后：
- `seed_roles()` 补齐默认授权时跳过墓碑里的码；新版本新增的权限码不在墓碑里，仍自动下发；
- 管理员重新勾选时删除对应墓碑；
- `seed_roles(reset_role_perms=True)` 清空该角色墓碑（恢复出厂默认）。

⚠️ 历史撤销无法追溯：本迁移之前被 seed 补回的授权无法区分来源，从本版本起生效。

## 幂等性

建表前先判断表是否存在，重复执行不报错（与 `0015` / `0022` 同口径）。

## downgrade

删表（缺表则跳过）。
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0023_role_perm_revoked"
down_revision = "0022_ledger_tiansuan"
branch_labels = None
depends_on = None

TABLE = "sys_role_permission_revoked"
IDX_ROLE = "idx_sys_rpr_role"


def _offline() -> bool:
    try:
        from alembic import context

        return context.is_offline_mode()
    except Exception:  # pragma: no cover - 防御性
        return False


def _has_table(bind, name: str) -> bool:
    if _offline():
        return False
    return name in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column(
            "role_id",
            sa.BigInteger().with_variant(sa.Integer, "sqlite"),
            primary_key=True,
            comment="角色 id",
        ),
        sa.Column("permission_code", sa.String(64), primary_key=True, comment="被管理员显式撤销的权限码"),
        comment="管理员显式撤销的内置默认授权（seed 跳过，不再补回）",
    )
    op.create_index(IDX_ROLE, TABLE, ["role_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, TABLE):
        op.drop_table(TABLE)
