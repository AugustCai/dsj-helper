import { del, get, post, put } from './http'

/** 外部系统跳转：只做跳转，URL 为管理员配置的固定地址（不携带任何参数） */
export interface AppLink {
  id: number
  name: string
  icon?: string | null
  url: string
  open_mode: 'new_tab' | 'same_tab'
  description?: string | null
  /** 可见角色；空/缺省表示对全部角色可见（后端默认 []） */
  visible_roles?: string[]
  mount_points: string[]
  sort: number
  enabled: boolean
}

export interface AppLinkInput {
  name: string
  icon?: string | null
  url: string
  open_mode: 'new_tab' | 'same_tab'
  description?: string | null
  visible_roles?: string[]
  mount_points?: string[]
  sort?: number
  enabled?: boolean
}

export const listAppLinks = (mount?: string) => get<AppLink[]>('/app-links', mount ? { mount } : undefined)
export const createAppLink = (data: AppLinkInput) => post<AppLink>('/app-links', data)
export const updateAppLink = (id: number, data: Partial<AppLinkInput>) => put<AppLink>(`/app-links/${id}`, data)
export const deleteAppLink = (id: number) => del(`/app-links/${id}`)

/** 排序：批量写 sort（后端无批量接口，逐条 PUT） */
export async function sortAppLinks(ids: number[]) {
  await Promise.all(ids.map((id, idx) => updateAppLink(id, { sort: idx + 1 } as Partial<AppLinkInput>)))
  return { ok: true }
}

/** 校验跳转地址：只允许 http/https，禁止 javascript: 等协议 */
export function isValidAppUrl(url: string): boolean {
  const v = (url || '').trim()
  return /^https?:\/\/[^\s]+$/i.test(v)
}

export type AppLinkPayload = AppLinkInput

/** 点击卡片：按配置的打开方式直接打开固定 URL，绝不附加参数 */
export function openAppLink(link: Pick<AppLink, 'url' | 'open_mode'>) {
  if (link.open_mode === 'same_tab') {
    window.location.assign(link.url)
  } else {
    window.open(link.url, '_blank', 'noopener,noreferrer')
  }
}
