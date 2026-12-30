<template>
  <!--
    运维任务「问题描述」（docs/19 v1.1）：**可编辑 + 可加附件**
    - 接收人 / 组长 / 管理员可编辑（与后端 update_problem 权限同口径）；
    - 附件复用 file_object（biz_type=task），支持上传、预览、移除；
    - 每次保存都写一条处理记录（后端做的），可追溯谁改了描述。
  -->
  <div class="problem-card">
    <div class="head">
      <span class="title">问题描述</span>
      <!-- AI 已澄清徽标（docs/19 §3.7.1）：仅提示，不阻塞任何操作 -->
      <el-tooltip v-if="reviewStatus === 'completed'" v-bind="TOOLTIP_DELAY" :content="`AI 于 ${appliedText} 补充澄清`" placement="top">
        <el-tag size="small" type="success" effect="plain" class="cleared-tag">
          <el-icon style="margin-right: 3px"><MagicStick /></el-icon>AI 已澄清
        </el-tag>
      </el-tooltip>
      <span class="spacer" />
      <template v-if="!editing">
        <!-- AI 评审入口（可选）：是否可用由后端 review.can_review 判定，前端不自行猜 -->
        <el-tooltip v-bind="TOOLTIP_DELAY" :content="reviewInfo.can_review ? 'AI 反问几个问题帮你补清楚' : reviewInfo.can_review_reason || 'AI 评审不可用'" placement="top">
          <span class="btn-wrap">
            <el-button size="small" text type="primary" :icon="ChatDotRound" :disabled="!reviewInfo.can_review" @click="openReview">
              AI 评审
            </el-button>
          </span>
        </el-tooltip>
        <el-button v-if="canEdit" size="small" text type="primary" :icon="EditPen" @click="startEdit">编辑</el-button>
      </template>
      <template v-else>
        <el-button size="small" @click="cancelEdit">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </div>

    <!-- 查看态 -->
    <div v-if="!editing" class="desc-text">{{ content || '（未填写）' }}</div>

    <!-- 编辑态 -->
    <el-input
      v-else
      v-model="draft"
      type="textarea"
      :rows="6"
      :maxlength="20000"
      show-word-limit
      placeholder="问题现象、影响范围、期望结果…（纯文本）；截图可直接 Ctrl+V 粘贴"
      @paste="onProblemPaste"
    />

    <!--
      附件区（第 14 轮：统一走 `AttachmentUploader`）。
      编辑态 = 可点选 + 可拖拽 + 可删除；只读态 = 只渲染列表（`disabled`）。
      之前这里只有「添加附件」按钮、**没有拖拽**，与建单页观感不一致。
    -->
    <div class="files">
      <div v-if="!editing" class="files-head">
        <span class="files-title">
          附件
          <span class="count text-3">{{ files.length }}</span>
        </span>
      </div>

      <AttachmentUploader
        ref="uploaderRef"
        v-model="draftIds"
        :files="editing ? draftFiles : files"
        :limit="ATTACHMENT_LIMIT.task"
        :disabled="!editing"
        variant="list"
        noun="问题描述附件"
        :hint="editing ? '截图可直接在问题描述框里 Ctrl+V 粘贴上传' : ''"
        @update:files="(v) => (draftFiles = v)"
        @change="onFilesChanged"
      />
      <EmptyState v-if="!files.length && !editing" description="暂无附件（可上传截图、日志、导出的明细等）" :image-size="40" />
    </div>

    <!-- AI 评审弹窗（docs/19 §3.7.1）：仅「一键并入」才会写问题描述 -->
    <TaskProblemReview v-model="reviewVisible" :task-id="taskId" @applied="onReviewApplied" />
  </div>
</template>

<script setup lang="ts">
import { ChatDotRound, EditPen, MagicStick } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { patch } from '@/api/http'
import { fmtDate } from '@/utils/format'
import EmptyState from '@/components/common/EmptyState.vue'
import AttachmentList, { type AttachmentFile } from '@/components/task/AttachmentList.vue'
import AttachmentUploader from '@/components/task/AttachmentUploader.vue'
import TaskProblemReview from '@/components/task/TaskProblemReview.vue'
import { ATTACHMENT_LIMIT } from '@/utils/constants'
import { isImageAttachment } from '@/utils/docIcon'
import { extractClipboardImages } from '@/utils/pasteImage'
import { TOOLTIP_DELAY } from '@/utils/tooltip'

/**
 * 任务附件的字段口径与 `AttachmentList` 的 `AttachmentFile` **完全一致**（同一份数据来源）。
 * 这里用别名而不是再声明一遍接口：两处字段一旦分叉，`TaskOpsDetail` 传进来的
 * `task.screenshots` 就会在类型上对不上（`url` 必填 vs 可选）。
 */
export type TaskFile = AttachmentFile

export interface ProblemReviewInfo {
  status?: 'none' | 'completed'
  applied_at?: string | null
  can_review?: boolean
  can_review_reason?: string | null
  session?: { session_id: number; status: string; turn: number; updated_at?: string | null } | null
  max_turns?: number
}

const props = defineProps<{
  taskId: number
  content: string
  files: TaskFile[]
  canEdit: boolean
  /** 详情接口返回的 `review` 块（docs/19 §3.7.1）；缺省视为不可评审 */
  review?: ProblemReviewInfo | null
}>()

