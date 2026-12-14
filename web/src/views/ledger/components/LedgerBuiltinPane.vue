<template>
  <div class="builtin-pane">
    <!--
      meta 加载失败：**不静默空白**（对齐 stores/menu.ts 的 FALLBACK_NAV 做法）。
      红色横幅常驻 + 用本地兜底（标题/列）继续显示，用户能一眼看出"这是兜底列，不是真实字段"。
    -->
    <el-alert v-if="metaError" type="error" :closable="false" show-icon class="mb-12" :title="`台账元数据加载失败：${metaError}`">
      <template #default>
        <div class="meta-error-body">
          <span>
            当前显示的是<b>本地兜底</b>（标题与列可能与实际不符；新建 / 导入 / 导出已禁用）。
            请检查网络或权限后重试；仍失败请联系管理员。
          </span>
          <el-button size="small" type="primary" plain :loading="metaLoading" @click="loadMeta">重试加载</el-button>
        </div>
      </template>
    </el-alert>

    <!-- 筛选条（meta.fields[].filterable 生成） -->
    <LedgerFilterBar :fields="filterFields" :filters="filters" @search="applyFilter" @reset="resetFilter" />

    <!--
      批量操作栏：**常驻**（未勾选时按钮禁用，**不用 v-if 在勾选变化时显隐**，否则会闪）。
      勾选变化**只改 disabled，不发请求、不进 loading**，见 onSelectionChange。

      栏内的 `v-if="meta?.taskLink"` / `v-if="canDelete"` 是**权限与台账能力**判定
      （meta 到达后就不再变），与"勾选状态"无关，因此不会因勾选/取消勾选而闪。
    -->
    <div class="batch-bar">
      <span class="count">已选 {{ selected.length }} 项</span>
      <el-button size="small" :disabled="!selected.length || !canExport" :loading="exporting" @click="doExport(selected.map((r) => r.id))">
        导出选中
      </el-button>
      <el-button
        v-if="meta?.taskLink"
        size="small"
        :disabled="!selected.length || !canWrite || bulkLinking"
        :loading="bulkLinking"
        @click="openBulkLink"
      >
        挂接任务
      </el-button>
      <el-button
        size="small"
        type="danger"
        plain
        v-if="canDelete"
        :disabled="!selected.length || batchDeleting"
        :loading="batchDeleting"
        @click="batchDelete"
      >
        批量删除
      </el-button>
      <div class="spacer" />
      <el-link v-if="selected.length" :underline="false" class="text-3" @click="clearSelection">取消选择</el-link>
      <span v-else class="text-3 text-12">勾选左侧复选框后可批量导出 / 挂接 / 删除</span>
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
        @selection-change="onSelectionChange"
        @sort-change="onSort"
        @row-click="onRowClick"
      >
        <el-table-column type="selection" width="44" reserve-selection />

        <!-- 所有业务列都由 meta.fields 生成（顺序 = 后端列顺序 = 导出列顺序） -->
        <el-table-column
          v-for="f in fields"
          :key="f.key"
          :prop="f.key"
          :label="f.label"
          :min-width="colWidth(f)"
          :sortable="f.sortable ? 'custom' : false"
          :align="f.kind === 'int' ? 'right' : 'left'"
          show-overflow-tooltip
        >
          <template #header>
            <span class="col-head">
              {{ f.label }}
              <el-tooltip v-if="f.hint && !isDerived(f.kind)" :content="f.hint" placement="top">
                <el-icon class="col-hint"><InfoFilled /></el-icon>
              </el-tooltip>
            </span>
          </template>
          <template #default="{ row }">
            <!-- 派生列 ① 单个任务 -->
            <template v-if="f.kind === 'link'">
              <el-link v-if="(row.tasks || [])[0]" type="primary" :underline="false" @click.stop="openTask(row.tasks[0].id)">
                {{ (row.tasks || [])[0].task_no || (row.tasks || [])[0].title || '任务' }}
              </el-link>
              <span v-else class="text-3">未挂接</span>
            </template>

            <!-- 派生列 ② 多任务：**最多显示 2 条 + N**，tooltip 展示全部；每条可点跳 /task/{id} -->
            <template v-else-if="f.kind === 'multilink'">
              <span v-if="!rowTasks(row).length" class="text-3">未挂接</span>
              <span v-else class="multi-link">
                <template v-for="t in rowTasks(row).slice(0, 2)" :key="t.id">
                  <el-link type="primary" :underline="false" class="multi-item" @click.stop="openTask(t.id)">
                    {{ t.task_no || t.title || `#${t.id}` }}
                  </el-link>
                </template>
                <el-tooltip v-if="rowTasks(row).length > 2" placement="top">
                  <template #content>
                    <div class="tip-list">
                      <div v-for="t in rowTasks(row)" :key="t.id">{{ t.task_no || `#${t.id}` }} · {{ t.title || '' }}</div>
                    </div>
                  </template>
                  <el-link type="primary" :underline="false" class="multi-item" @click.stop="openTask(rowTasks(row)[2].id)">
                    +{{ rowTasks(row).length - 2 }}
                  </el-link>
                </el-tooltip>
                <el-tag v-if="row.task_dead_count" size="small" type="info" effect="plain" class="ml-4">
                  {{ row.task_dead_count }} 个已删除
                </el-tag>
              </span>
            </template>

            <!-- choice：中文（后端 `{key}_label`）+ 原码值 tooltip（F1：不只给代号） -->
            <template v-else-if="f.kind === 'choice'">
              <el-tooltip v-if="row[f.key]" :content="`码值：${row[f.key]}${f.hint ? ' · ' + f.hint : ''}`" placement="top">
                <el-tag size="small" effect="plain">{{ fieldText(row, f) }}</el-tag>
              </el-tooltip>
              <span v-else class="text-3">{{ EMPTY_TEXT }}</span>
            </template>

            <!-- bool：容忍 1/0（不同数据库驱动对 TINYINT/bool 的返回形态不同） -->
            <template v-else-if="f.kind === 'bool'">
              <el-tag v-if="asBool(row[f.key]) === true" size="small" type="success" effect="plain">是</el-tag>
              <el-tag v-else-if="asBool(row[f.key]) === false" size="small" type="info" effect="plain">否</el-tag>
              <span v-else class="text-3">{{ EMPTY_TEXT }}</span>
            </template>

            <!-- int：千分位 -->
            <span v-else-if="f.kind === 'int'" class="num">{{ row[f.key] === null || row[f.key] === undefined ? EMPTY_TEXT : fmtNumber(row[f.key] as number) }}</span>

            <!-- 其它（str/text/date/datetime/派生）：统一走 fieldText（时间列用 `_on`，不做时区换算） -->
            <span v-else>{{ fieldText(row, f) }}</span>
          </template>
        </el-table-column>

        <!-- 固定右侧：挂接数 + 操作（不随 meta 变化，保证"编辑/删除"永远找得到） -->
        <el-table-column v-if="meta?.taskLink" label="任务数" width="88" align="center">
          <template #default="{ row }">
            <el-tooltip placement="top">
              <template #content>
                <div v-if="rowTasks(row).length" class="tip-list">
                  <div v-for="t in rowTasks(row)" :key="t.id">{{ t.task_no || `#${t.id}` }} · {{ t.title || '' }}</div>
                </div>
                <span v-else>未挂接任务</span>
              </template>
              <span :class="row.task_count ? 'num' : 'text-3'">
                {{ row.task_count ?? rowTasks(row).length }} / {{ meta.taskLink.limit }}
              </span>
            </el-tooltip>
          </template>
        </el-table-column>

        <el-table-column label="维护信息" width="170">
          <template #default="{ row }">
            <div class="text-12">
              <span class="text-3">{{ row.updated_by_name || row.created_by_name || '—' }}</span>
              <span class="text-3"> · </span>
              <span class="text-2">{{ fmtTime(row.updated_at || row.created_at) }}</span>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <div class="row-actions">
              <el-link type="primary" :underline="false" @click.stop="openEdit(row)">编辑</el-link>
              <el-link
                type="danger"
                :underline="false"
                v-if="canDelete"
                @click.stop="removeRow(row)"
              >
                删除
              </el-link>
            </div>
          </template>
        </el-table-column>

        <template #empty>
          <EmptyState :description="emptyText">
            <el-button v-if="failed && !metaError" type="primary" @click="load">重试</el-button>
            <el-button v-else-if="hasFilter" @click="resetFilter">清除筛选条件</el-button>
            <el-button v-else-if="canWrite" type="primary" @click="openCreate">新建一条</el-button>
          </EmptyState>
        </template>
      </el-table>

      <div class="pager">
        <span class="pager-tip">
          共 {{ total }} 条{{ selected.length ? ` · 已选 ${selected.length}` : '' }}
          <template v-if="meta?.taskLink && rows.length"> · 本页挂接 {{ linkedOfPage }} 条</template>
        </span>
        <el-pagination
          v-model:current-page="query.page"
          v-model:page-size="query.page_size"
          :total="total"
          :page-sizes="[20, 50, 100, 200]"
          layout="sizes, prev, pager, next, jumper"
          background
          @current-change="onPage"
          @size-change="onSize"
        />
      </div>
    </div>

    <!-- 新建 / 编辑 -->
    <LedgerFormDrawer v-model="formVisible" :meta="meta" :row="editingRow" @saved="onSaved" />

    <!-- 导入 -->
    <LedgerImportDialog v-model="importVisible" :meta="meta" @done="load" />

    <!-- 批量挂接任务（勾选多行 → 挂到**同一个**任务；后端 bulk-link 逐条独立，单条失败不影响其它条） -->
    <el-dialog v-model="bulkLinkVisible" :title="`把选中的 ${selected.length} 条记录挂接到同一个任务`" width="600px" :close-on-click-modal="false">
      <el-alert v-if="meta?.taskLink" type="info" :closable="false" show-icon class="mb-12">
        <template #default>
          只允许挂接分类为「{{ meta.taskLink.categoryName || meta.taskLink.categoryCode }}」的任务。
          每条记录最多挂 {{ meta.taskLink.limit }} 个：**已挂满该任务的记录会被跳过**（逐条独立，不影响其它条）。
          请选择 <b>1 个</b>任务（批量挂接语义是"挂到同一个任务"）。
        </template>
      </el-alert>
      <LedgerTaskPicker v-model="bulkLinkTaskIds" :meta="meta" :max="1" placeholder="搜索任务编号或标题（单选）" />
      <template #footer>
        <el-button @click="bulkLinkVisible = false">取消</el-button>
        <el-button type="primary" :disabled="bulkLinkTaskIds.length !== 1" :loading="bulkLinking" @click="doBulkLink">
          挂接
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { InfoFilled } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import {
  asBool,
  bulkLink,
  EMPTY_TEXT,
  exportRows,
  fieldText,
  getMeta,
  isDerived,
  list,
  remove,
  type LedgerFieldMeta,
  type LedgerMeta,
  type LedgerRow,
} from '@/api/ledger'
import EmptyState from '@/components/common/EmptyState.vue'
import { useAuthStore } from '@/stores/auth'
import { fmtNumber, fmtTime } from '@/utils/format'
import LedgerFilterBar from '@/views/ledger/components/LedgerFilterBar.vue'
import LedgerFormDrawer from '@/views/ledger/components/LedgerFormDrawer.vue'
import LedgerImportDialog from '@/views/ledger/components/LedgerImportDialog.vue'
import LedgerTaskPicker from '@/views/ledger/components/LedgerTaskPicker.vue'
import type { PaneHeader } from '@/views/ledger/components/paneHeader'

