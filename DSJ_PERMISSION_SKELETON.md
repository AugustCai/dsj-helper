# 权限体系改造 · 可复制代码骨架

> 配套方案：[`DSJ_PERMISSION_REDESIGN_PLAN.md`](./DSJ_PERMISSION_REDESIGN_PLAN.md)　操作目录：[`DSJ_PERMISSION_ACTIONS.md`](./DSJ_PERMISSION_ACTIONS.md)
> 用途：P1 落地时直接复制到对应文件，减少从零起草的时间。**未写入项目源码**（本轮只出方案）。

---

## 1. `backend/app/modules/user/models.py`（追加 3 个模型）

```python
class SysMenu(PkMixin, TimestampMixin, Base):
    """菜单（分组或叶子）。叶子通过 page_key 指向页面。"""

    __tablename__ = "sys_menu"
    __table_args__ = (
        UniqueConstraint("menu_key", name="uk_sys_menu_key"),
        Index("idx_sys_menu_parent", "parent_menu_key"),
    )

    menu_key: Mapped[str] = mapped_column(String(64), nullable=False, comment="如 menu.task / menu.task.list")
    parent_menu_key: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="上级分组；空=顶层")
    title: Mapped[str] = mapped_column(String(64), nullable=False)
    icon: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="Element Plus 图标名")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    is_group: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    page_key: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="叶子指向的页面")
    perm_code: Mapped[str] = mapped_column(String(64), nullable=False, comment="menu:<menu_key>，冗余便于查询")
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1", comment="1启用 0停用")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="code", server_default="code", comment="code/ui")
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    # 管理员在界面上改过标题/图标/排序/归属 → 置 1，seed 不再覆盖
    is_dirty: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")


class SysPage(PkMixin, TimestampMixin, Base):
    """页面：被菜单指向，也是操作的宿主。"""

    __tablename__ = "sys_page"
    __table_args__ = (
        UniqueConstraint("page_key", name="uk_sys_page_key"),
        UniqueConstraint("menu_key", name="uk_sys_page_menu"),
    )

    page_key: Mapped[str] = mapped_column(String(64), nullable=False, comment="如 task.list")
    menu_key: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="对应菜单；空=不进侧栏的详情页")
    path: Mapped[str] = mapped_column(String(128), nullable=False, comment="前端路由路径，如 /task/list")
    route_name: Mapped[str] = mapped_column(String(64), nullable=False)
    module_key: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    icon: Mapped[str | None] = mapped_column(String(32), nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="code", server_default="code")
    is_dirty: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")


class SysAction(PkMixin, TimestampMixin, Base):
    """操作：挂在页面上的可配置功能，权限码 = code。"""

    __tablename__ = "sys_action"
    __table_args__ = (
        UniqueConstraint("action_key", name="uk_sys_action_key"),
        Index("idx_sys_action_page", "page_key"),
    )

    action_key: Mapped[str] = mapped_column(String(64), nullable=False, comment="如 task.create")
    page_key: Mapped[str] = mapped_column(String(64), nullable=False, comment="宿主页面")
    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="权限码，如 task:create")
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="code", server_default="code")
```

`SysPermission` 追加列：

```python
    perm_type: Mapped[str] = mapped_column(String(16), nullable=False, default="action", server_default="action",
                                           comment="menu/page/action")
    deprecated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
```

---

## 2. `backend/app/modules/user/permission_def.py`（页面/操作定义，节选）

