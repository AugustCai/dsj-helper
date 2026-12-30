<template>
  <!--
    任务附件上传器（第 14 轮：统一所有附件上传点）。

    为什么存在：附件上传此前在 7 个地方各写一遍（建单 ×2 / 问题描述 / 实施步骤 /
    处理记录 / 派发 / 图片识别），每处都要自己实现「点选 + 拖拽 + 上传 + 上限 + 预览 + 删除」。
    结果是**拖拽漏在了处理记录与派发上**（用户实测反馈"处理记录不能拖拽了"）——
    漏掉是必然的，因为拖拽不属于上传能力、而是调用方复制粘贴的代码。

    本组件的职责：把「拖拽 + 点选 + 并发上传 + 上限 + 排队计数」收进一处，
    已选附件的**渲染复用 `AttachmentList`**（不另造一套），保证全站附件长得一样。

    ⚠️ 禁止再在业务代码里直接写 `<el-upload>` + 自建 drag 监听；新增附件上传场景一律用它。
  -->
  <div class="att-uploader" :class="{ 'is-disabled': disabled }">
    <!-- ① 拖拽 / 点选区（虚线框；拖入时高亮） -->
    <div
      v-if="!disabled"
      class="drop-zone"
      :class="{ 'is-dragover': dragActive, 'is-busy': uploading }"
      @dragenter.prevent="onDragEnter"
      @dragover.prevent="onDragOver"
      @dragleave.prevent="onDragLeave"
      @drop.prevent="onDrop"
    >
      <el-upload
        :show-file-list="false"
        :auto-upload="false"
        multiple
        :accept="accept || undefined"
        :disabled="disabled"
        :on-change="onPickFile"
      >
        <el-button size="small" :icon="Paperclip" :loading="uploading">
          {{ uploading ? `上传中 ${filled}/${limit}` : `选择${noun}（最多 ${limit} 个，${filled}/${limit}）` }}
        </el-button>
      </el-upload>
      <span class="drop-hint">
        {{ dragActive ? '松开即可上传' : `也可以把${noun}拖到这里上传` }}
      </span>
    </div>

    <!-- ② 说明文案（调用方可覆盖） -->
    <div class="up-hint">{{ hintText }}</div>

    <!--
      ③ 已选附件：**复用 `AttachmentList`**（图片缩略图 / 非图片类型徽标 / 预览 / 下载），
         保证与只读详情页的附件观感一致。
    -->
    <AttachmentList
      v-if="shownFiles.length"
      :files="shownFiles"
      :variant="variant"
      :editable="!disabled"
      @remove="onRemove"
    />

    <!-- ④ 折叠：附件多时不撑破弹窗（默认 6 个以上折叠） -->
    <div v-if="overflow > 0" class="more-row">
      <el-button link type="primary" size="small" @click="expanded = !expanded">
        {{ expanded ? '收起' : `还有 ${overflow} 个，显示全部` }}
      </el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Paperclip } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import type { UploadFile } from 'element-plus'
import { computed, ref, watch } from 'vue'
import { upload } from '@/api/http'
import AttachmentList, { type AttachmentFile } from '@/components/task/AttachmentList.vue'

/**
 * 附件数量上限的**默认值 = 10**（与后端 `service.MAX_TASK_ATTACHMENTS` /
 * `MAX_PROGRESS_ATTACHMENTS` / `subtasks.MAX_FILES` 一致）。
 * 调用方通过 `:limit` 传参覆盖（如图片识别建单传 5 —— 那是 Vision 输入限制，不是附件上限）。
 */
const DEFAULT_LIMIT = 10

/**
 * 单个上传接口的返回形状（`POST /files`）。
 * 注意后端返回的是 `filename`（不是 `name`），这里做一次归一。
 */
type UploadedFile = { id: number; filename?: string; size?: number; is_image?: boolean; mime?: string }

const props = withDefaults(
  defineProps<{
    /** 已上传附件的 `file_id` 列表（`v-model`） */
    modelValue?: number[]
    /** 已上传附件的元信息（展示文件名/大小/是否图片）；与 `modelValue` 保持同步 */
    files?: AttachmentFile[]
    /** **附件数量上限，由调用方传参** */
    limit?: number
    /** 只读：不显示上传区、不可拖拽、不可删除 */
    disabled?: boolean
    /** 已选附件的展示密度：thumb（弹窗，默认）/ list（表单内联） */
    variant?: 'thumb' | 'list'
    /** 文件类型限制（如 `image/*`）；默认空 = 不限 */
    accept?: string
    /** 按钮/提示里的名词（如「问题描述附件」「步骤附件」） */
    noun?: string
    /** 覆盖默认的说明文案 */
    hint?: string
    /** 单文件大小提示用的 MB 数（仅文案，真实校验由后端 `validate_upload` 兜底） */
    maxSizeMb?: number
    /** 超过多少个附件开始折叠；0 = 不折叠 */
    collapseAfter?: number
    /**
     * 上传时随表单一起带的 `biz_type` / `biz_id`（第 14 轮）。
     *
     * **这是真实踩过的权限坑**：`POST /files` 不挂到任务上时，`file.can_read` 只认
     * 「上传者本人或管理员」。于是 A 在任务 X 上传的附件，被指派人 B 打开时 403「无权访问该文件」。
     * 传了 `biz_type=task & biz_id=<任务id>` 后文件即挂到该任务，任务相关人才能读。
     *
     * ⚠️ 凡是"给这张任务的人看的附件"都必须传；只在对话框内部临时用、从不落库的可以对空。
     */
    bizType?: string
    bizId?: number | string
  }>(),
  {
    modelValue: () => [],
    files: () => [],
    limit: DEFAULT_LIMIT,
    disabled: false,
    variant: 'thumb',
    accept: '',
    noun: '附件',
    hint: '',
    maxSizeMb: 50,
    collapseAfter: 6,
    bizType: '',
    bizId: '',
  },
)

