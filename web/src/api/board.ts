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
  /**
   * 组件列表：`GET /boards` 与模板接口会一并返回（模板场景下组件没有 id/board_id）。
   * 详情接口 `GET /boards/{id}` 一定返回完整 widgets。
   */
  widgets?: BoardWidget[]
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
  /** vue-grid-layout 的最大宽/高约束（组件定义里可配） */
  maxW?: number
  maxH?: number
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
  /** 列渲染类型：status / severity / time / number / link 等（后端下拉/看板列定义可带） */
  type?: string
}

/** 下拉选项值：只可能是字符串或数字（用作 key / 比较 / 函数入参） */
export type ConfigValue = string | number

export interface ConfigFieldOption {
  label: string
  value: ConfigValue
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
  /** 数字输入框步长（el-input-number 的 step） */
  step?: number
  placeholder?: string
  /** 分组名：配置值嵌套在 config[group][key] 下 */
  group?: string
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
  /**
   * 组件 id：落库后是数字；模板/演示模式下用 `layout.i`（字符串）临时充当，
   * 因此这里放宽为 `number | string`，使用处请用 `String(id)` 归一。
   */
  id?: number | string
  board_id?: number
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
  options?: ConfigFieldOption[]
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
  /** 组件默认配置（后端 registry 的 defaults，建组件时作为初始 config） */
  defaults?: Record<string, unknown>
}

export type BoardRow = Record<string, unknown>

export interface WidgetSeriesItem {
  name: string
  data: (number | null | string)[]
  /** 是否为基线参考线（如"基线(均值)"） */
  baseline?: boolean
  /** ECharts 线型：solid / dashed */
  type?: string
  stack?: string
}

export interface WidgetQueryResult {
  type: 'kpi' | 'line' | 'bar' | 'pie' | 'table' | 'grid' | 'heatmap' | string
  /** line */
  x_axis?: (string | number)[]
  /** bar / line */
  categories?: string[]
  series?: WidgetSeriesItem[]
  /** pie */
  data?: { name: string; value: number | null }[]
  /** kpi */
  value?: number | string | null
  /** kpi 单项数值（部分组件只返回单值 + 环比） */
  delta?: number | null
  delta_label?: string
  delta_pct?: boolean
  sparkline?: (number | null)[]
  items?: {
    key: string
    label: string
    value: number | null
    unit?: string
    delta?: number | null
    delta_label?: string
    delta_pct?: boolean
    sparkline?: (number | null)[]
  }[]
  /** table */
  columns?: TableColumn[]
  rows?: BoardRow[]
  /** grid：资源状态墙 */
  cells?: {
    id?: number | string
    name: string
    state?: string
    label?: string
    value?: string | number
    /** 分组名（状态墙按数据源/分类分组展示） */
    group?: string
    [k: string]: unknown
  }[]
  /** heatmap */
  heatmap?: { date: string; value: number | null }[]
  calendar?: [string, number][]
  max?: number
  empty?: boolean
  /** 组件可直接下发的 ECharts option（存在时优先使用，前端不再拼装） */
  option?: Record<string, unknown>
  meta?: { unit?: string; updated_at?: string; note?: string; [k: string]: unknown }
}

export interface WidgetQueryPayload {
  widget_type: string
  config?: Record<string, unknown>
  time_range?: Record<string, unknown> | null
  no_cache?: boolean
  /**
   * 参考范围（服务端按角色重新计算，前端传入仅作提示）。
   * 形如 `{ scope_type: 'all', scope_id: null }`。
   */
  scope?: Record<string, unknown> | null
}

// ------------------------------------------------------------------ 看板
export const listBoards = (params?: Record<string, unknown>) => get<BoardSummary[]>('/boards', params)
export const createBoard = (data: Record<string, unknown>) => post<BoardDetail>('/boards', data)
export const getBoard = (id: number | string) => get<BoardDetail>(`/boards/${id}`)
export const updateBoard = (id: number | string, data: Record<string, unknown>) => put<BoardDetail>(`/boards/${id}`, data)
export const deleteBoard = (id: number | string) => del(`/boards/${id}`)
export const ensureDefaultBoard = () => get<BoardDetail>('/boards/ensure-default')
/** 看板模板：后端返回看板结构（含预置组件 widgets） */
export const boardTemplates = () => get<BoardSummary[]>('/boards/templates')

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
