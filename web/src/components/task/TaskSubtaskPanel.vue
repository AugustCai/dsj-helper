<template>
  <!--
    实施步骤 / 子任务（docs/19）
    - 任务被接收后，接收人可把「问题描述」交给 AI 拆成步骤，或手工增删改指派；
    - 指派后处理人自动加入主任务协作者（后端做的），可收到通知并在列表看到该任务；
    - 步骤完成与否不直接驱动主任务 7 态（主任务仍由流程动作控制）。
  -->
  <div class="subtask-panel">
    <div class="head">
      <div class="head-left">
        <span class="title">子任务（实施步骤）</span>
        <template v-if="stats.total">
          <el-tag size="small" type="info" effect="plain">{{ stats.done }}/{{ stats.total }} 完成</el-tag>
          <el-progress :percentage="stats.percent" :stroke-width="6" :show-text="false" class="mini-progress" />
          <span class="percent text-3">{{ stats.percent }}%</span>
        </template>
      </div>
      <div v-if="canManage" class="head-actions">
        <el-button size="small" :icon="MagicStick" :loading="splitting" @click="onAiSplit">
          {{ stats.total ? 'AI 重新拆解' : 'AI 拆解步骤' }}
        </el-button>
        <el-button size="small" :icon="Plus" @click="openCreate">添加步骤</el-button>
      </div>
    </div>

    <!-- 门禁提示 -->
    <el-alert
      v-if="!received"
      type="info"
      :closable="false"
      show-icon
      title="任务被接收后才能拆分实施步骤"
      description="先在顶部操作区点击「接收」，接收后即可用 AI 把问题描述拆成步骤并指派给同事。"
    />
    <el-alert
      v-else-if="!canManage"
      type="info"
      :closable="false"
      show-icon
      title="只有责任人（接收人）、组长或管理员可以增删改步骤"
      description="你可以更新指派给自己的步骤状态。"
    />

    <el-empty v-if="!items.length && received" description="还没有实施步骤，点击「AI 拆解步骤」自动生成" :image-size="56" />

    <!-- 批量指派（需求 v2.3）：勾选多个步骤 → 一次性指派给同一批实施人 -->
    <!-- 注意：步骤里的那个 checkbox 是「标记完成」，与这里的「选择」是两回事，别复用 -->
    <div v-if="canManage && items.length" class="batch-bar">
      <el-checkbox
        :model-value="allSelected"
        :indeterminate="selectedIds.length > 0 && !allSelected"
        :disabled="!selectableIds.length"
        @change="(v: any) => toggleSelectAll(!!v)"
      >全选</el-checkbox>
      <span class="batch-count">已选 <b>{{ selectedIds.length }}</b> 个步骤</span>
      <el-button size="small" :disabled="!selectedIds.length" :loading="batchAssigning" @click="openBatchAssign">
        批量指派
      </el-button>
      <el-button size="small" text :disabled="!selectedIds.length" @click="clearSelected">清空</el-button>
      <span class="batch-hint">已取消的步骤不能指派；整批只发一条通知</span>
    </div>

    <ul v-if="items.length" class="steps">
      <li
        v-for="(s, idx) in items"
        :key="s.id"
        class="step"
        :class="[
          s.status,
          {
            done: s.status === 'done',
            canceled: s.status === 'canceled',
            picked: selectedIds.includes(s.id),
            dragging: dragId === s.id,
            'drop-before': dropTarget?.id === s.id && dropTarget.pos === 'before',
            'drop-after': dropTarget?.id === s.id && dropTarget.pos === 'after',
          },
        ]"
        :draggable="canReorder"
        @dragstart="onDragStart($event, s, idx)"
        @dragend="onDragEnd"
        @dragover="onDragOver($event, s)"
        @dragleave="onDragLeave(s)"
        @drop="onDrop($event, s)"
      >
        <!-- 拖拽手柄 / 上移下移（管理者可用；HTML5 原生拖拽，不引第三方库） -->
        <div v-if="canReorder" class="step-drag" title="拖拽调整顺序（也可用右侧 ↑↓ 按钮）">
          <el-icon class="drag-grip"><Rank /></el-icon>
          <div class="move-btns">
            <el-button
              size="small"
              text
              :icon="ArrowUp"
              :disabled="idx === 0 || reorderSaving"
              title="上移"
              @click.stop.prevent="move(idx, -1)"
            />
            <el-button
              size="small"
              text
              :icon="ArrowDown"
              :disabled="idx === items.length - 1 || reorderSaving"
              title="下移"
              @click.stop.prevent="move(idx, 1)"
            />
          </div>
        </div>

        <div class="step-idx">
          <el-checkbox
            v-if="canManage && s.status !== 'canceled'"
            class="pick"
            :model-value="selectedIds.includes(s.id)"
            @change="(v: any) => toggleSelect(s.id, !!v)"
            @click.stop
          />
          <span v-else>{{ idx + 1 }}</span>
        </div>

        <div class="step-main">
          <div class="step-title-row">
            <el-checkbox
              :model-value="s.status === 'done'"
              :disabled="!canUpdateStatus(s)"
              @change="(v: any) => toggleDone(s, !!v)"
            />
            <span class="step-title">{{ s.title }}</span>
            <el-tag v-if="s.source === 'ai'" size="small" type="success" effect="plain" class="src-tag">AI</el-tag>
            <el-tag :type="statusMeta(s.status).type" size="small" effect="plain">{{ statusMeta(s.status).label }}</el-tag>
          </div>

          <div v-if="s.detail" class="step-detail">{{ s.detail }}</div>

          <!-- 备注（处理过程补充说明，可随时改） -->
          <div v-if="s.note" class="step-note">
            <el-icon><ChatLineSquare /></el-icon>
            <span>{{ s.note }}</span>
          </div>

          <!-- 附件 -->
          <div v-if="(s.files || []).length" class="step-files">
            <div v-for="f in s.files" :key="f.id" class="sf-item">
              <AuthImage
                v-if="f.is_image"
                :file-id="f.id"
                :preview-i-ds="(s.files || []).filter((x) => x.is_image).map((x) => x.id)"
                :preview-start="previewStart"
                v-model:preview-visible="previewVisible"
                fit="cover"
                cls="sf-thumb"
              />
              <el-icon v-else class="sf-doc"><Document /></el-icon>
              <a class="sf-name" href="javascript:void(0)" @click="onOpen(s, f)">{{ f.name || `#${f.id}` }}</a>
              <el-tooltip v-bind="TOOLTIP_DENSE" :content="f.is_image ? '查看大图' : '下载'" placement="top">
                <el-button
                  size="small"
                  text
                  :icon="f.is_image ? View : Download"
                  :loading="downloading === f.id"
                  @click="onOpen(s, f)"
                />
              </el-tooltip>
            </div>
          </div>

          <div class="step-foot">
            <span class="assignee">
              <UserAvatar :name="(s.assignee_names || [])[0] || s.assignee_name" :size="18" />
              <span :class="{ 'text-3': !(s.assignee_names || s.assignee_name) }">
                {{ (s.assignee_names || []).join('、') || s.assignee_name || '未指派' }}
              </span>
            </span>
            <span v-if="s.finished_at" class="text-3">完成于 {{ fmtTime(s.finished_at) }}</span>
            <span class="step-actions">
              <!-- 状态：管理者或该步骤处理人都能改 -->
              <el-select
                :model-value="s.status"
                size="small"
                :disabled="!canUpdateStatus(s)"
                style="width: 104px"
                @change="(v: any) => onStatus(s, v)"
              >
                <el-option v-for="o in STATUS_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
              </el-select>
              <el-button v-if="canEditNote(s) && !canManage" size="small" text type="primary" @click="openNote(s)">
                备注/附件
              </el-button>
              <template v-if="canManage">
                <el-select
                  :model-value="s.assignee_ids || (s.assignee_id ? [s.assignee_id] : [])"
                  size="small"
                  multiple
                  collapse-tags
                  collapse-tags-tooltip
                  filterable
                  clearable
                  placeholder="指派给"
                  style="width: 170px"
                  @change="(v: any) => onAssign(s, v)"
                >
                  <el-option v-for="u in userOptions" :key="u.id" :label="u.display_name" :value="u.id" />
                </el-select>
                <el-button size="small" text type="primary" @click="openEdit(s)">编辑</el-button>
                <el-button size="small" text type="danger" @click="onDelete(s)">删除</el-button>
              </template>
            </span>
          </div>
        </div>
      </li>
    </ul>

    <!-- 备注与附件（实施人本人可用，不需要管理者权限） -->
    <el-dialog v-model="noteVisible" title="添加备注 / 附件" width="520px" append-to-body>
      <div class="note-sub">{{ noteTarget?.title }}</div>
      <el-form label-width="72px">
        <el-form-item label="备注">
          <el-input v-model="noteForm.note" type="textarea" :rows="4" maxlength="5000" show-word-limit placeholder="记录处理进展、结论、需要说明的情况" />
        </el-form-item>
        <el-form-item label="附件">
          <el-upload :show-file-list="false" :auto-upload="false" multiple :on-change="onPickNoteFile as any">
            <el-button size="small" :icon="Paperclip" :loading="noteUploading">上传附件（最多 10 个）</el-button>
          </el-upload>
          <div v-if="noteForm.files.length" class="edit-files">
            <div v-for="(f, i) in noteForm.files" :key="f.id" class="ef-item">
              <el-icon v-if="!f.is_image"><Document /></el-icon>
              <el-image v-else :src="f.url" fit="cover" class="ef-thumb" />
              <span class="ef-name">{{ f.name }}</span>
              <el-button size="small" text type="danger" @click="noteForm.files.splice(i, 1)">移除</el-button>
            </div>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="noteVisible = false">取消</el-button>
        <el-button type="primary" :loading="noteSaving" @click="saveNote">保存</el-button>
      </template>
    </el-dialog>

    <!-- 新增 / 编辑 -->
    <el-dialog v-model="dialogVisible" :title="editing ? '编辑步骤' : '添加步骤'" width="520px" append-to-body>
      <el-form ref="formRef" :model="form" :rules="rules" label-width="80px">
        <el-form-item label="步骤" prop="title">
          <el-input v-model="form.title" maxlength="255" show-word-limit placeholder="动词开头，如：确认源表最新分区" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="form.detail" type="textarea" :rows="3" maxlength="2000" show-word-limit placeholder="怎么做 / 验收标准（可选）" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="form.note" type="textarea" :rows="3" maxlength="5000" show-word-limit placeholder="处理过程补充说明（可随时改）" />
        </el-form-item>
        <el-form-item label="附件">
          <el-upload :show-file-list="false" :auto-upload="false" multiple :on-change="onPickFile as any">
            <el-button size="small" :icon="Paperclip" :loading="uploading">上传附件（最多 10 个）</el-button>
          </el-upload>
          <div v-if="form.files.length" class="edit-files">
            <div v-for="(f, i) in form.files" :key="f.id" class="ef-item">
              <el-icon v-if="!f.is_image"><Document /></el-icon>
              <el-image v-else :src="f.url" fit="cover" class="ef-thumb" />
              <span class="ef-name">{{ f.name }}</span>
              <el-button size="small" text type="danger" @click="form.files.splice(i, 1)">移除</el-button>
            </div>
          </div>
        </el-form-item>
        <el-form-item label="指派给">
          <el-select
            v-model="form.assignee_ids"
            multiple
            filterable
            clearable
            collapse-tags
            collapse-tags-tooltip
            placeholder="可不指派（支持多选）"
            style="width: 100%"
          >
            <el-option v-for="u in userOptions" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
          <div class="form-hint term-hint">被指派的{{ form.assignee_ids.length > 1 ? '多位' : '' }}实施人会自动加入任务协作者并收到通知</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>

    <!-- 批量指派（需求 v2.3）：把勾选的步骤一次性指派给同一批实施人 -->
    <el-dialog v-model="batchVisible" title="批量指派实施人" width="460px">
      <el-alert type="info" :closable="false" show-icon class="mb-12"
        :title="`将对勾选的 ${selectedIds.length} 个步骤统一指派；已取消的步骤会被跳过`" />
      <el-form label-width="88px">
        <el-form-item label="指派给" required>
          <el-select v-model="batchAssigneeIds" multiple filterable clearable collapse-tags collapse-tags-tooltip
            placeholder="选择实施人（可多选）" style="width: 100%">
            <el-option v-for="u in userOptions" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
          <div class="form-hint term-hint">实施人会自动加入任务协作者并收到通知（整批只发一条）</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="batchVisible = false">取消</el-button>
        <el-button type="primary" :loading="batchAssigning" @click="confirmBatchAssign">确认指派</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowUp, ChatLineSquare, Document, Download, MagicStick, Paperclip, Plus, Rank, View } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { FormInstance, FormRules, UploadFile } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'

