<template>
  <!-- 骨架 -->
  <div v-if="loading && !task" class="page"><div class="card"><el-skeleton :rows="12" animated /></div></div>

  <!-- 加载失败 -->
  <div v-else-if="!task" class="page">
    <div class="card">
      <EmptyState description="任务不存在或无权访问">
        <el-button @click="router.back()">返回</el-button>
      </EmptyState>
    </div>
  </div>

  <!--
    v1.17：**两类任务统一走结构化详情**（不再按 task_type 分叉）。
    之前 `project` 类型走下面的「Markdown 正文 + 编辑锁 + 版本记录」旧分支；产品口径调整为
    「专项任务与运维任务流程一致，只是额外显示归属专项」，因此统一渲染 `TaskOpsDetail`
    （问题描述 + 实施步骤 + 处理记录 + 7 态流程），归属专项在基本信息里展示。
    `problemText` 优先取 `content_md`，因此存量专项任务的 Markdown 正文会原样显示为「问题描述」，
    不会丢内容（旧 Markdown 编辑/编辑锁/版本记录分支已整体移除）。
  -->
  <div v-else class="page">
    <el-button :icon="ArrowLeft" text class="ops-back" @click="goBack">返回</el-button>
    <TaskOpsDetail
      :task="task"
      :me-id="auth.user?.id"
      :is-admin="auth.isAdmin"
      :refreshing="opsRefreshing"
      :project-names="projectNames"
      :can-meta-edit="auth.has('task:meta_edit')"
      @updated="onOpsUpdated"
      @converted="onConvertedToProject"
      @edit-category="openCategoryDialog"
      @share="shareVisible = true"
    />
    <ShareDialog v-model="shareVisible" :task-id="task.id" :task-no="task.task_no" />

    <!-- 变更分类（docs/22 §4.6 / §5.4）：跨一级时会提示影响；正文**不重排**（不重新铺模板） -->
    <el-dialog v-model="showCategoryDialog" title="变更任务分类" width="560px" :before-close="categoryGuard.beforeClose" @closed="resetCategoryDialog">
      <el-alert
        v-if="categoryChangeWarning"
        type="warning"
        :closable="false"
        show-icon
        class="mb-12"
        :title="categoryChangeWarning"
      />
      <el-form label-width="92px">
        <el-form-item label="当前分类">
          <span class="text-2">{{ task?.category_path || task?.category_name || '未设置' }}</span>
        </el-form-item>
        <el-form-item label="新分类" required>
          <el-cascader
            v-model="categoryDialogChanging"
            :options="categoryCascaderOptions"
            :props="CASCADER_PROPS_DIALOG"
            filterable
            :loading="catLoading"
            placeholder="运维任务 / 专项任务 → 具体分类"
            style="width: 100%"
            popper-class="cat-cascader-popper"
            @change="onChangeCategoryPick"
          >
            <template #default="{ data }">
              <div class="cascader-opt">
                <span class="co-label">{{ data.label }}</span>
                <span v-if="data.description" class="co-help">{{ data.description }}</span>
              </div>
            </template>
          </el-cascader>
          <div class="form-hint term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>只改分类与流程，<b>不会重排正文</b>（问题描述保持原样）</span>
          </div>
        </el-form-item>
        <el-form-item label="所属专项">
          <el-select
            v-model="categoryDialogProjectId"
            filterable
            clearable
            :loading="projLoading"
            :placeholder="isCategoryTargetProject ? '选择这个任务属于哪个专项（必选）' : '可选：归属到某个专项'"
            style="width: 100%"
          >
            <el-option v-for="p in projectOptions" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
          <div class="form-hint term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span v-if="isCategoryTargetProject">转换为专项任务后需归属一个专项，便于在专项详情里跟进</span>
            <span v-else>不选则仍是独立任务；选好后会出现在该专项的任务列表</span>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="categoryGuard.requestClose()">取消</el-button>
        <el-button type="primary" :loading="catChanging" :disabled="!pendingCategoryId" @click="submitCategoryChange">
          确认变更
        </el-button>
      </template>
    </el-dialog>
    </div>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowLeft, Close, EditPen, InfoFilled, Lock, MagicStick, MoreFilled, Refresh, Share, View } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { del, errorMessage, get, patch, post, put } from '@/api/http'
import { listAllProjects, projectNameMap, taskTitleWithProject, type ProjectNameMap } from '@/api/project'
import { listTaskCategories, type TaskCategory } from '@/api/taskCategory'
import { fetchUserOptions, type UserOption } from '@/api/users'
import DiffView from '@/components/markdown/DiffView.vue'
import MarkdownEditor from '@/components/markdown/MarkdownEditor.vue'
import TaskOpsDetail from '@/components/task/TaskOpsDetail.vue'
import MarkdownView from '@/components/markdown/MarkdownView.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import SeverityTag from '@/components/common/SeverityTag.vue'
import TaskStatusTag from '@/components/common/TaskStatusTag.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { copyText } from '@/utils/clipboard'
import { SAVE_TYPES, TASK_CATEGORY_TYPE_OPTIONS, TASK_STATUS, labelOf, typeOf } from '@/utils/constants'
import { dueText, fmtTime, fmtTimeSec, fromNow, isOverdue } from '@/utils/format'
import { useUnsavedGuard } from '@/utils/unsavedGuard'
import MemberDialog from '@/views/task/MemberDialog.vue'
import ShareDialog from '@/views/task/ShareDialog.vue'

/* ==================================================================== 状态 */
const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const taskId = computed(() => Number(route.params.id))
const loading = ref(false)
const opsRefreshing = ref(false)
const task = ref<any>(null)

/* ------------------------------------------------ 专项名映射（需求 4c）
 * 任务接口只返回 `project_id`、不返回 `project_name`，这里拉一次全量专项做 `id → name` 缓存，
 * 供标题前缀 `displayTitle` 与 `TaskOpsDetail` 使用。没有 `proj.list` 页面码的角色会 403，
 * `projectNameMap()` 内部已吞掉错误 → 退化为"不加前缀"（他本来也看不到那个专项）。
 */
const projectNames = ref<ProjectNameMap>(new Map())
const displayTitle = computed(() =>
  taskTitleWithProject(task.value?.title, task.value?.project_id, projectNames.value, task.value?.project_name),
)

