<template>
  <span class="sev" :style="{ color, borderColor: color, background: `${color}12` }">{{ label }}</span>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import { SEVERITY_META, TASK_PRIORITY_META } from '@/utils/constants'

/**
 * 级别/优先级徽标。
 * - `kind="alert"`（默认）：预警级别 P1 红 / P2 橙 / P3 蓝；
 * - `kind="task"`：任务优先级（内部码 P1/P2/P3）展示为 高 / 中 / 低，颜色同口径。
 */
const props = withDefaults(defineProps<{ value?: string | null; dot?: boolean; kind?: 'alert' | 'task' }>(), {
  value: null,
  dot: true,
  kind: 'alert',
})
const meta = computed(() => {
  const table = props.kind === 'task' ? TASK_PRIORITY_META : SEVERITY_META
  return table[props.value || ''] || { label: props.value || '-', color: '#6b7280' }
})
const label = computed(() => meta.value.label)
const color = computed(() => meta.value.color)
</script>

<style scoped>
.sev {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 30px; height: 20px; padding: 0 6px; border-radius: 4px;
  border: 1px solid; font-size: 12px; font-weight: 600; line-height: 18px;
}
</style>
