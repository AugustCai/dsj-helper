<template>
  <!--
    台账表单抽屉：**完全由 meta.fields[].kind 生成表单项**（docs/23a §13.4 只允许 7 种可编辑 kind）。

    控件映射（与后端 `schemas_base.build_in_schema()` 的校验口径一致）：
      str      → el-input（maxLen → maxlength + 规则；pattern → 规则）
      text     → el-input type="textarea"
      int      → el-input-number（min/max 取 meta）
      date     → el-date-picker **type="date"**（绝不 datetime：后端归一为业务日零时点）
      datetime → el-date-picker type="datetime"
      choice   → el-select + **必须渲染 hint**（AGENTS.md §4.0 F1 术语自解释，`.opt-row/.opt-help` 双列）
      bool     → el-switch
    派生列（link/multilink）**不进表单**：库里没有这一列，提交了就是 500。

    任务挂接（taskLink 台账）：编辑态抽屉底部列已挂任务，可解绑；新增/批量挂接走 LedgerTaskPicker。
  -->
  <el-drawer
    :model-value="modelValue"
    :title="isEdit ? `编辑${meta?.title || '台账'}记录` : `新建${meta?.title || '台账'}记录`"
    size="560px"
    :close-on-click-modal="false"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @closed="onClosed"
  >
    <!-- 无 meta 时不渲染表单：宁可空着 + 提示，也不要"看起来能填但存不进去" -->
    <el-alert v-if="!fields.length" type="error" :closable="false" show-icon title="字段定义不可用，暂时无法新建/编辑" class="mb-12">
      台账元数据（/ledger/meta）没有成功加载，表单无法生成。请先点击页面上的「重试」重新拉取。
    </el-alert>

    <el-form v-else ref="formRef" :model="form" :rules="rules" label-width="118px" label-position="right">
      <el-form-item v-for="f in editableFields" :key="f.key" :label="f.label" :prop="f.key">
        <!-- ① choice：下拉双列（中文 + hint），并且**表单里再给一条 term-hint** -->
        <el-select
          v-if="f.kind === 'choice'"
          v-model="form[f.key]"
          :placeholder="`请选择${f.label}`"
          clearable
          filterable
          style="width: 100%"
        >
          <el-option v-for="c in f.choices || []" :key="c.value" :label="c.label" :value="c.value">
            <div class="opt-row">
              <span>{{ c.label }}</span>
              <span class="opt-help">{{ f.hint }}</span>
            </div>
          </el-option>
        </el-select>

        <!-- ② date：**type="date"**（不是 datetime！后端按业务自然日归一到零时点） -->
        <el-date-picker
          v-else-if="f.kind === 'date'"
          v-model="form[f.key]"
          type="date"
          value-format="YYYY-MM-DD"
          :placeholder="`选择${f.label}`"
          clearable
          style="width: 100%"
        />

        <!-- ③ datetime：保留时分 -->
        <el-date-picker
          v-else-if="f.kind === 'datetime'"
          v-model="form[f.key]"
          type="datetime"
          value-format="YYYY-MM-DD HH:mm:ss"
          :placeholder="`选择${f.label}`"
          clearable
          style="width: 100%"
        />

        <!-- ④ int -->
        <el-input-number
          v-else-if="f.kind === 'int'"
          v-model="form[f.key]"
          :min="f.min ?? undefined"
          :max="f.max ?? undefined"
          :precision="0"
          :controls-position="'right'"
          :placeholder="intPlaceholder(f)"
          style="width: 220px"
        />

        <!-- ⑤ bool -->
        <el-switch v-else-if="f.kind === 'bool'" v-model="form[f.key]" />

        <!-- ⑥ text：长文本 -->
        <el-input
          v-else-if="f.kind === 'text'"
          v-model="form[f.key]"
          type="textarea"
          :rows="3"
          :maxlength="f.maxLen ?? undefined"
          :show-word-limit="!!f.maxLen"
          :placeholder="`请输入${f.label}`"
        />

        <!-- ⑦ str：单行（maxlength 由 meta.maxLen 给，与后端 max_length 同源） -->
        <el-input
          v-else
          v-model="form[f.key]"
          :maxlength="f.maxLen ?? undefined"
          :show-word-limit="!!f.maxLen"
          :placeholder="`请输入${f.label}`"
          clearable
        />

        <!-- F1：字段自带 hint 一律渲染成 term-hint（choice 必填 hint，其它 kind 可选） -->
        <div v-if="f.hint" class="term-hint">
          <el-icon><InfoFilled /></el-icon>
          <span>{{ f.hint }}</span>
        </div>
        <!-- 后端额外约束提示：与 schemas_base 的 ge/le、max_length、pattern **同源**，避免"填了才报错" -->
        <div v-if="constraintText(f)" class="form-hint">{{ constraintText(f) }}</div>
      </el-form-item>

      <!-- 编辑态：已挂任务（可解绑；新增/批量挂接在列表页用任务选择器） -->
      <template v-if="meta?.taskLink && isEdit">
        <el-divider content-position="left">已挂接任务</el-divider>
        <div class="linked-wrap">
          <div v-if="!linkedTasks.length" class="text-3 text-12">暂未挂接任务（上限 {{ meta.taskLink.limit }} 个）</div>
          <div v-for="t in linkedTasks" :key="t.id" class="linked-item">
            <el-link type="primary" :underline="false" @click="openTask(t.id)">{{ t.task_no || `#${t.id}` }}</el-link>
            <span class="linked-title ellipsis">{{ t.title || '（无标题）' }}</span>
            <TaskStatusTag v-if="t.status" :value="t.status" />
            <el-tag v-if="t.deleted" size="small" type="info" effect="plain">任务已删除</el-tag>
            <el-tag v-else-if="t.is_delivery === false" size="small" type="warning" effect="plain">已非挂接分类</el-tag>
            <el-button link type="danger" size="small" :disabled="saving" @click="unlink(t)">解绑</el-button>
          </div>
        </div>
        <div class="form-hint">新增挂接请回到列表：勾选记录 → 「挂接任务」，或用表单里的任务选择器（本抽屉仅支持解绑已有挂接）。</div>
      </template>
    </el-form>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" :disabled="!fields.length" @click="save">{{ isEdit ? '保存修改' : '创建' }}</el-button>
    </template>
  </el-drawer>
