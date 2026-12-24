<template>
  <PageContainer title="工作台" :sub="greeting">
    <template #actions>
      <el-radio-group v-model="scope" size="default">
        <el-radio-button value="mine">我的</el-radio-button>
        <el-radio-button v-if="canTeam" value="team">团队概览</el-radio-button>
      </el-radio-group>
      <el-button :icon="Plus" v-has-perm="'resource:write'" @click="$router.push('/resource/list?create=1')">添加资源</el-button>
      <el-tooltip content="重新拉取工作台数据" placement="bottom">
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

    <!-- ① 任务 KPI（最高权重：任务区永远在第一位） -->
    <div class="kpis">
      <template v-if="loading && !loaded">
        <div v-for="i in 6" :key="i" class="kpi-card sk">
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
          :class="[{ clickable: k.go }, k.tone]"
          @click="k.go && go(k.go, k.page || '')"
        >
          <div class="kpi-label">
            <el-icon v-if="k.icon"><component :is="k.icon" /></el-icon>
            {{ k.label }}
            <el-tooltip v-if="k.help" :content="k.help" placement="top" :show-after="200">
              <el-icon class="kpi-help"><QuestionFilled /></el-icon>
            </el-tooltip>
          </div>
          <div class="kpi-value" :style="{ color: k.color }">{{ k.value }}</div>
          <div class="kpi-sub">
            <span>{{ k.sub }}</span>
            <el-tag v-if="k.badge" :type="(k.badgeType || 'info') as any" size="small" effect="plain" class="kpi-badge">{{ k.badge }}</el-tag>
          </div>
        </div>
      </template>
    </div>

    <!-- ② 主区：左「待办任务」大卡（2/3） + 右「预警」窄栏（1/3，降权） -->
    <div class="grid main-grid">
      <!-- ---- 左：待办任务（任务订单主战场） ---- -->
      <div class="card block task-block">
        <div class="card-head">
          <h3 class="card-title">
            {{ scope === 'team' ? '团队待办任务' : '我的待办任务' }}
            <el-tag v-if="taskKpi.todo" size="small" effect="dark" class="count-tag">{{ taskKpi.todo }}</el-tag>
          </h3>
          <div class="head-extra">
            <el-radio-group v-model="taskFilter" size="small">
              <el-radio-button value="all">全部</el-radio-button>
              <el-radio-button value="p1">高</el-radio-button>
              <el-radio-button value="overdue">超期</el-radio-button>
              <el-radio-button value="confirm">待确认</el-radio-button>
            </el-radio-group>
            <el-link type="primary" :underline="false" @click="$router.push('/task/mine')">全部 →</el-link>
          </div>
        </div>
        <el-skeleton v-if="loading && !loaded" :rows="6" animated />
        <el-table
          v-else-if="filteredTasks.length"
          :data="filteredTasks"
          size="small"
          class="dense"
          @row-click="(r: any) => $router.push(`/task/${r.id}`)"
        >
          <el-table-column label="单号" width="150">
            <template #default="{ row }"><CopyText :text="row.task_no" mono /></template>
          </el-table-column>
          <el-table-column label="标题" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">
              <div class="task-title">
                <span class="ellipsis">{{ row.title }}</span>
                <span v-if="row.rejected_count" class="reject-badge" title="被打回过的任务">打回 {{ row.rejected_count }}</span>
              </div>
              <div class="task-cat text-3 text-12">{{ row.category_name || row.category_path || '未分类' }}</div>
            </template>
          </el-table-column>
          <el-table-column label="优先级" width="72" align="center">
            <template #default="{ row }"><SeverityTag :value="row.priority" kind="task" /></template>
          </el-table-column>
          <el-table-column label="状态" width="96">
            <template #default="{ row }"><TaskStatusTag :value="row.status" /></template>
          </el-table-column>
          <el-table-column label="进度" width="120">
            <template #default="{ row }">
              <div class="prog-cell">
                <el-progress :percentage="row.progress_info?.percent ?? 0" :stroke-width="6" :show-text="false" class="prog-bar" />
                <span class="prog-num">{{ row.progress_info?.percent ?? 0 }}%</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="截止" width="104">
            <template #default="{ row }">
              <span :class="{ 'text-danger': isOverdue(row.due_at) }">{{ row.due_at ? fromNow(row.due_at) : '-' }}</span>
            </template>
          </el-table-column>
          <el-table-column v-if="scope === 'team'" label="接收人" width="90" show-overflow-tooltip>
            <template #default="{ row }">{{ row.received_by_name || '-' }}</template>
          </el-table-column>
        </el-table>
        <div v-else class="empty-block">
          <el-icon class="icon"><Document /></el-icon>
          <div class="desc">{{ taskFilter === 'all' ? '暂无待处理的任务，很清爽' : '当前筛选下没有任务' }}</div>
          <el-button size="small" @click="$router.push('/task/list?create=1')">新建任务</el-button>
        </div>
      </div>

      <!-- ---- 右：预警窄栏（降权：只给数字与趋势，不给长列表） ---- -->
      <div class="card block alert-block">
        <div class="card-head">
          <h3 class="card-title">
            预警摘要
            <el-tooltip placement="top" :show-after="200">
              <template #content>
                预警已降为辅助信息：只显示数量与趋势。<br />
                点数字可进入预警列表处理具体单据。
              </template>
              <el-icon class="kpi-help"><QuestionFilled /></el-icon>
            </el-tooltip>
          </h3>
          <el-link type="primary" :underline="false" @click="$router.push('/alert/list')">全部 →</el-link>
        </div>

        <el-skeleton v-if="loading && !loaded" :rows="4" animated />
        <template v-else>
          <div class="alert-nums">
            <div class="a-item clickable" @click="go('/alert/list', 'alert.list')">
              <div class="a-val" :class="{ danger: alertBrief.open > 0 }">{{ alertBrief.open }}</div>
              <div class="a-label">未闭环</div>
            </div>
            <div class="a-item clickable" @click="go('/alert/list?severity=P1', 'alert.list')">
              <div class="a-val" :class="{ danger: alertBrief.p1 > 0 }">{{ alertBrief.p1 }}</div>
              <div class="a-label">P1 紧急</div>
            </div>
            <div class="a-item clickable" @click="go('/alert/list', 'alert.list')">
              <div class="a-val">{{ alertBrief.today_new }}</div>
              <div class="a-label">今日新增</div>
            </div>
          </div>

          <div class="a-trend">
            <div class="a-trend-head">
              <span class="text-12 text-2">近 7 天新增</span>
              <span class="text-12 text-3">{{ alertBrief.ack_rate !== null ? `30 天处理率 ${fmtPct(alertBrief.ack_rate)}` : '暂无处理率样本' }}</span>
            </div>
            <EChart v-if="alertTrendHasData" :option="alertTrendOption" height="110px" />
            <div v-else class="a-empty text-3 text-12">近 7 天没有新预警</div>
          </div>

          <div v-if="!alertBrief.open" class="a-ok">
            <el-icon class="ok-icon"><CircleCheckFilled /></el-icon>
            <span>当前没有未处理预警</span>
          </div>
        </template>
      </div>
    </div>

    <!-- ③ 新增看板：任务状态漏斗 + 专项任务进展 -->
    <!-- ⚠️ 骨架屏必须**包在卡片槽位内**（不能直接作为 .grid 的子元素与卡片并列），
         否则网格会多出一格，真实卡片被挤到第二行，两卡等高也就无从谈起 -->
    <div class="grid grid-2 mt-16 boards-grid">
      <TaskFunnelBoard
        v-if="loaded"
        :stages="funnel.stages"
        :buckets="funnel.active_percent"
        :avg-handle-hours="funnel.avg_handle_hours"
        :handle-sample="funnel.handle_sample"
      />
      <div v-else class="card"><el-skeleton :rows="6" animated /></div>
      <ProjectProgressBoard v-if="loaded" :projects="projectBoard.projects" :summary="projectBoard.summary" />
      <div v-else class="card"><el-skeleton :rows="6" animated /></div>
    </div>

    <!-- ④ 辅助区（权重最低）：资源/巡检/值班 — 一行小卡 -->
    <div class="aux-row mt-16">
      <div class="card aux-card clickable" @click="go('/resource/list', 'res.list')">
        <div class="aux-label"><el-icon><Coin /></el-icon>我的资源</div>
        <div class="aux-val">{{ opsAux.resource_total }}</div>
        <div class="aux-sub text-3 text-12">
          <span :class="{ 'text-danger': opsAux.resource_unknown > 0 }">状态未知 {{ opsAux.resource_unknown }}</span>
        </div>
      </div>
      <div class="card aux-card clickable" @click="go('/resource/jobs', 'res.job')">
        <div class="aux-label"><el-icon><TrendCharts /></el-icon>今日巡检</div>
        <div class="aux-val">{{ fmtPct(opsAux.check_success_rate) }}</div>
        <div class="aux-sub text-3 text-12">成功率 · 共 {{ opsAux.check_count_today }} 次</div>
      </div>
      <div class="card aux-card">
        <div class="aux-label"><el-icon><Calendar /></el-icon>今日值班</div>
        <div class="aux-val small">{{ opsAux.on_duty.length ? opsAux.on_duty.map((u) => u.name).join('、') : '未排班' }}</div>
        <div class="aux-sub text-3 text-12">休假 {{ opsAux.on_leave_today.length }} 人</div>
      </div>
    </div>

    <!-- 团队概览：人员负载（仅 team 口径） -->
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
import {
  ArrowRight,
  Calendar,
  CircleCheck,
  Clock,
  Coin,
  Document,
  InfoFilled,
  Lightning,
  Plus,
  QuestionFilled,
  Refresh,
  TrendCharts,
  Warning,
} from '@element-plus/icons-vue'
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { safeGet } from '@/api/http'
import EChart from '@/components/charts/EChart.vue'
import CopyText from '@/components/common/CopyText.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import SeverityTag from '@/components/common/SeverityTag.vue'
import TaskStatusTag from '@/components/common/TaskStatusTag.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { TASK_ACTIVE_STATUSES } from '@/utils/constants'
import { fmtNumber, fromNow, isOverdue } from '@/utils/format'
import ProjectProgressBoard from './components/ProjectProgressBoard.vue'
import TaskFunnelBoard from './components/TaskFunnelBoard.vue'

