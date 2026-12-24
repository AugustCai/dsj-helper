<template>
  <!-- KPI：大数字 + 环比 + 迷你 sparkline -->
  <div v-if="type === 'kpi'" class="renderer kpi" :class="{ 'is-tv': tv, 'is-tall': kpiTall }">
    <div v-for="(item, idx) in kpiItems" :key="item.key || idx" class="kpi-cell">
      <div class="kpi-label" :title="item.label">{{ item.label }}</div>
      <div class="kpi-value num" :title="kpiFullText(item)">
        <span v-if="item.value === null || item.value === undefined" class="kpi-null">暂无数据</span>
        <template v-else>{{ formatKpi(item) }}<span v-if="item.unit && item.unit !== '%'" class="kpi-unit">{{ item.unit }}</span></template>
      </div>
      <!-- 只有真的有环比 / 迷你趋势时才占位，避免空白脚注把数字挤出去 -->
      <div v-if="hasFoot(item)" class="kpi-foot">
        <el-tag v-if="item.delta === 0" size="small" effect="plain" class="delta-tag zero">持平</el-tag>
        <el-tag
          v-else-if="item.delta !== null && item.delta !== undefined"
          size="small"
          effect="plain"
          :type="deltaIsGood(item) ? 'success' : 'danger'"
          class="delta-tag"
        >
          <el-icon><Top v-if="item.delta > 0" /><Bottom v-else /></el-icon>
          {{ formatDelta(item) }}
        </el-tag>
        <span v-if="item.delta !== null && item.delta !== undefined" class="kpi-delta-label">{{ item.delta_label || '较上期' }}</span>
        <div v-if="item.sparkline?.length" class="kpi-spark">
          <Sparkline :data="item.sparkline" :color="sparkColor(item)" />
        </div>
      </div>
    </div>
    <div v-if="!kpiItems.length" class="empty-hint">暂无数据</div>
  </div>

  <!-- 折线 / 柱状 / 饼图 / 日历热力：ECharts -->
  <div v-else-if="type === 'line' || type === 'bar' || type === 'pie' || type === 'heatmap'" class="renderer chart">
    <EChart v-if="hasChartData" :option="option" height="100%" class="chart-el" />
    <div v-else class="empty-hint">{{ emptyText }}</div>
  </div>

  <!-- 表格 -->
  <div v-else-if="type === 'table'" class="renderer table-wrap">
    <table v-if="rows.length" class="dtable">
      <thead>
        <tr>
          <th v-for="c in columns" :key="c.key" :style="colStyle(c)" :class="{ right: c.align === 'right' }">
            {{ c.label }}
          </th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(row, ri) in rows" :key="ri" :class="{ clickable: !!rowUrl(row) }" @click="rowUrl(row) && emitRow(row)">
          <td v-for="c in columns" :key="c.key" :class="{ right: c.align === 'right' }">
            <template v-if="c.type === 'tag' && row[c.key] !== null && row[c.key] !== undefined">
              <span class="tag-dot" :style="{ background: tagColor(c.key, row[c.key]) }" />
              {{ tagText(c.key, row[c.key]) }}
            </template>
            <template v-else-if="c.type === 'time' && row[c.key]">{{ fmtTime(row[c.key]) }}</template>
            <template v-else-if="c.type === 'number' && row[c.key] !== null && row[c.key] !== undefined">{{ fmtNumber(row[c.key]) }}</template>
            <template v-else-if="row[c.key] === null || row[c.key] === undefined || row[c.key] === ''"><span class="text-3">—</span></template>
            <template v-else><span :title="String(row[c.key])">{{ row[c.key] }}</span></template>
          </td>
        </tr>
      </tbody>
    </table>
    <div v-else class="empty-hint">{{ emptyText }}</div>
  </div>

  <!-- 状态格子墙 -->
  <div v-else-if="type === 'grid'" class="renderer gridwall">
    <template v-if="gridCells.length">
      <div v-for="g in gridGroups" :key="g.name" class="gridwall-group">
        <div class="gridwall-title">{{ g.name }} <span class="text-3">· {{ g.cells.length }}</span></div>
        <div class="gridwall-cells">
          <el-tooltip
            v-for="cell in g.cells"
            :key="cell.id ?? cell.name"
            placement="top"
            :show-after="120"
            popper-class="dsj-grid-tip"
          >
            <template #content>
              <div class="tip-name">{{ cell.name }}</div>
              <div class="tip-line">状态：{{ stateLabel(cell.state) }}</div>
              <div v-if="cell.detail" class="tip-line">{{ cell.detail }}</div>
            </template>
            <div class="cell" :style="{ background: stateColor(cell.state) }" @click="onCellClick(cell)" />
          </el-tooltip>
        </div>
      </div>
      <div class="gridwall-legend">
        <span v-for="s in stateLegend" :key="s.value" class="legend-item">
          <i class="dot" :style="{ background: s.color }" />{{ s.label }}
        </span>
      </div>
    </template>
    <div v-else class="empty-hint">{{ emptyText }}</div>
  </div>

  <div v-else class="empty-hint">不支持的组件类型：{{ rawType }}</div>
