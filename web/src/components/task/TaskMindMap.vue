<template>
  <div ref="wrap" class="mindmap-wrap">
    <!-- 窄屏降级：同一份数据、同一套配色，只换渲染方式（容器 < narrowBreakpoint 时切列表式） -->
    <el-tree
      v-if="narrow"
      :data="treeData"
      node-key="id"
      :props="treeProps"
      :default-expand-all="treeDepth === -1"
      class="mindmap-tree"
    >
      <template #default="{ data }">
        <div class="tree-node" :class="`depth-${data.__depth ?? 0}`">
          <span class="dot" :style="{ background: nodeDotColor(data) }" />
          <span class="node-label" :class="{ l1: (data.__depth ?? 0) === 1 }">{{ data.label }}</span>
          <span v-if="isLeaf(data)" class="node-meta">
            <el-progress
              :percentage="Number(data.progress) || 0"
              :stroke-width="6"
              :show-text="false"
              style="width: 64px"
            />
            <span class="pct">{{ data.progress }}%</span>
            <span v-if="data.overdue" class="warn">⚠ 逾期</span>
            <span v-if="data.pinned" class="pin">★</span>
          </span>
          <span v-else class="node-count">
            {{ data.total }}
            <template v-if="data.overdue"><span class="warn">⚠{{ data.overdue }}</span></template>
            <span class="pct">{{ data.progress }}%</span>
          </span>
        </div>
      </template>
    </el-tree>

    <!-- 宽屏：ECharts tree -->
    <template v-else>
      <EChart v-if="root" :option="option" height="100%" class="mindmap-chart" @ready="onReady" @click="onChartClick" />
      <EmptyState v-else description="当前范围内暂无任务" />
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * 任务导图**纯渲染组件**（docs/21 §4.4）。
 *
 * 职责边界（不可越界）：
 * - ✅ 只做「后端树数据 → ECharts option」的映射，以及窄屏时的列表式降级；
 * - ❌ **不发请求**（数据由父组件传入）；
 * - ❌ **不判断业务规则**（什么算逾期、进度多少、是什么颜色，全部由后端字段决定）；
 * - ❌ **不碰 router**（点击只 `emit`，跳转由父组件做）。
 *
 * 约定继承 `TaskFlowChart.vue`：纯展示组件，不内置业务判定。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import * as echarts from 'echarts'
import EChart from '@/components/charts/EChart.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { fmtDate } from '@/utils/format'
import { SEVERITY_COLORS, statusHex } from '@/utils/constants'
import type { MapLeaf, MapNode } from '@/api/taskMap'

type TreeNode = MapNode | MapLeaf

const props = withDefaults(
  defineProps<{
    root: MapNode | null
    /** 展开深度：3=默认 / -1=全部展开 / 0=全部收起（ECharts initialTreeDepth 语义） */
    treeDepth?: number
    /** 容器宽度低于此值切列表式（docs/21 §7.4.1：1366 笔记本图表区仅约 1100px） */
    narrowBreakpoint?: number
  }>(),
  { treeDepth: 3, narrowBreakpoint: 1100 },
)

const emit = defineEmits<{
  (e: 'node-click', leaf: MapLeaf): void
  (e: 'leaf-more', payload: { node: MapNode; count: number }): void
  (e: 'chart-ready', chart: echarts.ECharts): void
  /** 渲染模式变化（true=列表式降级），父组件据此禁用「导出 PNG」 */
  (e: 'narrow-change', narrow: boolean): void
}>()

const wrap = ref<HTMLDivElement>()
const narrow = ref(false)

/* ---------------------------------------------------------------- 窄屏检测 */
let ro: ResizeObserver | null = null
onMounted(() => {
  if (!wrap.value) return
  ro = new ResizeObserver(([entry]) => {
    const next = entry.contentRect.width < props.narrowBreakpoint
    if (next !== narrow.value) {
      narrow.value = next
      emit('narrow-change', next)
    }
  })
  ro.observe(wrap.value)
  narrow.value = wrap.value.clientWidth < props.narrowBreakpoint
  emit('narrow-change', narrow.value)
})
onBeforeUnmount(() => ro?.disconnect())

/* ---------------------------------------------------------------- 类型守卫 */
function isLeaf(n: TreeNode): n is MapLeaf {
  return (n as MapLeaf).task_id !== undefined
}

