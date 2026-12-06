<template>
  <div class="board-shell" :class="{ 'is-tv': tv, 'is-edit': editing, 'is-dark': dark }">
    <!-- 工具栏：标题区 | 操作区 -->
    <header v-if="!tv" class="board-bar">
      <div class="bar-left">
        <slot name="title">
          <h1 class="board-title">{{ title }}</h1>
        </slot>
        <span v-if="sub" class="board-sub">{{ sub }}</span>
      </div>
      <div class="bar-right">
        <slot name="toolbar-left" />
        <span v-if="saving" class="save-hint">保存中…</span>
        <span v-else-if="savedAt" class="save-hint saved">已保存 {{ fmtTime(savedAt, 'HH:mm:ss') }}</span>
        <el-button :icon="Refresh" :loading="refreshing" @click="refreshAll">刷新</el-button>
        <slot name="toolbar" />
        <template v-if="canEdit">
          <el-button v-if="!editing" type="primary" plain :icon="EditPen" @click="enterEdit">编辑布局</el-button>
          <template v-else>
            <el-button type="primary" plain :icon="Plus" @click="openAdd">添加组件</el-button>
            <el-button type="primary" :icon="Check" :loading="saving" @click="exitEdit">完成</el-button>
          </template>
        </template>
      </div>
    </header>

    <!-- 主体 -->
    <div class="board-main">
      <!-- 首屏加载 -->
      <div v-if="loading && !widgets.length" class="board-loading">
        <div v-for="i in 4" :key="i" class="skeleton-card" :style="{ gridRowEnd: `span ${i % 2 ? 2 : 3}` }">
          <span class="sk-title" />
          <span class="sk-line" />
          <span class="sk-line short" />
        </div>
      </div>

      <!-- 加载失败（页面级） -->
      <div v-else-if="pageError && !widgets.length" class="board-state">
        <el-empty :image-size="72" :description="pageError">
          <el-button type="primary" plain @click="emit('retry')">重试</el-button>
          <el-button v-if="showMockHint" text type="primary" @click="enableMock">用演示数据查看</el-button>
        </el-empty>
      </div>

      <!-- 空看板 -->
      <div v-else-if="!widgets.length" class="board-state">
        <el-empty :image-size="96" :description="emptyText">
          <template v-if="canEdit">
            <el-button v-if="templates.length" type="primary" plain :icon="Files" @click="createFromTemplate">
              从模板创建
            </el-button>
            <el-button type="primary" :icon="Plus" @click="openAdd">添加组件</el-button>
          </template>
        </el-empty>
      </div>

      <!-- 栅格 -->
      <GridBoard
        v-else
        ref="gridRef"
        :model-value="localLayouts"
        :editing="editing"
        :row-height="tv ? 48 : 40"
        @layout-changed="onLayoutChanged"
        @update:model-value="(v) => (localLayouts = v)"
      >
        <template #item="{ item }">
          <WidgetCard
            :widget="widgetOf(item.i)"
            :editable="canEdit && editing"
            :editing="editing"
            :tv="tv"
            :dark="dark"
            :mock="useMock"
            :scope="scope"
            :auto-refresh="refreshOf(item.i)"
            :refresh-token="refreshToken"
            @config="openEdit(item.i)"
            @duplicate="duplicate(item.i)"
            @delete="removeWidget(item.i)"
            @drill="onDrill"
          />
        </template>
      </GridBoard>

      <!-- 演示数据提示条 -->
      <div v-if="editing" class="edit-hint">
        <el-icon><Rank /></el-icon>
        <span>编辑布局：拖动卡片标题栏移动，拖动右下角缩放；松手后自动保存</span>
      </div>

      <div v-if="useMock" class="mock-bar">
        <el-icon><InfoFilled /></el-icon>
        <span>当前为演示数据（后端接口不可用或手动开启）</span>
        <el-button text type="primary" size="small" @click="disableMock">切换到真实接口</el-button>
      </div>
    </div>

    <AddWidgetDialog
      v-model="editorVisible"
      :mode="editorMode"
      :widget-types="widgetTypes"
      :loading-types="loadingTypes"
      :initial="editorInitial"
      :scope="scope"
      :mock="useMock"
      :resources="resourceOptions"
      :projects="projectOptions"
      :categories="categoryOptions"
      @submit="onEditorSubmit"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 看板通用外壳：标题栏 + 编辑模式 + 栅格 + 添加/编辑组件 + 自动保存布局。
 * 我的看板 / 专项看板 / 全体大板（tv 模式）共用。
 */
