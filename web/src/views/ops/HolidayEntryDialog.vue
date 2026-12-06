<template>
  <el-dialog
    :model-value="modelValue"
    :title="`维护节假日 / 特殊安排 · ${year} 年`"
    width="920px"
    top="6vh"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <!-- 年度状态提醒 -->
    <el-alert
      v-if="status && !status.complete"
      type="warning"
      :closable="false"
      show-icon
      class="mb-12"
      :title="`${year} 年节假日未录入完整：${(status.missing_reasons || []).join('、') || '未录入'}`"
    >
      <template #default>
        <div class="text-12">
          缺少：{{ (status.missing_reasons || []).join('、') || '未录入' }}
          —— 节假日起止需要人工维护（无法算法推导）。可逐条新增，或先下载 CSV 模板批量整理后逐条录入。
        </div>
      </template>
    </el-alert>
    <el-alert
      v-else-if="status"
      type="success"
      :closable="false"
      show-icon
      class="mb-12"
      :title="`${year} 年节假日已录入完整（节假日 ${status.holiday_count} 条 / 补班 ${status.workday_count} 条）`"
    />

    <div class="toolbar-inline mb-8">
      <el-button type="primary" size="small" :icon="Plus" @click="openCreate">新增条目</el-button>
      <el-button size="small" :icon="Download" @click="downloadTemplate">下载导入模板</el-button>
      <div class="spacer" />
      <el-radio-group v-model="onlyIncomplete" size="small">
        <el-radio-button :value="false">全部</el-radio-button>
        <el-radio-button :value="true">只看补录中</el-radio-button>
      </el-radio-group>
      <el-button size="small" :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
    </div>

    <el-table v-loading="loading" :data="rows" size="small" max-height="380" border>
      <el-table-column label="起止日期" width="190">
        <template #default="{ row }">
          <span class="mono">{{ row.start_date }}</span>
          <template v-if="row.end_date !== row.start_date">
            <span class="text-3"> ~ </span><span class="mono">{{ row.end_date }}</span>
          </template>
          <div class="text-3 text-12">{{ row.days || 0 }} 天</div>
        </template>
      </el-table-column>
      <el-table-column label="类型" width="110">
        <template #default="{ row }">
          <el-tag size="small" :type="kindTagType(row.kind)" effect="plain">{{ kindLabel(row.kind) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="name" label="名称" min-width="150" show-overflow-tooltip />
      <el-table-column label="影响策略" width="120">
        <template #default="{ row }">
          <span class="text-2">{{ effectLabel(row.effect) }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="remark" label="备注" min-width="140" show-overflow-tooltip>
        <template #default="{ row }"><span class="text-3">{{ row.remark || '-' }}</span></template>
      </el-table-column>
      <el-table-column label="操作" width="120" fixed="right">
        <template #default="{ row }">
          <el-link type="primary" :underline="false" @click="openEdit(row as CalendarEntry)">编辑</el-link>
          <el-link type="danger" :underline="false" class="ml-8" @click="remove(row as CalendarEntry)">删除</el-link>
        </template>
      </el-table-column>
      <template #empty>
        <EmptyState :description="`${year} 年还没有录入任何节假日/特殊安排`">
          <el-button size="small" type="primary" @click="openCreate">新增第一条</el-button>
        </EmptyState>
      </template>
    </el-table>

    <!-- 新增/编辑 -->
    <el-dialog v-model="formVisible" :title="editing ? '编辑条目' : '新增条目'" width="560px" append-to-body>
      <el-form ref="formRef" :model="form" label-width="106px" :rules="formRules">
        <el-form-item label="名称" prop="name">
          <el-input v-model="form.name" maxlength="64" show-word-limit placeholder="如：国庆节假期 / 调休补班（周六上班）" />
        </el-form-item>
        <el-form-item label="类型" prop="kind">
          <el-select v-model="form.kind" style="width: 100%">
            <el-option v-for="k in CALENDAR_KINDS" :key="k.value" :label="k.label" :value="k.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="起止日期" prop="range">
          <el-date-picker v-model="form.range" type="daterange" value-format="YYYY-MM-DD" style="width: 100%" />
          <div class="form-hint">单个条目跨度不能超过 366 天，跨年请分开录入。</div>
        </el-form-item>
        <el-form-item label="影响策略">
          <el-select v-model="form.effect" style="width: 100%" clearable placeholder="留空按类型默认（节假日=不判定）">
            <el-option v-for="e in CALENDAR_EFFECTS" :key="e.value" :label="e.label" :value="e.value">
              <div class="flex gap-8">
                <span>{{ e.label }}</span>
                <span class="text-3 text-12">{{ e.desc }}</span>
              </div>
            </el-option>
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.kind === 'month_end'" label="阈值放宽系数">
          <el-input-number v-model="form.threshold_factor" :min="0.1" :step="0.5" :precision="1" />
          <span class="form-hint" style="display: inline-block; margin-left: 8px">默认 5.0（波动阈值 = 平时 × 系数）</span>
        </el-form-item>
        <el-form-item v-if="form.effect === 'degrade'" label="降级到">
          <el-select v-model="form.severity_override" style="width: 160px" clearable placeholder="P3（默认）">
            <el-option v-for="s in ['P1', 'P2', 'P3']" :key="s" :label="s" :value="s" />
          </el-select>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="form.remark" type="textarea" :rows="2" maxlength="255" show-word-limit />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="formVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">保存</el-button>
      </template>
    </el-dialog>
  </el-dialog>
</template>

<script setup lang="ts">
import { Download, Plus, Refresh } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import {
  CALENDAR_EFFECTS,
  CALENDAR_KINDS,
  createCalendarEntry,
  deleteCalendarEntry,
  downloadHolidayTemplate,
  getYearStatus,
  kindLabel,
  listCalendarEntries,
  updateCalendarEntry,
  type CalendarEntry,
  type CalendarEntryPayload,
  type YearStatus,
} from '@/api/ops'
import EmptyState from '@/components/common/EmptyState.vue'

const props = defineProps<{ modelValue: boolean; year: number; canManage: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; changed: [number] }>()

const loading = ref(false)
const saving = ref(false)
const rows = ref<CalendarEntry[]>([])
const status = ref<YearStatus | null>(null)
const onlyIncomplete = ref(false)

const formVisible = ref(false)
const editing = ref<CalendarEntry | null>(null)
const formRef = ref<FormInstance>()

interface FormState {
  name: string
  kind: string
  range: [string, string] | null
  effect: string | null
  threshold_factor: number | null
  severity_override: string | null
  remark: string
}

const form = reactive<FormState>({
  name: '',
  kind: 'holiday',
  range: null,
  effect: null,
  threshold_factor: null,
  severity_override: null,
  remark: '',
})

const formRules: FormRules = {
  name: [{ required: true, message: '请填写名称', trigger: 'blur' }],
  kind: [{ required: true, message: '请选择类型', trigger: 'change' }],
  range: [
    {
      required: true,
      trigger: 'change',
      validator: (_r: unknown, v: unknown, cb: (e?: Error) => void) => {
        const r = v as string[] | null
        if (!r || r.length !== 2) cb(new Error('请选择起止日期'))
        else cb()
      },
    },
  ],
}

const filteredRows = computed(() => {
  if (!onlyIncomplete.value) return rows.value
  return rows.value
})

function kindTagType(kind: string) {
  if (kind === 'holiday') return 'danger'
  if (kind === 'workday') return 'warning'
  if (kind === 'maintenance') return 'primary'
  if (kind === 'month_end') return 'success'
  return 'info'
}

function effectLabel(effect?: string | null) {
  return CALENDAR_EFFECTS.find((e) => e.value === effect)?.label || effect || '按类型默认'
}

async function load() {
  loading.value = true
  try {
    const [listRes, statusRes] = await Promise.all([
      listCalendarEntries(props.year).catch(() => ({ items: [], total: 0 })),
      getYearStatus(props.year).catch(() => null),
    ])
    rows.value = listRes.items || []
    status.value = statusRes
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editing.value = null
  Object.assign(form, {
    name: '',
    kind: 'holiday',
    range: null,
    effect: null,
    threshold_factor: null,
    severity_override: null,
    remark: '',
  })
  formVisible.value = true
}

function openEdit(row: CalendarEntry) {
  editing.value = row
  Object.assign(form, {
    name: row.name,
    kind: row.kind,
    range: [row.start_date, row.end_date] as [string, string],
    effect: row.effect || null,
    threshold_factor: row.threshold_factor ?? null,
    severity_override: row.severity_override ?? null,
    remark: row.remark || '',
  })
  formVisible.value = true
}

async function submit() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  const range = form.range as [string, string]
  const payload: CalendarEntryPayload = {
    name: form.name.trim(),
    kind: form.kind,
    start_date: range[0],
    end_date: range[1],
    effect: form.kind === 'month_end' || form.effect ? form.effect : null,
    threshold_factor: form.kind === 'month_end' ? form.threshold_factor : null,
    severity_override: form.severity_override || null,
    remark: form.remark.trim() || null,
  }
  saving.value = true
  try {
    if (editing.value) await updateCalendarEntry(editing.value.id, payload)
    else await createCalendarEntry(payload)
    ElMessage.success(editing.value ? '已保存' : '已新增')
    formVisible.value = false
    await load()
    emit('changed', props.year)
  } catch {
    /* 拦截器已提示 */
  } finally {
    saving.value = false
  }
}

async function remove(row: CalendarEntry) {
  const ok = await ElMessageBox.confirm(
    `删除「${row.name}」（${row.start_date}${row.end_date !== row.start_date ? ` ~ ${row.end_date}` : ''}）？\n删除为软删（记录保留在审计日志中）。`,
    '删除日历条目',
    { type: 'warning' },
  ).catch(() => null)
  if (!ok) return
  await deleteCalendarEntry(row.id)
  ElMessage.success('已删除')
  await load()
  emit('changed', props.year)
}

async function downloadTemplate() {
  try {
    await downloadHolidayTemplate()
  } catch {
    /* 拦截器已提示 */
  }
}

watch(
  () => [props.modelValue, props.year],
  ([visible]) => {
    if (visible) load()
  },
  { immediate: true },
)

void filteredRows
</script>

<style scoped lang="scss">
.toolbar-inline {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  .spacer { flex: 1; }
}
.ml-8 { margin-left: 8px; }
</style>
