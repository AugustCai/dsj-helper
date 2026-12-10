/**
 * 文件类型徽标 + 附件可预览判定（**全项目唯一事实来源**，docs/19 §3.23 F1）。
 *
 * 为什么抽到这里：徽标算法原本只活在 `views/project/components/docMeta.ts`，
 * 任务详情（问题描述 / 子任务 / 处理记录 / 建单弹窗）也要用同一套颜色与文字，
 * 任务组件不该反向依赖专项页面的模块（A3）。`docMeta.docIcon` 已改为**从这里 re-export**，
 * 专项那三处调用点（`ProjectDetailView` / `DocGrid` / `DocTrashDialog`）一行都不用改。
 *
 * ⚠️ **徽标只有 3 个字母，必须配中文全称**（AGENTS §4.0 F1「术语自解释」）：
 * 组件里请把 {@link docIconFullName} 放进 `title` 或 tooltip，只显示 `DOC/XLS/PDF` 属于代号，用户看不懂。
 * ⚠️ **样式不在这里**：`.doc-icon` 已迁到 `styles/index.scss`（A4）。它原来写在
 * `ProjectDetailView.vue` 的非 scoped 样式块里，靠"专项详情页被加载过"才生效，
 * 任务详情根本不加载专项页面 → 不搬就一定是"彩色方块变透明"（§3.23.5 坑 2）。
 *
 * **判定口径**：任务附件没有后端 `kind` 字段（鉴权走 `file.can_read`，见 docs/20a §4.1），
 * 所以扩展名清单在这里按 docs/19 §3.23.3 的矩阵写死。以后端字典覆盖它**只在专项里做**
 * （`docMeta.canPreviewDoc`），两处的差异在各自文件里都写了原因。
 */
import { useDocKindStore } from '@/stores/docKind'

/** 图片类扩展名（与 `docMeta` 的 `IMAGE_EXTS`、`AuthBlobFrame` 的判定保持一致） */
const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg', 'ico', 'avif'])
/** 文本类扩展名（只读 `<pre>`）：docs/19 §3.23.3 的文本行 + `docMeta` 的 `TEXT_EXTS` */
const TEXT_EXTS = new Set([
  'txt', 'md', 'markdown', 'sql', 'yml', 'yaml', 'json', 'xml', 'ini', 'conf', 'cfg', 'log',
  'sh', 'py', 'js', 'ts', 'java', 'go', 'properties', 'toml', 'env', 'csv',
])
/** 压缩包：**永远只下载**（任务附件与专项文档库同口径，§3.23.10） */
const ARCHIVE_EXTS = new Set(['zip', 'rar', '7z', 'tar', 'gz', 'bz2'])

/** `docIcon` 的中文全称（F1 术语自解释：徽标 title / tooltip 用，不能只显示 3 个字母） */
const ICON_FULL_NAME: Record<string, string> = {
  'i-img': '图片',
  'i-pdf': 'PDF 文档',
  'i-sheet': 'Excel 表格',
  'i-doc': 'Word 文档',
  'i-ppt': 'PowerPoint 演示文稿',
  'i-zip': '压缩包',
  'i-txt': '文本',
  'i-other': '其它文件',
}

/** 中文格式名 → 具体扩展名（让「PDF 文档」在 `.pdf` 之外也说得清，如 `XLS` 是 `.xlsx` 还是 `.csv`） */
const EXT_FULL_NAME: Record<string, string> = {
  xlsx: 'Excel 表格（.xlsx）',
  xls: 'Excel 表格（旧版 .xls，仅可下载）',
  csv: 'CSV 表格（.csv）',
  docx: 'Word 文档（.docx）',
  doc: 'Word 文档（旧版 .doc，仅可下载）',
  pptx: 'PowerPoint 演示文稿（.pptx，暂不支持在线预览）',
  ppt: 'PowerPoint 演示文稿（旧版 .ppt，仅可下载）',
  pdf: 'PDF 文档',
  md: 'Markdown 文本（.md）',
  markdown: 'Markdown 文本（.md）',
  txt: '纯文本（.txt）',
  log: '日志文本（.log）',
  sql: 'SQL 脚本（.sql）',
  json: 'JSON 文本（.json）',
  yml: 'YAML 文本（.yml）',
  yaml: 'YAML 文本（.yaml）',
  xml: 'XML 文本（.xml）',
  html: '网页文件（.html，仅可下载）',
  htm: '网页文件（.htm，仅可下载）',
  png: '图片（.png）',
  jpg: '图片（.jpg）',
  jpeg: '图片（.jpeg）',
  gif: '图片（.gif）',
  webp: '图片（.webp）',
  bmp: '图片（.bmp）',
  svg: '矢量图（.svg）',
  zip: '压缩包（.zip）',
  rar: '压缩包（.rar）',
  '7z': '压缩包（.7z）',
  tar: '压缩包（.tar）',
  gz: '压缩包（.gz）',
  bz2: '压缩包（.bz2）',
}