import { Check, EditPen, Files, InfoFilled, Plus, Rank, Refresh } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { createBoard, createWidget, deleteWidget, listWidgetTypes, saveLayout, updateWidget } from '@/api/board'
import type { Board, BoardWidget, WidgetLayout, WidgetTypeMeta } from '@/api/board'
import { get } from '@/api/http'
import { fmtTime } from '@/utils/format'

import GridBoard from './GridBoard.vue'
import AddWidgetDialog, { type EditorDraft } from './AddWidgetDialog.vue'
import WidgetCard from './WidgetCard.vue'

const props = withDefaults(
  defineProps<{
    /** 看板数据（由页面负责拉取/创建） */
    board: Board | null
    scope?: { type: string; id?: number | null }
    /** 是否允许编辑（权限 + 看板所属） */
    canEdit?: boolean
    loading?: boolean
    pageError?: string
    /** 大屏模式 */
    tv?: boolean
    dark?: boolean
    title?: string
    sub?: string
    emptyText?: string
    /** 模板列表（用于「从模板创建」） */
    templates?: Board[]
    /** 当前是否使用演示数据 */
    mock?: boolean
  }>(),
  {
    canEdit: true,
    loading: false,
    pageError: '',
    tv: false,
    dark: false,
    title: '看板',
    sub: '',
    emptyText: '还没有组件，先添加一个看看数据',
    templates: () => [],
    mock: false,
    scope: undefined,
    board: null,
  },
)

const emit = defineEmits<{
  (e: 'refresh'): void
  (e: 'retry'): void
  (e: 'board-created', id: number): void
  (e: 'update:mock', v: boolean): void
  /** 布局/组件变更后通知父级重新拉取 */
  (e: 'changed'): void
}>()

const router = useRouter()
const gridRef = ref<InstanceType<typeof GridBoard>>()

const editing = ref(false)
const saving = ref(false)
const savedAt = ref<string | null>(null)
const refreshing = ref(false)
/** 全局刷新令牌：变化时各组件重查 */
const refreshToken = ref(0)

const widgetTypes = ref<WidgetTypeMeta[]>([])
const loadingTypes = ref(false)

const editorVisible = ref(false)
const editorMode = ref<'create' | 'edit'>('create')
const editorInitial = ref<Partial<EditorDraft> | null>(null)

const resourceOptions = ref<Array<{ id: number | string; name: string }>>([])
const projectOptions = ref<Array<{ id: number | string; name: string }>>([])
const categoryOptions = ref<Array<{ id: number | string; name: string }>>([])

// ---------------- 演示模式 ----------------
const showMockHint = ref(true)
const useMock = computed(() => props.mock)

function enableMock() {
  emit('update:mock', true)
}
function disableMock() {
  emit('update:mock', false)
}

// ---------------- 组件与布局 ----------------
const widgets = computed<BoardWidget[]>(() => props.board?.widgets || [])

const layouts = computed<WidgetLayout[]>(() =>
  widgets.value.map((w, idx) => ({
    ...(w.layout || { x: 0, y: idx * 4, w: 4, h: 6 }),
    i: String(w.id),
  })),
)

// 本地临时布局（拖动后立即生效，保存失败可回滚）
const localLayouts = ref<WidgetLayout[]>([])
// 只在看板/组件集合变化时重建（拖动钩子不能覆盖用户正在拖动的本地布局）
const structureKey = computed(() => widgets.value.map((w) => `${w.id}:${JSON.stringify(w.layout)}:${JSON.stringify(w.config || {})}`).join('|'))
watch(structureKey, () => (localLayouts.value = layouts.value), { immediate: true })

function widgetOf(id: string) {
  return widgets.value.find((w) => String(w.id) === String(id)) || ({} as BoardWidget)
}

