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
      placeholder="问题现象、影响范围、期望结果…（纯文本）"
    />

    <!-- 附件区（查看/编辑都显示） -->
    <div class="files">
      <div class="files-head">
        <span class="files-title">
          附件
          <span class="count text-3">{{ files.length }}</span>
        </span>
        <el-upload v-if="editing" :show-file-list="false" :auto-upload="false" multiple :on-change="onPick as any">
          <el-button size="small" :icon="Paperclip" :loading="uploading">添加附件</el-button>
        </el-upload>
      </div>

      <EmptyState v-if="!files.length" description="暂无附件（可上传截图、日志、导出的明细等）" :image-size="40" />

      <!--
        附件统一渲染（docs/19 §3.23 F6/F7）：图片缩略图、非图片彩色扩展名徽标，
        点击「预览优先、不能预览才下载」。原来的通用 `<Document/>` 灰图标已删除
        —— `.docx/.xlsx/.pdf/.zip` 长得一模一样，用户只能靠读文件名猜类型。
      -->
      <AttachmentList
        v-else
        :files="files"
        variant="list"
        :editable="editing"
        @remove="removeExisting"
      />
    </div>

    <!-- AI 评审弹窗（docs/19 §3.7.1）：仅「一键并入」才会写问题描述 -->
    <TaskProblemReview v-model="reviewVisible" :task-id="taskId" @applied="onReviewApplied" />
  </div>
</template>

<script setup lang="ts">
import { ChatDotRound, EditPen, MagicStick, Paperclip } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import type { UploadFile } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { patch, upload } from '@/api/http'
import { fmtDate } from '@/utils/format'
import EmptyState from '@/components/common/EmptyState.vue'
import AttachmentList, { type AttachmentFile } from '@/components/task/AttachmentList.vue'
import TaskProblemReview from '@/components/task/TaskProblemReview.vue'
import { isImageAttachment } from '@/utils/docIcon'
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
const uploading = ref(false)
const draft = ref('')
const pendingFiles = ref<TaskFile[]>([])
const removedIds = ref<number[]>([])

/** 编辑期间：已有附件（去掉被移除的）+ 本次新上传的 */
const files = computed(() => {
  if (!editing.value) return props.files || []
  return [...(props.files || []).filter((f) => !removedIds.value.includes(f.id)), ...pendingFiles.value]
})

watch(
  () => props.content,
  (v) => {
    if (!editing.value) draft.value = v || ''
  },
)

function startEdit() {
  draft.value = props.content || ''
  pendingFiles.value = []
  removedIds.value = []
  editing.value = true
}

function cancelEdit() {
  editing.value = false
  pendingFiles.value = []
  removedIds.value = []
}

async function onPick(file: UploadFile) {
  if (!file.raw) return
  uploading.value = true
  try {
    // `mime` 一并带回来：徽标/大图判定在 `AttachmentList` 里按 `name` + `mime` 兜底，
    // 没有扩展名的文件（如导出时被截断的名字）靠 mime 才认得出是图片。
    const res = await upload<{ id: number; filename?: string; size?: number; is_image?: boolean; mime?: string }>(
      '/files',
      file.raw,
    )
    pendingFiles.value.push({
      id: res.id,
      name: res.filename || file.name,
      size: res.size ?? file.size,
      is_image: res.is_image ?? /^image\//.test(file.raw.type),
      mime: res.mime || file.raw.type || null,
      url: `/api/v1/files/${res.id}`,
    })
  } catch {
    // http.ts 已 toast
  } finally {
    uploading.value = false
  }
}

/**
 * 移除附件（编辑态）：本次新传的直接从待提交列表里去掉，**已存在的**记为待删除，
 * 保存时随 `remove_file_ids` 一起提交（后端才真正解绑）。
 */
function removeExisting(f: TaskFile) {
  if (pendingFiles.value.some((p) => p.id === f.id)) {
    pendingFiles.value = pendingFiles.value.filter((p) => p.id !== f.id)
  } else {
    removedIds.value.push(f.id)
  }
}

/** 可左右切换的图片 id（`AttachmentList` 内的 `AuthImage` 用它做 previewIds 定位） */

async function save() {
  saving.value = true
  try {
    const payload: Record<string, unknown> = { content: draft.value }
    if (removedIds.value.length) payload.remove_file_ids = removedIds.value
    if (pendingFiles.value.length) payload.file_ids = pendingFiles.value.map((f) => f.id)
    await patch(`/tasks/${props.taskId}/problem`, payload)
    ElMessage.success('问题描述已保存')
    editing.value = false
    pendingFiles.value = []
    removedIds.value = []
    emit('changed')
  } catch {
    // http.ts 已 toast（含 422 附件不存在）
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
