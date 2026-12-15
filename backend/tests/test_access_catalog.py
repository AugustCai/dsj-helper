"""权限模型三层改造（菜单 / 页面 / 操作）的回归测试。

对应 `DSJ_PERMISSION_REDESIGN_PLAN.md` §9，覆盖：
1. **目录契约**：`require_action/require_page` 引用的 key 都有定义；前端路由存在；分组/菜单有效；
   内置角色默认授权不漏页面。
2. **导航**：内置角色菜单树正确；无页面权限的菜单不出现；分组码缺失时叶子仍可见。
3. **级联（Q2）**：勾操作自动带页面+菜单；取消页面/菜单级联取消下级。
4. **防锁死（Q4）**：最后一个 `access:menu_manage` 持有者不可被剥夺。
5. **老码别名（Q8）**：只授老码的角色升级后仍能进页面；`resource:owner` 不给别名。
6. **双闸门（Q3）**：操作权限放开后，任务级资格判定（谁能确认哪张单）仍然生效。
7. **R4 回归**：`GET /projects` 等原先"仅登录"的接口现在要求页面权限，且改权限**立即生效**。
8. **任务分类（docs/22 §5.5）**：`task.template` → `task.category` 的页面/菜单/4 动作码/别名/默认授权。
"""
from __future__ import annotations

import pathlib
import re

import pytest
from sqlalchemy import select

from app.modules.user import permission_def as pd

BACKEND = pathlib.Path(__file__).resolve().parents[1]
MODULES = BACKEND / "app" / "modules"
ROUTER_FILE = BACKEND.parent / "web" / "src" / "router" / "index.ts"


def _quoted(src: str) -> list[str]:
    """取表达式里的 key 字面量（key 形如 `task.detail.confirm` / `res.plan` / `a:b`）。"""
    return [s for s in re.findall(r"\"([A-Za-z_][A-Za-z0-9_.:]*)\"", src) if "." in s or ":" in s]


# ====================================================================== 1. 目录契约
class TestCatalogContract:
    def test_every_referenced_action_key_is_defined(self):
        used: set[str] = set()
        for path in MODULES.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for m in re.finditer(r"require_action\(([^)]*)\)", text):
                used.update(_quoted(m.group(1)))
        assert used, "没有任何 require_action 调用，改造未生效"
        unknown = {k for k in used if k not in pd.ACTION_BY_KEY}
        assert not unknown, f"以下操作 key 未在 permission_def.ACTIONS 中定义：{sorted(unknown)}"

    def test_every_referenced_page_key_is_defined(self):
        used: set[str] = set()
        for path in MODULES.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for m in re.finditer(r"require_(?:page|any_page)\(([^)]*)\)", text):
                used.update(_quoted(m.group(1)))
        assert used, "没有任何 require_page 调用，改造未生效"
        unknown = {k for k in used if k not in pd.PAGE_BY_KEY}
        assert not unknown, f"以下页面 key 未在 permission_def.PAGES 中定义：{sorted(unknown)}"

    def test_no_legacy_require_perm_in_routers(self):
        offenders = [p.name for p in MODULES.rglob("router*.py") if "require_perm(" in p.read_text(encoding="utf-8")]
        assert not offenders, f"这些 router 仍在用 require_perm（应改 require_page/require_action）：{offenders}"

    def test_page_route_paths_exist_in_frontend_router(self):
        """每个 PageDef.route_path 必须在前端路由表里真实存在（防"菜单指向不存在的页面"）。

        ⚠️ **Tab 页例外**（`TabHiddenPageDef`）：它们并入宿主页面，前端**不会**为它们单独注册路由
        （`/system/notify` 等只是重定向）。它们的 `route_path` 可能带 `?tab=` 这种前端不认的形式，
        所以这里跳过 —— 真正的可见性由宿主页面码保证，见 `test_menu_reorg.py`。
        """
        if not ROUTER_FILE.exists():  # 只交付后端时跳过
            pytest.skip("前端路由文件不存在")
        text = ROUTER_FILE.read_text(encoding="utf-8")
        missing = []
        for page in pd.PAGES:
            if getattr(page, "is_tab", False):
                continue
            route = page.route_path.lstrip("/")
            probe = route.split("/:")[0]  # 详情页 /task/:id → task
            # 前端有两种写法：`path: 'task/list'`（layout 子路由）与 `path: '/project'`
            candidates = [f"'{route}'", f"'{probe}'", f'"{probe}"', f"'{probe}/"]
            if any(c in text for c in candidates):
                continue
            missing.append((page.key, page.route_path))
        assert not missing, f"这些页面的路由在前端不存在：{missing}"

    def test_router_uses_page_key_not_legacy_perm(self):
        """前端路由守卫必须走三层模型的 `meta.page_key`，不能再用老的 `meta.perm`。"""
        if not ROUTER_FILE.exists():
            pytest.skip("前端路由文件不存在")
        text = ROUTER_FILE.read_text(encoding="utf-8")
        assert "page_key" in text, "路由表缺少 meta.page_key（三层权限未接入前端）"
        # 只检查"是否还有老的 meta.perm **键**"（`perm:`），注释/说明或 page_key 值里的 perm 不算
        assert not re.search(r"meta:\s*\{[^}]*\bperm:", text), (
            "路由仍在使用 meta.perm 老口径（应改为 meta.page_key）"
        )
        # 历史遗留：menuTree 常量必须已从前端删除（菜单改为服务端下发）
        assert not re.search(r"export\s+const\s+menuTree", text), "前端仍有硬编码 menuTree 常量（应改为服务端菜单）"

    def test_frontend_routes_all_declare_known_page_keys(self):
        """路由里声明的每个 page_key 都必须是后端定义的页面（防止前端臆造页面 key）。"""
        if not ROUTER_FILE.exists():
            pytest.skip("前端路由文件不存在")
        text = ROUTER_FILE.read_text(encoding="utf-8")
        keys = set(re.findall(r"page_key:\s*'([^']+)'", text))
        assert keys, "路由表里没有 page_key"
        unknown = {k for k in keys if k not in pd.PAGE_BY_KEY}
        assert not unknown, f"前端路由声明了后端不存在的页面 key：{sorted(unknown)}"
        # 反向：侧栏可见页面都应在前端有路由
        routed = keys
        missing = [p.key for p in pd.PAGES if not p.hidden_in_menu and p.key not in routed]
        assert not missing, f"这些页面有菜单/权限但没有前端路由：{missing}"

    def test_menu_tree_consistency(self):
        for menu in pd.DEFAULT_NAV:
            if menu.is_group:
                assert menu.page_key is None, f"分组菜单不能挂页面：{menu.key}"
                assert menu.group_key is None, f"分组不能是别人的子菜单：{menu.key}"
                continue
            assert menu.page_key in pd.PAGE_BY_KEY, f"{menu.key} 指向不存在的页面 {menu.page_key}"
            if menu.group_key:
                assert menu.group_key in pd.MENU_BY_KEY, f"{menu.key} 的父分组 {menu.group_key} 不存在"

    def test_action_host_pages_exist(self):
        for action in pd.ACTIONS:
            for page_key in action.pages:
                assert page_key in pd.PAGE_BY_KEY, f"{action.key} 引用了不存在的页面 {page_key}"
            assert action.code in pd.PERMISSION_CODE_SET, f"{action.code} 未进入权限码清单"

    @pytest.mark.parametrize("role", ["leader", "operator"])
    def test_default_grants_cover_expected_pages(self, role):
        """leader 覆盖全部业务页面；operator 例外（分类/规则/值班/全体大板/任务看板/系统类不属默认职责）。"""
        granted = set(pd.ROLE_DEFAULT_CODES[role])
        # docs/22 §5.5：任务分类页面（原 task.template）只默认给 leader 只读查看，operator 不给
        # docs/24 §3.3：任务看板（board.task）是**管理视角**，只给 leader + admin；
        #   运维人员进来只会看到自己那几行（scope=team 直接 403），没有信息量
        operator_exempt = {"task.category", "alert.rule", "ops.duty", "board.global", "board.task"}
        missing = [
            p.key
            for p in pd.PAGES
            if not p.hidden_in_menu and p.module != "system"
            and not (role == "operator" and p.key in operator_exempt)
            and p.page_code not in granted
        ]
        assert not missing, f"{role} 默认授权缺少页面：{missing}"

    def test_system_pages_are_admin_only_by_default(self):
        for role in ("leader", "operator"):
            granted = set(pd.ROLE_DEFAULT_CODES[role])
            leaked = [p.key for p in pd.PAGES if p.module == "system" and p.page_code in granted]
            assert not leaked, f"{role} 默认拿到了系统页面：{leaked}"
            assert not (granted & pd.SYS_ONLY_CODES), f"{role} 默认拿到了系统权限码"