import { del, downloadFile, get, patch, post, put, upload } from '@/api/http'
import { fetchUserOptions, type UserOption } from '@/api/users'
import AuthImage from '@/components/common/AuthImage.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { fmtTime } from '@/utils/format'
import { TOOLTIP_DENSE } from '@/utils/tooltip'

export interface SubtaskFile {
  id: number
  name?: string
  size?: number | null
  is_image?: boolean
  url: string
}

export interface Subtask {
  id: number
  task_id: number
  title: string
  detail?: string | null
  note?: string | null
  file_ids?: number[]
  files?: SubtaskFile[]
  assignee_id?: number | null
  assignee_name?: string | null
  assignee_ids?: number[]
  assignee_names?: string[]
  status: 'todo' | 'doing' | 'done' | 'canceled' | string
  source: string
  finished_at?: string | null
}

const props = defineProps<{
  taskId: number
  taskStatus: string
  /** 当前用户是否可管理（接收人/组长/管理员）——由父组件按后端返回判定 */
  canManage: boolean
  meId?: number
  initialItems?: Subtask[]
  initialStats?: { total: number; done: number; doing: number; todo: number; percent: number }
}>()

const emit = defineEmits<{ (e: 'changed', payload?: unknown): void }>()

const items = ref<Subtask[]>(props.initialItems || [])
const stats = ref(props.initialStats || { total: 0, done: 0, doing: 0, todo: 0, percent: 0 })