</template>

<script setup lang="ts">
import { InfoFilled } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { create, isDerived, removeTask, rowToForm, toPayloadValue, update, type LedgerLinkedTask, type LedgerMeta, type LedgerRow } from '@/api/ledger'
import TaskStatusTag from '@/components/common/TaskStatusTag.vue'

/**
 * 台账表单抽屉（meta 驱动）。
 *
 * 父组件用法：
 *   <LedgerFormDrawer v-model="drawerVisible" :meta="meta" :row="editingRow" @saved="load" />
 * `row` 为 null = 新建（默认值取 `field.default`），否则为编辑（回填用 `{key}_on`，不做时区换算）。
 */
const props = defineProps<{
  modelValue: boolean
  /** 台账元数据（null = 还没加载到，抽屉只显示错误提示，不渲染表单） */
  meta: LedgerMeta | null
  /** 编辑行；null = 新建 */
  row?: LedgerRow | null
}>()

const emit = defineEmits<{ 'update:modelValue': [boolean]; saved: [LedgerRow] }>()

const router = useRouter()
const formRef = ref<FormInstance>()
const saving = ref(false)
const form = reactive<Record<string, unknown>>({})
const linkedTasks = ref<LedgerLinkedTask[]>([])

const isEdit = computed(() => !!props.row?.id)
const fields = computed(() => props.meta?.fields || [])
/** 可编辑字段：**排除派生列**（link/multilink 库里没有这一列）与**只读列**（Id / 审计时间等） */
const editableFields = computed(() => fields.value.filter((f) => !isDerived(f.kind) && !f.readonly))

/** 校验规则：required / maxLen / pattern —— 与后端 `build_in_schema()` 的约束一一对应 */
const rules = computed<FormRules>(() => {
  const out: FormRules = {}
  for (const f of editableFields.value) {
    const list: Record<string, unknown>[] = []
    if (f.required && f.kind !== 'bool') {
      list.push({ required: true, message: `请填写${f.label}`, trigger: ['blur', 'change'] })
    }
    // ⚠️ **required 的 bool 不做前端校验**：后端 `build_in_schema()` 给必填 bool 生成的是
    // 纯 `bool` + `Field(...)`，`false` 是完全合法值（`_str_normalizer` 只对 str/text 生效）。
    // 前端若强制"必须为 true"，用户就永远存不了"否"——那是把可选开关误当承诺，属于假校验。
    // switch 默认 false，提交时总会带值，不需要"必填"这条。
    if (f.maxLen && (f.kind === 'str' || f.kind === 'text')) {
      list.push({ max: Number(f.maxLen), message: `${f.label}最多 ${f.maxLen} 个字`, trigger: ['blur', 'change'] })
    }
    if (f.pattern && (f.kind === 'str' || f.kind === 'text')) {
      // meta.pattern 是**后端已编译校验过**的正则源码，直接复用；
      // 正则本身写错也不能让整个表单崩 —— 编译失败就跳过这条（后端仍会挡）。
      try {
        const re = new RegExp(f.pattern)
        list.push({
          trigger: ['blur', 'change'],
          validator: (_r: unknown, v: unknown, cb: (e?: Error) => void) => {
            if (v === null || v === undefined || v === '') return cb()
            return re.test(String(v)) ? cb() : cb(new Error(`${f.label}格式不正确`))
          },
        })
      } catch {
        /* 正则不可编译：忽略前端校验，交给后端 */
      }
    }
    if (list.length) out[f.key] = list as never
  }
  return out
})

