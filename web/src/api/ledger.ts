/**
 * 台账平台化：**按 code 拼路径**的类型化封装（docs/23a §5.1、§4.2）。
 *
 * 设计要点（改这个文件前必读）：
 *
 * 1. **前端不认识任何一张具体台账**。所有列/类型/校验/选项/上限都来自
 *    `GET /ledger/meta/{code}`（返回 `LedgerMeta`），这里只负责"按 code 拼路径"。
 *    因此新增台账**不改这个文件**，只加一行路由（docs/23a §13.3）。
 * 2. 路径前缀统一取 `meta.base_path`（如 `/ledger/delivery`），**不在前端拼台账名**：
 *    `spec.route_path` 是后端权威，前端猜 `/ledger/{code去前缀}` 迟早对不上。
 * 3. 导出/模板/失败明细都走 `api/http.ts` 的 `download()`（带 Authorization 的 blob 下载）。
 * 4. 导入是**异步**的：`POST {base}/import` 返回 202 `{import_job_id}`，进度与失败明细走
 *    `/imports/{id}`、`/imports/{id}/errors`（importer 模块，与资源台账同一条通道）。
 *
 * 后端契约见 `backend/app/modules/ledger/router_base.py`（12 个接口）与
 * `backend/app/modules/ledger/spec.py::LedgerSpec.meta()`（meta 字段命名）。
 */
import { del, download, get, post, put, upload, type PageResult } from './http'

/* ====================================================================== meta 类型 */
/** 可编辑字段类型（docs/23a §13.4 **只允许这 7 种**）。 */
export type LedgerFieldKind = 'str' | 'int' | 'date' | 'datetime' | 'choice' | 'bool' | 'text'
/** 派生列（只读展示/导出用，库里没有这一列，**不参与表单**）。 */
export type LedgerDerivedKind = 'link' | 'multilink'
export type LedgerAnyKind = LedgerFieldKind | LedgerDerivedKind

/** 时间类列（列表值要取 `{key}_on` 业务自然日，见 `fieldText()`）。 */
export const TIME_KINDS: readonly string[] = ['date', 'datetime']
/** 派生列（只读展示，不进表单）。 */
export const DERIVED_KINDS: readonly string[] = ['link', 'multilink']

export function isDerived(kind?: string | null): boolean {
  return !!kind && DERIVED_KINDS.includes(kind)
}

export function isTimeKind(kind?: string | null): boolean {
  return !!kind && TIME_KINDS.includes(kind)
}

/** `choice` 的选项：码值只用于入库，界面一律显示中文（AGENTS.md §4.0 F1）。 */
export interface LedgerChoice {
  value: string
  label: string
}

/**
 * 单个字段的渲染元数据 —— **前端所有列/表单/筛选控件都由它派生**。
 * 字段名与后端 `spec.field_meta()` 一一对应（驼峰）。
 */
export interface LedgerFieldMeta {
  key: string
  /** 中文表头（导入模板 / 导出 / 前端列名**同源**） */
  label: string
  kind: LedgerAnyKind
  required: boolean
  /** 仅 str/text 有效 */
  maxLen?: number | null
  /** 仅 str/text 有效；后端已 `re.compile` 校验过 */
  pattern?: string | null
  /** 是否出现在筛选条 */
  filterable: boolean
  /** 是否可按该列排序（`?sort=-key`） */
  sortable: boolean
  /** 是否进 keyword 模糊匹配 */
  searchable: boolean
  importable: boolean
  exportable: boolean
  /** 只读展示列（如 Id / 创建时间 / 更新时间）：展示/导出/排序/筛选可用，**不进表单与写请求** */
  readonly?: boolean
  /** 导出是否强制文本化（防 Excel 把 `12-3` 转成日期） */
  textExport: boolean
  /** F1 术语自解释文案；`choice` 必填，其余可选 */
  hint: string
  /** 新建时的默认值（码值/布尔/数字） */
  default?: unknown
  /** 审计时是否脱敏（只用于展示提示，不影响编辑） */
  redacted: boolean
  /** 仅 int */
  min?: number | null
  /** 仅 int */
  max?: number | null
  /** 仅 choice */
  choices?: LedgerChoice[]
}

