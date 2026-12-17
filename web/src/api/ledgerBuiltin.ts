/**
 * 内置台账配置端接口（docs/33 §9.2，P1）。
 *
 * 与 `api/ledgerDynamic.ts`（动态台账）分文件：管理「内置台账」的显示配置与字段设置。
 * 所有提交体只允许后端 schema 字段（`extra="forbid"`，多一个 422）。
 */
import { del, get, post, put } from './http'

export interface BuiltinFieldChoice {
  value: string
  label: string
}

export interface BuiltinFieldDefaults {
  label: string
  sort: number
  sortable: boolean
  filterable: boolean
  searchable: boolean
}

export interface BuiltinFieldAllowed {
  hide: boolean
  sortable: boolean
  filterable: boolean
  searchable: boolean
}

export interface BuiltinFieldSetting {
  key: string
  label: string
  kind: string
  required: boolean
  hint: string
  is_derived: boolean
  is_custom: boolean
  custom_id: number | null
  visible: boolean
  sort: number
  sort_value: number | null
  sortable: boolean
  filterable: boolean
  searchable: boolean
  defaults: BuiltinFieldDefaults
  allowed: BuiltinFieldAllowed
  overridden: boolean
  /** 自定义字段编辑所需元数据（内置字段为 null / 空） */
  max_len: number | null
  min_value: number | null
  max_value: number | null
  pattern: string | null
  choices: BuiltinFieldChoice[]
  default_value: string | null
  has_data: boolean
}

export interface BuiltinLedgerSummary {
  code: string
  title: string
  icon: string
  sort: number
  page_key: string
  tab_name: string
  tab_name_override: string | null
  default_sort: string
  default_sort_override: string | null
  spec_default_sort: string
  fields_total: number
  overridden_fields: number
  custom_fields_total: number
  updated_at: string | null
}

export interface BuiltinLedgerDetail {
  code: string
  title: string
  page_key: string
  base_path: string
  icon: string
  sort: number
  tab_name: string
  tab_name_override: string | null
  default_sort: string
  default_sort_override: string | null
  spec_default_sort: string
  updated_at: string | null
  fields: BuiltinFieldSetting[]
}

export interface BuiltinViewPayload {
  tab_name: string | null
  default_sort: string | null
}

export interface BuiltinFieldItemPayload {
  field_key: string
  label: string
  visible: boolean
  sort: number
  sortable: boolean
  filterable: boolean
  searchable: boolean
}

export interface BuiltinFieldsPayload {
  fields: BuiltinFieldItemPayload[]
}

export const fetchBuiltinSettings = () =>
  get<{ items: BuiltinLedgerSummary[]; total: number }>('/ledger/builtin/settings')

export const fetchBuiltinDetail = (code: string) =>
  get<BuiltinLedgerDetail>(`/ledger/builtin/settings/${code}`)

export const updateBuiltinView = (code: string, payload: BuiltinViewPayload) =>
  put<BuiltinLedgerDetail>(`/ledger/builtin/settings/${code}`, payload)

export const updateBuiltinFields = (code: string, payload: BuiltinFieldsPayload) =>
  put<BuiltinLedgerDetail>(`/ledger/builtin/settings/${code}/fields`, payload)

export const resetBuiltinFields = (code: string) =>
  put<BuiltinLedgerDetail>(`/ledger/builtin/settings/${code}/fields/reset`)

/* ====================================================================== P2 自定义字段 */
export type CustomFieldKind = 'str' | 'int' | 'date' | 'datetime' | 'choice' | 'bool' | 'text'

export interface CustomFieldCreatePayload {
  label: string
  kind: CustomFieldKind
  required: boolean
  visible: boolean
  sort: number | null
  sortable: boolean
  filterable: boolean
  searchable: boolean
  max_len: number | null
  min_value: number | null
  max_value: number | null
  pattern: string | null
  choices: BuiltinFieldChoice[] | null
  hint: string
  default_value: string | null
}

/** 编辑自定义字段：`kind` 创建后不可改，不在此提交体里 */
export interface CustomFieldUpdatePayload {
  label: string
  required: boolean
  visible: boolean
  sort: number | null
  sortable: boolean
  filterable: boolean
  searchable: boolean
  max_len: number | null
  min_value: number | null
  max_value: number | null
  pattern: string | null
  choices: BuiltinFieldChoice[] | null
  hint: string
  default_value: string | null
}

export const createCustomField = (code: string, payload: CustomFieldCreatePayload) =>
  post<BuiltinLedgerDetail>(`/ledger/builtin/settings/${code}/custom-fields`, payload)

export const updateCustomField = (code: string, fieldId: number, payload: CustomFieldUpdatePayload) =>
  put<BuiltinLedgerDetail>(`/ledger/builtin/settings/${code}/custom-fields/${fieldId}`, payload)

export const deleteCustomField = (code: string, fieldId: number) =>
  del<BuiltinLedgerDetail>(`/ledger/builtin/settings/${code}/custom-fields/${fieldId}`)