/**
 * 内置台账面板（docs/31 P4）：原来 `LedgerPage.vue` 的**全部内容，原样搬到这里**。
 *
 * 为什么要拆：`LedgerPage.vue` 现在是"宿主台账 + 挂在本页的动态台账"的 **Tab 容器**，
 * 内置台账成为第一个 Tab 的内容。拆出来还有一个副作用（好事）：
 * 内置台账的行为改不动了 —— 它不再知道 Tab 的存在，`test_edit_contract` 与既有台账回归都不受影响。
 *
 * 拆出去的东西**只有两样**：
 * 1. `PageContainer`（标题由容器按当前 Tab 渲染，避免嵌套两层页头）；
 * 2. 页头那 4 个按钮（刷新 / 导入 / 导出 / 新建）—— 它们的**状态与行为仍在本组件**
 *    （`meta` / 权限 / `exporting` 都在这儿），通过文件末尾的 `defineExpose` 交给容器摆放。
 *
 * 页面渲染的**一切**（列、表单、筛选控件、校验、下拉选项、默认排序、挂接上限）依旧来自
 * `GET /ledger/meta/{code}`；前端不认识任何一张具体台账。
 */
const props = defineProps<{ code: string }>()

const router = useRouter()

/**
 * 兜底态用的"必然不存在"的权限码：让任何按码判定的地方都判为无权限（不误放权）。
 * 不用 `null`/`''`，是为了万一被拿去当字符串比较时也不会意外命中空码。
 */