/** 任务挂接声明（`null` = 该台账不支持挂任务，此时不渲染任何挂接 UI）。 */
export interface LedgerTaskLinkMeta {
  /** 单条台账最多挂几个任务（每张台账自己的配置，不是全局常量） */
  limit: number
  categoryCode: string
  /** 分类中文名（可能为 null：分类改过名/查不到时后端只给 code） */
  categoryName: string | null
  /** 额外要求的任务类型（如 `ops`） */
  taskType?: string | null
}

/** 台账的五个操作权限码（由 spec 生成，如 `ledger_delivery:write`）。 */
export interface LedgerPermissions {
  read: string
  write: string
  delete: string
  import: string
  export: string
}

/**
 * `GET /ledger/meta/{code}` 出参（docs/23a §5.2）。
 *
 * `fields` 的顺序 = **列顺序 = 导出列顺序 = 导入模板列顺序**（三处同源），前端不要重排。
 */
export interface LedgerMeta {
  code: string
  title: string
  /** 接口前缀，如 `/ledger/delivery`（拼路径只用它，不猜台账名） */
  base_path: string
  icon?: string
  /** 菜单分组 key（默认 `menu.ledger`） */
  menuGroup?: string
  sort?: number
  /** 默认排序，`-` 前缀降序（如 `-delivered_at`） */
  defaultSort: string
  /** 页面码，须与前端路由 `meta.page_key` 一致（如 `ledger.delivery`） */
  pageKey: string
  fields: LedgerFieldMeta[]
  taskLink: LedgerTaskLinkMeta | null
  permissions: LedgerPermissions
}

/** `GET /ledger/specs` 的一行（台账目录，菜单兜底用）。 */
export interface LedgerSpecBrief {
  code: string
  title: string
  base_path: string
  page_key: string
  icon?: string
  menu_group?: string
  sort?: number
  has_task_link: boolean
}

/* ====================================================================== 行类型 */
/** 挂接任务的摘要（列表行的 `tasks[]`，来自 `task_link.links_of()`）。 */
export interface LedgerLinkedTask {
  id: number
  task_no?: string | null
  title?: string | null
  status?: string | null
  category_code?: string | null
  category_name?: string | null
  /** 分类仍符合挂接条件（被改过分类 → false，界面黄色提示） */
  is_delivery?: boolean
  /** 任务已被删除（挂接还在，界面灰显"已删除"） */
  deleted?: boolean
}

/**
 * 列表行 / 详情。
 *
 * 除 `id` 与审计列外的所有键都来自 meta：`{key}` 是原始值，
 * 另有两类**后端算好的展示值**（前端**绝不做时区换算**）：
 * - `{key}_on`：时间列的业务自然日字符串 `YYYY-MM-DD`；
 * - `{key}_label`：choice 列的中文。
 */
export interface LedgerRow extends Record<string, unknown> {
  id: number
  created_at?: string | null
  created_by?: number | null
  created_by_name?: string | null
  updated_at?: string | null
  updated_by?: number | null
  updated_by_name?: string | null
  /** 仅 taskLink 台账 */
  tasks?: LedgerLinkedTask[]
  task_count?: number
  task_dead_count?: number
}

export type LedgerPage = PageResult<LedgerRow>

/**
 * 列表/导出共用的查询参数。
 *
 * 后端只认 spec 声明过的字段（其它参数静默忽略），命名规则：
 * - 时间列：`{key}_from` / `{key}_to`（**闭区间，按业务自然日**）；
 * - 整数列：`{key}_min` / `{key}_max`；
 * - choice/bool/str：`{key}`（等值）；`text` 不走筛选（用 keyword）；
 * - `keyword`：对 `searchable` 列做 OR 模糊；
 * - `sort`：白名单列，`-` 前缀降序。
 */
export type LedgerQuery = Record<string, string | number | boolean | undefined | null>

/** 新建/编辑的请求体（键来自 meta.fields，`task_ids` 仅 taskLink 台账）。 */
export type LedgerPayload = Record<string, unknown> & { task_ids?: number[] | null }

/* ====================================================================== 工具 */
/** 拼台账接口路径：`/ledger/delivery` + `/export`。 */
function basePath(meta: Pick<LedgerMeta, 'base_path'>, suffix = ''): string {
  const base = (meta.base_path || '').replace(/\/+$/, '')
  if (!suffix) return base
  return `${base}/${String(suffix).replace(/^\/+/, '')}`
}