/**
 * 刷新详情（运维任务「刷新」按钮 / 流转后自动刷新共用）。
 * 关键：**不能静默**——用户点了刷新必须看到结果：
 * 1. 按钮进入 loading；
 * 2. 成功 toast「已刷新」并带上更新时间；
 * 3. 失败明确报错（不再被静默吞掉）。
 */
async function onOpsUpdated(payload?: unknown) {
  // 事件载荷由子组件决定（如 { reason: 'manual' }）；一律按「用户可见刷新」处理
  const reason = (payload as { reason?: string } | undefined)?.reason
  await refreshOpsTask(reason === 'silent')
}

async function refreshOpsTask(silent = false) {
  if (!silent) opsRefreshing.value = true
  try {
    await loadTask(silent)
    if (!silent && task.value) {
      ElMessage.success(`已刷新（${fmtTimeSec(task.value.updated_at)}）`)
    }
  } catch (e) {
    // loadTask 非静默模式会抛出，这里统一提示（绝不静默吞掉）
    if (!silent) ElMessage.error(`刷新失败：${errorMessage(e)}`)
  } finally {
    opsRefreshing.value = false
  }
}

/**
 * 任务已转为专项任务（docs/22 §4.6）。
 *
 * v1.17：两类任务统一渲染 `TaskOpsDetail`，**没有 Markdown 分支要切换**，
 * 只需重新拉一次详情（`task_type` / 分类 / 归属专项都变了），外加刷新活动流与编辑记录。
 */
async function onConvertedToProject() {
  const firstLoadAt = task.value?.id
  await loadTask(true)
  if (!firstLoadAt || task.value?.id !== firstLoadAt) return
  activities.value = task.value?.activity || task.value?.activities || []
  await Promise.all([loadActivities(), loadEditLogs()])
}
const tab = ref<'doc' | 'comments'>((route.query.tab as any) || 'doc')
const content = ref('')
const lastSavedContent = ref('')

/* 编辑锁 */
const lockToken = ref('')
const lockExpireAt = ref<number>(0)
const lockInfo = ref<any>(null)
const acquiring = ref(false)
const lockRequested = ref(false)
const nowTick = ref(Date.now())

/* 自动保存 */
const saving = ref(false)
const savedHint = ref('')
const autosaveStats = ref<{ added: number; removed: number } | null>(null)
const savingPrompt = ref(false)

/* 编辑记录 */
const editLogs = ref<any[]>([])
const editLogTotal = ref(0)
const logsLoading = ref(false)
const logPage = ref(1)

/* 评论 */
const comments = ref<any[]>([])
const commentsLoading = ref(false)
const newComment = ref('')
const commenting = ref(false)
const commentInputRef = ref()
const mentionCandidates = ref<UserOption[]>([])

/* 其它 */
const activities = ref<any[]>([])
const shareVisible = ref(false)
const memberVisible = ref(false)
const aiRunning = ref(false)
const aiMessage = ref('')
const diffVisible = ref(false)
const currentLog = ref<any>(null)
const diffLoading = ref(false)
const diffData = ref<{ diff_text?: string | null; old_text?: string | null; new_text?: string | null }>({})

let heartbeatTimer: number | undefined
let autosaveTimer: number | undefined
let pollTimer: number | undefined
let tickTimer: number | undefined
let suppressAutosave = false

/* ==================================================================== 派生 */
const hasLock = computed(() => !!lockToken.value)
const lockHolderId = computed(() => lockInfo.value?.user_id ?? null)
const lockedByOther = computed(() => !hasLock.value && !!lockHolderId.value && lockHolderId.value !== auth.user?.id)
const canEditPerm = computed(() => auth.has('task:edit'))
const statusLocked = computed(() => ['closed', 'resolved'].includes(task.value?.status) && !hasLock.value)
const canEditNow = computed(() => hasLock.value && !statusLocked.value)
const isDone = computed(() => ['resolved', 'closed'].includes(task.value?.status || ''))
const hasUnsaved = computed(() => hasLock.value && content.value !== lastSavedContent.value)
const isFollowing = computed(() => (task.value?.members || []).some((m: any) => (m.user_id ?? m.id) === auth.user?.id))

const lockElapsed = computed(() => {
  if (!lockedByOther.value) return ''
  const since = lockInfo.value?.acquired_at || lockInfo.value?.heartbeat_at
  if (!since) return ''
  const mins = Math.max(1, Math.round((nowTick.value - new Date(since).valueOf()) / 60000))
  return mins < 60 ? `${mins} 分钟` : `${Math.floor(mins / 60)} 小时`
})

const readOnlyReason = computed(() => {
  if (statusLocked.value) return '任务已结束，正文只读'
  if (lockedByOther.value) return `${lockInfo.value?.user_name || '其他成员'} 正在编辑，当前为只读视图`
  return '只读视图 · 点击"开始编辑"进入编辑模式'
})

const activities_ = computed(() => activities.value)
void activities_

const mentionMap = computed(() => {
  const m = new Map<number, string>()
  for (const c of [...(task.value?.members || []), { user_id: task.value?.owner_id, name: task.value?.owner_name }]) {
    const id = c.user_id ?? c.id
    if (id) m.set(id, c.name || c.display_name || `用户${id}`)
  }
  return m
})

/* ==================================================================== 变更分类（docs/22 §4.6） */
const catLoading = ref(false)
const catChanging = ref(false)
const categoryList = ref<TaskCategory[]>([])
/** 弹窗里的级联值：`[task_type, category_id]` */
const categoryDialogChanging = ref<(string | number)[]>([])
const pendingCategoryId = ref<number | null>(null)
/** 跨一级转换时的提示文案（docs/22 §5.4） */
const categoryChangeWarning = ref('')
/** 变更分类弹窗里的「所属专项」：转换后写入 `project_id`（需求：专项任务需选择专项） */
const categoryDialogProjectId = ref<number | null>(null)
/** 变更分类弹窗未保存保护（与「新建运维任务」一致） */
const categoryGuard = useUnsavedGuard({
  label: '变更任务分类',
  snapshot: () => ({
    category: [...categoryDialogChanging.value],
    project_id: categoryDialogProjectId.value,
  }),
})
const showCategoryDialog = categoryGuard.visible
/** 可选的专项列表（弹窗首次打开时拉一次） */
const projectOptions = ref<{ id: number; name: string }[]>([])
const projLoading = ref(false)
/** 目标分类是否为「专项任务」一级 → 用来要求必选专项 */
const isCategoryTargetProject = computed(() => {
  const target = categoryList.value.find((c) => c.id === pendingCategoryId.value)
  return target?.task_type === 'project'
})

