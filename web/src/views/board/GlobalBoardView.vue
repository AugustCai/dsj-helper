<template>
  <!--
    全体大板：深色主题、字号放大、无小按钮、自动刷新 30s。
    ?tv=1 / ?mode=tv 时为投屏大屏模式：隐藏侧边栏与顶栏、全屏深色背景（自带覆盖层，不改布局骨架）。
  -->
  <div class="global-board" :class="{ 'tv-mode': tvMode, 'dark-theme': true }">
    <!-- 大屏顶部标题条 -->
    <div class="gb-head">
      <div class="gb-title-wrap">
        <h1 class="gb-title">{{ board?.name || '全体数据大板' }}</h1>
        <span class="gb-sub">
          <template v-if="summary">
            资源 {{ summary.total }}　异常 {{ summary.alert }}　未闭环预警 {{ summary.open_alerts }}
          </template>
          <template v-else>全量数据资源运行态势</template>
        </span>
      </div>
      <div class="gb-right">
        <span class="gb-clock">{{ clock }}</span>
        <span class="gb-refresh">
          <i class="pulse" />
          每 {{ refreshSec }} 秒刷新
        </span>
        <el-button v-if="!tvMode" text class="gb-tv-btn" :icon="FullScreen" @click="enterTv">大屏模式</el-button>
        <el-button v-else text class="gb-tv-btn" :icon="Close" @click="exitTv">退出大屏</el-button>
        <template v-if="canEdit && !tvMode">
          <el-button v-if="!editing" text :icon="Setting" @click="enterEdit">编辑布局</el-button>
          <template v-else>
            <el-button text :icon="Plus" @click="openAdd">添加组件</el-button>
            <el-button text type="primary" :icon="Check" @click="exitEdit">完成</el-button>
          </template>
        </template>
      </div>
    </div>

    <!-- 主体 -->
    <div class="gb-main">
      <div v-if="loading && !widgets.length" class="gb-loading">
        <div v-for="i in 6" :key="i" class="gb-sk" />
      </div>

      <div v-else-if="pageError && !widgets.length" class="gb-state">
        <span>加载失败，点击重试</span>
        <el-button text type="primary" @click="loadBoard">重新加载</el-button>
      </div>

      <div v-else-if="!widgets.length" class="gb-state">
        <span>大板还没有组件</span>
        <el-button v-if="canEdit" text type="primary" @click="openAdd">添加组件</el-button>
      </div>

      <GridBoard
        v-else
        ref="gridRef"
        :model-value="localLayouts"
        :editing="editing"
        :row-height="tvMode ? 56 : 48"
        @layout-changed="onLayoutChanged"
        @update:model-value="(v) => (localLayouts = v)"
      >
        <template #item="{ item }">
          <WidgetCard
            :widget="widgetOf(item.i)"
            :editable="canEdit && editing"
            :tv="!editing"
            :dark="true"
            :mock="useMock"
            :scope="scope"
            :auto-refresh="refreshSec / 60"
            @config="openEdit(item.i)"
            @duplicate="duplicate(item.i)"
            @delete="removeWidget(item.i)"
            @drill="onDrill"
          />
        </template>
      </GridBoard>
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
import { Check, Close, FullScreen, Plus, Setting } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import {
  createWidget,
  deleteWidget,
  getBoard,
  listBoards,
  listTemplates,
  listWidgetTypes,
  saveLayout,
  updateWidget,
} from '@/api/board'
import type { Board, BoardSummary, BoardWidget, WidgetLayout, WidgetTypeMeta } from '@/api/board'
import { get } from '@/api/http'
import { useAuthStore } from '@/stores/auth'

import AddWidgetDialog, { type EditorDraft } from '@/components/board/AddWidgetDialog.vue'
import GridBoard from '@/components/board/GridBoard.vue'
import WidgetCard from '@/components/board/WidgetCard.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const REFRESH_SEC = 30
const refreshSec = REFRESH_SEC

const board = ref<Board | null>(null)
const loading = ref(false)
const pageError = ref('')
const useMock = ref(route.query.mock === '1')

const widgetTypes = ref<WidgetTypeMeta[]>([])
const loadingTypes = ref(false)
const editorVisible = ref(false)
const editorMode = ref<'create' | 'edit'>('create')
const editorInitial = ref<Partial<EditorDraft> | null>(null)
const resourceOptions = ref<Array<{ id: number | string; name: string }>>([])
const projectOptions = ref<Array<{ id: number | string; name: string }>>([])
const categoryOptions = ref<Array<{ id: number | string; name: string }>>([])
const gridRef = ref<InstanceType<typeof GridBoard>>()

