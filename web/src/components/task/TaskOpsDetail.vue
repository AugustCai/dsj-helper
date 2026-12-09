<template>
  <!--
    运维任务详情（docs/18 §13.2 / D13）
    与专项任务的关键差异：**没有 Markdown 正文、没有编辑锁**；
    内容 = 基本信息 + 问题描述 + 问题截图 + 处理记录时间线 + 按状态显示的操作区。
  -->
  <div class="ops-detail">
    <!-- 顶部 -->
    <div class="head">
      <span class="mono text-3">{{ task.task_no }}</span>
      <el-tag size="small" type="primary" effect="plain">运维任务</el-tag>
      <TaskStatusTag :value="task.status" />
      <SeverityTag :value="task.priority" />
      <el-tag v-if="task.source === 'alert'" size="small" type="warning" effect="plain">来自预警</el-tag>
      <el-tag v-else-if="task.source === 'ai'" size="small" type="success" effect="plain">来自图片识别</el-tag>
      <span class="spacer" />
      <el-button size="small" :icon="Refresh" :loading="refreshing" @click="reload">刷新</el-button>
      <el-button size="small" :icon="Share" v-has-perm="'task:share'" @click="emit('share')">分享</el-button>
    </div>

    <h1 class="title">{{ displayTitle }}</h1>

    <!-- 总体进度（docs/19 v1.1）：后端算好，前端只渲染 -->
    <div class="progress-bar-wrap">
      <div class="pb-head">
        <span class="pb-stage">{{ task.progress_info?.stage || '—' }}</span>
        <span class="pb-percent">{{ task.progress_info?.percent ?? 0 }}%</span>
        <span v-if="task.progress_info?.subtask_total" class="text-3 pb-sub">
          子任务 {{ task.progress_info.subtask_done }}/{{ task.progress_info.subtask_total }}
        </span>
      </div>
      <el-progress
        :percentage="task.progress_info?.percent ?? 0"
        :stroke-width="8"
        :show-text="false"
        :status="task.status === 'closed' ? 'success' : undefined"
      />
    </div>

    <!-- 流程图（§5）：判定全部由后端算，前端只渲染 -->
    <div class="card flow-card">
      <TaskFlowChart :flow="task.flow" :task-id="task.id" :subtask-stats="task.subtasks?.stats" @step-click="onStepClick" />
    </div>

    <!--
      单列纵向排布（docs/19 v1.2）：原来左右两列等宽，会出现「问题描述长 → 右边空一大片；
      子任务多 → 左边空一大片」的阅读断层。改为按阅读顺序从上到下流动，宽度吃满。
    -->
    <div class="stack">
      <div class="card">
          <div class="card-title">基本信息</div>
          <el-descriptions :column="3" size="small" border>
            <!-- 谁报的 / 什么时候报的 -->
            <el-descriptions-item label="提出人">
              {{ task.reporter?.name || task.reporter_name || '未记录' }}
              <span v-if="task.reporter?.org" class="text-3">（{{ task.reporter.org }}）</span>
            </el-descriptions-item>
            <el-descriptions-item label="提出时间">{{ fmtTime(task.created_at) }}</el-descriptions-item>

            <!-- 责任与实施：责任人=接收人，实施人=被派发的处理人 -->
            <el-descriptions-item label="责任人">
              <el-tooltip v-bind="TOOLTIP_DELAY" content="认领问题并最终确认关闭" placement="top">
                <span :class="{ 'text-3': !task.received_by_name }">{{ task.received_by_name || '待接收' }}</span>
              </el-tooltip>
            </el-descriptions-item>
            <el-descriptions-item label="接收时间">{{ fmtTime(task.received_at) }}</el-descriptions-item>
            <el-descriptions-item label="实施人">
              <el-tooltip v-bind="TOOLTIP_DELAY" content="负责实施的人；未派发时由责任人自办" placement="top">
                <span :class="{ 'text-3': !task.assignee_name }">{{ task.assignee_name || '未派发' }}</span>
              </el-tooltip>
            </el-descriptions-item>
            <el-descriptions-item label="实际完成时间">
              <!-- 闭环后取确认时间；待确认时显示提交时间并标注 -->
              <template v-if="task.confirmed_at">{{ fmtTime(task.confirmed_at) }}</template>
              <span v-else-if="task.submitted_at" class="text-3">{{ fmtTime(task.submitted_at) }}（待确认）</span>
              <span v-else class="text-3">未完成</span>
            </el-descriptions-item>

            <!-- 时限与质量 -->
            <el-descriptions-item label="截止日期">
              <span :class="{ danger: overdue }">{{ task.due_at ? fmtDate(task.due_at) : '未设置' }}</span>
              <el-tag v-if="overdue" size="small" type="danger" effect="plain" style="margin-left: 6px">已超期</el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="打回次数">{{ task.rejected_count || 0 }}</el-descriptions-item>

            <!-- 来源与关联 -->
            <el-descriptions-item label="来源">{{ sourceLabel(task.source) }}</el-descriptions-item>
            <!--
              任务分类（docs/22 §5.2）：显示「运维任务 / 数据接入」完整路径。
              为什么不是 `template_code`：模板已并入任务分类，用户要看的是"这是哪一类工作"，不是内部编码。
            -->
            <el-descriptions-item label="任务分类">
              <span v-if="task.category_path || task.category_name">{{ task.category_path || task.category_name }}</span>
              <span v-else class="text-3">未设置</span>
            </el-descriptions-item>
            <el-descriptions-item v-if="task.resource_name" label="关联资源">{{ task.resource_name }}</el-descriptions-item>
            <el-descriptions-item v-if="task.alert_no" label="关联预警">{{ task.alert_no }}</el-descriptions-item>
        </el-descriptions>
      </div>

      <div class="card">
        <!-- 问题描述：可编辑 + 可加附件（docs/19 v1.1） -->
        <TaskProblemCard
          :task-id="task.id"
          :content="problemText"
          :files="task.screenshots || []"
          :can-edit="canManageSubtasks"
          :review="task.review"
          @changed="emit('updated', { reason: 'silent' })"
        />
      </div>

      <div v-if="reminderVisible" class="card warn-card">
        <el-icon><BellFilled /></el-icon>
        任务已提交处理结果超过 {{ remindDays }} 天仍未确认，系统已自动通知组长兜底。请尽快「确认完成」或「打回」。
      </div>

      <div class="card">
        <TaskSubtaskPanel
          :task-id="task.id"
          :task-status="task.status"
          :can-manage="canManageSubtasks"
          :me-id="meId"
          :initial-items="task.subtasks?.items"
          :initial-stats="task.subtasks?.stats"
          @changed="emit('updated')"
        />
      </div>

      <div class="card">
        <div class="card-title">
          处理记录
          <el-button
            v-if="canAddProgress"
            size="small"
            type="primary"
            plain
            :icon="Plus"
            style="margin-left: 8px"
            @click="openDialog('progress')"
          >
            添加处理记录
          </el-button>
        </div>
        <TaskProgressList :items="task.progress || []" />
      </div>
    </div>

    <!-- 操作区（按当前状态显示，§13.2） -->
    <div class="action-bar">
      <template v-if="task.status === 'pending_receive'">
        <el-button type="primary" :loading="busy === 'receive'" @click="doReceive(false)">接收</el-button>
        <el-button :loading="busy === 'receive'" @click="doReceive(true)">接收并开始处理</el-button>
        <el-button v-if="isCreator" text type="danger" @click="openDialog('cancel')">撤销（误报）</el-button>
      </template>

      <template v-else-if="task.status === 'received'">
        <el-button type="primary" @click="assignVisible = true">派发</el-button>
        <el-button :loading="busy === 'start'" @click="doStart">我开始处理</el-button>
      </template>

      <template v-else-if="task.status === 'assigned'">
        <el-button type="primary" :loading="busy === 'start'" @click="doStart">开始处理</el-button>
      </template>

      <template v-else-if="task.status === 'processing'">
        <el-button v-if="canSubmit" type="primary" :loading="busy === 'submit'" @click="openDialog('submit')">提交完成</el-button>
        <el-button :icon="Plus" @click="openDialog('progress')">添加处理记录</el-button>
      </template>

      <template v-else-if="task.status === 'resolved'">
        <template v-if="canConfirm">
          <el-button type="primary" :loading="busy === 'confirm'" @click="doConfirm">确认完成</el-button>
          <el-button type="danger" plain @click="openDialog('reject')">打回</el-button>
        </template>
        <span v-else class="text-3">等待负责人确认</span>
      </template>

      <template v-else-if="task.status === 'closed'">
        <span class="text-3">任务已关闭{{ task.confirmed_at ? `（${fmtTime(task.confirmed_at)} 确认）` : '' }}</span>
        <el-button @click="openDialog('reopen')">重新打开</el-button>
      </template>

      <span class="text-3 action-hint">{{ actionHint }}</span>
    </div>

    <!-- 派发弹窗 -->
    <el-dialog v-model="assignVisible" title="派发任务" width="480px" append-to-body>
      <el-form label-width="88px">
        <el-form-item label="处理人" required>
          <el-select v-model="assignForm.assignee_id" filterable placeholder="选择处理人" style="width: 100%">
            <el-option v-for="u in userOptions" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="截止日期">
          <el-date-picker
            v-model="assignForm.due_at"
            type="date"
            format="YYYY-MM-DD"
            value-format="YYYY-MM-DD"
            style="width: 100%"
            placeholder="可选，默认不变"
          />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="assignForm.content" type="textarea" :rows="3" placeholder="可填写派发说明" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="assignVisible = false">取消</el-button>
        <el-button type="primary" :loading="busy === 'assign'" @click="doAssign">确认派发</el-button>
      </template>
    </el-dialog>

    <!-- 通用说明弹窗（submit / reject / reopen / cancel / progress） -->
    <AddProgressDialog
      v-model="dialogVisible"
      :url="dialogMeta.url"
      :title="dialogMeta.title"
      :placeholder="dialogMeta.placeholder"
      :field="dialogMeta.field"
      :required="dialogMeta.required"
      @done="onDialogDone"
    />
  </div>
