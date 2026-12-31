<template>
  <!--
    系统设置 → 工作任务（docs/34）：三方任务系统（TMS）对接配置。
    - 第一个控件是「开启三方」总开关（enabled）：关闭后任务列表 / 详情 / 新建弹窗的同步入口一律不渲染；
    - secret 只写不读（掩码占位，留空/掩码不改写）；
    - 大类默认按「中文名称精确同名」自动匹配（本地任务分类名 == TMS 大类名），仅不一致时配置覆盖项。
  -->
  <div class="tms-page">
    <!-- ① 对接状态 + 总开关 -->
    <el-alert
      v-if="state.auth_error"
      type="warning"
      show-icon
      :closable="false"
      class="mb-12"
      title="三方系统鉴权失败"
      description="接口秘钥错误或 TMS 未配置秘钥，请核对 Base URL 与秘钥后重新「测试连接」。"
    />
    <div class="tms-card">
      <div class="tms-card-head">
        <div class="tms-title">三方任务系统（TMS）对接</div>
        <div class="tms-head-actions">
          <el-button :loading="syncing" :disabled="!form.enabled" @click="doSyncNow">立即同步</el-button>
          <el-button type="primary" :loading="saving" @click="doSave">保存配置</el-button>
        </div>
      </div>

      <div class="switch-row">
        <div>
          <div class="switch-label">开启三方</div>
          <div class="term-hint">关闭后：任务列表「同步三方任务」、任务详情「同步到三方系统」、新建任务「同步到三方」勾选全部隐藏，后台同步与上报停止（配置仍可编辑与测试）。</div>
        </div>
        <el-switch v-model="form.enabled" :loading="switching" @change="onToggleEnabled" />
      </div>

      <div class="state-row">
        <el-tag :type="form.enabled ? (form.configured ? 'success' : 'warning') : 'info'" effect="plain">
          {{ !form.configured ? '未配置' : form.enabled ? '已开启' : '已关闭' }}
        </el-tag>
        <span class="term-hint">最近同步：{{ state.last_sync_at ? fmtTime(state.last_sync_at) : '—' }}</span>
        <el-tag v-if="state.last_sync_status" size="small" :type="state.last_sync_status === 'success' ? 'success' : state.last_sync_status === 'partial' ? 'warning' : 'danger'" effect="plain">
          {{ stateLabel(state.last_sync_status) }}
        </el-tag>
        <span v-if="state.last_sync_stats" class="term-hint">
          新增 {{ state.last_sync_stats.created ?? 0 }} / 更新 {{ state.last_sync_stats.updated ?? 0 }} / 冲突 {{ state.last_sync_stats.conflicts ?? 0 }} / 失败 {{ state.last_sync_stats.errors ?? 0 }}
        </span>
        <span v-if="state.pending_outbox" class="term-hint">待投递 {{ state.pending_outbox }} 条</span>
        <span v-if="state.conflict_count" class="term-hint text-danger">冲突任务 {{ state.conflict_count }} 个</span>
        <span v-if="state.last_sync_error" class="term-hint text-danger">最近错误：{{ state.last_sync_error }}</span>
      </div>

      <el-form :model="form" label-width="120px" class="mt-12">
        <el-form-item label="Base URL">
          <el-input v-model="form.base_url" placeholder="http://10.0.0.8:3000/api/v1/integration（也可只填服务器根地址）" clearable />
          <div class="term-hint">填到 /api/v1/integration 即可；保存时会统一规范化为该前缀。仅支持 http/https。</div>
        </el-form-item>
        <el-form-item label="接口秘钥">
          <el-input
            v-model="secretDraft"
            type="password"
            show-password
            autocomplete="new-password"
            :placeholder="form.secret_configured ? `已配置（${form.secret_masked || '••••'}），留空表示不修改` : '在 TMS「系统对接」中设置的 openapi_secret_key'"
          />
          <div class="term-hint">加密存储，接口不回显；请求统一走 X-Api-Key 头。</div>
        </el-form-item>
        <el-form-item label="超时时间（秒）">
          <el-input-number v-model="form.timeout_seconds" :min="5" :max="60" />
          <el-button class="ml-12" :loading="testing" @click="doTest">测试连接</el-button>
        </el-form-item>
        <el-form-item v-if="testResult" label="测试结果">
          <div class="test-result">
            <el-tag :type="testResult.ok ? 'success' : 'danger'" effect="plain">{{ testResult.ok ? '连通' : '失败' }}</el-tag>
            <template v-if="testResult.ok">
              <span>近 7 天任务 {{ testResult.total ?? 0 }} 条，耗时 {{ testResult.duration_ms ?? '-' }}ms</span>
              <div class="term-hint">样例大类：{{ (testResult.sample_categories || []).join('、') || '（无）' }}</div>
              <div class="term-hint">样例紧急程度：{{ (testResult.sample_urgencies || []).join('、') || '（无）' }}</div>
              <div class="term-hint">已采样用户 {{ (testResult.sample_users || []).length }} 人</div>
            </template>
            <template v-else>
              <span>{{ testResult.error }}</span>
              <span v-if="testResult.trace_id" class="term-hint">traceId：{{ testResult.trace_id }}</span>
            </template>
          </div>
        </el-form-item>
      </el-form>
    </div>

    <!-- ② 自动同步 -->
    <div class="tms-card">
      <div class="tms-title">自动同步</div>
      <el-form :model="form" label-width="140px" class="mt-12">
        <el-form-item label="开启自动同步">
          <el-switch v-model="form.auto_sync_enabled" />
          <span class="term-hint ml-12">由 worker 定时拉取三方任务（按接收日期回溯窗口）并合并进度</span>
        </el-form-item>
        <el-form-item label="同步频率">
          <el-radio-group v-model="form.sync_mode">
            <el-radio value="interval">每隔 N 分钟</el-radio>
            <el-radio value="daily">每天固定时刻</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="form.sync_mode === 'interval'" label="间隔（分钟）">
          <el-input-number v-model="form.sync_interval_minutes" :min="5" :max="1440" />
        </el-form-item>
        <el-form-item v-else label="每天时刻">
          <el-input v-model="form.sync_times" placeholder="08:00,20:00（最多 6 个，24 小时制 HH:MM）" style="width: 320px" />
        </el-form-item>
        <el-form-item label="回溯天数">
          <el-input-number v-model="form.sync_lookback_days" :min="1" :max="365" />
          <span class="term-hint ml-12">每次按任务接收时间向前回看的天数（默认 30）</span>
        </el-form-item>
        <el-form-item label="首次同步起始日">
          <el-date-picker v-model="form.first_sync_from" type="date" value-format="YYYY-MM-DD" placeholder="默认今天 - 回溯天数" clearable />
        </el-form-item>
        <el-form-item label="拉取新任务入库">
          <el-switch v-model="form.inbound_enabled" />
          <el-checkbox v-model="form.pull_only_mapped" class="ml-12">仅导入负责人可映射到本地用户的任务</el-checkbox>
        </el-form-item>
        <el-form-item label="自动回推本地修改">
          <el-switch v-model="form.auto_push_enabled" />
          <span class="term-hint ml-12">自动同步 / 手动同步时把本地未同步的修改推送到三方（仅 save 允许的字段）</span>
        </el-form-item>
        <el-form-item label="冲突处理">
          <el-select v-model="form.conflict_policy" style="width: 240px">
            <el-option label="本地优先（本地覆盖三方）" value="local_first" />
            <el-option label="三方优先（三方覆盖本地）" value="remote_first" />
            <el-option label="跳过并记录（详情页人工处理）" value="skip" />
          </el-select>
        </el-form-item>
        <el-form-item label="本地动作自动汇报进度">
          <el-switch v-model="form.progress_push_enabled" />
          <span class="term-hint ml-12">添加处理记录 / 开始 / 提交完成 / 确认 / 打回 / 挂起 / 恢复等自动汇报到 TMS</span>
        </el-form-item>
        <el-form-item label="校验三方用户名">
          <el-switch v-model="form.strict_user_check" />
          <span class="term-hint ml-12">发送前用上次采样到的三方用户名单校验，找不到会明确报错</span>
        </el-form-item>
      </el-form>
    </div>

    <!-- ③ 字段映射 -->
    <div class="tms-card">
      <div class="tms-title">字段映射</div>
      <div class="term-hint mt-8">
        大类默认按「本地任务分类名称 == 三方大类名称」<b>精确同名</b>自动匹配（仅中文名称一致，不做归一化）；紧急程度默认：高 → 紧急优先、中 → 每日盯办、低 → 重要任务。
      </div>
      <el-form :model="form" label-width="140px" class="mt-12">
        <el-form-item label="紧急程度映射">
          <div class="urgency-row">
            <span>高</span><el-input v-model="form.urgency_map.P1" style="width: 150px" />
            <span>中</span><el-input v-model="form.urgency_map.P2" style="width: 150px" />
            <span>低</span><el-input v-model="form.urgency_map.P3" style="width: 150px" />
          </div>
          <div v-if="state.known_urgencies.length" class="term-hint">三方已知：{{ state.known_urgencies.join('、') }}</div>
        </el-form-item>
        <el-form-item label="兜底负责人">
          <el-select v-model="form.fallback_owner_user_id" clearable filterable placeholder="拉取任务负责人无法映射时使用" style="width: 280px">
            <el-option v-for="u in userMaps" :key="u.user_id" :label="`${u.display_name}（${u.username}）`" :value="u.user_id" />
          </el-select>
        </el-form-item>
        <el-form-item label="兜底分类">
          <el-select v-model="form.default_category_id" clearable filterable placeholder="拉取任务大类匹配不到时使用（默认「其他工作」）" style="width: 280px">
            <el-option v-for="c in categories" :key="c.id" :label="`${c.task_type === 'ops' ? '运维' : '专项'} / ${c.name}`" :value="c.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="大类匹配">
          <div class="cat-match">
            <el-tag v-for="c in categories" :key="c.id" size="small" :type="categoryMatched(c) ? 'success' : 'warning'" effect="plain" class="cat-tag">
              {{ c.name }}{{ categoryMatched(c) ? '' : '（三方未发现同名）' }}
            </el-tag>
            <div v-if="!state.known_categories.length" class="term-hint">尚未采样三方大类，请先「测试连接」或执行一次同步。</div>
          </div>
        </el-form-item>
        <el-form-item label="大类覆盖（可选）">
          <div class="map-editor">
            <div v-for="(m, idx) in form.category_map" :key="idx" class="map-row">
              <el-input v-model="m.tms_name" placeholder="三方大类名" style="width: 200px" />
              <span>→</span>
              <el-select v-model="m.category_id" filterable placeholder="本地分类" style="width: 220px">
                <el-option v-for="c in categories" :key="c.id" :label="c.name" :value="c.id" />
              </el-select>
              <el-button text type="danger" @click="form.category_map.splice(idx, 1)">移除</el-button>
            </div>
            <el-button size="small" @click="form.category_map.push({ tms_name: '', category_id: null as any })">+ 添加覆盖</el-button>
            <div class="term-hint">仅当本地分类改名或三方名称不一致时配置；覆盖优先于同名自动匹配。</div>
          </div>
        </el-form-item>
      </el-form>
    </div>

    <!-- ④ 用户名称映射 -->
    <div class="tms-card">
      <div class="tms-card-head">
        <div class="tms-title">用户名称映射</div>
        <div class="tms-head-actions">
          <span class="term-hint">已采样三方用户 {{ knownUsersCount }} 人</span>
          <el-button size="small" :loading="verifying" @click="doVerify">批量校验</el-button>
          <el-button size="small" type="primary" :loading="savingMaps" @click="doSaveMaps">保存映射</el-button>
        </div>
      </div>
      <div class="term-hint mt-8">TMS 用显示名区分责任人 / 实施人 / 汇报人；默认取本地显示名，不一致时在此填写三方显示名（全表唯一）。</div>
      <el-table :data="userMaps" size="small" class="mt-12" max-height="320">
        <el-table-column label="本地显示名" prop="display_name" width="140" />
        <el-table-column label="账号" prop="username" width="140" />
        <el-table-column label="三方显示名（TMS）" min-width="220">
          <template #default="{ row }">
            <el-input v-model="row.tms_name" size="small" placeholder="TMS 中的显示名（须完全一致）" />
          </template>
        </el-table-column>
        <el-table-column label="校验" width="140">
          <template #default="{ row }">
            <el-tag v-if="row.verified" size="small" type="success" effect="plain">已确认</el-tag>
            <el-tag v-else-if="row.verified_at" size="small" type="danger" effect="plain">三方未发现</el-tag>
            <el-tag v-else size="small" type="info" effect="plain">未验证</el-tag>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- ⑤ 同步日志 -->
    <div class="tms-card">
      <div class="tms-card-head">
        <div class="tms-title">同步日志</div>
        <div class="tms-head-actions">
          <el-button size="small" @click="loadLogs">刷新</el-button>
        </div>
      </div>
      <el-table :data="logs" size="small" class="mt-8" max-height="360">
        <el-table-column label="时间" width="170">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="方向" width="70">
          <template #default="{ row }">{{ row.direction === 'in' ? '拉取' : '推送' }}</template>
        </el-table-column>
        <el-table-column label="动作" prop="action" width="110" />
        <el-table-column label="结果" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="logTagType(row.status)" effect="plain">{{ logStatusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="任务" width="80">
          <template #default="{ row }">{{ row.task_id || '—' }}</template>
        </el-table-column>
        <el-table-column label="HTTP / 业务码" width="130">
          <template #default="{ row }">{{ row.http_status ?? '—' }} / {{ row.biz_code ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="80">
          <template #default="{ row }">{{ row.duration_ms != null ? `${row.duration_ms}ms` : '—' }}</template>
        </el-table-column>
        <el-table-column label="错误 / traceId" min-width="240">
          <template #default="{ row }">
            <div v-if="row.error_msg" class="text-danger">{{ row.error_msg }}</div>
            <div v-if="row.trace_id" class="term-hint">traceId：{{ row.trace_id }}</div>
            <span v-if="!row.error_msg && !row.trace_id" class="text-3">—</span>
          </template>
        </el-table-column>
        <el-table-column label="排查" width="110">
          <template #default="{ row }">
            <router-link
              v-if="row.trace_id"
              class="link"
              :to="{ path: '/system/logs', query: { tab: 'tms', keyword: row.trace_id } }"
            >查看接口日志</router-link>
            <span v-else class="text-3">—</span>
          </template>
        </el-table-column>
      </el-table>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'
import { fmtTime } from '@/utils/format'
import { listTaskCategories, type TaskCategory } from '@/api/taskCategory'
import {
  getTmsConfig,
  getTmsSyncLogs,
  getTmsUserMaps,
  saveTmsConfig,
  saveTmsUserMaps,
  syncTmsNow,
  testTmsConnection,
  verifyTmsUserMaps,
  type TmsPullStats,
  type TmsState,
  type TmsSyncLogRow,
  type TmsTestResult,
  type TmsUserMapRow,
} from '@/api/tms'

defineProps<{ embedded?: boolean }>()

const form = reactive<any>({
  enabled: false,
  base_url: '',
  timeout_seconds: 10,
  auto_sync_enabled: false,
  sync_mode: 'interval',
  sync_interval_minutes: 30,
  sync_times: '08:00',
  sync_lookback_days: 30,
  first_sync_from: null,
  inbound_enabled: true,
  pull_only_mapped: false,
  auto_push_enabled: true,
  conflict_policy: 'local_first',
  progress_push_enabled: true,
  strict_user_check: true,
  fallback_owner_user_id: null,
  default_category_id: null,
  category_map: [] as Array<{ tms_name: string; category_id: number | null }>,
  urgency_map: { P1: '紧急优先', P2: '每日盯办', P3: '重要任务' },
  requirement_type_map: { default: '新增需求', alert: '问题报障' },
  configured: false,
  secret_configured: false,
  secret_masked: '',
})
const secretDraft = ref('')
const state = reactive<TmsState>({
  last_sync_at: null,
  last_sync_status: null,
  last_sync_error: null,
  last_sync_stats: null,
  next_run_at: null,
  last_run_at: null,
  last_slot: null,
  auth_error: false,
  known_users_count: 0,
  known_categories: [],
  known_urgencies: [],
  pending_outbox: 0,
  conflict_count: 0,
})

const categories = ref<TaskCategory[]>([])
const userMaps = ref<TmsUserMapRow[]>([])
const logs = ref<TmsSyncLogRow[]>([])
const knownUsersCount = ref(0)

const loading = ref(false)
const saving = ref(false)
const switching = ref(false)
const testing = ref(false)
const syncing = ref(false)
const verifying = ref(false)
const savingMaps = ref(false)
const testResult = ref<TmsTestResult | null>(null)

function applyConfig(cfg: Record<string, any>) {
  Object.keys(form).forEach((k) => {
    if (k in cfg && cfg[k] !== undefined) form[k] = cfg[k]
  })
  if (!form.urgency_map) form.urgency_map = { P1: '紧急优先', P2: '每日盯办', P3: '重要任务' }
  if (!Array.isArray(form.category_map)) form.category_map = []
}

async function loadAll() {
  loading.value = true
  try {
    const [cfg, maps, cats] = await Promise.all([getTmsConfig(), getTmsUserMaps(), listTaskCategories().catch(() => [] as TaskCategory[])])
    applyConfig(cfg.config)
    Object.assign(state, cfg.state)
    userMaps.value = maps.items
    knownUsersCount.value = maps.known_users_count
    categories.value = cats
    void loadLogs()
  } finally {
    loading.value = false
  }
}

async function loadLogs() {
  try {
    const res = await getTmsSyncLogs({ page_size: 20 })
    logs.value = res.items
  } catch {
    logs.value = []
  }
}

function buildPayload(): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    enabled: form.enabled,
    base_url: form.base_url || '',
    timeout_seconds: Number(form.timeout_seconds) || 10,
    auto_sync_enabled: form.auto_sync_enabled,
    sync_mode: form.sync_mode,
    sync_interval_minutes: Number(form.sync_interval_minutes) || 30,
    sync_times: form.sync_times,
    sync_lookback_days: Number(form.sync_lookback_days) || 30,
    first_sync_from: form.first_sync_from || null,
    inbound_enabled: form.inbound_enabled,
    pull_only_mapped: form.pull_only_mapped,
    auto_push_enabled: form.auto_push_enabled,
    conflict_policy: form.conflict_policy,
    progress_push_enabled: form.progress_push_enabled,
    strict_user_check: form.strict_user_check,
    fallback_owner_user_id: form.fallback_owner_user_id || null,
    default_category_id: form.default_category_id || null,
    category_map: (form.category_map || [])
      .filter((m: any) => m.tms_name && m.category_id)
      .map((m: any) => ({ tms_name: String(m.tms_name).trim(), category_id: Number(m.category_id) })),
    urgency_map: { ...form.urgency_map },
    requirement_type_map: { ...form.requirement_type_map },
  }
  if (secretDraft.value && secretDraft.value.trim() && !secretDraft.value.includes('••') && !secretDraft.value.includes('***')) {
    payload.secret = secretDraft.value.trim()
  }
  return payload
}

