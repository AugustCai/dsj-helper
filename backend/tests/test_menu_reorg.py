"""菜单重组（第 17 轮）回归测试。

需求原文：
> 目前系统管理菜单的子菜单不合理，太多太分散，很难管理，我想把"数据源"、"分类与标签"
> 移动到"数据资源"菜单下，"通知配置"、"AI 配置"、"系统偏好"整合到"系统设置"（新添加）的菜单下，
> 用多个 Tags 的方式装下这个几个页面内容，"权限配置"放到"系统管理"下。

覆盖四件事（都是"改了代码但老库没跟上"的经典踩坑点）：

1. **出厂默认树的形状**（纯 `permission_def`）：数据资源下多了数据源/分类与标签；
   系统设置成为系统管理的子项；权限配置是系统管理的子项而不是顶层；
   系统管理子菜单从 8 项降到 5 项。
2. **权限口径不被搬家改坏**：
   - 数据源/分类与标签仍是系统页面 → 默认只给 admin、**不**被 `_is_sys_menu_code` 误判成
     "整个数据资源分组都是系统分组"（那会把 leader/operator 的分组码剔掉）；
   - 三个 Tab 页**没有自己的页面码**（`page_code == ""`），但不能被当成 `NO_CODE_PAGES`（人人可进）；
   - 勾 Tab 内的操作 → 级联带出「系统设置」的页面码 + 菜单码 + 分组码；
   - 老菜单码（`menu:menu.sys.notify` 等）仍有别名可查。
3. **迁移 0019 与代码定义一致**（字面量快照不漂移）。
4. **前端契约**：路由里有 `system/settings`；旧的 `/system/notify|ai|preferences` 保留重定向；
   `auth.ts` 的 `NO_CODE_PAGES` 与后端 `group=""`（**排除 Tab 页**）一致。
"""
from __future__ import annotations

import importlib.util
import pathlib
import re

import pytest

from app.modules.user import permission_def as pd

BACKEND = pathlib.Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
WEB_SRC = ROOT / "web" / "src"
MIGRATION_PATH = BACKEND / "migrations" / "versions" / "0019_menu_reorg_settings.py"


def _leaf_parent(menu_key: str) -> str | None:
    menu = pd.MENU_BY_KEY.get(menu_key)
    assert menu is not None, f"菜单 {menu_key} 不存在"
    return menu.group_key


def _children_of(group_key: str) -> list[str]:
    return [m.key for m in pd.DEFAULT_NAV if m.group_key == group_key]


