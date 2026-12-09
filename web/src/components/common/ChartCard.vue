<template>
  <div class="card chart-card">
    <div class="card-head">
      <h3 class="card-title">
        {{ title }}
        <el-tooltip v-if="tip" v-bind="TOOLTIP_DELAY" :content="tip" placement="top">
          <el-icon class="tip-icon"><QuestionFilled /></el-icon>
        </el-tooltip>
      </h3>
      <div class="head-extra">
        <slot name="extra" />
        <el-tooltip v-if="updatedAt" v-bind="TOOLTIP_DELAY" content="数据更新时间" placement="top">
          <span class="text-3 text-12">更新于 {{ fmtTime(updatedAt, 'HH:mm:ss') }}</span>
        </el-tooltip>
      </div>
    </div>
    <div v-loading="loading" class="body" :style="{ height }">
      <slot>
        <EmptyState :description="emptyText" />
      </slot>
    </div>
  </div>
</template>

<script setup lang="ts">
import { QuestionFilled } from '@element-plus/icons-vue'

import EmptyState from '@/components/common/EmptyState.vue'
import { fmtTime } from '@/utils/format'
import { TOOLTIP_DELAY } from '@/utils/tooltip'

/** 图表卡片外壳（docs/11 §5 WidgetCard）：标题 + 说明 + 更新时间 + 加载态 */
withDefaults(
  defineProps<{
    title: string
    tip?: string
    loading?: boolean
    updatedAt?: string | null
    height?: string
    emptyText?: string
  }>(),
  { tip: '', loading: false, updatedAt: null, height: '260px', emptyText: '暂无数据' },
)
</script>

<style scoped>
.chart-card { display: flex; flex-direction: column; }
.card-head { margin-bottom: 8px; }
.card-title { display: flex; align-items: center; gap: 4px; }
.tip-icon { color: var(--dsj-text-3); cursor: help; }
.body { position: relative; display: flex; flex-direction: column; justify-content: center; }
.body > :deep(.empty) { padding: 0; }
</style>