</template>

<script setup lang="ts">
/**
 * 组件渲染器：按后端返回的 type 分派（kpi/line/bar/pie/table/grid/heatmap）。
 * 口径（docs/08 §8）：空数据一律显示「暂无数据」，0 与空严格区分。
 */
import { Bottom, Top } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useRouter } from 'vue-router'

import type { KpiItem, SeriesItem, TableColumn, WidgetQueryResult } from '@/api/board'
import { RESOURCE_STATES, TASK_PRIORITY_META, taskPriorityLabel } from '@/utils/constants'
import { fmtNumber, fmtTime } from '@/utils/format'

import EChart from '@/components/charts/EChart.vue'
import Sparkline from './Sparkline.vue'

const router = useRouter()

const props = withDefaults(
  defineProps<{
    data: WidgetQueryResult | null
    widgetType?: string
    /** 大屏模式：放大字号 */
    tv?: boolean
    /** 深色主题（全体大板） */
    dark?: boolean
  }>(),
  { tv: false, dark: false },
)

const emit = defineEmits<{
  (e: 'drill', payload: { filter: Record<string, any>; title?: string }): void
}>()

const rawType = computed(() => props.data?.type || '')
const type = computed(() => props.data?.type || '')

const meta = computed(() => props.data?.meta || {})

/** KPI 数量多时允许两行排布（卡高时更易读），并据此调整数字字号 */
const kpiTall = computed(() => kpiItems.value.length > 4)
const unit = computed(() => meta.value.unit || '')

const PALETTE = ['#2F6BFF', '#16A34A', '#F59E0B', '#DC2626', '#7C3AED', '#0891B2', '#EA580C', '#6B7280']

// ---------------- KPI ----------------
const kpiItems = computed<KpiItem[]>(() => {
  const d = props.data
  if (!d) return []
  if (d.items?.length) {
    // 显式映射，避免后端 items 的可选字段与 KpiItem 宽松类型不一致
    return d.items.map((it) => ({
      key: it.key,
      label: it.label,
      value: it.value,
      unit: it.unit,
      delta: it.delta,
      delta_label: it.delta_label,
      delta_pct: it.delta_pct,
      sparkline: it.sparkline,
    }))
  }
  if (d.value !== undefined) {
    const label = String(meta.value.label ?? '')
    return [{ key: 'value', label, value: d.value as number | null, delta: d.delta, sparkline: d.sparkline }]
  }
  return []
})

function formatKpi(item: KpiItem) {
  const v = item.value as number
  if (item.unit === '%' || (Math.abs(v) <= 1 && /rate|success|率/.test(String(item.key || item.label)))) {
    return `${(v * 100).toFixed(1)}%`
  }
  return fmtNumber(v)
}

/** 该项是否有脚注内容（环比 / 迷你趋势）；都没有就不渲染脚注行，避免挤压主数字 */
function hasFoot(item: KpiItem) {
  return item.delta !== null && item.delta !== undefined ? true : !!item.sparkline?.length
}

/** 悬浮提示：完整数值 + 单位（防止大数字被截断后看不全） */
function kpiFullText(item: KpiItem) {
  if (item.value === null || item.value === undefined) return `${item.label || ''}：暂无数据`
  const v = item.unit === '%' ? `${(Number(item.value) * 100).toFixed(1)}%` : `${fmtNumber(item.value)}${item.unit || ''}`
  return `${item.label || ''}：${v}`
}

function formatDelta(item: KpiItem) {
  const d = item.delta as number
  const abs = `${d > 0 ? '+' : ''}${Math.abs(d)}`
  if (item.delta_pct === true || (item.delta_pct === undefined && Math.abs(d) <= 1 && d !== 0)) {
    return `${d > 0 ? '+' : ''}${(d * 100).toFixed(1)}%`
  }
  return abs
}