/**
 * 父组件刷新详情后，必须同步父传下来的最新步骤列表。
 * 否则本组件只在首次 mount 时复制一次 props，点「刷新」看不到其它人改动的步骤。
 */
watch(
  () => props.initialItems,
  (val) => {
    items.value = val || []
  },
  { deep: false },
)
watch(
  () => props.initialStats,
  (val) => {
    if (val) stats.value = val
  },
  { deep: true },
)
const userOptions = ref<UserOption[]>([])
const splitting = ref(false)
const saving = ref(false)
const dialogVisible = ref(false)
const editing = ref<Subtask | null>(null)
const formRef = ref<FormInstance>()
const form = reactive<{ title: string; detail: string; note: string; files: SubtaskFile[]; assignee_ids: number[] }>({
  title: '',
  detail: '',
  note: '',
  files: [],
  assignee_ids: [],
})
const uploading = ref(false)

const STATUS_OPTIONS = [
  { value: 'todo', label: '待开始' },
  { value: 'doing', label: '进行中' },
  { value: 'done', label: '已完成' },
  { value: 'canceled', label: '已取消' },
]

const downloading = ref<number | null>(null)
/** 图片在线查看（同类图片可左右切换） */
const previewVisible = ref(false)
const previewStart = ref(0)

function onOpen(s: Subtask, f: SubtaskFile) {
  if (f.is_image) {
    const ids = (s.files || []).filter((x) => x.is_image).map((x) => x.id)
    previewStart.value = Math.max(0, ids.indexOf(f.id))
    previewVisible.value = true
    return
  }
  void onDownload(f)
}

