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
        <!-- 外层 span 就是 flex 子项（el-tooltip 克隆子元素绑定事件，不额外包一层），
             高度与字号在下方 `.reorder-switch` 里对齐到 small 按钮的 24px -->
        <el-tooltip v-bind="TOOLTIP_DELAY" :content="reorderHint" placement="top">
          <span class="reorder-switch">
            <el-switch
              v-model="reorderMode"
              size="small"
              :disabled="!reorderAvailable || reorderSaving"
              active-text="调整顺序"
            />
          </span>
        </el-tooltip>
        <el-button size="small" :icon="MagicStick" :loading="splitting" @click="onAiSplit">
          {{ stats.total ? 'AI 重新拆解' : 'AI 拆解步骤' }}
        </el-button>
        <el-button size="small" :icon="Plus" @click="openCreate">添加步骤</el-button>
      </div>
    </div>

    <!-- 排序模式开启时的醒目提示：这是"误操作护栏"，必须让人一眼看到自己处于可拖动状态 -->
    <el-alert
      v-if="reorderMode && reorderAvailable"
      type="warning"
      :closable="false"
      show-icon
      class="reorder-alert"
      title="排序模式已开启：可拖动步骤调整先后顺序（拖完自动保存）"
      description="调整完请关闭开关，避免后续误拖。顺序影响「首/末步骤实施人可提交完成」的判定。"
    />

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
            'reorder-on': canReorder,
          },
        ]"
        :draggable="canReorder"
        @dragstart="onDragStart($event, s, idx)"
        @dragend="onDragEnd"
        @dragover="onDragOver($event, s)"
        @dragleave="onDragLeave(s)"
        @drop="onDrop($event, s)"
      >
        <!--
          拖拽手柄 / 上移下移（第 15 轮：**只在「调整顺序」开关打开时出现**）。
          开关默认关闭 —— 列表默认不可拖动，避免浏览/勾选时误拖导致顺序被改。
        -->
        <div v-if="canReorder" class="step-drag" title="拖拽调整顺序（也可用 ↑↓ 按钮）">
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

          <!--
            附件（docs/19 §3.23 F8）：统一走 `AttachmentList`，非图片显示彩色扩展名徽标、
            点击「预览优先」。原来的通用 `<Document/>` 灰图标已删除。
          -->
          <div v-if="(s.files || []).length" class="step-files">
            <AttachmentList :files="s.files || []" variant="list" />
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
              <!--
                状态推进（任务详情优化）：**不再让用户下拉选状态**（容易选错/倒流），
                按当前状态只给「下一步」按钮，任务按 未开始 → 进行中 → 已完成 一直推进；
                已完成 / 已取消都可「重新开始」回到进行中；任何未取消状态都可「取消」。
                与后端 SUBTASK_STATUS_TRANSITIONS 同口径（非法跳转后端 409）。
              -->
              <template v-if="canUpdateStatus(s)">
                <el-button
                  v-if="s.status === 'todo'"
                  size="small"
                  type="primary"
                  :loading="statusBusy === `${s.id}:doing`"
                  :disabled="!!statusBusy && statusBusy !== `${s.id}:doing`"
                  @click="onStatus(s, 'doing')"
                >
                  开始
                </el-button>
                <el-button
                  v-else-if="s.status === 'doing'"
                  size="small"
                  type="success"
                  :loading="statusBusy === `${s.id}:done`"
                  :disabled="!!statusBusy && statusBusy !== `${s.id}:done`"
                  @click="onStatus(s, 'done')"
                >
                  完成
                </el-button>
                <el-button
                  v-else-if="s.status === 'done'"
                  size="small"
                  type="warning"
                  plain
                  :loading="statusBusy === `${s.id}:doing`"
                  :disabled="!!statusBusy && statusBusy !== `${s.id}:doing`"
                  @click="onStatus(s, 'doing')"
                >
                  重新开始
                </el-button>
                <el-button
                  v-else-if="s.status === 'canceled'"
                  size="small"
                  type="primary"
                  plain
                  :loading="statusBusy === `${s.id}:doing`"
                  :disabled="!!statusBusy && statusBusy !== `${s.id}:doing`"
                  @click="onStatus(s, 'doing')"
                >
                  重新开始
                </el-button>
                <el-button
                  v-if="s.status !== 'canceled'"
                  size="small"
                  text
                  type="danger"
                  :loading="statusBusy === `${s.id}:canceled`"
                  :disabled="!!statusBusy && statusBusy !== `${s.id}:canceled`"
                  @click="onCancel(s)"
                >
                  取消
                </el-button>
              </template>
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
    <el-dialog v-model="noteVisible" title="添加备注 / 附件" width="520px" append-to-body :before-close="noteGuard.beforeClose">
      <div class="note-sub">{{ noteTarget?.title }}</div>
      <el-form label-width="72px">
        <el-form-item label="备注">
          <el-input v-model="noteForm.note" type="textarea" :rows="4" maxlength="5000" show-word-limit placeholder="记录处理进展、结论、需要说明的情况；截图可直接 Ctrl+V 粘贴" @paste="onNotePaste" />
        </el-form-item>
        <!-- 备注附件（第 14 轮：统一走 `AttachmentUploader`，点选 + 拖拽 + 上限 10） -->
        <el-form-item label="附件">
          <AttachmentUploader
            ref="noteUploaderRef"
            v-model="noteFileIds"
            :files="noteForm.files"
            :limit="ATTACHMENT_LIMIT.task"
            :biz-type="'task'"
            :biz-id="taskId"
            variant="list"
            noun="步骤附件"
            hint="可点选 / 拖拽上传；截图也可以直接在备注框里 Ctrl+V 粘贴"
            @update:files="(v) => (noteForm.files = v)"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="noteGuard.requestClose()">取消</el-button>
        <el-button type="primary" :loading="noteSaving" @click="saveNote">保存</el-button>
      </template>
    </el-dialog>

    <!-- 新增 / 编辑 -->
    <el-dialog v-model="dialogVisible" :title="editing ? '编辑步骤' : '添加步骤'" width="520px" append-to-body :before-close="stepGuard.beforeClose">
      <el-form ref="formRef" :model="form" :rules="rules" label-width="80px">
        <el-form-item label="步骤" prop="title">
          <el-input v-model="form.title" maxlength="255" show-word-limit placeholder="动词开头，如：确认源表最新分区" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="form.detail" type="textarea" :rows="3" maxlength="2000" show-word-limit placeholder="怎么做 / 验收标准（可选）；截图可直接 Ctrl+V 粘贴" @paste="onStepPaste" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="form.note" type="textarea" :rows="3" maxlength="5000" show-word-limit placeholder="处理过程补充说明（可随时改）；截图可直接 Ctrl+V 粘贴" @paste="onStepPaste" />
        </el-form-item>
        <!-- 步骤附件（第 14 轮：统一走 `AttachmentUploader`） -->
        <el-form-item label="附件">
          <AttachmentUploader
            ref="stepUploaderRef"
            v-model="formFileIds"
            :files="form.files"
            :limit="ATTACHMENT_LIMIT.task"
            :biz-type="'task'"
            :biz-id="taskId"
            variant="list"
            noun="步骤附件"
            hint="可点选 / 拖拽上传；截图也可以直接在说明 / 备注框里 Ctrl+V 粘贴"
            @update:files="(v) => (form.files = v)"
          />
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
        <el-button @click="stepGuard.requestClose()">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>

    <!-- 批量指派（需求 v2.3）：把勾选的步骤一次性指派给同一批实施人 -->
    <el-dialog v-model="batchVisible" title="批量指派实施人" width="460px" :before-close="batchGuard.beforeClose">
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
        <el-button @click="batchGuard.requestClose()">取消</el-button>
        <el-button type="primary" :loading="batchAssigning" @click="confirmBatchAssign">确认指派</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowUp, ChatLineSquare, MagicStick, Plus, Rank } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { FormInstance, FormRules } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'

