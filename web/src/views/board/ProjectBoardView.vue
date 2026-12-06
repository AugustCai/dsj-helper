<template>
  <div class="project-board-page">
    <!-- 专项选择条 -->
    <div class="pb-toolbar">
      <div class="pb-left">
        <h1 class="pb-title">专项看板</h1>
        <el-select
          v-model="projectId"
          class="project-select"
          filterable
          placeholder="选择专项"
          :loading="loadingProjects"
          @change="onProjectChange"
        >
          <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id">
            <div class="proj-option">
              <span>{{ p.name }}</span>
              <span v-if="p.status && p.status !== 'active'" class="proj-status">已归档</span>
            </div>
          </el-option>
        </el-select>
        <span v-if="project" class="pb-meta">
          <span v-if="project.owner_name">负责人 {{ project.owner_name }}</span>
          <span v-if="project.resource_count !== undefined">纳管 {{ project.resource_count }} 个资源</span>
          <span v-if="project.start_at">{{ fmtDay(project.start_at) }} — {{ fmtDay(project.end_at) }}</span>
        </span>
      </div>
      <div class="pb-right">
        <el-button text :icon="Refresh" @click="reload">刷新</el-button>
      </div>
    </div>

    <!-- 无专项 -->
    <div v-if="!loadingProjects && !projects.length" class="pb-state">
      <el-empty :image-size="96" description="还没有可访问的专项">
        <el-button type="primary" plain @click="router.push('/project')">去专项管理</el-button>
      </el-empty>
    </div>

    <!-- 专项已选（或演示） -->
    <template v-else>
      <BoardShell
        v-if="projectId || useMock"
        :board="board"
        :scope="scope"
        :can-edit="canEdit"
        :loading="loadingBoard"
        :page-error="pageError"
        :templates="templates"
        :mock="useMock"
        :key="`${projectId}-${useMock}`"
        :title="board?.name || '专项看板'"
        :sub="boardSub"
        empty-text="该专项还没有看板。可以从模板创建，或直接添加组件。"
        @refresh="reload"
        @retry="loadBoard"
        @changed="reload"
        @board-created="onBoardCreated"
        @update:mock="onMockToggle"
      >
        <template #toolbar>
          <el-button v-if="!board && !loadingBoard && canEdit" text :icon="Files" @click="createForProject">
            为该专项创建看板
          </el-button>
        </template>
      </BoardShell>
      <div v-else class="pb-state">
        <el-empty :image-size="72" description="请选择要查看的专项" />
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * 专项看板：GET /projects 选专项 → GET /boards?board_type=project&scope_id=xx 取看板 → 组件查询带 scope.project。
 * 专项负责人可编辑（后端校验），非负责人只读。
 */
import { Files, Refresh } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { createBoard, getBoard, listBoards, listTemplates } from '@/api/board'
import type { Board, BoardSummary } from '@/api/board'
import { get } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import { mockBoards, MOCK_TEMPLATES } from '@/utils/boardMock'

import BoardShell from '@/components/board/BoardShell.vue'

interface Project {
  id: number
  name: string
  owner_id?: number
  owner_name?: string
  status?: string
  resource_count?: number
  start_at?: string | null
  end_at?: string | null
}

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const projects = ref<Project[]>([])
const projectId = ref<number | null>(null)
const loadingProjects = ref(false)
const loadingBoard = ref(false)
const board = ref<Board | null>(null)
const templates = ref<Board[]>([])
const pageError = ref('')
const useMock = ref(route.query.mock === '1')

const project = computed(() => projects.value.find((p) => p.id === projectId.value) || null)
const scope = computed(() => (projectId.value ? { type: 'project' as const, id: projectId.value } : { type: 'self' as const }))

const canEdit = computed(() => {
  if (board.value?.editable !== undefined) return board.value.editable
  if (auth.isAdmin) return true
  return project.value?.owner_id === auth.user?.id
})

const boardSub = computed(() => {
  if (!project.value) return ''
  const parts: string[] = []
  if (project.value.owner_name) parts.push(`负责人 ${project.value.owner_name}`)
  if (project.value.resource_count !== undefined) parts.push(`纳管 ${project.value.resource_count} 个资源`)
  return parts.join(' · ')
})

function fmtDay(v?: string | null) {
  if (!v) return '-'
  return String(v).slice(0, 10)
}

function pickMockProject() {
  const { ...b } = mockBoards(projectId.value)
  return b.find((x) => x.board_type === 'project') || null
}