function refreshOf(id: string, minutes?: number) {
  const key = `dsj_board_refresh_${props.board?.id || 'x'}_${id}`
  if (minutes !== undefined) localStorage.setItem(key, String(minutes))
  const v = Number(localStorage.getItem(key))
  return Number.isFinite(v) && v > 0 ? v : 0
}

// ---------------- 加载 ----------------
async function loadWidgetTypes() {
  if (widgetTypes.value.length) return
  if (useMock.value) {
    const { MOCK_WIDGET_TYPES } = await import('@/utils/boardMock')
    widgetTypes.value = MOCK_WIDGET_TYPES
    return
  }
  loadingTypes.value = true
  try {
    const res = await listWidgetTypes()
    widgetTypes.value = Array.isArray(res) ? res : ((res as { items?: WidgetTypeMeta[] })?.items ?? [])
  } catch {
    widgetTypes.value = []
  } finally {
    loadingTypes.value = false
  }
  if (!widgetTypes.value.length) {
    // 接口未就绪时退回内置注册表，保证「添加组件」可用
    const { MOCK_WIDGET_TYPES } = await import('@/utils/boardMock')
    widgetTypes.value = MOCK_WIDGET_TYPES
  }
}

async function loadOptions() {
  const [rs, ps, cs] = await Promise.allSettled([
    get<any>('/resources', { page: 1, page_size: 200 }, true),
    get<any>('/projects', { page: 1, page_size: 100 }, true),
    get<any>('/categories', undefined, true),
  ])
  const pick = (r: PromiseSettledResult<any>) => (r.status === 'fulfilled' ? (Array.isArray(r.value) ? r.value : r.value?.items || []) : [])
  resourceOptions.value = pick(rs).map((x: any) => ({ id: x.id, name: x.display_name || x.object_name || x.name || String(x.id) }))
  projectOptions.value = pick(ps).map((x: any) => ({ id: x.id, name: x.name || String(x.id) }))
  categoryOptions.value = pick(cs).map((x: any) => ({ id: x.id, name: x.name || String(x.id) }))
}

// ---------------- 操作 ----------------
function refreshAll() {
  refreshing.value = true
  refreshToken.value++
  emit('refresh')
  setTimeout(() => (refreshing.value = false), 600)
}

function enterEdit() {
  if (!props.canEdit) return
  editing.value = true
  loadWidgetTypes()
  loadOptions()
}

async function exitEdit() {
  editing.value = false
  if (props.board?.id) await persistLayout(true)
}

function onLayoutChanged(next: WidgetLayout[]) {
  if (!editing.value) return
  localLayouts.value = next
  scheduleSave()
}

let saveTimer: ReturnType<typeof setTimeout> | null = null
let pendingSave = false

function scheduleSave() {
  pendingSave = true
  if (saveTimer) clearTimeout(saveTimer)
  // 自动保存 debounce 2s（docs/08 §4）
  saveTimer = setTimeout(() => persistLayout(false), 2000)
}

async function persistLayout(immediate: boolean) {
  if (!props.board?.id) return
  if (immediate && saveTimer) {
    clearTimeout(saveTimer)
    saveTimer = null
  }
  if (useMock.value) {
    savedAt.value = new Date().toISOString()
    return
  }
  const payload = localLayouts.value.map((l, idx) => ({ id: l.i, layout: l, sort: idx }))
  saving.value = true
  try {
    await saveLayout(props.board.id, payload as any)
    savedAt.value = new Date().toISOString()
    pendingSave = false
    // 只更新本地 layout，避免父级 reload 打断拖拽（刷新后从服务端读回即可）
    widgets.value.forEach((w) => {
      const l = localLayouts.value.find((x) => x.i === String(w.id))
      if (l) w.layout = { ...w.layout, ...l }
    })
  } catch {
    ElMessage.error('布局保存失败，请稍后重试')
  } finally {
    saving.value = false
  }
}

function openAdd() {
  loadWidgetTypes()
  loadOptions()
  editorMode.value = 'create'
  editorInitial.value = null
  editorVisible.value = true
}

