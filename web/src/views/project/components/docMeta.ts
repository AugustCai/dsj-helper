/**
 * 专项文档库 · 纯展示辅助（无状态、无副作用，视图与组件共用）。
 *
 * 三条口径（docs/20 §5.1 / §10.2）：
 * 1. **档位（kind）只能来自后端**：`ProjectDocument.kind` 由后端按 `GET /projects/doc-kinds` 判定，
 *    前端**不再二次判定**（`docKind.kindOf` 只用于"上传前的本地预检"与"没有 kind 字段的宽松场景"）。
 * 2. **扩展名 → 渲染方式**：`renderOf(ext)` 读 `stores/docKind` 的字典（后端唯一事实来源），
 *    前端不硬编码扩展名清单（历史教训：前端另写一份，后端把格式从"可预览"移到"仅下载"后按钮还在）。
 * 3. **F1 术语自解释**：kind 的中文名与一句话说明来自 `utils/constants.ts` 的 `DOC_KINDS`，
 *    不在这里另造一套文案。
 */
import type { DocKind, DocRenderMode, ProjectDocument } from '@/api/project'
import { useDocKindStore } from '@/stores/docKind'
import { DOC_KINDS } from '@/utils/constants'

/** 图片类扩展名（`<img>` 渲染；SVG 也走 `<img>`——img 不执行脚本，docs/20 §5.7） */
const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg', 'ico', 'avif'])
/** 文本类扩展名（只读 `<pre>` / 编辑器） */
const TEXT_EXTS = new Set(['txt', 'md', 'markdown', 'sql', 'yml', 'yaml', 'json', 'xml', 'ini', 'conf', 'cfg', 'log', 'sh', 'py', 'js', 'ts', 'java', 'go', 'properties', 'toml', 'env', 'csv'])

export function extNorm(ext?: string | null): string {
  return String(ext || '')
    .toLowerCase()
    .replace(/^\./, '')
}

/** 表格插槽里 `row` 的类型（ep 的 `DefaultRow` 传不进来，这里统一宽松接收，内部再取字段） */
type MaybeDoc = Partial<ProjectDocument> | null | undefined

/** 文档档位（**以后端 `row.kind` 为准**；缺失时按字典兜底判定） */
export function kindOfDoc(doc: MaybeDoc): DocKind {
  if (!doc) return 'binary'
  const k = doc.kind as DocKind | undefined
  if (k === 'editable' || k === 'preview' || k === 'legacy' || k === 'binary') return k
  return useDocKindStore().kindOf(doc?.name || doc?.ext || '')
}

/**
 * 是否纯文本格式（`kind=editable` 档 = 文本类）。
 *
 * ⚠️ **不能用"字典里 `render` 有值"来判断能否预览**：后端的 `render` 映射只给
 * 需要**非默认**渲染路径的扩展名建档（`xlsx/csv → server_html`、`docx → client_mammoth`、
 * `pptx/odt/ods/odp → none`），**文本、PDF、图片在 `render` 里根本没有条目**，
 * `renderOf(ext)` 会返回 `'none'`。若拿它当"能否预览"的判据，`.md/.txt/.pdf/.png` 全会变成
 * "不支持在线预览"（真实踩坑：点了文件名提示"请下载"）。
 *
 * 正确口径 = `docs/20 §6.4` 的渲染链路：
 * - `kind=editable` → 文本，走 `GET /documents/{id}/content` 只读渲染；
 * - 图片 / `pdf` / `html` → 鉴权 blob（`<img>` / `<iframe>`）；
 * - `render=server_html`（xlsx/csv）→ 服务端 HTML；
 * - 其余（`client_mammoth` 的 docx、`none` 的 pptx/odt/docm…）→ 只能下载。
 */
export function isTextKind(doc: MaybeDoc): boolean {
  return kindOfDoc(doc) === 'editable'
}

/** 渲染方式（读后端字典；**只表示"特殊渲染路径"**，文本/图片/PDF 返回 `none` 是正常的） */
export function renderOfDoc(doc: MaybeDoc): DocRenderMode {
  if (!doc) return 'none'
  const r = doc?.render as DocRenderMode | undefined
  if (r && ['native', 'editable', 'server_html', 'client_mammoth', 'none'].includes(r)) return r
  return (useDocKindStore().renderOf(doc?.ext) as DocRenderMode) || 'none'
}

/** kind 中文名（F1） */
export function kindLabel(kind: string | null | undefined): string {
  return DOC_KINDS.find((k) => k.value === kind)?.label || '仅下载'
}

/** kind 一句话说明（F1，用于列头 tooltip / 行 tooltip） */
export function kindHelp(kind: string | null | undefined): string {
  return DOC_KINDS.find((k) => k.value === kind)?.help || ''
}

/**
 * 表格「类型」列展示的**格式名**（Excel / Word / PDF …）。
 *
 * 它与「档位」是两个维度：档位说"能做什么"（可编辑/可预览/仅下载），格式说"是什么"。
 * 两列都要有，否则 `.doc` 与 `.xls` 在界面上完全一样，用户分不清。
 */
