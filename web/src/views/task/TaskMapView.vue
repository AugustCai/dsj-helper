<template>
  <PageContainer title="任务导图" subtitle="任务全景只读视图：一级分类 → 二级分类 → 优先级 → 状态 → 任务；点节点进详情">
    <template #extra>
      <el-radio-group v-model="scope" size="small" @change="onFilterChange">
        <el-radio-button value="mine">与我有关</el-radio-button>
        <el-radio-button v-if="canSeeAll" value="all">全部任务</el-radio-button>
      </el-radio-group>

      <el-select v-model="range" size="small" style="width: 128px" @change="onRangeChange">
        <el-option v-for="r in RANGE_OPTIONS" :key="r.value" :label="r.label" :value="r.value">
          <div class="opt-row">
            <span>{{ r.label }}</span>
            <span class="opt-help">{{ r.help }}</span>
          </div>
        </el-option>
      </el-select>

      <el-date-picker
        v-if="range === 'custom'"
        v-model="customRange"
        type="daterange"
        size="small"
        value-format="YYYY-MM-DD"
        start-placeholder="开始"
        end-placeholder="结束"
        style="width: 240px"
        @change="reload"
      />

      <el-select v-model="taskType" size="small" style="width: 116px" @change="reload">
        <el-option v-for="t in TYPE_OPTIONS" :key="t.value" :label="t.label" :value="t.value" />
      </el-select>

      <el-button-group>
        <el-button size="small" @click="treeDepth = -1">全部展开</el-button>
        <el-button size="small" @click="treeDepth = 0">全部收起</el-button>
      </el-button-group>
      <el-button size="small" :disabled="isNarrow" :title="isNarrow ? '列表视图下不支持导出' : ''" @click="exportPng">
        导出 PNG
      </el-button>
      <el-button size="small" @click="copyOutline">复制大纲</el-button>
      <el-button size="small" :loading="loading" @click="reload">刷新</el-button>
    </template>

    <!-- 截断提示（两种截断分开提示，§5.2） -->
    <el-alert
      v-if="data?.truncated"
      type="warning"
      show-icon
      :closable="false"
      title="数据已截断"
      description="当前范围任务过多，仅统计了最近的 500 条。请缩小时间窗或范围后再查看。"
      style="margin-bottom: 12px"
    />

    <TaskMapKpiBar v-if="data" :kpi="data.kpi" />

    <el-card class="map-card" shadow="never">
      <TaskMindMap
        :root="data?.root || null"
        :tree-depth="treeDepth"
        :narrow-breakpoint="NARROW_BREAKPOINT"
        v-loading="loading"
        @node-click="openTask"
        @leaf-more="openTaskList"
        @chart-ready="onChartReady"
        @narrow-change="(v: boolean) => (isNarrow = v)"
      />
    </el-card>

    <!-- 图例（F1：代号必须带中文名 + 一句话说明） -->
    <div class="legend">
      <span class="legend-title">图例</span>
      <span v-for="s in STATUS_LEGEND" :key="s.value" class="legend-item" :title="s.help">
        <i class="legend-dot" :style="{ background: statusHex(s.value) }" />{{ s.label }}
      </span>
      <span class="legend-item warn">⚠ 逾期</span>
      <span class="legend-item pin">★ 置顶</span>
    </div>

    <!-- 口径说明（D10）：汇报时最常被问"这个数怎么来的" -->
    <el-collapse class="caveat">
      <el-collapse-item title="数据口径说明" name="c">
        <ul class="caveat-list">
          <li><b>范围</b>：与我有关 = 接收人 / 处理人 / 创建人 / 负责人 / 反馈人 / 协作者 的并集。</li>
          <li><b>时间窗</b>：「本月 / 本季 / 自定义」统计的是<b>本期新建 ∪ 本期关闭 ∪ 本期有处理动作</b>（跨期关闭也算），与报告中心同一口径。</li>
          <li><b>进度</b>：父节点取<b>各任务进度的算术平均</b>（不是相加）；已关闭任务按 100% 参与。</li>
          <li><b>逾期</b>：已过截止日期且<b>未关闭</b>的任务。</li>
          <li><b>分类</b>：一级 = 运维 / 专项，二级 = 任务分类（管理员可自定义）。</li>
        </ul>
      </el-collapse-item>
    </el-collapse>
  </PageContainer>
