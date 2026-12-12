/**
 * 数据备份 API（docs/29）。
 *
 * 与报告中心同款异步语义：`POST /system/backups` 只入队（202），
 * 前端轮询 `GET /system/backups/{id}` 或列表刷新状态，**不等待接口返回结果**。
 */
import { del, download, get, post, put } from './http'

export type BackupStatus = 'queued' | 'running' | 'success' | 'failed'

export interface BackupItem {
  id: number
  filename: string
  status: BackupStatus
  size_bytes: number | null
  duration_ms: number | null
  error_msg: string | null
  triggered_by: number | null
  trigger_source: 'manual' | 'scheduled' | 'upgrade' | 'cli'
  note: string | null
  started_at: string | null
  finished_at: string | null
  created_at: string | null
}

export interface BackupList {
  items: BackupItem[]
  total: number
  page: number
  page_size: number
}

export interface BackupSchedule {
  enabled: boolean
  freq: 'daily' | 'weekly' | 'monthly'
  freq_label: string
  time: string
  dow: number
  dom: number
  keep: number
  catchup_hours: number
  cron_label: string
  /** 后端算好的下次执行时间，**前端不自己算** */
  next_run_at: string | null
  max_dom: number
}

export interface BackupScheduleUpdate {
  enabled?: boolean
  freq?: string
  time?: string
  dow?: number
  dom?: number
  keep?: number
  catchup_hours?: number
}

export interface BackupMeta {
  disk_total_bytes: number
  disk_free_bytes: number
  counts: Record<string, number>
  keep: number
  last_success: {
    id: number
    filename: string
    size_bytes: number | null
    created_at: string | null
  } | null
  next_scheduled_at: string | null
}

export function listBackups(params: { page?: number; page_size?: number; status?: string } = {}): Promise<BackupList> {
  return get<BackupList>('/system/backups', params)
}

export function createBackup(note?: string): Promise<BackupItem> {
  return post<BackupItem>('/system/backups', { note: note || null })
}

export function getBackup(id: number): Promise<BackupItem> {
  return get<BackupItem>(`/system/backups/${id}`)
}

export function deleteBackup(id: number): Promise<{ deleted: boolean; file_removed: boolean }> {
  return del<{ deleted: boolean; file_removed: boolean }>(`/system/backups/${id}`)
}

export function downloadBackup(item: BackupItem): Promise<void> {
  return download(`/system/backups/${item.id}/download`, undefined, item.filename)
}

export function getBackupMeta(): Promise<BackupMeta> {
  return get<BackupMeta>('/system/backups/meta')
}

export function getBackupSchedule(): Promise<BackupSchedule> {
  return get<BackupSchedule>('/system/backups/schedule')
}

export function updateBackupSchedule(payload: BackupScheduleUpdate): Promise<BackupSchedule> {
  return put<BackupSchedule>('/system/backups/schedule', payload)
}