</template>

<script setup lang="ts">
import { BellFilled, Plus, Refresh, Share } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { post } from '@/api/http'
import { taskTitleWithProject, type ProjectNameMap } from '@/api/project'
import { fetchUserOptions, type UserOption } from '@/api/users'
import AddProgressDialog from '@/components/task/AddProgressDialog.vue'
import TaskFlowChart, { type FlowStep } from '@/components/task/TaskFlowChart.vue'
import TaskProblemCard from '@/components/task/TaskProblemCard.vue'
import TaskProgressList from '@/components/task/TaskProgressList.vue'
import TaskSubtaskPanel from '@/components/task/TaskSubtaskPanel.vue'
import { fmtDate, fmtTime } from '@/utils/format'
import { TOOLTIP_DELAY } from '@/utils/tooltip'

const props = withDefaults(
  defineProps<{
    task: Record<string, any>
    meId?: number
    isAdmin?: boolean
    refreshing?: boolean
    /** 需求 4c：`project_id → 专项名` 映射（任务接口不带专项名，由父页面进页面时拉一次） */
    projectNames?: ProjectNameMap | null
  }>(),
  { meId: undefined, isAdmin: false, refreshing: false, projectNames: null },
)
const emit = defineEmits<{ (e: 'updated', payload?: unknown): void; (e: 'share'): void; (e: 'step-click', step: FlowStep): void }>()

