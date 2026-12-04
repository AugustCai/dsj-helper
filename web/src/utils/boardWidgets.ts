/**
 * 看板组件类型工具：把后端注册表的 `widget_type`（如 trend.delta）归一到渲染器（如 line）。
 * 后端若已在 query 结果里返回 type/option，则优先使用返回的 type。
 */
export type RenderType = 'kpi' | 'line' | 'bar' | 'pie' | 'table' | 'grid' | 'heatmap'

export const RENDER_TYPES: RenderType[] = ['kpi', 'line', 'bar', 'pie', 'table', 'grid', 'heatmap']

const RULES: Array<[RegExp, RenderType]> = [
  [/^kpi\b/, 'kpi'],
  [/^trend\./, 'line'],
  [/^rank\./, 'bar'],
  [/^dist\./, 'pie'],
  [/^status\.grid|^grid\b|grid$/, 'grid'],
  [/^heat\.|heatmap/, 'heatmap'],
  [/^list\.|^table\.|^rank\.tasks|table$/, 'table'],
]

/** 组件注册表归类：kpi/趋势/分布/排行/列表/热力/状态墙 */
export function resolveRenderType(widgetType?: string, fallback?: string): RenderType {
  if (fallback && RENDER_TYPES.includes(fallback as RenderType)) return fallback as RenderType
  const t = (widgetType || '').trim()
  if (!t) return 'table'
  for (const [re, type] of RULES) if (re.test(t)) return type
  if (RENDER_TYPES.includes(t as RenderType)) return t as RenderType
  if (t === 'donut' || t === 'ring') return 'pie'
  if (t === 'area') return 'line'
  if (t === 'column') return 'bar'
  return 'table'
}

export function renderTypeLabel(t: RenderType) {
  return {
    kpi: '指标卡',
    line: '折线/面积',
    bar: '柱状',
    pie: '饼图/环形',
    table: '表格',
    grid: '状态格子墙',
    heatmap: '日历热力',
  }[t]
}

/** 组件大分类（用于添加组件抽屉的分组） */
export function widgetGroup(widgetType: string): string {
  const t = widgetType || ''
  if (t.startsWith('kpi')) return '指标'
  if (t.startsWith('trend')) return '趋势'
  if (t.startsWith('dist')) return '分布'
  if (t.startsWith('rank')) return '排行'
  if (t.startsWith('list')) return '列表'
  if (t.startsWith('heat') || t.startsWith('status')) return '热力 / 状态'
  return '其他'
}

export const REFRESH_OPTIONS = [
  { label: '不自动刷新', value: 0 },
  { label: '每 1 分钟', value: 1 },
  { label: '每 5 分钟', value: 5 },
  { label: '每 15 分钟', value: 15 },
]
