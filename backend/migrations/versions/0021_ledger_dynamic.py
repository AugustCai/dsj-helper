"""0021：动态台账 · 定义层（docs/31 P1）

Revision ID: 0021_ledger_dynamic
Revises: 0020_sys_backup
Create Date: 2026-12-14

变更清单（全部幂等，可反复执行）：
| # | 对象 | 变更 |
|---|------|------|
| 1 | `ledger_dynamic_def` | 新建（台账定义，含 `host_ledger_code`） |
| 2 | `ledger_dynamic_col` | 新建（列映射） |
| 3 | `sys_menu`  | 补 `menu.sys.ledger_setting`（「系统管理」下，sort 99） |
| 4 | `sys_page`  | 补 `sys.ledger_setting`（页面） |
| 5 | `sys_action`| 补 4 个动作行（宿主页面 `sys.ledger_setting`） |
| 6 | `sys_permission` | 补 4 个操作码 `ledger_dynamic:read/write/delete/verify` |

**不预置任何台账**（无种子数据）：避免"配错了还以为是系统自带"（§5.5）。
**不给任何角色补授权**：4 个码都是系统专用（`SYS_ONLY_CODES`），默认只给 admin（admin 走 `is_admin` 短路）。

⚠️ **不 import 应用代码**：迁移必须能独立执行。页面/动作/权限码的字面量在本文件里是一份快照，
`tests/test_dynamic_ledger_settings.py` 会断言它与 `permission_def` / `ledger_dynamic` 一致，防止两处漂移。

⚠️ **两张表都不带物理外键**（与全项目一致）：`def_id` 的级联删除、`ds_id` 的引用检查都在服务层
（`config_service.delete_def()` / `datasource.service.delete_ds()`）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision = "0021_ledger_dynamic"
down_revision = "0020_sys_backup"
branch_labels = None
depends_on = None

TABLE_DEF = "ledger_dynamic_def"
TABLE_COL = "ledger_dynamic_col"

PAGE_KEY = "sys.ledger_setting"
MENU_KEY = "menu.sys.ledger_setting"
PARENT_MENU_KEY = "menu.system"
PAGE_PATH = "/system/ledger-settings"
PAGE_ROUTE = "sys-ledger-settings"
MENU_SORT = 99  # 落在 sys.log(98) 与 sys.report_template(100) 之间

# (code, name, perm_type, sort, description)
NEW_PERMISSION_CODES: tuple[tuple[str, str, str, int, str], ...] = (
    ("ledger_dynamic:read", "查看台账配置", "action", 9201, "动态台账（docs/31）"),
    ("ledger_dynamic:write", "新建 / 编辑 / 停用台账", "action", 9202, "决定「源库数据能否被搬到页面上」"),
    ("ledger_dynamic:delete", "删除台账定义", "action", 9203, "动态台账（docs/31）"),
    ("ledger_dynamic:verify", "试跑台账 SQL", "action", 9204, "在只读闸门下执行一次 SELECT"),
)

# (action_key, code, name, sort)
NEW_ACTIONS: tuple[tuple[str, str, str, int], ...] = (
    ("sys.ledger_setting.read", "ledger_dynamic:read", "查看台账配置", 9201),
    ("sys.ledger_setting.write", "ledger_dynamic:write", "新建 / 编辑 / 停用台账", 9202),
    ("sys.ledger_setting.delete", "ledger_dynamic:delete", "删除台账定义", 9203),
    ("sys.ledger_setting.verify", "ledger_dynamic:verify", "试跑台账 SQL", 9204),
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
    """按实际列拼 INSERT（兼容不同版本的表结构，严格模式下必须给全无默认值的列）。"""
    cols = _columns(bind, table)
    usable = {k: v for k, v in fields.items() if k in cols}
    if not usable:
        return
    placeholders = ", ".join(f":{k}" for k in usable)
    _exec(bind, f"INSERT INTO {table} ({', '.join(usable)}) VALUES ({placeholders})", **usable)


# ====================================================================== 1) 建表
def _create_tables(bind) -> None:
    if not _has_table(bind, TABLE_DEF):
        op.create_table(
            TABLE_DEF,
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, comment="主键"),
            sa.Column("code", sa.String(48), nullable=False, comment="台账编码 dl_xxx（API 路径/Tab key，不可改）"),
            sa.Column("name", sa.String(64), nullable=False, comment="中文 Tab 名"),
            sa.Column("host_ledger_code", sa.String(48), nullable=False, comment="挂到哪个台账页面（LedgerSpec.code）"),
            sa.Column("ds_id", sa.BigInteger(), nullable=False, comment="绑定的 ds_datasource.id（无物理外键）"),
            sa.Column("sql_text", sa.Text(20000), nullable=False, comment="只读查询语句"),
            sa.Column("description", sa.String(255), nullable=True, comment="说明"),
            sa.Column("default_sort", sa.String(64), nullable=True, comment="默认排序列别名（可带 - 前缀）"),
            sa.Column("max_rows", sa.Integer(), nullable=False, server_default="5000", comment="单页行数上限"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1", comment="停用后 Tab 不出现"),
            sa.Column("sort", sa.Integer(), nullable=False, server_default="0", comment="Tab 栏内顺序"),
            sa.Column("last_verified_at", sa.DateTime(), nullable=True, comment="最近试跑时间(UTC)"),
            sa.Column("last_verified_ok", sa.Boolean(), nullable=True, comment="最近试跑是否成功"),
            sa.Column("last_verified_msg", sa.String(512), nullable=True, comment="最近试跑错误摘要"),
            sa.Column("created_by", sa.BigInteger(), nullable=True, comment="创建人"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
            sa.Column("updated_by", sa.BigInteger(), nullable=True, comment="最后更新人"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="更新时间(UTC)"),
            # ⚠️ 唯一约束**写在 create_table 里**，不用 `op.create_unique_constraint`：
            #    后者在 SQLite（单测/开发库）上会报 "No support for ALTER of constraints"，
            #    迁移必须能在 SQLite 上跑通（`test_dynamic_ledger_settings.py::TestMigration0021`）。
            sa.UniqueConstraint("code", name="uk_ledger_dynamic_code"),
            sa.UniqueConstraint("host_ledger_code", "name", name="uk_ledger_dynamic_host_name"),
            comment="动态台账定义（docs/31）",
        )
        op.create_index("idx_ledger_dynamic_ds", TABLE_DEF, ["ds_id"])
        op.create_index("idx_ledger_dynamic_host", TABLE_DEF, ["host_ledger_code", "enabled", "sort"])

    if not _has_table(bind, TABLE_COL):
        op.create_table(
            TABLE_COL,
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, comment="主键"),
            sa.Column("def_id", sa.BigInteger(), nullable=False, comment="所属台账 id（无物理外键）"),
            sa.Column("alias", sa.String(64), nullable=False, comment="SQL 结果列名"),
            sa.Column("label", sa.String(64), nullable=False, comment="中文标题"),
            sa.Column("kind", sa.String(16), nullable=False, comment="str/int/decimal/date/datetime/bool"),
            sa.Column("visible", sa.Boolean(), nullable=False, server_default="1", comment="列表是否显示"),
            sa.Column("exportable", sa.Boolean(), nullable=False, server_default="1", comment="是否导出"),
            sa.Column("sortable", sa.Boolean(), nullable=False, server_default="0", comment="是否可排序"),
            sa.Column("filter_mode", sa.String(16), nullable=False, server_default="none", comment="none/exact/like"),
            sa.Column("sort", sa.Integer(), nullable=False, server_default="0", comment="列顺序"),
            sa.Column("hint", sa.String(200), nullable=True, comment="表头 tooltip"),
            sa.UniqueConstraint("def_id", "alias", name="uk_ledger_dynamic_col_alias"),
            comment="动态台账列映射（docs/31）",
        )
        op.create_index("idx_ledger_dynamic_col_def", TABLE_COL, ["def_id"])


# ====================================================================== 2) 菜单 / 页面 / 动作 / 权限码
def _ensure_menu(bind) -> None:
    if not _has_table(bind, "sys_menu"):
        return
    if _scalar(bind, "SELECT id FROM sys_menu WHERE menu_key = :k", k=MENU_KEY):
        return
    # 父分组不存在就不硬造一条悬空菜单（与 0019/0020 同一处理）
    if not _scalar(bind, "SELECT id FROM sys_menu WHERE menu_key = :k", k=PARENT_MENU_KEY):
        return
    _insert(
        bind,
        "sys_menu",
        {
            "menu_key": MENU_KEY,
            "parent_menu_key": PARENT_MENU_KEY,
            "title": "台账设置",
            "icon": "Tickets",
            "sort": MENU_SORT,
            "is_group": 0,
            "page_key": PAGE_KEY,
            "perm_code": f"menu:{MENU_KEY}",
            "status": 1,
            "source": "code",
            "is_builtin": 1,
            "is_dirty": 0,
        },
    )


def _ensure_page(bind) -> None:
    if not _has_table(bind, "sys_page"):
        return
    if _scalar(bind, "SELECT id FROM sys_page WHERE page_key = :k", k=PAGE_KEY):
        return
    if not _scalar(bind, "SELECT id FROM sys_menu WHERE menu_key = :k", k=MENU_KEY):
        return
    _insert(
        bind,
        "sys_page",
        {
            "page_key": PAGE_KEY,
            "menu_key": MENU_KEY,
            "path": PAGE_PATH,
            "route_name": PAGE_ROUTE,
            "module_key": "system",
            "name": "台账设置",
            "icon": "Tickets",
            "description": "动态台账：给已有台账页面挂只读 Tab（docs/31）",
            "status": 1,
            "source": "code",
            "is_dirty": 0,
        },
    )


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
                "module": "ledger_dynamic",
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
    _ensure_menu(bind)
    _ensure_page(bind)
    _ensure_permission_codes(bind)
    _ensure_actions(bind)


def downgrade() -> None:
    """删动作 → 页面 → 菜单 → 权限码（含授权行）→ 两张表。

    先清 `sys_role_permission` 里指向这 4 个码的授权，再删码本身；
    否则回滚到 0020 的老代码后会留下它不认识的授权行。
    """
    bind = op.get_bind()

    if _has_table(bind, "sys_action"):
        for action_key, _code, _name, _sort in NEW_ACTIONS:
            _exec(bind, "DELETE FROM sys_action WHERE action_key = :k", k=action_key)

    if _has_table(bind, "sys_page"):
        _exec(bind, "DELETE FROM sys_page WHERE page_key = :k", k=PAGE_KEY)

    if _has_table(bind, "sys_menu"):
        _exec(bind, "DELETE FROM sys_menu WHERE menu_key = :k", k=MENU_KEY)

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

    if _has_table(bind, TABLE_COL):
        indexes = {i["name"] for i in sa_inspect(bind).get_indexes(TABLE_COL)}
        if "idx_ledger_dynamic_col_def" in indexes:
            op.drop_index("idx_ledger_dynamic_col_def", table_name=TABLE_COL)
        op.drop_table(TABLE_COL)

    if _has_table(bind, TABLE_DEF):
        indexes = {i["name"] for i in sa_inspect(bind).get_indexes(TABLE_DEF)}
        for name in ("idx_ledger_dynamic_host", "idx_ledger_dynamic_ds"):
            if name in indexes:
                op.drop_index(name, table_name=TABLE_DEF)
        op.drop_table(TABLE_DEF)