async function onDownload(f: SubtaskFile) {
  downloading.value = f.id
  try {
    await downloadFile(f.id, f.name)
  } finally {
    downloading.value = null
  }
}


async function onPickFile(file: UploadFile) {
  if (!file.raw) return
  if (form.files.length >= 10) {
    ElMessage.warning('最多 10 个附件')
    return
  }
  uploading.value = true
  try {
    const res = await upload<{ id: number; filename?: string; size?: number; is_image?: boolean }>(
      '/files',
      file.raw,
      'file',
      // ⚠️ 必须带 biz_type/biz_id：不挂到任务上时 `file.can_read` 只认「上传者本人或管理员」，
      // 被指派人打开子任务附件会 403「无权访问该文件」（用户反馈的真实问题）。
      { biz_type: 'task', biz_id: String(props.taskId) },
    )
    form.files.push({
      id: res.id,
      name: res.filename || file.name,
      size: res.size ?? file.size,
      is_image: res.is_image ?? /^image\//.test(file.raw.type),
      url: `/api/v1/files/${res.id}`,
    })
  } catch {
    // http.ts 已 toast
  } finally {
    uploading.value = false
  }
}

const rules: FormRules = {
  title: [{ required: true, min: 2, message: '请填写步骤（至少 2 个字）', trigger: 'blur' }],
}

/** 任务是否已被接收（待接收不能拆步骤，与后端约束一致） */
const received = computed(() => props.taskStatus !== 'pending_receive')

/** 该步骤处理人本人也可以更新状态 */
function canUpdateStatus(s: Subtask): boolean {
  if (props.canManage) return true
  return props.meId != null && ((s.assignee_ids || []).includes(props.meId) || s.assignee_id === props.meId)
}

/** 实施人本人（不需管理者权限）可以给自己被指派的那条补备注/附件 */
function canEditNote(s: Subtask): boolean {
  if (props.meId == null) return false
  return (s.assignee_ids || (s.assignee_id ? [s.assignee_id] : [])).includes(props.meId)
}

const noteVisible = ref(false)
const noteSaving = ref(false)
const noteUploading = ref(false)
const noteTarget = ref<Subtask | null>(null)
const noteForm = reactive<{ note: string; files: SubtaskFile[] }>({ note: '', files: [] })

