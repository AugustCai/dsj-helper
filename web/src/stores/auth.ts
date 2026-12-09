import { defineStore } from 'pinia'

import { fetchMe, login as apiLogin, logout as apiLogout, type LoginCaptcha, type MeInfo } from '@/api/auth'
import { useMenuStore } from '@/stores/menu'

const TOKEN_KEY = 'dsj_access_token'

/**
 * 页面 key → 页面码（`menu:<page_key>`）。
 *
 * ⚠️ 这是**唯一**需要前端知道的映射：后端 `permission_def.PAGES` 里每个页面的权限码都是
 * `menu:<page_key>`，前端路由用 `meta.page_key` 声明"这个路由是哪个页面"。
 * 菜单标题/图标/分组/排序**一律不在这里**——它们来自 `GET /nav/menu`。
 */
export const pageCode = (pageKey: string) => `menu:${pageKey}`

export const useAuthStore = defineStore('auth', {
  state: () => ({
    token: localStorage.getItem(TOKEN_KEY) || '',
    user: null as MeInfo | null,
    /** 登录响应中的 must_change_password：为 true 时强制跳转个人中心改密 */
    mustChangePassword: false,
  }),
  getters: {
    isLoggedIn: (s) => !!s.token,
    isAdmin: (s) => !!s.user?.is_admin,
    permissions: (s) => s.user?.permissions || [],
    displayName: (s) => s.user?.display_name || '',
    roles: (s) => s.user?.roles || [],
    dataScope: (s) => s.user?.data_scope || 'SELF',
  },
  actions: {
    async login(username: string, password: string, captcha?: LoginCaptcha) {
      const res = await apiLogin(username, password, captcha)
      this.token = res.access_token
      localStorage.setItem(TOKEN_KEY, res.access_token)
      this.user = res.user
      this.mustChangePassword = !!res.must_change_password
      // 换账号必须重拉菜单（上一个账号的菜单不能残留）
      await useMenuStore().refresh()
      return res
    },
    async loadMe(force = false) {
      if (this.user && !force) return this.user
      this.user = await fetchMe()
      // 刷新页面后 store 是新建的，login() 里设置的标志会丢；
      // /auth/me 也返回该字段，这里同步回来，否则强制改密的守卫形同虚设。
      this.mustChangePassword = !!this.user.must_change_password
      return this.user
    },
    /** 是否拥有某个权限码（含后端别名回查，管理员恒真） */
    has(perm: string | string[]) {
      if (this.isAdmin) return true
      const perms = Array.isArray(perm) ? perm : [perm]
      return perms.some((p) => this.permissions.includes(p) || this.permissions.includes('*'))
    },
    /**
     * 是否有某个**页面**的访问权（三层模型的页面层）。
     *
     * 路由守卫与页面内条件渲染统一用它，不要再用 `meta.perm` + 老动作码。
     * 无页面码的页面（工作台 / 个人中心）后端定义为"人人可进"，但这里的 page_key 只用于有码页面。
     */
    hasPage(pageKey: string | undefined) {
      if (!pageKey) return true
      // 专项详情：持有页面码 **或** 是某个专项的成员（与后端 `require_project_access()` 同口径）。
      // 只查权限码会让"被拉进专项的成员"在路由守卫就被拦下、跳 403 页，
      // 后端那道"成员可通行"的闸门根本不会被调用到（真实踩坑）。
      if (pageKey === 'proj.detail' && this.user?.is_project_member) return true
      return this.has(pageCode(pageKey))
    },
    /** 是否有某个**操作**权（三层模型的操作层，用于按钮显隐 `v-has-perm="'task:create'"`） */
    hasAction(code: string | string[]) {
      return this.has(code)
    },
    /** 重新拉取 /auth/me（权限变更后调用；管理员在权限配置页保存后也需要） */
    async reloadPermissions() {
      this.user = await fetchMe()
      this.mustChangePassword = !!this.user.must_change_password
      return this.user
    },
    async logout() {
      try {
        await apiLogout()
      } catch {
        /* ignore */
      }
      this.token = ''
      this.user = null
      localStorage.removeItem(TOKEN_KEY)
      useMenuStore().reset()
    },
  },
})
