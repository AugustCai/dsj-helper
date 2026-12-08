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

      <div v-if="(rec.file_ids || []).length" class="rec-files">
        <el-image
          v-for="fid in rec.file_ids"
          :key="fid"
          :src="fileUrl(fid)"
          :preview-src-list="(rec.file_ids || []).map(fileUrl)"
          :initial-index="(rec.file_ids || []).indexOf(fid)"
          fit="cover"
          class="thumb"
          preview-teleported
        />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { fmtTime } from '@/utils/format'
import { FLOW_ACTION_LABELS, TASK_STATUS } from '@/utils/constants'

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
  rejected_from?: number | null
  created_at: string
}

defineProps<{ items: TaskProgressItem[] }>()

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

function fileUrl(id: number) {
  return `/api/v1/files/${id}`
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
}

.thumb {
  width: 72px;
  height: 72px;
  border-radius: 4px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  cursor: zoom-in;
}
</style>