/**
 * 工作台（第二轮重设计，2026-12-10）
 *
 * **设计原则：任务订单权重放高，预警权重放低**，并按新增功能补两块看板。
 *
 * 版面自上而下（数字 = 视觉权重）：
 *   ① 任务 KPI 六宫格（最高）——待办 / 今日到期 / 超期 / 高优先级 / 待我确认 / 本周完成
 *   ② 左 2/3：**待办任务大表**（单号·标题·分类·优先级·状态·进度·截止，可切 高/超期/待确认）
 *      右 1/3：**预警摘要窄栏**（只有 3 个数字 + 7 天趋势小图，不再占主区）
 *   ③ 新增看板：**任务状态漏斗**（7 态分布 + 进度分桶 + 平均处理时长）、**专项任务进展**（各专项任务完成度 + 活跃期）
 *   ④ 辅助小卡：资源 / 巡检 / 今日值班与休假（最低权重，一行）
 *   ⑤ 团队概览：人员负载（仅「团队」口径）
 *
 * 数据来源：**`GET /home/board` 一次请求**给出 ①③④ 与预警摘要，任务大表单独走
 * `/tasks`（要拿到列表页同款的 `progress_info` / `category_name` 字段）。
 * 两个请求都保留，是因为表格需要完整列表字段，而后端聚合块不重复列表逻辑；
 * 若把列表塞进聚合接口，会变成"工作台一改动，任务列表接口就得跟着改"的强耦合。
 *
 * 口径铁律（历史踩坑，详见后端 home_view.py 顶部注释）：
 * - 任务「待办」= 未闭环 7 态（`TASK_ACTIVE_STATUSES`），**不能用 old 的 open/in_progress/pending**，
 *   否则运维任务一条都查不到；
 * - 所有数字以服务端为准，前端不自行聚合（避免"卡片与列表对不上"）。
 */