const emit = defineEmits<{
  (e: 'update:modelValue', ids: number[]): void
  (e: 'update:files', files: AttachmentFile[]): void
  (e: 'change', payload: { fileIds: number[]; files: AttachmentFile[]; added?: AttachmentFile; removed?: AttachmentFile }): void
  (e: 'over-limit', payload: { attempted: number; limit: number }): void
}>()

/* ==================================================================== 状态 */
/** 已上传附件（**内部维护**；与父组件 `files` 双向同步） */
const items = ref<AttachmentFile[]>([...props.files])
/** 正在上传（含排队）的个数：多文件一次拖入时，上限要按「已完成 + 排队中」一起算 */
const pending = ref(0)
const uploading = computed(() => pending.value > 0)
const dragActive = ref(false)
/** 折叠态 */
const expanded = ref(false)

/** 当前已选个数（含排队中的占位，避免连续拖入超限） */
const filled = computed(() => items.value.length + pending.value)

const hintText = computed(
  () =>
    props.hint ||
    `可选，图片 / 日志 / Excel / SQL 文件都可以；单个不超过 ${props.maxSizeMb}MB。图片可点开大图，其它文件在线预览或下载。`,
)

/** 折叠后实际渲染的附件 */
const shownFiles = computed(() => {
  if (!props.collapseAfter || expanded.value || items.value.length <= props.collapseAfter) return items.value
  return items.value.slice(0, props.collapseAfter)
})
const overflow = computed(() => Math.max(0, items.value.length - shownFiles.value.length))

/* ==================================================================== 同步 */
/**
 * 父组件换了 `files`（如打开新任务、重置表单）时同步内部状态。
 * ⚠️ 只做**单向覆盖**：内部增删一律走 `emitCheck` 回写父组件，不在这里反向推导，
 *    否则父子两边各改一次会造成"删除后附件又回来了"。
 */
function syncFromProps(next: AttachmentFile[]) {
  items.value = [...next]
  expanded.value = false
}

/* ==================================================================== 拖拽（标准实现：深度计数 + items 优先） */
let dragDepth = 0

function onDragEnter() {
  if (props.disabled) return
  dragDepth += 1
  dragActive.value = true
}

function onDragOver() {
  if (props.disabled) return
  // dragover 必须 preventDefault，否则浏览器拒绝 drop
  dragActive.value = true
}

function onDragLeave() {
  // dragenter/dragleave 会在子元素间来回触发，用计数器避免高亮闪烁
  dragDepth = Math.max(0, dragDepth - 1)
  if (dragDepth === 0) dragActive.value = false
}

function resetDrag() {
  dragDepth = 0
  dragActive.value = false
}

/**
 * 从 drop 事件取文件。
 * 优先 `dataTransfer.items`（拖文件夹时 `kind !== 'file'` 要跳过），回退 `dt.files`。
 */
function filesFromEvent(evt: DragEvent): File[] {
  const dt = evt.dataTransfer
  if (!dt) return []
  if (dt.items && dt.items.length) {
    const out: File[] = []
    for (const it of Array.from(dt.items)) {
      if (it.kind !== 'file') continue
      const f = it.getAsFile()
      if (f) out.push(f)
    }
    return out
  }
  return dt.files ? Array.from(dt.files).filter(Boolean) : []
}

async function onDrop(evt: DragEvent) {
  resetDrag()
  if (props.disabled) return
  const dropped = filesFromEvent(evt)
  if (!dropped.length) return
  // 逐个上传（并发排队由 `pending` 计数控制，不一次性并发打满后端）
  for (const f of dropped) {
    await doUpload(f)
  }
}

/* ==================================================================== 上传 */
function onPickFile(file: UploadFile) {
  if (!file.raw) return
  void doUpload(file.raw, file.name)
}

/**
 * 上传单个文件并加入列表。
 *
 * 上限判断用 `filled`（已选 + 排队中）：一次拖 8 个、已选 5 个时，
 * 只有前 5 个该进去，其余提示超限 —— 不能等它们都传完才发现超了（那时文件已在服务器上）。
 */