async function loadProjects() {
  loadingProjects.value = true
  if (useMock.value) {
    projects.value = [
      { id: 1, name: '双十一数据保障', owner_name: '张三', status: 'active', resource_count: 48 },
      { id: 2, name: '春节大促数据保障', owner_name: '李四', status: 'active', resource_count: 31 },
      { id: 3, name: '2026 年账期结算', owner_name: '王五', status: 'archived', resource_count: 12 },
    ]
    loadingProjects.value = false
    if (!projectId.value) projectId.value = mockProjectIdFromQuery() ?? projects.value[0].id
    return
  }
  try {
    const res = await get<any>('/projects', { page: 1, page_size: 100 })
    const list: Project[] = Array.isArray(res) ? res : res?.items || []
    projects.value = list
    if (!projectId.value) {
      const fromQuery = mockProjectIdFromQuery()
      projectId.value = fromQuery ?? list[0]?.id ?? null
    }
  } catch {
    projects.value = []
    pageError.value = '专项列表加载失败'
  } finally {
    loadingProjects.value = false
  }
}

function mockProjectIdFromQuery(): number | null {
  const q = Number(route.query.project_id || route.query.pid)
  return Number.isFinite(q) && q > 0 ? q : null
}

async function loadTemplates() {
  if (useMock.value) {
    templates.value = MOCK_TEMPLATES.filter((t) => t.scope_type === 'project' || /专项/.test(t.name))
    return
  }
  try {
    const res = await listTemplates()
    const list = Array.isArray(res) ? res : (res as any)?.items || []
    templates.value = list.filter((t: Board) => t.scope_type === 'project' || /专项/.test(t.name || ''))
  } catch {
    templates.value = []
  }
}

async function loadBoard() {
  if (!projectId.value) return
  loadingBoard.value = true
  pageError.value = ''
  if (useMock.value) {
    board.value = pickMockProject()
    loadingBoard.value = false
    return
  }
  try {
    const res = await listBoards({ board_type: 'project', scope_id: projectId.value })
    // 后端返回纯数组；兼容包装成 {items:[]} 的情况
    const raw: BoardSummary[] = Array.isArray(res) ? res : ((res as { items?: BoardSummary[] })?.items ?? [])
    const list = raw.filter(
      (b: BoardSummary) =>
        b.board_type !== 'template' && (!b.scope_id || Number(b.scope_id) === Number(projectId.value)),
    )
    if (!list.length) {
      board.value = null
    } else {
      const target = list.find((b: BoardSummary) => b.is_default) || list[0]
      const detail = await getBoard(target.id)
      board.value = { ...target, ...detail, widgets: detail?.widgets || target.widgets || [] }
    }
  } catch {
    board.value = null
    pageError.value = '专项看板加载失败，接口可能尚未就绪'
  } finally {
    loadingBoard.value = false
  }
}

function onProjectChange(id: number) {
  router.replace({ query: { ...route.query, project_id: String(id) } })
  loadBoard()
}

async function onBoardCreated() {
  await loadBoard()
}

async function createForProject() {
  if (!projectId.value) return
  const tpl = templates.value[0]
  if (useMock.value) {
    board.value = pickMockProject()
    ElMessage.success('已为该专项创建看板（演示模式）')
    return
  }
  try {
    const created = await createBoard({
      name: `${project.value?.name || '专项'}看板`,
      board_type: 'project',
      scope_type: 'project',
      scope_id: projectId.value,
      template_id: tpl?.id,
    })
    ElMessage.success('已为该专项创建看板')
    await loadBoard()
    if (created?.id && !board.value) board.value = created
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
  loadProjects().then(() => {
    if (useMock.value) board.value = pickMockProject()
    else loadBoard()
  })
}

function reload() {
  loadBoard()
}

watch(
  () => route.query.project_id,
  (v) => {
    const n = Number(v)
    if (Number.isFinite(n) && n > 0 && n !== projectId.value) {
      projectId.value = n
      loadBoard()
    }
  },
)

onMounted(async () => {
  await Promise.all([loadProjects(), loadTemplates()])
  await loadBoard()
})
</script>

<style scoped lang="scss">
.project-board-page {
  min-height: 100%;
}
.pb-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 14px 16px 0;
}
.pb-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  min-width: 0;
}
.pb-title {
  font-size: 20px;
  font-weight: 600;
  margin: 0;
  color: var(--dsj-text-1);
}
.project-select {
  width: 240px;
}
.pb-meta {
  display: flex;
  gap: 14px;
  font-size: 12px;
  color: var(--dsj-text-3);
  flex-wrap: wrap;
}
.proj-option {
  display: flex;
  justify-content: space-between;
  gap: 12px;
}
.proj-status {
  font-size: 11px;
  color: var(--dsj-text-3);
}
.pb-state {
  padding: 48px 16px;
}
</style>
