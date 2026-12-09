<template>
  <div class="folder-tree" :class="{ collapsed }">
    <div class="ft-head">
      <span class="ft-title">文件夹</span>
      <el-tooltip v-bind="TOOLTIP_DELAY" :content="collapsed ? '展开' : '折叠'" placement="top">
        <el-button text size="small" :icon="collapsed ? Expand : Fold" @click="toggle" />
      </el-tooltip>
    </div>

    <div
      v-show="!collapsed"
      class="ft-body"
      @dragover="onBodyDragOver"
      @drop="onBodyDrop"
    >
      <div v-if="truncated" class="ft-warn">文件夹超过 500 个，仅显示部分</div>

      <!--
        `全部文件` 是根节点（folder_id 为空 / root_only），不自成一条 el-tree-node。
        拖放分流（需求 4 vs 原有拖拽上传）：`types` 含 `Files` = 从操作系统拖文件进来（上传），
        否则 = 拖的文档库里的文件行/文件夹（移动）。
      -->
      <div
        class="ft-root"
        :class="{ active: !selectedId, 'drop-target': dropFolderId === ROOT_KEY }"
        @click="selectRoot"
        @dragover="onDragOverNode(ROOT_KEY, $event)"
        @dragleave="onDragLeaveNode(ROOT_KEY, $event)"
        @drop.stop="onDropOnNode(ROOT_KEY, null, $event)"
      >
        <el-icon class="ft-ic"><FolderOpened /></el-icon>
        <span class="ft-name">全部文件</span>
        <el-tag size="small" type="info" effect="plain" class="ft-count">{{ rootDocCount }}</el-tag>
      </div>

      <el-tree
        ref="treeRef"
        :data="treeData"
        node-key="id"
        :props="{ label: 'name', children: 'children' }"
        :expand-on-click-node="false"
        :default-expanded-keys="expandedKeys"
        :current-node-key="selectedId ?? -1"
        highlight-current
        empty-text="还没有文件夹"
        @node-click="onNodeClick"
      >
        <template #default="{ data }">
          <div
            class="ft-node"
            :class="{ 'drop-target': dropFolderId === data.id }"
            :title="data.kind === 'intake' ? '资料收集箱：放入的资料自动改名' : data.name"
            @dragover="onDragOverNode(data.id, $event)"
            @dragleave="onDragLeaveNode(data.id, $event)"
            @drop.stop="onDropOnNode(data.id, data as FolderTreeNode, $event)"
          >
            <el-icon class="ft-ic" :class="{ intake: data.kind === 'intake' }">
              <component :is="data.kind === 'intake' ? UploadFilled : Folder" />
            </el-icon>
            <span class="ft-name ellipsis">{{ data.name }}</span>
            <span v-if="data.kind === 'intake'" class="ft-badge">收集</span>
            <!-- 数字徽标紧挨文件夹名，含义由列头「文件夹」与树的语境自解释，不再逐行弹 tooltip -->
            <span class="ft-count num">{{ data.doc_count ?? 0 }}</span>

            <!-- 悬浮操作：新建子文件夹 / 重命名 / 删除（仅在可写时出现）。
                 这是**全页最密集的 tooltip 区域**（每个文件夹节点三个图标按钮），
                 延迟用 DENSE 档：鼠标在树上来回扫时不再一路弹窗。 -->
            <span v-if="canEdit" class="ft-ops" @click.stop>
              <el-tooltip v-bind="TOOLTIP_DENSE" content="新建子文件夹" placement="top">
                <el-button text size="small" :icon="FolderAdd" @click.stop="emit('create-child', data as FolderTreeNode)" />
              </el-tooltip>
              <el-tooltip v-bind="TOOLTIP_DENSE" content="重命名" placement="top">
                <el-button text size="small" :icon="EditPen" @click.stop="emit('rename', data as FolderTreeNode)" />
              </el-tooltip>
              <el-tooltip v-bind="TOOLTIP_DENSE" content="删除文件夹" placement="top">
                <el-button text size="small" :icon="Delete" @click.stop="emit('remove', data as FolderTreeNode)" />
              </el-tooltip>
            </span>
          </div>
        </template>
      </el-tree>

      <div v-if="canEdit" class="ft-foot">
        <el-button text size="small" :icon="FolderAdd" @click="emit('create-child', null)">在根目录新建文件夹</el-button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Delete, EditPen, Expand, Fold, Folder, FolderAdd, FolderOpened, UploadFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import type { ProjectFolderNode } from '@/api/project'
