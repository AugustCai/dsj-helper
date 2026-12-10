/**
 * 任务分类（「任务模板」改造后的新形态，docs/22 §4.2 / §5）。
 *
 * 任务分类 = 登录即可读（建单下拉、`render` 都要用）；写操作由三个独立动作码控制：
 * `task_category:write` / `task_category:delete` / `task_category:ai_draft`
 * （权限点在**后端** `permission_def.py` 声明，管理员在「权限配置」页勾选，前端只判定不定义）。
 *
 * 约定：
 * - 分类有 `task_type`（`ops` 运维 / `project` 专项），**建单时选分类即决定任务类型**；
 * - 正文模板是简化版 Jinja2：`{{ var }}` 只能用 `{{ }}`，禁止 `{% %}`（docs/22 §3.4）；
 * - 系统变量 `title/today/reporter/due_date` 由后端渲染时自动带入，**不写进 `variables`**。
 */
import { del, get, patch, post, put } from './http'

export type TaskCategoryType = 'ops' | 'project'
export type TaskCategoryVarType = 'text' | 'date' | 'textarea'

/** 模板变量（≤5 个） */
export interface TaskCategoryVariable {
  /** 变量名：`^[a-z][a-z0-9_]{0,19}$`，且不能与系统变量重名 */
  name: string
  /** 中文名：显示在建单的填空控件上 */
  label: string
  type: TaskCategoryVarType
  required: boolean
  placeholder?: string | null
}

/** 分类（列表/详情同构；`task_count` 只有列表接口会给） */
export interface TaskCategory {
  id: number
  task_type: TaskCategoryType
  /** 自动生成的稳定编码（内置分类如 `ops_other`；自定义由后端按名称生成） */
  code: string
  name: string
  description?: string | null
  content_template?: string | null
  variables: TaskCategoryVariable[]
  /** 内置分类：来自 seed，可「恢复默认」且**不可删除** */
  is_system: boolean
  enabled: boolean
  sort: number
  /** 引用该分类的任务数（列表接口返回；>0 时不能删、不能改一级） */
  task_count?: number
}

export interface TaskCategoryListQuery {
  task_type?: TaskCategoryType | null
  /** 1 / true：包含已停用分类（维护页用；建单下拉只取启用项） */
  include_disabled?: boolean
}

/** `GET /task-categories/{id}/render` 出参：系统变量已填、业务变量留空的正文 */
export interface TaskCategoryRenderResult {
  content: string
  variables: TaskCategoryVariable[]
  /** 「运维任务 / 数据接入」 */
  path_label?: string
}

/** 列表页 KPI 条用的分类统计（`GET /task-categories/stats`） */
export interface TaskCategoryStat {
  category_id: number
  category_code: string
  /** 「运维任务 / 数据接入」 */
  category_path: string
  /** 后端若同时给二级名称，前端优先显示它（KPI 卡片短名更省宽度） */
  category_name?: string | null
  task_type: TaskCategoryType
  /** 停用分类照常统计（历史数据要能看见），前端灰显 */
  enabled: boolean
  total: number
  active: number
  closed: number
  overdue: number
}

export interface TaskCategoryStatsResult {
  items: TaskCategoryStat[]
  total: number
}

export interface TaskCategoryStatsQuery {
  task_type?: TaskCategoryType | null
  /** 逗号分隔或已拼好的字符串（与 `GET /tasks` 的 status 口径一致） */
  status?: string | null
  category_id?: number | null
  keyword?: string | null
  from?: string | null
  to?: string | null
}

/** `POST /task-categories/ai-draft` 出参（docs/22 §4.7）：结果**不自动保存**，灌进表单由用户确认 */
export interface TaskCategoryAiDraft {
  name_suggestion: string
  description: string
  content_template: string
  variables: TaskCategoryVariable[]
  /** AI 不可用 / 解析失败 → 走规则降级（界面顶部黄条提示） */
  degraded: boolean
  warnings?: string[]
  model?: string | null
}

/* ====================================================================== 查询（登录即可） */

/**
 * 任务分类列表。
 *
 * ⚠️ 后端 `GET /task-categories` 返回的是**分页外壳** `{items, total}`，
 * 不是裸数组。这里统一解包成数组，保证调用方拿到的永远是 `TaskCategory[]`
 * （历史上声明成 `Promise<TaskCategory[]>` 却直接返回分页对象，
 * 导致专项建单弹窗 `categories.value.filter is not a function` 整页白屏）。
 */
export function listTaskCategories(query: TaskCategoryListQuery = {}): Promise<TaskCategory[]> {
  const params: Record<string, unknown> = {}
  if (query.task_type) params.task_type = query.task_type
  if (query.include_disabled) params.include_disabled = 1
  return get<TaskCategory[] | { items?: TaskCategory[] }>('/task-categories', params).then((res) =>
    Array.isArray(res) ? res : (res?.items ?? []),
  )
}

export function getTaskCategory(id: number): Promise<TaskCategory> {
  return get<TaskCategory>(`/task-categories/${id}`)
}

/**
 * 按分类把正文模板渲染出来（系统变量已填、业务变量留空）。
 * 建单弹窗选分类后调用，返回的 `content` 直接铺进「问题描述」。
 */
