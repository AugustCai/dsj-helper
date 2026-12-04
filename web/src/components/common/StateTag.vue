<template>
  <span class="state-tag" :title="titleText">
    <span class="dot" :style="{ background: color, boxShadow: glow ? `0 0 0 3px ${color}22` : 'none' }" />
    <span>{{ label }}</span>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import { RESOURCE_STATES } from '@/utils/constants'
import { fromNow } from '@/utils/format'

/**
 * 统一资源状态展示（docs/11 §5 ResourceStateTag）
 * 圆点 + 文字，不只依赖颜色（§4.1）；可选显示最近更新时间作为 tooltip。
 */
const props = withDefaults(
  defineProps<{ state?: string | null; glow?: boolean; lastUpdate?: string | null }>(),
  { glow: false, lastUpdate: null },
)

const item = computed(() => RESOURCE_STATES.find((s) => s.value === props.state) || RESOURCE_STATES[3])
const color = computed(() => item.value.color)
const label = computed(() => item.value.label)
const titleText = computed(() => (props.lastUpdate ? `最近更新：${fromNow(props.lastUpdate)}` : label.value))
</script>

<style scoped>
.state-tag { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; white-space: nowrap; }
.dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
</style>
