import { ElMessage } from 'element-plus'
import { createRouter, createWebHashHistory, type RouteRecordRaw } from 'vue-router'

import DefaultLayout from '@/layouts/DefaultLayout.vue'
import { useAuthStore } from '@/stores/auth'
import { useMenuStore } from '@/stores/menu'

/**
 * 路由表。
 *
 * **权限口径（三层模型）**：
 * - 每个业务路由用 `meta.page_key` 声明"这是哪个页面"（与后端 `permission_def.PAGES` 的 key 一致），
 *   守卫按 `auth.hasPage(page_key)` 判定；**不再使用 `meta.perm` + 老动作码**。
 * - 侧栏菜单**不在这里定义**：菜单树来自服务端 `GET /nav/menu`（见 `stores/menu.ts`）。
 *   本文件只负责"路由 → 组件"，菜单长什么样完全由后端与管理员配置决定。
 *
 * 历史说明：这里曾经有 `menuTree` 常量（菜单 + perm），与权限码两份数据靠人肉同步，
 * 新增菜单必然漏配 —— 已删除（见 DSJ_PERMISSION_REDESIGN_PLAN.md）。
 */
const routes: RouteRecordRaw[] = [
  { path: '/login', name: 'login', component: () => import('@/views/login/LoginView.vue'), meta: { public: true } },
  { path: '/s/:token', name: 'share', component: () => import('@/views/share/ShareView.vue'), meta: { public: true } },
  {
    path: '/',
    component: DefaultLayout,
    redirect: '/workbench',
    children: [
      { path: 'workbench', name: 'workbench', component: () => import('@/views/workbench/WorkbenchView.vue'), meta: { title: '工作台', page_key: 'wb.home' } },
      { path: 'resource/list', name: 'resource-list', component: () => import('@/views/resource/ResourceListView.vue'), meta: { title: '资源台账', page_key: 'res.list' } },
      { path: 'resource/plans', name: 'resource-plans', component: () => import('@/views/resource/PlanListView.vue'), meta: { title: '巡检计划', page_key: 'res.plan' } },
      { path: 'resource/jobs', name: 'resource-jobs', component: () => import('@/views/resource/JobListView.vue'), meta: { title: '采集记录', page_key: 'res.job' } },
      // 详情页：不进侧栏，但有独立页面码（可单独授权"只看某条资源详情"以外的场景）
      { path: 'resource/:id(\\d+)', name: 'resource-detail', component: () => import('@/views/resource/ResourceDetailView.vue'), meta: { title: '资源详情', parent: '/resource/list', page_key: 'res.detail' } },
      { path: 'alert/list', name: 'alert-list', component: () => import('@/views/alert/AlertListView.vue'), meta: { title: '预警列表', page_key: 'alert.list' } },
      { path: 'alert/rules', name: 'alert-rules', component: () => import('@/views/alert/RuleTemplateView.vue'), meta: { title: '规则模板', page_key: 'alert.rule' } },
      { path: 'task/list', name: 'task-list', component: () => import('@/views/task/TaskListView.vue'), meta: { title: '任务列表', page_key: 'task.list' } },
      // 旧路径兼容（收藏/分享链接不能失效）：
      // 注意在 task/:id 之前定义，否则会被当成 id 解析。
      // `scope=mine` 显式带上：管理员在任务列表里**默认看全部**，但从「我的待办」点进来
      // 必须仍然是「与我有关」，否则点了"我的待办"却看到全量任务（入口语义被吃掉）
      { path: 'task/mine', redirect: (to: any) => ({ path: '/task/list', query: { ...to.query, scope: 'mine' } }) },
      { path: 'task/all', redirect: (to: any) => ({ path: '/task/list', query: { ...to.query, scope: 'all' } }) },
      { path: 'task/:id(\\d+)', name: 'task-detail', component: () => import('@/views/task/TaskDetailView.vue'), meta: { title: '任务详情', parent: '/task/list', page_key: 'task.detail' } },
      { path: 'board/mine', name: 'board-mine', component: () => import('@/views/board/BoardView.vue'), meta: { title: '我的看板', page_key: 'board.mine' } },
      { path: 'board/projects', name: 'board-projects', component: () => import('@/views/board/ProjectBoardView.vue'), meta: { title: '专项看板', page_key: 'board.project' } },
      { path: 'board/global', name: 'board-global', component: () => import('@/views/board/GlobalBoardView.vue'), meta: { title: '全体大板', page_key: 'board.global' } },
      // 任务看板（docs/24）：管理视角——组内谁在干什么 / 谁超期 / 完成多少。默认只授 leader + admin。
      { path: 'board/task', name: 'board-task', component: () => import('@/views/board/TaskBoardView.vue'), meta: { title: '任务看板', page_key: 'board.task' } },
      // 任务分类（docs/22 §5.1：原「任务模板」页升级而来；页面码 task.category）
      // 旧路径 /task/templates 保留重定向，避免收藏/旧链接 404
      { path: 'task/categories', name: 'task-categories', component: () => import('@/views/task/CategoryView.vue'), meta: { title: '任务分类', parent: '/task/list', page_key: 'task.category' } },
      { path: 'task/templates', redirect: (to: any) => ({ path: '/task/categories', query: to.query }) },
      // 任务导图（docs/21）：静态路径，必须放在 `task/:id(\\d+)` 之前（AGENTS.md 路由约定）
      { path: 'task/map', name: 'task-map', component: () => import('@/views/task/TaskMapView.vue'), meta: { title: '任务导图', parent: '/task/list', page_key: 'task.map' } },
      { path: 'report', name: 'report', component: () => import('@/views/report/ReportView.vue'), meta: { title: '报告中心', parent: '/task/list', page_key: 'report' } },
      // ---- 运维日历与排班（docs/17）----
      { path: 'ops/calendar', name: 'ops-calendar', component: () => import('@/views/ops/CalendarView.vue'), meta: { title: '日历总览', page_key: 'ops.calendar' } },
      { path: 'ops/leaves', name: 'ops-leaves', component: () => import('@/views/ops/LeaveView.vue'), meta: { title: '请假与审核', page_key: 'ops.leave' } },
      { path: 'ops/duty', name: 'ops-duty', component: () => import('@/views/ops/DutyView.vue'), meta: { title: '值班排班', page_key: 'ops.duty' } },
      { path: 'ops/directory', name: 'ops-directory', component: () => import('@/views/ops/DirectoryView.vue'), meta: { title: '通讯录', page_key: 'ops.directory' } },
      { path: 'project', name: 'project', component: () => import('@/views/project/ProjectListView.vue'), meta: { title: '专项管理', page_key: 'proj.list' } },
      // 专项详情（docs/20 §10.1）：不进侧栏，但有独立页面码 `proj.detail`
      //（成员/文档/期/能力快照等接口全部挂 `require_page("proj.detail")`，不补这行会"能进列表、点进详情全 403"）。
      // ⚠️ 必须排在上面 `project` 之后（`project` 是精确路径，同前缀不冲突，但顺序保持"静态在前"的约定）。
      { path: 'project/:id(\\d+)', name: 'project-detail', component: () => import('@/views/project/ProjectDetailView.vue'), meta: { title: '专项详情', parent: '/project', page_key: 'proj.detail' } },
      { path: 'applink', name: 'applink', component: () => import('@/views/applink/AppLinkView.vue'), meta: { title: '应用导航', page_key: 'app.home' } },
      // 台账（docs/23a §13.1 第 6 步）：**新增台账只加这一行**。
      // 复用通用 `LedgerPage.vue`（列/表单/筛选全由后端 `GET /ledger/meta/{code}` 驱动），
      // **不要写 `XxxLedgerView.vue` 包装组件**。`props.code` = spec.code（表名），不是 page_key。
      // `meta.page_key` 必须与后端 `PageDef.key` 完全一致（`test_page_route_paths_exist_in_frontend_router` 守）。
      { path: 'ledger/delivery', name: 'ledger-delivery', component: () => import('@/views/ledger/LedgerPage.vue'), props: { code: 'ledger_delivery' }, meta: { title: '下发台账', page_key: 'ledger.delivery' } },
      { path: 'ledger/tiansuan', name: 'ledger-tiansuan', component: () => import('@/views/ledger/LedgerPage.vue'), props: { code: 'ledger_tiansuan' }, meta: { title: '天算台账', page_key: 'ledger.tiansuan' } },
      { path: 'ledger/erratum', name: 'ledger-erratum', component: () => import('@/views/ledger/LedgerPage.vue'), props: { code: 'ledger_erratum' }, meta: { title: '勘误台账', page_key: 'ledger.erratum' } },
      { path: 'system/users', name: 'sys-users', component: () => import('@/views/system/UserView.vue'), meta: { title: '用户与角色', page_key: 'sys.user' } },
      { path: 'system/orgs', name: 'sys-orgs', component: () => import('@/views/system/OrgView.vue'), meta: { title: '组织架构', page_key: 'sys.org' } },
      { path: 'system/datasources', name: 'sys-datasources', component: () => import('@/views/system/DatasourceView.vue'), meta: { title: '数据源', page_key: 'sys.datasource' } },
      { path: 'system/categories', name: 'sys-categories', component: () => import('@/views/system/CategoryView.vue'), meta: { title: '分类与标签', page_key: 'sys.category' } },
      // ---- 系统设置（第 17 轮菜单重组）----
      // 「通知配置 / AI 配置 / 系统偏好」三个页面**合并成一个菜单 + 页内多个 Tag**，
      // 页面码只有 `menu:sys.settings`；三个子页面在后端是 TabHiddenPageDef（无页面码、跟随本页面）。
      // `?tab=notify|ai|pref` 决定打开哪个 Tag（可分享、可刷新）。
      { path: 'system/settings', name: 'sys-settings', component: () => import('@/views/system/SystemSettingsView.vue'), meta: { title: '系统设置', page_key: 'sys.settings' } },
      // 旧路径兼容：收藏/分享/其它页面里写死的 `/system/notify` 等不能 404，按 tab 落到对应 Tag。
      // ⚠️ 重定向目标**不带** page_key（`redirect` 函数返回的 location 经过新路由的 meta），
      //    权限仍由 `/system/settings` 上的 `menu:sys.settings` 把关。
      { path: 'system/notify', redirect: (to: any) => ({ path: '/system/settings', query: { ...to.query, tab: 'notify' } }) },
      { path: 'system/ai', redirect: (to: any) => ({ path: '/system/settings', query: { ...to.query, tab: 'ai' } }) },
      { path: 'system/preferences', redirect: (to: any) => ({ path: '/system/settings', query: { ...to.query, tab: 'pref' } }) },
      // 系统日志（docs/25 合并页）：运行日志 / 审计日志 / AI 调用日志 三个 tab。
      // ⚠️ `system/audit` 路由**已删除**（原「审计日志」独立页并入本页 tab）。
      //    老书签 /system/audit 会落到 404——这里保留一条**重定向**，
      //    指向合并页并带上 tab 参数，避免用户丢入口（见下）。
      { path: 'system/logs', name: 'sys-logs', component: () => import('@/views/system/LogsView.vue'), meta: { title: '系统日志', page_key: 'sys.log' } },
      { path: 'system/audit', redirect: (to: any) => ({ path: '/system/logs', query: { ...to.query, tab: 'audit' } }) },
      // 周报模板（docs/27 §7.6）：正文模板 / AI 提示词 / 生成时间（星期几 + 几点）
      { path: 'system/report-template', name: 'sys-report-template', component: () => import('@/views/system/ReportTemplateView.vue'), meta: { title: '周报模板', page_key: 'sys.report_template' } },
      // 台账设置（docs/31）：动态台账的**配置端**。查看端**不新增路由**——
      // 动态台账是已有台账页（如 `/ledger/delivery`）里多出来的一个 Tab（用户定案 D1）。
      { path: 'system/ledger-settings', name: 'sys-ledger-settings', component: () => import('@/views/system/LedgerSettingView.vue'), meta: { title: '台账设置', page_key: 'sys.ledger_setting' } },
      // 权限配置（三层权限：菜单树维护 + 页面/操作×角色授权 + 角色预览）
      { path: 'system/access', name: 'sys-access', component: () => import('@/views/system/AccessView.vue'), meta: { title: '权限配置', page_key: 'sys.perm' } },
      { path: 'profile', name: 'profile', component: () => import('@/views/ProfileView.vue'), meta: { title: '个人中心', page_key: 'me.profile' } },
      { path: '403', name: 'forbidden', component: () => import('@/views/ForbiddenView.vue'), meta: { title: '无权限' } },
    ],
  },
  { path: '/:pathMatch(.*)*', name: 'not-found', component: () => import('@/views/NotFoundView.vue'), meta: { public: true } },
]

