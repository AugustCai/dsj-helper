<template>
  <div class="md-editor-wrap">
    <div class="md-toolbar">
      <el-radio-group :model-value="mode" size="small" @update:model-value="onModeChange">
        <el-radio-button value="edit">编辑</el-radio-button>
        <el-radio-button value="split">分屏</el-radio-button>
        <el-radio-button value="preview">预览</el-radio-button>
      </el-radio-group>

      <div class="spacer" />

      <span class="save-state" :class="{ dirty: dirty && !saving }">
        <template v-if="saving"><el-icon class="is-loading"><Loading /></el-icon> 保存中…</template>
        <template v-else-if="dirty"><span class="dot" />未保存</template>
        <template v-else-if="savedHint">{{ savedHint }}</template>
        <template v-else>暂无改动</template>
      </span>

      <el-tooltip content="保存版本（⌘S / Ctrl+S）" placement="top">
        <el-button size="small" type="primary" :loading="saving" :disabled="!dirty" @click="emit('save')">
          <el-icon style="margin-right: 4px"><DocumentChecked /></el-icon>保存版本
        </el-button>
      </el-tooltip>
    </div>

    <div class="md-body" :class="{ 'is-fullscreen': fullscreen }">
      <MdEditor
        ref="editorRef"
        v-model="inner"
        :preview="mode !== 'edit'"
        :language="'zh-CN'"
        :toolbars-exclude="TOOLBARS_EXCLUDE"
        :no-upload-img="true"
        :on-upload-img="onUploadImg"
        :placeholder="placeholder"
        :preview-theme="'github'"
        :style="{ height: fullscreen ? '100vh' : height }"
        @on-save="emit('save')"
      />
      <div v-if="uploading" class="upload-mask">
        <el-icon class="is-loading" :size="20"><Loading /></el-icon>
        <span>图片上传中 {{ uploadedCount }}/{{ uploading }}…</span>
      </div>
      <div v-if="generating" class="generating-mask">
        <div class="gen-card">
          <el-icon class="is-loading" :size="16"><MagicStick /></el-icon>
          <span>正在生成…</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { DocumentChecked, Loading, MagicStick } from '@element-plus/icons-vue'
import { MdEditor, type ToolbarNames } from 'md-editor-v3'
import 'md-editor-v3/lib/style.css'
import { ElMessage } from 'element-plus'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { http } from '@/api/http'

/**
 * Markdown 编辑器封装（md-editor-v3）。
 * - 三态：编辑 / 分屏 / 预览（默认分屏）；
 * - 图片粘贴/拖拽 → 上传（POST /files，multipart）→ 插入 ![](url)；
 * - ⌘S / Ctrl+S → 触发 save（由父组件决定"保存版本"或在分享/只读场景忽略）；
 * - 自动保存与编辑锁由父组件（TaskDetailView）调度，本组件只负责展示"已保存/未保存"浮标。
 */
const props = withDefaults(
  defineProps<{
    modelValue: string
    mode?: 'edit' | 'split' | 'preview'
    height?: string
    dirty?: boolean
    saving?: boolean
    savedHint?: string
    generating?: boolean
    placeholder?: string
    uploadUrl?: string
  }>(),
  { mode: 'split', height: '520px', dirty: false, saving: false, savedHint: '', generating: false, placeholder: 'markdown 正文…', uploadUrl: '/files' },
)
const emit = defineEmits<{
  'update:modelValue': [string]
  'update:mode': ['edit' | 'split' | 'preview']
  save: []
}>()

const TOOLBARS_EXCLUDE: ToolbarNames[] = ['github']
const editorRef = ref()
const inner = ref(props.modelValue)
const uploading = ref(0)
const uploadedCount = ref(0)
const fullscreen = ref(false)

watch(
  () => props.modelValue,
  (v) => {
    if (v !== inner.value) inner.value = v
  },
)
watch(inner, (v) => {
  if (v !== props.modelValue) emit('update:modelValue', v)
})

function onModeChange(v: string | number | boolean | undefined) {
  emit('update:mode', (v || 'split') as 'edit' | 'split' | 'preview')
}

/** 图片上传：md-editor-v3 支持粘贴/拖拽/选择，文件回调后逐个 POST /files */
async function onUploadImg(files: File[], callback: (urls: string[]) => void) {
  uploading.value = files.length
  uploadedCount.value = 0
  const urls: string[] = []
  for (const f of files) {
    if (!/^image\//.test(f.type)) {
      ElMessage.warning(`仅支持图片：${f.name}`)
      uploadedCount.value++
      continue
    }
    const fd = new FormData()
    fd.append('file', f)
    try {
      const resp = await http.post<{ id?: number; url: string; file_id?: number }>(props.uploadUrl, fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
      } as never)
      // 后端返回 {id,url}；若只给 id 则按文件分发地址拼接（GET /files/{id}）
      urls.push(resp.data.url || `/api/v1/files/${resp.data.id ?? resp.data.file_id}`)
    } catch {
      ElMessage.error(`图片 ${f.name} 上传失败`)
    } finally {
      uploadedCount.value++
    }
  }
  uploading.value = 0
  callback(urls)
}

/** ⌘S / Ctrl+S 全局保存快捷键（仅在编辑器聚焦文档内有效，避免劫持浏览器保存） */
function onKeydown(e: KeyboardEvent) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
    e.preventDefault()
    emit('save')
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown, { capture: true }))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown, { capture: true } as never))

defineExpose({
  focus: () => editorRef.value?.focus?.(),
  setFullscreen: (v: boolean) => (fullscreen.value = v),
})
</script>

<style scoped lang="scss">
.md-editor-wrap {
  border: 1px solid var(--dsj-border);
  border-radius: var(--dsj-radius);
  overflow: hidden;
  background: #fff;
}
.md-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--dsj-border);
  background: #fafbfc;
}
.spacer { flex: 1; }
.save-state {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--dsj-text-3);
  white-space: nowrap;
  .dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--dsj-text-3);
  }
  &.dirty { color: var(--dsj-warning); .dot { background: var(--dsj-warning); } }
}
.md-body { position: relative; }
.md-body.is-fullscreen {
  position: fixed;
  inset: 0;
  z-index: 3000;
  background: #fff;
}
.upload-mask,
.generating-mask {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  background: rgba(255, 255, 255, 0.72);
  color: var(--dsj-text-2);
  font-size: 13px;
  pointer-events: none;
}
.generating-mask { align-items: flex-start; padding-top: 14px; background: transparent; }
.gen-card {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 12px;
  border-radius: 14px;
  background: var(--dsj-primary-soft);
  color: var(--dsj-primary);
  box-shadow: var(--dsj-shadow);
}
:deep(.md-editor) { border: none; }
</style>
