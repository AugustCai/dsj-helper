/**
 * 看板演示数据（?mock=1 或后端接口不可用时兜底）。
 * 只在「演示模式」或「接口失败且用户开启了演示数据」时使用，正常情况下一律走真实接口。
 */
// @ts-nocheck  （纯演示用 mock 数据，不做严格类型约束）
import type {
  Board,
  BoardWidget,
  GridCell,
  WidgetQueryResult,
  WidgetTypeMeta,
} from '@/api/board'
import { resolveRenderType } from '@/utils/boardWidgets'

// ---------- 确定性伪随机（同一输入每次得到同一结果，便于截图对照） ----------
function hash(str: string) {
  let h = 2166136261
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return (h >>> 0) / 4294967295
}
function rnd(seed: string, i: number) {
  return hash(`${seed}#${i}`)
}

function todayISO(offsetDays = 0) {
  const d = new Date()
  d.setDate(d.getDate() + offsetDays)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

// ---------- 组件注册表 ----------

export const MOCK_WIDGET_TYPES: WidgetTypeMeta[] = [
  {
    type: 'kpi.metrics',
    name: '指标卡',
    render_type: 'kpi',
    description: '资源总数 / 今日异常 / 未闭环预警 / 巡检成功率等，带环比与迷你趋势',
    category: '指标',
    boards: ['personal', 'project', 'global'],
    default_size: { w: 6, h: 4, minW: 3, minH: 3 },
    default_title: '我的数据资源',
    config_schema: {
      fields: [
        {
          key: 'metrics',
          label: '指标',
          type: 'multi_select',
          default: ['resource_total', 'today_alert', 'open_alert', 'check_success_rate'],
          options: [
            { label: '资源总数', value: 'resource_total' },
            { label: '今日异常', value: 'today_alert' },
            { label: '未闭环预警', value: 'open_alert' },
            { label: '今日新增预警', value: 'today_new_alert' },
            { label: '巡检成功率', value: 'check_success_rate' },
            { label: '待办任务', value: 'todo_task' },
          ],
        },
        { key: 'filters.category_id', group: 'filters', label: '资源分类', type: 'category', default: null },
        { key: 'filters.update_mode', group: 'filters', label: '更新模式', type: 'multi_select', default: [], options: [{ label: 'A · 只关注更新', value: 'A' }, { label: 'B · 持续更新', value: 'B' }, { label: 'C · 存量更新', value: 'C' }] },
      ],
    },
  },
  {
    type: 'trend.delta',
    name: '更新趋势折线',
    render_type: 'line',
    description: '日/周/月更新量趋势，可叠加基线与异常打点',
    category: '趋势',
    boards: ['personal', 'project', 'global'],
    default_size: { w: 8, h: 6, minW: 4, minH: 4 },
    default_title: '近 30 天日增量趋势',
    config_schema: {
      fields: [
        { key: 'time_window', label: '时间窗', type: 'time_window', default: { type: 'relative', days: 30 } },
        { key: 'granularity', label: '聚合粒度', type: 'select', default: 'day', options: [{ label: '日', value: 'day' }, { label: '周', value: 'week' }, { label: '月', value: 'month' }] },
        { key: 'series_mode', label: '系列模式', type: 'select', default: 'aggregate', options: [{ label: '总量聚合', value: 'aggregate' }, { label: '按资源（≤5）', value: 'by_resource' }] },
        { key: 'resource_ids', label: '指定资源', type: 'resource_multi', default: [], help: '留空 = 当前数据范围内全部资源（按资源拆线时最多 5 个）' },
        { key: 'show_baseline', label: '叠加基线', type: 'switch', default: true },
        { key: 'show_alert_marks', label: '标注异常日', type: 'switch', default: true },
        { key: 'filters.category_id', group: 'filters', label: '资源分类', type: 'category', default: null },
        { key: 'filters.update_mode', group: 'filters', label: '更新模式', type: 'multi_select', default: [], options: [{ label: 'A · 只关注更新', value: 'A' }, { label: 'B · 持续更新', value: 'B' }, { label: 'C · 存量更新', value: 'C' }] },
      ],
    },
  },
  {
    type: 'trend.alert',
    name: '预警趋势',
    render_type: 'line',
    description: '预警按类型 / 级别的时间趋势',
    category: '趋势',
    boards: ['global'],
    default_size: { w: 8, h: 6, minW: 4, minH: 4 },
    default_title: '预警趋势',
    config_schema: {
      fields: [
        { key: 'time_window', label: '时间窗', type: 'time_window', default: { type: 'relative', days: 14 } },
        { key: 'dimension', label: '拆分维度', type: 'select', default: 'category', options: [{ label: '预警类型', value: 'category' }, { label: '级别', value: 'severity' }] },
        { key: 'severity', label: '级别', type: 'multi_select', default: [], options: [{ label: 'P1', value: 'P1' }, { label: 'P2', value: 'P2' }, { label: 'P3', value: 'P3' }] },
      ],
    },
  },
  {
    type: 'rank.delta',
    name: '更新量排行',
    render_type: 'bar',
    description: '按资源统计更新量 TopN（横向柱状）',
    category: '排行',
    boards: ['personal', 'global'],
    default_size: { w: 6, h: 6, minW: 4, minH: 4 },
    default_title: '更新量 Top10',
    config_schema: {
      fields: [
        { key: 'top_n', label: 'Top N', type: 'number', default: 10, min: 3, max: 50, step: 1 },
        { key: 'time_window', label: '时间窗', type: 'time_window', default: { type: 'relative', days: 7 } },
        { key: 'sort', label: '排序', type: 'select', default: 'desc', options: [{ label: '从高到低', value: 'desc' }, { label: '从低到高', value: 'asc' }] },
        { key: 'filters.category_id', group: 'filters', label: '资源分类', type: 'category', default: null },
      ],
    },
  },
  {
    type: 'dist.state',
    name: '资源状态分布',
    render_type: 'pie',
    description: '正常 / 预警 / 严重 / 未知 的资源占比（环形）',
    category: '分布',
    boards: ['personal', 'project', 'global'],
    default_size: { w: 4, h: 6, minW: 3, minH: 4 },
    default_title: '资源状态构成',
    config_schema: {
      fields: [
        { key: 'dimension', label: '维度', type: 'select', default: 'state', options: [{ label: '资源状态', value: 'state' }, { label: '更新模式', value: 'update_mode' }, { label: '资源级别', value: 'resource_level' }] },
        { key: 'donut', label: '环形图', type: 'switch', default: true },
        { key: 'filters.category_id', group: 'filters', label: '资源分类', type: 'category', default: null },
      ],
    },
  },
  {
    type: 'dist.category',
    name: '分类健康分布',
    render_type: 'pie',
    description: '按资源分类统计资源数 / 异常数',
    category: '分布',
    boards: ['global'],
    default_size: { w: 6, h: 6, minW: 4, minH: 4 },
    default_title: '分类健康分布',
    config_schema: {
      fields: [
        { key: 'metric', label: '度量', type: 'select', default: 'resource_total', options: [{ label: '资源数', value: 'resource_total' }, { label: '异常数', value: 'alert_count' }] },
        { key: 'chart', label: '图形', type: 'select', default: 'pie', options: [{ label: '饼图', value: 'pie' }, { label: '环形', value: 'donut' }] },
      ],
    },
  },
  {
    type: 'dist.alert_type',
    name: '预警类型占比',
    render_type: 'pie',
    description: '未更新 / 数据波动 / 采集异常 的占比',
    category: '分布',
    boards: ['global'],
    default_size: { w: 4, h: 6, minW: 3, minH: 4 },
    default_title: '预警类型占比',
    config_schema: {
      fields: [{ key: 'time_window', label: '时间窗', type: 'time_window', default: { type: 'relative', days: 7 } }],
    },
  },
  {
    type: 'dist.task',
    name: '任务状态分布',
    render_type: 'pie',
    description: '运维任务按状态分布',
    category: '分布',
    boards: ['personal', 'project', 'global'],
    default_size: { w: 4, h: 6, minW: 3, minH: 4 },
    default_title: '任务状态分布',
    config_schema: {
      fields: [{ key: 'mine', label: '只看我的', type: 'switch', default: true }],
    },
  },
  {
    type: 'status.grid',
    name: '资源状态墙',
    render_type: 'grid',
    description: '格子矩阵，颜色代表资源状态，hover 显示名称',
    category: '热力 / 状态',
    boards: ['project', 'global'],
    default_size: { w: 12, h: 6, minW: 6, minH: 4 },
    default_title: '资源状态墙',
    config_schema: {
      fields: [
        { key: 'group_by', label: '分组', type: 'select', default: 'datasource', options: [{ label: '按数据源', value: 'datasource' }, { label: '按分类', value: 'category' }, { label: '不分组', value: 'none' }] },
        { key: 'filters.category_id', group: 'filters', label: '资源分类', type: 'category', default: null },
        { key: 'filters.update_mode', group: 'filters', label: '更新模式', type: 'multi_select', default: [], options: [{ label: 'A · 只关注更新', value: 'A' }, { label: 'B · 持续更新', value: 'B' }, { label: 'C · 存量更新', value: 'C' }] },
      ],
    },
  },
  {
    type: 'heat.calendar',
    name: '更新热力日历',
    render_type: 'heatmap',
    description: '近 12 周每日是否有更新 / 增量（类 GitHub 热力）',
    category: '热力 / 状态',
    boards: ['personal', 'project'],
    default_size: { w: 6, h: 5, minW: 4, minH: 4 },
    default_title: '更新热力日历',
    config_schema: {
      fields: [
        { key: 'resource_ids', label: '资源（≤10）', type: 'resource_multi', default: [], help: '留空 = 范围内全部资源' },
        { key: 'metric', label: '指标', type: 'select', default: 'delta', options: [{ label: '增量', value: 'delta' }, { label: '是否更新（有/无）', value: 'updated' }] },
        { key: 'weeks', label: '周数', type: 'number', default: 12, min: 4, max: 52, step: 1 },
      ],
    },
  },
  {
    type: 'list.alert',
    name: '最新预警',
    render_type: 'table',
    description: '最新预警列表（5~10 行）',
    category: '列表',
    boards: ['personal', 'project'],
    default_size: { w: 6, h: 6, minW: 4, minH: 4 },
    default_title: '最新预警',
    config_schema: {
      fields: [
        { key: 'severity', label: '级别', type: 'multi_select', default: [], options: [{ label: 'P1', value: 'P1' }, { label: 'P2', value: 'P2' }, { label: 'P3', value: 'P3' }] },
        { key: 'limit', label: '行数', type: 'number', default: 8, min: 3, max: 20, step: 1 },
      ],
    },
  },
  {
    type: 'list.task',
    name: '待办任务',
    render_type: 'table',
    description: '我的待办任务列表',
    category: '列表',
    boards: ['personal', 'project'],
    default_size: { w: 6, h: 6, minW: 4, minH: 4 },
    default_title: '我的待办任务',
    config_schema: {
      fields: [{ key: 'limit', label: '行数', type: 'number', default: 6, min: 3, max: 20, step: 1 }],
    },
  },
]

// ---------- 模板 ----------

function w(id: string, widget_type: string, title: string, x: number, y: number, wid: number, h: number, config: Record<string, any> = {}): BoardWidget {
  const meta = MOCK_WIDGET_TYPES.find((m) => m.type === widget_type)
  return {
    id,
    widget_type,
    title: title || meta?.default_title || widget_type,
    config: { ...(meta?.config_schema ? JSON.parse(JSON.stringify(flattenDefaults(meta.config_schema as any))) : {}), ...config },
    layout: { i: id, x, y, w: wid, h, minW: meta?.default_size?.minW ?? 3, minH: meta?.default_size?.minH ?? 3 },
  }
}

function flattenDefaults(schema: { fields?: any[] }) {
  const out: Record<string, any> = {}
  for (const f of schema.fields || []) {
    if (f.group) {
      const sub = f.key.includes('.') ? f.key.split('.').slice(1).join('.') : f.key
      out[f.group] = out[f.group] || {}
      out[f.group][sub] = f.default
    } else {
      out[f.key] = f.default
    }
  }
  return out
}

export function mockBoardWidgets(kind: 'personal' | 'project' | 'global'): BoardWidget[] {
  if (kind === 'personal') {
    return [
      w('p1', 'kpi.metrics', '我的数据资源', 0, 0, 12, 3),
      w('p2', 'trend.delta', '近 30 天日增量趋势', 0, 3, 8, 7),
      w('p3', 'dist.state', '资源状态构成', 8, 3, 4, 7),
      w('p4', 'rank.delta', '更新量 Top10（近 7 天）', 0, 10, 6, 7),
      w('p5', 'list.alert', '最新预警', 6, 10, 6, 7),
      w('p6', 'heat.calendar', '更新热力日历（近 12 周）', 0, 17, 6, 6),
      w('p7', 'list.task', '我的待办任务', 6, 17, 6, 6),
    ]
  }
  if (kind === 'project') {
    return [
      w('j1', 'kpi.metrics', '双十一数据保障', 0, 0, 12, 3, { metrics: ['resource_total', 'today_alert', 'open_alert', 'todo_task'] }),
      w('j2', 'status.grid', '专项资源状态墙', 0, 3, 12, 5),
      w('j3', 'trend.delta', '专项日增量趋势 vs 基线', 0, 8, 8, 7),
      w('j4', 'dist.state', '资源状态构成', 8, 8, 4, 7),
      w('j5', 'heat.calendar', '纳入资源更新热力', 0, 15, 6, 6),
      w('j6', 'list.task', '专项待办任务', 6, 15, 6, 6),
    ]
  }
  return [
    w('g1', 'kpi.metrics', '全量资源总览', 0, 0, 12, 3, { metrics: ['resource_total', 'today_alert', 'open_alert', 'check_success_rate', 'todo_task'] }),
    w('g2', 'trend.delta', '全量日增量趋势', 0, 3, 6, 7),
    w('g3', 'dist.category', '按分类的资源健康分布', 6, 3, 3, 7),
    w('g4', 'dist.alert_type', '预警类型占比', 9, 3, 3, 7),
    w('g5', 'trend.alert', '近 14 天预警趋势', 0, 10, 6, 7),
    w('g6', 'rank.delta', '更新量 Top10', 6, 10, 6, 7),
    w('g7', 'status.grid', '全量资源状态墙', 0, 17, 12, 5),
  ]
}

export function mockBoards(scopeId?: number | null): Board[] {
  const now = new Date().toISOString()
  return [
    { id: 1001, name: '我的看板', board_type: 'personal', scope_type: 'self', owner_id: 1, is_default: true, editable: true, updated_at: now, widgets: mockBoardWidgets('personal') },
    { id: 2001, name: '双十一数据保障', board_type: 'project', scope_type: 'project', scope_id: scopeId ?? 1, editable: true, updated_at: now, widgets: mockBoardWidgets('project') },
    { id: 3001, name: '全体数据大板', board_type: 'global', scope_type: 'all', editable: true, updated_at: now, widgets: mockBoardWidgets('global') },
  ]
}

export const MOCK_TEMPLATES: Board[] = [
  { id: 9001, name: '个人默认模板', board_type: 'template', scope_type: 'self', widget_count: 7, widgets: mockBoardWidgets('personal') },
  { id: 9002, name: '专项默认模板', board_type: 'template', scope_type: 'project', widget_count: 6, widgets: mockBoardWidgets('project') },
  { id: 9003, name: '全体大板模板', board_type: 'template', scope_type: 'all', widget_count: 7, widgets: mockBoardWidgets('global') },
]

// ---------- 组件数据 ----------

const RESOURCE_NAMES = [
  'dwd_order_detail', 'dwd_user_profile', 'dws_trade_daily', 'ads_gmv_summary', 'dwd_pay_record',
  'dim_shop_info', 'dwd_log_event', 'dws_retention', 'ads_alert_stat', 'dwd_inventory',
  'dwd_coupon_use', 'dws_user_active', 'ads_funnel', 'dwd_refund_log', 'dim_product',
]

function severityOf(v: number) {
  return v > 0.72 ? 'alert' : v > 0.56 ? 'warn' : v > 0.3 ? 'unknown' : 'ok'
}

export function mockQuery(widgetType: string, config: Record<string, any> = {}): WidgetQueryResult {
  const render = resolveRenderType(widgetType)
  const seed = widgetType + JSON.stringify(config || {}).slice(0, 64)
  const updated_at = new Date().toISOString()
  const days = config?.time_window?.days || 30

  if (render === 'kpi') {
    const metrics: Array<[string, number, number, boolean, string]> = [
      ['resource_total', 32, 0.0625, true, '较上周'],
      ['today_alert', 2, -0.3333, true, '较昨日'],
      ['open_alert', 1, 0, true, '较昨日'],
      ['today_new_alert', 3, 0.5, true, '较昨日'],
      ['check_success_rate', 0.992, 0.004, false, '较昨日'],
      ['todo_task', 5, -0.2, true, '较昨日'],
    ]
    const items = metrics.map(([key, value, delta, delta_pct, delta_label], idx) => ({
      key,
      label: { resource_total: '资源总数', today_alert: '今日异常', open_alert: '未闭环预警', today_new_alert: '今日新增预警', check_success_rate: '巡检成功率', todo_task: '待办任务' }[key as string],
      value,
      delta,
      delta_label,
      delta_pct,
      sparkline: Array.from({ length: 14 }, (_, i) =>
        Math.round(value * (0.75 + rnd(seed + key, i) * 0.5) * (key === 'check_success_rate' ? 10000 : 10)) / (key === 'check_success_rate' ? 10000 : 10),
      ),
      unit: key === 'check_success_rate' ? '%' : '',
      __idx: idx,
    }))
    const wanted: string[] = config?.metrics || []
    const picked = wanted.length ? items.filter((x) => wanted.includes(x.key as string)) : items.slice(0, 4)
    return { type: 'kpi', items: picked.map(({ __idx, ...rest }) => rest), meta: { updated_at } }
  }

  if (render === 'line' || render === 'bar') {
    const n = widgetType.startsWith('trend.alert') ? (config?.time_window?.days ?? 14) : Math.min(days, 90)
    const cats = Array.from({ length: n }, (_, i) => todayISO(i - n + 1))
    const series: any[] = []
    const names = config?.series_mode === 'by_resource'
      ? RESOURCE_NAMES.slice(0, 3)
      : widgetType.startsWith('trend.alert')
        ? ['未更新', '数据波动', '采集异常']
        : ['日增量']
    names.forEach((name, si) => {
      const data = cats.map((d, i) => {
        // 每 11 天插一个空数据点，模拟"断点"（空 != 0）
        if ((i + si * 3) % 23 === 9) return [d, null]
        const v = Math.round((si + 1) * 3200 + rnd(seed + name, i) * 5200)
        return [d, v]
      }) as any
      series.push({ name, data })
    })
    if (config?.show_baseline && !widgetType.startsWith('trend.alert')) {
      series.push({ name: '基线', baseline: true, data: cats.map((d, i) => [d, Math.round(5200 + rnd(seed + 'base', i) * 600)]) })
    }
    if (render === 'bar') {
      const topN = Math.min(config?.top_n || 10, RESOURCE_NAMES.length)
      const rows = RESOURCE_NAMES.slice(0, topN)
        .map((name, i) => ({ name, v: Math.round(1200 + rnd(seed + name, i) * 48000) }))
        .sort((a, b) => (config?.sort === 'asc' ? a.v - b.v : b.v - a.v))
      return { type: 'bar', categories: rows.map((r) => r.name), series: [{ name: '增量', data: rows.map((r) => [r.name, r.v]) }], meta: { unit: 'rows', updated_at } }
    }
    return { type: 'line', x_axis: cats, series, meta: { unit: 'rows', updated_at } }
  }

  if (render === 'pie') {
    let data: Array<{ name: string; value: number }>
    if (widgetType.startsWith('dist.alert_type')) {
      data = [
        { name: '未更新', value: 42 },
        { name: '数据波动', value: 23 },
        { name: '采集异常', value: 7 },
      ]
    } else if (widgetType.startsWith('dist.category')) {
      data = [
        { name: '交易域', value: 16 },
        { name: '用户域', value: 11 },
        { name: '履约域', value: 9 },
        { name: '营销域', value: 6 },
        { name: '财务域', value: 4 },
      ]
    } else if (widgetType.startsWith('dist.task')) {
      data = [
        { name: '进行中', value: 6 },
        { name: '等待中', value: 2 },
        { name: '已解决', value: 14 },
        { name: '草稿', value: 1 },
      ]
    } else {
      data = [
        { name: '正常', value: 286 },
        { name: '预警', value: 14 },
        { name: '未知', value: 6 },
        { name: '停用', value: 4 },
      ]
    }
    return { type: 'pie', data, meta: { unit: '个', updated_at } }
  }

  if (render === 'table') {
    if (widgetType.startsWith('list.task')) {
      const rows = [
        { task_no: 'TSK-20261203-0003', title: '订单明细表未更新排查', status: 'in_progress', priority: 'P1', owner: '张三', due_at: todayISO(1) },
        { task_no: 'TSK-20261202-0011', title: '营销域增量波动确认', status: 'open', priority: 'P2', owner: '李四', due_at: todayISO(2) },
        { task_no: 'TSK-20261202-0007', title: '用户域分区缺失补充', status: 'pending', priority: 'P2', owner: '王五', due_at: todayISO(3) },
        { task_no: 'TSK-20261201-0021', title: '履约域采集失败复检', status: 'in_progress', priority: 'P3', owner: '张三', due_at: todayISO(4) },
      ].slice(0, config?.limit || 6)
      return {
        type: 'table',
        columns: [
          { key: 'task_no', label: '单号' },
          { key: 'title', label: '标题' },
          { key: 'status', label: '状态', type: 'tag' },
          { key: 'priority', label: '级别', type: 'tag', width: 70 },
          { key: 'owner', label: '主责人', width: 80 },
          { key: 'due_at', label: '截止', type: 'time', width: 110 },
        ],
        rows,
        meta: { updated_at },
      }
    }
    const rows = [
      { alert_no: 'ALT-20261203-0006', title: 'dwd_order_detail 今日未更新', resource: 'dwd_order_detail', severity: 'P1', category: 'NO_UPDATE', first_fired_at: new Date(Date.now() - 12 * 60000).toISOString(), status: 'open' },
      { alert_no: 'ALT-20261203-0005', title: 'dws_trade_daily 增量同比下降 68%', resource: 'dws_trade_daily', severity: 'P2', category: 'VOLUME_ABNORMAL', first_fired_at: new Date(Date.now() - 55 * 60000).toISOString(), status: 'acknowledged' },
      { alert_no: 'ALT-20261203-0004', title: 'ads_gmv_summary 采集超时', resource: 'ads_gmv_summary', severity: 'P1', category: 'CHECK_FAILED', first_fired_at: new Date(Date.now() - 90 * 60000).toISOString(), status: 'tasked' },
      { alert_no: 'ALT-20261203-0003', title: 'dwd_pay_record 增量突增 4.2 倍', resource: 'dwd_pay_record', severity: 'P2', category: 'VOLUME_ABNORMAL', first_fired_at: new Date(Date.now() - 150 * 60000).toISOString(), status: 'open' },
      { alert_no: 'ALT-20261202-0019', title: 'dws_retention 今日未更新', resource: 'dws_retention', severity: 'P3', category: 'NO_UPDATE', first_fired_at: new Date(Date.now() - 300 * 60000).toISOString(), status: 'resolved' },
    ].slice(0, config?.limit || 8)
    return {
      type: 'table',
      columns: [
        { key: 'alert_no', label: '单号', width: 150 },
        { key: 'title', label: '内容' },
        { key: 'severity', label: '级别', type: 'tag', width: 70 },
        { key: 'first_fired_at', label: '发生时间', type: 'time', width: 130 },
        { key: 'status', label: '状态', type: 'tag', width: 90 },
      ],
      rows,
      meta: { updated_at },
    }
  }

  if (render === 'grid') {
    const cells: GridCell[] = []
    const groups = config?.group_by === 'none' ? ['全部资源'] : ['trade-mysql', 'user-pg', 'doris-ads']
    groups.forEach((g, gi) => {
      RESOURCE_NAMES.slice(0, 8).forEach((name, i) => {
        cells.push({ id: gi * 100 + i, name: `${name}${gi ? `_${gi}` : ''}`, group: g, state: severityOf(rnd(seed + name, i + gi * 7)), detail: `最近更新 ${todayISO(-((i % 5) + 1))}` })
      })
    })
    return { type: 'grid', cells, meta: { updated_at } }
  }

  // heatmap
  const weeks = config?.weeks || 12
  const total = weeks * 7
  const heatmap = Array.from({ length: total }, (_, i) => {
    const r = rnd(seed, i)
    return { date: todayISO(i - total + 1), value: i % 17 === 11 ? null : Math.round(r * 9.99) }
  })
  return { type: 'heatmap', heatmap, meta: { unit: 'rows', updated_at } }
}
