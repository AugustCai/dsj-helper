/**
 * Tooltip 统一时序（用户反馈：「Tooltip 显示消失太慢，内容太密集很影响显示体验」）
 *
 * Element Plus `el-tooltip` 默认 `show-after=0` / `hide-after=200`：
 * - `show-after=0` → 鼠标**扫过**密集区域（表格单元格、图标按钮、状态标签）时一路弹窗，视觉很吵；
 * - `hide-after=200` → 手移开后提示"粘"在屏幕上，看起来像"消失太慢"。
 *
 * 这里给出**局部生效**的统一口径：用 `v-bind="TOOLTIP_DELAY"` 展开到 `el-tooltip` 上，
 * 例如 `<el-tooltip v-bind="TOOLTIP_DELAY" content="…">`。
 *
 * 为什么不做"全局注入"：ElTooltip 的 props 来自 `buildProps()` 的冻结默认值，
 * Vue 的 `app.config.globalProperties` 也改不到子组件 props —— 官方没有全局默认值入口。
 * 唯一干净的做法就是**在密集区域逐个显式给**（本项目的约定，不要再想办法 hack 组件）。
 *
 * 三档口径：
 * | 场景 | 取值 | 理由 |
 * |------|------|------|
 * | 密集区域（表格行、图标按钮、状态标签） | `DENSE` | 划过即弹最扰民，要等手停稳 |
 * | 一般说明（图标 + 一句解释、区块标题旁 ❓） | `NORMAL` | 略等，但不至于让人以为没反应 |
 * | 自带明确意图的元素（头像、时间、数据点） | `INSTANT` | 用户主动悬停才看，不该再等 |
 */
export const TOOLTIP_DELAY = { showAfter: 300, hideAfter: 80 } as const

/** 密集区域：等待更久（400ms），避免鼠标划过表格时连续弹窗 */
export const TOOLTIP_DENSE = { showAfter: 400, hideAfter: 80 } as const

/** 自带明确意图（头像 / 时间 / 数据点）：无延迟显示，短延迟消失 */
export const TOOLTIP_INSTANT = { showAfter: 120, hideAfter: 60 } as const
