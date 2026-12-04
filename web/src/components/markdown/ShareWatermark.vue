<template>
  <div class="share-watermark" :style="style" aria-hidden="true">
    <template v-if="text">{{ text }}</template>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

/**
 * 平铺水印（CSS，pointer-events:none），用于免登录分享页（docs/07 §6.2：访问者 IP + 时间 + "内部资料"）。
 * 通过内联 SVG dataURI 平铺，避免引入外部图片资源（离线环境）。
 */
const props = withDefaults(
  defineProps<{ text?: string; subText?: string; opacity?: number; rotate?: number }>(),
  { text: '内部资料 请勿外传', subText: '', opacity: 0.07, rotate: -22 },
)

const style = computed(() => {
  const line1 = `${props.text} ${props.subText}`.trim()
  const svg =
    `<svg xmlns='http://www.w3.org/2000/svg' width='320' height='170'>` +
    `<text x='16' y='90' font-family='PingFang SC,Microsoft YaHei,sans-serif' font-size='13' fill='%23111827' ` +
    `transform='rotate(${props.rotate} 16 90)'>${escapeXml(line1)}</text>` +
    `</svg>`
  return {
    opacity: String(props.opacity),
    backgroundImage: `url("data:image/svg+xml;utf8,${svg}")`,
  }
})

function escapeXml(s: string) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}
</script>

<style scoped>
.share-watermark {
  position: fixed;
  inset: 0;
  z-index: 9000;
  pointer-events: none;
  background-repeat: repeat;
  background-size: 320px 170px;
  user-select: none;
}
</style>
