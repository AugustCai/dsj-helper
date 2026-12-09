<template>
  <div class="doc-grid" :class="{ 'has-folders': folders.length > 0 }">
    <!-- 文件夹卡片永远排在文件前面（与网盘一致：「文件夹在前」） -->
    <div
      v-for="f in folders"
      :key="`f-${f.id}`"
      class="dg-card dg-folder"
      :class="{
        selected: isFolderSelected(f.id),
        'drop-into': dropFolderId === f.id,
        'is-drag-src': draggedFolderIds.includes(f.id),
      }"
      :title="`双击进入「${f.name}」`"
      :draggable="canEdit"
      @click="$emit('folder-select', f)"
      @dblclick="$emit('folder-open', f)"
      @contextmenu.prevent="$emit('folder-menu', f, $event)"
      @dragstart="onFolderDragStart(f, $event)"
      @dragend="$emit('drag-end')"
      @dragover="onDragOverFolder(f.id, $event)"
      @dragleave="onDragLeaveFolder(f.id, $event)"
      @drop="onDropFolder(f.id, $event)"
    >
      <span class="dg-check" @click.stop @mousedown.stop>
        <el-checkbox :model-value="isFolderSelected(f.id)" @change="$emit('folder-check', f, $event)" />
      </span>
      <div class="dg-thumb dg-thumb-folder">
        <el-icon class="dg-folder-ic"><component :is="f.kind === 'intake' ? UploadFilled : Folder" /></el-icon>
        <span v-if="f.kind === 'intake'" class="dg-intake-tag">收集箱</span>
      </div>
      <div class="dg-name" :title="f.name">{{ f.name }}</div>
      <div class="dg-meta">
        <span class="num">{{ f.doc_count ?? 0 }} 个文件</span>
      </div>
      <div class="dg-owner text-3">
        <span class="ellipsis">{{ f.children?.length ? `${f.children.length} 个子文件夹` : '文件夹' }}</span>
      </div>
    </div>

    <div
      v-for="d in docs"
      :key="`d-${d.id}`"
      class="dg-card dg-file"
      :class="{ selected: isSelected(d.id), 'is-drag-src': draggedIds.includes(d.id) }"
      :draggable="canEdit"
      @click="$emit('doc-click', d, $event)"
      @dblclick="$emit('doc-open', d)"
      @contextmenu.prevent="$emit('doc-menu', d, $event)"
      @dragstart="onDragStart(d, $event)"
      @dragend="$emit('drag-end')"
    >
      <span class="dg-check" @click.stop @mousedown.stop>
        <el-checkbox :model-value="isSelected(d.id)" @change="$emit('check', d, $event)" />
      </span>

      <div class="dg-thumb" :class="`dg-${docIcon(d).cls.replace('i-', '')}`">
        <span class="dg-ext">{{ docIcon(d).text }}</span>
        <span v-if="(d.current_version || 1) > 1" class="dg-ver">v{{ d.current_version }}</span>
      </div>

      <div class="dg-name" :title="d.name">{{ d.name }}</div>
      <div class="dg-meta">
        <span class="num">{{ fmtBytes(d.size) }}</span>
        <span class="dg-dot">·</span>
        <RelativeTime :value="d.updated_at || d.created_at" />
      </div>
      <div class="dg-owner text-3" :title="`创建人 ${d.uploaded_by_name || '未知'}`">
        <UserAvatar :name="d.uploaded_by_name" :size="16" />
        <span class="ellipsis dg-owner-name">{{ d.uploaded_by_name || '-' }}</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Folder, UploadFilled } from '@element-plus/icons-vue'
import { computed } from 'vue'

import type { ProjectDocument, ProjectFolderNode } from '@/api/project'
import RelativeTime from '@/components/common/RelativeTime.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { docIcon, fmtBytes } from '@/views/project/components/docMeta'