/**
 * 需求 4c：有归属专项时标题显示为「【专项名】原标题」。
 *
 * **只在展示层加前缀**，`task.title`（数据库里的原始标题）保持不变；
 * 后端若直接在任务对象里带了 `project_name` 则优先用它，省掉一次映射查找。
 */
const displayTitle = computed(() =>
  taskTitleWithProject(props.task?.title, props.task?.project_id, props.projectNames, props.task?.project_name),
)

const busy = ref('')
const assignVisible = ref(false)
const dialogVisible = ref(false)
const assignForm = reactive<{ assignee_id: number | null; due_at: string | null; content: string }>({
  assignee_id: null,
  due_at: null,
  content: '',
})

const task = computed(() => props.task)
const userOptions = ref<UserOption[]>([])

onMounted(async () => {
  userOptions.value = await fetchUserOptions()
})

const remindDays = computed(() => Number(task.value?.flow?.steps?.find((s: any) => s.key === 'confirm')?.detail?.remind_days || 7))

const reminderVisible = computed(() => {
  const confirm = (task.value?.flow?.steps || []).find((s: any) => s.key === 'confirm')
  return Boolean(task.value?.status === 'resolved' && confirm?.detail?.overdue_reminder)
})

const overdue = computed(() => {
  if (!task.value?.due_at || ['closed'].includes(task.value?.status)) return false
  return new Date(task.value.due_at).getTime() < Date.now()
})