</template>

<script setup lang="ts">
/**
 * 任务导图页面（docs/21）——**容器组件**：持有状态、编排请求、负责导出与跳转。
 *
 * 职责边界：
 * - ✅ 拉数据、筛选状态、loading、截断提示、导出、路由跳转、深链回填；
 * - ❌ 不算进度、不判逾期（全部消费后端字段，避免与详情页口径漂移）。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as echarts from 'echarts'
import PageContainer from '@/components/common/PageContainer.vue'
import TaskMapKpiBar from '@/components/task/TaskMapKpiBar.vue'
import TaskMindMap from '@/components/task/TaskMindMap.vue'
import { getTaskMap, type MapLeaf, type MapNode, type TaskMapData } from '@/api/taskMap'
import { useAuthStore } from '@/stores/auth'
import { TASK_STATUS, statusHex } from '@/utils/constants'
import { downloadDataUrl, downloadText } from '@/utils/common'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

/** 窄屏降级阈值（与 TaskMindMap 的默认值保持一致） */
const NARROW_BREAKPOINT = 1100

const RANGE_OPTIONS = [
  { value: 'active', label: '未闭环', help: '未闭环 + 待确认（默认）' },
  { value: 'month', label: '本月', help: '本月新建/关闭/有动作' },
  { value: 'quarter', label: '本季', help: '本季新建/关闭/有动作' },
  { value: 'custom', label: '自定义', help: '自选起止日期' },
]

const TYPE_OPTIONS = [
  { value: 'all', label: '全部类型' },
  { value: 'ops', label: '运维任务' },
  { value: 'project', label: '专项任务' },
]

/** 图例：只取运维 7 态 + 专项旧态，按常量顺序（F1 带 help） */
const STATUS_LEGEND = TASK_STATUS

/* ---------------------------------------------------------------- 状态（支持深链回填） */
const scope = ref<'mine' | 'all'>((route.query.scope as 'mine' | 'all') || 'mine')
const range = ref<'active' | 'month' | 'quarter' | 'custom'>((route.query.range as any) || 'active')
const taskType = ref<'all' | 'ops' | 'project'>((route.query.type as any) || 'all')
const treeDepth = ref(route.query.depth !== undefined ? Number(route.query.depth) : 3)
const customRange = ref<[string, string] | null>(null)

const loading = ref(false)
const data = ref<TaskMapData | null>(null)
const isNarrow = ref(false)
let chart: echarts.ECharts | null = null

/** 「看全部」判定：与后端 `can_see_all_tasks` 同口径（data_scope，不是 task:edit） */
const canSeeAll = computed(() => auth.isAdmin || auth.dataScope !== 'SELF')

/* ---------------------------------------------------------------- 请求 */
let ctrl: AbortController | null = null

async function reload() {
  if (range.value === 'custom' && (!customRange.value || customRange.value.length !== 2)) return
  loading.value = true
  try {
    const q: Record<string, unknown> = { scope: scope.value, range: range.value, task_type: taskType.value }
    if (range.value === 'custom' && customRange.value) {
      q.start = customRange.value[0]
      q.end = customRange.value[1]
    }
    data.value = await getTaskMap(q as any)
    syncQuery()
  } catch (e) {
    // 403（无权限切全部）由 http 拦截器统一 toast，这里只记日志
    console.warn('任务导图加载失败', e)
  } finally {
    loading.value = false
  }
}

/** 把筛选写回 URL（不带分页噪声），刷新/分享链接保持同一视图 */
function syncQuery() {
  const q: Record<string, string> = {}
  if (scope.value !== 'mine') q.scope = scope.value
  if (range.value !== 'active') q.range = range.value
  if (taskType.value !== 'all') q.type = taskType.value
  if (treeDepth.value !== 3) q.depth = String(treeDepth.value)
  router.replace({ query: q }).catch(() => {})
}

watch(scope, () => reload())
watch(taskType, () => reload())

function onFilterChange() {
  reload()
}

function onRangeChange() {
  if (range.value === 'custom') return // 等用户选完日期再请求
  reload()
}

