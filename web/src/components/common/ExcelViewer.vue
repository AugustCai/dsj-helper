<template>
  <!--
    Excel 高保真只读预览（docs/20a §3.1 P2 可选档 / §5 排期）。

    **为什么要有这个组件**（与后端 `render_xlsx` 的分工）：
    - 后端 openpyxl 路线是"**能看样式**"的基线（合并/列宽/粗体/对齐/数字格式），它把工作簿转成一张
      HTML 表格，优点是不吃前端内存、口径统一；但它**不是浏览器里的 Excel**——条件格式、图表、
      行内富文本、单元格换行折叠都还原不了。
    - 这里是"**尽量像 Excel**"的增强档：`exceljs` 在浏览器里重新解析同一个文件，按真实列宽/行高、
      字体、填充、边框、合并、数字格式把表格铺出来。
    - ⚠️ **只用一种**：调用方优先试本组件，**失败/超限立即降级**到后端 HTML（见 `DocPreviewDialog`）。
      两条路线**绝不能同时渲染**，否则用户会看到两张不一样的表，说不清哪张是真的。

    体积与性能：`exceljs` 是懒加载 chunk（`await import`），不进首屏；>8MB 的文件不走本组件
    （解析会把内存打满，与后端 `XLSX_STYLE_MAX_BYTES` 同口径）。
  -->
  <div class="xlsx-viewer" :style="{ height }">
    <div v-if="state === 'loading'" class="xv-state">
      <el-icon class="is-loading"><Loading /></el-icon>
      <span class="text-3">表格渲染中…（{{ filename || 'Excel' }}）</span>
    </div>

    <div v-else-if="state === 'error'" class="xv-state">
      <el-result icon="warning" title="表格渲染失败" :sub-title="errText">
        <template #extra>
          <el-button @click="render">重试</el-button>
        </template>
      </el-result>
    </div>

    <template v-else>
      <!-- 多 sheet：与后端 `render/html` 的 tabs 观感保持一致，用户切换两档时不会"变了个软件" -->
      <el-tabs v-if="sheets.length > 1" v-model="activeIndex" class="xv-tabs">
        <el-tab-pane v-for="(s, i) in sheets" :key="s.name + i" :label="s.name" :name="String(i)" />
      </el-tabs>
      <div v-if="current?.truncated" class="xv-trunc">
        <el-alert type="warning" :closable="false" show-icon
          :title="`工作表「${current?.name}」超过在线预览上限，仅展示前 ${MAX_ROWS} 行 / ${MAX_COLS} 列，完整内容请下载`" />
      </div>
      <div class="xv-sheet">
        <!--
          ⚠️ 全项目**仅允许**的 `v-html` 位置之一（另一个是 `DocPreviewDialog` 的表格/Word 分支）。
          这里的 HTML 由**本组件自己**用 DOM 构建：所有单元格文本都走 `escapeHtml()`，
          样式值只来自白名单数字（列宽/行高/对齐），**不接受任何来自文件的原始 HTML/样式串**。
        -->
        <div class="xv-body" v-html="current?.html || '<p class=&quot;xv-empty&quot;>（空工作表）</p>'" />
      </div>
      <div class="xv-note text-3">
        表格为只读预览；公式显示为「上次在 Excel 里保存时的计算结果」，条件格式与图表不渲染。
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { Loading } from '@element-plus/icons-vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

/**
 * `exceljs` 走**动态导入**：它在 dist 里有 ~1MB（未压缩），静态 import 会拖慢整个页面的首屏——
 * 而"点开一个 Excel 附件"是低频操作，懒加载最划算。
 */
const props = withDefaults(
  defineProps<{
    blob: Blob
    filename?: string
    height?: string
  }>(),
  { filename: '', height: '68vh' },
)

const emit = defineEmits<{ (e: 'error', msg: string): void; (e: 'loaded'): void }>()

/** 与后端 `RENDER_MAX_ROWS/COLS` 同口径（见 `document_service`），避免两档截断方式不一样 */
const MAX_ROWS = 5000
const MAX_COLS = 100

interface SheetView {
  name: string
  html: string
  truncated: boolean
}

const state = ref<'loading' | 'ready' | 'error'>('loading')
const errText = ref('')
const sheets = ref<SheetView[]>([])
const activeIndex = ref('0')
/** 序号：快速切换文件时，旧的解析结果不能覆盖新的（同 `AuthBlobFrame` 的 seq 写法） */
let seq = 0
let disposed = false

const current = computed<SheetView | undefined>(() => sheets.value[Number(activeIndex.value) || 0])

/**
 * HTML 转义（**唯一防线**）：单元格文本是用户上传的内容，直接拼进 `v-html` 就是 XSS。
 * 与后端 `_safe_cell` 的 `html.escape(quote=True)` 对齐（属性里也会出现，所以要转引号）。
 */
