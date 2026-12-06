<template>
  <el-dialog
    :model-value="modelValue"
    title="批量排班（整天值班）"
    width="640px"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <el-alert type="info" :closable="false" show-icon class="mb-12">
      值班是<b>一整天</b>，没有白班/夜班；同一天可以多人。冲突按请假粒度判定：<b>整天/下午休假标红</b>、
      <b>只请上午给黄点</b>（下午在岗，仍可值班）。
    </el-alert>

    <el-tabs v-model="mode" class="mb-8">
      <el-tab-pane label="批量填充（每 N 周交替）" name="fill">
        <el-form :model="fill" label-width="110px" class="mt-8">
          <el-form-item label="日期范围">
            <el-date-picker
              v-model="fill.range"
              type="daterange"
              value-format="YYYY-MM-DD"
              start-placeholder="开始日期"
              end-placeholder="结束日期"
              style="width: 100%"
            />
          </el-form-item>
          <el-form-item label="星期">
            <el-checkbox-group v-model="fill.weekdays">
              <el-checkbox v-for="(w, i) in WEEK_LABELS" :key="i" :value="i + 1">周{{ w }}</el-checkbox>
            </el-checkbox-group>
            <div class="form-hint">默认勾选周六、周日（docs/17 §5.1 优先排周末与节假日）。</div>
          </el-form-item>
          <el-form-item label="值班人（按序轮换）">
            <el-select v-model="fill.user_ids" multiple filterable clearable placeholder="选择值班人" style="width: 100%">
              <el-option v-for="u in users" :key="u.id" :label="u.label" :value="u.id" />
            </el-select>
            <div class="form-hint">列表顺序即轮换顺序；单选一人 = 期间都由他值班。</div>
          </el-form-item>
          <el-form-item label="每 N 周交替">
            <el-input-number v-model="fill.interval" :min="1" :max="52" />
            <span class="form-hint" style="display: inline-block; margin-left: 10px">
              1 = 每周都换下一个人；2 = 每两周交替（2 人时最常用）
            </span>
          </el-form-item>
          <el-form-item label="备注">
            <el-input v-model="fill.note" maxlength="255" placeholder="如：春节值班" />
          </el-form-item>
        </el-form>
      </el-tab-pane>

      <el-tab-pane label="指定日期（多选）" name="dates">
        <el-form :model="manual" label-width="110px" class="mt-8">
          <el-form-item label="值班日期">
            <el-date-picker
              v-model="manual.dates"
              type="dates"
              value-format="YYYY-MM-DD"
              placeholder="可多选（一次最多 400 天）"
              style="width: 100%"
            />
            <div class="form-hint">已选 {{ manual.dates?.length || 0 }} 天。</div>
          </el-form-item>
          <el-form-item label="值班人">
            <el-select v-model="manual.user_ids" multiple filterable clearable style="width: 100%">
              <el-option v-for="u in users" :key="u.id" :label="u.label" :value="u.id" />
            </el-select>
            <div class="form-hint">所选日期都会排上这些人。</div>
          </el-form-item>
          <el-form-item label="备注">
            <el-input v-model="manual.note" maxlength="255" />
          </el-form-item>
        </el-form>
      </el-tab-pane>
    </el-tabs>

    <!-- 冲突分级：warning 红 / hint 黄点 -->
    <div v-if="warnings.length" class="warn-box">
      <div class="warn-title">保存后产生的冲突提示（{{ warnings.length }}）</div>
      <div v-for="(w, i) in warnings" :key="`${w.date}-${w.user_id}-${i}`" class="warn-item">
        <span class="dot" :class="w.level === 'warning' ? 'dot-red' : 'dot-yellow'" />
        <span class="mono text-2">{{ w.date }}</span>
        <span :class="w.level === 'warning' ? 'text-danger' : 'text-warning'">{{ w.message }}</span>
      </div>
    </div>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submit">{{ mode === 'fill' ? '批量填充' : '批量排班' }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { reactive, ref, watch } from 'vue'

