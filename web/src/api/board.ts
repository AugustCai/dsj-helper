import { get, post, put, del } from './http'

// ------------------------------------------------------------------ 类型
export interface BoardSummary {
  id: number
  name: string
  board_type: string
  scope_type: string
  scope_id: number | null
  owner_id: number | null
  template_id: number | null
  is_default: boolean
  visibility: string
  collapse?: number
  editable?: boolean
  widget_count?: number
  created_at?: string
  updated_at?: string
}

export type Board = BoardSummary

export interface WidgetLayout {
  x: number
  y: number
  w: number
  h: number
  i: string
  minW?: number
  minH?: number
  static?: boolean
}

export interface KpiItem {
  key: string
  label: string
  value: number | null
  unit?: string
  delta?: number | null
  delta_label?: string
  delta_pct?: boolean
  sparkline?: (number | null)[]
}

export interface SeriesItem {
  name: string
  data: (number | null | string)[]
  type?: string
  stack?: string
}

export interface TableColumn {
  key: string
  label: string
  width?: number
  align?: string
  format?: string
}

export interface ConfigFieldOption {
  label: string
  value: unknown
}

export interface ConfigField {
  key: string
  label: string
  type?: string
  options?: ConfigFieldOption[]
  default?: unknown
  help?: string
  required?: boolean
  min?: number
  max?: number
  placeholder?: string
  [k: string]: unknown
}

export interface GridCell {
  x: number
  y: number
  w: number
  h: number
  minW?: number
  minH?: number
  i?: string
}

export interface BoardWidget {
  id: number
  board_id: number
  widget_type: string
  title: string
  config: Record<string, unknown>
  layout: GridCell
  sort?: number
  auto_refresh?: number | null
  /** 部分接口用 layout_json 字段 */
  layout_json?: GridCell
}

export interface BoardDetail extends BoardSummary {
  widgets: BoardWidget[]
}

export interface WidgetField {
  key: string
  label: string
  type?: string
  options?: { label: string; value: unknown }[]
  default?: unknown
  help?: string
  required?: boolean
  min?: number
  max?: number
  [k: string]: unknown
}

export interface WidgetTypeMeta {
  type: string
  label?: string
  name?: string
  dataset?: string
  render_type?: string
  category?: string
  description?: string
  boards?: string[]
  default_title?: string
  default_size?: { w: number; h: number; minW?: number; minH?: number }
  config_schema?: { fields: WidgetField[] }
}

export type BoardRow = Record<string, unknown>

export interface WidgetQueryResult {
  type: 'kpi' | 'line' | 'bar' | 'pie' | 'table' | 'grid' | 'heatmap' | string
  /** line */
  x_axis?: (string | number)[]
  /** bar / line */
  categories?: string[]
  series?: { name: string; data: (number | null | string)[] }[]
  /** pie */
  data?: { name: string; value: number | null }[]
  /** kpi */
  value?: number | string | null
  items?: { key: string; label: string; value: number | null; unit?: string; delta?: number | null; sparkline?: (number | null)[] }[]
  /** table */
  columns?: { key: string; label: string }[]
  rows?: BoardRow[]
  /** grid：资源状态墙 */
  cells?: { name: string; state?: string; label?: string; value?: string | number; [k: string]: unknown }[]
  /** heatmap */
  heatmap?: { date: string; value: number | null }[]
  calendar?: [string, number][]
  max?: number
  empty?: boolean
  meta?: { unit?: string; updated_at?: string; note?: string; [k: string]: unknown }
}

export interface WidgetQueryPayload {
  widget_type: string
  config?: Record<string, unknown>
  time_range?: Record<string, unknown> | null
  no_cache?: boolean
}

// ------------------------------------------------------------------ 看板
export const listBoards = (params?: Record<string, unknown>) => get<BoardSummary[]>('/boards', params)
export const createBoard = (data: Record<string, unknown>) => post<BoardDetail>('/boards', data)
export const getBoard = (id: number | string) => get<BoardDetail>(`/boards/${id}`)
export const updateBoard = (id: number | string, data: Record<string, unknown>) => put<BoardDetail>(`/boards/${id}`, data)
export const deleteBoard = (id: number | string) => del(`/boards/${id}`)
export const ensureDefaultBoard = () => get<BoardDetail>('/boards/ensure-default')
export const boardTemplates = () => get<WidgetTypeMeta[] | Record<string, unknown>[]>('/boards/templates')

/** 批量保存布局：widgets 为 [{id, layout, sort}] */
export const saveLayout = (id: number | string, widgets: { id: number; layout: GridCell; sort?: number }[]) =>
  put<Record<string, unknown>>(`/boards/${id}/layout`, { widgets })

export const addWidget = (id: number | string, data: Partial<BoardWidget>) => post<BoardWidget>(`/boards/${id}/widgets`, data)
export const updateWidget = (id: number | string, widgetId: number | string, data: Partial<BoardWidget>) =>
  put<BoardWidget>(`/boards/${id}/widgets/${widgetId}`, data)
export const deleteWidget = (id: number | string, widgetId: number | string) => del(`/boards/${id}/widgets/${widgetId}`)

// ------------------------------------------------------------------ 组件与查询
export const widgetTypes = () => get<WidgetTypeMeta[]>('/boards/widget-types')
export const queryWidget = (payload: WidgetQueryPayload) => post<WidgetQueryResult>('/boards/widgets/query', payload)

export const homeOverview = () => get<Record<string, unknown>>('/home/overview')
export const homeTrend = (days = 30) =>
  get<{ dates: string[]; series: { name: string; data: (number | null)[] }[] }>('/home/trend', { days })

// 旧命名别名（保持与看板组件一致）
export const createWidget = addWidget
export const listWidgetTypes = widgetTypes
export const listTemplates = boardTemplates
