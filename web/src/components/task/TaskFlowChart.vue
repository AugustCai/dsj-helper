<template>
  <!--
    运维任务流程图（docs/18 §5）。
    设计原则：**不内置任何业务判断**——超时/跳过/当前步全部由后端 `build_flow` 算好，
    本组件只按 `state` / `skipped` / `timeout` 渲染颜色与形状（避免前后端口径不一致）。
  -->
  <div class="flow-wrap" :class="{ compact }">
    <ol class="flow">
      <li
        v-for="step in visibleSteps"
        :key="step.key"
        class="step"
        :class="{
          done: step.state === 'done',
          current: step.state === 'current',
          pending: step.state === 'pending',
          skipped: step.skipped,
          timeout: step.timeout,
          merged: step.label === '提出·接收',
        }"
        :title="tooltip(step)"
        @click="onStepClick(step)"
      >
        <!-- 第一行：节点 + 连线（连线是这一步自己的横线，向右接到下一个节点） -->
        <div class="node-row">
          <span class="dot" />
          <span class="line" />
        </div>
        <!-- 第二行：文字整体在节点下方，与连线完全错开 -->
        <div class="body">
          <div class="label">{{ step.label }}</div>
          <div class="actor" :title="step.actor_name || ''">{{ actorText(step) }}</div>
          <div class="meta">{{ metaText(step) }}</div>
          <div v-if="step.rejected_count || step.detail?.reminded" class="tags">
            <el-tag v-if="step.rejected_count" size="small" type="warning" effect="plain">打回×{{ step.rejected_count }}</el-tag>
            <el-tag v-if="step.detail?.reminded" size="small" type="info" effect="plain">已提醒组长</el-tag>
          </div>
        </div>
      </li>
    </ol>

    <!-- 合并帧展开：① 提出 与 ② 接收 分别是同一人同一时刻（§5.2.1）——信息不丢失 -->
    <el-collapse v-if="mergedStep" class="merged-detail">
      <el-collapse-item :title="`「提出·接收」实际是两步（${mergedStep.records?.length || 0} 条记录）`" name="merged">
        <div v-for="r in mergedStep.records || []" :key="r.key" class="rec-row">
          <span class="rec-label">{{ r.label }}</span>
          <span>{{ r.actor_name }}<template v-if="r.actor_org">（{{ r.actor_org }}）</template></span>
          <span class="text-3">{{ r.at ? fmtTime(r.at) : '-' }}</span>
        </div>
      </el-collapse-item>
    </el-collapse>

    <div class="summary">
      <!-- 处理步下方展示实施步骤完成度（docs/19），没有步骤时不显示 -->
      <template v-if="subtaskStats?.total">
        <el-tag size="small" type="info" effect="plain">
          实施步骤 {{ subtaskStats.done }}/{{ subtaskStats.total }}
        </el-tag>
        <span class="text-3">{{ subtaskStats.percent }}%</span>
      </template>
      <span v-if="flow.total_duration_seconds != null">总耗时 {{ fmtDuration(flow.total_duration_seconds) }}</span>
      <span v-if="flow.current_step_key" class="text-3">
        当前停留在「{{ currentLabel }}」
      </span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { fmtTime } from '@/utils/format'

export interface FlowStep {
  key: string
  label: string
  state: 'done' | 'current' | 'pending' | 'skipped' | string
  actor_id?: number | null
  actor_name?: string | null
  actor_org?: string | null
  target_id?: number | null
  target_name?: string | null
  at?: string | null
  duration_seconds?: number | null
  skipped?: boolean
  timeout?: boolean
  rejected_count?: number
  records?: FlowRecord[]
  detail?: Record<string, unknown>
}

export interface FlowRecord {
  key: string
  label: string
  actor_name?: string
  actor_org?: string
  at?: string
  detail?: Record<string, unknown>
}

export interface TaskFlow {
  current_step?: number
  current_step_key?: string
  merged_receive?: boolean
  steps: FlowStep[]
  total_duration_seconds?: number | null
}

