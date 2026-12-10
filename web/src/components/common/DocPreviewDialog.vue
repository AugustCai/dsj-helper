<template>
  <!--
    ⚠️ `el-dialog` 是**单根组件**：它的渲染函数里的根就是 `<div class="el-overlay">`。
    给 `<el-dialog class="xxx">` 传 class 会让 Vue 走"把 class 打到宿主元素、忽略组件自身的根"，
    结果 overlay 内部只剩下一个空的 `.el-overlay-dialog`，**弹窗永远不会显示内容**（真实踩坑）。
    所以弹窗类名必须通过官方 `class` 属性传（Element Plus 自己处理），不要写在标签上。
  -->
  <el-dialog
    v-model="visible"
    :title="doc ? doc.name : '文档预览'"
    width="min(1180px, 94vw)"
    top="4vh"
    destroy-on-close
    :class="'doc-preview-dialog'"
    @closed="onClosed"
  >
    <template v-if="doc">
      <!-- 元信息条：档位（F1 中文+说明）/ 大小 / 版本 / 修改人 / 修改时间 -->
      <div class="dp-meta">
        <!-- 档位说明是长文案（如「老版 Office 格式…不支持在线打开」），弹窗里不再用 tooltip；
             正文区下方有常显的 `.dp-kind-hint` 说明条 -->
        <el-tag size="small" :type="kindTagType(kindOfDoc(doc))" effect="plain">{{ kindLabel(kindOfDoc(doc)) }} · {{ extLabel(doc) }}</el-tag>
        <span class="num text-3">{{ fmtBytes(doc.size) }}</span>
        <span class="text-3">v{{ doc.current_version }}</span>
        <span class="text-3">修改人：{{ doc.updated_by_name || doc.uploaded_by_name || '-' }}</span>
        <RelativeTime :value="doc.updated_at || doc.created_at" />
        <span v-if="doc.download_count != null" class="text-3">下载 {{ doc.download_count }} 次</span>
        <div class="spacer" />
        <!--
          ⚠️ 必须 `canEdit && docEditable`：`canEdit` 只表示"这个人在本专项有 edit 能力"，
          不表示"这个**文件类型**能编辑"。只用前者会让 xlsx/csv（可预览档）在预览窗里
          出现「编辑」按钮，点下去编辑器又打不开（用户实测反馈的 bug）。
          任务附件（`source='file'`）**永远只读**，压根不显示编辑按钮（§3.23.10 明确不做在线编辑）。
        -->
        <el-button v-if="source === 'project' && canEdit && docEditable" size="small" type="primary" plain :icon="EditPen" @click="$emit('edit', doc)">编辑</el-button>
        <el-button size="small" :icon="Download" :loading="downloading" @click="onDownload">下载</el-button>
      </div>

      <!-- 服务端渲染的表格：多 sheet 切换 -->
      <div v-if="mode === 'sheet' && sheets.length" class="dp-tabs">
        <el-tabs v-model="activeSheet" size="small">
          <el-tab-pane v-for="(s, i) in sheets" :key="s.name + i" :label="s.name" :name="String(i)">
            <div v-if="s.truncated" class="dp-trunc">
              <el-alert type="warning" :closable="false" show-icon
                :title="`工作表「${s.name}」仅预览前 ${limits?.max_rows || 5000} 行 / ${limits?.max_cols || 100} 列，完整内容请下载`" />
            </div>
            <!--
              ⚠️ **全项目唯一允许 v-html 的地方**（docs/20 §6.2）：
              这里的内容由服务端 `GET /documents/{id}/render/html` 生成，
              服务端对每个单元格做了 `html.escape`（只输出文本节点，不输出 style/href），
              前端拿到的就是"已转义的表格 HTML"。**绝不允许**把用户上传的原始 HTML
              或任何前端拼接的字符串塞进 v-html（那是 XSS）。
            -->
            <div class="dp-sheet" v-html="s.html" />
          </el-tab-pane>
        </el-tabs>
        <div class="dp-note text-3">
          表格内容为只读预览；公式显示为「上次在 Excel 里保存时的计算结果」（服务端不重算）。
        </div>
      </div>

      <!--
        Word 文档（.docx）：服务端 `render_docx()` 已把正文转成**已转义的 HTML**
        （标题/段落/加粗斜体/表格/列表/图片），这里按文档流排版。
        ⚠️ 与表格分支同源，也是全项目仅有的 v-html 位置之一：内容由服务端逐段 `html.escape`，
        **绝不接受前端拼接或用户原始 HTML**（XSS）。
      -->
      <div v-else-if="mode === 'doc' && sheets.length" class="dp-doc">
        <div v-if="sheets[0].truncated" class="dp-trunc">
          <el-alert type="warning" :closable="false" show-icon
            :title="`文档内容较长，仅预览前 ${DOC_MAX_BLOCKS} 个段落/表格，完整内容请下载`" />
        </div>
        <div class="dp-doc-body" v-html="sheets[0].html" />
        <div class="dp-note text-3">Word 内容为只读预览；复杂排版（页眉页脚、文本框、批注）不保证与本地 Word 完全一致。</div>
      </div>

      <!-- 图片 / PDF / HTML：走鉴权 blob（严禁 iframe src 直连 API） -->
      <!--
        `source='file'`（任务附件）必须换成 `/files/{id}/raw`：文档库的 `/documents/{id}/raw`
        走 `project._capability()` 鉴权，任务附件走 `file.can_read()`，**两套鉴权不能互换**
        （docs/19 §3.23.4 / 20a §4.1）——拿错端点就是 403。
      -->
      <AuthBlobFrame
        v-else-if="mode === 'blob'"
        :key="`${doc.id}-${reloadKey}`"
        :mime="doc.mime || ''"
        :filename="doc.name"
        :url="source === 'file' ? `/files/${doc.id}/raw` : `/documents/${doc.id}/raw`"
        height="72vh"
        :mode="doc.ext === 'pdf' ? 'pdf' : undefined"
        @error="onBlobError"
      />

      <!-- 纯文本：只读 <pre>（>1MB 也很快，不引 CodeMirror 的额外体积） -->
      <div v-else-if="mode === 'text'" class="dp-text">
        <div v-if="textLoading" class="dp-center"><el-icon class="is-loading"><Loading /></el-icon> 文本加载中…</div>
        <pre v-else-if="textError" class="dp-pre dp-err">{{ textError }}</pre>
        <template v-else>
          <div v-if="textTruncated" class="dp-trunc">
            <el-alert type="warning" :closable="false" show-icon title="文本较大，仅展示前 20 万字符，完整内容请下载" />
          </div>
          <pre class="dp-pre">{{ textContent }}</pre>
        </template>
      </div>

      <!-- 不支持在线预览 / 加载失败：**必须给提示 + 下载按钮**，不能静默 -->
      <div v-else class="dp-fallback">
        <el-result :icon="mode === 'unsupported' ? 'info' : 'warning'" :title="fallbackTitle" :sub-title="fallbackSub">
          <template #extra>
            <el-button type="primary" :icon="Download" :loading="downloading" @click="onDownload">下载文件</el-button>
            <el-button v-if="mode === 'failed'" @click="retryPreview">重试预览</el-button>
          </template>
        </el-result>
      </div>
    </template>

    <div v-else class="dp-center"><el-icon class="is-loading"><Loading /></el-icon> 加载中…</div>
  </el-dialog>
