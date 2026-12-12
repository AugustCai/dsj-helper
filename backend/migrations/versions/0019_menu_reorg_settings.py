"""0019：菜单重组（第 17 轮）

Revision ID: 0019_menu_reorg_settings
Revises: 0018_sys_log
Create Date: 2026-12-12

背景（用户需求原文）：
> 目前系统管理菜单的子菜单不合理，太多太分散，很难管理，我想把"数据源"、"分类与标签"
> 移动到"数据资源"菜单下，"通知配置"、"AI 配置"、"系统偏好"整合到"系统设置"（新添加）的菜单下，
> 用多个 Tags 的方式装下这个几个页面内容，"权限配置"放到"系统管理"下。

代码侧的权威定义已经改在 `app/modules/user/permission_def.py`（`PAGES` / `DEFAULT_NAV`），
seed 的 `sync_catalog` 只更新 `is_dirty=0` 且 `source='code'` 的行 —— **管理员在界面上动过的菜单
（`is_dirty=1`）永远不会被 seed 覆盖**。所以本迁移负责把存量库里"出厂默认、但已经被管理员改过"的
菜单行也一次性调整到位，否则升级后老库还停在旧结构（且 seed 不会纠正）。

变更清单（全部幂等，重复执行结果一致）：

| # | 对象 | 变更 |
|---|------|------|
| 1 | `sys_menu` | 新增 `menu.sys.settings`（「系统设置」，挂在 `menu.system` 下，sort=93） |
| 2 | `sys_menu` | `menu.sys.datasource` / `menu.sys.category` → 父级改 `menu.resource`（sort 34 / 35） |
| 3 | `sys_menu` | `menu.sys.perm` → **不动**（第 18 轮 main 已放进系统管理） |
| 4 | `sys_menu` | `menu.sys.notify` / `menu.sys.ai` / `menu.sys.pref` → parent=`menu.sys.settings`，**status=0**（停用不删） |
| 5 | `sys_page`  | 新增 `sys.settings`（`/system/settings`，route_name `sys-settings`，menu_key=`menu.sys.settings`） |
| 6 | `sys_page`  | `sys.notify` / `sys.ai` / `sys.pref` → `menu_key` 改指 `menu.sys.settings`（页面并入系统设置） |
| 7 | `sys_permission` | 补 `menu:menu.sys.settings` / `menu:sys.settings` 两个新权限码行（seed 会再跑一次 upsert，这里提前补，
|   |              | 让"升级后不跑 seed"的环境也能立刻授权） |
| 8 | 授权继承 | 持有 `menu:sys.notify` / `menu:sys.ai` / `menu:sys.pref` 任一码的角色 → 补授 `menu:sys.settings` |
|   |            | 与 `menu:menu.sys.settings`（合并后不丢入口；**不批量授予**任何原本没有这三个码的角色） |

为什么 4) 是"停用"而不是"删除"：
- `sys_menu` 行被删后，历史角色上的 `menu:menu.sys.notify` 授权会变成悬空码；
  `ALIASES` 里保留了老菜单码 → `system:config` 的兼容条目，停用既保住授权关系，
  也保证老前端（未升级）不会因为菜单消失而完全点不到通知配置。
- `sync_catalog` 对 `code` 里已不存在的 key 也会置 `status=0`（不物理删除），口径一致。

⚠️ 权限码（`sys.action` / `sys.role_permission`）本迁移**不做**任何拆分/改名：
`notify:config` / `ai:view` / `ai:config` / `system:config` 四个操作码原地保留，
Tab 页面上的操作矩阵由 `access_service.list_catalog` 自动挂到「系统设置」那一行下面。

⚠️ 迁移**不 import 应用代码**（迁移必须能独立执行，且老库里 `app.modules.user.permission_def`
可能已经被删/改名）。菜单标题等字面量在本文件里是一份快照，
`tests/test_menu_reorg.py` 会断言它与 `permission_def.DEFAULT_NAV` / `PAGES` 一致，防止两处漂移。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect as sa_inspect

revision = "0019_menu_reorg_settings"
down_revision = "0018_sys_log"
branch_labels = None
depends_on = None

# ---- 菜单：合并到「系统设置」的三个老菜单（停用，不删）
MERGED_MENU_KEYS: tuple[str, ...] = ("menu.sys.notify", "menu.sys.ai", "menu.sys.pref")
# ---- 菜单：换分组
MOVED_TO_RESOURCE: tuple[tuple[str, int], ...] = (("menu.sys.datasource", 34), ("menu.sys.category", 35))
# ⚠️ 第 17 轮原方案里「权限配置从顶层移入系统管理」这一项**已由 main 的第 18 轮做过**
# （`0018` 之前代码/seed 已落地）。本迁移**不再改 `menu.sys.perm`**：重复搬运只会在
# 回滚时把它推回顶层，与 main 的口径打架。这里留空元组，仅保留结构便于对照历史方案。
MOVED_TO_SYSTEM: tuple[tuple[str, int], ...] = ()
# ---- 新菜单 / 新页面
SETTINGS_MENU_KEY = "menu.sys.settings"
SETTINGS_MENU_TITLE = "系统设置"
SETTINGS_MENU_ICON = "Tools"
SETTINGS_MENU_SORT = 93
SETTINGS_PAGE_KEY = "sys.settings"
SETTINGS_PAGE_PATH = "/system/settings"
SETTINGS_PAGE_ROUTE = "sys-settings"
SETTINGS_PAGE_NAME = "系统设置"
SETTINGS_PAGE_ICON = "Tools"
SETTINGS_PAGE_MENU_KEY = "menu.sys.settings"
SETTINGS_PAGE_DESC = "通知配置 / AI 配置 / 系统偏好"
SYSTEM_GROUP_KEY = "menu.system"
RESOURCE_GROUP_KEY = "menu.resource"

# 补进 `sys_permission` 的新权限码（菜单码 + 页面码；两者都是 `menu:` 前缀）
NEW_PERMISSION_CODES: tuple[tuple[str, str, str], ...] = (
    # (code, name, perm_type)
    ("menu:menu.sys.settings", "菜单：系统设置", "menu"),
    ("menu:sys.settings", "页面：系统设置", "page"),
)

# 授权继承：持有这些老菜单码的任一角色 → 补授两个新码
INHERIT_FROM_MENU_CODES: tuple[str, ...] = tuple(f"menu:{k}" for k in MERGED_MENU_KEYS)
INHERIT_TO_CODES: tuple[str, ...] = ("menu:menu.sys.settings", "menu:sys.settings")


# ====================================================================== 通用小工具
def _is_mysql(bind) -> bool:
    return bind.dialect.name == "mysql"


def _offline() -> bool:
    try:
        from alembic import context

        return bool(context.is_offline_mode())
    except Exception:  # noqa: BLE001 - 非 alembic 环境按在线处理
        return False


def _table_names(bind) -> set[str]:
    if _offline():
        return set()
    return set(sa_inspect(bind).get_table_names())


def _has_table(bind, table: str) -> bool:
    return table in _table_names(bind)


def _columns(bind, table: str) -> set[str]:
    if not _has_table(bind, table):
        return set()
    return {c["name"] for c in sa_inspect(bind).get_columns(table)}


def _scalar(bind, sql: str, **params):
    return bind.execute(sa.text(sql), params).scalar()


def _exec(bind, sql: str, **params) -> None:
    """参数化 DML（`.bindparams` + `op.execute` 保证离线 `--sql` 也能渲染字面量）。"""
    op.execute(sa.text(sql).bindparams(**params))


def _menu_id(bind, menu_key: str):
    return _scalar(bind, "SELECT id FROM sys_menu WHERE menu_key = :k", k=menu_key)


# ====================================================================== 1~4) sys_menu
def _ensure_settings_menu(bind) -> None:
    """新增「系统设置」菜单（幂等：key 已存在就不动，避免覆盖管理员改过的标题/排序）。"""
    if not _has_table(bind, "sys_menu"):
        return
    if _menu_id(bind, SETTINGS_MENU_KEY):
        return
    if not _menu_id(bind, SYSTEM_GROUP_KEY):
        return  # 父分组不存在（管理员删了系统管理）→ 不硬造一条悬空叶子
    _exec(
        bind,
        "INSERT INTO sys_menu "
        "(menu_key, parent_menu_key, title, icon, sort, is_group, page_key, perm_code, status, source, is_builtin, is_dirty) "
        "VALUES (:key, :parent, :title, :icon, :sort, 0, :page_key, :perm, 1, 'code', 1, 0)",
        key=SETTINGS_MENU_KEY,
        parent=SYSTEM_GROUP_KEY,
        title=SETTINGS_MENU_TITLE,
        icon=SETTINGS_MENU_ICON,
        sort=SETTINGS_MENU_SORT,
        page_key=SETTINGS_PAGE_KEY,
        perm=f"menu:{SETTINGS_MENU_KEY}",
    )


def _move_menu(bind, menu_key: str, parent_key: str, sort: int) -> None:
    """改父级 + 排序（`is_dirty=1` 保住：自己被管理员改过的标题/图标不能因为搬家被冲掉）。

    ⚠️ 这里**不改 `is_dirty`**：本迁移只是把"出厂默认位置"补到管理员改过的行上，
    改完仍是"管理员配置优先"（下次 seed 不会再动它），符合用户升级后继续手工微调的预期。
    """
    if not _has_table(bind, "sys_menu"):
        return
    if not _menu_id(bind, menu_key):
        return
    if not _menu_id(bind, parent_key):
        return
    _exec(
        bind,
        "UPDATE sys_menu SET parent_menu_key = :parent, sort = :sort WHERE menu_key = :key",
        parent=parent_key,
        sort=sort,
        key=menu_key,
    )


def _retire_merged_menus(bind) -> None:
    """三个老菜单挂到「系统设置」下并停用（保留行与历史授权，不物理删除）。"""
    if not _has_table(bind, "sys_menu"):
        return
    if not _menu_id(bind, SETTINGS_MENU_KEY):
        return
    for key in MERGED_MENU_KEYS:
        if not _menu_id(bind, key):
            continue
        _exec(
            bind,
            "UPDATE sys_menu SET parent_menu_key = :parent, status = 0 WHERE menu_key = :key",
            parent=SETTINGS_MENU_KEY,
            key=key,
        )


# ====================================================================== 5~6) sys_page
def _ensure_settings_page(bind) -> None:
    if not _has_table(bind, "sys_page"):
        return
    exists = _scalar(bind, "SELECT id FROM sys_page WHERE page_key = :k", k=SETTINGS_PAGE_KEY)
    if exists:
        return
    if not _menu_id(bind, SETTINGS_MENU_KEY):
        return
    _exec(
        bind,
        "INSERT INTO sys_page "
        "(page_key, menu_key, path, route_name, module_key, name, icon, description, status, source, is_dirty) "
        "VALUES (:page_key, :menu_key, :path, :route_name, 'system', :name, :icon, :desc, 1, 'code', 0)",
        page_key=SETTINGS_PAGE_KEY,
        menu_key=SETTINGS_PAGE_MENU_KEY,
        path=SETTINGS_PAGE_PATH,
        route_name=SETTINGS_PAGE_ROUTE,
        name=SETTINGS_PAGE_NAME,
        icon=SETTINGS_PAGE_ICON,
        desc=SETTINGS_PAGE_DESC,
    )


def _repoint_tab_pages(bind) -> None:
    """三个 Tab 页（通知配置/AI 配置/系统偏好）的 `menu_key` 改指「系统设置」。

    页面 key / 路由路径 / route_name **都不改**：老书签、老前端跳转、
    `ACTIONS` 里的宿主页面全部照旧可用，只是权限矩阵里它们不再单独成行
    （`access_service.list_catalog` 按 `PAGE_TAB_OF` 折叠）。
    """
    if not _has_table(bind, "sys_page"):
        return
    if not _menu_id(bind, SETTINGS_MENU_KEY):
        return
    for key in ("sys.notify", "sys.ai", "sys.pref"):
        if not _scalar(bind, "SELECT id FROM sys_page WHERE page_key = :k", k=key):
            continue
        _exec(
            bind,
            "UPDATE sys_page SET menu_key = :menu_key WHERE page_key = :key",
            menu_key=SETTINGS_MENU_KEY,
            key=key,
        )


# ====================================================================== 7) 权限码
def _ensure_permission_codes(bind) -> None:
    """补两个新权限码行（幂等）。`sys_permission` 有 code 唯一键，按 code 判重即可。

    ⚠️ `sort` / `deprecated` / `perm_type` **没有数据库默认值**（模型里 server_default 只在
    `create_all` 建的库里生效，生产库是 0010 建的），所以 INSERT 必须显式给全，
    否则 MySQL 严格模式会报 `Field 'sort' doesn't have a default value`。
    """
    if not _has_table(bind, "sys_permission"):
        return
    cols = _columns(bind, "sys_permission")
    for idx, (code, name, perm_type) in enumerate(NEW_PERMISSION_CODES):
        if _scalar(bind, "SELECT id FROM sys_permission WHERE code = :c", c=code):
            continue
        fields = {
            "code": code,
            "name": name,
            "module": "system",
            "description": "第 17 轮菜单重组：通知配置 / AI 配置 / 系统偏好 合并为系统设置",
            "perm_type": perm_type,
            "deprecated": 0,
            # 与 `_build_permission_codes` 的顺序一致（菜单码在页面码之前）——用大序号落尾即可，
            # seed 的 `sync_permission_codes` 之后会按代码定义把 sort 校正成精确值。
            "sort": 9000 + idx,
        }
        # 不同版本 `sys_permission` 的列不完全一样，按实际列拼 INSERT
        usable = {k: v for k, v in fields.items() if k in cols}
        placeholders = ", ".join(f":{k}" for k in usable)
        _exec(
            bind,
            f"INSERT INTO sys_permission ({', '.join(usable)}) VALUES ({placeholders})",
            **usable,
        )


# ====================================================================== 8) 授权继承
def _inherit_settings_grants(bind) -> None:
    """持有任一老菜单码（`menu:menu.sys.notify` 等）的角色 → 补授两个新码。

    只从"原本就有老码"的角色复制：没有这三个老码的角色**不会**凭空获得系统设置入口
    （否则等于把系统页面默认开放给所有角色）。
    目标码行可能还没落库（本迁移 7) 会先补）→ 届时跳过，`seed` 会按 `ROLE_DEFAULT_CODES` 补齐。
    """
    if not (_has_table(bind, "sys_permission") and _has_table(bind, "sys_role_permission")):
        return
    if not INHERIT_FROM_MENU_CODES:
        return
    params = {f"c{i}": c for i, c in enumerate(INHERIT_FROM_MENU_CODES)}
    placeholders = ", ".join(f":{k}" for k in params)
    holders = [
        r[0]
        for r in bind.execute(
            sa.text(
                "SELECT DISTINCT rp.role_id FROM sys_role_permission rp "
                "JOIN sys_permission p ON p.id = rp.permission_id "
                f"WHERE p.code IN ({placeholders})"
            ),
            params,
        ).all()
    ]
    if not holders:
        return
    for code in INHERIT_TO_CODES:
        pid = _scalar(bind, "SELECT id FROM sys_permission WHERE code = :c", c=code)
        if not pid:
            continue
        for role_id in holders:
            _exec(
                bind,
                "INSERT INTO sys_role_permission (role_id, permission_id) "
                "SELECT :rid, :pid WHERE NOT EXISTS ("
                "SELECT 1 FROM sys_role_permission x WHERE x.role_id = :rid AND x.permission_id = :pid)",
                rid=role_id,
                pid=pid,
            )


# ====================================================================== upgrade / downgrade
def upgrade() -> None:
    bind = op.get_bind()
    _ensure_settings_menu(bind)                 # 1) 新增「系统设置」菜单
    for key, sort in MOVED_TO_RESOURCE:         # 2) 数据源 / 分类与标签 → 数据资源
        _move_menu(bind, key, RESOURCE_GROUP_KEY, sort)
    for key, sort in MOVED_TO_SYSTEM:           # 3) 权限配置 → 系统管理
        _move_menu(bind, key, SYSTEM_GROUP_KEY, sort)
    _retire_merged_menus(bind)                  # 4) 三个老菜单 → 挂到系统设置并停用
    _ensure_settings_page(bind)                 # 5) 新增「系统设置」页面
    _repoint_tab_pages(bind)                    # 6) 三个 Tab 页 menu_key 改指系统设置
    _ensure_permission_codes(bind)              # 7) 补两个新权限码
    _inherit_settings_grants(bind)              # 8) 老码持有者补授新码


def downgrade() -> None:
    """回滚到 0016：把菜单**位置**与启用状态恢复，删掉「系统设置」页面/菜单与两个新权限码。

    ⚠️ 已知不可完全还原：
    - 三个 Tab 页的 `menu_key` 恢复为**它们自己的老菜单 key**（`menu.sys.notify` 等），
      而不是原来的 `menu.system` —— 老库里这三行本来就是这个父子关系，等价；
    - `sys_role_permission` 里本迁移补授的两个新码无法区分"原本就有"与"迁移时补的"，
      这里**主动删掉**（否则回滚到老代码后会出现老代码不认识的 `menu:sys.settings` 授权行）。
      管理员若在升级期间手工授过同一批角色，也会被一并清掉，需要在回滚后重新勾。
    """
    bind = op.get_bind()

    # ---- 8) 撤销补授的授权（先删，避免后面删权限码行时外键挡住）
    if _has_table(bind, "sys_role_permission") and _has_table(bind, "sys_permission"):
        params = {f"c{i}": c for i, c in enumerate(INHERIT_TO_CODES)}
        placeholders = ", ".join(f":{k}" for k in params)
        pids = [
            r[0]
            for r in bind.execute(
                sa.text(f"SELECT id FROM sys_permission WHERE code IN ({placeholders})"),
                params,
            ).all()
        ]
        for pid in pids:
            _exec(bind, "DELETE FROM sys_role_permission WHERE permission_id = :pid", pid=pid)

    # ---- 6) 三个 Tab 页 menu_key 恢复
    if _has_table(bind, "sys_page"):
        for key in ("sys.notify", "sys.ai", "sys.pref"):
            _exec(
                bind,
                "UPDATE sys_page SET menu_key = :mk WHERE page_key = :k",
                mk=f"menu.{key}",
                k=key,
            )
        # ---- 5) 删「系统设置」页面
        _exec(bind, "DELETE FROM sys_page WHERE page_key = :k", k=SETTINGS_PAGE_KEY)

    # ---- 4) 三个老菜单恢复启用、父级回「系统管理」
    if _has_table(bind, "sys_menu"):
        for key in MERGED_MENU_KEYS:
            _exec(
                bind,
                "UPDATE sys_menu SET parent_menu_key = :parent, status = 1 WHERE menu_key = :k",
                parent=SYSTEM_GROUP_KEY,
                k=key,
            )
        # ---- 3) 权限配置**不动**：第 18 轮（main）已把它放进系统管理，
        #      回滚到 0018 就应该是那个状态，把它推回顶层会与 0018 的代码定义打架。
        # ---- 2) 数据源 / 分类与标签回「系统管理」（原 sort 93 / 94）
        for key, sort in (("menu.sys.datasource", 93), ("menu.sys.category", 94)):
            _exec(
                bind,
                "UPDATE sys_menu SET parent_menu_key = :parent, sort = :sort WHERE menu_key = :k",
                parent=SYSTEM_GROUP_KEY,
                sort=sort,
                k=key,
            )
        # ---- 1) 删「系统设置」菜单
        _exec(bind, "DELETE FROM sys_menu WHERE menu_key = :k", k=SETTINGS_MENU_KEY)

    # ---- 7) 删两个新权限码行（授权关联已在 8) 的撤销段一并删掉，这里只删码本身）
    if _has_table(bind, "sys_permission"):
        params = {f"c{i}": c for i, (c, _, _) in enumerate(NEW_PERMISSION_CODES)}
        placeholders = ", ".join(f":{k}" for k in params)
        _exec(bind, f"DELETE FROM sys_permission WHERE code IN ({placeholders})", **params)