/**
 * 文档库**网格视图**（需求 1）。
 *
 * 设计要点：
 * - **文件夹卡片在前**，按后端树的直接子节点顺序；文件按当前排序（与列表视图同一份数据，切换视图不丢筛选）。
 * - 响应式 4~6 列：靠 `grid-template-columns: repeat(auto-fill, minmax(168px, 1fr))`，
 *   由容器宽度决定列数（窄屏 4 列、宽屏 5~6 列），不用 JS 监听 resize。
 * - **多选用 hover 出现的勾选框**（简化版）：卡片平时是干净的缩略图，鼠标移上去才露出左上角勾选框；
 *   已选中的卡片勾选框常驻，便于"框选后批量操作"时看得见状态。
 * - 拖拽：**有 `edit` 能力才 `draggable`**（无权限时拖动只会得到"禁止"光标，反而不如不可拖）。
 *   真正的"移动到哪"由父页面决定（`dragstart` 只把 id 写进 dataTransfer），本组件不发请求。
 * - 网格内互相拖（文件 → 文件夹卡片）就地完成移动，**上传文件从操作系统拖入不经过这里**
 *   （父页面用 `types.includes('Files')` 分流，见 `ProjectDetailView.vue` 的 `onDragStart/onDragOver`）。
 */
const props = withDefaults(
  defineProps<{
    docs: ProjectDocument[]
    folders: ProjectFolderNode[]
    /** 选中的文档 id（Set 便于卡片 `.has()` 判断，避免每张卡都 `includes` 扫数组） */
    selectedIds: Set<number> | number[]
    selectedFolderIds: number[]
    /** 是否有 `edit` 能力（决定卡片能否拖动） */
    canEdit?: boolean
    /** 正在被拖到其上的文件夹 id（高亮用；`null` = 无高亮） */
    dropFolderId?: number | string | null
    /** 正在拖起的 id（让源卡片半透明，视觉上"拿起来了"） */
    draggedIds?: number[]
    draggedFolderIds?: number[]
  }>(),
  { canEdit: false, dropFolderId: null, draggedIds: () => [], draggedFolderIds: () => [] },
)

const emit = defineEmits<{
  (e: 'doc-click', doc: ProjectDocument, evt: MouseEvent): void
  (e: 'doc-open', doc: ProjectDocument): void
  (e: 'doc-menu', doc: ProjectDocument, evt: MouseEvent): void
  (e: 'check', doc: ProjectDocument, checked: boolean | string | number): void
  (e: 'folder-open', folder: ProjectFolderNode): void
  (e: 'folder-select', folder: ProjectFolderNode): void
  (e: 'folder-menu', folder: ProjectFolderNode, evt: MouseEvent): void
  (e: 'folder-check', folder: ProjectFolderNode, checked: boolean | string | number): void
  (e: 'drag-start', payload: { docs: ProjectDocument[]; folders: ProjectFolderNode[] }): void
  (e: 'drag-end'): void
  (e: 'drop-move', payload: { docs: ProjectDocument[]; folders: ProjectFolderNode[]; targetId: number }): void
  (e: 'drop-upload', payload: { targetId: number | null; files: FileList }): void
  /** 悬停到某个文件夹卡片上（高亮），`null` = 离开 */
  (e: 'folder-hover', folderId: number | null): void
}>()

const selectedSet = computed(() => (props.selectedIds instanceof Set ? props.selectedIds : new Set(props.selectedIds)))
const folderSelectedSet = computed(() => new Set(props.selectedFolderIds))
const isSelected = (id: number) => selectedSet.value.has(id)
const isFolderSelected = (id: number) => folderSelectedSet.value.has(id)

/** 从 `dataTransfer` 取"拖动的是不是操作系统文件"（与内部拖拽严格区分） */
function isOsFileDrag(dt: DataTransfer | null): boolean {
  if (!dt) return false
  return Array.from(dt.types || []).includes('Files')
}

/**
 * 被拖起的集合：**优先用父页面已勾选的集合**（用户先勾了 3 个再拖第 1 个 → 移动这 3 个，
 * 这是网盘的通行行为），若当前卡片不在勾选里则只拖它自己。
 */