function openNote(s: Subtask) {
  noteTarget.value = s
  noteForm.note = s.note || ''
  noteForm.files = [...(s.files || [])]
  noteVisible.value = true
}

async function onPickNoteFile(file: UploadFile) {
  if (!file.raw) return
  if (noteForm.files.length >= 10) {
    ElMessage.warning('最多 10 个附件')
    return
  }
  noteUploading.value = true
  try {
    const res = await upload<{ id: number; filename?: string; size?: number; is_image?: boolean }>(
      '/files',
      file.raw,
      'file',
      // ⚠️ 必须带 biz_type/biz_id：不挂到任务上时 `file.can_read` 只认「上传者本人或管理员」，
      // 被指派人打开子任务附件会 403「无权访问该文件」（用户反馈的真实问题）。
      { biz_type: 'task', biz_id: String(props.taskId) },
    )
    noteForm.files.push({
      id: res.id,
      name: res.filename || file.name,
      size: res.size ?? file.size,
      is_image: res.is_image ?? /^image\//.test(file.raw.type),
      url: `/api/v1/files/${res.id}`,
    })
  } catch {
    // http.ts 已 toast
  } finally {
    noteUploading.value = false
  }
}

async function saveNote() {
  const s = noteTarget.value
  if (!s) return
  noteSaving.value = true
  try {
    await patch(`/tasks/${props.taskId}/subtasks/${s.id}`, {
      note: noteForm.note.trim() || null,
      file_ids: noteForm.files.map((f) => f.id),
    })
    ElMessage.success('已保存备注与附件')
    noteVisible.value = false
    await load()
  } catch {
    // http.ts 已 toast
  } finally {
    noteSaving.value = false
  }
}

function statusMeta(status: string) {
  return (
    {
      todo: { label: '待开始', type: 'info' },
      doing: { label: '进行中', type: 'primary' },
      done: { label: '已完成', type: 'success' },
      canceled: { label: '已取消', type: 'info' },
    } as Record<string, { label: string; type: 'info' | 'primary' | 'success' }>
  )[status] || { label: status, type: 'info' }
}

async function load() {
  try {
    const res = await get<{ items: Subtask[]; stats: typeof stats.value }>(`/tasks/${props.taskId}/subtasks`)
    items.value = res.items || []
    stats.value = res.stats || stats.value
    emit('changed', res)
  } catch {
    // http.ts 已 toast
  }
}

onMounted(async () => {
  userOptions.value = await fetchUserOptions()
  if (!props.initialItems) await load()
})

/* ------------------------------------------------------------------ AI 拆解 */
/* ------------------------------------------------ 批量指派（需求 v2.3） */
// 已取消的步骤不能指派（后端也会跳过），所以选择范围排除它们
const selectableIds = computed(() => items.value.filter((s) => s.status !== 'canceled').map((s) => s.id))
const selectedIds = ref<number[]>([])
const allSelected = computed(() => selectableIds.value.length > 0 && selectedIds.value.length === selectableIds.value.length)

function toggleSelect(id: number, on: boolean) {
  if (on) {
    if (!selectedIds.value.includes(id)) selectedIds.value = [...selectedIds.value, id]
  } else {
    selectedIds.value = selectedIds.value.filter((x) => x !== id)
  }
}

function toggleSelectAll(on: boolean) {
  selectedIds.value = on ? [...selectableIds.value] : []
}

function clearSelected() {
  selectedIds.value = []
}

// 列表被刷新（AI 拆解/增删改）后，把已不存在的步骤从选择里剔掉，避免提交脏 id
watch(items, () => {
  const alive = new Set(items.value.map((s) => s.id))
  const kept = selectedIds.value.filter((id) => alive.has(id))
  if (kept.length !== selectedIds.value.length) selectedIds.value = kept
})

const batchVisible = ref(false)
const batchAssigning = ref(false)
const batchAssigneeIds = ref<number[]>([])

function openBatchAssign() {
  if (!selectedIds.value.length) return ElMessage.warning('请先勾选步骤')
  batchAssigneeIds.value = []
  batchVisible.value = true
}

