<template>
  <el-dialog
    :model-value="modelValue"
    title="批量导入资源"
    width="620px"
    :close-on-click-modal="false"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @closed="reset"
  >
    <el-alert type="info" :closable="false" show-icon class="mb-12">
      <template #default>
        <div>支持 <b>.xlsx / .csv</b>，必填列：<span class="mono">数据源名称、对象名、更新模式</span>；可选：schema、更新判定列、级别、巡检周期、负责人、备注。</div>
        <div class="mt-8">
          <el-link type="primary" :underline="false" @click="downloadTemplate">下载导入模板</el-link>
        </div>
      </template>
    </el-alert>

    <el-upload
      ref="uploadRef"
      drag
      :auto-upload="false"
      :limit="1"
      :on-change="onChange"
      :on-remove="onRemove"
      accept=".xlsx,.csv"
      :disabled="uploading"
    >
      <el-icon class="el-icon--upload"><UploadFilled /></el-icon>
      <div class="el-upload__text">拖拽文件到此处，或 <em>点击选择</em></div>
      <template #tip>
        <div class="form-hint">单次最多 2000 行；导入前会做校验，失败行会在下方列出</div>
      </template>
    </el-upload>

    <div v-if="uploading" class="progress">
      <el-progress :percentage="100" :indeterminate="true" :duration="2" :show-text="false" />
      <span class="text-2 text-12">正在上传并校验…</span>
    </div>

    <div v-if="result" class="result">
      <div class="result-head">
        <el-icon v-if="result.failed" class="text-warning icon"><WarningFilled /></el-icon>
        <el-icon v-else class="text-success icon"><CircleCheckFilled /></el-icon>
        <span class="bold">
          导入完成：成功 {{ result.success ?? result.created ?? 0 }} 条，失败 {{ result.failed ?? 0 }} 条
        </span>
      </div>
      <el-table v-if="result.errors?.length" :data="result.errors" size="small" max-height="240">
        <el-table-column label="行号" width="70" prop="row" />
        <el-table-column label="对象" width="180" prop="object_name" show-overflow-tooltip />
        <el-table-column label="错误原因" prop="error" show-overflow-tooltip />
      </el-table>
      <div v-if="!result.errors?.length" class="text-3 text-12">全部行校验通过</div>
    </div>

    <template #footer>
      <el-button @click="close">关闭</el-button>
      <el-button type="primary" :disabled="!file" :loading="uploading" v-has-perm="'resource:import'" @click="upload">开始导入</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { CircleCheckFilled, UploadFilled, WarningFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { ref } from 'vue'

import { download, upload as uploadFile } from '@/api/http'

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; done: [] }>()

const file = ref<File | null>(null)
const uploading = ref(false)
const result = ref<any>(null)
const uploadRef = ref<any>()

function close() {
  emit('update:modelValue', false)
}

function reset() {
  file.value = null
  result.value = null
  uploading.value = false
  uploadRef.value?.clearFiles?.()
}

function onChange(f: any) {
  if (!f?.raw) return
  file.value = f.raw
  result.value = null
}

function onRemove() {
  file.value = null
}

async function upload() {
  if (!file.value) return
  uploading.value = true
  try {
    result.value = await uploadFile<any>('/resources/import', file.value)
    const failed = Number(result.value?.failed ?? 0)
    if (failed > 0) ElMessage.warning(`导入完成，${failed} 行失败`)
    else ElMessage.success('导入成功')
    emit('done')
  } catch {
    /* toast */
  } finally {
    uploading.value = false
  }
}

async function downloadTemplate() {
  try {
    await download('/resources/import-template', undefined, '资源导入模板.xlsx')
  } catch {
    /* toast */
  }
}

void props
</script>

<style scoped>
.progress { margin-top: 12px; display: flex; align-items: center; gap: 12px; :deep(.el-progress) { flex: 1; } }
.result { margin-top: 16px; border-top: 1px solid var(--dsj-border-soft); padding-top: 12px; }
.result-head { display: flex; align-items: center; gap: 6px; margin-bottom: 8px; }
.icon { font-size: 16px; }
</style>
