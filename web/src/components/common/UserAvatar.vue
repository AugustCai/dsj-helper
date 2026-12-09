<template>
  <!-- 头像：用户主动悬停才看名字，不需要等；但它是表格里最密集的元素之一，用 INSTANT 档（短显示延迟 + 快速消失） -->
  <el-tooltip v-bind="TOOLTIP_INSTANT" :content="name || '未分配'" placement="top" :disabled="!name">
    <el-avatar :size="size" :style="{ background: bg, fontSize: Math.round(size * 0.42) + 'px' }">{{ initial }}</el-avatar>
  </el-tooltip>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import { TOOLTIP_INSTANT } from '@/utils/tooltip'

/** 用户头像：取显示名首字 + 由名字哈希出稳定颜色（同一人始终同色，便于扫读）。 */
const props = withDefaults(defineProps<{ name?: string | null; size?: number }>(), { size: 24 })

const PALETTE = ['#2F6BFF', '#0EA5E9', '#16A34A', '#F59E0B', '#DC2626', '#8B5CF6', '#EC4899', '#14B8A6', '#6366F1']

const initial = computed(() => {
  const n = (props.name || '').trim()
  if (!n) return '?'
  // 中文取第一个字；英文/拼音取首字母大写
  return /[\u4e00-\u9fa5]/.test(n[0]) ? n[0] : n[0].toUpperCase()
})

const bg = computed(() => {
  const n = props.name || ''
  let h = 0
  for (let i = 0; i < n.length; i++) h = (h * 31 + n.charCodeAt(i)) % 9973
  return PALETTE[h % PALETTE.length]
})
</script>
