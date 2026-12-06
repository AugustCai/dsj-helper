/**
 * 运维日历 / 请假 / 值班 / 通讯录 / 预警事件 / 试运行模式 / 导入 的类型化封装。
 *
 * 类型严格对齐后端实际返回（以代码为准，不是文档）：
 * - `backend/app/modules/ops/calendar_service.py`（month_view / day_detail / year_status）
 * - `backend/app/modules/ops/leave_service.py`（serialize / pending_count / lay_out_periods）
 * - `backend/app/modules/ops/duty_service.py`（list_shifts / create_shifts / fill_shifts）
 * - `backend/app/modules/ops/directory_service.py`（directory / on_duty_panel / owner_snapshot）
 * - `backend/app/modules/alert/batch.py` + `alert/event_router.py`（事件折叠 + 试运行模式）
 *
 * 约定：所有列表接口后端都返回 `{items,total,page,page_size,pages}`（`PageResult`）；
 * 日历月视图/某日详情是**裸 dict**（不是分页结构）。
 */
import { del, download, get, post, put } from './http'

// ================================================================== 通用
export type CalendarKind = 'holiday' | 'workday' | 'maintenance' | 'month_end' | 'custom'
export type CalendarEffect = 'skip' | 'degrade' | 'none'
export type LeavePeriod = 'am' | 'pm' | 'full'
export type LeaveStatus = 'pending' | 'approved' | 'rejected' | 'cancelled'
export type LeaveType = 'annual' | 'sick' | 'personal' | 'compensatory' | 'business' | 'training' | 'other'
export type DutyWarningLevel = 'warning' | 'hint'

export const CALENDAR_KINDS: { value: CalendarKind; label: string }[] = [
  { value: 'holiday', label: '法定节假日' },
  { value: 'workday', label: '调休补班' },
  { value: 'maintenance', label: '计划维护' },
  { value: 'month_end', label: '月结日' },
  { value: 'custom', label: '特殊安排' },
]

export const CALENDAR_EFFECTS: { value: CalendarEffect; label: string; desc: string }[] = [
  { value: 'skip', label: '不判定（skip）', desc: '假期内不判定、不通知，只采集' },
  { value: 'degrade', label: '降级（degrade）', desc: '照常判定但降级为 P3，只发站内信' },
  { value: 'none', label: '不受影响（none）', desc: '完全按平时口径判定' },
]

export const LEAVE_PERIODS: { value: LeavePeriod; label: string }[] = [
  { value: 'am', label: '上午' },
  { value: 'pm', label: '下午' },
  { value: 'full', label: '整天' },
]

export const LEAVE_TYPES: { value: LeaveType; label: string }[] = [
  { value: 'annual', label: '年假' },
  { value: 'sick', label: '病假' },
  { value: 'personal', label: '事假' },
  { value: 'compensatory', label: '调休' },
  { value: 'business', label: '出差' },
  { value: 'training', label: '培训' },
  { value: 'other', label: '其他' },
]

export const LEAVE_STATUSES: { value: LeaveStatus; label: string; type: string }[] = [
  { value: 'pending', label: '待审核', type: 'warning' },
  { value: 'approved', label: '已通过', type: 'success' },
  { value: 'rejected', label: '已驳回', type: 'danger' },
  { value: 'cancelled', label: '已撤回', type: 'info' },
]

export function kindLabel(kind?: string | null): string {
  return CALENDAR_KINDS.find((k) => k.value === kind)?.label || kind || '-'
}

export function periodLabel(period?: string | null): string {
  return LEAVE_PERIODS.find((p) => p.value === period)?.label || period || '-'
}

export function leaveTypeLabel(type?: string | null): string {
  return LEAVE_TYPES.find((t) => t.value === type)?.label || type || '-'
}

export function leaveStatusLabel(status?: string | null): string {
  return LEAVE_STATUSES.find((s) => s.value === status)?.label || status || '-'
}

/** 四层通知链的层名（与后端 `directory_service.LAYER_LABELS` 一致） */
export const NOTIFY_LAYER_LABELS: Record<string, string> = {
  resource_owner: '资源负责人',
  category_a: '分类 A 角',
  category_b: '分类 B 角',
  on_duty: '当天值班人',
  leader_admin: '组长 / 管理员（兜底）',
}

export function layerLabel(layer?: string | null): string {
  return NOTIFY_LAYER_LABELS[layer || ''] || layer || '-'
}