const editing = ref(false)
const summary = ref<{ total: number; alert: number; open_alerts: number } | null>(null)

/**
 * 能否编辑全体大板。
 *
 * ⚠️ 权限码是 `board:global_edit`（下划线）。`board:global:edit` 是已 deprecated 的老码、
 * 不在 `PERMISSION_CODE_SET` 里（老库授权行有，但新授权存的是 `board:global_edit`），
 * 写老码会让"勾了编辑全体大板"的角色永远进不了编辑态。与后端 `dashboard/service.py` 同口径。
 */
const canEdit = computed(() => auth.has('board:global_edit'))
const tvMode = computed(() => route.query.tv === '1' || route.query.mode === 'tv')
const scope = computed(() => ({ type: 'all' as const }))

const widgets = computed<BoardWidget[]>(() => board.value?.widgets || [])
const localLayouts = ref<WidgetLayout[]>([])

watch(
  () => widgets.value.map((w) => JSON.stringify(w.layout)).join('|'),
  () => (localLayouts.value = widgets.value.map((w) => ({ ...w.layout, i: String(w.id) }))),
  { immediate: true },
)

function widgetOf(id: string) {
  return widgets.value.find((w) => String(w.id) === id) || ({} as BoardWidget)
}

// ---------------- 时钟（大屏视觉） ----------------
const clock = ref('')
let clockTimer: ReturnType<typeof setInterval> | null = null
let refreshTimer: ReturnType<typeof setInterval> | null = null

