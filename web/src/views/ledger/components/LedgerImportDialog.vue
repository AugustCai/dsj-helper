<template>
  <!--
    台账导入对话框（**所有台账共用**，docs/23a §4.4 / §5.1）。

    流程：下载模板 → 上传 → **立即 202 入队** → 轮询 `GET /imports/{id}` 看进度 → 失败明细下载。
    为什么必须轮询而不是等接口返回：台账导入 ≤500MB，**全局并发 1**，解析在 worker 里跑；
    同步处理会让请求超时，也会把 500MB 读进内存（AGENTS.md §5.15 硬约束）。
  -->
  <el-dialog
    :model-value="modelValue"
    :title="`导入${title}`"
    width="640px"
    :close-on-click-modal="false"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @closed="onClosed"
  >
    <el-alert type="info" :closable="false" show-icon class="mb-12">
      <template #default>
        <div>
          支持 <b>.xlsx</b>，单文件 ≤ 500MB。表头必须与导入模板一致（列名取台账字段的中文名）；
          <b>派生列</b>（如任务名称）只导出、不导入。
        </div>
        <div class="mt-8">
          <el-link type="primary" :underline="false" :loading="downloadingTpl" @click="downloadTpl">下载导入模板</el-link>
          <span class="text-3 text-12"> （模板表头与本页导出列同源，不会对不上）</span>
        </div>
      </template>
    </el-alert>

    <el-upload
      ref="uploadRef"
      drag
      :auto-upload="false"
      :limit="1"
      :disabled="uploading || polling"
      accept=".xlsx"
      :on-change="onChange"
      :on-remove="onRemove"
      :on-exceed="onExceed"
    >
      <el-icon class="el-icon--upload"><UploadFilled /></el-icon>
      <div class="el-upload__text">拖拽文件到此处，或 <em>点击选择</em></div>
      <template #tip>
        <div class="form-hint">导入为异步任务：上传后自动排队解析，进度在下方实时刷新（全局同时只跑一个导入）。</div>
      </template>
    </el-upload>

    <!-- 进度 -->
    <div v-if="job" class="progress-box">
      <div class="progress-head">
        <span class="bold">{{ statusText }}</span>
        <span class="text-3 text-12" v-if="job.file_name">{{ job.file_name }}</span>
        <div class="spacer" />
        <el-tag v-if="job.status === 'success'" size="small" type="success" effect="plain">全部成功</el-tag>
        <el-tag v-else-if="job.status === 'partial'" size="small" type="warning" effect="plain">部分失败</el-tag>
        <el-tag v-else-if="job.status === 'failed'" size="small" type="danger" effect="plain">导入失败</el-tag>
        <el-tag v-else-if="job.status === 'cancelled'" size="small" type="info" effect="plain">已取消</el-tag>
        <el-tag v-else size="small" type="info" effect="plain">处理中</el-tag>
      </div>
      <el-progress :percentage="percent" :status="progressStatus" :stroke-width="8" />
      <div class="progress-rows">
        <span>总行数 <b>{{ job.total_rows ?? '—' }}</b></span>
        <span>已处理 <b>{{ job.processed_rows ?? 0 }}</b></span>
        <span class="text-success">成功 <b>{{ job.success_rows ?? 0 }}</b></span>
        <span :class="(job.failed_rows || 0) > 0 ? 'text-danger' : 'text-3'">失败 <b>{{ job.failed_rows ?? 0 }}</b></span>
      </div>
      <el-alert v-if="job.error_msg" type="error" :closable="false" show-icon class="mt-8" :title="job.error_msg" />
      <div v-if="job.has_errors || job.result_download_url" class="mt-8">
        <el-button size="small" type="warning" plain :icon="Download" :loading="downloadingErr" @click="downloadErrors">
          下载失败明细（xlsx）
        </el-button>
        <span class="text-3 text-12"> 失败行含 Excel 行号与原因，改好后可只重导这些行</span>
      </div>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">{{ polling ? '后台继续（关闭）' : '关闭' }}</el-button>
      <el-button v-if="polling" :loading="cancelling" @click="cancelJob">取消导入</el-button>
      <el-button type="primary" :disabled="!file || uploading || polling" :loading="uploading" @click="start">开始导入</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { Download, UploadFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onUnmounted, ref } from 'vue'

import {
  downloadImportErrors,
  downloadTemplate,
  importProgress,
  importRows,
  type ImportJobProgress,
  type LedgerMeta,
} from '@/api/ledger'
import { del } from '@/api/http'

/**
 * 台账导入对话框。
 *
 * 父组件：`<LedgerImportDialog v-model="importVisible" :meta="meta" @done="load" />`
 *
 * 状态机：`idle → uploading(202) → polling → done(success/partial/failed/cancelled)`。
 * 关闭对话框**不会**中止后台导入（服务端 worker 继续跑），但会清掉本地轮询。
 */
const props = defineProps<{
  modelValue: boolean
  meta: LedgerMeta | null
}>()