const auth = useAuthStore()
const router = useRouter()
const loading = ref(false)
const loaded = ref(false)
const scope = ref<'mine' | 'team'>('mine')

const board = ref<any>(null)
const tasks = ref<any[]>([])
const taskFilter = ref<'all' | 'p1' | 'overdue' | 'confirm'>('all')

/** 管理员/组长（TEAM、ALL）可见"团队概览" */
const canTeam = computed(() => auth.isAdmin || auth.dataScope === 'TEAM' || auth.dataScope === 'ALL')

// ---------------------------------------------------------------- 聚合块（带空结构兜底）
const taskKpi = computed(() => board.value?.task_kpi || {
  todo: 0, mine_doing: 0, overdue: 0, due_today: 0, p1_open: 0,
  pending_confirm: 0, week_closed: 0, rejected_waiting: 0,
})
const funnel = computed(() => board.value?.funnel || { stages: [], active_percent: [], avg_handle_hours: null, handle_sample: 0 })
const projectBoard = computed(() => board.value?.project_board || {
  projects: [], summary: { active_projects: 0, active_tasks: 0, overdue: 0, expiring: 0 },
})
const alertBrief = computed(() => board.value?.alert_brief || {
  open: 0, p1: 0, today_new: 0, ack_rate: null, trend: { dates: [], counts: [] },
})
const opsAux = computed(() => board.value?.ops_aux || {
  resource_total: 0, resource_unknown: 0, check_success_rate: null, check_count_today: 0, on_duty: [], on_leave_today: [],
})
const teamLoad = computed(() => board.value?.team_load || [])