```python
@dataclass(frozen=True)
class PageDef:
    key: str
    name: str
    module: str
    route_path: str
    route_name: str
    group: str                  # 侧栏分组标题（分组 key 由 group 推导：menu.<module>.group）
    menu_perm: str | None       # 独占菜单码，如 menu:task.list；详情页为 None
    icon: str = ""
    hidden_in_menu: bool = False


PAGES: list[PageDef] = [
    PageDef("wb.home", "工作台", "workbench", "/workbench", "workbench", "", None, "HomeFilled", True),
    PageDef("task.list", "任务列表", "task", "/task/list", "task-list", "工作任务", "menu:task.list", "Document"),
    PageDef("task.detail", "任务详情", "task", "/task/:id", "task-detail", "工作任务", None),
    PageDef("task.template", "任务模板", "task", "/task/templates", "task-templates", "工作任务", "menu:task.template"),
    PageDef("alert.list", "预警列表", "alert", "/alert/list", "alert-list", "预警中心", "menu:alert.list", "Bell"),
    PageDef("alert.rule", "预警规则", "alert", "/alert/rules", "alert-rules", "预警中心", "menu:alert.rule"),
    PageDef("res.list", "资源台账", "resource", "/resource/list", "resource-list", "数据资源", "menu:res.list", "Coin"),
    PageDef("res.plan", "巡检计划", "resource", "/resource/plans", "resource-plans", "数据资源", "menu:res.plan"),
    PageDef("res.job", "采集记录", "resource", "/resource/jobs", "resource-jobs", "数据资源", "menu:res.job"),
    PageDef("proj.list", "专项管理", "project", "/project", "project", "专项", "menu:proj.list", "Flag"),
    PageDef("app.home", "应用导航", "applink", "/applink", "applink", "应用导航", "menu:app.home", "Grid"),
    PageDef("board.mine", "我的看板", "dashboard", "/board/mine", "board-mine", "数据看板", "menu:board.mine"),
    PageDef("board.project", "专项看板", "dashboard", "/board/projects", "board-projects", "数据看板", "menu:board.project"),
    PageDef("board.global", "全体大板", "dashboard", "/board/global", "board-global", "数据看板", "menu:board.global"),
    PageDef("ops.calendar", "日历总览", "ops", "/ops/calendar", "ops-calendar", "运维日历", "menu:ops.calendar", "Calendar"),
    PageDef("ops.leave", "请假与审核", "ops", "/ops/leaves", "ops-leaves", "运维日历", "menu:ops.leave"),
    PageDef("ops.duty", "值班排班", "ops", "/ops/duty", "ops-duty", "运维日历", "menu:ops.duty"),
    PageDef("ops.directory", "通讯录", "ops", "/ops/directory", "ops-directory", "运维日历", "menu:ops.directory"),
    PageDef("report", "报告中心", "report", "/report", "report", "工作任务", "menu:report"),
    PageDef("sys.user", "用户与角色", "system", "/system/users", "sys-users", "系统管理", "menu:sys.user", "User"),
    PageDef("sys.org", "组织架构", "system", "/system/orgs", "sys-orgs", "系统管理", "menu:sys.org"),
    PageDef("sys.datasource", "数据源", "system", "/system/datasources", "sys-datasources", "系统管理", "menu:sys.datasource"),
    PageDef("sys.category", "分类与标签", "system", "/system/categories", "sys-categories", "系统管理", "menu:sys.category"),
    PageDef("sys.notify", "通知配置", "system", "/system/notify", "sys-notify", "系统管理", "menu:sys.notify"),
    PageDef("sys.ai", "AI 配置", "system", "/system/ai", "sys-ai", "系统管理", "menu:sys.ai"),
    PageDef("sys.audit", "审计日志", "system", "/system/audit", "sys-audit", "系统管理", "menu:sys.audit"),
    PageDef("sys.pref", "系统偏好", "system", "/system/preferences", "sys-prefs", "系统管理", "menu:sys.pref"),
    PageDef("sys.perm", "权限配置", "system", "/system/access", "sys-access", "系统管理", "menu:sys.perm", "Lock"),
    PageDef("me.profile", "个人中心", "user", "/profile", "profile", None, None, None, True),
]


@dataclass(frozen=True)
class ActionDef:
    key: str
    name: str
    code: str
    pages: tuple[str, ...]
    group: str = ""
    description: str = ""
    readonly: bool = False


ACTIONS: list[ActionDef] = [
    # ---- 工作任务 ----
    _a("task.list.create", "新建任务", "task:create", ("task.list",), "工作任务", "创建运维任务 / 专项任务"),
    _a("task.list.recognize", "从图片识别建单", "task:recognize", ("task.list",), "工作任务", "AI 识别聊天截图建任务"),
    _a("task.meta.quick", "列表内快捷改属性", "task:meta_edit", ("task.list",), "工作任务", "列表行上改优先级/截止/状态（PATCH /tasks/{id}）"),
    _a("task.receive", "接收", "task:receive", ("task.detail",), "工作任务", "认领待接收任务"),
    _a("task.assign", "派发", "task:assign", ("task.detail",), "工作任务"),
    _a("task.start", "开始处理", "task:start", ("task.detail",), "工作任务"),
    _a("task.progress", "补记进度", "task:progress", ("task.detail",), "工作任务"),
    _a("task.submit", "提交完成", "task:submit", ("task.detail",), "工作任务"),
    _a("task.confirm", "确认完成", "task:confirm", ("task.detail",), "工作任务"),
    _a("task.reject", "打回", "task:reject", ("task.detail",), "工作任务"),
    _a("task.reopen", "重开", "task:reopen", ("task.detail",), "工作任务"),
    _a("task.cancel", "撤销任务", "task:cancel", ("task.detail",), "工作任务"),
    _a("task.problem_edit", "修改问题描述", "task:problem_edit", ("task.detail",), "工作任务"),
    _a("task.subtask_manage", "增删改实施步骤", "task:subtask_manage", ("task.detail",), "工作任务"),
    _a("task.subtask_status", "更新步骤状态", "task:subtask_status", ("task.detail",), "工作任务"),
    _a("task.ai_split", "AI 拆解实施步骤", "task:ai_split", ("task.detail",), "工作任务"),
    _a("task.ai_review", "AI 评审问题描述", "task:ai_review", ("task.detail",), "工作任务"),
    _a("task.comment", "评论", "task:comment", ("task.detail",), "工作任务"),
    _a("task.follow", "关注任务", "task:follow", ("task.detail",), "工作任务", ""),
    _a("task.body_edit", "编辑任务正文", "task:edit", ("task.detail",), "工作任务", "专项任务 Markdown 正文（需编辑锁）"),
    _a("task.share", "分享", "task:share", ("task.detail",), "工作任务"),
    _a("task.close", "关闭/删除任务", "task:close", ("task.detail",), "工作任务"),
    _a("task.template.write", "维护任务模板", "task_template:write", ("task.template",), "工作任务"),
    # ---- 数据资源 ----
    _a("res.create", "新建资源", "resource:write", ("res.list",), "数据资源"),
    _a("res.edit", "编辑资源/启停", "resource:edit", ("res.list",), "数据资源"),
    _a("res.delete", "删除资源", "resource:delete", ("res.list",), "数据资源"),
    _a("res.owner", "变更负责人", "resource:owner", ("res.list",), "数据资源", "含批量改负责人（可为任意已授权用户配置）"),
    _a("res.import", "导入资源", "resource:import", ("res.list",), "数据资源"),
    _a("res.export", "导出资源", "resource:export", ("res.list",), "数据资源", "新增码；原来导出借的是 import 权限"),
    _a("res.plan.write", "维护巡检计划", "inspect:plan", ("res.list", "res.plan"), "数据资源"),
    _a("res.run_now", "立即巡检", "inspect:run_now", ("res.list", "res.plan", "res.job"), "数据资源"),
    _a("res.plan_run", "立即执行巡检计划", "inspect:plan_run", ("res.list", "res.plan"), "数据资源"),
    _a("res.job.bulk", "批量执行采集", "inspect:bulk_run", ("res.job",), "巡检"),
    _a("res.job.retry", "重试失败采集", "inspect:retry", ("res.job",), "巡检"),
    _a("res.to_task", "资源转运维任务", "resource:to_task", ("res.list",), "数据资源"),
    # ---- 预警 ----
    _a("alert.ack", "认领", "alert:ack", ("alert.list",), "预警"),
    _a("alert.resolve", "关闭预警", "alert:resolve", ("alert.list",), "预警"),
    _a("alert.silence", "静默预警", "alert:silence", ("alert.list",), "预警"),
    _a("alert.batch_ack", "批量认领/关闭", "alert:batch_ack", ("alert.list",), "预警"),
    _a("alert.to_task", "预警转任务", "alert:to_task", ("alert.list",), "预警"),
    _a("alert.trial", "试运行开关", "alert:trial", ("alert.list",), "预警", "顶栏横幅开关也用它"),
    _a("alert.rule.write", "维护预警规则", "alert_rule:write", ("alert.rule", "alert.list"), "预警"),
    _a("alert.rule.template", "维护规则模板", "alert_rule:template_write", ("alert.rule",), "预警"),
    # ---- 看板 ----
    _a("board.create", "新建看板", "board:create", ("board.mine", "board.project"), "看板"),
    _a("board.layout", "编辑布局/组件", "board:layout", ("board.mine", "board.project"), "看板"),
    _a("board.delete", "删除看板", "board:delete", ("board.mine", "board.project"), "看板"),
    _a("board.global_edit", "编辑全体大板", "board:global_edit", ("board.global",), "看板"),
    # ---- 运维日历 ----
    _a("ops.holiday", "维护节假日", "calendar:manage", ("ops.calendar",), "运维日历"),
    _a("ops.holiday_import", "导入节假日", "calendar:import", ("ops.calendar",), "运维日历"),
    _a("ops.leave.apply", "申请休假", "leave:apply", ("ops.leave", "ops.calendar"), "运维日历"),
    _a("ops.leave.approve", "审核休假", "leave:approve", ("ops.leave",), "运维日历"),
    _a("ops.duty", "排班", "duty:manage", ("ops.duty",), "运维日历"),
    _a("ops.directory_owner", "设置分类负责人", "category:owner", ("ops.directory",), "运维日历"),
    # ---- 专项 ----
    _a("proj.list.view", "查看专项", "proj_list:view", ("proj.list",), "专项", "只读页面权限（Q3 确认新增）"),
    _a("proj.create", "新建专项", "project:create", ("proj.list",), "专项"),
    _a("proj.write", "编辑专项/成员/纳管", "project:write", ("proj.list",), "专项"),
    _a("proj.delete", "删除专项", "project:delete", ("proj.list",), "专项"),
    # ---- 应用导航 ----
    _a("app.manage", "维护应用导航", "applink:manage", ("app.home",), "应用导航"),
    # ---- 报告 ----
    _a("report.view", "查看/生成/导出报告", "report:view:team", ("report",), "报告"),
    _a("report.view_all", "查看全部报告", "report:view:all", ("report",), "报告"),
    _a("report.delete", "删除报告", "report:delete", ("report",), "报告"),
    # ---- 系统 ----
    _a("sys.user.manage", "用户管理", "user:manage", ("sys.user",), "系统管理"),
    _a("sys.role.manage", "角色与授权", "role:manage", ("sys.user",), "系统管理"),
    _a("sys.org.manage", "组织架构维护", "org:manage", ("sys.org",), "系统管理"),
    _a("sys.ds.read", "查看数据源", "datasource:read", ("sys.datasource",), "系统管理"),
    _a("sys.ds.write", "维护数据源", "datasource:write", ("sys.datasource",), "系统管理"),
    _a("sys.category.write", "分类与标签维护", "system:config", ("sys.category",), "系统管理"),
    _a("sys.notify.write", "通知配置", "notify:config", ("sys.notify",), "系统管理"),
    _a("sys.ai.read", "查看 AI 配置与日志", "ai:view", ("sys.ai",), "系统管理"),
    _a("sys.ai.write", "修改 AI 配置", "system:config", ("sys.ai",), "系统管理"),
    _a("sys.audit.export", "导出审计日志", "audit:export", ("sys.audit",), "系统管理"),
    _a("sys.pref.write", "系统偏好", "system:config", ("sys.pref",), "系统管理"),
    # ---- 权限配置 ----
    _a("sys.perm.manage", "页面/菜单/操作授权", "role:manage", ("sys.perm",), "权限配置"),
    _a("sys.perm.menu_edit", "维护菜单树", "access:menu_manage", ("sys.perm",), "权限配置"),
    _a("sys.perm.catalog_edit", "维护页面/操作目录", "access:catalog_manage", ("sys.perm",), "权限配置"),
    _a("sys.perm.preview", "角色预览", "access:preview", ("sys.perm",), "权限配置"),
]
```

