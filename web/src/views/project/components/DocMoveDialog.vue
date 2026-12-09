<template>
  <el-dialog v-model="visible" :title="title" width="480px" @closed="onClosed">
    <div class="mv">
      <div class="mv-target">
        <span class="text-2">移动到：</span>
        <b class="ellipsis">{{ targetName }}</b>
      </div>
      <div class="mv-tip text-3 text-12 mb-8">✓ 表示目标文件夹所在路径；灰色为不可选（当前所在位置）</div>
      <div class="mv-tree">
        <div class="mv-root" :class="{ active: targetId === null }" @click="targetId = null">
          <el-icon><FolderOpened /></el-icon>
          <span>全部文件（根目录）</span>
        </div>
        <el-tree
          :data="options"
          node-key="id"
          :props="{ label: 'name', children: 'children' }"
          :expand-on-click-node="false"
          default-expand-all
          highlight-current
          :current-node-key="targetId ?? -1"
          @node-click="onNodeClick"
        >
          <template #default="{ data }">
            <span class="mv-node" :class="{ disabled: data.id === excludeId }">
              <el-icon><Folder /></el-icon>
              <span class="ellipsis">{{ data.name }}</span>
              <span v-if="data.id === excludeId" class="text-3 text-12">（当前所在）</span>
            </span>
          </template>
        </el-tree>
      </div>
    </div>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="submitting" :disabled="targetId === excludeId" @click="submit">
        {{ submitText }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { Folder, FolderOpened } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'

import { errorMessage } from '@/api/http'
import { moveDocument, type ProjectDocument, type ProjectFolderNode } from '@/api/project'

/**
 * 「移动到文件夹」弹窗（批量移动也复用）。
 *
 * - 目标选择用带「全部文件」根节点的 el-tree（与左侧文件夹树同一份数据）；
 * - 排除"文档当前所在文件夹"（批量时若勾选项来自不同文件夹，则全部可选）；
 * - **不支持跨专项移动**（保持文档与专项绑定，后端也没有该接口）；移动文件夹到自己的子树由后端 422 `CYCLE_MOVE` 兜底。
 */
const props = withDefaults(
  defineProps<{
    modelValue: boolean
    folders: ProjectFolderNode[]
    /** 要移动的文档（单个或批量） */
    docs: ProjectDocument[]
    /** 文件夹移动模式（此时传 1 个 folder 作为"文档"占位，由父页面处理提交） */
    mode?: 'doc' | 'folder'
    /** 文件夹模式下：被移动文件夹 id（要排除自己及其子树） */
    folderId?: number | null
  }>(),
  { mode: 'doc', folderId: null },
)
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'ok', targetId: number | null): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})
const targetId = ref<number | null>(null)
const submitting = ref(false)

/** 文档模式：全部文档在同一文件夹时排除它；否则不排除 */
const excludeId = computed(() => {
  if (props.mode === 'folder') return props.folderId
  const ids = new Set(props.docs.map((d) => d.folder_id ?? null))
  return ids.size === 1 ? [...ids][0] : null
})

const title = computed(() => {
  if (props.mode === 'folder') return '移动文件夹'
  return props.docs.length > 1 ? `移动 ${props.docs.length} 个文档` : `移动「${props.docs[0]?.name || ''}」`
})
const submitText = computed(() => (props.mode === 'folder' ? '移动到此处' : `移动到此处`))

const targetName = computed(() => {
  if (targetId.value === null) return '全部文件（根目录）'
  const find = (list: ProjectFolderNode[]): ProjectFolderNode | null => {
    for (const n of list) {
      if (n.id === targetId.value) return n
      const hit = find(n.children || [])
      if (hit) return hit
    }
    return null
  }
  return find(props.folders)?.name || '—'
})

/** 文件夹模式下要剔除"自己 + 自己的整棵子树"（移到子树里必成环） */
const options = computed(() => {
  if (props.mode !== 'folder' || props.folderId == null) return props.folders
  const prune = (list: ProjectFolderNode[]): ProjectFolderNode[] =>
    list
      .filter((n) => n.id !== props.folderId)
      .map((n) => ({ ...n, children: prune(n.children || []) }))
  return prune(props.folders)
})

/** 点击节点：禁选项（当前所在 / 自己）不可选，避免"点了确定没反应" */
function onNodeClick(d: ProjectFolderNode) {
  if (d.id === excludeId.value) return
  targetId.value = d.id
}

async function submit() {
  submitting.value = true
  try {
    if (props.mode === 'folder') {
      emit('ok', targetId.value)
      visible.value = false
      return
    }
    let ok = 0
    const failed: string[] = []
    for (const d of props.docs) {
      try {
        await moveDocument(d.id, targetId.value)
        ok++
      } catch (e) {
        failed.push(`${d.name}: ${errorMessage(e)}`)
      }
    }
    if (failed.length) ElMessage.warning(`${ok} 个已移动，${failed.length} 个失败：${failed[0]}`)
    else ElMessage.success(`已移动 ${ok} 个文档`)
    visible.value = false
    emit('ok', targetId.value)
  } finally {
    submitting.value = false
  }
}

function onClosed() {
  // 每次打开都从「根目录」开始（不记住上次目标，避免误移动）
  targetId.value = null
  submitting.value = false
}
</script>

<style scoped lang="scss">
.mv-target { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; }
.mv-tree {
  max-height: 340px;
  overflow: auto;
  border: 1px solid var(--dsj-border);
  border-radius: var(--dsj-radius-sm);
  padding: 6px;
}
.mv-root {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 8px;
  border-radius: var(--dsj-radius-sm);
  cursor: pointer;
  &:hover { background: var(--dsj-bg); }
  &.active { background: var(--dsj-primary-soft); color: var(--dsj-primary); }
}
.mv-node {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  &.disabled { opacity: 0.5; }
}
:deep(.el-tree) { background: transparent; }
:deep(.is-current > .el-tree-node__content) { background: var(--dsj-primary-soft); color: var(--dsj-primary); }
</style>