const greeting = computed(() => {
  const h = new Date().getHours()
  const g = h < 6 ? '凌晨好' : h < 12 ? '早上好' : h < 14 ? '中午好' : h < 18 ? '下午好' : '晚上好'
  const t = taskKpi.value.todo
  const a = alertBrief.value.open
  return `${g}，${auth.displayName || '同学'} · ${t} 个任务待处理${a ? `、${a} 条预警未闭环` : ''}`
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
  const k = taskKpi.value
  const ax = opsAux.value
  const a = alertBrief.value
  const list: { text: string; go?: string; page?: string }[] = []
  // 任务优先（权重高），巡检/预警排后面
  if (k.overdue > 0) list.push({ text: `你有 ${k.overdue} 个任务已超期`, go: '/task/mine', page: 'task.list' })
  if (k.due_today > 0) list.push({ text: `今天有 ${k.due_today} 个任务到期`, go: '/task/mine', page: 'task.list' })
  if (k.pending_confirm > 0) list.push({ text: `${k.pending_confirm} 个任务待你确认`, go: '/task/mine?status=resolved', page: 'task.list' })
  if (k.rejected_waiting > 0) list.push({ text: `${k.rejected_waiting} 个任务被打回过，需重新处理`, go: '/task/mine', page: 'task.list' })
  if (ax.resource_unknown > 0) list.push({ text: `${ax.resource_unknown} 个资源状态未知（首次采集未成功）`, go: '/resource/list?state=unknown', page: 'res.list' })
  if (a.p1 > 0) list.push({ text: `${a.p1} 条 P1 预警未处理`, go: '/alert/list?severity=P1', page: 'alert.list' })
  return list.slice(0, 3)
})

/** 任务 KPI 六宫格：全部以服务端 `task_kpi` 为准 */
const kpis = computed(() => {
  const k = taskKpi.value
  const team = scope.value === 'team'
  return [
    {
      label: team ? '团队待办任务' : '我的待办任务',
      value: fmtNumber(k.todo),
      sub: k.mine_doing ? `处理中 ${k.mine_doing}` : '按优先级排序',
      color: '#111827',
      icon: Document,
      tone: 'primary',
      go: team ? '/task/all' : '/task/mine',
      page: 'task.list',
      help: '尚未闭环的任务（待接收/已接收/已派发/处理中），不含待确认与已关闭',
    },
    {
      label: '今日到期',
      value: fmtNumber(k.due_today),
      sub: '截止今天 23:59',
      color: '#F59E0B',
      icon: Clock,
      go: '/task/mine',
      page: 'task.list',
      help: '截止日期落在今天的未闭环任务',
    },
    {
      label: '已超期',
      value: fmtNumber(k.overdue),
      sub: k.overdue ? '请优先处理' : '暂无超期',
      color: k.overdue ? '#DC2626' : '#16A34A',
      icon: Warning,
      badge: k.overdue ? '需关注' : '',
      badgeType: 'danger',
      go: '/task/mine',
      page: 'task.list',
      help: '截止时间已过但还没有关闭的任务',
    },
    {
      label: '高优先级',
      value: fmtNumber(k.p1_open),
      sub: '影响业务，需立即处理',
      color: k.p1_open ? '#DC2626' : '#16A34A',
      icon: Lightning,
      badge: k.p1_open ? '立即' : '',
      badgeType: 'danger',
      go: '/task/mine?priority=P1',
      page: 'task.list',
      help: '优先级为「高」的未闭环任务',
    },
    {
      label: '待我确认',
      value: fmtNumber(k.pending_confirm),
      sub: '处理人已提交结果',
      color: '#8B5CF6',
      icon: CircleCheck,
      go: '/task/mine?status=resolved',
      page: 'task.list',
      help: '你作为接收人需要确认或打回的任务（闭环最后一步）',
    },
    {
      label: '本周完成',
      value: fmtNumber(k.week_closed),
      sub: '近 7 天关闭',
      color: '#16A34A',
      icon: TrendCharts,
      go: '/task/mine?status=closed',
      page: 'task.list',
      help: '最近 7 天确认关闭的任务数',
    },
  ]
})

