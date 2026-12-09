<template>
  <Transition name="uq-slide">
    <div v-if="items.length" class="upload-queue card no-pad">
      <div class="uq-head">
        <span class="uq-title">
          上传队列
          <span class="text-3 text-12">{{ doneCount }}/{{ items.length }} 完成</span>
        </span>
        <el-progress
          v-if="totalPercent !== null"
          :percentage="totalPercent"
          :stroke-width="4"
          :show-text="false"
          class="uq-total"
        />
        <div class="spacer" />
        <el-button v-if="hasFinished" text size="small" :disabled="running" @click="emit('clear-finished')">清空已完成</el-button>
        <el-button text size="small" :icon="Bottom" @click="collapsed = !collapsed">{{ collapsed ? '展开' : '收起' }}</el-button>
      </div>

      <div v-show="!collapsed" class="uq-body">
        <div v-for="it in items" :key="it.uid" class="uq-item" :class="it.status">
          <div class="uq-name" :title="it.name">
            <el-icon class="uq-ic"><Document /></el-icon>
            <span class="ellipsis">{{ it.name }}</span>
            <span class="text-3 text-12 num">{{ fmtBytes(it.size) }}</span>
          </div>

          <div class="uq-bar">
            <template v-if="it.status === 'uploading'">
              <el-progress :percentage="it.percent" :stroke-width="6" :show-text="false" :color="progressColor(it.percent)" />
              <span class="uq-pct num">{{ it.percent }}%</span>
            </template>
            <template v-else-if="it.status === 'queued'">
              <span class="text-3 text-12">排队中…</span>
            </template>
            <el-tag v-else-if="it.status === 'done'" type="success" size="small" effect="plain">✓ 已上传{{ it.dedup ? '（秒传）' : '' }}</el-tag>
            <el-tag v-else-if="it.status === 'failed'" type="danger" size="small" effect="plain">上传失败</el-tag>
            <el-tag v-else type="info" size="small" effect="plain">已取消</el-tag>
          </div>

          <div v-if="it.status === 'failed' && it.error" class="uq-err" :title="it.error">{{ it.error }}</div>

          <div class="uq-ops">
            <el-button
              v-if="it.status === 'failed'"
              text
              size="small"
              type="primary"
              :icon="RefreshRight"
              :disabled="running"
              @click="emit('retry', it.uid)"
            >重试</el-button>
            <el-button
              v-if="it.status === 'queued' || it.status === 'uploading'"
              text
              size="small"
              @click="emit('skip', it.uid)"
            >跳过</el-button>
            <el-button v-else-if="it.status !== 'done'" text size="small" @click="emit('remove', it.uid)">移除</el-button>
          </div>
        </div>

        <div v-if="!running && hasFailed" class="uq-foot">
          <el-button size="small" type="primary" plain @click="emit('retry-failed')">重试全部失败项</el-button>
        </div>
      </div>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { Bottom, Document, RefreshRight } from '@element-plus/icons-vue'
import { computed, ref } from 'vue'

import { fmtBytes } from '@/views/project/components/docMeta'

/** 上传队列项（状态机：queued → uploading → done | failed；failed → queued（重试）） */
export interface UploadItem {
  uid: string
  name: string
  size: number
  /** 目标文件夹（`null` = 当前目录） */
  folderId: number | null
  status: 'queued' | 'uploading' | 'done' | 'failed' | 'canceled'
  percent: number
  error?: string
  /** 后端判定为秒传（同名同 sha256） */
  dedup?: boolean
}

/**
 * 上传队列浮层（docs/20 §10.2）。
 *
 * 只负责**展示**与**发事件**，真正的请求在父页面 `useDocLibrary` 里串行执行——
 * 这样"重试/跳过/清空"都不会打断正在进行的上传，也不会让组件与 axios 耦合。
 */
const props = defineProps<{ items: UploadItem[]; running?: boolean }>()
const emit = defineEmits<{
  (e: 'retry', uid: string): void
  (e: 'retry-failed'): void
  (e: 'skip', uid: string): void
  (e: 'remove', uid: string): void
  (e: 'clear-finished'): void
}>()

const collapsed = ref(false)

const doneCount = computed(() => props.items.filter((i) => i.status === 'done').length)
const hasFailed = computed(() => props.items.some((i) => i.status === 'failed'))
const hasFinished = computed(() => props.items.some((i) => ['done', 'failed', 'canceled'].includes(i.status)))

/** 总进度：只统计"本轮在传"的文件（已完成的按 100 计，失败的不计入分母） */
const totalPercent = computed<number | null>(() => {
  const active = props.items.filter((i) => i.status !== 'canceled')
  if (!active.length) return null
  const sum = active.reduce((acc, i) => acc + (i.status === 'done' ? 100 : i.status === 'uploading' ? i.percent : 0), 0)
  return Math.round(sum / active.length)
})

function progressColor(p: number) {
  if (p >= 100) return 'var(--dsj-success)'
  return 'var(--dsj-primary)'
}
</script>

<style scoped lang="scss">
.upload-queue {
  position: fixed;
  right: 24px;
  bottom: 24px;
  width: 420px;
  z-index: 2000;
  box-shadow: 0 6px 24px rgba(0, 0, 0, 0.16);
  padding: 0;
  overflow: hidden;
}
.uq-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--dsj-border-soft);
  .uq-title { font-weight: 600; font-size: 13px; display: inline-flex; gap: 6px; align-items: center; }
  .uq-total { width: 90px; }
}
.uq-body { max-height: 320px; overflow: auto; padding: 4px 0; }
.uq-item {
  display: grid;
  grid-template-columns: 1fr auto;
  grid-template-areas:
    'name ops'
    'bar ops'
    'err ops';
  gap: 4px 8px;
  padding: 8px 12px;
  border-bottom: 1px dashed var(--dsj-border-soft);
  &.failed { background: #fef2f2; }
  &.done { background: #f6fdf8; }
}
.uq-name {
  grid-area: name;
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 13px;
  .uq-ic { color: var(--dsj-text-3); flex-shrink: 0; }
}
.uq-bar { grid-area: bar; display: flex; align-items: center; gap: 8px; min-height: 18px; :deep(.el-progress) { flex: 1; } }
.uq-pct { font-size: 11px; color: var(--dsj-text-3); width: 34px; text-align: right; }
.uq-err { grid-area: err; font-size: 12px; color: var(--dsj-danger); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.uq-ops { grid-area: ops; display: flex; align-items: center; align-self: center; }
.uq-foot { padding: 8px 12px; display: flex; justify-content: flex-end; }
.uq-slide-enter-active,
.uq-slide-leave-active { transition: transform 0.2s, opacity 0.2s; }
.uq-slide-enter-from,
.uq-slide-leave-to { transform: translateY(20px); opacity: 0; }
</style>