/** 去掉空串/undefined/null 的查询参数（空筛选不能变成 `field=` 打到后端）。 */
function cleanParams(params?: LedgerQuery): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(params || {})) {
    if (v === undefined || v === null || v === '') continue
    out[k] = v
  }
  return out
}

/* ====================================================================== ① meta / 目录 */
/**
 * 渲染元数据。
 *
 * ⚠️ 失败时**必须由页面显式兜底并亮红色横幅**（对齐 `stores/menu.ts` 的 `FALLBACK_NAV`），
 * 所以这里**不加 silent**：`http.ts` 会 toast 一次，页面再展示常驻横幅。
 */
export function getMeta(code: string): Promise<LedgerMeta> {
  return get<LedgerMeta>(`/ledger/meta/${encodeURIComponent(code)}`)
}

/** 台账目录（只含当前用户有权限的台账；菜单兜底/调试用）。 */
export function specs(): Promise<{ items: LedgerSpecBrief[]; total: number }> {
  return get<{ items: LedgerSpecBrief[]; total: number }>('/ledger/specs', undefined, true)
}

/* ====================================================================== ② CRUD */
export function list(meta: Pick<LedgerMeta, 'base_path'>, query: LedgerQuery = {}): Promise<LedgerPage> {
  return get<LedgerPage>(basePath(meta), cleanParams(query))
}

/** 单行详情（**返回结构与列表行同构**，含 `{key}_on` / `{key}_label` / `tasks`）。 */
export function getDetail(meta: Pick<LedgerMeta, 'base_path'>, id: number): Promise<LedgerRow> {
  return get<LedgerRow>(basePath(meta, `/${id}`))
}

/** 新建：`task_ids` 传了就建关联（仅 taskLink 台账）。 */
export function create(meta: Pick<LedgerMeta, 'base_path'>, payload: LedgerPayload): Promise<LedgerRow> {
  return post<LedgerRow>(basePath(meta), payload)
}

/** 更新：`task_ids` **传了就整体替换**关联，不传则保持原关联不动。 */
export function update(meta: Pick<LedgerMeta, 'base_path'>, id: number, payload: LedgerPayload): Promise<LedgerRow> {
  return put<LedgerRow>(basePath(meta, `/${id}`), payload)
}

/** 真删（后端同时清关联行并写审计）。 */
export function remove(meta: Pick<LedgerMeta, 'base_path'>, id: number): Promise<{ ok: boolean; id: number }> {
  return del<{ ok: boolean; id: number }>(basePath(meta, `/${id}`))
}

/* ====================================================================== ③ 任务挂接（仅 taskLink 台账） */
/** `GET {base}/task-options`：**符合挂接条件且可见**的任务候选池（一页 ≤50）。 */
export interface LedgerTaskOption {
  id: number
  task_no?: string | null
  title?: string | null
  status?: string | null
  created_at?: string | null
}

export function taskOptions(
  meta: Pick<LedgerMeta, 'base_path'>,
  query: { keyword?: string; page?: number; page_size?: number } = {},
): Promise<PageResult<LedgerTaskOption> & { total_is_estimate?: boolean }> {
  return get<PageResult<LedgerTaskOption> & { total_is_estimate?: boolean }>(
    basePath(meta, 'task-options'),
    cleanParams({ keyword: query.keyword, page: query.page, page_size: query.page_size }),
    true,
  )
}

/** `POST {base}/{id}/tasks`：**追加**挂接（已挂的进 `skipped`，不可见的进 `failed_items`）。 */
export function addTasks(
  meta: Pick<LedgerMeta, 'base_path'>,
  id: number,
  taskIds: number[],
): Promise<{ succeeded: number[]; failed_items: { task_id: number; code: string; message: string }[]; skipped: number[]; task_ids: number[]; tasks: LedgerLinkedTask[] }> {
  return post(basePath(meta, `/${id}/tasks`), { task_ids: taskIds })
}