export function renderTaskCategory(
  id: number,
  query: { title?: string | null; reporter_name?: string | null; due_at?: string | null } = {},
): Promise<TaskCategoryRenderResult> {
  const params: Record<string, unknown> = {}
  if (query.title) params.title = query.title
  if (query.reporter_name) params.reporter_name = query.reporter_name
  // 截止日期按**日期粒度**传（与建单表单一致，后端自己补 23:59）
  if (query.due_at) params.due_at = String(query.due_at).slice(0, 10)
  return get<TaskCategoryRenderResult>(`/task-categories/${id}/render`, params)
}

/** 分类统计（列表页 KPI 条；口径由后端算，前端只渲染） */
export function taskCategoryStats(query: TaskCategoryStatsQuery = {}): Promise<TaskCategoryStatsResult> {
  const params: Record<string, unknown> = {}
  for (const k of ['task_type', 'status', 'category_id', 'keyword', 'from', 'to'] as const) {
    const v = query[k]
    if (v !== undefined && v !== null && v !== '') params[k] = v
  }
  return get<TaskCategoryStatsResult>('/task-categories/stats', params)
}

/* ====================================================================== 写（task_category:write / delete） */

export interface TaskCategorySavePayload {
  task_type: TaskCategoryType
  name: string
  description?: string
  content_template: string
  variables: TaskCategoryVariable[]
}

export function createTaskCategory(payload: TaskCategorySavePayload): Promise<TaskCategory> {
  return post<TaskCategory>('/task-categories', payload)
}

/** 更新：内置分类只允许改 description / content_template / variables / enabled / sort（后端裁决） */
export function updateTaskCategory(id: number, payload: Partial<TaskCategorySavePayload>): Promise<TaskCategory> {
  return put<TaskCategory>(`/task-categories/${id}`, payload)
}

/** 局部更新：启用/停用、排序 */
export function patchTaskCategory(id: number, payload: { enabled?: boolean; sort?: number }): Promise<TaskCategory> {
  return patch<TaskCategory>(`/task-categories/${id}`, payload)
}

/** 内置分类恢复默认模板 */
export function resetTaskCategory(id: number): Promise<TaskCategory> {
  return post<TaskCategory>(`/task-categories/${id}/reset`)
}

/** 删除自定义分类；有任务引用 → 409 `CATEGORY_IN_USE`（内置 → 409） */
export function deleteTaskCategory(id: number): Promise<unknown> {
  return del(`/task-categories/${id}`)
}

/* ====================================================================== AI（task_category:ai_draft） */

export interface TaskCategoryAiDraftPayload {
  /** 一句话描述你想要的分类/模板 */
  brief: string
  task_type?: TaskCategoryType
  category_name?: string
  /** 传入则做「润色/精简」而不是从零生成 */
  current_template?: string
}

export function aiDraftTaskCategory(payload: TaskCategoryAiDraftPayload): Promise<TaskCategoryAiDraft> {
  return post<TaskCategoryAiDraft>('/task-categories/ai-draft', payload)
}

/* ====================================================================== 建单弹窗的 AI 起稿（task.list.create） */

export interface TaskAiDraft {
  title: string
  content: string
  degraded: boolean
}

/**
 * 一句话 → 标题 + 问题描述（按所选分类的模板写；不落库）。
 * 用户点了才调用，降级时返回 `degraded=true`，前端 toast 提示。
 */
export function aiDraftTask(payload: { brief: string; category_id?: number; task_type?: TaskCategoryType }): Promise<TaskAiDraft> {
  return post<TaskAiDraft>('/tasks/ai-draft', payload)
}

/* ====================================================================== 工具 */

/**
 * 「运维任务 / 数据接入」——分类路径标签。
 * 优先用后端给的 `category_path`（列表行 / 统计行都有），缺了就按名字拼。
 */
export function categoryPath(row: { category_path?: string | null; category_name?: string | null; category_name_path?: string | null; category_type?: string | null }): string {
  if (row.category_path) return row.category_path
  if (row.category_name_path) return row.category_name_path
  const name = row.category_name || ''
  const typeLabel = row.category_type === 'project' ? '专项任务' : row.category_type === 'ops' ? '运维任务' : ''
  if (!name) return ''
  return typeLabel ? `${typeLabel} / ${name}` : name
}

/**
 * 统计模板行数 / 字数（模板维护页预校验用）。
 * **与后端 `categories.template_stats` 完全同口径**：先 `rstrip("\n")` 再 `splitlines()`，空白模板算 0 行。
 * 否则前端按 `\n` 切、后端按 `splitlines()` 切，遇到 `\r\n` 或末尾空行时两边结论不一致，
 * 会出现「前端说超了、后端能存」或反之。
 */
export function templateStats(tpl?: string | null): { lines: number; chars: number } {
  const text = tpl || ''
  return {
    lines: text.trim() ? text.replace(/\n+$/, '').split(/\r?\n/).length : 0,
    chars: text.length,
  }
}

/** 从模板里抽出实际用到的业务变量名（`{{ name }}`，排除系统变量） */
export function usedVarsInTemplate(tpl?: string | null, systemVars: string[] = []): string[] {
  const out = new Set<string>()
  const re = /\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}/g
  let m: RegExpExecArray | null
  const text = tpl || ''
  while ((m = re.exec(text))) {
    if (!systemVars.includes(m[1])) out.add(m[1])
  }
  return [...out]
}