const props = withDefaults(
  defineProps<{
    flow: TaskFlow
    taskId?: number
    compact?: boolean
    /** 实施步骤完成度（docs/19）；由父组件传入，本组件不自己请求 */
    subtaskStats?: { total: number; done: number; doing: number; todo: number; percent: number } | null
  }>(),
  {
    taskId: undefined,
    compact: false,
    subtaskStats: null,
  },
)

const emit = defineEmits<{ (e: 'step-click', step: FlowStep): void }>()

/** 隐藏被合并的帧（后端标记 skipped + merged_into=submit 的接收帧） */
const visibleSteps = computed(() =>
  (props.flow?.steps || []).filter((s) => !(s.detail && (s.detail as Record<string, unknown>).merged_into === 'submit')),
)

const mergedStep = computed(() => (props.flow?.steps || []).find((s) => s.label === '提出·接收'))

const currentLabel = computed(
  () => (props.flow?.steps || []).find((s) => s.key === props.flow.current_step_key)?.label || '-',
)

function actorText(step: FlowStep): string {
  if (step.key === 'assign' && step.target_name) {
    if (step.detail?.self) return `${step.actor_name || '-'} · 自处理`
    return `${step.actor_name || '-'} → ${step.target_name}`
  }
  if (step.label === '提出·接收') return step.actor_name || '-'
  if (step.state === 'pending') return '待处理'
  return step.actor_name || '-'
}

function metaText(step: FlowStep): string {
  const bits: string[] = []
  if (step.at) bits.push(fmtTime(step.at))
  if (step.state === 'current' && step.duration_seconds != null) bits.push(`已停留 ${fmtDuration(step.duration_seconds)}`)
  else if (step.state === 'done' && step.duration_seconds != null && step.key !== 'submit') bits.push(`用时 ${fmtDuration(step.duration_seconds)}`)
  if (step.timeout) bits.push('已超期')
  if (step.detail?.overdue_reminder) bits.push(`超 ${step.detail.remind_days} 天未确认`)
  return bits.join(' · ')
}

function tooltip(step: FlowStep): string {
  const at = step.at ? fmtTime(step.at) : '无时间记录'
  return `${step.label}｜${step.actor_name || '—'}｜${at}`
}

function fmtDuration(seconds: number | null | undefined): string {
  if (seconds == null) return '-'
  const s = Math.max(0, Math.floor(seconds))
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  if (d > 0) return `${d} 天 ${h} 时`
  if (h > 0) return `${h} 时 ${m} 分`
  return `${m} 分`
}

function onStepClick(step: FlowStep) {
  emit('step-click', step)
}
</script>

<style scoped>
.flow-wrap {
  width: 100%;
}

.flow {
  display: flex;
  align-items: stretch;
  list-style: none;
  margin: 0;
  padding: 4px 0;
  overflow-x: auto;
}

/* 每一步：竖向两段（节点行 / 文字），节点行固定高，文字自然排在下方 */
.step {
  position: relative;
  flex: 1 1 0;
  min-width: 122px;
  padding-right: 16px;
  cursor: pointer;
  display: flex;
  flex-direction: column;
}

/* 节点行：圆点 + 向右的连线；固定 14px 高，文字一律在其下方 */
.node-row {
  position: relative;
  display: flex;
  align-items: center;
  height: 14px;
  flex: 0 0 14px;
}

