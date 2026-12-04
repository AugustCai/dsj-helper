"""权限点常量清单 + 内置角色权限矩阵（docs/09 §2）。

规则：
- 权限点编码 `模块:动作`，列表在 `PERMISSIONS` 中维护；**新增权限点必须同步本文件**，
  `app.db.seed.seed_permissions()` 会把清单落库（幂等，按 code upsert）。
- 内置角色 `admin/leader/operator` 的权限集合见 `ROLE_MATRIX`；admin 额外 `is_admin=1`（具备 `*`）。
- `data_scope`：admin=ALL / leader=TEAM / operator=SELF。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PermissionDef:
    code: str
    name: str
    module: str
    description: str = ""


def _p(code: str, name: str, module: str, desc: str = "") -> PermissionDef:
    return PermissionDef(code=code, name=name, module=module, description=desc)


# ------------------------------------------------------------------ 权限点清单
PERMISSIONS: list[PermissionDef] = [
    # 资源台账
    _p("resource:read", "查看资源", "resource", "查看数据范围内的资源台账"),
    _p("resource:write", "维护资源", "resource", "创建/编辑资源、变更负责人"),
    _p("resource:delete", "删除资源", "resource", "删除资源台账"),
    _p("resource:import", "导入资源", "resource", "Excel 批量导入资源"),
    # 数据源
    _p("datasource:read", "查看数据源", "datasource"),
    _p("datasource:write", "维护数据源", "datasource", "新增/编辑/测试数据源连接"),
    # 专项
    _p("project:write", "维护专项", "project", "创建专项、纳管资源与成员"),
    # 巡检
    _p("inspect:plan", "维护巡检计划", "inspect"),
    _p("inspect:run_now", "立即巡检", "inspect"),
    # 预警
    _p("alert_rule:write", "维护预警规则", "alert"),
    _p("alert:ack", "认领预警", "alert"),
    _p("alert:resolve", "关闭预警", "alert"),
    _p("alert:silence", "静默预警", "alert"),
    # 任务
    _p("task:create", "创建任务", "task"),
    _p("task:edit", "编辑任务", "task"),
    _p("task:share", "分享任务", "task"),
    _p("task:close", "关闭任务", "task"),
    # 看板
    _p("board:personal", "个人看板", "board", "自由编辑个人看板"),
    _p("board:global:edit", "全体看板编辑", "board", "编辑全体大板/模板"),
    # 报告
    _p("report:view:team", "查看团队报告", "report"),
    _p("report:view:all", "查看全部报告", "report"),
    # 系统
    _p("user:manage", "用户管理", "system"),
    _p("role:manage", "角色权限管理", "system"),
    _p("system:config", "系统配置", "system"),
    _p("audit:view", "查看审计日志", "system"),
    _p("applink:manage", "应用导航管理", "system"),
    _p("ai:config", "AI 配置", "system"),
]

PERMISSION_CODES: list[str] = [p.code for p in PERMISSIONS]
PERMISSION_BY_CODE: dict[str, PermissionDef] = {p.code: p for p in PERMISSIONS}


def is_known_permission(code: str) -> bool:
    return code in PERMISSION_BY_CODE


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

# docs/09 §2.2 权限矩阵（admin 额外拥有 is_admin 的 `*`，这里仍显式分配便于展示）
_COMMON = [
    "resource:read",
    "resource:write",
    "datasource:read",
    "project:write",
    "inspect:plan",
    "inspect:run_now",
    "alert_rule:write",
    "alert:ack",
    "alert:resolve",
    "alert:silence",
    "task:create",
    "task:edit",
    "task:share",
    "task:close",
    "board:personal",
]

ROLE_MATRIX: dict[str, list[str]] = {
    # 管理员：全部权限点 + is_admin（`*`）
    ROLE_ADMIN: list(PERMISSION_CODES),
    # 组长：范围内读写 + 导入 + 团队报告；全体大板只读（不给 board:global:edit）
    ROLE_LEADER: [*_COMMON, "resource:import", "report:view:team"],
    # 运维人员：范围内读写（写仅限自己负责的资源）
    ROLE_OPERATOR: list(_COMMON),
}

ROLE_DATA_SCOPE: dict[str, str] = {r["code"]: r["data_scope"] for r in BUILTIN_ROLES}
