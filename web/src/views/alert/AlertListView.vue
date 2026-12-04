<template>
  <PageContainer title="预警中心" sub="数据未更新 / 同比波动 / 采集失败 的集中处置入口">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="loadAll">刷新</el-button>
    </template>

    <!-- 顶部统计条 -->
    <div class="stats-row">
      <StatCard
        label="未处理"
        :value="statValue('open', stats.open)"
        tone="danger"
        clickable
        hint="点击只看未处理"
        @click="quickFilter('open')"
      />
      <StatCard
        label="P1 严重"
        :value="statValue('p1', stats.p1)"
        tone="danger"
        clickable
        hint="点击只看 P1"
        @click="quickFilter('P1')"
      />
      <StatCard label="今日新增" :value="statValue('today', stats.today)" tone="warning" />
      <StatCard
        label="平均响应 MTTA"
        :value="stats.mtta_min != null ? Math.round(stats.mtta_min) : null"
        unit="分钟"
        tone="primary"
        :hint="stats.mttr_min != null ? `平均解决 MTTR ${Math.round(stats.mttr_min)} 分钟` : '最近 7 天口径'"
      />
    </div>

    <!-- 筛选 -->
    <div class="toolbar">
      <el-select v-model="query.status" placeholder="状态" clearable style="width: 130px" @change="reload">
        <el-option v-for="s in ALERT_STATUS" :key="s.value" :label="s.label" :value="s.value" />
      </el-select>
      <el-select v-model="query.category" placeholder="类型" clearable style="width: 130px" @change="reload">
        <el-option v-for="s in ALERT_CATEGORIES" :key="s.value" :label="s.label" :value="s.value">
          <span class="opt"><el-icon><component :is="s.icon" /></el-icon>{{ s.label }}</span>
        </el-option>
      </el-select>
      <el-select v-model="query.severity" placeholder="级别" clearable style="width: 110px" @change="reload">
        <el-option v-for="s in SEVERITIES" :key="s" :label="s" :value="s" />
      </el-select>
      <el-select
        v-model="query.resource_id"
        placeholder="搜索资源（表名）"
        filterable
        remote
        clearable
        reserve-keyword
        :remote-method="searchResources"
        :loading="resLoading"
        style="width: 240px"
        @change="reload"
      >
        <el-option v-for="r in resourceOptions" :key="r.id" :label="r.label" :value="r.id" />
      </el-select>
      <el-checkbox v-model="query.mine" @change="reload">只看我负责的</el-checkbox>
      <el-button :icon="Search" @click="reload">查询</el-button>
      <el-button text @click="resetFilters">重置</el-button>
      <div class="spacer" />
      <el-dropdown v-if="selected.length" trigger="click" @command="onBatch">
        <el-button type="primary" plain>
          已选 {{ selected.length }} 项 <el-icon><ArrowDown /></el-icon>
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="ack" :disabled="!auth.has('alert:ack')">批量认领</el-dropdown-item>
            <el-dropdown-item command="clear">取消选择</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>

    <!-- 表格 -->
    <div class="card table-card">
      <el-skeleton v-if="firstLoading" :rows="10" animated style="padding: 16px" />
      <template v-else>
        <el-table
          :data="rows"
          row-key="id"
          size="default"
          :row-class-name="rowClass"
          @row-click="openDrawer"
          @selection-change="(v: Alert[]) => (selected = v)"
        >
          <el-table-column type="selection" width="44" />
          <el-table-column label="单号" width="160">
            <template #default="{ row }">
              <span class="mono text-2">{{ row.alert_no }}</span>
            </template>
          </el-table-column>
          <el-table-column label="资源" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">
              <div class="resource-cell">
                <span class="mono ellipsis">{{ row.resource_name || '- ' }}</span>
                <span v-if="row.ds_name" class="text-3 ds">{{ row.ds_name }}</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="类型" width="112">
            <template #default="{ row }">
              <el-tag size="small" effect="plain" :type="typeOf(ALERT_CATEGORIES, row.category)">
                <span class="opt"><el-icon><component :is="iconOf(row.category)" /></el-icon>{{ labelOf(ALERT_CATEGORIES, row.category) }}</span>
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="级别" width="72" align="center">
            <template #default="{ row }"><SeverityTag :value="row.severity" /></template>
          </el-table-column>
          <el-table-column label="标题" min-width="240" show-overflow-tooltip>
            <template #default="{ row }">
              <span :title="row.title">{{ row.title }}</span>
            </template>
          </el-table-column>
          <el-table-column label="首次发生" width="130">
            <template #default="{ row }"><RelativeTime :value="row.first_fired_at" /></template>
          </el-table-column>
          <el-table-column label="次数" width="70" align="right">
            <template #default="{ row }">
              <span class="num" :class="{ 'text-danger': row.fire_count > 3 }">{{ row.fire_count ?? '-' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag size="small" :type="typeOf(ALERT_STATUS, row.status)" effect="plain">{{ labelOf(ALERT_STATUS, row.status) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="处理人" width="96">
            <template #default="{ row }">
              <span v-if="row.assignee_name" class="assignee">
                <UserAvatar :name="row.assignee_name" :size="20" />
                <span class="ellipsis">{{ row.assignee_name }}</span>
              </span>
              <span v-else class="text-3">未认领</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="150" fixed="right">
            <template #default="{ row }">
              <div class="row-ops" @click.stop>
                <el-link
                  v-if="canAck(row)"
                  :underline="false"
                  :disabled="ackingId === row.id"
                  @click="ack(row)"
                >
                  认领
                </el-link>
                <el-link type="primary" :underline="false" @click="toTask(row)">转任务</el-link>
              </div>
            </template>
          </el-table-column>
          <template #empty>
            <EmptyState description="暂无符合条件的预警">
              <el-button v-if="hasFilter" @click="resetFilters">清除筛选</el-button>
            </EmptyState>
          </template>
        </el-table>
        <div class="pager">
          <el-pagination
            v-model:current-page="query.page"
            v-model:page-size="query.page_size"
            :total="total"
            :page-sizes="[20, 50, 100]"
            layout="total, sizes, prev, pager, next, jumper"
            background
            @current-change="load"
            @size-change="reload"
          />
        </div>
      </template>
    </div>

    <!-- 详情抽屉 -->
    <el-drawer v-model="drawer" :size="drawerSize" :with-header="false" class="alert-drawer">
      <div v-if="detailLoading" style="padding: 24px"><el-skeleton :rows="10" animated /></div>
      <div v-else-if="current" class="drawer-inner">
        <div class="drawer-head">
          <div class="hl">
            <div class="mono text-3">{{ current.alert_no }}</div>
            <h3 class="d-title">{{ current.title }}</h3>
            <div class="d-tags">
              <SeverityTag :value="current.severity" solid />
              <el-tag size="small" effect="plain" :type="typeOf(ALERT_CATEGORIES, current.category)">
                <span class="opt"><el-icon><component :is="iconOf(current.category)" /></el-icon>{{ labelOf(ALERT_CATEGORIES, current.category) }}</span>
              </el-tag>
              <el-tag size="small" :type="typeOf(ALERT_STATUS, current.status)">{{ labelOf(ALERT_STATUS, current.status) }}</el-tag>
              <el-tag v-if="current.sub_type" size="small" effect="plain" type="info">{{ subTypeLabel(current.sub_type) }}</el-tag>
            </div>
          </div>
          <el-button text :icon="Close" @click="drawer = false" />
        </div>

        <el-descriptions :column="2" border size="small" class="d-desc">
          <el-descriptions-item label="资源" :span="2">
            <el-link v-if="current.resource_id" type="primary" :underline="false" class="mono" @click="goResource(current.resource_id)">
              {{ current.resource_name }}
            </el-link>
            <span v-else class="mono">{{ current.resource_name || '-' }}</span>
            <span v-if="current.ds_name" class="text-3" style="margin-left: 8px">{{ current.ds_name }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="首次发生">{{ fmtTime(current.first_fired_at) }}</el-descriptions-item>
          <el-descriptions-item label="最近发生">{{ fmtTime(current.last_fired_at) }}</el-descriptions-item>
          <el-descriptions-item label="触发次数">{{ current.fire_count ?? '-' }}</el-descriptions-item>
          <el-descriptions-item label="处理人">{{ current.assignee_name || '—' }}</el-descriptions-item>
          <el-descriptions-item v-if="current.silenced_until" label="静默至" :span="2">
            {{ fmtTime(current.silenced_until) }}
          </el-descriptions-item>
          <el-descriptions-item v-if="current.resolution" label="关闭原因" :span="2">{{ current.resolution }}</el-descriptions-item>
        </el-descriptions>

        <section class="d-section">
          <h4 class="d-h">证据描述</h4>
          <el-alert v-if="current.message" :title="current.message" type="warning" :closable="false" show-icon />
          <div v-if="metricRows.length" class="metric-grid">
            <div v-for="m in metricRows" :key="m.label" class="metric">
              <div class="k">{{ m.label }}</div>
              <div class="v num">{{ m.value }}</div>
            </div>
          </div>
        </section>

        <section class="d-section">
          <h4 class="d-h">
            证据走势
            <span v-if="threshold" class="threshold-hint">阈值 {{ fmtNum(threshold) }}</span>
          </h4>
          <EChart v-if="evidenceSeries.length" :option="evidenceOption" height="230px" />
          <EmptyState v-else description="暂无证据序列（等待采集数据积累）" />
        </section>

        <section class="d-section">
          <h4 class="d-h">流转时间线</h4>
          <el-timeline v-if="events.length" class="d-timeline">
            <el-timeline-item
              v-for="e in events"
              :key="e.id ?? `${e.created_at}-${e.action}`"
              :timestamp="fmtTimeSec(e.created_at)"
              :color="eventColor(e.action)"
              placement="top"
            >
              <div class="ev">
                <b>{{ e.operator_name || e.user_name || '系统' }}</b>
                <el-tag size="small" effect="plain" style="margin: 0 6px">{{ actionLabel(e.action) }}</el-tag>
                <span class="text-2">{{ e.content || e.note || e.detail || '' }}</span>
              </div>
            </el-timeline-item>
          </el-timeline>
          <EmptyState v-else description="暂无流转记录" />
        </section>

        <section class="d-section">
          <h4 class="d-h">
            通知记录
            <span v-if="notifications.length" class="text-3 count">{{ notifications.length }} 条</span>
          </h4>
          <el-table v-if="notifications.length" :data="notifications" size="small" border>
            <el-table-column label="时间" width="150">
              <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
            </el-table-column>
            <el-table-column prop="channel" label="渠道" width="90" />
            <el-table-column label="接收人" width="110">
              <template #default="{ row }">{{ row.receiver_name || row.target || '-' }}</template>
            </el-table-column>
            <el-table-column label="结果" width="90">
              <template #default="{ row }">
                <el-tag size="small" :type="notifyOk(row) ? 'success' : 'danger'" effect="plain">{{ notifyOk(row) ? '成功' : row.status || '失败' }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="error" label="错误" show-overflow-tooltip />
          </el-table>
          <EmptyState v-else description="暂无通知记录" />
        </section>

        <div class="drawer-actions">
          <el-button v-if="canAck(current)" :loading="ackingId === current.id" @click="ack(current)">认领</el-button>
          <el-button v-if="current.status !== 'silenced'" @click="silence(current)">静默</el-button>
          <el-button v-if="!isClosed(current)" @click="resolve(current)">关闭</el-button>
          <el-button v-if="current.task_id" @click="goTask(current.task_id)">查看关联任务</el-button>
          <el-button type="primary" @click="toTask(current)">转为运维任务</el-button>
        </div>
      </div>
    </el-drawer>

    <ToTaskDialog v-model="toTaskVisible" :alert="current" @created="onTaskCreated" />
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowDown, Close, Refresh, Search } from '@element-plus/icons-vue'

import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { get, post } from '@/api/http'
import EChart from '@/components/charts/EChart.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import SeverityTag from '@/components/common/SeverityTag.vue'
import StatCard from '@/components/common/StatCard.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { ALERT_CATEGORIES, ALERT_STATUS, SEVERITIES, labelOf, typeOf } from '@/utils/constants'
import { fmtCompact, fmtTime, fmtTimeSec } from '@/utils/format'
import ToTaskDialog from '@/views/task/ToTaskDialog.vue'

interface Alert {
  id: number
  alert_no: string
  resource_id?: number
  resource_name?: string
  ds_name?: string
  category: string
  sub_type?: string
  severity: string
  title: string
  message?: string
  metric?: Record<string, unknown>
  evidence_series?: { date?: string; label?: string; value: number }[]
  evidence_threshold?: number | null
  status: string
  assignee_id?: number | null
  assignee_name?: string | null
  first_fired_at: string
  last_fired_at: string
  fire_count?: number
  silenced_until?: string | null
  resolution?: string
  task_id?: number | null
  events?: any[]
  notifications?: any[]
  notify_logs?: any[]
}

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const loading = ref(false)
const firstLoading = ref(true)
const rows = ref<Alert[]>([])
const total = ref(0)
const selected = ref<Alert[]>([])
const stats = ref<Record<string, number | null>>({})
const drawer = ref(false)
const detailLoading = ref(false)
const current = ref<Alert | null>(null)
const toTaskVisible = ref(false)
const ackingId = ref<number | null>(null)
const resourceOptions = ref<{ id: number; label: string }[]>([])
const resLoading = ref(false)

const query = reactive<any>({
  page: 1,
  page_size: 20,
  status: (route.query.status as string) || undefined,
  category: (route.query.category as string) || undefined,
  severity: (route.query.severity as string) || undefined,
  resource_id: undefined as number | undefined,
  mine: false,
})

const hasFilter = computed(() => !!(query.status || query.category || query.severity || query.resource_id || query.mine))
const drawerSize = computed(() => (window.innerWidth < 900 ? '100%' : '640px'))

/* ---------------------------------------------------------------- 统计 */
function statValue(key: string, fallback?: number | null) {
  const v = stats.value[key] ?? fallback
  return v === undefined || v === null ? null : Number(v)
}

function quickFilter(kind: 'open' | 'P1') {
  if (kind === 'open') {
    query.status = query.status === 'open' ? undefined : 'open'
  } else {
    query.severity = query.severity === 'P1' ? undefined : 'P1'
  }
  reload()
}

/* ---------------------------------------------------------------- 列表 */
async function load() {
  loading.value = true
  try {
    const params: Record<string, unknown> = { ...query }
    if (!params.status && !params.severity && !params.category && !params.mine && !params.resource_id) {
      // 默认视图：未处理优先（后端 status 为空时返回全部，这里显式限定"未处理"更符合预警中心心智）
      params.status = 'open'
    }
    if (query.mine && auth.user?.id) params.owner_id = auth.user.id
    const res = await get<any>('/alerts', params).catch(() => ({ items: [], total: 0 }))
    rows.value = res.items || []
    total.value = res.total || 0
  } finally {
    loading.value = false
    firstLoading.value = false
  }
}

async function loadStats() {
  const res = await get<any>('/alerts/stats', undefined, true).catch(() => null)
  if (res) stats.value = res
}

function loadAll() {
  return Promise.all([load(), loadStats()])
}

function reload() {
  query.page = 1
  return load()
}

function resetFilters() {
  Object.assign(query, { status: undefined, category: undefined, severity: undefined, resource_id: undefined, mine: false })
  reload()
}

function rowClass({ row }: { row: any }) {
  return row.status === 'open' && row.severity === 'P1' ? 'row-p1' : ''
}

async function searchResources(kw: string) {
  if (!kw) {
    resourceOptions.value = []
    return
  }
  resLoading.value = true
  try {
    const res = await get<any>('/resources', { keyword: kw, page: 1, page_size: 20 }, true).catch(() => ({ items: [] }))
    resourceOptions.value = (res.items || []).map((r: any) => ({
      id: r.id,
      label: `${r.schema_name ? r.schema_name + '.' : ''}${r.object_name || r.name || r.id}`,
    }))
  } finally {
    resLoading.value = false
  }
}

/* ---------------------------------------------------------------- 详情 */
async function openDrawer(row: Alert) {
  current.value = row
  drawer.value = true
  detailLoading.value = true
  try {
    const detail = await get<Alert>(`/alerts/${row.id}`).catch(() => null)
    if (detail) {
      current.value = {
        ...row,
        ...detail,
        evidence_series: detail.evidence_series || (detail.metric as any)?.series || [],
        evidence_threshold: detail.evidence_threshold ?? (detail.metric as any)?.threshold ?? null,
      }
    }
  } finally {
    detailLoading.value = false
  }
}

const evidenceSeries = computed(() => current.value?.evidence_series || [])
const threshold = computed(() => {
  const t = current.value?.evidence_threshold
  return t === null || t === undefined || Number.isNaN(Number(t)) ? null : Number(t)
})

const evidenceOption = computed(() => {
  const s = evidenceSeries.value
  const values = s.map((x) => Number(x.value))
  const maxV = Math.max(...values, threshold.value ?? 0)
  return {
    tooltip: {
      trigger: 'axis',
      valueFormatter: (v: number) => fmtCompact(v),
    },
    grid: { left: 58, right: 18, top: 24, bottom: 32 },
    xAxis: {
      type: 'category',
      data: s.map((x) => x.label || x.date || ''),
      axisLabel: { fontSize: 11, color: '#9CA3AF' },
      axisLine: { lineStyle: { color: '#E5E7EB' } },
    },
    yAxis: {
      type: 'value',
      max: Math.ceil(maxV * 1.15) || undefined,
      axisLabel: { fontSize: 11, color: '#9CA3AF', formatter: (v: number) => fmtCompact(v) },
      splitLine: { lineStyle: { color: '#F1F3F6' } },
    },
    series: [
      {
        type: 'bar',
        name: '观测值',
        data: values.map((v, i) => ({
          value: v,
          // 命中阈值/末位异常点标红
          itemStyle: {
            color: (threshold.value !== null && v > threshold.value) || i === values.length - 1 ? '#DC2626' : '#93B4FF',
            borderRadius: [2, 2, 0, 0],
          },
        })),
        barMaxWidth: 26,
        markLine:
          threshold.value !== null
            ? {
                symbol: 'none',
                silent: true,
                label: { formatter: `阈值 ${fmtCompact(threshold.value)}`, color: '#DC2626', fontSize: 11 },
                lineStyle: { color: '#DC2626', type: 'dashed', width: 1 },
                data: [{ yAxis: threshold.value }],
              }
            : undefined,
      },
    ],
  }
})

const METRIC_LABELS: Record<string, string> = {
  observed: '观测值',
  baseline: '基线',
  baseline_median: '基线中位数',
  threshold: '阈值',
  ratio: '偏离比例',
  today_delta: '当日增量',
  last_7d: '近 7 天',
  consecutive: '连续失败次数',
  expected_interval_minutes: '期望更新间隔(分)',
  last_update_time: '最近更新时间',
  missing_partitions: '缺失分区',
  error_type: '错误类型',
  duration_ms: '耗时(毫秒)',
}

const metricRows = computed(() => {
  const m = current.value?.metric
  if (!m || typeof m !== 'object') return []
  return Object.entries(m)
    .filter(([k, v]) => k !== 'series' && v !== null && v !== undefined && typeof v !== 'object')
    .slice(0, 8)
    .map(([k, v]) => ({
      label: METRIC_LABELS[k] || k,
      value:
        k === 'ratio'
          ? `${(Number(v) * 100).toFixed(2)}%`
          : typeof v === 'number'
            ? fmtCompact(v)
            : String(v),
    }))
})

const ACTION_LABELS: Record<string, string> = {
  fire: '触发',
  fired: '触发',
  notify: '通知',
  ack: '认领',
  acknowledged: '认领',
  resolve: '关闭',
  resolved: '关闭',
  silence: '静默',
  silenced: '静默',
  to_task: '转任务',
  tasked: '转任务',
  reopen: '重新打开',
  refire: '再次触发',
  recovered: '自动恢复',
}

function actionLabel(a?: string) {
  return ACTION_LABELS[a || ''] || a || '事件'
}

function eventColor(a?: string) {
  if (a === 'fire' || a === 'fired' || a === 'refire') return '#DC2626'
  if (a === 'ack' || a === 'acknowledged') return '#F59E0B'
  if (a === 'resolve' || a === 'resolved' || a === 'recovered') return '#16A34A'
  return '#9CA3AF'
}

const events = computed(() => current.value?.events || [])
const notifications = computed(() => current.value?.notifications || current.value?.notify_logs || [])

function notifyOk(n: any) {
  const s = String(n.status || n.result || '').toLowerCase()
  return ['success', 'ok', 'sent', '1', 'true'].includes(s)
}

function iconOf(category: string) {
  return ALERT_CATEGORIES.find((c) => c.value === category)?.icon || 'Warning'
}

const SUB_TYPES: Record<string, string> = {
  drop_zero: '增量为 0',
  drop: '骤降',
  spike: '骤增',
  low_than_baseline: '低于基线',
  high_than_baseline: '高于基线',
  partition_missing: '分区缺失',
  no_update: '未更新',
  check_failed: '采集失败',
  timeout: '超时',
  auth_failed: '认证失败',
}
function subTypeLabel(s: string) {
  return SUB_TYPES[s] || s
}

function fmtNum(v: number | null | undefined) {
  return v === null || v === undefined ? '-' : fmtCompact(v)
}

/* ---------------------------------------------------------------- 操作 */
function canAck(row: any) {
  return ['open', 'acknowledged'].includes(row.status) && auth.has('alert:ack')
}
function isClosed(row: any) {
  return ['resolved', 'closed'].includes(row.status)
}

async function ack(row: any) {
  ackingId.value = row.id
  try {
    await post(`/alerts/${row.id}/ack`)
    ElMessage.success('已认领')
    row.status = 'acknowledged'
    await loadAll()
    if (drawer.value && current.value?.id === row.id) await openDrawer(row)
  } catch {
    /* 拦截器已提示 */
  } finally {
    ackingId.value = null
  }
}

async function onBatch(cmd: string) {
  if (cmd === 'clear') {
    selected.value = []
    return
  }
  if (cmd === 'ack') {
    await ElMessageBox.confirm(`确认认领选中的 ${selected.value.length} 条预警？`, '批量认领', { type: 'info' }).catch(() => null)
    const targets = selected.value.filter((r) => ['open', 'acknowledged'].includes(r.status))
    if (!targets.length) {
      ElMessage.warning('选中项均已被认领或已关闭')
      return
    }
    const results = await Promise.allSettled(targets.map((r) => post(`/alerts/${r.id}/ack`, undefined, true)))
    const ok = results.filter((r) => r.status === 'fulfilled').length
    const fail = results.length - ok
    if (fail) ElMessage.warning(`成功 ${ok} 条，失败 ${fail} 条`)
    else ElMessage.success(`已批量认领 ${ok} 条`)
    selected.value = []
    await loadAll()
  }
}

async function silence(row: any) {
  const input = await ElMessageBox.prompt('静默时长（小时）', '静默预警', {
    inputValue: '4',
    inputPattern: /^\d+(\.\d+)?$/,
    inputErrorMessage: '请输入数字（小时）',
  }).catch(() => null)
  if (!input?.value) return
  const reason = await ElMessageBox.prompt('静默原因（可选）', '静默原因', { inputValue: '已知问题排查中' }).catch(() => ({ value: '' }))
  await post(`/alerts/${row.id}/silence`, { hours: Number(input.value), reason: reason?.value || '' })
  ElMessage.success('已静默')
  drawer.value = false
  await loadAll()
}

async function resolve(row: any) {
  const { value } = await ElMessageBox.prompt('关闭原因（必填）', '关闭预警', {
    inputValue: '',
    inputValidator: (v: string) => (!!v && v.trim().length > 0) || '请填写关闭原因',
  }).catch(() => ({ value: '' } as any))
  if (!value) return
  await post(`/alerts/${row.id}/resolve`, { resolution: value })
  ElMessage.success('已关闭')
  drawer.value = false
  await loadAll()
}

function toTask(row: any) {
  current.value = row
  toTaskVisible.value = true
}

function onTaskCreated(taskId: number) {
  toTaskVisible.value = false
  drawer.value = false
  loadAll()
  if (taskId) router.push(`/task/${taskId}`)
}

function goResource(id: number) {
  router.push(`/resource/${id}`)
}
function goTask(id: number) {
  router.push(`/task/${id}`)
}

onMounted(loadAll)
</script>

<style scoped lang="scss">
.stats-row {
  display: flex;
  gap: 12px;
  margin-bottom: 12px;
}
.table-card { padding: 0; }
.pager { display: flex; justify-content: flex-end; padding: 12px; }
.opt { display: inline-flex; align-items: center; gap: 3px; }
.resource-cell { display: flex; flex-direction: column; line-height: 1.3; min-width: 0; }
.resource-cell .ds { font-size: 12px; }
.assignee { display: inline-flex; align-items: center; gap: 5px; min-width: 0; }
.row-ops { display: flex; gap: 10px; }
:deep(.row-p1 td) { background: #fff8f8; }

/* 抽屉 */
.drawer-inner { padding: 20px 22px 80px; }
.drawer-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 12px; }
.d-title { font-size: 17px; font-weight: 600; margin: 4px 0 8px; color: var(--dsj-text-1); line-height: 1.4; }
.d-tags { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
.d-desc { margin-bottom: 16px; }
.d-section { margin-bottom: 20px; }
.d-h {
  font-size: 13px;
  font-weight: 600;
  margin: 0 0 10px;
  padding-left: 8px;
  border-left: 3px solid var(--dsj-primary);
  line-height: 1.2;
  display: flex;
  align-items: center;
  gap: 8px;
  .count { font-weight: 400; font-size: 12px; }
}
.threshold-hint { font-weight: 400; font-size: 12px; color: var(--dsj-danger); }
.metric-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(120px, 1fr));
  gap: 8px;
  margin-top: 10px;
}
.metric {
  border: 1px solid var(--dsj-border);
  border-radius: 6px;
  padding: 8px 10px;
  .k { font-size: 12px; color: var(--dsj-text-3); }
  .v { font-size: 15px; font-weight: 600; margin-top: 2px; }
}
.d-timeline { padding-left: 2px; }
.ev { font-size: 13px; line-height: 1.6; }
.drawer-actions {
  position: fixed;
  bottom: 0;
  right: 0;
  width: 640px;
  max-width: 100%;
  background: #fff;
  border-top: 1px solid var(--dsj-border);
  padding: 12px 22px;
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  z-index: 5;
}
@media (max-width: 900px) {
  .stats-row { flex-wrap: wrap; }
  .drawer-actions { width: 100%; }
}
</style>
