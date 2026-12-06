<template>
  <el-form :model="model" label-width="150px" class="rule-editor" :disabled="readonly">
    <el-divider content-position="left">
      <span class="grp">未更新预警</span>
      <el-tag size="small" type="danger" effect="plain" class="grp-tag">NO_UPDATE</el-tag>
    </el-divider>
    <el-form-item label="启用">
      <div class="inline-row">
        <el-switch v-model="model.no_update.enabled" />
        <span class="form-hint inline">资源超过期望周期未更新时触发</span>
      </div>
    </el-form-item>
    <el-form-item label="期望更新间隔">
      <el-input-number v-model="model.no_update.expected_interval_minutes" :min="1" :step="30" />
      <span class="unit">分钟</span>
      <span class="text-3 text-12 unit-l">≈ {{ fmtMinutes(model.no_update.expected_interval_minutes) }}</span>
    </el-form-item>
    <el-form-item label="容忍倍数">
      <el-input-number v-model="model.no_update.tolerance_factor" :min="1" :step="0.1" :precision="1" />
      <span class="text-3 text-12 unit-l">超过 {{ Math.round(model.no_update.expected_interval_minutes * model.no_update.tolerance_factor) }} 分钟未更新即告警</span>
    </el-form-item>
    <el-form-item label="级别">
      <el-select v-model="model.no_update.severity" style="width: 200px">
        <el-option v-for="s in SEVERITY_OPTIONS" :key="s.value" :label="s.label" :value="s.value">
          <div class="opt-row">
            <span>{{ s.label }}</span>
            <span class="opt-help">{{ s.help }}</span>
          </div>
        </el-option>
      </el-select>
    </el-form-item>
    <el-form-item label="连续缺失次数">
      <el-input-number v-model="model.no_update.consecutive" :min="1" />
      <span class="form-hint unit-l">连续 N 次巡检都未检测到更新才告警（过滤抖动）</span>
    </el-form-item>

    <el-divider content-position="left">
      <span class="grp">数据波动预警（同比）</span>
      <el-tag size="small" type="warning" effect="plain" class="grp-tag">VOLUME_ABNORMAL</el-tag>
    </el-divider>
    <el-form-item label="启用">
      <div class="inline-row">
        <el-switch v-model="model.volume.enabled" />
        <span class="form-hint inline">当日增量相对基线同比骤降/激增时触发</span>
      </div>
    </el-form-item>
    <el-form-item label="对比口径">
      <el-select v-model="model.volume.baseline.compare_unit" style="width: 210px">
        <el-option label="日同比（昨日）" value="day" />
        <el-option label="周同比（上周同日）" value="week" />
        <el-option label="月同比（上月同日）" value="month" />
        <el-option label="滚动均值（近 N 天）" value="rolling" />
      </el-select>
    </el-form-item>
    <el-form-item label="冷启动学习">
      <el-input-number v-model="model.volume.baseline.learn_days" :min="0" :max="90" />
      <span class="text-3 text-12 unit-l">天（不足时降级为滚动均值）</span>
    </el-form-item>
    <el-form-item label="骤降阈值">
      <el-input-number v-model="model.volume.deviation_factor_low" :min="0" :max="1" :step="0.05" :precision="2" />
      <span class="text-3 text-12 unit-l">今日增量 ≤ 基线 × {{ model.volume.deviation_factor_low }} 判定骤降</span>
    </el-form-item>
    <el-form-item label="激增阈值">
      <el-input-number v-model="model.volume.deviation_factor_high" :min="1" :step="0.5" :precision="1" />
      <span class="text-3 text-12 unit-l">今日增量 ≥ 基线 × {{ model.volume.deviation_factor_high }} 判定激增</span>
    </el-form-item>
    <el-form-item label="绝对量保护">
      <el-input-number v-model="model.volume.min_abs_rows" :min="0" :step="1000" />
      <span class="text-3 text-12 unit-l">行（波动绝对量低于该值不告警，避免小表噪音）</span>
    </el-form-item>
    <el-form-item label="零增量连续天数">
      <el-input-number v-model="model.volume.zero_days" :min="1" />
      <span class="text-3 text-12 unit-l">连续 N 天增量为 0 告警（存量表）</span>
    </el-form-item>

    <el-divider content-position="left">
      <span class="grp">采集异常</span>
      <el-tag size="small" type="info" effect="plain" class="grp-tag">CHECK_FAILED</el-tag>
    </el-divider>
    <el-form-item label="启用">
      <el-switch v-model="model.check_failed.enabled" />
    </el-form-item>
    <el-form-item label="连续失败次数">
      <el-input-number v-model="model.check_failed.consecutive" :min="1" />
      <span class="form-hint unit-l">含连接/认证/超时/SQL 错误</span>
    </el-form-item>
    <el-form-item label="级别">
      <el-select v-model="model.check_failed.severity" style="width: 200px">
        <el-option v-for="s in SEVERITY_OPTIONS" :key="s.value" :label="s.label" :value="s.value">
          <div class="opt-row">
            <span>{{ s.label }}</span>
            <span class="opt-help">{{ s.help }}</span>
          </div>
        </el-option>
      </el-select>
    </el-form-item>

    <el-form-item v-if="!readonly">
      <el-button type="primary" :loading="saving" :disabled="!dirty" @click="save">保存规则</el-button>
      <el-button @click="resetModel">恢复已保存</el-button>
      <el-button :loading="simulating" @click="simulate">用历史数据模拟</el-button>
      <span v-if="dirty" class="text-warning text-12 unit-l">有未保存修改</span>
    </el-form-item>

    <div v-if="simResult || simLoading" class="sim-box">
      <div v-if="simLoading" class="flex gap-8 text-2"><el-icon class="is-loading"><Loading /></el-icon>正在用近 30 天数据模拟…</div>
      <template v-else>
        <el-alert
          :title="`近 ${sim.days || 30} 天模拟结果：命中 ${sim.hits ?? 0} 次`"
          :type="simResultType"
          :closable="false"
          show-icon
        />
        <el-table v-if="(sim.samples || []).length" :data="sim.samples" size="small" class="mt-8">
          <el-table-column label="日期" width="110" prop="date" />
          <el-table-column label="规则" width="110">
            <template #default="{ row }">{{ labelOf(ALERT_CATEGORIES, row.category) }}</template>
          </el-table-column>
          <el-table-column label="观测值" width="110" align="right">
            <template #default="{ row }"><span class="num">{{ fmtNumber(row.observed) }}</span></template>
          </el-table-column>
          <el-table-column label="基线 / 阈值" min-width="140">
            <template #default="{ row }"><span class="num">{{ row.baseline ?? '-' }} / {{ row.threshold ?? '-' }}</span></template>
          </el-table-column>
          <el-table-column label="说明" prop="reason" min-width="140" show-overflow-tooltip />
        </el-table>
        <el-alert v-if="sim.note" :title="sim.note" type="info" :closable="false" class="mt-8" />
      </template>
    </div>
  </el-form>