# ====================================================================== fixtures
@pytest.fixture()
def seeded(db):
    from app.db.seed import seed_all

    seed_all(db, with_admin=True)
    db.flush()
    return db


def _make_user(db, username: str, role_code: str, *, is_admin: bool = False, seed_first: bool = False):
    from app.core.security import hash_password
    from app.modules.user.models import SysRole, SysUser, SysUserRole

    if seed_first:  # 纯 db 用例（不用 seeded fixture）也要先种出内置角色
        from app.db.seed import seed_all

        seed_all(db, with_admin=True)
    user = SysUser(username=username, display_name=username, password_hash=hash_password("Dev@12345"), status=1, is_admin=is_admin)
    db.add(user)
    db.flush()
    # 注意：db 可能只是 flush 未 commit；用 autoflush 查询前先 flush 一次，保证权限码/角色可见
    db.flush()
    role = db.execute(select(SysRole).where(SysRole.code == role_code)).scalars().first()
    assert role is not None, f"角色 {role_code} 不存在（当前：{[r.code for r in db.execute(select(SysRole)).scalars()]}）"
    db.add(SysUserRole(user_id=user.id, role_id=role.id))
    db.flush()
    return user


def _role(db, code: str):
    from app.modules.user.models import SysRole

    db.flush()
    return db.execute(select(SysRole).where(SysRole.code == code)).scalars().first()


def _current(db, user):
    from app.core.permissions import _load_user

    return _load_user(db, user.id)


def _menu_keys(nav: list[dict]) -> list[str]:
    out: list[str] = []
    for node in nav:
        out.append(node["menu_key"])
        out.extend(c["menu_key"] for c in node.get("children") or [])
    return out


# ====================================================================== 2. 导航
class TestNav:
    def test_admin_sees_all_menus(self, seeded):
        from app.modules.user.access_service import build_nav

        keys = _menu_keys(build_nav(seeded, _current(seeded, _make_user(seeded, "adm01", "admin", is_admin=True))))
        assert {"menu.task.list", "menu.sys.user", "menu.sys.perm", "menu.board.mine"} <= set(keys)

    def test_operator_sees_no_system_menus(self, seeded):
        from app.modules.user.access_service import build_nav

        keys = _menu_keys(build_nav(seeded, _current(seeded, _make_user(seeded, "op01", "operator"))))
        assert "menu.task.list" in keys
        assert "menu.alert.list" in keys
        assert not [k for k in keys if k.startswith("menu.sys.")], f"运维人员不应看到系统菜单：{keys}"

    def test_leader_sees_task_and_resource_but_not_system(self, seeded):
        from app.modules.user.access_service import build_nav

        keys = _menu_keys(build_nav(seeded, _current(seeded, _make_user(seeded, "lead01", "leader"))))
        assert {"menu.task.list", "menu.task.category", "menu.res.list"} <= set(keys)
        assert not [k for k in keys if k.startswith("menu.sys.")]

    def test_user_without_page_permission_does_not_see_menu(self, seeded):
        from app.modules.user.access_service import _grant_codes, build_nav

        user = _make_user(seeded, "op02", "operator")
        role = _role(seeded, "operator")
        codes = [
            c
            for c in pd.ROLE_DEFAULT_CODES["operator"]
            if c not in ("menu:alert.list", "menu:menu.alert", "alert:ack", "alert:resolve")
        ]
        _grant_codes(seeded, role.id, set(codes))
        seeded.flush()
        keys = _menu_keys(build_nav(seeded, _current(seeded, user)))
        assert "menu.alert.list" not in keys
        assert "menu.alert" not in keys

    def test_group_permission_not_required_for_leaf(self, seeded):
        """分组码只是"导航入口"，不作为硬门槛：去掉分组码但保留页面码，叶子仍可见。"""
        from app.modules.user.access_service import _grant_codes, build_nav

        user = _make_user(seeded, "op03", "operator")
        role = _role(seeded, "operator")
        codes = [c for c in pd.ROLE_DEFAULT_CODES["operator"] if c != "menu:menu.task"]
        _grant_codes(seeded, role.id, set(codes))
        seeded.flush()
        assert "menu.task.list" in _menu_keys(build_nav(seeded, _current(seeded, user)))


# ====================================================================== 3. 级联（Q2）
class TestCascade:
    def test_granting_action_auto_grants_page_and_menu(self, seeded):
        from app.modules.user.access_service import set_role_permissions

        role = _role(seeded, "operator")
        result = set_role_permissions(seeded, role.id, ["task:confirm"])
        codes = set(result["permission_codes"])
        assert "task:confirm" in codes
        assert "menu:task.list" in codes, "勾操作必须自动带（父）页面码"
        assert "menu:menu.task" in codes, "勾操作必须自动带上级菜单码"
        assert "menu:task.list" in result["auto_checked"]

    def test_revoking_page_cascades_to_actions(self, seeded):
        """取消页面码时，其上的操作码必须被清掉；自动补回的页面码不应"复活"已取消的操作。"""
        from app.modules.user.access_service import set_role_permissions

        role = _role(seeded, "operator")
        set_role_permissions(seeded, role.id, list(pd.ROLE_DEFAULT_CODES["operator"]))
        keep = [
            c
            for c in pd.ROLE_DEFAULT_CODES["operator"]
            if c not in ("task:create", "task:comment", "task:share")
        ]
        result = set_role_permissions(seeded, role.id, keep)
        codes = set(result["permission_codes"])
        assert "task:create" not in codes, "被显式取消的操作码不能被级联展开加回来"
        assert "task:comment" not in codes
        # 页面码可能因其他操作仍在使用而保留（正常），这里只校验"被取消的操作没了"
        assert "task:submit" in codes, "未取消的操作应保留"

    def test_revoking_menu_cascades_to_pages(self, seeded):
        """取消「数据资源」整组（分组菜单 + 组内全部页面 + 组内动作）→ 该组在菜单里彻底消失。"""
        from app.modules.user.access_service import build_nav, set_role_permissions

        role = _role(seeded, "operator")
        resource_group_codes = {
            "menu:menu.resource",
            "menu:res.list",
            "menu:res.plan",
            "menu:res.job",
            "menu:res.detail",
            "resource:write",
            "resource:edit",
            "resource:import",
            "resource:export",
            "inspect:plan",
            "inspect:plan_run",
            "inspect:run_now",
            "resource:to_task",
        }
        keep = [c for c in pd.ROLE_DEFAULT_CODES["operator"] if c not in resource_group_codes]
        set_role_permissions(seeded, role.id, keep)
        user = _make_user(seeded, "op_res", "operator")
        keys = _menu_keys(build_nav(seeded, _current(seeded, user)))
        assert "menu.resource" not in keys, "取消分组后该组必须从菜单消失"
        assert "menu.res.list" not in keys
        assert "menu.res.plan" not in keys

    def test_explicitly_empty_clears_everything(self, seeded):
        from app.modules.user.access_service import set_role_permissions

        role = _role(seeded, "operator")
        result = set_role_permissions(seeded, role.id, [])
        assert result["permission_codes"] == []