async function doSave() {
  saving.value = true
  try {
    const res = await saveTmsConfig(buildPayload())
    applyConfig(res.config)
    secretDraft.value = ''
    ElMessage.success('已保存')
    const cfg = await getTmsConfig()
    Object.assign(state, cfg.state)
  } finally {
    saving.value = false
  }
}

async function onToggleEnabled(val: any) {
  switching.value = true
  try {
    const res = await saveTmsConfig({ enabled: !!val })
    applyConfig(res.config)
    ElMessage.success(val ? '已开启三方对接' : '已关闭三方对接，任务页同步入口已屏蔽')
    void loadLogs()
  } catch {
    form.enabled = !val
  } finally {
    switching.value = false
  }
}

async function doTest() {
  testing.value = true
  testResult.value = null
  try {
    const payload: { base_url?: string; secret?: string } = { base_url: form.base_url || '' }
    if (secretDraft.value && !secretDraft.value.includes('••') && !secretDraft.value.includes('***')) payload.secret = secretDraft.value.trim()
    const res = await testTmsConnection(payload)
    testResult.value = res
    if (res.ok) {
      ElMessage.success('测试连接成功')
      const cfg = await getTmsConfig()
      Object.assign(state, cfg.state)
    } else {
      ElMessage.warning(res.error || '测试连接失败')
    }
  } finally {
    testing.value = false
  }
}

