<template>
  <div class="widget-shell" :class="{ tv, dark, editing, loading, error }" :style="cssVars">
    <!-- 头部：拖拽手柄 + 标题 + 操作 -->
    <div class="ws-head">
      <el-icon v-if="editing && !tv" class="ws-grip" title="拖动移动"><Rank /></el-icon>
      <div class="ws-title" :title="widget.title">{{ widget.title }}</div>
      <div class="ws-actions" data-no-drag>
        <span v-if="autoRefresh > 0 && !tv" class="ws-auto">{{ autoRefresh }} 分钟</span>
        <el-dropdown v-if="!tv" trigger="click" size="small" @command="onCommand">
          <el-button text size="small" :icon="MoreFilled" class="ws-more" />
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="refresh" :icon="Refresh">刷新</el-dropdown-item>
              <el-dropdown-item v-if="editable" command="config" :icon="Setting" divided>编辑配置</el-dropdown-item>
              <el-dropdown-item v-if="editable" command="duplicate" :icon="CopyDocument">复制</el-dropdown-item>
              <el-dropdown-item v-if="editable" command="delete" :icon="Delete" divided>删除</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </div>

    <!-- 内容 -->
    <div class="ws-body">
      <div v-if="loading && !data" class="ws-skeleton">
        <div class="sk-row">
          <span v-for="i in 3" :key="i" class="sk-block" />
        </div>
        <span class="sk-line w70" />
        <span class="sk-line w90" />
        <span class="sk-line w50" />
      </div>
      <div v-else-if="error" class="ws-state ws-error" @click="reload">
        <el-icon class="state-icon"><WarningFilled /></el-icon>
        <span>加载失败，点击重试</span>
      </div>
      <WidgetRenderer v-else-if="data" :data="data" :widget-type="widget.widget_type" :tv="tv" :dark="dark" @drill="(p) => emit('drill', p)" />
      <div v-else class="ws-state">
        <span>暂无数据</span>
      </div>
    </div>

    <div v-if="!tv" class="ws-foot">
      <span v-if="loading" class="ws-updating">刷新中…</span>
      <span v-else-if="updatedAt">{{ fmtTime(updatedAt, 'HH:mm:ss') }}</span>
      <span v-else>&nbsp;</span>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 单个看板组件：负责查询数据、骨架/空/错误态、自动刷新与组件级菜单。
 * 数据统一走 POST /boards/widgets/query。
 */
import { CopyDocument, Delete, MoreFilled, Rank, Refresh, Setting, WarningFilled } from '@element-plus/icons-vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { queryWidget, type BoardWidget, type WidgetQueryResult } from '@/api/board'
import { fmtTime } from '@/utils/format'

import WidgetRenderer from './WidgetRenderer.vue'

const props = withDefaults(
  defineProps<{
    widget: BoardWidget
    /** 是否在编辑模式（显示拖拽手柄 + 配置/复制/删除菜单） */
    editing?: boolean
    /** 是否可编辑（写权限） */
    editable?: boolean
    /** 大屏模式：无小按钮，放大字号 */
    tv?: boolean
    dark?: boolean
    /** 演示模式：使用内置数据 */
    mock?: boolean
    /** 数据范围，透传给后端（后端会按角色重算） */
    scope?: { type: string; id?: number | null }
    /** 自动刷新分钟数，0=不自动 */
    autoRefresh?: number
    /** 时间范围（不传则按组件 config.time_window 由后端决定） */
    timeRange?: { from: string; to: string }
    /** 全局刷新令牌：值变化时重新查询 */
    refreshToken?: number
  }>(),
  { editing: false, editable: true, tv: false, dark: false, mock: false, autoRefresh: 0, scope: undefined, timeRange: undefined, refreshToken: 0 },
)

const emit = defineEmits<{
  (e: 'config'): void
  (e: 'duplicate'): void
  (e: 'delete'): void
  (e: 'drill', payload: { filter: Record<string, any>; title?: string }): void
}>()

const data = ref<WidgetQueryResult | null>(null)
const loading = ref(false)
const error = ref(false)
const updatedAt = ref<string | null>(null)

const cssVars = computed(() => ({ '--ws-accent': '#2F6BFF' }))

let reqSeq = 0
let timer: ReturnType<typeof setInterval> | null = null

async function load() {
  const seq = ++reqSeq
  loading.value = true
  try {
    if (props.mock) {
      const { mockQuery } = await import('@/utils/boardMock')
      // 模拟网络延迟，让骨架屏可见
      await new Promise((r) => setTimeout(r, 220))
      if (seq !== reqSeq) return
      const res = mockQuery(props.widget.widget_type, props.widget.config || {})
      data.value = res
      updatedAt.value = res.meta?.updated_at || new Date().toISOString()
      error.value = false
    } else {
      const res = await queryWidget({
        widget_type: props.widget.widget_type,
        config: props.widget.config || {},
        scope: props.scope,
        time_range: props.timeRange,
      })
      if (seq !== reqSeq) return
      data.value = res
      updatedAt.value = res?.meta?.updated_at || new Date().toISOString()
      error.value = false
    }
  } catch {
    if (seq !== reqSeq) return
    error.value = true
    // 保留旧数据，避免闪烁（首屏无数据时显示错误态）
  } finally {
    if (seq === reqSeq) loading.value = false
  }
}