const CASCADER_PROPS_DIALOG = { expandTrigger: 'hover', emitPath: true, checkStrictly: true } as const

const categoryCascaderOptions = computed(() =>
  TASK_CATEGORY_TYPE_OPTIONS.map((t) => ({
    value: t.value,
    label: t.label,
    description: t.help,
    children: categoryList.value
      .filter((c) => c.task_type === t.value)
      .map((c) => ({
        value: c.id,
        label: c.name,
        description: c.description || '',
        // 存量任务可能就挂在这个已停用的分类上；改到**别的**分类不要求目标分类启用会误伤，这里只禁选当前停用项
        disabled: false,
      })),
  })),
)

/**
 * 只有「非闭环任务」才能变更分类；再加 `task:meta_edit`（与改优先级/截止同一个操作码）。
 * `draft` 等在建态也算非闭环；`closed` 一律不可（后端同样 409）。
 */
const canChangeCategory = computed(() => {
  if (!task.value) return false
  if (task.value.status === 'closed') return false
  return auth.has('task:meta_edit')
})

/** 变更过的任务（activity 里有 `change_category` / 后端给的 `category_changed`）提示口径已变 */
const categoryChangedHint = computed(() => {
  if (task.value?.category_changed) return true
  return (task.value?.activity || activities.value || []).some((a: any) => a.action === 'change_category')
})

async function loadCategoriesForDialog() {
  if (categoryList.value.length) return
  catLoading.value = true
  try {
    const list = await listTaskCategories({ include_disabled: true }).catch(() => [] as TaskCategory[])
    categoryList.value = Array.isArray(list) ? list : ((list as any)?.items || [])
  } finally {
    catLoading.value = false
  }
}

async function openCategoryDialog() {
  await Promise.all([loadCategoriesForDialog(), loadProjectsForDialog()])
  const cur = task.value
  categoryDialogChanging.value = cur?.category_type && cur?.category_id ? [cur.category_type, cur.category_id] : []
  pendingCategoryId.value = cur?.category_id ? Number(cur.category_id) : null
  // 预填当前归属专项（未归属则为空），用户可改
  categoryDialogProjectId.value = cur?.project_id ? Number(cur.project_id) : null
  categoryChangeWarning.value = ''
  showCategoryDialog.value = true
  void categoryGuard.markClean()
}

/** 拉专项下拉（每个会话只拉一次；无 `proj.list` 权限时退化为空列表，不弹错误 toast） */
async function loadProjectsForDialog() {
  if (projectOptions.value.length) return
  projLoading.value = true
  try {
    const list = await listAllProjects()
    projectOptions.value = (list || []).map((p: any) => ({ id: Number(p.id), name: String(p.name) }))
  } catch {
    projectOptions.value = []
  } finally {
    projLoading.value = false
  }
}

/** 选新分类：跨一级时给出影响提示（ops→project 允许；project→ops 由后端把关） */
function onChangeCategoryPick(val: any) {
  // 注意：`:options` 不是 `v-model` 的绑定——选值只会触发 `update:modelValue`，
  // 不写回 `categoryDialogChanging`，所以这里必须**手动同步**，否则提交会一直用弹窗打开时的旧值
  // （曾导致「选什么提交的都是原分类」，看起来像单向约束失效）。空值（清空）也要如实回落。
  categoryDialogChanging.value = Array.isArray(val) ? val : []
  const arr: (string | number)[] = Array.isArray(val) ? val : []
  const last = arr[arr.length - 1]
  pendingCategoryId.value = typeof last === 'number' || /^\d+$/.test(String(last)) ? Number(last) : null
  const target = categoryList.value.find((c) => c.id === pendingCategoryId.value)
  const curType = task.value?.task_type || 'ops'
  const curId = Number(task.value?.category_id || 0)
  if (!target) {
    categoryChangeWarning.value = ''
    return
  }
  if (curId && target.id === curId) {
    categoryChangeWarning.value = '选择的分类与当前分类相同'
    return
  }
  if ((curType || 'ops') !== target.task_type) {
    categoryChangeWarning.value =
      target.task_type === 'project'
        ? '该任务将归入「专项任务」分类；流程、状态与处理记录保持原样，可随时改回运维任务。'
        : '该任务将归入「运维任务」分类；流程、状态与处理记录保持原样，可随时改回专项任务。'
  } else {
    categoryChangeWarning.value = ''
  }
}

async function submitCategoryChange() {
  const id = pendingCategoryId.value
  if (!id || !task.value) return
  catChanging.value = true
  try {
    await post(`/tasks/${taskId.value}/category`, { category_id: id })
    // 所属专项与分类是两件事（`project_id` 与 `task_type` 正交）：分类改完再单独写归属。
    // 只在本弹窗里改过归属时才发 PATCH，避免无谓写库与多余的审计记录。
    const wantProject = categoryDialogProjectId.value || null
    const curProject = task.value?.project_id ? Number(task.value.project_id) : null
    if (wantProject !== curProject) {
      await patch(`/tasks/${taskId.value}`, { project_id: wantProject })
    }
    ElMessage.success('分类已变更')
    categoryGuard.closeSilently()
    await loadTask(true)
    await Promise.all([loadActivities(), loadEditLogs()])
  } catch {
    /* http.ts 已按后端 message toast（含 CATEGORY_TYPE_DOWNGRADE / HAS_SUBTASKS_CANNOT_CONVERT 等） */
  } finally {
    catChanging.value = false
  }
}

/** 关弹窗时重置（级联值不跨次残留，避免"上次选的分类"被误提交） */
function resetCategoryDialog() {
  categoryDialogChanging.value = []
  pendingCategoryId.value = null
  categoryChangeWarning.value = ''
  categoryDialogProjectId.value = null
}

