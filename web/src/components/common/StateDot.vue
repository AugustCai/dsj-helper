<template>
  <span class="state-dot" :title="label">
    <span class="dot" :style="{ background: color }" />
    <span v-if="showText" class="label">{{ label }}</span>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import { RESOURCE_STATES } from '@/utils/constants'

/** 极简状态圆点（表格内紧凑场景），强调不只靠颜色——默认带文字 */
const props = withDefaults(defineProps<{ state?: string | null; showText?: boolean }>(), { state: null, showText: true })
const item = computed(() => RESOURCE_STATES.find((s) => s.value === props.state) || RESOURCE_STATES[3])
const color = computed(() => item.value.color)
const label = computed(() => item.value.label)
</script>

<style scoped>
.state-dot { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
.dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
</style>
