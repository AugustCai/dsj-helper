"""0010：权限模型三层化（菜单 / 页面 / 操作）

Revision ID: 0010_access_control
Revises: 0009_task_problem_review
Create Date: 2026-12-08

背景（DSJ_PERMISSION_REDESIGN_PLAN.md）：
- 菜单树原本写死在前端 `menuTree` 常量里，与后端权限码两份数据靠人肉同步 → 新增菜单必然漏配；
- 页面"能看"与"能改"共用一个码，无法区分"只读页面"；
- 一批接口只校验登录，导致"没页面权限也能直接调接口读数据"。

变更（**只增**，向后兼容）：
- 新表 `sys_menu`：菜单（分组 / 叶子），叶子通过 `page_key` 指向页面。侧栏一律由它渲染。
- 新表 `sys_page`：页面（被菜单指向，也是操作的宿主）。
- 新表 `sys_action`：操作（挂在页面上的可配置功能，权限码 = code）。
- `sys_permission` 加三列：`perm_type`（menu/page/action）、`deprecated`（下线标记，保留老授权）、`sort`。

数据（菜单树、页面、操作、内置角色默认授权）**不写在迁移里**：
启动命令 `alembic upgrade head && python -m app.cli seed` 的 seed 步骤幂等补齐，
与现有 `sys_permission` / `sys_role_permission` 的交付方式一致（AGENTS.md §6.2：只跑迁移 ≠ 数据就绪）。
"""
from __future__ import annotations

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, func, inspect as sa_inspect

from alembic import op

from app.core.dbtypes import PK_TYPE

revision = "0010_access_control"
down_revision = "0009_task_problem_review"
branch_labels = None
depends_on = None


def _tables(bind) -> set[str]:
    return set(sa_inspect(bind).get_table_names())


def _columns(bind, table: str) -> set[str]:
    if table not in _tables(bind):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    existing = _tables(bind)

    # ---------------------------------------------------------------- sys_menu
    if "sys_menu" not in existing:
        op.create_table(
            "sys_menu",
            Column("id", PK_TYPE, primary_key=True, autoincrement=True, comment="主键"),
            Column("menu_key", String(64), nullable=False, comment="如 menu.task / menu.task.list"),
            Column("parent_menu_key", String(64), nullable=True, comment="上级分组；空=顶层"),
            Column("title", String(64), nullable=False, comment="菜单文字"),
            Column("icon", String(32), nullable=True, comment="Element Plus 图标名"),
            Column("sort", Integer(), nullable=False, server_default="0", comment="排序"),
            Column("is_group", Boolean(), nullable=False, server_default="0", comment="1=分组"),
            Column("page_key", String(64), nullable=True, comment="叶子指向的页面"),
            Column("perm_code", String(64), nullable=False, comment="menu:<menu_key>"),
            Column("status", Integer(), nullable=False, server_default="1", comment="1启用 0停用"),
            Column("source", String(16), nullable=False, server_default="code", comment="code/ui"),
            Column("is_builtin", Boolean(), nullable=False, server_default="1", comment="内置不可删"),
            Column("is_dirty", Boolean(), nullable=False, server_default="0", comment="管理员改过→seed 不覆盖"),
            Column("created_at", DateTime(), nullable=False, server_default=func.now(), comment="创建时间(UTC)"),
            Column("updated_at", DateTime(), nullable=False, server_default=func.now(), comment="更新时间(UTC)"),
            comment="菜单树（权限重构：三层模型）",
        )
        op.create_index("uk_sys_menu_key", "sys_menu", ["menu_key"], unique=True)
        op.create_index("idx_sys_menu_parent", "sys_menu", ["parent_menu_key"])

    # ---------------------------------------------------------------- sys_page
    if "sys_page" not in existing:
        op.create_table(
            "sys_page",
            Column("id", PK_TYPE, primary_key=True, autoincrement=True, comment="主键"),
            Column("page_key", String(64), nullable=False, comment="如 task.list"),
            Column("menu_key", String(64), nullable=True, comment="对应菜单；空=不进侧栏的详情页"),
            Column("path", String(128), nullable=False, comment="前端路由路径"),
            Column("route_name", String(64), nullable=False, comment="前端路由名"),
            Column("module_key", String(32), nullable=False, comment="所属模块"),
            Column("name", String(64), nullable=False, comment="页面名称"),
            Column("icon", String(32), nullable=True, comment="图标名"),
            Column("description", String(255), nullable=True, comment="说明"),
            Column("status", Integer(), nullable=False, server_default="1", comment="1启用 0停用"),
            Column("source", String(16), nullable=False, server_default="code", comment="code/ui"),
            Column("is_dirty", Boolean(), nullable=False, server_default="0", comment="管理员改过"),
            Column("created_at", DateTime(), nullable=False, server_default=func.now()),
            Column("updated_at", DateTime(), nullable=False, server_default=func.now()),
            comment="页面目录（权限重构）",
        )
        op.create_index("uk_sys_page_key", "sys_page", ["page_key"], unique=True)
        op.create_index("idx_sys_page_menu", "sys_page", ["menu_key"])

    # ---------------------------------------------------------------- sys_action
    if "sys_action" not in existing:
        op.create_table(
            "sys_action",
            Column("id", PK_TYPE, primary_key=True, autoincrement=True, comment="主键"),
            Column("action_key", String(64), nullable=False, comment="如 task.detail.confirm"),
            Column("page_key", String(64), nullable=False, comment="宿主页面"),
            Column("code", String(64), nullable=False, comment="权限码"),
            Column("name", String(64), nullable=False, comment="操作名称"),
            Column("description", String(255), nullable=True, comment="说明"),
            Column("sort", Integer(), nullable=False, server_default="0"),
            Column("source", String(16), nullable=False, server_default="code", comment="code/ui"),
            Column("created_at", DateTime(), nullable=False, server_default=func.now()),
            Column("updated_at", DateTime(), nullable=False, server_default=func.now()),
            comment="操作目录（权限重构）",
        )
        op.create_index("uk_sys_action_key", "sys_action", ["action_key"], unique=True)
        op.create_index("idx_sys_action_page", "sys_action", ["page_key"])

    # ---------------------------------------------------------------- sys_permission 三列（只增）
    cols = _columns(bind, "sys_permission")
    if "perm_type" not in cols:
        op.add_column(
            "sys_permission",
            Column("perm_type", String(16), nullable=False, server_default="action", comment="menu/page/action"),
        )
    if "deprecated" not in cols:
        op.add_column(
            "sys_permission",
            Column("deprecated", Boolean(), nullable=False, server_default="0", comment="已下线（保留老授权）"),
        )
    if "sort" not in cols:
        op.add_column(
            "sys_permission",
            Column("sort", Integer(), nullable=False, server_default="0", comment="排序"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    cols = _columns(bind, "sys_permission")
    for name in ("sort", "deprecated", "perm_type"):
        if name in cols:
            op.drop_column("sys_permission", name)
    tables = _tables(bind)
    for table, indexes in (
        ("sys_action", ["uk_sys_action_key", "idx_sys_action_page"]),
        ("sys_page", ["uk_sys_page_key", "idx_sys_page_menu"]),
        ("sys_menu", ["uk_sys_menu_key", "idx_sys_menu_parent"]),
    ):
        if table not in tables:
            continue
        existing = {i["name"] for i in sa_inspect(bind).get_indexes(table)}
        for idx in indexes:
            if idx in existing:
                op.drop_index(idx, table_name=table)
        op.drop_table(table)