/* ==================================================================== 数据加载 */
async function loadTask(silent = false) {
  if (!silent) loading.value = true
  try {
    const res = await get<any>(`/tasks/${taskId.value}`, silent ? { silent: 1 } : undefined, silent).catch((e) => {
      if (!silent) throw e
      return null
    })
    if (!res) return
    const firstLoad = !task.value
    task.value = res
    // 编辑锁信息（他人持有 / 自己持有）
    const lk = res.edit_lock || res.lock || null
    if (lk && lk.user_id && lk.user_id !== auth.user?.id && lk.lock_token !== lockToken.value) {
      lockInfo.value = lk
    } else if (!lk) {
      lockInfo.value = null
    }
    if (firstLoad) {
      content.value = res.content_md || ''
      lastSavedContent.value = content.value
      activities.value = res.activity || res.activities || []
      if (res.lock_token) {
        // 后端在创建任务后直接把锁交给创建者
        lockToken.value = res.lock_token
        startTimers()
      }
    } else if (!hasLock.value) {
      // 只读轮询：内容变化时刷新（不覆盖编辑中的内容）
      if (res.content_md !== content.value) {
        content.value = res.content_md || ''
        lastSavedContent.value = content.value
      }
      activities.value = res.activity || res.activities || []
    }
    await ensureCommentsCount()
  } finally {
    loading.value = false
  }
}

async function ensureCommentsCount() {
  if (task.value && task.value.comments_count === undefined) {
    const res = await get<any>(`/tasks/${taskId.value}/comments`, { page: 1, page_size: 100 }, true).catch(() => null)
    if (res) {
      comments.value = res.items || []
      task.value.comments_count = res.total ?? comments.value.length
    }
  }
}

async function loadEditLogs(append = false) {
  logsLoading.value = true
  try {
    if (!append) logPage.value = 1
    const res = await get<any>(`/tasks/${taskId.value}/edit-logs`, { page: logPage.value, page_size: 30 }, true).catch(() => ({ items: [], total: 0 }))
    const items = res.items || []
    editLogs.value = append ? [...editLogs.value, ...items] : items
    editLogTotal.value = res.total ?? items.length
    if (append) logPage.value += 1
  } finally {
    logsLoading.value = false
  }
}

async function loadComments() {
  commentsLoading.value = true
  try {
    const res = await get<any>(`/tasks/${taskId.value}/comments`, { page: 1, page_size: 200 }, true).catch(() => ({ items: [], total: 0 }))
    comments.value = res.items || []
    if (task.value) task.value.comments_count = res.total ?? comments.value.length
  } finally {
    commentsLoading.value = false
  }
}

async function loadActivities() {
  const res = await get<any>(`/tasks/${taskId.value}/activity`, { page: 1, page_size: 50 }, true).catch(() => null)
  if (res) activities.value = res.items || res || []
}

async function refreshContent() {
  const res = await get<any>(`/tasks/${taskId.value}`, undefined, true).catch(() => null)
  if (res) {
    task.value = { ...task.value, ...res }
    content.value = res.content_md || ''
    lastSavedContent.value = content.value
    ElMessage.success('内容已刷新')
  }
}

/* ==================================================================== 编辑锁 */
function applyLock(res: any) {
  lockToken.value = res?.lock_token || res?.token || ''
  lockInfo.value = null
  lockExpireAt.value = res?.expire_at ? new Date(res.expire_at).valueOf() : Date.now() + 90_000
  startTimers()
}

async function acquireLock() {
  acquiring.value = true
  try {
    const res = await post<any>(`/tasks/${taskId.value}/lock`)
    applyLock(res)
    ElMessage.success('已进入编辑模式（每 30s 自动续期）')
  } catch (e: any) {
    const body = e?.response?.data
    if (body?.code === 'LOCK_HELD') {
      lockInfo.value = body.detail?.holder || body.detail || body.detail?.edit_lock || { user_name: '其他成员' }
      ElMessage.warning(body.message || '编辑权被占用')
    }
    /* 其它错误由拦截器提示 */
  } finally {
    acquiring.value = false
  }
}

async function requestLock() {
  try {
    await post(`/tasks/${taskId.value}/lock/request`, { message: '希望接手编辑' })
    lockRequested.value = true
    ElMessage.success('已通知当前编辑者')
  } catch {
    /* ignore */
  }
}

async function releaseLock() {
  if (hasUnsaved.value) {
    const go = await ElMessageBox.confirm('还有未保存的修改，退出前会自动保存一次，继续？', '退出编辑', { type: 'warning' }).catch(() => null)
    if (!go) return
    await doAutosave()
  }
  stopTimers()
  if (lockToken.value) await del(`/tasks/${taskId.value}/lock`, { lock_token: lockToken.value }).catch(() => null)
  lockToken.value = ''
  await loadTask(true)
  await loadEditLogs()
  ElMessage.success('已退出编辑模式')
}

function startTimers() {
  stopTimers()
  heartbeatTimer = window.setInterval(heartbeat, 30_000)
  autosaveTimer = window.setInterval(() => {
    if (hasUnsaved.value && !saving.value && !savingPrompt.value) doAutosave()
  }, 15_000)
  // 只读轮询：无锁时 30s 刷新一次（docs/07 §5.2）
  pollTimer = window.setInterval(async () => {
    if (!lockToken.value && document.visibilityState === 'visible') await loadTask(true)
  }, 30_000)
  tickTimer = window.setInterval(() => (nowTick.value = Date.now()), 30_000)
}

function stopTimers() {
  clearInterval(heartbeatTimer)
  clearInterval(autosaveTimer)
  clearInterval(tickTimer)
  heartbeatTimer = undefined
  autosaveTimer = undefined
  tickTimer = undefined
}

function startPollOnly() {
  stopTimers()
  pollTimer = window.setInterval(async () => {
    if (!lockToken.value && document.visibilityState === 'visible') await loadTask(true)
  }, 30_000)
  tickTimer = window.setInterval(() => (nowTick.value = Date.now()), 30_000)
}

function lostLock(msg: string) {
  stopTimers()
  lockToken.value = ''
  ElMessage.warning(msg)
  ElMessageBox.alert('编辑权已失效。已自动保存的修改仍保留在服务端；如需继续编辑请重新点击"开始编辑"。', '编辑权已收回', {
    type: 'warning',
    confirmButtonText: '知道了',
  }).catch(() => null)
  startPollOnly()
  loadTask(true)
}

