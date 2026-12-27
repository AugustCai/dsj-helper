/**
 * 周报（docs/27 报告中心改版）——类型化 API 封装。
 *
 * 约定（与后端 `app/modules/report/router.py` 一一对应）：
 * - `POST /reports` 返回 **202**（只入队，由 worker 生成），不是 201 同步生成；
 * - 「复制全文」拿的是**服务端转换好的纯文本**（`GET /reports/{id}/plain`），
 *   前端只负责写进剪贴板，**不自己做 Markdown → 纯文本**（避免多处实现不一致）；
 * - 生成时间相关的一切（下次何时跑、跑哪一周）**都由后端给**，前端不自己算。
 */
import { get, post, put, del, type PageResult } from './http'

// ------------------------------------------------------------------ 类型
export type ReportStatus = 'queued' | 'running' | 'success' | 'incomplete' | 'failed' | 'archived' | 'cancelled'
export type ReportStage = 'waiting' | 'collecting' | 'ai_generating' | 'rendering' | 'done'
export interface ReportItem {
  task_id: number
  task_no?: string | null
  title?: string | null
  category_id?: number | null
  category_path?: string | null
  status?: string | null
  priority?: string | null
  /** done / stopped / cancelled / pending_confirm（有值才进「本周完成工作」表） */
  outcome?: string | null
  closed_this_week?: boolean
  result_at?: string | null
  /** 估算工时（处理记录数 × 0.5h） */
  hours?: number | null
  progress_summary?: string | null
  display_order?: number
}

export interface ReportSection {
  key: string
  title: string
  required: boolean
  variable?: string | null
  /** system / user / ai / static */
  source: string
  has_variable: boolean
}

export interface Report {
  id: number
  report_type: string
  period_start?: string | null
  period_end?: string | null
  /** 「十二月第二周」 */
  period_label?: string | null
  /** 「12-07 ~ 12-13」 */
  period_range?: string | null
  scope_type?: string
  user_id?: number | null
  user_name?: string | null
  title?: string | null
  status: ReportStatus
  queue_status?: string | null
  stage?: ReportStage | null
  job_id?: number | null
  attempt?: number
  regen_count?: number
  rerun_requested?: boolean
  /** 排队第 N 位（仅 queued 时有值，后端算） */
  queue_position?: number | null
  ai_generated?: boolean
  ai_status?: string | null
  ai_model?: string | null
  ai_degraded?: boolean
  /** `*` 必填章节未填清单 */
  missing_sections?: string[]
  done_count?: number
  template_version?: number | null
  error_code?: string | null
  error_msg?: string | null
  edit_count?: number
  edited_at?: string | null
  is_edited?: boolean
  /** edited / system */
  content_source?: string
  created_at?: string | null
  started_at?: string | null
  finished_at?: string | null
  duration_ms?: number | null
  // 详情额外
  content_md?: string
  raw_content_md?: string
  next_plan?: string | null
  pain_points?: string | null
  stats?: Record<string, any> | null
  stats_json?: Record<string, any> | null
  items?: ReportItem[]
  sections?: ReportSection[]
  permissions?: { can_edit: boolean; can_regenerate: boolean; can_view: boolean }
  template?: { id: number; version: number; name: string }
}

export interface ReportJob {
  id: number
  job_type: string
  period_start?: string | null
  period_end?: string | null
  trigger: string
  status: string
  total: number
  succeeded: number
  failed: number
  skipped: number
  percent: number
  message?: string | null
  created_at?: string | null
  created_by?: number | null
  started_at?: string | null
  finished_at?: string | null
  items?: Report[]
}

export interface ReportScheduleInfo {
  cron_label: string
  time: string
  dow: number
  catchup_days?: number
  week_rule?: string
  week_completeness_warn?: boolean
  next_run_at?: string | null
  next_run_at_local: string
  next_period: { start: string; end: string }
}

export interface ReportTemplate {
  id: number
  code: string
  name: string
  body_md: string
  prompt_system: string
  prompt_user: string
  ai_enabled: boolean
  ai_temperature: number | null
  ai_max_tokens: number | null
  sections: ReportSection[]
  variables: { allowed: string[]; required_sections?: string[] }
  available_variables: { name: string; label: string }[]
  version: number
  updated_by?: number | null
  updated_at?: string | null
  defaults: { name: string; body_md: string; prompt_system: string; prompt_user: string }
}

