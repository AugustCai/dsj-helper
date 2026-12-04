<template>
  <PageContainer title="专项管理" sub="按专项组织资源与成员，专项看板与报告的数据范围">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-button type="primary" :icon="Plus" v-has-perm="'project:write'" @click="openCreate">新建专项</el-button>
    </template>

    <div class="toolbar">
      <el-select v-model="query.status" placeholder="状态" clearable style="width: 130px" @change="reload">
        <el-option v-for="s in PROJECT_STATUS" :key="s.value" :label="s.label" :value="s.value" />
      </el-select>
      <el-input v-model="query.keyword" placeholder="专项名称 / 编码" clearable :prefix-icon="Search" style="width: 240px" @keyup.enter="reload" @clear="reload" />
      <el-button :icon="Search" @click="reload">查询</el-button>
      <div class="spacer" />
      <span class="text-3">共 {{ total }} 个专项</span>
    </div>

    <div class="card" style="padding: 0">
      <el-skeleton v-if="loading && !rows.length" :rows="8" animated style="padding: 16px" />
      <el-table v-else :data="rows" size="default" row-key="id" @row-click="openDetail">
        <el-table-column label="专项" min-width="260">
          <template #default="{ row }">
            <div class="pj-cell">
              <div class="pj-name">
                <span class="flag">◈</span>
                <span class="ellipsis">{{ row.name }}</span>
              </div>
              <div class="pj-desc text-3 ellipsis">{{ row.description || row.code }}</div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="编码" width="150">
          <template #default="{ row }"><span class="mono text-3">{{ row.code || '-' }}</span></template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="typeOf(PROJECT_STATUS, row.status)" effect="plain">{{ labelOf(PROJECT_STATUS, row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="负责人" width="120">
          <template #default="{ row }">
            <span class="who"><UserAvatar :name="row.owner_name" :size="20" /><span class="ellipsis">{{ row.owner_name || '—' }}</span></span>
          </template>
        </el-table-column>
        <el-table-column label="资源数" width="90" align="right">
          <template #default="{ row }"><span class="num">{{ row.resource_count ?? 0 }}</span></template>
        </el-table-column>
        <el-table-column label="成员数" width="90" align="right">
          <template #default="{ row }"><span class="num">{{ row.member_count ?? 0 }}</span></template>
        </el-table-column>
        <el-table-column label="周期" width="190">
          <template #default="{ row }">
            <span v-if="row.start_at || row.end_at" class="text-2">{{ fmtTime(row.start_at, 'YYYY-MM-DD') }} ~ {{ fmtTime(row.end_at, 'YYYY-MM-DD') }}</span>
            <span v-else class="text-3">—</span>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" width="120">
          <template #default="{ row }"><RelativeTime :value="row.created_at" /></template>
        </el-table-column>
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <div class="row-ops" @click.stop>
              <el-link type="primary" :underline="false" @click="openDetail(row)">详情</el-link>
              <el-link v-has-perm="'project:write'" :underline="false" @click="openEdit(row)">编辑</el-link>
              <el-dropdown v-has-perm="'project:write'" trigger="click" @command="(c: string) => onRowCommand(c, row)">
                <el-link :underline="false">更多</el-link>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="toggle">{{ row.status === 'archived' ? '恢复为进行中' : '归档专项' }}</el-dropdown-item>
                    <el-dropdown-item command="board">查看专项看板</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState description="还没有专项">
            <el-button type="primary" v-has-perm="'project:write'" @click="openCreate">新建专项</el-button>
          </EmptyState>
        </template>
      </el-table>
      <div class="pager">
        <el-pagination
          v-model:current-page="query.page"
          v-model:page-size="query.page_size"
          :total="total"
          :page-sizes="[20, 50]"
          layout="total, sizes, prev, pager, next"
          background
          @current-change="load"
          @size-change="reload"
        />
      </div>
    </div>

    <!-- 新建 / 编辑抽屉 -->
    <el-drawer v-model="drawer" :title="form.id ? '编辑专项' : '新建专项'" size="680px" :destroy-on-close="false" @closed="onDrawerClosed">
      <el-form ref="formRef" :model="form" :rules="formRules" label-width="92px" v-loading="formLoading">
        <el-divider content-position="left">基本信息</el-divider>
        <el-form-item label="专项名称" prop="name">
          <el-input v-model="form.name" maxlength="128" show-word-limit placeholder="如：双十一大促数据保障专项" />
        </el-form-item>
        <el-form-item label="专项编码" prop="code">
          <el-input v-model="form.code" :disabled="!!form.id" placeholder="如 special-2026-1111（唯一）" />
        </el-form-item>
        <el-form-item label="负责人" prop="owner_id">
          <el-select v-model="form.owner_id" filterable placeholder="选择负责人" style="width: 100%">
            <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="开始日期">
              <el-date-picker v-model="form.start_at" type="date" value-format="YYYY-MM-DD" placeholder="开始" style="width: 100%" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="结束日期">
              <el-date-picker v-model="form.end_at" type="date" value-format="YYYY-MM-DD" placeholder="结束" style="width: 100%" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="状态">
          <el-radio-group v-model="form.status">
            <el-radio-button value="active">进行中</el-radio-button>
            <el-radio-button value="archived">已归档</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="form.description" type="textarea" :rows="2" maxlength="512" show-word-limit placeholder="专项目标与范围" />
        </el-form-item>

        <el-divider content-position="left">成员管理（{{ memberIds.length }}）</el-divider>
        <div class="transfer-block">
          <el-transfer
            v-model="memberIds"
            :data="memberCandidates"
            :titles="['可选成员', '已加入']"
            filterable
            filter-placeholder="搜索成员"
            :props="{ key: 'id', label: 'label' }"
          />
        </div>

        <el-divider content-position="left">纳管资源（{{ resourceRows.length }}）</el-divider>
        <div class="res-pick">
          <el-select
            v-model="resPick"
            multiple
            filterable
            remote
            reserve-keyword
            :remote-method="searchResources"
            :loading="resLoading"
            placeholder="搜索表名并批量加入（回车确认）"
            style="width: 100%"
          >
            <el-option v-for="r in resourceCandidates" :key="r.id" :label="r.label" :value="r.id" />
          </el-select>
          <div class="res-actions">
            <el-button size="small" :disabled="!resPick.length" @click="addResources">加入纳管（{{ resPick.length }}）</el-button>
            <span class="text-3">也可在下方列表勾选后批量移除</span>
          </div>
        </div>

        <div class="res-table">
          <div class="rt-head">
            <span>已纳管资源 {{ resourceRows.length }}</span>
            <div class="rt-ops">
              <el-input v-model="resKeyword" size="small" placeholder="过滤" clearable style="width: 160px" />
              <el-button size="small" type="danger" plain :disabled="!resSelected.length" @click="removeResources">
                移除选中（{{ resSelected.length }}）
              </el-button>
            </div>
          </div>
          <el-table
            :data="filteredResourceRows"
            size="small"
            max-height="260"
            v-loading="resLoadingRows"
            @selection-change="(v: any[]) => (resSelected = v)"
          >
            <el-table-column type="selection" width="40" />
            <el-table-column label="资源" min-width="220" show-overflow-tooltip>
              <template #default="{ row }"><span class="mono">{{ row.label }}</span></template>
            </el-table-column>
            <el-table-column prop="ds_name" label="数据源" width="120" show-overflow-tooltip />
            <el-table-column label="状态" width="90">
              <template #default="{ row }"><StateTag :state="row.state" /></template>
            </el-table-column>
            <el-table-column prop="owner_name" label="负责人" width="90" />
            <template #empty><span class="text-3" style="padding: 12px; display: block">尚未纳管资源</span></template>
          </el-table>
        </div>
      </el-form>

      <template #footer>
        <el-button @click="drawer = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-drawer>

    <!-- 详情抽屉（只读） -->
    <el-drawer v-model="detailVisible" :title="detail?.name || '专项详情'" size="560px">
      <div v-if="detail" v-loading="detailLoading">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="编码" :span="2"><span class="mono">{{ detail.code }}</span></el-descriptions-item>
          <el-descriptions-item label="状态">{{ labelOf(PROJECT_STATUS, detail.status) }}</el-descriptions-item>
          <el-descriptions-item label="负责人">{{ detail.owner_name || '-' }}</el-descriptions-item>
          <el-descriptions-item label="开始">{{ fmtTime(detail.start_at, 'YYYY-MM-DD') }}</el-descriptions-item>
          <el-descriptions-item label="结束">{{ fmtTime(detail.end_at, 'YYYY-MM-DD') }}</el-descriptions-item>
          <el-descriptions-item label="说明" :span="2">{{ detail.description || '—' }}</el-descriptions-item>
        </el-descriptions>

        <h4 class="d-h">成员（{{ detailMembers.length }}）</h4>
        <div class="chip-wrap">
          <el-tag v-for="m in detailMembers" :key="m.user_id ?? m.id" :type="m.role === 'owner' ? 'primary' : 'info'" effect="plain" class="chip">
            {{ m.name || m.display_name }}
          </el-tag>
          <span v-if="!detailMembers.length" class="text-3">暂无成员</span>
        </div>

        <h4 class="d-h">纳管资源（{{ detailResources.length }}）</h4>
        <el-table :data="detailResources" size="small" border max-height="320">
          <el-table-column label="资源" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">
              <el-link type="primary" :underline="false" class="mono" @click="router.push(`/resource/${row.id || row.resource_id}`)">
                {{ row.label || row.resource_name }}
              </el-link>
            </template>
          </el-table-column>
          <el-table-column prop="ds_name" label="数据源" width="110" show-overflow-tooltip />
          <el-table-column label="状态" width="90">
            <template #default="{ row }"><StateTag :state="row.state" /></template>
          </el-table-column>
        </el-table>

        <div class="d-actions">
          <el-button @click="router.push('/board/projects')">专项看板</el-button>
          <el-button type="primary" v-has-perm="'project:write'" @click="detailVisible = false; openEdit(detail)">编辑专项</el-button>
        </div>
      </div>
    </el-drawer>
  </PageContainer>