// ================================================================== 日历
/** 日历条目（`calendar_service.entry_snapshot` / `CalendarEntry.as_dict`） */
export interface CalendarEntry {
  id: number
  name: string
  kind: string
  kind_label?: string
  start_date: string
  end_date: string
  year: number
  effect: string
  severity_override?: string | null
  threshold_factor?: number | null
  remark?: string | null
  source?: string
  enabled?: boolean
  days?: number
}

/** 当天命中的节日（内置算法；`type` 区分阳历/农历，**永远不会出现节气**） */
export interface Festival {
  name: string
  type: 'solar' | 'lunar' | string
}

/** 某日休假（按天展开的粒度，用于画上半/下半/全斜纹） */
export interface DayLeave {
  id: number
  user_id: number
  name?: string | null
  type: string
  type_label?: string
  period: LeavePeriod
  period_label?: string
  start_date: string
  end_date: string
  status: string
}

export interface DayDuty {
  id: number
  user_id: number
  name?: string | null
  note?: string | null
}

export interface DayConflict {
  date: string
  type: string
  severity: 'error' | 'warning' | string
  msg: string
}

/** 日历月视图里的单日（`calendar_service._day_payload`） */
export interface CalendarDay {
  date: string
  weekday: number
  weekday_label: string
  is_weekend: boolean
  lunar?: string | null
  lunar_day?: string | null
  lunar_month?: string | null
  lunar_is_leap?: boolean
  festivals: Festival[]
  entries: CalendarEntry[]
  entry: CalendarEntry | null
  kind: string | null
  effect: string
  threshold_factor: number
  leaves: DayLeave[]
  duties: DayDuty[]
  is_holiday: boolean
  is_workday_override: boolean
  is_maintenance: boolean
  is_month_end: boolean
}

export interface YearStatus {
  year: number
  holiday_count: number
  workday_count: number
  holiday_days: number
  workday_days: number
  complete: boolean
  missing_reasons: string[]
  has_spring_festival: boolean
  sources: string[]
  reminder: {
    next_year: number | null
    next_year_complete: boolean
    need_remind: boolean
  }
}

export interface CalendarMonth {
  year: number
  month: number | null
  range: { from: string; to: string }
  days: CalendarDay[]
  entries: CalendarEntry[]
  conflicts: DayConflict[]
  year_status: YearStatus
}

/** 分类 A/B 角 + 手机号（日历右侧面板用，`calendar_service.category_owners_with_contact`） */
export interface CategoryOwnerContact {
  category_id: number
  category_name?: string | null
  A: OwnerPerson | null
  B: OwnerPerson | null
}

export interface OwnerPerson {
  user_id: number
  name?: string | null
  phone?: string | null
}

/** 某日详情（`calendar_service.day_detail`）= 单日 + 冲突 + 分类 A/B 角 */
export interface CalendarDayDetail extends CalendarDay {
  conflicts: DayConflict[]
  category_owners: CategoryOwnerContact[]
}

export interface CalendarEntryPayload {
  name: string
  kind: CalendarKind | string
  start_date: string
  end_date: string
  effect?: CalendarEffect | string | null
  severity_override?: string | null
  threshold_factor?: number | null
  remark?: string | null
  enabled?: boolean
}

/** 月视图；`month` 不传则返回全年（`days` 会是 366 条，日历页只取当月用） */
export const getCalendar = (year: number, month?: number) =>
  get<CalendarMonth>('/calendar', month ? { year, month } : { year })

export const getCalendarDay = (date: string) => get<CalendarDayDetail>(`/calendar/days/${date}`)

export const getYearStatus = (year: number) => get<YearStatus>('/calendar/year-status', { year })

/** 条目列表（维护节假日页用；`kind` 可重复传） */
export const listCalendarEntries = (year: number, kinds?: string[], includeDisabled = false) =>
  get<{ items: CalendarEntry[]; total: number }>('/calendar/entries', {
    year,
    kind: kinds && kinds.length ? kinds.join(',') : undefined,
    include_disabled: includeDisabled || undefined,
  })

export const createCalendarEntry = (data: CalendarEntryPayload) => post<CalendarEntry>('/calendar', data)

export const updateCalendarEntry = (id: number, data: Partial<CalendarEntryPayload>) =>
  put<CalendarEntry>(`/calendar/${id}`, data)

export const deleteCalendarEntry = (id: number) => del<{ ok: boolean; id: number }>(`/calendar/${id}`)