> `_a()` 是一个 5 行的小工厂函数，这里为篇幅省略；`group` 为空时取宿主页面的 `group`。

---

## 3. `backend/app/core/permissions.py`（改造要点 + 双闸门辅助）

```python
@dataclass
class CurrentUser:
    ...
    permissions: set[str] = field(default_factory=set)   # 兼容名 = menu + page + action 三类码并集
    page_codes: set[str] = field(default_factory=set)    # 'task.list'
    action_codes: set[str] = field(default_factory=set)  # 'task:confirm'
    menu_codes: set[str] = field(default_factory=set)    # 'menu:task.list'

    def has(self, perm: str) -> bool:
        if self.is_admin or "*" in self.permissions:
            return True
        if perm in self.permissions:
            return True
        # 老码别名：只授了 task:create 的角色仍能看到任务列表
        for alias in ALIASES.get(perm, ()):
            if alias in self.permissions:
                return True
        return False

    def has_action(self, action_key: str) -> bool:
        return self.is_admin or PERM_BY_ACTION_KEY[action_key].code in self.permissions


def require_page(page_key: str):
    """页面访问：路由级接口（列表/详情 GET）与页面守卫统一用它。"""
    def _dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        from app.modules.user.permission_def import PAGE_BY_KEY
        page = PAGE_BY_KEY.get(page_key)
        if page is None:
            raise forbidden(f"页面 {page_key} 未定义")
        if not user.is_admin and not (page.menu_perm and user.has(page.menu_perm)):
            raise forbidden(f"无页面访问权限：{page.name}", {"page_key": page_key})
        return user
    return _dep


def require_action(action_key: str):
    """操作权限：按钮背后的写接口用它（**只做角色级判断**，业务资格另由 service 判定）。"""
    def _dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        from app.modules.user.permission_def import ACTION_BY_KEY
        act = ACTION_BY_KEY.get(action_key)
        if act is None:
            raise forbidden(f"操作 {action_key} 未定义")
        if not user.has(act.code):
            raise forbidden(f"缺少权限：{act.name}", {"action": action_key, "code": act.code})
        return user
    return _dep


def require_any_page(*page_keys: str):
    def _dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        from app.modules.user.permission_def import PAGE_BY_KEY
        for k in page_keys:
            p = PAGE_BY_KEY.get(k)
            if p and (user.is_admin or (p.menu_perm and user.has(p.menu_perm))):
                return user
        raise forbidden("无页面访问权限", {"page_keys": list(page_keys)})
    return _dep
```