async function confirmBatchAssign() {
  if (!batchAssigneeIds.value.length) return ElMessage.warning('请选择实施人')
  batchAssigning.value = true
  try {
    const res = await post<any>(`/tasks/${props.taskId}/subtasks/batch-assign`, {
      subtask_ids: selectedIds.value,
      assignee_ids: batchAssigneeIds.value,
    })
    batchVisible.value = false
    if (res.failed === 0) {
      ElMessage.success(`已指派 ${res.success} 个步骤`)
    } else if (res.success > 0) {
      ElMessage.warning(`成功 ${res.success} 个，失败 ${res.failed} 个`)
    } else {
      ElMessage.error(`指派失败：${res.failed} 个`)
    }
    if ((res.failed_items || []).length) {
      const rows = res.failed_items
        .map((f: any) => `<tr><td>${f.title || `#${f.id}`}</td><td>${f.code || ''}</td><td>${f.message || ''}</td></tr>`)
        .join('')
      ElMessageBox.alert(
        `<div style="max-height:280px;overflow:auto"><table style="width:100%;border-collapse:collapse;font-size:12px">
           <thead><tr><th align="left">步骤</th><th align="left">错误码</th><th align="left">原因</th></tr></thead>
           <tbody>${rows}</tbody></table></div>`,
        `未指派的 ${res.failed} 个步骤`,
        { dangerouslyUseHTMLString: true, confirmButtonText: '知道了' },
      ).catch(() => undefined)
    }
    selectedIds.value = []
    // 后端已回传最新完成度统计，直接更新（再拉一次列表没必要，也避免闪烁）
    if (res.stats) stats.value = res.stats
    // 通知父组件刷新（主任务实施人会随步骤指派自动汇总）
    emit('changed', res)
  } catch {
    /* http.ts 已 toast */
  } finally {
    batchAssigning.value = false
  }
}

/* ------------------------------------------------- 拖拽 / 上移下移排序（需求 v2.6） */
/**
 * 实现方式：**原生 HTML5 drag & drop**，不引第三方依赖（项目只装了 @vueuse/core，没有 sortablejs）。
 * - 只有管理者（`canManage`）能拖：与后端 `_assert_can_manage` 同口径，非管理者连手柄都不渲染；
 * - 拖拽时给 `<li>` 加 `dragging` 类，并整体设置 `pointer-events`（见样式）——
 *   防止拖拽过程中误点到「删除 / 状态下拉 / 指派」等按钮；
 * - 松手后乐观更新本地顺序 → 调 `PUT /tasks/{id}/subtasks/reorder` → **失败回滚快照**并重新拉列表，
 *   保证界面不会"显示成功但服务端没变"。
 */
const canReorder = computed(() => props.canManage && received.value && items.value.length > 1)

/** 拖拽被禁用的"顺序类"操作的快照（失败回滚用） */
const dragId = ref<number | null>(null)
const dropTarget = ref<{ id: number; pos: 'before' | 'after' } | null>(null)
const reorderSaving = ref(false)

function onDragStart(e: DragEvent, s: Subtask, idx: number) {
  if (!canReorder.value || reorderSaving.value) {
    e.preventDefault()
    return
  }
  dragId.value = s.id
  // 让浏览器带上数据（Firefox 不 setData 不会触发 drop）
  e.dataTransfer?.setData('text/plain', String(idx))
  if (e.dataTransfer) e.dataTransfer.effectAllowed = 'move'
}

function onDragOver(e: DragEvent, s: Subtask) {
  if (!canReorder.value || dragId.value == null || reorderSaving.value) return
  e.preventDefault() // 必须阻止默认，否则不触发 drop
  if (e.dataTransfer) e.dataTransfer.dropEffect = 'move'
  if (s.id === dragId.value) {
    dropTarget.value = null
    return
  }
  // 落在上半部分 → 插到该条之前；下半部分 → 之后
  const rect = (e.currentTarget as HTMLElement).getBoundingClientRect()
  const pos: 'before' | 'after' = e.clientY - rect.top < rect.height / 2 ? 'before' : 'after'
  if (dropTarget.value?.id !== s.id || dropTarget.value?.pos !== pos) dropTarget.value = { id: s.id, pos }
}

function onDragLeave(s: Subtask) {
  if (dropTarget.value?.id === s.id) dropTarget.value = null
}

function onDragEnd() {
  dragId.value = null
  dropTarget.value = null
}

function onDrop(e: DragEvent, s: Subtask) {
  e.preventDefault()
  const from = dragId.value
  const target = dropTarget.value
  dragId.value = null
  dropTarget.value = null
  if (from == null || !target || reorderSaving.value) return

  const list = [...items.value]
  const fromIdx = list.findIndex((x) => x.id === from)
  if (fromIdx < 0) return
  const [moved] = list.splice(fromIdx, 1)
  // 目标位置要基于"移除后"的数组重新算
  let toIdx = list.findIndex((x) => x.id === s.id)
  if (toIdx < 0) return
  if (target.pos === 'after') toIdx += 1
  list.splice(toIdx, 0, moved)
  const next = list.map((x) => x.id)
  if (next.join(',') === items.value.map((x) => x.id).join(',')) return // 没变化，不发请求
  void submitOrder(next)
}

/** 上移 / 下移（拖拽之外的可达性兜底：无障碍与触屏设备） */
function move(idx: number, delta: number) {
  if (!canReorder.value || reorderSaving.value) return
  const to = idx + delta
  if (to < 0 || to >= items.value.length) return
  const list = [...items.value]
  const [moved] = list.splice(idx, 1)
  list.splice(to, 0, moved)
  void submitOrder(list.map((x) => x.id))
}

/**
 * 提交新顺序：**乐观更新 + 失败回滚**。
 * 失败时把列表还原成快照（并重新拉一次服务端数据，防止中途别人改过），同时 toast 提示。
 */
async function submitOrder(orderedIds: number[]) {
  const snapshot = [...items.value]
  const byId = new Map(snapshot.map((x) => [x.id, x]))
  items.value = orderedIds.map((id) => byId.get(id)).filter((x): x is Subtask => !!x)
  reorderSaving.value = true
  try {
    const res = await put<{ items?: Subtask[]; stats?: typeof stats.value; reordered?: boolean }>(
      `/tasks/${props.taskId}/subtasks/reorder`,
      { ordered_ids: orderedIds },
    )
    if (res.items) items.value = res.items
    if (res.stats) stats.value = res.stats
    if (res.reordered) ElMessage.success('顺序已保存')
    emit('changed', res)
  } catch (err: any) {
    // 回滚本地顺序，避免界面显示成功但服务端没变
    items.value = snapshot
    ElMessage.error(`顺序保存失败，已恢复原顺序${err?.message ? `：${err.message}` : ''}`)
    await load() // 服务端顺序为准，再对齐一次
  } finally {
    reorderSaving.value = false
  }
}

async function onAiSplit() {
  const hasSteps = items.value.length > 0
  const replace = hasSteps
    ? await ElMessageBox.confirm(
        '将调用 AI 重新拆分。**尚未开始且未指派**的步骤会被替换，已开工的步骤保留。继续？',
        'AI 重新拆解',
        { type: 'warning', confirmButtonText: '继续拆解' },
      ).catch(() => false)
    : true
  if (!replace) return

  splitting.value = true
  try {
    const res = await post<any>(`/tasks/${props.taskId}/subtasks/ai-split`, { replace: hasSteps })
    items.value = res.items || []
    stats.value = res.stats || stats.value
    // 已派发的任务会自动把步骤指派给实施人——要让用户知道"不用再点一遍了"
    const who = (res.assignee_names || []).filter(Boolean).join('、')
    const suffix =
      who && res.assignee_inherited
        ? `，已按任务实施人指派给 ${who}`
        : who
          ? `，已指派给 ${who}`
          : ''
    ElMessage.success(
      res.degraded
        ? `AI 不可用，已按标准运维流程拆出 ${res.created} 个步骤${suffix}（可手工调整）`
        : `AI 已拆出 ${res.created} 个步骤${suffix}`,
    )
    emit('changed', res)
  } catch {
    // http.ts 已 toast
  } finally {
    splitting.value = false
  }
}

/* ------------------------------------------------------------------ 增改删 */
function openCreate() {
  editing.value = null
  Object.assign(form, { title: '', detail: '', note: '', files: [], assignee_ids: [] })
  dialogVisible.value = true
}

function openEdit(s: Subtask) {
  editing.value = s
  Object.assign(form, {
    title: s.title,
    detail: s.detail || '',
    note: s.note || '',
    files: [...(s.files || [])],
    assignee_ids: [...(s.assignee_ids || (s.assignee_id ? [s.assignee_id] : []))],
  })
  dialogVisible.value = true
}

async function save() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    const payload = {
      title: form.title.trim(),
      detail: form.detail.trim() || null,
      note: form.note.trim() || null,
      file_ids: form.files.map((f) => f.id),
      assignee_ids: form.assignee_ids,
    }
    if (editing.value) {
      await patch(`/tasks/${props.taskId}/subtasks/${editing.value.id}`, payload)
      ElMessage.success('已保存')
    } else {
      await post(`/tasks/${props.taskId}/subtasks`, payload)
      ElMessage.success('已添加')
    }
    dialogVisible.value = false
    await load()
  } catch {
    // http.ts 已 toast
  } finally {
    saving.value = false
  }
}

