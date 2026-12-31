<template>
  <!-- 运维任务「处理记录」时间线（docs/18 §13.3）：运维任务的核心内容载体 -->
  <div class="progress-list">
    <!--
      简化版（任务详情优化）：默认只展示有实际内容的关键记录（添加处理记录 / 备注 / 上传文档 / 主任务流转），
      过滤掉子任务状态变化、AI 拆解步骤、步骤编辑、指派等辅助记录；需要追溯时可一键展开全部。
    -->
    <div v-if="items.length" class="progress-toolbar">
      <span class="progress-summary">
        共 {{ items.length }} 条记录<template v-if="hiddenCount">，已隐藏 {{ hiddenCount }} 条状态变化 / 指派 / 拆解等辅助记录</template>
      </span>
      <el-button v-if="hiddenCount" link size="small" type="primary" @click="showAll = !showAll">
        {{ showAll ? '仅看重要记录' : `查看全部 ${items.length} 条` }}
      </el-button>
    </div>

    <el-empty v-if="!visibleItems.length" description="暂无处理记录" :image-size="60" />

    <div v-for="(rec, idx) in visibleItems" :key="rec.id" class="rec" :class="{ latest: idx === visibleItems.length - 1 }">
      <div class="rec-head">
        <span class="rec-index">{{ idx + 1 }}</span>
        <span class="rec-time">{{ fmtTime(rec.created_at) }}</span>
        <span class="rec-actor">{{ rec.actor_name }}</span>
        <el-tag size="small" :type="tagType(rec.action)" effect="plain">{{ rec.action_label || actionLabel(rec.action) }}</el-tag>
        <!-- 三方任务系统（docs/34）：来自 TMS 的进度汇报徽标 -->
        <el-tag v-if="rec.source === 'tms' || rec.tms_author" size="small" type="info" effect="plain" title="来自三方任务管理系统的进度汇报">三方</el-tag>
        <span v-if="rec.tms_author" class="rec-actor">{{ rec.tms_author }}</span>
        <span v-if="rec.tms_percent != null" class="term-hint">进度 {{ rec.tms_percent }}%</span>
        <span v-if="transitionText(rec)" class="rec-transition">{{ transitionText(rec) }}</span>
        <el-tag v-if="rec.rejected_from" size="small" type="danger" effect="plain" class="ml-auto">
          打回自 #{{ rec.rejected_from }}
        </el-tag>
      </div>

      <div v-if="rec.content" class="rec-content">{{ rec.content }}</div>

      <!--
        附件（第 13 轮需求 1：由「截图」改为「附件」，上限 20）：**不能**用
        `<el-image :src="/api/v1/files/N">` 直连 —— `GET /files/{id}` 要 `Authorization: Bearer`，
        原生 src 不带 token → 401 → 显示"加载失败"。统一交给 `AttachmentList`：
        图片走 `AuthImage`（axios 取 blob → objectURL），非图片显示**文件类型徽标** + 「预览 / 下载」。
        附件元信息由后端 `progress[].files[]` 直接给出（`id/name/size/is_image/mime`）。
      -->
      <div v-if="filesOf(rec).length" class="rec-files">
        <AttachmentList :files="filesOf(rec)" variant="chip" />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { fmtTime } from '@/utils/format'
import AttachmentList, { type AttachmentFile } from '@/components/task/AttachmentList.vue'
import { FLOW_ACTION_LABELS, TASK_STATUS } from '@/utils/constants'

/** 处理记录附件（后端 `progress[].files[]`；第 12 轮新增，**无需前端再查元信息**） */
export type ProgressFile = AttachmentFile

export interface TaskProgressItem {
  id: number
  action: string
  action_label?: string
  actor_id: number
  actor_name: string
  from_status?: string | null
  to_status?: string | null
  content?: string | null
  file_ids?: number[] | null
  /** 附件元信息（老接口没有这个字段时退化为用 `file_ids` 渲染） */
  files?: ProgressFile[]
  rejected_from?: number | null
  /** 三方任务系统（docs/34）：来源 local/tms、三方汇报人、汇报进度 */
  source?: string
  tms_author?: string | null
  tms_percent?: number | null
  created_at: string
}

const props = defineProps<{ items: TaskProgressItem[] }>()

