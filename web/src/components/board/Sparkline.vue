<template>
  <svg class="sparkline" :viewBox="`0 0 ${W} ${H}`" preserveAspectRatio="none" role="img" :aria-label="`趋势（${count} 个点）`">
    <defs>
      <linearGradient :id="gid" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" :stop-color="color" stop-opacity="0.28" />
        <stop offset="100%" :stop-color="color" stop-opacity="0" />
      </linearGradient>
    </defs>
    <path v-if="areaPath" :d="areaPath" :fill="`url(#${gid})`" stroke="none" />
    <path v-if="linePath" :d="linePath" fill="none" :stroke="color" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke" />
  </svg>
</template>

<script setup lang="ts">
/**
 * KPI 迷你趋势线。空值（null）处断开，不当作 0（docs/08 §8）。
 */
import { computed } from 'vue'

const props = withDefaults(defineProps<{ data: Array<number | null>; color?: string }>(), { color: '#2F6BFF' })

const W = 120
const H = 32
const gid = `spark-${Math.random().toString(36).slice(2, 8)}`

const count = computed(() => props.data?.filter((v) => v !== null && v !== undefined).length ?? 0)

const linePath = computed(() => {
  const data = props.data || []
  if (data.length < 2) return ''
  const vals = data.filter((v): v is number => v !== null && v !== undefined)
  if (!vals.length) return ''
  const min = Math.min(...vals)
  const max = Math.max(...vals)
  const span = max - min || 1
  const step = W / (data.length - 1)
  let d = ''
  let pen = false
  data.forEach((v, i) => {
    if (v === null || v === undefined) {
      pen = false
      return
    }
    const x = i * step
    const y = H - 3 - ((v - min) / span) * (H - 6)
    d += `${pen ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)} `
    pen = true
  })
  return d.trim()
})

const areaPath = computed(() => {
  const line = linePath.value
  if (!line) return ''
  // 面积闭合到基线：只对连续段有效，这里简单闭合（迷你图视觉上可接受）
  const first = line.match(/M([\d.]+),/)![1]
  const pts = line.match(/[-\d.]+,[-\d.]+/g) || []
  const lastX = pts.length ? pts[pts.length - 1].split(',')[0] : first
  return `${line} L${lastX},${H} L${first},${H} Z`
})
</script>

<style scoped>
.sparkline {
  width: 100%;
  height: 100%;
  display: block;
  overflow: visible;
}
</style>