/** 任务表的本地筛选（只是视图过滤，不改服务端口径；数据量是工作台的 top N） */
const filteredTasks = computed(() => {
  const rows = tasks.value
  if (taskFilter.value === 'p1') return rows.filter((r) => r.priority === 'P1')
  if (taskFilter.value === 'overdue') return rows.filter((r) => isOverdue(r.due_at))
  if (taskFilter.value === 'confirm') return rows.filter((r) => r.status === 'resolved')
  return rows
})

const alertTrendHasData = computed(() => (alertBrief.value.trend?.counts || []).some((c: number) => c > 0))

const alertTrendOption = computed(() => {
  const t = alertBrief.value.trend || { dates: [], counts: [] }
  return {
    grid: { left: 28, right: 8, top: 8, bottom: 18 },
    tooltip: { trigger: 'axis' },
    xAxis: {
      type: 'category',
      data: (t.dates || []).map((d: string) => d.slice(5)),
      axisLine: { lineStyle: { color: '#e5e7eb' } },
      axisLabel: { color: '#9ca3af', fontSize: 10 },
      axisTick: { show: false },
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      splitLine: { lineStyle: { type: 'dashed', color: '#f0f2f5' } },
      axisLabel: { color: '#9ca3af', fontSize: 10 },
    },
    series: [
      {
        type: 'line',
        smooth: true,
        showSymbol: true,
        symbolSize: 4,
        areaStyle: { opacity: 0.12 },
        itemStyle: { color: '#F59E0B' },
        lineStyle: { color: '#F59E0B', width: 2 },
        data: t.counts || [],
      },
    ],
    textStyle: { fontSize: 11 },
  }
})

function fmtPct(v?: number | null) {
  if (v === null || v === undefined) return '-'
  const n = v <= 1 ? v * 100 : v
  return `${n.toFixed(1)}%`
}

function loadColor(v: number) {
  if (v >= 80) return '#dc2626'
  if (v >= 50) return '#f59e0b'
  return '#16a34a'
}