</template>

<script setup lang="ts">
import { Plus, Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'

import { del, get, post, put } from '@/api/http'
import { fetchUserOptions, type UserOption } from '@/api/users'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import StateTag from '@/components/common/StateTag.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { PROJECT_STATUS, labelOf, typeOf } from '@/utils/constants'
import { fmtTime } from '@/utils/format'

/**
 * 专项管理（docs/10 §5）
 * - GET/POST/PUT/DELETE /projects, /projects/{id}
 * - GET/POST/DELETE /projects/{id}/members       （POST body {user_ids}，DELETE /members/{user_id}）
 * - GET/POST/DELETE /projects/{id}/resources     （POST body {resource_ids} 或裸数组，DELETE 同理）
 */
interface Project {
  id: number
  code: string
  name: string
  description?: string
  owner_id?: number
  owner_name?: string
  status: string
  start_at?: string
  end_at?: string
  resource_count?: number
  member_count?: number
  created_at?: string
}

const router = useRouter()
const loading = ref(false)
const rows = ref<Project[]>([])
const total = ref(0)
const users = ref<UserOption[]>([])

const query = reactive<any>({ page: 1, page_size: 20, status: undefined, keyword: '' })

/* ------------------------------------------------------------- 表单/抽屉 */
const drawer = ref(false)
const formRef = ref()
const formLoading = ref(false)
const saving = ref(false)
const form = reactive<any>({
  id: null,
  name: '',
  code: '',
  owner_id: undefined,
  status: 'active',
  start_at: null,
  end_at: null,
  description: '',
})

const formRules = {
  name: [{ required: true, message: '请输入专项名称', trigger: 'blur' }],
  code: [{ required: true, message: '请输入专项编码', trigger: 'blur' }, { pattern: /^[a-zA-Z0-9_-]{2,32}$/, message: '2~32 位字母/数字/下划线/横线', trigger: 'blur' }],
  owner_id: [{ required: true, message: '请选择负责人', trigger: 'change' }],
}

/* 成员 */
const memberIds = ref<number[]>([])
const memberCandidates = computed(() => users.value.map((u) => ({ id: u.id, label: u.display_name })))

/* 纳管资源 */
const resPick = ref<number[]>([])
const resourceCandidates = ref<{ id: number; label: string }[]>([])
const resourceRows = ref<any[]>([])
const resSelected = ref<any[]>([])
const resLoading = ref(false)
const resLoadingRows = ref(false)
const resKeyword = ref('')

const filteredResourceRows = computed(() => {
  const kw = resKeyword.value.trim().toLowerCase()
  if (!kw) return resourceRows.value
  return resourceRows.value.filter((r) => String(r.label).toLowerCase().includes(kw) || String(r.ds_name || '').toLowerCase().includes(kw))
})

/* ------------------------------------------------------------- 详情抽屉 */
const detailVisible = ref(false)
const detail = ref<any>(null)
const detailLoading = ref(false)
const detailMembers = ref<any[]>([])
const detailResources = ref<any[]>([])

/* ------------------------------------------------------------- 列表 */
async function load() {
  loading.value = true
  try {
    const res = await get<any>('/projects', { ...query }, true).catch(() => ({ items: [], total: 0 }))
    rows.value = res.items || (Array.isArray(res) ? res : [])
    total.value = res.total ?? rows.value.length
  } finally {
    loading.value = false
  }
}

function reload() {
  query.page = 1
  return load()
}

/* ------------------------------------------------------------- 新建/编辑 */
function resetForm() {
  Object.assign(form, { id: null, name: '', code: '', owner_id: undefined, status: 'active', start_at: null, end_at: null, description: '' })
  memberIds.value = []
  resourceRows.value = []
  resPick.value = []
  resKeyword.value = ''
}

function openCreate() {
  resetForm()
  drawer.value = true
  formRef.value?.clearValidate?.()
}

async function openEdit(row: any) {
  resetForm()
  drawer.value = true
  formLoading.value = true
  try {
    Object.assign(form, {
      id: row.id,
      name: row.name,
      code: row.code,
      owner_id: row.owner_id,
      status: row.status || 'active',
      start_at: row.start_at ? String(row.start_at).slice(0, 10) : null,
      end_at: row.end_at ? String(row.end_at).slice(0, 10) : null,
      description: row.description || '',
    })
    // 拉取已加入成员与资源
    const [ms, rs] = await Promise.all([
      get<any>(`/projects/${row.id}/members`, undefined, true).catch(() => null),
      get<any>(`/projects/${row.id}/resources`, { page: 1, page_size: 500 }, true).catch(() => null),
    ])
    const mList = ms?.items || (Array.isArray(ms) ? ms : [])
    memberIds.value = mList.map((m: any) => m.user_id ?? m.id).filter(Boolean)
    const rList = rs?.items || (Array.isArray(rs) ? rs : [])
    resourceRows.value = normalizeResources(rList)
  } finally {
    formLoading.value = false
  }
}

function normalizeResources(list: any[]) {
  return (list || []).map((r: any) => ({
    id: r.id ?? r.resource_id,
    label: r.label || r.resource_name || `${r.schema_name ? r.schema_name + '.' : ''}${r.object_name || r.name || r.id}`,
    ds_name: r.ds_name,
    state: r.state,
    owner_name: r.owner_name,
  }))
}

function onDrawerClosed() {
  // 抽屉关闭时不重置，便于再次打开
}

async function openDetail(row: any) {
  detail.value = row
  detailVisible.value = true
  detailLoading.value = true
  try {
    const [d, ms, rs] = await Promise.all([
      get<any>(`/projects/${row.id}`, undefined, true).catch(() => null),
      get<any>(`/projects/${row.id}/members`, undefined, true).catch(() => null),
      get<any>(`/projects/${row.id}/resources`, { page: 1, page_size: 200 }, true).catch(() => null),
    ])
    if (d) detail.value = { ...row, ...d }
    detailMembers.value = ms?.items || (Array.isArray(ms) ? ms : [])
    detailResources.value = normalizeResources(rs?.items || (Array.isArray(rs) ? rs : []))
  } finally {
    detailLoading.value = false
  }
}

async function searchResources(kw: string) {
  if (!kw) return
  resLoading.value = true
  try {
    const res = await get<any>('/resources', { keyword: kw, page: 1, page_size: 30 }, true).catch(() => ({ items: [] }))
    resourceCandidates.value = normalizeResources(res.items || []).filter((r) => !resourceRows.value.some((x) => x.id === r.id))
  } finally {
    resLoading.value = false
  }
}

function addResources() {
  const picked = resourceCandidates.value.filter((r) => resPick.value.includes(r.id))
  const exist = new Set(resourceRows.value.map((r) => r.id))
  resourceRows.value = [...resourceRows.value, ...picked.filter((r) => !exist.has(r.id))]
  resPick.value = []
  resourceCandidates.value = []
}

async function removeResources() {
  const ids = resSelected.value.map((r) => r.id)
  if (form.id) {
    // 已存在专项：立即调用删除接口（失败则保留在本地列表，提示）
    try {
      await del(`/projects/${form.id}/resources`, { resource_ids: ids.join(',') })
    } catch {
      ElMessage.warning('服务端移除失败，保存时会再次提交')
    }
  }
  resourceRows.value = resourceRows.value.filter((r) => !ids.includes(r.id))
  resSelected.value = []
}

async function save() {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return
  saving.value = true
  try {
    const payload = {
      name: form.name,
      code: form.code,
      owner_id: form.owner_id,
      status: form.status,
      start_at: form.start_at || null,
      end_at: form.end_at || null,
      description: form.description || '',
    }
    let id = form.id
    if (id) {
      await put(`/projects/${id}`, payload)
    } else {
      const res = await post<any>('/projects', payload)
      id = res?.id ?? res?.project_id
    }
    if (!id) {
      ElMessage.warning('专项已保存，但未返回 id，成员/资源请重新打开编辑')
      drawer.value = false
      await load()
      return
    }

    // 同步成员：全量对齐（增删）
    const existing = await get<any>(`/projects/${id}/members`, undefined, true).catch(() => null)
    const existIds: number[] = (existing?.items || (Array.isArray(existing) ? existing : [])).map((m: any) => m.user_id ?? m.id).filter(Boolean)
    const toAdd = memberIds.value.filter((x) => !existIds.includes(x))
    const toRemove = existIds.filter((x) => !memberIds.value.includes(x))
    await Promise.all([
      toAdd.length ? post(`/projects/${id}/members`, { user_ids: toAdd }).catch(() => null) : null,
      ...toRemove.map((uid) => del(`/projects/${id}/members/${uid}`).catch(() => null)),
    ])

    // 同步资源：仅新增（移除已在 removeResources 时即时处理）
    const resExist = await get<any>(`/projects/${id}/resources`, { page: 1, page_size: 500 }, true).catch(() => null)
    const resExistIds: number[] = (resExist?.items || (Array.isArray(resExist) ? resExist : [])).map((r: any) => r.id ?? r.resource_id)
    const resToAdd = resourceRows.value.map((r) => r.id).filter((x) => !resExistIds.includes(x))
    if (resToAdd.length) await post(`/projects/${id}/resources`, { resource_ids: resToAdd }).catch(() => null)

    ElMessage.success(form.id ? '专项已更新' : '专项已创建')
    drawer.value = false
    await load()
  } catch {
    /* 拦截器已提示 */
  } finally {
    saving.value = false
  }
}

async function onRowCommand(cmd: string, row: any) {
  if (cmd === 'board') {
    router.push({ path: '/board/projects', query: { project_id: row.id } })
    return
  }
  if (cmd === 'toggle') {
    const next = row.status === 'archived' ? 'active' : 'archived'
    const go = await ElMessageBox.confirm(`确认将「${row.name}」${next === 'archived' ? '归档' : '恢复为进行中'}？`, '提示', { type: 'warning' }).catch(() => null)
    if (!go) return
    await put(`/projects/${row.id}`, { ...row, status: next })
    ElMessage.success('已更新')
    await load()
  }
}

onMounted(async () => {
  users.value = await fetchUserOptions()
  await load()
})
</script>

<style scoped lang="scss">
.pager { display: flex; justify-content: flex-end; padding: 12px; }
.pj-cell { display: flex; flex-direction: column; min-width: 0; line-height: 1.35; }
.pj-name { display: flex; align-items: center; gap: 6px; font-weight: 500; min-width: 0; }
.flag { color: var(--dsj-primary); font-size: 12px; }
.pj-desc { font-size: 12px; margin-top: 2px; }
.who { display: inline-flex; align-items: center; gap: 6px; min-width: 0; }
.row-ops { display: flex; gap: 10px; align-items: center; }

.transfer-block { padding: 4px 0 8px; :deep(.el-transfer) { display: flex; align-items: center; gap: 8px; } :deep(.el-transfer-panel) { width: 44% !important; } }
.res-pick { display: flex; flex-direction: column; gap: 8px; margin-bottom: 10px; }
.res-actions { display: flex; align-items: center; gap: 10px; }
.res-table {
  border: 1px solid var(--dsj-border);
  border-radius: 6px;
  overflow: hidden;
  .rt-head { display: flex; align-items: center; justify-content: space-between; padding: 8px 10px; background: #fafbfc; border-bottom: 1px solid var(--dsj-border); font-size: 12px; color: var(--dsj-text-2); }
  .rt-ops { display: flex; gap: 8px; align-items: center; }
}
.d-h { font-size: 13px; font-weight: 600; margin: 20px 0 8px; padding-left: 8px; border-left: 3px solid var(--dsj-primary); }
.chip-wrap { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { margin: 0; }
.d-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 20px; }
</style>