# ====================================================================== 1. 默认树形状
class TestDefaultNavShape:
    def test_datasource_and_category_moved_to_resource(self):
        assert _leaf_parent("menu.sys.datasource") == "menu.resource"
        assert _leaf_parent("menu.sys.category") == "menu.resource"
        # 页面码不变（历史授权继续有效）
        assert pd.PAGE_BY_KEY["sys.datasource"].page_code == "menu:sys.datasource"
        assert pd.PAGE_BY_KEY["sys.category"].page_code == "menu:sys.category"

    def test_settings_is_grouped_under_system(self):
        assert _leaf_parent("menu.sys.settings") == "menu.system"
        page = pd.PAGE_BY_KEY["sys.settings"]
        assert page.page_code == "menu:sys.settings"
        assert page.route_path == "/system/settings"
        assert page.hidden_in_menu is False
        assert page.is_tab is False

    def test_perm_moved_under_system(self):
        assert _leaf_parent("menu.sys.perm") == "menu.system"
        # 仍然是独立页面码（只是换了归属，不是被合并）
        assert pd.PAGE_BY_KEY["sys.perm"].page_code == "menu:sys.perm"

    def test_system_group_has_expected_leaves(self):
        """系统管理只保留"系统管理职责"的项（合并后 + docs/31 台账设置）。

        第 17 轮在 main 的第 18 轮结构（`sys.log` 日志合并页 / `sys.report_template` 周报模板 /
        `sys.perm` 已在系统管理下）之上做合并：三个配置页并成「系统设置」、
        数据源与分类与标签移走。**不再断言"恰好 N 项"**——main 侧随时可能新增系统页，
        这里断言的是"该有的在、该走的走了"。
        docs/31（P1，2026-12-14）新增 `menu.sys.ledger_setting`（sort=99，夹在 `sys.log` 与周报模板之间）。
        """
        children = _children_of("menu.system")
        assert children == [
            "menu.sys.user",
            "menu.sys.org",
            "menu.sys.settings",
            "menu.sys.log",
            "menu.sys.ledger_setting",
            "menu.sys.report_template",
            "menu.sys.perm",
        ], f"系统管理子菜单与预期不符，实际 {children}"
        # 合并掉的三项 / 移走的两项都不能再是系统管理下的菜单
        for gone in ("menu.sys.notify", "menu.sys.ai", "menu.sys.pref", "menu.sys.audit"):
            assert gone not in children, f"{gone} 不应再出现在系统管理下"
        for moved in ("menu.sys.datasource", "menu.sys.category"):
            assert moved not in children, f"{moved} 已移到数据资源，不应还在系统管理下"

    def test_resource_group_contains_datasource_and_category(self):
        children = _children_of("menu.resource")
        assert "menu.sys.datasource" in children
        assert "menu.sys.category" in children
        # 数据源排在资源三项之后（先看台账、再到底层配置）
        assert children.index("menu.sys.datasource") > children.index("menu.res.job")

    def test_merged_pages_are_not_standalone_menus(self):
        """三个 Tab 页不再各自占一个菜单（合并在系统设置里）。"""
        for key in ("menu.sys.notify", "menu.sys.ai", "menu.sys.pref"):
            assert key not in pd.MENU_BY_KEY, f"{key} 不应再是独立菜单"

    def test_tab_pages_have_no_page_code(self):
        for key in ("sys.notify", "sys.ai", "sys.pref"):
            page = pd.PAGE_BY_KEY[key]
            assert page.is_tab is True
            assert page.page_code == "", f"{key} 是 Tab 页，不应有自己的页面码"
            assert pd.PAGE_TAB_OF[key] == "sys.settings"
        # 宿主页面有码
        assert pd.PAGE_BY_KEY["sys.settings"].page_code == "menu:sys.settings"

    def test_page_groups_are_registered(self):
        """每个**有分组**的页面，其 group 都必须能在分组顺序表里找到（否则权限配置页分组排序乱掉）。"""
        for page in pd.PAGES:
            if page.is_tab or not page.group:
                continue  # Tab 页 / 无码页面（工作台、个人中心）本来就没有分组
            assert page.group in pd.PAGE_GROUP_ORDER, f"{page.key} 的 group={page.group!r} 未登记"
        # 「权限配置」不再是独立分组
        assert "权限配置" in pd.PAGE_GROUP_ORDER, "sys.perm 的页面分组保持 main 口径（不随菜单搬家）"

    def test_moved_pages_show_under_resource_in_permission_catalog(self):
        """权限配置页的「按权限码」分组：数据源/分类与标签显示在「数据资源」下。"""
        by_code = {c.code: c for c in pd.PERMISSION_CODES_DEF}
        assert by_code["menu:sys.datasource"].group == "数据资源"
        assert by_code["menu:sys.category"].group == "数据资源"
        # 第 17 轮：菜单移进了系统管理，但页面 `group` 保持 main 上的「权限配置」
        # （权限矩阵的展示分组与菜单归属是两件事，不在本轮改动范围）。
        assert by_code["menu:sys.perm"].group == "权限配置"
        assert by_code["menu:sys.settings"].group == "系统管理"
        # Tab 页没有页面码行
        assert "menu:sys.notify" not in by_code
        assert "menu:sys.ai" not in by_code
        assert "menu:sys.pref" not in by_code
        # Tab 内**独占**的操作码归到系统管理（不会掉进"其他"）
        for code in ("notify:config", "ai:view"):
            assert by_code[code].group == "系统管理", f"{code} 的分组应为系统管理，实际 {by_code[code].group}"

    def test_shared_system_config_code_has_a_defined_group(self):
        """`system:config` 被多个操作共用（分类与标签 / AI 配置 / 系统偏好），分组必须仍然是
        一个**已登记**的分组，不能掉进"其他"（它按第一个定义的宿主算 = 数据资源）。

        这条不是形式主义：`PERMISSIONS` 排序用 `PERMISSION_GROUP_ORDER.index(group)`，
        分组没登记就会落到 99 → 权限配置页最后面，管理员很难找到。
        """
        by_code = {c.code: c for c in pd.PERMISSION_CODES_DEF}
        assert by_code["system:config"].group in pd.PERMISSION_GROUP_ORDER
        # 它到底是哪个分组不影响授权，只影响展示；但必须与"宿主页面"一致，便于对照
        hosts = {a.page_key for a in pd.ACTIONS if a.code == "system:config"}
        assert hosts, "system:config 应当有操作定义"
        assert by_code["system:config"].group == pd.PAGE_BY_KEY[pd.ACTION_BY_KEY["sys.category.write"].page_key].group