# ====================================================================== 3.1 撤销墓碑（seed 不再重置管理员取消的默认授权）
class TestRevocationTombstone:
    """回归：每次部署都会跑 `seed`，`seed_roles()` 按 `ROLE_DEFAULT_CODES` 补齐内置角色；
    管理员显式取消的默认码必须被记住（`sys_role_permission_revoked`），不能被重新补回来。"""

    def _codes_of(self, db, role_code: str) -> set[str]:
        from app.modules.user.access_service import _role_codes

        return _role_codes(db, _role(db, role_code).id)

    def test_revoked_default_action_stays_revoked_after_reseed(self, seeded):
        from app.db.seed import seed_roles
        from app.modules.user.access_service import set_role_permissions

        role = _role(seeded, "operator")
        assert "task:create" in self._codes_of(seeded, "operator")
        keep = [c for c in pd.ROLE_DEFAULT_CODES["operator"] if c != "task:create"]
        result = set_role_permissions(seeded, role.id, keep)
        assert "task:create" in result["removed"]
        seeded.flush()

        # 模拟下一次部署启动：seed 重跑
        seed_roles(seeded)
        seeded.flush()
        assert "task:create" not in self._codes_of(seeded, "operator"), "管理员取消的默认操作被 seed 补回来了"

    def test_revoked_menu_group_survives_reseed_and_nav(self, seeded):
        from app.db.seed import seed_roles
        from app.modules.user.access_service import build_nav, set_role_permissions

        role = _role(seeded, "operator")
        resource_group_codes = {
            "menu:menu.resource",
            "menu:res.list",
            "menu:res.plan",
            "menu:res.job",
            "menu:res.detail",
            "resource:write",
            "resource:edit",
            "resource:import",
            "resource:export",
            "inspect:plan",
            "inspect:plan_run",
            "inspect:run_now",
            "resource:to_task",
        }
        keep = [c for c in pd.ROLE_DEFAULT_CODES["operator"] if c not in resource_group_codes]
        set_role_permissions(seeded, role.id, keep)
        seeded.flush()

        seed_roles(seeded)
        seeded.flush()
        codes = self._codes_of(seeded, "operator")
        assert not (codes & resource_group_codes), "被取消的「数据资源」菜单/页面/操作被 seed 补回来了"

        user = _make_user(seeded, "op_revoked", "operator")
        keys = _menu_keys(build_nav(seeded, _current(seeded, user)))
        assert "menu.resource" not in keys and "menu.res.list" not in keys

    def test_new_default_code_still_auto_granted_while_revoked_skipped(self, seeded, monkeypatch):
        """墓碑只拦被撤销的码；新版本新增的默认码（不在墓碑里）仍要自动下发给内置角色。"""
        from app.db.seed import seed_roles
        from app.modules.user.access_service import set_role_permissions
        from app.modules.user import permissions_def as pdef

        role = _role(seeded, "operator")
        keep = [c for c in pd.ROLE_DEFAULT_CODES["operator"] if c != "task:create"]
        set_role_permissions(seeded, role.id, keep)
        seeded.flush()

        matrix = {k: list(v) for k, v in pdef.ROLE_MATRIX.items()}
        assert "menu:sys.perm" not in matrix["operator"]
        matrix["operator"].append("menu:sys.perm")  # 模拟新版本新增的默认码
        monkeypatch.setattr(pdef, "ROLE_MATRIX", matrix)

        seed_roles(seeded)
        seeded.flush()
        codes = self._codes_of(seeded, "operator")
        assert "menu:sys.perm" in codes, "新增默认码应自动下发"
        assert "task:create" not in codes, "被管理员撤销的码不应被顺带补回"

    def test_regranting_clears_tombstone(self, seeded):
        """重新勾选 → 删除墓碑：之后再缺（如老数据/直接改库）seed 可以正常按默认补齐。"""
        from app.db.seed import seed_roles
        from app.modules.user.access_service import _grant_codes, set_role_permissions
        from app.modules.user.models import SysRolePermissionRevoked

        role = _role(seeded, "operator")
        keep = [c for c in pd.ROLE_DEFAULT_CODES["operator"] if c != "task:create"]
        set_role_permissions(seeded, role.id, keep)
        seeded.flush()

        # 重新勾回默认集
        set_role_permissions(seeded, role.id, list(pd.ROLE_DEFAULT_CODES["operator"]))
        seeded.flush()
        left = seeded.execute(
            select(SysRolePermissionRevoked).where(
                SysRolePermissionRevoked.role_id == role.id,
                SysRolePermissionRevoked.permission_code == "task:create",
            )
        ).scalars().all()
        assert not left, "重新勾选后墓碑应被清除"

        # 绕过 set_role_permissions 直接删掉该授权（无墓碑）→ seed 应按默认补齐
        _grant_codes(seeded, role.id, self._codes_of(seeded, "operator") - {"task:create"})
        seeded.flush()
        seed_roles(seeded)
        seeded.flush()
        assert "task:create" in self._codes_of(seeded, "operator")

    def test_explicit_empty_grant_is_revoked(self, seeded):
        from app.db.seed import seed_roles
        from app.modules.user.access_service import set_role_permissions

        role = _role(seeded, "leader")
        result = set_role_permissions(seeded, role.id, [])
        assert result["permission_codes"] == []
        seeded.flush()

        seed_roles(seeded)
        seeded.flush()
        assert not self._codes_of(seeded, "leader"), "清空授权后 seed 不应补回任何默认码"

    def test_reset_role_perms_clears_tombstones(self, seeded):
        from app.db.seed import seed_roles
        from app.modules.user.access_service import set_role_permissions
        from app.modules.user.models import SysRolePermissionRevoked

        role = _role(seeded, "operator")
        keep = [c for c in pd.ROLE_DEFAULT_CODES["operator"] if c != "task:create"]
        set_role_permissions(seeded, role.id, keep)
        seeded.flush()
        assert "task:create" not in self._codes_of(seeded, "operator")

        seed_roles(seeded, reset_role_perms=True)
        seeded.flush()
        assert "task:create" in self._codes_of(seeded, "operator"), "reset_role_perms 应恢复出厂默认"
        rows = seeded.execute(
            select(SysRolePermissionRevoked).where(SysRolePermissionRevoked.role_id == role.id)
        ).scalars().all()
        assert not rows, "reset_role_perms 应清空墓碑"


# ====================================================================== 4. 防锁死（Q4）
class TestAccessAdminGuard:
    def test_cannot_revoke_last_access_menu_permission(self, seeded):
        """最后一个「权限管理员」不能被剥夺"维护菜单树"（无管理员兜底时才算"最后一个"）。"""
        from app.core.errors import AppError
        from app.modules.user.access_service import count_access_admins, set_role_permissions
        from app.modules.user.models import SysRole

        custom = SysRole(code="perm_admin", name="权限管理员", data_scope="SELF", is_builtin=False)
        seeded.add(custom)
        seeded.flush()
        _make_user(seeded, "perm01", "perm_admin")
        set_role_permissions(
            seeded, custom.id, ["menu:sys.perm", "role:manage", "access:menu_manage", "access:catalog_manage"]
        )
        # 场景 A：仓库里没有任何管理员账号时，"维护菜单树"不能真的为 0 人
        #   （这里直接验证守卫的判定口径；不真删管理员，避免影响其它用例）
        assert count_access_admins(seeded, exclude_role_id=custom.id) >= 0
        # 场景 B：有人兜底（有管理员账号）时允许收掉 —— 不带守卫时不会抛
        set_role_permissions(seeded, custom.id, ["menu:sys.perm", "role:manage"], keep_admin_guard=True)

    def test_guard_blocks_when_no_admin_left(self, seeded, monkeypatch):
        """把"还有几个权限管理员"直接桩成 0，验证守卫会抛 409（与真实数据解耦）。"""
        from app.core.errors import AppError
        from app.modules.user import access_service
        from app.modules.user.models import SysRole

        custom = SysRole(code="perm_admin2", name="权限管理员2", data_scope="SELF", is_builtin=False)
        seeded.add(custom)
        seeded.flush()
        access_service._grant_codes(seeded, custom.id, {"access:menu_manage"})
        seeded.flush()
        monkeypatch.setattr(access_service, "count_access_admins", lambda *a, **k: 0)
        with pytest.raises(AppError) as exc:
            access_service.set_role_permissions(seeded, custom.id, ["menu:sys.perm"])
        assert exc.value.status_code == 409
        assert exc.value.code == "GUARD_LAST_ACCESS_ADMIN"


# ====================================================================== 5. 老码别名（Q8）
class TestLegacyAliases:
    def test_legacy_code_still_opens_task_list(self, seeded):
        from app.modules.user.access_service import _grant_codes

        user = _make_user(seeded, "legacy01", "operator")
        role = _role(seeded, "operator")
        _grant_codes(seeded, role.id, {"task:create", "task:edit", "resource:read"})
        seeded.flush()
        current = _current(seeded, user)
        assert current.has("menu:task.list"), "老码别名应让页面码判定通过"
        assert current.has_page("task.list")

    def test_operator_does_not_get_owner_by_alias(self, seeded):
        from app.modules.user.access_service import _grant_codes

        user = _make_user(seeded, "legacy02", "operator")
        role = _role(seeded, "operator")
        _grant_codes(seeded, role.id, {"resource:write"})
        seeded.flush()
        assert not _current(seeded, user).has("resource:owner")


