<template>
  <div class="dyn-pane">
    <!--
      数据源停用 / 连接失败 / SQL 报错：**只在本 Tab 内报错**（A12）。
      宿主台账与其它动态 Tab 完全不受影响；这里常驻红条 + 重试，不弹一次就消失的 toast。
    -->
    <el-alert v-if="error" class="mb-12" type="error" :closable="false" show-icon :title="`数据加载失败：${error}`">
      <template #default>
        <div class="alert-body">
          <span>该动态台账绑定的数据源可能已停用或连接失败；本页其它台账不受影响。</span>
          <el-button size="small" type="primary" plain :loading="loading" @click="reload">重试</el-button>
        </div>
      </template>
    </el-alert>

    <!-- 行数顶到上限：橙条（不是错误，是"只能给你这么多"） -->
    <el-alert
      v-if="capped"
      class="mb-12"
      type="warning"
      :closable="false"
      show-icon
      :title="`结果超过 ${effMax} 行，仅显示前 ${effMax} 行`"
      description="这是该台账的单页行数上限（管理员在「台账设置」里配的 max_rows，硬顶 5000 行）。请用筛选条件缩小范围，或直接导出。"
    />

    <!--
      筛选条：**只渲染 `filter_mode != none` 的可见列**（与后端 `build_filters()` 同口径：
      没配筛选的列，服务端也不认，前端不画控件）。
    -->
    <div v-if="filterCols.length" class="toolbar filter-bar">
      <template v-for="c in filterCols" :key="c.alias">
        <!-- 时间列：**区间**（后端半开区间，`to` 当天也算；两个输入框容易漏掉 23:59） -->
        <div v-if="isTimeKind(c.kind)" class="range">
          <span class="range-label">{{ c.label }}</span>
          <el-date-picker
            v-model="cond[c.alias].range"
            type="daterange"
            value-format="YYYY-MM-DD"
            start-placeholder="起始日期"
            end-placeholder="结束日期"
            unlink-panels
            clearable
            style="width: 250px"
            @change="search"
          />
        </div>

        <!--
          布尔：是 / 否（**空 = 不筛**，不塞一个"全部"选项去混淆）。
          值用字符串 `"true"/"false"` 而不是布尔：`el-select` 的 `modelValue` 不接受布尔，
          而后端 `_as_bool()` 本来就认 `true/false` 这两个词（§5.4）。
        -->
        <el-select
          v-else-if="c.kind === 'bool'"
          v-model="cond[c.alias].v"
          :placeholder="c.label"
          clearable
          style="width: 110px"
          @change="search"
        >
          <el-option label="是" value="true" />
          <el-option label="否" value="false" />
        </el-select>

        <!-- 字符串 / 数字：单值（`like` = 模糊，`exact` = 等值，占位符里说清楚） -->
        <el-input
          v-else
          v-model="cond[c.alias].v"
          :placeholder="c.filter_mode === 'like' ? `${c.label}（包含）` : `${c.label}（精确匹配）`"
          clearable
          style="width: 160px"
          @keyup.enter="search"
          @clear="search"
        />
      </template>

      <el-button :icon="Search" @click="search">查询</el-button>
      <el-button text :icon="RefreshLeft" @click="resetFilter">重置</el-button>

      <div class="spacer" />
      <span class="text-3 text-12">{{ sortTip }}</span>
    </div>

    <!--
      批量操作栏：与宿主台账「导出选中」一致（常驻，未勾选时按钮禁用）。
      动态台账无主键：勾选行按「当前筛选+排序结果里的全局行号」定位，后端导出时按同序挑行。
    -->
    <div class="batch-bar">
      <span class="count">已选 {{ selected.length }} 项</span>
      <el-button
        size="small"
        :disabled="!selected.length || !canExport"
        :loading="exporting"
        @click="exportSelected"
      >
        导出选中
      </el-button>
      <div class="spacer" />
      <el-link v-if="selected.length" :underline="false" class="text-3" @click="clearSelection">取消选择</el-link>
      <span v-else class="text-3 text-12">勾选左侧复选框后可按当前筛选导出选中数据</span>
    </div>

    <!-- 表格：列全部来自 `tab.columns`（`visible=1`），顺序 = 后端 `sort` -->
    <div class="card no-pad">
      <el-table
        ref="tableRef"
        v-loading="loading"
        :data="rows"
        :row-key="rowKeyOf"
        size="default"
        @selection-change="onSelectionChange"
        @sort-change="onSort"
      >
        <el-table-column type="selection" width="44" reserve-selection />
        <el-table-column
          v-for="c in tableCols"
          :key="c.alias"
          :prop="c.alias"
          :label="c.label"
          :min-width="colWidth(c)"
          :sortable="c.sortable ? 'custom' : false"
          :align="isNumKind(c.kind) || c.kind === 'bool' ? 'right' : 'left'"
          show-overflow-tooltip
        >
          <template #header>
            <span class="col-head">
              {{ c.label }}
              <el-tooltip v-if="c.hint" :content="c.hint" placement="top">
                <el-icon class="col-hint"><InfoFilled /></el-icon>
              </el-tooltip>
            </span>
          </template>
          <template #default="{ row }">
            <el-tag v-if="c.kind === 'bool'" size="small" :type="row[c.alias] === true ? 'success' : 'info'" effect="plain">
              {{ row[c.alias] === true ? '是' : row[c.alias] === false ? '否' : EMPTY_TEXT }}
            </el-tag>
            <span v-else-if="isNumKind(c.kind)" class="num">{{ display(row[c.alias], c) }}</span>
            <span v-else>{{ display(row[c.alias], c) }}</span>
          </template>
        </el-table-column>

        <template #empty>
          <EmptyState :description="emptyText">
            <el-button v-if="error" type="primary" @click="reload">重试</el-button>
            <el-button v-else-if="hasFilter" @click="resetFilter">清除筛选条件</el-button>
          </EmptyState>
        </template>
      </el-table>

      <!-- 分页：**不显示总页数**（总数要扫全表，默认不算）——「查看总数」是显式动作 -->
      <div class="pager">
        <span class="pager-tip">
          第 {{ page }} 页 · 本页 {{ rows.length }} 行
          <template v-if="total !== null"> · 共 {{ fmtNumber(total) }} 条</template>
          <template v-else-if="countSkipped"> · 总数未知（统计失败）</template>
          <el-link v-else :underline="false" type="primary" class="ml-8" @click="loadTotal">查看总数</el-link>
          <template v-if="elapsed"> · {{ elapsed }}ms</template>
        </span>
        <el-select v-model="pageSize" style="width: 120px" @change="onSize">
          <el-option v-for="s in PAGE_SIZES" :key="s" :label="`${s} 行/页`" :value="s" />
        </el-select>
        <el-button :disabled="page <= 1 || loading" @click="goPage(page - 1)">上一页</el-button>
        <el-button :disabled="!hasMore || loading" @click="goPage(page + 1)">下一页</el-button>
      </div>
    </div>

    <!-- 后端给的提示（未知筛选列 / 总数统计失败 …）：不打断操作，折叠在底部 -->
    <el-alert v-if="warnings.length" class="mt-12" type="info" :closable="false" show-icon title="提示">
      <ul class="warn-list">
        <li v-for="(w, i) in warnings" :key="i">{{ w }}</li>
      </ul>
    </el-alert>
  </div>
