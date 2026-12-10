<template>
  <!--
    任务附件统一渲染（docs/19 §3.23 F6）：问题描述 / 子任务 / 处理记录 / 建单弹窗**共用一份**，
    不再各写一套「通用灰图标 + 一律下载」。

    - 图片：保持 `AuthImage` 缩略图（大图可左右切换，**不动 AuthImage**）；
    - 非图片：`docIcon` 彩色扩展名徽标 + 文件名 + 大小 + 「预览 / 下载」；
    - 点击按 `attachKind()` 分发：图片 → 大图；PDF / 文本（含 .csv）→ `DocPreviewDialog source="file"`；
      其它（docx/xlsx/pptx/压缩包/老格式）→ 直接下载，并**明确提示**"该格式暂不支持在线预览"。

    ⚠️ **禁止**把 `/api/v1/files/{id}` 写进 `src` / `href`：`GET /files/{id}` 要
    `Authorization: Bearer`，原生请求不带 token → 401 → 拦截器判定"会话过期"跳登录。
    字节一律经 `AuthImage`（axios blob）或 `downloadFile()`（鉴权 blob）取得。
  -->
  <div class="attachments" :class="`attachments--${variant}`">
    <div v-for="f in files" :key="f.id" class="att-row" :class="{ 'is-image': isImg(f) }">
      <!-- 图片：缩略图（点击 = 大图，可左右切换） -->
      <AuthImage
        v-if="isImg(f)"
        :file-id="f.id"
        :preview-i-ds="imageIds"
        :preview-start="imageStartFor(f)"
        fit="cover"
        :cls="`att-thumb att-thumb--${variant}`"
      />

      <!-- 非图片：彩色扩展名徽标。⚠️ `title` 必须是中文全称（AGENTS §4.0 F1：只有 3 个字母没人看得懂） -->
      <span v-else class="doc-icon" :class="[docIcon(f).cls, sizeClass]" :title="docIconFullName(f)">
        {{ docIcon(f).text }}
      </span>

      <div class="att-meta">
        <a class="att-name" href="javascript:void(0)" :title="displayName(f)" @click="onOpen(f)">{{ displayName(f) }}</a>
        <span v-if="f.size" class="att-size text-3">{{ fmtBytes(f.size) }}</span>
      </div>

      <div class="att-ops">
        <el-tooltip v-bind="TOOLTIP_DENSE" :content="actionTip(f)" placement="top">
          <span class="op-wrap">
            <el-button size="small" text type="primary" :loading="busyId === f.id" @click="onOpen(f)">
              {{ mainActionText(f) }}
            </el-button>
          </span>
        </el-tooltip>
        <el-button v-if="canDownload" size="small" text :loading="busyId === f.id" @click="onDownload(f)">下载</el-button>
        <el-button v-if="editable" size="small" text type="danger" @click="emit('remove', f)">移除</el-button>
      </div>
    </div>

    <!--
      预览弹窗：**必须传 `source="file"`**。默认（`project`）会去请求 `/documents/{id}/raw`，
      那是专项文档库的鉴权口径，拿文件 id 只会 404（docs/19 §3.23.4）。
    -->
    <DocPreviewDialog v-model="previewVisible" :doc="previewDoc" source="file" />
  </div>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, getCurrentInstance, ref } from 'vue'

import { downloadFile } from '@/api/http'
import type { ProjectDocument } from '@/api/project'
import AuthImage from '@/components/common/AuthImage.vue'
import DocPreviewDialog from '@/components/common/DocPreviewDialog.vue'
import {
  attachKind,
  canPreviewAttachment,
  docIcon,
  docIconFullName,
  extOf,
  isCsvAttach,
  isImageAttachment,
} from '@/utils/docIcon'
import { fmtBytes } from '@/views/project/components/docMeta'
import { TOOLTIP_DENSE } from '@/utils/tooltip'

/**
 * 附件项：后端 `screenshots[]` / `progress[].files[]` / `subtasks[].files[]` 的字段并集。
 *
 * 注意任务附件**没有 `ext` / `kind`**（不是文档库对象，鉴权走 `file.can_read`），
 * 扩展名只能从 `name` 推；`name` 也是可选的（老数据只存了 id）。
 */
export interface AttachmentFile {
  id: number
  name?: string | null
  size?: number | null
  /** 后端权威判定；缺字段时按 `name`/`mime` 兜底（见 `isImageAttachment`） */
  is_image?: boolean
  mime?: string | null
  /** 历史数据会带 `/api/v1/files/{id}`；**渲染时一律不用**，保留只为类型兼容 */
  url?: string
}

const props = withDefaults(
  defineProps<{
    files: AttachmentFile[]
    /**
     * 显示形态（A5 三种尺寸，不复制样式）：
     * - `list`：列表行（36px，问题描述 / 子任务）；
     * - `chip`：时间线小卡片（32px，处理记录）；
     * - `thumb`：缩略图卡片（图片 64×64 / 非图片 `--lg` 徽标，建单弹窗）。
     */
    variant?: 'list' | 'chip' | 'thumb'
    /** 是否显示「移除」按钮（编辑态用；点击向上抛 `remove`，由父组件决定怎么改 `file_ids`） */
    editable?: boolean
    /** 是否显示「下载」按钮（只读场景可关掉，但点击文件名仍会分发） */
    canDownload?: boolean
  }>(),
  { variant: 'list', editable: false, canDownload: true },
)