</template>

<script setup lang="ts">
import { Download, EditPen, Loading } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { downloadFile, errorMessage } from '@/api/http'
import {
  downloadDocument,
  fetchDocumentBlob,
  fetchFileBlob,
  getDocumentText,
  renderDocumentHtml,
  renderFileHtml,
  type ProjectDocument,
  type SheetHtml,
} from '@/api/project'
import AuthBlobFrame from '@/components/common/AuthBlobFrame.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import {
  canEditDoc,
  canPreviewDoc,
  extLabel,
  extNorm,
  fmtBytes,
  isImageDoc,
  isTextKind,
  kindLabel,
  kindOfDoc,
  renderOfDoc,
} from '@/views/project/components/docMeta'

/**
 * 专项文档预览器（docs/20 §6.4 统一链路）。
 *
 * | 情况 | 渲染方式 |
 * |------|----------|
 * | `render=server_html`（xlsx/csv） | `GET /documents/{id}/render/html` → 多 sheet tab + v-html（**服务端已转义**） |
 * | `render=native`（图片/PDF/HTML） | 鉴权 blob → `<img>` / `<iframe :src="blobUrl">` |
 * | `render=editable`（纯文本） | 鉴权 blob → `blob.text()` → 只读 `<pre>` |
 * | `render=client_mammoth`（docx，mammoth 未接入）/ `none` | 友好提示「暂不支持在线预览，请下载」+ 下载按钮 |
 * | 失败 / 超限 | 降级为下载，**带提示**（不静默） |
 *
 * **第二处消费方：任务附件（docs/19 §3.23 F5 / 20a §4.1，`source='file'`）**
 * 同一套渲染器服务两个"文件来源"，但它们**不是同一个资源**，字节端点与鉴权都不同：
 *
 * | | 文档库 `source='project'`（默认） | 任务附件 `source='file'` |
 * |---|---|---|
 * | 字节 | `/documents/{id}/raw`（专项成员 `_capability()`） | `/files/{id}/raw`（`file.can_read()`） |
 * | 文本 | `/documents/{id}/content`（编码探测，需 edit 能力）→ 失败回退 blob | **只能** `/files/{id}/raw` → `blob.text()` |
 * | 表格 / Word | `/documents/{id}/render/html`（服务端渲染） | 无对应接口 → 提示"暂不支持在线预览，请下载查看" |
 * | 编辑 | 有（`edit` 能力 + 可编辑档） | 永远没有（§3.23.10） |
 *
 * ⚠️ 文本**绝不能**挪用到 `/documents/{id}/content`：它要 `edit` 能力，任务附件没有，
 * 而且用文件 id 去查文档只会 404（§3.23.5 坑 3）。
 * 所有字节都经 `api/http.ts` 的鉴权实例取得；objectURL 的生命周期在 `AuthBlobFrame`
 * 内部释放，文本模式取完即 `blob.text()`，不留 objectURL。
 */