/** 问题描述：建单时的纯文本（来自首条 process 记录或 content_md 兼容字段） */
/**
 * 「问题描述」文本（docs/19 v1.6）。
 *
 * ⚠️ **必须以 `content_md` 为准**。历史实现是"先取第一条 process 处理记录、没有再回退 content_md"，
 * 结果 AI 拆分子任务会写一条「【实施步骤】…」的 process 记录 → 第二天进来问题描述就变成了那条记录的内容，
 * 看起来像"AI 拆分把问题描述改掉了"（实际 DB 没变，是**显示层串了**）。
 * 只有 `content_md` 真的为空时，才回退到处理记录（兼容极早期只把问题写进记录的数据）。
 */
const problemText = computed(() => {
  const content = (task.value?.content_md || '').trim()
  if (content) return content
  const first = (task.value?.progress || []).find((r: any) => r.action === 'process')
  return (first?.content || '').trim()
})

const isCreator = computed(() => props.meId != null && task.value?.created_by === props.meId)

/** 谁能增删改实施步骤：责任人（接收人）/ 组长 / 管理员，与后端 _can_manage_subtasks 同口径 */
const canManageSubtasks = computed(() => {
  if (props.isAdmin) return true
  const me = props.meId
  if (me == null) return false
  if (task.value?.received_by === me) return true
  // 接收人缺失时由创建人兜住
  if (task.value?.received_by == null && task.value?.created_by === me) return true
  return false
})

/**
 * 能否点「完成/提交」（docs/19 v1.5）——与后端 `flow._may_submit` 同口径：
 * 首/末子任务的实施人 + 负责人(received_by) + 被指派人(assignee_id) + 组长/管理员。
 */
const canSubmit = computed(() => {
  if (props.meId == null) return false
  const me = props.meId
  const t = task.value || {}
  if (props.isAdmin) return true
  if (t.received_by === me || t.assignee_id === me) return true
  const subs = (t.subtasks?.items || []).filter((x: any) => x.status !== 'canceled')
  if (!subs.length) return false
  const edge = [subs[0], subs[subs.length - 1]]
  return edge.some((x: any) => (x.assignee_ids || (x.assignee_id ? [x.assignee_id] : [])).includes(me))
})

/**
 * 能否「确认完成 / 打回」（docs/19 v1.5）——与后端 `flow._may_confirm` 同口径：
 * **只有负责人**（接收人）+ 组长/管理员；处理人/实施人永不可。
 */
const canConfirm = computed(() => {
  if (props.meId == null) return false
  const me = props.meId
  const t = task.value || {}
  if (t.received_by === me) return true
  if (t.received_by == null && t.created_by === me) return true
  if (t.assignee_id === me) return false
  return Boolean(props.isAdmin)
})