const HIDDEN_PERM = '__ledger_meta_not_ready__'

/* ====================================================================== 元数据 */
const meta = ref<LedgerMeta | null>(null)
const metaLoading = ref(false)
const metaError = ref('')

/**
 * 本地兜底元数据（对齐 `stores/menu.ts` 的 `FALLBACK_NAV`）。
 *
 * **只保证"标题 + 能显示"**：真字段只能从后端来，所以这里给 `id` 作为唯一列，
 * 并把 `taskLink` 置空（没拿到真实字段前不渲染挂接 UI，避免提交不存在的 key → 422）。
 * 关键是**不静默空白**：用户能看到红色横幅 + 一个可用的"刷新"。
 */
function fallbackMeta(code: string): LedgerMeta {
  return {
    code,
    title: '台账',
    base_path: '',
    defaultSort: '-id',
    pageKey: '',
    fields: [
      { key: 'id', label: 'ID', kind: 'int', required: false, filterable: false, sortable: false, searchable: false, importable: false, exportable: false, textExport: false, hint: '记录主键（元数据不可用时的兜底列）', redacted: false },
      { key: 'updated_at', label: '更新时间', kind: 'datetime', required: false, filterable: false, sortable: false, searchable: false, importable: false, exportable: false, textExport: false, hint: '最近一次修改时间（元数据不可用时的兜底列）', redacted: false },
    ],
    taskLink: null,
    // 兜底态**不给任何操作权限**：按钮由 can* 系列 computed 判为 false 而隐藏
    permissions: { read: HIDDEN_PERM, write: HIDDEN_PERM, delete: HIDDEN_PERM, import: HIDDEN_PERM, export: HIDDEN_PERM },
  }
}

