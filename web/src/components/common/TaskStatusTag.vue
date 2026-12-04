<template>
  <span class="task-status-tag" :style="style">
    <span class="dot" />
    {{ label }}
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import { TASK_STATUS } from '@/utils/constants'

/**
 * 任务状态徽标：草稿=灰、进行中=蓝、等待=紫、已解决=绿、已关闭=深灰（docs/11 §2.1）。
 * 状态不只用颜色：带圆点 + 文字。
 */
const props = defineProps<{ value?: string | null }>()

const MAP: Record<string, { color: string; label: string }> = {
  draft: { color: '#9CA3AF', label: '草稿' },
  open: { color: '#2F6BFF', label: '待处理' },
  in_progress: { color: '#2F6BFF', label: '进行中' },
  pending: { color: '#8B5CF6', label: '等待中' },
  resolved: { color: '#16A34A', label: '已解决' },
  closed: { color: '#4B5563', label: '已关闭' },
}

const item = computed(() => {
  const fallback = TASK_STATUS.find((s) => s.value === props.value)
  return MAP[props.value || ''] || { color: '#9CA3AF', label: fallback?.label || props.value || '-' }
})
const label = computed(() => item.value.label)
const style = computed(() => ({ color: item.value.color, background: `${item.value.color}14`, borderColor: `${item.value.color}33` }))
</script>

<style scoped>
.task-status-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: 4px;
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
}
.dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}
</style>
