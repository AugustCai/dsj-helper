<template>
  <el-dialog
    :model-value="modelValue"
    title="申请休假"
    width="580px"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <el-alert type="info" :closable="false" show-icon class="mb-12">
      跨天连休时<b>中间日期一律按整天</b>计算，只有首日与末日可以选上午/下午；如需某天只请半天且与前后不连续，请分开提交。
    </el-alert>

    <el-form ref="formRef" :model="form" label-width="96px" :rules="rules">
      <el-form-item label="申请人">
        <span class="bold">{{ auth.displayName || '我' }}</span>
        <span class="text-3 text-12" style="margin-left: 8px">只能为自己请假</span>
      </el-form-item>
      <el-form-item label="休假类型" prop="leave_type">
        <el-radio-group v-model="form.leave_type">
          <el-radio-button v-for="t in LEAVE_TYPES" :key="t.value" :value="t.value">{{ t.label }}</el-radio-button>
        </el-radio-group>
      </el-form-item>
      <el-form-item label="起止日期" prop="range">
        <el-date-picker
          v-model="form.range"
          type="daterange"
          value-format="YYYY-MM-DD"
          start-placeholder="开始日期"
          end-placeholder="结束日期"
          style="width: 100%"
          @change="onRangeChange"
        />
      </el-form-item>

      <!-- 单日：只显示一个时长选择器（三档） -->
      <el-form-item v-if="!isRange" label="时长" prop="single_period">
        <el-radio-group v-model="form.single_period">
          <el-radio-button v-for="p in LEAVE_PERIODS" :key="p.value" :value="p.value">{{ p.label }}</el-radio-button>
        </el-radio-group>
        <div class="form-hint">单日请假：上午 / 下午按半天计；整天按 1 天计。</div>
      </el-form-item>

      <!-- 跨天：只显示首日 / 末日两个选择器 -->
      <template v-else>
        <el-form-item label="首日时长" prop="start_period">
          <el-radio-group v-model="form.start_period">
            <el-radio-button v-for="p in LEAVE_PERIODS" :key="p.value" :value="p.value">{{ p.label }}</el-radio-button>
          </el-radio-group>
          <div class="form-hint">{{ form.range?.[0] || '首日' }} 的时长（下午起 = 上午仍在岗）</div>
        </el-form-item>
        <el-form-item label="末日时长" prop="end_period">
          <el-radio-group v-model="form.end_period">
            <el-radio-button v-for="p in LEAVE_PERIODS" :key="p.value" :value="p.value">{{ p.label }}</el-radio-button>
          </el-radio-group>
          <div class="form-hint">{{ form.range?.[1] || '末日' }} 的时长（上午 = 下午回来上班）</div>
        </el-form-item>
        <el-alert type="warning" :closable="false" show-icon class="mb-12" :title="middleHint" />
      </template>

      <el-form-item label="合计">
        <span class="bold text-14">{{ totalDays }} 天</span>
        <span class="text-3 text-12" style="margin-left: 8px">{{ spanText }}</span>
      </el-form-item>
      <el-form-item label="事由">
        <el-input v-model="form.reason" type="textarea" :rows="2" maxlength="500" show-word-limit placeholder="选填；病假建议填写" />
      </el-form-item>
      <el-form-item label="紧急联系人">
        <el-input v-model="form.emergency_contact" maxlength="64" placeholder="选填，如：张三 138xxxx" />
      </el-form-item>
    </el-form>

    <!-- 逐日预览：用和日历相同的粒度画斜纹 -->
    <div v-if="preview.length" class="preview">
      <div class="preview-title">逐日预览（与日历斜纹一致）</div>
      <div class="preview-days">
        <div v-for="p in preview" :key="p.date" class="pday" :class="{ boundary: p.is_boundary }">
          <span class="pd-date">{{ p.date.slice(5) }}</span>
          <span class="pd-period">{{ p.period_label }}</span>
        </div>
      </div>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submit">提交申请</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { createLeave, LEAVE_PERIODS, LEAVE_TYPES, type LeavePeriod } from '@/api/ops'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{ modelValue: boolean; defaultDate?: string }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; saved: [] }>()

const auth = useAuthStore()
const saving = ref(false)
const formRef = ref<FormInstance>()

interface FormState {
  leave_type: string
  range: [string, string] | null
  single_period: LeavePeriod
  start_period: LeavePeriod
  end_period: LeavePeriod
  reason: string
  emergency_contact: string
}

const form = reactive<FormState>({
  leave_type: 'annual',
  range: null,
  single_period: 'full',
  start_period: 'full',
  end_period: 'full',
  reason: '',
  emergency_contact: '',
})

const rules: FormRules = {
  leave_type: [{ required: true, message: '请选择休假类型', trigger: 'change' }],
  range: [
    {
      required: true,
      trigger: 'change',
      validator: (_r: unknown, v: unknown, cb: (e?: Error) => void) => {
        const r = v as string[] | null
        if (!r || r.length !== 2 || !r[0] || !r[1]) cb(new Error('请选择起止日期'))
        else cb()
      },
    },
  ],
}

/** 同一字段重名提示：range 为 null 时视为未选 */
const isRange = computed(() => {
  const r = form.range
  return !!r && !!r[0] && !!r[1] && r[0] !== r[1]
})

