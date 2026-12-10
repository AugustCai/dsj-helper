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
        附件（处理记录截图，≤5）：**不能**用 `<el-image :src="/api/v1/files/N">` 直连 ——
        `GET /files/{id}` 要 `Authorization: Bearer`，原生 src 不带 token → 401 → 显示"加载失败"。
        图片统一走 `AuthImage`（axios 取 blob → objectURL，预览列表也是 blob）；
        非图片（pdf/日志/表格等）不强行当图片预览，显示「文件名 + 下载」，下载走鉴权 blob（`downloadFile`）。
      -->
      <div v-if="(rec.file_ids || []).length" class="rec-files">
        <template v-for="fid in rec.file_ids" :key="fid">
          <AuthImage
            v-if="isImage(fid)"
            :file-id="fid"
            :preview-i-ds="previewIds(rec)"
            :preview-start="Math.max(0, previewIds(rec).indexOf(fid))"
            fit="cover"
            cls="thumb"
          />
          <div v-else class="file-chip" :title="fileName(fid)">
            <el-icon class="chip-icon"><Document /></el-icon>
            <span class="chip-name">{{ fileName(fid) }}</span>
            <el-tooltip content="下载" placement="top">
              <el-button
                size="small"
                text
                :icon="Download"
                :loading="downloading === fid"
                @click="onDownload(fid)"
              />
            </el-tooltip>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Document, Download } from '@element-plus/icons-vue'
import { onBeforeUnmount, reactive, ref, watch } from 'vue'

import { downloadFile, http } from '@/api/http'
import AuthImage from '@/components/common/AuthImage.vue'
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

const props = defineProps<{ items: TaskProgressItem[] }>()

/** 文件元信息（`GET /files/{id}/meta`）：判断图片/拿文件名。加载失败不阻断渲染。 */
interface FileMeta {
  is_image: boolean
  filename?: string | null
}

const metas = reactive<Record<number, FileMeta>>({})
const loadingIds = new Set<number>()

/** 保守判定：元信息还没回来时按图片处理（处理记录附件历史上都是截图，先按图片渲染不闪空） */
function isImage(fid: number) {
  return metas[fid]?.is_image !== false
}

function fileName(fid: number) {
  return metas[fid]?.filename || `附件 #${fid}`
}

/** 同一条记录里可左右切换预览的图片 id */
function previewIds(rec: TaskProgressItem) {
  return (rec.file_ids || []).filter((id) => isImage(id))
}

async function loadMeta(fid: number) {
  if (!fid || metas[fid] || loadingIds.has(fid)) return
  loadingIds.add(fid)
  try {
    // `http.get(url, params, silent)`：元信息失败要在界面兜底，不该弹红条 → silent=true
    const meta = await http.get<FileMeta>(`/files/${fid}/meta`, undefined, true)
    metas[fid] = { is_image: !!meta?.is_image, filename: meta?.filename ?? null }
  } catch {
    // 元信息拿不到：不写缓存，保持"按图片处理"，AuthImage 的 error 插槽兜底
  } finally {
    loadingIds.delete(fid)
  }
}

function collectIds(list: TaskProgressItem[]) {
  const ids: number[] = []
  for (const rec of list) for (const fid of rec.file_ids || []) if (fid && !ids.includes(fid)) ids.push(fid)
  return ids
}

watch(
  () => collectIds(props.items || []).join(','),
  () => {
    for (const fid of collectIds(props.items || [])) void loadMeta(fid)
  },
  { immediate: true },
)

const downloading = ref<number | null>(null)
async function onDownload(fid: number) {
  downloading.value = fid
  try {
    await downloadFile(fid, metas[fid]?.filename || undefined)
  } finally {
    downloading.value = null
  }
}

/** 组件卸载：清掉元信息缓存（避免下次进入沿用旧数据） */
onBeforeUnmount(() => {
  for (const k of Object.keys(metas)) delete metas[Number(k)]
  loadingIds.clear()
})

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

.thumb {
  width: 72px;
  height: 72px;
  border-radius: 4px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  cursor: zoom-in;
}

/* 非图片附件：文件名 + 下载，不要把 pdf/日志硬塞进图片预览 */
.file-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 240px;
  height: 32px;
  padding: 0 4px 0 8px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 4px;
  background: var(--el-fill-color-lighter, #f5f7fa);
  font-size: 12px;
  color: var(--el-text-color-regular, #606266);
}

.chip-icon {
  flex: none;
  color: var(--el-text-color-secondary, #909399);
}

.chip-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