const props = withDefaults(
  defineProps<{
    modelValue: boolean
    /** 文档库用 `ProjectDocument`；任务附件由 `AttachmentList` 适配成同形状的轻量对象 */
    doc: ProjectDocument | null
    /** 是否可进入编辑（由父页面按 `capabilities.edit` 计算） */
    canEdit?: boolean
    /**
     * 文件来源：`project` 文档库（默认，行为与改造前**逐行一致**）/ `file` 任务附件（`file_object`）。
     * 默认值必须是 `'project'`——文档库那些调用点一个都没传这个 prop。
     */
    source?: 'project' | 'file'
  }>(),
  { canEdit: false, source: 'project' },
)

/** 当前文档这个**文件类型**是否可编辑（与 `canEdit` 权限位是两件事：xlsx 可预览不可编辑） */
const docEditable = computed(() => canEditDoc(props.doc))
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'edit', doc: ProjectDocument): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

type Mode = 'blob' | 'sheet' | 'doc' | 'text' | 'unsupported' | 'failed' | 'idle'
const mode = ref<Mode>('idle')
const sheets = ref<SheetHtml[]>([])
const limits = ref<{ max_rows: number; max_cols: number } | undefined>(undefined)
/** Word 正文预览的块数上限（与后端 `document_service.DOCX_MAX_BLOCKS` 同值，仅用于截断提示文案） */
const DOC_MAX_BLOCKS = 3000
const activeSheet = ref('0')
const downloading = ref(false)
const reloadKey = ref(0)
const failMsg = ref('')

const textContent = ref('')
const textLoading = ref(false)
const textError = ref('')
const textTruncated = ref(false)
/** 文本上限：前端只取前 20 万字符（超过的只读预览没有意义，反而卡死浏览器） */
const TEXT_PREVIEW_MAX = 200000
let disposed = false
let seq = 0