async function doSyncNow() {
  syncing.value = true
  try {
    const res: TmsPullStats = await syncTmsNow({})
    if (res.ok) {
      ElMessage.success(`同步完成：新增 ${res.created}，更新 ${res.updated}，冲突 ${res.conflicts}，跳过 ${res.skipped}`)
    } else {
      ElMessage.warning(res.error || '同步失败')
    }
    const cfg = await getTmsConfig()
    Object.assign(state, cfg.state)
    void loadLogs()
  } finally {
    syncing.value = false
  }
}

async function doVerify() {
  verifying.value = true
  try {
    const res = await verifyTmsUserMaps()
    if (res.hint) ElMessage.info(res.hint)
    else ElMessage.success(`校验完成：命中 ${res.matched} / ${res.total}`)
    const maps = await getTmsUserMaps()
    userMaps.value = maps.items
  } finally {
    verifying.value = false
  }
}

async function doSaveMaps() {
  savingMaps.value = true
  try {
    const items = userMaps.value
      .filter((r) => r.tms_name && r.tms_name.trim())
      .map((r) => ({ user_id: r.user_id, tms_name: r.tms_name.trim() }))
    const res = await saveTmsUserMaps(items)
    ElMessage.success(`已保存映射（变更 ${res.changed} 条）`)
    const maps = await getTmsUserMaps()
    userMaps.value = maps.items
  } finally {
    savingMaps.value = false
  }
}