/** 「多」是否就好：预警/异常类指标下降是好事 */
function deltaIsGood(item: KpiItem) {
  const key = String(item.key || '')
  const inverse = /alert|abnormal|fail|error|异常|预警|失败/.test(key)
  const d = item.delta || 0
  return inverse ? d <= 0 : d >= 0
}

function sparkColor(item: KpiItem) {
  if (item.delta === null || item.delta === undefined || item.delta === 0) return '#9CA3AF'
  return deltaIsGood(item) ? '#16A34A' : '#DC2626'
}

// ---------------- 图表 ----------------
const seriesList = computed(() => props.data?.series || [])

function seriesPoints(s: SeriesItem | Record<string, any>) {
  return ((s.data || []) as any[]).filter((v) => Array.isArray(v)) as Array<[string | number, number | null]>
}

const hasAnyPoint = computed(() => {
  if (type.value === 'pie') return !!props.data?.data?.some((d) => d.value !== null && d.value !== undefined)
  if (type.value === 'heatmap') return !!heatPoints.value.length
  return seriesList.value.some((s) => seriesPoints(s).some((p) => p[1] !== null && p[1] !== undefined))
})

const hasChartData = computed(() => !!props.data?.option || hasAnyPoint.value)

const emptyText = computed(() => (props.data ? '暂无数据' : '暂无数据'))

const heatPoints = computed(() => {
  const d = props.data
  if (!d) return [] as Array<[string, number | null]>
  if (d.calendar?.length) return d.calendar
  if (d.heatmap?.length) return d.heatmap.map((h) => [h.date, h.value] as [string, number | null])
  return [] as Array<[string, number | null]>
})

const axisTextColor = computed(() => (props.dark ? '#94A3B8' : '#6B7280'))
const splitLineColor = computed(() => (props.dark ? 'rgba(148,163,184,.16)' : '#EEF1F5'))