async function onAssign(s: Subtask, assigneeIds: number[] | null) {
  try {
    const ids = Array.isArray(assigneeIds) ? assigneeIds : []
    await patch(`/tasks/${props.taskId}/subtasks/${s.id}`, { assignee_ids: ids })
    ElMessage.success(ids.length ? `已指派给 ${ids.length} 人（已加入协作者）` : '已取消指派')
    await load()
  } catch {
    // http.ts 已 toast
  }
}

async function onStatus(s: Subtask, status: string) {
  try {
    await patch(`/tasks/${props.taskId}/subtasks/${s.id}`, { status })
    await load()
  } catch {
    // http.ts 已 toast
  }
}

/** 勾选框：done ↔ todo（保留快捷方式，与下拉等价） */
async function toggleDone(s: Subtask, done: boolean) {
  await onStatus(s, done ? 'done' : 'todo')
}

async function onDelete(s: Subtask) {
  const ok = await ElMessageBox.confirm(`删除步骤「${s.title}」？`, '删除步骤', { type: 'warning' }).catch(() => false)
  if (!ok) return
  try {
    await del(`/tasks/${props.taskId}/subtasks/${s.id}`)
    ElMessage.success('已删除')
    await load()
  } catch {
    // http.ts 已 toast
  }
}
</script>