const fallbackTitle = computed(() => (mode.value === 'failed' ? '预览失败' : '该格式暂不支持在线预览'))
const fallbackSub = computed(() => {
  if (mode.value === 'failed') return failMsg.value || '文件读取失败，可能已损坏或超出在线预览上限，请下载查看。'
  if (props.source === 'file') return `该格式暂不支持在线预览，请下载查看「${props.doc?.name || ''}」。`
  return `「${extLabel(props.doc)}」文件需要下载后用本地软件打开。`
})

function kindTagType(k: string): 'primary' | 'success' | 'warning' | 'info' {
  if (k === 'editable') return 'primary'
  if (k === 'preview') return 'success'
  if (k === 'legacy') return 'warning'
  return 'info'
}

/** 依据后端口径决定渲染方式 */
function resolveMode(doc: ProjectDocument | null): Mode {
  if (!doc) return 'idle'
  if (!canPreviewDoc(doc)) return 'unsupported'
  const render = renderOfDoc(doc)
  // Word 文档：服务端同样走 `render/html`（返回 `sheets[0].html` 为**正文 HTML**），
  // 但**不能用表格的 sheet 分支**——那会多一个无意义的 tab、底部还写着"Excel 公式"的注释，
  // 而且 `.dp-sheet` 的样式是按表格单元格做的（含边框/nowrap），Word 正文会被挤成一行行。
  if (render === 'server_html') {
    if (extNorm(doc.ext) === 'docx') return 'doc'
    return 'sheet'
  }
  // 文本档必须最先判定：字典里文本没有 `render` 条目（= 'none'），不能落到 `unsupported`
  if (isTextKind(doc)) return 'text'
  if (render === 'editable') return 'text'
  // 图片 / PDF：鉴权 blob → 浏览器原生渲染
  if (isImageDoc(doc) || extNorm(doc?.ext) === 'pdf') return 'blob'
  if (render === 'native') return 'blob'
  return 'unsupported'
}

/**
 * 任务附件（`source='file'`）的渲染方式。
 *
 * 2026-12-10 起 `sheet` / `doc`（xlsx / csv / docx）**也能渲染**：后端新增
 * `GET /files/{id}/render/html`（复用文档库的同一份渲染器，鉴权走 `file.can_read`），
 * 响应结构与文档库同构，所以这里直接沿用 `resolveMode` 的结果即可。
 *
 * ⚠️ 这里**不重算**"能不能预览"，那份矩阵在 `utils/docIcon.attachKind()`，两处必须同口径：
 * 那边返回 `download` 的格式（pptx / doc / xls / 压缩包），`AttachmentList` 根本不会打开本弹窗。
 */
function resolveFileMode(doc: ProjectDocument | null): Mode {
  if (!doc) return 'idle'
  return resolveMode(doc)
}

/**
 * 文本预览：`source='file'`（任务附件）**只能**走 `GET /files/{id}/raw` + `blob.text()`
 * （§3.23.5 坑 3：`/documents/{id}/content` 要 `edit` 能力、且按文档 id 查，拿文件 id 只会 404）；
 * 文档库维持原样（`/documents/{id}/content` 带编码探测 → 失败回退鉴权 blob）。
 *
 * 字节统一经 `fetchFileBlob` / `fetchDocumentBlob`（`api/http.ts` 的鉴权实例，自动带 token），
 * **禁止**把 `/api/v1/files/{id}` 写进 `<img src>` / `<iframe src>`：原生请求不带 token
 * → 401 → 拦截器判"会话过期"跳登录。
 */