</template>

<script setup lang="ts">
import { InfoFilled, RefreshLeft, Search } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'

import { EMPTY_TEXT, isTimeKind } from '@/api/ledger'
import {
  buildFilterPayload,
  exportDynamicRows,
  queryDynamicRows,
  type DynamicFilterCond,
  type DynamicTabColumn,
  type LedgerTabDynamic,
} from '@/api/ledgerTabs'
import EmptyState from '@/components/common/EmptyState.vue'
import { fmtNumber } from '@/utils/format'
import type { PaneHeader } from '@/views/ledger/components/paneHeader'

/**
 * 动态台账面板（docs/31 §8.3）：一张只读 SQL 台账，作为宿主台账页面里的一个 Tab。
 *
 * ## 禁止项（R10 / A9）
 *
 * **无**新建 / 编辑 / 删除 / 导入按钮，**无**行操作列，**无**行点击跳转。
 * 只有 查询 / 重置 / 刷新 / 导出。数据来自 `GET {base}/dynamic/{code}/rows`（后端只读闸门），
 * 前端**绝不**连数据源。
 *
 * ## 三个容易做错的地方
 *
 * 1. **筛选值要 JSON 字符串**（`filters={"a":{"v":1}}`），不是对象 —— 见 `buildFilterPayload()`；
 *    空值不进 JSON，否则会变成 `a = ''` 查不到任何行。
 * 2. **总数默认不算**（`COUNT(*)` 要扫全表）：`total = null` 时显示「查看总数」，
 *    点了才带 `with_total=true`；统计失败是 `count_skipped`（不是错误）。
 * 3. **`has_more` 与 `max_rows` 是两回事**：`has_more` 说"还有下一页"，
 *    但顶到 `effective_max_rows` 后后端不再往回给（这时转下一页只会拿到空页），所以这里
 *    用 `capped` 同时关掉「下一页」并显示橙条，而不是让用户翻到空页还以为没数据。
 */
