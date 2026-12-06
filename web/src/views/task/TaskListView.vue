<template>
  <PageContainer :title="isMine ? '我的任务' : '全部任务'" :sub="isMine ? '我负责或参与的任务' : '全部任务（组长/管理员视角，可按人分组）'">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-button :icon="Picture" v-has-perm="'task:create'" @click="imageVisible = true">从图片创建</el-button>
      <el-button type="primary" :icon="Plus" v-has-perm="'task:create'" @click="openCreate">新建任务</el-button>
    </template>

    <div class="toolbar">
      <el-select v-model="statusList" multiple collapse-tags clearable placeholder="状态（可多选）" style="width: 220px" @change="reload">
        <el-option v-for="s in TASK_STATUS" :key="s.value" :label="s.label" :value="s.value" />
      </el-select>
      <el-select v-model="query.priority" placeholder="优先级" clearable style="width: 150px" @change="reload">
        <el-option v-for="s in SEVERITY_OPTIONS" :key="s.value" :label="s.label" :value="s.value">
          <div class="opt-row">
            <span>{{ s.label }}</span>
            <span class="opt-help">{{ s.help }}</span>
          </div>
        </el-option>
      </el-select>
      <el-input
        v-model="query.keyword"
        placeholder="标题 / 单号 / 资源"
        clearable
        :prefix-icon="Search"
        style="width: 240px"
        @keyup.enter="reload"
        @clear="reload"
      />
      <el-select
        v-model="query.owner_id"
        placeholder="负责人"
        clearable
        filterable
        remote
        :remote-method="searchUsers"
        :loading="userLoading"
        style="width: 160px"
        @change="reload"
      >
        <el-option v-for="u in userOptions" :key="u.id" :label="u.display_name" :value="u.id" />
      </el-select>
      <el-checkbox v-if="isMine" v-model="mineOnly" @change="reload">仅我负责</el-checkbox>
      <el-button :icon="Search" @click="reload">查询</el-button>
      <div class="spacer" />
      <el-radio-group v-model="viewMode" size="small" @change="onViewChange">
        <el-radio-button value="list"><el-icon style="margin-right: 4px"><List /></el-icon>列表</el-radio-button>
        <el-radio-button value="group"><el-icon style="margin-right: 4px"><User /></el-icon>按人分组</el-radio-button>
      </el-radio-group>
    </div>

    <!-- 骨架屏 -->
    <div v-if="firstLoading" class="card"><el-skeleton :rows="10" animated /></div>

    <!-- 列表视图 -->
    <div v-else-if="viewMode === 'list'" class="card" style="padding: 0">
      <el-table :data="rows" size="default" :row-class-name="rowClass" @row-click="goDetail">
        <el-table-column label="单号" width="160">
          <template #default="{ row }"><span class="mono text-2">{{ row.task_no }}</span></template>
        </el-table-column>
        <el-table-column label="标题" min-width="280" show-overflow-tooltip>
          <template #default="{ row }">
            <el-icon v-if="row.ai_generated" class="ai-flag" title="AI 生成初稿"><MagicStick /></el-icon>
            <span>{{ row.title }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="110">
          <template #default="{ row }"><TaskStatusTag :value="row.status" /></template>
        </el-table-column>
        <el-table-column label="优先级" width="80" align="center">
          <template #default="{ row }"><SeverityTag :value="row.priority" /></template>
        </el-table-column>
        <el-table-column label="负责人" width="110">
          <template #default="{ row }">
            <span class="who"><UserAvatar :name="row.owner_name" :size="20" /><span class="ellipsis">{{ row.owner_name || '未分配' }}</span></span>
          </template>
        </el-table-column>
        <el-table-column label="协作者" width="110">
          <template #default="{ row }">
            <div v-if="row.members?.length" class="avatars">
              <UserAvatar v-for="m in row.members.slice(0, 3)" :key="m.id || m.user_id" :name="m.name || m.display_name" :size="20" />
              <span v-if="row.members.length > 3" class="text-3 more">+{{ row.members.length - 3 }}</span>
            </div>
            <span v-else class="text-3">—</span>
          </template>
        </el-table-column>
        <el-table-column label="关联资源" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.resource_name" class="mono">↳ {{ row.resource_name }}</span>
            <span v-else class="text-3">—</span>
          </template>
        </el-table-column>
        <el-table-column label="截止" width="130">
          <template #default="{ row }">
            <span :class="{ 'text-danger': overdue(row) }">{{ fmtTime(row.due_at, 'MM-DD HH:mm') }}</span>
          </template>
        </el-table-column>
        <el-table-column label="更新时间" width="120">
          <template #default="{ row }"><RelativeTime :value="row.updated_at" /></template>
        </el-table-column>
        <template #empty>
          <EmptyState description="还没有任务">
            <el-button v-has-perm="'task:create'" :icon="Picture" @click="imageVisible = true">从图片创建</el-button>
            <el-button type="primary" v-has-perm="'task:create'" @click="openCreate">新建任务</el-button>
          </EmptyState>
        </template>
      </el-table>
      <div class="pager">
        <el-pagination
          v-model:current-page="query.page"
          v-model:page-size="query.page_size"
          :total="total"
          :page-sizes="[20, 50, 100]"
          layout="total, sizes, prev, pager, next, jumper"
          background
          @current-change="load"
          @size-change="reload"
        />
      </div>
    </div>

    <!-- 按人分组视图（组长视角） -->
    <div v-else class="group-view">
      <div class="toolbar" style="margin-bottom: 12px">
        <el-radio-group v-model="groupFilter" size="small">
          <el-radio-button value="all">全部</el-radio-button>
          <el-radio-button value="active">只看有进行中</el-radio-button>
          <el-radio-button value="overdue">只看有超期</el-radio-button>
        </el-radio-group>
        <el-switch v-model="collapseAll" active-text="全部折叠" @change="onCollapseAll" />
        <div class="spacer" />
        <span class="text-3">共 {{ grouped.length }} 人 · {{ rows.length }} 个任务</span>
      </div>

      <EmptyState v-if="!grouped.length" description="暂无任务" />
      <div v-for="g in grouped" :key="g.key" class="card person-card">
        <div class="person-head" @click="toggleGroup(g.key)">
          <el-icon class="caret" :class="{ open: !g.collapsed }"><ArrowRight v-if="g.collapsed" /><ArrowDown v-else /></el-icon>
          <UserAvatar :name="g.name" :size="30" />
          <div class="pn">
            <div class="name">{{ g.name }}</div>
            <div class="text-3 sub">{{ g.org || `共 ${g.items.length} 个任务` }}</div>
          </div>
          <div class="pstats">
            <div class="ps"><span class="k">进行中</span><span class="v num text-primary">{{ g.active }}</span></div>
            <div class="ps"><span class="k">超期</span><span class="v num" :class="{ 'text-danger': g.overdue > 0 }">{{ g.overdue }}</span></div>
            <div class="ps"><span class="k">近期完成</span><span class="v num text-success">{{ g.done }}</span></div>
          </div>
          <div class="load">
            <el-tooltip :content="`负载：进行中 ${g.active} 个（≥5 视为偏高）`">
              <div class="load-bar"><div class="load-fill" :style="{ width: g.loadPct + '%', background: g.loadColor }" /></div>
            </el-tooltip>
          </div>
        </div>

        <el-collapse-transition>
          <div v-show="!g.collapsed" class="person-body">
            <el-table :data="g.items" size="small" @row-click="goDetail">
              <el-table-column label="单号" width="150">
                <template #default="{ row }"><span class="mono text-3">{{ row.task_no }}</span></template>
              </el-table-column>
              <el-table-column label="标题" min-width="240" show-overflow-tooltip>
                <template #default="{ row }">{{ row.title }}</template>
              </el-table-column>
              <el-table-column label="状态" width="100">
                <template #default="{ row }"><TaskStatusTag :value="row.status" /></template>
              </el-table-column>
              <el-table-column label="优先级" width="70" align="center">
                <template #default="{ row }"><SeverityTag :value="row.priority" /></template>
              </el-table-column>
              <el-table-column label="截止" width="140">
                <template #default="{ row }">
                  <span :class="{ 'text-danger': overdue(row) }">
                    {{ fmtTime(row.due_at, 'MM-DD HH:mm') }}
                    <span v-if="overdue(row)" class="text-3" style="font-size: 11px"> · {{ dueText(row.due_at) }}</span>
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="更新时间" width="120">
                <template #default="{ row }"><RelativeTime :value="row.updated_at" /></template>
              </el-table-column>
            </el-table>
          </div>
        </el-collapse-transition>
      </div>
    </div>

    <!-- 新建任务 -->
    <el-dialog v-model="createVisible" title="新建运维任务" width="600px" @closed="resetCreate">
      <el-form ref="formRef" :model="createForm" :rules="rules" label-width="96px">
        <el-form-item label="标题" prop="title">
          <el-input v-model="createForm.title" placeholder="一句话描述问题，如：【数据异常】dws_order_daily 日增量骤降" maxlength="255" show-word-limit />
        </el-form-item>
        <el-form-item label="任务模板" prop="template_code">
          <el-select v-model="createForm.template_code" style="width: 100%">
            <el-option v-for="t in templates" :key="t.code" :label="t.name || t.label || t.code" :value="t.code">
              <div class="tpl-opt">
                <span>{{ t.name || t.label || t.code }}</span>
                <span class="text-3">{{ t.description || '' }}</span>
              </div>
            </el-option>
          </el-select>
        </el-form-item>
        <el-form-item label="优先级" prop="priority">
          <!-- P1/P2/P3 对不熟悉的人毫无意义：按钮显示中文，下方常驻解释 -->
          <el-radio-group v-model="createForm.priority">
            <el-radio-button v-for="p in SEVERITY_OPTIONS" :key="p.value" :value="p.value">{{ p.label }}</el-radio-button>
          </el-radio-group>
          <div class="form-hint term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>{{ SEVERITY_HELP[createForm.priority] }}</span>
          </div>
        </el-form-item>
        <el-form-item label="负责人">
          <el-select v-model="createForm.owner_id" clearable filterable placeholder="默认自己" style="width: 100%">
            <el-option v-for="u in userOptionsAll" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="协作者">
          <el-select v-model="createForm.collaborator_ids" multiple filterable placeholder="可选" style="width: 100%">
            <el-option v-for="u in userOptionsAll" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="关联资源">
          <el-select
            v-model="createForm.resource_id"
            clearable
            filterable
            remote
            :remote-method="searchResources"
            :loading="resLoading"
            placeholder="搜索表名"
            style="width: 100%"
          >
            <el-option v-for="r in resourceOptions" :key="r.id" :label="r.label" :value="r.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="截止时间">
          <el-date-picker v-model="createForm.due_at" type="datetime" placeholder="选择截止时间" style="width: 100%" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="createForm.description" type="textarea" :rows="3" placeholder="补充说明（可选，AI 生成初稿时会作为上下文）" />
        </el-form-item>
        <el-form-item label="AI 生成初稿">
          <el-switch v-model="createForm.ai_generate" />
          <span class="text-3" style="margin-left: 8px">AI 不可用时后端自动降级为定式模板</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="doCreate">创建任务</el-button>
      </template>
    </el-dialog>

    <!-- 从图片识别创建任务 -->
    <ImageTaskDialog v-model="imageVisible" @created="load" />
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowRight, InfoFilled, List, MagicStick, Picture, Plus, Refresh, Search, User } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { get, post } from '@/api/http'
import { fetchUserOptions, type UserOption } from '@/api/users'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import SeverityTag from '@/components/common/SeverityTag.vue'
import TaskStatusTag from '@/components/common/TaskStatusTag.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import ImageTaskDialog from '@/views/task/ImageTaskDialog.vue'

