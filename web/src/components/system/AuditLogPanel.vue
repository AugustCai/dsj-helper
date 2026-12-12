<!--
  审计日志面板（从 AuditView.vue 抽出，docs/25 合并页用）。

  **只拆外壳，逻辑零改动**：PageContainer 由合并页 LogsView 提供，
  这里只负责筛选栏 + 表格 + 详情抽屉，避免"两个页面各写一套审计查询"。
-->
<template>
  <div class="audit-log-panel">
    <div class="toolbar">
      <el-select v-model="q.actor_id" placeholder="操作人" clearable filterable style="width: 140px" @change="reload">
        <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
      </el-select>
      <el-select v-model="q.action" placeholder="动作" clearable filterable style="width: 130px" @change="reload">
        <el-option v-for="a in AUDIT_ACTIONS" :key="a" :label="actionLabel(a)" :value="a" />
      </el-select>
      <el-select v-model="q.object_type" placeholder="对象类型" clearable style="width: 130px" @change="reload">
        <el-option v-for="o in objectTypes" :key="o.value" :label="o.label" :value="o.value" />
      </el-select>
      <el-input v-model="q.object_id" placeholder="对象 ID" clearable style="width: 100px" @keyup.enter="reload" />
      <el-input v-model="q.keyword" placeholder="单号 / 对象名 / 描述" clearable style="width: 190px" :prefix-icon="Search" @keyup.enter="reload" @clear="reload" />
      <el-date-picker
        v-model="range"
        type="datetimerange"
        start-placeholder="开始时间"
        end-placeholder="结束时间"
        value-format="YYYY-MM-DDTHH:mm:ss[Z]"
        style="width: 330px"
        @change="onRange"
      />
      <el-button :icon="Search" @click="reload">查询</el-button>
      <el-button text :icon="RefreshLeft" @click="reset">重置</el-button>
      <div class="spacer" />
      <el-button :icon="Download" :loading="exporting" @click="exportCsv">导出当前页</el-button>
    </div>

    <div class="card no-pad">
      <el-table
        v-loading="loading"
        :data="rows"
        size="default"
        row-key="id"
        empty-text="没有符合条件的审计记录"
        @row-click="openDetail"
      >
        <el-table-column label="时间" width="170">
          <template #default="{ row }">
            <div>{{ fmtTimeSec(row.created_at) }}</div>
            <div class="text-3 text-12">{{ fromNow(row.created_at) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="操作人" width="140">
          <template #default="{ row }">
            <div class="flex gap-4">
              <UserAvatar :name="row.user_name || row.actor_name" :size="20" />
              <span class="ellipsis">{{ row.user_name || row.actor_name || '-' }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="动作" width="120">
          <template #default="{ row }">
            <el-tag size="small" :type="actionType(row.action)" effect="plain">{{ actionLabel(row.action) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="对象" width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="text-2">{{ objectLabel(row.object_type) }}</span>
            <span v-if="row.object_id" class="text-3"> #{{ row.object_id }}</span>
            <div v-if="row.object_name" class="text-3 text-12 mono ellipsis">{{ row.object_name }}</div>
          </template>
        </el-table-column>
        <el-table-column label="描述" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{ row.summary || row.description || shortJson(row.after) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="IP" width="130">
          <template #default="{ row }"><span class="mono text-3 text-12">{{ row.ip || '-' }}</span></template>
        </el-table-column>
        <el-table-column label="结果" width="80">
          <template #default="{ row }">
            <el-tag size="small" :type="row.success === false || row.status === 'failed' ? 'danger' : 'success'" effect="plain">
              {{ row.success === false || row.status === 'failed' ? '失败' : '成功' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="80" fixed="right">
          <template #default="{ row }">
            <el-link type="primary" :underline="false" @click.stop="openDetail(row)">详情</el-link>
          </template>
        </el-table-column>
      </el-table>
      <div class="pager">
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

    <!-- 详情抽屉 -->
    <el-drawer v-model="detailVisible" title="审计详情" size="640px">
      <template v-if="detail">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="时间">{{ fmtTimeSec(detail.created_at) }}</el-descriptions-item>
          <el-descriptions-item label="操作人">{{ detail.user_name || detail.actor_name || '-' }}</el-descriptions-item>
          <el-descriptions-item label="动作">{{ actionLabel(detail.action) }}</el-descriptions-item>
          <el-descriptions-item label="对象">{{ objectLabel(detail.object_type) }} {{ detail.object_id ? `#${detail.object_id}` : '' }}</el-descriptions-item>
          <el-descriptions-item label="IP">{{ detail.ip || '-' }}</el-descriptions-item>
          <el-descriptions-item label="trace_id">
            <CopyText v-if="detail.trace_id" :text="detail.trace_id" mono />
            <span v-else>-</span>
          </el-descriptions-item>
          <el-descriptions-item label="描述" :span="2">{{ detail.summary || detail.description || '-' }}</el-descriptions-item>
          <el-descriptions-item v-if="detail.user_agent" label="User-Agent" :span="2">
            <span class="text-3 text-12">{{ detail.user_agent }}</span>
          </el-descriptions-item>
        </el-descriptions>

        <template v-if="changedFields.length">
          <h4 class="sub-title mt-16">变更字段（{{ changedFields.length }} 项）</h4>
          <el-table :data="changedFields" size="small" border>
            <el-table-column label="字段" width="150" prop="field">
              <template #default="{ row }"><span class="mono">{{ row.field }}</span></template>
            </el-table-column>
            <el-table-column label="变更前" min-width="160">
              <template #default="{ row }"><span class="text-3">{{ shortJson(row.before) }}</span></template>
            </el-table-column>
            <el-table-column label="变更后" min-width="160">
              <template #default="{ row }"><span class="text-success">{{ shortJson(row.after) }}</span></template>
            </el-table-column>
          </el-table>
        </template>

        <h4 class="sub-title mt-16">原始 JSON</h4>
        <el-tabs v-model="jsonTab" class="json-tabs">
          <el-tab-pane label="变更前 before" name="before">
            <pre class="code-block">{{ prettyJson(detail.before) }}</pre>
          </el-tab-pane>
          <el-tab-pane label="变更后 after" name="after">
            <pre class="code-block">{{ prettyJson(detail.after) }}</pre>
          </el-tab-pane>
          <el-tab-pane v-if="detail.detail" label="附加 detail" name="detail">
            <pre class="code-block">{{ prettyJson(detail.detail) }}</pre>
          </el-tab-pane>
        </el-tabs>
      </template>
      <EmptyState v-else description="加载中…" />
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { Download, RefreshLeft, Search } from '@element-plus/icons-vue'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'

import { safeGet } from '@/api/http'
import { fetchUserOptions } from '@/api/users'
import CopyText from '@/components/common/CopyText.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useListQuery } from '@/utils/composables'
import { downloadText, queryToForm, toCsv } from '@/utils/common'
import { AUDIT_ACTIONS } from '@/utils/constants'
import { fmtTimeSec, fromNow, prettyJson, shortJson } from '@/utils/format'

const route = useRoute()
const range = ref<string[] | null>(null)
const users = ref<any[]>([])
const exporting = ref(false)
const retentionDays = ref(180)

const objectTypes = [
  { value: 'resource', label: '数据资源' },
  { value: 'datasource', label: '数据源' },
  { value: 'inspect_plan', label: '巡检计划' },
  { value: 'alert', label: '预警' },
  { value: 'alert_rule', label: '预警规则' },
  { value: 'task', label: '任务' },
  { value: 'user', label: '用户' },
  { value: 'role', label: '角色' },
  { value: 'org', label: '组织' },
  { value: 'category', label: '分类' },
  { value: 'tag', label: '标签' },
  { value: 'app_link', label: '应用导航' },
  { value: 'system_config', label: '系统配置' },
]

const { loading, rows, total, query: q, load, reload } = useListQuery<any>({
  url: '/audit-logs',
  immediate: false,
  pageSize: 20,
})

const ACTION_MAP: Record<string, string> = {
  create: '创建',
  update: '修改',
  delete: '删除',
  login: '登录',
  logout: '登出',
  export: '导出',
  import: '导入',
  check_now: '立即巡检',
  ack: '认领预警',
  resolve: '关闭预警',
  silence: '静默预警',
  to_task: '转任务',
  handover: '交接',
  reset_password: '重置密码',
  save_config: '保存配置',
  test: '连通测试',
}

function actionLabel(a?: string) {
  return ACTION_MAP[a || ''] || a || '-'
}

function actionType(a?: string) {
  if (!a) return 'info'
  if (['delete', 'reset_password'].includes(a)) return 'danger'
  if (['create', 'import'].includes(a)) return 'success'
  if (['update', 'save_config', 'handover'].includes(a)) return 'primary'
  if (['login', 'logout'].includes(a)) return 'info'
  return 'warning'
}

function objectLabel(t?: string) {
  return objectTypes.find((o) => o.value === t)?.label || t || '-'
}

function onRange(v: string[] | null) {
  q.start_at = v?.[0]
  q.end_at = v?.[1]
  reload()
}

function reset() {
  for (const k of ['actor_id', 'action', 'object_type', 'object_id', 'keyword', 'start_at', 'end_at']) q[k] = undefined
  range.value = null
  reload()
}

// ---------- 详情 ----------
const detailVisible = ref(false)
const detail = ref<any>(null)
const jsonTab = ref('before')

const changedFields = computed(() => {
  const before = detail.value?.before
  const after = detail.value?.after
  if (!before || !after || typeof before !== 'object' || typeof after !== 'object') return []
  const keys = new Set([...Object.keys(before), ...Object.keys(after)])
  const list: { field: string; before: unknown; after: unknown }[] = []
  for (const k of keys) {
    const b = JSON.stringify(before[k])
    const a = JSON.stringify(after[k])
    if (b !== a) list.push({ field: k, before: before[k], after: after[k] })
  }
  return list
})

async function openDetail(row: any) {
  detail.value = row
  detailVisible.value = true
  jsonTab.value = 'before'
  // 列表可能不带 before/after，尝试拉详情
  if (!row.before && !row.after) {
    const full = await safeGet<any>(`/audit-logs/${row.id}`, undefined, null)
    if (full) detail.value = { ...row, ...full }
  }
}

// ---------- 导出 ----------
function exportCsv() {
  exporting.value = true
  try {
    const cols = [
      { key: 'created_at', label: '时间' },
      { key: 'user_name', label: '操作人' },
      { key: 'action', label: '动作' },
      { key: 'object_type', label: '对象类型' },
      { key: 'object_id', label: '对象ID' },
      { key: 'object_name', label: '对象名' },
      { key: 'summary', label: '描述' },
      { key: 'ip', label: 'IP' },
    ]
    const data = rows.value.map((r) => ({ ...r, action: actionLabel(r.action), object_type: objectLabel(r.object_type), user_name: r.user_name || r.actor_name }))
    downloadText(`审计日志_${new Date().toISOString().slice(0, 10)}.csv`, toCsv(data, cols))
  } finally {
    exporting.value = false
  }
}

onMounted(async () => {
  queryToForm({ ...route.query } as any, ['actor_id', 'action', 'object_type', 'object_id', 'keyword', 'start_at', 'end_at'], q)
  if (q.start_at && q.end_at) range.value = [q.start_at, q.end_at]
  users.value = await fetchUserOptions()
  const pref = await safeGet<any>('/system/preferences', undefined, {})
  retentionDays.value = pref?.audit_retention_days ?? pref?.data_retention_days ?? 180
  load()
})

</script>

<style scoped lang="scss">
.no-pad { padding: 0; }
.sub-title { font-size: 13px; font-weight: 600; margin: 0 0 8px; }
.json-tabs { margin-top: 4px; }
:deep(.el-table__row) { cursor: pointer; }
</style>