import { del, get, patch, post, put } from '@/api/http'
import { fetchUserOptions, type UserOption } from '@/api/users'
import AttachmentList, { type AttachmentFile } from '@/components/task/AttachmentList.vue'
import AttachmentUploader from '@/components/task/AttachmentUploader.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { ATTACHMENT_LIMIT } from '@/utils/constants'
import { docIcon, docIconFullName } from '@/utils/docIcon'
import { fmtTime } from '@/utils/format'
import { extractClipboardImages } from '@/utils/pasteImage'
import { TOOLTIP_DELAY } from '@/utils/tooltip'
import { useUnsavedGuard } from '@/utils/unsavedGuard'

/**
 * 子任务附件的字段口径与 `AttachmentList` 的 `AttachmentFile` 一致（同一份数据来源）。
 * 用别名而不是重声明接口：字段一分叉，后端 `subtasks[].files[]` 就会对不上类型。
 */
export type SubtaskFile = AttachmentFile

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
const editing = ref<Subtask | null>(null)
const formRef = ref<FormInstance>()
const form = reactive<{ title: string; detail: string; note: string; files: SubtaskFile[]; assignee_ids: number[] }>({
  title: '',
  detail: '',
  note: '',
  files: [],
  assignee_ids: [],
})
/** 附件 id 列表（`AttachmentUploader` 的 v-model；提交时以 `form.files` 为准） */
const formFileIds = ref<number[]>([])
const noteFileIds = ref<number[]>([])
/** 两个弹窗各自的附件上传器（粘贴截图时调 `uploadFiles`） */
const stepUploaderRef = ref<InstanceType<typeof AttachmentUploader> | null>(null)
const noteUploaderRef = ref<InstanceType<typeof AttachmentUploader> | null>(null)

