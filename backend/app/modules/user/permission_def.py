"""页面 / 操作 / 默认菜单树 的定义（三层权限模型的**代码侧唯一事实来源**）。

设计见 `DSJ_PERMISSION_REDESIGN_PLAN.md` §2：三层是

    菜单(menu:* )  ──►  页面(menu:<page_key>)  ──►  操作(<module>:<verb>)

- **菜单**：侧栏是不是显示这一栏。菜单的"存在"以数据库 `sys_menu` 为准（管理员可增删改），
  本文件的 `DEFAULT_NAV` 只是**出厂默认树**，由 seed 首次落库；之后只补新 key，不覆盖管理员改动。
- **页面**：能不能进这个页面 / 调它的数据接口。页面 key 必须在前端路由里真实存在。
- **操作**：页面里哪个按钮/动作能做。权限码即操作码（沿用旧的"按动作授权"风格）。

本文件是"key 的定义表"（中文名、分组、图标、路由、适用页面），**不是**"授权快照"；
授权永远在数据库里（`sys_role_permission`）。

约定（新增页面/操作时必须同步本文件，`tests/test_access_catalog.py` 守回归）：
1. 每个 `require_action("key")` / `require_page("key")` 引用的 key 必须在本文件定义；
2. 每个页面的 `route_path` 必须存在于前端路由表；
3. 每个操作必须有唯一的权限码；
4. 内置角色默认授权（`ROLE_DEFAULT_CODES`）必须覆盖每个"非详情页"的页面码，
   否则升级后该菜单对所有人隐藏（功能"消失"）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# ====================================================================== 权限码类型
PERM_TYPE_MENU = "menu"
PERM_TYPE_PAGE = "page"
PERM_TYPE_ACTION = "action"


def menu_code(menu_key: str) -> str:
    """菜单 key → 权限码。"""
    return f"menu:{menu_key}"


# ====================================================================== 页面定义
@dataclass(frozen=True)
class PageDef:
    """页面定义。

    `menu_code` 是**进入该页面所必须的权限码**（页面码）。
    详情页（hidden_in_menu=True）不单独出现在侧栏，但仍有自己的页面码，
    其权限由后端 `require_page` 与前端路由守卫使用。
    """

    key: str
    name: str
    module: str
    route_path: str
    route_name: str
    group: str
    icon: str = ""
    hidden_in_menu: bool = False
    description: str = ""

    @property
    def page_code(self) -> str:
        """页面码；**空字符串表示"无码页面"（所有登录用户可见）**。

        `group=""` 是本文件里"不属于任何模块分组"的写法，专用于工作台 / 个人中心这类
        人人可进的页面（见 PAGES 顶部的注释）。早期这里无条件 `menu_code(self.key)`，
        导致 `menu:me.profile` 这类码根本没有角色持有 —— 后端 `CurrentUser.has_page()`
        的 `if not page.page_code: return True` 分支永远走不到（死代码），
        前端守卫据此判 false 跳 403，再叠加"强制改密"重定向形成 **403 ↔ /profile 无限往返**
        （URL 里 query 被反复 URL 编码，指数膨胀直到浏览器主线程卡死，真实事故）。
        诊断隐患：别再让 page_code 无条件非空，否则 `has_page` 的"无码页面"语义彻底失效。
        """
        return menu_code(self.key) if self.group else ""

    @property
    def is_tab(self) -> bool:
        """是否"已并入宿主页面"的 Tab 页（`TabHiddenPageDef`）。

        ⚠️ 与 `page_code == ""`（无码页面）**必须分开**：两者在 `page_code` 上都返回空串，
        但语义完全相反——无码页面是"人人可进"（工作台/个人中心），Tab 页是
        "跟着宿主页面走"（系统设置的三个 Tab，宿主页面有码）。混为一谈会让
        `web/src/stores/auth.ts` 的 `NO_CODE_PAGES` 把通知配置/AI 配置/系统偏好看成
        "人人可进"，权限配置页与前端守卫口径立刻打架。
        """
        return False


class TabHiddenPageDef(PageDef):
    """**系统设置的 Tab 页**：页面已并入宿主页面（`tab_of`），不再单独出现在侧栏与权限矩阵里。

    为什么不是直接删掉这三个页面：
    - `ACTIONS` 里 `sys.notify.write` / `sys.ai.read|write` / `sys.pref.write` 的**宿主页面**还是它们，
      `require_action()` 与权限配置页都按宿主页面找菜单链；删页面 = 这三个操作码悬空。
    - 接口（`/system/notify-config`、`/system/ai-config`、`/system/preferences`）的闸门是操作码，
      不是页面码，所以保留页面定义不影响后端鉴权。

    为什么 `group=""`（无页面码）：
    - 合并后「能不能进系统设置」是宿主页面码 `menu:sys.settings` 一件事；再给 Tab 发页面码
      等于同一个页面有四个码，取消其中一个就会出现"侧栏有入口、Tab 里全是 403"。
    - `group=""` 的页面在 `page_code` 上返回空串 —— 前端 `NO_CODE_PAGES` 只需登记宿主页面，
      Tab 页不会进 `PAGE_CODES`，也不会被 `_grant_codes` 展开。
    - 级联：`access_service._expand_with_parents` 里勾 Tab 内操作 → 自动带宿主的页面码与菜单码
      （`PAGE_TAB_OF`），保证"配了 AI 配置操作但进不去系统设置"不会发生。
    """

    tab_of: str = ""

    def __init__(self, key: str, name: str, module: str, route_path: str, route_name: str,
                 icon: str = "", description: str = "", *, tab_of: str) -> None:
        super().__init__(
            key=key,
            name=name,
            module=module,
            route_path=route_path,
            route_name=route_name,
            # ⚠️ 无码页面的判据就是 `group == ""`（见 PageDef.page_code），这里**故意**传空串
            group="",
            icon=icon,
            hidden_in_menu=True,
            description=description,
        )
        object.__setattr__(self, "tab_of", tab_of)

    @property
    def is_tab(self) -> bool:
        return True


PAGES: list[PageDef] = [
    # ---- 工作台 / 个人中心（无权限码：所有登录用户可见）----
    PageDef("wb.home", "工作台", "workbench", "/workbench", "workbench", "", "HomeFilled", True),
    PageDef("me.profile", "个人中心", "user", "/profile", "profile", "", "", True),
    # ---- 工作任务 ----
    PageDef("task.list", "任务列表", "task", "/task/list", "task-list", "工作任务", "Document"),
    PageDef("task.detail", "任务详情", "task", "/task/:id", "task-detail", "工作任务", "", True),
    # 任务分类（docs/22 §5.1）：原「任务模板」页整体改为「任务分类」页（维护分类及其问题描述模板）。
    # 注意 page_key 必须与前端路由的 `meta.page_key` 一致（`/task/categories`），
    # 改名由迁移 0013 同步 `sys_menu` / `sys_page` 行，老库不会丢管理员配过的菜单。
    PageDef("task.category", "任务分类", "task", "/task/categories", "task-categories", "工作任务", "Files"),
    # 任务导图（docs/21）：任务全景只读视图。图标用 Connection（导图/网络结构）；
    # **不要用 Share**——本项目 Share 的语义是"任务分享/免登录分享链接"，会误导。
    PageDef("task.map", "任务导图", "task", "/task/map", "task-map", "工作任务", "Connection"),
    # 报告中心（docs/27 §6.8）：**只有周报**，每人一周一份；月报已下线。
    # `sys.report_template` = 「系统管理 → 周报模板」页（正文模板 / AI 提示词 / 生成时间）。
    PageDef("report", "报告中心", "report", "/report", "report", "工作任务", "Document"),
    PageDef("sys.report_template", "周报模板", "system", "/system/report-template", "sys-report-template", "系统管理", "Tickets"),
    # ---- 数据资源 ----
    PageDef("res.list", "资源台账", "resource", "/resource/list", "resource-list", "数据资源", "Coin"),
    PageDef("res.detail", "资源详情", "resource", "/resource/:id", "resource-detail", "数据资源", "", True),
    PageDef("res.plan", "巡检计划", "resource", "/resource/plans", "resource-plans", "数据资源", "Timer"),
    PageDef("res.job", "采集记录", "resource", "/resource/jobs", "resource-jobs", "数据资源", "List"),
    # 第 17 轮菜单重组：数据源 / 分类与标签从「系统管理」移到「数据资源」（它们是资源台账的上游基础数据，
    # 管理员配完就按这套口径管资源，混在系统管理里反而难找）。**page_key / 权限码 / 路由路径都不变**，
    # `group` 决定权限配置页的分组展示；存量 `sys_menu` 行的 `parent_menu_key` 由迁移 0019 改。
    # ⚠️ 只在这里定义一次：再在别处写第二份会让 `PAGES` 出现同 key 的两个条目，
    #    seed 时 `sys_page.page_key` 唯一键直接冲突（本轮真实踩到）。
    PageDef("sys.datasource", "数据源", "system", "/system/datasources", "sys-datasources", "数据资源", "Coin"),
    PageDef("sys.category", "分类与标签", "system", "/system/categories", "sys-categories", "数据资源", "CollectionTag"),
    # ---- 预警中心 ----
    PageDef("alert.list", "预警列表", "alert", "/alert/list", "alert-list", "预警中心", "Bell"),
    PageDef("alert.rule", "规则模板", "alert", "/alert/rules", "alert-rules", "预警中心", "SetUp"),
    # ---- 数据看板 ----
    PageDef("board.mine", "我的看板", "dashboard", "/board/mine", "board-mine", "数据看板", "DataAnalysis"),
    PageDef("board.project", "专项看板", "dashboard", "/board/projects", "board-projects", "数据看板", "DataAnalysis"),
    PageDef("board.global", "全体大板", "dashboard", "/board/global", "board-global", "数据看板", "DataBoard"),
    # 任务看板（docs/24）：管理视角——组内「谁在干什么 / 谁超期 / 完成了多少」。
    # 与另外三块的区别：那三块是**资源/预警/任务混合**的通用看板；这一块是**按人**的任务管理视图。
    PageDef("board.task", "任务看板", "dashboard", "/board/task", "board-task", "数据看板", "Tickets"),
    # ---- 运维日历 ----
    PageDef("ops.calendar", "日历总览", "ops", "/ops/calendar", "ops-calendar", "运维日历", "Calendar"),
    PageDef("ops.leave", "请假与审核", "ops", "/ops/leaves", "ops-leaves", "运维日历", "Document"),
    PageDef("ops.duty", "值班排班", "ops", "/ops/duty", "ops-duty", "运维日历", "AlarmClock"),
    PageDef("ops.directory", "通讯录", "ops", "/ops/directory", "ops-directory", "运维日历", "Notebook"),
    # ---- 专项 ----
    PageDef("proj.list", "专项管理", "project", "/project", "project", "专项", "Flag"),    # 专项详情（docs/20 §4.1 / §10.1）：文档库 / 任务 / 里程碑 / 成员 / 动态 五个 tab。
    # hidden_in_menu=True —— 详情页不进侧栏（从列表点进去），但**仍有自己的页面码**，
    # `require_page("proj.detail")` 与前端路由 meta.page_key 都用它（否则成员/文档接口无页面闸门）。
    PageDef(
        "proj.detail",
        "专项详情",
        "project",
        "/project/:id",
        "project-detail",
        "专项",
        "Flag",
        True,
        description="文档库/任务/里程碑/成员/动态",
    ),
    # ---- 应用导航 ----
    PageDef("app.home", "应用导航", "applink", "/applink", "applink", "应用导航", "Grid"),
    # ---- 系统管理 ----
    PageDef("sys.user", "用户与角色", "system", "/system/users", "sys-users", "系统管理", "User"),
    PageDef("sys.org", "组织架构", "system", "/system/orgs", "sys-orgs", "系统管理", "OfficeBuilding"),
    # （数据源 / 分类与标签 的 PageDef 见上方「数据资源」段 —— 第 17 轮起菜单归到数据资源，
    #   但 `module` 仍是 `system`，页面定义仍然唯一，**不要在这里再写一份**。）
    # 系统设置（第 17 轮）：一个页面用多个 Tab 装下「通知配置 / AI 配置 / 系统偏好」——
    # **页面码只有一个 `menu:sys.settings`**，不再给每个 Tab 单独发页面码/菜单。
    # 取舍：Tab 内的操作码（`notify:config` / `system:config`）保持细粒度不变，
    # 所以"能进系统设置但只能改偏好"仍然配得出来；见 `_expand_with_parents` 里对
    # `TabHiddenPageDef` 的级联处理（勾 Tab 内操作 → 自动带上系统设置的页面码与菜单码）。
    PageDef(
        "sys.settings",
        "系统设置",
        "system",
        "/system/settings",
        "sys-settings",
        "系统管理",
        "Tools",
        description="通知配置 / AI 配置 / 系统偏好",
    ),
    # 审计日志（docs/25 第 18 轮）：**页面保留、不进侧栏（hidden_in_menu=True）**。
    # 三个日志页合并成一个「系统日志」页（`sys.log`，三个 tab）。`sys.audit` 这个**页面**必须留着：
    # ① `GET /audit-logs` 仍挂 `require_action("sys.audit.read")`，该动作的 `pages=("sys.audit",)`
    #    要靠它对角色做级联授权，删了动作就悬空；
    # ② 合并页的「审计日志」tab 用它判可见性（`auth.hasPage('sys.audit')`）。
    # `hidden_in_menu=True` = 「有页面码、但不再对应侧栏菜单项」，与详情页同一语义
    # （`_nav_key_of` 据此不生成菜单 key）。前端 `/system/audit` 仍保留一条重定向到合并页。
    PageDef("sys.audit", "审计日志", "system", "/system/audit", "sys-audit", "系统管理", "Tickets", hidden_in_menu=True),
    # 运行日志（docs/25 P3）：按 trace_id 查后端运行日志/异常堆栈，**默认只 admin**
    # （含内部堆栈与库表名，给组长等于把生产内部结构摊开）
    PageDef("sys.log", "系统日志", "system", "/system/logs", "sys-logs", "系统管理", "Document"),
    # 台账设置（docs/31）：动态台账的**配置端**页面（`/system/ledger-settings`）。
    # ⚠️ 它只管"配不配得出台账"，**不是动态台账的查看入口**：查看端没有页面/菜单/页面码，
    #    可见性完全继承宿主台账页面（`LedgerSpec.page_key`）——这是用户定案 D3，
    #    `tests/test_access_catalog.py::TestLedgerDynamicCatalog::test_dynamic_ledger_has_no_page_or_menu`
    #    是这条口径的反向金丝雀（将来有人"顺手"给动态台账加页面码，它必须红）。
    # ⚠️ **`module` 必须是 `"system"`（不是 docs/31 §6.2 草案里的 `ledger_dynamic`）**：
    #    `_is_sys_menu_code()` 与 `test_default_grants_cover_expected_pages` 都按 `module == "system"`
    #    判"这是系统页"。写成 `ledger_dynamic` 会同时出现两个错误：
    #    ① 菜单码 `menu:sys.ledger_setting` 被当成业务码**默认授给 leader/operator**（越权门禁被绕过）；
    #    ② 页面被要求出现在内置角色默认授权里（契约测试红），但它是管理员专属页。
    PageDef("sys.ledger_setting", "台账设置", "system", "/system/ledger-settings", "sys-ledger-settings", "系统管理", "Tickets"),
    # ---- 权限配置（docs: 权限重构方案 §4.4）----
    # 第 17 轮：**菜单**位置移入「系统管理」分组（见 DEFAULT_NAV 的 `_leaf("sys.perm", ...)`），
    # 但**页面分组 `group` 保持 main 上的「权限配置」不变** —— 它是权限矩阵里的展示分组，
    # 与菜单归属是两件事；改它会凭空多出一个"分组搬家"，扩大本次改动面且没有收益。
    # ⚠️ 可见性只看叶子自己的 `menu:sys.perm`（分组码只是导航入口，不是硬门槛）。
    PageDef("sys.perm", "权限配置", "system", "/system/access", "sys-access", "权限配置", "Lock"),
    # ---- 系统设置的 Tab 页（第 17 轮，hidden_in_menu=True 且 **无独立页面码**）----
    # 这三个页面已并入 `sys.settings`，但保留 PageDef 是**必须的**：
    #   ① `ACTIONS` 里 `sys.notify.write` / `sys.ai.read/write` / `sys.pref.write` 的宿主页面还是它们，
    #      `test_action_host_pages_exist` 要求宿主页面存在，`require_action` 也按宿主页面派页面链；
    #   ② 它们的 `page_code` 必须是空串（`group=""`）——否则等于又发了一个页面码，
    #      "进入系统设置"与"能不能改 AI 配置"会被混成两件事，且旧路由的 `meta.page_key` 会判 403。
    # 详情见 `TabHiddenPageDef` 与 `PAGE_TAB_OF`。
    TabHiddenPageDef("sys.notify", "通知配置", "system", "/system/notify", "sys-notify", "系统设置", "Message", tab_of="sys.settings"),
    TabHiddenPageDef("sys.ai", "AI 配置", "system", "/system/ai", "sys-ai", "系统设置", "MagicStick", tab_of="sys.settings"),
    TabHiddenPageDef("sys.pref", "系统偏好", "system", "/system/preferences", "sys-prefs", "系统设置", "Setting", tab_of="sys.settings"),
    # 数据备份（docs/29）：第 17 轮「系统设置用多个 Tag 装」的延续，**同样不给独立页面码**。
    # 进这个 Tab 靠宿主 `menu:sys.settings`；能不能备份/下载/删除/改定时，各由 `backup:*` 操作码决定
    # （默认只给 admin，见 `SYS_ONLY_CODES`）。
    TabHiddenPageDef("sys.backup", "数据备份", "system", "/system/settings?tab=backup", "sys-backup", "系统设置", "FolderOpened", tab_of="sys.settings"),
    # 工作任务对接三方 TMS（docs/34）：系统设置第 5 个 Tab；进 Tab 靠宿主 `menu:sys.settings`，
    # 能否配置/立即同步由 `tms:config`（默认仅 admin）决定。
    TabHiddenPageDef("sys.tms", "工作任务", "system", "/system/settings?tab=tms", "sys-tms", "系统设置", "Connection", tab_of="sys.settings"),
]

# ---- 台账（docs/23a §13.2：**由 SPECS 生成式展开，禁止逐台账手写**）----
# 每张台账自动得到：1 个页面 + 1 条菜单叶子 + 5 个操作码（read/write/delete/import/export）。
# 新增台账只需在 `app/modules/ledger/specs/__init__.py` 的 `_SPEC_LIST` 登记一行，这里自动生效。
# ⚠️ 模块级导入放这里（PAGES 定义之后）：`ledger.specs` 只依赖 `ledger.spec`，不反向依赖本模块，
#    不会形成循环导入。
from app.modules.ledger.specs import SPECS as _LEDGER_SPECS  # noqa: E402

for _s in _LEDGER_SPECS:
    PAGES.append(
        PageDef(
            key=_s.page_key,
            name=_s.title,
            module="ledger",
            route_path=_s.route_path,
            route_name=_s.page_key.replace(".", "-"),
            group="台账管理",
            icon=_s.icon,
            description=f"台账：{_s.title}",
        )
    )

PAGE_BY_KEY: dict[str, PageDef] = {p.key: p for p in PAGES}

# 页面 key → 页面码（含详情页）；无码页面（工作台/个人中心）不在其中
PAGE_CODES: dict[str, str] = {p.key: p.page_code for p in PAGES}

# 菜单 key → 叶子菜单指向的页面 key（`menu.task.list` → `task.list`；
# 分组/无页面菜单不在其中）。分组的 key 是 `menu.<module>`，叶子是 `menu.<page_key>`。
PAGE_KEY_BY_MENU: dict[str, str] = {
    f"menu.{p.key}": p.key for p in PAGES if not p.hidden_in_menu
}

# 页面分组顺序（权限配置页 / 菜单树默认排序）
PAGE_GROUP_ORDER: list[str] = [
    "工作任务",
    "数据资源",
    "预警中心",
    "数据看板",
    "运维日历",
    "专项",
    # 台账管理（docs/23a）：分组由 SPECS 自动展开页面，但分组名只需要在这里登记**一次**
    "台账管理",
    "应用导航",
    "报告",
    "系统管理",
    # 第 17 轮：`sys.perm` 的页面 `group` 仍是「权限配置」（不随菜单搬家），
    # 必须在这里登记，否则 `PERMISSIONS` 的 `PERMISSION_GROUP_ORDER.index()` 取不到 →
    # 排序落到 99，权限配置页里这一组会被挤到最后且顺序不稳定。
    "权限配置",
    "其他",
]

# 页面 key → 它作为 Tab 并入的宿主页面 key（第 17 轮：系统设置的三个 Tab）。
# 只有 `TabHiddenPageDef` 会进这张表；`access_service._expand_with_parents` 与
# `_is_sys_menu_code` 用它把"Tab 内的操作"当成"宿主页面下的操作"处理。
PAGE_TAB_OF: dict[str, str] = {p.key: p.tab_of for p in PAGES if isinstance(p, TabHiddenPageDef)}


# ====================================================================== 操作定义
@dataclass(frozen=True)
class ActionDef:
    """操作定义。

    - `key`：操作 key（后端 `require_action` 用它，前端 `v-has-perm` 用 `code`）；
    - `code`：权限码（**角色授权的最小单位**）；
    - `pages`：该操作可以出现在哪些页面（第一项是宿主页面，其余是"同码跨页复用"）；
    - `readonly_action`：只读型操作（不改变数据），给内置角色默认授予；
    - `no_default`：默认**不**授予内置角色（危险动作，需要管理员显式勾选）。
    """

    key: str
    name: str
    code: str
    pages: tuple[str, ...]
    description: str = ""
    group: str = ""
    readonly_action: bool = False
    no_default: bool = False

    @property
    def page_key(self) -> str:
        return self.pages[0]


def _a(
    key: str,
    name: str,
    code: str,
    page: str | tuple[str, ...],
    desc: str = "",
    *,
    readonly: bool = False,
    no_default: bool = False,
) -> ActionDef:
    pages = (page,) if isinstance(page, str) else tuple(page)
    return ActionDef(key=key, name=name, code=code, pages=pages, description=desc, readonly_action=readonly, no_default=no_default)


ACTIONS: list[ActionDef] = [
    # ------------------------------------------------------------------ 工作任务
    _a("task.list.create", "新建任务", "task:create", "task.list", "创建运维任务 / 专项任务"),
    _a("task.list.image_task", "从图片识别建单", "task:recognize", "task.list", "AI 识别聊天截图建任务"),
    _a("task.list.meta_edit", "列表内快捷改属性", "task:meta_edit", "task.list", "改优先级 / 截止时间 / 状态"),
    _a("task.detail.receive", "接收", "task:receive", "task.detail", "认领待接收任务"),
    _a("task.detail.assign", "派发", "task:assign", "task.detail"),
    _a("task.detail.start", "开始处理", "task:start", "task.detail"),
    _a("task.detail.progress", "补记进度", "task:progress", "task.detail"),
    _a("task.detail.submit", "提交完成", "task:submit", "task.detail"),
    _a("task.detail.confirm", "确认完成", "task:confirm", "task.detail"),
    _a("task.detail.reject", "打回", "task:reject", "task.detail"),
    _a("task.detail.reopen", "重开", "task:reopen", "task.detail"),
    _a("task.detail.cancel", "撤销任务", "task:cancel", "task.detail", "仅创建人可撤销（资格判定）"),
    _a(
        "task.detail.stop",
        "停止任务",
        "task:stop",
        "task.detail",
        "责任人/创建人可直接关闭（资格判定；关闭来源记 stop，不算确认完成）",
    ),
    _a(
        "task.detail.suspend",
        "挂起 / 恢复任务",
        "task:suspend",
        "task.detail",
        "责任人可挂起（自动排到列表最后）并恢复（资格判定）",
    ),
    _a("task.detail.member", "编辑协作人", "task:member", "task.detail", "整体设置任务的协作人"),
    _a("task.detail.problem_edit", "修改问题描述", "task:problem_edit", "task.detail", "含附件增删"),
    _a("task.detail.subtask_manage", "增删改实施步骤", "task:subtask_manage", "task.detail"),
    _a("task.detail.subtask_status", "更新步骤状态/备注", "task:subtask_status", "task.detail"),
    _a("task.detail.ai_split", "AI 拆解实施步骤", "task:ai_split", "task.detail"),
    _a("task.detail.ai_review", "AI 评审问题描述", "task:ai_review", "task.detail"),
    _a("task.detail.comment", "评论", "task:comment", "task.detail"),
    _a("task.detail.follow", "关注/取消关注", "task:follow", "task.detail"),
    _a("task.detail.body_edit", "编辑任务正文", "task:edit", "task.detail", "专项任务 Markdown 正文（需编辑锁）"),
    _a("task.detail.share", "分享", "task:share", "task.detail"),
    _a("task.detail.urge", "催办", "task:urge", "task.detail", "催办任务相关人员（每任务每天一次；仅任务负责人可催办，业务层再校验）"),
    _a("task.detail.close", "关闭/删除任务", "task:close", "task.detail"),
    # 三方任务系统（docs/34）：列表同步按钮 / 详情同步到三方 / 新建任务勾选同步（默认授 admin/leader/operator）
    _a("task.list.tms_sync", "同步三方任务系统", "task:tms_sync", "task.list", "列表「同步三方任务」、详情「同步到三方系统」、新建任务勾选同步到三方"),
    # 任务分类（docs/22 §5.5）。原来只有一个 `task_template:write` 管全部操作，
    # 现在按"查看 / 改 / 删 / AI 生成"拆成 4 个码：能建≠能删、写模板的人不一定有 CRUD 权。
    # ⚠️ 这 3 个非只读码全部登记在 `_CATEGORY_NO_DEFAULT_ACTION_CODES`，**默认不授予内置角色**，
    #    授不授由管理员在「权限配置」页勾（否则取消授权后 seed 又会补回来）。
    _a("task.category.read", "查看任务分类", "task_category:read", "task.category", "只读", readonly=True),
    _a("task.category.write", "新建 / 编辑 / 停用分类", "task_category:write", "task.category", "含恢复默认模板"),
    _a("task.category.delete", "删除自定义分类", "task_category:delete", "task.category", "内置分类不可删；有任务引用 409"),
    _a("task.category.ai_draft", "AI 一键生成分类模板", "task_category:ai_draft", "task.category", "可单独授给会写模板的人而不给 CRUD"),
    # 任务导图（docs/21 §6.3）：两个**只读**操作码。
    # ⚠️ 不是"只声明不授权"——页面码 `menu:task.map` 授给角色时这两个必须一起有，
    #    否则"菜单能看见、进去是空图"。两者都不产生数据变更，默认授予风险低。
    _a("task.map.view", "查看任务导图", "task_map:view", "task.map", "任务全景（只读）", readonly=True),
    _a("task.map.export", "导出导图 / 复制大纲", "task_map:export", "task.map", "PNG + Markdown 大纲（只读输出）", readonly=True),
    # ------------------------------------------------------------------ 报告（docs/27 周报改版）
    # 语义变化：报告中心只剩「个人周报」，每人一周一份。
    # - 查看/生成/编辑/重新生成 都**只在本人范围内生效**（业务层判定，双栅门不可放宽）；
    # - `report:view:all` / `report:manage` 是"看/管别人"的越权码，默认只给管理员。
    _a("report.view", "查看周报", "report:view:team", "report", "既有码（语义收窄为查看）；本人 + 组长本组"),
    _a("report.view_all", "查看他人周报", "report:view:all", "report", "既有码；不限范围查看全部周报"),
    _a("report.regenerate", "重新生成周报", "report:regenerate", "report", "本人点「重新生成」→ 再次入队"),
    _a("report.edit", "编辑周报正文", "report:edit", "report", "本人补「下周工作计划」/ 改 AI 总结"),
    _a("report.manage", "管理他人周报与批次", "report:manage", "report", "对任意人重新生成 / 补跑批次（默认仅管理员）"),
    _a("report.delete", "删除报告", "report:delete", "report", "既有码"),
    # 系统管理 → 周报模板（docs/27 §6.8）：格式 / AI 提示词 / 生成时间
    _a("report_template.read", "查看周报模板与生成设置", "report_template:read", "sys.report_template", "只读", readonly=True),
    _a("report_template.write", "维护周报模板与生成设置", "report_template:write", "sys.report_template", "正文 / 提示词 / 生成时间 / 补跑窗口"),
    # ------------------------------------------------------------------ 数据资源
    _a("res.create", "新建资源", "resource:write", "res.list", "含详情页编辑入口"),
    _a("res.edit", "编辑资源/启用停用", "resource:edit", ("res.list", "res.detail")),
    _a("res.delete", "删除资源", "resource:delete", "res.list"),
    _a("res.owner", "变更负责人", "resource:owner", "res.list", "转移资源可见范围，默认只给组长/管理员"),
    _a("res.import", "导入资源", "resource:import", "res.list"),
    _a("res.export", "导出资源", "resource:export", "res.list"),
    _a("res.plan.write", "维护巡检计划", "inspect:plan", ("res.list", "res.plan", "res.detail")),
    _a("res.run_now", "立即巡检", "inspect:run_now", ("res.list", "res.detail")),
    _a("res.plan_run", "立即执行巡检计划", "inspect:plan_run", ("res.list", "res.plan", "res.detail")),
    _a("res.job.bulk", "批量执行采集", "inspect:bulk_run", "res.job"),
    _a("res.job.retry", "重试失败采集", "inspect:retry", "res.job"),
    _a("res.to_task", "资源转运维任务", "resource:to_task", "res.detail"),
    # ------------------------------------------------------------------ 预警
    _a("alert.ack", "认领", "alert:ack", "alert.list"),
    _a("alert.resolve", "关闭预警", "alert:resolve", "alert.list"),
    _a("alert.silence", "静默预警", "alert:silence", "alert.list"),
    _a("alert.batch_ack", "批量认领/关闭", "alert:batch_ack", "alert.list"),
    _a("alert.to_task", "预警转任务", "alert:to_task", "alert.list"),
    _a("alert.trial", "试运行开关", "alert:trial", "alert.list", "顶栏试运行横幅也用它"),
    _a("alert.rule.write", "维护预警规则", "alert_rule:write", ("alert.rule", "alert.list")),
    _a("alert.rule.template", "维护规则模板", "alert_rule:template_write", "alert.rule"),
    # ------------------------------------------------------------------ 看板
    _a("board.mine.create", "新建看板", "board:create", ("board.mine", "board.project")),
    _a("board.mine.layout", "编辑布局/增删组件", "board:layout", ("board.mine", "board.project")),
    _a("board.mine.delete", "删除看板", "board:delete", ("board.mine", "board.project")),
    _a("board.global.edit", "编辑全体大板", "board:global_edit", "board.global"),
    # 任务看板（docs/24）：`view` 是只读码、由页面派生（不另授）；`export` 单独可授——
    # 组长要给上级汇报才导出，运维人员装了入口也不该顺带拿到全员明细导出。
    _a("board.task.view", "查看任务看板（团队视角）", "task_board:view", "board.task", "按人统计组内任务，只读", readonly=True),
    _a("board.task.export", "导出任务看板", "task_board:export", "board.task", "导出为 Excel/CSV，含全员明细", readonly=True),
    # ------------------------------------------------------------------ 运维日历
    _a("ops.calendar.holiday", "维护节假日/调休", "calendar:manage", "ops.calendar"),
    _a("ops.calendar.import", "导入节假日", "calendar:import", "ops.calendar"),
    _a("ops.leave.apply", "申请/撤回休假", "leave:apply", ("ops.leave", "ops.calendar")),
    _a("ops.leave.approve", "审核休假", "leave:approve", "ops.leave"),
    _a("ops.duty.manage", "排班", "duty:manage", "ops.duty"),
    _a("ops.directory.owner", "设置分类负责人(A/B角)", "category:owner", ("ops.directory", "sys.category")),
    # ------------------------------------------------------------------ 专项
    # docs/20 §4.1：专项中心新增 1 页面 + 10 操作。**只声明不授权**（决策 D1）：
    # `ROLE_DEFAULT_CODES` / `operator_skip` 一律不改，授不授由管理员在「权限配置」页勾
    # （`tests/test_access_catalog.py` 断言 operator 默认码里不含任何 project:* 新码）。
    _a("proj.view", "查看专项", "proj_list:view", ("proj.list", "board.project"), "只读：列表/详情/成员/纳管资源", readonly=True),
    # 新建专项：入口对所有角色开放**按钮层面**，是否真能建取决于管理员是否授码（docs/20 §4.2）
    _a("proj.create", "新建专项", "project:create", ("proj.list", "proj.detail")),
    _a("proj.write", "编辑专项/负责人/纳管资源", "project:write", ("proj.list", "proj.detail"), "改名/说明/负责人转移/纳管资源；组长默认没有"),
    _a("proj.archive", "归档 / 恢复专项", "project:archive", ("proj.list", "proj.detail"), "专项只能归档不能删除；组长可归档（需填原因）"),
    _a("proj.member.manage", "管理成员", "project:member", ("proj.list", "proj.detail"), "确认待加入 / 移出 / 改角色"),
    _a("proj.member.invite", "邀请成员", "project:invite", ("proj.list", "proj.detail"), "负责人直接拉人、普通成员邀请进待确认（受 member_invite 开关）"),
    _a("proj.doc.upload", "上传文档", "project_doc:upload", ("proj.detail",), "全成员（只读成员除外）"),
    _a("proj.doc.download", "下载文档", "project_doc:download", ("proj.detail",), "含只读成员与组长（监督态可下载）"),
    _a("proj.doc.edit", "在线编辑 / 重命名 / 移动", "project_doc:edit", ("proj.detail",)),
    _a("proj.doc.delete", "移入回收站 / 彻底删除", "project_doc:delete", ("proj.detail",), "默认：上传者本人 + 负责人/专项管理员；组长 supervise 时不可"),
    _a("proj.phase.manage", "维护期与里程碑", "project_phase:manage", ("proj.detail",), "建期 / 发起 / 达成 / 关闭 / 下一期 / 任务归期"),
    _a("proj.settings", "专项设置", "project:settings", ("proj.list", "proj.detail"), "期限与续期 / 组长策略 / 成员邀请开关"),
    _a("proj.task.link", "专项内新增 / 关联任务", "project:task", ("proj.detail", "task.list"), "在专项里建任务、把已有任务关联进专项"),
    # ⚠️ `project:delete` 已下线（docs/20 §4.1）：`DELETE /projects/{id}` 只返回 410 PROJECT_ARCHIVE_ONLY。
    # 老授权靠 `ALIASES` 里的兼容条目 + sync 的 deprecated 标记平滑过渡，**不要加回 ACTIONS**。
    # ------------------------------------------------------------------ 应用导航
    _a("app.view", "查看应用导航", "applink:view", "app.home", "无此权限菜单隐藏、顶栏入口隐藏", readonly=True),
    _a("app.manage", "维护应用导航", "applink:manage", "app.home"),
    # ------------------------------------------------------------------ 系统管理
    _a("sys.user.manage", "用户管理", "user:manage", "sys.user", "增删改/重置密码/交接"),
    _a("sys.role.manage", "角色与授权", "role:manage", "sys.user"),
    _a("sys.org.manage", "组织架构维护", "org:manage", "sys.org"),
    _a("sys.ds.read", "查看数据源", "datasource:read", "sys.datasource", "含连接测试/探测"),
    _a("sys.ds.write", "维护数据源", "datasource:write", "sys.datasource"),
    _a("sys.category.write", "分类与标签维护", "system:config", "sys.category"),
    _a("sys.notify.write", "通知配置", "notify:config", "sys.notify"),
    _a("sys.ai.read", "查看 AI 配置与调用日志", "ai:view", "sys.ai"),
    _a("sys.ai.write", "修改 AI 配置", "system:config", "sys.ai"),
    _a("sys.audit.read", "查看审计日志", "audit:view", "sys.audit"),
    _a("sys.audit.export", "导出审计日志", "audit:export", "sys.audit"),
    # 运行日志（docs/25 P3）：只读。页面码与操作码同名不同层——
    # `menu:sys.log` 控"能不能进这个页面"，`sys.log.read` 控"接口放不放行"，两者都要授。
    _a("sys.log.read", "查看系统日志", "log:view", "sys.log", "按 trace_id 查运行异常与堆栈"),
    _a("sys.pref.write", "系统偏好", "system:config", "sys.pref"),
    # ------------------------------------------------------------------ 数据备份（docs/29）
    # 五档分权：能看 ≠ 能备 ≠ 能下 ≠ 能删 ≠ 能改定时。
    # 「下载」单独一档是因为导出的是**整库快照**（含用户密码哈希、全部业务数据），
    # 拿到手就等于拿到泄露面，不该跟"看一眼备份列表"绑在一起。
    _a("sys.backup.read", "查看备份列表", "backup:view", "sys.backup"),
    _a("sys.backup.create", "立即备份", "backup:create", "sys.backup"),
    _a("sys.backup.download", "下载备份", "backup:download", "sys.backup", "整库快照，含敏感数据"),
    _a("sys.backup.delete", "删除备份", "backup:delete", "sys.backup"),
    _a("sys.backup.config", "定时备份设置", "backup:config", "sys.backup"),
    # ------------------------------------------------------------------ 工作任务对接（docs/34）
    _a("sys.tms.config", "工作任务对接配置", "tms:config", "sys.tms", "三方任务系统对接配置、测试连接、立即同步、用户映射维护、同步日志查看"),
    # ------------------------------------------------------------------ 台账设置（docs/31，动态台账）
    # **只声明不授权**：4 个码全部进 `SYS_ONLY_CODES`（默认只给 admin），内置角色一个都不给。
    # 为什么 write 必须最严：动态台账的 SQL 由管理员手写，等于"把源库任意表搬到页面上"（R6）。
    # 查看端（业务读者）**没有**任何新码：继承宿主台账的页面码与 `<spec>:export`（D3）。
    _a("sys.ledger_setting.read", "查看台账配置", "ledger_dynamic:read", "sys.ledger_setting", "只读", readonly=True),
    _a("sys.ledger_setting.write", "新建 / 编辑 / 停用台账", "ledger_dynamic:write", "sys.ledger_setting", "决定源库数据能否被搬到页面上", no_default=True),
    _a("sys.ledger_setting.delete", "删除台账定义", "ledger_dynamic:delete", "sys.ledger_setting", "列映射一并删除", no_default=True),
    _a("sys.ledger_setting.verify", "试跑台账 SQL", "ledger_dynamic:verify", "sys.ledger_setting", "在只读闸门下执行一次 SELECT", no_default=True),
    # 内置台账配置（docs/33）：改 Tab 文案/字段显示名/显隐/顺序/排序筛选开关。
    # 默认只给 admin（进 `SYS_ONLY_CODES`）；与 `ledger_dynamic:write`（能否从源库搬数）语义分开。
    _a(
        "sys.ledger_setting.builtin_write",
        "配置内置台账",
        "ledger_builtin:write",
        "sys.ledger_setting",
        "内置台账字段显示/显隐/顺序/排序筛选开关",
        no_default=True,
    ),
    # ------------------------------------------------------------------ 权限配置
    _a("sys.perm.grant", "角色授权编辑", "role:manage", "sys.perm", "保存后立即生效"),
    _a("sys.perm.menu_edit", "维护菜单树", "access:menu_manage", "sys.perm", "受「最后一个不可剥夺」保护"),
    _a("sys.perm.catalog_edit", "维护页面/操作目录", "access:catalog_manage", "sys.perm"),
    _a("sys.perm.preview", "角色预览", "access:preview", "sys.perm"),
]

# ---- 台账操作码（docs/23a §13.2：**由 SPECS 生成式展开，禁止逐台账手写**）----
# 每张台账自动得到 5 个操作码：read / write / delete / import / export。
# `readonly_action` 口径：read / export 只读（默认给内置角色），其余由 `_LEDGER_NO_DEFAULT_ACTION_CODES` 与
# `_role_default_codes()` 的 `operator_skip` 控制（见本文件下方）。
# ⚠️ 顺序固定（READ/WRITE/DELETE/IMPORT/EXPORT），保证同一台账的权限点稳定排序。
_LEDGER_VERBS: tuple[tuple[str, str, bool], ...] = (
    # (verb, 中文名, readonly_action)
    ("read", "查看{title}", True),
    ("write", "新建 / 编辑{title}", False),
    ("delete", "删除{title}记录", False),
    ("import", "导入{title} Excel", False),
    ("export", "导出{title} Excel", True),
)

for _s in _LEDGER_SPECS:
    for _verb, _name_tpl, _readonly in _LEDGER_VERBS:
        ACTIONS.append(
            _a(
                _s.action_key(_verb),
                _name_tpl.format(title=_s.title),
                _s.action_code(_verb),
                _s.page_key,
                desc=f"台账「{_s.title}」的{_verb}操作",
                readonly=_readonly,
            )
        )

ACTION_BY_KEY: dict[str, ActionDef] = {a.key: a for a in ACTIONS}
# 旧调用点可能引用的"读码" → 操作 key（后端 require_action 支持动作语义化命名）
ACTION_CODE_BY_KEY: dict[str, str] = {a.key: a.code for a in ACTIONS}
ACTION_KEYS_BY_CODE: dict[str, list[str]] = {}
for _act in ACTIONS:
    ACTION_KEYS_BY_CODE.setdefault(_act.code, []).append(_act.key)


# ====================================================================== 菜单默认树
@dataclass(frozen=True)
class MenuDef:
    """出厂默认菜单。

    key 约定：分组 `menu.<module>`，叶子 `menu.<page_key>`（如 `menu.task.list`）。
    `leaf` 为 True 时 `page_key` 必须存在。
    """

    key: str
    title: str
    group_key: str | None = None  # 父分组 key；None = 顶层
    page_key: str | None = None
    icon: str = ""
    sort: int = 0
    is_group: bool = False


def _leaf(page_key: str, title: str | None = None, icon: str = "", sort: int = 0, group_key: str | None = None) -> MenuDef:
    page = PAGE_BY_KEY[page_key]
    return MenuDef(
        key=f"menu.{page_key}",
        title=title or page.name,
        group_key=group_key,
        page_key=page_key,
        icon=icon or page.icon,
        sort=sort,
    )


def _group(key: str, title: str, icon: str, sort: int) -> MenuDef:
    return MenuDef(key=key, title=title, icon=icon, sort=sort, is_group=True)


# 出厂默认树（顺序 = 排序）
DEFAULT_NAV: list[MenuDef] = [
    # 顶层单项菜单
    MenuDef(key="menu.wb.home", title="工作台", icon="HomeFilled", page_key="wb.home", sort=10),
    # 工作任务
    _group("menu.task", "工作任务", "Document", 20),
    _leaf("task.list", sort=21, group_key="menu.task"),
    _leaf("task.category", sort=22, group_key="menu.task"),
    # 任务导图（docs/21）：排在「任务分类」之后、「报告中心」之前（先看全景，再出报告）。
    # report 23→24、proj.list 24→25 顺延；sort 调整只对未 dirty 的菜单行生效（见 access_service.sync_catalog）。
    _leaf("task.map", sort=23, group_key="menu.task"),
    _leaf("report", sort=24, group_key="menu.task"),
    # 需求 4a：专项管理从**顶层**移入「工作任务」分组下（用户要求"放到任务管理的子目录中"）。
    # 只改菜单位置，**页面 key / 权限码全部不变**（历史授权继续有效）。
    _leaf("proj.list", title="专项管理", icon="Flag", sort=25, group_key="menu.task"),
    # 数据资源
    _group("menu.resource", "数据资源", "Coin", 30),
    _leaf("res.list", sort=31, group_key="menu.resource"),
    _leaf("res.plan", sort=32, group_key="menu.resource"),
    _leaf("res.job", sort=33, group_key="menu.resource"),
    # 第 17 轮菜单重组：数据源 / 分类与标签从「系统管理」移到这里（资源台账的上游基础数据）。
    # 只是换了归属分组，**菜单 key / 页面 key / 权限码都不变**，历史授权继续有效；
    # 用户要求"数据源排在前面"（配置数据源 → 配分类 → 再看台账）。
    _leaf("sys.datasource", sort=34, group_key="menu.resource"),
    _leaf("sys.category", sort=35, group_key="menu.resource"),
    # 预警中心
    _group("menu.alert", "预警中心", "Bell", 40),
    _leaf("alert.list", sort=41, group_key="menu.alert"),
    _leaf("alert.rule", sort=42, group_key="menu.alert"),
    # 数据看板
    _group("menu.board", "数据看板", "DataAnalysis", 50),
    _leaf("board.mine", sort=51, group_key="menu.board"),
    _leaf("board.project", sort=52, group_key="menu.board"),
    _leaf("board.global", sort=53, group_key="menu.board"),
    _leaf("board.task", sort=54, group_key="menu.board"),
    # 运维日历
    _group("menu.ops", "运维日历", "Calendar", 60),
    _leaf("ops.calendar", sort=61, group_key="menu.ops"),
    _leaf("ops.leave", sort=62, group_key="menu.ops"),
    _leaf("ops.duty", sort=63, group_key="menu.ops"),
    _leaf("ops.directory", sort=64, group_key="menu.ops"),
    # 专项：已移入「工作任务」分组（见上方 menu.task 分组的 `_leaf("proj.list", ...)`）
    # 台账管理（docs/23a）：顶层分组 + 由 SPECS 展开的叶子。sort 70~79 段
    # （刚好落在「运维日历 60」之后、「应用导航 80」之前，与 docs/23 §4.1 的要求一致）。
    _group("menu.ledger", "台账管理", "Tickets", 70),
    # 应用导航（顶层单项）
    MenuDef(key="menu.app.home", title="应用导航", icon="Grid", page_key="app.home", sort=80),
    # 系统管理
    _group("menu.system", "系统管理", "Setting", 90),
    _leaf("sys.user", sort=91, group_key="menu.system"),
    _leaf("sys.org", sort=92, group_key="menu.system"),
    # 第 17 轮菜单重组：数据源 / 分类与标签 已移到「数据资源」分组（见上方 menu.resource），
    # 这里不再有这两项。
    # 系统设置（第 17 轮）：通知配置 / AI 配置 / 系统偏好 三个页**合并成一个菜单项**，
    # 页内用多个 Tab 装下三块内容（前端 `views/system/SystemSettingsView.vue`）。
    _leaf("sys.settings", sort=93, group_key="menu.system"),
    # ⚠️ **`_leaf("sys.audit")` 已删除**（docs/27 第 18 轮：日志三页合并）。
    # 侧边栏不再有「审计日志」入口，它的内容变成「系统日志 → 审计日志」tab。
    # 页面 `sys.audit` 本身仍保留（见 PAGES 里的说明），只是不再对应菜单项。
    # sort 97 由此空出，保持 98 起不动，避免影响管理员已调整过的顺序。
    # 系统日志（docs/25 P3）：「系统管理」下，紧跟 AI 配置。
    _leaf("sys.log", sort=98, group_key="menu.system"),
    # 台账设置（docs/31）：动态台账的配置端。sort 99 = 系统日志(98) 之后、周报模板(100) 之前。
    # ⚠️ AGENTS.md 里曾写"`menu.sys.perm` sort=99"——那是过时口径（实际是 101）。
    #    本行取 99 时已确认无冲突；后来者不要再往 99 塞第二项。
    # ⚠️ 可见性只看叶子自己的 `menu:sys.ledger_setting`（`build_nav` 对叶子要求"自己有权限且页面有码"），
    #    与 `menu.system` 分组码无关；但配置端 4 个码默认只给 admin，所以侧栏只有管理员看得到。
    _leaf("sys.ledger_setting", sort=99, group_key="menu.system"),
    # 「系统偏好」不再有独立菜单项（第 17 轮：已并入「系统设置」的第三个 Tag）。
    # 页面 `sys.pref` 仍是 `TabHiddenPageDef`（无页面码、跟随 `sys.settings`），
    # 它的操作码 `system:config`（`sys.pref.write`）继续有效。
    # 周报模板（报告中心 docs/27 §7.6）：正文模板 / AI 提示词 / 生成时间
    _leaf("sys.report_template", sort=100, group_key="menu.system"),
    # 权限配置（第 17 轮：**移入「系统管理」分组**，与 main 上的第 18 轮改动一致）。
    # ⚠️ **移动的是菜单位置，不是授权口径**：
    #   - 它的可见性仍由**叶子自己的** `menu:sys.perm` 决定（`build_nav` 对叶子要求
    #     "自己有权限 **且** 指向页面有页面码"），所以「进得了系统管理、但看不到权限配置」**依然成立**；
    #   - 分组 `menu:system` 只按"自己有权限 **或** 任一子菜单可见"显示（`build_nav`），
    #     因此把 `menu:sys.perm` 单独授给权限管理员、不授 `menu:system` 也能看到这一项。
    _leaf("sys.perm", sort=101, group_key="menu.system"),
]

# ---- 台账叶子菜单（docs/23a §13.2：由 SPECS 生成式展开）----
# 叶子 sort 必须落在 **71~79** 区间（分组 70，下一个顶层菜单「应用导航」是 80）——
# 不能用 `70 + spec.sort`：`spec.sort` 是"分组内第几名"（下发台账 = 10），加出来正好撞上 80，
# 叶子会被排到「应用导航」后面（视觉上像掉出分组）。这里用**登记顺序**做序号。
_LEDGER_MENU_BASE = 70
for _i, _s in enumerate(_LEDGER_SPECS, start=1):
    DEFAULT_NAV.append(
        _leaf(_s.page_key, icon=_s.icon, sort=_LEDGER_MENU_BASE + _i, group_key="menu.ledger")
    )

# 菜单顺序稳定化：`DEFAULT_NAV` 的顺序 = 侧栏渲染顺序 = `sort` 的兜底。
# seed 按 `sort` 写库，这里排序只为「同一 sort 时顺序可预测」（生成式追加不保证位置）。
DEFAULT_NAV.sort(key=lambda m: (m.sort, m.key))

MENU_BY_KEY: dict[str, MenuDef] = {m.key: m for m in DEFAULT_NAV}
# 有页面码的菜单（叶子且非详情页/非无码页面）
MENU_CODES: dict[str, str] = {
    m.key: menu_code(m.key) for m in DEFAULT_NAV if m.page_key and PAGE_BY_KEY[m.page_key].page_code
}


# ====================================================================== 权限码清单
@dataclass(frozen=True)
class PermissionCodeDef:
    code: str
    name: str
    perm_type: str
    module: str
    group: str
    description: str = ""
    sort: int = 0


def _build_permission_codes() -> list[PermissionCodeDef]:
    out: list[PermissionCodeDef] = []
    sort = 0

    def _group_of(menu: MenuDef) -> str:
        """菜单码/页面码的分组：分组菜单用自身标题；叶子用所属分组的标题；顶层单项用页面名。"""
        if menu.is_group:
            return menu.title
        if menu.group_key and menu.group_key in MENU_BY_KEY:
            return MENU_BY_KEY[menu.group_key].title
        if menu.page_key and menu.page_key in PAGE_BY_KEY:
            # 顶层单项（工作台/专项/应用导航/权限配置）：按其所属模块归组，空则归"其他"
            page_group = PAGE_BY_KEY[menu.page_key].group
            if page_group:
                return page_group
            return {"workbench": "工作任务", "user": "其他"}.get(PAGE_BY_KEY[menu.page_key].module, "其他")
        return "其他"

    # 1) 菜单码
    for menu in DEFAULT_NAV:
        sort += 1
        out.append(
            PermissionCodeDef(
                code=menu_code(menu.key),
                name=f"{'菜单分组' if menu.is_group else '菜单'}：{menu.title}",
                perm_type=PERM_TYPE_MENU,
                module=(PAGE_BY_KEY[menu.page_key].module if menu.page_key else "system"),
                group=_group_of(menu),
                description=(
                    f"显示侧栏分组「{menu.title}」（其下页面各自有页面权限）"
                    if menu.is_group
                    else f"显示侧栏菜单「{menu.title}」并允许进入"
                ),
                sort=sort,
            )
        )
    # 2) 页面码（详情页 / 不能单独授权的页面码也列出，覆盖同一 code）
    for page in PAGES:
        # 第 17 轮：系统设置的 Tab 页没有页面码（`group=""`）→ 不进页面码清单；
        # 它的操作码在上方统一归到宿主页面的分组（系统管理）。
        if isinstance(page, TabHiddenPageDef):
            continue
        if not page.page_code or menu_code(page.key) in {c.code for c in out}:
            continue
        sort += 1
        page_group = page.group or {
            "workbench": "工作任务",  # 工作台无独立分组，归到"工作任务"组便于统一展示
            "user": "系统管理",      # 个人中心同理，归到系统管理组
        }.get(page.module, "其他")
        out.append(
            PermissionCodeDef(
                code=page.page_code,
                name=f"页面：{page.name}",
                perm_type=PERM_TYPE_PAGE,
                module=page.module,
                group=page_group,
                description=f"访问页面 {page.route_path}",
                sort=sort,
            )
        )
    # 3) 操作码
    seen: set[str] = set()
    for action in ACTIONS:
        if action.code in seen:
            continue
        seen.add(action.code)
        sort += 1
        page = PAGE_BY_KEY.get(action.page_key)
        # 宿主页面是系统设置的 Tab 时，操作码归到**宿主页面所在分组**（系统管理），
        # 而不是平板页自己的 `group=""` —— 否则权限配置页会多出一个"其他"分组（第 17 轮）。
        # ⚠️ `system:config` 是**多个操作共用的码**（分类与标签 / AI 配置 / 系统偏好），
        #    按"第一个定义它的操作"取宿主，所以它归「数据资源」（分类与标签是它的主宿主，
        #    历史上就是如此）。**不要**因为 AI/偏好也用它就把分组挪到系统管理——
        #    那会让分类与标签的权限码显示在一个它已经不归属的分组里，越改越乱；
        #    进系统设置靠的是别名 `system:config → menu:sys.settings`（见 ALIASES）与
        #    `_expand_with_parents` 里按**动作 key** 补宿主页面的级联，都不依赖这里的分组。
        host = PAGE_TAB_OF.get(action.page_key)
        if host and host in PAGE_BY_KEY:
            page_group = PAGE_BY_KEY[host].group
        else:
            page_group = page.group if page else "其他"
        out.append(
            PermissionCodeDef(
                code=action.code,
                name=action.name,
                perm_type=PERM_TYPE_ACTION,
                module=(page.module if page else "system"),
                group=page_group or "其他",
                description=action.description,
                sort=sort,
            )
        )
    return out


PERMISSION_CODES_DEF: list[PermissionCodeDef] = _build_permission_codes()
PERMISSION_CODE_SET: set[str] = {p.code for p in PERMISSION_CODES_DEF}
PERMISSION_DEF_BY_CODE: dict[str, PermissionCodeDef] = {p.code: p for p in PERMISSION_CODES_DEF}
PERMISSION_GROUP_ORDER: list[str] = [
    "工作任务",
    "数据资源",
    "预警中心",
    "数据看板",
    "运维日历",
    "专项",
    # 台账管理（docs/23a §13.2）：与 `PAGE_GROUP_ORDER` 必须同步，且顺序放在「运维日历」之后
    "台账管理",
    "应用导航",
    "系统管理",
    "权限配置",
    "其他",
]


def is_known_permission(code: str) -> bool:
    return code in PERMISSION_CODE_SET


# ====================================================================== 老码别名（Q8）
# **升级兼容**：历史数据里只授了老码的角色，升级后依然能进对应页面/做对应操作。
# 检查 `menu:x` 时先查别名；检查老码时也查新码（双向，保证老前端/老配置都能用）。
# 新增别名时**只增不改**，且必须在 `tests/test_access_aliases.py` 里补一条断言。
ALIASES: dict[str, tuple[str, ...]] = {
    # 页面码 ⇄ 老码
    # ⚠️ 双向回查：本表两个方向都要写，`CurrentUser.has()` 同时查「新码→老码」与「老码→新码」，
    #    这样"只授了新码"与"只授了老码"都能通过判定（升级不破坏老授权，新界面也不会漏）。
    # ---- 新码 → 老码（页面 / 分组 / 操作 → 拆分前的旧码）----
    menu_code("menu.task"): ("task:create", "task:edit"),
    menu_code("menu.task.list"): ("task:create", "task:edit"),
    menu_code("menu.task.category"): ("task:edit",),
    # ⚠️ **升级兼容用的旧条目，故意保留**（docs/22 §5.1）：
    # 老库里 `sys_menu` 还没有迁移到 `menu.task.category`（迁移 0013 做改名）时，`has("menu:menu.task.template")`
    # 仍要有别名可查，否则老前端/老菜单行在迁移前一刻会判定失败。
    # 反向也不写它（`_REVERSE_ALIASES` 由本表推导），避免 `task:edit` 把已取消的「任务分类」菜单又放行。
    menu_code("menu.task.template"): ("task:edit",),
    menu_code("menu.alert"): ("alert:ack", "alert:resolve"),
    menu_code("menu.alert.list"): ("alert:ack", "alert:resolve"),
    menu_code("menu.alert.rule"): ("alert_rule:write",),
    menu_code("menu.resource"): ("resource:read",),
    menu_code("menu.res.list"): ("resource:read",),  # 页面匹配时也接受老"资源读码"（见 build_nav.allowed）
    menu_code("menu.res.plan"): ("inspect:plan", "resource:read"),
    menu_code("menu.res.job"): ("inspect:plan", "resource:read"),
    menu_code("menu.board.mine"): ("board:personal",),
    menu_code("menu.board.project"): ("board:personal",),
    menu_code("menu.board.global"): ("board:global:edit", "board:personal"),
    menu_code("menu.ops.calendar"): ("calendar:view",),
    menu_code("menu.ops.leave"): ("leave:apply", "leave:approve"),
    menu_code("menu.ops.duty"): ("duty:manage", "calendar:view"),
    menu_code("menu.ops.directory"): ("directory:view",),
    menu_code("menu.proj.list"): ("project:write",),
    menu_code("menu.report"): ("report:view:team", "report:view:all"),
    menu_code("menu.menu.report"): ("report:view:team", "report:view:all"),
    menu_code("menu.sys.user"): ("user:manage", "role:manage"),
    menu_code("menu.sys.datasource"): ("datasource:read", "datasource:write"),
    menu_code("menu.sys.category"): ("system:config",),
    menu_code("menu.sys.audit"): ("audit:view",),
    menu_code("menu.sys.log"): ("log:view",),
    menu_code("menu.sys.perm"): ("role:manage",),
    # 第 17 轮：通知配置 / AI 配置 / 系统偏好 三个菜单 + 三个页面码**合并为「系统设置」**（页内多 Tab）。
    # 下面是"谁还能看见这三个老菜单码"的兼容口径（**不删条目**）：
    #   · 没跑迁移 0019 的老库里 `sys_menu` 仍是这三行，`has("menu:menu.sys.notify")` 不能突然 false；
    #   · 未迁移角色（只持有老动作码）也可能仍配着这些老菜单码。
    # ⚠️ `menu:sys.notify` / `menu:sys.ai` / `menu:sys.pref` 的**页面码已作废**（`page_code` 为空串），
    #    `CurrentUser.has()` 只查**一跳**别名，所以链路必须是：
    #        老菜单码 `menu:menu.sys.notify` ──► 老动作码 `system:config`
    #                                          ──► `menu:sys.settings`（见下方"老码 → 新码"段）
    #    这里不要把 `menu:sys.notify` 写进别名值，那是个永远没人持有的死码。
    menu_code("menu.sys.notify"): ("system:config",),
    menu_code("menu.sys.ai"): ("system:config", "ai:view"),
    menu_code("menu.sys.pref"): ("system:config",),
    # 「系统设置」菜单本身：只授了 `system:config` / `ai:view` 的老角色也要能看见入口
    # （`ai:config` 只是历史别名值，不在 `PERMISSION_CODE_SET` 里，写在这里也只是死路，故不写）
    menu_code("menu.sys.settings"): ("system:config", "ai:view"),
    # 操作码 ⇄ 老码（拆分前"一个码管多动作"的情况）
    "resource:edit": ("resource:write",),
    "resource:export": ("resource:import", "resource:read"),
    "inspect:plan_run": ("inspect:run_now", "inspect:plan"),
    "inspect:bulk_run": ("inspect:plan",),
    "inspect:retry": ("inspect:plan",),
    "resource:to_task": ("task:create",),
    "task:recognize": ("task:create",),
    "task:meta_edit": ("task:edit", "task:create"),
    "task:subtask_manage": ("task:edit",),
    "task:subtask_status": ("task:edit",),
    "task:problem_edit": ("task:edit",),
    "task:ai_split": ("task:edit",),
    "task:ai_review": ("task:edit",),
    "task:receive": ("task:create", "task:edit"),
    "alert:batch_ack": ("alert:ack", "alert:resolve"),
    "alert:to_task": ("alert:resolve", "task:create"),
    "alert:trial": ("system:config",),
    "alert_rule:template_write": ("alert_rule:write",),
    "board:create": ("board:personal",),
    "board:layout": ("board:personal",),
    "board:delete": ("board:personal",),
    "board:global_edit": ("board:global:edit",),
    "calendar:import": ("calendar:manage",),
    "audit:export": ("audit:view",),
    # 系统日志（docs/25 P3）：**故意不给别名**。它默认只授 admin，
    # 若给 `log:view` 挂别名，老库里持有某个宽泛老码的 leader 升级后会**凭空获得**看生产堆栈的权限。
    "log:view": (),
    "applink:view": ("applink:manage",),  # 有维护权的必然能看
    "proj_list:view": ("project:write",),
    "project:create": ("project:write",),
    # ⚠️ deprecated（docs/20 §4.1）：`project:delete` 已从 ACTIONS 下线（专项只能归档），
    # 这里保留一版兼容条目，避免历史库/历史前端引用该码时判定报错；下个版本删除。
    "project:delete": ("project:write",),
    # ---- 任务分类（docs/22 §5.5）：老码 `task_template:write` 一个码管全部操作，
    #      升级后拆成 3 个。**只授过老码的角色必须仍能做这三件事**（否则升级即失能），
    #      因此三个新码都接受老码；`task_category:read` 不写老码——老码是"写"，不能放大成"读"以外的东西。
    #      同时保留 `"task_template:write"` 的反向条目（老码 → 新码），让老前端/老配置查老码也能命中。
    "task_category:write": ("task_template:write",),
    "task_category:delete": ("task_template:write",),
    "task_category:ai_draft": ("task_template:write",),
    "task_template:write": ("task_category:write",),
    "report:delete": ("report:view:all", "system:config"),
    # ---- 老码 → 新码（历史库里只授了老码的角色，升级后仍能进页面/做动作）----
    # 注意：这里写的是**页面码**（menu:<page_key>），不是菜单码（menu:menu.<x>）；
    #      菜单码的方向由上半部分「页面匹配时也接受老页面码」覆盖。
    "calendar:view": ("menu:ops.calendar", "menu:ops.duty"),
    "directory:view": ("menu:ops.directory",),
    "duty:manage": ("menu:ops.duty",),
    "leave:apply": ("menu:ops.leave",),
    "leave:approve": ("menu:ops.leave",),
    "resource:read": ("menu:res.list",),
    "inspect:plan": ("menu:res.plan", "menu:res.job"),
    "inspect:run_now": ("menu:res.list",),
    "alert:ack": ("menu:alert.list",),
    "alert:resolve": ("menu:alert.list",),
    "alert:silence": ("menu:alert.list",),
    "alert_rule:write": ("menu:alert.rule",),
    "board:personal": ("menu:board.mine", "menu:board.project"),
    "board:global:edit": ("menu:board.global",),
    "project:write": ("menu:proj.list",),
    "report:view:team": ("menu:report",),
    "report:view:all": ("menu:report",),
    "task:create": ("menu:task.list",),
    "task:edit": ("menu:task.list", "menu:task.category"),
    # 任务导图（docs/21 §6.4）：能进页面即可查看/导出（都是只读输出）。
    # 只对"未迁移角色的老库"生效——持有任意 `menu:*` 新码的角色严格按新码判定，不做别名回退。
    "task_map:view": ("menu:task.map",),
    "task_map:export": ("menu:task.map",),
    "task:share": ("menu:task.list",),
    "task:close": ("menu:task.list",),
    "user:manage": ("menu:sys.user", "menu:sys.org"),
    "role:manage": ("menu:sys.user", "menu:sys.perm"),
    "datasource:read": ("menu:sys.datasource",),
    # 第 17 轮：`system:config` 指向的页面码从三个老 Tab 页改为**系统设置**（唯一仍存活的页面码）。
    # ⚠️ 这里**不要**再写一次 `"system:config"`（曾是重复键，后者会静默覆盖前者）；
    #    老 Tab 页面码（`menu:sys.notify` 等）已作废，写进来只是死路。
    "system:config": ("menu:sys.settings",),
    # 默认"无别名"里已撤掉这两条：它们必须能定位到系统设置菜单，
    # 否则"只授了 notify:config / ai:view 的角色"进去 403 而侧栏没入口（默认授权仍由 SYS_ONLY_CODES 控）。
    "notify:config": ("menu:sys.settings",),
    "ai:view": ("menu:sys.settings",),
    "audit:view": ("menu:sys.audit",),
    "applink:manage": ("menu:app.home",),
    # ---- 显式"无别名"：防止升级后自动获得危险权限 ----
    "resource:owner": (),  # 变更负责人默认只给组长/管理员
    "resource:delete": (),
    "access:menu_manage": (),
    "access:catalog_manage": (),
    "access:preview": (),
    "org:manage": (),
}


def aliases_of(code: str) -> tuple[str, ...]:
    """别名（双向）。

    - 请求新码 → 返回可以被它"满足"的老码；
    - 请求老码 → 返回能"满足"它的新码。
    `CurrentUser.has()` 两个方向都会查，所以只授了一侧也能通过判定。
    """
    return tuple(ALIASES.get(code, ())) or tuple(_REVERSE_ALIASES.get(code, ()))


def _build_reverse_aliases() -> dict[str, tuple[str, ...]]:
    """反向索引：老码 → 曾在 ALIASES 里指向它的新码。

    `CurrentUser.has()` 用它做"双向回查"：库里有新码、调用方问老码时也能命中。
    """
    rev: dict[str, list[str]] = {}
    for new_code, olds in ALIASES.items():
        for old in olds:
            if not old or old == new_code:
                continue
            rev.setdefault(old, [])
            if new_code not in rev[old]:
                rev[old].append(new_code)
    return {k: tuple(v) for k, v in rev.items()}


_REVERSE_ALIASES: dict[str, tuple[str, ...]] = _build_reverse_aliases()


# ====================================================================== 内置角色默认授权（Q2/Q3/Q4/Q7/Q8 结论）
# 规则：
# - admin：is_admin 短路，这里给全量只为权限矩阵回显；
# - leader：业务页面全开 + 写操作，但没有"删除资源/改负责人"以外的危险动作，
#           也没有任何 sys.* / access:* / user:manage / role:manage；
# - operator：日常操作（任务全流程、资源读写、巡检、预警处置、个人看板、请假），
#             没有删除资源、变更负责人、预警规则、系统类；
# - 自定义角色：默认空（由管理员在权限配置里勾）。
_DANGEROUS_CODES = {
    "resource:delete",
    "resource:owner",
    "report:delete",
    "board:global_edit",
    "access:menu_manage",
    "access:catalog_manage",
    "user:manage",
    "role:manage",
    "org:manage",
    "datasource:write",
    "notify:config",
    "ai:view",
    "audit:view",
    "audit:export",
    "log:view",
    "access:preview",
    "system:config",
    "datasource:read",
}

# 「系统管理」下**所有**页面（含第 17 轮并入系统设置的三个 Tab 页，以及日志改造 / 报告中心的
# `sys.log` / `sys.report_template`）。用途与 `SYS_ONLY_CODES` 不同：这里是"哪些页面属于系统管理、
# 默认不给内置角色"，而 `SYS_ONLY_CODES` 是"哪些**权限码**默认只给 admin"。
# ⚠️ 数据源 / 分类与标签虽然**菜单**挂在「数据资源」下（第 17 轮），它们的 `module` 仍是 `system`
#    （权限码 `datasource:*` / `system:config` 默认只给 admin），所以**留在这张表里**。
_SYS_PAGE_KEYS = {
    "sys.user",
    "sys.org",
    "sys.datasource",
    "sys.category",
    "sys.notify",
    "sys.ai",
    "sys.audit",
    "sys.log",
    "sys.pref",
    "sys.perm",
    "sys.report_template",
    "sys.settings",
    # 台账设置（docs/31）：动态台账配置端页面，跟其余系统页一样默认只给 admin
    "sys.ledger_setting",
    # 数据备份（docs/29）：Tab 页，跟随 sys.settings 的宿主关系，但操作码默认只给 admin
    "sys.backup",
    # 工作任务对接三方 TMS（docs/34）：Tab 页，默认只给 admin
    "sys.tms",
}

# 「系统管理 / 权限配置」相关权限码：**默认只给 admin**（Q7 确认）。
# 从默认授权里剔除，避免"随版本新增一个系统页，内置角色自动拿到"的越权默认值。
# ⚠️ 本集合按**权限码**过滤，`_action_codes_for` 用它剔除操作码；
#    菜单码/页面码（`menu:` 前缀）另由 `_menu_codes_for_pages_safe` → `_is_sys_menu_code` 动态剔除。
#    所以 `menu:sys.settings`（系统设置的页面码）**不需要**、也**不应该**写进这里——
#    写了不会生效（对 `menu:` 码没有过滤作用），只会让下一个人以为它被硬编码保护着。
SYS_ONLY_CODES: set[str] = {
    "datasource:read",
    "datasource:write",
    "system:config",
    "notify:config",
    "ai:view",
    "ai:config",
    "audit:view",
    "audit:export",
    # 系统日志（docs/25 P3）：**默认只给 admin**。堆栈里有表名、SQL、内部路径与三方地址，
    # 给组长等于把生产内部结构摊开；确需可单独授权。
    "log:view",
    "user:manage",
    "role:manage",
    "org:manage",
    "access:menu_manage",
    "access:catalog_manage",
    "access:preview",
    # 周报模板 / 生成设置（docs/27 §6.8）：默认只给管理员，页面也在 sys.* 下
    "report_template:read",
    "report_template:write",
    # 数据备份（docs/29）：**默认只给 admin**。
    # 备份产物是整库快照（含 sys_user.password_hash），能下载就等于能拿到全站凭据；
    # 能删除就等于能毁掉事故恢复的唯一依据。确需可单独授权给运维负责人。
    "backup:view",
    "backup:create",
    "backup:download",
    "backup:delete",
    "backup:config",
    # 动态台账（docs/31）：配置端 4 个码**默认只给 admin**。
    # `ledger_dynamic:write` 等于"能写一段任意只读 SQL 并从源库取数"，是数据出口的开关（R6）；
    # 查看端不新增任何码（继承宿主台账页面），所以这 4 个码全在这张表里就够。
    "ledger_dynamic:read",
    "ledger_dynamic:write",
    "ledger_dynamic:delete",
    "ledger_dynamic:verify",
    # 内置台账配置（docs/33）：默认只给 admin（仅改展示/字段开关，不授予业务读者）
    "ledger_builtin:write",
    # 工作任务对接（docs/34）：配置/秘钥/用户映射默认只给 admin
    "tms:config",
}

# 页面码默认授权（leader / operator 共同的部分）
_SHARED_PAGE_KEYS = (
    [
        "task.list",
        "task.detail",
        "task.category",
        # 任务导图（docs/21 §6.3 D7）：默认授予 leader + operator。
        # `task_map:view/export` 都是只读码，会由本页面自动派生，无需另列。
        "task.map",
        "report",
    ]
    + [f"res.{k}" for k in ("list", "detail", "plan", "job")]
    + [f"alert.{k}" for k in ("list", "rule")]
    + [f"board.{k}" for k in ("mine", "project", "global")]
    + [f"ops.{k}" for k in ("calendar", "leave", "duty", "directory")]
    # ⚠️ `proj.detail` 必须在这里：详情页的**数据接口**（成员/文档/期/能力快照）全部挂
    #    `require_page("proj.detail")`。只加 `proj.list` 会让"能进列表、点进详情全部 403"。
    #    注意它**不派生任何动作码**——专项的 10 个新动作由 `_PROJECT_EXTRA_ACTION_CODES`
    #    显式排除（决策 D1：授权归管理员，代码不改默认授权）。
    + ["proj.list", "proj.detail", "app.home"]
    # 台账（docs/23 §4.2）：leader + operator 都默认能进台账页面。
    # 页面码在此；**操作码的默认授权口径**见下方 `_LEDGER_NO_DEFAULT_ACTION_CODES` 与 `operator_skip`。
    + [_s.page_key for _s in _LEDGER_SPECS]
)

# 任务看板（docs/24）是**管理视角**：只给组长与管理员，不进 `_SHARED_PAGE_KEYS`。
# 运维人员进来只会看到自己那几行（scope=team 直接 403），没有信息量，反而多一个点进去报错的入口。
# `task_board:view/export` 由本页面派生（view 只读恒授、export 随之一起，见 `_action_codes_for`）。
_LEADER_ONLY_PAGE_KEYS: list[str] = ["board.task"]
_OPERATOR_PAGE_KEYS: list[str] = [
    k
    for k in _SHARED_PAGE_KEYS
    if k not in {"task.category", "alert.rule", "ops.duty", "board.global"}
]


def _menu_codes_for_pages(page_keys: list[str]) -> list[str]:
    """页面码 → 页面码 + 其所属分组的菜单码 + 顶层单项菜单码。

    ⚠️ 菜单的"存在"以 `sys_menu` 为准（管理员可增删改），但**默认授权**按 `DEFAULT_NAV` 推导。
    历史上这里按 `menu.<module>` 猜分组，结果 `board`（看板）被猜成 `menu.dashboard`、
    导致看板分组直接消失 —— 现改为**按 DEFAULT_NAV 里叶子实际挂的 group_key 推导**。
    """
    codes: list[str] = [menu_code("menu.wb.home")]  # 工作台是顶层单项菜单
    for page_key in page_keys:
        page = PAGE_BY_KEY.get(page_key)
        if page is None:
            continue
        codes.append(page.page_code)
        menu = MENU_BY_KEY.get(f"menu.{page_key}")
        if menu is None:
            continue
        if menu.group_key:
            codes.append(menu_code(menu.group_key))
        else:
            # 顶层单项菜单（专项 / 应用导航 / 权限配置 ...）：菜单码就是页面码
            codes.append(menu_code(menu.key))
    return codes


# docs/20 §4.2 决策 D1：这些操作码**只声明不授权** —— 即使其宿主页面在默认页面集里，
# 也绝不进入 `ROLE_DEFAULT_CODES`。授不授由管理员在「权限配置」页自己勾。
# （`tests/test_project_center.py::TestPermissionDeclarations::test_no_default_grant_for_new_codes` 守该断言）
_PROJECT_EXTRA_ACTION_CODES: frozenset[str] = frozenset(
    {
        "project:archive",
        "project:member",
        "project:invite",
        "project_doc:upload",
        "project_doc:download",
        "project_doc:edit",
        "project_doc:delete",
        "project_phase:manage",
        "project:settings",
        "project:task",
    }
)


# docs/22 §5.5：任务分类的写类操作码**只声明不默认授权**（与上面 `_PROJECT_EXTRA_ACTION_CODES` 同一套路）。
# 为什么必须显式列成常量：宿主页面 `task.category` 在 leader 的默认页面集里（leader 要能进页面查看），
# `_action_codes_for()` 会**顺带**把该页面上的写操作一起授给 leader —— 老 `task_template:write` 就是这样
# 被自动授予组长的（只有 operator 的 `operator_skip` 排除了它）。照抄旧口径的话，管理员在「权限配置」页
# 取消 leader 的写权限后，下次 seed 又会按默认值补回来，表现为"取消授权不生效"。放进本集合后，
# 内置角色只拿到 `task_category:read`（只读，由页面派生），写权限勾多少就是多少。
_CATEGORY_NO_DEFAULT_ACTION_CODES: frozenset[str] = frozenset(
    {
        "task_category:write",
        "task_category:delete",
        "task_category:ai_draft",
    }
)


# docs/27 §6.8：周报的**写类**操作码默认只声明不授权（与专项/任务分类同一套路）。
# 为什么必须显式列：宿主页面 `report` 在 leader/operator 的默认页面集里（进页面看自己的周报），
# `_action_codes_for()` 会顺带把该页面的写操作一起授给内置角色。但本需求明确「每个人都可以再生成或编辑」，
# 这两个码**本来就该给内置角色**——所以这里**不排除**它们，只排除真正危险的：
#   - `report:manage`（对他人重新生成 / 补跑）→ 已进 `operator_skip` 与 `SYS_ONLY_CODES` 口径
#   - `report:view:all`（看全部人的周报）→ 已在 `operator_skip`
# 下面这个常量保留为空集，只作为"将来若要收口时放这里"的显式锚点（测试会断言它为空，防止误加）。
_REPORT_NO_DEFAULT_ACTION_CODES: frozenset[str] = frozenset()


# docs/23 §4.2 / docs/23a §13.2：台账的**导入**操作码只声明不默认授权。
# 为什么是 `import` 而不是 `write`：docs/23 §4.2 定案「leader 含 delete、operator 不含 delete；
# `import` 默认不给任何内置角色」。`delete` 走 `_role_default_codes()` 的 `operator_skip` 单独排除，
# 这样 leader 仍然拿得到 delete、只有 operator 拿不到（与既有 `resource:delete` 同口径）。
_LEDGER_NO_DEFAULT_ACTION_CODES: frozenset[str] = frozenset(
    {_s.action_code("import") for _s in _LEDGER_SPECS}
)


def _action_codes_for(pages: list[str], *, skip: set[str] | None = None) -> list[str]:
    skip = (
        set(skip or set())
        | SYS_ONLY_CODES
        | _PROJECT_EXTRA_ACTION_CODES
        | _CATEGORY_NO_DEFAULT_ACTION_CODES
        | _REPORT_NO_DEFAULT_ACTION_CODES
        | _LEDGER_NO_DEFAULT_ACTION_CODES
    )
    out: list[str] = []
    for action in ACTIONS:
        if action.code in skip:
            continue
        if any(p in pages for p in action.pages):
            out.append(action.code)
    return out


def _menu_codes_for_pages_safe(page_keys: list[str]) -> list[str]:
    """与 `_menu_codes_for_pages` 相同，但剔除系统类页面/分组（默认只给 admin）。"""
    return [
        code
        for code in _menu_codes_for_pages(page_keys)
        if not _is_sys_menu_code(code)
    ]


def _is_sys_menu_code(code: str) -> bool:
    menu_key = code[len("menu:"):] if code.startswith("menu:") else ""
    menu = MENU_BY_KEY.get(menu_key)
    if menu is None:
        return False
    if menu.is_group:
        # 分组码：其下**全部**叶子都是系统页面 → 视为系统分组。
        # ⚠️ 必须是 all 而不是 any（第 17 轮改）：数据源 / 分类与标签移进「数据资源」后，
        #    该分组下既有资源页面（leader/operator 本来就要看）又有系统页面；
        #    若仍按 any 判，整个「数据资源」分组码会被判成系统码而从 leader/operator 的默认授权里剔除，
        #    表现为「数据资源分组码没了」——分组码虽非硬门槛（build_nav 里叶子可见即可），
        #    但权限配置页会显示成未勾选，误导管理员。空分组仍按 any（无叶子可判）→ False 分支处理。
        child_modules = [
            PAGE_BY_KEY[m.page_key].module
            for m in DEFAULT_NAV
            if m.group_key == menu_key and m.page_key in PAGE_BY_KEY
        ]
        return bool(child_modules) and all(mod == "system" for mod in child_modules)
    if not menu.page_key or menu.page_key not in PAGE_BY_KEY:
        return False
    # 叶子指向的页面是系统设置的 Tab（无页面码、模块 system）还是系统页
    return PAGE_BY_KEY[menu.page_key].module == "system"


def _role_default_codes() -> dict[str, list[str]]:
    # docs/27 §6.8：`report:manage`（对任意人重新生成 / 补跑批次）**风险等同于"代他人出报告"**，
    # 内置 leader / operator 都**不该默认拿到**——它是 `_DANGEROUS_CODES` 口径，但那张表目前只作文档，
    # 真正生效的是 `_action_codes_for(skip=...)`，因此这里**显式**加进两个角色的 skip。
    report_skip = {"report:manage"}
    leader_pages = _menu_codes_for_pages(_SHARED_PAGE_KEYS + _LEADER_ONLY_PAGE_KEYS)
    operator_pages = _menu_codes_for_pages(_OPERATOR_PAGE_KEYS)
    leader_actions = _action_codes_for(_SHARED_PAGE_KEYS + _LEADER_ONLY_PAGE_KEYS, skip=report_skip)
    operator_skip = {
        "resource:delete",
        "resource:owner",
        # docs/27：周报「管理他人」默认不给 operator
        "report:manage",
        # 台账（docs/23 §4.2）：operator **不给删除**（leader 仍给）；
        # `import` 已由 `_LEDGER_NO_DEFAULT_ACTION_CODES` 统一排除（不给任何内置角色），此处不重复。
        *{_s.action_code("delete") for _s in _LEDGER_SPECS},
        "project:create",
        "project:delete",
        "project:write",
        "alert_rule:write",
        "alert_rule:template_write",
        "alert:trial",
        "calendar:manage",
        "calendar:import",
        "duty:manage",
        "leave:approve",
        "category:owner",
        # ⚠️ 任务分类的 3 个写码已由 `_CATEGORY_NO_DEFAULT_ACTION_CODES` 统一排除（见该常量），
        # 这里不再重复列 `task_template:write`（那条老码已下线，写进来只会误导）。
        "board:global_edit",
        "report:view:all",
        "report:delete",
        # docs/27：「管理他人周报/批次」默认只给管理员
        "report:manage",
        "applink:manage",
        "alert:silence",
        "inspect:bulk_run",
        "inspect:retry",
    }
    operator_actions = _action_codes_for(_OPERATOR_PAGE_KEYS, skip=operator_skip)
    return {
        "admin": sorted(PERMISSION_CODE_SET),
        "leader": _dedup(leader_pages + leader_actions),
        "operator": _dedup(operator_pages + operator_actions),
    }


def _dedup(codes: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for code in codes:
        if code and code not in seen:
            seen.add(code)
            out.append(code)
    return out


ROLE_DEFAULT_CODES: dict[str, list[str]] = _role_default_codes()

# 受「最后一个不可剥夺」保护的权限码：取消最后一个持有者 → 409 GUARD_LAST_ACCESS_ADMIN
PROTECTED_ACCESS_CODES: tuple[str, ...] = ("access:menu_manage",)


__all__ = [
    "PAGES",
    "PAGE_BY_KEY",
    "PAGE_CODES",
    "PAGE_GROUP_ORDER",
    "ACTIONS",
    "ACTION_BY_KEY",
    "ACTION_CODE_BY_KEY",
    "ACTION_KEYS_BY_CODE",
    "DEFAULT_NAV",
    "MENU_BY_KEY",
    "MENU_CODES",
    "PERMISSION_CODES_DEF",
    "PERMISSION_CODE_SET",
    "PERMISSION_DEF_BY_CODE",
    "PERMISSION_GROUP_ORDER",
    "ALIASES",
    "aliases_of",
    "ROLE_DEFAULT_CODES",
    "PROTECTED_ACCESS_CODES",
    "is_known_permission",
    "menu_code",
    "ActionDef",
    "PageDef",
    "MenuDef",
]
