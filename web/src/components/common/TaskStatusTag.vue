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
 * 任务状态徽标（docs/11 §2.1、docs/18 §4.1）。
 *
 * **运维任务 7 态用「冷→热→收」的色阶**，让人一眼看出任务处在哪个阶段：
 *   待接收 橙红（催办）→ 已接收 琥珀 → 已派发 蓝 → 处理中 主蓝（进行中）→ 待确认 紫（等确认）→ 已关闭 绿
 * 专项任务旧 6 态沿用原配色。
 *
 * 状态不只用颜色：带圆点 + 中文文字（满足 F1 术语自解释）。
 */
const props = defineProps<{ value?: string | null }>()

const MAP: Record<string, { color: string; label: string }> = {
  // ---- 运维任务 7 态（按推进顺序由"催"到"结"）
  pending_receive: { color: '#F97316', label: '待接收' }, // 橙：最需要人接手
  received: { color: '#F59E0B', label: '已接收' }, // 琥珀：有人接了，待派发
  assigned: { color: '#0EA5E9', label: '已派发' }, // 天蓝：已分配
  processing: { color: '#2F6BFF', label: '处理中' }, // 主蓝：正在干
  resolved: { color: '#8B5CF6', label: '待确认' }, // 紫：等确认（不是完成）
  closed: { color: '#16A34A', label: '已关闭' }, // 绿：闭环
  // ---- 专项任务旧 6 态
  draft: { color: '#9CA3AF', label: '草稿' },
  open: { color: '#2F6BFF', label: '待处理' },
  in_progress: { color: '#2F6BFF', label: '进行中' },
  pending: { color: '#8B5CF6', label: '等待中' },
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
