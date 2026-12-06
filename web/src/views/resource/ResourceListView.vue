<template>
  <PageContainer title="资源台账" :sub="subText">
    <template #actions>
      <el-button :icon="Upload" v-has-perm="'resource:import'" @click="importVisible = true">导入</el-button>
      <el-button :icon="Download" :loading="exporting" v-has-perm="'resource:import'" @click="exportExcel">导出</el-button>
      <el-button type="primary" :icon="Plus" v-has-perm="'resource:write'" @click="openCreate()">新建资源</el-button>
    </template>

    <!-- 筛选 -->
    <div class="toolbar filter-bar">
      <el-select v-model="query.ds_id" placeholder="数据源" clearable filterable style="width: 140px" @change="applyFilter">
        <el-option v-for="d in datasources" :key="d.id" :label="d.name" :value="d.id" />
      </el-select>
      <el-tree-select
        v-model="query.category_id"
        :data="categoryOptions"
        placeholder="分类"
        clearable
        check-strictly
        :props="{ label: 'name', children: 'children' }" node-key="id"
        style="width: 150px"
        @change="applyFilter"
      />
      <el-select v-model="query.update_mode" placeholder="更新模式" clearable style="width: 110px" @change="applyFilter">
        <el-option v-for="m in UPDATE_MODES" :key="m.value" :label="m.label" :value="m.value" />
      </el-select>
      <el-select v-model="query.state" placeholder="状态" clearable style="width: 100px" @change="applyFilter">
        <el-option v-for="s in RESOURCE_STATES" :key="s.value" :label="s.label" :value="s.value" />
      </el-select>
      <el-select v-model="query.level" placeholder="级别" clearable style="width: 110px" @change="applyFilter">
        <el-option v-for="m in RESOURCE_LEVELS" :key="m.value" :label="m.label" :value="m.value" />
      </el-select>
      <el-select v-model="query.owner_id" placeholder="负责人" clearable filterable style="width: 120px" @change="applyFilter">
        <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
      </el-select>
      <el-input
        v-model="query.keyword"
        placeholder="表名 / 备注 / 标签"
        clearable
        style="width: 200px"
        :prefix-icon="Search"
        @keyup.enter="applyFilter"
        @clear="applyFilter"
      />
      <el-button :icon="Search" @click="applyFilter">查询</el-button>
      <el-button text :icon="RefreshLeft" @click="resetFilter">重置</el-button>
      <div class="spacer" />
      <el-form-item label="保存的视图" class="no-margin">
        <el-select
          v-model="currentView"
          placeholder="视图"
          clearable
          size="default"
          style="width: 130px"
          @change="applyView"
        >
          <el-option v-for="v in savedViews" :key="v.name" :label="v.name" :value="v.name" />
        </el-select>
      </el-form-item>
      <el-tooltip content="保存当前筛选为视图" placement="top">
        <el-button :icon="Star" @click="saveView" />
      </el-tooltip>
      <ColSettings ref="colRef" :storage-key="COL_KEY" :columns="COLUMNS" :default-visible="DEFAULT_COLUMNS" @change="refreshColumns" />
    </div>

    <!-- 批量操作条 -->
    <div v-if="selected.length" class="batch-bar">
      <span class="count">已选 {{ selected.length }} 项</span>
      <el-button size="small" v-has-perm="'resource:write'" @click="batch('enable')">批量启用</el-button>
      <el-button size="small" v-has-perm="'resource:write'" @click="batch('disable')">批量停用</el-button>
      <el-button size="small" v-has-perm="'resource:write'" @click="batchSetOwner">改负责人</el-button>
      <el-button size="small" v-has-perm="'inspect:plan'" @click="batchCreatePlan">批量建巡检计划</el-button>
      <el-dropdown v-has-perm="'resource:import'" @command="batchExport">
        <el-button size="small">导出选中 <el-icon><ArrowDown /></el-icon></el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="selected">仅导出选中行</el-dropdown-item>
            <el-dropdown-item command="all">导出当前筛选全部</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
      <div class="spacer" />
      <el-link :underline="false" class="text-3" @click="clearSelection">取消选择</el-link>
    </div>

    <!-- 表格 -->
    <div class="card no-pad">
      <el-table
        ref="tableRef"
        v-loading="loading"
        :data="rows"
        row-key="id"
        size="default"
        :row-class-name="rowClass"
        @selection-change="(v: any[]) => (selected = v)"
        @sort-change="onSort"
      >
        <el-table-column type="selection" width="44" reserve-selection />
        <el-table-column v-if="show('name')" label="资源" min-width="260" sortable="custom" prop="object_name">
          <template #default="{ row }">
            <div class="res-name">
              <el-link type="primary" :underline="false" class="mono" @click="$router.push(`/resource/${row.id}`)">
                {{ fullName(row) }}
              </el-link>
              <el-tag v-if="row.level === 'important'" size="small" type="danger" effect="plain">重点</el-tag>
              <el-tag v-else-if="row.level === 'project'" size="small" type="warning" effect="plain">专项</el-tag>
              <el-tag v-for="t in (row.tags || []).slice(0, 2)" :key="t" size="small" type="info" effect="plain">{{ t }}</el-tag>
            </div>
            <div v-if="row.description" class="text-3 text-12 ellipsis">{{ row.description }}</div>
          </template>
        </el-table-column>
        <el-table-column v-if="show('ds')" prop="ds_name" label="数据源" width="130" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="ellipsis">{{ row.ds_name || '-' }}</span>
            <div class="text-3 text-12">{{ row.ds_type || '' }}</div>
          </template>
        </el-table-column>
        <el-table-column v-if="show('category')" label="分类" width="140" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{ row.category_name || categoryPath(row.category_id) || '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column v-if="show('mode')" label="模式" width="76" align="center">
          <template #default="{ row }">
            <el-tooltip :content="UPDATE_MODES.find((m) => m.value === row.update_mode)?.desc || ''" placement="top">
              <el-tag size="small" effect="plain" class="mode-tag">{{ row.update_mode || '-' }}</el-tag>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column v-if="show('last_update')" label="最近更新" width="120" sortable="custom" prop="last_update_time">
          <template #default="{ row }">
            <RelativeTime :value="row.last_update_time" />
          </template>
        </el-table-column>
        <el-table-column v-if="show('today_delta')" label="当日增量" width="110" align="right" sortable="custom" prop="today_delta">
          <template #default="{ row }">
            <el-tooltip :content="fmtNumber(row.today_delta)" placement="top">
              <span><DeltaNumber :value="row.today_delta" compact /></span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column v-if="show('row_count')" label="全表量" width="110" align="right" sortable="custom" prop="row_count">
          <template #default="{ row }">
            <el-tooltip :content="row.row_count_exact === false ? '估算值' : fmtNumber(row.row_count)" placement="top">
              <span class="num">
                {{ fmtCompact(row.row_count) }}
                <el-icon v-if="row.row_count_exact === false" class="text-3 est"><InfoFilled /></el-icon>
              </span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column v-if="show('state')" label="状态" width="92" sortable="custom" prop="state">
          <template #default="{ row }">
            <StateTag :state="row.state" :last-update="row.last_update_time" />
          </template>
        </el-table-column>
        <el-table-column v-if="show('owner')" label="负责人" width="96" show-overflow-tooltip>
          <template #default="{ row }">
            <div class="flex gap-4">
              <UserAvatar v-if="row.owner_name" :name="row.owner_name" :size="20" />
              <span class="ellipsis">{{ row.owner_name || '-' }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column v-if="show('duration')" label="耗时" width="90" align="right">
          <template #default="{ row }"><span class="num text-2">{{ fmtDuration(row.last_check_duration_ms) }}</span></template>
        </el-table-column>
        <el-table-column v-if="show('updated_at')" label="维护时间" width="150">
          <template #default="{ row }"><span class="text-2 text-12">{{ fmtTime(row.updated_at) }}</span></template>
        </el-table-column>
        <el-table-column label="操作" width="130" fixed="right">
          <template #default="{ row }">
            <div class="row-actions">
              <el-link type="primary" :underline="false" @click="$router.push(`/resource/${row.id}`)">详情</el-link>
              <el-link v-has-perm="'inspect:run_now'" :underline="false" @click="checkNow(row)">巡检</el-link>
              <el-dropdown trigger="click" @command="(cmd: string) => onRowCommand(cmd, row)">
                <el-icon class="more"><MoreFilled /></el-icon>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="detail">查看详情</el-dropdown-item>
                    <el-dropdown-item command="edit" v-has-perm="'resource:write'">编辑配置</el-dropdown-item>
                    <el-dropdown-item command="plan" v-has-perm="'inspect:plan'">修改巡检周期</el-dropdown-item>
                    <el-dropdown-item command="toggle" v-has-perm="'resource:write'">
                      {{ row.enabled === false ? '启用' : '停用' }}
                    </el-dropdown-item>
                    <el-dropdown-item command="copy" divided>复制表名</el-dropdown-item>
                    <el-dropdown-item command="delete" v-has-perm="'resource:delete'" divided>删除资源</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState :description="emptyText">
            <el-button v-if="!failed && hasFilter" @click="resetFilter">清除筛选条件</el-button>
            <el-button v-else-if="!failed" type="primary" v-has-perm="'resource:write'" @click="openCreate()">新建资源</el-button>
          </EmptyState>
        </template>
      </el-table>
      <div class="pager">
        <span class="pager-tip">共 {{ total }} 个资源{{ selected.length ? ` · 已选 ${selected.length}` : '' }}</span>
        <el-pagination
          v-model:current-page="query.page"
          v-model:page-size="query.page_size"
          :total="total"
          :page-sizes="[20, 50, 100, 200]"
          layout="sizes, prev, pager, next, jumper"
          background
          @current-change="load"
          @size-change="onSize"
        />
      </div>
    </div>

    <!-- 新建/编辑 -->
    <ResourceEditDrawer v-model="drawer" :row="editing" :datasources="datasources" :users="users" :categories="categories" @saved="onSaved" />

    <!-- 批量改负责人 -->
    <el-dialog v-model="ownerDialog" title="批量修改负责人" width="420px">
      <el-form label-width="80px">
        <el-form-item label="新负责人">
          <el-select v-model="newOwnerId" filterable placeholder="选择负责人" style="width: 100%">
            <el-option v-for="u in users" :key="u.id" :label="`${u.display_name}${u.org_name ? ' · ' + u.org_name : ''}`" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="batchRemark" type="textarea" :rows="2" placeholder="交接说明（可选，会写入审计备注）" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="ownerDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="doBatchOwner">确定</el-button>
      </template>
    </el-dialog>

    <!-- 批量建计划 -->
    <el-dialog v-model="planDialog" title="批量创建巡检计划" width="440px">
      <el-form label-width="100px">
        <el-form-item label="计划名称">
          <el-input v-model="planForm.name" placeholder="如：每日凌晨巡检" />
        </el-form-item>
        <el-form-item label="Cron 表达式">
          <el-input v-model="planForm.cron_expr" placeholder="0 2 * * *" />
          <div class="form-hint">当前：{{ cronText(planForm.cron_expr) }}</div>
        </el-form-item>
        <el-form-item label="时区"><span class="text-2">Asia/Shanghai（系统默认）</span></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="planDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="doBatchPlan">创建</el-button>
      </template>
    </el-dialog>

    <ResourceImportDialog v-model="importVisible" @done="load" />
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowDown, Download, InfoFilled, MoreFilled, Plus, RefreshLeft, Search, Star, Upload } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { download, post, safeGet } from '@/api/http'
import { fetchUserOptions } from '@/api/users'
import ColSettings, { type ColumnDef } from '@/components/common/ColSettings.vue'
import DeltaNumber from '@/components/common/DeltaNumber.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import StateTag from '@/components/common/StateTag.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useListQuery } from '@/utils/composables'
import { cleanParams, queryToForm, storageGet, storageSet } from '@/utils/common'
import { RESOURCE_LEVELS, RESOURCE_STATES, UPDATE_MODES } from '@/utils/constants'
import { copyText, cronText, fmtCompact, fmtDuration, fmtNumber, fmtTime } from '@/utils/format'
import ResourceEditDrawer from '@/views/resource/ResourceEditDrawer.vue'
import ResourceImportDialog from '@/views/resource/ResourceImportDialog.vue'