async function loadText(doc: ProjectDocument) {
  const my = ++seq
  textLoading.value = true
  textError.value = ''
  textContent.value = ''
  textTruncated.value = false
  try {
    let raw = ''
    if (props.source === 'file') {
      // 任务附件**只有** `/files/{id}/raw` 一条路（§3.23.5 坑 3：content 接口要 edit 能力且按文档 id 查）
      const blob = await fetchFileBlob(doc.id)
      if (my !== seq || disposed) return
      raw = await blob.text()
      textTruncated.value = raw.length > TEXT_PREVIEW_MAX
    } else {
      // 优先走 `GET /documents/{id}/content`：它做了编码探测（utf-8 → gb18030）与 BOM/换行处理，
      // 中文文本不会乱码。但该接口需要 `edit` 能力（只读成员/viewer 会被 403）→ 回退鉴权 blob。
      try {
        const content = await getDocumentText(doc.id)
        if (my !== seq || disposed) return
        raw = content.text || ''
        textTruncated.value = !!content.truncated || raw.length > TEXT_PREVIEW_MAX
      } catch {
        const blob = await fetchDocumentBlob(doc.id)
        if (my !== seq || disposed) return
        raw = await blob.text()
        textTruncated.value = raw.length > TEXT_PREVIEW_MAX
      }
    }
    if (my !== seq || disposed) return
    textContent.value = raw.length > TEXT_PREVIEW_MAX ? raw.slice(0, TEXT_PREVIEW_MAX) : raw
  } catch (e) {
    if (my !== seq || disposed) return
    textError.value = `文本加载失败：${errorMessage(e)}。可改用「下载」查看原文件。`
  } finally {
    if (my === seq) textLoading.value = false
  }
}

async function loadSheets(doc: ProjectDocument) {
  const my = ++seq
  try {
    // `source='file'` 走任务附件的渲染端点（同一个渲染器、同样的响应结构），
    // 文档库仍走 `/documents/{id}/render/html`——两套鉴权不可互换（docs/19 §3.23.4）。
    const res = props.source === 'file' ? await renderFileHtml(doc.id) : await renderDocumentHtml(doc.id)
    if (my !== seq || disposed) return
    if (!res.supported || !res.sheets?.length) {
      // 服务端明确不支持 / 渲染失败：降级为下载，**必须有提示**
      mode.value = 'failed'
      failMsg.value = res.message || res.reason || '服务端未能渲染该表格（可能文件损坏或超过预览上限），请下载查看。'
      return
    }
    sheets.value = res.sheets
    limits.value = res.limits
    activeSheet.value = '0'
  } catch (e) {
    if (my !== seq || disposed) return
    mode.value = 'failed'
    failMsg.value = `渲染失败：${errorMessage(e)}。请下载查看。`
  }
}

function init() {
  const doc = props.doc
  if (!doc || !props.modelValue) return
  sheets.value = []
  failMsg.value = ''
  const m = props.source === 'file' ? resolveFileMode(doc) : resolveMode(doc)
  mode.value = m
  if (m === 'sheet' || m === 'doc') void loadSheets(doc)
  else if (m === 'text') void loadText(doc)
}

watch(
  () => [props.modelValue, props.doc?.id, props.source],
  () => {
    if (props.modelValue) init()
  },
  { immediate: true },
)

/**
 * 下载的端点必须跟着 `source` 走：`downloadDocument()` 固定打 `/documents/{id}/download`
 * （文档库鉴权），拿任务附件 id 去打会 403/404。任务侧用 `file_object` 的
 * `GET /files/{id}?download=1`（见 `http.ts` 的 `downloadFile`）。
 */
async function onDownload() {
  const doc = props.doc
  if (!doc) return
  downloading.value = true
  try {
    // `downloadFile`（任务附件）内部自己 catch 错误并 toast，返回值是 `Promise<void>`
    // → 不判断成败；`downloadDocument`（文档库）失败会 reject → 由下面的 catch 兜。
    if (props.source === 'file') await downloadFile(doc.id, doc.name)
    else await downloadDocument(doc.id, doc.name)
    ElMessage.success(`已开始下载「${doc.name}」`)
  } catch (e) {
    ElMessage.error(`下载失败：${errorMessage(e)}`)
  } finally {
    downloading.value = false
  }
}

/** blob 模式加载失败：把预览降级成"下载提示"（含原因），不让用户面对一个白框 */
function onBlobError(msg: string) {
  failMsg.value = `预览加载失败：${msg}。可能文件较大或格式异常，请下载查看。`
  mode.value = 'failed'
}

function retryPreview() {
  reloadKey.value++
  init()
}

/** 关闭时清理：文本/表格数据丢弃（objectURL 由 AuthBlobFrame 卸载时释放） */
function onClosed() {
  sheets.value = []
  textContent.value = ''
  textError.value = ''
  failMsg.value = ''
  mode.value = 'idle'
}

onBeforeUnmount(() => {
  disposed = true
})
</script>