/** 状态节点（L4）才有 `status`；L1~L3 用主色 */
function nodeDotColor(n: TreeNode): string {
  if (isLeaf(n)) return statusHex(n.status)
  const status = (n as MapNode).status
  if (status) return statusHex(status)
  const prio = (n as MapNode).priority
  if (prio) return SEVERITY_COLORS[prio] || '#2f6bff'
  return '#2f6bff'
}

/* ---------------------------------------------------------------- 列表式降级数据 */
const treeProps = { label: 'label', children: 'children' }

/** 给节点补 `__depth`（el-tree 插槽拿不到层级），并从后端树里剔除"查看更多"占位 */
const treeData = computed(() => {
  const mark = (nodes: TreeNode[], depth: number): TreeNode[] =>
    nodes.map((n) => {
      const copy: Record<string, unknown> = { ...n, __depth: depth }
      const kids = (n as MapNode).children
      if (kids?.length) copy.children = mark(kids as TreeNode[], depth + 1)
      return copy as unknown as TreeNode
    })
  return props.root?.children?.length ? mark(props.root.children as TreeNode[], 1) : []
})

/* ---------------------------------------------------------------- ECharts option */
/**
 * 把后端树映射成 ECharts tree 数据。
 *
 * - 节点 `id` 直接用后端路径式 id（`type:` / `cat:` / `prio:` / `status:` / `task:`），
 *   可用作"记住展开状态"的 key；
 * - 富文本 `label.rich`：标题 + 计数/进度 + ⚠/★；
 * - L4 节点若 `leaf_truncated`，追加一个"查看更多"伪叶子（点击抛 `leaf-more` 交给父组件跳转）。
 */
function toEchartsNode(n: TreeNode, depth: number): Record<string, unknown> {
  if (isLeaf(n)) {
    return {
      name: n.label,
      id: n.id,
      taskId: n.task_id,
      leaf: n, // 供 tooltip / 点击取完整信息
      depth,
      label: {
        formatter: [
          `{name|${truncate(n.label, 18)}}`,
          `{progress|${n.progress}%}`,
          n.overdue ? '{warn|⚠}' : '',
          n.pinned ? '{pin|★}' : '',
        ].join(' '),
        rich: RICH,
      },
      itemStyle: { color: nodeDotColor(n), borderWidth: n.overdue ? 2 : 0, borderColor: '#dc2626' },
    }
  }

  const node = n as MapNode
  const kids: Record<string, unknown>[] = (node.children || []).map((c) => toEchartsNode(c as TreeNode, depth + 1))
  if (node.leaf_truncated) {
    kids.push({
      name: `查看更多 ${node.leaf_total} 条`,
      id: `${node.id}:more`,
      leafMore: { nodeId: node.id },
      label: { formatter: `{more|查看更多 ${node.leaf_total} 条 →}`, rich: RICH },
      itemStyle: { color: '#9ca3af' },
    })
  }

  return {
    name: node.label,
    id: node.id,
    depth,
    nodeRef: node,
    label: {
      formatter: [
        depth === 1 ? `{nameL1|${node.label}}` : `{name|${truncate(node.label, 16)}}`,
        `{count|${node.total}}`,
        node.overdue ? `{warn|⚠${node.overdue}}` : '',
        `{progress|${node.progress}%}`,
      ].join(' '),
      rich: RICH,
    },
    itemStyle: { color: nodeDotColor(node) },
    children: kids,
  }
}

const RICH = {
  name: { fontSize: 12, color: '#111827' },
  nameL1: { fontSize: 15, fontWeight: 'bold', color: '#2f6bff' },
  count: { fontSize: 11, color: '#6b7280' },
  progress: { fontSize: 11, color: '#2f6bff' },
  warn: { fontSize: 12, color: '#dc2626' },
  pin: { fontSize: 12, color: '#d97706' },
  more: { fontSize: 12, color: '#2563eb' },
} as const

function truncate(s: string, n: number): string {
  const v = (s || '').trim()
  return v.length > n ? `${v.slice(0, n)}…` : v
}

/** tooltip 是 HTML 字符串，标题里含用户输入，必须转义（否则任务标题里的 `<` 会破版或被当标签） */
function escapeHtml(s: string): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c] as string)
}