import { SEVERITY_HELP, SEVERITY_OPTIONS, TASK_STATUS } from '@/utils/constants'
import { dueText, fmtTime, isOverdue } from '@/utils/format'

interface TaskRow {
  id: number
  task_no: string
  title: string
  status: string
  priority: string
  owner_id?: number
  owner_name?: string
  members?: { id?: number; user_id?: number; name?: string; display_name?: string }[]
  resource_id?: number
  resource_name?: string
  due_at?: string | null
  updated_at?: string
  ai_generated?: boolean
}

const route = useRoute()
const router = useRouter()

const isMine = computed(() => route.name === 'task-mine')
const loading = ref(false)
const firstLoading = ref(true)
const rows = ref<TaskRow[]>([])
const total = ref(0)
const viewMode = ref<'list' | 'group'>('list')
const mineOnly = ref(true)
const statusList = ref<string[]>(['open', 'in_progress', 'pending'])
const groupFilter = ref<'all' | 'active' | 'overdue'>('all')
const collapseAll = ref(false)
const collapsedKeys = ref<Set<string>>(new Set())

const userOptions = ref<UserOption[]>([])
const userOptionsAll = ref<UserOption[]>([])
const userLoading = ref(false)
const resourceOptions = ref<{ id: number; label: string }[]>([])
const resLoading = ref(false)
const templates = ref<any[]>([])