// 内网 HTTP 部署：使用 hash 模式。原因：
// 1) 生产 Nginx 未配置 `try_files` 时，直接访问 /workbench 等深链会 404；
// 2) hash 模式不需要服务端路由兜底，刷新/直达任意页面都不会白屏；
// 3) 分享页 /s/{token} 仍保留为 history 路径（Nginx 单独 try_files 兜底，见 deploy/nginx.conf）。
const router = createRouter({
  history: createWebHashHistory(),
  routes,
  scrollBehavior: () => ({ top: 0 }),
})

/**
 * 强制改密逻辑的"终止页"：个人中心（改密页）与 403（无权限页）。
 *
 * 这两个页面**不能再被强制改密逻辑弹走**，否则会形成
 * `/profile → 403 → /profile → 403 ...` 的无限往返：每轮都把上一跳的完整 URL
 * 塞进 `redirect` query 再 URL 编码一次，字符串长度指数膨胀，
 * 几十轮后 vue-router 的 `encodeQueryValue` 会占满主线程 —— 页面彻底卡死，
 * 表现为"登录后白屏/卡住，nav/menu 一直在转圈"（真实事故：非管理员首次登录必现）。
 */
function isProfileOrForbidden(path: string): boolean {
  return path.startsWith('/profile') || path.startsWith('/403') || path.startsWith('/forbidden')
}

