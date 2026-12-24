<template>
  <!--
    任务看板（docs/24）——管理视角。
    核心问题：「组里现在谁在干什么、谁拖了、这周干了多少」。
    数据全部来自 `GET /boards/task-board` 一次请求，**前端不拼口径**（F4 约定）。
  -->
  <PageContainer :title="'任务看板'" :subtitle="subtitle">
    <template #actions>
      <el-radio-group v-model="scope" size="small" @change="reload">
        <el-radio-button value="team">团队</el-radio-button>
        <el-radio-button value="mine">只看我的</el-radio-button>
      </el-radio-group>
      <el-select v-model="rangeKey" size="small" style="width: 120px" @change="reload">
        <el-option v-for="r in RANGES" :key="r.value" :label="r.label" :value="r.value" />
      </el-select>
      <el-date-picker
        v-if="rangeKey === 'custom'"
        v-model="customRange"
        type="daterange"
        size="small"
        value-format="YYYY-MM-DD"
        start-placeholder="开始"
        end-placeholder="结束"
        style="width: 240px"
        @change="reload"
      />
      <el-select v-model="categoryId" size="small" clearable placeholder="全部任务分类" style="width: 150px" @change="reload">
        <el-option v-for="c in categories" :key="c.id" :label="c.name" :value="c.id" />
      </el-select>
      <el-select v-model="priority" size="small" clearable placeholder="全部优先级" style="width: 120px" @change="reload">
        <el-option v-for="p in TASK_PRIORITY_OPTIONS" :key="p.value" :label="p.label" :value="p.value" />
      </el-select>
      <el-button :icon="Refresh" size="small" :loading="loading" @click="reload">刷新</el-button>
    </template>

    <div class="tb-wrap" v-loading="loading">
      <!-- ① KPI 六宫格 -->
      <div class="tb-kpi">
        <StatCard v-for="k in kpiCards" :key="k.key" :label="k.label" :value="k.value" :unit="k.unit" :hint="k.hint" :tone="k.tone" />
      </div>

      <!-- ② 人员负载矩阵：承办 vs 决策 -->
      <div class="card">
        <div class="card-head">
          <h3>人员负载</h3>
          <div class="head-note">
            <el-tag size="small" type="primary" effect="plain">承办中＝实际在干的活</el-tag>
            <el-tag size="small" type="warning" effect="plain">决策中＝需要他拍板/确认的单</el-tag>
            <span class="text-3">一张单多人协作时，每人各计一次</span>
          </div>
        </div>
        <el-table :data="hostMatrixView" size="small" border class="matrix-table" empty-text="本周期没有进行中的任务">
          <el-table-column prop="name" label="成员" min-width="100" fixed>
            <template #default="{ row }">
              <span class="member-name">{{ row.name }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="doing" label="承办中" width="86" align="right" sortable>
            <template #default="{ row }">
              <span :class="{ 'is-hot': row.doing >= 4 }">{{ row.doing }}</span>
            </template>
          </el-table-column>
          <el-table-column label="其中超期" width="96" align="right" sortable prop="overdue">
            <template #default="{ row }">
              <span :class="{ 'is-danger-text': row.overdue > 0 }">{{ row.overdue }}</span>
            </template>
          </el-table-column>
          <el-table-column label="1-3天" width="74" align="right" prop="overdue_1_3" />
          <el-table-column label="4-7天" width="74" align="right" prop="overdue_4_7" />
          <el-table-column label=">7天" width="70" align="right" prop="overdue_gt_7" />
          <el-table-column label="步骤已完但单未关" width="150" align="right" prop="step_done">
            <template #default="{ row }">
              <span class="text-3">{{ row.step_done }}</span>
            </template>
          </el-table-column>
          <el-table-column label="决策中" width="86" align="right" prop="_deciding" />
          <el-table-column label="待确认" width="80" align="right" prop="_pendingConfirm" />
        </el-table>
      </div>

      <!-- ③ 无主清单 -->
      <div class="card">
        <div class="card-head">
          <h3>无人认领 / 没派活</h3>
          <span class="head-note text-3">
            这两类单在「人员负载」里算不出人——**不处理就不会有人干**
          </span>
        </div>
        <div class="orphan-grid">
          <div class="orphan-col">
            <div class="orphan-title">
              <el-tag size="small" type="warning">待接收</el-tag>
              <b>{{ orphans.unclaimed.length }}</b> 张
              <span class="text-3">已反馈，但还没有人接单</span>
            </div>
            <el-table :data="orphans.unclaimed" size="small" max-height="220" empty-text="没有待接收的单">
              <el-table-column prop="task_no" label="单号" width="150" />
              <el-table-column prop="title" label="标题" show-overflow-tooltip />
              <el-table-column label="截止" width="120">
                <template #default="{ row }">{{ fmtDate(row.due_at) }}</template>
              </el-table-column>
            </el-table>
          </div>
          <div class="orphan-col">
            <div class="orphan-title">
              <el-tag size="small" type="info">已接收但没拆步骤</el-tag>
              <b>{{ orphans.received_no_steps.length }}</b> 张
              <span class="text-3">接收了但还没派给任何人</span>
            </div>
            <el-table :data="orphans.received_no_steps" size="small" max-height="220" empty-text="没有未派的单">
              <el-table-column prop="task_no" label="单号" width="150" />
              <el-table-column prop="title" label="标题" show-overflow-tooltip />
              <el-table-column label="截止" width="120">
                <template #default="{ row }">{{ fmtDate(row.due_at) }}</template>
              </el-table-column>
            </el-table>
          </div>
        </div>
      </div>

      <!-- ④ 进行中任务全景 -->
      <div class="card">
        <div class="card-head">
          <h3>进行中的任务</h3>
          <div class="head-note">
            <el-checkbox v-model="onlyOverdue" size="small">只看超期</el-checkbox>
            <el-input v-model="keyword" size="small" clearable placeholder="搜索标题/单号" style="width: 180px" />
          </div>
        </div>
        <el-table :data="doingRows" size="small" border max-height="420" empty-text="没有进行中的任务">
          <el-table-column prop="task_no" label="单号" width="150" />
          <el-table-column label="标题" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">
              <el-link type="primary" :underline="false" @click="openTask(row)">{{ stripPrefix(row.title) }}</el-link>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="96">
            <template #default="{ row }">
              <el-tag size="small" :type="statusTagType(row.status)" effect="plain">{{ statusLabel(row.status) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="优先级" width="82">
            <template #default="{ row }">
              <el-tag size="small" :type="TASK_PRIORITY_META[row.priority]?.type || 'info'" effect="plain">
                {{ taskPriorityLabel(row.priority) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="承办人" min-width="150">
            <template #default="{ row }">
              <template v-if="row.hosts.length">
                <span v-for="(h, i) in row.hosts" :key="h.user_id">
                  <span class="chip">{{ h.name }}</span><span v-if="i < row.hosts.length - 1">、</span>
                </span>
              </template>
              <span v-else class="text-3">— 无人</span>
            </template>
          </el-table-column>
          <el-table-column label="决策人" width="110">
            <template #default="{ row }">
              <span class="text-3">{{ row.deciders.map((d: any) => d.name).join('、') || '-' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="截止" width="128">
            <template #default="{ row }">
              <span :class="{ 'is-danger-text': row.overdue }">{{ fmtDate(row.due_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="进展" width="120">
            <template #default="{ row }">
              <span v-if="row.step_done" class="text-3">步骤已完成，等推进</span>
              <span v-else class="text-3">推进中</span>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </div>
  </PageContainer>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { get } from '@/api/http'
import { listTaskCategories } from '@/api/taskCategory'
import PageContainer from '@/components/common/PageContainer.vue'
import StatCard from '@/components/common/StatCard.vue'
import { TASK_PRIORITY_META, TASK_PRIORITY_OPTIONS, TASK_STATUS, taskPriorityLabel } from '@/utils/constants'

interface BoardRow {
  user_id: number
  name: string
  doing: number
  overdue: number
  overdue_1_3: number
  overdue_4_7: number
  overdue_gt_7: number
  step_done: number
  p1: number
}

interface Brief {
  task_id: number
  task_no: string
  title: string
  status: string
  priority: string
  due_at: string | null
  overdue: boolean
  hosts: { user_id: number; name: string }[]
  deciders: { user_id: number; name: string }[]
  step_done: boolean
}

const router = useRouter()
const loading = ref(false)
const scope = ref<'team' | 'mine'>('team')
const rangeKey = ref('month')
const customRange = ref<[string, string] | null>(null)
const categoryId = ref<number | undefined>()
const priority = ref<string | undefined>()
const categories = ref<{ id: number; name: string }[]>([])
const onlyOverdue = ref(false)
const keyword = ref('')

const RANGES = [
  { value: 'week', label: '本周' },
  { value: 'month', label: '本月' },
  { value: 'quarter', label: '本季度' },
  { value: 'custom', label: '自定义' },
]

const kpi = ref<Record<string, any>>({})
const hostMatrix = ref<BoardRow[]>([])
const deciderMatrix = ref<BoardRow[]>([])
const orphans = ref<{ unclaimed: Brief[]; received_no_steps: Brief[]; no_host_count: number }>({
  unclaimed: [],
  received_no_steps: [],
  no_host_count: 0,
})
const detail = ref<Brief[]>([])
const period = ref<{ start: string; end: string }>({ start: '', end: '' })

const subtitle = computed(
  () => `${period.value.start || ''} ~ ${period.value.end || ''}　承办人＝实际干活的人；决策人＝负责推进的人`,
)

/** 承办人矩阵带上决策维度的两个数（同一成员在两个矩阵各有一行，合成一张表更好读） */
const hostMatrixView = computed(() => {
  const dec = new Map(deciderMatrix.value.map((d) => [d.user_id, d]))
  return hostMatrix.value.map((h) => ({
    ...h,
    _deciding: dec.get(h.user_id)?.doing ?? 0,
    _pendingConfirm: (dec.get(h.user_id) as any)?.pending_confirm ?? 0,
  }))
})

const kpiCards = computed(() => {
  const k = kpi.value || {}
  const rate = k.ontime_rate
  return [
    { key: 'todo', label: '进行中', value: k.todo, unit: '张', hint: '未闭环任务（含待接收、已挂起）', tone: 'primary' as const },
    { key: 'overdue', label: '已超期', value: k.overdue, unit: '张', hint: '截止时间已过仍未闭环', tone: (k.overdue ? 'danger' : 'default') as const },
    { key: 'due_soon', label: '3天内到期', value: k.due_soon, unit: '张', hint: '还没超期，但要盯着', tone: (k.due_soon ? 'warning' : 'default') as const },
    { key: 'unclaimed', label: '没人认领', value: k.unclaimed, unit: '张', hint: '待接收状态，还没有人接单', tone: (k.unclaimed ? 'warning' : 'default') as const },
    {
      key: 'ontime',
      label: '按期完成率',
      value: rate === null || rate === undefined ? '—' : `${Math.round(rate * 100)}`,
      unit: rate === null || rate === undefined ? '' : '%',
      hint: `本周期关闭 ${k.done_period ?? 0} 张，其中 ${k.ontime_sample ?? 0} 张有截止时间参与计算`,
      tone: 'default' as const,
    },
    { key: 'step_done', label: '等推进', value: k.step_done_waiting, unit: '张', hint: '步骤都干完了、但单还没提交/确认', tone: 'default' as const },
  ]
})

const doingRows = computed(() => {
  let rows = detail.value
  if (onlyOverdue.value) rows = rows.filter((r) => r.overdue)
  const kw = keyword.value.trim()
  if (kw) rows = rows.filter((r) => r.task_no.includes(kw) || r.title.includes(kw))
  return rows
})

function stripPrefix(title: string) {
  return title.replace(/^\[看板演示\]/, '')
}

function fmtDate(v: string | null) {
  if (!v) return '—'
  return v.slice(0, 10)
}

function openTask(row: Brief) {
  router.push(`/task/${row.task_id}`)
}

async function loadCategories() {
  try {
    const res = await listTaskCategories({ page_size: 200 } as any)
    categories.value = (res || []).map((c: any) => ({ id: c.id, name: c.category_path || c.name }))
  } catch {
    categories.value = []
  }
}

/** 任务状态码 → 中文（F1：代号必须带中文，且与 utils/constants.ts 同一份来源） */
function statusLabel(code: string) {
  return TASK_STATUS.find((s) => s.value === code)?.label || code
}
function statusTagType(code: string): 'primary' | 'success' | 'warning' | 'info' | 'danger' {
  const t = TASK_STATUS.find((s) => s.value === code)?.type as any
  return t === 'success' || t === 'warning' || t === 'info' || t === 'danger' ? t : 'primary'
}

async function reload() {
  loading.value = true
  try {
    const params: Record<string, unknown> = { scope: scope.value, range: rangeKey.value }
    if (rangeKey.value === 'custom' && customRange.value) {
      params.start = customRange.value[0]
      params.end = customRange.value[1]
    }
    if (categoryId.value) params.category_id = categoryId.value
    if (priority.value) params.priority = priority.value
    const res: any = await get('/boards/task-board', params)
    kpi.value = res.kpi || {}
    hostMatrix.value = res.host_matrix || []
    deciderMatrix.value = res.decider_matrix || []
    orphans.value = res.orphans || { unclaimed: [], received_no_steps: [], no_host_count: 0 }
    detail.value = res.detail || []
    period.value = res.period || { start: '', end: '' }
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadCategories()
  void reload()
})
</script>

<style scoped>
.tb-wrap {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.tb-kpi {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 12px;
  align-items: stretch;
}
@media (max-width: 1280px) {
  .tb-kpi {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
.card {
  display: flex;
  flex-direction: column;
  height: 100%;
  gap: 12px;
}
/* F2：网格里同类卡片不要额外外边距（.card + .card 会把第 2 张卡顶下去） */
.tb-wrap > .card + .card {
  margin-top: 0;
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.card-head h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
}
.head-note {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
}
.member-name {
  font-weight: 500;
}
.chip {
  display: inline-block;
  padding: 0 6px;
  border-radius: 4px;
  background: var(--dsj-primary-bg, #eef3ff);
  color: var(--dsj-primary, #2f6bff);
  font-size: 12px;
  line-height: 20px;
}
.text-3 {
  color: var(--dsj-text-secondary, #8a94a6);
  font-size: 12px;
}
.is-danger-text {
  color: var(--dsj-danger, #dc2626);
  font-weight: 600;
}
.is-hot {
  font-weight: 600;
}
.orphan-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}
@media (max-width: 1100px) {
  .orphan-grid {
    grid-template-columns: 1fr;
  }
}
.orphan-col {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}
.orphan-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}
.matrix-table {
  width: 100%;
}
</style>