async function heartbeat() {
  if (!lockToken.value) return
  try {
    const res = await post<any>(`/tasks/${taskId.value}/lock/heartbeat`, { lock_token: lockToken.value }, true)
    if (res?.expire_at) lockExpireAt.value = new Date(res.expire_at).valueOf()
  } catch (e: any) {
    const code = e?.response?.data?.code
    if (code === 'LOCK_LOST' || code === 'LOCK_HELD') {
      // 掉线保护：把本地内容留在 localStorage，避免丢失
      backupLocal()
      lostLock('编辑权已被收回（心跳失效），已切换为只读')
    }
  }
}

function backupLocal() {
  try {
    localStorage.setItem(`dsj_task_backup_${taskId.value}`, JSON.stringify({ content: content.value, at: Date.now() }))
  } catch {
    /* 存储超限忽略 */
  }
}

async function restoreLocalBackup() {
  const raw = localStorage.getItem(`dsj_task_backup_${taskId.value}`)
  if (!raw) return
  const data = JSON.parse(raw)
  const go = await ElMessageBox.confirm(
    `检测到本地有未提交的编辑备份（${fmtTime(new Date(data.at).toISOString())}），是否恢复？`,
    '恢复本地草稿',
    { confirmButtonText: '恢复', cancelButtonText: '丢弃', type: 'info' },
  ).catch(() => null)
  if (go) content.value = data.content
  localStorage.removeItem(`dsj_task_backup_${taskId.value}`)
}

/* ==================================================================== 自动保存 */
async function doAutosave(silent = false) {
  if (!lockToken.value || !hasUnsaved.value || saving.value) return
  saving.value = true
  try {
    const res = await put<any>(
      `/tasks/${taskId.value}/autosave`,
      { content_md: content.value, lock_token: lockToken.value, base_version: task.value?.content_version },
      true,
    )
    lastSavedContent.value = content.value
    const added = res?.added_lines ?? res?.added ?? 0
    const removed = res?.removed_lines ?? res?.removed ?? 0
    autosaveStats.value = { added, removed }
    savedHint.value = `已自动保存 ${clockNow()} · 本次 +${added}/-${removed}`
    if (task.value) task.value.content_version = res?.content_version ?? task.value.content_version
    localStorage.removeItem(`dsj_task_backup_${taskId.value}`)
    // 后台轻量刷新编辑记录（不阻塞 UI）
    loadEditLogsSilently()
  } catch (e: any) {
    const code = e?.response?.data?.code
    if (code === 'LOCK_LOST' || code === 'LOCK_HELD') {
      backupLocal()
      lostLock('编辑权已失效，自动保存停止，已切换只读')
    } else if (code === 'VERSION_CONFLICT') {
      savingPrompt.value = true
      ElMessageBox.alert('内容已被他人更新（版本冲突）。请对比最新内容后手动合并，或复制你的内容到本地。', '版本冲突', { type: 'warning' }).catch(() => null)
      savingPrompt.value = false
    } else if (!silent) {
      console.warn('[autosave] failed', e)
    }
  } finally {
    saving.value = false
  }
}

async function loadEditLogsSilently() {
  const res = await get<any>(`/tasks/${taskId.value}/edit-logs`, { page: 1, page_size: 30 }, true).catch(() => null)
  if (res?.items) {
    editLogs.value = res.items
    editLogTotal.value = res.total ?? res.items.length
  }
}

/** 显式保存版本：⌘S 或"保存版本"按钮 → 弹变更说明 → PUT /tasks/{id} */
async function saveVersion() {
  if (!lockToken.value) {
    ElMessage.warning('请先点击"开始编辑"')
    return
  }
  let summary = ''
  try {
    const { value } = await ElMessageBox.prompt('本次修改说明（可选，会显示在编辑记录里）', '保存版本', {
      confirmButtonText: '保存',
      cancelButtonText: '取消',
      inputPlaceholder: '如：补充起因分析与修复 SQL',
      inputValue: '',
    })
    summary = value || ''
  } catch {
    return
  }
  saving.value = true
  try {
    const res = await put<any>(`/tasks/${taskId.value}`, {
      content_md: content.value,
      lock_token: lockToken.value,
      base_version: task.value?.content_version,
      summary,
    })
    lastSavedContent.value = content.value
    suppressAutosave = true
    if (task.value) {
      task.value.content_version = res?.content_version ?? (task.value.content_version || 0) + 1
    }
    savedHint.value = `已保存版本 v${task.value?.content_version ?? '?'} · ${clockNow()}`
    ElMessage.success(`已保存版本 v${task.value?.content_version ?? ''}`)
    await Promise.all([loadEditLogs(), loadActivities()])
  } catch (e: any) {
    const code = e?.response?.data?.code
    if (code === 'VERSION_CONFLICT') {
      ElMessageBox.alert('版本冲突：内容已被他人更新，请刷新后对比合并。', '保存失败', { type: 'error' }).catch(() => null)
    } else if (code === 'LOCK_LOST') {
      lostLock('编辑权已失效，无法保存版本')
    }
  } finally {
    saving.value = false
    suppressAutosave = false
  }
}