/** `DELETE {base}/{id}/tasks/{task_id}`：解除单个挂接（返回最新 `tasks`）。 */
export function removeTask(
  meta: Pick<LedgerMeta, 'base_path'>,
  id: number,
  taskId: number,
): Promise<{ ok: boolean; tasks: LedgerLinkedTask[] }> {
  return del<{ ok: boolean; tasks: LedgerLinkedTask[] }>(basePath(meta, `/${id}/tasks/${taskId}`))
}

/** 批量挂接的结果（**逐条独立**：单条失败不影响其它条）。 */
export interface LedgerBulkLinkResult {
  succeeded: number[]
  failed_items: { id: number; code: string; message: string }[]
}

/**
 * `POST {base}/bulk-link`：把勾选的台账批量挂到同一个任务上。
 *
 * ⚠️ `match_by_title` 后端**尚未实现**（会返回 501 `BULK_LINK_UNSUPPORTED`），
 * 前端只提供 `task_id` 一种入口，不要放开按标题匹配。
 */
export function bulkLink(
  meta: Pick<LedgerMeta, 'base_path'>,
  ids: number[],
  taskId: number,
): Promise<LedgerBulkLinkResult> {
  return post<LedgerBulkLinkResult>(basePath(meta, 'bulk-link'), { ids, task_id: taskId })
}

/* ====================================================================== ④ 导入 / 导出 / 模板 */
/** 导入提交结果（HTTP 202）：进度要轮询 `GET /imports/{import_job_id}`。 */
export interface LedgerImportCreated {
  import_job_id: number
  id: number
  status: string
  file_name?: string
  file_size?: number
  message?: string
}

/** 异步导入任务进度（`importer.service.serialize()`）。 */
export interface ImportJobProgress {
  id: number
  biz_type?: string
  file_name?: string
  file_size?: number
  status: string
  total_rows?: number
  processed_rows?: number
  success_rows?: number
  failed_rows?: number
  /** 0~1 */
  progress?: number
  error_msg?: string | null
  has_errors?: boolean
  result_download_url?: string | null
  created_at?: string | null
  started_at?: string | null
  finished_at?: string | null
}

/**
 * 上传 Excel 导入（≤500MB，**异步**）。
 *
 * 后端错误码：413 `FILE_TOO_LARGE` / 429 `IMPORT_BUSY`（全局并发 1）/ 422 表头无法识别。
 */
export function importRows(meta: Pick<LedgerMeta, 'base_path'>, file: File): Promise<LedgerImportCreated> {
  return upload<LedgerImportCreated>(basePath(meta, 'import'), file)
}

/** 轮询导入进度（静默，由对话框自己展示错误）。 */
export function importProgress(jobId: number): Promise<ImportJobProgress> {
  return get<ImportJobProgress>(`/imports/${jobId}`, undefined, true)
}

/** 下载导入失败明细 xlsx（后端仅在 `result_download_url` 非空时才有该文件）。 */
export function downloadImportErrors(jobId: number, fileName = '导入失败明细.xlsx'): Promise<void> {
  return download(`/imports/${jobId}/errors`, undefined, fileName)
}

/** 下载导入模板 xlsx（表头取自 spec，与导出**同源**）。 */
export function downloadTemplate(meta: Pick<LedgerMeta, 'base_path' | 'title'>): Promise<void> {
  return download(basePath(meta, 'template'), undefined, `${meta.title}导入模板.xlsx`)
}

/**
 * 导出 xlsx（**筛选与列表同一套后端 `build_query`**，不信任前端）。
 *
 * @param ids 导出勾选行（后端上限 50000 行，超出 422 `EXPORT_TOO_LARGE`）
 */
export function exportRows(
  meta: Pick<LedgerMeta, 'base_path' | 'title'>,
  query: LedgerQuery = {},
  ids?: number[],
): Promise<void> {
  const params = cleanParams(query)
  if (ids?.length) params.ids = ids.join(',')
  const stamp = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  const name = `${meta.title}_${stamp.getFullYear()}${pad(stamp.getMonth() + 1)}${pad(stamp.getDate())}_${pad(stamp.getHours())}${pad(stamp.getMinutes())}.xlsx`
  return download(basePath(meta, 'export'), params, name)
}

/* ====================================================================== ⑤ 展示工具（纯函数，无副作用） */
/** 空值占位符（列表统一用它，不要各写一份 `'-'`）。 */
export const EMPTY_TEXT = '—'