const route = useRoute()
const router = useRouter()

const COL_KEY = 'dsj.resource.list.columns'
const COLUMNS: ColumnDef[] = [
  { key: 'name', label: '资源', locked: true },
  { key: 'ds', label: '数据源' },
  { key: 'category', label: '分类' },
  { key: 'mode', label: '更新模式' },
  { key: 'last_update', label: '最近更新' },
  { key: 'today_delta', label: '当日增量' },
  { key: 'row_count', label: '全表量' },
  { key: 'state', label: '状态' },
  { key: 'owner', label: '负责人' },
  { key: 'duration', label: '耗时' },
  { key: 'updated_at', label: '维护时间' },
]
const DEFAULT_COLUMNS = ['name', 'ds', 'category', 'mode', 'last_update', 'today_delta', 'row_count', 'state', 'owner']

const FILTER_KEYS = ['ds_id', 'category_id', 'update_mode', 'state', 'level', 'owner_id', 'keyword']
const colRef = ref<any>(null)
const visibleCols = ref<string[]>(storageGet<string[]>(COL_KEY, DEFAULT_COLUMNS))
const tableRef = ref<any>(null)
const selected = ref<any[]>([])
const editing = ref<any>(null)
const drawer = ref(false)
const importVisible = ref(false)
const exporting = ref(false)
const saving = ref(false)
const ownerDialog = ref(false)
const planDialog = ref(false)
const newOwnerId = ref<number>()
const batchRemark = ref('')
const planForm = reactive({ name: '每日巡检', cron_expr: '0 2 * * *' })
const sortState = reactive<{ sort: string; order: 'asc' | 'desc' | null }>({ sort: '', order: null })