</template>

<script setup lang="ts">
import { Loading } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { post, put } from '@/api/http'
import { ALERT_CATEGORIES, SEVERITY_OPTIONS, labelOf } from '@/utils/constants'
import { fmtMinutes, fmtNumber } from '@/utils/format'

/**
 * 资源预警规则编辑器（docs/11 §3.4 预警规则 Tab）。
 * rules_spec 结构与后端 evaluator 保持一致；支持"用历史数据模拟"。
 */
const props = withDefaults(
  defineProps<{ resourceId: string | number; rule: any; readonly?: boolean }>(),
  { readonly: false },
)
const emit = defineEmits<{ saved: [] }>()

const defaults = () => ({
  no_update: { enabled: true, expected_interval_minutes: 1440, tolerance_factor: 1.5, severity: 'P2', consecutive: 2 },
  volume: {
    enabled: true,
    baseline: { method: 'yoy', compare_unit: 'day', learn_days: 7, fallback: 'rolling' },
    deviation_factor_low: 0.3,
    deviation_factor_high: 2.0,
    min_abs_rows: 1000,
    zero_days: 2,
  },
  check_failed: { enabled: true, consecutive: 2, severity: 'P2' },
})

function merge(base: any, override: any): any {
  const out = Array.isArray(base) ? [...base] : { ...base }
  for (const k of Object.keys(override || {})) {
    const v = override[k]
    if (v === undefined) continue
    out[k] = v && typeof v === 'object' && !Array.isArray(v) && base?.[k] && typeof base[k] === 'object' ? merge(base[k], v) : v
  }
  return out
}

function buildFromRule(rule: any) {
  return merge(defaults(), rule?.rules_spec || rule?.spec || {})
}

const model = reactive<any>(buildFromRule(props.rule))
const saved = ref<string>(JSON.stringify(model))
const dirty = computed(() => JSON.stringify(model) !== saved.value)

watch(
  () => props.rule,
  (r) => {
    if (!r) return
    Object.assign(model, buildFromRule(r))
    saved.value = JSON.stringify(model)
  },
)

const saving = ref(false)
const simulating = ref(false)
const simLoading = ref(false)
const simResult = ref('')
const sim = ref<any>({})
const simResultType = computed<'success' | 'warning' | 'error'>(() => {
  if (simResult.value === 'error') return 'error'
  return (sim.value.hits || 0) > 0 ? 'warning' : 'success'
})

function resetModel() {
  Object.assign(model, JSON.parse(saved.value))
}

async function save() {
  saving.value = true
  try {
    await put(`/alert-rules/resource/${props.resourceId}`, { rules_spec: JSON.parse(JSON.stringify(model)) })
    saved.value = JSON.stringify(model)
    ElMessage.success('规则已保存，将在下一次巡检生效')
    emit('saved')
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

async function simulate() {
  simulating.value = true
  simLoading.value = true
  simResult.value = ''
  try {
    const res = await post<any>(`/alert-rules/resource/${props.resourceId}/simulate`, {
      rules_spec: JSON.parse(JSON.stringify(model)),
      days: 30,
    })
    sim.value = {
      days: res?.days ?? 30,
      hits: res?.hits ?? res?.total ?? 0,
      samples: Array.isArray(res?.samples) ? res.samples.map((s: any) => (typeof s === 'string' ? { reason: s } : s)) : [],
      note: res?.note || (res?.hits > 0 ? '命中较多，可适当放宽阈值' : ''),
    }
    simResult.value = 'ok'
  } catch {
    simResult.value = 'error'
    sim.value = { hits: 0, samples: [], note: '模拟接口暂不可用' }
  } finally {
    simulating.value = false
    simLoading.value = false
  }
}
</script>

<style scoped lang="scss">
.rule-editor { max-width: 880px; }
.grp { font-size: 13px; font-weight: 600; color: var(--dsj-text-1); }
.grp-tag { margin-left: 8px; font-family: var(--dsj-font-mono); }
.inline-row { display: flex; align-items: center; gap: 10px; }
.form-hint.inline { margin-top: 0; }
.unit { margin-left: 8px; color: var(--dsj-text-2); }
.unit-l { margin-left: 10px; white-space: normal; line-height: 20px; }
.sim-box { margin-top: 8px; padding-left: 150px; }
:deep(.el-form-item__label) { white-space: nowrap; }
:deep(.el-divider__text) { background: #fff; }
@media (max-width: 1100px) { .sim-box { padding-left: 0; } }
</style>
