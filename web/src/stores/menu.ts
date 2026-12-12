import { defineStore } from 'pinia'

import { fetchNav, type NavNode } from '@/api/access'

/**
 * 侧栏菜单 store（**服务端菜单**，替代历史的前端 `menuTree` 常量）。
 *
 * 数据来源：`GET /nav/menu`（后端按当前用户权限实时过滤后的树）。
 * 为什么不再用前端常量：菜单写死在前端时，新增菜单必然要改代码 + 重新打包，
 * 而且菜单与权限码是两份数据，靠人肉同步必然漏配（详见 DSJ_PERMISSION_REDESIGN_PLAN.md）。
 *
 * 兜底：接口失败时 `degraded=true` 并退回 `FALLBACK_NAV`（内置菜单，仅保证可用），
 * 顶栏会显示红色提示「菜单加载失败，使用内置菜单」——**不能静默降级**，
 * 否则管理员会以为自己的权限配置没生效。
 */
export const FALLBACK_NAV: NavNode[] = [
  { menu_key: 'menu.wb.home', title: '工作台', icon: 'HomeFilled', is_group: false, page_key: 'wb.home', path: '/workbench', perm_code: 'menu:menu.wb.home' },
  {
    menu_key: 'menu.task',
    title: '工作任务',
    icon: 'Document',
    is_group: true,
    perm_code: 'menu:menu.task',
    children: [
      { menu_key: 'menu.task.list', title: '任务列表', icon: 'Document', is_group: false, page_key: 'task.list', path: '/task/list', perm_code: 'menu:menu.task.list' },
      { menu_key: 'menu.task.category', title: '任务分类', icon: 'Files', is_group: false, page_key: 'task.category', path: '/task/categories', perm_code: 'menu:menu.task.category' },
      { menu_key: 'menu.report', title: '报告中心', icon: 'Document', is_group: false, page_key: 'report', path: '/report', perm_code: 'menu:menu.report' },
    ],
  },
  {
    menu_key: 'menu.resource',
    title: '数据资源',
    icon: 'Coin',
    is_group: true,
    perm_code: 'menu:menu.resource',
    children: [
      { menu_key: 'menu.res.list', title: '资源台账', icon: 'Coin', is_group: false, page_key: 'res.list', path: '/resource/list', perm_code: 'menu:menu.res.list' },
      { menu_key: 'menu.res.plan', title: '巡检计划', icon: 'Timer', is_group: false, page_key: 'res.plan', path: '/resource/plans', perm_code: 'menu:menu.res.plan' },
      { menu_key: 'menu.res.job', title: '采集记录', icon: 'List', is_group: false, page_key: 'res.job', path: '/resource/jobs', perm_code: 'menu:menu.res.job' },
      // 第 17 轮菜单重组：数据源 / 分类与标签 从「系统管理」移到这里（页面码与路径都不变）
      { menu_key: 'menu.sys.datasource', title: '数据源', icon: 'Coin', is_group: false, page_key: 'sys.datasource', path: '/system/datasources', perm_code: 'menu:menu.sys.datasource' },
      { menu_key: 'menu.sys.category', title: '分类与标签', icon: 'CollectionTag', is_group: false, page_key: 'sys.category', path: '/system/categories', perm_code: 'menu:menu.sys.category' },
    ],
  },
  {
    menu_key: 'menu.alert',
    title: '预警中心',
    icon: 'Bell',
    is_group: true,
    perm_code: 'menu:menu.alert',
    children: [
      { menu_key: 'menu.alert.list', title: '预警列表', icon: 'Bell', is_group: false, page_key: 'alert.list', path: '/alert/list', perm_code: 'menu:menu.alert.list' },
      { menu_key: 'menu.alert.rule', title: '规则模板', icon: 'SetUp', is_group: false, page_key: 'alert.rule', path: '/alert/rules', perm_code: 'menu:menu.alert.rule' },
    ],
  },
  {
    menu_key: 'menu.board',
    title: '数据看板',
    icon: 'DataAnalysis',
    is_group: true,
    perm_code: 'menu:menu.board',
    children: [
      { menu_key: 'menu.board.mine', title: '我的看板', icon: 'DataAnalysis', is_group: false, page_key: 'board.mine', path: '/board/mine', perm_code: 'menu:menu.board.mine' },
      { menu_key: 'menu.board.project', title: '专项看板', icon: 'DataAnalysis', is_group: false, page_key: 'board.project', path: '/board/projects', perm_code: 'menu:menu.board.project' },
      { menu_key: 'menu.board.global', title: '全体大板', icon: 'DataBoard', is_group: false, page_key: 'board.global', path: '/board/global', perm_code: 'menu:menu.board.global' },
    ],
  },
  {
    menu_key: 'menu.ops',
    title: '运维日历',
    icon: 'Calendar',
    is_group: true,
    perm_code: 'menu:menu.ops',
    children: [
      { menu_key: 'menu.ops.calendar', title: '日历总览', icon: 'Calendar', is_group: false, page_key: 'ops.calendar', path: '/ops/calendar', perm_code: 'menu:menu.ops.calendar' },
      { menu_key: 'menu.ops.leave', title: '请假与审核', icon: 'Document', is_group: false, page_key: 'ops.leave', path: '/ops/leaves', perm_code: 'menu:menu.ops.leave' },
      { menu_key: 'menu.ops.duty', title: '值班排班', icon: 'AlarmClock', is_group: false, page_key: 'ops.duty', path: '/ops/duty', perm_code: 'menu:menu.ops.duty' },
      { menu_key: 'menu.ops.directory', title: '通讯录', icon: 'Notebook', is_group: false, page_key: 'ops.directory', path: '/ops/directory', perm_code: 'menu:menu.ops.directory' },
    ],
  },
  // 系统管理（第 17 轮菜单重组后的形状）：子项从 8 项降到 5 项。
  // 通知配置 / AI 配置 / 系统偏好 合并为「系统设置」一项（页内多个 Tag）；权限配置移入本分组。
  {
    menu_key: 'menu.system',
    title: '系统管理',
    icon: 'Setting',
    is_group: true,
    perm_code: 'menu:menu.system',
    children: [
      { menu_key: 'menu.sys.user', title: '用户与角色', icon: 'User', is_group: false, page_key: 'sys.user', path: '/system/users', perm_code: 'menu:menu.sys.user' },
      { menu_key: 'menu.sys.org', title: '组织架构', icon: 'OfficeBuilding', is_group: false, page_key: 'sys.org', path: '/system/orgs', perm_code: 'menu:menu.sys.org' },
      { menu_key: 'menu.sys.settings', title: '系统设置', icon: 'Tools', is_group: false, page_key: 'sys.settings', path: '/system/settings', perm_code: 'menu:menu.sys.settings' },
      { menu_key: 'menu.sys.audit', title: '审计日志', icon: 'Tickets', is_group: false, page_key: 'sys.audit', path: '/system/audit', perm_code: 'menu:menu.sys.audit' },
      { menu_key: 'menu.sys.perm', title: '权限配置', icon: 'Lock', is_group: false, page_key: 'sys.perm', path: '/system/access', perm_code: 'menu:menu.sys.perm' },
    ],
  },
]