const option = computed<echarts.EChartsCoreOption>(() => {
  if (!props.root) return {}
  return {
    // animation 关闭：汇报截图不等人，且切换筛选时不卡（docs/21 §7.4）
    animation: false,
    progressive: 0,
    tooltip: {
      trigger: 'item',
      confine: true,
      formatter: (p: any) => {
        const d = p.data || {}
        const leaf = d.leaf as MapLeaf | undefined
        if (leaf) {
          // 全部字段来自后端，前端只做排版（§4.4 职责边界）
          const due = leaf.due_at ? fmtDate(leaf.due_at) : '未设置'
          return [
            `<b>${leaf.task_no}</b> ${escapeHtml(leaf.label)}`,
            `状态：${leaf.status_label}`,
            `进度：${leaf.progress}%`,
            `截止：${due}${leaf.overdue ? ' <span style="color:#dc2626">（逾期）</span>' : ''}`,
            `处理人：${leaf.assignee_name || '未指派'}`,
            `分类：${leaf.category_path}`,
          ].join('<br/>')
        }
        const node = d.nodeRef as MapNode | undefined
        if (node) {
          return [
            `<b>${escapeHtml(node.label)}</b>`,
            `共 ${node.total} 条：未闭环 ${node.open} / 待确认 ${node.resolved} / 已关闭 ${node.done}`,
            `逾期 ${node.overdue} · 平均进度 ${node.progress}%`,
          ].join('<br/>')
        }
        return escapeHtml(String(d.name ?? ''))
      },
    },
    series: [
      {
        type: 'tree',
        orient: 'LR',
        roam: true,
        initialTreeDepth: props.treeDepth,
        // 直角折线：curveness>0 的曲线会让 5 层树糊成一团
        lineStyle: { color: '#d0d5dd', width: 1, curveness: 0 },
        symbol: 'circle',
        symbolSize: 7,
        expandAndCollapse: true,
        emphasis: { focus: 'descendant' },
        left: 24,
        right: 160,
        top: 12,
        bottom: 12,
        data: (props.root.children || []).map((c) => toEchartsNode(c as TreeNode, 1)),
      },
    ],
  }
})

/* ---------------------------------------------------------------- 事件 */
const chartRef = ref<echarts.ECharts | null>(null)

function onReady(c: echarts.ECharts) {
  chartRef.value = c
  emit('chart-ready', c)
}

/** EChart 组件透传的 ECharts click 事件 */
function onChartClick(params: unknown) {
  const data = (params as { data?: Record<string, unknown> } | undefined)?.data
  if (!data) return
  if (data.taskId !== undefined) {
    // 找到对应的叶子对象抛给父组件（父组件负责路由跳转）
    const leaf = findLeaf(props.root, Number(data.taskId))
    if (leaf) emit('node-click', leaf)
    return
  }
  const more = data.leafMore as { nodeId: string } | undefined
  if (more) {
    const node = findNode(props.root, more.nodeId)
    if (node) emit('leaf-more', { node: node as MapNode, count: Number((node as MapNode).leaf_total) || 0 })
  }
}

function findLeaf(root: MapNode | null, taskId: number): MapLeaf | null {
  if (!root) return null
  for (const c of root.children || []) {
    if (isLeaf(c)) {
      if (c.task_id === taskId) return c
    } else {
      const hit = findLeaf(c as MapNode, taskId)
      if (hit) return hit
    }
  }
  return null
}

function findNode(root: MapNode | null, id: string): MapNode | MapLeaf | null {
  if (!root) return null
  for (const c of root.children || []) {
    if (c.id === id) return c
    if (!isLeaf(c)) {
      const hit = findNode(c as MapNode, id)
      if (hit) return hit
    }
  }
  return null
}
</script>

<style scoped>
.mindmap-wrap { width: 100%; height: 100%; min-height: 420px; }
.mindmap-chart { width: 100%; height: 100%; }
.mindmap-tree {
  --el-tree-node-hover-bg-color: var(--dsj-primary-soft, #eaf0ff);
  padding: 4px 8px;
  max-height: 62vh;
  overflow: auto;
}
.tree-node { display: flex; align-items: center; gap: 8px; width: 100%; padding-right: 8px; }
.dot { width: 7px; height: 7px; border-radius: 50%; flex: 0 0 auto; }
.node-label { font-size: 13px; color: var(--dsj-text-1); }
.node-label.l1 { font-weight: 600; color: var(--dsj-primary); font-size: 14px; }
.node-meta { display: inline-flex; align-items: center; gap: 6px; margin-left: auto; }
.node-count { margin-left: auto; font-size: 12px; color: var(--dsj-text-3); display: inline-flex; gap: 6px; }
.pct { color: var(--dsj-primary); font-variant-numeric: tabular-nums; }
.warn { color: var(--dsj-danger); }
.pin { color: #d97706; }
</style>
