<!--
  审计日志面板（从 AuditView.vue 抽出，docs/25 合并页用）。

  **只拆外壳，逻辑零改动**：PageContainer 由合并页 LogsView 提供，
  这里只负责筛选栏 + 表格 + 详情抽屉，避免"两个页面各写一套审计查询"。

  ⚠️ 字段口径必须与后端 `GET /audit-logs`（`app/modules/audit/router.py`）一致：
  入参 `user_id / action / target_type / target_id / keyword / from / to`，
  出参 `{id,user_id,username,ip,method,path,action,target_type,target_id,before,after,extra,result,created_at}`。
  历史上前端用的是 `actor_id / object_type / object_id / start_at / end_at` 与 `user_name / summary / success`，
  全部对不上 → 筛选无效、列全空；这里统一按真实接口改写。
-->
<template>
  <div class="audit-log-panel">
    <div class="toolbar">
      <el-select v-model="q.user_id" placeholder="操作人" clearable filterable style="width: 150px" @change="reload">
        <el-option
          v-for="u in users"
          :key="u.id"
          :label="u.display_name ? `${u.display_name}（${u.username || u.id}）` : u.username || `用户${u.id}`"
          :value="u.id"
        />
      </el-select>
      <el-select v-model="q.action" placeholder="动作" clearable filterable style="width: 150px" @change="reload">
        <el-option v-for="a in actionOptions" :key="a" :label="`${actionLabel(a)}（${a}）`" :value="a" />
      </el-select>
      <el-select v-model="q.target_type" placeholder="对象类型" clearable style="width: 130px" @change="reload">
        <el-option v-for="o in objectTypes" :key="o.value" :label="o.label" :value="o.value" />
      </el-select>
      <el-input v-model="q.target_id" placeholder="对象 ID" clearable style="width: 100px" @keyup.enter="reload" @clear="reload" />
      <el-input v-model="q.keyword" placeholder="动作 / 路径 / 用户名" clearable style="width: 180px" :prefix-icon="Search" @keyup.enter="reload" @clear="reload" />
      <el-date-picker
        v-model="range"
        type="datetimerange"
        start-placeholder="开始时间"
        end-placeholder="结束时间"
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
              <UserAvatar :name="row.username" :size="20" />
              <span class="ellipsis">{{ row.username || (row.user_id ? `#${row.user_id}` : '-') }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="动作" width="150">
          <template #default="{ row }">
            <el-tag size="small" :type="actionType(row.action)" effect="plain">{{ actionLabel(row.action) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="对象" width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="text-2">{{ objectLabel(row.target_type) }}</span>
            <span v-if="row.target_id" class="text-3"> #{{ row.target_id }}</span>
          </template>
        </el-table-column>
        <el-table-column label="描述" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">
            <span>{{ summaryOf(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="IP" width="130">
          <template #default="{ row }"><span class="mono text-3 text-12">{{ row.ip || '-' }}</span></template>
        </el-table-column>
        <el-table-column label="结果" width="80">
          <template #default="{ row }">
            <el-tag size="small" :type="row.result === 'failed' ? 'danger' : 'success'" effect="plain">
              {{ row.result === 'failed' ? '失败' : '成功' }}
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
          <el-descriptions-item label="操作人">{{ detail.username || detail.user_id || '-' }}</el-descriptions-item>
          <el-descriptions-item label="动作">{{ actionLabel(detail.action) }}（{{ detail.action }}）</el-descriptions-item>
          <el-descriptions-item label="对象">{{ objectLabel(detail.target_type) }} {{ detail.target_id ? `#${detail.target_id}` : '' }}</el-descriptions-item>
          <el-descriptions-item label="IP">{{ detail.ip || '-' }}</el-descriptions-item>
          <el-descriptions-item label="结果">
            <el-tag size="small" :type="detail.result === 'failed' ? 'danger' : 'success'" effect="plain">
              {{ detail.result === 'failed' ? '失败' : '成功' }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="请求" :span="2">
            <span class="mono text-3 text-12">{{ detail.method || '-' }} {{ detail.path || '-' }}</span>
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
          <el-tab-pane v-if="detail.extra" label="附加 extra" name="extra">
            <pre class="code-block">{{ prettyJson(detail.extra) }}</pre>
          </el-tab-pane>
        </el-tabs>
      </template>
      <EmptyState v-else description="加载中…" />
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { Download, RefreshLeft, Search } from '@element-plus/icons-vue'
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import { safeGet } from '@/api/http'
import { fetchUserOptions } from '@/api/users'
import EmptyState from '@/components/common/EmptyState.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useListQuery } from '@/utils/composables'
import { downloadText, toCsv } from '@/utils/common'
import { fmtTimeSec, fromNow, prettyJson, shortJson } from '@/utils/format'

const route = useRoute()
const range = ref<[Date, Date] | null>(null)
const users = ref<any[]>([])
const actions = ref<string[]>([])
const exporting = ref(false)
const retentionDays = ref(365)

const objectTypes = [
  { value: 'user', label: '用户' },
  { value: 'role', label: '角色' },
  { value: 'org', label: '组织' },
  { value: 'datasource', label: '数据源' },
  { value: 'task', label: '任务' },
  { value: 'project', label: '专项' },
  { value: 'project_document', label: '专项文档' },
  { value: 'resource', label: '数据资源' },
  { value: 'alert', label: '预警' },
  { value: 'report', label: '报告' },
  { value: 'report_template', label: '周报模板' },
  { value: 'report_schedule', label: '周报调度' },
  { value: 'backup', label: '备份' },
  { value: 'backup_schedule', label: '备份计划' },
  { value: 'system', label: '系统' },
  { value: 'system_config', label: '系统配置' },
  { value: 'sys_log', label: '运行日志' },
  { value: 'ledger_dynamic', label: '动态台账' },
  { value: 'ops_duty_shift', label: '值班' },
  { value: 'ops_leave_request', label: '请假' },
]

const { loading, rows, total, query: q, load, reload } = useListQuery<any>({
  url: '/audit-logs',
  immediate: false,
  pageSize: 20,
})

/** 动作码 → 中文（后端 action 是 `模块.动词` 形态，如 `task.create`；按动词兜底映射） */
const ACTION_MAP: Record<string, string> = {
  create: '创建',
  update: '修改',
  delete: '删除',
  login: '登录',
  logout: '登出',
  export: '导出',
  import: '导入',
  query: '查询',
  upload: '上传',
  download: '下载',
  read: '查看',
  view: '查看',
  change: '变更',
  change_category: '变更分类',
  category_change: '变更分类',
  confirm: '确认',
  submit: '提交',
  receive: '接收',
  assign: '派发',
  start: '开始处理',
  progress: '处理记录',
  suspend: '挂起',
  resume: '恢复',
  stop: '停止',
  reopen: '重新打开',
  cancel: '撤销',
  reject: '打回',
  regenerate: '重新生成',
  test: '连通测试',
  force_logout: '强制下线',
  reset_password: '重置密码',
  handover: '交接',
  permissions: '授权配置',
  sync: '同步',
  approve: '审批',
}

const actionOptions = computed(() => actions.value)

function actionLabel(a?: string) {
  if (!a) return '-'
  if (ACTION_MAP[a]) return ACTION_MAP[a]
  const suffix = a.includes('.') ? a.slice(a.lastIndexOf('.') + 1) : a
  return ACTION_MAP[suffix] || a
}

function actionType(a?: string) {
  if (!a) return 'info'
  const suffix = a.includes('.') ? a.slice(a.lastIndexOf('.') + 1) : a
  if (['delete', 'reset_password', 'force_logout', 'reject'].includes(suffix)) return 'danger'
  if (['create', 'import', 'upload'].includes(suffix)) return 'success'
  if (['update', 'confirm', 'approve', 'assign', 'permissions', 'sync', 'change_category'].includes(suffix)) return 'primary'
  if (['login', 'logout', 'query', 'read', 'view'].includes(suffix)) return 'info'
  return 'warning'
}

function objectLabel(t?: string | null) {
  return objectTypes.find((o) => o.value === t)?.label || t || '-'
}

function summaryOf(row: any) {
  const parts = [actionLabel(row.action)]
  if (row.target_type) parts.push(objectLabel(row.target_type) + (row.target_id ? ` #${row.target_id}` : ''))
  if (row.path) parts.push(`${row.method || ''} ${row.path}`.trim())
  return parts.join(' · ')
}

function onRange(v: [Date, Date] | null) {
  q.from = v?.[0] ? new Date(v[0]).toISOString() : undefined
  q.to = v?.[1] ? new Date(v[1]).toISOString() : undefined
  reload()
}

function reset() {
  for (const k of ['user_id', 'action', 'target_type', 'target_id', 'keyword', 'from', 'to']) q[k] = undefined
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
  // 列表接口已带完整 before/after/extra；缺失时才尝试拉详情
  if (row.before == null && row.after == null && row.extra == null) {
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
      { key: 'username', label: '操作人' },
      { key: 'action', label: '动作' },
      { key: 'target_type', label: '对象类型' },
      { key: 'target_id', label: '对象ID' },
      { key: 'summary', label: '描述' },
      { key: 'ip', label: 'IP' },
      { key: 'result', label: '结果' },
    ]
    const data = rows.value.map((r: any) => ({
      ...r,
      action: actionLabel(r.action),
      target_type: objectLabel(r.target_type),
      summary: summaryOf(r),
      result: r.result === 'failed' ? '失败' : '成功',
    }))
    downloadText(`审计日志_${new Date().toISOString().slice(0, 10)}.csv`, toCsv(data, cols))
  } finally {
    exporting.value = false
  }
}

onMounted(async () => {
  // 深链参数（如用户列表「查看操作日志」→ /system/logs?tab=audit&user_id=3）
  const qp = route.query as Record<string, any>
  const first = (v: any) => (Array.isArray(v) ? v[0] : v)
  if (qp.user_id) {
    const uid = Number(first(qp.user_id))
    if (Number.isFinite(uid)) q.user_id = uid
  }
  for (const k of ['action', 'target_type', 'target_id', 'keyword', 'from', 'to']) {
    const v = first(qp[k])
    if (v) q[k] = String(v)
  }
  if (q.from && q.to) {
    const a = new Date(q.from as string)
    const b = new Date(q.to as string)
    if (!Number.isNaN(a.getTime()) && !Number.isNaN(b.getTime())) range.value = [a, b]
  }

  const [opts, actList] = await Promise.all([
    fetchUserOptions(),
    safeGet<string[]>('/audit-logs/actions', undefined, []),
  ])
  users.value = opts || []
  actions.value = Array.isArray(actList) ? actList : []
  const pref = await safeGet<any>('/system/preferences', undefined, {})
  retentionDays.value = pref?.retain_audit_days ?? pref?.audit_retention_days ?? 365
  load()
})
</script>

<style scoped lang="scss">
.no-pad { padding: 0; }
.sub-title { font-size: 13px; font-weight: 600; margin: 0 0 8px; }
.json-tabs { margin-top: 4px; }
:deep(.el-table__row) { cursor: pointer; }
</style>