const fields = computed<LedgerFieldMeta[]>(() => meta.value?.fields || [])
/** 筛选字段：filterable 且非 text（与后端 `collect_filters()` 同口径） */
const filterFields = computed(() => fields.value.filter((f) => f.filterable && !isDerived(f.kind)))
const pageTitle = computed(() => meta.value?.title || '台账')

/**
 * 权限门禁（三层模型的**操作层**：`ledger_delivery:write` 这类码由 spec 生成，随 meta 下发）。
 *
 * ⚠️ **本轮踩过的坑，务必保留 v-if 写法**：`v-has-perm` 指令只在 `mounted` 时执行一次且**没有 `updated`**，
 * 不满足就把元素从 DOM **永久移除**。meta 是异步到的 —— 如果用
 * `v-has-perm="meta?.permissions.write"`，首帧读到 `undefined` → 指令把按钮删掉 →
 * meta 到了也不会长回来（用户永远看不到"新建/导入/导出"，且没有任何报错）。
 * 所以这里用 **computed + v-if 响应式判定**，不用该指令。
 */
const auth = useAuthStore()
const canWrite = computed(() => can(meta.value?.permissions.write))
const canImport = computed(() => can(meta.value?.permissions.import))
const canExport = computed(() => can(meta.value?.permissions.export))
const canDelete = computed(() => can(meta.value?.permissions.delete))

function can(code?: string): boolean {
  // 兜底态 / meta 未到：base_path 为空 → 一律不显示操作入口（宁可不给，也不误放权）
  if (!code || !meta.value?.base_path) return false
  return auth.hasAction(code)
}

async function loadMeta() {
  metaLoading.value = true
  metaError.value = ''
  try {
    const res = await getMeta(props.code)
    // 防御：后端没给字段时不覆盖成"空表"，直接用兜底 + 横幅
    if (!res?.fields?.length) throw new Error('元数据缺少字段定义')
    meta.value = res
    sort.value = res.defaultSort || ''
    await load()
  } catch (e) {
    metaError.value = (e as { response?: { data?: { message?: string } }; message?: string })?.response?.data?.message || (e as Error)?.message || '未知错误'
    meta.value = fallbackMeta(props.code)
    // 兜底态仍尝试拉一次列表（base_path 为空时不发请求，避免打到错误路径）
    rows.value = []
    total.value = 0
  } finally {
    metaLoading.value = false
  }
}