/** 导出某年日历 CSV（带 UTF-8 BOM，Excel 直接打开不乱码） */
export const exportCalendar = (year: number) => download('/calendar/export', { year }, `calendar-${year}.csv`)

/** 下载节假日导入模板 CSV */
export const downloadHolidayTemplate = () =>
  download('/calendar/import/template', undefined, 'holiday-import-template.csv')

// ================================================================== 请假
/** 逐日粒度（`leave_service.lay_out_periods`；`is_boundary=false` 即中间日期，一律整天） */
export interface LeaveDaily {
  date: string
  period: LeavePeriod
  period_label: string
  is_boundary: boolean
}

export interface LeaveItem {
  id: number
  user_id: number
  user_name?: string | null
  phone?: string | null
  org_id?: number | null
  leave_type: string
  leave_type_label?: string
  start_date: string
  start_period: LeavePeriod
  end_date: string
  end_period: LeavePeriod
  period_label?: string
  days?: number
  span_text?: string
  reason?: string | null
  emergency_contact?: string | null
  status: LeaveStatus | string
  status_label?: string
  approver_id?: number | null
  approver_name?: string | null
  /** 当前"该谁审核"：组长 id；`null` 表示需管理员审核 */
  pending_approver_id?: number | null
  pending_approver_name?: string | null
  needs_admin?: boolean
  approved_at?: string | null
  reject_reason?: string | null
  created_at?: string | null
  updated_at?: string | null
  /** 仅详情/创建接口返回 */
  daily?: LeaveDaily[]
}

export interface LeaveListParams {
  status?: string
  user_id?: number
  from?: string
  to?: string
  pending_for_me?: boolean
  page?: number
  page_size?: number
  sort?: string
}

export interface LeaveCreatePayload {
  leave_type: LeaveType | string
  start_date: string
  start_period: LeavePeriod
  end_date: string
  end_period: LeavePeriod
  reason?: string | null
  emergency_contact?: string | null
}

/** 顶栏角标：`to_approve` 待我审 / `pending_any` 全部待审 / `my_pending` 我提交的待审 */
export interface LeavePendingCount {
  to_approve: number
  pending_any: number
  my_pending: number
}

export const listLeaves = (params?: LeaveListParams) => get('/leaves', params as Record<string, unknown> | undefined)

export const getLeave = (id: number) => get<LeaveItem>(`/leaves/${id}`)

export const createLeave = (data: LeaveCreatePayload) => post<LeaveItem>('/leaves', data)

export const approveLeave = (id: number, comment?: string) =>
  post<LeaveItem>(`/leaves/${id}/approve`, comment ? { comment } : {})

/** 驳回：**理由必填**（后端校验 `驳回必须填写理由`） */
export const rejectLeave = (id: number, reason: string) => post<LeaveItem>(`/leaves/${id}/reject`, { reason })

export const cancelLeave = (id: number) => post<LeaveItem>(`/leaves/${id}/cancel`)

export const getLeavePendingCount = () => get<LeavePendingCount>('/leaves/pending-count')

// ================================================================== 值班
export interface DutyShift {
  id: number
  duty_date: string
  user_id: number
  user_name?: string | null
  phone?: string | null
  org_id?: number | null
  note?: string | null
  created_by?: number | null
  created_at?: string | null
  updated_at?: string | null
}

/** 休假冲突提示：`warning` 标红 / `hint` 黄点（docs/17 §5.1） */
export interface DutyWarning {
  date: string
  user_id: number
  user_name?: string | null
  level: DutyWarningLevel | string
  type?: string
  message: string
}

export interface DutyListResult {
  items: DutyShift[]
  /** `{"2026-03-07": [shift, ...]}` */
  by_date: Record<string, DutyShift[]>
  total: number
  from: string
  to: string
  warnings: DutyWarning[]
}

/** 值班（整天，无班次；可多人同日） */
export interface DutyCreatePayload {
  dates: string[]
  user_ids: number[]
  note?: string | null
}

export interface DutyCreateResult {
  created: number
  items: DutyShift[]
  warnings: DutyWarning[]
  has_warning: boolean
  has_hint: boolean
}

/** 批量填充：按星期 + 每 `interval` 周在 `user_ids` 之间交替 */
export interface DutyFillPayload {
  from: string
  to: string
  /** ISO 星期 1=周一 … 7=周日 */
  weekdays: number[]
  user_ids: number[]
  /** 每 N 周交替（1 = 每周都换人） */
  interval: number
  note?: string | null
  skip_conflicts?: boolean
}