const option = computed<Record<string, any>>(() => {
  const d = props.data
  if (!d) return {}
  if (d.option) return d.option
  const t = type.value

  if (t === 'pie') {
    const data = (d.data || []).map((x) => ({ name: x.name, value: x.value ?? null }))
    const donut = props.widgetType?.includes('donut') || props.widgetType?.includes('state') || props.widgetType?.includes('task') || data.length > 0
    return {
      color: PALETTE,
      tooltip: { trigger: 'item', valueFormatter: (v: any) => (v === null || v === undefined ? '暂无数据' : fmtNumber(v)) },
      legend: {
        orient: props.tv ? 'vertical' : 'horizontal',
        right: props.tv ? '4%' : 'auto',
        top: props.tv ? 'middle' : 'bottom',
        textStyle: { color: axisTextColor.value, fontSize: props.tv ? 16 : 12 },
        itemWidth: 10,
        itemHeight: 10,
      },
      series: [
        {
          type: 'pie',
          radius: donut ? ['46%', '70%'] : '68%',
          center: props.tv ? ['32%', '50%'] : ['50%', '46%'],
          avoidLabelOverlap: true,
          itemStyle: { borderColor: props.dark ? '#0B1220' : '#fff', borderWidth: 2 },
          label: { show: false },
          emphasis: { label: { show: true, fontSize: props.tv ? 18 : 13, fontWeight: 600, formatter: '{b}\n{d}%' } },
          data,
        },
      ],
    }
  }

  if (t === 'heatmap') {
    const points = heatPoints.value
    const max = d.max ?? Math.max(1, ...points.map((p) => p[1] || 0))
    const years = Array.from(new Set(points.map((p) => String(p[0]).slice(0, 4))))
    const range = (props.data as any)?.date_range as [string, string] | undefined
    const from = String(range?.[0] || points[0]?.[0] || '')
    const to = String(range?.[1] || points[points.length - 1]?.[0] || '')
    return {
      tooltip: {
        formatter: (p: any) => {
          const v = p.data?.[1]
          return `${p.data?.[0]}<br/>${v === null || v === undefined ? '暂无数据' : fmtNumber(v) + (unit.value ? ` ${unit.value}` : '')}`
        },
      },
      visualMap: {
        min: 0,
        max,
        calculable: false,
        orient: 'horizontal',
        right: 0,
        top: 0,
        itemWidth: 10,
        itemHeight: 90,
        textStyle: { color: axisTextColor.value, fontSize: props.tv ? 14 : 11 },
        inRange: { color: props.dark ? ['#1E293B', '#1D4ED8', '#60A5FA', '#BAE6FD'] : ['#EBF1FF', '#9DB8FF', '#2F6BFF', '#153FCC'] },
      },
      calendar: {
        top: 46,
        left: 34,
        right: 12,
        bottom: 6,
        range: from && to ? (from.slice(0, 4) === to.slice(0, 4) ? [from.slice(0, 4)] : [from, to]) : years.length ? years : undefined,
        cellSize: ['auto', props.tv ? 22 : 12],
        splitLine: { show: false },
        itemStyle: { borderWidth: 2, borderColor: props.dark ? '#0B1220' : '#fff' },
        yearLabel: { show: years.length > 1, color: axisTextColor.value, fontSize: 11 },
        dayLabel: { color: axisTextColor.value, fontSize: props.tv ? 12 : 10, firstDay: 1, nameMap: 'ZH' },
        monthLabel: { color: axisTextColor.value, fontSize: props.tv ? 12 : 10, nameMap: 'ZH' },
      },
      series: [{ type: 'heatmap', coordinateSystem: 'calendar', data: points }],
    }
  }

  // line / bar
  const isBar = t === 'bar'
  const firstPoints = seriesPoints(seriesList.value[0] || {})
  const catNames = (d.x_axis || d.categories || firstPoints.map((p) => p[0])) as Array<string | number>
  // 横排柱：纯排行数据（无时间轴）时横向展示
  const horizontal = isBar && !d.x_axis && catNames.length > 0 && !catNames.some((c) => /^\d{4}-\d{2}/.test(String(c)))
  const series: any[] = seriesList.value.map((s, i) => {
    const color = PALETTE[i % PALETTE.length]
    const pts = seriesPoints(s)
    const values = pts.length ? pts.map((p) => p[1]) : catNames.map(() => null)
    if (s.baseline) {
      return {
        name: s.name,
        type: 'line',
        showSymbol: false,
        data: values,
        connectNulls: false,
        silent: true,
        lineStyle: { type: 'dashed', width: 1.5, color: props.dark ? '#64748B' : '#9CA3AF' },
        itemStyle: { color: props.dark ? '#64748B' : '#9CA3AF' },
      }
    }
    if (isBar) {
      return {
        name: s.name,
        type: 'bar',
        data: values,
        barMaxWidth: 18,
        itemStyle: { color, borderRadius: horizontal ? [0, 3, 3, 0] : [3, 3, 0, 0] },
        emphasis: { focus: 'series' },
      }
    }
    return {
      name: s.name,
      type: 'line',
      showSymbol: false,
      data: values,
      // connectNulls=false：空数据显示断点（docs/08 §8）
      connectNulls: false,
      smooth: 0.25,
      lineStyle: { width: 2, color },
      itemStyle: { color },
      areaStyle: seriesList.value.length <= 2 ? { opacity: 0.12 } : undefined,
      emphasis: { focus: 'series' },
    }
  })
  return {
    color: PALETTE,
    grid: { left: 8, right: 16, top: series.length > 1 ? 30 : 14, bottom: 4, containLabel: true },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: isBar ? 'shadow' : 'line' },
      valueFormatter: (v: any) => (v === null || v === undefined ? '暂无数据' : `${fmtNumber(v)}${unit.value ? ' ' + unit.value : ''}`),
    },
    legend: {
      show: series.length > 1,
      top: 0,
      right: 0,
      icon: 'roundRect',
      itemWidth: 10,
      itemHeight: 3,
      textStyle: { color: axisTextColor.value, fontSize: props.tv ? 15 : 12 },
    },
    xAxis: horizontal
      ? {
          type: 'value',
          axisLabel: { color: axisTextColor.value, fontSize: props.tv ? 13 : 11 },
          splitLine: { lineStyle: { color: splitLineColor.value } },
        }
      : {
          type: 'category',
          data: catNames,
          axisLine: { lineStyle: { color: splitLineColor.value } },
          axisTick: { show: false },
          axisLabel: { color: axisTextColor.value, fontSize: props.tv ? 13 : 11, hideOverlap: true },
        },
    yAxis: horizontal
      ? {
          type: 'category',
          data: catNames,
          inverse: true,
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: { color: axisTextColor.value, fontSize: props.tv ? 14 : 11, width: props.tv ? 220 : 110, overflow: 'truncate' },
        }
      : {
          type: 'value',
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: { color: axisTextColor.value, fontSize: props.tv ? 13 : 11 },
          splitLine: { lineStyle: { color: splitLineColor.value } },
        },
    series,
  }
})

