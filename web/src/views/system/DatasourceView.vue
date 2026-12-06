<template>
  <PageContainer title="数据源" sub="数据库连接配置：MySQL / PostgreSQL / Doris / Libra">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-button v-if="canManage" type="primary" :icon="Plus" @click="openEdit()">新建数据源</el-button>
    </template>

    <div class="card no-pad">
      <el-table v-loading="loading" :data="rows" size="default" empty-text="还没有数据源，先添加一个数据库连接">
        <el-table-column label="连通" width="76" align="center">
          <template #default="{ row }">
            <el-tooltip :content="connTip(row)" placement="top">
              <span class="conn">
                <span class="dot dot-lg" :style="{ background: connColor(row) }" :class="{ pulse: row.conn_state === 'checking' }" />
              </span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="数据源" min-width="180">
          <template #default="{ row }">
            <div class="bold">{{ row.name }}</div>
            <div class="text-3 text-12 mono">{{ row.code || `#${row.id}` }}</div>
          </template>
        </el-table-column>
        <el-table-column label="类型" width="120">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ labelOf(DS_TYPES, row.type) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="连接地址" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono text-2">{{ row.host || row.hostname }}:{{ row.port }}</span>
            <span v-if="row.database || row.db_name" class="text-3"> / {{ row.database || row.db_name }}</span>
          </template>
        </el-table-column>
        <el-table-column label="版本" width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="text-2 text-12">{{ row.server_version || row.version || '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="资源数" width="90" align="right">
          <template #default="{ row }"><span class="num">{{ row.resource_count ?? '-' }}</span></template>
        </el-table-column>
        <el-table-column label="延迟" width="90" align="right">
          <template #default="{ row }">
            <span class="num" :class="{ 'text-warning': row.latency_ms > 500 }">{{ row.latency_ms != null ? `${row.latency_ms} ms` : '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="最近探测" width="130">
          <template #default="{ row }"><RelativeTime :value="row.last_check_at || row.probed_at" /></template>
        </el-table-column>
        <el-table-column label="启用" width="80" align="center">
          <template #default="{ row }">
            <el-switch
              :model-value="row.enabled !== false"
              size="small"
              :loading="toggling.has(row.id)"
              :disabled="!canManage || toggling.has(row.id)"
              @change="(v) => toggle(row, Boolean(v))"
            />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="180" fixed="right">
          <template #default="{ row }">
            <div class="row-actions">
              <el-link type="primary" :underline="false" @click="probe(row)">探测</el-link>
              <el-link :underline="false" v-if="canManage" @click="openEdit(row)">编辑</el-link>
              <el-link type="danger" :underline="false" v-if="canManage" @click="askDelete(row)">删除</el-link>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 编辑抽屉 -->
    <el-drawer v-model="editVisible" :title="editing ? '编辑数据源' : '新建数据源'" size="560px" :close-on-click-modal="false">
      <el-form ref="formRef" :model="form" :rules="rules" label-width="100px">
        <el-form-item label="名称" prop="name"><el-input v-model="form.name" placeholder="如：交易库-Doris" /></el-form-item>
        <el-form-item label="编码"><el-input v-model="form.code" class="mono" placeholder="可选，唯一标识" /></el-form-item>
        <el-form-item label="类型" prop="type">
          <el-radio-group v-model="form.type" @change="onTypeChange">
            <el-radio-button v-for="t in DS_TYPES" :key="t.value" :value="t.value">{{ t.label }}</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="连接方式">
          <el-radio-group v-model="form.connection_mode">
            <el-radio value="direct">直连（地址+账户）</el-radio>
            <el-radio value="url">完整 JDBC / DSN 串</el-radio>
          </el-radio-group>
        </el-form-item>

        <template v-if="form.connection_mode === 'direct'">
          <el-form-item label="主机" prop="host">
            <div class="host-row">
              <el-input v-model="form.host" placeholder="127.0.0.1 或域名" style="flex: 1" />
              <el-input-number v-model="form.port" :min="1" :max="65535" :controls-position="'right'" style="width: 120px" />
            </div>
          </el-form-item>
          <el-form-item v-if="needsDatabase" :label="form.type === 'doris' ? 'Catalog/Database' : 'Database'">
            <el-input v-model="form.database" :placeholder="form.type === 'doris' ? '如 internal（可留空）' : '如 dws'" />
          </el-form-item>
        </template>
        <el-form-item v-else label="连接串" prop="dsn">
          <el-input v-model="form.dsn" type="textarea" :rows="2" class="mono" :placeholder="dsnPlaceholder" />
        </el-form-item>

        <el-form-item label="用户名" :prop="needsAuth ? 'username' : undefined">
          <el-input v-model="form.username" autocomplete="off" :placeholder="form.type === 'doris' ? '如 root' : '数据库账号'" />
        </el-form-item>
        <el-form-item label="密码">
          <el-input
            v-model="form.password"
            type="password"
            show-password
            autocomplete="new-password"
            :placeholder="editing ? '已设置，留空表示不修改' : '数据库密码'"
          />
          <div class="form-hint">密码加密存储，不会回显</div>
        </el-form-item>

        <el-form-item label="连接参数">
          <el-input v-model="form.options_text" type="textarea" :rows="2" class="mono"
            :placeholder="optionsPlaceholder" />
          <div class="form-hint">按键值对填写，如 charset=utf8mb4&amp;connect_timeout=10</div>
        </el-form-item>
        <el-form-item label="查询超时">
          <el-input-number v-model="form.timeout_sec" :min="1" :max="600" />
          <span class="text-3 unit">秒（单次巡检 SQL 超时）</span>
        </el-form-item>
        <el-form-item label="读库/从库">
          <el-switch v-model="form.readonly" />
          <span class="form-hint inline">只读账号，巡检仅执行 SELECT</span>
        </el-form-item>
        <el-form-item label="说明"><el-input v-model="form.description" type="textarea" :rows="2" /></el-form-item>
        <el-form-item label="启用"><el-switch v-model="form.enabled" /></el-form-item>

        <!-- 测试连接结果 -->
        <el-form-item label="连通测试">
          <div class="test-box">
            <el-button :loading="testing" @click="testConnection">测试连接</el-button>
            <template v-if="testResult">
              <div class="test-result" :class="testResult.ok ? 'ok' : 'fail'">
                <el-icon><CircleCheckFilled v-if="testResult.ok" /><CircleCloseFilled v-else /></el-icon>
                <div>
                  <div class="bold">{{ testResult.ok ? '连接成功' : '连接失败' }}</div>
                  <div class="text-12">
                    <template v-if="testResult.ok">
                      延迟 {{ testResult.latency_ms }} ms
                      <span v-if="testResult.server_version"> · 版本 {{ testResult.server_version }}</span>
                      <span v-if="testResult.dialect"> · 方言 {{ testResult.dialect }}</span>
                    </template>
                    <template v-else>{{ testResult.message }}<span v-if="testResult.error_type">（{{ testResult.error_type }}）</span></template>
                  </div>
                </div>
              </div>
              <div v-if="testResult.capabilities?.length" class="caps">
                <el-tag v-for="c in testResult.capabilities" :key="c" size="small" effect="plain" type="success">{{ c }}</el-tag>
              </div>
            </template>
          </div>
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-drawer>

    <!-- 探测结果 -->
    <el-dialog v-model="probeVisible" title="方言探测结果" width="520px">
      <div v-if="probeResult">
        <el-descriptions :column="1" border size="small">
          <el-descriptions-item label="数据源">{{ probeResult.name || '-' }}</el-descriptions-item>
          <el-descriptions-item label="探测方言">{{ probeResult.dialect || '-' }}</el-descriptions-item>
          <el-descriptions-item label="服务端版本">{{ probeResult.server_version || probeResult.version || '-' }}</el-descriptions-item>
          <el-descriptions-item label="连通延迟">{{ probeResult.latency_ms != null ? `${probeResult.latency_ms} ms` : '-' }}</el-descriptions-item>
          <el-descriptions-item label="默认库">{{ probeResult.default_database || probeResult.database || '-' }}</el-descriptions-item>
        </el-descriptions>
        <template v-if="probeResult.capabilities">
          <h4 class="sub-title mt-12">支持能力</h4>
          <div class="caps">
            <el-tag v-for="(v, k) in probeResult.capabilities" :key="k" size="small" :type="v ? 'success' : 'info'" effect="plain">
              {{ k }}: {{ v === true ? '支持' : v === false ? '不支持' : v }}
            </el-tag>
          </div>
        </template>
        <pre v-if="probeResult.raw" class="code-block mt-12">{{ probeResult.raw }}</pre>
      </div>
      <EmptyState v-else description="探测失败或返回为空" />
    </el-dialog>

    <DangerConfirm
      v-model="delVisible"
      title="删除数据源"
      :message="`确认删除数据源「${delTarget?.name || ''}」？`"
      warning="若该数据源下仍有关联资源，后端会拒绝删除；请先迁移或删除相关资源。"
      :expect-text="delTarget?.name"
      :loading="saving"
      @confirm="doDelete"
    />
  </PageContainer>
</template>

<script setup lang="ts">
import { CircleCheckFilled, CircleCloseFilled, Plus, Refresh } from '@element-plus/icons-vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { del, post, put, safeGet } from '@/api/http'
import DangerConfirm from '@/components/common/DangerConfirm.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import { useAuthStore } from '@/stores/auth'
import { DS_TYPES, labelOf } from '@/utils/constants'

const auth = useAuthStore()
const canManage = computed(() => auth.has('datasource:write') || auth.isAdmin)

const loading = ref(false)
/** 正在启停中的数据源 id（用于禁用开关、防连点） */
const toggling = ref<Set<number>>(new Set())
const saving = ref(false)
const rows = ref<any[]>([])

const emptyForm = () => ({
  name: '',
  code: '',
  type: 'mysql',
  connection_mode: 'direct',
  host: '',
  port: 3306,
  database: '',
  dsn: '',
  username: '',
  password: '',
  options_text: '',
  timeout_sec: 30,
  readonly: false,
  description: '',
  enabled: true,
})
const form = reactive<any>(emptyForm())

const needsDatabase = computed(() => ['mysql', 'pgsql', 'doris', 'libra'].includes(form.type))
const needsAuth = computed(() => true)

const dsnPlaceholder = computed(() => {
  if (form.type === 'mysql') return 'mysql+pymysql://user:pwd@host:3306/db?charset=utf8mb4'
  if (form.type === 'doris') return 'mysql+pymysql://user:pwd@host:9030/db'
  return 'postgresql://user:pwd@host:5432/db'
})
const optionsPlaceholder = computed(() =>
  form.type === 'mysql' || form.type === 'doris' ? 'charset=utf8mb4&connect_timeout=10' : 'sslmode=disable&connect_timeout=10',
)

function defaultPort(type: string | number | boolean | undefined) {
  return DS_TYPES.find((t) => t.value === String(type))?.port || 3306
}

function onTypeChange(t: string | number | boolean | undefined) {
  form.port = defaultPort(t)
  if (t === 'doris') {
    form.port = 9030
    form.options_text = form.options_text || 'charset=utf8mb4'
  }
  if (t === 'libra') form.options_text = form.options_text || 'client_encoding=utf8'
  if (t === 'pgsql') form.options_text = form.options_text || 'sslmode=disable'
}

async function load() {
  loading.value = true
  try {
    const res = await safeGet<any>('/datasources', undefined, [])
    rows.value = Array.isArray(res) ? res : (res as any)?.items || []
  } finally {
    loading.value = false
  }
}

function connColor(row: any) {
  if (row.conn_state === 'checking') return '#2f6bff'
  const ok = row.conn_state === 'ok' || row.connected === true || (row.conn_state === undefined && row.enabled !== false)
  if (row.conn_state === 'fail' || row.connected === false) return '#dc2626'
  return ok ? '#16a34a' : '#d1d5db'
}

function connTip(row: any) {
  if (row.conn_state === 'ok' || row.connected) return `连通正常${row.latency_ms != null ? ` · ${row.latency_ms} ms` : ''}`
  if (row.conn_state === 'fail' || row.connected === false) return `连接失败：${row.last_error || row.error_msg || '请检查配置'}`
  if (row.enabled === false) return '已停用'
  return '尚未探测（点击"探测"验证）'
}

// ---------- 编辑 ----------
const editVisible = ref(false)
const editing = ref<any>(null)
const formRef = ref<FormInstance>()
const rules: FormRules = {
  name: [{ required: true, message: '请输入名称', trigger: 'blur' }],
  type: [{ required: true, message: '请选择类型', trigger: 'change' }],
  host: [{ required: true, message: '请输入主机地址', trigger: 'blur' }],
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
}

function openEdit(row?: any) {
  editing.value = row || null
  Object.assign(form, emptyForm())
  if (row) {
    Object.assign(form, {
      name: row.name || '',
      code: row.code || '',
      type: row.type || 'mysql',
      connection_mode: row.dsn ? 'url' : 'direct',
      host: row.host || row.hostname || '',
      port: row.port || defaultPort(row.type || 'mysql'),
      database: row.database || row.db_name || '',
      dsn: row.dsn || '',
      username: row.username || '',
      password: '',
      options_text: row.options_text || (typeof row.options === 'object' && row.options ? Object.entries(row.options).map(([k, v]) => `${k}=${v}`).join('&') : row.options || ''),
      timeout_sec: row.timeout_sec || 30,
      readonly: !!row.readonly,
      description: row.description || '',
      enabled: row.enabled !== false,
    })
  }
  testResult.value = null
  editVisible.value = true
  formRef.value?.clearValidate?.()
}

/** 表单 -> 接口体 */
function payload() {
  const options: Record<string, string> = {}
  for (const kv of String(form.options_text || '').split('&')) {
    const [k, ...rest] = kv.split('=')
    if (k && rest.length) options[k.trim()] = rest.join('=').trim()
  }
  const body: any = {
    name: form.name,
    code: form.code || undefined,
    type: form.type,
    timeout_sec: form.timeout_sec,
    readonly: form.readonly,
    description: form.description,
    enabled: form.enabled,
    options,
  }
  if (form.connection_mode === 'url') body.dsn = form.dsn
  else {
    body.host = form.host
    body.port = form.port
    body.database = form.database || undefined
  }
  if (form.username) body.username = form.username
  if (form.password) body.password = form.password
  return body
}

async function save() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    if (editing.value) await put(`/datasources/${editing.value.id}`, payload())
    else await post('/datasources', payload())
    ElMessage.success('已保存')
    editVisible.value = false
    load()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

// ---------- 测试连接 ----------
const testing = ref(false)
const testResult = ref<any>(null)

async function testConnection() {
  testing.value = true
  testResult.value = null
  try {
    const body: any = payload()
    if (editing.value && !body.password) body.id = editing.value.id // 后端可用已存密码测试
    const res = await post<any>('/datasources/test', body, true)
    testResult.value = {
      ok: res?.ok !== false && res?.success !== false,
      latency_ms: res?.latency_ms ?? res?.latency ?? '-',
      server_version: res?.server_version || res?.version || '',
      dialect: res?.dialect || '',
      capabilities: res?.capabilities_list || (Array.isArray(res?.capabilities) ? res.capabilities : []),
      error_type: res?.error_type,
      message: res?.message || '连通正常',
    }
  } catch (e: any) {
    const d = e?.response?.data
    testResult.value = {
      ok: false,
      message: d?.message || e?.message || '连接失败',
      error_type: d?.detail?.error_type || d?.code,
      latency_ms: d?.detail?.latency_ms,
    }
  } finally {
    testing.value = false
  }
}

// ---------- 探测 ----------
const probeVisible = ref(false)
const probeResult = ref<any>(null)

async function probe(row: any) {
  probeResult.value = null
  probeVisible.value = true
  row.conn_state = 'checking'
  try {
    const res = await post<any>(`/datasources/${row.id}/probe`)
    probeResult.value = { ...res, name: row.name }
    row.conn_state = 'ok'
    row.server_version = res?.server_version || res?.version || row.server_version
    row.latency_ms = res?.latency_ms ?? row.latency_ms
    row.last_check_at = new Date().toISOString()
  } catch (e: any) {
    row.conn_state = 'fail'
    row.last_error = e?.response?.data?.message || '探测失败'
    probeResult.value = null
  }
}

/**
 * 启停数据源。
 *
 * 注意：`el-switch` 用 `:model-value` 单向绑定后，Element Plus 在 change 后
 * 会自己"跳"到新值再等外部状态确认。请求失败时若什么都不做，视觉上开关已经变了，
 * 用户会误以为停用成功（实际后端没改）。因此：
 * - 请求期间把该行加入 `toggling`，禁用开关防连点；
 * - 失败时显式把 `row.enabled` 写回旧值，强制 UI 回滚。
 */
async function toggle(row: any, v: boolean) {
  const prev = row.enabled
  toggling.value.add(row.id)
  try {
    await put(`/datasources/${row.id}`, { enabled: v })
    row.enabled = v
    ElMessage.success(v ? '已启用' : '已停用')
  } catch {
    row.enabled = prev // 回滚
  } finally {
    toggling.value.delete(row.id)
  }
}

// ---------- 删除 ----------
const delVisible = ref(false)
const delTarget = ref<any>(null)

function askDelete(row: any) {
  delTarget.value = row
  delVisible.value = true
}

async function doDelete() {
  saving.value = true
  try {
    await del(`/datasources/${delTarget.value.id}`)
    ElMessage.success('已删除')
    delVisible.value = false
    load()
  } catch {
    /* 后端可能返回 RESOURCE_IN_USE */
  } finally {
    saving.value = false
  }
}


onMounted(load)
</script>

<style scoped lang="scss">
.no-pad { padding: 0; }
.conn { display: inline-flex; align-items: center; justify-content: center; }
.dot.pulse { animation: pulse 1s infinite; }
@keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }
.host-row { display: flex; gap: 8px; width: 100%; }
.unit { margin-left: 8px; }
.form-hint.inline { margin-left: 8px; }
.test-box { width: 100%; }
.test-result {
  margin-top: 10px; display: flex; gap: 8px; align-items: flex-start;
  padding: 10px 12px; border-radius: var(--dsj-radius); font-size: 13px;
  &.ok { background: #f0fdf4; border: 1px solid #bbf7d0; color: #15803d; }
  &.fail { background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; }
}
.caps { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.sub-title { font-size: 13px; font-weight: 600; margin: 0 0 8px; }
</style>
