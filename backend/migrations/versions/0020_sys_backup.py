"""0020：数据安全备份（docs/29）

Revision ID: 0020_sys_backup
Revises: 0019_menu_reorg_settings
Create Date: 2026-12-12

变更清单（全部幂等）：
| # | 对象 | 变更 |
|---|------|------|
| 1 | `sys_backup_job` | 新建表（备份队列 + 结果，一张表） |
| 2 | `sys_permission` | 补 `backup:view/create/download/delete/config` 五个操作码 |
| 3 | `sys_page`       | 补 `sys.backup`（Tab 页，`menu_key='menu.sys.settings'`） |
| 4 | `sys_action`     | 补五个动作行（宿主页面 `sys.backup`） |

**本迁移不动任何既有表的列**（纯建表 + 插数据），升级期间不会 ALTER 大表。

⚠️ **不 import 应用代码**：迁移必须能独立执行。五个权限码/动作的字面量在本文件里是一份快照，
`tests/test_backup_migration.py` 会断言它与 `permission_def` 一致，防止两处漂移。

⚠️ **不给任何角色补授权**：五个码都是 `SYS_ONLY_CODES`（默认只给 admin），
admin 的授权由 `is_admin` 短路 + seed 的 `ROLE_DEFAULT_CODES` 补齐，
误给 leader/operator 等于把整库快照的下载权放出去。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision = "0020_sys_backup"
down_revision = "0019_menu_reorg_settings"
branch_labels = None
depends_on = None

TABLE = "sys_backup_job"
PAGE_KEY = "sys.backup"
PAGE_PATH = "/system/settings?tab=backup"
PAGE_ROUTE = "sys-backup"
SETTINGS_MENU_KEY = "menu.sys.settings"

# (code, name, perm_type, sort, description)
NEW_PERMISSION_CODES: tuple[tuple[str, str, str, int, str], ...] = (
    ("backup:view", "查看备份列表", "action", 9101, "数据备份（docs/29）"),
    ("backup:create", "立即备份", "action", 9102, "数据备份（docs/29）"),
    ("backup:download", "下载备份", "action", 9103, "整库快照，含敏感数据"),
    ("backup:delete", "删除备份", "action", 9104, "数据备份（docs/29）"),
    ("backup:config", "定时备份设置", "action", 9105, "数据备份（docs/29）"),
)

# (action_key, code, name, sort)
NEW_ACTIONS: tuple[tuple[str, str, str, int], ...] = (
    ("sys.backup.read", "backup:view", "查看备份列表", 9101),
    ("sys.backup.create", "backup:create", "立即备份", 9102),
    ("sys.backup.download", "backup:download", "下载备份", 9103),
    ("sys.backup.delete", "backup:delete", "删除备份", 9104),
    ("sys.backup.config", "backup:config", "定时备份设置", 9105),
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


# ====================================================================== 1) 建表
def _create_table(bind) -> None:
    if _has_table(bind, TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, comment="主键"),
        sa.Column("filename", sa.String(255), nullable=False, comment="产物文件名 db_YYYYMMDD_HHMMSS.sql.gz"),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued", comment="queued/running/success/failed"),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True, comment="产物大小（完成后回填）"),
        sa.Column("duration_ms", sa.Integer(), nullable=True, comment="耗时（毫秒）"),
        sa.Column("error_msg", sa.String(500), nullable=True, comment="失败原因"),
        sa.Column("triggered_by", sa.BigInteger(), nullable=True, comment="触发人 user_id；空=系统/脚本"),
        sa.Column("trigger_source", sa.String(16), nullable=False, server_default="manual", comment="manual/scheduled/upgrade/cli"),
        sa.Column("note", sa.String(255), nullable=True, comment="备注"),
        sa.Column("started_at", sa.DateTime(), nullable=True, comment="开始时间(UTC)"),
        sa.Column("finished_at", sa.DateTime(), nullable=True, comment="结束时间(UTC)"),
        sa.Column("worker_id", sa.String(64), nullable=True, comment="执行实例 host:pid"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="创建时间(UTC)"),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), comment="更新时间(UTC)"),
        comment="数据库备份任务（docs/29）",
    )
    op.create_index("idx_sys_backup_status_created", TABLE, ["status", "created_at"])


# ====================================================================== 2) 权限码
def _ensure_permission_codes(bind) -> None:
    if not _has_table(bind, "sys_permission"):
        return
    cols = _columns(bind, "sys_permission")
    for code, name, perm_type, sort, desc in NEW_PERMISSION_CODES:
        if _scalar(bind, "SELECT id FROM sys_permission WHERE code = :c", c=code):
            continue
        fields = {
            "code": code,
            "name": name,
            "module": "system",
            "description": desc,
            "perm_type": perm_type,
            "deprecated": 0,
            "sort": sort,
        }
        # 不同版本 sys_permission 的列不完全一样，按实际列拼 INSERT（严格模式下必须给全无默认值的列）
        usable = {k: v for k, v in fields.items() if k in cols}
        placeholders = ", ".join(f":{k}" for k in usable)
        _exec(bind, f"INSERT INTO sys_permission ({', '.join(usable)}) VALUES ({placeholders})", **usable)


# ====================================================================== 3) 页面
def _ensure_page(bind) -> None:
    if not _has_table(bind, "sys_page"):
        return
    if _scalar(bind, "SELECT id FROM sys_page WHERE page_key = :k", k=PAGE_KEY):
        return
    # 宿主菜单不存在就不硬造一条悬空页面（与 0019 的 `_ensure_settings_menu` 同一处理）
    if not _scalar(bind, "SELECT id FROM sys_menu WHERE menu_key = :k", k=SETTINGS_MENU_KEY):
        return
    cols = _columns(bind, "sys_page")
    fields = {
        "page_key": PAGE_KEY,
        "menu_key": SETTINGS_MENU_KEY,
        "path": PAGE_PATH,
        "route_name": PAGE_ROUTE,
        "module_key": "system",
        "name": "数据备份",
        "icon": "FolderOpened",
        "description": "数据库手动/定时备份，升级前安全网",
        "status": 1,
        "source": "code",
        "is_dirty": 0,
    }
    usable = {k: v for k, v in fields.items() if k in cols}
    placeholders = ", ".join(f":{k}" for k in usable)
    _exec(bind, f"INSERT INTO sys_page ({', '.join(usable)}) VALUES ({placeholders})", **usable)


# ====================================================================== 4) 动作
def _ensure_actions(bind) -> None:
    if not _has_table(bind, "sys_action"):
        return
    cols = _columns(bind, "sys_action")
    for action_key, code, name, sort in NEW_ACTIONS:
        if _scalar(bind, "SELECT id FROM sys_action WHERE action_key = :k", k=action_key):
            continue
        fields = {
            "action_key": action_key,
            "page_key": PAGE_KEY,
            "code": code,
            "name": name,
            "description": None,
            "sort": sort,
            "source": "code",
        }
        usable = {k: v for k, v in fields.items() if k in cols}
        placeholders = ", ".join(f":{k}" for k in usable)
        _exec(bind, f"INSERT INTO sys_action ({', '.join(usable)}) VALUES ({placeholders})", **usable)


# ====================================================================== upgrade / downgrade
def upgrade() -> None:
    bind = op.get_bind()
    _create_table(bind)
    _ensure_permission_codes(bind)
    _ensure_page(bind)
    _ensure_actions(bind)


def downgrade() -> None:
    """删动作 → 删页面 → 删权限码 → 删表。

    先清 `sys_role_permission` 里指向这五个码的授权（外键/悬空码都挡路），
    再删码本身；否则回滚到 0019 的老代码后会留下它不认识的授权行。
    """
    bind = op.get_bind()

    if _has_table(bind, "sys_action"):
        for action_key, _code, _name, _sort in NEW_ACTIONS:
            _exec(bind, "DELETE FROM sys_action WHERE action_key = :k", k=action_key)

    if _has_table(bind, "sys_page"):
        _exec(bind, "DELETE FROM sys_page WHERE page_key = :k", k=PAGE_KEY)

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

    if _has_table(bind, TABLE):
        if "idx_sys_backup_status_created" in {
            i["name"] for i in sa_inspect(bind).get_indexes(TABLE)
        }:
            op.drop_index("idx_sys_backup_status_created", table_name=TABLE)
        op.drop_table(TABLE)