**双闸门（关键，不可省）**——`task/flow.py` 里保持原样，只是在调用链前面多一道角色级判断：

```python
# router.py
@router.post("/tasks/{task_id}/confirm")
def flow_confirm(..., current: CurrentUser = Depends(require_action("task.confirm"))):
    out = flow_service.flow_confirm(db, current, task_id, ...)   # ← 内部照旧 _may_confirm() 判定
    ...
```

改造后 `flow._may_confirm / _may_submit / _can_manage / _can_manage_subtasks` **一行都不改**：
- 角色级：这个角色**能不能做**"确认"这个动作（可配置）；
- 任务级：这个人**能不能对这张单**确认（代码写死，不可配置）。
两者同时满足才放行 → 现有 `test_task_flow_ops.py`（D1 底线）继续有效。

> 对外契约：新的 403 错误体带 `detail.action` / `detail.page_key`，前端据此弹「你无权执行「确认完成」，请联系管理员」而不是笼统的"没有权限"。

---

## 4. `seed` 默认授权（节选）

```python
# db/seed.py
ROLE_DEFAULTS: dict[str, list[str]] = {
    "admin": ALL_CODES,                       # 实际靠 is_admin 短路；这里只为权限矩阵回显全选
    "leader": [
        # 页面
        "menu:wb.home", "menu:task.list", "menu:task.detail", "menu:task.template", "menu:report",
        "menu:alert.list", "menu:alert.rule", "menu:res.list", "menu:res.plan", "menu:res.job",
        "menu:proj.list", "menu:app.home", "menu:board.mine", "menu:board.project", "menu:board.global",
        "menu:ops.calendar", "menu:ops.leave", "menu:ops.duty", "menu:ops.directory",
        # 操作
        "task:create", "task:recognize", "task:meta_edit", "task:receive", "task:assign", "task:start",
        "task:progress", "task:submit", "task:confirm", "task:reject", "task:reopen", "task:cancel",
        "task:problem_edit", "task:subtask_manage", "task:subtask_status", "task:ai_split", "task:ai_review",
        "task:comment", "task:follow", "task:edit", "task:share", "task:close", "task_template:write",
        "resource:write", "resource:edit", "resource:delete", "resource:owner", "resource:import",
        "resource:export", "inspect:plan", "inspect:plan_run", "inspect:run_now", "inspect:bulk_run",
        "inspect:retry", "resource:to_task",
        "alert:ack", "alert:resolve", "alert:silence", "alert:batch_ack", "alert:to_task", "alert:trial",
        "alert_rule:write", "alert_rule:template_write",
        "board:create", "board:layout", "board:delete",
        "calendar:manage", "calendar:import", "leave:apply", "leave:approve", "duty:manage", "category:owner",
        "proj_list:view", "project:create", "project:write",
        # 报告看板按页 → 报告只读/生成
        "report:view:team",
    ],
    "operator": [
        "menu:wb.home", "menu:task.list", "menu:task.detail", "menu:report",
        "menu:alert.list", "menu:res.list", "menu:res.plan", "menu:res.job",
        "menu:proj.list", "menu:app.home", "menu:board.mine", "menu:board.project",
        "menu:ops.calendar", "menu:ops.leave", "menu:ops.directory",
        "task:create", "task:recognize", "task:meta_edit", "task:receive", "task:assign", "task:start",
        "task:progress", "task:submit", "task:confirm", "task:reject", "task:reopen", "task:cancel",
        "task:problem_edit", "task:subtask_manage", "task:subtask_status", "task:ai_split", "task:ai_review",
        "task:comment", "task:follow", "task:share",
        "resource:write", "resource:edit", "resource:import", "resource:export", "resource:to_task",
        "inspect:plan", "inspect:plan_run", "inspect:run_now",
        "alert:ack", "alert:resolve", "alert:silence", "alert:to_task",
        "board:create", "board:layout", "board:delete",
        "leave:apply", "proj_list:view",
    ],
}
```

