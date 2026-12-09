"""别名的作用范围必须受限（v1.12 回归）。

**踩坑**：取消某角色「任务模板」「值班排班」的权限后，侧栏**仍然显示**这两个菜单，
点进去却 403。原因是 `has()` / `build_nav().allowed()` 对老码别名做了**无条件双向回退**：

    menu:task.template 的别名是 task:edit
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
    """老库角色（只有老码）升级后不能丢功能。"""
    u = _user({"task:edit", "calendar:view"})
    assert u.has_page("task.template") is True
    assert u.has_page("ops.duty") is True


def test_legacy_only_role_keeps_actions():
    u = _user({"alert:ack"})
    assert u.has("menu:alert.list") is True


# ====================================================================== 已迁移角色（严格按新码）
def test_migrated_role_revoking_menu_actually_hides_it():
    """**核心回归**：已迁移角色取消菜单权限后，老码不能通过别名把它放行。"""
    u = _user({"menu:task.list", "task:edit"})
    assert u.has_page("task.template") is False, "取消任务模板权限后不应再被 task:edit 放行"

    u2 = _user({"menu:ops.calendar", "calendar:view"})
    assert u2.has_page("ops.duty") is False, "取消值班排班权限后不应再被 calendar:view 放行"


def test_migrated_role_with_explicit_grant_still_works():
    u = _user({"menu:task.template", "menu:task.list"})
    assert u.has_page("task.template") is True


def test_migrated_role_action_still_checked_strictly():
    """已迁移角色的操作码同样严格：没有就是没有。"""
    u = _user({"menu:alert.list"})
    assert u.has_action("alert.ack") is False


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
        ({"menu:task.list", "task:edit"}, "menu.task.template", False),
        ({"menu:ops.calendar", "calendar:view"}, "menu.ops.duty", False),
        ({"menu:task.template"}, "menu.task.template", True),
        ({"task:edit"}, "menu.task.template", True),   # 未迁移角色：别名生效
        ({"calendar:view"}, "menu.ops.duty", True),
    ]
    for codes, menu_key, want in cases:
        page_key = next((m.page_key for m in pd.DEFAULT_NAV if m.key == menu_key), None)
        got_nav = nav_allowed(codes, menu_key)
        got_page = _user(codes).has_page(page_key) if page_key else got_nav
        assert got_nav is want, f"菜单判定 {menu_key} / {codes} → {got_nav}，期望 {want}"
        assert got_page is want, f"页面判定 {page_key} / {codes} → {got_page}，期望 {want}，与菜单不一致"