const props = defineProps<{
  /** 宿主台账的接口前缀（如 `/ledger/delivery`），来自 `GET {base}/tabs` 的 `host.base_path` */
  basePath: string
  /** 这张动态台账（含列定义）；`/tabs` 已下发，切 Tab 不再请求元数据 */
  tab: LedgerTabDynamic
  /** `host.can_export`：动态台账的导出权限**继承宿主**（D3），有页面码没导出码时这里为 false */
  canExport: boolean
}>()

const PAGE_SIZES = [20, 50, 100, 200]

/* ====================================================================== 列 */
const tableCols = computed(() => props.tab.columns.filter((c) => c.visible))
const filterCols = computed(() => tableCols.value.filter((c) => c.filter_mode !== 'none'))

function isNumKind(kind: string): boolean {
  return kind === 'int' || kind === 'decimal'
}

/** 列宽：按 kind 给稳定值（不随数据跳动）；表头中文名长的多给一点 */
function colWidth(c: DynamicTabColumn): number {
  if (c.kind === 'datetime') return 156
  if (c.kind === 'date') return 116
  if (c.kind === 'int') return 110
  if (c.kind === 'decimal') return 120
  if (c.kind === 'bool') return 88
  return Math.min(260, Math.max(120, c.label.length * 18 + 60))
}

/**
 * 单元格文本。
 *
 * ⚠️ 后端已经把值序列化好了（§5.3）：`datetime` 是 `YYYY-MM-DD HH:mm:ss`、`decimal` 是**字符串**
 * （保精度）、`bool` 是布尔。前端**不做时区换算、不做四舍五入**，只做"空值占位 + 千分位"。
 */
function display(v: unknown, c: DynamicTabColumn): string {
  if (v === null || v === undefined || v === '') return EMPTY_TEXT
  if (c.kind === 'int') {
    const n = Number(v)
    return Number.isFinite(n) ? fmtNumber(n) : String(v)
  }
  return String(v)
}

/* ====================================================================== 筛选 */
const cond = reactive<Record<string, DynamicFilterCond>>({})

/** 按列重建筛选值容器（`range` 给到 `el-date-picker`，`v` 给到其它控件） */
function resetCond() {
  for (const k of Object.keys(cond)) delete cond[k]
  for (const c of filterCols.value) cond[c.alias] = { v: '', range: null }
}
resetCond()
// 列定义变了（管理员改了映射 → 宿主重新拉 tabs）时重建，避免残留不存在的 alias；勾选也同步清掉
watch(
  () => props.tab.columns,
  () => {
    resetCond()
    clearSelection()
  },
)

const hasFilter = computed(() => buildFilterPayload(filterCols.value, cond) !== null)

/* ====================================================================== 列表 */
const loading = ref(false)
const counting = ref(false)
const exporting = ref(false)
const error = ref('')
const rows = ref<Record<string, unknown>[]>([])
/** 勾选行（跨页保留；行对象 → 全局行号，见 `rowOrdinal`） */
const selected = ref<Record<string, unknown>[]>([])
const tableRef = ref<any>()
/**
 * 行对象 → 当前筛选+排序结果中的 0 起全局序号 = `(page-1)*page_size + 行下标`。
 *
 * 动态台账是任意 SQL 的结果、**没有主键**：导出选中时把这个全局序号传给后端
 * （`picked=0,3,7`），后端用同一套 SQL/筛选/排序重新取数后按序号挑行（与下发台账按 id 挑选等价）。
 * 用 WeakMap 而不是给行塞 `__idx` 字段：不会污染列数据（SQL 里真有一列叫 `__idx` 也不会撞）。
 */