.dot {
  position: relative;
  z-index: 2;
  width: 12px;
  height: 12px;
  flex: 0 0 12px;
  border-radius: 50%;
  background: var(--el-fill-color-blank, #fff);
  border: 2px solid var(--el-border-color, #dcdfe6);
  box-sizing: border-box;
}

/* 连线：从圆点右侧拉到本列末尾，再借 padding-right 接到下一个圆点 */
.line {
  position: absolute;
  z-index: 1;
  top: 50%;
  left: 12px;
  right: 0;
  height: 2px;
  transform: translateY(-50%);
  background: var(--el-border-color-lighter, #ebeef5);
  pointer-events: none;
}

/* 最后一个步骤不画向右的线（没有下一个节点） */
.step:last-child .line {
  display: none;
}

.step.done .line {
  background: var(--el-color-success, #67c23a);
}

.step.skipped .line {
  background: transparent;
  border-top: 2px dashed var(--el-border-color, #dcdfe6);
  height: 0;
  transform: none;
  top: calc(50% - 1px);
}

.step.done .dot {
  background: var(--el-color-success, #67c23a);
  border-color: var(--el-color-success, #67c23a);
}

.step.current .dot {
  background: var(--el-color-primary, #2f6bff);
  border-color: var(--el-color-primary, #2f6bff);
  animation: pulse 1.6s ease-in-out infinite;
}

.step.timeout .dot {
  background: var(--el-color-danger, #f56c6c);
  border-color: var(--el-color-danger, #f56c6c);
}

.step.skipped .dot {
  border-style: dashed;
  background: transparent;
}

@keyframes pulse {
  0%,
  100% {
    box-shadow: 0 0 0 3px rgba(47, 107, 255, 0.14);
  }
  50% {
    box-shadow: 0 0 0 6px rgba(47, 107, 255, 0.05);
  }
}

/* 文字区：整体在节点下方，左边与圆点齐平（视觉上"节点在上、说明在下"） */
.body {
  min-width: 0;
  padding-top: 6px;
  padding-bottom: 4px;
}

.tags {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
  margin-top: 4px;
}

.label {
  font-size: 12px;
  font-weight: 600;
  color: var(--el-text-color-regular, #606266);
  white-space: nowrap;
}

.step.pending .label {
  color: var(--el-text-color-secondary, #909399);
}

.step.current .label {
  color: var(--el-color-primary, #2f6bff);
}

.actor {
  font-size: 12px;
  color: var(--el-text-color-primary, #303133);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 150px;
}

.meta {
  font-size: 11px;
  color: var(--el-text-color-secondary, #909399);
  white-space: nowrap;
}

.step.timeout .meta {
  color: var(--el-color-danger, #f56c6c);
  font-weight: 600;
}

.merged-detail {
  margin-top: 4px;
}

.rec-row {
  display: flex;
  gap: 12px;
  font-size: 12px;
  padding: 2px 0;
}

.rec-label {
  width: 60px;
  color: var(--el-text-color-secondary, #909399);
}

.summary {
  display: flex;
  gap: 16px;
  align-items: center;
  font-size: 12px;
  color: var(--el-text-color-regular, #606266);
  padding-top: 2px;
}

.text-3 {
  color: var(--el-text-color-secondary, #909399);
}

/* 窄屏（< 768px）折叠为竖向时间线（§5.5） */
@media (max-width: 767px) {
  .flow {
    flex-direction: column;
    overflow-x: visible;
    gap: 10px;
  }

  .step {
    padding-right: 0;
    /* 横向：左节点、右文字（文字仍在节点"旁边"，竖向连线从节点往下） */
    display: grid;
    grid-template-columns: 14px minmax(0, 1fr);
    column-gap: 10px;
    row-gap: 0;
    align-items: start;
  }

  .node-row {
    grid-column: 1;
    grid-row: 1;
    height: 100%;
    min-height: 20px;
    align-items: flex-start;
    padding-top: 1px;
    position: relative;
  }

  /* 竖向连线：从圆点正下方往下延伸到下一个步骤 */
  .line {
    top: 14px;
    bottom: -14px;
    left: 50%;
    right: auto;
    width: 2px;
    height: auto;
    transform: translateX(-50%);
  }

  .step.skipped .line {
    border-top: none;
    border-left: 2px dashed var(--el-border-color, #dcdfe6);
    width: 0;
    top: 14px;
    transform: translateX(-50%);
  }

  .body {
    grid-column: 2;
    grid-row: 1;
    padding-top: 0;
  }
}
</style>