const emit = defineEmits<{ (e: 'changed', payload?: unknown): void }>()

/**
 * `review` 是可空 prop（详情接口缺省时没有该字段），直接用 `|| {}` 会让可选字段仍是
 * `undefined`，模板里点 `.can_review` 过不了类型检查。这里统一兜底成"不可评审"，
 * **前端不自行猜可用性**（能不能评审由后端 `can_review` 决定）。
 */
const reviewInfo = computed<ProblemReviewInfo>(
  () => props.review || { status: 'none' as const, can_review: false, can_review_reason: null },
)

const reviewStatus = computed(() => reviewInfo.value.status || 'none')
const appliedText = computed(() => (reviewInfo.value.applied_at ? fmtDate(reviewInfo.value.applied_at) : ''))
const reviewVisible = ref(false)

function openReview() {
  if (!reviewInfo.value.can_review) {
    ElMessage.info(reviewInfo.value.can_review_reason || 'AI 评审暂不可用')
    return
  }
  reviewVisible.value = true
}

function onReviewApplied() {
  // 并入后由父级静默刷新详情（问题描述 + review 状态一起更新）
  emit('changed')
}

const editing = ref(false)
const saving = ref(false)
const draft = ref('')
/**
 * 编辑态的附件草稿（第 14 轮：改由 `AttachmentUploader` 维护整体列表）。
 *
 * 旧实现用「`pendingFiles`（新增）+ `removedIds`（待删）」两份状态拼出视图，
 * 换成通用组件后只需一份 `draftFiles`：增删都在这一份里，
 * **保存时与原附件列表做差**就能得出 `file_ids`（新增）与 `remove_file_ids`（移除），
 * 语义等价但不可能出现"两份状态对不上"。
 */
const draftFiles = ref<TaskFile[]>([])
const draftIds = ref<number[]>([])
/** 问题描述附件上传器（编辑态粘贴截图时调 `uploadFiles`） */
const uploaderRef = ref<InstanceType<typeof AttachmentUploader> | null>(null)

/**
 * 问题描述编辑框粘贴图片 → 直接上传进「问题描述附件」（进 `draftFiles`，保存时随 `file_ids` 提交）。
 * 仅编辑态有效；纯文本粘贴不拦截。
 */
function onProblemPaste(evt: ClipboardEvent) {
  if (!editing.value || !uploaderRef.value) return
  const files = extractClipboardImages(evt)
  if (!files.length) return
  evt.preventDefault()
  void uploaderRef.value.uploadFiles(files).then((n) => {
    if (n > 0) ElMessage.success(`已粘贴并上传 ${n} 张图片到问题描述附件，保存后生效`)
  })
}

/** 只读态展示父组件传来的附件；编辑态展示草稿 */
const files = computed<TaskFile[]>(() => (editing.value ? draftFiles.value : props.files || []))

/** 组件内部增删后同步 id 列表（提交时以 `draftFiles` 为准，这里只是保持 v-model 一致） */
function onFilesChanged(payload: { fileIds: number[] }) {
  draftIds.value = payload.fileIds
}

watch(
  () => props.content,
  (v) => {
    if (!editing.value) draft.value = v || ''
  },
)

function startEdit() {
  draft.value = props.content || ''
  draftFiles.value = [...(props.files || [])]
  draftIds.value = draftFiles.value.map((f) => f.id)
  editing.value = true
}

function cancelEdit() {
  editing.value = false
  draftFiles.value = []
  draftIds.value = []
}

async function save() {
  saving.value = true
  try {
    const before = new Set((props.files || []).map((f) => f.id))
    const after = new Set(draftFiles.value.map((f) => f.id))
    const payload: Record<string, unknown> = { content: draft.value }
    // 差集：后端把 `file_ids` 当"追加"、`remove_file_ids` 当"解绑"
    const removed = [...before].filter((id) => !after.has(id))
    const added = [...after].filter((id) => !before.has(id))
    if (removed.length) payload.remove_file_ids = removed
    if (added.length) payload.file_ids = added
    await patch(`/tasks/${props.taskId}/problem`, payload)
    ElMessage.success('问题描述已保存')
    editing.value = false
    draftFiles.value = []
    draftIds.value = []
    emit('changed')
  } catch {
    // http.ts 已 toast（含 422 附件不存在 / 超上限）
  } finally {
    saving.value = false
  }
}

function fmtSize(size?: number | null) {
  if (!size && size !== 0) return ''
  const n = Number(size)
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}
</script>

<style scoped>
.problem-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.title {
  font-size: 13px;
  font-weight: 600;
}

.spacer {
  flex: 1;
}

.btn-wrap {
  display: inline-flex;
}

.cleared-tag {
  margin-left: 2px;
}

.desc-text {
  font-size: 13px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--el-text-color-primary, #303133);
}

.files {
  border-top: 1px dashed var(--el-border-color-lighter, #ebeef5);
  padding-top: 8px;
}

.files-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
}

.files-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--el-text-color-regular, #606266);
}

.count {
  font-weight: 400;
  margin-left: 2px;
}

.text-3 {
  color: var(--el-text-color-secondary, #909399);
}
</style>