export interface ReportTemplateConfig {
  dow: number
  time: string
  catchup_days: number
  empty_report: boolean
  notify_self: boolean
  require_star_sections: boolean
  cron_label: string
  week_rule: string
  week_completeness_warn: boolean
  next_run_at?: string | null
  next_run_at_local: string
  next_period: { start: string; end: string; label?: string }
  current_window?: { due_local: string; ready: boolean; start: string; end: string; label?: string }
}

export interface SchedulePreview {
  next_run_at_local: string
  next_period: { start: string; end: string; label?: string }
  week_completeness_warn: boolean
  impact: string
  after: Record<string, any>
  before?: Record<string, any>
}

// ------------------------------------------------------------------ 列表 / 详情
export function fetchReports(params: {
  scope?: 'mine' | 'all'
  week?: string
  status?: string
  page?: number
  page_size?: number
  sort?: string
}): Promise<PageResult<Report>> {
  return get<PageResult<Report>>('/reports', params)
}

export function fetchReport(id: number): Promise<Report> {
  return get<Report>(`/reports/${id}`)
}

/** 生成我的周报 → **只入队**（202）。返回里有 `report_id / job_id / queue_status`。 */
export interface EnqueueResult extends Report {
  /** 后端在 202 响应里额外给的别名（与 `id` 同值，前端用哪个都行） */
  report_id?: number
  job_id?: number
}

export function createReport(payload: { period_start?: string } = {}): Promise<EnqueueResult> {
  return post<EnqueueResult>('/reports', payload)
}

/** 重新生成 → 再次入队（queued 复用、running 记一次排队）。 */
export function regenerateReport(id: number): Promise<EnqueueResult> {
  return post<EnqueueResult>(`/reports/${id}/regenerate`)
}

export function deleteReport(id: number): Promise<{ ok: boolean; id: number }> {
  return del(`/reports/${id}`)
}

export function previewStats(period_start?: string): Promise<{
  period: { start: string; end: string; label: string }
  counts: { task_total: number; task_done: number; task_carry: number }
  tasks: ReportItem[]
  done_table: string
}> {
  return get('/reports/preview/stats', { period_start })
}

// ------------------------------------------------------------------ 编辑
export function updateReportContent(
  id: number,
  payload: {
    content_md: string
    base_edited_at?: string | null
    next_plan?: string
    pain_points?: string
    summary?: string
  },
): Promise<Report> {
  return put<Report>(`/reports/${id}/content`, payload)
}

export function resetReportContent(id: number): Promise<Report> {
  return post<Report>(`/reports/${id}/reset-content`)
}

export function fetchVersions(id: number): Promise<{ items: { version_no: number; save_type: string; summary?: string; created_at?: string; length: number }[] }> {
  return get(`/reports/${id}/versions`)
}

export function fetchVersion(id: number, versionNo: number): Promise<{ version_no: number; content_md: string; created_at?: string }> {
  return get(`/reports/${id}/versions/${versionNo}`)
}

export function restoreVersion(id: number, versionNo: number): Promise<Report> {
  return post<Report>(`/reports/${id}/versions/${versionNo}/restore`)
}

// ------------------------------------------------------------------ 复制（纯文本）
/** 复制（已保存版）：服务端转纯文本，**不含页脚/水印**。 */
export function fetchPlain(id: number): Promise<{ plain_text: string; plain_md: string; source: 'edited' | 'system' }> {
  return get(`/reports/${id}/plain`)
}

/** 复制（编辑中、未保存版）：把编辑器里的 Markdown 交给服务端转纯文本，**不落库**。 */
export function plainFromMd(content_md: string): Promise<{ plain_text: string; source: 'draft' }> {
  return post('/reports/plain', { content_md })
}

// ------------------------------------------------------------------ 批次进度
export function fetchJobs(params: { status?: string; page?: number; page_size?: number } = {}): Promise<PageResult<ReportJob>> {
  return get<PageResult<ReportJob>>('/reports/jobs', params)
}

export function fetchJob(id: number): Promise<ReportJob> {
  return get<ReportJob>(`/reports/jobs/${id}`)
}

export function retryJobFailed(id: number): Promise<{ ok: boolean; requeued: number }> {
  return post(`/reports/jobs/${id}/retry-failed`)
}