function clockNow() {
  const d = new Date()
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

/* ==================================================================== 编辑记录 / diff */
function logColor(log: any) {
  if (log.save_type === 'manual') return '#2F6BFF'
  if (log.save_type === 'ai_generate' || log.save_type === 'ai_polish') return '#16A34A'
  if (log.save_type === 'restore') return '#F59E0B'
  return ''
}

async function openDiff(log: any) {
  currentLog.value = log
  diffVisible.value = true
  diffData.value = {}
  diffLoading.value = true
  try {
    const res = await get<any>(`/tasks/${taskId.value}/edit-logs/${log.id}/diff`, undefined, true).catch(() => null)
    if (res) {
      diffData.value = {
        diff_text: res.diff_text ?? res.diff ?? (typeof res === 'string' ? res : null),
        old_text: res.old_text ?? res.before ?? null,
        new_text: res.new_text ?? res.after ?? null,
      }
    }
    // 兜底：服务端只给了列表里的 diff_text
    if (!diffData.value.diff_text && !diffData.value.old_text && !diffData.value.new_text && log.diff_text) {
      diffData.value = { diff_text: log.diff_text }
    }
    if (!diffData.value.diff_text && !diffData.value.old_text && !diffData.value.new_text) {
      diffData.value = { diff_text: '（本次记录没有可展示的差异）' }
    }
  } finally {
    diffLoading.value = false
  }
}

async function viewCurrentVsLog() {
  if (!currentLog.value) return
  const res = await get<any>(`/tasks/${taskId.value}/edit-logs/${currentLog.value.id}/diff`, undefined, true).catch(() => null)
  const before = res?.new_text ?? null
  if (before === null) {
    ElMessage.info('服务端未提供该快照全文，无法与当前正文对比')
    return
  }
  diffData.value = { old_text: before, new_text: content.value }
}

async function restore(log: any) {
  const version = log.new_version
  if (!version) {
    ElMessage.info('该记录不是可恢复的版本')
    return
  }
  const go = await ElMessageBox.confirm(`恢复会以版本 v${version} 的内容生成一个新版本（不删除历史），确认继续？`, '恢复到该版本', {
    type: 'warning',
  }).catch(() => null)
  if (!go) return
  if (!lockToken.value) {
    const res = await post<any>(`/tasks/${taskId.value}/lock`).catch((e: any) => {
      ElMessage.error(e?.response?.data?.message || '无法获取编辑权，恢复失败')
      return null
    })
    if (!res) return
    applyLock(res)
  }
  try {
    const res = await post<any>(`/tasks/${taskId.value}/versions/${version}/restore`, { lock_token: lockToken.value })
    ElMessage.success(`已恢复到 v${version}${res?.content_version ? `（新版本 v${res.content_version}）` : ''}`)
    diffVisible.value = false
    await Promise.all([loadTask(true), loadEditLogs(), loadActivities()])
  } catch (e: any) {
    if (e?.response?.status === 404 || e?.response?.status === 405) {
      ElMessage.warning('后端暂未提供"恢复版本"接口')
    }
  }
}

/* ==================================================================== 评论 */
function renderComment(text: string) {
  const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  return esc(text || '')
    .replace(/@([\w\u4e00-\u9fa5]{1,20})/g, '<span class="mention">@$1</span>')
    .replace(/\n/g, '<br/>')
}

async function addComment() {
  const text = newComment.value.trim()
  if (!text) return
  commenting.value = true
  try {
    const mentioned = extractMentions(text)
    await post(`/tasks/${taskId.value}/comments`, { content: text, mention_user_ids: mentioned })
    newComment.value = ''
    await loadComments()
    ElMessage.success('评论已发表')
  } catch {
    /* 拦截器已提示 */
  } finally {
    commenting.value = false
  }
}

function extractMentions(text: string): number[] {
  const ids: number[] = []
  for (const [id, name] of mentionMap.value) {
    if (text.includes(`@${name}`)) ids.push(id)
  }
  for (const u of mentionCandidates.value) {
    if (text.includes(`@${u.display_name}`) && !ids.includes(u.id)) ids.push(u.id)
  }
  return ids
}

async function deleteComment(c: any) {
  const go = await ElMessageBox.confirm('删除这条评论？', '提示', { type: 'warning' }).catch(() => null)
  if (!go) return
  await del(`/tasks/${taskId.value}/comments/${c.id}`)
  ElMessage.success('已删除')
  await loadComments()
}

function insertAt(user: any) {
  newComment.value += `@${user.display_name || user.name || user.username || ''} `
  commentInputRef.value?.focus?.()
}

function onCommentKeydown(evt: Event | KeyboardEvent) {
  const e = evt as KeyboardEvent
  if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
    e.preventDefault()
    addComment()
  }
}

async function loadMentionCandidates() {
  mentionCandidates.value = await fetchUserOptions()
}

/* ==================================================================== 状态 / AI / 其它 */
async function changeStatus(s: string) {
  if (s === task.value?.status) return
  let note = ''
  if (s === 'resolved') {
    const r = await ElMessageBox.prompt('请填写解决结果（会写入正文"结果"章节）', '解决任务', {
      inputPlaceholder: '如：上游任务重跑，增量已恢复至基线',
      inputValidator: (v: string) => (!!v && v.trim().length > 0) || '请填写解决结果',
    }).catch(() => null)
    if (!r?.value) return
    note = r.value
  } else if (s === 'closed' || s === 'pending') {
    const r = await ElMessageBox.prompt(s === 'pending' ? '等待谁 / 等待什么（可选）' : '关闭备注（可选）', labelOf(TASK_STATUS, s), {
      inputValue: '',
    }).catch(() => null)
    if (r === null) return
    note = r.value || ''
  }
  try {
    await put(`/tasks/${taskId.value}/status`, { status: s, note: note || undefined })
    ElMessage.success('状态已更新')
    await Promise.all([loadTask(true), loadActivities()])
  } catch {
    /* ignore */
  }
}

async function aiAction(cmd: string) {
  if (cmd === 'summary') {
    aiRunning.value = true
    aiMessage.value = 'AI 正在生成处理摘要…'
    try {
      const res = await post<any>(`/tasks/${taskId.value}/ai/summary`, {})
      aiMessage.value = res?.summary || res?.content || '摘要已生成'
      if (res?.summary) {
        ElMessageBox.alert(res.summary, 'AI 处理摘要', { confirmButtonText: '关闭' }).catch(() => null)
      }
    } catch (e: any) {
      aiMessage.value = `AI 摘要生成失败：${aiErrText(e)}`
    } finally {
      aiRunning.value = false
    }
    return
  }

  // generate / polish：需要编辑权（结果会写入编辑器）
  if (!lockToken.value) {
    ElMessage.warning('请先点击"开始编辑"，AI 生成结果会写入编辑器')
    return
  }
  const label = cmd === 'polish' ? '润色' : '生成初稿'
  aiRunning.value = true
  aiMessage.value = `AI 正在${label}…（AI 不可用时后端会降级为定式模板）`
  try {
    const res = await post<any>(`/tasks/${taskId.value}/ai/${cmd}`, {
      lock_token: lockToken.value,
      content_md: cmd === 'polish' ? content.value : undefined,
      stream: false,
    })
    const md = res?.content_md || res?.content || res?.text
    if (md) {
      content.value = md
      savedHint.value = `AI ${label}完成 ${clockNow()}，请检查后保存版本`
    }
    if (res?.degraded || res?.ai_status === 'degraded' || res?.fallback) {
      aiMessage.value = `AI 服务不可用，已使用定式模板${label}。请人工补全原因与结果章节。`
    } else {
      aiMessage.value = `AI ${label}完成，已写入编辑器（未自动保存，确认后点"保存版本"）`
      if (!md) aiMessage.value = `AI ${label}已完成，但未返回内容`
    }
    await loadEditLogsSilently()
  } catch (e: any) {
    const code = e?.response?.data?.code
    if (code === 'AI_UNAVAILABLE' || e?.response?.status === 503) {
      aiMessage.value = 'AI 服务暂不可用（后端已降级为模板生成，可稍后重试或手工编写）'
    } else {
      aiMessage.value = `AI ${label}失败：${aiErrText(e)}`
    }
  } finally {
    aiRunning.value = false
  }
}

