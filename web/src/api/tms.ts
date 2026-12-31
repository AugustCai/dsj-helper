/**
 * 三方任务系统（TMS）对接 API（docs/34）。
 * 权限：配置类 `tms:config`；任务同步 `task:tms_sync`；接口日志 `log:view` 或 `tms:config`。
 */
import { get, post, put } from './http'

export interface TmsConfig {
  enabled: boolean
  base_url: string
  timeout_seconds: number
  auto_sync_enabled: boolean
  sync_mode: 'interval' | 'daily'
  sync_interval_minutes: number
  sync_times: string
  sync_lookback_days: number
  first_sync_from: string | null
  inbound_enabled: boolean
  pull_only_mapped: boolean
  auto_push_enabled: boolean
  conflict_policy: 'local_first' | 'remote_first' | 'skip'
  progress_push_enabled: boolean
  strict_user_check: boolean
  fallback_owner_user_id: number | null
  default_category_id: number | null
  category_map: Array<{ tms_name: string; category_id: number }>
  urgency_map: Record<string, string>
  requirement_type_map: Record<string, string>
  configured: boolean
  secret_configured: boolean
  secret_masked: string
}

export interface TmsState {
  last_sync_at: string | null
  last_sync_status: string | null
  last_sync_error: string | null
  last_sync_stats: Record<string, number> | null
  next_run_at: string | null
  last_run_at: string | null
  last_slot: string | null
  auth_error: boolean
  known_users_count: number
  known_categories: string[]
  known_urgencies: string[]
  pending_outbox: number
  conflict_count: number
}

export interface TmsConfigResp {
  config: TmsConfig
  state: TmsState
}

export interface TmsTestResult {
  ok: boolean
  total?: number
  duration_ms?: number
  sample_categories?: string[]
  sample_urgencies?: string[]
  sample_users?: string[]
  error?: string
  trace_id?: string
  http_status?: number
  biz_code?: number
  log_id?: number
}

export interface TmsPullStats {
  ok: boolean
  total: number
  created: number
  updated: number
  unchanged: number
  conflicts: number
  progress_imported: number
  skipped: number
  errors: number
  error?: string
  trace_id?: string
  pushed?: { success: number; failed: number }
  duration_ms?: number
  log_id?: number
}

export interface TmsUserMapRow {
  user_id: number
  username: string
  display_name: string
  user_status: number
  tms_name: string
  mapped: boolean
  verified: boolean
  verified_at: string | null
}

export interface TmsSyncLogRow {
  id: number
  direction: string
  action: string
  task_id: number | null
  tms_task_id: number | null
  trigger: string
  local_action: string | null
  status: string
  attempts: number
  http_status: number | null
  biz_code: number | null
  trace_id: string | null
  request_payload: unknown
  response_summary: string | null
  error_msg: string | null
  duration_ms: number | null
  created_at: string
  updated_at: string
}

export interface TmsApiLogRow {
  id: number
  time: string
  created_at: string
  endpoint: string
  method: string
  url: string
  httpStatus: number | null
  bizCode: number | null
  ok: boolean
  errorKind: string | null
  durationMs: number | null
  taskId: number | null
  taskNo: string | null
  traceId: string | null
  errorMsg: string | null
  trigger: string
  syncLogId: number | null
  operatorId: number | null
  requestBody?: string | null
  responseBody?: string | null
}

export interface TmsTaskMeta {
  configured: boolean
  enabled: boolean
  can_sync: boolean
  can_push: boolean
  category_map_ready: boolean
}

// ---------------------------------------------------------------- 配置
export const getTmsConfig = () => get<TmsConfigResp>('/system/tms-config')
export const saveTmsConfig = (payload: Record<string, unknown>) => put<{ ok: boolean; config: TmsConfig }>('/system/tms-config', payload)
export const testTmsConnection = (payload: { base_url?: string; secret?: string } = {}) => post<TmsTestResult>('/system/tms-config/test', payload)
export const syncTmsNow = (payload: { push?: boolean; start?: string; end?: string } = {}) => post<TmsPullStats>('/system/tms-config/sync-now', payload)

// ---------------------------------------------------------------- 映射 / 日志
export const getTmsUserMaps = (keyword?: string) => get<{ items: TmsUserMapRow[]; known_users_count: number }>('/system/tms-config/user-maps', keyword ? { keyword } : undefined)
export const saveTmsUserMaps = (items: Array<{ user_id: number; tms_name: string }>) => put<{ ok: boolean; saved: number; changed: number }>('/system/tms-config/user-maps', { items })
export const verifyTmsUserMaps = () => post<{ ok: boolean; known_count: number; total: number; matched: number; unmatched: Array<{ user_id: number; tms_name: string }>; hint: string }>('/system/tms-config/user-maps/verify')

export const getTmsSyncLogs = (params: Record<string, unknown> = {}) => get<{ total: number; items: TmsSyncLogRow[] }>('/system/tms-config/logs', params)

// ---------------------------------------------------------------- 任务侧
export const getTmsTaskMeta = () => get<TmsTaskMeta>('/tasks/tms/meta')
export const syncTmsTasks = (payload: { mode?: 'pull' | 'both'; start?: string; end?: string; push?: boolean } = {}) => post<TmsPullStats>('/tasks/tms/sync', payload)
export const refreshTmsTask = (taskId: number) =>
  post<{ ok: boolean; updated?: boolean; conflicts?: Array<{ field: string; local: string; remote: string }>; progress_added?: number; tms_status?: string | null; tms_progress_percent?: number | null; error?: string; trace_id?: string; log_id?: number }>(
    `/tasks/${taskId}/tms/refresh`,
    {},
  )
export const syncTmsTask = (taskId: number, payload: { resolve?: 'local' | 'remote' | 'recreate' } = {}) =>
  post<{ ok: boolean; action?: string; tms_task_id?: number | null; tms_seq_no?: string | null; tms_status?: string | null; error?: string; log_id?: number }>(`/tasks/${taskId}/tms/sync`, payload)

// ---------------------------------------------------------------- 系统日志 → 三方接口日志
export const getTmsApiMeta = () => get<{ endpoints: string[]; httpStatuses: number[]; bizCodes: number[]; recent24h: { total: number; failed: number } }>('/system/tms-api-logs/meta')
export const getTmsApiLogs = (params: Record<string, unknown> = {}) => get<{ total: number; items: TmsApiLogRow[] }>('/system/tms-api-logs', params)
export const getTmsApiLog = (id: number) => get<TmsApiLogRow>(`/system/tms-api-logs/${id}`)