function escapeHtml(v: unknown): string {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

/** 颜色只接受 `#rrggbb` / `#aarrggbb` 的字面量；其它一律丢弃（**不解析颜色函数**） */
function safeColor(argb: unknown): string {
  const s = String(argb || '').replace(/^#/, '')
  return /^[0-9a-fA-F]{6,8}$/.test(s) ? `#${s.slice(-6).toLowerCase()}` : ''
}

/** 列宽（Excel 字符数 → px）：与后端 `_col_width_px` 同一换算，两档观感才一致 */
function colWidthPx(w: unknown): number {
  const n = Number(w)
  if (!Number.isFinite(n) || n <= 0 || n > 255) return 0
  return Math.round(Math.min(600, Math.max(20, n * 7 + 5)))
}

/** 行高（磅 → px） */
function rowHeightPx(h: unknown): number {
  const n = Number(h)
  if (!Number.isFinite(n) || n <= 0 || n > 409) return 0
  return Math.round(Math.min(500, Math.max(12, (n * 4) / 3)))
}

/** exceljs 的可选列字母（`0 → A`） */
function colLetter(idx: number): string {
  let s = ''
  let n = idx + 1
  while (n > 0) {
    const rem = (n - 1) % 26
    s = String.fromCharCode(65 + rem) + s
    n = Math.floor((n - 1) / 26)
  }
  return s
}

/** 把 exceljs 的数字格式 + 值渲染成显示文本（只认最常见的四类，其余原样） */
function formatValue(value: unknown, numFmt: string | undefined): string {
  if (value == null) return ''
  if (value instanceof Date) {
    const pad = (n: number) => String(n).padStart(2, '0')
    const hasTime = value.getHours() || value.getMinutes() || value.getSeconds()
    const d = `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`
    return hasTime ? `${d} ${pad(value.getHours())}:${pad(value.getMinutes())}:${pad(value.getSeconds())}` : d
  }
  // exceljs 公式单元格：`{formula, result}` → 只显示缓存结果（与后端 `data_only=True` 同口径）
  const raw = value !== null && typeof value === 'object' && 'result' in (value as Record<string, unknown>)
    ? (value as { result: unknown }).result
    : value
  if (typeof raw === 'number' && numFmt) {
    const m = (re: RegExp) => re.exec(numFmt)
    try {
      const pct = m(/^0(?:\.(0+))?%$/)
      if (pct) return `${(raw * 100).toFixed((pct[1] || '').length)}%`
      const thou = m(/^#,##0(?:\.(0+))?$/)
      if (thou) return raw.toLocaleString('zh-CN', { minimumFractionDigits: (thou[1] || '').length, maximumFractionDigits: (thou[1] || '').length })
      const dec = m(/^[#0,]*0(?:\.(0+))?$/)
      if (dec) return raw.toFixed((dec[1] || '').length)
    } catch {
      /* 落到下面原样输出 */
    }
  }
  if (typeof raw === 'number') return String(raw)
  if (typeof raw === 'boolean') return raw ? 'TRUE' : 'FALSE'
  if (raw == null) return ''
  return String(raw)
}

/** exceljs `CellStyle` → 白名单 CSS（**绝不把文件里的样式串拼进来**） */
function cellCss(cell: any): string {
  const parts: string[] = []
  const style = cell?.style || {}
  const font = style.font || {}
  if (font.bold) parts.push('font-weight:700')
  if (font.italic) parts.push('font-style:italic')
  if (typeof font.size === 'number' && font.size > 0 && Math.abs(font.size - 11) > 0.01) {
    parts.push(`font-size:${Math.min(200, font.size).toFixed(1)}px`)
  }
  const color = safeColor(font.color?.argb)
  if (color && color !== '#000000') parts.push(`color:${color}`)
  const fill = safeColor(style.fill?.fgColor?.argb)
  if (fill && style.fill?.type === 'pattern' && fill !== '#ffffff') parts.push(`background-color:${fill}`)
  const h = style.alignment?.horizontal
  if (['left', 'center', 'right', 'justify'].includes(h)) parts.push(`text-align:${h}`)
  const v = style.alignment?.vertical
  if (v === 'middle' || v === 'top' || v === 'bottom') parts.push(`vertical-align:${v}`)
  if (style.alignment?.wrapText) parts.push('white-space:pre-wrap')
  const b = style.border || {}
  if ([b.top, b.right, b.bottom, b.left].some((side) => side?.style)) {
    parts.push('border:1px solid var(--el-border-color,#dcdfe6)')
  }
  return parts.join(';')
}

/** 单个 worksheet → 一段 HTML（全 DOM 字符串构建，所有文本 escape） */
function renderSheet(ws: any): SheetView {
  const rowCount = Math.min(Number(ws.rowCount) || 0, MAX_ROWS)
  const colCount = Math.min(Number(ws.columnCount) || 0, MAX_COLS)
  const truncated = (Number(ws.rowCount) || 0) > MAX_ROWS || (Number(ws.columnCount) || 0) > MAX_COLS

  // 合并区域：左上角出 colspan/rowspan，其余格跳过
  const covered = new Set<string>()
  const spans = new Map<string, [number, number]>()
  for (const rng of ws.model?.merges || []) {
    // "A1:C2"
    const m = /^([A-Z]+)(\d+):([A-Z]+)(\d+)$/.exec(String(rng))
    if (!m) continue
    const toIdx = (s: string) => [...s].reduce((acc, ch) => acc * 26 + (ch.charCodeAt(0) - 64), 0) - 1
    const c1 = toIdx(m[1])
    const r1 = Number(m[2]) - 1
    const c2 = toIdx(m[3])
    const r2 = Number(m[4]) - 1
    const rowspan = r2 - r1 + 1
    const colspan = c2 - c1 + 1
    if (rowspan > 1 || colspan > 1) spans.set(`${r1},${c1}`, [rowspan, colspan])
    for (let r = r1; r <= r2; r++) {
      for (let c = c1; c <= c2; c++) {
        if (r !== r1 || c !== c1) covered.add(`${r},${c}`)
      }
    }
  }

  const out: string[] = ['<table class="xv-table">', '<colgroup>']
  for (let c = 0; c < colCount; c++) {
    const w = colWidthPx(ws.getColumn(c + 1)?.width)
    out.push(w ? `<col style="width:${w}px">` : '<col>')
  }
  out.push('</colgroup>')
  for (let r = 0; r < rowCount; r++) {
    const row = ws.getRow(r + 1)
    const hpx = rowHeightPx(row?.height)
    out.push(`<tr${hpx ? ` style="height:${hpx}px"` : ''}>`)
    for (let c = 0; c < colCount; c++) {
      const key = `${r},${c}`
      if (covered.has(key)) continue
      const cell = row?.getCell ? row.getCell(c + 1) : null
      const text = escapeHtml(formatValue(cell?.value, cell?.numFmt))
      const css = cellCss(cell)
      const [rowspan, colspan] = spans.get(key) || [1, 1]
      const attrs: string[] = []
      if (colspan > 1) attrs.push(`colspan="${colspan}"`)
      if (rowspan > 1) attrs.push(`rowspan="${rowspan}"`)
      if (css) attrs.push(`style="${css}"`)
      // `title` 给完整文本：列窄时内容是折的，悬停能看全
      out.push(`<td${attrs.length ? ' ' + attrs.join(' ') : ''} title="${text}">${text}</td>`)
    }
    out.push('</tr>')
  }
  out.push('</table>')
  return { name: String(ws.name || `Sheet${sheets.value.length + 1}`), html: out.join(''), truncated }
}

async function render() {
  const my = ++seq
  state.value = 'loading'
  errText.value = ''
  sheets.value = []
  activeIndex.value = '0'
  try {
    // exceljs 是 CJS 包，动态 import 拿 default
    const ExcelJS: any = (await import('exceljs')).default ?? (await import('exceljs'))
    if (my !== seq || disposed) return
    const wb = new ExcelJS.Workbook()
    await wb.xlsx.load(await props.blob.arrayBuffer())
    if (my !== seq || disposed) return
    const list: SheetView[] = []
    wb.eachSheet((ws: any) => {
      // 图表的 worksheet 没有真实单元格，跳过会让用户以为"少了个 sheet"，所以照样渲染（空表）
      list.push(renderSheet(ws))
    })
    sheets.value = list.length ? list : [{ name: 'Sheet1', html: '', truncated: false }]
    state.value = 'ready'
    emit('loaded')
  } catch (e: any) {
    if (my !== seq || disposed) return
    state.value = 'error'
    errText.value = `表格渲染失败：${e?.message || e}。可改用「下载」查看原文件。`
    emit('error', errText.value)
  }
}

watch(
  () => props.blob,
  () => {
    if (props.blob) void render()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  disposed = true
  // 大表 DOM 很重，卸载时立刻放手（浏览器 GC 不必等组件被彻底回收）
  sheets.value = []
})

defineExpose({ reload: render })
</script>

<style scoped lang="scss">
.xlsx-viewer {
  display: flex;
  flex-direction: column;
  min-height: 240px;
  background: var(--dsj-bg);
  border-radius: var(--dsj-radius-sm);
  overflow: hidden;
}
.xv-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
}
.xv-tabs {
  flex: none;
  padding: 0 12px;
  background: var(--dsj-surface);
  :deep(.el-tabs__header) { margin: 0; }
}
.xv-trunc {
  flex: none;
  padding: 8px 12px 0;
}
/* 表格区：横向可滚（列多时），纵向随外层 */
.xv-sheet {
  flex: 1;
  overflow: auto;
  padding: 8px 12px 0;
}
.xv-body {
  display: inline-block;
  min-width: 100%;
  background: var(--dsj-surface);
  border: 1px solid var(--dsj-border);
  border-radius: var(--dsj-radius-sm);
  font-size: 12px;
}
.xv-body :deep(.xv-table) {
  border-collapse: collapse;
  table-layout: fixed;
}
.xv-body :deep(td) {
  border: 1px solid var(--dsj-border-soft);
  padding: 3px 6px;
  /* 与 Excel 一致：默认不换行，超长省略（title 里能看全） */
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 320px;
  vertical-align: bottom;
}
.xv-note {
  flex: none;
  font-size: 12px;
  padding: 8px 12px;
}
</style>