const canAddProgress = computed(() => ['assigned', 'processing'].includes(task.value?.status))

const actionHint = computed(() => {
  switch (task.value?.status) {
    case 'pending_receive':
      return '点击「接收」认领；若你同时是处理人，可直接「接收并开始处理」'
    case 'received':
      return '接收人负责最终确认；可派发给他人，也可自己开始处理'
    case 'assigned':
      return '等待处理人开始处理'
    case 'processing':
      return canSubmit.value ? '步骤完成后由你提交，接收人确认闭环' : '等待首/末步实施人或负责人提交完成'
    case 'resolved':
      return canConfirm.value ? '请确认处理结果：确认完成则闭环，打回则退回你处理' : '确认完成 / 打回 由负责人操作'
    case 'closed':
      return '如问题复现，可重新打开'
    default:
      return ''
  }
})

const dialogMeta = computed(() => {
  const prefix = `/tasks/${task.value?.id}`
  const map: Record<string, { url: string; title: string; placeholder: string; field: 'content' | 'summary' | 'reason'; required: boolean }> = {
    progress: { url: `${prefix}/progress`, title: '添加处理记录', placeholder: '同步进展，不改变任务状态（例如：已联系 DBA）', field: 'content', required: true },
    submit: { url: `${prefix}/submit`, title: '提交完成', placeholder: '说明本次处理做了什么、结果如何（必填）', field: 'summary', required: true },
    reject: { url: `${prefix}/reject`, title: '打回（退回接收人处理）', placeholder: '填写打回备注：哪里不符合要求、需要怎么改（必填）', field: 'reason', required: true },
    reopen: { url: `${prefix}/reopen`, title: '重新打开', placeholder: '可选：说明重开原因', field: 'reason', required: false },
    cancel: { url: `${prefix}/cancel`, title: '撤销任务', placeholder: '说明撤销原因（如：误报）', field: 'reason', required: true },
  }
  return map[dialogKind.value] || map.progress
})

const dialogKind = ref<'progress' | 'submit' | 'reject' | 'reopen' | 'cancel'>('progress')

function openDialog(kind: typeof dialogKind.value) {
  dialogKind.value = kind
  dialogVisible.value = true
}

function sourceLabel(source?: string) {
  return { manual: '手工创建', alert: '预警转任务', ai: '图片识别' }[source || ''] || source || '-'
}

/** 统一二次确认（docs/19 v1.3 / 需求 5）：改状态、发通知的动作不能误点 */
async function confirmStep(title: string, msg: string): Promise<boolean> {
  const ok = await ElMessageBox.confirm(msg, title, {
    type: 'warning',
    confirmButtonText: '确认',
    cancelButtonText: '取消',
  }).catch(() => false)
  return Boolean(ok)
}

async function callAction(action: string, fn: () => Promise<unknown>, okMsg: string) {
  busy.value = action
  try {
    await fn()
    ElMessage.success(okMsg)
    emit('updated')
  } catch {
    // http.ts 已 toast
  } finally {
    busy.value = ''
  }
}

async function doReceive(andStart: boolean) {
  const ok = await confirmStep(
    andStart ? '接收并开始处理' : '接收任务',
    andStart
      ? '确认接收该任务并立即开始处理？你将成为责任人，负责最终确认关闭。'
      : '确认接收该任务？接收后你将成为责任人，负责最终确认关闭。',
  )
  if (!ok) return
  await callAction('receive', () => post(`/tasks/${task.value.id}/receive`, { receive_and_start: andStart }), andStart ? '已接收并开始处理' : '已接收')
}

async function doStart() {
  if (!(await confirmStep('开始处理', '确认开始处理该任务？任务状态将进入「处理中」。'))) return
  await callAction('start', () => post(`/tasks/${task.value.id}/start`, {}), '已开始处理')
}

