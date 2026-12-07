<template>
  <PageContainer title="AI 配置" sub="用于「转任务」自动生成任务初稿、任务正文润色、图片识别建任务">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">重载</el-button>
      <el-button type="primary" :loading="saving" :disabled="!canEdit" @click="save">保存配置</el-button>
    </template>

    <div class="layout">
      <div class="card">
        <div class="card-head">
          <h3 class="card-title">模型服务</h3>
          <div class="flex gap-8">
            <el-tag v-if="cfg.enabled" size="small" type="success" effect="plain">已启用</el-tag>
            <el-switch v-model="cfg.enabled" :disabled="!canEdit" />
          </div>
        </div>
        <el-form label-width="120px" class="form">
          <el-form-item label="Provider">
            <el-radio-group v-model="cfg.provider" :disabled="!canEdit">
              <el-radio-button v-for="opt in providerOptions" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </el-radio-button>
            </el-radio-group>
            <div class="form-hint">{{ providerHelp }}</div>
          </el-form-item>
          <el-form-item label="Base URL" prop="base_url">
            <el-input v-model="cfg.base_url" class="mono" :placeholder="baseUrlPlaceholder" />
            <div class="form-hint">例如 {{ baseUrlPlaceholder }}（内网地址需保证服务器可访问）</div>
          </el-form-item>
          <el-form-item label="模型名">
            <el-input v-model="cfg.model" class="mono" placeholder="deepseek-chat / gpt-4o-mini / llama3.1" />
          </el-form-item>
          <el-form-item label="API Key">
            <el-input
              v-model="cfg.api_key"
              :type="showKey ? 'text' : 'password'"
              :placeholder="cfg.api_key_set ? `已配置（${cfg.api_key_mask || '****'}），留空表示不修改` : 'sk-...'"
              autocomplete="new-password"
            >
              <template #append>
                <el-button :icon="View" @click="showKey = !showKey" />
              </template>
            </el-input>
            <div class="form-hint">
              密钥加密存储，接口只返回脱敏值
              <el-link
                v-if="cfg.api_key_set"
                type="danger"
                :underline="false"
                class="ml-8"
                @click="clearKey"
              >清除密钥</el-link>
              <el-link v-if="cfg.api_key" type="primary" :underline="false" class="ml-8" @click="cfg.api_key = ''">
                撤销本次输入
              </el-link>
            </div>
          </el-form-item>
          <el-form-item label="温度">
            <div class="temp-row">
              <el-slider v-model="cfg.temperature" :min="0" :max="2" :step="0.05" :disabled="!canEdit" style="width: 320px" />
              <el-input-number
                v-model="cfg.temperature"
                :min="0"
                :max="2"
                :step="0.05"
                :precision="2"
                :disabled="!canEdit"
                controls-position="right"
                class="temp-input"
              />
            </div>
            <div class="form-hint">0 更稳定、适合生成规范文档；&gt;1 更发散。保存后所有 AI 调用（含测试）都使用该值</div>
          </el-form-item>
          <el-form-item label="最大输出长度">
            <div class="tokens-row">
              <el-input
                v-model="maxTokensText"
                :disabled="!canEdit"
                class="tokens-input mono"
                placeholder="4096 / 32K / 1M"
                @blur="commitMaxTokens"
                @keyup.enter="commitMaxTokens"
              />
              <span class="text-3 unit">tokens（可输入 K / M，最大 256M）</span>
            </div>
            <div class="form-hint">
              当前 <b>{{ cfg.max_tokens.toLocaleString('en-US') }}</b> tokens（≈ {{ fmtCompactNumber(cfg.max_tokens) }}）{{ maxTokensHint }}
            </div>
          </el-form-item>
          <el-form-item label="超时">
            <el-input-number v-model="cfg.timeout_sec" :min="5" :max="600" :step="5" :disabled="!canEdit" />
            <span class="text-3 unit">秒（超时后降级为模板生成，不阻塞转任务）</span>
          </el-form-item>
          <el-form-item label="流式输出">
            <el-switch v-model="cfg.stream" :disabled="!canEdit" />
            <span class="form-hint inline">任务正文生成时逐字显示（SSE）</span>
          </el-form-item>
        </el-form>

        <el-divider content-position="left">连通性测试</el-divider>
        <div class="test-row">
          <el-input v-model="testPrompt" placeholder="测试提示词" style="flex: 1" />
          <el-button :loading="testing" :disabled="!canEdit" @click="doTest">测试调用</el-button>
        </div>
        <div class="form-hint">测试使用上方当前填写的参数（未保存也能试），成功后本次调用会写入调用日志</div>
        <div v-if="testResult" class="test-result" :class="testResult.ok ? 'ok' : 'fail'">
          <el-icon><CircleCheckFilled v-if="testResult.ok" /><CircleCloseFilled v-else /></el-icon>
          <div class="res-body">
            <div class="bold">
              {{ testResult.ok ? '调用成功' : '调用失败' }}
              <span v-if="testResult.latency_ms != null" class="text-12 text-3">· 延迟 {{ testResult.latency_ms }} ms</span>
              <span v-if="testResult.model" class="text-12 text-3"> · {{ testResult.model }}</span>
              <span v-if="testResult.total_tokens" class="text-12 text-3"> · tokens {{ testResult.total_tokens }}</span>
            </div>
            <div class="text-12 reply">{{ testResult.reply || testResult.message }}</div>
          </div>
        </div>

        <div class="form-footer">
          <el-button @click="load">重置</el-button>
          <el-button type="primary" :loading="saving" :disabled="!canEdit" @click="save">保存配置</el-button>
        </div>
      </div>

      <!-- 调用日志 -->
      <div class="card log-card">
        <div class="card-head">
          <h3 class="card-title">调用日志</h3>
          <div class="head-extra">
            <el-select v-model="logQuery.scene" placeholder="场景" clearable size="small" style="width: 130px" @change="reloadLogs">
              <el-option v-for="s in scenes" :key="s.value" :label="`${s.label}（${s.count}）`" :value="s.value" />
            </el-select>
            <el-select v-model="logQuery.status" placeholder="状态" clearable size="small" style="width: 100px" @change="reloadLogs">
              <el-option label="成功" value="success" />
              <el-option label="失败" value="failed" />
              <el-option label="已降级" value="degraded" />
              <el-option label="未调用" value="skipped" />
            </el-select>
            <el-button size="small" :icon="Refresh" :loading="logLoading" @click="reloadLogs" />
          </div>
        </div>
        <div class="log-stats text-12 text-3">
          近 7 天：调用 {{ aiStats.calls ?? '-' }} 次
          · 成功率 {{ pctText(aiStats.success_rate) }}
          · 平均耗时 {{ aiStats.avg_latency_ms != null ? Math.round(aiStats.avg_latency_ms) + ' ms' : '-' }}
          · tokens {{ aiStats.total_tokens != null ? fmtCompactNumber(aiStats.total_tokens) : '-' }}
          <el-tag v-if="aiStats.skipped" size="small" type="info" effect="plain" class="ml-8">未调用 {{ aiStats.skipped }}</el-tag>
          <el-tag v-if="aiStats.degraded" size="small" type="warning" effect="plain" class="ml-8">降级 {{ aiStats.degraded }}</el-tag>
        </div>
        <el-table v-loading="logLoading" :data="logs" size="small" empty-text="暂无调用记录" @row-click="(r: any) => openLog(r)">
          <el-table-column label="时间" width="132">
            <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="场景" width="104">
            <template #default="{ row }">
              <el-tag size="small" effect="plain">{{ row.scene_label || sceneLabel(row.scene || row.biz_type) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="76">
            <template #default="{ row }">
              <el-tag size="small" :type="statusType(row.status)">{{ row.status_label || statusLabel(row.status) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="耗时(ms)" width="86" align="right">
            <template #default="{ row }">
              <span class="num">{{ row.duration_ms != null && row.duration_ms > 0 ? row.duration_ms : '-' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="tokens" width="96" align="right">
            <template #default="{ row }">
              <span class="num">
                {{ row.total_tokens ? (row.tokens_estimated ? '≈' : '') + row.total_tokens : '-' }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="模型" min-width="110" show-overflow-tooltip>
            <template #default="{ row }">{{ row.model || '-' }}</template>
          </el-table-column>
          <el-table-column label="用户" width="84" show-overflow-tooltip>
            <template #default="{ row }">{{ row.user_name || '-' }}</template>
          </el-table-column>
        </el-table>
        <div class="pager">
          <el-pagination
            v-model:current-page="logQuery.page"
            :page-size="10"
            :total="logTotal"
            layout="prev, pager, next, total"
            small
            background
            @current-change="loadLogs"
          />
        </div>
      </div>
    </div>

    <!-- 日志详情 -->
    <el-drawer v-model="logVisible" title="AI 调用详情" size="680px">
      <div v-loading="logDetailLoading">
        <template v-if="logDetail">
          <el-descriptions :column="2" border size="small">
            <el-descriptions-item label="时间">{{ fmtTimeSec(logDetail.created_at) }}</el-descriptions-item>
            <el-descriptions-item label="场景">
              {{ logDetail.scene_label || sceneLabel(logDetail.scene || logDetail.biz_type) }}
              <span class="text-12 text-3">{{ logDetail.biz_id ? `#${logDetail.biz_id}` : '' }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="模型">{{ logDetail.model || cfg.model || '-' }}</el-descriptions-item>
            <el-descriptions-item label="Provider">{{ providerLabel(logDetail.provider) }}</el-descriptions-item>
            <el-descriptions-item label="调用耗时">
              {{ logDetail.duration_ms != null && logDetail.duration_ms > 0 ? `${logDetail.duration_ms} ms` : '-' }}
            </el-descriptions-item>
            <el-descriptions-item label="状态">
              <el-tag size="small" :type="statusType(logDetail.status)">{{ logDetail.status_label || statusLabel(logDetail.status) }}</el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="温度">
              {{ logDetail.temperature != null ? logDetail.temperature : '未记录（本次改动前的历史记录）' }}
            </el-descriptions-item>
            <el-descriptions-item label="最大输出">
              {{ logDetail.max_tokens != null ? logDetail.max_tokens.toLocaleString('en-US') + ' tokens' : '-' }}
            </el-descriptions-item>
            <el-descriptions-item label="tokens">
              <span class="num">
                {{ logDetail.total_tokens || '-' }}
                （输入 {{ logDetail.prompt_tokens ?? '-' }} / 输出 {{ logDetail.completion_tokens ?? '-' }}）
                <el-tag v-if="logDetail.tokens_estimated" size="small" type="info" effect="plain">估算</el-tag>
              </span>
            </el-descriptions-item>
            <el-descriptions-item label="用户">{{ logDetail.user_name || '-' }}</el-descriptions-item>
          </el-descriptions>

          <div v-if="logDetail.error" class="err-box">
            <el-icon><WarningFilled /></el-icon>
            <span>{{ logDetail.error }}</span>
          </div>

          <h4 class="sub-title">提示词</h4>
          <pre class="code-block">{{ logDetail.prompt || '（本次调用未记录提示词；该功能上线前的历史记录没有快照）' }}</pre>
          <h4 class="sub-title">响应</h4>
          <pre class="code-block">{{ logDetail.response || logDetail.error || '（本次调用未记录响应）' }}</pre>
        </template>
        <StateTag v-else-if="!logDetailLoading" state="unknown" text="记录不存在或已清理" />
      </div>
    </el-drawer>
  </PageContainer>
</template>

<script setup lang="ts">
import { CircleCheckFilled, CircleCloseFilled, Refresh, View, WarningFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { get, post, put, safeGet, safePage } from '@/api/http'
import PageContainer from '@/components/common/PageContainer.vue'
import StateTag from '@/components/common/StateTag.vue'
import { useAuthStore } from '@/stores/auth'
import { fmtTime, fmtTimeSec } from '@/utils/format'

const auth = useAuthStore()
const canEdit = computed(() => auth.has('system:config') || auth.isAdmin)

/** 最大输出长度硬上限：256M tokens（后端 AiConfigIn.max_tokens le=268435456） */
const MAX_TOKENS_LIMIT = 256 * 1024 * 1024

const loading = ref(false)
const saving = ref(false)
const testing = ref(false)
const showKey = ref(false)
const testPrompt = ref('请用一句话说明：数据库表当日增量为 0 可能的原因')
const testResult = ref<any>(null)

const PROVIDER_OPTIONS = [
  { value: 'openai', label: 'OpenAI 兼容' },
  { value: 'deepseek', label: 'DeepSeek' },
  { value: 'azure', label: 'Azure OpenAI' },
  { value: 'ollama', label: '本地 Ollama' },
]
const providerOptions = ref([...PROVIDER_OPTIONS])

const PROVIDER_HELP: Record<string, string> = {
  openai: '标准 OpenAI /v1 接口（vLLM、One-API、各类网关都兼容），Bearer 鉴权',
  deepseek: 'DeepSeek 官方接口，Bearer 鉴权；Base URL 默认 https://api.deepseek.com/v1',
  azure: 'Azure OpenAI 部署地址，使用 api-key 头并在 URL 自动追加 api-version',
  ollama: '本地 Ollama（需开启 OpenAI 兼容端点），可不填 API Key',
}

const cfg = reactive<any>({
  enabled: false,
  provider: 'openai',
  base_url: '',
  model: '',
  api_key: '',
  api_key_set: false,
  api_key_mask: '',
  temperature: 0.3,
  max_tokens: 4000,
  timeout_sec: 30,
  stream: true,
})

/** 最大输出长度的文本态（允许 K/M 写法）；cfg.max_tokens 始终是数字 */
const maxTokensText = ref('4096')
const maxTokensHint = ref('')

const providerHelp = computed(() => PROVIDER_HELP[cfg.provider] || PROVIDER_HELP.openai)
const providerLabel = (code?: string) =>
  (providerOptions.value.find((o) => o.value === code) || PROVIDER_OPTIONS.find((o) => o.value === code))?.label || code || '-'

const baseUrlPlaceholder = computed(() => {
  const map: Record<string, string> = {
    openai: 'https://api.openai.com/v1',
    deepseek: 'https://api.deepseek.com/v1',
    azure: 'https://<resource>.openai.azure.com/openai/deployments/<name>',
    ollama: 'http://127.0.0.1:11434/v1',
  }
  return map[cfg.provider] || 'https://...'
})

// ---------------------------------------------------------------- 单位解析
/**
 * 解析带单位的数字：`32k` → 32768、`1.5M` → 1572864、`256M` → 268435456。
 * 支持 K/KB、M/MB（按 1024 进制，与模型上下文窗口的行业习惯一致），大小写与空格都容忍。
 */
function parseTokensInput(raw: string): { value: number | null; error?: string } {
  const text = String(raw ?? '').trim().replace(/[,，\s]/g, '')
  if (!text) return { value: null, error: '请输入最大输出长度' }
  const m = /^([0-9]+(?:\.[0-9]+)?)([kKmMgG]?)[bB]?$/.exec(text)
  if (!m) return { value: null, error: `无法识别「${raw}」，请输入数字或带 K/M 单位的值，如 4096、32K、1M` }
  const base = Number(m[1])
  const unit = (m[2] || '').toUpperCase()
  const factor = unit === 'K' ? 1024 : unit === 'M' ? 1024 * 1024 : unit === 'G' ? 1024 * 1024 * 1024 : 1
  const value = Math.floor(base * factor)
  if (!Number.isFinite(value) || value < 1) return { value: null, error: '最大输出长度必须 ≥ 1' }
  if (value > MAX_TOKENS_LIMIT) {
    return { value: null, error: `最大输出长度不能超过 256M（${MAX_TOKENS_LIMIT.toLocaleString('en-US')} tokens）` }
  }
  return { value }
}

function fmtCompactNumber(n: number): string {
  if (!Number.isFinite(n)) return '-'
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2).replace(/\.00$/, '')}M`
  if (n >= 1024) return `${(n / 1024).toFixed(1).replace(/\.0$/, '')}K`
  return String(n)
}

/** 失焦/回车时把文本换算成数字；非法输入回显原值并提示 */
function commitMaxTokens() {
  const parsed = parseTokensInput(maxTokensText.value)
  if (parsed.value == null) {
    maxTokensHint.value = ''
    ElMessage.warning(parsed.error || '最大输出长度不合法')
    maxTokensText.value = String(cfg.max_tokens)
    return
  }
  cfg.max_tokens = parsed.value
  const unit = /[kKmMgG]/.test(maxTokensText.value)
  maxTokensHint.value = unit ? `已换算为 ${parsed.value.toLocaleString('en-US')} tokens` : ''
}

function applyCfg(data: any) {
  if (!data) return
  Object.assign(cfg, {
    enabled: data.enabled ?? false,
    provider: data.provider || 'openai',
    base_url: data.base_url || '',
    model: data.model || '',
    api_key: '',
    api_key_set: !!(data.api_key_set ?? data.has_api_key ?? data.api_key),
    api_key_mask: data.api_key_mask || data.api_key_masked || (data.api_key ? '****' : ''),
    temperature: Number(data.temperature ?? 0.3),
    max_tokens: Number(data.max_tokens ?? 4000),
    timeout_sec: Number(data.timeout_sec ?? 30),
    stream: data.stream !== false,
  })
  maxTokensText.value = String(cfg.max_tokens)
  maxTokensHint.value = ''
  if (Array.isArray(data.provider_options) && data.provider_options.length) {
    providerOptions.value = data.provider_options
  }
}

async function load() {
  loading.value = true
  try {
    applyCfg(await safeGet<any>('/system/ai-config', undefined, null))
  } finally {
    loading.value = false
  }
}

async function save() {
  // 文本态可能还没失焦，保存前先换算（失败则中止）
  const parsed = parseTokensInput(maxTokensText.value)
  if (parsed.value == null) {
    ElMessage.warning(parsed.error || '最大输出长度不合法')
    return
  }
  cfg.max_tokens = parsed.value
  saving.value = true
  try {
    const body: any = {
      enabled: cfg.enabled,
      provider: cfg.provider,
      base_url: cfg.base_url,
      model: cfg.model,
      temperature: Number(cfg.temperature),
      max_tokens: cfg.max_tokens,
      timeout_sec: Number(cfg.timeout_sec),
    }
    if (cfg.api_key) body.api_key = cfg.api_key
    applyCfg(await put<any>('/system/ai-config', body))
    ElMessage.success('AI 配置已保存，下次调用即生效')
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

function clearKey() {
  cfg.api_key = ''
  ElMessage.info('清空密钥后点击「保存配置」即可删除已保存的密钥')
}

async function doTest() {
  testing.value = true
  testResult.value = null
  const parsed = parseTokensInput(maxTokensText.value)
  const body: any = {
    provider: cfg.provider,
    base_url: cfg.base_url,
    model: cfg.model,
    timeout_sec: Number(cfg.timeout_sec),
    temperature: Number(cfg.temperature),
    max_tokens: parsed.value ?? cfg.max_tokens,
    prompt: testPrompt.value,
  }
  if (cfg.api_key) body.api_key = cfg.api_key
  try {
    const res = await post<any>('/system/ai-config/test', body, true)
    testResult.value = {
      ok: res?.ok !== false && res?.success !== false,
      latency_ms: res?.latency_ms ?? res?.duration_ms ?? res?.latency,
      model: res?.model,
      total_tokens: (res?.prompt_tokens ?? 0) + (res?.completion_tokens ?? 0) || null,
      reply: res?.reply || res?.content || res?.output || res?.message || '（无返回内容）',
    }
    loadLogs()
    refreshStats()
  } catch (e: any) {
    testResult.value = { ok: false, message: e?.response?.data?.message || e?.message || '调用失败' }
  } finally {
    testing.value = false
  }
}

// ---------- 日志 ----------
const logs = ref<any[]>([])
const logTotal = ref(0)
const logLoading = ref(false)
const logQuery = reactive<any>({ page: 1, page_size: 10, status: undefined, scene: undefined })
const scenes = ref<Array<{ value: string; label: string; count: number }>>([])
const aiStats = ref<any>({})
const logVisible = ref(false)
const logDetail = ref<any>(null)
const logDetailLoading = ref(false)

const SCENE_LABELS: Record<string, string> = {
  task_generate: '任务生成',
  task_polish: '任务润色',
  task_summary: '任务摘要',
  image_recognize: '图片识别',
  image_task_generate: '图片建任务',
  report: '报告叙述',
  chat: '对话',
  ai_test: '连通测试',
  test: '连通测试',
  generate: '生成',
  polish: '润色',
}

function sceneLabel(s?: string) {
  return SCENE_LABELS[s || ''] || s || '-'
}

function statusLabel(s?: string) {
  const map: Record<string, string> = { success: '成功', failed: '失败', degraded: '已降级', skipped: '未调用' }
  return map[s || ''] || s || '-'
}

function statusType(s?: string) {
  if (s === 'success') return 'success'
  if (s === 'failed') return 'danger'
  if (s === 'degraded') return 'warning'
  return 'info'
}

function pctText(v: any) {
  if (v == null) return '-'
  const n = Number(v)
  return `${(n <= 1 ? n * 100 : n).toFixed(1)}%`
}

async function loadLogs() {
  logLoading.value = true
  try {
    const res = await safePage<any>('/system/ai-logs', { ...logQuery })
    logs.value = res.items || []
    logTotal.value = res.total || 0
  } finally {
    logLoading.value = false
  }
}

async function loadScenes() {
  const res = await safeGet<any[]>('/system/ai-logs/scenes', undefined, [])
  if (Array.isArray(res) && res.length) scenes.value = res
}

async function refreshStats() {
  aiStats.value = await safeGet<any>('/system/ai-logs/stats', { days: 7 }, {})
}

function reloadLogs() {
  logQuery.page = 1
  loadLogs()
}

/** 点行 → 拉详情（列表只有摘要，提示词/响应全文在详情接口） */
async function openLog(row: any) {
  logDetail.value = row
  logVisible.value = true
  if (!row?.id) return
  logDetailLoading.value = true
  try {
    logDetail.value = await get<any>(`/system/ai-logs/${row.id}`, undefined, true)
  } catch {
    logDetail.value = row // 详情失败时至少展示列表摘要
  } finally {
    logDetailLoading.value = false
  }
}

onMounted(async () => {
  await load()
  loadLogs()
  loadScenes()
  refreshStats()
})
</script>

<style scoped lang="scss">
.layout { display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr); gap: 16px; align-items: start; }
.form { max-width: 760px; }
.unit { margin-left: 8px; }
.ml-8 { margin-left: 8px; }
.form-hint.inline { margin-left: 8px; }
.form-footer { position: sticky; bottom: 0; margin: 16px -16px -16px; }
.test-row { display: flex; gap: 8px; }
.test-result {
  margin-top: 10px; display: flex; gap: 8px; align-items: flex-start;
  padding: 10px 12px; border-radius: var(--dsj-radius); font-size: 13px;
  &.ok { background: #f0fdf4; border: 1px solid #bbf7d0; color: #15803d; }
  &.fail { background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; }
  .reply { margin-top: 4px; white-space: pre-wrap; line-height: 18px; max-height: 160px; overflow: auto; }
}
.log-card { position: sticky; top: 8px; }
.log-stats { margin-bottom: 8px; }
.sub-title { font-size: 13px; font-weight: 600; margin: 14px 0 6px; }
.temp-row { display: flex; align-items: center; gap: 12px; }
.temp-input { width: 110px; }
.tokens-row { display: flex; align-items: center; gap: 8px; }
.tokens-input { width: 180px; }
.err-box {
  margin-top: 10px; display: flex; gap: 6px; align-items: flex-start;
  padding: 8px 10px; border-radius: var(--dsj-radius-sm); font-size: 12px; line-height: 18px;
  background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; word-break: break-all;
}
:deep(.el-table__row) { cursor: pointer; }
@media (max-width: 1400px) { .layout { grid-template-columns: minmax(0, 1fr); } .log-card { position: static; } }
</style>