import { TOOLTIP_DELAY, TOOLTIP_DENSE } from '@/utils/tooltip'

/**
 * 文档库左侧文件夹树（docs/20 §10.2）。
 *
 * - 根节点「全部文件」单独渲染（`folder_id` 为空 = 根目录），**它不是一条 el-tree 节点**，
 *   否则 el-tree 的 `node-key` 与文件夹 id 会混在一起（`null` 不能当 key）。
 * - 悬浮显示「新建子文件夹 / 重命名 / 删除」，右键（`contextmenu`）走 el-tree 自带的菜单事件，
 *   由父页面弹同一个操作框（二选一即可，此处两者都接了）。
 * - 文档数徽标取后端 `doc_count`（**直接子文件数**，不是递归总数——递归数会让上层文件夹看起来"很重"）。
 * - 文件夹可接收拖拽上传（拖到哪个文件夹就传到哪里），拖文件夹进来到父页面拒绝并提示。
 */
type FolderTreeNode = ProjectFolderNode

const props = withDefaults(
  defineProps<{
    nodes: ProjectFolderNode[]
    /** 当前选中文件夹（null = 根「全部文件」） */
    selectedId: number | null
    /** 根目录直接子文件数 */
    rootDocCount?: number
    /** 树是否被后端截断（>500） */
    truncated?: boolean
    /** 是否有 `edit` 能力（决定操作按钮显隐） */
    canEdit?: boolean
    /**
     * "拖到其上方"的目标 key（文件夹 id 或 `'__root__'`）。**双向绑定**：组件内部在
     * `dragover/dragleave` 时写它，父页面拿到 `v-model:drop-folder-id` 后可判断当前放置目标；
     * 若父页面自己写（如清空），组件会跟着更新。`null` = 无高亮。
     */
    dropFolderId?: number | string | null
  }>(),
  { rootDocCount: 0, truncated: false, canEdit: false, dropFolderId: null },
)

const emit = defineEmits<{
  (e: 'select', folderId: number | null): void
  (e: 'create-child', parent: ProjectFolderNode | null): void
  (e: 'rename', node: ProjectFolderNode): void
  (e: 'remove', node: ProjectFolderNode): void
  /** 从操作系统拖入文件 → 上传到该目录（`folderId=null` 表示根目录） */
  (e: 'files-dropped', payload: { folderId: number | null; files: FileList }): void
  /**
   * 拖的是文档库里的文件行 / 文件夹卡片 → **移动**到该目录（需求 4）。
   * 只做"意图上报"：确认框（"确认将 3 个文件移动到「XX」？"）与请求都在父页面。
   */
  (e: 'docs-dropped', payload: { folderId: number | null; folder: ProjectFolderNode | null }): void
  (e: 'update:dropFolderId', key: number | string | null): void
}>()

/**
 * 拖放高亮的目标 key。根节点没有 id（`null`），用一个不可能与真实 id 冲突的字符串区分，
 * 这样"拖到根目录"也能高亮（否则用户不知道松手会去哪）。
 */
const ROOT_KEY = '__root__' as unknown as number

/**
 * 当前"拖到其上方"的目标 key（文件夹 id 或 `ROOT_KEY`；`null` = 没有高亮）。
 * 双向绑定：父页面用 `v-model:drop-folder-id` 收；内部写入走 `setDropTarget` 统一 emit。
 */
const dropFolderId = computed({
  get: () => props.dropFolderId ?? null,
  set: (v) => emit('update:dropFolderId', v),
})
function setDropTarget(key: number | string | null) {
  if (dropFolderId.value !== key) dropFolderId.value = key
}

/**
 * **拖拽移动 vs 拖拽上传的唯一判据**：
 * 浏览器拖系统文件时 `dataTransfer.types` 一定包含 `'Files'`；
 * 拖页面内的元素（我们自己 `setData` 的 `application/x-dsj-doc|folder`）则永远不含 `Files`。
 * 因此 `types.includes('Files')` = 上传，否则 = 移动。**不看文件名后缀、不看是否有 data**，
 * 因为有时候从系统拖入的文件在 `dragover` 阶段还拿不到 `items/files`。
 */
