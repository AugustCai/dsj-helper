<template>
  <div class="kpis">
    <div v-for="k in items" :key="k.label" class="kpi-card">
      <div class="kpi-label">{{ k.label }}</div>
      <div class="kpi-value" :style="{ color: k.color }">{{ k.value }}</div>
      <div class="kpi-sub">{{ k.sub }}</div>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 任务导图顶部 KPI 条（docs/21 §3.4 / F2）。
 *
 * **纯展示**：数值全部来自后端 `kpi` 字段，本组件不自算、不推导。
 */
import { computed } from 'vue'
import type { MapKpi } from '@/api/taskMap'

const props = defineProps<{ kpi: MapKpi }>()

/**
 * 等高对齐（F2）：容器 grid + stretch，卡片靠全局 `.kpi-card` 的 `height:100%`；
 * 标签/数值/副标题各自定高，确保 6 张卡数值在同一基线。
 */
const items = computed(() => [
  { label: '总任务', value: props.kpi.total, sub: '当前范围全部', color: 'var(--dsj-text-1)' },
  { label: '未闭环', value: props.kpi.open, sub: '待接收~处理中', color: 'var(--dsj-primary)' },
  { label: '待确认', value: props.kpi.resolved, sub: '等接收人确认', color: 'var(--dsj-success)' },
  { label: '已关闭', value: props.kpi.closed, sub: '本期已闭环', color: 'var(--dsj-text-2)' },
  { label: '逾期', value: props.kpi.overdue, sub: '已过截止未关闭', color: 'var(--dsj-danger)' },
  { label: '高优先级未闭环', value: props.kpi.p1_open, sub: '高优先级且未闭环', color: 'var(--dsj-danger)' },
])
</script>

<style scoped>
/* 6 列；间距一律靠 grid gap，卡片上不加 margin（F2 踩坑：`.card + .card` 会把第 2 张顶下去） */
.kpis { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 16px; margin-bottom: 16px; align-items: stretch; }
.kpi-card { display: flex; flex-direction: column; height: 100%; min-height: 104px; }
.kpi-label { display: flex; align-items: center; gap: 6px; height: 20px; line-height: 20px; overflow: hidden; }
.kpi-value { flex: 0 0 auto; height: 38px; line-height: 38px; margin-top: 4px; }
.kpi-sub { flex: 1; display: flex; align-items: flex-end; min-height: 18px; }

/* 窄屏折行：6 列在 <1400px 会挤成豆腐块，分两档降为 3 列 / 2 列 */
@media (max-width: 1400px) {
  .kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 760px) {
  .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