function dragPayload(d: ProjectDocument) {
  if (isSelected(d.id) && selectedSet.value.size > 1) {
    return props.docs.filter((x) => isSelected(x.id))
  }
  return [d]
}
function dragFolderPayload(f: ProjectFolderNode) {
  if (isFolderSelected(f.id) && props.selectedFolderIds.length > 1) {
    return props.folders.filter((x) => isFolderSelected(x.id))
  }
  return [f]
}

function onDragStart(doc: ProjectDocument, evt: DragEvent) {
  const docs = dragPayload(doc)
  if (!props.canEdit || !evt.dataTransfer) {
    evt.preventDefault()
    return
  }
  evt.dataTransfer.effectAllowed = 'move'
  // 自定义类型名让"内部移动"与"从系统拖入文件（Files）"在 drop 端一目了然；
  // 同时把**整批 id** 都写进去（逗号分隔）——只写"被拖的那一个"会让"拖一个 = 移动一批"在 drop 端对不上
  evt.dataTransfer.setData('application/x-dsj-doc', docs.map((d) => d.id).join(','))
  evt.dataTransfer.setData('text/plain', docs.map((d) => d.name).join(', '))
  emit('drag-start', { docs, folders: [] })
}

function onFolderDragStart(folder: ProjectFolderNode, evt: DragEvent) {
  const folders = dragFolderPayload(folder)
  if (!props.canEdit || !evt.dataTransfer) {
    evt.preventDefault()
    return
  }
  evt.dataTransfer.effectAllowed = 'move'
  evt.dataTransfer.setData('application/x-dsj-folder', folders.map((f) => f.id).join(','))
  evt.dataTransfer.setData('text/plain', folders.map((f) => f.name).join(', '))
  emit('drag-start', { docs: [], folders })
}

function onDragOverFolder(targetId: number, evt: DragEvent) {
  // 系统文件：不在这里接管（父页面负责"拖入上传"），但要允许 drop 事件到卡片上时给出提示
  if (isOsFileDrag(evt.dataTransfer)) return
  evt.preventDefault()
  if (evt.dataTransfer) evt.dataTransfer.dropEffect = 'move'
  emit('folder-hover', targetId)
}
function onDragLeaveFolder(targetId: number, evt: DragEvent) {
  // 子元素之间移动也会触发 dragleave：用 relatedTarget 判断是否真的离开了这张卡片
  const related = evt.relatedTarget
  const current = evt.currentTarget
  if (related instanceof Node && current instanceof Node && current.contains(related)) return
  emit('folder-hover', null)
  void targetId
}

function onDropFolder(targetId: number, evt: DragEvent) {
  evt.preventDefault()
  evt.stopPropagation()
  emit('drag-end')
  const dt = evt.dataTransfer
  if (!dt) return
  if (isOsFileDrag(dt)) {
    if (dt.files?.length) emit('drop-upload', { targetId, files: dt.files })
    return
  }
  emit('drop-move', { docs: dragPayloadBy(dt), folders: folderPayloadBy(dt), targetId })
}

/* drop 时读不到 dragstart 里的闭包（浏览器只在 dataTransfer 存了字符串），
   这里按 id 回查当前 props 里的对象，保证拿到的是**最新**的 name / folder_id。 */
function dragPayloadBy(dt: DataTransfer): ProjectDocument[] {
  const ids = new Set(
    (dt.getData('application/x-dsj-doc') || '')
      .split(',')
      .map((s) => Number(s))
      .filter((n) => Number.isFinite(n) && n > 0),
  )
  if (!ids.size) return []
  return props.docs.filter((d) => ids.has(d.id))
}
function folderPayloadBy(dt: DataTransfer): ProjectFolderNode[] {
  const ids = new Set(
    (dt.getData('application/x-dsj-folder') || '')
      .split(',')
      .map((s) => Number(s))
      .filter((n) => Number.isFinite(n) && n > 0),
  )
  if (!ids.size) return []
  return props.folders.filter((f) => ids.has(f.id))
}
</script>