export function createJob(payload: { period_start?: string; user_ids?: number[]; force?: boolean }): Promise<{
  job_id?: number
  week_start?: string
  week_end?: string
  total?: number
  skipped?: boolean
  reason?: string
}> {
  return post('/reports/jobs', payload)
}

// ------------------------------------------------------------------ 调度信息（人人可读）
export function fetchSchedule(): Promise<ReportScheduleInfo> {
  return get<ReportScheduleInfo>('/reports/schedule')
}

// ------------------------------------------------------------------ 系统管理：周报模板
export function fetchTemplate(): Promise<ReportTemplate> {
  return get<ReportTemplate>('/system/report-template')
}

export function updateTemplate(payload: {
  body_md: string
  prompt_system: string
  prompt_user: string
  ai_enabled: boolean
  ai_temperature?: number | null
  ai_max_tokens?: number | null
}): Promise<ReportTemplate & { warnings?: { code: string; message: string }[] }> {
  return put('/system/report-template', payload)
}

export function previewTemplate(payload: { user_id?: number; period_start?: string } = {}): Promise<{
  rendered_md: string
  unknown_variables: string[]
  sections: ReportSection[]
  period: { start: string; end: string; label: string }
}> {
  return post('/system/report-template/preview', payload)
}

export function resetTemplate(): Promise<ReportTemplate> {
  return post('/system/report-template/reset')
}

export function fetchTemplateHistory(): Promise<{ items: { id: number; action: string; username?: string; before?: any; after?: any; created_at?: string }[] }> {
  return get('/system/report-template/history')
}

// ------------------------------------------------------------------ 系统管理：生成设置
export function fetchTemplateConfig(): Promise<ReportTemplateConfig> {
  return get<ReportTemplateConfig>('/system/report-template/config')
}

/** 只算不存：设置页「影响预览」用。 */
export function previewTemplateConfig(payload: Partial<ReportTemplateConfig>): Promise<SchedulePreview> {
  return post('/system/report-template/config/preview', payload)
}

export function updateTemplateConfig(payload: Partial<ReportTemplateConfig>): Promise<ReportTemplateConfig> {
  return put('/system/report-template/config', payload)
}

/** 导出（md / html / txt）。 */
export function exportReportUrl(id: number, format: 'md' | 'html' | 'txt' = 'md'): string {
  return `/api/v1/reports/${id}/export?format=${format}`
}

// ------------------------------------------------------------------ 二维码（按模块生成，扫码看纯文本）
export interface ReportQrcodeSection {
  /** 模块（章节）标题，如「本周完成工作」 */
  title: string
  /** 二维码承载的该模块纯文本（标题 + 正文，扫码直接看到的内容，不是链接） */
  text: string
  /** 纯文本 UTF-8 字节数 */
  bytes: number
  /** 二维码容量上限（字节） */
  capacity: number
  /** 内容超出容量上限时为 true（此时 svg 为空，可删减后重新生成） */
  over_capacity: boolean
  /** 内联 SVG 字符串（超容量时为空） */
  svg: string
}

export interface ReportQrcode {
  report_id: number
  title: string
  capacity: number
  sections: ReportQrcodeSection[]
}

/** 改内容后再生成的结果（单个模块） */
export interface ReportQrcodeItem {
  report_id: number
  title: string
  text: string
  bytes: number
  capacity: number
  svg: string
}

/** 「生成二维码」：按周报**模块（章节）**生成各模块纯文本二维码（扫码直接看纯文本）。 */
export function fetchReportQrcode(id: number): Promise<ReportQrcode> {
  return get<ReportQrcode>(`/reports/${id}/qrcode`)
}

/** 「改内容后再生成」：对编辑后的模块文本重新生成二维码（不修改周报正文）。 */
export function generateReportQrcode(id: number, payload: { text: string; title?: string }): Promise<ReportQrcodeItem> {
  return post<ReportQrcodeItem>(`/reports/${id}/qrcode`, payload)
}

export const DOW_OPTIONS = [
  { value: 0, label: '周一' },
  { value: 1, label: '周二' },
  { value: 2, label: '周三' },
  { value: 3, label: '周四' },
  { value: 4, label: '周五' },
  { value: 5, label: '周六' },
  { value: 6, label: '周日' },
]
