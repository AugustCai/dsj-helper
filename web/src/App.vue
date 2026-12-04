<template>
  <router-view v-if="!crashed" />
  <div v-else class="crash">
    <div class="card">
      <el-result icon="error" title="页面出错了" sub-title="渲染异常已阻断，可刷新页面重试；若持续出现请联系管理员">
        <template #extra>
          <el-button type="primary" @click="reload">刷新页面</el-button>
        </template>
      </el-result>
      <pre v-if="detail" class="code-block">{{ detail }}</pre>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onErrorCaptured, ref } from 'vue'

/**
 * 应用级错误边界：视图渲染抛异常时显示友好页而不是白屏（docs/11 §4）。
 * 注：不 console.error，避免开发环境噪音；错误摘要直接展示给用户。
 */
const crashed = ref(false)
const detail = ref('')

function reload() {
  location.reload()
}
onErrorCaptured((err: unknown) => {
  crashed.value = true
  detail.value = err instanceof Error ? `${err.name}: ${err.message}` : String(err)
  return false
})
</script>

<style scoped>
.crash { padding: 48px 16px; display: flex; justify-content: center; }
.crash .card { width: 640px; }
</style>
