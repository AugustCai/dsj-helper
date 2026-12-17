"""0026：内置台账配置层（docs/33 P1）

Revision ID: 0026_ledger_builtin_config
Revises: 0025_task_urge_log
Create Date: 2026-12-17

变更清单（全部幂等，可反复执行）：
| # | 对象 | 变更 |
|---|------|------|
| 1 | `ledger_view_cfg`  | 新建（台账级显示配置：Tab 文案 / 默认排序覆盖） |
| 2 | `ledger_field_cfg` | 新建（内置字段显示名/显隐/顺序/排序筛选搜索开关覆盖） |
| 3 | `sys_permission`   | 补 1 个操作码 `ledger_builtin:write`（默认仅 admin，进 SYS_ONLY_CODES） |
| 4 | `sys_action`       | 补 1 个动作行（宿主页面 `sys.ledger_setting`） |

- **不改** `ledger_delivery` / `ledger_tiansuan` / 关联表结构；不动菜单/页面；
- **不预置任何台账配置行**：无配置 = spec 原行为；
- 不给任何内置角色授权（`ledger_builtin:write` 是系统专用码）；
- 不建物理外键（全项目惯例）；唯一约束写在 `create_table` 内（SQLite 兼容）；
- 不 import 应用代码：权限快照在文件内，测试与 `permission_def` 比对防漂移。

downgrade：删动作/权限码（含授权行）→ 删两张表。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision = "0026_ledger_builtin_config"
down_revision = "0025_task_urge_log"
branch_labels = None
depends_on = None

TABLE_VIEW = "ledger_view_cfg"
TABLE_FIELD = "ledger_field_cfg"

PAGE_KEY = "sys.ledger_setting"

# (code, name, perm_type, sort, description)
NEW_PERMISSION_CODES: tuple[tuple[str, str, str, int, str], ...] = (
    ("ledger_builtin:write", "配置内置台账", "action", 9205, "内置台账字段/显示/排序筛选配置（docs/33）"),
)

# (action_key, code, name, sort)
NEW_ACTIONS: tuple[tuple[str, str, str, int], ...] = (
    ("sys.ledger_setting.builtin_write", "ledger_builtin:write", "配置内置台账", 9205),
)


# ====================================================================== 通用小工具
def _table_names(bind) -> set[str]:
    try:
        return set(sa_inspect(bind).get_table_names())
    except Exception:  # noqa: BLE001 - 离线/无法反射时按"不存在"处理
        return set()


def _has_table(bind, table: str) -> bool:
    return table in _table_names(bind)


def _columns(bind, table: str) -> set[str]:
    if not _has_table(bind, table):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(table)}


def _scalar(bind, sql: str, **params):
    return bind.execute(sa.text(sql), params).scalar()


def _exec(bind, sql: str, **params) -> None:
    op.execute(sa.text(sql).bindparams(**params))


def _insert(bind, table: str, fields: dict) -> None:
    cols = _columns(bind, table)
    usable = {k: v for k, v in fields.items() if k in cols}
    if not usable:
        return
    placeholders = ", ".join(f":{k}" for k in usable)
    _exec(bind, f"INSERT INTO {table} ({', '.join(usable)}) VALUES ({placeholders})", **usable)


# ====================================================================== 1) 建表
def _create_tables(bind) -> None:
    if not _has_table(bind, TABLE_VIEW):
        op.create_table(
            TABLE_VIEW,
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, comment="主键"),
            sa.Column("ledger_code", sa.String(48), nullable=False, comment="台账编码 LedgerSpec.code"),
            sa.Column("tab_name", sa.String(64), nullable=True, comment="Tab 文案覆盖（NULL=spec.title）"),
            sa.Column("default_sort", sa.String(128), nullable=True, comment="默认排序覆盖（NULL=spec.default_sort）"),
            sa.Column("updated_by", sa.BigInteger(), nullable=True, comment="最后更新人"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="更新时间(UTC)"),
            sa.UniqueConstraint("ledger_code", name="uk_ledger_view_cfg_code"),
            comment="内置台账显示配置（docs/33）",
        )
        op.create_index("idx_ledger_view_cfg_updated", TABLE_VIEW, ["updated_at"])

    if not _has_table(bind, TABLE_FIELD):
        op.create_table(
            TABLE_FIELD,
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, comment="主键"),
            sa.Column("ledger_code", sa.String(48), nullable=False, comment="台账编码 LedgerSpec.code"),
            sa.Column("field_key", sa.String(64), nullable=False, comment="内置字段 key（spec.fields[].key）"),
            sa.Column("label", sa.String(64), nullable=True, comment="显示名覆盖（NULL=spec label）"),
            sa.Column("visible", sa.Boolean(), nullable=False, server_default="1", comment="显示开关"),
            sa.Column("sort", sa.Integer(), nullable=False, server_default="0", comment="显示顺序"),
            sa.Column("sortable", sa.Boolean(), nullable=True, comment="可排序覆盖（NULL=跟随 spec）"),
            sa.Column("filterable", sa.Boolean(), nullable=True, comment="可筛选覆盖（NULL=跟随 spec）"),
            sa.Column("searchable", sa.Boolean(), nullable=True, comment="可搜索覆盖（NULL=跟随 spec）"),
            sa.Column("updated_by", sa.BigInteger(), nullable=True, comment="最后更新人"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="更新时间(UTC)"),
            sa.UniqueConstraint("ledger_code", "field_key", name="uk_ledger_field_cfg_key"),
            comment="内置字段显示/行为覆盖（docs/33）",
        )
        op.create_index("idx_ledger_field_cfg_ledger", TABLE_FIELD, ["ledger_code"])


# ====================================================================== 2) 权限目录快照
def _ensure_permission_codes(bind) -> None:
    if not _has_table(bind, "sys_permission"):
        return
    for code, name, perm_type, sort, desc in NEW_PERMISSION_CODES:
        if _scalar(bind, "SELECT id FROM sys_permission WHERE code = :c", c=code):
            continue
        _insert(
            bind,
            "sys_permission",
            {
                "code": code,
                "name": name,
                "module": "ledger_builtin",
                "description": desc,
                "perm_type": perm_type,
                "deprecated": 0,
                "sort": sort,
            },
        )


def _ensure_actions(bind) -> None:
    if not _has_table(bind, "sys_action"):
        return
    for action_key, code, name, sort in NEW_ACTIONS:
        if _scalar(bind, "SELECT id FROM sys_action WHERE action_key = :k", k=action_key):
            continue
        _insert(
            bind,
            "sys_action",
            {
                "action_key": action_key,
                "page_key": PAGE_KEY,
                "code": code,
                "name": name,
                "description": None,
                "sort": sort,
                "source": "code",
            },
        )


# ====================================================================== upgrade / downgrade
def upgrade() -> None:
    bind = op.get_bind()
    _create_tables(bind)
    _ensure_permission_codes(bind)
    _ensure_actions(bind)


def downgrade() -> None:
    bind = op.get_bind()

    if _has_table(bind, "sys_action"):
        for action_key, _code, _name, _sort in NEW_ACTIONS:
            _exec(bind, "DELETE FROM sys_action WHERE action_key = :k", k=action_key)

    if _has_table(bind, "sys_permission"):
        codes = [c for c, _n, _t, _s, _d in NEW_PERMISSION_CODES]
        params = {f"c{i}": c for i, c in enumerate(codes)}
        placeholders = ", ".join(f":{k}" for k in params)
        if _has_table(bind, "sys_role_permission"):
            _exec(
                bind,
                "DELETE FROM sys_role_permission WHERE permission_id IN "
                f"(SELECT id FROM sys_permission WHERE code IN ({placeholders}))",
                **params,
            )
        _exec(bind, f"DELETE FROM sys_permission WHERE code IN ({placeholders})", **params)

    if _has_table(bind, TABLE_FIELD):
        indexes = {i["name"] for i in sa_inspect(bind).get_indexes(TABLE_FIELD)}
        if "idx_ledger_field_cfg_ledger" in indexes:
            op.drop_index("idx_ledger_field_cfg_ledger", table_name=TABLE_FIELD)
        op.drop_table(TABLE_FIELD)

    if _has_table(bind, TABLE_VIEW):
        indexes = {i["name"] for i in sa_inspect(bind).get_indexes(TABLE_VIEW)}
        if "idx_ledger_view_cfg_updated" in indexes:
            op.drop_index("idx_ledger_view_cfg_updated", table_name=TABLE_VIEW)
        op.drop_table(TABLE_VIEW)
