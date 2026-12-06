<template>
  <PageContainer title="巡检计划" :sub="`共 ${total} 个计划 · 支持 cron 周期巡检与手动触发`">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-button type="primary" :icon="Plus" v-has-perm="'inspect:plan'" @click="openEditor()">新建计划</el-button>
    </template>

    <div class="toolbar">
      <el-input v-model="query.keyword" placeholder="资源名 / 计划名" clearable style="width: 220px" :prefix-icon="Search" @keyup.enter="reload" />
      <el-input-number v-model="query.resource_id" placeholder="资源ID" :controls="false" style="width: 110px" @change="reload" />
      <el-select v-model="query.enabled" placeholder="启用状态" clearable style="width: 120px" @change="reload">
        <el-option label="启用" :value="true" />
        <el-option label="停用" :value="false" />
      </el-select>
      <el-select v-model="query.health" placeholder="健康度" clearable style="width: 130px" @change="reload">
        <el-option label="连续失败中" value="failing" />
        <el-option label="从未执行" value="never" />
      </el-select>
      <el-button :icon="Search" @click="reload">查询</el-button>
      <div class="spacer" />
      <el-radio-group v-model="view" size="default">
        <el-radio-button value="table">表格</el-radio-button>
        <el-radio-button value="group">按资源分组</el-radio-button>
      </el-radio-group>
    </div>

    <div class="card no-pad">
      <el-table v-if="view === 'table'" v-loading="loading" :data="rows" size="default" empty-text="暂无巡检计划">
        <el-table-column label="资源" min-width="220">
          <template #default="{ row }">
            <el-link type="primary" :underline="false" class="mono" @click="$router.push(`/resource/${row.resource_id}`)">
              {{ row.resource_name || row.object_name || `#${row.resource_id}` }}
            </el-link>
          </template>
        </el-table-column>
        <el-table-column label="计划" width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{ row.name || '-' }}</span>
            <div v-if="row.plan_type" class="text-3 text-12">{{ row.plan_type }}</div>
          </template>
        </el-table-column>
        <el-table-column label="执行周期" width="200">
          <template #default="{ row }">
            <span class="mono">{{ row.cron_expr }}</span>
            <div class="text-3 text-12">{{ cronText(row.cron_expr) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="下次执行" width="160">
          <template #default="{ row }"><span class="text-2">{{ fmtTimeSec(row.next_run_at) }}</span></template>
        </el-table-column>
        <el-table-column label="最近执行" width="150">
          <template #default="{ row }">
            <div class="flex gap-4">
              <span class="dot" :style="{ background: lastColor(row) }" />
              <RelativeTime :value="row.last_run_at" />
            </div>
            <div v-if="row.last_status" class="text-3 text-12">结果：{{ row.last_status === 'success' ? '成功' : '失败' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="连续失败" width="100" align="right">
          <template #default="{ row }">
            <span class="num" :class="{ 'text-danger bold': row.consecutive_fail }">{{ row.consecutive_fail ?? 0 }}</span>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="80" align="center">
          <template #default="{ row }">
            <el-switch
              :model-value="row.enabled"
              size="small"
              v-has-perm="'inspect:plan'"
              :loading="toggling.has(row.id)"
              :disabled="toggling.has(row.id)"
              @change="(v: boolean) => toggle(row, v)"
            />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <div class="row-actions">
              <el-link type="primary" :underline="false" v-has-perm="'inspect:run_now'" @click="runNow(row)">立即执行</el-link>
              <el-link :underline="false" v-has-perm="'inspect:plan'" @click="openEditor(row)">编辑</el-link>
              <el-link :underline="false" @click="$router.push(`/resource/jobs?plan_id=${row.id}`)">记录</el-link>
            </div>
          </template>
        </el-table-column>
      </el-table>

      <!-- 按资源分组视图 -->
      <div v-else v-loading="loading" class="group-view">
        <div v-for="g in grouped" :key="g.resource_id" class="group">
          <div class="group-head">
            <el-link type="primary" :underline="false" class="mono" @click="$router.push(`/resource/${g.resource_id}`)">
              {{ g.resource_name }}
            </el-link>
            <el-tag size="small" type="info" effect="plain">{{ g.items.length }} 个计划</el-tag>
            <el-tag v-if="g.fails" size="small" type="danger" effect="plain">失败中 {{ g.fails }}</el-tag>
          </div>
          <div class="group-body">
            <div v-for="p in g.items" :key="p.id" class="plan-chip">
              <span class="mono">{{ p.cron_expr }}</span>
              <span class="text-3 text-12">{{ cronText(p.cron_expr) }}</span>
              <span class="text-3 text-12">下次 {{ fmtTime(p.next_run_at) }}</span>
              <el-switch
                :model-value="p.enabled"
                size="small"
                :loading="toggling.has(p.id)"
                :disabled="toggling.has(p.id)"
                @change="(v: boolean) => toggle(p, v)"
              />
              <el-link type="primary" :underline="false" @click="runNow(p)">执行</el-link>
            </div>
          </div>
        </div>
        <EmptyState v-if="!grouped.length && !loading" description="暂无巡检计划" />
      </div>

      <div class="pager">
        <span class="pager-tip">共 {{ total }} 个</span>
        <el-pagination
          v-model:current-page="query.page"
          v-model:page-size="query.page_size"
          :total="total"
          :page-sizes="[20, 50, 100]"
          layout="sizes, prev, pager, next"
          background
          @current-change="load"
          @size-change="onSize"
        />
      </div>
    </div>

    <!-- 计划编辑抽屉 -->
    <el-drawer v-model="editorVisible" :title="editing ? '编辑巡检计划' : '新建巡检计划'" size="520px" :close-on-click-modal="false">
      <el-form ref="formRef" :model="form" :rules="rules" label-width="100px">
        <el-form-item label="资源" prop="resource_id">
          <el-select v-model="form.resource_id" filterable remote :remote-method="searchResources" placeholder="搜索资源表名" style="width: 100%">
            <el-option v-for="r in resourceOptions" :key="r.id" :label="r.label" :value="r.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="计划名称" prop="name"><el-input v-model="form.name" placeholder="如：每日凌晨巡检" /></el-form-item>
        <el-form-item label="执行频率">
          <el-radio-group v-model="freq" @change="applyFreq">
            <el-radio-button value="hour">按小时</el-radio-button>
            <el-radio-button value="day">按天</el-radio-button>
            <el-radio-button value="week">按周</el-radio-button>
            <el-radio-button value="cron">自定义</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="时间">
          <template v-if="freq === 'hour'">
            <span class="text-2">每</span>
            <el-input-number v-model="hourEvery" :min="1" :max="23" size="small" style="width: 100px; margin: 0 8px" @change="applyFreq" />
            <span class="text-2">小时整点</span>
          </template>
          <template v-else-if="freq === 'day'">
            <el-time-picker v-model="dayTime" format="HH:mm" value-format="HH:mm" style="width: 130px" @change="applyFreq" />
          </template>
          <template v-else-if="freq === 'week'">
            <el-select v-model="weekDay" style="width: 110px; margin-right: 8px" @change="applyFreq">
              <el-option v-for="(d, i) in ['周一', '周二', '周三', '周四', '周五', '周六', '周日']" :key="i" :label="d" :value="i + 1" />
            </el-select>
            <el-time-picker v-model="dayTime" format="HH:mm" value-format="HH:mm" style="width: 130px" @change="applyFreq" />
          </template>
        </el-form-item>
        <el-form-item label="Cron 表达式" prop="cron_expr">
          <el-input v-model="form.cron_expr" class="mono" placeholder="0 2 * * *" />
          <div class="form-hint">5 段：分 时 日 月 周　当前：{{ cronText(form.cron_expr) }}</div>
        </el-form-item>
        <el-form-item label="时区">
          <el-select v-model="form.timezone" style="width: 200px">
            <el-option label="Asia/Shanghai" value="Asia/Shanghai" />
            <el-option label="UTC" value="UTC" />
          </el-select>
        </el-form-item>
        <el-form-item label="错过补偿">
          <el-switch v-model="form.catch_up" />
          <span class="form-hint" style="margin-left: 8px">服务重启后补跑错过的执行</span>
        </el-form-item>
        <el-form-item label="启用"><el-switch v-model="form.enabled" /></el-form-item>
        <el-form-item label="备注"><el-input v-model="form.description" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editorVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-drawer>
  </PageContainer>
</template>

<script setup lang="ts">
import { Plus, Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import { post, put, safeGet } from '@/api/http'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import { useListQuery } from '@/utils/composables'
import { queryToForm } from '@/utils/common'
import { cronText, fmtTime, fmtTimeSec } from '@/utils/format'

const route = useRoute()
const view = ref<'table' | 'group'>('table')
/** 正在启停中的计划 id（禁用开关、防连点，失败时回滚） */
const toggling = ref<Set<number>>(new Set())

const { loading, rows, total, query, load, reload, onSize, failed } = useListQuery<any>({
  url: '/inspect/plans',
  immediate: false,
  pageSize: 20,
})

watch(
  () => route.query,
  (q) => {
    queryToForm({ ...q } as any, ['keyword', 'resource_id', 'plan_id'], query)
    reload()
  },
  { immediate: true, deep: true },
)

const grouped = computed(() => {
  const map = new Map<string, any>()
  for (const p of rows.value) {
    const key = String(p.resource_id)
    if (!map.has(key)) {
      map.set(key, { resource_id: p.resource_id, resource_name: p.resource_name || p.object_name || `#${p.resource_id}`, items: [], fails: 0 })
    }
    const g = map.get(key)
    g.items.push(p)
    if (p.consecutive_fail) g.fails += 1
  }
  return Array.from(map.values())
})
void failed

function lastColor(row: any) {
  if (row.last_status === 'success') return '#16a34a'
  if (row.last_status) return '#dc2626'
  return '#d1d5db'
}

async function toggle(row: any, v: boolean) {
  // `:model-value` 是单向绑定，失败时必须显式回滚，否则用户会以为已停用而实际没改
  const prev = row.enabled
  toggling.value.add(row.id)
  try {
    await put(`/inspect/plans/${row.id}`, { enabled: v })
    row.enabled = v
    // 分组视图里的对象是 computed 生成的副本，同步回原 rows，避免切换视图后状态不一致
    const origin = (rows.value as any[]).find((r) => r.id === row.id)
    if (origin) origin.enabled = v
    ElMessage.success(v ? '已启用' : '已停用')
  } catch {
    row.enabled = prev
  } finally {
    toggling.value.delete(row.id)
  }
}

async function runNow(row: any) {
  try {
    await ElMessageBox.confirm(`立即执行计划「${row.name || row.cron_expr}」？`, '立即执行', { type: 'info', confirmButtonText: '执行' }).catch(() => {
      throw new Error('cancel')
    })
    await post(`/inspect/plans/${row.id}/run`)
    ElMessage.success('已提交执行，稍后可在「采集记录」查看结果')
  } catch {
    /* 取消 / toast */
  }
}

// ---------- 编辑 ----------
const editorVisible = ref(false)
const editing = ref<any>(null)
const saving = ref(false)
const formRef = ref<FormInstance>()
const resourceOptions = ref<{ id: number; label: string }[]>([])
const freq = ref<'hour' | 'day' | 'week' | 'cron'>('day')
const hourEvery = ref(2)
const dayTime = ref('02:00')
const weekDay = ref(1)

const form = reactive<any>({
  resource_id: undefined,
  name: '每日巡检',
  cron_expr: '0 2 * * *',
  timezone: 'Asia/Shanghai',
  catch_up: true,
  enabled: true,
  description: '',
})
const rules: FormRules = {
  resource_id: [{ required: true, message: '请选择资源', trigger: 'change' }],
  name: [{ required: true, message: '请输入计划名称', trigger: 'blur' }],
  cron_expr: [
    { required: true, message: '请输入 cron 表达式', trigger: 'blur' },
    {
      validator: (_r, v: string, cb) => {
        const parts = String(v || '').trim().split(/\s+/)
        if (parts.length !== 5) cb(new Error('需为 5 段（分 时 日 月 周）'))
        else cb()
      },
      trigger: 'blur',
    },
  ],
}

function applyFreq() {
  const [hh] = (dayTime.value || '02:00').split(':').map(Number)
  const mm = Number((dayTime.value || '02:00').split(':')[1] || 0)
  if (freq.value === 'hour') form.cron_expr = hourEvery.value === 1 ? '0 * * * *' : `0 */${hourEvery.value} * * *`
  else if (freq.value === 'day') form.cron_expr = `${mm} ${hh} * * *`
  else if (freq.value === 'week') form.cron_expr = `${mm} ${hh} * * ${weekDay.value}`
}

async function searchResources(kw: string) {
  const res = await safeGet<any>('/resources', { keyword: kw, page: 1, page_size: 20 }, { items: [] })
  resourceOptions.value = ((res as any).items || []).map((r: any) => ({
    id: r.id,
    label: r.schema_name ? `${r.schema_name}.${r.object_name}` : r.object_name || `#${r.id}`,
  }))
}

function openEditor(row?: any) {
  editing.value = row || null
  if (row) {
    Object.assign(form, {
      resource_id: row.resource_id,
      name: row.name || '',
      cron_expr: row.cron_expr || '0 2 * * *',
      timezone: row.timezone || 'Asia/Shanghai',
      catch_up: row.catch_up !== false,
      enabled: row.enabled !== false,
      description: row.description || '',
    })
    if (row.resource_name) resourceOptions.value = [{ id: row.resource_id, label: row.resource_name }]
  } else {
    Object.assign(form, { resource_id: undefined, name: '每日巡检', cron_expr: '0 2 * * *', timezone: 'Asia/Shanghai', catch_up: true, enabled: true, description: '' })
    searchResources('')
  }
  editorVisible.value = true
}

async function save() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    if (editing.value) await put(`/inspect/plans/${editing.value.id}`, form)
    else await post('/inspect/plans', form)
    ElMessage.success('已保存')
    editorVisible.value = false
    load()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

onMounted(async () => {
  if (!route.query.keyword && !route.query.resource_id) load()
})

</script>

<style scoped lang="scss">
.no-pad { padding: 0; }
.group-view { padding: 12px 16px; display: flex; flex-direction: column; gap: 12px; }
.group-head { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.group-body { display: flex; flex-direction: column; gap: 6px; }
.plan-chip {
  display: flex; align-items: center; gap: 12px; padding: 8px 12px;
  background: #fafbfc; border: 1px solid var(--dsj-border-soft); border-radius: var(--dsj-radius);
}
</style>
