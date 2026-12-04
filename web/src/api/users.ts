import { get } from './http'

/**
 * 用户选择器（协作者 / @ 成员 / 负责人 / 专项成员）。
 * 优先 `/users/options`（轻量 id+display_name），后端未就绪时回退 `/users` 分页接口并做兼容解析。
 */
export interface UserOption {
  id: number
  username?: string
  display_name: string
  org_name?: string | null
}

export async function fetchUserOptions(keyword?: string): Promise<UserOption[]> {
  const norm = (list: any[]): UserOption[] =>
    (list || [])
      .filter((u) => u && u.id !== undefined && u.id !== null)
      .map((u) => ({ id: u.id, username: u.username, display_name: u.display_name || u.name || u.username || `用户${u.id}`, org_name: u.org_name }))

  try {
    const res = await get<any>('/users/options', keyword ? { keyword } : undefined, true)
    const list = Array.isArray(res) ? res : res?.items
    if (Array.isArray(list)) return norm(list)
  } catch {
    /* 回退 */
  }
  try {
    const res = await get<any>('/users', { page: 1, page_size: 200, keyword, enabled: true }, true)
    return norm(res?.items || [])
  } catch {
    return []
  }
}