function categoryMatched(c: TaskCategory): boolean {
  const known = state.known_categories || []
  if (!known.length) return true
  const override = (form.category_map || []).some((m: any) => Number(m.category_id) === c.id && m.tms_name)
  return override || known.includes(c.name)
}

function stateLabel(s: string): string {
  return ({ success: '成功', partial: '部分失败', failed: '失败' } as Record<string, string>)[s] || s
}
function logStatusLabel(s: string): string {
  return ({ pending: '待投递', success: '成功', failed: '失败', skipped: '已跳过', duplicate: '重复(幂等)', conflict: '冲突' } as Record<string, string>)[s] || s
}
function logTagType(s: string): 'success' | 'danger' | 'warning' | 'info' | 'primary' {
  if (s === 'success') return 'success'
  if (s === 'duplicate') return 'success'
  if (s === 'failed') return 'danger'
  if (s === 'conflict') return 'warning'
  if (s === 'skipped') return 'info'
  return 'primary'
}

onMounted(loadAll)
</script>

<style scoped>
.tms-page { display: flex; flex-direction: column; gap: 12px; }
.tms-card { padding: 16px; background: var(--el-bg-color); border: 1px solid var(--el-border-color-lighter); border-radius: 8px; }
.tms-card-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.tms-title { font-size: 15px; font-weight: 600; }
.tms-head-actions { display: flex; align-items: center; gap: 8px; }
.switch-row { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 12px; margin-top: 12px; background: var(--el-fill-color-light); border-radius: 8px; }
.switch-label { font-size: 14px; font-weight: 600; }
.state-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; margin-top: 12px; }
.term-hint { font-size: 12px; color: var(--el-text-color-secondary); line-height: 1.6; }
.text-danger { color: var(--el-color-danger); }
.text-3 { color: var(--el-text-color-secondary); }
.mt-8 { margin-top: 8px; }
.mt-12 { margin-top: 12px; }
.ml-12 { margin-left: 12px; }
.mb-12 { margin-bottom: 12px; }
.test-result { display: flex; flex-direction: column; gap: 4px; }
.urgent-row, .urgency-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.cat-match { display: flex; flex-wrap: wrap; gap: 6px; }
.cat-tag { margin: 0; }
.map-editor { display: flex; flex-direction: column; gap: 8px; }
.map-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.link { color: var(--el-color-primary); text-decoration: none; }
</style>
