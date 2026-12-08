import { ElMessage } from 'element-plus'
import { createRouter, createWebHashHistory, type RouteRecordRaw } from 'vue-router'

import DefaultLayout from '@/layouts/DefaultLayout.vue'
import { useAuthStore } from '@/stores/auth'

/** 侧边栏菜单结构（icon 使用 Element Plus 图标名） */
export interface MenuNode {
  path: string
  title: string
  icon?: string
  perm?: string
  children?: MenuNode[]
}

export const menuTree: MenuNode[] = [
  { path: '/workbench', title: '工作台', icon: 'HomeFilled' },
  {
    // docs/18 D7/D8/D11（§19）：菜单不区分运维/专项；报告中心从一级移入
    path: '/task',
    title: '工作任务',
    icon: 'Document',
    children: [
      // 合并「我的任务 / 全部任务」为一个入口（docs/19 v1.3）：
      // 默认只看与"我"有关的任务；组长/管理员可在页面内切换「全部任务」视角。
      { path: '/task/list', title: '任务列表', perm: 'task:create' },
      { path: '/task/templates', title: '任务模板', perm: 'task:edit' },
      { path: '/report', title: '报告中心', perm: 'report:view:team' },
    ],
  },
  {
    path: '/resource',
    title: '数据资源',
    icon: 'Coin',
    children: [
      { path: '/resource/list', title: '资源台账', perm: 'resource:read' },
      { path: '/resource/plans', title: '巡检计划', perm: 'inspect:plan' },
      { path: '/resource/jobs', title: '采集记录', perm: 'inspect:plan' },
    ],
  },
  {
    path: '/alert',
    title: '预警中心',
    icon: 'Bell',
    children: [
      { path: '/alert/list', title: '预警列表', perm: 'alert:ack' },
      { path: '/alert/rules', title: '规则模板', perm: 'alert_rule:write' },
    ],
  },
  {
    path: '/board',
    title: '数据看板',
    icon: 'DataAnalysis',
    children: [
      { path: '/board/mine', title: '我的看板', perm: 'board:personal' },
      { path: '/board/projects', title: '专项看板', perm: 'board:personal' },
      { path: '/board/global', title: '全体大板', perm: 'board:global:edit' },
    ],
  },
  {
    path: '/ops',
    title: '运维日历',
    icon: 'Calendar',
    children: [
      { path: '/ops/calendar', title: '日历总览', perm: 'calendar:view' },
      { path: '/ops/leaves', title: '请假与审核', perm: 'leave:apply' },
      { path: '/ops/duty', title: '值班排班', perm: 'duty:manage' },
      { path: '/ops/directory', title: '通讯录', perm: 'directory:view' },
    ],
  },
  { path: '/project', title: '专项管理', icon: 'Flag', perm: 'project:write' },
  { path: '/applink', title: '应用导航', icon: 'Grid' },
  {
    path: '/system',
    title: '系统管理',
    icon: 'Setting',
    children: [
      { path: '/system/users', title: '用户与角色', perm: 'user:manage' },
      { path: '/system/orgs', title: '组织架构', perm: 'user:manage' },
      { path: '/system/datasources', title: '数据源', perm: 'datasource:read' },
      { path: '/system/categories', title: '分类与标签', perm: 'system:config' },
      { path: '/system/notify', title: '通知配置', perm: 'system:config' },
      { path: '/system/ai', title: 'AI 配置', perm: 'system:config' },
      { path: '/system/audit', title: '审计日志', perm: 'audit:view' },
      { path: '/system/preferences', title: '系统偏好', perm: 'system:config' },
    ],
  },
]

