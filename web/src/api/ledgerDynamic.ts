/**
 * 动态台账 · 配置端接口（docs/31 §7.1 A 组，7 个接口）。
 *
 * 三条**不可绕**的约定（改这个文件前必读）：
 *
 * 1. **前端绝不连数据源**：一切 SQL 执行都在后端 `query_service` 的只读闸门下。
 *    这里只有 `verifyDynamicSql()` 一个执行入口，参数是 `ds_id + sql_text`，没有连接信息。
 * 2. **提交体只允许后端 schema 的字段**（`DynamicDefUpdateIn`，`extra="forbid"`）：
 *    多带 `id` / `code` / `filterable` 会 422。`code` 只在创建时出现。
 * 3. **查看端不在这里**：动态台账作为宿主台账页面的 Tab 加载（`GET {base}/tabs`），
 *    可见性继承宿主页面权限（D1/D3），所以本文件没有"列表/导出"这类查看端方法。
 */
import { del, get, post, put } from './http'

/* ====================================================================== 类型 */
export type DynamicKind = 'str' | 'int' | 'decimal' | 'date' | 'datetime' | 'bool'
export type DynamicFilterMode = 'none' | 'exact' | 'like'

/** 列映射（出参：含派生字段 `filterable`；入参：没有 `id`/`filterable`）。 */
export interface DynamicCol {
  id?: number | null
  alias: string
  label: string
  kind: DynamicKind
  visible: boolean
  exportable: boolean
  sortable: boolean
  filter_mode: DynamicFilterMode
  /** 派生 = `filter_mode !== 'none'`（后端算的，前端只读） */
  filterable?: boolean
  sort?: number
  hint?: string
}

/** 配置端提交的列（**不含** id / filterable） */
export type DynamicColIn = Omit<DynamicCol, 'id' | 'filterable'>

export interface DynamicDef {
  id: number
  code: string
  name: string
  host_ledger_code: string
  ds_id: number
  sql_text: string
  description: string | null
  default_sort: string | null
  max_rows: number
  /** 生效单页行数 = `min(max_rows, 5000)`，后端算的 */
  effective_max_rows: number | null
  enabled: boolean
  sort: number
  last_verified_at: string | null
  last_verified_ok: boolean | null
  last_verified_msg: string | null
  created_at: string | null
  updated_at: string | null
  columns: DynamicCol[]
}

export interface DynamicHost {
  code: string
  title: string
  base_path: string
  page_key: string
  icon?: string | null
}

/** 配置页左侧分组：**按宿主台账页面分组**（`orphan` = 该页面 spec 已下线）。 */
export interface DynamicGroup {
  host_ledger_code: string
  host_title: string | null
  orphan: boolean
  items: DynamicDef[]
}

export interface DynamicSettings {
  groups: DynamicGroup[]
  total: number
  hosts: DynamicHost[]
}

/** 试跑结果（`ok=false` 时**也是 200**：管理员要看到错误原文才能改 SQL）。 */
export interface DynamicVerifyResult {
  ok: boolean
  elapsed_ms: number
  columns: string[]
  sample: Record<string, unknown>[]
  truncated: boolean
  error_code: string | null
  error_type?: string | null
  message: string
}

/** 新建/更新提交体（= `DynamicDefBase` 字段；新建时再加 `code`）。 */
export interface DynamicPayload {
  name: string
  host_ledger_code: string
  ds_id: number
  sql_text: string
  description: string | null
  default_sort: string | null
  max_rows: number
  enabled: boolean
  sort: number
  columns: DynamicColIn[]
}

export interface DynamicCreatePayload extends DynamicPayload {
  code: string
}

/* ====================================================================== 配置端 */
export const fetchDynamicSettings = () => get<DynamicSettings>('/ledger/dynamic/settings')

export const fetchDynamicHosts = () => get<{ items: DynamicHost[]; total: number }>('/ledger/dynamic/hosts')

export const fetchDynamicSetting = (id: number) => get<DynamicDef>(`/ledger/dynamic/settings/${id}`)

export const createDynamicSetting = (payload: DynamicCreatePayload) =>
  post<DynamicDef>('/ledger/dynamic/settings', payload)

export const updateDynamicSetting = (id: number, payload: DynamicPayload) =>
  put<DynamicDef>(`/ledger/dynamic/settings/${id}`, payload)

export const deleteDynamicSetting = (id: number) =>
  del<{ ok: boolean; id: number }>(`/ledger/dynamic/settings/${id}`)

/**
 * 试跑：`SELECT` 在服务端包一层 `LIMIT`，返回列名 / 样例 / 耗时 / 错误。
 *
 * `def_id` 只对**已存在**的台账传：后端会把结论写回 `last_verified_*`（配置列表上的"能跑通吗"）。
 * 新建时还没有 id —— 不传即可，不要传 0（schema 是 `ge=1`，会 422）。
 */
export const verifyDynamicSql = (payload: { ds_id: number; sql_text: string; limit?: number; def_id?: number }) =>
  post<DynamicVerifyResult>('/ledger/dynamic/settings/verify', payload)
