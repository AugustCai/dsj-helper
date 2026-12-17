/**
 * 动态台账 · **查看端**接口（docs/31 §7.1 B 组，3 个只读接口）。
 *
 * 与 `api/ledgerDynamic.ts`（配置端，只有 admin 用）**刻意分成两个文件**：
 * 配置端要"选数据源 + 写 SQL + 试跑"，查看端只要"读 Tab 列表 + 查数据 + 导出"。
 * 放一个文件里最容易出的事故是把配置端的写方法（保存/删除）import 进业务页面。
 *
 * 三条**不可绕**的约定（改这个文件前必读）：
 *
 * 1. **路径前缀是宿主的 `base_path`**（如 `/ledger/delivery`），**不在前端拼台账名**：
 *    `GET {base}/tabs`、`GET {base}/dynamic/{code}/rows`、`GET {base}/dynamic/{code}/export`。
 *    **路径里的宿主段就是鉴权常量**（D3）：没有 `menu:ledger.delivery` 的人连 `/tabs` 都 403，
 *    根本看不到挂在它下面的动态 Tab —— 所以这里**不需要**任何"数据权限"参数。
 * 2. **前端不认识任何一张动态台账**：列/筛选/排序/上限全由 `/tabs` 下发的 `columns` 决定。
 * 3. **只读**：本文件没有 create/update/delete，也不应该有（R10：动态台账只有查询 + 导出）。
 */
import { download, get } from './http'
import type { DynamicFilterMode, DynamicKind } from './ledgerDynamic'

/* ====================================================================== 类型 */
/** Tab 里的列定义（= 配置端 `columns` 的查看端子集，只有 `visible=1` 才该渲染）。 */
export interface DynamicTabColumn {
  alias: string
  label: string
  kind: DynamicKind
  visible: boolean
  exportable: boolean
  sortable: boolean
  filter_mode: DynamicFilterMode
  /** 派生 = `filter_mode !== 'none'`（后端算的，前端只读） */
  filterable?: boolean
  sort?: number
  hint?: string
}

/** 宿主台账自身的 Tab（`items[0]` **恒为它**，前端必须过滤掉再判空态）。 */
export interface LedgerTabBuiltin {
  kind: 'builtin'
  code: string
  name: string
  description: string
  sort: number
  columns: []
}

/** 一张动态台账（= 一个动态 Tab）。 */
export interface LedgerTabDynamic {
  kind: 'dynamic'
  code: string
  name: string
  description: string
  sort: number
  /** 默认排序（`-col` 降序）；用户点表头排序前用它 */
  default_sort: string | null
  /** 单页生效行数 = `min(max_rows, 5000)` */
  max_rows: number
  last_verified_at: string | null
  last_verified_ok: boolean | null
  columns: DynamicTabColumn[]
}

export type LedgerTabItem = LedgerTabBuiltin | LedgerTabDynamic

/** `GET {base}/tabs` 出参（§7.2）。 */
export interface LedgerTabsPayload {
  host: {
    code: string
    title: string
    base_path: string
    page_key: string
    /** 由**宿主**的 `xxx:export` 权限决定 —— 动态 Tab 的导出按钮据此显隐（A11④） */
    can_export: boolean
  }
  items: LedgerTabItem[]
  total: number
}

/** `GET {base}/dynamic/{code}/rows` 出参（§7.2）。 */
export interface DynamicRowsPayload {
  /** 键 = 列 `alias`（后端按列映射白名单取，源库多返回的列已丢弃） */
  items: Record<string, unknown>[]
  /** `null` = 没统计（默认）；点「查看总数」后才会有值 */
  total: number | null
  page: number
  page_size: number
  /** 本页已顶到台账行数上限（前端据此显示橙条） */
  truncated: boolean
  has_more: boolean
  effective_max_rows: number
  /** 后端**实际生效**的排序（传了非法列会回落到 `default_sort`） */
  sort: string | null
  elapsed_ms: number
  /** 统计总数失败（超时等）→ 界面显示"总数未知"，不是错误 */
  count_skipped: boolean
  warnings: string[]
}

export interface DynamicRowsQuery {
  page?: number
  page_size?: number
  /** `col` / `-col`；**非法值后端静默回落**，不会 422 */
  sort?: string | null
  /** **JSON 字符串**：`{"shop_name":{"mode":"like","v":"华为"}}`（见 `buildFilterPayload`） */
  filters?: string | null
  with_total?: boolean
}

/* ====================================================================== 路径 */
/** 去掉尾部斜杠（`route.path` 可能带/不带，统一成 `/ledger/delivery` 形态）。 */
function baseOf(basePath: string): string {
  return String(basePath || '').replace(/\/+$/, '')
}