/** `int` 的取值范围提示（与 schemas_base 的 ge/le 同源） */
function intPlaceholder(f: { min?: number | null; max?: number | null }): string {
  if (f.min !== null && f.min !== undefined && f.max !== null && f.max !== undefined) return `${f.min} ~ ${f.max}`
  if (f.min !== null && f.min !== undefined) return `不小于 ${f.min}`
  if (f.max !== null && f.max !== undefined) return `不大于 ${f.max}`
  return '请输入整数'
}

/** 约束补充说明（只在"字段自己没有 hint"时显示，避免两行说明重复） */
function constraintText(f: { kind: string; hint?: string; maxLen?: number | null; pattern?: string | null; min?: number | null; max?: number | null }): string {
  if (f.hint) return ''
  if (f.kind === 'int' && (f.min !== null && f.min !== undefined || f.max !== null && f.max !== undefined)) return `取值范围：${intPlaceholder(f)}`
  if (f.kind === 'str' || f.kind === 'text') {
    if (f.pattern) return `需符合格式：${f.pattern}`
    if (f.maxLen) return `最多 ${f.maxLen} 个字`
  }
  return ''
}

/** 打开抽屉时把行数据灌进表单（新建取 meta 的 default） */
watch(
  () => [props.modelValue, props.row?.id, props.meta?.code] as const,
  ([visible]) => {
    if (!visible) return
    for (const k of Object.keys(form)) delete form[k]
    Object.assign(form, rowToForm(editableFields.value, props.row || null))
    linkedTasks.value = [...(props.row?.tasks || [])]
    // destroy-on-close 后 el-form 是新的实例，下一帧再 clearValidate
    setTimeout(() => formRef.value?.clearValidate?.(), 0)
  },
  { immediate: true },
)

function onClosed() {
  for (const k of Object.keys(form)) delete form[k]
  linkedTasks.value = []
}

function openTask(taskId: number) {
  router.push(`/task/${taskId}`)
}

/** 解绑单个任务（立即落库；不关抽屉，避免用户丢掉已填内容） */
async function unlink(t: LedgerLinkedTask) {
  if (!props.meta || !props.row?.id) return
  try {
    await ElMessageBox.confirm(`确认解除与任务「${t.task_no || t.id} ${t.title || ''}」的挂接？任务本身不会被删除。`, '解除挂接', {
      type: 'warning',
      confirmButtonText: '解除',
    })
  } catch {
    return
  }
  try {
    const res = await removeTask(props.meta, props.row.id, t.id)
    linkedTasks.value = res.tasks || []
    ElMessage.success('已解除挂接')
  } catch {
    /* http 层已 toast */
  }
}

async function save() {
  if (!props.meta) return
  const ok = await formRef.value?.validate?.().catch(() => false)
  if (!ok) return
  const payload: Record<string, unknown> = {}
  for (const f of editableFields.value) payload[f.key] = toPayloadValue(f, form[f.key])
  saving.value = true
  try {
    const saved = isEdit.value && props.row?.id
      ? await update(props.meta, props.row.id, payload)
      : await create(props.meta, payload)
    ElMessage.success(isEdit.value ? '已保存修改' : '已创建')
    emit('saved', saved)
    emit('update:modelValue', false)
  } catch {
    /* http 层已 toast（含 422 校验失败的具体字段原因） */
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.linked-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.linked-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border: 1px solid var(--dsj-border-soft);
  border-radius: var(--dsj-radius-sm);
}
.linked-title {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  color: var(--dsj-text-2);
}
</style>
