"""模块路由注册表。新增模块只需在此追加一行。"""

ROUTERS: list[tuple[str, str, str, str]] = [
    # (module path, router attr, prefix, tag)
    ("app.modules.user.router", "router", "/api/v1", "auth-user"),
    # 三层权限：导航树 + 菜单/页面/操作目录 + 角色授权（权限配置页）
    ("app.modules.user.access_router", "router", "/api/v1", "access"),
    ("app.modules.datasource.router", "router", "/api/v1", "datasource"),
    ("app.modules.resource.router", "router", "/api/v1", "resource"),
    # ---- 专项中心（docs/20）----
    # ⚠️ **顺序铁律**：`router_doc` 里有静态路径 `GET /projects/doc-kinds`，
    # 必须**排在** `project.router` 的 `/projects/{project_id}` 之前注册，
    # 否则会被当成 project_id 解析 → 422（AGENTS.md 路由约定）。
    ("app.modules.project.router_doc", "router", "/api/v1", "project-doc"),
    ("app.modules.project.router_member", "router", "/api/v1", "project-member"),
    ("app.modules.project.router_phase", "router", "/api/v1", "project-phase"),
    ("app.modules.project.router", "router", "/api/v1", "project"),
    ("app.modules.applink.router", "router", "/api/v1", "applink"),
    ("app.modules.audit.router", "router", "/api/v1", "audit"),
    ("app.modules.inspect.router", "router", "/api/v1", "inspect"),
    ("app.modules.alert.router", "router", "/api/v1", "alert"),
    ("app.modules.notify.router", "router", "/api/v1", "notify"),
    ("app.modules.file.router", "router", "/api/v1", "file"),
    # ---- 工作任务对接三方 TMS（docs/34）----
    # ⚠️ 必须排在 task.router 之前：`/tasks/tms/meta`、`/tasks/tms/sync` 为静态路径，
    #    与 `/tasks/{task_id}` 同前缀，后注册会被 `{task_id}` 抢去按 int 解析 → 422。
    ("app.modules.task.tms_router", "router", "/api/v1", "task-tms"),
    ("app.modules.task.router", "router", "/api/v1", "task"),
    ("app.modules.ai.router", "router", "/api/v1", "ai"),
    ("app.modules.report.router", "router", "/api/v1", "report"),
    ("app.modules.dashboard.router", "router", "/api/v1", "dashboard"),
    ("app.modules.system.router", "router", "/api/v1", "system"),
    # ---- 运维日历与排班（docs/17）----
    ("app.modules.ops.router_calendar", "router", "/api/v1", "ops-calendar"),
    ("app.modules.ops.router_leave", "router", "/api/v1", "ops-leave"),
    ("app.modules.ops.router_duty", "router", "/api/v1", "ops-duty"),
    ("app.modules.ops.router_directory", "router", "/api/v1", "ops-directory"),
    # ---- 异步导入（docs/10 §14）----
    ("app.modules.importer.router", "router", "/api/v1", "importer"),
    # ---- 台账平台框架（docs/23a）----
    # `ledger.router` 内部按 `specs.SPECS` 循环 `include_router(build_router(spec))`：
    # 每张台账的全部 12 个接口 + `GET /ledger/meta/{code}` 都由工厂生成，
    # **静态子路径（template/import/export/task-options/bulk-link）由工厂保证先于 `{id}`**，
    # 因此新增台账**无需改本文件**（AGENTS.md 路由约定在框架层一次性解决）。
    # ---- 动态台账配置端（docs/31 §7.1 A 组）----
    # 必须排在 `ledger.router` **之前**：`/ledger/dynamic/settings/verify` 是静态路径，
    # 同前缀下"静态在前"是本项目的固定写法（查看端的 `/tabs` 与 `rows/export` 挂在各宿主
    # base 下，由 `ledger.router._mount_all()` 保证先于框架的 `/{row_id}`）。
    ("app.modules.ledger_dynamic.router_settings", "router", "/api/v1", "ledger-dynamic"),
    # ---- 内置台账配置端（docs/33 P1）----
    # 同样必须排在 `ledger.router` 之前：`/ledger/builtin/settings*` 与 `/ledger/{base}` 同前缀。
    ("app.modules.ledger_config.router", "router", "/api/v1", "ledger-builtin"),
    ("app.modules.ledger.router", "router", "/api/v1", "ledger"),
    # ---- 告警事件（批次层，docs/06 §4.0）----
    ("app.modules.alert.event_router", "router", "/api/v1", "alert-event"),
    # ---- 数据安全备份（docs/29）----
    # `router.py` 内部已保证 `/system/backups/meta|schedule` 先于 `/system/backups/{backup_id}`
    ("app.modules.backup.router", "router", "/api/v1", "backup"),
]
