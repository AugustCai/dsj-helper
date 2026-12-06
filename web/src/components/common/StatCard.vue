<template>
  <div class="stat-card" :class="[`tone-${tone}`]" @click="clickable && emit('click')">
    <div class="k">
      <slot name="icon" />
      {{ label }}
    </div>
    <div class="v-row">
      <span class="v num">{{ value ?? '-' }}</span>
      <span v-if="unit" class="unit">{{ unit }}</span>
    </div>
    <div v-if="hint || $slots.hint" class="h">
      <slot name="hint">{{ hint }}</slot>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 指标卡（预警统计条/任务按人分组统计用）。
 * tone 只影响主数字与左侧竖条颜色，不改变布局。
 */
const props = withDefaults(
  defineProps<{
    label: string
    value?: string | number | null
    unit?: string
    hint?: string
    tone?: 'default' | 'danger' | 'warning' | 'success' | 'primary'
    clickable?: boolean
  }>(),
  { tone: 'default', clickable: false, value: null },
)
const emit = defineEmits<{ click: [] }>()
void props
</script>

<style scoped lang="scss">
.stat-card {
  position: relative;
  flex: 1;
  min-width: 0;
  /* 对齐：同排指标卡必须等高；无 hint 的卡用占位高度补齐，避免一排高低不齐 */
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  height: 100%;
  min-height: 78px;
  padding: 12px 16px 12px 18px;
  background: var(--dsj-surface);
  border-radius: var(--dsj-radius);
  box-shadow: var(--dsj-shadow);
  overflow: hidden;
  transition: box-shadow 0.15s;
  &::before {
    content: '';
    position: absolute;
    left: 0;
    top: 12px;
    bottom: 12px;
    width: 3px;
    border-radius: 0 3px 3px 0;
    background: var(--dsj-border);
  }
  &.clickable { cursor: pointer; }
  &.clickable:hover { box-shadow: 0 2px 8px rgba(0, 0, 0, 0.09); }
  .k {
    display: flex;
    align-items: center;
    gap: 4px;
    color: var(--dsj-text-3);
    font-size: 12px;
    white-space: nowrap;
    min-height: 16px;
  }
  .v-row { display: flex; align-items: baseline; gap: 3px; margin-top: 4px; }
  .v { font-size: 26px; font-weight: 600; line-height: 1.1; color: var(--dsj-text-1); }
  .unit { font-size: 12px; color: var(--dsj-text-3); }
  /* 始终保留这一行高度（即使没有 hint），保证一排卡片文字基线一致 */
  .h { margin-top: 2px; font-size: 12px; color: var(--dsj-text-3); min-height: 16px; }
  &:not(:has(.h))::after { content: ''; display: block; height: 16px; }

  &.tone-danger::before { background: var(--dsj-danger); }
  &.tone-danger .v { color: var(--dsj-danger); }
  &.tone-warning::before { background: var(--dsj-warning); }
  &.tone-warning .v { color: var(--dsj-warning); }
  &.tone-success::before { background: var(--dsj-success); }
  &.tone-success .v { color: var(--dsj-success); }
  &.tone-primary::before { background: var(--dsj-primary); }
  &.tone-primary .v { color: var(--dsj-primary); }
}
</style>
