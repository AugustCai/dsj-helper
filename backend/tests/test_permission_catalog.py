"""权限目录契约测试（AGENTS.md §4.1：权限点唯一事实来源在后端）。

事故背景：前端曾硬编码一份 `PERMISSION_CATALOG`，与后端 `permissions_def.PERMISSIONS`
大面积不一致 —— 前端勾的码后端不认、后端校验的码界面上没有；新增的运维日历权限
也没有进入角色权限配置，导致"配不了"。本测试锁死以下契约：

1. 后端每个权限点都有 `group`，前端可按组渲染；
2. `GET /roles/permissions` 返回**全部**权限点（不只是数据库里已种的）；
3. 新增模块的权限点必须在返回里出现（用运维日历 7 个点做哨兵）。
"""
from __future__ import annotations

import pytest

from app.modules.user.permissions_def import (
    PERMISSION_CODES,
    PERMISSION_GROUP_ORDER,
    PERMISSIONS,
)

# 运维日历模块的 7 个权限点（docs/17 §10）——曾因前端硬编码而无法配置
OPS_PERM_CODES = [
    "calendar:view",
    "calendar:manage",
    "leave:apply",
    "leave:approve",
    "duty:manage",
    "directory:view",
    "category:owner",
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

    @pytest.mark.parametrize("code", OPS_PERM_CODES)
    def test_ops_permissions_exist_and_grouped(self, code):
        assert code in PERMISSION_CODES, f"{code} 未定义，运维日历相关功能将无法鉴权"
        p = next(x for x in PERMISSIONS if x.code == code)
        assert p.group == "运维日历"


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