/* ====================================================================== 列表 */
const loading = ref(false)
const failed = ref(false)
const rows = ref<LedgerRow[]>([])
const total = ref(0)
const selected = ref<LedgerRow[]>([])
const tableRef = ref<{ clearSelection?: () => void; doLayout?: () => void }>()
const filters = reactive<Record<string, unknown>>({})
const sort = ref('')
const query = reactive<{ page: number; page_size: number }>({ page: 1, page_size: 20 })

const hasFilter = computed(() => Object.values(filters).some((v) => v !== undefined && v !== null && v !== ''))
const linkedOfPage = computed(() => rows.value.reduce((n, r) => n + (Number(r.task_count) || 0), 0))
const subText = computed(() => {
  if (metaError.value) return '元数据不可用 · 使用本地兜底列'
  if (failed.value) return '列表加载失败，请重试'
  const parts = [`共 ${total.value} 条`]
  if (selected.value.length) parts.push(`已选 ${selected.value.length}`)
  return parts.join(' · ')
})
const emptyText = computed(() => {
  if (failed.value) return '列表加载失败，请稍后重试'
  if (hasFilter.value) return '没有符合筛选条件的记录'
  return '还没有记录，新建或导入一条开始'
})

/**
 * 把筛选 + 排序 + 分页拼成后端参数（空值不发送，避免 `field=` 把条件写死）。
 *
 * @param withPaging 列表请求要分页；**导出不要**（导出接口只认筛选 + sort + ids，
 *                   多出来的 page/page_size 虽然被忽略，但会让 `?ids=` 之外的语义变模糊）
 */
function buildParams(withPaging = true): Record<string, unknown> {
  const p: Record<string, unknown> = withPaging ? { page: query.page, page_size: query.page_size } : {}
  for (const [k, v] of Object.entries(filters)) {
    if (v === undefined || v === null || v === '') continue
    p[k] = v
  }
  if (sort.value) p.sort = sort.value
  return p
}

let seq = 0
async function load() {
  if (!meta.value?.base_path) {
    // 元数据没拿到（兜底态）：不发请求，避免打到错误路径造成"假空列表"
    rows.value = []
    total.value = 0
    return
  }
  const my = ++seq
  loading.value = true
  failed.value = false
  try {
    const res = await list(meta.value, buildParams() as never)
    if (my !== seq) return // 竞态：丢弃过期响应
    rows.value = res.items || []
    total.value = res.total || 0
  } catch {
    if (my !== seq) return
    rows.value = []
    total.value = 0
    failed.value = true
  } finally {
    if (my === seq) loading.value = false
  }
}

/**
 * 勾选随"查询条件变化"清空。
 *
 * 表格用了 `reserve-selection`（翻页保留勾选，方便跨页批量导出），代价是：
 * **换筛选条件后，旧勾选会残留**——用户以为只选中了"未更新"的记录，实际还带着上一批 id，
 * 批量删除/导出会把不相关的记录一起处理。所以凡是改变结果集的操作（筛选/排序/翻页/改页大小），
 * 一律先清勾选。
 */
function clearSelectionAndLoad(reload = true) {
  clearSelection()
  if (reload) load()
}

function applyFilter() {
  query.page = 1
  clearSelectionAndLoad()
}

function resetFilter() {
  for (const k of Object.keys(filters)) delete filters[k]
  query.page = 1
  clearSelectionAndLoad()
}

function onSize() {
  query.page = 1
  clearSelectionAndLoad()
}

function onPage() {
  // 翻页**保留**勾选（这正是 reserve-selection 的用途：跨页批量导出）
  load()
}

function onSort({ prop, order }: { prop: string | null; order: 'ascending' | 'descending' | null }) {
  sort.value = order && prop ? `${order === 'descending' ? '-' : ''}${prop}` : meta.value?.defaultSort || ''
  query.page = 1
  load()
}