<style scoped lang="scss">
/* 响应式 4~6 列：minmax 168px 时 1200px ≈ 6 列、900px ≈ 5 列、700px ≈ 4 列 */
.doc-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(168px, 1fr));
  gap: 12px;
  padding: 14px 16px;
}

.dg-card {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 14px 10px 10px;
  min-width: 0;
  border: 1px solid var(--dsj-border-soft);
  border-radius: 10px;
  background: var(--dsj-surface);
  cursor: pointer;
  user-select: none;
  transition: border-color 0.15s, box-shadow 0.15s, transform 0.15s, background 0.15s;

  &:hover {
    border-color: var(--dsj-primary);
    box-shadow: var(--dsj-shadow-hover);
    transform: translateY(-1px);
    /* hover 才露出勾选框（简化版多选） */
    .dg-check { opacity: 1; }
  }

  /* 多选态：主色描边 + 浅底，与表格选中行同一视觉语言 */
  &.selected {
    border-color: var(--dsj-primary);
    background: var(--dsj-primary-soft);
    box-shadow: 0 0 0 1px var(--dsj-primary) inset;
    .dg-check { opacity: 1; }
  }

  /* 拖拽源：半透明，表示"被拿起来了" */
  &.is-drag-src { opacity: 0.42; }

  /* 拖到文件夹卡片上：主色虚线圈 + 浮起 */
  &.drop-into {
    border-color: var(--dsj-primary);
    border-style: dashed;
    background: var(--dsj-primary-soft);
    box-shadow: 0 6px 18px rgba(47, 107, 255, 0.18);
    transform: translateY(-2px);
  }
}

.dg-check {
  position: absolute;
  top: 6px;
  left: 6px;
  opacity: 0;
  transition: opacity 0.12s;
  z-index: 2;
  :deep(.el-checkbox) { height: auto; }
  :deep(.el-checkbox__label) { display: none; }
}

.dg-thumb {
  position: relative;
  width: 56px;
  height: 64px;
  border-radius: 8px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--dsj-bg);
  flex-shrink: 0;
}
.dg-ext {
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.5px;
  font-family: var(--dsj-font-mono);
  color: var(--dsj-text-1);
}
/* 缩略图配色沿用表格 `.doc-icon` 的那套（同一格式在列表与网格里颜色一致） */
.dg-img .dg-ext { color: #0ea5e9; }
.dg-pdf .dg-ext { color: #dc2626; }
.dg-sheet .dg-ext { color: #16a34a; }
.dg-doc .dg-ext { color: #2f6bff; }
.dg-ppt .dg-ext { color: #ea580c; }
.dg-zip .dg-ext { color: #a16207; }
.dg-txt .dg-ext { color: #64748b; }
.dg-other .dg-ext { color: #94a3b8; }
.dg-thumb-folder { background: var(--dsj-primary-soft); }
.dg-folder-ic { font-size: 34px; color: var(--dsj-warning); }
.dg-intake-tag {
  position: absolute;
  bottom: 2px;
  left: 50%;
  transform: translateX(-50%);
  font-size: 10px;
  padding: 0 4px;
  border-radius: 3px;
  background: var(--dsj-primary);
  color: #fff;
  white-space: nowrap;
}
.dg-ver {
  position: absolute;
  right: 2px;
  bottom: 2px;
  font-size: 10px;
  line-height: 14px;
  padding: 0 3px;
  border-radius: 3px;
  background: rgba(17, 24, 39, 0.55);
  color: #fff;
  font-variant-numeric: tabular-nums;
}

/* 文件名 2 行截断 */
.dg-name {
  width: 100%;
  font-size: 13px;
  line-height: 18px;
  color: var(--dsj-text-1);
  text-align: center;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow: hidden;
  word-break: break-all;
  height: 36px;
}
.dg-folder .dg-name { height: 36px; }

.dg-meta {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: var(--dsj-text-3);
  white-space: nowrap;
  max-width: 100%;
  overflow: hidden;
}
.dg-dot { opacity: 0.6; }

.dg-owner {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  max-width: 100%;
  min-width: 0;
}
.dg-owner-name { min-width: 0; }
</style>