const rowOrdinal = new WeakMap<Record<string, unknown>, number>()

function rowKeyOf(row: Record<string, unknown>) {
  return String(rowOrdinal.get(row) ?? '')
}

function onSelectionChange(list: Record<string, unknown>[]) {
  selected.value = list || []
}

function clearSelection() {
  tableRef.value?.clearSelection?.()
  selected.value = []
}
/** `null` = 还没统计（**不是** 0 条） */
const total = ref<number | null>(null)
const countSkipped = ref(false)
const elapsed = ref(0)
const warnings = ref<string[]>([])
const page = ref(1)
/** 默认 20 行/页（PAGE_SIZES 第一项）；切换后仅本次会话有效 */
const pageSize = ref(20)
const sort = ref(props.tab.default_sort || '')
/** 本次响应是否顶到了台账的行数上限 */
const capped = ref(false)
/** 后端说还有下一页（且没顶到上限） */
const hasMore = ref(false)
const effMax = ref(props.tab.max_rows || 0)

/** 排序提示：显示**中文列名 + 方向**（直接显示 `-stat_date` 对业务用户没有意义） */
const sortTip = computed(() => {
  if (!sort.value) return '排序：默认'
  const desc = sort.value.startsWith('-')
  const alias = desc ? sort.value.slice(1) : sort.value
  const label = props.tab.columns.find((c) => c.alias === alias)?.label || alias
  return `排序：${label}${desc ? ' ↓' : ' ↑'}`
})

const emptyText = computed(() => {
  if (error.value) return '数据加载失败'
  if (hasFilter.value) return '没有符合筛选条件的记录'
  return '这条 SQL 没有返回数据'
})

let seq = 0
async function load() {
  if (!props.basePath) return
  const my = ++seq
  loading.value = true
  error.value = ''
  try {
    const res = await queryDynamicRows(props.basePath, props.tab.code, {
      page: page.value,
      page_size: pageSize.value,
      sort: sort.value || undefined,
      filters: buildFilterPayload(filterCols.value, cond),
    })
    if (my !== seq) return // 竞态：连续点查询时丢弃过期响应
    const items = res.items || []
    const base = (page.value - 1) * pageSize.value
    items.forEach((item, i) => rowOrdinal.set(item, base + i))
    rows.value = items
    effMax.value = res.effective_max_rows || 0
    capped.value = !!res.truncated && rows.value.length >= effMax.value && effMax.value > 0
    hasMore.value = !!res.has_more && !capped.value
    elapsed.value = res.elapsed_ms || 0
    warnings.value = res.warnings || []
    // 换了筛选/排序后，之前算过的总数就不作数了（后端没说 count_skipped 就清掉）
    if (typeof res.total === 'number') total.value = res.total
    countSkipped.value = !!res.count_skipped
    // 排序可能被后端"静默回落"到 default_sort，以后端生效的为准（否则表头箭头会骗人）
    if (res.sort !== undefined) sort.value = res.sort || ''
  } catch (e) {
    if (my !== seq) return
    rows.value = []
    hasMore.value = false
    capped.value = false
    error.value = errText(e)
  } finally {
    if (my === seq) loading.value = false
  }
}

/** 只读刷新（页头「刷新」按钮）：行号可能变，清掉勾选再重载 */
function reload() {
  clearSelection()
  load()
}

// 动态 Tab 是 lazy 挂载的：首次切到（或带 ?tab= 直接打开）时自动查一次，
// 不必让用户先点「查询」才看到数据。
onMounted(load)

function search() {
  clearSelection()
  page.value = 1
  total.value = null // 条件变了，旧总数不再成立
  load()
}

function resetFilter() {
  clearSelection()
  resetCond()
  page.value = 1
  total.value = null
  countSkipped.value = false
  load()
}

function onSize() {
  clearSelection() // 每页行数变了 → 全局行号全部重算
  page.value = 1
  total.value = null
  load()
}

function goPage(p: number) {
  if (p < 1) return
  page.value = p
  load()
}