import {
  createDutyShifts,
  fillDutyShifts,
  type DutyWarning,
} from '@/api/ops'
import { fetchUserOptions, type UserOption } from '@/api/users'
import { WEEK_LABELS } from '@/views/ops/dateUtils'

const props = defineProps<{ modelValue: boolean; defaultDate?: string }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; saved: [] }>()

const mode = ref<'fill' | 'dates'>('fill')
const saving = ref(false)
const users = ref<{ id: number; label: string }[]>([])
const warnings = ref<DutyWarning[]>([])

const fill = reactive<{ range: [string, string] | null; weekdays: number[]; user_ids: number[]; interval: number; note: string }>({
  range: null,
  weekdays: [6, 7],
  user_ids: [],
  interval: 1,
  note: '',
})

const manual = reactive<{ dates: string[]; user_ids: number[]; note: string }>({
  dates: [],
  user_ids: [],
  note: '',
})

async function loadUsers() {
  const opts: UserOption[] = await fetchUserOptions()
  users.value = opts.map((u) => ({ id: u.id, label: u.org_name ? `${u.display_name}（${u.org_name}）` : u.display_name }))
}

function previewWarnings(list: DutyWarning[] | undefined) {
  warnings.value = (list || []).slice(0, 50)
}

async function submit() {
  saving.value = true
  try {
    if (mode.value === 'fill') {
      const r = fill.range
      if (!r || r.length !== 2) {
        ElMessage.warning('请选择日期范围')
        return
      }
      if (!fill.weekdays.length) {
        ElMessage.warning('请至少勾选一个星期')
        return
      }
      if (!fill.user_ids.length) {
        ElMessage.warning('请选择值班人')
        return
      }
      const res = await fillDutyShifts({
        from: r[0],
        to: r[1],
        weekdays: [...fill.weekdays].sort((a, b) => a - b),
        user_ids: fill.user_ids,
        interval: fill.interval,
        note: fill.note.trim() || null,
      })
      previewWarnings(res.warnings)
      ElMessage.success(`已排班 ${res.created} 条${res.skipped ? `，跳过已存在 ${res.skipped} 条` : ''}`)
    } else {
      if (!manual.dates?.length) {
        ElMessage.warning('请选择值班日期')
        return
      }
      if (!manual.user_ids.length) {
        ElMessage.warning('请选择值班人')
        return
      }
      const res = await createDutyShifts({
        dates: [...manual.dates].sort(),
        user_ids: manual.user_ids,
        note: manual.note.trim() || null,
      })
      previewWarnings(res.warnings)
      ElMessage.success(`已排班 ${res.created} 条`)
    }
    emit('saved')
  } catch {
    /* 拦截器已提示（含 409 DUTY_CONFLICT） */
  } finally {
    saving.value = false
  }
}

watch(
  () => props.modelValue,
  (v) => {
    if (!v) return
    warnings.value = []
    if (!users.value.length) loadUsers()
    if (props.defaultDate) {
      manual.dates = [props.defaultDate]
      const d = new Date(`${props.defaultDate}T00:00:00`)
      const first = new Date(d)
      first.setDate(first.getDate() - ((d.getDay() + 6) % 7))
      const last = new Date(first)
      last.setDate(last.getDate() + 6)
      const fmt = (x: Date) => `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, '0')}-${String(x.getDate()).padStart(2, '0')}`
      fill.range = [fmt(first), fmt(last)]
    }
  },
)
</script>

<style scoped lang="scss">
.warn-box {
  border: 1px solid var(--dsj-border);
  border-radius: var(--dsj-radius);
  padding: 10px 12px;
  background: #fffdf7;
  max-height: 170px;
  overflow: auto;
  .warn-title { font-weight: 600; font-size: 13px; margin-bottom: 6px; }
}
.warn-item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  line-height: 20px;
}
.dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
.dot-red { background: var(--dsj-danger); }
.dot-yellow { background: var(--dsj-warning); }
</style>