async function loadAll() {
  loading.value = true
  try {
    const team = scope.value === 'team'
    // 任务表：未闭环 7 态 + resolved（批处理/确认都在待办里）
    const statusList = [...TASK_ACTIVE_STATUSES, 'resolved']
    const [b, t] = await Promise.all([
      safeGet<any>('/home/board', { scope: scope.value }, {}),
      safeGet<any>(
        '/tasks',
        {
          page: 1,
          page_size: 10,
          mine: !team,
          status: statusList.join(','),
          sort: 'priority,due_at',
          scope: scope.value,
        },
        { items: [] },
      ),
    ])
    board.value = b || {}
    tasks.value = t?.items || []
  } finally {
    loading.value = false
    loaded.value = true
  }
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

/* KPI 卡片：6 列等宽，**三行定高对齐**（对齐规则见 AGENTS.md §4.0 F2）。
   ① grid + `align-items: stretch` → 同排等高；② 卡片 flex column + height:100%；
   ③ 标签/数值/副标题三行各自定高；④ 标签允许折两行。 */
.kpis { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 12px; margin-bottom: 16px; align-items: stretch; }
.kpi-card {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 108px;
  &.primary { border-left: 3px solid var(--dsj-primary); }
}
.kpi-label {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  height: 36px;
  line-height: 20px;
  overflow: hidden;
  .el-icon { flex: 0 0 auto; margin-top: 3px; }
}
.kpi-help { margin-left: 2px; color: var(--dsj-text-3); cursor: help; font-size: 12px; align-self: center; }
.kpi-value { flex: 0 0 auto; height: 36px; line-height: 36px; margin-top: 0; font-size: 26px; }
.kpi-sub {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  height: 20px;
  line-height: 20px;
  overflow: hidden;
  white-space: nowrap;
  font-size: 12px;
  > span:first-child { overflow: hidden; text-overflow: ellipsis; min-width: 0; }
}
.kpi-badge { margin-left: 6px; }

/* 主区：任务大卡占 2/3，预警窄栏占 1/3 —— 这就是「任务权重高、预警权重低」的版面表达。
   窄栏最小 300px：预警区只有 3 个数字 + 一张 110px 小图，再窄会挤成竖排。 */
.main-grid { grid-template-columns: minmax(0, 2fr) minmax(300px, 1fr); margin-bottom: 0; }
/* 等高铁律（AGENTS.md §4.0 F2）：网格内的卡片必须撑满单元格。
   全局 `index.scss` 已对 `.grid > .card` 写了同等规则，但**子组件渲染出来的卡片**
   （TaskFunnelBoard / ProjectProgressBoard 的根节点）在父组件的 scoped 样式里命中不到，
   必须在子组件内部自己写 `height:100%`——否则两卡一高一矮（实测 316 vs 429）。 */
.grid { align-items: stretch; }
.grid > .card,
.boards-grid > .card { display: flex; flex-direction: column; height: 100%; }
.grid > .card .card-head { flex: 0 0 auto; }
.block { display: flex; flex-direction: column; }
.block :deep(.el-table) { flex: 1 1 auto; }
.task-block .card-title { display: flex; align-items: center; gap: 8px; }
.count-tag { font-variant-numeric: tabular-nums; }
.dense :deep(.el-table__row) { cursor: pointer; height: 52px; }
.task-title { display: flex; align-items: center; gap: 6px; min-width: 0; }
.reject-badge {
  flex: 0 0 auto; font-size: 11px; color: var(--dsj-danger);
  background: #fef2f2; border-radius: 3px; padding: 0 4px;
}
.task-cat { margin-top: 2px; }
.prog-cell { display: flex; align-items: center; gap: 6px; }
.prog-bar { flex: 1; }
.prog-num { width: 32px; text-align: right; font-size: 12px; font-variant-numeric: tabular-nums; color: var(--dsj-text-2); }

/* 预警窄栏：数字 + 小趋势图，高度与左卡对齐 */
.alert-nums { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-bottom: 12px; }
.a-item {
  text-align: center;
  padding: 10px 4px;
  background: var(--dsj-bg);
  border-radius: var(--dsj-radius-sm);
  &.clickable { cursor: pointer; &:hover { background: var(--dsj-primary-soft); } }
}
.a-val {
  font-size: 22px; font-weight: 700; line-height: 26px; color: var(--dsj-text-1);
  font-variant-numeric: tabular-nums;
  &.danger { color: var(--dsj-danger); }
}
.a-label { font-size: 12px; color: var(--dsj-text-3); margin-top: 2px; }
.a-trend { margin-top: 4px; }
.a-trend-head { display: flex; align-items: baseline; justify-content: space-between; margin-bottom: 2px; }
.a-empty { padding: 24px 0; text-align: center; }
.a-ok {
  display: flex; align-items: center; justify-content: center; gap: 6px;
  margin-top: 10px; padding: 8px; border-radius: var(--dsj-radius-sm);
  background: #f0fdf4; color: var(--dsj-success); font-size: 12px;
}
.ok-icon { font-size: 14px; }

/* 辅助区：一行三张小卡，权重最低 */
.aux-row { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.aux-card { padding: 12px 14px; }
.aux-card.clickable { cursor: pointer; &:hover { box-shadow: var(--dsj-shadow-hover); } }
.aux-label { display: flex; align-items: center; gap: 5px; font-size: 12px; color: var(--dsj-text-3); }
.aux-val {
  font-size: 20px; font-weight: 700; line-height: 26px; margin-top: 4px;
  font-variant-numeric: tabular-nums;
  &.small { font-size: 14px; line-height: 26px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
}
.aux-sub { margin-top: 2px; }

.sk .sk-line { height: 12px; border-radius: 4px; background: #f0f2f5; margin-top: 10px; }
.sk-line.w60 { width: 60%; } .sk-line.w40 { width: 40%; } .sk-line.tall { height: 26px; }

@media (max-width: 1440px) { .kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 1200px) {
  .main-grid { grid-template-columns: minmax(0, 1fr); }
  .aux-row { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 900px) { .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
</style>