/* ---------------------------------------------------------------- 跳转 */
function openTask(leaf: MapLeaf) {
  router.push({ name: 'task-detail', params: { id: leaf.task_id } })
}

/** 「查看更多」→ 带等价筛选跳任务列表（渲染组件不碰 router，由这里做） */
function openTaskList(payload: { node: MapNode; count: number }) {
  const node = payload.node
  ElMessageBox.alert(
    `该分支共 ${payload.count} 条任务，导图只展示前若干条。是否前往任务列表查看全部？`,
    '查看更多',
    { confirmButtonText: '去任务列表', showCancelButton: true, cancelButtonText: '留在导图' },
  )
    .then(() => {
      const status = node.status
      router.push({ path: '/task/list', query: { ...(status ? { status } : {}), scope: scope.value === 'all' ? 'all' : 'mine' } })
    })
    .catch(() => {})
}

/* ---------------------------------------------------------------- 导出 */
function onChartReady(c: echarts.ECharts) {
  chart = c
}

function exportPng() {
  if (isNarrow.value) {
    ElMessage.warning('当前为列表视图，请在宽屏下导出导图')
    return
  }
  if (!chart) {
    ElMessage.warning('图表尚未就绪，请稍候')
    return
  }
  try {
    const url = chart.getDataURL({ pixelRatio: 2, backgroundColor: '#fff' })
    const name = `任务导图-${scope.value === 'all' ? '全部' : '与我有关'}-${range.value}.png`
    downloadDataUrl(name, url)
    ElMessage.success('已导出 PNG')
  } catch {
    ElMessage.error('导出失败，请重试')
  }
}

/** 遍历树 → Markdown 大纲（汇报/周报直接粘贴） */
function toOutline(node: MapNode | null, depth = 0): string[] {
  if (!node) return []
  const lines: string[] = []
  for (const c of node.children || []) {
    const leaf = c as MapLeaf
    const branch = c as MapNode
    const indent = '  '.repeat(depth)
    if (leaf.task_id !== undefined) {
      lines.push(`${indent}- ${leaf.label}（${leaf.progress}%${leaf.overdue ? '，逾期' : ''}）`)
    } else {
      lines.push(`${indent}- ${branch.label}（${branch.total}，${branch.progress}%）`)
      lines.push(...toOutline(branch, depth + 1))
    }
  }
  return lines
}

async function copyOutline() {
  const text = toOutline(data.value?.root || null).join('\n')
  if (!text) {
    ElMessage.info('当前范围没有任务')
    return
  }
  try {
    // 内网 HTTP 非安全上下文下 clipboard 可能不可用
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
      ElMessage.success('大纲已复制到剪贴板')
      return
    }
  } catch {
    /* 落到降级 */
  }
  // 降级：弹只读 textarea 让用户手动复制
  ElMessageBox.alert(
    `<textarea readonly style="width:100%;height:240px;font-family:monospace;font-size:12px">${escapeAttr(text)}</textarea>`,
    '复制大纲（Ctrl+C 后关闭）',
    { dangerouslyUseHTMLString: true, confirmButtonText: '关闭' },
  ).catch(() => {})
}

function escapeAttr(s: string) {
  return s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c] as string)
}

/* ---------------------------------------------------------------- 生命周期 */
onMounted(() => {
  reload()
})
</script>

<style scoped>
.map-card { border-radius: 8px; }
.map-card :deep(.el-card__body) { height: 66vh; min-height: 460px; display: flex; flex-direction: column; }

.legend { display: flex; align-items: center; flex-wrap: wrap; gap: 14px; margin-top: 12px; font-size: 12px; color: var(--dsj-text-2); }
.legend-title { color: var(--dsj-text-3); }
.legend-item { display: inline-flex; align-items: center; gap: 5px; cursor: default; }
.legend-dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
.legend-item.warn { color: var(--dsj-danger); }
.legend-item.pin { color: #d97706; }

.caveat { margin-top: 12px; }
.caveat-list { margin: 0; padding-left: 18px; font-size: 12px; color: var(--dsj-text-2); line-height: 1.9; }

.opt-row { display: flex; justify-content: space-between; gap: 16px; }
.opt-help { color: var(--dsj-text-3); font-size: 12px; }
</style>
