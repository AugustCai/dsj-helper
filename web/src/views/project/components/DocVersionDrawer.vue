<template>
  <el-drawer v-model="visible" :title="`历史版本 · ${doc?.name || ''}`" size="min(860px, 92vw)" destroy-on-close @closed="onClosed">
    <div v-if="doc" class="vh">
      <div class="vh-left">
        <div class="vh-toolbar">
          <span class="text-3 text-12">共 {{ total }} 个版本（每文档保留最近 50 版）</span>
          <div class="spacer" />
          <el-switch v-model="showAuto" size="small" active-text="显示自动保存" />
        </div>

        <div v-if="loading" class="vh-loading"><el-skeleton :rows="6" animated /></div>
        <template v-else-if="sortedVersions.length">
          <div
            v-for="v in sortedVersions"
            :key="v.id"
            class="vh-item"
            :class="{ active: v.version === activeVersion, auto: v.is_auto }"
            @click="pick(v)"
          >
            <div class="vh-v">
              <span class="vh-ver num">v{{ v.version }}</span>
              <el-tag v-if="v.version === doc.current_version" size="small" type="success" effect="plain">当前</el-tag>
              <el-tag v-else-if="v.is_auto" size="small" type="info" effect="plain">自动保存</el-tag>
              <el-tag v-else size="small" effect="plain">{{ changeTypeLabel(v.change_type) }}</el-tag>
            </div>
            <div class="vh-meta text-3">
              <span>{{ v.created_by_name || '-' }}</span>
              <RelativeTime :value="v.created_at" />
            </div>
            <div class="vh-diff">
              <span v-if="v.diff_stat" class="mono diff-stat">{{ v.diff_stat }}</span>
              <span class="ellipsis text-3">{{ v.summary || '-' }}</span>
            </div>
          </div>
        </template>
        <EmptyState v-else description="暂无历史版本" />
      </div>

      <div class="vh-right">
        <div v-if="!activeVersion" class="vh-center text-3">← 选择左侧版本查看差异</div>
        <template v-else>
          <div class="vh-diff-head">
            <span class="text-2">
              与 <b>v{{ diffFrom }}</b> 对比 → <b>v{{ activeVersion }}</b>
            </span>
            <span v-if="diffData?.diff_stat" class="mono text-3">{{ diffData.diff_stat }}</span>
            <div class="spacer" />
            <el-button
              size="small"
              type="primary"
              plain
              :loading="restoring"
              :disabled="activeVersion === doc.current_version"
              @click="onRestore"
            >恢复此版本</el-button>
          </div>
          <div v-if="diffLoading" class="vh-loading"><el-skeleton :rows="10" animated /></div>
          <el-alert v-else-if="diffError" type="warning" :closable="false" show-icon :title="diffError" />
          <DiffView v-else :diff-text="diffData?.unified_diff || ''" />
        </template>
      </div>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { errorMessage } from '@/api/http'
import { diffDocumentVersions, listDocumentVersions, restoreDocumentVersion, type DocumentVersion, type ProjectDocument, type VersionDiff } from '@/api/project'
import EmptyState from '@/components/common/EmptyState.vue'
import DiffView from '@/components/markdown/DiffView.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'

/**
 * 版本历史抽屉（docs/20 §10.2）。
 *
 * - 左侧版本列表：版本号 / 人 / 时间 / `diff_stat`（+12/-3）/ `summary` / `is_auto`；
 *   **自动保存的版本默认折叠**（避免 15s 一次的自保存把版本号刷屏），可一键显示。
 * - 右侧 unified diff：复用 `components/markdown/DiffView.vue`（行内/并排双视图）。
 * - 「恢复此版本」= `POST /documents/{id}/versions/{v}/restore`（以历史内容**新建**一个版本，不删历史）。
 */
const props = defineProps<{ modelValue: boolean; doc: ProjectDocument | null }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void; (e: 'changed'): void }>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const loading = ref(false)
const versions = ref<DocumentVersion[]>([])
const total = ref(0)
const showAuto = ref(false)
const activeVersion = ref<number | null>(null)
const diffData = ref<VersionDiff | null>(null)
const diffLoading = ref(false)
const diffError = ref('')
const restoring = ref(false)