function tickClock() {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  clock.value = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

// ---------------- 全屏背景：大屏模式覆盖层（不改布局骨架） ----------------
function applyTvChrome(on: boolean) {
  const el = document.documentElement
  el.classList.toggle('dsj-tv-fullscreen', on)
}

function enterTv() {
  router.replace({ query: { ...route.query, tv: '1' } })
}

function exitTv() {
  const q = { ...route.query }
  delete q.tv
  delete q.mode
  router.replace({ query: q })
}

watch(tvMode, (v) => applyTvChrome(v), { immediate: true })

// ---------------- 加载 ----------------
async function loadBoard() {
  loading.value = true
  pageError.value = ''
  if (useMock.value) {
    const { mockBoards } = await import('@/utils/boardMock')
    board.value = mockBoards().find((b) => b.board_type === 'global') || null
    loading.value = false
    return
  }
  try {
    const lists = await listBoards({ board_type: 'global' })
    const items: BoardSummary[] = Array.isArray(lists) ? lists : ((lists as { items?: BoardSummary[] })?.items ?? [])
    if (!items.length) {
      // 无全局看板：尝试从模板创建
      const tpls = await listTemplates().catch(() => [] as Board[])
      const tplList = Array.isArray(tpls) ? tpls : (tpls as any)?.items || []
      const globalTpl = tplList.find((t: Board) => t.board_type === 'template' && (t.scope_type === 'all' || /全体|大板/.test(t.name)))
      if (globalTpl && canEdit.value) {
        const { createBoard } = await import('@/api/board')
        board.value = await createBoard({ name: '全体数据大板', board_type: 'global', template_id: globalTpl.id, scope_type: 'all' })
      } else {
        board.value = null
      }
    } else {
      const first = items.find((b: Board) => b.is_default) || items[0]
      const detail = await getBoard(first.id)
      board.value = { ...first, ...detail, widgets: detail?.widgets || first.widgets || [] }
    }
  } catch {
    pageError.value = '加载失败，点击重试'
  } finally {
    loading.value = false
  }
  loadSummary()
}

async function loadSummary() {
  if (!useMock.value) {
    try {
      const res = await get<any>('/resources', { page: 1, page_size: 1 }, true)
      if (res && typeof res.total === 'number') {
        summary.value = { total: res.total, alert: res.alert_count ?? res.total_alert ?? 0, open_alerts: res.open_alert_count ?? 0 }
      }
    } catch {
      summary.value = null
    }
  }
}

async function loadWidgetTypes() {
  if (widgetTypes.value.length) return
  loadingTypes.value = true
  try {
    const res = useMock.value ? null : await listWidgetTypes()
    if (res) widgetTypes.value = Array.isArray(res) ? res : ((res as { items?: WidgetTypeMeta[] })?.items ?? [])
  } catch {
    widgetTypes.value = []
  } finally {
    loadingTypes.value = false
  }
  if (!widgetTypes.value.length) {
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
  resourceOptions.value = pick(rs).map((x: any) => ({ id: x.id, name: x.display_name || x.object_name || String(x.id) }))
  projectOptions.value = pick(ps).map((x: any) => ({ id: x.id, name: x.name || String(x.id) }))
  categoryOptions.value = pick(cs).map((x: any) => ({ id: x.id, name: x.name || String(x.id) }))
}

// ---------------- 编辑 ----------------
function enterEdit() {
  editing.value = true
  loadWidgetTypes()
  loadOptions()
}
async function exitEdit() {
  editing.value = false
  await persistLayout(true)
}

let saveTimer: ReturnType<typeof setTimeout> | null = null
function onLayoutChanged() {
  if (!editing.value) return
  if (saveTimer) clearTimeout(saveTimer)
  saveTimer = setTimeout(() => persistLayout(false), 2000)
}

async function persistLayout(immediate: boolean) {
  if (!board.value?.id) return
  if (immediate && saveTimer) clearTimeout(saveTimer)
  if (useMock.value) return
  try {
    await saveLayout(
      board.value.id,
      localLayouts.value.map((l, idx) => ({ id: l.i, layout: l, sort: idx })) as any,
    )
  } catch {
    ElMessage.error('布局保存失败')
  }
}

function openAdd() {
  loadWidgetTypes()
  loadOptions()
  editorMode.value = 'create'
  editorInitial.value = null
  editorVisible.value = true
}

function openEdit(id: string) {
  const w = widgetOf(id)
  if (!w?.id) return
  editorMode.value = 'edit'
  editorInitial.value = { id: w.id, widget_type: w.widget_type, title: w.title, config: w.config }
  editorVisible.value = true
}

async function onEditorSubmit(draft: EditorDraft) {
  if (!board.value) return
  const meta = widgetTypes.value.find((t) => t.type === draft.widget_type)
  const size = meta?.default_size || { w: 6, h: 6, minW: 4, minH: 4 }
  if (editorMode.value === 'edit' && draft.id !== undefined) {
    const w = widgetOf(String(draft.id))
    if (useMock.value) {
      Object.assign(w, { title: draft.title, config: draft.config })
      return
    }
    try {
      if (w.id === undefined || w.id === null) throw new Error('组件缺少 id，无法保存')
      await updateWidget(board.value.id, w.id, { title: draft.title, config: draft.config })
      Object.assign(w, { title: draft.title, config: draft.config })
      ElMessage.success('已保存')
    } catch {
      /* toasted */
    }
    return
  }
  const slot = gridRef.value?.nextSlot?.(size.w, size.h) || { x: 0, y: 0 }
  const layout: WidgetLayout = { i: `w_${Date.now()}`, x: slot.x, y: slot.y, w: size.w, h: size.h, minW: size.minW, minH: size.minH }
  if (useMock.value) {
    board.value.widgets = [...widgets.value, { id: layout.i, ...draft, layout } as BoardWidget]
    return
  }
  try {
    const created = await createWidget(board.value.id, { widget_type: draft.widget_type, title: draft.title, config: draft.config, layout })
    board.value.widgets = [...widgets.value, created]
    ElMessage.success('已添加')
  } catch {
    ElMessage.error('添加失败')
  }
}

async function duplicate(id: string) {
  const w = widgetOf(id)
  if (!w?.id || !board.value) return
  const layout = { ...w.layout, i: `w_${Date.now()}`, y: (w.layout?.y || 0) + (w.layout?.h || 4) }
  if (useMock.value) {
    board.value.widgets = [...widgets.value, { ...w, id: layout.i, title: `${w.title}（副本）`, layout }]
    return
  }
  try {
    const created = await createWidget(board.value.id, { widget_type: w.widget_type, title: `${w.title}（副本）`, config: w.config, layout })
    board.value.widgets = [...widgets.value, created]
  } catch {
    ElMessage.error('复制失败')
  }
}

async function removeWidget(id: string) {
  const w = widgetOf(id)
  if (!w?.id || !board.value) return
  await ElMessageBox.confirm(`确定删除「${w.title}」？`, '删除组件', { type: 'warning' }).catch(() => 'cancel')
  if (useMock.value) {
    board.value.widgets = widgets.value.filter((x) => String(x.id) !== id)
    return
  }
  try {
    await deleteWidget(board.value.id, w.id)
    board.value.widgets = widgets.value.filter((x) => String(x.id) !== id)
    gridRef.value?.relayout?.()
  } catch {
    ElMessage.error('删除失败')
  }
}

function onDrill(p: { filter: Record<string, any> }) {
  if (p.filter?.keyword) router.push({ path: '/resource/list', query: { keyword: p.filter.keyword } })
}

onMounted(async () => {
  await loadBoard()
  tickClock()
  clockTimer = setInterval(tickClock, 1000)
  // 大屏 30s 自动刷新：直接触发组件重查（页面级也重拉一次概览）
  refreshTimer = setInterval(() => {
    if (route.name === 'board-global') loadSummary()
  }, REFRESH_SEC * 1000)
})

onBeforeUnmount(() => {
  if (clockTimer) clearInterval(clockTimer)
  if (refreshTimer) clearInterval(refreshTimer)
  if (saveTimer) clearTimeout(saveTimer)
  document.documentElement.classList.remove('dsj-tv-fullscreen')
})
</script>

<style scoped lang="scss">
.global-board {
  --dsj-surface: #0e1729;
  --dsj-bg: #070d1a;
  --dsj-border: rgba(148, 163, 184, 0.14);
  --dsj-text-1: #f1f5f9;
  --dsj-text-2: #cbd5e1;
  --dsj-text-3: #7c8ba1;
  --dsj-shadow: none;
  position: relative;
  min-height: 100%;
  padding: 16px 18px 28px;
  background: radial-gradient(1200px 600px at 15% -10%, rgba(47, 107, 255, 0.18), transparent 60%), #070d1a;
  color: var(--dsj-text-2);
}

.gb-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  padding-bottom: 14px;
  margin-bottom: 10px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.12);
}
.gb-title {
  margin: 0;
  font-size: 26px;
  font-weight: 600;
  letter-spacing: 0.02em;
  color: #f8fafc;
  line-height: 1.2;
}
.gb-sub {
  font-size: 14px;
  color: #8ea0b8;
  letter-spacing: 0.04em;
}
.gb-title-wrap {
  display: flex;
  align-items: baseline;
  gap: 14px;
  flex-wrap: wrap;
  min-width: 0;
}
.gb-right {
  display: flex;
  align-items: center;
  gap: 18px;
  font-size: 14px;
  color: #8ea0b8;
}
.gb-clock {
  font-variant-numeric: tabular-nums;
  font-size: 16px;
  letter-spacing: 0.06em;
  color: #cbd5e1;
}
.gb-refresh {
  display: inline-flex;
  align-items: center;
  gap: 7px;
}
.pulse {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #22c55e;
  box-shadow: 0 0 0 0 rgba(34, 197, 94, 0.7);
  animation: pulse 2s infinite;
}
@keyframes pulse {
  70% { box-shadow: 0 0 0 8px rgba(34, 197, 94, 0); }
  100% { box-shadow: 0 0 0 0 rgba(34, 197, 94, 0); }
}
.gb-tv-btn {
  color: #8ea0b8;
  font-size: 14px;
  &:hover {
    color: #fff;
    background: rgba(148, 163, 184, 0.12);
  }
}
.gb-main {
  position: relative;
}
.gb-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  min-height: 320px;
  font-size: 16px;
  color: #7c8ba1;
}
.gb-loading {
  display: grid;
  grid-template-columns: repeat(6, 1fr);
  gap: 12px;
  min-height: 420px;
}
.gb-sk {
  background: linear-gradient(90deg, #0e1729 25%, #14203a 37%, #0e1729 63%);
  background-size: 400% 100%;
  animation: sk 1.4s ease infinite;
  border-radius: 8px;
  &:nth-child(1) { grid-column: span 6; height: 110px; }
  &:nth-child(2) { grid-column: span 3; height: 240px; }
  &:nth-child(3) { grid-column: span 3; height: 240px; }
  &:nth-child(4) { grid-column: span 2; height: 180px; }
  &:nth-child(5) { grid-column: span 2; height: 180px; }
  &:nth-child(6) { grid-column: span 2; height: 180px; }
}
@keyframes sk {
  0% { background-position: 100% 50%; }
  100% { background-position: 0 50%; }
}

/* 大屏模式：全屏覆盖 */
.tv-mode {
  position: fixed;
  inset: 0;
  z-index: 2000;
  overflow: auto;
  padding: 20px 26px 32px;
  min-height: 100vh;
}
.tv-mode .gb-title { font-size: 34px; }
.tv-mode .gb-sub { font-size: 17px; }
.tv-mode .gb-clock { font-size: 20px; }
.tv-mode .gb-right { font-size: 16px; }
.tv-mode :deep(.dsj-grid-item__inner) { border-radius: 10px; }
</style>

<style>
/* 大屏模式时隐藏侧边栏/顶栏（只加根节点 class，不改布局骨架） */
html.dsj-tv-fullscreen .sidebar,
html.dsj-tv-fullscreen .header {
  display: none !important;
}
html.dsj-tv-fullscreen .content {
  overflow: hidden;
}
</style>