const startDate = computed(() => form.range?.[0] || '')
const endDate = computed(() => form.range?.[1] || '')

const middleHint = computed(() => {
  const r = form.range
  if (!r || !r[0] || !r[1]) return '中间日期按整天计算，如需部分天请假请分开提交。'
  const start = new Date(`${r[0]}T00:00:00`)
  const end = new Date(`${r[1]}T00:00:00`)
  const mid = Math.round((end.getTime() - start.getTime()) / 86400000) - 1
  if (mid <= 0) return '中间日期按整天计算，如需部分天请假请分开提交。'
  return `中间 ${mid} 天（${addDay(r[0], 1)} ~ ${addDay(r[1], -1)}）按整天计算，如需部分天请假请分开提交。`
})

function addDay(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00`)
  d.setDate(d.getDate() + n)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/** 逐日粒度：首日取 start_period、末日取 end_period、中间一律 full（与后端 lay_out_periods 同口径） */
const preview = computed(() => {
  const r = form.range
  if (!r || !r[0] || !r[1]) return []
  const out: { date: string; period: LeavePeriod; period_label: string; is_boundary: boolean }[] = []
  let cursor = r[0]
  let guard = 0
  while (cursor <= r[1] && guard < 400) {
    guard += 1
    let period: LeavePeriod
    if (r[0] === r[1]) period = form.single_period
    else if (cursor === r[0]) period = form.start_period
    else if (cursor === r[1]) period = form.end_period
    else period = 'full'
    out.push({
      date: cursor,
      period,
      period_label: LEAVE_PERIODS.find((p) => p.value === period)?.label || period,
      is_boundary: cursor === r[0] || cursor === r[1],
    })
    cursor = addDay(cursor, 1)
  }
  return out
})

/** 合计天数：半天 0.5、整天 1（中间日期一律整天） */
const totalDays = computed(() => preview.value.reduce((sum, p) => sum + (p.period === 'am' || p.period === 'pm' ? 0.5 : 1), 0))

const spanText = computed(() => {
  const r = form.range
  if (!r || !r[0] || !r[1]) return ''
  if (r[0] === r[1]) return `${r[0]} ${periodText(form.single_period)}`
  return `${r[0]} ${periodText(form.start_period)} ~ ${r[1]} ${periodText(form.end_period)}`
})

function periodText(p: LeavePeriod) {
  return LEAVE_PERIODS.find((x) => x.value === p)?.label || p
}

function onRangeChange(v: unknown) {
  const r = v as [string, string] | null
  // 从单日切到跨天时，把单日选择同步到首/末日，避免"选了上午却变成整天"
  if (r && r[0] && r[1] && r[0] !== r[1]) {
    form.start_period = form.single_period
    form.end_period = 'full'
  }
}

async function submit() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  const r = form.range as [string, string]
  const payload =
    r[0] === r[1]
      ? {
          leave_type: form.leave_type,
          start_date: r[0],
          start_period: form.single_period,
          end_date: r[0],
          end_period: form.single_period,
          reason: form.reason.trim() || null,
          emergency_contact: form.emergency_contact.trim() || null,
        }
      : {
          leave_type: form.leave_type,
          start_date: r[0],
          start_period: form.start_period,
          end_date: r[1],
          end_period: form.end_period,
          reason: form.reason.trim() || null,
          emergency_contact: form.emergency_contact.trim() || null,
        }
  saving.value = true
  try {
    const created = await createLeave(payload)
    // 组长请假免审直接生效（docs/17 §4.3），提示要区分，否则用户会一直等一个不会来的审核
    if (created?.status === 'approved') {
      ElMessage.success('已提交并生效（组长请假免审核），日历斜纹与通知路由即时更新')
    } else {
      ElMessage.success('已提交，等待组长审核')
    }
    emit('update:modelValue', false)
    emit('saved')
  } catch {
    /* 拦截器已提示（含 409 LEAVE_OVERLAP 重叠） */
  } finally {
    saving.value = false
  }
}

watch(
  () => props.modelValue,
  (v) => {
    if (!v) return
    const d = props.defaultDate
    form.range = d ? [d, d] : null
    form.single_period = 'full'
    form.start_period = 'full'
    form.end_period = 'full'
    form.reason = ''
    form.emergency_contact = ''
    void startDate.value
    void endDate.value
  },
)
</script>

<style scoped lang="scss">
.mb-12 { margin-bottom: 12px; }
.preview {
  border-top: 1px solid var(--dsj-border-soft);
  padding-top: 10px;
}
.preview-title { font-size: 12px; font-weight: 600; color: var(--dsj-text-2); margin-bottom: 6px; }
.preview-days {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: 120px;
  overflow: auto;
}
.pday {
  display: flex;
  flex-direction: column;
  align-items: center;
  min-width: 62px;
  padding: 3px 6px;
  border-radius: var(--dsj-radius-sm);
  border: 1px solid var(--dsj-border);
  background-image: repeating-linear-gradient(
    -45deg,
    rgba(47, 107, 255, 0.16) 0,
    rgba(47, 107, 255, 0.16) 2px,
    transparent 2px,
    transparent 7px
  );
  font-size: 11px;
  &.boundary { border-color: var(--dsj-primary); }
  .pd-date { color: var(--dsj-text-2); }
  .pd-period { font-weight: 600; color: var(--dsj-text-1); }
}
</style>
