"""模块路由注册表。新增模块只需在此追加一行。"""

ROUTERS: list[tuple[str, str, str, str]] = [
    # (module path, router attr, prefix, tag)
    ("app.modules.user.router", "router", "/api/v1", "auth-user"),
    ("app.modules.datasource.router", "router", "/api/v1", "datasource"),
    ("app.modules.resource.router", "router", "/api/v1", "resource"),
    ("app.modules.project.router", "router", "/api/v1", "project"),
    ("app.modules.applink.router", "router", "/api/v1", "applink"),
    ("app.modules.audit.router", "router", "/api/v1", "audit"),
    ("app.modules.inspect.router", "router", "/api/v1", "inspect"),
    ("app.modules.alert.router", "router", "/api/v1", "alert"),
    ("app.modules.notify.router", "router", "/api/v1", "notify"),
    ("app.modules.file.router", "router", "/api/v1", "file"),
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
    # ---- 告警事件（批次层，docs/06 §4.0）----
    ("app.modules.alert.event_router", "router", "/api/v1", "alert-event"),
]