/**
 * 取小写扩展名（不含点；无扩展名返回空串）。
 *
 * 与 `stores/docKind.extOf` 同算法（`dot <= 0` 视为无扩展名，`.gitignore` 这类隐藏文件不算有后缀）。
 * **这里不 import 它**：本模块被任务组件广泛引用，不想让一个纯字符串函数把 store 带进依赖链。
 */
export function extOf(name?: string | null): string {
  const s = String(name || '').trim()
  const dot = s.lastIndexOf('.')
  if (dot <= 0 || dot === s.length - 1) return ''
  return s.slice(dot + 1).toLowerCase()
}

/** 附件的最小字段：任务附件的 `screenshots[]/files[]` 只保证 `id/name/size/is_image`，没有 `ext` */
export interface DocLike {
  /** 扩展名（不含点）；**任务附件通常没有这个字段**，缺失时从 `name` 推 */
  ext?: string | null
  name?: string | null
  mime?: string | null
}

/** 统一取扩展名：优先 `ext`（专项文档由后端给，可能没有扩展名的文件也有 `ext`），否则从 `name` 推 */
function extOfDoc(doc: DocLike | null | undefined): string {
  const given = String(doc?.ext || '')
    .toLowerCase()
    .replace(/^\./, '')
  return given || extOf(doc?.name)
}

/** 是否图片（`<img>` 渲染；SVG 也走 `<img>`——img 不执行脚本，docs/20 §5.7） */
export function isImageExt(ext?: string | null): boolean {
  const e = String(ext || '')
    .toLowerCase()
    .replace(/^\./, '')
  return IMAGE_EXTS.has(e)
}

export function isPdfExt(ext?: string | null): boolean {
  const e = String(ext || '')
    .toLowerCase()
    .replace(/^\./, '')
  return e === 'pdf'
}

/** 是否纯文本（只读 `<pre>`） */
export function isTextExt(ext?: string | null): boolean {
  const e = String(ext || '')
    .toLowerCase()
    .replace(/^\./, '')
  return TEXT_EXTS.has(e)
}

/**
 * 文件徽标：`{ text, cls }`。
 *
 * ⚠️ **算法与 `docMeta.docIcon` 必须逐字一致**（A1：已有实现不要另造一套）。
 * 固定 3 字符：`docx→DOC`、`xlsx/xls/csv→XLS`、`pptx→PPT`、图片→`IMG`、**`pdf→PDF`**（A7）；
 * 文本类取扩展名前 3 字母（`md→MD`、`log→LOG`、`sql→SQL`），未知取 `FILE`。
 * 具体类型由文件名后缀提供，**不靠徽标区分 doc/docx**。
 */
export function docIcon(doc: DocLike | null | undefined): { text: string; cls: string } {
  const e = extOfDoc(doc)
  if (IMAGE_EXTS.has(e)) return { text: 'IMG', cls: 'i-img' }
  if (e === 'pdf') return { text: 'PDF', cls: 'i-pdf' }
  if (e === 'xlsx' || e === 'xls' || e === 'csv') return { text: 'XLS', cls: 'i-sheet' }
  if (e === 'docx' || e === 'doc') return { text: 'DOC', cls: 'i-doc' }
  if (e === 'pptx' || e === 'ppt') return { text: 'PPT', cls: 'i-ppt' }
  if (ARCHIVE_EXTS.has(e)) return { text: 'ZIP', cls: 'i-zip' }
  if (TEXT_EXTS.has(e)) return { text: e ? e.slice(0, 3).toUpperCase() : 'TXT', cls: 'i-txt' }
  return { text: e ? e.slice(0, 3).toUpperCase() : 'FILE', cls: 'i-other' }
}

/**
 * 徽标的中文全称（F1 术语自解释）。
 *
 * 例：`.pdf → PDF 文档`、`.xlsx → Excel 表格（.xlsx）`、`.doc → Word 文档（旧版 .doc，仅可下载）`。
 * **必须放在 `title` / tooltip 里**，只显示 `DOC/XLS/PDF` 用户看不懂。
 */