> **不变式**（seed 后必须成立的断言，写进 `test_access_seed.py`）：
> 1. `leader`/`operator` 都没有 `access:*` 与任何 `sys.*` 页面码（防越权默认值）；
> 2. `operator` 没有 `resource:delete` / `resource:owner`；
> 3. 每个 `menu:*` 码都存在对应菜单；每个动作的 `code` 都存在 `sys_permission`；
> 4. 每个非详情页都同时出现在至少一个内置角色的页面授权里（否则等于默认对所有人隐藏，升级即"功能消失"）。

---

## 5. 前端：服务端菜单 store + 渲染（节选）

```ts
// stores/menu.ts  ← 新增
import { defineStore } from 'pinia'
import { get } from '@/api/http'
import { FALLBACK_MENU } from '@/components/common/AppNav'   // 接口失败时的兜底（旧 menuTree 原样搬过去）

export interface NavNode {
  menu_key: string; title: string; icon?: string; is_group: boolean;
  page_key?: string; path?: string; badge?: string; children?: NavNode[]
}

export const useMenuStore = defineStore('menu', {
  state: () => ({
    nav: [] as NavNode[],
    loaded: false,
    degraded: false,          // true = 用的兜底菜单，顶栏显示"菜单加载失败"
    previewRoleId: null as number | null,
  }),
  actions: {
    async load(force = false) {
      if (this.loaded && !force) return
      try {
        this.nav = await get<NavNode[]>('/nav/menu', this.previewRoleId ? { preview_role_id: this.previewRoleId } : undefined)
        this.degraded = false
      } catch {
        this.nav = FALLBACK_MENU
        this.degraded = true
      }
      this.loaded = true
    },
    async preview(roleId: number | null) { this.previewRoleId = roleId; this.loaded = false; await this.load(true) },
  },
})
```