function isOsFileDrag(dt: DataTransfer | null): boolean {
  if (!dt) return false
  return Array.from(dt.types || []).includes('Files')
}

/** 是否是"文档库内部拖拽"（移动）——只认我们自己打的标记，别把外部拖拽误判成移动 */
function isInternalMoveDrag(dt: DataTransfer | null): boolean {
  if (!dt || isOsFileDrag(dt)) return false
  const types = Array.from(dt.types || [])
  return types.includes('application/x-dsj-doc') || types.includes('application/x-dsj-folder')
}

const collapsed = ref(false)
const treeRef = ref<{ setCurrentKey: (k: number | null) => void } | null>(null)
/** 记住展开的节点（切换选中时不要整棵树塌掉） */
const expandedKeys = computed(() => {
  const out: number[] = []
  const walk = (list: ProjectFolderNode[]) => {
    for (const n of list) {
      if (n.children?.length) out.push(n.id)
      if (n.children?.length) walk(n.children)
    }
  }
  walk(props.nodes || [])
  return out
})

const treeData = computed(() => props.nodes || [])

watch(
  () => props.selectedId,
  (v) => {
    // `null` 会进入 el-tree 的 `isPropAbsent` 分支（清空当前节点），不会抛错
    treeRef.value?.setCurrentKey(v as number)
  },
)

function toggle() {
  collapsed.value = !collapsed.value
}

function selectRoot() {
  emit('select', null)
}

function onNodeClick(data: ProjectFolderNode) {
  emit('select', data.id)
}

/** 把 FileList 过滤出真正"文件"的项（目录在 `webkitGetAsEntry().isDirectory` 里能看出来） */
function filesOf(evt: DragEvent): FileList | null {
  const dt = evt.dataTransfer
  if (!dt) return null
  // 拖入文件夹：Chrome/Edge 会把目录当 0 字节的 File 给出，`items[i].webkitGetAsEntry().isDirectory === true`
  const items = dt.items
  for (let i = 0; i < items.length; i++) {
    const entry = (items[i] as DataTransferItem & { webkitGetAsEntry?: () => FileSystemEntry | null }).webkitGetAsEntry?.()
    if (entry && (entry as FileSystemDirectoryEntry).isDirectory) {
      ElMessage.warning('请上传文件，暂不支持拖入文件夹（可进入该文件夹后再上传，或先打包成 zip）')
      return null
    }
  }
  return dt.files && dt.files.length ? dt.files : null
}

/**
 * `dragover`：**只有我们认识的拖拽才 `preventDefault`**（否则浏览器禁止 drop，`drop` 根本不触发）。
 *
 * ⚠️ 不能对所有拖拽都 `preventDefault`：面板空白处（不是节点上）松手时，
 * 如果不 `preventDefault`，浏览器会走默认行为——**把文件当页面导航打开**（整页被替换成文件内容）。
 * 所以下方 `.ft-body` 的 `onBodyDragOver` 对系统文件也仍然 `preventDefault`，只是不高亮。
 */
function onDragOverNode(key: number, evt: DragEvent) {

  const dt = evt.dataTransfer
  if (isOsFileDrag(dt)) {
    // 上传：默认"复制"光标，不高亮移动样式
    evt.preventDefault()
    if (dt) dt.dropEffect = 'copy'
    if (dropFolderId.value !== null && dropFolderId.value !== key) setDropTarget(null)
    return
  }
  if (!isInternalMoveDrag(dt)) return
  evt.preventDefault()
  if (dt) dt.dropEffect = 'move'
  setDropTarget(key)
}

function onDragLeaveNode(key: number, evt: DragEvent) {
  // 在节点内部的子元素间移动也会触发 dragleave：用 relatedTarget 判断是否真的离开
  const related = evt.relatedTarget
  const current = evt.currentTarget
  if (related instanceof Node && current instanceof Node && current.contains(related)) return
  if (dropFolderId.value === key) setDropTarget(null)
}

function onDropOnNode(key: number, folder: ProjectFolderNode | null, evt: DragEvent) {
  setDropTarget(null)
  void key
  if (isOsFileDrag(evt.dataTransfer)) {
    const files = filesOf(evt)
    if (!files) return
    emit('files-dropped', { folderId: folder ? folder.id : null, files })
    return
  }
  if (!isInternalMoveDrag(evt.dataTransfer)) return
  evt.preventDefault()
  emit('docs-dropped', { folderId: folder ? folder.id : null, folder })
}

