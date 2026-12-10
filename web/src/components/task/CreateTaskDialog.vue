<template>
  <!--
    新建运维任务（专项内复用版，docs/20 §7 / docs/18 §13.4）。

    为什么单独抽一个组件：专项详情「任务」tab 原来**根本没有新建入口**（用户实测反馈"无法新增任务"），
    而 `TaskListView.vue` 里的建单弹窗是内联的、绑死了它自己的 `createForm`/路由，没法复用。
    这里按 **运维任务（ops，7 态闭环）** 的口径做一个独立弹窗，行为与任务列表建单保持一致：

    - 字段顺序仍按"填资料逻辑"：什么事 → 多急 → 谁报的/什么时候要 → 具体问题 → 我怎么跟进（docs/18 §13.4）
    - v1.16：与任务列表建单口径统一——分类**只列「专项任务」**一级，固定提交 `task_type=project`，
      `project_id` 由本弹窗固定带入（后端已放开「project 类型挂专项」）
    - 建单时带 `project_id`，后端即把任务归属到专项；**创建人天然可见**（任务可见性走参与口径）
    - 成功后 emit `created`，由父组件刷新列表（**不自动跳任务详情**，避免用户刚建完就被带走）
  -->
  <el-dialog
    :model-value="modelValue"
    title="新建专项任务"
    width="680px"
    top="5vh"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @closed="reset"
  >
    <el-form ref="formRef" :model="form" :rules="rules" label-width="104px" label-position="right">
      <el-alert type="info" :closable="false" show-icon class="tip">
        任务会归属到当前专项。任务只对<b>参与人</b>（创建人 / 接收人 / 处理人 / 协作者）可见。
      </el-alert>

      <!-- ⓪ 任务分类（必填）：专项内建单**只列「专项任务」类分类**。
           口径（v1.16）：专项里的任务统一用 `project` 类分类，`project_id` 由本弹窗固定带入，
           两者正交（后端已放开 project 类型挂专项）。 -->
      <el-form-item label="任务分类" prop="category_id">
        <el-select v-model="form.category_id" filterable placeholder="请选择专项任务分类" style="width: 100%" :loading="catLoading" popper-class="cat-opt-dropdown">
          <el-option v-for="c in projectCategories" :key="c.id" :label="c.name" :value="c.id">
            <div class="cat-opt">
              <span>{{ c.name }}</span>
              <span v-if="c.description" class="co-help">{{ c.description }}</span>
            </div>
          </el-option>
        </el-select>
        <div class="form-hint term-hint">本弹窗只列「专项任务」分类；任务自动归属当前专项，并决定正文模板骨架</div>
      </el-form-item>

      <!-- 所属专项：**固定为当前专项，只读**（用户要求"所属专项也固定填上"）。
           用 el-input disabled 而不是下拉，避免用户误改成别的专项。 -->
      <el-form-item label="所属专项">
        <el-input :model-value="projectName || `专项 #${projectId}`" disabled />
        <div class="form-hint term-hint">由「专项管理」带入，不可修改；创建后该任务出现在本专项的任务列表</div>
      </el-form-item>

      <!-- ① 什么事、多急 -->
      <el-form-item label="标题" prop="title">
        <el-input
          v-model="form.title"
          placeholder="一句话描述问题，如：【数据异常】dws_order_daily 日增量骤降"
          maxlength="255"
          show-word-limit
        />
      </el-form-item>
      <el-form-item label="优先级" prop="priority">
        <el-radio-group v-model="form.priority">
          <el-radio-button v-for="p in SEVERITY_OPTIONS" :key="p.value" :value="p.value">{{ p.label }}</el-radio-button>
        </el-radio-group>
        <div class="form-hint term-hint">{{ SEVERITY_HELP[form.priority] }}</div>
      </el-form-item>

      <!-- ② 谁报的、什么时候要 -->
      <el-form-item label="提出人" prop="reporter_name">
        <!-- 第 11 轮：「可以选可以填」——与任务列表建单同一套控件（历史候选 + 手输） -->
        <ReporterPicker
          v-model="form.reporter_name"
          v-model:org="form.reporter_org"
          v-model:contact="form.reporter_contact"
          placeholder="选择此前填过的提出人，或直接输入姓名（如「张伟」）"
          :can-see-all="canSeeAllTasks"
        />
        <div class="form-hint term-hint">
          点右侧「历史」可选之前填过的提出人（自动带出所属/联系方式）；新名字直接输入即可，三方人员无需系统账号
        </div>
      </el-form-item>
      <el-form-item label="截止日期" prop="due_at">
        <el-date-picker
          v-model="form.due_at"
          type="date"
          format="YYYY-MM-DD"
          value-format="YYYY-MM-DD"
          :clearable="false"
          placeholder="选择截止日期"
          style="width: 100%"
        />
        <div class="form-hint term-hint">默认当日；当天 23:59 到期，超期会在列表标红</div>
      </el-form-item>

      <!-- ③ 具体是什么问题 -->
      <el-form-item label="问题描述" prop="description">
        <el-input
          v-model="form.description"
          type="textarea"
          :rows="6"
          placeholder="纯文本描述问题现象；选分类后会自动带入该分类的模板"
          maxlength="5000"
          show-word-limit
        />
      </el-form-item>

      <!-- 问题描述附件（需求 5）：点选 + **拖拽**，与任务列表建单同口径（≤10，图片可预览、其它可下载） -->
      <el-form-item label="问题描述附件">
        <div
          class="drop-zone"
          :class="{ 'is-dragover': dragActive }"
          @dragenter.prevent="onDragEnter"
          @dragover.prevent="onDragOver"
          @dragleave.prevent="onDragLeave"
          @drop.prevent="onDropFiles"
        >
          <el-upload :show-file-list="false" :auto-upload="false" multiple :on-change="onPickFile as any">
            <el-button size="small" :icon="Paperclip" :loading="uploading">
              选择附件（最多 {{ MAX_ATTACHMENTS }} 个，{{ fileIds.length }}/{{ MAX_ATTACHMENTS }}）
            </el-button>
          </el-upload>
          <span class="drop-hint">{{ dragActive ? '松开即可上传' : '也可以把截图 / 日志 / 文件拖到这里上传' }}</span>
        </div>
        <div class="form-hint term-hint">截图、日志、导出的明细都可以附上；图片支持在线查看，其它格式可下载</div>
        <div v-if="attachments.length" class="thumbs">
          <div v-for="(f, i) in attachments" :key="f.id" class="att-item">
            <AuthImage
              v-if="f.is_image"
              :file-id="f.id"
              :preview-i-ds="previewIdList"
              :preview-start="i"
              fit="cover"
              cls="thumb"
            />
            <el-icon v-else class="att-doc"><Document /></el-icon>
            <div class="att-meta">
              <a class="att-name" href="javascript:void(0)" @click="onOpenAttachment(f)">{{ f.name }}</a>
              <el-button size="small" text type="danger" :icon="Close" @click="removeAttachment(i)" />
            </div>
          </div>
        </div>
      </el-form-item>

      <!-- ④ 我怎么跟进 -->
      <el-form-item label="由我负责">
        <el-switch v-model="form.receive_by_self" />
        <span class="form-hint inline-hint">
          {{ form.receive_by_self ? '创建即接收（默认，适合自己发现的问题）' : '不接收，进入「待接收」等运维认领' }}
        </span>
      </el-form-item>
      <el-form-item v-if="form.receive_by_self" label="指派处理人">
        <el-select
          v-model="form.assignee_id"
          filterable
          remote
          clearable
          reserve-keyword
          :remote-method="searchUsers"
          :loading="userLoading"
          placeholder="留空 = 先接收，稍后再派发"
          style="width: 100%"
        >
          <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
        </el-select>
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="creating" @click="submit">创建任务</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { Close, Document, Paperclip } from '@element-plus/icons-vue'
import { ElMessage, type UploadFile } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { downloadFile, post, upload } from '@/api/http'
import { listTaskCategories, type TaskCategory } from '@/api/taskCategory'
import { fetchUserOptions, type UserOption } from '@/api/users'
import AuthImage from '@/components/common/AuthImage.vue'
import ReporterPicker from '@/components/task/ReporterPicker.vue'
import { useAuthStore } from '@/stores/auth'
import { SEVERITY_HELP, SEVERITY_OPTIONS } from '@/utils/constants'

