<template>
  <div class="board-page">
    <BoardShell
      v-if="!tvMode"
      :board="board"
      :scope="scope"
      :can-edit="canEdit"
      :loading="loading"
      :page-error="pageError"
      :templates="templates"
      :mock="useMock"
      title="我的看板"
      :sub="subText"
      empty-text="个人看板还是空的：可以从系统模板创建，也可以直接添加组件"
      @refresh="reload"
      @retry="load"
      @changed="reload"
      @board-created="onBoardCreated"
      @update:mock="onMockToggle"
    >
      <template #toolbar>
        <el-dropdown v-if="boards.length > 1" trigger="click" @command="switchBoard">
          <el-button text :icon="ArrowDown">
            {{ board?.name || '选择看板' }}
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item v-for="b in boards" :key="b.id" :command="b.id">
                <span :class="{ 'text-3': b.id === board?.id }">{{ b.name }}</span>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button v-if="templates.length" text :icon="Files" @click="createFromTemplate">从模板创建</el-button>
      </template>
    </BoardShell>

    <!-- 个人看板走投屏模式时也允许（复用大板样式） -->
    <BoardShell
      v-else
      :board="board"
      :scope="scope"
      :can-edit="false"
      :loading="loading"
      :page-error="pageError"
      tv
      dark
      title="我的看板"
      @refresh="reload"
    />
  </div>
</template>

<script setup lang="ts">
/** 我的看板：GET /boards 取个人看板；无则提供「从模板创建」；布局保存 PUT /boards/{id}/layout。 */
import { ArrowDown, Files } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { createBoard, getBoard, listBoards, listTemplates } from '@/api/board'
import type { Board, BoardSummary } from '@/api/board'
import { useAuthStore } from '@/stores/auth'
import { mockBoards, MOCK_TEMPLATES } from '@/utils/boardMock'

import BoardShell from '@/components/board/BoardShell.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const board = ref<Board | null>(null)
const boards = ref<Board[]>([])
const templates = ref<Board[]>([])
const loading = ref(false)
const pageError = ref('')
const useMock = ref(route.query.mock === '1')

const tvMode = computed(() => route.query.tv === '1' || route.query.mode === 'tv')
/**
 * 能否编辑（新建看板 / 改布局 / 删看板）。
 *
 * ⚠️ 必须写**权限码** `board:create|layout|delete`；`board:personal` 是已 deprecated 的老码
 * （只存在于 `ALIASES` 里、`PERMISSION_CODE_SET` 中已没有），`has()` 只做码比对 →
 * 写老码恒为 false，非管理员永远进不了编辑态。
 */
const canEdit = computed(
  () => auth.has(['board:create', 'board:layout', 'board:delete']) || board.value?.editable === true,
)
const scope = computed(() => ({ type: 'self' as const }))
const subText = computed(() => (board.value?.updated_at ? `更新于 ${fmt(board.value.updated_at)}` : ''))

function fmt(v: string) {
  const d = new Date(v)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

async function loadTemplates() {
  if (useMock.value) {
    templates.value = MOCK_TEMPLATES.filter((t) => t.scope_type === 'self' || t.board_type === 'template')
    return
  }
  try {
    const res = await listTemplates()
    // 后端返回纯数组；兼容个别包装成 {items:[]} 的情况
    const list: BoardSummary[] = Array.isArray(res) ? res : ((res as { items?: BoardSummary[] })?.items ?? [])
    templates.value = list.filter((t: BoardSummary) => t.board_type !== 'project' && t.scope_type !== 'project' && t.scope_type !== 'all')
  } catch {
    templates.value = []
  }
}

async function load() {
  loading.value = true
  pageError.value = ''
  await loadTemplates()

  if (useMock.value) {
    const mbs = mockBoards().filter((b) => b.board_type === 'personal')
    boards.value = mbs
    board.value = mbs[0] || null
    loading.value = false
    return
  }

  try {
    const res = await listBoards({ board_type: 'personal' })
    // 后端返回纯数组；兼容包装成 {items:[]} 的情况
    const raw: BoardSummary[] = Array.isArray(res) ? res : ((res as { items?: BoardSummary[] })?.items ?? [])
    const list = raw.filter((b: BoardSummary) => b.board_type !== 'template')
    boards.value = list
    if (!list.length) {
      board.value = null
    } else {
      const target = list.find((b) => b.is_default) || list[0]
      const detail = await getBoard(target.id)
      board.value = { ...target, ...detail, widgets: detail?.widgets || target.widgets || [] }
    }
  } catch {
    pageError.value = '看板加载失败，请稍后重试'
    board.value = null
  } finally {
    loading.value = false
  }
}

let lastReload = 0
function reload() {
  // 组件自身的刷新由 WidgetCard 负责；这里只在节流后重拉看板结构，避免编辑后频繁请求
  const now = Date.now()
  if (loading.value || now - lastReload < 1500) return
  lastReload = now
  load()
}

async function switchBoard(id: number) {
  const target = boards.value.find((b) => b.id === id)
  if (!target) return
  loading.value = true
  try {
    const detail = await getBoard(id)
    board.value = { ...target, ...detail, widgets: detail?.widgets || [] }
  } catch {
    ElMessage.error('看板加载失败')
  } finally {
    loading.value = false
  }
}

async function onBoardCreated(id: number) {
  await load()
  await switchBoard(id)
}

async function createFromTemplate() {
  const tpl =
    templates.value.find((t) => t.is_default) ||
    templates.value.find((t) => t.board_type === 'template' && t.scope_type === 'self') ||
    templates.value[0]
  if (!tpl) {
    ElMessage.info('暂无可用的看板模板')
    return
  }
  if (useMock.value) {
    const b: Board = { ...JSON.parse(JSON.stringify(tpl)), id: Date.now(), name: tpl.name.replace('模板', '') || '我的看板', board_type: 'personal', scope_type: 'self' }
    boards.value = [b]
    board.value = b
    ElMessage.success('已从模板创建（演示模式）')
    return
  }
  try {
    const created = await createBoard({ name: '我的看板', board_type: 'personal', template_id: tpl.id, scope_type: 'self' })
    ElMessage.success(`已按模板「${tpl.name}」创建看板`)
    boards.value = [created, ...boards.value]
    await switchBoard(created.id)
  } catch {
    ElMessage.error('创建失败，请确认后端看板接口已就绪')
  }
}

function onMockToggle(v: boolean) {
  useMock.value = v
  const q = { ...route.query }
  if (v) q.mock = '1'
  else delete q.mock
  router.replace({ query: q })
  load()
}

onMounted(load)

defineExpose({ reload })
</script>

<style scoped>
.board-page {
  min-height: 100%;
}
</style>