const sortedVersions = computed(() =>
  [...versions.value].filter((v) => showAuto.value || !v.is_auto).sort((a, b) => b.version - a.version),
)

/** 对比基准：当前选中版本的前一版（版本号 -1，若不存在则用最新更小版本） */
const diffFrom = computed(() => {
  const target = activeVersion.value
  if (!target) return 0
  const less = versions.value.filter((v) => v.version < target).map((v) => v.version)
  if (!less.length) return Math.max(0, target - 1)
  return Math.max(...less)
})

function changeTypeLabel(t?: string | null) {
  const map: Record<string, string> = { upload: '上传', edit: '编辑', replace: '重传', rename: '重命名', restore: '恢复' }
  return map[t || ''] || t || '变更'
}

async function load() {
  const doc = props.doc
  if (!doc) return
  loading.value = true
  try {
    const res = await listDocumentVersions(doc.id, { page: 1, page_size: 50 })
    versions.value = res.items || []
    total.value = res.total ?? versions.value.length
    const latest = sortedVersions.value[0]
    if (latest && activeVersion.value == null) activeVersion.value = latest.version
  } finally {
    loading.value = false
  }
}

async function loadDiff() {
  const doc = props.doc
  const v = activeVersion.value
  if (!doc || !v) return
  diffLoading.value = true
  diffError.value = ''
  diffData.value = null
  try {
    diffData.value = await diffDocumentVersions(doc.id, diffFrom.value, v)
  } catch (e) {
    diffError.value = `差异加载失败：${errorMessage(e)}`
  } finally {
    diffLoading.value = false
  }
}

function pick(v: DocumentVersion) {
  activeVersion.value = v.version
  void loadDiff()
}

watch(
  () => [props.modelValue, props.doc?.id],
  () => {
    if (!props.modelValue) return
    versions.value = []
    activeVersion.value = null
    diffData.value = null
    void load()
  },
  { immediate: true },
)

watch(activeVersion, (v) => {
  if (v) void loadDiff()
})

async function onRestore() {
  const doc = props.doc
  const v = activeVersion.value
  if (!doc || !v) return
  try {
    await ElMessageBox.confirm(
      `将把 v${v} 的内容复制为一个新版本（v${doc.current_version + 1}），历史版本不会删除。是否继续？`,
      '恢复历史版本',
      { type: 'warning', confirmButtonText: '恢复', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  restoring.value = true
  try {
    await restoreDocumentVersion(doc.id, v)
    ElMessage.success(`已恢复 v${v} 的内容（生成新版本）`)
    emit('changed')
    activeVersion.value = null
    await load()
  } catch (e) {
    ElMessage.error(`恢复失败：${errorMessage(e)}`)
  } finally {
    restoring.value = false
  }
}

function onClosed() {
  versions.value = []
  diffData.value = null
  activeVersion.value = null
}
</script>

<style scoped lang="scss">
.vh {
  display: flex;
  gap: 16px;
  height: 100%;
  min-height: 0;
}
.vh-left {
  width: 300px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--dsj-border-soft);
  padding-right: 12px;
}
.vh-toolbar { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.vh-loading { padding: 12px; }
.vh-item {
  padding: 8px;
  border-radius: var(--dsj-radius-sm);
  cursor: pointer;
  border: 1px solid transparent;
  margin-bottom: 4px;
  &:hover { background: var(--dsj-bg); }
  &.active { background: var(--dsj-primary-soft); border-color: #c3d3ff; }
  &.auto { opacity: 0.85; }
  .vh-v { display: flex; align-items: center; gap: 6px; }
  .vh-ver { font-weight: 600; font-size: 13px; }
  .vh-meta { display: flex; gap: 10px; font-size: 12px; margin-top: 2px; }
  .vh-diff { display: flex; gap: 8px; align-items: center; font-size: 12px; margin-top: 2px; min-width: 0; }
  .diff-stat { color: var(--dsj-text-2); flex-shrink: 0; }
}
.vh-right { flex: 1; min-width: 0; display: flex; flex-direction: column; overflow: auto; }
.vh-diff-head { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.vh-center { padding: 80px 0; text-align: center; }
</style>