const props = defineProps<{
  modelValue: boolean
  projectId: number
  /** 所属专项名称：弹窗里「所属专项」只读展示用（不传则回落到 `专项 #id`） */
  projectName?: string
  /** 可选的期（里程碑）id：建完直接归到该期 */
  phaseId?: number | null
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'created', task: Record<string, unknown>): void
}>()

const formRef = ref()
const creating = ref(false)

/* ---------------- 任务分类（必填，docs/22） ---------------- */
const catLoading = ref(false)
const categories = ref<TaskCategory[]>([])

/** 只取「专项任务」一级下的分类，停用的不出现（不能新建到停用分类）。
 *  v1.16：专项内建单固定使用 project 类分类（用户要求"任务分类只能选专项任务的分类"）。 */
const projectCategories = computed(() =>
  categories.value.filter((c) => c.task_type === 'project' && c.enabled !== false),
)

async function loadCategories() {
  catLoading.value = true
  try {
    // listTaskCategories 已解包分页外壳；这里再兜一层，避免接口返回结构变化时
    // `categories.value.filter` 抛 TypeError 把整个弹窗（乃至整页）打崩
    const list = await listTaskCategories()
    categories.value = Array.isArray(list) ? list : []
  } catch {
    categories.value = []
  } finally {
    catLoading.value = false
  }
}