export interface DutyFillResult {
  created: number
  skipped: number
  dates: string[]
  items: { duty_date: string; user_id: number; user_name?: string | null }[]
  warnings: DutyWarning[]
  has_warning: boolean
  has_hint: boolean
}

export interface DutyUpdateResult {
  item: DutyShift
  warnings: DutyWarning[]
}

export const listDutyShifts = (params: { from?: string; to?: string; user_id?: number }) =>
  get<DutyListResult>('/duty-shifts', params as Record<string, unknown>)

export const createDutyShifts = (data: DutyCreatePayload) => post<DutyCreateResult>('/duty-shifts', data)

export const fillDutyShifts = (data: DutyFillPayload) => post<DutyFillResult>('/duty-shifts/fill', data)

export const updateDutyShift = (id: number, data: Partial<Pick<DutyShift, 'duty_date' | 'user_id' | 'note'>>) =>
  put<DutyUpdateResult>(`/duty-shifts/${id}`, data)

export const deleteDutyShift = (id: number) => del<{ ok: boolean; id: number }>(`/duty-shifts/${id}`)

// ================================================================== 通讯录 + 分类 A/B 角
export interface CategoryRoleRef {
  category_id: number
  category_name?: string | null
  role: 'A' | 'B' | string
}

/** 通讯录条目（`directory_service._directory_item`；**禁用账号后端已过滤**） */
export interface DirectoryEntry {
  user_id: number
  display_name: string
  phone?: string | null
  org_id?: number | null
  org_name?: string | null
  on_leave: boolean
  leave_period?: LeavePeriod | null
  leave_period_label?: string | null
  on_duty: boolean
  category_roles: CategoryRoleRef[]
}

export interface DirectoryParams {
  keyword?: string
  org_id?: number
  on_duty?: boolean
  on_leave?: boolean
  page?: number
  page_size?: number
  sort?: string
}

/** 某日面板（`directory_service.on_duty_panel`） */
export interface OnDutyPanel {
  date: string
  on_duty: { user_id: number; name?: string | null; phone?: string | null; shift_id?: number | null; note?: string | null }[]
  on_leave: {
    user_id: number
    name?: string | null
    phone?: string | null
    org_name?: string | null
    period: LeavePeriod
    period_label: string
  }[]
  conflicts: { date: string; user_id: number; level: string; type: string; message: string }[]
}

/** 分类 A/B 角（`directory_service.owner_snapshot`） */
export interface CategoryOwnerSnapshot {
  category_id: number
  category_name?: string | null
  a: (OwnerPerson & { role?: string; enabled?: boolean; on_leave?: boolean }) | null
  b: (OwnerPerson & { role?: string; enabled?: boolean; on_leave?: boolean }) | null
  complete: boolean
  issue?: string | null
}

export const listDirectory = (params?: DirectoryParams) =>
  get('/directory', params as Record<string, unknown> | undefined)

export const getOnDutyPanel = (date?: string) => get<OnDutyPanel>('/directory/on-duty', date ? { date } : undefined)

/** 全部分类的 A/B 角（管理表格） */
export const listCategoryOwners = (onlyIncomplete = false) =>
  get<{ items: CategoryOwnerSnapshot[]; total: number; incomplete: number }>('/categories/owners', {
    only_incomplete: onlyIncomplete || undefined,
  })

export const getCategoryOwners = (categoryId: number) =>
  get<CategoryOwnerSnapshot>(`/categories/${categoryId}/owners`)

/** 设置 A/B 角：两人必填、不能同一人、账号均启用（否则 422 `CATEGORY_OWNER_INVALID`） */
export const setCategoryOwners = (categoryId: number, aUserId: number, bUserId: number) =>
  put<CategoryOwnerSnapshot>(`/categories/${categoryId}/owners`, { a_user_id: aUserId, b_user_id: bUserId })

