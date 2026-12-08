import { del, get, post, put } from './http'

/**
 * 三层权限（菜单 / 页面 / 操作）相关接口。
 *
 * 权威定义在后端 `app/modules/user/permission_def.py`，前端**不硬编码任何权限目录**：
 * 菜单树来自 `GET /nav/menu`，页面/操作目录来自 `GET /access/catalog`。
 */

// ---------------------------------------------------------------- 导航
export interface NavNode {
  menu_key: string
  title: string
  icon?: string | null
  is_group: boolean
  page_key?: string | null
  path?: string | null
  route_name?: string | null
  perm_code: string
  children?: NavNode[]
}

export interface NavResult {
  items: NavNode[]
  /** 后端是否处于严格鉴权模式（ACCESS_STRICT=off 时为过渡放行模式） */
  strict?: boolean
}

/** 当前用户可见菜单树（侧栏唯一数据源）。`previewRoleId` 需要 access:preview 权限。 */
export const fetchNav = (previewRoleId?: number | null) =>
  get<NavResult>('/nav/menu', previewRoleId ? { preview_role_id: previewRoleId } : undefined, true)

// ---------------------------------------------------------------- 权限配置
export interface AccessPerm {
  id: number | null
  code: string
  name: string
  perm_type: string
}

export interface AccessMenu {
  id: number
  menu_key: string
  parent_menu_key: string | null
  title: string
  icon?: string | null
  sort: number
  is_group: boolean
  page_key?: string | null
  perm_code: string
  status: number
  source: string
  is_builtin: boolean
  is_dirty: boolean
  perm?: AccessPerm | null
}

export interface AccessAction {
  id: number
  action_key: string
  name: string
  code: string
  description?: string | null
  perm?: AccessPerm | null
}

export interface AccessPage {
  id: number
  page_key: string
  name: string
  menu_key?: string | null
  path: string
  route_name: string
  module_key: string
  icon?: string | null
  status: number
  hidden_in_menu: boolean
  page_perm?: AccessPerm | null
  actions: AccessAction[]
}

export interface AccessCatalog {
  menus: AccessMenu[]
  pages: AccessPage[]
  groups: string[]
  hint: string
  stats?: Record<string, number>
}

export interface AccessStatus {
  strict: boolean
  can_manage_grant: boolean
  can_manage_menu: boolean
  can_manage_catalog: boolean
  can_preview: boolean
  stats: Record<string, number>
}

export interface RolePermissionResult {
  role_id: number
  permission_codes: string[]
  /** 勾操作时自动补上的页面/菜单码（前端据此提示"已自动勾选所属页面"） */
  auto_checked: string[]
  /** 取消页面/菜单时被级联移除的下级码 */
  removed: string[]
  warning?: string | null
}

export const fetchAccessStatus = () => get<AccessStatus>('/access/status', undefined, true)
export const fetchAccessCatalog = () => get<AccessCatalog>('/access/catalog')
export const fetchRolePermissions = (roleId: number) =>
  get<{ role_id: number; permission_codes: string[] }>(`/access/roles/${roleId}/permissions`)
export const saveRolePermissions = (roleId: number, codes: string[]) =>
  put<RolePermissionResult>(`/access/roles/${roleId}/permissions`, { permission_codes: codes })

export interface MenuPayload {
  menu_key?: string
  title?: string
  parent_menu_key?: string | null
  page_key?: string | null
  icon?: string | null
  sort?: number
  is_group?: boolean
  status?: number
}

export const createMenu = (data: MenuPayload) => post<{ menu_key: string }>('/access/menus', data)
export const updateMenu = (menuKey: string, data: MenuPayload) =>
  put<{ menu_key: string }>(`/access/menus/${encodeURIComponent(menuKey)}`, data)
export const removeMenu = (menuKey: string) => del<{ ok: boolean }>(`/access/menus/${encodeURIComponent(menuKey)}`)

/** 把页面挂到某个菜单（menu_key=null 表示不进侧栏） */
export const assignPageMenu = (pageKey: string, menuKey: string | null) =>
  put<{ ok: boolean }>(`/access/pages/${encodeURIComponent(pageKey)}/menu`, { menu_key: menuKey })

export interface SyncPreview {
  dry_run: boolean
  new_perm_codes?: string[]
  new_menus?: string[]
  new_pages?: string[]
  new_actions?: string[]
}

/** 代码 → 库 同步（dryRun=true 只报告差异） */
export const syncAccess = (dryRun = false) => post<SyncPreview>(`/access/sync?dry_run=${dryRun ? 'true' : 'false'}`)

/** 角色列表（权限配置页选角色用） */
export interface RoleBrief {
  id: number
  code: string
  name: string
  data_scope: string
  is_builtin?: boolean
  user_count?: number
}

export const fetchRoles = () => get<RoleBrief[]>('/roles')
