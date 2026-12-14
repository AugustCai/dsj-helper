/**
 * 台账页「页头契约」（docs/31 P4）。
 *
 * ## 为什么页头不写在 Tab 内容里
 *
 * 改造前的 `LedgerPage.vue` 是"一个页面一张台账"，标题与 4 个按钮（刷新/导入/导出/新建）
 * 都在页头右上角。改成 Tab 容器后，**按钮仍然必须留在页头**（A7：既有台账回归零变化）——
 * 否则用户每天用的「新建/导入」会突然换位置。
 *
 * 但页头属于**外层** `PageContainer`（它要随 Tab 切换变标题），而这些按钮的状态
 * （`meta` 到达没到、有没有权限、导出转到哪一步）只在**当前 Tab 的组件里**。
 *
 * 所以约定：Tab 内容组件把"页头需要的东西"通过 `defineExpose` 抛出来，外层
 * `LedgerPage.vue` 只负责**摆放**，不复制任何业务判断：
 *
 * ```ts
 * defineExpose({ state, reload, openCreate, openImport, exportNow })
 * ```
 *
 * - `state` 是 `computed`（**只读快照**），页面据此渲染标题/副标题/按钮显隐与 loading；
 * - 权限判定（`canWrite` / `canExport` …）一律在内容组件里算完再抛上来：
 *   外层手里没有 `meta`，也不该为了画一个按钮去请求一次 meta。
 */
export interface PaneHeader {
  /** 页头标题：内置 Tab = `meta.title`；动态 Tab = 配置里的中文名 */
  title: string
  /** 页头副标题（一行状态：共 N 条 / 加载失败 / 已选 N 项 …） */
  sub: string
  /** 列表加载中（刷新按钮转圈） */
  loading: boolean
  /** 导出进行中（导出按钮转圈 + 防重复点） */
  exporting: boolean
  canWrite: boolean
  canImport: boolean
  canExport: boolean
}

/** 内容组件还没挂载时的占位（**一律无权限**，宁可不给也不误放权）。 */
export const BLANK_HEADER: PaneHeader = {
  title: '台账',
  sub: '',
  loading: false,
  exporting: false,
  canWrite: false,
  canImport: false,
  canExport: false,
}

/**
 * Tab 内容组件对外暴露的最小接口（页面只调这几个方法）。
 *
 * ⚠️ `defineExpose` 抛出的 `state` 在**运行时**会被 `proxyRefs` 拆包成 `PaneHeader`
 * （模板里写 `pane.state.loading` 就是布尔值），但**类型**上它是 `ComputedRef<PaneHeader>`。
 * 所以收集实例时统一 `as unknown as LedgerPaneApi` 转一次，别在每个调用点各自断言。
 */
export interface LedgerPaneApi {
  state: PaneHeader
  reload: () => unknown
  exportNow: () => unknown
  /** 仅内置台账 Tab 有 */
  openCreate?: () => void
  /** 仅内置台账 Tab 有 */
  openImport?: () => void
}