// 弹窗每次打开都刷新一次分类（管理员可能刚加过分类）
watch(
  () => props.modelValue,
  (open) => {
    if (open && !categories.value.length) void loadCategories()
  },
  { immediate: true },
)

const users = ref<UserOption[]>([])
const userLoading = ref(false)

const form = reactive({
  category_id: undefined as number | undefined,
  title: '',
  priority: 'P2',
  reporter_name: '',
  /** 第 11 轮：从历史提出人选中的「所属 / 联系方式」（可手改） */
  reporter_org: '',
  reporter_contact: '',
  reporter_user_id: undefined as number | undefined,
  due_at: todayStr(),
  description: '',
  receive_by_self: true,
  assignee_id: undefined as number | undefined,
})

/** 「看全员历史提出人」是否可用（与后端 `can_see_all_tasks()` 同口径，不用 `task:edit` 判断） */
const auth = useAuthStore()
const canSeeAllTasks = computed(() => auth.isAdmin || ['TEAM', 'ALL'].includes(auth.dataScope))

const rules = computed(() => ({
  category_id: [{ required: true, message: '请选择任务分类', trigger: 'change' }],
  title: [{ required: true, message: '请输入标题', trigger: 'blur' }],
  priority: [{ required: true, message: '请选择优先级', trigger: 'change' }],
  reporter_name: [{ required: true, message: '请填写提出人', trigger: 'blur' }],
  description: [{ required: true, message: '请填写问题描述', trigger: 'blur' }],
  due_at: [{ required: true, message: '请选择截止日期', trigger: 'change' }],
}))

