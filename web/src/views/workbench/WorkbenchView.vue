<template>
  <PageContainer title="工作台" :sub="greeting">
    <template #actions>
      <el-radio-group v-model="scope" size="default">
        <el-radio-button value="mine">我的</el-radio-button>
        <el-radio-button v-if="canTeam" value="team">团队概览</el-radio-button>
      </el-radio-group>
      <el-button :icon="Plus" v-has-perm="'resource:write'" @click="$router.push('/resource/list?create=1')">添加资源</el-button>
      <el-tooltip content="立即触发一轮巡检（走巡检计划）" placement="bottom">
        <el-button :icon="Refresh" :loading="loading" @click="loadAll">刷新</el-button>
      </el-tooltip>
    </template>

    <!-- 今日提示条 -->
    <div v-if="!loading && tips.length" class="tips">
      <el-icon class="tip-icon"><InfoFilled /></el-icon>
      <span v-for="(t, i) in tips" :key="i" class="tip-item" @click="t.go && go(t.go, t.page || '')">
        {{ t.text }}<el-icon v-if="t.go" class="go"><ArrowRight /></el-icon>
      </span>
    </div>

    <!-- KPI -->
    <div class="kpis">
      <template v-if="loading && !loaded">
        <div v-for="i in 4" :key="i" class="kpi-card sk">
          <el-skeleton :rows="0" animated />
          <div class="sk-line w60" />
          <div class="sk-line w40 tall" />
        </div>
      </template>
      <template v-else>
        <div
          v-for="k in kpis"
          :key="k.label"
          class="kpi-card"
          :class="{ clickable: k.go }"
          @click="k.go && go(k.go, k.page || '')"
        >
          <div class="kpi-label">
            <el-icon v-if="k.icon"><component :is="k.icon" /></el-icon>
            {{ k.label }}
          </div>
          <div class="kpi-value" :style="{ color: k.color }">{{ k.value }}</div>
          <div class="kpi-sub">
            <span>{{ k.sub }}</span>
            <el-tag v-if="k.badge" :type="(k.badgeType || 'info') as any" size="small" effect="plain" class="kpi-badge">{{ k.badge }}</el-tag>
          </div>
        </div>
      </template>
    </div>

    <!-- 主区：最新预警 + 我的待办 -->
    <div class="grid grid-2 main-grid">
      <div class="card block">
        <div class="card-head">
          <h3 class="card-title">{{ scope === 'team' ? '团队最新预警' : '最新预警' }}</h3>
          <div class="head-extra">
            <el-tag v-if="scope === 'team'" size="small" type="info" effect="plain">团队范围</el-tag>
            <el-link type="primary" :underline="false" @click="$router.push('/alert/list')">全部 →</el-link>
          </div>
        </div>
        <el-skeleton v-if="loading && !loaded" :rows="5" animated />
        <el-table v-else-if="alerts.length" :data="alerts" size="small" class="dense" @row-click="(r: any) => $router.push(`/alert/list?alert_id=${r.id}`)">
          <el-table-column label="单号" width="150">
            <template #default="{ row }"><CopyText :text="row.alert_no" mono /></template>
          </el-table-column>
          <el-table-column label="资源" min-width="160" show-overflow-tooltip>
            <template #default="{ row }"><span class="mono ellipsis">{{ row.resource_name || row.object_name || '-' }}</span></template>
          </el-table-column>
          <el-table-column label="类型" width="96">
            <template #default="{ row }">
              <el-tag size="small" :type="typeOf(ALERT_CATEGORIES, row.category)">{{ labelOf(ALERT_CATEGORIES, row.category) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="级别" width="60">
            <template #default="{ row }"><SeverityTag :value="row.severity" /></template>
          </el-table-column>
          <el-table-column label="发生" width="100">
            <template #default="{ row }"><RelativeTime :value="row.first_fired_at || row.last_fired_at" /></template>
          </el-table-column>
        </el-table>
        <div v-else class="empty-block">
          <el-icon class="icon"><CircleCheckFilled /></el-icon>
          <div class="desc">当前没有未处理预警，一切正常</div>
          <el-button size="small" @click="$router.push('/alert/list')">查看历史预警</el-button>
        </div>
      </div>

      <div class="card block">
        <div class="card-head">
          <h3 class="card-title">{{ scope === 'team' ? '组员待办任务' : '我的待办任务' }}</h3>
          <el-link type="primary" :underline="false" @click="$router.push('/task/mine')">全部 →</el-link>
        </div>
        <el-skeleton v-if="loading && !loaded" :rows="5" animated />
        <el-table v-else-if="tasks.length" :data="tasks" size="small" class="dense" @row-click="(r: any) => $router.push(`/task/${r.id}`)">
          <el-table-column label="标题" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">
              <el-link type="primary" :underline="false" @click.stop="$router.push(`/task/${row.id}`)">{{ row.title }}</el-link>
            </template>
          </el-table-column>
          <el-table-column v-if="scope === 'team'" label="负责人" width="90" show-overflow-tooltip>
            <template #default="{ row }">{{ row.owner_name || '-' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="92">
            <template #default="{ row }">
              <el-tag size="small" :type="typeOf(TASK_STATUS, row.status)">{{ labelOf(TASK_STATUS, row.status) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="截止" width="100">
            <template #default="{ row }">
              <span :class="{ 'text-danger': isOverdue(row.due_at) && !['resolved', 'closed'].includes(row.status) }">
                {{ row.due_at ? fromNow(row.due_at) : '-' }}
              </span>
            </template>
          </el-table-column>
        </el-table>
        <div v-else class="empty-block">
          <el-icon class="icon"><Document /></el-icon>
          <div class="desc">暂无可处理的任务</div>
          <el-button size="small" @click="$router.push('/task/mine')">去任务列表</el-button>
        </div>
      </div>
    </div>

    <!-- 图表区 -->
    <div class="grid grid-2 mt-16">
      <div class="card">
        <div class="card-head">
          <h3 class="card-title">近 30 天更新趋势</h3>
          <span class="text-3 text-12">{{ trendMetric === 'delta' ? '日增量（行）' : '检查次数' }}</span>
        </div>
        <el-skeleton v-if="loading && !loaded" :rows="6" animated />
        <EChart v-else-if="hasTrend" :option="trendOption" height="260px" />
        <EmptyState v-else description="暂无可统计的更新数据" />
      </div>
      <div class="card">
        <div class="card-head">
          <h3 class="card-title">资源状态构成</h3>
          <el-link type="primary" :underline="false" @click="$router.push('/resource/list')">资源台账 →</el-link>
        </div>
        <el-skeleton v-if="loading && !loaded" :rows="6" animated />
        <div v-else-if="stateDist.length" class="pie-wrap">
          <EChart :option="statePieOption" height="220px" class="pie" />
          <div class="legend-list">
            <div v-for="d in stateDist" :key="d.name" class="legend-row">
              <span class="dot" :style="{ background: d.color }" />
              <span class="lbl">{{ d.name }}</span>
              <span class="num val">{{ d.value }}</span>
              <span class="num pctv text-3">{{ totalResources ? ((d.value / totalResources) * 100).toFixed(0) + '%' : '-' }}</span>
            </div>
          </div>
        </div>
        <EmptyState v-else description="暂无资源" />
      </div>
    </div>

    <!-- 团队概览：人员负载 -->
    <div v-if="scope === 'team'" class="card mt-16">
      <div class="card-head">
        <h3 class="card-title">人员负载</h3>
        <span class="text-3 text-12">数据范围：{{ auth.dataScope === 'ALL' ? '全部' : '本组' }}</span>
      </div>
      <el-skeleton v-if="loading && !loaded" :rows="4" animated />
      <el-table v-else-if="teamLoad.length" :data="teamLoad" size="small">
        <el-table-column label="成员" width="180">
          <template #default="{ row }">
            <div class="flex gap-8">
              <UserAvatar :name="row.name" :size="22" />
              <span>{{ row.name }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="负责资源" width="110" align="right">
          <!-- 后端 team_load 暂不返回 resources：显示「—」而不是空白，保持各列对齐 -->
          <template #default="{ row }"><span class="num" :class="{ 'text-3': row.resources == null }">{{ row.resources ?? '—' }}</span></template>
        </el-table-column>
        <el-table-column label="进行中任务" width="110" align="right">
          <template #default="{ row }"><span class="num">{{ row.open }}</span></template>
        </el-table-column>
        <el-table-column label="超期" width="90" align="right">
          <template #default="{ row }">
            <span class="num" :class="{ 'text-danger': row.overdue > 0 }">{{ row.overdue }}</span>
          </template>
        </el-table-column>
        <el-table-column label="本周完成" width="110" align="right">
          <template #default="{ row }"><span class="num" :class="row.weekDone ? 'text-success' : 'text-3'">{{ row.weekDone || 0 }}</span></template>
        </el-table-column>
        <el-table-column label="负载" min-width="160">
          <template #default="{ row }">
            <el-progress :percentage="row.load" :stroke-width="6" :show-text="false" :color="loadColor(row.load)" />
          </template>
        </el-table-column>
      </el-table>
      <EmptyState v-else description="暂无团队负载数据" />
    </div>
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowRight, Document, InfoFilled, Plus, Refresh } from '@element-plus/icons-vue'
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { safeGet } from '@/api/http'
import EChart from '@/components/charts/EChart.vue'
import CopyText from '@/components/common/CopyText.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import SeverityTag from '@/components/common/SeverityTag.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { ALERT_CATEGORIES, RESOURCE_STATES, TASK_ACTIVE_STATUSES, TASK_STATUS, labelOf, typeOf } from '@/utils/constants'
import { fmtNumber, fromNow, isOverdue } from '@/utils/format'

const auth = useAuthStore()
const router = useRouter()
const loading = ref(false)
const loaded = ref(false)
const scope = ref<'mine' | 'team'>('mine')
const overview = ref<any>(null)
const alerts = ref<any[]>([])
const tasks = ref<any[]>([])
const trendRaw = ref<{ dates: string[]; series: { name: string; data: (number | null)[] }[] }>({ dates: [], series: [] })
const trendMetric = ref<'delta' | 'count'>('delta')

/** 管理员/组长（TEAM、ALL）可见"团队概览" */
const canTeam = computed(() => auth.isAdmin || auth.dataScope === 'TEAM' || auth.dataScope === 'ALL')

const greeting = computed(() => {
  const h = new Date().getHours()
  const g = h < 6 ? '凌晨好' : h < 12 ? '早上好' : h < 14 ? '中午好' : h < 18 ? '下午好' : '晚上好'
  const openN = overview.value?.open_alert ?? alerts.value.length
  const taskN = overview.value?.my_open_tasks ?? tasks.value.length
  return `${g}，${auth.displayName || '同学'} · 今天有 ${openN + taskN} 项待关注`
})

/**
 * 跳转前先判定页面权限（三层模型的页面层）。
 *
 * 否则"没资源台账权限"的账号点 KPI 卡会被路由守卫弹到 403 页——
 * 用户莫名其妙地"被踢出工作台"。有权限才给链接，没权限给人话提示。
 */
const go = (path: string, pageKey: string) => {
  if (!auth.hasPage(pageKey)) {
    ElMessage.info('没有该页面的访问权限，请联系管理员分配角色')
    return
  }
  router.push(path)
}

const tips = computed(() => {
  const o = overview.value || {}
  const list: { text: string; go?: string; page?: string }[] = []
  if (o.my_overdue_tasks > 0) list.push({ text: `你有 ${o.my_overdue_tasks} 个任务已超期`, go: '/task/mine', page: 'task.list' })
  if (o.check_failed_today > 0) list.push({ text: `今日 ${o.check_failed_today} 次采集失败，请到采集记录排查`, go: '/resource/jobs', page: 'res.job' })
  if (o.p1_open > 0) list.push({ text: `${o.p1_open} 条 P1 预警未处理`, go: '/alert/list?severity=P1', page: 'alert.list' })
  if (o.stale_unknown > 0) list.push({ text: `${o.stale_unknown} 个资源状态未知（首次采集未成功）`, go: '/resource/list?state=unknown', page: 'res.list' })
  return list.slice(0, 3)
})

const kpis = computed(() => {
  const o = overview.value || {}
  if (scope.value === 'team') {
    return [
      { label: '团队资源', value: fmtNumber(o.team_resource_total ?? o.resource_total), sub: `覆盖 ${o.owner_count ?? '-'} 名成员`, color: '#111827', go: '/resource/list', page: 'res.list', icon: 'Coin' },
      { label: '团队未处理预警', value: fmtNumber(o.team_open_alert ?? o.open_alert), sub: `今日新增 ${o.team_today_alert ?? o.today_alert ?? 0}`, color: '#dc2626', badge: o.p1_open ? `P1 ${o.p1_open}` : '', badgeType: 'danger', go: '/alert/list', page: 'alert.list', icon: 'Bell' },
      { label: '团队待办任务', value: fmtNumber(o.team_open_tasks ?? o.my_open_tasks), sub: `超期 ${o.team_overdue_tasks ?? 0}`, color: '#f59e0b', go: '/task/all', page: 'task.list', icon: 'Document' },
      { label: '今日采集成功率', value: fmtPct(o.check_success_rate), sub: `P95 耗时 ${o.p95_duration_ms != null ? Math.round(o.p95_duration_ms) + ' ms' : '-'}`, color: '#16a34a', go: '/resource/jobs', page: 'res.job', icon: 'TrendCharts' },
    ]
  }
  return [
    { label: '我的资源', value: fmtNumber(o.my_resource_total ?? o.resource_total), sub: `重点 ${o.important_total ?? 0} 个`, color: '#111827', go: '/resource/list', page: 'res.list', icon: 'Coin' },
    { label: '今日异常', value: fmtNumber(o.today_alert), sub: `未处理 ${o.open_alert ?? 0}`, color: '#dc2626', badge: o.p1_open ? `P1 ${o.p1_open}` : '', badgeType: 'danger', go: '/alert/list', page: 'alert.list', icon: 'Bell' },
    { label: '我的待办任务', value: fmtNumber(o.my_open_tasks), sub: `超期 ${o.my_overdue_tasks ?? 0}`, color: '#f59e0b', go: '/task/mine', page: 'task.list', icon: 'Document' },
    { label: '采集成功率', value: fmtPct(o.check_success_rate), sub: `今日检查 ${o.check_count_today ?? '-'} 次`, color: '#16a34a', go: '/resource/jobs', page: 'res.job', icon: 'TrendCharts' },
  ]
})

function fmtPct(v?: number | null) {
  if (v === null || v === undefined) return '-'
  const n = v <= 1 ? v * 100 : v
  return `${n.toFixed(1)}%`
}

const hasTrend = computed(() => trendRaw.value.series.some((s) => (s.data || []).some((d) => d !== null && d !== undefined)))

const trendOption = computed(() => {
  const picked = trendRaw.value.series.filter((s) => s.name !== '检查次数' || trendMetric.value !== 'delta') // 默认只看增量
  return {
    tooltip: { trigger: 'axis' },
    grid: { left: 56, right: 20, top: 20, bottom: 28 },
    legend: { show: picked.length > 1, top: 0, icon: 'roundRect', itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 12 } },
    xAxis: {
      type: 'category',
      data: trendRaw.value.dates,
      boundaryGap: false,
      axisLine: { lineStyle: { color: '#e5e7eb' } },
      axisLabel: { color: '#9ca3af', fontSize: 11 },
    },
    yAxis: {
      type: 'value',
      splitLine: { lineStyle: { type: 'dashed', color: '#f0f2f5' } },
      axisLabel: { color: '#9ca3af', fontSize: 11 },
    },
    series: picked.map((s) => ({
      name: s.name,
      type: 'line',
      smooth: true,
      showSymbol: false,
      areaStyle: { opacity: 0.07 },
      data: s.data,
    })),
    color: ['#2f6bff', '#16a34a', '#f59e0b'],
    textStyle: { fontSize: 12 },
  }
})

const stateDist = computed(() => {
  const raw = overview.value?.state_dist
  const arr: any[] = Array.isArray(raw)
    ? raw
    : raw && typeof raw === 'object'
      ? Object.entries(raw).map(([k, v]) => ({ name: labelOf(RESOURCE_STATES as any, k), value: v }))
      : []
  return arr.map((d) => {
    const meta = RESOURCE_STATES.find((s) => s.label === d.name)
    return { name: d.name, value: Number(d.value) || 0, color: meta?.color || '#9ca3af' }
  })
})

const totalResources = computed(() => stateDist.value.reduce((a, b) => a + b.value, 0))

const statePieOption = computed(() => ({
  tooltip: { trigger: 'item', formatter: '{b}: {c} ({d}%)' },
  color: stateDist.value.map((d) => d.color),
  series: [
    {
      type: 'pie',
      radius: ['52%', '76%'],
      center: ['50%', '50%'],
      avoidLabelOverlap: true,
      itemStyle: { borderColor: '#fff', borderWidth: 2 },
      label: { show: false },
      data: stateDist.value.map((d) => ({ name: d.name, value: d.value })),
    },
  ],
  textStyle: { fontSize: 12 },
}))

const teamLoad = computed(() => {
  const raw = overview.value?.team_load || overview.value?.member_load || []
  if (!Array.isArray(raw)) return []
  return raw
    .map((m: any) => {
      const open = Number(m.open_tasks ?? m.open ?? 0)
      const overdue = Number(m.overdue_tasks ?? m.overdue ?? 0)
      const load = Math.min(100, Math.round(((open + overdue * 2) / 10) * 100))
      return {
        name: m.name || m.display_name || m.username || '-',
        resources: Number(m.resources ?? m.resource_total ?? 0),
        open,
        overdue,
        weekDone: Number(m.week_done ?? m.weekDone ?? 0),
        load,
      }
    })
    .sort((a: any, b: any) => b.load - a.load)
    .slice(0, 12)
})

function loadColor(v: number) {
  if (v >= 80) return '#dc2626'
  if (v >= 50) return '#f59e0b'
  return '#16a34a'
}

async function loadAll() {
  loading.value = true
  try {
    const team = scope.value === 'team'
    const [o, a, t, tr] = await Promise.all([
      safeGet<any>('/home/overview', { scope: scope.value }, {}),
      safeGet<any>('/alerts', { page: 1, page_size: 6, status: 'open', sort: '-first_fired_at', scope: team ? 'team' : 'mine' }, { items: [] }),
      // ⚠️ 状态口径必须用「未闭环」全集：运维任务是 7 态
      // （pending_receive/received/assigned/processing），旧写的 open,in_progress,pending 是专项任务旧态，
      // 导致运维任务永远查不到 → 「我的待办任务」恒为空。统一取后端 TASK_STATUS_ACTIVE。
      safeGet<any>('/tasks', {
        page: 1,
        page_size: 6,
        mine: !team,
        status: TASK_ACTIVE_STATUSES.join(','),
        sort: '-updated_at',
        scope: scope.value,
      }, { items: [] }),
      safeGet<any>('/home/trend', { days: 30, scope: scope.value }, null),
    ])
    overview.value = o || {}
    alerts.value = a?.items || []
    tasks.value = t?.items || []
    trendRaw.value = normalizeTrend(tr)
  } finally {
    loading.value = false
    loaded.value = true
  }
}

/** 兼容两种趋势返回：{dates,series:[{name,data}]} 或 [{date, delta, count}] */
function normalizeTrend(tr: any): { dates: string[]; series: { name: string; data: (number | null)[] }[] } {
  if (!tr) return { dates: [], series: [] }
  if (Array.isArray(tr?.dates) && Array.isArray(tr?.series)) return tr
  if (Array.isArray(tr?.items)) {
    const items = tr.items
    return {
      dates: items.map((i: any) => i.date || i.day || ''),
      series: [
        { name: '日增量', data: items.map((i: any) => i.delta ?? i.rows_delta ?? null) },
        { name: '检查次数', data: items.map((i: any) => i.checks ?? i.check_count ?? null) },
      ],
    }
  }
  if (Array.isArray(tr)) {
    return {
      dates: tr.map((i: any) => i.date || i.day || ''),
      series: [
        { name: '日增量', data: tr.map((i: any) => i.delta ?? i.rows_delta ?? null) },
        { name: '检查次数', data: tr.map((i: any) => i.checks ?? i.check_count ?? null) },
      ],
    }
  }
  return { dates: [], series: [] }
}

watch(scope, () => {
  if (scope.value === 'team' && !canTeam.value) {
    scope.value = 'mine'
    return
  }
  loadAll()
})

onMounted(() => {
  if (!canTeam.value) scope.value = 'mine'
  loadAll()
})

</script>

<style scoped lang="scss">
.tips {
  display: flex; align-items: center; gap: 16px; flex-wrap: wrap;
  background: #fffaf0; border: 1px solid #fde9c8; border-radius: var(--dsj-radius);
  padding: 8px 14px; margin-bottom: 12px; font-size: 12px; color: #92400e;
  .tip-icon { color: var(--dsj-warning); }
  .tip-item { cursor: pointer; display: inline-flex; align-items: center; gap: 2px; }
  .tip-item:hover { text-decoration: underline; }
  .go { font-size: 11px; }
}
/* KPI 卡片：4 列等宽，**三行定高对齐**。
   对齐四要素：
   ① 容器 grid + `align-items: stretch` → 同一行卡片等高（内容多的一张决定行高，其余撑满）；
   ② 卡片 `display:flex; flex-direction:column` + `height:100%`；
   ③ **标签 / 数值 / 副标题三行各自定高**（`.kpi-label` 40px、`.kpi-value` 38px、`.kpi-sub` 22px）——
      只用 `justify-content: space-between` 是不够的：副标题行数不同（或有无 badge）时数值会上下错位；
   ④ 标签**允许折成两行**（`min-height` 而不是 `height` + `line-clamp:2`）：四个团队指标名较长，
      禁止 `nowrap` 被裁掉；
   ⑤ 底部两张"最新预警 / 我的待办"表格卡也等高（`.block :deep(.el-table)` 撑满余下高度）。 */
.kpis { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px; margin-bottom: 16px; align-items: stretch; }
.kpi-card {
  display: flex;
  flex-direction: column;
  height: 100%;          // 撑满 grid 单元格，与同排最高的一张齐平
  min-height: 112px;     // 兜底最小高度（骨架屏与单行内容时也保持一致观感）
}
/* 标签行：固定占两行高度 → 数值行在任何卡片上都在同一基线 */
.kpi-label {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  height: 40px;
  line-height: 20px;
  overflow: hidden;
  .el-icon { flex: 0 0 auto; margin-top: 3px; }
}
/* 数值行：固定 38px（与全局 .kpi-value 的 line-height 一致），字号大也不顶到下一行 */
.kpi-value { flex: 0 0 auto; height: 38px; line-height: 38px; margin-top: 0; }
/* 副标题行：固定一行 + 结尾省略号，避免 badge 把行撑成两行导致整卡错位 */
.kpi-sub {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  height: 22px;
  line-height: 22px;
  overflow: hidden;
  white-space: nowrap;
  > span:first-child { overflow: hidden; text-overflow: ellipsis; min-width: 0; }
}
.kpi-badge { margin-left: 6px; }
.main-grid { margin-bottom: 0; }
/* 下方两张图卡同样等高：卡片 body 撑满，避免"更新趋势/资源状态"一块高一块矮 */
.grid { align-items: stretch; }
.grid > .card { display: flex; flex-direction: column; height: 100%; }
.grid > .card .card-head { flex: 0 0 auto; }
.block { display: flex; flex-direction: column; }
.block :deep(.el-table) { flex: 1 1 auto; }
.dense :deep(.el-table__row) { cursor: pointer; height: 40px; }
.sk .sk-line { height: 12px; border-radius: 4px; background: #f0f2f5; margin-top: 10px; }
.sk-line.w60 { width: 60%; } .sk-line.w40 { width: 40%; } .sk-line.tall { height: 26px; }
.pie-wrap { display: flex; align-items: center; gap: 12px; }
.pie { width: 55% !important; }
.legend-list { flex: 1; display: flex; flex-direction: column; gap: 8px; }
.legend-row { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.legend-row .lbl { flex: 1; color: var(--dsj-text-2); }
.legend-row .val { font-weight: 600; }
.legend-row .pctv { width: 42px; text-align: right; }
@media (max-width: 1280px) { .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 1024px) { .main-grid { grid-template-columns: minmax(0, 1fr); } .pie-wrap { flex-direction: column; } .pie { width: 100% !important; } }
</style>