export const useMenuStore = defineStore('menu', {
  state: () => ({
    nav: [] as NavNode[],
    loaded: false,
    loading: false,
    /** true = 用的是兜底菜单（接口失败），顶栏会提示 */
    degraded: false,
    /** 后端是否严格鉴权（ACCESS_STRICT=off 时为过渡模式） */
    strict: true,
    /** 角色预览用的角色 id（权限配置页「以此角色预览」） */
    previewRoleId: null as number | null,
  }),
  getters: {
    /** 所有叶子菜单（path → 节点），用于面包屑与高亮 */
    flat: (s): { node: NavNode; parent?: NavNode }[] => {
      const out: { node: NavNode; parent?: NavNode }[] = []
      for (const n of s.nav) {
        if (n.children?.length) for (const c of n.children) out.push({ node: c, parent: n })
        else out.push({ node: n })
      }
      return out
    },
  },
  actions: {
    async load(force = false) {
      if (this.loading) return
      if (this.loaded && !force) return
      this.loading = true
      try {
        const res = await fetchNav(this.previewRoleId)
        const items = res?.items
        if (Array.isArray(items)) {
          this.nav = items
          this.degraded = false
          this.strict = res?.strict !== false
        } else {
          this.nav = FALLBACK_NAV
          this.degraded = true
        }
      } catch {
        // 后端不可用 / 网络异常：保留上次成功的菜单，首次失败用兜底
        if (!this.loaded) this.nav = FALLBACK_NAV
        this.degraded = true
      } finally {
        this.loaded = true
        this.loading = false
      }
    },
    /** 权限/菜单变更后刷新（保存授权、退出登录切换账号时必须调用） */
    async refresh() {
      this.loaded = false
      await this.load(true)
    },
    /** 角色预览（access:preview 权限；传 null 退出预览） */
    async preview(roleId: number | null) {
      this.previewRoleId = roleId
      this.loaded = false
      await this.load(true)
    },
    reset() {
      this.nav = []
      this.loaded = false
      this.degraded = false
      this.previewRoleId = null
    },
  },
})
