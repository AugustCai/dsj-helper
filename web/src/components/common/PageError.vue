<template>
  <div v-if="error" class="card err">
    <el-result icon="warning" :title="title" :sub-title="errorText">
      <template #extra>
        <el-button type="primary" @click="retry">重试</el-button>
        <el-button @click="copyTrace">复制 trace_id</el-button>
      </template>
    </el-result>
  </div>
  <slot v-else />
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'

import { errorMessage } from '@/api/http'
import { copyText } from '@/utils/format'

/**
 * 页面级错误边界（docs/11 §4）：接口失败时显示友好提示 + trace_id，可重试，
 * 避免整页白屏。用法：<PageError :error="err" @retry="load"><内容/></PageError>
 */
const props = withDefaults(defineProps<{ error?: unknown; title?: string; text?: string }>(), {
  error: undefined,
  title: '加载失败',
  text: '',
})
const emit = defineEmits<{ retry: [] }>()
const errorObj = computed(() => props.error)
const errorText = computed(() => {
  if (props.text) return props.text
  if (!errorObj.value) return ''
  const msg = errorMessage(errorObj.value)
  const trace = (errorObj.value as any)?.response?.data?.trace_id
  return trace ? `${msg}（trace: ${trace}）` : msg
})
const trace = ref('')

function retry() {
  emit('retry')
}

async function copyTrace() {
  const msg = errorText.value
  const m = /trace[:\s]*([0-9a-f-]{6,})/i.exec(msg)
  trace.value = m?.[1] || msg
  await copyText(trace.value)
  ElMessage.success('已复制')
}
</script>

<style scoped>
.err { padding: 24px; }
</style>
