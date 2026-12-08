"""权限点常量清单（**兼容层**）+ 权限定义重导出（docs/09 §2）。

历史背景：本文件曾是"权限点 + 角色矩阵"的唯一事实来源。权限重构后，
权威定义搬到 `app/modules/user/permission_def.py`（菜单 / 页面 / 操作三层，
见 `DSJ_PERMISSION_REDESIGN_PLAN.md`），本文件保留：

- `PERMISSIONS` / `PERMISSION_CODES` / `PERMISSION_BY_CODE` / `PERMISSION_GROUP_ORDER`：
  由 `permission_def.PERMISSION_CODES_DEF` 推导，**老代码/老测试继续可用**；
- `ROLE_MATRIX`：内置角色的**默认授权**，由 `permission_def.ROLE_DEFAULT_CODES` 推导
  （seed 只增不删，管理员在界面上的调整不会被覆盖）；
- `PermissionDef`：与 `PermissionCodeDef` 字段兼容（多一个 `group`，少的字段留默认）。

新代码请直接用 `permission_def`，不要在这里加权限码。
"""
from __future__ import annotations

from dataclasses import dataclass

from app.modules.user.permission_def import (  # noqa: F401  (重导出，供老代码 import)
    ACTION_BY_KEY,
    ALIASES,
    DEFAULT_NAV,
    PAGES,
    PAGE_BY_KEY,
    PERMISSION_CODES_DEF,
    PERMISSION_CODE_SET,
    PERMISSION_DEF_BY_CODE,
    PERMISSION_GROUP_ORDER,
    ROLE_DEFAULT_CODES,
    is_known_permission,
)


@dataclass(frozen=True)
class PermissionDef:
    """权限点（兼容老接口 `GET /roles/permissions` 的字段形状）。"""

    code: str
    name: str
    module: str
    description: str = ""
    # 前端权限矩阵的分组标题：权限配置页按它渲染分组
    group: str = "其他"
    # 新增：三层类型 menu/page/action（前端据此分层展示）
    perm_type: str = "action"
    sort: int = 0


PERMISSIONS: list[PermissionDef] = [
    PermissionDef(
        code=p.code,
        name=p.name,
        module=p.module,
        description=p.description or "",
        group=p.group,
        perm_type=p.perm_type,
        sort=p.sort,
    )
    for p in sorted(PERMISSION_CODES_DEF, key=lambda x: (PERMISSION_GROUP_ORDER.index(x.group) if x.group in PERMISSION_GROUP_ORDER else 99, x.sort))
]

PERMISSION_CODES: list[str] = [p.code for p in PERMISSIONS]
PERMISSION_BY_CODE: dict[str, PermissionDef] = {p.code: p for p in PERMISSIONS}

# ------------------------------------------------------------------ 内置角色
ROLE_ADMIN = "admin"
ROLE_LEADER = "leader"
ROLE_OPERATOR = "operator"

BUILTIN_ROLES: list[dict] = [
    {
        "code": ROLE_ADMIN,
        "name": "管理员",
        "data_scope": "ALL",
        "is_builtin": True,
        "description": "系统管理、基础配置、全部数据",
        "sort": 1,
    },
    {
        "code": ROLE_LEADER,
        "name": "组长",
        "data_scope": "TEAM",
        "is_builtin": True,
        "description": "查看并编辑本组（含子组）成员资源与任务，可配置本组专项",
        "sort": 2,
    },
    {
        "code": ROLE_OPERATOR,
        "name": "运维人员",
        "data_scope": "SELF",
        "is_builtin": True,
        "description": "管理自己负责的资源与任务",
        "sort": 3,
    },
]

# docs/09 §2.2：内置角色默认授权（来源 = permission_def.ROLE_DEFAULT_CODES）
ROLE_MATRIX: dict[str, list[str]] = {
    ROLE_ADMIN: list(ROLE_DEFAULT_CODES.get(ROLE_ADMIN, [])),
    ROLE_LEADER: list(ROLE_DEFAULT_CODES.get(ROLE_LEADER, [])),
    ROLE_OPERATOR: list(ROLE_DEFAULT_CODES.get(ROLE_OPERATOR, [])),
}

ROLE_DATA_SCOPE: dict[str, str] = {r["code"]: r["data_scope"] for r in BUILTIN_ROLES}