function draftToWidget(widgetType: string, title: string) {
  const meta = widgetTypes.value.find((t) => t.type === widgetType)
  const size = meta?.default_size || { w: 4, h: 6, minW: 3, minH: 3 }
  return { size }
}

async function onEditorSubmit(draft: EditorDraft) {
  const { size } = draftToWidget(draft.widget_type, draft.title)

  if (editorMode.value === 'edit' && draft.id !== undefined) {
    const w = widgetOf(String(draft.id))
    if (!w?.id) return
    if (useMock.value) {
      w.title = draft.title
      w.config = draft.config
      refreshOf(String(w.id), draft.auto_refresh)
      ElMessage.success('配置已更新（演示模式不落库）')
      return
    }
    try {
      await updateWidget(props.board!.id, w.id, { title: draft.title, config: draft.config })
      w.title = draft.title
      w.config = draft.config
      refreshOf(String(w.id), draft.auto_refresh)
      ElMessage.success('配置已保存')
      emit('changed')
    } catch {
      /* http 已 toast */
    }
    return
  }

  // 新增
  if (!props.board) return
  const slot = gridRef.value?.nextSlot?.(size.w, size.h) || { x: 0, y: 0 }
  const layout: WidgetLayout = {
    i: `w_${Date.now()}`,
    x: slot.x,
    y: slot.y,
    w: size.w,
    h: size.h,
    minW: size.minW ?? 3,
    minH: size.minH ?? 3,
  }
  if (useMock.value) {
    const w: BoardWidget = { id: layout.i, widget_type: draft.widget_type, title: draft.title, config: draft.config, layout }
    ;(props.board.widgets = props.board.widgets || []).push(w)
    refreshOf(String(layout.i), draft.auto_refresh)
    ElMessage.success('组件已添加（演示模式不落库）')
    return
  }
  try {
    const created = await createWidget(props.board.id, {
      widget_type: draft.widget_type,
      title: draft.title,
      config: draft.config,
      layout,
      sort: widgets.value.length,
    })
    ;(props.board.widgets = props.board.widgets || []).push(created || { ...draft, id: layout.i, layout } as BoardWidget)
    if (created?.id) refreshOf(String(created.id), draft.auto_refresh)
    ElMessage.success('组件已添加')
    emit('changed')
  } catch {
    ElMessage.error('添加失败，请确认后端看板接口已就绪')
  }
}

function openEdit(id: string) {
  const w = widgetOf(id)
  if (!w?.id) return
  if (!widgetTypes.value.length) loadWidgetTypes()
  editorMode.value = 'edit'
  editorInitial.value = { id: w.id, widget_type: w.widget_type, title: w.title, config: w.config, auto_refresh: refreshOf(id) }
  editorVisible.value = true
}

async function duplicate(id: string) {
  const w = widgetOf(id)
  if (!w?.id || !props.board) return
  const layout: WidgetLayout = { ...w.layout, i: `w_${Date.now()}`, y: (w.layout?.y || 0) + (w.layout?.h || 4) }
  if (useMock.value) {
    ;(props.board.widgets = props.board.widgets || []).push({ ...w, id: layout.i, title: `${w.title}（副本）`, layout })
    ElMessage.success('已复制（演示模式不落库）')
    return
  }
  try {
    const created = await createWidget(props.board.id, {
      widget_type: w.widget_type,
      title: `${w.title}（副本）`,
      config: w.config,
      layout,
      sort: widgets.value.length,
    })
    ;(props.board.widgets = props.board.widgets || []).push(created || { ...w, id: layout.i, title: `${w.title}（副本）`, layout })
    ElMessage.success('已复制')
    emit('changed')
  } catch {
    ElMessage.error('复制失败')
  }
}

async function removeWidget(id: string) {
  const w = widgetOf(id)
  if (!w?.id || !props.board) return
  await ElMessageBox.confirm(`确定删除组件「${w.title}」？`, '删除组件', {
    type: 'warning',
    confirmButtonText: '删除',
    cancelButtonText: '取消',
  }).catch(() => 'cancel')
  if (useMock.value) {
    props.board.widgets = widgets.value.filter((x) => String(x.id) !== String(w.id))
    ElMessage.success('已删除（演示模式不落库）')
    return
  }
  try {
    await deleteWidget(props.board.id, w.id)
    props.board.widgets = widgets.value.filter((x) => String(x.id) !== String(w.id))
    ElMessage.success('已删除')
    emit('changed')
    await nextTick()
    gridRef.value?.relayout?.()
  } catch {
    ElMessage.error('删除失败')
  }
}

