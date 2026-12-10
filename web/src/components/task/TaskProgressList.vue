<template>
  <!-- 运维任务「处理记录」时间线（docs/18 §13.3）：运维任务的核心内容载体 -->
  <div class="progress-list">
    <el-empty v-if="!items.length" description="暂无处理记录" :image-size="60" />

    <div v-for="(rec, idx) in items" :key="rec.id" class="rec" :class="{ latest: idx === items.length - 1 }">
      <div class="rec-head">
        <span class="rec-index">{{ idx + 1 }}</span>
        <span class="rec-time">{{ fmtTime(rec.created_at) }}</span>
        <span class="rec-actor">{{ rec.actor_name }}</span>
        <el-tag size="small" :type="tagType(rec.action)" effect="plain">{{ rec.action_label || actionLabel(rec.action) }}</el-tag>
        <span v-if="transitionText(rec)" class="rec-transition">{{ transitionText(rec) }}</span>
        <el-tag v-if="rec.rejected_from" size="small" type="danger" effect="plain" class="ml-auto">
          打回自 #{{ rec.rejected_from }}
        </el-tag>
      </div>

      <div v-if="rec.content" class="rec-content">{{ rec.content }}</div>

      <!--
        附件（截图 / 日志 / 文件，≤5）：**不能**用 `<el-image :src="/api/v1/files/N">` 直连 ——
        `GET /files/{id}` 要 `Authorization: Bearer`，原生 src 不带 token → 401 → 显示"加载失败"。
        统一交给 `AttachmentList`（docs/19 §3.23 F6/F9）：图片走 `AuthImage`（axios 取 blob → objectURL），
        非图片显示**文件类型徽标** + 「预览 / 下载」——原来这里只有一个通用 `<Document/>` 图标，
        `.pdf/.xlsx/.log` 长得一模一样，还只能下载。
        第 12 轮：附件元信息由后端 `progress[].files[]` 直接给出（`id/name/size/is_image/mime`），
        不再逐个请求 `GET /files/{id}/meta`。
      -->
      <div v-if="filesOf(rec).length" class="rec-files">
        <AttachmentList :files="filesOf(rec)" variant="chip" />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { fmtTime } from '@/utils/format'
import AttachmentList, { type AttachmentFile } from '@/components/task/AttachmentList.vue'
import { FLOW_ACTION_LABELS, TASK_STATUS } from '@/utils/constants'

/** 处理记录附件（后端 `progress[].files[]`；第 12 轮新增，**无需前端再查元信息**） */
export type ProgressFile = AttachmentFile

export interface TaskProgressItem {
  id: number
  action: string
  action_label?: string
  actor_id: number
  actor_name: string
  from_status?: string | null
  to_status?: string | null
  content?: string | null
  file_ids?: number[] | null
  /** 附件元信息（老接口没有这个字段时退化为用 `file_ids` 渲染） */
  files?: ProgressFile[]
  rejected_from?: number | null
  created_at: string
}

const props = defineProps<{ items: TaskProgressItem[] }>()

/**
 * 取一条记录的附件列表。
 *
 * 兼容两种数据：① 新接口给 `files[]`（带文件名/是否图片，直接渲染）；
 * ② 只有 `file_ids`（老数据/老接口）→ 用 id 兜底成**图片**（处理记录附件历史上以截图为主，
 * 先按图片渲染不会出现"加载失败"文字块；`AuthImage` 自己会在失败时降级）。
 *
 * `is_image: true` 是**显式断言**，`AttachmentList` 的 `isImageAttachment` 会照办、不看文件名。
 */
function filesOf(rec: TaskProgressItem): ProgressFile[] {
  if (rec.files && rec.files.length) return rec.files.filter((f) => f && f.id)
  return (rec.file_ids || []).filter((id) => !!id).map((id) => ({ id, name: `附件 #${id}`, is_image: true, size: null }))
}

function actionLabel(action: string) {
  return FLOW_ACTION_LABELS[action] || action
}

function statusLabel(code?: string | null) {
  if (!code) return ''
  return TASK_STATUS.find((s) => s.value === code)?.label || code
}

/** 状态变化展示：补记（from==to）不显示 */
function transitionText(rec: TaskProgressItem) {
  if (!rec.from_status || !rec.to_status || rec.from_status === rec.to_status) return ''
  return `${statusLabel(rec.from_status)} → ${statusLabel(rec.to_status)}`
}

function tagType(action: string) {
  switch (action) {
    case 'reject':
      return 'danger'
    case 'confirm':
    case 'submit':
      return 'success'
    case 'receive':
    case 'assign':
    case 'start':
      return 'primary'
    case 'cancel':
      return 'info'
    default:
      return 'info'
  }
}
</script>

<style scoped>
.progress-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.rec {
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 6px;
  padding: 8px 12px;
  background: var(--el-fill-color-blank, #fff);
}

.rec.latest {
  border-color: var(--el-color-primary-light-7, #a0cfff);
  background: var(--el-color-primary-light-9, #f0f7ff);
}

.rec-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
  flex-wrap: wrap;
}

.rec-index {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--el-fill-color, #f5f7fa);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
}

.rec-actor {
  color: var(--el-text-color-primary, #303133);
  font-weight: 600;
}

.rec-transition {
  color: var(--el-text-color-secondary, #909399);
}

.ml-auto {
  margin-left: auto;
}

.rec-content {
  margin-top: 6px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--el-text-color-primary, #303133);
  white-space: pre-wrap;
  word-break: break-word;
}

.rec-files {
  margin-top: 8px;
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  align-items: center;
}
</style>