/**
 * 从 `fullPath` 里取出**最原始的目标**，避免重定向套娃。
 *
 * 若 `fullPath` 本身是 `/profile?...redirect=X` 或 `/403?...from=X`，
 * 就直接解析出里面那层 X，而不是把整个带 query 的路径再包一层。
 */
function originalTarget(fullPath: string): string {
  const inner = /[?&](?:redirect|from)=([^&]*)/.exec(fullPath)
  if (!inner) return fullPath
  try {
    const decoded = decodeURIComponent(inner[1])
    // 只接受站内绝对路径，防止把外部地址塞进 redirect
    if (decoded.startsWith('/') && !decoded.startsWith('//')) {
      return originalTarget(decoded)
    }
  } catch {
    /* 解码失败：退回原值 */
  }
  return '/workbench'
}

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (to.meta.public) return true
  if (!auth.isLoggedIn) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  try {
    await auth.loadMe()
  } catch {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  // 首次登录 / 管理员重置密码后：强制先去个人中心改密，并记住原目标，改完跳回
  // ⚠️ 三个例外（缺一个就会形成 403 ↔ /profile 的无限往返，把 URL query 指数级撑大直到主线程卡死）：
  //   1) 已经在 `/profile` / `/403` 上 —— 这两个页面本身就是"目的地"，不能再被弹走；
  //   2) `/403` 无权限页必须能正常显示，否则用户永远看不到"联系管理员"的提示；
  //   3) 每次重定向都把 `to.fullPath` 塞进 redirect，若目标本身已带 redirect 会**套娃**，
  //      所以 redirect 只取"最原始的目标"，不能再把带 redirect 的 fullPath 包一层。
  if (auth.mustChangePassword && !isProfileOrForbidden(to.path)) {
    return { path: '/profile', query: { tab: 'pwd', redirect: originalTarget(to.fullPath) } }
  }
  // 页面级权限（三层模型的"页面层"）：无权限跳 403（菜单已由服务端过滤，此为直链兜底）
  const pageKey = to.meta.page_key as string | undefined
  if (pageKey && !auth.hasPage(pageKey)) {
    return { name: 'forbidden', query: { from: to.fullPath, page: pageKey } }
  }
  // 菜单树按需加载（服务端下发；失败时 store 内部退回兜底菜单并标记 degraded）
  const menu = useMenuStore()
  if (!menu.loaded) await menu.load()
  return true
})

router.afterEach((to) => {
  const title = (to.meta?.title as string) || ''
  const base = document.title.split(' · ')[0]
  if (title) document.title = `${title} · ${base || '运维支撑平台'}`
})

// 懒加载 chunk 失败（发布后旧 chunk 404）时提示而不是白屏
router.onError((err) => {
  if (/Failed to fetch dynamically imported module|Importing a module script failed/.test(String(err?.message))) {
    ElMessage.error('页面资源已更新，请刷新页面')
  }
})

export default router