const datasources = ref<any[]>([])
const users = ref<any[]>([])
const categories = ref<any[]>([])
const savedViews = ref<{ name: string; query: Record<string, any> }[]>(storageGet('dsj.resource.list.views', []))
const currentView = ref('')

const { loading, rows, total, query, load, reload, onSize, failed } = useListQuery<any>({
  url: '/resources',
  immediate: false,
  pageSize: 20,
})

const failedFlag = failed
const hasFilter = computed(() => FILTER_KEYS.some((k) => query[k] !== undefined && query[k] !== '' && query[k] !== null))

const subText = computed(() => {
  if (failedFlag.value) return '接口暂不可用，请稍后刷新'
  const parts = [`共 ${total.value} 个`]
  if (selected.value.length) parts.push(`已选 ${selected.value.length}`)
  return parts.join(' · ')
})

const emptyText = computed(() => {
  if (failedFlag.value) return '资源服务暂不可用，请稍后重试或联系管理员'
  return hasFilter.value ? '没有符合筛选条件的资源' : '还没有纳管资源，先导入或新建一个'
})

// 分类树
const categoryOptions = computed(() => categories.value)

watch(
  () => [route.query, route.fullPath] as const,
  () => {
    // 外部跳转带 keyword/create 等参数时回填
    queryToForm({ ...route.query } as any, FILTER_KEYS, query)
    if (route.query.create === '1') openCreate()
  },
  { immediate: true },
)

