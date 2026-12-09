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
  /** 首次登录 / 管理员重置密码后为 true，需强制改密 */
  must_change_password?: boolean
  permissions: string[]
  data_scope: 'SELF' | 'TEAM' | 'ALL'
  /**
   * 是否是**任意专项**的 active 成员/负责人（后端 `/auth/me` 下发）。
   * 专项详情页 `proj.detail` 的路由放行条件之一：**成员身份本身就是"能进专项"的凭据**，
   * 不要求管理员额外给角色勾 `proj.detail`（否则被拉进专项的成员一进页面就 403）。
   */
  is_project_member?: boolean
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

export interface CaptchaResult {
  captcha_id: string
  /** SVG data URI，可直接作为 <img src> */
  image: string
  expires_in: number
}

/** 登录需携带的图形验证码（失败 3 次后必填） */
export interface LoginCaptcha {
  captcha_id: string
  captcha: string
}

/** 免鉴权：获取图形验证码 */
export const getCaptcha = () => get<CaptchaResult>('/auth/captcha')

export const login = (username: string, password: string, captcha?: LoginCaptcha) =>
  post<LoginResult>('/auth/login', { username, password, ...(captcha || {}) })
export const logout = () => post<{ ok: boolean }>('/auth/logout')
export const fetchMe = () => get<MeInfo>('/auth/me')
export const changePassword = (old_password: string, new_password: string) =>
  post<{ ok: boolean }>('/auth/password', { old_password, new_password })
