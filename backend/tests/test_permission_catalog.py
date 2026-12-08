"""权限目录契约测试（三层模型：菜单 / 页面 / 操作）。

事故背景（v1）：前端曾硬编码一份 `PERMISSION_CATALOG`，与后端大面积不一致 —— 前端勾的码后端不认、
后端校验的码界面上没有；新增的运维日历权限也没有进入角色权限配置，导致"配不了"。

事故背景（v2，本轮）：菜单树写死在前端 `menuTree` 常量里，与权限码两份数据靠人肉同步，
**新增菜单必然漏配**。重构后权限分三层（见 `app/modules/user/permission_def.py`）：
  - 菜单码 `menu:<menu_key>`：侧栏是否显示这一栏；
  - 页面码 `menu:<page_key>`：能否进入页面 / 调它的数据接口；
  - 操作码 `<module>:<verb>`：页面里哪个按钮能动。

本测试锁死以下契约：
1. 每个权限码都有 `group`（前端权限配置页按组渲染），且分组已在 `PERMISSION_GROUP_ORDER` 登记；
2. `GET /roles/permissions` 返回**全部**权限点（不只是数据库里已种的）；
3. **每个页面码 / 操作码都能在权限配置里勾选**（运维日历 7 个点做哨兵，曾经配不了）；
4. 老码 `calendar:view` / `directory:view` 仍通过别名生效（升级不破坏老授权）。
"""
from __future__ import annotations

import pytest

from app.modules.user import permission_def as pd
from app.modules.user.permissions_def import (
    PERMISSION_CODES,
    PERMISSION_GROUP_ORDER,
    PERMISSIONS,
)

# 运维日历模块的 7 个权限点（docs/17 §10）——曾因前端硬编码而无法配置。
# 重构后：读靠页面码 `menu:ops.*`，写靠操作码 `calendar:manage` 等。
OPS_PERM_CODES = [
    "menu:ops.calendar",       # 页面：日历总览（老码 calendar:view 走别名）
    "calendar:manage",         # 操作：维护节假日
    "leave:apply",             # 操作：申请休假
    "leave:approve",           # 操作：审核休假
    "duty:manage",             # 操作：排班
    "menu:ops.directory",      # 页面：通讯录（老码 directory:view 走别名）
    "category:owner",          # 操作：设置分类 A/B 角
]


class TestPermissionDefs:
    def test_every_permission_has_group(self):
        missing = [p.code for p in PERMISSIONS if not p.group or p.group == "其他"]
        assert not missing, f"以下权限点未分组（前端权限矩阵会落到'其他'）：{missing}"

    def test_groups_are_declared_in_order(self):
        unknown = {p.group for p in PERMISSIONS} - set(PERMISSION_GROUP_ORDER)
        assert not unknown, f"以下分组未登记到 PERMISSION_GROUP_ORDER：{unknown}"

    def test_codes_unique(self):
        assert len(PERMISSION_CODES) == len(set(PERMISSION_CODES))

    def test_three_permission_types_present(self):
        """三层都要有：菜单码、页面码、操作码，否则前端无法分层展示。"""
        types = {p.perm_type for p in PERMISSIONS}
        assert {"menu", "page", "action"} <= types, f"权限码缺少层类型：{types}"

    @pytest.mark.parametrize("code", OPS_PERM_CODES)
    def test_ops_permissions_exist_and_grouped(self, code):
        assert code in PERMISSION_CODES, f"{code} 未定义，运维日历相关功能将无法鉴权"
        p = next(x for x in PERMISSIONS if x.code == code)
        assert p.group == "运维日历"

    @pytest.mark.parametrize("legacy", ["calendar:view", "directory:view"])
    def test_legacy_ops_codes_still_work_by_alias(self, legacy):
        """老码不在清单里了，但必须能通过别名命中新页面码（升级后老授权不失效）。"""
        assert legacy not in PERMISSION_CODES, f"{legacy} 已是老码，不应再出现在新清单里"
        aliases = pd.aliases_of(legacy)
        assert aliases, f"{legacy} 缺少别名映射，老库升级后运维日历会看不到"
        assert all(a in PERMISSION_CODES for a in aliases)


class TestListPermissionsApi:
    def test_returns_every_def(self, db):
        """`list_permissions` 必须返回代码里的全部权限点（不因数据库未种而缺失）。"""
        from app.modules.user.service import list_permissions

        rows = list_permissions(db)
        codes = {r["code"] for r in rows}
        assert codes == set(PERMISSION_CODES), f"缺失：{set(PERMISSION_CODES) - codes}"

    def test_rows_have_group(self, db):
        from app.modules.user.service import list_permissions

        rows = list_permissions(db)
        assert all(r.get("group") for r in rows), "权限点必须带 group 字段供前端分组"

    @pytest.mark.parametrize("code", OPS_PERM_CODES)
    def test_ops_permissions_returned(self, db, code):
        """哨兵：新增模块权限必须出现在接口返回里，否则权限矩阵又配不了。"""
        from app.modules.user.service import list_permissions

        codes = {r["code"] for r in list_permissions(db)}
        assert code in codes


class TestRoleUserCount:
    """「角色与权限 → 角色」列表右侧的「N 人」口径。

    回归背景：`RoleOut` 没有 `user_count` 字段，前端只拿到 undefined，
    页面显示成"- 人"，管理员看不到哪个角色没人用。
    """

    def test_list_roles_returns_user_count(self, db):
        from app.modules.user.models import SysRole, SysUser, SysUserRole
        from app.modules.user.service import list_roles

        role_a = SysRole(code="rc_a", name="统计A", data_scope="SELF", is_builtin=False, sort=90)
        role_b = SysRole(code="rc_b", name="统计B", data_scope="SELF", is_builtin=False, sort=91)
        db.add_all([role_a, role_b])
        db.flush()
        for i in (1, 2):
            u = SysUser(username=f"rc_u{i}", display_name=f"统计用户{i}", password_hash="x", status=1)
            db.add(u)
            db.flush()
            db.add(SysUserRole(user_id=u.id, role_id=role_a.id))
        db.flush()

        rows = {r["code"]: r for r in list_roles(db)}
        assert rows["rc_a"]["user_count"] == 2
        assert rows["rc_b"]["user_count"] == 0

    def test_role_schema_accepts_user_count(self):
        from app.modules.user.schemas import RoleOut

        r = RoleOut(id=1, code="admin", name="管理员", data_scope="ALL", is_builtin=True, user_count=3)
        assert r.model_dump()["user_count"] == 3