function reload() {
  error.value = false
  load()
}

function onCommand(cmd: string) {
  if (cmd === 'refresh') reload()
  else if (cmd === 'config') emit('config')
  else if (cmd === 'duplicate') emit('duplicate')
  else if (cmd === 'delete') emit('delete')
}

function setupTimer() {
  if (timer) clearInterval(timer)
  timer = null
  if (props.autoRefresh > 0) timer = setInterval(() => load(), props.autoRefresh * 60_000)
}

onMounted(() => {
  load()
  setupTimer()
})

watch(() => [props.widget.config, props.widget.widget_type], () => load(), { deep: true })
watch(() => props.autoRefresh, setupTimer)
watch(() => props.refreshToken, () => reload())

onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
  reqSeq++
})

defineExpose({ reload })
</script>

<style scoped lang="scss">
.widget-shell {
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--dsj-surface);
  border: 1px solid transparent;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.widget-shell:hover {
  border-color: #e8ecf2;
}
.editing {
  border: 1px dashed #c9d6f5;
  background: #fff;
}
.editing:hover {
  border-color: var(--dsj-primary);
}
.ws-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 10px 12px 2px;
  min-height: 34px;
}
.ws-grip {
  font-size: 14px;
  color: #b6c2d6;
  cursor: grab;
  flex-shrink: 0;
}
.ws-grip:active {
  cursor: grabbing;
}
.ws-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--dsj-text-1);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ws-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  opacity: 0;
  transition: opacity 0.12s ease;
}
.widget-shell:hover .ws-actions,
.editing .ws-actions {
  opacity: 1;
}
.ws-auto {
  font-size: 11px;
  color: var(--dsj-text-3);
  white-space: nowrap;
}
.ws-more {
  padding: 2px 4px;
  height: 22px;
  color: var(--dsj-text-3);
}
.ws-body {
  flex: 1;
  min-height: 0;
  padding: 2px 12px 2px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
.ws-foot {
  height: 18px;
  padding: 0 12px 4px;
  font-size: 10.5px;
  color: var(--dsj-text-3);
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.ws-updating {
  color: var(--dsj-primary);
}
.ws-state {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  font-size: 12px;
  color: var(--dsj-text-3);
}
.ws-error {
  cursor: pointer;
  color: var(--dsj-danger);
  user-select: none;
}
.ws-error:hover {
  text-decoration: underline;
}
.state-icon {
  font-size: 15px;
}

/* 骨架屏 */
.ws-skeleton {
  height: 100%;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 6px;
}
.sk-row {
  display: flex;
  gap: 12px;
}
.sk-block {
  flex: 1;
  height: 44px;
  border-radius: 6px;
  background: linear-gradient(90deg, #f1f4f9 25%, #e7ecf4 37%, #f1f4f9 63%);
  background-size: 400% 100%;
  animation: sk 1.3s ease infinite;
}
.sk-line {
  height: 10px;
  border-radius: 5px;
  background: linear-gradient(90deg, #f1f4f9 25%, #e7ecf4 37%, #f1f4f9 63%);
  background-size: 400% 100%;
  animation: sk 1.3s ease infinite;
}
.sk-line.w70 { width: 70%; }
.sk-line.w90 { width: 90%; }
.sk-line.w50 { width: 50%; }
@keyframes sk {
  0% { background-position: 100% 50%; }
  100% { background-position: 0 50%; }
}

/* ---------- 深色 / 大屏 ---------- */
.dark {
  background: #0e1729;
  border-color: transparent;
}
.dark .ws-title {
  color: #e2e8f0;
  font-size: 15px;
}
.dark .ws-body {
  color: #cbd5e1;
}
.dark :deep(.dtable th) {
  background: transparent;
  color: #94a3b8;
  border-bottom-color: rgba(148, 163, 184, 0.2);
}
.dark :deep(.dtable td) {
  color: #e2e8f0;
  border-bottom-color: rgba(148, 163, 184, 0.08);
}
.dark :deep(.dtable tbody tr.clickable:hover td) {
  background: rgba(47, 107, 255, 0.14);
}
.dark :deep(.kpi-label) { color: #94a3b8; }
.dark :deep(.kpi-value) { color: #f1f5f9; }
.dark :deep(.kpi-delta-label),
.dark :deep(.gridwall-title),
.dark :deep(.gridwall-legend),
.dark :deep(.empty-hint) { color: #64748b; }
.dark :deep(.sk-block),
.dark :deep(.sk-line) {
  background: linear-gradient(90deg, #16213a 25%, #1e2b47 37%, #16213a 63%);
  background-size: 400% 100%;
}
.dark .ws-skeleton { opacity: 0.9; }

.tv .ws-head {
  padding: 18px 22px 4px;
  min-height: 52px;
}
.tv .ws-title {
  font-size: 20px;
  letter-spacing: 0.01em;
}
.tv .ws-body {
  padding: 8px 22px 12px;
}
.tv .ws-actions { opacity: 0; }
.dark .ws-foot { color: #475569; }
</style>