# ====================================================================== 2. 权限口径
class TestPermissionContract:
    def test_settings_is_admin_only_by_default(self):
        """系统设置是系统页面：默认只给 admin，不进 leader/operator 的默认授权。

        注意：`SYS_ONLY_CODES` 只收**操作码**（`menu:` 前缀的菜单码/页面码由
        `_menu_codes_for_pages_safe` → `_is_sys_menu_code` 动态剔除），所以这里断言的是
        "动态剔除确实把它剔掉了"，而不是"它被硬编码进了 SYS_ONLY_CODES"。
        """
        assert pd._is_sys_menu_code("menu:menu.sys.settings") is True
        for role in ("leader", "operator"):
            granted = set(pd.ROLE_DEFAULT_CODES[role])
            for code in (
                "menu:sys.settings",
                "menu:menu.sys.settings",
                "menu:sys.datasource",
                "menu:sys.category",
                "menu:sys.perm",
            ):
                assert code not in granted, f"{role} 默认拿到了系统权限码 {code}"

    def test_resource_group_code_not_treated_as_system_group(self):
        """回归：数据资源分组下混入系统页面后，分组码**不能**被判成系统码。

        `_is_sys_menu_code` 早先对分组用 `any(...)`（"组内有一个系统页面就算系统分组"）——
        数据源搬进去后，整个「数据资源」分组码会被从 leader/operator 默认授权里剔掉，
        权限配置页上显示成「未勾选」，管理员会以为组长看不到资源台账。
        """
        assert pd._is_sys_menu_code("menu:menu.resource") is False
        assert pd._is_sys_menu_code("menu:menu.system") is True
        for role in ("leader", "operator"):
            assert "menu:menu.resource" in set(pd.ROLE_DEFAULT_CODES[role])

    def test_tab_pages_are_not_no_code_pages(self):
        """Tab 页 `page_code` 为空，但语义是"跟随宿主页面"，不是"人人可进"。"""
        no_code = {p.key for p in pd.PAGES if not p.page_code and not p.is_tab}
        assert no_code == {"wb.home", "me.profile"}
        # 已知的三个第 17 轮 Tab 必须在；其余 Tab（如 docs/29 的 sys.backup）按结构校验，
        # 不做整集相等 —— 新增一个并入系统设置的 Tab 不该让这条测试无谓失败。
        tabs = {p.key for p in pd.PAGES if p.is_tab}
        assert {"sys.notify", "sys.ai", "sys.pref"} <= tabs
        for tab in (p for p in pd.PAGES if p.is_tab):
            host = pd.PAGE_TAB_OF.get(tab.key)
            assert host in pd.PAGE_BY_KEY, f"Tab 页 {tab.key} 的宿主缺失"
            assert pd.PAGE_BY_KEY[host].page_code, f"Tab 页 {tab.key} 的宿主无页面码"

    def test_has_page_follows_host_for_tabs(self):
        from app.core.permissions import CurrentUser

        def user(*codes: str) -> CurrentUser:
            return CurrentUser(
                id=1, username="u", display_name="u", org_id=None, is_admin=False,
                roles=["custom"], permissions=set(codes), data_scope="SELF",
            )

        u = user("menu:sys.settings")
        assert u.has_page("sys.settings") is True
        for tab in ("sys.notify", "sys.ai", "sys.pref"):
            assert u.has_page(tab) is True, f"{tab} 应跟随宿主页面放行"
        # 没有宿主页面码 → Tab 页也不放行（不能变成人人可进）
        assert user().has_page("sys.settings") is False
        assert user().has_page("sys.notify") is False

    @pytest.mark.parametrize(
        "action_code",
        # ⚠️ 只用**真实存在**的权限码做参数：`ai:config` 只出现在 `ALIASES` 里（兼容老配置），
        #    不在 `ACTIONS` / `PERMISSION_CODE_SET` 中，`_expand_with_parents` 对它返回空集合是**正确**的。
        ["notify:config", "ai:view", "system:config"],
    )
    def test_granting_tab_action_cascades_to_settings_page(self, db, action_code):
        """勾 Tab 内的操作 → 自动带出「系统设置」页面码 + 菜单码 + 分组码。

        否则会出现"勾了 AI 配置却进不去系统设置"的悬空授权（级联链里的页面码为空串，
        不补这一跳就会断在 Tab 页上）。
        """
        from app.modules.user.access_service import _expand_with_parents

        out, auto = _expand_with_parents({action_code})
        assert "menu:sys.settings" in out, f"{action_code} 未级联到系统设置页面码（级联结果：{sorted(out)}）"
        assert "menu:menu.sys.settings" in out
        assert "menu:menu.system" in out

    def test_permission_matrix_hides_tab_pages(self, db):
        """权限矩阵（`list_catalog`）里三个 Tab 页不单独成行，操作挂在「系统设置」下。"""
        from app.db.seed import seed_all
        from app.modules.user.access_service import list_catalog

        seed_all(db, with_admin=True)
        db.flush()
        catalog = list_catalog(db)
        page_keys = [p["page_key"] for p in catalog["pages"]]
        assert "sys.settings" in page_keys
        for tab in ("sys.notify", "sys.ai", "sys.pref"):
            assert tab not in page_keys, f"{tab} 已并入系统设置，不应在权限矩阵里单独成行"
        settings = next(p for p in catalog["pages"] if p["page_key"] == "sys.settings")
        action_keys = {a["action_key"] for a in settings["actions"]}
        for key in ("sys.notify.write", "sys.ai.read", "sys.ai.write", "sys.pref.write"):
            assert key in action_keys, f"系统设置行缺少操作 {key}（实际：{sorted(action_keys)}）"

    def test_legacy_merged_menu_codes_still_resolve(self):
        """老库/老前端仍在问 `menu:menu.sys.notify` 等老菜单码时不能报 False。"""
        from app.core.permissions import CurrentUser

        legacy = CurrentUser(
            id=1, username="u", display_name="u", org_id=None, is_admin=False,
            roles=["legacy"], permissions={"system:config"}, data_scope="SELF",
        )
        # 老菜单码 → 老动作码（一步别名）
        assert legacy.has("menu:menu.sys.notify") is True
        assert legacy.has("menu:menu.sys.pref") is True
        # 老行动作码 → 新菜单码（另一条一步别名），两条链路合起来老配置才可用
        assert legacy.has("menu:sys.settings") is True
        migrated = CurrentUser(
            id=2, username="u2", display_name="u2", org_id=None, is_admin=False,
            roles=["new"], permissions={"notify:config"}, data_scope="SELF",
        )
        assert migrated.has("menu:sys.settings") is True