/** 备注弹窗：备注框粘贴图片 → 上传进步骤附件 */
function onNotePaste(evt: ClipboardEvent) {
  const picked = extractClipboardImages(evt)
  if (!picked.length || !noteUploaderRef.value) return
  evt.preventDefault()
  void noteUploaderRef.value.uploadFiles(picked).then((n) => {
    if (n > 0) ElMessage.success(`已粘贴并上传 ${n} 张图片到附件`)
  })
}

/** 添加/编辑步骤弹窗：说明 / 备注框粘贴图片 → 上传进步骤附件 */
function onStepPaste(evt: ClipboardEvent) {
  const picked = extractClipboardImages(evt)
  if (!picked.length || !stepUploaderRef.value) return
  evt.preventDefault()
  void stepUploaderRef.value.uploadFiles(picked).then((n) => {
    if (n > 0) ElMessage.success(`已粘贴并上传 ${n} 张图片到附件`)
  })
}

/** 添加 / 编辑步骤弹窗的未保存保护（与「新建运维任务」一致） */
const stepGuard = useUnsavedGuard({
  label: () => (editing.value ? '编辑步骤' : '添加步骤'),
  snapshot: () => ({
    title: form.title,
    detail: form.detail,
    note: form.note,
    file_ids: form.files.map((f) => f.id),
    assignee_ids: [...form.assignee_ids],
  }),
})
const dialogVisible = stepGuard.visible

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

const noteSaving = ref(false)
const noteTarget = ref<Subtask | null>(null)
const noteForm = reactive<{ note: string; files: SubtaskFile[] }>({ note: '', files: [] })
/** 备注 / 附件弹窗的未保存保护 */
const noteGuard = useUnsavedGuard({
  label: '添加备注 / 附件',
  snapshot: () => ({
    note: noteForm.note,
    file_ids: noteForm.files.map((f) => f.id),
    uploader_ids: [...noteFileIds.value],
  }),
})
const noteVisible = noteGuard.visible