const creating = ref(false)
const createVisible = ref(false)
const imageVisible = ref(false)
const formRef = ref()
const createForm = reactive<any>({
  title: '',
  template_code: '',
  priority: 'P2',
  owner_id: undefined,
  collaborator_ids: [],
  resource_id: undefined,
  due_at: null,
  description: '',
  ai_generate: true,
})

const rules = {
  title: [{ required: true, message: '请输入标题', trigger: 'blur' }],
  priority: [{ required: true, message: '请选择优先级', trigger: 'change' }],
}

const query = reactive<any>({
  page: 1,
  page_size: 20,
  priority: undefined,
  keyword: '',
  owner_id: undefined,
})

/* ------------------------------------------------------------------ 列表 */
async function load() {
  loading.value = true
  try {
    const params: Record<string, unknown> = { page: query.page, page_size: viewMode.value === 'group' ? 200 : query.page_size }
    if (query.priority) params.priority = query.priority
    if (query.keyword) params.keyword = query.keyword
    if (query.owner_id) params.owner_id = query.owner_id
    if (statusList.value.length) params.status = statusList.value.join(',')
    if (isMine.value && mineOnly.value) params.mine = true
    else if (isMine.value) params.member = true
    const res = await get<any>('/tasks', params).catch(() => ({ items: [], total: 0 }))
    rows.value = res.items || []
    total.value = res.total || 0
  } finally {
    loading.value = false
    firstLoading.value = false
  }
}