// ---------------- 表格 ----------------
const columns = computed<TableColumn[]>(() => {
  const d = props.data
  if (d?.columns?.length) return d.columns
  const rows = d?.rows || []
  if (!rows.length) return []
  // 后端未给列定义时，用第一行推导（保持列顺序）
  return Object.keys(rows[0]).map((k) => ({ key: k, label: k }))
})

const rows = computed<Record<string, any>[]>(() => props.data?.rows || [])

/**
 * 列宽：后端 width 只是「参考宽度」，卡片宽度通常远小于表格自然宽度，
 * 写死 min-width 会让窄卡片里出现大量横向滚动 → 这里不再设置，交给表格自适应。
 */
function colStyle(_c: TableColumn) {
  return undefined
}

function rowUrl(row: Record<string, any>) {
  if (row.alert_no) return `/alert/list?keyword=${encodeURIComponent(row.alert_no)}`
  if (row.task_no) return `/task/all?keyword=${encodeURIComponent(row.task_no)}`
  return ''
}

function emitRow(row: Record<string, any>) {
  // 走 SPA 路由，避免整页刷新（hash 模式）
  const url = rowUrl(row)
  if (url) router.push(url)
}

function tagColor(key: string, v: any) {
  const s = String(v)
  if (key === 'state') return stateColor(s)
  if (key === 'severity') return s === 'P1' ? '#DC2626' : s === 'P2' ? '#F59E0B' : '#2F6BFF'
  if (key === 'priority') return TASK_PRIORITY_META[s]?.color || '#6B7280'
  if (key === 'status') {
    const map: Record<string, string> = {
      open: '#DC2626',
      acknowledged: '#F59E0B',
      tasked: '#2F6BFF',
      resolved: '#16A34A',
      silenced: '#9CA3AF',
      closed: '#9CA3AF',
      draft: '#9CA3AF',
      in_progress: '#2F6BFF',
      pending: '#7C3AED',
    }
    return map[s] || '#6B7280'
  }
  const st = RESOURCE_STATES.find((x) => x.value === s)
  return st?.color || '#6B7280'
}

const TAG_TEXT: Record<string, string> = {
  open: '未处理',
  acknowledged: '已认领',
  tasked: '已转任务',
  resolved: '已关闭',
  silenced: '已静默',
  closed: '已关闭',
  draft: '草稿',
  in_progress: '进行中',
  pending: '等待',
}

function tagText(key: string, v: any) {
  const s = String(v)
  if (key === 'severity') return s
  if (key === 'priority') return taskPriorityLabel(s)
  if (key === 'state') return stateLabel(s)
  return TAG_TEXT[s] || s
}

// ---------------- 状态格子墙 ----------------
const gridCells = computed(() => props.data?.cells || [])

const gridGroups = computed(() => {
  const map = new Map<string, typeof gridCells.value>()
  for (const c of gridCells.value) {
    const g = c.group || ''
    if (!map.has(g)) map.set(g, [])
    map.get(g)!.push(c)
  }
  return Array.from(map.entries()).map(([name, cells]) => ({ name, cells }))
})

const stateLegend = RESOURCE_STATES

function stateColor(state?: string) {
  return RESOURCE_STATES.find((s) => s.value === state)?.color || '#9CA3AF'
}

function stateLabel(state?: string) {
  if (!state) return '未知'
  const found = RESOURCE_STATES.find((s) => s.value === state)
  if (found) return found.label
  return state
}

function onCellClick(cell: { name: string; group?: string; id?: number | string }) {
  emit('drill', { filter: { keyword: cell.name }, title: cell.name })
}
</script>

<style scoped>
.renderer {
  width: 100%;
  height: 100%;
  min-height: 0;
  container-type: size;
}
.empty-hint {
  height: 100%;
  min-height: 72px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--dsj-text-3);
  font-size: 12px;
  letter-spacing: 0.02em;
}