function onSort({ prop, order }: { prop: string | null; order: 'ascending' | 'descending' | null }) {
  // 取消排序 → 回落到配置里的 default_sort（与后端 `parse_sort()` 同口径）
  clearSelection() // 排序变了 → 全局行号重排
  sort.value = order && prop ? `${order === 'descending' ? '-' : ''}${prop}` : props.tab.default_sort || ''
  page.value = 1
  total.value = null
  load()
}

/**
 * 「查看总数」：显式带 `with_total=true` 才让后端跑 `COUNT(*)`。
 *
 * 用 `page_size=1` 只是为了少搬数据（后端仍会包一层子查询）；统计失败返回 `count_skipped=true`，
 * 界面显示"总数未知"而不是报错（§7.2）。
 */
async function loadTotal() {
  if (counting.value || !props.basePath) return
  counting.value = true
  try {
    const res = await queryDynamicRows(props.basePath, props.tab.code, {
      page: 1,
      page_size: 1,
      sort: sort.value || undefined,
      filters: buildFilterPayload(filterCols.value, cond),
      with_total: true,
    })
    countSkipped.value = !!res.count_skipped
    total.value = typeof res.total === 'number' ? res.total : null
  } catch (e) {
    ElMessage.error(errText(e))
  } finally {
    counting.value = false
  }
}

/* ====================================================================== 导出 */
/**
 * 导出 xlsx。`picked` 传全局行号数组 = 只导出选中行；不传 = 按当前筛选+排序整表导出。
 * 两种都带上当前 sort/filters，保证后端定位行号的参照系与列表完全一致。
 */
async function doExport(picked?: number[]) {
  if (!props.canExport || !props.basePath || exporting.value) return
  exporting.value = true
  const tip = ElMessage({ message: '正在生成导出文件…', type: 'info', duration: 0 })
  try {
    await exportDynamicRows(
      props.basePath,
      props.tab.code,
      { sort: sort.value || undefined, filters: buildFilterPayload(filterCols.value, cond), picked },
      `${props.tab.name}.xlsx`,
    )
    ElMessage.success(picked?.length ? `已导出选中 ${picked.length} 行` : '导出完成')
  } catch {
    /* http 层已 toast；这里是 blob 里带 JSON 错误的兜底，由 download() 处理 */
  } finally {
    tip.close()
    exporting.value = false
  }
}

async function exportNow() {
  await doExport()
}

/** 「导出选中」：收集勾选行的全局行号（升序）后走后端导出 */
async function exportSelected() {
  if (!selected.value.length) return
  const ords = selected.value
    .map((r) => rowOrdinal.get(r))
    .filter((n): n is number => typeof n === 'number')
    .sort((a, b) => a - b)
  if (!ords.length) {
    ElMessage.warning('选中的行已失效，请重新勾选')
    return
  }
  await doExport(ords)
}

/* ====================================================================== 工具 */
function errText(e: unknown): string {
  const resp = (e as { response?: { data?: { message?: string; detail?: { message?: string } } } })?.response
  return resp?.data?.message || resp?.data?.detail?.message || (e as Error)?.message || '未知错误'
}

/* ====================================================================== 页头上提 */
const subText = computed(() => {
  if (error.value) return '加载失败'
  if (loading.value) return '加载中…'
  const parts = [`第 ${page.value} 页`, `本页 ${rows.value.length} 行`]
  if (total.value !== null) parts.push(`共 ${fmtNumber(total.value)} 条`)
  if (warnings.value.length) parts.push(`${warnings.value.length} 条提示`)
  return parts.join(' · ')
})

const state = computed<PaneHeader>(() => ({
  title: props.tab.name,
  sub: subText.value,
  loading: loading.value,
  exporting: exporting.value,
  canWrite: false, // 只读：动态台账**没有**写入口（R10）
  canImport: false,
  canExport: props.canExport,
}))

defineExpose({
  state,
  reload,
  exportNow,
})
</script>

<style scoped>
.alert-body {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.filter-bar {
  margin-bottom: 12px;
}
.range {
  display: flex;
  align-items: center;
  gap: 6px;
}
.range-label {
  color: var(--dsj-text-2);
  font-size: 13px;
  white-space: nowrap;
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
.ml-8 {
  margin-left: 8px;
}
.mt-12 {
  margin-top: 12px;
}
.warn-list {
  margin: 0;
  padding-left: 18px;
  line-height: 20px;
}
</style>