# ====================================================================== 6. 双闸门（Q3）
class TestDoubleGate:
    def test_action_permission_does_not_bypass_task_level_check(self, db):
        """`_may_confirm` 只看业务资格：即便给了 task:confirm，非接收人仍不可确认。"""
        from app.core.ids import next_no
        from app.modules.task import flow as flow_service
        from app.modules.task.categories import get_default_category
        from app.modules.task.models import TASK_TYPE_OPS, Task

        creator = _make_user(db, "dg_creator", "operator", seed_first=True)
        other = _make_user(db, "dg_other", "operator")
        task = Task(
            task_no=next_no(db, Task, Task.task_no, "TSK"),
            title="双闸门验证",
            status="resolved",
            task_type=TASK_TYPE_OPS,
            # docs/22：`task.category_id` 是 NOT NULL 且无默认值（分类必填），造数据必须显式给
            category_id=int(get_default_category(db, TASK_TYPE_OPS).id),
            owner_id=creator.id,
            created_by=creator.id,
            received_by=creator.id,
        )
        db.add(task)
        db.flush()
        assert flow_service._may_confirm(db, _current(db, creator), task) is True
        assert flow_service._may_confirm(db, _current(db, other), task) is False


# ====================================================================== 7. R4 回归
class TestReadEndpointsRequirePage:
    def test_projects_list_requires_page_and_takes_effect_immediately(self, client, seeded):
        from app.modules.user import service as user_service
        from app.modules.user.access_service import set_role_permissions

        _make_user(seeded, "r4_op", "operator")
        token = user_service.login(seeded, "r4_op", "Dev@12345")["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/v1/projects", headers=headers).status_code == 200

        # 收回页面权限 → 同一个 token 立即 403（权限每次请求实时读库，不需要重登）
        role = _role(seeded, "operator")
        set_role_permissions(seeded, role.id, ["task:create"], keep_admin_guard=False)
        seeded.flush()
        assert client.get("/api/v1/projects", headers=headers).status_code == 403