const EXT_LABEL: Record<string, string> = {
  xlsx: 'Excel',
  xls: 'Excel(旧)',
  csv: 'CSV 表格',
  docx: 'Word',
  doc: 'Word(旧)',
  pdf: 'PDF',
  pptx: 'PPT',
  ppt: 'PPT(旧)',
  md: 'Markdown',
  markdown: 'Markdown',
  txt: '文本',
  sql: 'SQL',
  json: 'JSON',
  yml: 'YAML',
  yaml: 'YAML',
  xml: 'XML',
  html: 'HTML',
  htm: 'HTML',
  png: '图片',
  jpg: '图片',
  jpeg: '图片',
  gif: '图片',
  webp: '图片',
  bmp: '图片',
  svg: '矢量图',
  zip: '压缩包',
  rar: '压缩包',
  '7z': '压缩包',
  tar: '压缩包',
  gz: '压缩包',
  sh: 'Shell',
  py: 'Python',
  log: '日志',
  ini: '配置',
  conf: '配置',
}

export function extLabel(doc: MaybeDoc): string {
  const e = extNorm(doc?.ext)
  if (!e) return '未知格式'
  return EXT_LABEL[e] || e.toUpperCase()
}

/** 文档是否长这样：图片 */
export function isImageDoc(doc: MaybeDoc): boolean {
  return IMAGE_EXTS.has(extNorm(doc?.ext))
}

/** 文档是否长这样：纯文本（可 readAsText / 编辑器） */
export function isTextDoc(doc: MaybeDoc): boolean {
  const e = extNorm(doc?.ext)
  return TEXT_EXTS.has(e) || e === 'csv'
}

/**
 * 是否可以做"在线预览"。
 *
 * 只有**真的能渲染**才返回 true —— 没有预览按钮就是"只能下载"，
 * 绝不出现"按钮能点但点了弹错误"（docs/20 §10.2）。
 */
export function canPreviewDoc(doc: MaybeDoc): boolean {
  if (!doc || doc.in_trash === true) return false
  const ext = extNorm(doc.ext)
  const render = renderOfDoc(doc)
  // ① 需要特殊渲染的（xlsx/csv）→ 服务端 HTML
  if (render === 'server_html') return true
  // ② 明确"不渲染"的（docx 未接 mammoth、pptx/odt/含宏容器）→ 只有下载
  if (render === 'client_mammoth' || render === 'none') {
    // 但 `none` 也可能只是"默认渲染"（文本/图片/PDF 在字典里没有条目），继续往下判
    if (!(isTextKind(doc) || isImageDoc(doc) || ext === 'pdf')) return false
  }
  // ③ 文本（editable 档）→ 只读渲染；图片 / PDF → 鉴权 blob + 浏览器内置
  return isTextKind(doc) || isImageDoc(doc) || ext === 'pdf'
}

/** 是否可以进入在线编辑（`editable` 档 + 有 `edit` 能力由调用方判断） */
export function canEditDoc(doc: MaybeDoc): boolean {
  return !!doc && !doc.in_trash && kindOfDoc(doc) === 'editable'
}

/** 文件图标：扩展示意 + 颜色类（表格/文档/图片/压缩包/文本/其他） */
export function docIcon(doc: MaybeDoc): { text: string; cls: string } {
  const e = extNorm(doc?.ext)
  if (IMAGE_EXTS.has(e)) return { text: 'IMG', cls: 'i-img' }
  if (e === 'pdf') return { text: 'PDF', cls: 'i-pdf' }
  if (e === 'xlsx' || e === 'xls' || e === 'csv') return { text: 'XLS', cls: 'i-sheet' }
  if (e === 'docx' || e === 'doc') return { text: 'DOC', cls: 'i-doc' }
  if (e === 'pptx' || e === 'ppt') return { text: 'PPT', cls: 'i-ppt' }
  if (['zip', 'rar', '7z', 'tar', 'gz', 'bz2'].includes(e)) return { text: 'ZIP', cls: 'i-zip' }
  if (TEXT_EXTS.has(e)) return { text: e ? e.slice(0, 3).toUpperCase() : 'TXT', cls: 'i-txt' }
  return { text: e ? e.slice(0, 3).toUpperCase() : 'FILE', cls: 'i-other' }
}

/** 大小（B → KB/MB/GB），未知返回 `-` */
export function fmtBytes(v?: number | null): string {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '-'
  const n = Number(v)
  if (n < 1024) return `${n} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let val = n / 1024
  let i = 0
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024
    i++
  }
  return `${val >= 100 ? val.toFixed(0) : val.toFixed(1)} ${units[i]}`
}

/** 回收站剩余天数（`trash_expire_at` - now，向上取整，已过期返回 0） */
export function trashDaysLeft(expireAt?: string | null): number | null {
  if (!expireAt) return null
  const t = new Date(expireAt).getTime()
  if (Number.isNaN(t)) return null
  return Math.max(0, Math.ceil((t - Date.now()) / 86400000))
}