export function docIconFullName(doc: DocLike | null | undefined): string {
  const e = extOfDoc(doc)
  return EXT_FULL_NAME[e] || ICON_FULL_NAME[docIcon(doc).cls] || '其它文件'
}

/** 任务附件的点击行为（docs/19 §3.23.3 的 7 档） */
export type AttachKind = 'image' | 'pdf' | 'docx' | 'sheet' | 'text' | 'ppt' | 'download'

/**
 * 附件点击行为分发（`AttachmentList` 据此决定"开弹窗 / 开大图 / 直接下载"）。
 *
 * ⚠️ **只能返回"真的能看"的档位**（A8：绝不出现按钮能点、点了弹报错）：
 * `docx` 目前**没有**前端渲染器，服务端 `render/html` 也只吃文档库 id（`/documents/{id}`），
 * 任务附件没有对应接口 → 与 `pptx` 一起落到 `download`，由调用方提示"请下载查看"。
 * 等 20a 的 P2（`docx-preview` / `pptx-preview`）落地时，**在这里把档位改成 docx/ppt 即可**，
 * 4 处入口不用动。
 */
export function attachKind(doc: DocLike | null | undefined): AttachKind {
  const e = extOfDoc(doc)
  if (IMAGE_EXTS.has(e)) return 'image'
  if (e === 'pdf') return 'pdf'
  if (e === 'xlsx' || e === 'csv') return 'sheet'
  if (e === 'docx' || e === 'doc' || isTextExt(e)) {
    // `doc`（旧格式）永远只下载（§3.23.10），其余文本走只读 `<pre>`
    if (e === 'doc') return 'download'
    return isTextExt(e) ? 'text' : 'docx'
  }
  if (e === 'xls' || e === 'ppt' || e === 'pptx') return 'download'
  return 'download'
}

/**
 * 附件能否在线预览（= `attachKind` 落在可看的档位）。
 *
 * 注意 `docx` 在 {@link attachKind} 里暂时也返回 `download`，所以这里对 docx 是 **false**——
 * 与按钮上的提示保持一致，不能"先说能看、点开再降级"。
 */
export function canPreviewAttachment(doc: DocLike | null | undefined): boolean {
  const k = attachKind(doc)
  return k !== 'download'
}

/**
 * 表格类附件的扩展名是否真的能被服务端渲染出表格。
 *
 * 任务附件走的是**客户端**兜底（没有 `/files/{id}/render/html`）：
 * `.xlsx` 没有前端解析器 → 只能下载；`.csv` 是纯文本，可以当文本看。
 * 所以 `attachKind` 把两者都归到 `sheet`（同一个绿色徽标），点击时再用本函数区分。
 */
export function isCsvAttach(doc: DocLike | null | undefined): boolean {
  return extOfDoc(doc) === 'csv'
}

/**
 * 图片附件的 `is_image` 兜底判定。
 *
 * 后端 `screenshots[].is_image` / `progress[].files[].is_image` 是权威，但老数据可能缺；
 * ⚠️ 缺字段时**不能一律当图片**（`AuthImage` 会去拉字节，非图片会显示"加载失败"灰块）。
 * 这里按 `name`/`mime` 判，判不出来就当非图片（走徽标 + 下载，不会误导）。
 */
export function isImageAttachment(f: { name?: string | null; mime?: string | null; is_image?: boolean }): boolean {
  if (typeof f.is_image === 'boolean') return f.is_image
  if (isImageExt(extOf(f.name))) return true
  return /^image\//i.test(String(f.mime || ''))
}

/**
 * 后端文件类型字典是否把该扩展名列为"可在线预览"。
 *
 * 只给**任务附件**做一条补充判定：字典由后端下发（`GET /projects/doc-kinds`，唯一事实来源），
 * 但它是**专项**口径。任务附件不依赖它（没加载字典时这里返回 `false`，退化为上面的矩阵），
 * 避免"任务详情页必须先开专项才认识新格式"。
 */
export function dictAllowsPreview(ext: string | null | undefined): boolean {
  const e = String(ext || '')
    .toLowerCase()
    .replace(/^\./, '')
  if (!e) return false
  const store = useDocKindStore()
  if (!store.ready) return false
  return store.kindOfExt(e) !== 'binary'
}
