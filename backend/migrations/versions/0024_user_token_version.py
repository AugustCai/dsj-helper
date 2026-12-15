"""0024：用户令牌版本（强制下线 / 版本更新强制重登）

Revision ID: 0024_user_token_version
Revises: 0023_role_perm_revoked
Create Date: 2026-12-15

## 变更

1. `sys_user` 新增 `token_version INT NOT NULL DEFAULT 0`
   - 签发 JWT 时写入 `tv=token_version`；
   - 鉴权时与库中值比对，不一致 → 401（被强制下线）；
   - 管理员「用户列表 → 强制下线」、重置密码、禁用账号时 +1；
   - 令牌同时携带 `ver=APP_VERSION`，应用版本更新后旧令牌整体失效。

## 幂等性

加列前先检查列是否已存在，重复执行不会报错。

## downgrade

删除 `sys_user.token_version` 列（不存在则跳过）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision = "0024_user_token_version"
down_revision = "0023_role_perm_revoked"
branch_labels = None
depends_on = None

TABLE = "sys_user"
COLUMN = "token_version"


def _has_column(bind, table: str, column: str) -> bool:
    try:
        insp = sa_inspect(bind)
        if table not in insp.get_table_names():
            return False
        return any(c["name"] == column for c in insp.get_columns(table))
    except Exception:  # pragma: no cover - 离线/无法反射时按不存在处理
        return False


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind, TABLE, COLUMN):
        op.add_column(
            TABLE,
            sa.Column(
                COLUMN,
                sa.Integer(),
                nullable=False,
                server_default="0",
                comment="令牌版本（强制下线时 +1）",
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, TABLE, COLUMN):
        op.drop_column(TABLE, COLUMN)