/** 面板空白处的兜底：系统文件拖过时阻止默认导航，但不高亮、不当作移动目标 */
function onBodyDragOver(evt: DragEvent) {
  if (isOsFileDrag(evt.dataTransfer)) {
    evt.preventDefault()
    if (dropFolderId.value !== null) setDropTarget(null)
    return
  }
  if (isInternalMoveDrag(evt.dataTransfer)) {
    // 拖到树的空白处 = 不可放置（必须落到具体文件夹）
    evt.preventDefault()
    if (evt.dataTransfer) evt.dataTransfer.dropEffect = 'none'
    if (dropFolderId.value !== null) setDropTarget(null)
  }
}

function onBodyDrop(evt: DragEvent) {
  if (isOsFileDrag(evt.dataTransfer)) {
    // 空白处不接收上传（目标不明确）；阻止浏览器默认的"打开文件"
    evt.preventDefault()
    return
  }
  if (isInternalMoveDrag(evt.dataTransfer)) evt.preventDefault()
  setDropTarget(null)
}
</script>

<style scoped lang="scss">
.folder-tree {
  display: flex;
  flex-direction: column;
  min-width: 0;
  &.collapsed { width: 44px; }
}
.ft-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 4px 6px;
  .ft-title { font-weight: 600; font-size: 13px; }
}
.ft-body { flex: 1; min-height: 0; overflow: auto; }
.ft-warn {
  font-size: 12px;
  color: var(--dsj-warning);
  padding: 4px 8px;
  background: #fff7e6;
  border-radius: var(--dsj-radius-sm);
  margin-bottom: 6px;
}
.ft-root,
.ft-node {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  width: 100%;
  height: 30px;
  padding-right: 4px;
  font-size: 13px;
  border-radius: var(--dsj-radius-sm);
  cursor: pointer;
  &:hover { background: var(--dsj-bg); }
  &.active,
  .is-current & { background: var(--dsj-primary-soft); color: var(--dsj-primary); }
}
.ft-root {
  padding-left: 8px;
  margin-bottom: 2px;
  &.active { background: var(--dsj-primary-soft); color: var(--dsj-primary); }
}

/* ---- 拖拽移动的目标高亮（需求 4）：只对"文档库内部拖拽"生效，上传不显示 ---- */
.ft-root.drop-target,
.ft-node.drop-target {
  background: var(--dsj-primary-soft) !important;
  color: var(--dsj-primary);
  box-shadow: inset 0 0 0 1.5px var(--dsj-primary);
  border-radius: var(--dsj-radius-sm);
  .ft-ic { color: var(--dsj-primary); }
}
:deep(.el-tree-node__content:has(.ft-node.drop-target)) {
  background: var(--dsj-primary-soft);
  border-radius: var(--dsj-radius-sm);
}
.ft-ic { color: var(--dsj-warning); flex-shrink: 0; &.intake { color: var(--dsj-primary); } }
.ft-name { flex: 1; min-width: 0; }
.ft-count {
  font-size: 11px;
  color: var(--dsj-text-3);
  min-width: 16px;
  text-align: right;
  flex-shrink: 0;
}
.ft-badge {
  font-size: 10px;
  padding: 0 4px;
  border-radius: 3px;
  background: var(--dsj-primary-soft);
  color: var(--dsj-primary);
  flex-shrink: 0;
}
.ft-ops {
  display: none;
  align-items: center;
  flex-shrink: 0;
  :deep(.el-button) { padding: 2px; margin-left: 0; height: 20px; }
}
.ft-node:hover .ft-ops { display: inline-flex; }
.ft-node:hover .ft-count { display: none; }
.ft-foot { padding: 8px 4px 0; border-top: 1px solid var(--dsj-border-soft); margin-top: 8px; }

:deep(.el-tree-node__content) {
  height: 30px;
  border-radius: var(--dsj-radius-sm);
}
:deep(.el-tree) { background: transparent; }
:deep(.is-current > .el-tree-node__content) {
  background: var(--dsj-primary-soft);
  color: var(--dsj-primary);
  font-weight: 500;
}
</style>