const emit = defineEmits<{ 'update:modelValue': [boolean]; done: [] }>()

const POLL_INTERVAL = 1500

const uploadRef = ref<{ clearFiles?: () => void }>()
const file = ref<File | null>(null)
const uploading = ref(false)
const polling = ref(false)
const cancelling = ref(false)
const downloadingTpl = ref(false)
const downloadingErr = ref(false)
const job = ref<ImportJobProgress | null>(null)
let timer: ReturnType<typeof setTimeout> | null = null

const title = computed(() => props.meta?.title || '台账')
const percent = computed(() => {
  const j = job.value
  if (!j) return 0
  if (j.status === 'success' || j.status === 'partial' || j.status === 'failed') return 100
  const p = Number(j.progress ?? 0)
  return Math.max(0, Math.min(100, Math.round((Number.isFinite(p) ? p : 0) * 100)))
})
const progressStatus = computed<'success' | 'warning' | 'exception' | undefined>(() => {
  const s = job.value?.status
  if (s === 'success') return 'success'
  if (s === 'partial') return 'warning'
  if (s === 'failed') return 'exception'
  return undefined
})
const statusText = computed(() => {
  const s = job.value?.status
  if (s === 'queued') return '排队中（全局同时只跑一个导入）'
  if (s === 'running') return '正在解析并写入…'
  if (s === 'success') return '导入完成'
  if (s === 'partial') return '导入完成，部分行失败'
  if (s === 'failed') return '导入失败'
  if (s === 'cancelled') return '已取消'
  return '处理中'
})

function onChange(f: { raw?: File }) {
  if (!f?.raw) return
  file.value = f.raw
  job.value = null
}

function onRemove() {
  file.value = null
}

function onExceed(files: File[]) {
  // limit=1：重新选择时替换掉旧文件（否则用户选了错文件就没法改）
  uploadRef.value?.clearFiles?.()
  file.value = files[0] || null
  job.value = null
}

function stopPolling() {
  if (timer) clearTimeout(timer)
  timer = null
  polling.value = false
}

async function poll(jobId: number) {
  if (!props.modelValue) {
    // 对话框已关闭：停止轮询，但导入在服务端继续
    stopPolling()
    return
  }
  try {
    const res = await importProgress(jobId)
    job.value = res
    if (res.status === 'queued' || res.status === 'running') {
      timer = setTimeout(() => void poll(jobId), POLL_INTERVAL)
      return
    }
    // 终态
    stopPolling()
    if (res.status === 'success') ElMessage.success(`导入完成：成功 ${res.success_rows ?? 0} 行`)
    else if (res.status === 'partial') ElMessage.warning(`导入完成：成功 ${res.success_rows ?? 0} 行，失败 ${res.failed_rows ?? 0} 行`)
    else if (res.status === 'failed') ElMessage.error(res.error_msg || '导入失败')
    emit('done')
  } catch {
    // 进度接口偶发失败不要打断用户：隔一会再试，最多不无限重试
    timer = setTimeout(() => void poll(jobId), POLL_INTERVAL * 2)
  }
}

async function start() {
  if (!file.value || !props.meta) return
  uploading.value = true
  job.value = null
  try {
    const created = await importRows(props.meta, file.value)
    job.value = { id: created.import_job_id, status: created.status || 'queued', file_name: created.file_name }
    ElMessage.info(created.message || '文件已上传，正在排队解析…')
    polling.value = true
    timer = setTimeout(() => void poll(created.import_job_id), POLL_INTERVAL)
  } catch {
    /* http 层已 toast（413 / 429 / 422） */
  } finally {
    uploading.value = false
  }
}

async function cancelJob() {
  if (!job.value) return
  cancelling.value = true
  try {
    await del(`/imports/${job.value.id}/cancel`)
    ElMessage.success('已请求取消')
    await poll(job.value.id)
  } catch {
    /* toast */
  } finally {
    cancelling.value = false
  }
}

async function downloadTpl() {
  if (!props.meta) return
  downloadingTpl.value = true
  try {
    await downloadTemplate(props.meta)
  } catch {
    /* toast */
  } finally {
    downloadingTpl.value = false
  }
}

async function downloadErrors() {
  if (!job.value) return
  downloadingErr.value = true
  try {
    await downloadImportErrors(job.value.id, `${title.value}_导入失败明细.xlsx`)
  } catch {
    /* toast */
  } finally {
    downloadingErr.value = false
  }
}

function onClosed() {
  stopPolling()
  file.value = null
  job.value = null
  uploading.value = false
  uploadRef.value?.clearFiles?.()
}

onUnmounted(stopPolling)
</script>

<style scoped>
.progress-box {
  margin-top: 16px;
  border-top: 1px solid var(--dsj-border-soft);
  padding-top: 12px;
}
.progress-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.progress-rows {
  display: flex;
  gap: 16px;
  margin-top: 8px;
  font-size: 12px;
  color: var(--dsj-text-2);
  flex-wrap: wrap;
}
</style>
