"""别名的作用范围必须受限（v1.12 回归）。

**踩坑**：取消某角色「任务分类（原任务模板）」「值班排班」的权限后，侧栏**仍然显示**这两个菜单，
点进去却 403。原因是 `has()` / `build_nav().allowed()` 对老码别名做了**无条件双向回退**：

    menu:task.category 的别名是 task:edit（原 menu:task.template，docs/22 §5.1 改名）
    menu:ops.duty      的别名是 calendar:view / duty:manage

角色还持有 `task:edit` / `calendar:view`（老码）→ 别名把已取消的菜单权限又放行。
但页面接口用的是页面码，两处口径打架 → 菜单可见、进去无权限。

**正确语义**：别名是"老库升级不破坏既有授权"的过渡手段，**只对尚未迁移的角色生效**
（一个 `menu:*` 新码都没有）。一旦角色在新模型下被授权过，就严格按新码判定。
"""
from __future__ import annotations


def _user(perms: set[str]):
    from app.core.permissions import CurrentUser

    return CurrentUser(
        id=1, username="u", display_name="u", org_id=None, is_admin=False,
        roles=["operator"], permissions=perms, data_scope="SELF",
    )


# ====================================================================== 升级兼容（未迁移角色）
def test_legacy_only_role_still_sees_pages_via_alias():
    """老库角色（只有老码）升级后不能丢功能。

    `task:edit` → 页面码 `menu:task.category`（原 `menu:task.template`，docs/22 §5.1）。
    """
    u = _user({"task:edit", "calendar:view"})
    assert u.has_page("task.category") is True
    assert u.has_page("ops.duty") is True


def test_legacy_only_role_keeps_actions():
    u = _user({"alert:ack"})
    assert u.has("menu:alert.list") is True


def test_legacy_only_role_with_task_template_write_keeps_category_write():
    """**升级兼容（docs/22 §5.5）**：老库只授了 `task_template:write` 的角色，升级后仍能配分类。

    老码一个码管"新建/编辑/删除/AI 生成"全部操作，拆成 3 个新码后三个都必须接受它，
    否则升级当天组长就改不了分类模板（比"多给了一点"更糟）。
    """
    u = _user({"task_template:write"})
    assert u.has("task_category:write") is True
    assert u.has("task_category:delete") is True
    assert u.has("task_category:ai_draft") is True
    # 老码必须还能从新码侧被满足（老前端 `v-has-perm` 仍写老码时不能突然失效）
    assert u.has("task:edit") is False  # 老码不再顺带放大到"编辑任务正文"


def test_legacy_menu_key_still_resolves_before_migration():
    """迁移 0013 还没跑时，`sys_menu` 里仍是 `menu.task.template` → 判定不能报错、不能丢菜单。

    `ALIASES` 故意保留 `menu:menu.task.template → (task:edit,)` 这一版兼容条目（见 permission_def 注释）。
    """
    u = _user({"task:edit"})
    assert u.has("menu:menu.task.template") is True
    assert u.has("menu:menu.task.category") is True


# ====================================================================== 已迁移角色（严格按新码）
def test_migrated_role_revoking_menu_actually_hides_it():
    """**核心回归**：已迁移角色取消菜单权限后，老码不能通过别名把它放行。"""
    u = _user({"menu:task.list", "task:edit"})
    assert u.has_page("task.category") is False, "取消任务分类权限后不应再被 task:edit 放行"

    u2 = _user({"menu:ops.calendar", "calendar:view"})
    assert u2.has_page("ops.duty") is False, "取消值班排班权限后不应再被 calendar:view 放行"


def test_migrated_role_with_explicit_grant_still_works():
    u = _user({"menu:task.category", "menu:task.list"})
    assert u.has_page("task.category") is True


def test_migrated_role_action_still_checked_strictly():
    """已迁移角色的操作码同样严格：没有就是没有。"""
    u = _user({"menu:alert.list"})
    assert u.has_action("alert.ack") is False


def test_migrated_role_old_action_code_does_not_leak_write():
    """已迁移角色（持有任意 `menu:*`）只留老码 `task_template:write` 时，**不会**被别名放大成新写码。

    与 `CurrentUser.has()` 的口径一致：别名只在未迁移角色上生效。
    迁移 0013 负责把老授权一次性复制成新码；复制之后就不再依赖别名。
    """
    u = _user({"menu:task.list", "task_template:write"})
    assert u.has("task_category:write") is False


# ====================================================================== 菜单树与接口口径一致
def test_build_nav_allowed_matches_has_page_rule():
    """`build_nav` 的 allowed() 与 `CurrentUser.has_page()` 必须同一口径。

    历史上两处各写一份判定，别名规则改了却只改一处，就会出现
    "菜单隐藏了但接口放行"或反之。这里直接对比两者对同一批码的结论。
    """
    from app.modules.user import permission_def as pd

    def nav_allowed(codes: set[str], menu_key: str) -> bool:
        """复刻 build_nav 的叶子判定：**以页面码为准**（不含 admin）。"""
        page_key = next((m.page_key for m in pd.DEFAULT_NAV if m.key == menu_key), None)
        code = pd.PAGE_BY_KEY[page_key].page_code if page_key in pd.PAGE_BY_KEY else pd.menu_code(menu_key)
        if code in codes:
            return True
        if any(str(c).startswith("menu:") for c in codes):
            return False
        return any(a in codes for a in pd.aliases_of(code))

    cases = [
        ({"menu:task.list", "task:edit"}, "menu.task.category", False),
        ({"menu:ops.calendar", "calendar:view"}, "menu.ops.duty", False),
        ({"menu:task.category"}, "menu.task.category", True),
        ({"task:edit"}, "menu.task.category", True),   # 未迁移角色：别名生效
        ({"calendar:view"}, "menu.ops.duty", True),
    ]
    for codes, menu_key, want in cases:
        page_key = next((m.page_key for m in pd.DEFAULT_NAV if m.key == menu_key), None)
        got_nav = nav_allowed(codes, menu_key)
        got_page = _user(codes).has_page(page_key) if page_key else got_nav
        assert got_nav is want, f"菜单判定 {menu_key} / {codes} → {got_nav}，期望 {want}"
        assert got_page is want, f"页面判定 {page_key} / {codes} → {got_page}，期望 {want}，与菜单不一致"
