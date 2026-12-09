<template>
  <div class="phase-panel">
    <div class="card-head">
      <h3 class="card-title">
        分期与里程碑
        <!-- 原 tooltip 是 2 行长解释（「期」的定义 + 维护期例外），悬停就弹太干扰；
             改为常显灰字提示，不遮挡时间线 -->
        <el-tooltip v-bind="TOOLTIP_DELAY" content="一期一组任务，全部闭环即达成" placement="top">
          <el-icon class="text-3"><QuestionFilled /></el-icon>
        </el-tooltip>
      </h3>
      <div class="head-extra">
        <el-button :icon="Refresh" size="small" :loading="loading" @click="load">刷新</el-button>
        <el-button v-if="canManage" type="primary" size="small" :icon="Plus" @click="openCreate">新建期</el-button>
      </div>
    </div>

    <el-alert v-if="loadError" type="error" :closable="false" show-icon class="mb-12" :title="`分期加载失败：${loadError}`">
      <template #default><el-button size="small" @click="load">重试</el-button></template>
    </el-alert>

    <div v-if="loading && !phases.length" class="card-skeleton"><el-skeleton :rows="5" animated /></div>

    <EmptyState v-else-if="!phases.length" description="还没有分期">
      <template v-if="canManage">
        <el-button type="primary" @click="openCreate">新建第一期</el-button>
      </template>
      <span v-else class="text-3">负责人还没开始规划分期</span>
    </EmptyState>

    <div v-else class="timeline">
      <div v-for="(p, idx) in phases" :key="p.id" class="tl-item" :class="[`st-${p.status}`, { maint: p.kind === 'maintenance' }]">
        <div class="tl-axis">
          <span class="tl-dot" />
          <span v-if="idx < phases.length - 1" class="tl-line" />
        </div>
        <div class="tl-body">
          <div class="tl-head">
            <span class="tl-no">{{ p.kind === 'maintenance' ? '🔧' : `第 ${p.phase_no} 期` }}</span>
            <span class="tl-name">{{ p.name || '未命名' }}</span>
            <el-tooltip v-if="PHASE_STATUS_HELP[p.status]" v-bind="TOOLTIP_DENSE" :content="PHASE_STATUS_HELP[p.status]" placement="top">
              <el-tag size="small" :type="statusType(p.status)" effect="plain">{{ statusLabel(p.status) }}</el-tag>
            </el-tooltip>
            <el-tag v-else size="small" :type="statusType(p.status)" effect="plain">{{ statusLabel(p.status) }}</el-tag>
            <el-tag v-if="p.kind === 'maintenance'" size="small" type="info" effect="plain">维护期</el-tag>
            <el-tag v-if="p.achieved_source === 'auto'" size="small" type="success" effect="plain">自动达成</el-tag>
            <div class="spacer" />
            <span class="text-3 text-12 num">
              {{ p.start_at ? fmtDate(p.start_at) : '—' }} ~ {{ p.end_at ? fmtDate(p.end_at) : '—' }}
            </span>
          </div>

          <div class="tl-progress">
            <el-progress
              :percentage="clamp(p.progress)"
              :stroke-width="8"
              :color="progressColor(p)"
              :format="() => `${Math.round(p.progress || 0)}%`"
              class="tl-bar"
            />
            <span class="text-2 text-12 num">{{ p.task_done }}/{{ p.task_total }} 任务闭环</span>
            <span v-if="overdueDays(p) > 0 && p.status === 'active'" class="tl-overdue">超期 {{ overdueDays(p) }} 天</span>
          </div>

          <div v-if="p.goal" class="tl-goal text-2"><span class="text-3">目标：</span>{{ p.goal }}</div>
          <div v-if="p.acceptance" class="tl-goal text-2"><span class="text-3">验收：</span>{{ p.acceptance }}</div>

          <div v-if="p.summary_md" class="tl-summary">
            <div class="tl-summary-head" @click="toggleSummary(p.id)">
              <el-icon><component :is="summaryOpen[p.id] ? ArrowDown : ArrowRight" /></el-icon>
              <span>达成总结</span>
              <span class="text-3 text-12">
                由 {{ p.achieved_by_name || '—' }} 于 <RelativeTime :value="p.achieved_at" />
              </span>
            </div>
            <pre v-if="summaryOpen[p.id]" class="tl-summary-body">{{ p.summary_md }}</pre>
          </div>

          <div class="tl-ops">
            <el-button size="small" text :icon="Tickets" @click="openTasks(p)">期内任务</el-button>
            <template v-if="canManage">
              <el-button v-if="p.status === 'planned'" size="small" type="primary" plain @click="onStart(p)">发起本期</el-button>
              <el-tooltip
                v-if="p.status === 'active'"
                :disabled="(p.task_total || 0) > 0"
                placement="top"
                v-bind="TOOLTIP_DELAY"
                content="空期不能算达成，请先归任务"
              >
                <span>
                  <el-button
                    size="small"
                    type="success"
                    plain
                    :disabled="(p.task_total || 0) === 0"
                    @click="onAchieve(p)"
                  >达成里程碑</el-button>
                </span>
              </el-tooltip>
              <el-button v-if="p.status === 'active' || p.status === 'planned'" size="small" @click="onEdit(p)">编辑</el-button>
              <el-button v-if="p.status === 'active'" size="small" @click="onClose(p)">关闭本期</el-button>
              <el-button v-if="p.status === 'achieved' || p.status === 'closed'" size="small" type="primary" plain @click="onNext(p)">
                开启下一期
              </el-button>
              <el-button v-if="p.status === 'active'" size="small" @click="openAssign(p)">批量归期</el-button>
            </template>
          </div>
        </div>
      </div>
    </div>

    <!-- ================================================================ 新建 / 编辑期 -->
    <el-dialog v-model="formVisible" :title="form.id ? '编辑期' : '新建期'" width="520px" @closed="resetForm">
      <el-form label-width="88px">
        <el-form-item label="名称">
          <el-input v-model="form.name" maxlength="60" placeholder="例如：一期 · 基础平台搭建" />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="form.kind" style="width: 100%">
            <el-option v-for="k in PHASE_KIND" :key="k.value" :label="k.label" :value="k.value">
              <div class="opt-row">
                <span>{{ k.label }}</span>
                <span class="opt-help">{{ k.help }}</span>
              </div>
            </el-option>
          </el-select>
        </el-form-item>
        <el-form-item label="起止日期">
          <el-date-picker
            v-model="form.range"
            type="daterange"
            value-format="YYYY-MM-DD"
            start-placeholder="开始"
            end-placeholder="结束"
            style="width: 100%"
          />
          <div class="term-hint">期的日期与专项期限互相独立：期超期不阻断写操作，只做提示</div>
        </el-form-item>
        <el-form-item label="目标">
          <el-input v-model="form.goal" type="textarea" :rows="2" maxlength="300" show-word-limit />
        </el-form-item>
        <el-form-item label="验收标准">
          <el-input v-model="form.acceptance" type="textarea" :rows="2" maxlength="300" show-word-limit />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="formVisible = false">取消</el-button>
        <el-button type="primary" :loading="formSubmitting" @click="submitForm">保存</el-button>
      </template>
    </el-dialog>

    <!-- ================================================================ 达成里程碑 -->
    <el-dialog v-model="achieveVisible" title="达成里程碑" width="520px">
      <el-alert
        v-if="isEmptyPhase"
        type="warning"
        :closable="false"
        show-icon
        class="mb-12"
        title="该期还没有任务，不能算里程碑达成"
      >
        <template #default>
          <span class="text-2">
            空期达成没有业务含义（后端返回 PHASE_NOT_ACHIEVABLE）。如果这一期不继续做，请用「关闭本期」结束；
            要达成里程碑，请先把任务归入本期。
          </span>
        </template>
      </el-alert>
      <el-alert
        v-else
        type="info"
        :closable="false"
        show-icon
        class="mb-12"
        :title="`本期共 ${achieveTarget?.task_total || 0} 个任务，已闭环 ${achieveTarget?.task_done || 0} 个。仍有未闭环任务时需勾选「强制达成」。`"
      />
      <el-form label-width="88px">
        <el-form-item label="达成总结">
          <el-input v-model="achieveSummary" type="textarea" :rows="4" placeholder="本期做了什么、交付了什么（会显示在时间轴上）" />
        </el-form-item>
        <el-form-item v-if="hasOpenTasks" label=" ">
          <el-checkbox v-model="achieveForce">强制达成（本期仍有未闭环任务，操作会留痕）</el-checkbox>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="achieveVisible = false">取消</el-button>
        <el-button v-if="isEmptyPhase" @click="switchToClose">改为关闭本期</el-button>
        <el-button type="primary" :loading="acting" :disabled="isEmptyPhase" @click="doAchieve">确认达成</el-button>
      </template>
    </el-dialog>

    <!-- ================================================================ 开启下一期 -->
    <el-dialog v-model="nextVisible" title="开启下一期" width="480px">
      <el-form label-width="88px">
        <el-form-item label="类型">
          <el-radio-group v-model="nextForm.kind">
            <el-radio-button value="phase">执行期</el-radio-button>
            <el-radio-button value="maintenance">维护期</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="名称">
          <el-input v-model="nextForm.name" placeholder="留空则自动命名" maxlength="60" />
        </el-form-item>
        <el-form-item label="目标">
          <el-input v-model="nextForm.goal" type="textarea" :rows="2" maxlength="300" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="nextVisible = false">取消</el-button>
        <el-button type="primary" :loading="acting" @click="doNext">创建</el-button>
      </template>
    </el-dialog>

    <!-- ================================================================ 期内任务 -->
    <el-drawer v-model="tasksVisible" :title="`期内任务 · ${taskPhase?.name || ''}`" size="min(720px, 92vw)">
      <div class="pt">
        <el-alert
          v-if="!taskRows.length && !taskLoading"
          type="info"
          :closable="false"
          show-icon
          title="本期没有你能看到的任务"
        >
          <template #default>
            <span class="text-2">任务只对参与人（创建人 / 接收人 / 处理人 / 协作者）可见。文档与资料对全体成员开放。</span>
          </template>
        </el-alert>
        <el-table v-else :data="taskRows" v-loading="taskLoading" size="small" row-key="id">
          <el-table-column label="标题" min-width="220">
            <template #default="{ row }">
              <el-link :underline="false" type="primary" @click="openTask(row.id)">{{ row.title || `#${row.id}` }}</el-link>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tooltip v-if="taskStatusHelp(row.status)" v-bind="TOOLTIP_DENSE" :content="taskStatusHelp(row.status)" placement="top">
                <el-tag size="small" :type="statusType(row.status)" effect="plain">{{ statusLabel(row.status) }}</el-tag>
              </el-tooltip>
              <el-tag v-else size="small" :type="statusType(row.status)" effect="plain">{{ statusLabel(row.status) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="处理人" width="110">
            <template #default="{ row }">{{ row.assignee_name || row.owner_name || '—' }}</template>
          </el-table-column>
          <el-table-column label="截止" width="110">
            <template #default="{ row }">{{ row.due_at ? fmtDate(row.due_at) : '未设置' }}</template>
          </el-table-column>
          <el-table-column v-if="canManage" label="操作" width="90" fixed="right">
            <template #default="{ row }">
              <el-link type="danger" :underline="false" @click="onRemoveTask(row)">移出期</el-link>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </el-drawer>

    <!-- ================================================================ 批量归期 -->
    <el-dialog v-model="assignVisible" title="批量归期" width="640px">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        class="mb-12"
        title="只能把任务归入「进行中」的期；已属于其它期的任务会被移动。留空表示不修改归属。"
      />
      <el-select v-model="assignIds" multiple filterable placeholder="选择要归入本期的任务" style="width: 100%" :loading="assignLoading">
        <el-option v-for="t in assignOptions" :key="t.id" :label="`${t.title || '#' + t.id}（${statusLabel(t.status)}）`" :value="t.id" />
      </el-select>
      <template #footer>
        <el-button @click="assignVisible = false">取消</el-button>
        <el-button type="primary" :loading="acting" :disabled="!assignIds.length" @click="doAssign">归入本期</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowRight, Plus, QuestionFilled, Refresh, Tickets } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { errorMessage } from '@/api/http'
import {
  achievePhase,
  addPhaseTasks,
  closePhase,
  createPhase,
  listPhaseTasks,
  listPhases,
  listProjectTasks,
  nextPhase,
  removePhaseTask,
  startPhase,
  updatePhase,
  type ProjectPhase,
  type ProjectTaskRow,
} from '@/api/project'
import EmptyState from '@/components/common/EmptyState.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import { PHASE_KIND, PHASE_STATUS, PHASE_STATUS_HELP, TASK_STATUS } from '@/utils/constants'
import { TOOLTIP_DELAY, TOOLTIP_DENSE } from '@/utils/tooltip'
import { fmtDate } from '@/utils/format'

/**
 * 分期与里程碑（docs/20 §7.2 / §10.4）。
 *
 * - 纵向时间轴：每期一块，显示进度条 / 状态 / 起止 / 超期天数；
 * - 负责人可：建期 / 发起 / 达成（有未闭环任务时 `force`）/ 关闭 / 开启下一期 / 批量归期；
 * - **期内任务抽屉**：`GET /phases/{id}/tasks` 是**参与口径**，非参与成员拿到空列表属预期，
 *   所以空态必须写清"任务只对参与人可见"，不能显示成"本期没有任务"（docs/20 §7.1）。
 */
const props = defineProps<{
  projectId: number
  phases: ProjectPhase[]
  loading?: boolean
  loadError?: string
  canManage?: boolean
}>()
const emit = defineEmits<{ (e: 'refresh'): void }>()

const router = useRouter()
const localPhases = ref<ProjectPhase[]>([])
const phases = computed(() => (props.phases?.length ? props.phases : localPhases.value))
const summaryOpen = reactive<Record<number, boolean>>({})
const acting = ref(false)

function clamp(v?: number | null) {
  return Math.max(0, Math.min(100, Math.round(Number(v) || 0)))
}
function statusLabel(s?: string | null) {
  return PHASE_STATUS.find((x) => x.value === s)?.label || s || '-'
}
function statusType(s?: string | null): 'info' | 'primary' | 'success' | 'danger' | 'warning' {
  return (PHASE_STATUS.find((x) => x.value === s)?.type as 'info' | 'primary' | 'success') || 'info'
}
function taskStatusHelp(s?: string | null) {
  return TASK_STATUS.find((x) => x.value === s)?.help || ''
}
function toggleSummary(id: number) {
  summaryOpen[id] = !summaryOpen[id]
}
/** 超期天数（`end_at` 已过且未达成/关闭） */
function overdueDays(p: ProjectPhase) {
  if (!p.end_at) return 0
  const end = new Date(`${p.end_at}T23:59:59`).getTime()
  if (Number.isNaN(end)) return 0
  const d = Math.floor((Date.now() - end) / 86400000)
  return d > 0 ? d : 0
}
/** 进度条颜色：<30% 灰、30~80% 主蓝、≥80% 绿、超期未达成 橙（docs/20 §10.4） */
function progressColor(p: ProjectPhase) {
  const v = clamp(p.progress)
  if (overdueDays(p) > 0 && p.status === 'active') return 'var(--dsj-warning)'
  if (v >= 80) return 'var(--dsj-success)'
  if (v >= 30) return 'var(--dsj-primary)'
  return '#c0c4cc'
}

async function load() {
  try {
    localPhases.value = await listPhases(props.projectId)
  } catch {
    localPhases.value = []
  }
}

watch(
  () => props.projectId,
  () => {
    if (!props.phases?.length) void load()
  },
  { immediate: true },
)

function done(msg: string) {
  ElMessage.success(msg)
  emit('refresh')
  void load()
}

/* ---------------------------------------------------------------- 建 / 编辑期 */
const formVisible = ref(false)
const formSubmitting = ref(false)
const form = reactive<{
  id: number | null
  name: string
  kind: 'phase' | 'maintenance'
  range: [string, string] | null
  goal: string
  acceptance: string
}>({ id: null, name: '', kind: 'phase', range: null, goal: '', acceptance: '' })

function resetForm() {
  form.id = null
  form.name = ''
  form.kind = 'phase'
  form.range = null
  form.goal = ''
  form.acceptance = ''
}

function openCreate() {
  resetForm()
  formVisible.value = true
}

function onEdit(p: ProjectPhase) {
  resetForm()
  form.id = p.id
  form.name = p.name || ''
  form.kind = (p.kind as 'phase' | 'maintenance') || 'phase'
  form.range = p.start_at && p.end_at ? [p.start_at.slice(0, 10), p.end_at.slice(0, 10)] : null
  form.goal = p.goal || ''
  form.acceptance = p.acceptance || ''
  formVisible.value = true
}

async function submitForm() {
  formSubmitting.value = true
  const payload = {
    name: form.name.trim() || null,
    goal: form.goal.trim() || null,
    acceptance: form.acceptance.trim() || null,
    kind: form.kind,
    start_at: form.range?.[0] || null,
    end_at: form.range?.[1] || null,
  }
  try {
    if (form.id) {
      await updatePhase(form.id, payload)
      done('已保存')
    } else {
      await createPhase(props.projectId, payload)
      done('已创建新的一期')
    }
    formVisible.value = false
  } catch (e) {
    ElMessage.error(`保存失败：${errorMessage(e)}`)
  } finally {
    formSubmitting.value = false
  }
}

/* ---------------------------------------------------------------- 状态动作 */
async function onStart(p: ProjectPhase) {
  try {
    await ElMessageBox.confirm(`发起第 ${p.phase_no} 期后，本期进入「进行中」，可往里归任务。是否继续？`, '发起本期', {
      type: 'info',
      confirmButtonText: '发起',
    })
  } catch {
    return
  }
  try {
    await startPhase(p.id)
    done('本期已发起')
  } catch (e) {
    ElMessage.error(`发起失败：${errorMessage(e)}`)
  }
}

const achieveVisible = ref(false)
const achieveTarget = ref<ProjectPhase | null>(null)
const achieveSummary = ref('')
const achieveForce = ref(false)
/** 空期（`task_total=0`）不能达成：后端 422 `PHASE_NOT_ACHIEVABLE`，连 `force` 也不放开 */
const isEmptyPhase = computed(() => (achieveTarget.value?.task_total || 0) === 0)
const hasOpenTasks = computed(() => {
  const p = achieveTarget.value
  return !!p && (p.task_total || 0) > (p.task_done || 0)
})

/** 空期时把「达成」弹窗切成「关闭本期」流程 */
function switchToClose() {
  const p = achieveTarget.value
  achieveVisible.value = false
  if (p) void onClose(p)
}

function onAchieve(p: ProjectPhase) {
  achieveTarget.value = p
  achieveSummary.value = ''
  achieveForce.value = false
  achieveVisible.value = true
}

async function doAchieve() {
  const p = achieveTarget.value
  if (!p) return
  acting.value = true
  try {
    const res = await achievePhase(p.id, { summary_md: achieveSummary.value.trim() || undefined, force: achieveForce.value })
    achieveVisible.value = false
    done(res.already ? '本期已是达成状态' : res.forced ? '已强制达成（已留痕）' : '里程碑已达成')
  } catch (e) {
    ElMessage.error(`达成失败：${errorMessage(e)}`)
  } finally {
    acting.value = false
  }
}

async function onClose(p: ProjectPhase) {
  let reason = ''
  try {
    const res = await ElMessageBox.prompt(
      `关闭第 ${p.phase_no} 期后不能再往里归任务，遗留任务不会删除（仍可在任务列表处理）。可填写关闭原因：`,
      '关闭本期',
      { type: 'warning', confirmButtonText: '关闭本期', inputPlaceholder: '选填', inputValue: '' },
    )
    reason = (res.value || '').trim()
  } catch {
    return
  }
  try {
    const res = await closePhase(p.id, reason || undefined)
    done(res.open_count ? `本期已关闭（仍有 ${res.open_count} 个未闭环任务）` : '本期已关闭')
  } catch (e) {
    ElMessage.error(`关闭失败：${errorMessage(e)}`)
  }
}

const nextVisible = ref(false)
const nextTarget = ref<ProjectPhase | null>(null)
const nextForm = reactive<{ kind: 'phase' | 'maintenance'; name: string; goal: string }>({ kind: 'phase', name: '', goal: '' })

function onNext(p: ProjectPhase) {
  nextTarget.value = p
  nextForm.kind = 'phase'
  nextForm.name = ''
  nextForm.goal = ''
  nextVisible.value = true
}

async function doNext() {
  const p = nextTarget.value
  if (!p) return
  acting.value = true
  try {
    await nextPhase(p.id, {
      kind: nextForm.kind,
      name: nextForm.name.trim() || undefined,
      goal: nextForm.goal.trim() || undefined,
    })
    nextVisible.value = false
    done('已开启下一期')
  } catch (e) {
    ElMessage.error(`开启失败：${errorMessage(e)}`)
  } finally {
    acting.value = false
  }
}

/* ---------------------------------------------------------------- 期内任务 */
const tasksVisible = ref(false)
const taskPhase = ref<ProjectPhase | null>(null)
const taskRows = ref<ProjectTaskRow[]>([])
const taskLoading = ref(false)

async function openTasks(p: ProjectPhase) {
  taskPhase.value = p
  tasksVisible.value = true
  taskLoading.value = true
  try {
    const res = await listPhaseTasks(p.id, { page: 1, page_size: 50 })
    taskRows.value = res.items || []
  } catch {
    taskRows.value = []
  } finally {
    taskLoading.value = false
  }
}

function openTask(id: number | undefined) {
  router.push(`/task/${id}`)
}

async function onRemoveTask(row: Partial<ProjectTaskRow>) {
  const p = taskPhase.value
  if (!p) return
  try {
    await ElMessageBox.confirm(`把「${row.title || '#' + row.id}」移出本期？任务本身不会被删除。`, '移出期', { type: 'warning' })
  } catch {
    return
  }
  try {
    await removePhaseTask(p.id, row.id as number)
    ElMessage.success('已移出本期')
    taskRows.value = taskRows.value.filter((t) => t.id !== row.id)
    emit('refresh')
    void load()
  } catch (e) {
    ElMessage.error(`移出失败：${errorMessage(e)}`)
  }
}

/* ---------------------------------------------------------------- 批量归期 */
const assignVisible = ref(false)
const assignPhase = ref<ProjectPhase | null>(null)
const assignIds = ref<number[]>([])
const assignOptions = ref<ProjectTaskRow[]>([])
const assignLoading = ref(false)

async function openAssign(p: ProjectPhase) {
  assignPhase.value = p
  assignIds.value = []
  assignVisible.value = true
  assignLoading.value = true
  try {
    const res = await listProjectTasks(props.projectId, { page: 1, page_size: 100 })
    assignOptions.value = res.items || []
  } catch {
    assignOptions.value = []
  } finally {
    assignLoading.value = false
  }
}

async function doAssign() {
  const p = assignPhase.value
  if (!p) return
  acting.value = true
  try {
    const res = await addPhaseTasks(p.id, assignIds.value)
    assignVisible.value = false
    ElMessage.success(`已归期：新增 ${res.added} 个、移动 ${res.moved} 个${res.skipped ? `、跳过 ${res.skipped} 个` : ''}`)
    emit('refresh')
    void load()
  } catch (e) {
    ElMessage.error(`归期失败：${errorMessage(e)}`)
  } finally {
    acting.value = false
  }
}

</script>

<style scoped lang="scss">
.phase-panel { padding: 16px; }
.card-skeleton { padding: 12px; }
.timeline { display: flex; flex-direction: column; }
.tl-item { display: flex; gap: 12px; }
.tl-axis { width: 16px; display: flex; flex-direction: column; align-items: center; flex-shrink: 0; }
.tl-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  margin-top: 6px;
  background: var(--dsj-border);
  border: 2px solid #fff;
  box-shadow: 0 0 0 2px var(--dsj-border);
}
.st-active .tl-dot { background: var(--dsj-primary); box-shadow: 0 0 0 2px var(--dsj-primary-soft); }
.st-achieved .tl-dot { background: var(--dsj-success); box-shadow: 0 0 0 2px #dcfce7; }
.st-closed .tl-dot { background: var(--dsj-text-3); }
.maintenance .tl-dot { background: #0ea5e9; }
.tl-line { flex: 1; width: 2px; background: var(--dsj-border-soft); margin: 4px 0; }
.tl-body {
  flex: 1;
  min-width: 0;
  padding: 0 0 20px;
}
.tl-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.tl-no { font-weight: 600; font-size: 13px; }
.tl-name { font-size: 13px; color: var(--dsj-text-1); }
.tl-progress { display: flex; align-items: center; gap: 10px; margin: 8px 0 6px; }
.tl-bar { flex: 1; max-width: 420px; }
.tl-overdue { font-size: 12px; color: var(--dsj-warning); }
.tl-goal { font-size: 12px; line-height: 1.6; }
.tl-summary {
  margin-top: 6px;
  background: var(--dsj-bg);
  border-radius: var(--dsj-radius-sm);
  padding: 8px 10px;
}
.tl-summary-head { display: flex; align-items: center; gap: 6px; cursor: pointer; font-size: 12px; }
.tl-summary-body { margin: 6px 0 0; white-space: pre-wrap; font-family: inherit; font-size: 12px; color: var(--dsj-text-2); }
.tl-ops { display: flex; gap: 6px; margin-top: 8px; flex-wrap: wrap; }
.pt { min-height: 200px; }
.term-hint { font-size: 12px; color: var(--dsj-text-3); margin-top: 4px; }
</style>
