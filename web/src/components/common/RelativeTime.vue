<template>
  <!-- 时间列：悬停看完整时间，属于「明确意图」，用 INSTANT 档 -->
  <el-tooltip v-if="value" v-bind="TOOLTIP_INSTANT" :content="abs" placement="top">
    <time class="text-2 rel" :datetime="value">{{ rel }}</time>
  </el-tooltip>
  <span v-else class="text-3">-</span>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import { fmtTimeSec, fromNow } from '@/utils/format'
import { TOOLTIP_INSTANT } from '@/utils/tooltip'

/**
 * 相对时间（"3 分钟前"），**鼠标悬停显示完整时间**（`YYYY-MM-DD HH:mm:ss`）。
 *
 * 用 `<time datetime>` 而不是 `<span>`：屏幕阅读器与「复制时间」类工具能识别绝对时间，
 * 也方便测试/自动化按 `datetime` 断言。缺值时渲染 `-`（不臆造"刚刚"）。
 */
const props = defineProps<{ value?: string | null }>()
const abs = computed(() => fmtTimeSec(props.value))
const rel = computed(() => fromNow(props.value))
</script>

<style scoped>
.rel { white-space: nowrap; }
</style>