/* ====================================================================== ① Tab 栏 */
/**
 * 本页的 Tab 列表（宿主 + 挂在本页的动态台账，含列定义）。
 *
 * **不静默**：拉不到时调用方要显示黄条 + 重试，但**只降级附加功能**（宿主台账照常可用，A12）。
 */
export function fetchLedgerTabs(basePath: string): Promise<LedgerTabsPayload> {
  return get<LedgerTabsPayload>(`${baseOf(basePath)}/tabs`)
}

/* ====================================================================== ② 数据 */
/**
 * 分页查询。
 *
 * ⚠️ `filters` 是 **JSON 字符串**（不是对象）——axios 会把对象序列化成 `[object Object]`，
 * 后端只认字符串。请一律用 `buildFilterPayload()` 生成。
 *
 * `silent=true`：错误由 Tab 内的红条常驻展示（一个 Tab 加载失败不该弹全局 toast，A12）。
 */
export function queryDynamicRows(
  basePath: string,
  code: string,
  query: DynamicRowsQuery = {},
): Promise<DynamicRowsPayload> {
  const params: Record<string, unknown> = {
    page: query.page ?? 1,
    page_size: query.page_size ?? 20,
  }
  if (query.sort) params.sort = query.sort
  if (query.filters) params.filters = query.filters
  if (query.with_total) params.with_total = true
  return get<DynamicRowsPayload>(
    `${baseOf(basePath)}/dynamic/${encodeURIComponent(code)}/rows`,
    params,
    true,
  )
}

/**
 * 导出 xlsx（带当前筛选 + 排序；**不含分页**）。
 *
 * 上限 = `min(台账 max_rows, 10000)`，超限后端 **422 明确报错**（不静默截断）。
 * 文件名以 `Content-Disposition` 为准（后端按台账名生成），`fallbackName` 只是兜底。
 */
export function exportDynamicRows(
  basePath: string,
  code: string,
  query: Pick<DynamicRowsQuery, 'sort' | 'filters'> & {
    /** 导出选中：当前筛选+排序结果中的全局行号（0 起，`(page-1)*page_size + 行下标`）；不传=整表导出 */
    picked?: number[]
  } = {},
  fallbackName = '动态台账.xlsx',
): Promise<void> {
  const params: Record<string, unknown> = {}
  if (query.sort) params.sort = query.sort
  if (query.filters) params.filters = query.filters
  if (query.picked?.length) params.picked = query.picked.join(',')
  return download(
    `${baseOf(basePath)}/dynamic/${encodeURIComponent(code)}/export`,
    params,
    fallbackName,
  )
}

/* ====================================================================== ③ 筛选序列化 */
/** 单列的筛选值：区间（时间/数字）或单值（等值/模糊）。 */
export interface DynamicFilterCond {
  /** 日期区间（`exact` + `date/datetime` 唯一用法）；后端按**半开区间**处理 `to` */
  range?: [string, string] | null
  /**
   * 单值：`like` 走模糊，`exact` 走等值。
   *
   * bool 列传 **字符串** `"true"` / `"false"`：`el-select` 的 `modelValue` 不接受布尔，
   * 而后端 `_as_bool()` 认这两个词（也认 `1/0`、`是/否`）。
   */
  v?: string | number
}

/**
 * 界面筛选值 → 后端要的 JSON 字符串（§7.2 的 `filters` 口径）。
 *
 * 规则（与 `query_service.build_filters()` 同口径）：
 * - 时间列 → `{"from":"2026-12-01","to":"2026-12-14"}`（**半开区间**，`to` 当天也算）；
 * - `like` → `{"mode":"like","v":"华为"}`（后端按字面 `%…%` 匹配，`%`/`_` 已转义）；
 * - 其余 `exact` → `{"v":值}`；bool 传字符串 `"true"`/`"false"`（后端 `_as_bool()` 认）；
 * - **空值不进 JSON**（`""` / `null` / 未填 = 不筛这一列），否则会变成 `field = ''` 查不到东西。
 *
 * 返回 `null` = 没有任何筛选条件（调用方不要把它拼进请求）。
 */
export function buildFilterPayload(
  cols: { alias: string; kind: string; filter_mode: string }[],
  cond: Record<string, DynamicFilterCond | undefined>,
): string | null {
  const out: Record<string, Record<string, unknown>> = {}
  for (const col of cols) {
    if (col.filter_mode === 'none') continue
    const cur = cond[col.alias]
    if (!cur) continue
    const item: Record<string, unknown> = {}
    if (col.kind === 'date' || col.kind === 'datetime') {
      const [from, to] = cur.range || []
      if (from) item.from = from
      if (to) item.to = to
    } else if (cur.v !== undefined && cur.v !== null && cur.v !== '') {
      if (col.filter_mode === 'like') item.mode = 'like'
      item.v = cur.v
    }
    if (Object.keys(item).length) out[col.alias] = item
  }
  return Object.keys(out).length ? JSON.stringify(out) : null
}