# ====================================================================== 3. 迁移与代码一致
def _load_migration():
    spec = importlib.util.spec_from_file_location("mig0019_menu_reorg", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class TestMigrationSnapshot:
    def test_migration_exists_and_points_at_0018(self):
        assert MIGRATION_PATH.exists(), "缺少迁移 0019_menu_reorg_settings.py"
        m = _load_migration()
        assert m.revision == "0019_menu_reorg_settings"
        assert m.down_revision == "0018_sys_log"

    def test_merged_menu_keys_match_code(self):
        """迁移里"停用"的三个老菜单，代码里确实已经没有（否则会把活菜单停用掉）。"""
        m = _load_migration()
        for key in m.MERGED_MENU_KEYS:
            assert key not in pd.MENU_BY_KEY, f"{key} 在代码里仍是有效菜单，迁移不该停用它"

    def test_settings_menu_snapshot_matches_code(self):
        m = _load_migration()
        menu = pd.MENU_BY_KEY[m.SETTINGS_MENU_KEY]
        assert menu.title == m.SETTINGS_MENU_TITLE
        assert menu.group_key == m.SYSTEM_GROUP_KEY
        assert menu.sort == m.SETTINGS_MENU_SORT
        assert menu.icon == m.SETTINGS_MENU_ICON
        page = pd.PAGE_BY_KEY[m.SETTINGS_PAGE_KEY]
        assert page.route_path == m.SETTINGS_PAGE_PATH
        assert page.route_name == m.SETTINGS_PAGE_ROUTE
        assert page.name == m.SETTINGS_PAGE_NAME
        assert page.group == "系统管理"
        assert not page.is_tab

    def test_moved_menus_match_code(self):
        m = _load_migration()
        for key, sort in m.MOVED_TO_RESOURCE:
            assert _leaf_parent(key) == m.RESOURCE_GROUP_KEY, f"{key} 应挂在数据资源下"
            assert pd.MENU_BY_KEY[key].sort == sort, f"{key} 的 sort 与迁移快照不一致"
        for key, sort in m.MOVED_TO_SYSTEM:
            assert _leaf_parent(key) == m.SYSTEM_GROUP_KEY, f"{key} 应挂在系统管理下"
            assert pd.MENU_BY_KEY[key].sort == sort, f"{key} 的 sort 与迁移快照不一致"

    def test_new_permission_codes_exist_in_definition(self):
        m = _load_migration()
        for code, _name, perm_type in m.NEW_PERMISSION_CODES:
            assert code in pd.PERMISSION_CODE_SET, f"迁移补的 {code} 不在权限码清单里"
            assert pd.PERMISSION_DEF_BY_CODE[code].perm_type == perm_type


class TestMigrationRuns:
    """在 SQLite 上真实跑一遍 upgrade（alembic Operations 上下文）。"""

    @staticmethod
    def _insert_legacy_rows(conn) -> None:
        """造出"升级前"的库状态：系统管理 8 个叶子 + 权限配置在顶层。"""
        conn.execute(
            pd_migration_seed_sql(
                "INSERT INTO sys_menu (menu_key, parent_menu_key, title, icon, sort, is_group, page_key, perm_code, "
                "status, source, is_builtin, is_dirty) VALUES "
                "('menu.system', NULL, '系统管理', 'Setting', 90, 1, NULL, 'menu:menu.system', 1, 'code', 1, 0),"
                "('menu.resource', NULL, '数据资源', 'Coin', 30, 1, NULL, 'menu:menu.resource', 1, 'code', 1, 0),"
                "('menu.res.list', 'menu.resource', '资源台账', 'Coin', 31, 0, 'res.list', 'menu:menu.res.list', 1, 'code', 1, 0)"
            )
        )
        for key, title, page_key, sort in (
            ("menu.sys.user", "用户与角色", "sys.user", 91),
            ("menu.sys.org", "组织架构", "sys.org", 92),
            ("menu.sys.datasource", "数据源", "sys.datasource", 93),
            ("menu.sys.category", "分类与标签", "sys.category", 94),
            ("menu.sys.notify", "通知配置", "sys.notify", 95),
            ("menu.sys.ai", "AI 配置", "sys.ai", 96),
            ("menu.sys.audit", "审计日志", "sys.audit", 97),
            ("menu.sys.pref", "系统偏好", "sys.pref", 98),
        ):
            conn.execute(
                pd_migration_seed_sql(
                    "INSERT INTO sys_menu (menu_key, parent_menu_key, title, icon, sort, is_group, page_key, "
                    "perm_code, status, source, is_builtin, is_dirty) VALUES "
                    f"('{key}', 'menu.system', '{title}', NULL, {sort}, 0, '{page_key}', 'menu:{key}', 1, 'code', 1, 1)"
                )
            )
        # 权限配置：0018（main 第 18 轮）**已经**把它放进系统管理 → 前置状态就是系统管理下，
        # 0019 不搬它（搬了反而会在回滚时把它推回顶层，与 main 口径打架）。
        conn.execute(
            pd_migration_seed_sql(
                "INSERT INTO sys_menu (menu_key, parent_menu_key, title, icon, sort, is_group, page_key, perm_code, "
                "status, source, is_builtin, is_dirty) VALUES "
                "('menu.sys.perm', 'menu.system', '权限配置', 'Lock', 101, 0, 'sys.perm', 'menu:menu.sys.perm', 1, 'code', 1, 0)"
            )
        )
        for page_key, menu_key, path in (
            ("sys.notify", "menu.sys.notify", "/system/notify"),
            ("sys.ai", "menu.sys.ai", "/system/ai"),
            ("sys.pref", "menu.sys.pref", "/system/preferences"),
            ("sys.user", "menu.sys.user", "/system/users"),
        ):
            conn.execute(
                pd_migration_seed_sql(
                    "INSERT INTO sys_page (page_key, menu_key, path, route_name, module_key, name, icon, description, "
                    "status, source, is_dirty) VALUES "
                    f"('{page_key}', '{menu_key}', '{path}', '{page_key.replace('.', '-')}', 'system', "
                    f"'{page_key}', NULL, NULL, 1, 'code', 1)"
                )
            )

    def test_upgrade_moves_menus_and_adds_settings(self, sqlite_engine):
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration = _load_migration()
        with sqlite_engine.begin() as conn:
            self._insert_legacy_rows(conn)
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                migration.upgrade()
            rows = {
                r.menu_key: r
                for r in conn.execute(
                    sa.text("SELECT menu_key, parent_menu_key, sort, status FROM sys_menu")
                ).all()
            }

        assert rows["menu.sys.settings"].parent_menu_key == "menu.system"
        assert rows["menu.sys.settings"].status == 1
        assert rows["menu.sys.datasource"].parent_menu_key == "menu.resource"
        assert rows["menu.sys.category"].parent_menu_key == "menu.resource"
        assert rows["menu.sys.perm"].parent_menu_key == "menu.system"
        for key in ("menu.sys.notify", "menu.sys.ai", "menu.sys.pref"):
            assert rows[key].status == 0, f"{key} 合并后应停用"
            assert rows[key].parent_menu_key == "menu.sys.settings"

        with sqlite_engine.connect() as conn:
            page = conn.execute(
                sa.text("SELECT menu_key, path FROM sys_page WHERE page_key = 'sys.settings'")
            ).one()
            assert page.path == "/system/settings"
            assert page.menu_key == "menu.sys.settings"
            for key in ("sys.notify", "sys.ai", "sys.pref"):
                mk = conn.execute(
                    sa.text("SELECT menu_key FROM sys_page WHERE page_key = :k"), {"k": key}
                ).scalar()
                assert mk == "menu.sys.settings", f"{key} 的 menu_key 应改指系统设置"

    def test_upgrade_is_idempotent(self, sqlite_engine):
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration = _load_migration()
        with sqlite_engine.begin() as conn:
            self._insert_legacy_rows(conn)
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                migration.upgrade()
                migration.upgrade()  # 跑两次不能炸（唯一键 / 重复插入）
            count = conn.execute(
                sa.text("SELECT COUNT(*) FROM sys_menu WHERE menu_key = 'menu.sys.settings'")
            ).scalar()
        assert count == 1

    def test_downgrade_restores_layout(self, sqlite_engine):
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration = _load_migration()
        with sqlite_engine.begin() as conn:
            self._insert_legacy_rows(conn)
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                migration.upgrade()
                migration.downgrade()
            rows = {
                r.menu_key: r
                for r in conn.execute(sa.text("SELECT menu_key, parent_menu_key, status FROM sys_menu")).all()
            }
            page = conn.execute(
                sa.text("SELECT COUNT(*) FROM sys_page WHERE page_key = 'sys.settings'")
            ).scalar()
        assert "menu.sys.settings" not in rows
        # 回滚到 0018（main 的第 18 轮已把权限配置放进系统管理）→ 父级保持系统管理，不回顶层
        assert rows["menu.sys.perm"].parent_menu_key == "menu.system"
        # 数据源/分类回到系统管理
        for key in ("menu.sys.datasource", "menu.sys.category"):
            assert rows[key].parent_menu_key == "menu.system", f"{key} 回滚后应回到系统管理"
        # 三个老菜单恢复启用并回到系统管理
        for key in ("menu.sys.notify", "menu.sys.ai", "menu.sys.pref"):
            assert rows[key].status == 1
            assert rows[key].parent_menu_key == "menu.system"
        assert page == 0


def pd_migration_seed_sql(sql: str):
    import sqlalchemy as sa

    return sa.text(sql)


# ====================================================================== 4. 前端契约
class TestFrontendContract:
    ROUTER = WEB_SRC / "router" / "index.ts"

    def test_settings_route_exists(self):
        assert self.ROUTER.exists()
        text = self.ROUTER.read_text(encoding="utf-8")
        assert "'system/settings'" in text, "缺少系统设置路由"
        assert "page_key: 'sys.settings'" in text

    def test_legacy_paths_redirect_to_settings(self):
        """旧书签 / 旧跳转（/system/notify|ai|preferences）不能 404。"""
        text = self.ROUTER.read_text(encoding="utf-8")
        for old, tab in (
            ("system/notify", "notify"),
            ("system/ai", "ai"),
            ("system/preferences", "pref"),
        ):
            pattern = re.compile(r"'" + old + r"'\s*,\s*redirect")
            assert pattern.search(text), f"{old} 缺少重定向到系统设置"
            assert f"tab: '{tab}'" in text, f"{old} 的重定向未带 tab={tab}"

    def test_frontend_no_code_pages_exclude_tabs(self):
        """`NO_CODE_PAGES` 必须与后端"真·无码页面"一致，**不能**把三个 Tab 页算进去。"""
        auth_ts = WEB_SRC / "stores" / "auth.ts"
        src = auth_ts.read_text(encoding="utf-8")
        m = re.search(r"NO_CODE_PAGES[^=]*=\s*new Set\(\[(.*?)\]\)", src, re.S)
        assert m, "stores/auth.ts 里找不到 NO_CODE_PAGES 定义"
        fe = set(re.findall(r"['\"]([\w.]+)['\"]", m.group(1)))
        be = {p.key for p in pd.PAGES if not p.page_code and not p.is_tab}
        assert fe == be, f"前后端无码页面不一致：前端={sorted(fe)} 后端={sorted(be)}"
        for tab in ("sys.notify", "sys.ai", "sys.pref"):
            assert tab not in fe, f"{tab} 是 Tab 页（跟随系统设置），不能列进 NO_CODE_PAGES"

    def test_fallback_nav_has_settings(self):
        """`FALLBACK_NAV`（接口失败时的兜底菜单）也要反映新结构，否则降级时看不到系统设置。"""
        menu_ts = WEB_SRC / "stores" / "menu.ts"
        src = menu_ts.read_text(encoding="utf-8")
        assert "menu.sys.settings" in src
        assert "'/system/settings'" in src