// ================================================================== 预警事件（折叠视图）
/** 事件（批次）= 通知的单位；其下挂多条单资源预警 */
export interface AlertEventBatch {
  id: number
  batch_no: string
  ds_id?: number | null
  ds_name?: string | null
  category: string
  category_label?: string
  window_key?: string
  title: string
  severity: string
  status: string
  alert_count: number
  open_count: number
  notified_at?: string | null
  notified?: boolean
  p1_notified_at?: string | null
  first_fired_at?: string | null
  last_fired_at?: string | null
  assignee_id?: number | null
  acknowledged_at?: string | null
  acknowledged_by?: number | null
  resolved_at?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export interface AlertEventListParams {
  page?: number
  page_size?: number
  sort?: string
  status?: string
  category?: string
  severity?: string
  ds_id?: number
  from?: string
  to?: string
  days?: number
}

/** 事件详情 = 批次 + 子预警分页（`alert/event_router.get_alert_event_detail`） */
export interface AlertEventDetail extends AlertEventBatch {
  alerts: AlertChild[]
  children: AlertChild[]
  total: number
  page: number
  page_size: number
  pages: number
}

/** 子预警（`alert.service.alert_dict`） */
export interface AlertChild {
  id: number
  alert_no: string
  resource_id: number
  resource_name?: string | null
  ds_name?: string | null
  category: string
  sub_type?: string | null
  severity: string
  title: string
  message?: string | null
  status: string
  first_fired_at?: string | null
  last_fired_at?: string | null
  fire_count?: number
  assignee_id?: number | null
  assignee_name?: string | null
  task_id?: number | null
  metric?: Record<string, unknown>
  notify_targets?: string[] | null
}

export interface NotifyTarget {
  user_id: number
  name: string
  layer: string
  layer_label?: string
  reason: string
  phone?: string | null
}

/** `/alerts/{id}/notify-targets`：通知给谁 + 命中哪层 + 为什么 */
export interface NotifyTargetsResult {
  alert_id: number
  batch_id?: number | null
  batched?: boolean
  notify_targets: NotifyTarget[]
  /** 逐人判定说明（"张三 → 休假中" / "李四 → 命中 category_a"） */
  chain: string[]
}

export interface EventAckResult {
  id: number
  status: string
  message: string
  affected: number
}

export const listAlertEvents = (params?: AlertEventListParams) =>
  get('/alert-events', params as Record<string, unknown> | undefined)

export const getAlertEvent = (id: number, page = 1, pageSize = 50) =>
  get<AlertEventDetail>(`/alert-events/${id}`, { page, page_size: pageSize })

export const ackAlertEvent = (id: number, note?: string) =>
  post<EventAckResult>(`/alert-events/${id}/ack`, note ? { note } : {})

export const resolveAlertEvent = (id: number, resolution: string) =>
  post<EventAckResult>(`/alert-events/${id}/resolve`, { resolution })

export const alertEventToTask = (id: number, payload: Record<string, unknown> = {}) =>
  post<{ task_id: number; task_no?: string | null }>(`/alert-events/${id}/to-task`, payload)

export const getAlertNotifyTargets = (alertId: number) =>
  get<NotifyTargetsResult>(`/alerts/${alertId}/notify-targets`)

// ================================================================== 试运行模式
export interface TrialScope {
  all: boolean
  ds_ids: number[]
  category_ids: number[]
}

/** 试运行模式：`enabled=true` 时预警照常记录但**全渠道静默**（顶栏黄色横幅） */
export interface TrialMode {
  enabled: boolean
  scope: TrialScope
  started_at?: string | null
  scope_labels?: Record<string, string>
}

export const getTrialMode = () => get<TrialMode>('/system/trial-mode')

export const setTrialMode = (enabled: boolean, scope?: TrialScope) =>
  put<TrialMode>('/system/trial-mode', scope ? { enabled, scope } : { enabled })

// ================================================================== 异步导入
export type ImportStatus = 'queued' | 'running' | 'success' | 'partial' | 'failed' | 'cancelled' | string

export interface ImportJob {
  id: number
  biz_type?: string
  file_name?: string
  file_size?: number
  status: ImportStatus
  total_rows?: number
  processed_rows?: number
  success_rows?: number
  failed_rows?: number
  error?: string | null
  created_at?: string | null
  finished_at?: string | null
}

export interface ImportJobCreated {
  import_job_id: number
  id: number
  status: ImportStatus
  file_name?: string
  file_size?: number
  message?: string
}

export const listImports = (params?: { biz_type?: string; status?: string; page?: number; page_size?: number }) =>
  get('/imports', params as Record<string, unknown> | undefined)

export const getImport = (id: number) => get<ImportJob>(`/imports/${id}`)

export const cancelImport = (id: number) => post<ImportJob>(`/imports/${id}/cancel`)