async function createFromTemplate() {
  if (!props.board) return
  const tpl = props.templates[0]
  if (!tpl) return
  if (useMock.value) {
    ElMessage.success('已按模板创建（演示模式不落库）')
    return
  }
  try {
    const b = await createBoard({ name: tpl.name || '我的看板', board_type: 'personal', template_id: tpl.id })
    ElMessage.success('已从模板创建看板')
    emit('board-created', b.id)
  } catch {
    ElMessage.error('创建失败')
  }
}

function onDrill(payload: { filter: Record<string, any>; title?: string }) {
  if (payload.filter?.keyword) router.push({ path: '/resource/list', query: { keyword: payload.filter.keyword } })
}

// 自动保存：编辑态下布局被拖动时 debounce 保存
watch(localLayouts, () => {
  if (editing.value) scheduleSave()
}, { deep: true })

onMounted(() => {
  if (props.canEdit) loadOptions()
})

onBeforeUnmount(() => {
  if (saveTimer) clearTimeout(saveTimer)
})

defineExpose({ enterEdit, openAdd, refreshAll, persistLayout })
</script>

<style scoped lang="scss">
.board-shell {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  padding: 16px;
  background: var(--dsj-bg);
}
.board-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.bar-left {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}
.board-title {
  font-size: 20px;
  font-weight: 600;
  margin: 0;
  color: var(--dsj-text-1);
}
.board-sub {
  font-size: 12px;
  color: var(--dsj-text-3);
}
.bar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.save-hint {
  font-size: 12px;
  color: var(--dsj-text-3);
  font-variant-numeric: tabular-nums;
  &.saved {
    color: var(--dsj-success);
  }
}
.board-main {
  flex: 1;
  position: relative;
}
.board-state {
  padding: 48px 0;
  background: var(--dsj-surface);
  border-radius: var(--dsj-radius);
  box-shadow: var(--dsj-shadow);
}
.board-loading {
  display: grid;
  grid-template-columns: repeat(12, 1fr);
  gap: 12px;
  grid-auto-rows: 60px;
}
.skeleton-card {
  background: var(--dsj-surface);
  border-radius: var(--dsj-radius);
  box-shadow: var(--dsj-shadow);
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  &:nth-child(1) { grid-column: span 6; }
  &:nth-child(2) { grid-column: span 6; }
  &:nth-child(3) { grid-column: span 8; }
  &:nth-child(4) { grid-column: span 4; }
}
.sk-title {
  width: 40%;
  height: 12px;
  border-radius: 6px;
  background: #eef2f8;
}
.sk-line {
  width: 90%;
  height: 10px;
  border-radius: 5px;
  background: #f3f6fb;
  &.short {
    width: 60%;
  }
}
.edit-hint {
  position: sticky;
  bottom: 8px;
  display: flex;
  align-items: center;
  gap: 6px;
  width: fit-content;
  margin: 6px 0 0 auto;
  padding: 5px 12px;
  border-radius: 8px;
  background: rgba(47, 107, 255, 0.08);
  color: #2f4f9e;
  font-size: 12px;
  pointer-events: none;
}
.mock-bar {
  position: sticky;
  bottom: 8px;
  margin-top: 8px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  border-radius: 8px;
  background: #fffbea;
  border: 1px solid #fde68a;
  color: #92400e;
  font-size: 12px;
  width: fit-content;
  margin-left: auto;
}

/* ---------- 编辑态 ---------- */
.is-edit .board-main {
  background-image: none;
}

/* ---------- 大屏 ---------- */
.is-tv {
  padding: 0;
  min-height: 100%;
  background: #070d1a;
  color: #e2e8f0;
}
.is-tv .board-main {
  padding: 8px 10px 20px;
}
</style>
