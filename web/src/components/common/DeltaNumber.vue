<template>
  <span class="num delta" :class="cls" :title="full">
    <el-icon v-if="showArrow && value" class="arrow"><CaretTop v-if="value > 0" /><CaretBottom v-else /></el-icon>
    {{ text }}
  </span>
</template>

<script setup lang="ts">
import { CaretBottom, CaretTop } from '@element-plus/icons-vue'
import { computed } from 'vue'

import { fmtCompact } from '@/utils/format'

const props = withDefaults(
  defineProps<{
    value?: number | null
    compact?: boolean
    /** 涨跌着色：true 时正数绿/负数红（默认仅负数标红） */
    colorful?: boolean
    pct?: boolean
    showArrow?: boolean
  }>(),
  { value: null, compact: false, colorful: false, pct: false, showArrow: false },
)

const text = computed(() => {
  const v = props.value
  if (v === null || v === undefined) return '-'
  const abs = props.compact ? fmtCompact(Math.abs(v)) : Math.abs(v).toLocaleString('zh-CN')
  const signed = v > 0 ? `+${abs}` : v < 0 ? `-${abs}` : abs
  return props.pct ? `${signed}%` : signed
})

const full = computed(() => (props.value === null || props.value === undefined ? '' : props.value.toLocaleString('zh-CN')))

const cls = computed(() => {
  const v = props.value
  if (v === null || v === undefined || v === 0) return 'zero'
  if (props.colorful) return v > 0 ? 'up' : 'down'
  return v < 0 ? 'down' : ''
})
</script>

<style scoped>
.delta { display: inline-flex; align-items: center; gap: 2px; }
.arrow { font-size: 11px; }
.up { color: var(--dsj-success); }
.down { color: var(--dsj-danger); }
.zero { color: var(--dsj-text-3); }
</style>