function categoryPath(id?: number | null): string {
  if (!id) return ''
  const map = new Map<number, any>()
  const walk = (nodes: any[], parents: string[]) => {
    for (const n of nodes) {
      map.set(n.id, [...parents, n.name])
      if (n.children) walk(n.children, [...parents, n.name])
    }
  }
  walk(categories.value, [])
  return (map.get(id) || []).join(' / ')
}

function fullName(row: any) {
  return row.schema_name ? `${row.schema_name}.${row.object_name}` : row.object_name || row.name || '-'
}

function show(key: string) {
  return visibleCols.value.includes(key) || key === 'name'
}

function refreshColumns(keys: string[]) {
  visibleCols.value = keys
  // 列变化后表格需要重算布局
  setTimeout(() => tableRef.value?.doLayout?.(), 0)
}

function rowClass({ row }: any) {
  if (row.state === 'alert') return 'row-alert'
  if (row.state === 'warn') return 'row-warn'
  if (row.enabled === false) return 'row-disabled'
  return ''
}

/** 筛选 -> 时，分页重置并把条件写回 URL（可分享/刷新保持） */
function applyFilter() {
  const q: Record<string, string> = {}
  for (const k of FILTER_KEYS) {
    const v = query[k]
    if (v !== undefined && v !== null && v !== '') q[k] = String(v)
  }
  router.replace({ path: route.path, query: q })
  reload()
}