<style scoped lang="scss">
.dp-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 8px 12px;
  margin-bottom: 10px;
  background: var(--dsj-bg);
  border-radius: var(--dsj-radius-sm);
  font-size: 12px;
}
.dp-center {
  padding: 60px 0;
  text-align: center;
  color: var(--dsj-text-3);
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}
.dp-tabs :deep(.el-tabs__content) { padding-top: 4px; }
.dp-sheet {
  max-height: 64vh;
  overflow: auto;
  border: 1px solid var(--dsj-border);
  border-radius: var(--dsj-radius-sm);
  :deep(table) { border-collapse: collapse; font-size: 12px; }
  :deep(td),
  :deep(th) {
    border: 1px solid var(--dsj-border);
    padding: 3px 8px;
    white-space: nowrap;
    max-width: 320px;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  :deep(th) { background: #fafbfc; font-weight: 600; position: sticky; top: 0; z-index: 1; }
}
.dp-trunc { margin-bottom: 8px; }
.dp-note { font-size: 12px; margin-top: 8px; }
.dp-text {
  max-height: 70vh;
  overflow: auto;
  border: 1px solid var(--dsj-border);
  border-radius: var(--dsj-radius-sm);
  background: #fff;
}
.dp-pre {
  margin: 0;
  padding: 12px;
  font-family: var(--dsj-font-mono);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
  color: var(--dsj-text-1);
}
.dp-err { color: var(--dsj-danger); }
.dp-fallback { padding: 24px 0; }

/* ================================================================ Word 文档正文
 * 后端 `render_docx()` 输出的是**文档流 HTML**（h1~h6 / p / table / ul / ol / img / strong），
 * 与 xlsx 的表格 HTML 完全不同：这里要的是"像文档一样读"，不能用 `.dp-sheet` 的单元格样式
 * （它会加 nowrap + 边框，把正文挤成一行行、还看不出段落层次）。
 */
.dp-doc {
  max-height: 64vh;
  overflow: auto;
}
.dp-doc-body {
  padding: 20px 24px;
  background: var(--dsj-surface);
  border: 1px solid var(--dsj-border);
  border-radius: var(--dsj-radius-sm);
  /* 文档类内容行高要宽松，13px 是表格/表单口径，正文读起来挤 */
  font-size: 14px;
  line-height: 1.75;
  color: var(--dsj-text-1);
  word-break: break-word;

  :deep(h1), :deep(h2), :deep(h3), :deep(h4), :deep(h5), :deep(h6) {
    margin: 1.2em 0 0.6em;
    font-weight: 600;
    line-height: 1.4;
  }
  :deep(h1) { font-size: 22px; }
  :deep(h2) { font-size: 19px; }
  :deep(h3) { font-size: 17px; }
  :deep(h4) { font-size: 15px; }
  :deep(h5), :deep(h6) { font-size: 14px; }
  :deep(h1:first-child), :deep(h2:first-child), :deep(p:first-child) { margin-top: 0; }

  :deep(p) { margin: 0 0 0.75em; }
  /* 后端对空段落输出 `<p class="dsj-docx-empty">&nbsp;</p>`，不要给它额外外边距 */
  :deep(p.dsj-docx-empty) { margin: 0; min-height: 0.9em; }

  :deep(table) {
    border-collapse: collapse;
    margin: 0.8em 0;
    font-size: 13px;
    line-height: 1.5;
  }
  :deep(th), :deep(td) {
    border: 1px solid var(--dsj-border);
    padding: 5px 10px;
    text-align: left;
    vertical-align: top;
    /* 与表格预览不同：**允许换行**，不然长文本被 nowrap 撑成超宽 */
    white-space: normal;
  }
  :deep(th) { background: var(--dsj-bg); font-weight: 600; }

  :deep(ul), :deep(ol) { margin: 0.5em 0 0.75em; padding-left: 1.8em; }
  :deep(li) { margin: 0.15em 0; }

  :deep(img) {
    max-width: 100%;
    height: auto;
    border-radius: 4px;
  }
  :deep(strong) { font-weight: 600; }
  :deep(u) { text-decoration: underline; }
  :deep(em) { font-style: italic; }
}
</style>
