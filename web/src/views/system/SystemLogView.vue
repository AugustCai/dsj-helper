<template>
  <PageContainer title="系统日志" sub="按错误编号（trace_id）查后端运行异常与堆栈，用于排查线上报错">
    <!-- 主入口：trace_id。用户从错误提示里拿到的就是这串，粘贴即查 -->
    <div class="card trace-card">
      <div class="trace-row">
        <el-input
          ref="traceInput"
          v-model="q.trace_id"
          placeholder="粘贴错误编号（16 位），或直接粘贴整段错误提示"
          clearable
          class="trace-input"
          :prefix-icon="Search"
          @keyup.enter="queryByTrace"
          @clear="reload"
        />
        <el-button type="primary" :icon="Search" :loading="loading" @click="queryByTrace">查询</el-button>
        <el-button text :icon="RefreshLeft" @click="reset">重置</el-button>
        <div class="spacer" />
        <el-button :icon="Clock" @click="queryRecent(1)">最近 1 小时</el-button>
        <el-button :icon="Clock" @click="queryRecent(24)">最近 24 小时</el-button>
      </div>
      <div class="term-hint">
        「错误编号」就是用户报错时提示里的那串 16 位字符。整段粘进来也行，系统会自己从里面抽出来。
      </div>

      <!-- 后端自己写不进表时必须显式告诉运维，否则"日志页面是空的"会变成新的排查难题 -->
      <el-alert
        v-if="dbDisabledReason"
        class="mt-8"
        type="warning"
        :closable="false"
        show-icon
        title="当前进程未能写日志入库"
        :description="dbDisabledReason"
      />
    </div>

    <div class="card no-pad mt-12">
      <div class="toolbar pad">
        <el-select v-model="q.level" placeholder="级别" clearable style="width: 120px" @change="reload">
          <el-option v-for="l in levels" :key="l" :label="levelLabel(l)" :value="l" />
        </el-select>
        <el-select v-model="quickRange" placeholder="时间范围" clearable style="width: 140px" @change="onQuickRange">
          <el-option label="最近 15 分钟" :value="15" />
          <el-option label="最近 1 小时" :value="60" />
          <el-option label="最近 24 小时" :value="1440" />
          <el-option label="最近 7 天" :value="10080" />
        </el-select>
        <el-input v-model="q.keyword" placeholder="关键字（消息 / 堆栈 / 模块名）" clearable style="width: 240px" :prefix-icon="Search" @keyup.enter="reload" @clear="reload" />
        <el-input v-model="q.path" placeholder="请求路径，如 /tasks" clearable style="width: 180px" @keyup.enter="reload" @clear="reload" />
        <el-button :icon="Search" @click="reload">查询</el-button>
      </div>

      <el-table
        v-loading="loading"
        :data="rows"
        size="default"
        row-key="id"
        :empty-text="emptyText"
        @row-click="toggleExpand"
      >
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="expand-box">
              <div class="expand-meta">
                <span class="text-3">模块</span><span class="mono">{{ row.logger }}</span>
                <span v-if="row.status_code" class="text-3 ml-12">状态</span>
                <span v-if="row.status_code" class="mono">{{ row.status_code }}</span>
                <span v-if="row.duration_ms != null" class="text-3 ml-12">耗时</span>
                <span v-if="row.duration_ms != null" class="mono">{{ row.duration_ms }}ms</span>
                <span v-if="row.user_id" class="text-3 ml-12">用户</span>
                <span v-if="row.user_id" class="mono">#{{ row.user_id }}</span>
                <span v-if="row.trace_id" class="ml-12">
                  <CopyText :text="row.trace_id" label="复制错误编号" mono />
                  <el-link type="primary" :underline="false" class="ml-8" @click.stop="openTrace(row.trace_id)">
                    查看该请求全链路
                  </el-link>
                </span>
              </div>
              <h4 class="sub-title">消息</h4>
              <pre class="code-block">{{ row.message }}</pre>
              <template v-if="row.exc_text">
                <h4 class="sub-title">异常堆栈</h4>
                <pre class="code-block">{{ row.exc_text }}</pre>
              </template>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="时间" width="170">
          <template #default="{ row }">
            <div>{{ fmtTimeSec(row.created_at) }}</div>
            <div class="text-3 text-12">{{ fromNow(row.created_at) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="级别" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="levelType(row.level)" effect="plain">{{ levelLabel(row.level) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="模块" width="180" show-overflow-tooltip>
          <template #default="{ row }"><span class="mono text-12">{{ shortLogger(row.logger) }}</span></template>
        </el-table-column>
        <el-table-column label="错误编号" width="160">
          <template #default="{ row }">
            <el-link v-if="row.trace_id" type="primary" :underline="false" class="mono text-12" @click.stop="openTrace(row.trace_id)">
              {{ row.trace_id }}
            </el-link>
            <span v-else class="text-3 text-12">—（后台任务）</span>
          </template>
        </el-table-column>
        <el-table-column label="摘要" min-width="300" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{ firstLine(row.message) }}</span>
            <el-tag v-if="row.exc_text" size="small" type="danger" effect="plain" class="ml-8">含堆栈</el-tag>
            <span v-if="row.path" class="text-3 text-12 ml-8 mono">{{ row.method }} {{ row.path }}</span>
          </template>
        </el-table-column>
      </el-table>

      <div class="pager pad">
        <span class="pager-tip">共 {{ total }} 条（保留 {{ retentionDays }} 天）</span>
        <el-pagination
          v-model:current-page="q.page"
          v-model:page-size="q.page_size"
          :total="total"
          :page-sizes="[20, 50, 100]"
          layout="sizes, prev, pager, next, jumper"
          background
          @current-change="load"
          @size-change="reload"
        />
      </div>
    </div>

    <!-- 单次请求的全链路回放 -->
    <el-drawer v-model="traceVisible" :title="`错误编号 ${traceId} 的完整链路`" size="720px">
      <div v-if="traceItems.length" class="timeline">
        <div v-for="(it, i) in traceItems" :key="it.id" class="tl-item">
          <div class="tl-dot" :class="`lv-${(it.level || '').toLowerCase()}`" />
          <div class="tl-body">
            <div class="tl-head">
              <span class="mono text-12 text-3">{{ fmtTimeSec(it.created_at) }}</span>
              <el-tag size="small" :type="levelType(it.level)" effect="plain">{{ levelLabel(it.level) }}</el-tag>
              <span class="mono text-12">{{ shortLogger(it.logger) }}</span>
              <span v-if="it.status_code" class="mono text-12 text-3">{{ it.method }} {{ it.path }} → {{ it.status_code }}（{{ it.duration_ms }}ms）</span>
            </div>
            <div class="tl-msg">{{ firstLine(it.message) }}</div>
            <pre v-if="it.exc_text" class="code-block">{{ it.exc_text }}</pre>
          </div>
          <div v-if="i < traceItems.length - 1" class="tl-line" />
        </div>
      </div>
      <EmptyState v-else description="该错误编号下没有日志记录（可能是很早的记录，已超出保留期）" />
    </el-drawer>
  </PageContainer>
</template>

<script setup lang="ts">
import { Clock, RefreshLeft, Search } from '@element-plus/icons-vue'
import { nextTick, onMounted, ref } from 'vue'

import { get, safeGet } from '@/api/http'
import CopyText from '@/components/common/CopyText.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import { useListQuery } from '@/utils/composables'
import { fmtTimeSec, fromNow } from '@/utils/format'

const levels = ref<string[]>(['WARNING', 'ERROR', 'CRITICAL'])
const retentionDays = ref(7)
const dbDisabledReason = ref<string | null>(null)
const traceInput = ref<any>(null)
const quickRange = ref<number | null>(null)

const { loading, rows, total, query: q, load, reload } = useListQuery<any>({
  url: '/system/logs',
  immediate: false,
  pageSize: 20,
})

/** 查询条件里为空的值不要发出去（否则后端收到空串会当成精确匹配 NULL） */
function cleanQuery() {
  for (const k of ['trace_id', 'level', 'keyword', 'path', 'from', 'to']) {
    if (q[k] === '' || q[k] === null) delete q[k]
  }
}

function queryByTrace() {
  cleanQuery()
  // 前端先不做抽取，交给后端 `extract_trace_id()`（唯一实现处，避免两边规则不一致）
  reload()
}

function queryRecent(minutes: number) {
  const to = new Date()
  const from = new Date(to.getTime() - minutes * 60_000)
  q.from = from.toISOString()
  q.to = to.toISOString()
  quickRange.value = minutes
  q.trace_id = undefined
  reload()
}

function onQuickRange(minutes: number | null) {
  if (!minutes) {
    q.from = undefined
    q.to = undefined
    return reload()
  }
  queryRecent(minutes)
}

function reset() {
  for (const k of ['trace_id', 'level', 'keyword', 'path', 'from', 'to']) q[k] = undefined
  quickRange.value = null
  reload()
  nextTick(() => traceInput.value?.focus())
}

// ---------- 展示辅助 ----------
function levelLabel(l?: string) {
  const map: Record<string, string> = { DEBUG: '调试', INFO: '信息', WARNING: '警告', ERROR: '错误', CRITICAL: '严重' }
  return map[l || ''] || l || '-'
}
function levelType(l?: string) {
  if (l === 'CRITICAL') return 'danger'
  if (l === 'ERROR') return 'danger'
  if (l === 'WARNING') return 'warning'
  return 'info'
}
/** 模块名太长，只留最后两段：app.modules.task.flow -> task.flow */
function shortLogger(name?: string) {
  if (!name) return '-'
  const parts = name.split('.')
  return parts.length <= 2 ? name : parts.slice(-2).join('.')
}
function firstLine(text?: string) {
  if (!text) return ''
  const line = text.split('\n')[0]
  return line.length > 220 ? `${line.slice(0, 220)}…` : line
}

// 行点击展开（与审计日志一致的手感）
function toggleExpand(row: any, _col: any, ev: Event) {
  const el = (ev?.target as HTMLElement)?.closest('.el-table__expand-icon') as HTMLElement | null
  el?.click()
}

// ---------- 全链路 ----------
const traceVisible = ref(false)
const traceId = ref('')
const traceItems = ref<any[]>([])

async function openTrace(id: string) {
  traceId.value = id
  traceItems.value = []
  traceVisible.value = true
  const res = await get<any>(`/system/logs/trace/${id}`, undefined, true)
  traceItems.value = res?.items || []
}

const emptyText = () => (rows.value.length === 0 && !loading.value ? '没有匹配的日志。换个错误编号或放宽时间范围试试' : '')

onMounted(async () => {
  const meta = await safeGet<any>('/system/logs/meta', undefined, null)
  if (meta?.levels?.length) levels.value = meta.levels
  dbDisabledReason.value = meta?.db_handler_disabled_reason || null
  const pref = await safeGet<any>('/system/preferences', undefined, {})
  retentionDays.value = pref?.retain_log_days ?? 7
  load()
  nextTick(() => traceInput.value?.focus())
})
</script>

<style scoped lang="scss">
.no-pad { padding: 0; }
.pad { padding: 12px 16px; }
.mt-12 { margin-top: 12px; }
.mt-8 { margin-top: 8px; }
.ml-8 { margin-left: 8px; }
.ml-12 { margin-left: 12px; }
.spacer { flex: 1; }
.sub-title { font-size: 13px; font-weight: 600; margin: 12px 0 6px; }

.trace-card { padding: 14px 16px; }
.trace-row { display: flex; align-items: center; gap: 8px; }
.trace-input { max-width: 520px; }
.trace-input :deep(input) { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; letter-spacing: 0.5px; }
.term-hint { margin-top: 8px; font-size: 12px; color: var(--el-text-color-secondary); }

.expand-box { padding: 8px 40px 16px; }

:deep(.el-table__row) { cursor: pointer; }

/* 时间线 */
.timeline { padding-left: 8px; }
.tl-item { position: relative; padding: 0 0 16px 18px; }
.tl-dot {
  position: absolute; left: 0; top: 6px; width: 8px; height: 8px; border-radius: 50%;
  background: var(--el-color-info);
}
.tl-dot.lv-warning { background: var(--el-color-warning); }
.tl-dot.lv-error, .tl-dot.lv-critical { background: var(--el-color-danger); }
.tl-line {
  position: absolute; left: 3.5px; top: 16px; bottom: 0; width: 1px;
  background: var(--el-border-color-lighter);
}
.tl-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.tl-msg { margin-top: 4px; font-size: 13px; }
</style>