async function doUpload(raw: File, displayName?: string): Promise<boolean> {
  if (filled.value >= props.limit) {
    ElMessage.warning(`${props.noun}最多 ${props.limit} 个`)
    emit('over-limit', { attempted: filled.value + 1, limit: props.limit })
    return false
  }
  // 类型预判（`accept` 只是选择框过滤，拖拽不受它约束，这里补一道）
  if (props.accept && !matchAccept(raw, props.accept)) {
    ElMessage.warning(`只支持 ${props.accept} 类型的文件`)
    return false
  }
  pending.value += 1
  try {
    // 带上 biz_type/biz_id → 文件直接归属该任务，任务相关人才读得到（见 props 里的说明）
    const extra: Record<string, string> = {}
    if (props.bizType && props.bizId !== '' && props.bizId !== undefined && props.bizId !== null) {
      extra.biz_type = props.bizType
      extra.biz_id = String(props.bizId)
    }
    const res = await upload<UploadedFile>('/files', raw, 'file', extra)
    const item: AttachmentFile = {
      id: res.id,
      name: res.filename || displayName || raw.name,
      size: res.size ?? raw.size ?? null,
      is_image: res.is_image ?? /^image\//.test(raw.type),
      mime: res.mime || raw.type || null,
    }
    items.value = [...items.value, item]
    emitChange(item)
    return true
  } catch {
    /* http.ts 已 toast；单个失败不影响其余文件 */
    return false
  } finally {
    pending.value = Math.max(0, pending.value - 1)
  }
}

/** `accept` 简易匹配：支持 `image/*`、`.pdf`、`image/png` 混写（逗号分隔） */
function matchAccept(file: File, accept: string): boolean {
  const rules = accept
    .split(',')
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean)
  if (!rules.length) return true
  const type = (file.type || '').toLowerCase()
  const name = (file.name || '').toLowerCase()
  return rules.some((r) => {
    if (r.startsWith('.')) return name.endsWith(r)
    if (r.endsWith('/*')) return type.startsWith(r.slice(0, -1))
    return type === r
  })
}

function onRemove(f: AttachmentFile) {
  if (props.disabled) return
  items.value = items.value.filter((x) => x.id !== f.id)
  emitChange(undefined, f)
}

/** 统一的回写：`modelValue` / `files` / `change` 三个出口保持一致 */
function emitChange(added?: AttachmentFile, removed?: AttachmentFile) {
  const fileIds = items.value.map((f) => f.id)
  emit('update:modelValue', fileIds)
  emit('update:files', [...items.value])
  emit('change', { fileIds, files: [...items.value], added, removed })
}

/** 对外暴露：父组件重置表单时清空（避免依赖 props.files 的时序） */
function reset(next: AttachmentFile[] = []) {
  pending.value = 0
  resetDrag()
  syncFromProps(next)
}

/** 对外暴露：当前附件 id（提交时可直接取，不必等 v-model 回流） */
function getFileIds(): number[] {
  return items.value.map((f) => f.id)
}

/**
 * 对外暴露：上传一组已经拿到的 `File`（**问题描述框粘贴截图**用）。
 * 逐个走 `doUpload`，与点选/拖拽共用同一套上限校验、排队计数与 `biz_type/biz_id`；
 * 返回成功加入的个数（上限已满/类型不符的原因由 `doUpload` 内提示）。
 */
async function uploadFiles(files: File[]): Promise<number> {
  let added = 0
  for (const f of files) {
    if (await doUpload(f)) added += 1
  }
  return added
}

defineExpose({ reset, getFileIds, uploadFiles })

// 父组件外部替换了 files（打开另一张任务 / 重置）→ 覆盖内部状态
watch(
  () => props.files,
  (next) => {
    // 内容一致就不动，避免每次 emit 回来都重建数组导致闪烁
    const same =
      next.length === items.value.length && next.every((f, i) => f.id === items.value[i]?.id)
    if (!same) syncFromProps(next)
  },
  { deep: false },
)
</script>

<style scoped lang="scss">
.att-uploader {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
  min-width: 0;
}

/* 拖拽 / 点选区：虚线框，与「新建运维任务·问题描述附件」同一套观感 */
.drop-zone {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 10px;
  width: 100%;
  padding: 8px 10px;
  border: 1px dashed var(--el-border-color, #dcdfe6);
  border-radius: 6px;
  background: transparent;
  transition: border-color 0.15s, background-color 0.15s;

  &.is-dragover {
    border-color: var(--dsj-primary);
    background: rgba(47, 107, 255, 0.06);

    .drop-hint {
      color: var(--dsj-primary);
      font-weight: 500;
    }
  }

  &.is-busy {
    border-style: solid;
  }
}

.drop-hint {
  font-size: 12px;
  color: var(--dsj-text-3);
}

/* 说明文案：次要信息，与原有 form-hint 同字号 */
.up-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
  line-height: 1.6;
}

.more-row {
  margin-top: -4px;
}

.is-disabled .up-hint {
  margin-top: -8px;
}
</style>