function todayStr(): string {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

/** 「截止日期 YYYY-MM-DD」→ 当日 23:59:59（本地时区）的 ISO；与任务列表建单同口径（D10） */
function dueAtToIso(dateStr?: string | null): string | null {
  if (!dateStr) return null
  const [y, m, d] = String(dateStr).split('-').map(Number)
  if (!y || !m || !d) return null
  return new Date(y, m - 1, d, 23, 59, 59, 0).toISOString()
}

async function searchUsers(kw: string) {
  userLoading.value = true
  try {
    users.value = await fetchUserOptions(kw)
  } finally {
    userLoading.value = false
  }
}

/* ------------------------------------------------ 问题描述附件（需求 5：点选 + 拖拽）
 * 与任务列表建单**同一口径**：`POST /files` 拿 `file_id`，建单时作为 `file_ids` 提交（后端 ≤10）。
 * ⚠️ 缩略图不能用 `<el-image :src="/api/v1/files/N">` 直连（要 Bearer token，直连会 401 → 跳登录），
 * 统一走 `AuthImage`（axios 取 blob 预览）与 `downloadFile()`。
 */
interface Attachment {
  id: number
  name: string
  size?: number | null
  is_image: boolean
}
const MAX_ATTACHMENTS = 10
const attachments = ref<Attachment[]>([])
const fileIds = ref<number[]>([])
const uploading = ref(false)
/** 上传中（含排队）的个数：多文件拖拽时上限要按「已选 + 排队中」一起算 */
const pendingCount = ref(0)
/** 可预览的图片 id 列表（供 AuthImage 左右切换） */
const previewIdList = computed(() => attachments.value.filter((f) => f.is_image).map((f) => f.id))

async function onPickFile(file: UploadFile) {
  if (!file.raw) return
  if (fileIds.value.length + pendingCount.value >= MAX_ATTACHMENTS) {
    ElMessage.warning(`最多 ${MAX_ATTACHMENTS} 个附件`)
    return
  }
  uploading.value = true
  pendingCount.value += 1
  try {
    const res = await upload<{ id: number; filename?: string; size?: number; is_image?: boolean }>('/files', file.raw)
    fileIds.value.push(res.id)
    attachments.value.push({
      id: res.id,
      name: res.filename || file.name,
      size: res.size ?? file.size,
      is_image: res.is_image ?? /^image\//.test(file.raw.type),
    })
  } catch {
    /* http.ts 已 toast */
  } finally {
    pendingCount.value = Math.max(0, pendingCount.value - 1)
    uploading.value = pendingCount.value > 0
  }
}

function removeAttachment(i: number) {
  const f = attachments.value[i]
  if (!f) return
  attachments.value.splice(i, 1)
  fileIds.value = fileIds.value.filter((id) => id !== f.id)
}

/** 图片 → AuthImage 预览；其它格式 → 鉴权 blob 下载 */
async function onOpenAttachment(f: Attachment) {
  if (f.is_image) return
  await downloadFile(f.id, f.name)
}

/* 拖拽：只在本区域生效（不是整个弹窗，避免拖到别处误上传）。
 * 拖拽拿到的是原生 `File`，`onPickFile` 要的是 el-upload 的 `UploadFile`（`{raw, name, size}`），
 * 包一层即可复用同一套上传逻辑（上限 / 错误提示 / 图片判定完全一致）。 */
const dragActive = ref(false)
/** 进入/离开会成对触发（从按钮移到文字也算 leave），用计数器避免高亮闪烁 */
let dragDepth = 0

function onDragEnter() {
  dragDepth += 1
  dragActive.value = true
}

function onDragOver() {
  // dragover 必须 preventDefault，否则浏览器拒绝 drop
  dragActive.value = true
}

function onDragLeave() {
  dragDepth = Math.max(0, dragDepth - 1)
  if (dragDepth === 0) dragActive.value = false
}

function resetDragActive() {
  dragDepth = 0
  dragActive.value = false
}

function filesFromEvent(evt: DragEvent): File[] {
  const dt = evt.dataTransfer
  if (!dt) return []
  if (dt.items && dt.items.length) {
    const out: File[] = []
    for (const item of Array.from(dt.items)) {
      if (item.kind !== 'file') continue
      const f = item.getAsFile()
      if (f) out.push(f)
    }
    return out
  }
  return dt.files ? Array.from(dt.files) : []
}

async function onDropFiles(evt: DragEvent) {
  resetDragActive()
  const files = filesFromEvent(evt)
  if (!files.length) return
  for (const f of files) {
    await onPickFile({ raw: f, name: f.name, size: f.size } as unknown as UploadFile)
  }
}

function reset() {
  formRef.value?.clearValidate?.()
  Object.assign(form, {
    category_id: undefined,
    title: '',
    priority: 'P2',
    reporter_name: '',
    reporter_org: '',
    reporter_contact: '',
    reporter_user_id: undefined,
    due_at: todayStr(),
    description: '',
    receive_by_self: true,
    assignee_id: undefined,
  })
  attachments.value = []
  fileIds.value = []
  resetDragActive()
}

async function submit() {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return
  creating.value = true
  try {
    const payload: Record<string, unknown> = {
      title: form.title.trim(),
      // v1.16：专项内建单用「专项任务」类分类 → task_type=project。
      // 后端已允许 project 类型挂专项（两者正交），不再 422 PROJECT_TASK_TYPE。
      task_type: 'project',
      priority: form.priority,
      // 任务分类（必填）：后端缺分类 → 422 CATEGORY_REQUIRED（v1.13 修复：之前这里漏了）
      category_id: form.category_id,
      reporter_name: form.reporter_name.trim(),
      // 第 11 轮：从历史提出人带出的所属/联系方式（可手改），一起落库
      reporter_org: form.reporter_org.trim() || undefined,
      reporter_contact: form.reporter_contact.trim() || undefined,
      reporter_user_id: form.reporter_user_id || undefined,
      description: form.description.trim() || undefined,
      receive_by_self: form.receive_by_self,
      assignee_id: form.receive_by_self ? form.assignee_id || undefined : undefined,
      due_at: dueAtToIso(form.due_at),
      // 所属专项固定带入（用户要求"所属专项也固定填上"），界面只读不可改
      project_id: props.projectId,
      phase_id: props.phaseId || undefined,
      // 需求 5：问题描述附件（后端 `TaskCreateIn.file_ids` 已支持，≤10）
      file_ids: fileIds.value,
    }
    const res = await post<Record<string, unknown>>('/tasks', payload)
    ElMessage.success('任务已创建')
    emit('created', res)
    emit('update:modelValue', false)
  } catch {
    /* http.ts 已 toast */
  } finally {
    creating.value = false
  }
}
</script>

<style scoped lang="scss">
.tip { margin-bottom: 14px; }
.form-hint {
  color: var(--dsj-text-3);
  font-size: 12px;
  line-height: 1.6;
  margin-top: 4px;
}
.inline-hint { margin-left: 10px; margin-top: 0; }

/* 需求 5：附件拖拽区（与任务列表建单同一样式） */
.drop-zone {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 10px;
  width: 100%;
  padding: 6px 10px;
  border: 1px dashed var(--el-border-color, #dcdfe6);
  border-radius: 6px;
  background: transparent;
  transition: border-color 0.15s, background-color 0.15s;
  &.is-dragover {
    border-color: var(--dsj-primary);
    background: rgba(47, 107, 255, 0.06);
  }
  .drop-hint { font-size: 12px; color: var(--dsj-text-3); }
  &.is-dragover .drop-hint { color: var(--dsj-primary); font-weight: 500; }
}

.thumbs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  width: 100%;
  margin-top: 6px;
}

.thumb {
  width: 64px;
  height: 64px;
  border-radius: 4px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
}

.att-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 88px;
}

