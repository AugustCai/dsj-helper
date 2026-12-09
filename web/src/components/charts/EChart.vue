<template>
  <div ref="el" class="echart" :style="{ height }" />
</template>

<script setup lang="ts">
import * as echarts from 'echarts'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = withDefaults(defineProps<{ option: echarts.EChartsCoreOption; height?: string }>(), {
  height: '260px',
})

/**
 * - `ready`：只在**首次 init 后**触发一次，把实例抛给父组件。
 *   用途：需要实例级能力的场景（任务导图 `getDataURL()` 导出 PNG、
 *   `dispatchAction('restore')` 复位缩放）。
 * - `click`：转发 ECharts 的节点点击（`params.data` 里带业务数据），
 *   让父组件不必持有实例也能接点击。
 *
 * 不监听这两个事件的既有调用方完全无感（Vue 对未监听的 emit 静默忽略）。
 *
 * ⚠️ 不要在父组件里长期持有实例做二次 init，仍以本组件生命周期为准。
 */
const emit = defineEmits<{
  (e: 'ready', chart: echarts.ECharts): void
  (e: 'click', params: unknown): void
}>()

const el = ref<HTMLDivElement>()
let chart: echarts.ECharts | null = null
let resizeObserver: ResizeObserver | null = null

function render() {
  if (!el.value) return
  if (!chart) {
    chart = echarts.init(el.value)
    // 转发点击：只传数据，组件本身不认识业务
    chart.on('click', (params) => emit('click', params))
    emit('ready', chart)
  }
  chart.setOption(props.option as never, true)
}

onMounted(() => {
  render()
  resizeObserver = new ResizeObserver(() => chart?.resize())
  if (el.value) resizeObserver.observe(el.value)
})

watch(() => props.option, render, { deep: true })

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  chart?.dispose()
})
</script>

<style scoped>
.echart { width: 100%; }
</style>