function resetFilter() {
  for (const k of FILTER_KEYS) query[k] = undefined
  query.page = 1
  currentView.value = ''
  router.replace({ path: route.path, query: {} })
  load()
}

function onSort({ prop, order }: { prop: string | null; order: 'ascending' | 'descending' | null }) {
  sortState.sort = order ? (prop ?? '') : ''
  sortState.order = order === 'ascending' ? 'asc' : order === 'descending' ? 'desc' : null
  query.sort = order && prop ? `${order === 'descending' ? '-' : ''}${prop}` : undefined
  load()
}

/** 保存的视图 */
function saveView() {
  ElMessageBox.prompt('给当前筛选条件起个名字', '保存视图', {
    inputPlaceholder: '如：交易域-未更新',
    inputValidator: (v: string) => (!!v?.trim() ? true : '请输入名称'),
  })
    .then(({ value }) => {
      const name = value.trim()
      const q: Record<string, any> = {}
      for (const k of FILTER_KEYS) if (query[k] !== undefined && query[k] !== '') q[k] = query[k]
      const list = savedViews.value.filter((v) => v.name !== name)
      list.push({ name, query: q })
      savedViews.value = list.slice(-10)
      storageSet('dsj.resource.list.views', savedViews.value)
      currentView.value = name
      ElMessage.success('视图已保存')
    })
    .catch(() => {})
}

function applyView(name: string) {
  if (!name) return
  const v = savedViews.value.find((x) => x.name === name)
  if (!v) return
  for (const k of FILTER_KEYS) query[k] = v.query[k]
  applyFilter()
}

async function loadOptions() {
  const [ds, cats] = await Promise.all([
    safeGet<any[]>('/datasources', undefined, []),
    safeGet<any>('/categories', { flat: false }, []),
  ])
  datasources.value = Array.isArray(ds) ? ds : (ds as any)?.items || []
  categories.value = Array.isArray(cats) ? cats : (cats as any)?.items || []
  users.value = await fetchUserOptions()
}

function openCreate() {
  editing.value = null
  drawer.value = true
}

function openEdit(row: any) {
  editing.value = row
  drawer.value = true
}

function onSaved() {
  drawer.value = false
  load()
}

async function checkNow(row: any) {
  try {
    await post(`/resources/${row.id}/check-now`)
    ElMessage.success('已提交巡检任务')
  } catch {
    /* 错误已由 http 层 toast */
  }
}