const emit = defineEmits<{
  (e: 'remove', f: AttachmentFile): void
  (e: 'preview', f: AttachmentFile): void
}>()

/** 徽标尺寸：list/chip 用 `--sm`（30×22，默认），thumb 用 `--lg`（64×56） */
const sizeClass = computed(() => (props.variant === 'thumb' ? 'doc-icon--lg' : 'doc-icon--sm'))

const previewVisible = ref(false)
const previewDoc = ref<ProjectDocument | null>(null)
const busyId = ref<number | null>(null)

function isImg(f: AttachmentFile) {
  return isImageAttachment(f)
}

/**
 * 同组可左右切换的图片 id（顺序与列表一致）。
 *
 * `AuthImage` 的 `previewStart` 是"在 `previewIds` 里的下标"，不是数组下标 →
 * 混着图片与非图片时，必须按**图片子列表**算（直接传 `v-for` 的 index 会指到别的图）。
 */
const imageIds = computed(() => props.files.filter(isImg).map((f) => f.id))

/** 每张缩略图自己的预览起始下标 = 它在**图片子列表**里的位置（点它自己时从它开始） */
function imageStartFor(f: AttachmentFile) {
  return Math.max(0, imageIds.value.indexOf(f.id))
}

/**
 * 点图片的「预览」按钮 / 文件名时：把大图打开到那张图。
 *
 * `AuthImage` 的大图有两种打开方式：点缩略图（它自己算起始下标）或父组件用
 * `v-model:preview-visible` + `previewStart` 受控打开。`AttachmentList` 不是 `AuthImage` 的父级
 * 也拿不到它的 ref，所以在**本组件内部**复制一个隐藏的 `AuthImage` 锚点太脏；
 * 这里改为把大图请求交给**父组件**（`preview` 事件），由渲染缩略图的父组件转发给 `AuthImage`。
 * 父组件没接 `preview` 时给一句操作指引，不能"点了没反应"（A8 的降级说明要求）。
 */
function requestImagePreview(f: AttachmentFile) {
  const listens = !!getCurrentInstance()?.vnode.props?.onPreview
  if (listens) {
    emit('preview', f)
    return
  }
  ElMessage.info(`点击缩略图即可查看「${displayName(f)}」大图，多张图片可左右切换`)
}

function displayName(f: AttachmentFile) {
  return f.name || `附件 #${f.id}`
}

/** 是否"点开能看"（图片 / PDF / Word / Excel / 文本；pptx、压缩包、老格式一律下载） */
function canPreview(f: AttachmentFile) {
  return isImg(f) || canPreviewAttachment(f)
}

function actionTip(f: AttachmentFile) {
  if (isImg(f)) return '查看大图'
  if (canPreview(f)) return `在线预览（${docIconFullName(f)}）`
  // A8：绝不出现"按钮能点、点了白框" → 按钮文案直接是「下载」，tooltip 说明原因
  return `${docIconFullName(f)}暂不支持在线预览，点击下载查看`
}

/**
 * 走"降级下载"的格式：`attachKind` 判定的 `download` 档
 * （pptx / doc / xls / 压缩包 / 含宏容器；`docx`、`xlsx` 现在有服务端渲染，不再落这里）。
 */
function fallsBackToDownload(f: AttachmentFile): boolean {
  return attachKind(f) === 'download'
}

/** 「预览 / 下载」主按钮的文案 */
function mainActionText(f: AttachmentFile) {
  if (isImg(f)) return '预览'
  return fallsBackToDownload(f) ? '下载' : '预览'
}

/**
 * 把附件适配成 `DocPreviewDialog` 需要的 `ProjectDocument`（**不改类型本身**，F5 的约定）。
 *
 * 任务附件没有"档位/版本"概念，但 `DocPreviewDialog` 的 `resolveMode()` **同时依赖 `kind` 与 `render`**：
 * - `kind === 'editable'` → 走文本分支（`isTextKind()` 就是判这个）；
 * - `render === 'server_html'` → 走 docx / 表格分支。
 * 所以这里必须**按真实类型填**，两个字段都写死会让 txt/md 掉进 unsupported（真实 bug：任务附件
 * 文本点开只有「下载」，v1.12 修复——`kind` 之前被写死成 `'preview'`）。
 * 没有扩展名的老附件无法判定类型 → 直接下载，不弹空框。
 */
function toPreviewDoc(f: AttachmentFile): ProjectDocument | null {
  const ext = extOf(f.name)
  if (!ext || isImg(f) || !canPreviewAttachment(f)) return null
  const kind = attachKind(f)
  // 服务端渲染（xlsx/docx/csv）用 server_html；文本用 editable；pdf 用 native（浏览器内置）
  const render: ProjectDocument['render'] =
    kind === 'sheet' || kind === 'docx' ? 'server_html' : kind === 'text' ? 'editable' : 'native'
  return {
    id: f.id,
    project_id: 0,
    folder_id: null,
    name: displayName(f),
    // `kind` 必须与 `render` 同口径：文本档是 'editable'，其余是 'preview'
    kind: kind === 'text' ? 'editable' : 'preview',
    ext,
    mime: f.mime || null,
    size: Number(f.size || 0),
    current_version: 1,
    tags: [],
    render,
    in_trash: false,
  } as ProjectDocument
}