/* ---------- KPI ---------- */
/* 自适应栅格：按卡片宽度自动决定一行几个；内容竖直居中，绝不裁掉数字 */
.kpi {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 2px 18px;
  align-content: center;
  align-items: center;
  padding: 0 2px;
  overflow: hidden;
}
.kpi.is-tall {
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 0 18px;
}
.kpi-cell {
  min-width: 0;
  padding: 2px 6px;
  border-left: 2px solid transparent;
  border-radius: 4px;
  transition: border-color 0.15s ease;
  display: flex;
  flex-direction: column;
  justify-content: center;
}
.kpi-cell:hover {
  border-left-color: var(--dsj-primary);
  background: rgba(47, 107, 255, 0.03);
}
.kpi-label {
  font-size: 12px;
  color: var(--dsj-text-2);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.kpi-value {
  font-weight: 600;
  line-height: 1.12;
  color: var(--dsj-text-1);
  margin-top: 1px;
  letter-spacing: -0.01em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  font-size: clamp(20px, 26cqi, 30px);
}
.kpi.is-tall .kpi-value {
  font-size: clamp(18px, 20cqi, 26px);
}
.kpi-null {
  font-size: 14px;
  font-weight: 400;
  color: var(--dsj-text-3);
}
.kpi-unit {
  font-size: 13px;
  font-weight: 400;
  color: var(--dsj-text-2);
  margin-left: 3px;
}
.kpi-foot {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 2px;
  min-height: 18px;
}
.delta-tag {
  padding: 0 5px;
  height: 18px;
  line-height: 16px;
  font-size: 11px;
  border-radius: 4px;
}
.delta-tag.zero {
  color: var(--dsj-text-3);
}
.delta-tag :deep(.el-icon) {
  font-size: 10px;
  margin-right: 1px;
  vertical-align: -1px;
}
.kpi-delta-label {
  font-size: 11px;
  color: var(--dsj-text-3);
  white-space: nowrap;
}
.kpi-nodata {
  color: var(--dsj-text-3);
  font-size: 12px;
}
.kpi-spark {
  flex: 1;
  min-width: 32px;
  max-width: 120px;
  height: 22px;
  margin-left: auto;
}
/* 大屏与窄卡兜底 */
.is-tv .kpi { grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); }
.is-tv .kpi-label { font-size: 16px; }
.is-tv .kpi-value { font-size: 44px; }
.is-tv .kpi-delta-label { font-size: 14px; }
.is-tv .kpi-spark { height: 34px; max-width: 180px; }

/* ---------- 图表 ---------- */
.chart {
  display: flex;
}
.chart-el {
  flex: 1;
  width: 100%;
  height: 100% !important;
}
.chart-el :deep(> div) {
  height: 100% !important;
}

/* ---------- 表格 ---------- */
.table-wrap {
  overflow: auto;
}
.dtable {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
}
.dtable {
  table-layout: auto;
}
.dtable th {
  position: sticky;
  top: 0;
  z-index: 1;
  text-align: left;
  font-weight: 600;
  color: var(--dsj-text-2);
  background: #fafbfc;
  padding: 6px 6px;
  border-bottom: 1px solid var(--dsj-border);
  white-space: nowrap;
  font-size: 12px;
}
.dtable td {
  padding: 6px 6px;
  border-bottom: 1px solid #f2f4f7;
  color: var(--dsj-text-1);
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dtable tbody tr:last-child td { border-bottom: none; }
.dtable tbody tr.clickable { cursor: pointer; }
.dtable tbody tr.clickable:hover td { background: var(--dsj-primary-soft); }
.dtable .right { text-align: right; }
.tag-dot {
  display: inline-block;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  margin-right: 5px;
  vertical-align: 1px;
}

/* ---------- 状态格子墙 ---------- */
.gridwall {
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.gridwall-group-title,
.gridwall-title {
  font-size: 11px;
  color: var(--dsj-text-3);
  margin-bottom: 4px;
  letter-spacing: 0.02em;
}
.gridwall-cells {
  display: flex;
  flex-wrap: wrap;
  gap: 3px;
}
.cell {
  width: 14px;
  height: 14px;
  border-radius: 3px;
  cursor: pointer;
  transition: transform 0.12s ease, box-shadow 0.12s ease;
}
.cell:hover {
  transform: scale(1.25);
  box-shadow: 0 0 0 2px rgba(47, 107, 255, 0.35);
}
.gridwall-legend {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: auto;
  padding-top: 4px;
  font-size: 11px;
  color: var(--dsj-text-3);
}
.legend-item { display: inline-flex; align-items: center; gap: 4px; }
.legend-item .dot { width: 8px; height: 8px; border-radius: 2px; display: inline-block; }
</style>

<style>
.dsj-grid-tip .tip-name {
  font-weight: 600;
  margin-bottom: 2px;
}
.dsj-grid-tip .tip-line {
  font-size: 12px;
  color: #d1d5db;
}
</style>