`DefaultLayout.vue` 的改动只有三处：

```diff
-          <template v-for="node in visibleMenu" :key="node.path">
-            <el-sub-menu v-if="node.children?.length" :index="node.path">
+          <template v-for="node in menuStore.nav" :key="node.menu_key">
+            <el-sub-menu v-if="node.children?.length" :index="node.menu_key">
-              <el-menu-item v-for="child in node.children" :key="child.path" :index="child.path">
+              <el-menu-item v-for="child in node.children" :key="child.menu_key" :index="child.path!">
```

```diff
-import { menuTree, type MenuNode } from '@/router'
...
-const visibleMenu = computed(() => filterMenu(menuTree))
+const menuStore = useMenuStore()
+onMounted(() => menuStore.load())
+// 面包屑改用 useBreadcrumb(menuStore.nav, route.path, route.meta?.title)，
+// 并支持三级（分组 → 菜单 → 详情页标题）
```

**路由守卫**（`router/index.ts`）：

```ts
router.beforeEach(async (to) => {
  ...
  const pageKey = to.meta.page_key as string | undefined
  if (pageKey && !auth.hasPage(pageKey)) {
    return { name: 'forbidden', query: { from: to.fullPath, page: pageKey } }
  }
  if (!auth.navLoaded) await useMenuStore().load()
  return true
})
```

