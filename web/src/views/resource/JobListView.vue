<template>
  <PageContainer title="采集记录" sub="巡检执行历史：状态、耗时、错误类型">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-tooltip content="自动刷新（30s）" placement="bottom">
        <el-switch v-model="autoRefresh" :active-text="''" />
      </el-tooltip>
    </template>

    <!-- 执行质量概览 -->
    <div class="stat-row">
      <div v-for="s in stats" :key="s.label" class="stat-card" :class="`tone-${s.tone}`">
        <div class="k">{{ s.label }}</div>
        <div class="v num">{{ s.value }}</div>
        <div class="h">{{ s.hint }}</div>
      </div>
    </div>

    <div class="toolbar">
      <el-select v-model="query.status" placeholder="状态" clearable style="width: 120px" @change="reload">
        <el-option v-for="s in JOB_STATUS" :key="s.value" :label="s.label" :value="s.value" />
      </el-select>
      <el-select v-model="query.error_type" placeholder="错误类型" clearable style="width: 130px" @change="reload">
        <el-option v-for="s in JOB_ERROR_TYPES" :key="s.value" :label="s.label" :value="s.value" />
      </el-select>
      <el-input v-model="query.resource_id" placeholder="资源 ID" clearable style="width: 110px" @keyup.enter="reload" />
      <el-input v-model="query.plan_id" placeholder="计划 ID" clearable style="width: 110px" @keyup.enter="reload" />
      <el-date-picker
        v-model="dateRange"
        type="datetimerange"
        start-placeholder="开始时间"
        end-placeholder="结束时间"
        value-format="YYYY-MM-DDTHH:mm:ss[Z]"
        style="width: 340px"
        @change="onDateChange"
      />
      <el-button :icon="Search" @click="reload">查询</el-button>
      <div class="spacer" />
      <el-link type="primary" :underline="false" @click="$router.push('/resource/plans')">巡检计划 →</el-link>
    </div>

    <div class="card no-pad">
      <el-table v-loading="loading" :data="rows" size="default" :row-class-name="rowClass" empty-text="暂无采集记录">
        <el-table-column label="时间" width="170">
          <template #default="{ row }">
            <div>{{ fmtTimeSec(row.due_at || row.created_at) }}</div>
            <div class="text-3 text-12">{{ row.started_at ? `开始 ${fmtTime(row.started_at, 'HH:mm:ss')}` : '' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="资源" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <el-link v-if="row.resource_id" type="primary" :underline="false" class="mono" @click="$router.push(`/resource/${row.resource_id}`)">
              {{ row.resource_name || row.object_name || `#${row.resource_id}` }}
            </el-link>
            <span v-else class="text-3">-</span>
          </template>
        </el-table-column>
        <el-table-column label="触发方式" width="100">
          <template #default="{ row }">
            <el-tag size="small" effect="plain" :type="row.trigger === 'manual' ? 'warning' : 'info'">
              {{ row.trigger === 'manual' ? '手动' : '定时' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="typeOf(JOB_STATUS, row.status)">{{ labelOf(JOB_STATUS, row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="耗时" width="100" align="right">
          <template #default="{ row }">
            <span class="num" :class="{ 'text-warning': row.duration_ms > 5000 }">{{ fmtDuration(row.duration_ms) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="结果变化" width="120">
          <template #default="{ row }">
            <el-tag v-if="row.changed" size="small" type="success" effect="plain">有更新</el-tag>
            <span v-else-if="row.status === 'success'" class="text-3 text-12">无变化</span>
            <span v-else class="text-3">-</span>
          </template>
        </el-table-column>
        <el-table-column label="错误" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <template v-if="row.error_type || row.error_msg">
              <el-tag v-if="row.error_type" size="small" type="danger" effect="plain" class="mr-4">{{ labelOf(JOB_ERROR_TYPES, row.error_type) }}</el-tag>
              <span class="text-danger text-12">{{ row.error_msg }}</span>
            </template>
            <span v-else class="text-3">-</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-link v-if="row.resource_id" :underline="false" @click="$router.push(`/resource/${row.resource_id}?tab=timeline`)">轨迹</el-link>
          </template>
        </el-table-column>
      </el-table>
      <div class="pager">
        <span class="pager-tip">共 {{ total }} 条</span>
        <el-pagination
          v-model:current-page="query.page"
          v-model:page-size="query.page_size"
          :total="total"
          :page-sizes="[20, 50, 100]"
          layout="sizes, prev, pager, next, jumper"
          background
          @current-change="load"
          @size-change="onSize"
        />
      </div>
    </div>
  </PageContainer>
</template>

<script setup lang="ts">
import { Refresh, Search } from '@element-plus/icons-vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import { safeGet } from '@/api/http'
import PageContainer from '@/components/common/PageContainer.vue'
import { useListQuery } from '@/utils/composables'
import { queryToForm } from '@/utils/common'
import { JOB_ERROR_TYPES, JOB_STATUS, labelOf, typeOf } from '@/utils/constants'
import { fmtDuration, fmtTime, fmtTimeSec } from '@/utils/format'

const route = useRoute()
const autoRefresh = ref(false)
const dateRange = ref<string[] | null>(null)
const overview = ref<any>(null)

const { loading, rows, total, query, load, reload, onSize } = useListQuery<any>({
  url: '/inspect/jobs',
  immediate: false,
  pageSize: 20,
})

const stats = computed(() => {
  const o = overview.value || {}
  const failed = o.failed ?? rows.value.filter((r) => r.status === 'failed').length
  const success = o.success ?? rows.value.filter((r) => r.status === 'success').length
  return [
    { label: '今日执行', value: o.total ?? total.value, hint: '含定时与手动触发', tone: 'default' },
    { label: '成功率', value: o.success_rate != null ? `${((o.success_rate <= 1 ? o.success_rate * 100 : o.success_rate) as number).toFixed(1)}%` : '-', hint: `成功 ${success} · 失败 ${failed}`, tone: 'success' },
    { label: 'P95 耗时', value: o.p95_duration_ms != null ? `${Math.round(o.p95_duration_ms)} ms` : '-', hint: '超 5s 需关注', tone: 'primary' },
    { label: '失败分类 Top', value: o.top_error ? labelOf(JOB_ERROR_TYPES, o.top_error) : '-', hint: o.top_error_count != null ? `${o.top_error_count} 次` : '暂无失败', tone: 'danger' },
  ]
})

watch(autoRefresh, (v) => {
  if (v) timer = window.setInterval(() => load(), 30000)
  else if (timer) window.clearInterval(timer)
})

let timer: number | undefined

function onDateChange(v: string[] | null) {
  query.start_at = v?.[0]
  query.end_at = v?.[1]
  reload()
}

function rowClass({ row }: any) {
  if (row.status === 'failed') return 'row-failed'
  return ''
}

async function loadOverview() {
  overview.value = await safeGet<any>('/inspect/overview', { days: 1 }, {})
}

onMounted(() => {
  const keys = ['status', 'error_type', 'resource_id', 'plan_id', 'start_at', 'end_at']
  queryToForm({ ...route.query } as any, keys, query)
  if (query.start_at && query.end_at) dateRange.value = [query.start_at, query.end_at]
  load()
  loadOverview()
})

onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
})
</script>

<style scoped lang="scss">
.no-pad { padding: 0; }
.stat-row { display: flex; gap: 16px; margin-bottom: 12px; }
.stat-card {
  flex: 1; background: var(--dsj-surface); border-radius: var(--dsj-radius); box-shadow: var(--dsj-shadow);
  padding: 12px 16px; border-left: 3px solid var(--dsj-border);
  .k { font-size: 12px; color: var(--dsj-text-3); }
  .v { font-size: 24px; font-weight: 600; margin-top: 2px; }
  .h { font-size: 12px; color: var(--dsj-text-3); }
  &.tone-success { border-left-color: var(--dsj-success); .v { color: var(--dsj-success); } }
  &.tone-primary { border-left-color: var(--dsj-primary); .v { color: var(--dsj-primary); } }
  &.tone-danger { border-left-color: var(--dsj-danger); .v { color: var(--dsj-danger); } }
}
:deep(.row-failed) { background: #fffafa; }
@media (max-width: 1200px) { .stat-row { flex-wrap: wrap; } .stat-card { min-width: 45%; } }
</style>