/**
 * 取一条记录的附件列表。
 *
 * 兼容两种数据：① 新接口给 `files[]`（带文件名/是否图片，直接渲染）；
 * ② 只有 `file_ids`（老数据/老接口）→ 用 id 兜底成**图片**（处理记录附件历史上以截图为主，
 * 先按图片渲染不会出现"加载失败"文字块；`AuthImage` 自己会在失败时降级）。
 *
 * `is_image: true` 是**显式断言**，`AttachmentList` 的 `isImageAttachment` 会照办、不看文件名。
 */
function filesOf(rec: TaskProgressItem): ProgressFile[] {
  if (rec.files && rec.files.length) return rec.files.filter((f) => f && f.id)
  return (rec.file_ids || []).filter((id) => !!id).map((id) => ({ id, name: `附件 #${id}`, is_image: true, size: null }))
}

function actionLabel(action: string) {
  return FLOW_ACTION_LABELS[action] || action
}

function statusLabel(code?: string | null) {
  if (!code) return ''
  return TASK_STATUS.find((s) => s.value === code)?.label || code
}

/** 状态变化展示：补记（from==to）不显示 */
function transitionText(rec: TaskProgressItem) {
  if (!rec.from_status || !rec.to_status || rec.from_status === rec.to_status) return ''
  return `${statusLabel(rec.from_status)} → ${statusLabel(rec.to_status)}`
}

function tagType(action: string) {
  switch (action) {
    case 'reject':
    case 'stop':
      return 'danger'
    case 'confirm':
    case 'submit':
      return 'success'
    case 'receive':
    case 'assign':
    case 'start':
    case 'resume':
      return 'primary'
    case 'suspend':
      return 'warning'
    case 'cancel':
      return 'info'
    default:
      return 'info'
  }
}

/* ------------------------------------------------ 处理记录「简化版」 */
const showAll = ref(false)

/**
 * 是否为「重要记录」（简化版默认展示）：
 * - **上传文档 / 附件**：任何带附件的记录都保留（含子任务里上传的附件）；
 * - **添加处理记录**：手工补记的 `process` 记录（不含系统自动生成的【】前缀记录）；
 * - **备注**：子任务里补充/修改/清空备注的记录；
 * - **主任务流转**：接收 / 开始 / 提交 / 确认 / 打回 / 重开 / 撤销 / 停止 / 挂起 / 恢复等主流程动作；
 * - **问题描述修改**：`【问题描述】…` 记录保留（属于正文重要变更）。
 *
 * 过滤掉（不重要、造成刷屏的辅助操作）：
 * - 子任务状态变化（`【实施步骤】…步骤状态 待处理 → 进行中`）与子任务触发的自动流转（`【自动流转】…`）；
 * - AI 拆解步骤（`【实施步骤】AI 拆分出 N 个步骤`）；
 * - 步骤编辑（标题/说明/移除附件等无备注、无附件的变更）；
 * - 指派（整单派发 `assign`、子任务指派给某人）。
 */
function isKeyRecord(rec: TaskProgressItem): boolean {
  if (filesOf(rec).length) return true
  const content = (rec.content || '').trim()
  // 子任务触发的自动流转（主任务状态自动变化）：与「子任务状态变化」同类，简化版不展示
  if (content.startsWith('【自动流转】')) return false
  // 整单派发 / 子任务指派：辅助动作，简化版不展示
  if (rec.action === 'assign') return false
  if (rec.action !== 'process') return true
  if (content.startsWith('【实施步骤】')) {
    return /(补充了备注|修改了备注|清空了备注)/.test(content)
  }
  return true
}

const visibleItems = computed(() => (showAll.value ? props.items : props.items.filter(isKeyRecord)))
const hiddenCount = computed(() => props.items.length - props.items.filter(isKeyRecord).length)
</script>

<style scoped>
.progress-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.progress-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
}

.progress-summary {
  line-height: 1.5;
}

.rec {
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 6px;
  padding: 8px 12px;
  background: var(--el-fill-color-blank, #fff);
}

.rec.latest {
  border-color: var(--el-color-primary-light-7, #a0cfff);
  background: var(--el-color-primary-light-9, #f0f7ff);
}

.rec-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
  flex-wrap: wrap;
}

.rec-index {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--el-fill-color, #f5f7fa);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
}

.rec-actor {
  color: var(--el-text-color-primary, #303133);
  font-weight: 600;
}

.rec-transition {
  color: var(--el-text-color-secondary, #909399);
}

.ml-auto {
  margin-left: auto;
}

.rec-content {
  margin-top: 6px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--el-text-color-primary, #303133);
  white-space: pre-wrap;
  word-break: break-word;
}

.rec-files {
  margin-top: 8px;
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  align-items: center;
}
</style>