/**
 * 勾选变化：**只更新已选集合，不做任何请求 / 重渲染级联**。
 *
 * 批量栏**常驻**（未勾选时按钮禁用），勾选只让按钮在 disabled ↔ enabled 间切换，
 * **不需要、也不允许**在这里进 loading —— 否则每勾一次按钮都先变灰再恢复（闪）。
 * 也正因为不请求，`AGENTS.md §5` 说的"首次 loading、之后静默"在这里天然成立：
 * 本页没有勾选触发的 precheck 请求（后端也没有该接口）。
 */
function onSelectionChange(v: LedgerRow[]) {
  selected.value = v
}

function clearSelection() {
  tableRef.value?.clearSelection?.()
  selected.value = []
}

/**
 * 行点击进"编辑"。
 *
 * ⚠️ **必须排除勾选列**：`column.type === 'selection'` 时直接返回，
 * 否则点勾选框会触发整行点击（批量勾选根本没法用，AGENTS.md §5 记录过）。
 */
function onRowClick(row: LedgerRow, column?: { type?: string }) {
  if (column?.type === 'selection') return
  openEdit(row)
}

function rowClass({ row }: { row: LedgerRow }) {
  return Number(row.task_dead_count) > 0 ? 'row-warn-dead' : ''
}

/** 列宽：按 kind 与标签长度给个稳定值（不随数据跳动） */
function colWidth(f: LedgerFieldMeta): number {
  if (f.kind === 'multilink') return 240
  if (f.kind === 'link') return 170
  if (f.kind === 'text') return 220
  if (f.kind === 'date') return 116
  if (f.kind === 'datetime') return 156
  if (f.kind === 'int') return 110
  if (f.kind === 'bool') return 88
  if (f.kind === 'choice') return 130
  return Math.min(260, Math.max(120, f.label.length * 18 + 60))
}

/** 行的挂接任务（`tasks` 由后端 `task_link.links_of()` 装配，禁止前端另行拉取） */
function rowTasks(row: LedgerRow) {
  return (row.tasks || []).filter((t) => !!t)
}

function openTask(taskId: number) {
  router.push(`/task/${taskId}`)
}

/* ====================================================================== 新建 / 编辑 / 删除 */
const formVisible = ref(false)
const editingRow = ref<LedgerRow | null>(null)

function openCreate() {
  editingRow.value = null
  formVisible.value = true
}

function openEdit(row: LedgerRow) {
  // 列表行已经带齐全部字段（后端 serialize_many），不需要再请求详情
  editingRow.value = row
  formVisible.value = true
}

function onSaved() {
  load()
}

