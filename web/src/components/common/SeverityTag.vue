<template>
  <span class="sev" :style="{ color, borderColor: color, background: `${color}12` }">{{ label }}</span>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import { SEVERITY_META } from '@/utils/constants'

/** P1 红 / P2 橙 / P3 蓝（docs/11 §2.1） */
const props = withDefaults(defineProps<{ value?: string | null; dot?: boolean }>(), { value: null, dot: true })
const meta = computed(() => SEVERITY_META[props.value || ''] || { label: props.value || '-', color: '#6b7280' })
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