function aiErrText(e: any) {
  return e?.response?.data?.message || e?.message || '未知错误'
}

async function onMore(cmd: string) {
  if (cmd === 'refresh') {
    await Promise.all([loadTask(true), loadEditLogs(), loadComments(), loadActivities()])
    ElMessage.success('已刷新')
  } else if (cmd === 'copyLink') {
    // 内网 HTTP 非安全上下文下 navigator.clipboard 不可用，必须走 utils/clipboard 的兜底，
    // 否则正式环境会「提示复制成功但实际没复制」（真实踩坑，见 utils/clipboard.ts 顶部说明）。
    if (await copyText(location.href)) {
      ElMessage.success('任务链接已复制')
    } else {
      ElMessage.warning('复制失败，请手动复制地址栏链接')
    }
  } else if (cmd === 'follow') {
    try {
      if (isFollowing.value) {
        const me = (task.value?.members || []).find((m: any) => (m.user_id ?? m.id) === auth.user?.id)
        if (me) await del(`/tasks/${taskId.value}/members/${me.user_id ?? me.id}`)
        ElMessage.success('已取消关注')
      } else {
        await post(`/tasks/${taskId.value}/members`, { user_ids: [auth.user?.id] })
        ElMessage.success('已加入协作者')
      }
      await loadTask(true)
    } catch {
      /* ignore */
    }
  }
}

function actionText(a: any) {
  const MAP: Record<string, string> = {
    create: '创建了任务',
    edit: '编辑了正文',
    save_version: '保存了版本',
    status: `变更状态为 ${labelOf(TASK_STATUS, a.detail?.to || a.detail?.status)}`,
    member: '调整了协作者',
    comment: '发表了评论',
    share: '生成了分享链接',
    ai_generate: 'AI 生成了初稿',
    ai_polish: 'AI 润色了正文',
    restore: '恢复了历史版本',
    lock: '获取了编辑权',
    to_task: '转入任务',
  }
  const base = MAP[a.action] || a.action || '操作'
  if (a.action === 'status' && (a.detail?.to || a.detail?.status)) return base
  return a.detail?.text || a.detail?.message || base
}

function goBack() {
  const from = route.query.from as string
  if (from) router.push(from)
  else router.push('/task/mine')
}

/* ==================================================================== 生命周期 */
watch(tab, async (v) => {
  if (v === 'comments') await loadComments()
})

onMounted(async () => {
  projectNameMap().then((m) => (projectNames.value = m))
  await loadTask()
  startPollOnly()
  if (task.value) {
    await Promise.all([loadEditLogs(), loadActivities(), loadMentionCandidates()])
    await restoreLocalBackup()
    if (lockToken.value) startTimers()
    if (task.value.edit_lock && !lockToken.value) await loadTask(true)
  }
})

// 页面隐藏时自动保存一次（切换标签页/离开）
function onVisibility() {
  if (document.visibilityState === 'hidden' && hasUnsaved.value) doAutosave()
}
function onBeforeUnload(e: BeforeUnloadEvent) {
  if (hasUnsaved.value) {
    backupLocal()
    e.preventDefault()
    e.returnValue = ''
  }
}

onMounted(() => {
  document.addEventListener('visibilitychange', onVisibility)
  window.addEventListener('beforeunload', onBeforeUnload)
})

onBeforeUnmount(async () => {
  document.removeEventListener('visibilitychange', onVisibility)
  window.removeEventListener('beforeunload', onBeforeUnload)
  clearInterval(pollTimer)
  stopTimers()
  if (hasUnsaved.value) await doAutosave(true)
  if (lockToken.value) del(`/tasks/${taskId.value}/lock`, { lock_token: lockToken.value }).catch(() => null)
})
</script>


.ops-back {
  margin-bottom: 4px;
}
<style scoped lang="scss">
.task-detail { padding: 0 16px 32px; }