async function removeRow(row: LedgerRow) {
  if (!meta.value || meta.value.base_path === '') return
  try {
    await ElMessageBox.confirm('确认删除该记录？删除后不可恢复（关联的任务挂接会一并解除，任务本身不受影响）。', '删除记录', {
      type: 'warning',
      confirmButtonText: '删除',
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }
  try {
    await remove(meta.value, row.id)
    ElMessage.success('已删除')
    load()
  } catch {
    /* toast */
  }
}

const batchDeleting = ref(false)
async function batchDelete() {
  if (!meta.value || !selected.value.length) return
  const ids = selected.value.map((r) => r.id)
  try {
    await ElMessageBox.confirm(`确认删除选中的 ${ids.length} 条记录？删除后不可恢复。`, '批量删除', {
      type: 'warning',
      confirmButtonText: `删除 ${ids.length} 条`,
      confirmButtonClass: 'el-button--danger',
    })
  } catch {
    return
  }
  batchDeleting.value = true
  // 后端没有"批量删除"接口（只有 bulk-link），逐条删；**单条失败不影响其它条**
  let ok = 0
  const errors: string[] = []
  for (const id of ids) {
    try {
      await remove(meta.value, id)
      ok++
    } catch (e) {
      errors.push(`#${id}：${(e as { response?: { data?: { message?: string } } })?.response?.data?.message || '删除失败'}`)
    }
  }
  batchDeleting.value = false
  if (ok) ElMessage.success(`已删除 ${ok} 条`)
  if (errors.length) ElMessage.error({ message: `${errors.length} 条删除失败：${errors.slice(0, 3).join('；')}`, showClose: true, duration: 8000 })
  clearSelection()
  load()
}

/* ====================================================================== 导出 */
const exporting = ref(false)
async function doExport(ids?: number[]) {
  if (!meta.value || !meta.value.base_path) return
  exporting.value = true
  const tip = ElMessage({ message: '正在生成导出文件…', type: 'info', duration: 0 })
  try {
    // 导出复用列表的同一套筛选（后端 build_query 同源，不信任前端）；不带分页参数
    await exportRows(meta.value, buildParams(false) as never, ids)
    ElMessage.success('导出完成')
  } catch (e) {
    // http 层对 HTTP 错误已 toast；这里兜底"200 但后端返回了 JSON 错误"的情况由 download() 处理
    const msg = (e as { response?: { data?: { message?: string } } })?.response?.data?.message
    if (msg) ElMessage.error(msg)
  } finally {
    tip.close()
    exporting.value = false
  }
}

/* ====================================================================== 批量挂接任务 */
const bulkLinkVisible = ref(false)
const bulkLinkTaskIds = ref<number[]>([])
const bulkLinking = ref(false)

function openBulkLink() {
  bulkLinkTaskIds.value = []
  bulkLinkVisible.value = true
}

async function doBulkLink() {
  if (!meta.value || !selected.value.length || bulkLinkTaskIds.value.length !== 1) return
  const ids = selected.value.map((r) => r.id)
  bulkLinking.value = true
  try {
    // 后端**逐条独立**（每条一个 savepoint）：单条失败进 failed_items，不影响其它条
    const res = await bulkLink(meta.value, ids, bulkLinkTaskIds.value[0])
    const okCount = res.succeeded?.length || 0
    const fails = res.failed_items || []
    if (okCount) ElMessage.success(`已挂接 ${okCount} 条`)
    if (fails.length) {
      ElMessage.error({
        message: `${fails.length} 条未挂接：${fails.slice(0, 3).map((f) => `#${f.id} ${f.message}`).join('；')}`,
        showClose: true,
        duration: 8000,
      })
    }
    bulkLinkVisible.value = false
    clearSelection()
    load()
  } catch {
    /* toast */
  } finally {
    bulkLinking.value = false
  }
}

/* ====================================================================== 生命周期 */
const importVisible = ref(false)

// code 变化（同一组件被不同路由复用）时重载：不 watch 会一直显示上一张台账的数据
watch(
  () => props.code,
  () => {
    meta.value = null
    for (const k of Object.keys(filters)) delete filters[k]
    query.page = 1
    clearSelection()
    loadMeta()
  },
)

onMounted(loadMeta)

/* ====================================================================== 页头上提（docs/31 P4） */
/**
 * 页头状态快照：**只读**，由 `LedgerPage.vue` 渲染标题/副标题与 4 个按钮。
 *
 * 权限在这里算（`meta.permissions` 在本组件），容器不重复请求 meta、不重复判权限。
 */
const state = computed<PaneHeader>(() => ({
  title: pageTitle.value,
  sub: subText.value,
  loading: loading.value,
  exporting: exporting.value,
  canWrite: canWrite.value,
  canImport: canImport.value,
  canExport: canExport.value,
}))

defineExpose({
  state,
  /** 页头「刷新」= 重载列表（与改造前 `@click="load"` 同口径，不重拉 meta） */
  reload: load,
  openCreate,
  openImport: () => {
    importVisible.value = true
  },
  /** 页头「导出」= 当前筛选下全量导出（不带勾选 ids，与改造前同口径） */
  exportNow: () => doExport(),
  // 兼容旧调用点（`defineExpose({ load, meta })`）
  load,
  meta,
})
</script>

<style scoped>
.meta-error-body {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.col-head {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.col-hint {
  color: var(--dsj-text-3);
  font-size: 12px;
  cursor: help;
}
.multi-link {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-wrap: nowrap;
}
.multi-item {
  font-size: 13px;
  white-space: nowrap;
}
.ml-4 {
  margin-left: 4px;
}
.tip-list {
  max-height: 240px;
  overflow: auto;
  line-height: 20px;
}
:deep(.row-warn-dead) td:first-child {
  box-shadow: inset 3px 0 0 var(--dsj-warning);
}
:deep(.el-table__row) {
  cursor: pointer;
}
</style>