const routes: RouteRecordRaw[] = [
  { path: '/login', name: 'login', component: () => import('@/views/login/LoginView.vue'), meta: { public: true } },
  { path: '/s/:token', name: 'share', component: () => import('@/views/share/ShareView.vue'), meta: { public: true } },
  {
    path: '/',
    component: DefaultLayout,
    redirect: '/workbench',
    children: [
      { path: 'workbench', name: 'workbench', component: () => import('@/views/workbench/WorkbenchView.vue'), meta: { title: '工作台' } },
      { path: 'resource/list', name: 'resource-list', component: () => import('@/views/resource/ResourceListView.vue'), meta: { title: '资源台账', perm: 'resource:read' } },
      { path: 'resource/plans', name: 'resource-plans', component: () => import('@/views/resource/PlanListView.vue'), meta: { title: '巡检计划', perm: 'inspect:plan' } },
      { path: 'resource/jobs', name: 'resource-jobs', component: () => import('@/views/resource/JobListView.vue'), meta: { title: '采集记录', perm: 'inspect:plan' } },
      { path: 'resource/:id(\\d+)', name: 'resource-detail', component: () => import('@/views/resource/ResourceDetailView.vue'), meta: { title: '资源详情', parent: '/resource/list', perm: 'resource:read' } },
      { path: 'alert/list', name: 'alert-list', component: () => import('@/views/alert/AlertListView.vue'), meta: { title: '预警列表', perm: 'alert:ack' } },
      { path: 'alert/rules', name: 'alert-rules', component: () => import('@/views/alert/RuleTemplateView.vue'), meta: { title: '规则模板', perm: 'alert_rule:write' } },
      { path: 'task/list', name: 'task-list', component: () => import('@/views/task/TaskListView.vue'), meta: { title: '任务列表', perm: 'task:create' } },
      // 旧路径兼容（收藏/分享链接不能失效）：/task/mine、/task/all 统一跳到新列表；
      // 注意在 task/:id 之前定义，否则会被当成 id 解析。
      // `scope=mine` 显式带上：管理员在任务列表里**默认看全部**，但从「我的待办」点进来
      // 必须仍然是「与我有关」，否则点了"我的待办"却看到全量任务（入口语义被吃掉）
      { path: 'task/mine', redirect: (to: any) => ({ path: '/task/list', query: { ...to.query, scope: 'mine' } }) },
      { path: 'task/all', redirect: (to: any) => ({ path: '/task/list', query: { ...to.query, scope: 'all' } }) },
      { path: 'task/:id(\\d+)', name: 'task-detail', component: () => import('@/views/task/TaskDetailView.vue'), meta: { title: '任务详情', parent: '/task/list', perm: 'task:create' } },
      { path: 'board/mine', name: 'board-mine', component: () => import('@/views/board/BoardView.vue'), meta: { title: '我的看板', perm: 'board:personal' } },
      { path: 'board/projects', name: 'board-projects', component: () => import('@/views/board/ProjectBoardView.vue'), meta: { title: '专项看板', perm: 'board:personal' } },
      { path: 'board/global', name: 'board-global', component: () => import('@/views/board/GlobalBoardView.vue'), meta: { title: '全体大板', perm: 'board:global:edit' } },
      { path: 'task/templates', name: 'task-templates', component: () => import('@/views/task/TemplateView.vue'), meta: { title: '任务模板', parent: '/task/list', perm: 'task:edit' } },
      { path: 'report', name: 'report', component: () => import('@/views/report/ReportView.vue'), meta: { title: '报告中心', parent: '/task/list', perm: 'report:view:team' } },
      // ---- 运维日历与排班（docs/17；权限码以后端 ops 模块为准，与 alert:read 那套互不混用）----
      { path: 'ops/calendar', name: 'ops-calendar', component: () => import('@/views/ops/CalendarView.vue'), meta: { title: '日历总览', perm: 'calendar:view' } },
      { path: 'ops/leaves', name: 'ops-leaves', component: () => import('@/views/ops/LeaveView.vue'), meta: { title: '请假与审核', perm: 'leave:apply' } },
      { path: 'ops/duty', name: 'ops-duty', component: () => import('@/views/ops/DutyView.vue'), meta: { title: '值班排班', perm: 'duty:manage' } },
      { path: 'ops/directory', name: 'ops-directory', component: () => import('@/views/ops/DirectoryView.vue'), meta: { title: '通讯录', perm: 'directory:view' } },
      { path: 'project', name: 'project', component: () => import('@/views/project/ProjectListView.vue'), meta: { title: '专项管理', perm: 'project:write' } },
      { path: 'applink', name: 'applink', component: () => import('@/views/applink/AppLinkView.vue'), meta: { title: '应用导航' } },
      { path: 'system/users', name: 'sys-users', component: () => import('@/views/system/UserView.vue'), meta: { title: '用户与角色', perm: 'user:manage' } },
      { path: 'system/orgs', name: 'sys-orgs', component: () => import('@/views/system/OrgView.vue'), meta: { title: '组织架构', perm: 'user:manage' } },
      { path: 'system/datasources', name: 'sys-datasources', component: () => import('@/views/system/DatasourceView.vue'), meta: { title: '数据源', perm: 'datasource:read' } },
      { path: 'system/categories', name: 'sys-categories', component: () => import('@/views/system/CategoryView.vue'), meta: { title: '分类与标签', perm: 'system:config' } },
      { path: 'system/notify', name: 'sys-notify', component: () => import('@/views/system/NotifyView.vue'), meta: { title: '通知配置', perm: 'system:config' } },
      { path: 'system/ai', name: 'sys-ai', component: () => import('@/views/system/AiView.vue'), meta: { title: 'AI 配置', perm: 'system:config' } },
      { path: 'system/audit', name: 'sys-audit', component: () => import('@/views/system/AuditView.vue'), meta: { title: '审计日志', perm: 'audit:view' } },
      { path: 'system/preferences', name: 'sys-prefs', component: () => import('@/views/system/PreferenceView.vue'), meta: { title: '系统偏好', perm: 'system:config' } },
      { path: 'profile', name: 'profile', component: () => import('@/views/ProfileView.vue'), meta: { title: '个人中心' } },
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
  if (auth.mustChangePassword && !to.path.startsWith('/profile')) {
    return { path: '/profile', query: { tab: 'pwd', redirect: to.fullPath } }
  }
  // 页面级权限：无权限跳 403（菜单已过滤，此为直链兜底）
  const perm = to.meta.perm as string | undefined
  if (perm && !auth.has(perm)) {
    return { name: 'forbidden', query: { from: to.fullPath } }
  }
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