/**
 * bool 列的原始值 → `true` / `false` / `null`（未知）。
 *
 * **不要写 `v === true`**：`kind=bool` 落库是 TINYINT，不同驱动可能返回 `1/0` 而非布尔，
 * 直接全等比较会把"是"渲染成空白（用户以为没填）。导出/列表/表单回填三处统一走这里。
 */
export function asBool(v: unknown): boolean | null {
  if (v === null || v === undefined || v === '') return null
  if (v === true || v === 1 || v === '1' || v === 'true') return true
  if (v === false || v === 0 || v === '0' || v === 'false') return false
  return null
}

/**
 * 取列表行的**展示文本**。
 *
 * - 时间列：用 `{key}_on`（后端已按业务自然日算好，**前端绝不做时区换算**）；
 *   老数据/异常兜底时退回截断 ISO 的前 10 位；
 * - choice 列：用 `{key}_label`（中文），取不到再用 meta.choices 反查码值；
 * - bool 列：是 / 否；
 * - 其它：原样。
 */
export function fieldText(row: LedgerRow | null | undefined, field: LedgerFieldMeta): string {
  if (!row) return EMPTY_TEXT
  if (isDerived(field.kind)) return EMPTY_TEXT
  if (isTimeKind(field.kind)) {
    const on = row[`${field.key}_on`]
    if (on) return String(on)
    const raw = row[field.key]
    return raw ? String(raw).slice(0, field.kind === 'date' ? 10 : 16).replace('T', ' ') : EMPTY_TEXT
  }
  if (field.kind === 'choice') {
    const label = row[`${field.key}_label`]
    if (label) return String(label)
    const raw = row[field.key]
    if (raw === null || raw === undefined || raw === '') return EMPTY_TEXT
    return field.choices?.find((c) => String(c.value) === String(raw))?.label || String(raw)
  }
  if (field.kind === 'bool') {
    const raw = row[field.key]
    const b = asBool(raw)
    if (b === null) return EMPTY_TEXT
    return b ? '是' : '否'
  }
  const raw = row[field.key]
  if (raw === null || raw === undefined || raw === '') return EMPTY_TEXT
  return String(raw)
}

/**
 * 表单值 → 提交值（**只处理"格式"，不替代后端归一**）。
 *
 * - `date`：`el-date-picker type="date"` 给的是 `YYYY-MM-DD` 字符串，原样提交
 *   （后端 `coerce_value()` 统一归一到业务日零时点，前端**不做时区换算**）；
 * - `choice`：提交码值（不是中文）；
 * - `bool`：提交 `true/false`（不是"是/否"）；
 * - 其余原样（空串交给后端归一为 NULL）。
 */
export function toPayloadValue(field: LedgerFieldMeta, value: unknown): unknown {
  if (value === undefined) return null
  if (field.kind === 'bool') return asBool(value)
  if (field.kind === 'int') {
    if (value === null || value === '') return null
    const n = Number(value)
    return Number.isFinite(n) ? Math.round(n) : null
  }
  if (field.kind === 'choice') return value === null || value === '' ? null : String(value)
  return value
}

/**
 * 行 → 表单初值（编辑态回填）。
 *
 * 时间列用 `{key}_on` 回填到 `type="date"` 的日期选择器 —— 用原始 UTC ISO 会让
 * 北京时间 00:00–08:00 之间显示成前一天（真实踩坑）。
 */
export function rowToForm(fields: LedgerFieldMeta[], row: LedgerRow | null): Record<string, unknown> {
  const form: Record<string, unknown> = {}
  for (const f of fields) {
    if (isDerived(f.kind) || f.readonly) continue
    if (!row) {
      form[f.key] = f.default ?? (f.kind === 'bool' ? false : null)
      continue
    }
    if (isTimeKind(f.kind)) {
      form[f.key] = row[`${f.key}_on`] ?? null
    } else if (f.kind === 'bool') {
      // el-switch 只认真布尔：1/0 归一后再回填，否则开关会显示成"关"（实际是开）
      form[f.key] = asBool(row[f.key]) ?? false
    } else {
      form[f.key] = row[f.key] ?? null
    }
  }
  return form
}