<style scoped>
/* 批量指派栏（需求 v2.3）：与步骤列表并排，不遮挡内容 */
/* ---------------- 拖拽排序（需求 v2.6）：手柄 + 上移下移 + 落点指示 ---------------- */
.step-drag {
  flex: 0 0 28px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0;
  color: var(--dsj-text-3);
  cursor: grab;
  user-select: none;
  margin: -4px 0;
}
.step-drag:active { cursor: grabbing; }
.step-drag .drag-grip { font-size: 14px; }
.step-drag .move-btns { display: flex; flex-direction: column; }
.step-drag .move-btns :deep(.el-button) {
  height: 16px;
  padding: 0;
  margin: 0;
  /* 触屏/无障碍兜底：按钮始终可点，不依赖拖拽 */
}
.step.dragging { opacity: 0.45; }
/* 拖拽中禁止一切子控件响应点击，防止误触删除/状态下拉/指派 */
.step.dragging :deep(*) { pointer-events: none !important; }
/* 落点指示线：插到该条之前 / 之后 */
.step.drop-before { box-shadow: 0 -2px 0 0 var(--dsj-primary) inset; }
.step.drop-after { box-shadow: 0 2px 0 0 var(--dsj-primary) inset; }

.batch-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--dsj-radius);
  background: #f7f9fc;
  border: 1px solid var(--dsj-border-soft);
  font-size: 12px;
}
.batch-bar .batch-count { color: var(--dsj-text-2); white-space: nowrap; }
.batch-bar .batch-count b { color: var(--dsj-primary); font-size: 14px; }
.batch-bar .batch-hint {
  margin-left: auto;
  color: var(--dsj-text-3);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}
/* 被选中的步骤高亮，明确"这一批要指派哪些" */
.step.picked { background: #f2f7ff; border-color: #cfe0ff; }
.step-idx .pick { margin: 0; }

.subtask-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.head-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.title {
  font-size: 13px;
  font-weight: 600;
}

.mini-progress {
  width: 90px;
}

.percent {
  font-size: 12px;
}

.steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.step {
  display: flex;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 6px;
  background: var(--el-bg-color, #fff);
}

.step.done {
  background: var(--el-color-success-light-9, #f0f9eb);
  border-color: var(--el-color-success-light-7, #c2e7b0);
}

.step.canceled {
  opacity: 0.6;
}

.step.canceled .step-title {
  text-decoration: line-through;
}

.step-idx {
  flex: 0 0 20px;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--el-fill-color, #f5f7fa);
  color: var(--el-text-color-secondary, #909399);
  font-size: 11px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.step.done .step-idx {
  background: var(--el-color-success, #67c23a);
  color: #fff;
}

.step-main {
  flex: 1;
  min-width: 0;
}

.step-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.step-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary, #303133);
}

.step.done .step-title {
  color: var(--el-color-success-dark-2, #529b2e);
}

.src-tag {
  height: 18px;
  padding: 0 4px;
}

.step-detail {
  margin: 4px 0 0 24px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-regular, #606266);
  white-space: pre-wrap;
  word-break: break-word;
}

.step-foot {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 6px 0 0 24px;
  font-size: 12px;
  flex-wrap: wrap;
}

.assignee {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--el-text-color-primary, #303133);
}

.step-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-left: auto;
}

.text-3 {
  color: var(--el-text-color-secondary, #909399);
}

.term-hint {
  width: 100%;
}
</style>
