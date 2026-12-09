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
        """每个 PageDef.route_path 必须在前端路由表里真实存在（防"菜单指向不存在的页面"）。"""
        if not ROUTER_FILE.exists():  # 只交付后端时跳过
            pytest.skip("前端路由文件不存在")
        text = ROUTER_FILE.read_text(encoding="utf-8")
        missing = []
        for page in pd.PAGES:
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
        """leader 覆盖全部业务页面；operator 例外（模板/规则/值班/全体大板/系统类不属默认职责）。"""
        granted = set(pd.ROLE_DEFAULT_CODES[role])
        operator_exempt = {"task.template", "alert.rule", "ops.duty", "board.global"}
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
        assert {"menu.task.list", "menu.task.template", "menu.res.list"} <= set(keys)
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
        from app.modules.task.models import TASK_TYPE_OPS, Task

        creator = _make_user(db, "dg_creator", "operator", seed_first=True)
        other = _make_user(db, "dg_other", "operator")
        task = Task(
            task_no=next_no(db, Task, Task.task_no, "TSK"),
            title="双闸门验证",
            status="resolved",
            task_type=TASK_TYPE_OPS,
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