/* 顶部 sticky 状态条 */
.status-bar {
  position: sticky;
  top: 0;
  z-index: 20;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 16px;
  margin: 0 -16px 12px;
  background: rgba(255, 255, 255, 0.96);
  backdrop-filter: blur(6px);
  border-bottom: 1px solid var(--dsj-border);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
  .back { flex: none; }
  .sb-main { min-width: 0; flex: 1; }
  .sb-line1 { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .sb-title {
    font-size: 16px;
    font-weight: 600;
    margin: 2px 0 0;
    line-height: 1.35;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .sb-actions { display: flex; align-items: center; gap: 8px; flex: none; }
}
.unsaved { color: var(--dsj-warning); font-size: 12px; }

.ai-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  margin-bottom: 12px;
  font-size: 13px;
  color: var(--dsj-text-2);
  background: #f4f7ff;
  border: 1px solid #dce6ff;
  box-shadow: none;
}

.layout {
  display: grid;
  grid-template-columns: 320px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

/* 左栏 */
.side { display: flex; flex-direction: column; gap: 12px; position: sticky; top: 76px; max-height: calc(100vh - 92px); overflow: auto; padding-bottom: 8px; }
.side-card { padding: 14px 16px; }
.side-head { display: flex; align-items: center; justify-content: space-between; }
.side-title { font-size: 13px; font-weight: 600; margin: 0 0 10px; color: var(--dsj-text-1); }
.count { font-weight: 400; font-size: 12px; margin-left: 4px; }
.props {
  margin: 0;
  display: grid;
  grid-template-columns: 68px minmax(0, 1fr);
  row-gap: 9px;
  column-gap: 8px;
  font-size: 13px;
  dt { color: var(--dsj-text-3); }
  dd { margin: 0; color: var(--dsj-text-1); word-break: break-all; }
  .who { display: inline-flex; align-items: center; gap: 6px; }
  .members { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
  .alert-link { display: block; font-size: 12px; }
}

/* 编辑记录时间轴 */
.log-timeline { padding-left: 2px; margin-top: 4px; max-height: 340px; overflow: auto; }
.log-item {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  cursor: pointer;
  border-radius: 6px;
  padding: 4px 6px;
  margin-left: -6px;
  transition: background 0.15s;
  &:hover { background: #f6f8fb; }
  .log-av { flex: none; margin-top: 1px; }
  .log-body { min-width: 0; flex: 1; }
}
.log-row1 { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.log-user { font-weight: 600; font-size: 12px; }
.log-badge { height: 18px; padding: 0 4px; font-size: 11px; }
.delta { font-size: 11px; font-family: monospace; .add { color: var(--dsj-success); } .del { color: var(--dsj-danger); margin-left: 2px; } }
.log-summary { font-size: 12px; color: var(--dsj-text-2); margin-top: 1px; }
.log-time { font-size: 11px; display: flex; align-items: center; gap: 4px; }
.dotsep { color: var(--dsj-border); }
.restore-btn { padding: 0 !important; height: auto; margin-left: auto; }
.more-logs { text-align: center; padding-top: 4px; }

.activity-timeline { max-height: 260px; overflow: auto; }
.act { font-size: 12px; line-height: 1.5; }

/* 右栏 */
.main { padding: 0; min-width: 0; min-height: calc(100vh - 96px); }
.main-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 0 16px;
  border-bottom: 1px solid var(--dsj-border);
  flex-wrap: wrap;
  .main-tabs { flex: 1; min-width: 220px; :deep(.el-tabs__header) { margin: 0 0 -1px; } }
  .tab-count { font-size: 12px; color: var(--dsj-text-3); }
  .lock-area { display: flex; align-items: center; gap: 8px; padding: 8px 0; }
}
.lock-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  padding: 3px 8px;
  border-radius: 4px;
  &.editing { color: var(--dsj-success); background: #e8f8ee; }
  &.locked { color: var(--dsj-warning); background: #fff7e6; }
  &.readonly { color: var(--dsj-text-3); background: #f3f4f6; }
}
.doc-pane { padding: 12px 16px 16px; }
.readonly-tip {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 10px;
  padding: 8px 12px;
  border-radius: 6px;
  background: #fff7e6;
  color: #92400e;
  font-size: 12px;
}
.readonly-head {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  margin-bottom: 8px;
}
.readonly-doc {
  border: 1px solid var(--dsj-border);
  border-radius: var(--dsj-radius);
  padding: 8px 16px 16px;
  min-height: 400px;
  background: #fff;
}

/* 评论 */
.comments-pane { padding: 12px 16px 24px; }
.comments-empty { padding: 8px 0; }
.comment {
  display: flex;
  gap: 10px;
  padding: 12px 0;
  border-bottom: 1px solid #f1f3f6;
  .c-body { flex: 1; min-width: 0; }
  .c-meta { display: flex; align-items: center; gap: 8px; font-size: 12px; margin-bottom: 4px; b { font-size: 13px; } }
  .del-comment { opacity: 0; transition: opacity 0.15s; }
  &:hover .del-comment { opacity: 1; }
  .c-text { font-size: 13px; line-height: 1.65; white-space: pre-wrap; word-break: break-word; :deep(.mention) { color: var(--dsj-primary); font-weight: 500; } }
}
.at-btn { padding-left: 0 !important; font-weight: 500; }
.comment-editor {
  display: flex;
  gap: 10px;
  padding-top: 16px;
  .ce-body { flex: 1; min-width: 0; }
  .ce-foot { display: flex; align-items: center; gap: 10px; margin-top: 6px; }
  .spacer { flex: 1; }
}

/* diff */
.diff-header { display: flex; align-items: center; justify-content: space-between; }
.diff-meta { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; font-size: 13px; .spacer { flex: 1; } }

/* 变更分类（docs/22 §5.2）：分类标签 + 行内小按钮，窄侧栏里也不换行 */
.cat-change { margin-left: 6px; font-size: 12px; vertical-align: baseline; }
.cat-alert { margin-top: 12px; }

/* 级联选项：纵向两行（分类名 + 说明），块级 + 省略。
 * ⚠️ 不要用全局 `.opt-row` / `.opt-help`：说明是长句，横向 flex + nowrap 会把
 * 级联面板撑出弹窗（v1.14 实测「任务分类显示超出弹窗」的根因）。 */
.cascader-opt {
  display: block;
  width: 100%;
  min-width: 0;
  line-height: 1.35;
}
.cascader-opt .co-label {
  display: block;
  font-size: 13px;
  color: var(--dsj-text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cascader-opt .co-help {
  display: block;
  font-size: 11px;
  line-height: 1.3;
  color: var(--dsj-text-3);
  /* 必须允许换行：nowrap 会让节点最小宽度 = 整句长度，把级联面板顶出弹窗（v1.14） */
  white-space: normal;
  word-break: break-word;
}

/* 级联面板兜底约束（popper 挂在 body 上，必须 :global）。
 * 列的宽度由节点「最小内容宽度」决定，只改外层 min-width 无效 —— 真正的修法是
 * `.co-help` 允许换行；这里再给单列一个上限，保证任何长度的分类说明都不溢出弹窗。 */
:global(.cat-cascader-popper) {
  /* 用 Sass 插值包住 min()：否则 Sass 会把它当内置函数解析并报 unmatched ")" */
  max-width: #{min(460px, calc(100vw - 32px))};
}
:global(.cat-cascader-popper .el-cascader-menu) {
  max-width: 210px;
}

@media (max-width: 1200px) {
  .layout { grid-template-columns: 1fr; }
  .side { position: static; max-height: none; }
  .status-bar { flex-wrap: wrap; .sb-actions { width: 100%; justify-content: flex-end; } }
}
</style>
