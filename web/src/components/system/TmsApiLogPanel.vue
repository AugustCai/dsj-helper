<template>
  <!-- 系统日志 → 三方接口日志（docs/34 §10.6）：每次调用 TMS 接口的记录（脱敏） -->
  <div class="tms-api-log">
    <div class="toolbar">
      <el-input
        v-model="filters.keyword"
        placeholder="URL / traceId / 错误信息 / 请求响应内容"
        clearable
        style="width: 260px"
        @keyup.enter="reload"
      />
      <el-select v-model="filters.endpoint" placeholder="接口" clearable style="width: 130px" @change="reload">
        <el-option label="查询 query" value="query" />
        <el-option label="新建/更新 save" value="save" />
        <el-option label="进度汇报 progress" value="progress" />
      </el-select>
      <el-select v-model="filters.result" placeholder="结果" clearable style="width: 110px" @change="reload">
        <el-option label="成功" value="ok" />
        <el-option label="失败" value="fail" />
      </el-select>
      <el-select v-model="filters.http_status" placeholder="HTTP 状态码" clearable style="width: 130px" @change="reload">
        <el-option v-for="s in meta.httpStatuses" :key="s" :label="`HTTP ${s}`" :value="s" />
      </el-select>
      <el-select v-model="filters.biz_code" placeholder="业务码" clearable style="width: 140px" @change="reload">
        <el-option v-for="c in meta.bizCodes" :key="c" :label="c === 0 ? '0（成功）' : String(c)" :value="c" />
      </el-select>
      <el-date-picker
        v-model="filters.range"
        type="daterange"
        value-format="YYYY-MM-DD"
        range-separator="至"
        start-placeholder="开始日期"
        end-placeholder="结束日期"
        style="width: 250px"
        @change="reload"
      />
      <el-button :icon="Search" @click="reload">查询</el-button>
      <el-button @click="reset">重置</el-button>
      <span class="spacer" />
      <span class="term-hint">
        近 24 小时：共 {{ meta.recent24h.total }} 次 · 失败
        <b :class="{ 'text-danger': meta.recent24h.failed > 0 }">{{ meta.recent24h.failed }}</b> 次
      </span>
    </div>

    <el-table v-loading="loading" :data="items" size="small" class="mt-12" @row-click="openDetail">
      <el-table-column label="时间" width="170">
        <template #default="{ row }">{{ fmtTime(row.time) }}</template>
      </el-table-column>
      <el-table-column label="接口" width="90">
        <template #default="{ row }">{{ endpointLabel(row.endpoint) }}</template>
      </el-table-column>
      <el-table-column label="方法" prop="method" width="70" />
      <el-table-column label="HTTP" width="70">
        <template #default="{ row }">{{ row.httpStatus ?? '—' }}</template>
      </el-table-column>
      <el-table-column label="业务码" width="80">
        <template #default="{ row }">{{ row.bizCode ?? '—' }}</template>
      </el-table-column>
      <el-table-column label="结果" width="96">
        <template #default="{ row }">
          <el-tag size="small" :type="resultTag(row)" effect="plain">{{ resultLabel(row) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="耗时" width="80">
        <template #default="{ row }">{{ row.durationMs != null ? `${row.durationMs}ms` : '—' }}</template>
      </el-table-column>
      <el-table-column label="关联任务" width="140">
        <template #default="{ row }">
          <router-link v-if="row.taskId" :to="`/task/${row.taskId}`" class="link" @click.stop>
            {{ row.taskNo || `#${row.taskId}` }}
          </router-link>
          <span v-else class="text-3">—</span>
        </template>
      </el-table-column>
      <el-table-column label="traceId" width="200">
        <template #default="{ row }">
          <template v-if="row.traceId">
            <span class="mono">{{ row.traceId }}</span>
            <el-button text size="small" @click.stop="copyTraceId(row.traceId)">复制</el-button>
          </template>
          <span v-else class="text-3">—</span>
        </template>
      </el-table-column>
      <el-table-column label="错误摘要" min-width="200" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="row.errorMsg" class="text-danger">{{ row.errorMsg }}</span>
          <span v-else class="text-3">—</span>
        </template>
      </el-table-column>
    </el-table>

    <div class="pager">
      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :total="total"
        :page-sizes="[20, 50, 100]"
        layout="total, sizes, prev, pager, next"
        @current-change="load"
        @size-change="reload"
      />
    </div>

    <el-empty v-if="!loading && !items.length" description="暂无三方接口调用记录；可先在 系统设置 → 工作任务 点「测试连接」产生一条调用" :image-size="70" />

    <!-- 详情 -->
    <el-dialog v-model="detailVisible" title="三方接口调用详情" width="760px" top="6vh">
      <template v-if="detail">
        <div class="detail-head">
          <el-tag size="small" :type="resultTag(detail)" effect="plain">{{ resultLabel(detail) }}</el-tag>
          <span class="mono">{{ detail.method }} {{ detail.endpoint }}</span>
          <span class="term-hint">{{ fmtTime(detail.time) }} · {{ detail.durationMs ?? '-' }}ms · HTTP {{ detail.httpStatus ?? '无响应' }} / 业务码 {{ detail.bizCode ?? '—' }}</span>
        </div>
        <el-descriptions :column="2" size="small" border class="mt-12">
          <el-descriptions-item label="URL" :span="2">
            <span class="mono break">{{ detail.url }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="traceId">
            <span class="mono">{{ detail.traceId || '—' }}</span>
            <el-button v-if="detail.traceId" text size="small" @click="filterByTrace(detail.traceId)">按 traceId 筛关联调用</el-button>
          </el-descriptions-item>
          <el-descriptions-item label="触发方式">{{ triggerLabel(detail.trigger) }}</el-descriptions-item>
          <el-descriptions-item label="关联任务">
            <router-link v-if="detail.taskId" :to="`/task/${detail.taskId}`" class="link" @click="detailVisible = false">
              {{ detail.taskNo || `#${detail.taskId}` }}
            </router-link>
            <span v-else>—</span>
          </el-descriptions-item>
          <el-descriptions-item label="错误类型">{{ detail.errorKind || '—' }}</el-descriptions-item>
        </el-descriptions>
        <div class="body-block">
          <div class="body-title">请求体（脱敏，secret 已替换为 ***）</div>
          <pre class="code-block">{{ pretty(detail.requestBody) }}</pre>
        </div>
        <div class="body-block">
          <div class="body-title">响应体（截断）</div>
          <pre class="code-block">{{ pretty(detail.responseBody) }}</pre>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'
import { Search } from '@element-plus/icons-vue'
import { fmtTime } from '@/utils/format'
import { getTmsApiLog, getTmsApiLogs, getTmsApiMeta, type TmsApiLogRow } from '@/api/tms'

const filters = reactive<{
  keyword: string
  endpoint: string
  result: string
  http_status: number | undefined
  biz_code: number | undefined
  range: [string, string] | null
}>({
  keyword: '',
  endpoint: '',
  result: '',
  http_status: undefined,
  biz_code: undefined,
  range: null,
})

const items = ref<TmsApiLogRow[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(50)
const loading = ref(false)
const meta = reactive<{ endpoints: string[]; httpStatuses: number[]; bizCodes: number[]; recent24h: { total: number; failed: number } }>({
  endpoints: ['query', 'save', 'progress'],
  httpStatuses: [200, 201, 400, 401, 403, 404, 409, 500, 502, 503],
  bizCodes: [0, 40001, 40002, 40301, 40401, 40902],
  recent24h: { total: 0, failed: 0 },
})
const detailVisible = ref(false)
const detail = ref<TmsApiLogRow | null>(null)

function params(): Record<string, unknown> {
  const p: Record<string, unknown> = { page: page.value, page_size: pageSize.value }
  if (filters.keyword.trim()) p.keyword = filters.keyword.trim()
  if (filters.endpoint) p.endpoint = filters.endpoint
  if (filters.result) p.result = filters.result
  if (filters.http_status !== undefined) p.http_status = filters.http_status
  if (filters.biz_code !== undefined) p.biz_code = filters.biz_code
  if (filters.range && filters.range.length === 2) {
    p.from = filters.range[0]
    p.to = filters.range[1]
  }
  return p
}

async function load() {
  loading.value = true
  try {
    const res = await getTmsApiLogs(params())
    items.value = res.items
    total.value = res.total
  } catch {
    items.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

function reload() {
  page.value = 1
  void load()
}

function reset() {
  filters.keyword = ''
  filters.endpoint = ''
  filters.result = ''
  filters.http_status = undefined
  filters.biz_code = undefined
  filters.range = null
  reload()
}

async function loadMeta() {
  try {
    const m = await getTmsApiMeta()
    Object.assign(meta, m)
  } catch {
    /* 静默 */
  }
}

async function openDetail(row: TmsApiLogRow) {
  try {
    detail.value = await getTmsApiLog(row.id)
    detailVisible.value = true
  } catch {
    detail.value = row
    detailVisible.value = true
  }
}

function filterByTrace(traceId: string) {
  filters.keyword = traceId
  detailVisible.value = false
  reload()
}

async function copyTraceId(traceId: string) {
  try {
    await navigator.clipboard?.writeText(traceId)
    ElMessage.success('traceId 已复制')
  } catch {
    ElMessage.info(`traceId：${traceId}`)
  }
}

function endpointLabel(e: string): string {
  return ({ query: '查询', save: '新建/更新', progress: '进度汇报' } as Record<string, string>)[e] || e
}
function triggerLabel(t: string): string {
  return ({ manual: '手动操作', auto: '自动同步', hook: '本地动作联动', test: '测试连接' } as Record<string, string>)[t] || t
}
function resultTag(row: TmsApiLogRow): 'success' | 'danger' | 'warning' {
  if (row.ok) return 'success'
  if (row.errorKind === 'timeout' || row.errorKind === 'network') return 'warning'
  return 'danger'
}
function resultLabel(row: TmsApiLogRow): string {
  if (row.ok) return '成功'
  if (row.errorKind === 'timeout') return '超时'
  if (row.errorKind === 'network') return '网络异常'
  return '失败'
}
function pretty(text: string | null | undefined): string {
  const s = String(text || '').trim()
  if (!s) return '（空）'
  try {
    return JSON.stringify(JSON.parse(s), null, 2)
  } catch {
    return s
  }
}

onMounted(() => {
  void loadMeta()
  void load()
})
</script>

<style scoped>
.toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.spacer { flex: 1 1 auto; }
.mt-12 { margin-top: 12px; }
.term-hint { font-size: 12px; color: var(--el-text-color-secondary); }
.text-danger { color: var(--el-color-danger); }
.text-3 { color: var(--el-text-color-secondary); }
.link { color: var(--el-color-primary); text-decoration: none; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
.break { word-break: break-all; }
.pager { display: flex; justify-content: flex-end; margin-top: 12px; }
.detail-head { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.body-block { margin-top: 12px; }
.body-title { font-size: 12px; color: var(--el-text-color-secondary); margin-bottom: 4px; }
.code-block { margin: 0; padding: 10px; max-height: 220px; overflow: auto; font-size: 12px; line-height: 1.5; background: var(--el-fill-color-light); border-radius: 6px; white-space: pre-wrap; word-break: break-all; }
</style>