function reload() {
  query.page = 1
  return load()
}

function onViewChange() {
  load()
}

function overdue(row: any) {
  return isOverdue(row.due_at) && !['resolved', 'closed'].includes(row.status)
}

function rowClass({ row }: { row: any }) {
  return overdue(row) ? 'row-overdue' : ''
}

function goDetail(row: any) {
  router.push(`/task/${row.id}`)
}

/* ------------------------------------------------------------------ 按人分组 */
const grouped = computed(() => {
  const map = new Map<string, any>()
  for (const r of rows.value) {
    const key = String(r.owner_id ?? r.owner_name ?? 'unassigned')
    if (!map.has(key)) {
      map.set(key, {
        key,
        name: r.owner_name || '未分配',
        org: '',
        items: [] as TaskRow[],
        active: 0,
        overdue: 0,
        done: 0,
      })
    }
    const g = map.get(key)
    g.items.push(r)
    if (['open', 'in_progress', 'pending'].includes(r.status)) g.active++
    if (overdue(r)) g.overdue++
    // "近期完成"：已解决/已关闭且更新时间在 7 天内
    if (['resolved', 'closed'].includes(r.status) && r.updated_at && Date.now() - new Date(r.updated_at).valueOf() < 7 * 864e5) g.done++
  }
  const list = [...map.values()].map((g) => ({
    ...g,
    collapsed: collapsedKeys.value.has(g.key),
    loadPct: Math.min(100, (g.active / 5) * 100),
    loadColor: g.overdue > 0 ? '#DC2626' : g.active >= 5 ? '#F59E0B' : '#2F6BFF',
    items: [...g.items].sort((a: any, b: any) => {
      const rank = (s: string) => (s === 'in_progress' ? 0 : s === 'open' ? 1 : s === 'pending' ? 2 : 3)
      return rank(a.status) - rank(b.status) || (a.due_at || '9').localeCompare(b.due_at || '9')
    }),
  }))
  const filtered = list.filter((g) => (groupFilter.value === 'active' ? g.active > 0 : groupFilter.value === 'overdue' ? g.overdue > 0 : true))
  return filtered.sort((a, b) => b.overdue - a.overdue || b.active - a.active || a.name.localeCompare(b.name))
})

function toggleGroup(key: string) {
  const s = new Set(collapsedKeys.value)
  if (s.has(key)) s.delete(key)
  else s.add(key)
  collapsedKeys.value = s
}

function onCollapseAll(v: boolean | string | number) {
  collapsedKeys.value = v ? new Set(grouped.value.map((g) => g.key)) : new Set()
}

/* ------------------------------------------------------------------ 选择器数据 */
async function searchUsers(kw: string) {
  userLoading.value = true
  try {
    userOptions.value = await fetchUserOptions(kw)
  } finally {
    userLoading.value = false
  }
}

