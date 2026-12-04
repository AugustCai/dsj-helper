import { get, post } from './http'

export interface MeInfo {
  id: number
  username: string
  display_name: string
  email?: string | null
  phone?: string | null
  org_id?: number | null
  org_name?: string | null
  is_admin: boolean
  roles: string[]
  permissions: string[]
  data_scope: 'SELF' | 'TEAM' | 'ALL'
}

export interface LoginResult {
  access_token: string
  refresh_token?: string
  token_type: string
  expires_in: number
  /** 首次登录 / 管理员重置密码后为 true，前端需引导修改密码 */
  must_change_password?: boolean
  user: MeInfo
}

export const login = (username: string, password: string, captcha?: string) =>
  post<LoginResult>('/auth/login', { username, password, captcha })
export const logout = () => post<{ ok: boolean }>('/auth/logout')
export const fetchMe = () => get<MeInfo>('/auth/me')
export const changePassword = (old_password: string, new_password: string) =>
  post<{ ok: boolean }>('/auth/password', { old_password, new_password })