.att-doc {
  width: 64px;
  height: 64px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 26px;
  color: var(--el-text-color-secondary, #909399);
  background: var(--el-fill-color-lighter, #fafafa);
  border-radius: 4px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
}

.att-meta {
  display: flex;
  align-items: center;
  gap: 2px;
  min-width: 0;
}

.att-name {
  flex: 1;
  min-width: 0;
  font-size: 11px;
  color: var(--el-color-primary, #2f6bff);
  text-decoration: none;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 分类选项：纵向两行（名称 + 说明），避免横向排版把下拉撑宽。
 * ⚠️ 说明文字不要用全局 `.opt-help`：它是 `flex-shrink:0` + nowrap，
 * 长句无法收缩会把下拉面板撑出弹窗。这里用自己的 `.co-help`，宽度受下拉面板约束。
 * ⚠️ 必须同时把选项行高放开（`.el-select-dropdown__item` 默认固定 34px），
 * 否则两行文字会挤在一起重叠。 */
.cat-opt {
  display: flex;
  flex-direction: column;
  justify-content: center;
  line-height: 1.35;
  min-width: 0;
  padding: 4px 0;
}
.cat-opt > span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cat-opt .co-help {
  font-size: 11px;
  color: var(--dsj-text-3);
}

/* 分类下拉的选项：高度改为自适应，容纳「名称 + 说明」两行 */
:global(.cat-opt-dropdown .el-select-dropdown__item) {
  height: auto;
  min-height: 34px;
  line-height: 1.35;
  padding-top: 4px;
  padding-bottom: 4px;
}
</style>