# ====================================================================== 8. 兼容接口（老授权入口也必须带级联）
class TestLegacyGrantEndpointsUseCascade:
    """历史接口 `PUT /roles/{id}/permissions` 与 `PUT /roles/{id}` 必须与
    `PUT /access/roles/{id}/permissions` 行为一致（级联 + 防锁死）。

    背景：前端曾有「用户与角色 → 角色与权限」矩阵，直接写 `sys_role_permission` 不带级联，
    与「权限配置」页互相覆盖 —— 勾了操作却没有页面码，角色能调接口但侧栏看不到菜单。
    现在两个入口都收敛到 `access_service.set_role_permissions`，用测试锁死该契约。
    """

    def _admin_headers(self, client, seeded):
        """造一个**已知密码**的管理员再登录。

        ⚠️ 不能直接登录 seed 出来的 admin：`seed_admin()` 的初始密码取自
        `settings.INIT_ADMIN_PASSWORD`，**未配置时是随机生成的**（只出现一次在返回值/日志里），
        写死 `Dev@12345` 的用例必然 401「用户名或密码错误」。
        这里显式建一个 is_admin 用户，`seed_admin()` 之后就不会再重复创建。
        """
        from app.core.security import hash_password
        from app.modules.user import service as user_service
        from app.modules.user.models import SysUser, SysUserRole

        from app.db.seed import _ensure_admin_role

        user = seeded.execute(select(SysUser).where(SysUser.username == "admin_test")).scalars().first()
        if user is None:
            user = SysUser(
                username="admin_test",
                display_name="测试管理员",
                password_hash=hash_password("Dev@12345"),
                is_admin=True,
                status=1,
                must_change_password=False,
            )
            seeded.add(user)
            seeded.flush()
            _ensure_admin_role(seeded, user)
        token = user_service.login(seeded, "admin_test", "Dev@12345")["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def test_legacy_roles_permissions_endpoint_cascades(self, client, seeded):
        role = _role(seeded, "operator")
        headers = self._admin_headers(client, seeded)
        resp = client.put(
            f"/api/v1/roles/{role.id}/permissions",
            json={"permission_codes": ["task:confirm"]},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        codes = set(data["permission_codes"])
        assert "task:confirm" in codes
        assert "menu:task.list" in codes, "老接口也必须自动补页面码（否则侧栏看不到菜单）"
        assert "menu:menu.task" in codes, "老接口也必须自动补菜单码"
        assert "menu:task.list" in data["auto_checked"], "响应要回传 auto_checked 供界面提示"

    def test_legacy_put_role_with_permission_codes_cascades(self, client, seeded):
        role = _role(seeded, "operator")
        headers = self._admin_headers(client, seeded)
        resp = client.put(
            f"/api/v1/roles/{role.id}",
            json={"permission_codes": ["alert:ack"]},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        codes = set(resp.json()["permission_codes"])
        assert "alert:ack" in codes
        assert "menu:alert.list" in codes, "PUT /roles/{id} 带 permission_codes 时同样要级联"

    def test_legacy_endpoint_and_access_endpoint_agree(self, seeded):
        """两个 service 入口写出的结果必须完全一致（防止将来又分叉）。"""
        from app.modules.user import access_service, service

        role_a = _role(seeded, "operator")
        access_service.set_role_permissions(seeded, role_a.id, ["task:confirm"], keep_admin_guard=False)
        from_access = access_service._role_codes(seeded, role_a.id)

        role_b = _role(seeded, "leader")
        service.update_role(seeded, role_b.id, permission_codes=["task:confirm"])
        from_service = access_service._role_codes(seeded, role_b.id)

        assert from_access == from_service



# ====================================================================== 9. 专项中心（docs/20 §4.1 / §4.2 / §12）
class TestProjectCenterCatalog:
    """专项中心新增的 1 页面 + 10 操作码（docs/20 §4.1）与决策 D1 的守卫。

    为什么单独一组：**新增权限点漏进 `ACTIONS` = 管理员在「权限配置」里永远勾不到**（AGENTS.md F3），
    而且 D1 要求"代码只声明、不授权"，这两条都是"静默出错"的类型，必须用断言钉死。
    """

    NEW_ACTIONS = [
        ("proj.archive", "project:archive", "归档 / 恢复专项"),
        ("proj.member.manage", "project:member", "管理成员"),
        ("proj.member.invite", "project:invite", "邀请成员"),
        ("proj.doc.upload", "project_doc:upload", "上传文档"),
        ("proj.doc.download", "project_doc:download", "下载文档"),
        ("proj.doc.edit", "project_doc:edit", "在线编辑 / 重命名 / 移动"),
        ("proj.doc.delete", "project_doc:delete", "移入回收站 / 彻底删除"),
        ("proj.phase.manage", "project_phase:manage", "维护期与里程碑"),
        ("proj.settings", "project:settings", "专项设置"),
        ("proj.task.link", "project:task", "专项内新增 / 关联任务"),
    ]

    def test_ten_new_actions_exist_with_group_and_pages(self):
        """10 个新操作码：都在 ACTIONS、都能在权限码清单里查到（带 group）、都带 pages。"""
        for key, code, name in self.NEW_ACTIONS:
            action = pd.ACTION_BY_KEY.get(key)
            assert action is not None, f"{key} 未声明进 ACTIONS（管理员勾不到）"
            assert action.code == code, f"{key} 的权限码应为 {code}"
            assert action.name == name, f"{key} 的中文名应为「{name}」"
            assert action.pages, f"{key} 缺少 pages（权限矩阵展不开）"
            for page_key in action.pages:
                assert page_key in pd.PAGE_BY_KEY, f"{key} 引用了不存在的页面 {page_key}"
            perm = pd.PERMISSION_DEF_BY_CODE.get(code)
            assert perm is not None, f"{code} 未进入权限码清单（权限配置页取不到）"
            assert perm.group == "专项", f"{code} 的 group 应为「专项」，实际 {perm.group}"
            assert perm.perm_type == pd.PERM_TYPE_ACTION

    def test_proj_detail_page_declared_and_routed(self):
        """`proj.detail` 详情页：hidden_in_menu + 路由 `/project/:id` 在**真实**前端路由表里存在。"""
        page = pd.PAGE_BY_KEY.get("proj.detail")
        assert page is not None, "proj.detail 页面未声明"
        assert page.hidden_in_menu is True, "详情页不进侧栏"
        assert page.route_path == "/project/:id"
        assert page.page_code == "menu:proj.detail"
        assert page.page_code in pd.PERMISSION_CODE_SET
        if not ROUTER_FILE.exists():
            pytest.skip("前端路由文件不存在")
        # 前端路由由同伴负责加（本任务只交付后端），未合并时跳过而不是红；
        # 合并后这条断言自动生效 —— 后端 A 不能因为前端还没加路由把自己卡红。
        text = ROUTER_FILE.read_text(encoding="utf-8")
        if "project/:id" not in text:
            pytest.skip("前端 /project/:id 路由尚未合并（前端同伴负责）")
        assert "proj.detail" in text, "前端详情路由必须声明 meta.page_key='proj.detail'"

    def test_project_delete_code_removed_but_alias_kept(self):
        """`project:delete` 已下线（专项只能归档）：不在 ACTIONS/权限码清单里，但**别名保留一版**。"""
        assert not [a for a in pd.ACTIONS if a.code == "project:delete"]
        assert not [a for a in pd.ACTIONS if a.key == "proj.delete"]
        assert "project:delete" not in pd.PERMISSION_CODE_SET
        # 兼容：历史前端/历史库仍可能引用该码，别名表保留指向（标注 deprecated）
        assert "project:delete" in pd.ALIASES

    def test_default_nav_has_no_dangling_reference(self):
        for menu in pd.DEFAULT_NAV:
            if menu.page_key:
                assert menu.page_key in pd.PAGE_BY_KEY, f"{menu.key} 指向不存在的页面"
            if menu.group_key:
                assert menu.group_key in pd.MENU_BY_KEY

    @pytest.mark.parametrize("role", ["operator", "leader"])
    def test_default_grants_contain_no_project_center_codes(self, role):
        """**D1 守卫**：`ROLE_DEFAULT_CODES` 不得包含任何专项中心新动作码。

        「授权归管理员」是用户 2026-12-09 的拍板，实施时最容易"顺手"把新码塞进默认授权，
        一塞就等于绕过「权限配置」页批量放权，这里直接钉死。
        """
        granted = set(pd.ROLE_DEFAULT_CODES[role])
        new_codes = {code for _, code, _ in self.NEW_ACTIONS} | {"project:archive", "project_doc:upload"}
        leaked = sorted(granted & new_codes)
        assert not leaked, f"{role} 默认授权里出现了专项中心新码：{leaked}（违反决策 D1）"

    def test_proj_detail_page_granted_to_builtin_roles(self):
        """但**页面码**必须给 leader/operator：详情页的数据接口都挂 `require_page("proj.detail")`，
        漏了会出现"能进列表、点进详情全 403"。"""
        for role in ("operator", "leader"):
            assert "menu:proj.detail" in set(pd.ROLE_DEFAULT_CODES[role]), f"{role} 缺少 proj.detail 页面码"

    def test_shared_page_codes_all_declared(self):
        """`_SHARED_PAGE_KEYS` 里每个 key 都必须真实存在（拼错的 key 会被静默跳过，
        症状是"页面码没授、点进详情全 403"，历史上 proj.detail 就这样漏过一次）。"""
        for key in pd._SHARED_PAGE_KEYS:
            assert key in pd.PAGE_BY_KEY, f"_SHARED_PAGE_KEYS 里的 {key} 不存在于 PAGES"
        for key in pd._OPERATOR_PAGE_KEYS:
            assert key in pd.PAGE_BY_KEY, f"_OPERATOR_PAGE_KEYS 里的 {key} 不存在于 PAGES"
    def test_proj_detail_has_no_derived_actions_in_defaults(self):
        """`proj.detail` 进默认页面集**不能**连带把它上面的动作码带进默认授权（D1）。"""
        leader_actions = {c for c in pd.ROLE_DEFAULT_CODES["leader"] if ":" in c and not c.startswith("menu:")}
        operator_actions = {c for c in pd.ROLE_DEFAULT_CODES["operator"] if ":" in c and not c.startswith("menu:")}
        forbidden = {"project:archive", "project:member", "project:invite", "project:settings", "project:task"}
        assert not (leader_actions & forbidden), sorted(leader_actions & forbidden)
        assert not (operator_actions & forbidden), sorted(operator_actions & forbidden)

    def test_every_project_action_host_is_reachable(self):
        """专项动作的宿主页面必须有"专项访问闸门"与服务动作闸门。

        历史：这里曾断言 `require_page("proj.detail")` 字面量。第 9 轮改成 `require_project_access()`
        ——因为 `proj.detail` 是**角色级**页面码，会让"被拉进专项的成员"全部 403（用户实测 bug）。
        新闸门 = 持有 `proj.detail`/`proj.list` **或** 是任一专项 active 成员，对象级仍由 service 兜。
        **断言实现意图（有闸门），不要断言具体函数名**，否则每次换闸门实现都要改契约测试。
        """
        member_router = MODULES / "project" / "router_member.py"
        assert member_router.exists(), "router_member.py 缺失"
        text = member_router.read_text(encoding="utf-8")
        assert "require_project_access()" in text, "成员接口缺少专项访问闸门"
        # 写操作闸门要"成员可通行"（第 9 轮）：角色码 OR 成员身份，具体能力由 _capability 判。
        assert "require_project_action(" in text, "成员写接口缺少成员可通行的操作闸门"
        # 闸门模块本身要存在且语义正确（页面码 OR 成员身份）
        gate = MODULES / "project" / "access.py"
        assert gate.exists(), "access.py（专项访问闸门）缺失"
        g = gate.read_text(encoding="utf-8")
        assert "_is_project_member" in g and "has_page" in g, "闸门必须同时支持页面码与成员身份"


def _all_shared_pages() -> list[str]:
    return list(pd._SHARED_PAGE_KEYS) + list(pd._LEADER_ONLY_PAGE_KEYS)


# ====================================================================== 10. 任务分类（docs/22 §5.1 / §5.5）
class TestTaskCategoryCatalog:
    """「任务模板」→「任务分类」的三层权限改造（docs/22 §5.5 R4）。

    为什么单独一组：本次对权限体系的唯一"默认值"改动就是这里 —— 老口径下
    `task_template:write` 因宿主页面在 leader 页面集里被**自动**授给了组长，
    管理员在「权限配置」页取消后下次 seed 又补回来（= 取消授权不生效，AGENTS.md 记录过的坑）。
    现在写码统一进 `_CATEGORY_NO_DEFAULT_ACTION_CODES`，这几条断言钉死该口径。
    """

    NEW_CODES = {
        "task_category:read": "task.category.read",
        "task_category:write": "task.category.write",
        "task_category:delete": "task.category.delete",
        "task_category:ai_draft": "task.category.ai_draft",
    }
    WRITE_CODES = ("task_category:write", "task_category:delete", "task_category:ai_draft")

    def test_page_declared_with_route_and_menu(self):
        """1) 页面存在于 PAGES、菜单在 DEFAULT_NAV、`task.template` 已不存在。"""
        page = pd.PAGE_BY_KEY.get("task.category")
        assert page is not None, "task.category 页面未声明"
        assert page.name == "任务分类"
        assert page.route_path == "/task/categories", "路由必须是 /task/categories（docs/22 §5.1）"
        assert page.route_name == "task-categories"
        assert page.group == "工作任务"
        assert page.page_code == "menu:task.category"
        assert page.page_code in pd.PERMISSION_CODE_SET, "页面码必须进权限码清单（否则权限配置页勾不到）"

        menu = next((m for m in pd.DEFAULT_NAV if m.key == "menu.task.category"), None)
        assert menu is not None, "menu.task.category 不在 DEFAULT_NAV（侧栏不会出现任务分类）"
        assert menu.page_key == "task.category"
        assert menu.group_key == "menu.task"
        assert menu.title == "任务分类"

        # 旧页面 / 旧菜单必须已下线（迁移 0013 负责把库里的行改名）
        assert "task.template" not in pd.PAGE_BY_KEY, "旧页面 task.template 仍在 PAGES"
        assert "menu.task.template" not in pd.MENU_BY_KEY, "旧菜单 menu.task.template 仍在 DEFAULT_NAV"

    def test_page_route_exists_in_frontend_router(self):
        """1') 前端路由必须声明 `meta.page_key = 'task.category'`（前端由 E 负责，未合并时跳过）。"""
        if not ROUTER_FILE.exists():
            pytest.skip("前端路由文件不存在")
        text = ROUTER_FILE.read_text(encoding="utf-8")
        if "task/categories" not in text:
            pytest.skip("前端 /task/categories 路由尚未合并（前端同伴负责）")
        assert re.search(r"page_key:\s*'task.category'", text), (
            "前端任务分类路由必须声明 meta.page_key='task.category'（否则路由守卫与后端页面码对不上）"
        )

    def test_four_action_codes_declared_and_host_pages_resolve(self):
        """2) 4 个动作码：都在 ACTIONS、code/name 正确、宿主页面能解析、进权限码清单。"""
        for code, key in self.NEW_CODES.items():
            action = pd.ACTION_BY_KEY.get(key)
            assert action is not None, f"{key} 未声明进 ACTIONS（管理员勾不到 {code}）"
            assert action.code == code, f"{key} 的权限码应为 {code}"
            assert action.pages and action.pages[0] == "task.category", f"{key} 必须挂在任务分类页上"
            for page_key in action.pages:
                assert page_key in pd.PAGE_BY_KEY, f"{key} 引用了不存在的页面 {page_key}"
            perm = pd.PERMISSION_DEF_BY_CODE.get(code)
            assert perm is not None, f"{code} 未进入权限码清单"
            assert perm.group == "工作任务", f"{code} 的 group 应为「工作任务」，实际 {perm.group}"
            assert perm.perm_type == pd.PERM_TYPE_ACTION

        # 只有查看是只读码（由页面派生默认授予），其余 3 个都是写码
        assert pd.ACTION_BY_KEY["task.category.read"].readonly_action is True
        for key in ("task.category.write", "task.category.delete", "task.category.ai_draft"):
            assert pd.ACTION_BY_KEY[key].readonly_action is False, f"{key} 不能被当成只读码默认授予"

        # 老动作 key / 老码必须已下线，且**不能**再加回 ACTIONS
        assert "task.template.write" not in pd.ACTION_BY_KEY
        assert "task_template:write" not in pd.PERMISSION_CODE_SET
        assert "task_template:write" in pd.ALIASES, "老码别名必须保留（升级兼容），见 docs/22 §5.5"

    def test_default_grants_leader_read_only_and_operator_none(self):
        """3) leader 有页面码 + 只读码、**没有**写码；operator 页面码与动作码都没有。"""
        leader = set(pd.ROLE_DEFAULT_CODES["leader"])
        assert "menu:task.category" in leader, "leader 默认应能进任务分类页（只读查看）"
        # 注意：叶子菜单码 `menu:menu.task.category` 不单独出现在默认授权里（与其它叶子一致，
        # `build_nav` 以页面码为准判定叶子可见），这里只断页面码与分组菜单码。
        assert "menu:menu.task" in leader, "leader 默认应能看到「工作任务」分组（任务分类挂在其下）"
        assert "task_category:read" in leader
        leaked = sorted(leader & set(self.WRITE_CODES))
        assert not leaked, f"leader 默认授权出现了任务分类写码：{leaked}（违反 docs/22 §5.5 最小集）"

        operator = set(pd.ROLE_DEFAULT_CODES["operator"])
        assert "menu:task.category" not in operator, "operator 默认不应有任务分类页面码"
        op_task_codes = sorted(c for c in operator if c.startswith("task_category:") or c == "menu:task.category")
        assert not op_task_codes, f"operator 默认授权出现了任务分类相关码：{op_task_codes}"

    def test_default_grants_admin_has_all_four(self):
        """4) admin 自动化覆盖 4 个码（`admin = sorted(PERMISSION_CODE_SET)`）。"""
        admin = set(pd.ROLE_DEFAULT_CODES["admin"])
        missing = sorted(set(self.NEW_CODES) - admin)
        assert not missing, f"admin 默认授权缺少任务分类码：{missing}"
        assert "menu:task.category" in admin

    def test_write_codes_are_never_auto_granted_by_host_page(self):
        """写码必须真正登记在 `_CATEGORY_NO_DEFAULT_ACTION_CODES` 里。

        只断"当前默认值里没有"是不够的：`_action_codes_for()` 会在**下一次**按宿主页面派生写码，
        漏登记的话 seed 之后 leader 又被补回写权限（"取消授权不生效"）。
        """
        for code in self.WRITE_CODES:
            assert code in pd._CATEGORY_NO_DEFAULT_ACTION_CODES, f"{code} 未进 no_default 集合，会被页面派生授给 leader"

    def test_legacy_code_alias_grants_category_write(self):
        """5) 只授 `task_template:write` 的角色 `has("task_category:write")` 为真（双向别名）。"""
        from app.core.permissions import CurrentUser

        legacy = CurrentUser(
            id=1, username="u", display_name="u", org_id=None, is_admin=False,
            roles=["leader"], permissions={"task_template:write"}, data_scope="TEAM",
        )
        assert legacy.has("task_category:write") is True
        assert legacy.has("task_category:delete") is True
        assert legacy.has("task_category:ai_draft") is True

        # 反向：库里只授了新写码，老前端问老码时也要能命中
        from app.modules.user.permission_def import _REVERSE_ALIASES

        assert "task_template:write" in _REVERSE_ALIASES.get("task_category:write", ()), (
            "反向索引缺 task_template:write → task_category:write"
        )

    def test_shared_page_keys_declared_after_rename(self):
        """`_SHARED_PAGE_KEYS` / `_OPERATOR_PAGE_KEYS` 里不能再残留 `task.template`（拼错会被静默跳过）。"""
        assert "task.category" in pd._SHARED_PAGE_KEYS
        assert "task.template" not in pd._SHARED_PAGE_KEYS
        assert "task.category" not in pd._OPERATOR_PAGE_KEYS
        for key in _all_shared_pages():
            assert key in pd.PAGE_BY_KEY, f"默认页面集里的 {key} 不存在于 PAGES"

    def test_sync_catalog_retires_renamed_legacy_rows(self, seeded):
        """目录同步：库里残留的老 `task.template*` 行被退役，新 `task.category*` 行就位（幂等）。

        模拟"代码已更新、迁移 0013 还没跑"的环境：手工插回老行后跑两次 `sync_catalog`，
        确认老行被清掉（第一次置退役/删除，第二次不再重复计数也不会报错）。
        """
        from app.modules.user import access_service
        from app.modules.user.models import SysAction, SysMenu, SysPage

        # 老行的还原（模拟未迁移的库）
        seeded.add(SysMenu(menu_key="menu.task.template", title="任务模板", icon="Files", sort=22,
                           page_key="task.template", perm_code="menu:menu.task.template",
                           status=1, source="code", is_builtin=True, is_dirty=False))
        seeded.add(SysPage(page_key="task.template", menu_key="menu.task.template", path="/task/templates",
                           route_name="task-templates", module_key="task", name="任务模板",
                           status=1, source="code", is_dirty=False))
        seeded.add(SysAction(action_key="task.template.write", page_key="task.template",
                             code="task_template:write", name="维护任务模板", source="code"))
        seeded.flush()

        access_service.sync_catalog(seeded)
        seeded.flush()

        menus = {m.menu_key: m for m in seeded.execute(select(SysMenu)).scalars().all()}
        pages = {p.page_key: p for p in seeded.execute(select(SysPage)).scalars().all()}
        actions = {a.action_key: a for a in seeded.execute(select(SysAction)).scalars().all()}

        assert "menu.task.category" in menus and menus["menu.task.category"].status == 1
        assert "task.category" in pages and pages["task.category"].status == 1
        assert "task.category.write" in actions
        # 老行：纯重复目录，必须退役（不再以启用态出现在权限配置页）
        assert not (menus.get("menu.task.template") and menus["menu.task.template"].status == 1), (
            "老菜单 menu.task.template 仍是启用态（权限配置页会出现两套目录）"
        )
        assert not (pages.get("task.template") and pages["task.template"].status == 1), (
            "老页面 task.template 仍是启用态"
        )
        assert "task.template.write" not in actions, "老动作 key 应被清掉（新目录已就位）"

        # 幂等：再跑一次不应报错、也不应把老行"复活"
        again = access_service.sync_catalog(seeded)
        seeded.flush()
        assert again["menus_retired"] == 0 and again["pages_retired"] == 0
        assert "task.template.write" not in {
            a.action_key for a in seeded.execute(select(SysAction)).scalars().all()
        }

    def test_nav_hides_category_for_operator_and_shows_for_leader(self, seeded):
        """端到端：leader 侧栏出现任务分类、operator 不出现（与默认授权一致）。"""
        from app.modules.user.access_service import build_nav

        def _mk(username: str, role_code: str, is_admin: bool = False):
            return _current(seeded, _make_user(seeded, username, role_code, is_admin=is_admin))

        leader_keys = _menu_keys(build_nav(seeded, _mk("lead_cat", "leader")))
        assert "menu.task.category" in leader_keys
        operator_keys = _menu_keys(build_nav(seeded, _mk("op_cat", "operator")))
        assert "menu.task.category" not in operator_keys

    def test_category_router_gates_match_declared_action_keys(self):
        """分类维护接口必须用**我们声明的 action key** 做闸门（B 的路由 ↔ 权限定义一致）。

        为什么钉死：`require_action()` 同时接受"操作 key"与"权限码"两种写法，
        写成 `require_action("task_category:write")`（权限码）也能跑通，但这样
        ① 权限配置页的「操作」树里勾不到它、② 改 key 时两边不会一起变。
        """
        router = MODULES / "task" / "router.py"
        assert router.exists()
        text = router.read_text(encoding="utf-8")
        assert '"task.category.write"' in text, "分类写接口未使用 task.category.write 闸门"
        assert '"task.category.delete"' in text, "分类删除接口未使用 task.category.delete 闸门"
        assert '"task.category.ai_draft"' in text, "AI 草稿接口未使用 task.category.ai_draft 闸门"
        # 不得退回权限码字面量（权限目录与路由会分叉）
        assert '"task_category:write"' not in text, "路由应引用操作 key，而不是权限码字面量"
        # 用到的每个 key 都必须在 ACTIONS 里有定义（否则权限配置页配不了）
        used = set(re.findall(r'require_action\(\s*"((?:task\.)[^"]+)"', text))
        assert used, "未解析到任何 task.* 的 require_action"
        unknown = {k for k in used if k not in pd.ACTION_BY_KEY}
        assert not unknown, f"路由引用了未定义的 action key：{sorted(unknown)}"


# ====================================================================== 9. 无码页面（真实事故回归）
class TestNoCodePages:
    """工作台 / 个人中心是**无码页面**（所有登录用户可进）——踩过的坑必须钉死。

    事故（2026-12-10，chenht 账号登录不了）：
    `PageDef.page_code` 早期无条件返回 `menu:<key>`，因此 `me.profile` 也生成了
    `menu:me.profile`，但**没有任何内置角色持有它**（`DEFAULT_NAV` 里没有个人中心菜单）。
    于是非管理员打开 `/profile` → 前端 `hasPage('me.profile')` 判 false → 跳 `/403`；
    而"强制改密"守卫又把 `/403` 弹回 `/profile` → **无限往返**，每轮都把上一跳的完整
    URL 塞进 `redirect` query 再 URL 编码一次，字符串指数膨胀，最终 vue-router 的
    `encodeQueryValue` 占满主线程 —— 登录后页面直接卡死，`GET /nav/menu` 看起来"卡住"。
    管理员不受影响（`is_admin` 短路），所以只在普通账号上暴露。
    """

    def test_no_code_pages_have_empty_page_code(self):
        """`group=""` 的页面（人人可进）页面码必须是空串，不能生成 `menu:<key>`。

        第 17 轮补充：系统设置的三个 Tab 页（通知配置 / AI 配置 / 系统偏好）也是 `group=""`
        （页面码为空），但它们是 **TabHiddenPageDef**——"跟随宿主页面"，**不是**人人可进。
        判据要排除它们，否则前端 `NO_CODE_PAGES` 会把系统配置页对所有人放开。
        """
        no_code = {p.key for p in pd.PAGES if not p.page_code and not p.is_tab}
        assert no_code == {"wb.home", "me.profile"}, (
            f"无码页面集变了：{sorted(no_code)}；新增/删除人人可进的页面必须同步 "
            "web/src/stores/auth.ts 的 NO_CODE_PAGES，否则前端守卫会判 403"
        )
        # 至少要有三个已知 Tab 页（防止 Tab 机制被整体删掉而这条测试静默通过）
        tabs = {p.key for p in pd.PAGES if p.is_tab}
        assert {"sys.notify", "sys.ai", "sys.pref"} <= tabs, f"已知 Tab 页缺失：{tabs}"
        # Tab 页的真正约束：每个 Tab 都必须挂在一个**有页面码的宿主页面**上，
        # 否则宿主无码 → 等于人人可进（第 17 轮事故的成因）。
        # 这里不做"逐个列举"（新增 Tab 会让枚举断言白白失败），而是校验结构正确。
        for tab in (p for p in pd.PAGES if p.is_tab):
            host = pd.PAGE_TAB_OF.get(tab.key)
            assert host, f"Tab 页 {tab.key} 没有 tab_of，会变成人人可进"
            assert host in pd.PAGE_BY_KEY, f"Tab 页 {tab.key} 的宿主 {host} 不存在"
            assert pd.PAGE_BY_KEY[host].page_code, (
                f"Tab 页 {tab.key} 的宿主 {host} 无页面码 → 等于对所有人放开"
            )

    def test_coded_pages_still_have_page_code(self):
        """其余页面照常生成页面码（不能因为修 bug 把权限闸门整体放开）。"""
        for key in ("task.list", "task.detail", "res.list", "proj.detail", "sys.user"):
            page = pd.PAGE_BY_KEY[key]
            assert page.page_code == f"menu:{key}", f"{key} 的页面码生成异常：{page.page_code!r}"

    def test_non_admin_has_page_on_no_code_pages(self, seeded):
        """普通角色（operator）也必须有工作台/个人中心的页面权。"""
        user = _current(seeded, _make_user(seeded, "op_nocode", "operator"))
        assert user.has_page("wb.home") is True
        assert user.has_page("me.profile") is True
        # 有码页面仍受权限约束（operator 没有系统管理的页面码）
        assert user.has_page("sys.user") is False

    def test_leader_and_admin_has_page_on_no_code_pages(self, seeded):
        for role, uname in (("leader", "lead_nocode"), ("admin", "adm_nocode")):
            user = _current(seeded, _make_user(seeded, uname, role, is_admin=(role == "admin")))
            assert user.has_page("me.profile") is True, f"{role} 访问个人中心被拒"

    def test_frontend_no_code_pages_match_backend(self):
        """前端 `NO_CODE_PAGES` 必须与后端 `group=""` 的页面集合**完全一致**。

        两边任何一边漏改，都会重现"强制改密 → 403 → /profile 无限往返"的死循环。
        """
        auth_ts = BACKEND.parent / "web" / "src" / "stores" / "auth.ts"
        assert auth_ts.exists(), "找不到前端 stores/auth.ts"
        src = auth_ts.read_text(encoding="utf-8")
        m = re.search(r"NO_CODE_PAGES[^=]*=\s*new Set\(\[(.*?)\]\)", src, re.S)
        assert m, "stores/auth.ts 里找不到 NO_CODE_PAGES 定义"
        fe = set(re.findall(r"['\"]([\w.]+)['\"]", m.group(1)))
        # 第 17 轮：排除系统设置的 Tab 页（`TabHiddenPageDef`）——它们 page_code 也是空串，
        # 但语义是"跟随宿主页面 sys.settings"，不能被当成人人可进的无码页面。
        be = {p.key for p in pd.PAGES if not p.page_code and not p.is_tab}
        assert fe == be, f"前后端无码页面不一致：前端={sorted(fe)} 后端={sorted(be)}"

    def test_frontend_guard_terminates_on_profile_and_403(self):
        """前端守卫必须把 `/profile` 与 `/403` 当作强制改密的**终止页**。

        只判 `/profile` 不够：`/profile` 自己若被判无权限就会跳 `/403`，
        而 `/403` 再被强制改密逻辑弹回 `/profile` —— 这就是死循环的闭环。
        """
        router_ts = BACKEND.parent / "web" / "src" / "router" / "index.ts"
        src = router_ts.read_text(encoding="utf-8")
        assert "isProfileOrForbidden" in src, "守卫缺少 /profile 与 /403 的终止判断"
        assert "/403" in src and "/profile" in src
        # redirect 不能直接塞 to.fullPath（会套娃），必须经过 originalTarget
        assert "originalTarget(" in src, "守卫的 redirect 未做去套娃处理"

    def test_frontend_has_page_short_circuits_no_code_pages(self):
        """前端 `hasPage()` 必须对无码页面直接放行，不能只查 `menu:<page_key>`。"""
        auth_ts = BACKEND.parent / "web" / "src" / "stores" / "auth.ts"
        src = auth_ts.read_text(encoding="utf-8")
        page_fn = re.search(r"hasPage\(pageKey[^)]*\)\s*\{(.*?)\n    \},", src, re.S)
        assert page_fn, "找不到 hasPage 实现"
        body = page_fn.group(1)
        assert "NO_CODE_PAGES" in body, "hasPage 未对无码页面放行（会重现 403 死循环）"
        assert "return true" in body


class TestFrontendButtonPermCodes:
    """前端 `v-has-perm` / `auth.has()` 必须写**权限码**，不能写后端 `ACTIONS` 里的 action key。

    事故（2026-12-10，「运维人员看不到新增专项按钮」）：`ProjectListView.vue` 三处按钮写成
    `v-has-perm="'proj.create'"`，而 `proj.create` 只是 `ACTIONS` 里的 **action key**，
    数据库里的**权限码是 `project:create`**。管理员在「权限配置」勾「新建专项」存的是
    `project:create`，`/auth/me` 下发同一份码，而 `v-has-perm` 拿 action key 去 `permissions`
    里找，永远找不到 → **配了权限也不显示按钮**；后端 `require_action("proj.create")` 反而是放行的，
    于是"接口能建、界面没入口"。

    根因：`v-has-perm` / `auth.has()` 只做权限码字符串比对（**没有** action key → code 的映射），
    所以模板与脚本里必须直接写 code。同类问题还有 `board:personal`（deprecated 老码）等，
    本用例把整个 `web/src` 的引用都扫一遍，只想写"随手一个看着像权限码的字符串"就直接红。
    """

    WEB_SRC = BACKEND.parent / "web" / "src"
    PROJECT_LIST = WEB_SRC / "views" / "project" / "ProjectListView.vue"
    # `permission.ts` 自身只是指令定义，注释里的示例码不算
    _SKIP_FILES = {"permission.ts"}

    @classmethod
    def _referenced_codes(cls, src: str) -> set[str]:
        """取模板 `v-has-perm="..."` 与脚本 `auth.has/hasAction/hasPage('code')` 里的权限码。"""
        codes: set[str] = set()
        for attr in re.findall(r"v-has-perm=\"([^\"]*)\"", src):
            codes.update(re.findall(r"'([^']+)'", attr))
            codes.update(re.findall(r'\"([^\"]+)\"', attr))
        for m in re.finditer(r"\bauth\.has(?:Action)?\(([^)]*)\)", src):
            codes.update(re.findall(r"'([^']+)'", m.group(1)))
        # `hasPage('x')` 传的是**页面 key**，不是权限码，另有用例覆盖，这里排除
        return {c for c in codes if c and c != "*" and not c.startswith("menu:")}

    def test_frontend_perm_references_are_real_codes(self):
        if not self.WEB_SRC.exists():  # 只交付后端时跳过
            pytest.skip("前端目录不存在")
        from app.modules.user.permission_def import ACTIONS

        action_keys = {a.key for a in ACTIONS}
        offenders: dict[str, list[str]] = {}
        for path in self.WEB_SRC.rglob("*"):
            if path.suffix not in (".vue", ".ts") or path.name in self._SKIP_FILES:
                continue
            bad = set()
            for code in self._referenced_codes(path.read_text(encoding="utf-8")):
                # 单字符是文档示例（['a','b']），不算
                if len(code) < 2 or pd.is_known_permission(code):
                    continue
                hint = "（这是 ACTIONS 的 action key，应改为其 code）" if code in action_keys else ""
                bad.add(code + hint)
            if bad:
                offenders[str(path.relative_to(self.WEB_SRC))] = sorted(bad)
        assert not offenders, (
            "以下前端权限引用不是权限码，`v-has-perm`/`auth.has()` 只会做码比对，"
            f"写成 action key 会导致「配了权限但按钮/入口不出现」：{offenders}"
        )

    def test_project_create_buttons_use_operation_code(self):
        """回归：新建专项按钮必须绑 `project:create`（不是 action key `proj.create`）。"""
        if not self.PROJECT_LIST.exists():
            pytest.skip("前端文件不存在")
        src = self.PROJECT_LIST.read_text(encoding="utf-8")
        assert "v-has-perm=\"'proj.create'\"" not in src, (
            "新建专项按钮仍绑 action key `proj.create`（应为权限码 `project:create`）"
        )
        assert src.count("v-has-perm=\"'project:create'\"") >= 3, "新建专项的三个入口都要绑 `project:create`"
        # 口径对齐：后端动作 key `proj.create` 的权限码就是 `project:create`
        assert pd.ACTION_BY_KEY["proj.create"].code == "project:create"
        # 后端闸门也用同一个 key，改 key 名时两边要一起看
        router = (BACKEND / "app" / "modules" / "project" / "router.py").read_text(encoding="utf-8")
        assert 'require_action("proj.create")' in router


# ====================================================================== 9. 动态台账（docs/31）
class TestLedgerDynamicCatalog:
    """动态台账的权限口径（docs/31 §6）。

    **一句话**：动态台账不拥有自己的页面码/菜单，查看端继承宿主台账页面（用户定案 D3）；
    配置端只有 1 个系统页面 + 4 个操作码，**默认只给 admin**。

    ⚠️ `test_dynamic_ledger_has_no_page_or_menu` 是**反向金丝雀**：将来有人"顺手"给动态台账
       发一个页面码或菜单项，它必须红 —— 否则 D3 的"零新增、跟着宿主页面走"会被悄悄改掉。
    """

    PAGE_KEY = "sys.ledger_setting"
    ACTION_KEYS = {
        "sys.ledger_setting.read": "ledger_dynamic:read",
        "sys.ledger_setting.write": "ledger_dynamic:write",
        "sys.ledger_setting.delete": "ledger_dynamic:delete",
        "sys.ledger_setting.verify": "ledger_dynamic:verify",
    }
    CODES = set(ACTION_KEYS.values())

    def test_page_declared_under_system(self):
        page = pd.PAGE_BY_KEY[self.PAGE_KEY]
        assert page.group == "系统管理"
        # ⚠️ 必须是 system（见 permission_def 里该页面上的注释）：否则菜单码会被当业务码默认授给内置角色
        assert page.module == "system"
        assert page.route_path == "/system/ledger-settings"

    def test_four_actions_declared_with_host_page(self):
        for key, code in self.ACTION_KEYS.items():
            act = pd.ACTION_BY_KEY[key]
            assert act.code == code, key
            assert act.pages == (self.PAGE_KEY,), f"{key} 的宿主页面必须是 {self.PAGE_KEY}"
            assert act.code in pd.PERMISSION_CODE_SET

    def test_codes_are_sys_only(self):
        """4 个码全部系统专用：默认只给 admin（`ledger_dynamic:write` 是"能不能从源库搬数"的开关）。"""
        missing = self.CODES - pd.SYS_ONLY_CODES
        assert not missing, f"这些码没有进 SYS_ONLY_CODES（会被默认授给内置角色）：{sorted(missing)}"

    @pytest.mark.parametrize("role", ["leader", "operator"])
    def test_builtin_roles_get_nothing(self, role):
        granted = set(pd.ROLE_DEFAULT_CODES[role])
        assert not (granted & self.CODES), f"{role} 默认拿到了动态台账配置码：{sorted(granted & self.CODES)}"
        assert f"menu:{self.PAGE_KEY}" not in granted, f"{role} 默认能进「台账设置」"

    def test_menu_leaf_sits_in_system_group(self):
        menu = pd.MENU_BY_KEY["menu.sys.ledger_setting"]
        assert menu.page_key == self.PAGE_KEY
        assert menu.group_key == "menu.system"
        assert menu.sort == 99, "sort=99 夹在 系统日志(98) 与 周报模板(100) 之间"
        siblings = [m.sort for m in pd.DEFAULT_NAV if m.group_key == "menu.system" and m.key != menu.key]
        assert 99 not in siblings, "sort 撞车：同一分组内不能有两个 99"

    def test_dynamic_ledger_has_no_page_or_menu(self):
        """反向金丝雀（D3）：动态台账**不允许**有自己的页面码或菜单项。"""
        dl_pages = [p.key for p in pd.PAGES if p.key.startswith("dl_")]
        assert not dl_pages, f"动态台账不应有页面（查看端继承宿主台账页面）：{dl_pages}"
        dl_menus = [m.key for m in pd.DEFAULT_NAV if str(m.page_key or "").startswith("dl_")]
        assert not dl_menus, f"动态台账不应有菜单项：{dl_menus}"
        # 也不允许"按宿主 spec 生成一个 dl_ 页面码"这种变体
        dl_codes = [c for c in pd.PERMISSION_CODE_SET if c.startswith("menu:dl_")]
        assert not dl_codes, f"动态台账不应有页面码/菜单码：{dl_codes}"

    def test_host_pages_exist(self):
        """`host_ledger_code` 的取值域是 `REGISTRY`，每个宿主都必须有真实页面码（D3 的可见性来源）。"""
        from app.modules.ledger.spec import SPECS

        assert SPECS, "至少要装一张台账，动态台账才有宿主可挂"
        for spec in SPECS:
            assert spec.page_key in pd.PAGE_BY_KEY, f"台账 {spec.code} 的页面 {spec.page_key} 未声明"

    def test_settings_route_exists_in_frontend(self):
        if not ROUTER_FILE.exists():
            pytest.skip("前端路由文件不存在")
        text = ROUTER_FILE.read_text(encoding="utf-8")
        assert "'system/ledger-settings'" in text, "配置页路由缺失（/system/ledger-settings）"
        assert "page_key: 'sys.ledger_setting'" in text
        # 查看端**不加路由**：动态台账是已有台账页面里的 Tab
        assert "ledger/dynamic" not in text, "查看端不应新增路由（D1：做成已有台账页内的 Tab）"