function openPreview(f: AttachmentFile) {
  const doc = toPreviewDoc(f)
  if (!doc) return false
  previewDoc.value = doc
  previewVisible.value = true
  emit('preview', f)
  return true
}

/**
 * 点击分发（§3.23.3 矩阵）。
 *
 * - 图片：缩略图点开大图由 `AuthImage` 负责（带左右切换）；点文件名 / 「预览」按钮时
 *   向上抛 `preview` 事件（父组件可用受控预览打开），没有父级受控预览时给出操作提示，
 *   **不允许"点了没反应"**。
 * - `.xlsx` / `docx` / `pptx` / 压缩包 / 老格式：直接下载 + **明确说明**原因（A8，不能静默）；
 * - PDF / 文本（含 `.csv`）：开 `DocPreviewDialog`（`source="file"`）。
 */
function onOpen(f: AttachmentFile) {
  if (isImg(f)) {
    requestImagePreview(f)
    return
  }
  if (fallsBackToDownload(f)) {
    void onDownload(f, true)
    return
  }
  if (!openPreview(f)) void onDownload(f, true)
}

/**
 * 下载（鉴权 blob，**文件名以界面显示为准**）。
 *
 * `explain=true` 用于"点了预览却得到下载"的降级路径：A8 要求降级必须说明原因，
 * 不能静默把一次点击变成下载。
 */
async function onDownload(f: AttachmentFile, explain = false) {
  busyId.value = f.id
  try {
    // ⚠️ `downloadFile` 返回 `Promise<void>` 且内部自己 catch（失败只 toast、不 reject），
    // 所以这里**无法**区分成败，只能在发起后给一句提示；失败提示由它自己弹。
    await downloadFile(f.id, f.name || undefined)
    if (explain) ElMessage.info(`${docIconFullName(f)}暂不支持在线预览，已开始下载`)
  } finally {
    busyId.value = null
  }
}
</script>

<style scoped lang="scss">
.attachments {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

/* ---------------- list / chip：横向一行 ---------------- */
.attachments--list .att-row,
.attachments--chip .att-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding: 0 4px 0 6px;
  border-radius: 6px;
}

/* list 档：36px 行，hover 底色，与专项文档表格行同观感（§3.23.7） */
.attachments--list .att-row {
  height: 36px;
}

.attachments--list .att-row:hover {
  background: var(--dsj-bg);
}

/* chip 档（处理记录时间线）：32px 小卡片，与原有 `.file-chip` 同高度 */
.attachments--chip {
  flex-direction: row;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.attachments--chip .att-row {
  height: 32px;
  max-width: 320px;
  border: 1px solid var(--dsj-border-soft);
  background: var(--dsj-bg);
  padding: 0 2px 0 6px;
}

/* ---------------- thumb 档（建单弹窗）：竖排缩略图卡片 ---------------- */
.attachments--thumb {
  flex-direction: row;
  flex-wrap: wrap;
  gap: 8px;
  align-items: flex-start;
}

.attachments--thumb .att-row {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  width: 88px;
  min-width: 0;
}

.attachments--thumb .att-meta {
  width: 100%;
  flex-direction: column;
  gap: 0;
}

.attachments--thumb .att-name {
  /* 建单缩略图：文件名两行截断（§3.23.7） */
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  white-space: normal;
  word-break: break-all;
  line-height: 1.35;
  font-size: 11px;
}

.attachments--thumb .att-ops {
  gap: 0;
}

.attachments--thumb .att-ops :deep(.el-button) {
  height: 20px;
  padding: 0 2px;
  font-size: 11px;
}

/* ---------------- 缩略图：列表 30×22 / chip 22×22 / 建单 64×64 ---------------- */
.att-thumb {
  flex: none;
  border-radius: 3px;
  cursor: zoom-in;
}

.att-thumb--list {
  width: 30px;
  height: 22px;
}

.att-thumb--chip {
  width: 22px;
  height: 22px;
}

.att-thumb--thumb {
  width: 64px;
  height: 64px;
  border: 1px solid var(--dsj-border-soft);
}

/* ---------------- 文件名 / 大小 / 操作 ---------------- */
.att-meta {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.att-name {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  color: var(--dsj-primary);
  text-decoration: none;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.att-name:hover {
  text-decoration: underline;
}

.att-size {
  flex: none;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.att-ops {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: none;
}

/* el-button 兄弟间默认有 margin-left，row 里靠 gap 排版，清零避免右侧多一截空白 */
.att-ops :deep(.el-button + .el-button),
.att-ops .op-wrap + :deep(.el-button) {
  margin-left: 0;
}

.op-wrap {
  display: inline-flex;
}
</style>