async function doAssign() {
  if (!assignForm.assignee_id) {
    ElMessage.warning('请选择处理人')
    return
  }
  const who = userOptions.value.find((u) => u.id === assignForm.assignee_id)?.display_name || '所选人员'
  if (!(await confirmStep('派发任务', `确认将该任务派发给「${who}」处理？对方将收到通知并加入协作者。`))) return
  // 「截止日期 YYYY-MM-DD」→ 当日 23:59:59（本地）的 ISO
  let due: string | null = null
  if (assignForm.due_at) {
    const [y, m, d] = String(assignForm.due_at).split('-').map(Number)
    if (y && m && d) due = new Date(y, m - 1, d, 23, 59, 59, 0).toISOString()
  }
  await callAction(
    'assign',
    () => post(`/tasks/${task.value.id}/assign`, { assignee_id: assignForm.assignee_id, due_at: due, content: assignForm.content || null }),
    '已派发',
  )
  assignVisible.value = false
}

async function doConfirm() {
  const ok = await confirmStep('确认完成', '确认处理结果无误并关闭该任务？关闭后将通知处理人与提出人。')
  if (!ok) return
  await callAction('confirm', () => post(`/tasks/${task.value.id}/confirm`, { content: null }), '任务已关闭')
}

function onDialogDone() {
  emit('updated')
}

function onStepClick(step: FlowStep) {
  emit('step-click', step)
}

/** 刷新：交给父组件加载（父组件负责 loading 与结果提示），这里不带参数 */
function reload() {
  emit('updated', { reason: 'manual' })
}
</script>

<style scoped>
.ops-detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
}

.spacer {
  flex: 1;
}

.title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--el-text-color-primary, #303133);
}

.card {
  background: var(--el-bg-color, #fff);
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 8px;
  padding: 12px 16px;
}

.flow-card {
  padding: 12px 16px 8px;
}

.card-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 10px;
  display: flex;
  align-items: center;
  color: var(--el-text-color-primary, #303133);
}

/* 单列纵向流动：内容多的卡片自然撑高，不再出现「一边长一边空」 */
.stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.desc-text {
  font-size: 13px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--el-text-color-primary, #303133);
}

.warn-card {
  display: flex;
  align-items: center;
  gap: 8px;
  background: var(--el-color-warning-light-9, #fdf6ec);
  border-color: var(--el-color-warning-light-5, #f5dab1);
  color: var(--el-color-warning-dark-2, #b88230);
  font-size: 13px;
}

/**
 * 底部操作栏（sticky）。
 * ⚠️ `position: sticky` 会与页面里 el-checkbox / el-input 等自带层叠上下文的控件抢层级，
 * 不加 z-index 时会被它们**遮挡**（表现为"操作栏被勾选框盖住"）。
 * 这里给足 z-index（低于 el-dialog 的 2000 / popper 的 2000+），并让背景不透明。
 */
.action-bar {
  position: sticky;
  bottom: 0;
  z-index: 10;
  /* flex 父容器里 sticky item 会被 align-items 拉伸，显式声明避免高度异常 */
  align-self: stretch;
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 16px;
  background: var(--el-bg-color, #fff);
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 8px;
  box-shadow: 0 -4px 12px rgba(0, 0, 0, 0.08);
}

/* 提示文字不要被挤到按钮下面，窄屏自动换行 */
.action-bar .action-hint {
  margin-left: auto;
}

.action-hint {
  font-size: 12px;
  margin-left: auto;
}

.text-3 {
  color: var(--el-text-color-secondary, #909399);
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.danger {
  color: var(--el-color-danger, #f56c6c);
  font-weight: 600;
}



.progress-bar-wrap {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 0 0;
}

.pb-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
}

.pb-stage {
  font-weight: 600;
  color: var(--el-text-color-regular, #606266);
}

.pb-percent {
  font-weight: 600;
  color: var(--el-color-primary, #2f6bff);
}

.pb-sub {
  margin-left: auto;
}
</style>