function openNote(s: Subtask) {
  noteTarget.value = s
  noteForm.note = s.note || ''
  noteForm.files = [...(s.files || [])]
  noteFileIds.value = noteForm.files.map((f) => f.id)
  noteVisible.value = true
  void noteGuard.markClean()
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
    noteGuard.closeSilently()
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

const batchAssigning = ref(false)
const batchAssigneeIds = ref<number[]>([])
/** 批量指派弹窗的未保存保护：选了实施人后误点遮罩不丢 */
const batchGuard = useUnsavedGuard({
  label: '批量指派实施人',
  snapshot: () => ({ assignee_ids: [...batchAssigneeIds.value] }),
})
const batchVisible = batchGuard.visible

function openBatchAssign() {
  if (!selectedIds.value.length) return ElMessage.warning('请先勾选步骤')
  batchAssigneeIds.value = []
  batchVisible.value = true
  void batchGuard.markClean()
}

async function confirmBatchAssign() {
  if (!batchAssigneeIds.value.length) return ElMessage.warning('请选择实施人')
  batchAssigning.value = true
  try {
    const res = await post<any>(`/tasks/${props.taskId}/subtasks/batch-assign`, {
      subtask_ids: selectedIds.value,
      assignee_ids: batchAssigneeIds.value,
    })
    batchGuard.closeSilently()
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
/**
 * **「调整顺序」开关**（第 15 轮）：拖拽/上移下移默认**不可用**。
 *
 * 为什么要开关：列表默认 `draggable` 时，用户本想滚动、勾选「完成」或点状态下拉，
 * 手一抖就把步骤拖走了 —— 而步骤顺序**有业务含义**（`flow._may_submit` 用"首个/最后一个
 * 步骤的实施人"判断谁能提交完成），误拖会静默改变谁能点完成。
 * 因此改为显式开关：**默认关闭**，打开后才出现手柄与 ↑↓ 按钮。
 *
 * `reorderMode` 是用户意图；`reorderAvailable` 是客观前提（有管理权 + 已接收 + 至少 2 步）。
 * `canReorder` = 两者同时成立，模板里所有拖拽相关元素都用它。
 */
const reorderMode = ref(false)
const reorderAvailable = computed(() => props.canManage && received.value && items.value.length > 1)
const canReorder = computed(() => reorderMode.value && reorderAvailable.value)

/** 开关的悬停说明：说清"为什么现在不能开" */
const reorderHint = computed(() => {
  if (!props.canManage) return '只有责任人（接收人）、组长或管理员可以调整顺序'
  if (!received.value) return '任务被接收后才能调整步骤顺序'
  if (items.value.length <= 1) return '至少要有 2 个步骤才能调整顺序'
  return reorderMode.value ? '当前可拖动步骤调整顺序（建议调整完关闭）' : '开启后可拖动步骤调整先后顺序'
})

// 步骤数掉到 1 个以下、或失去管理权时，自动关掉开关，避免留下一个"看起来开着但拖不动"的状态
watch(reorderAvailable, (ok) => {
  if (!ok) reorderMode.value = false
})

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
  formFileIds.value = []
  dialogVisible.value = true
  void stepGuard.markClean()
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
  formFileIds.value = form.files.map((f) => f.id)
  dialogVisible.value = true
  void stepGuard.markClean()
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
    stepGuard.closeSilently()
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

/** 正在提交的状态变更（`${subtaskId}:${targetStatus}`），用于按钮 loading 与防重复点击 */
const statusBusy = ref('')

async function onStatus(s: Subtask, status: string) {
  if (statusBusy.value) return
  if (s.status === status) return
  statusBusy.value = `${s.id}:${status}`
  try {
    await patch(`/tasks/${props.taskId}/subtasks/${s.id}`, { status })
    await load()
  } catch {
    // http.ts 已 toast（含后端 409 INVALID_TRANSITION）
  } finally {
    statusBusy.value = ''
  }
}

/** 取消步骤：不可逆操作前二次确认，避免误点（取消后仍可「重新开始」） */
async function onCancel(s: Subtask) {
  const ok = await ElMessageBox.confirm(`取消步骤「${s.title}」？取消后不再计入完成度，之后可点「重新开始」恢复。`, '取消步骤', {
    type: 'warning',
    confirmButtonText: '确认取消',
    cancelButtonText: '再想想',
  }).catch(() => false)
  if (!ok) return
  await onStatus(s, 'canceled')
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

/*
 * 「调整顺序」开关（第 15 轮）：跟在 AI 拆解 / 添加步骤 之前。
 * 用 `--dsj-*` 设计令牌，与其它表单项同字号；`active-text` 让"现在是可拖动状态"自带文字提示。
 */
/*
 * 头部操作区：「调整顺序」开关 + AI 拆解 + 添加步骤。
 *
 * 对齐要点（这里踩过）：
 * - `el-button--small` 与 `el-switch--small` 的**外层高度都是 24px**，但 el-switch 内部
 *   的 core(16px) 与 label(16px) 是"在 24px 里居中"的，视觉重心比按钮略偏 —— 只用
 *   `align-items:center` 时开关那一格看起来比按钮高/低一点。
 *   这里给容器 `align-items:center`，并让 `el-switch` **显式撑满 24px 行高**，
 *   三者的盒子高度一致后再居中，基线才对得齐。
 * - 间距：`el-button + el-button` 自带 `margin-left:12px`，而 el-switch 的
 *   `__label--right` 自带 `margin-left:10px`。不统一下会出现"开关离按钮 10px、
 *   按钮之间 12px"的参差。这里容器统一 `gap:12px` 并把按钮的 margin 清零。
 */
.head-actions {
  display: flex;
  align-items: center;
  gap: 12px;

  /* 去掉按钮自带的左外边距，间距全部交给容器的 gap，避免 10/12 混用 */
  :deep(.el-button + .el-button) {
    margin-left: 0;
  }
}

/*
 * 「调整顺序」开关：与 small 按钮同高（24px），标签与开关同基线。
 * `active-text` 由 el-switch 渲染在右侧（`.el-switch__label--right`），
 * 把它的左外边距清零（交给容器 gap），再把字号压到 12px 与按钮文字一致。
 */
.reorder-switch {
  display: inline-flex;
  align-items: center;
  height: 24px;

  :deep(.el-switch) {
    height: 24px;
  }

  :deep(.el-switch__label) {
    font-size: 12px;
    font-weight: 400;
    color: var(--dsj-text-2);
    line-height: 24px;
    height: 24px;
  }

  :deep(.el-switch__label--right) {
    margin-left: 6px;
  }
}

/* 排序模式横幅：用 warning 色，明确"你现在处于可能误拖的状态" */
.reorder-alert {
  margin: 4px 0 2px;

  :deep(.el-alert__title) {
    font-size: 12px;
    font-weight: 600;
  }

  :deep(.el-alert__description) {
    font-size: 11px;
    margin-top: 2px;
  }
}

/* 已取消步骤不参与拖动（后端也跳过它们），给个"不可拖"的观感 */
.step.reorder-on.canceled {
  cursor: not-allowed;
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

/* 步骤附件（`AttachmentList variant="list"`）：与说明/备注同缩进，避免看起来挂在序号上 */
.step-files {
  margin: 6px 0 0 24px;
}

/* 弹窗里的"待提交附件"清单（备注/编辑两个弹窗共用）：只显示徽标 + 文件名 + 移除 */
.edit-files {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 6px;
}

.ef-item {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  font-size: 12px;
}

.ef-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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
