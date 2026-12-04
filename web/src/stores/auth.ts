import { defineStore } from 'pinia'

import { fetchMe, login as apiLogin, logout as apiLogout, type MeInfo } from '@/api/auth'

const TOKEN_KEY = 'dsj_access_token'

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
    async login(username: string, password: string) {
      const res = await apiLogin(username, password)
      this.token = res.access_token
      localStorage.setItem(TOKEN_KEY, res.access_token)
      this.user = res.user
      this.mustChangePassword = !!res.must_change_password
      return res
    },
    async loadMe(force = false) {
      if (this.user && !force) return this.user
      this.user = await fetchMe()
      return this.user
    },
    has(perm: string | string[]) {
      if (this.isAdmin) return true
      const perms = Array.isArray(perm) ? perm : [perm]
      return perms.some((p) => this.permissions.includes(p) || this.permissions.includes('*'))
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
    },
  },
})