> `ForbiddenView` 增强：显示"你没有「任务模板」的访问权限，需要开通请联系管理员（权限码 menu:task.template）"，
> 而不是干巴巴一句 403——现场排查时最有用的一句话。

---

## 6. 迁移文件骨架 `0010_access_control.py`

```python
revision = "0010_access_control"
down_revision = "0009_task_problem_review"

from app.core.dbtypes import PK_TYPE   # MySQL BIGINT / SQLite INTEGER（SQLite 单测要能自增）

def upgrade() -> None:
    op.create_table(
        "sys_menu",
        sa.Column("id", PK_TYPE, primary_key=True, autoincrement=True),
        sa.Column("menu_key", sa.String(64), nullable=False),
        sa.Column("parent_menu_key", sa.String(64), nullable=True),
        sa.Column("title", sa.String(64), nullable=False),
        sa.Column("icon", sa.String(32), nullable=True),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_group", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("page_key", sa.String(64), nullable=True),
        sa.Column("perm_code", sa.String(64), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("source", sa.String(16), nullable=False, server_default="code"),
        sa.Column("is_builtin", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("is_dirty", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("menu_key", name="uk_sys_menu_key"),
    )
    op.create_index("idx_sys_menu_parent", "sys_menu", ["parent_menu_key"])
    op.create_table("sys_page", ...)    # 同 §1 字段
    op.create_table("sys_action", ...)
    op.add_column("sys_permission", sa.Column("perm_type", sa.String(16), nullable=False, server_default="action"))
    op.add_column("sys_permission", sa.Column("deprecated", sa.Boolean(), nullable=False, server_default="0"))
    op.add_column("sys_permission", sa.Column("sort", sa.Integer(), nullable=False, server_default="0"))
    # 数据迁移不写在 migration 里：由启动命令里的 `python -m app.cli seed`（幂等）负责，
    # 与现有 sys_permission / 内置角色一致（AGENTS.md §6.2：只跑迁移 ≠ 数据就绪）。

def downgrade() -> None:
    op.drop_column("sys_permission", "sort"); ...
    op.drop_table("sys_action"); op.drop_table("sys_page"); op.drop_table("sys_menu")
```

**升级核对**（写进 `AGENTS.md` §6.2）：
```bash
docker compose exec -T api python -c "from app.db.seed import ..."   # 打印 sys_menu / sys_page / sys_action / sys_permission 计数
docker compose exec -T api python -m app.cli access-sync --dry-run   # 必须输出 0 待同步
```