async function searchResources(kw: string) {
  if (!kw) return
  resLoading.value = true
  try {
    const res = await get<any>('/resources', { keyword: kw, page: 1, page_size: 20 }, true).catch(() => ({ items: [] }))
    resourceOptions.value = (res.items || []).map((r: any) => ({
      id: r.id,
      label: `${r.schema_name ? r.schema_name + '.' : ''}${r.object_name || r.name || r.id}`,
    }))
  } finally {
    resLoading.value = false
  }
}

/* ------------------------------------------------------------------ 新建 */
function openCreate() {
  createVisible.value = true
  if (!createForm.template_code && templates.value.length) createForm.template_code = templates.value[0].code
}

function resetCreate() {
  formRef.value?.clearValidate?.()
  Object.assign(createForm, {
    title: '',
    priority: 'P2',
    owner_id: undefined,
    collaborator_ids: [],
    resource_id: undefined,
    due_at: null,
    description: '',
    ai_generate: true,
  })
}

async function doCreate() {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return
  creating.value = true
  try {
    const payload: Record<string, unknown> = {
      title: createForm.title,
      template_code: createForm.template_code || undefined,
      priority: createForm.priority,
      ai_generate: createForm.ai_generate,
      description: createForm.description || undefined,
      owner_id: createForm.owner_id || undefined,
      collaborator_ids: createForm.collaborator_ids?.length ? createForm.collaborator_ids : undefined,
      resource_id: createForm.resource_id || undefined,
      due_at: createForm.due_at ? new Date(createForm.due_at).toISOString() : null,
    }
    const res = await post<any>('/tasks', payload)
    createVisible.value = false
    ElMessage.success(res?.ai_generated ? '任务已创建，AI 初稿已生成' : '任务已创建')
    if (res?.id) router.push(`/task/${res.id}`)
    else load()
  } catch {
    /* 拦截器已提示 */
  } finally {
    creating.value = false
  }
}

onMounted(async () => {
  if (route.query.view === 'group') viewMode.value = 'group'
  if (route.query.status) statusList.value = String(route.query.status).split(',')
  await Promise.all([
    load(),
    (async () => {
      templates.value = await get<any>('/task-templates', undefined, true)
        .then((r: any) => (Array.isArray(r) ? r : r?.items || []))
        .catch(() => [])
      createForm.template_code = templates.value[0]?.code || 'inspect_handling'
    })(),
    (async () => {
      userOptionsAll.value = await fetchUserOptions()
      userOptions.value = userOptionsAll.value
    })(),
  ])
})
</script>

<style scoped lang="scss">
.pager { display: flex; justify-content: flex-end; padding: 12px; }
.who { display: inline-flex; align-items: center; gap: 6px; min-width: 0; }
.avatars { display: flex; align-items: center; }
.avatars > * { margin-right: -4px; border: 1.5px solid #fff; }
.avatars .more { margin-left: 8px; font-size: 12px; }
.ai-flag { color: var(--dsj-success); vertical-align: -2px; margin-right: 4px; }
:deep(.row-overdue td) { background: #fffafa; }
.tpl-opt { display: flex; justify-content: space-between; gap: 12px; font-size: 13px; }

/* 按人分组 */
.person-card { padding: 0; margin-bottom: 12px; overflow: hidden; }
.person-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  cursor: pointer;
  user-select: none;
  &:hover { background: #fafbfc; }
  .caret { color: var(--dsj-text-3); font-size: 12px; transition: transform 0.15s; }
  .pn { min-width: 0; }
  .pn .name { font-weight: 600; font-size: 14px; }
  .pn .sub { font-size: 12px; }
}
.pstats { display: flex; gap: 20px; margin-left: auto; }
.ps {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  .k { font-size: 12px; color: var(--dsj-text-3); }
  .v { font-size: 17px; font-weight: 600; line-height: 1.2; }
}
.load { width: 80px; }
.load-bar { height: 6px; border-radius: 3px; background: #eef1f6; overflow: hidden; }
.load-fill { height: 100%; border-radius: 3px; transition: width 0.3s; }
.person-body { padding: 0 12px 12px; }
.text-primary { color: var(--dsj-primary); }
@media (max-width: 900px) {
  .pstats { gap: 12px; }
  .load { display: none; }
}
</style>