async function onRowCommand(cmd: string, row: any) {
  if (cmd === 'detail') return router.push(`/resource/${row.id}`)
  if (cmd === 'edit') return openEdit(row)
  if (cmd === 'copy') {
    const ok = await copyText(fullName(row))
    return ElMessage[ok ? 'success' : 'warning'](ok ? '已复制表名' : '复制失败')
  }
  if (cmd === 'plan') return router.push(`/resource/plans?keyword=${encodeURIComponent(fullName(row))}`)
  if (cmd === 'toggle') {
    try {
      await post('/resources/batch', { ids: [row.id], action: row.enabled === false ? 'enable' : 'disable' })
      ElMessage.success(row.enabled === false ? '已启用' : '已停用')
      load()
    } catch {
      /* toast */
    }
    return
  }
  if (cmd === 'delete') {
    try {
      await ElMessageBox.confirm(`确认删除资源 ${fullName(row)}？删除后其巡检计划将同时失效。`, '删除资源', {
        type: 'warning',
        confirmButtonText: '删除',
        confirmButtonClass: 'el-button--danger',
      })
      await post('/resources/batch', { ids: [row.id], action: 'delete' }).catch(async () => {
        const { del } = await import('@/api/http')
        await del(`/resources/${row.id}`)
      })
      ElMessage.success('已删除')
      load()
    } catch {
      /* 取消或失败 */
    }
  }
}

function clearSelection() {
  tableRef.value?.clearSelection?.()
  selected.value = []
}

async function batch(action: string) {
  if (!selected.value.length) return
  const ids = selected.value.map((r) => r.id)
  saving.value = true
  try {
    await post('/resources/batch', { ids, action })
    ElMessage.success(`已${action === 'enable' ? '启用' : '停用'} ${ids.length} 个资源`)
    load()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

function batchSetOwner() {
  newOwnerId.value = undefined
  batchRemark.value = ''
  ownerDialog.value = true
}

async function doBatchOwner() {
  if (!newOwnerId.value) return ElMessage.warning('请选择负责人')
  saving.value = true
  try {
    await post('/resources/batch', {
      ids: selected.value.map((r) => r.id),
      action: 'set_owner',
      owner_id: newOwnerId.value,
      remark: batchRemark.value,
    })
    ElMessage.success('负责人已更新')
    ownerDialog.value = false
    load()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

function batchCreatePlan() {
  planForm.name = '每日巡检'
  planForm.cron_expr = '0 2 * * *'
  planDialog.value = true
}

async function doBatchPlan() {
  saving.value = true
  try {
    await post('/resources/batch', {
      ids: selected.value.map((r) => r.id),
      action: 'create_plan',
      plan: { name: planForm.name, cron_expr: planForm.cron_expr, timezone: 'Asia/Shanghai' },
    })
    ElMessage.success('巡检计划已创建')
    planDialog.value = false
    load()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

function exportParams() {
  const p: Record<string, unknown> = cleanParams({ ...query })
  delete p.page
  delete p.page_size
  return p
}

async function exportExcel() {
  await batchExport('all')
}

async function batchExport(cmd: string) {
  exporting.value = true
  const p = exportParams()
  const tip = ElMessage({ message: '正在生成导出文件…', type: 'info', duration: 0 })
  try {
    await download('/resources/export', p, `资源台账_${fmtTime(new Date().toISOString(), 'YYYYMMDD_HHmm')}.xlsx`)
    ElMessage.success('导出完成')
    void cmd
  } catch {
    ElMessage.error('导出失败，请稍后重试')
  } finally {
    tip.close()
    exporting.value = false
  }
}

onMounted(async () => {
  await loadOptions()
  // URL 回填后加载
  query.page = Number(route.query.page) || 1
  load()
})
</script>

<style scoped lang="scss">
.filter-bar { :deep(.el-form-item) { margin-bottom: 0; } }
.no-margin { margin-bottom: 0; }
.res-name { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.mode-tag { font-family: var(--dsj-font-mono); min-width: 22px; text-align: center; }
.est { margin-left: 2px; font-size: 12px; }
.more { cursor: pointer; color: var(--dsj-text-3); font-size: 15px; }
.more:hover { color: var(--dsj-primary); }
:deep(.row-alert) td:first-child { box-shadow: inset 3px 0 0 var(--dsj-danger); }
:deep(.row-warn) td:first-child { box-shadow: inset 3px 0 0 var(--dsj-warning); }
:deep(.row-disabled) { color: var(--dsj-text-3); }
:deep(.el-table__row) { cursor: default; }
</style>
