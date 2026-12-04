<template>
  <PageContainer title="AI 配置" sub="用于「转任务」自动生成任务初稿、任务正文润色">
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
            <el-radio-group v-model="cfg.provider">
              <el-radio-button value="openai">OpenAI 兼容</el-radio-button>
              <el-radio-button value="deepseek">DeepSeek</el-radio-button>
              <el-radio-button value="azure">Azure OpenAI</el-radio-button>
              <el-radio-button value="ollama">本地 Ollama</el-radio-button>
            </el-radio-group>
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
              <el-link v-if="cfg.api_key_set && cfg.test_ok" type="primary" :underline="false" class="ml-8" @click="clearKey">清除密钥</el-link>
            </div>
          </el-form-item>
          <el-form-item label="温度">
            <el-slider v-model="cfg.temperature" :min="0" :max="2" :step="0.1" show-input :show-input-controls="false" style="width: 420px" />
            <div class="form-hint">0 更稳定、适合生成规范文档；>1 更发散</div>
          </el-form-item>
          <el-form-item label="最大输出长度">
            <el-input-number v-model="cfg.max_tokens" :min="128" :max="32000" :step="256" />
            <span class="text-3 unit">tokens</span>
          </el-form-item>
          <el-form-item label="超时">
            <el-input-number v-model="cfg.timeout_sec" :min="5" :max="300" />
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
        <div v-if="testResult" class="test-result" :class="testResult.ok ? 'ok' : 'fail'">
          <el-icon><CircleCheckFilled v-if="testResult.ok" /><CircleCloseFilled v-else /></el-icon>
          <div class="res-body">
            <div class="bold">
              {{ testResult.ok ? '调用成功' : '调用失败' }}
              <span v-if="testResult.latency_ms != null" class="text-12 text-3">· 延迟 {{ testResult.latency_ms }} ms</span>
              <span v-if="testResult.model" class="text-12 text-3"> · {{ testResult.model }}</span>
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
            <el-select v-model="logQuery.status" placeholder="状态" clearable size="small" style="width: 110px" @change="reloadLogs">
              <el-option label="成功" value="success" />
              <el-option label="失败" value="failed" />
            </el-select>
            <el-button size="small" :icon="Refresh" :loading="logLoading" @click="reloadLogs" />
          </div>
        </div>
        <div class="log-stats text-12 text-3">
          近 7 天：调用 {{ aiStats.calls ?? '-' }} 次 · 成功率 {{ aiStats.success_rate != null ? (Number(aiStats.success_rate) <= 1 ? (Number(aiStats.success_rate) * 100).toFixed(1) : Number(aiStats.success_rate).toFixed(1)) + '%' : '-' }} · 平均
          {{ aiStats.avg_latency_ms != null ? Math.round(aiStats.avg_latency_ms) + ' ms' : '-' }}
        </div>
        <el-table v-loading="logLoading" :data="logs" size="small" empty-text="暂无调用记录" @row-click="(r: any) => openLog(r)">
          <el-table-column label="时间" width="140">
            <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="场景" width="110">
            <template #default="{ row }">
              <el-tag size="small" effect="plain">{{ sceneLabel(row.scene || row.action) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="80">
            <template #default="{ row }">
              <el-tag size="small" :type="row.status === 'failed' || row.error ? 'danger' : 'success'">
                {{ row.status === 'failed' || row.error ? '失败' : '成功' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="耗时" width="80" align="right">
            <template #default="{ row }"><span class="num">{{ row.latency_ms != null ? `${row.latency_ms}` : '-' }}</span></template>
          </el-table-column>
          <el-table-column label="tokens" width="90" align="right">
            <template #default="{ row }">
              <span class="num">{{ (row.prompt_tokens ?? 0) + (row.completion_tokens ?? 0) || '-' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="用户" width="90" show-overflow-tooltip>
            <template #default="{ row }">{{ row.user_name || '-' }}</template>
          </el-table-column>
        </el-table>
        <div class="pager">
          <el-pagination
            v-model:current-page="logQuery.page"
            :page-size="10"
            :total="logTotal"
            layout="prev, pager, next"
            small
            background
            @current-change="loadLogs"
          />
        </div>
      </div>
    </div>

    <!-- 日志详情 -->
    <el-drawer v-model="logVisible" title="AI 调用详情" size="600px">
      <template v-if="logDetail">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="时间">{{ fmtTimeSec(logDetail.created_at) }}</el-descriptions-item>
          <el-descriptions-item label="场景">{{ sceneLabel(logDetail.scene || logDetail.action) }}</el-descriptions-item>
          <el-descriptions-item label="模型">{{ logDetail.model || cfg.model || '-' }}</el-descriptions-item>
          <el-descriptions-item label="耗时">{{ logDetail.latency_ms != null ? `${logDetail.latency_ms} ms` : '-' }}</el-descriptions-item>
          <el-descriptions-item label="tokens">
            {{ logDetail.prompt_tokens ?? '-' }} + {{ logDetail.completion_tokens ?? '-' }}
          </el-descriptions-item>
          <el-descriptions-item label="用户">{{ logDetail.user_name || '-' }}</el-descriptions-item>
        </el-descriptions>
        <h4 class="sub-title mt-12">提示词</h4>
        <pre class="code-block">{{ logDetail.prompt || '-' }}</pre>
        <h4 class="sub-title mt-12">响应</h4>
        <pre class="code-block">{{ logDetail.response || logDetail.error || '-' }}</pre>
      </template>
    </el-drawer>
  </PageContainer>
</template>

<script setup lang="ts">
import { CircleCheckFilled, CircleCloseFilled, Refresh, View } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { post, put, safeGet, safePage } from '@/api/http'
import PageContainer from '@/components/common/PageContainer.vue'
import { useAuthStore } from '@/stores/auth'
import { fmtTime, fmtTimeSec } from '@/utils/format'

const auth = useAuthStore()
const canEdit = computed(() => auth.has('system:config') || auth.isAdmin)

const loading = ref(false)
const saving = ref(false)
const testing = ref(false)
const showKey = ref(false)
const testPrompt = ref('请用一句话说明：数据库表当日增量为 0 可能的原因')
const testResult = ref<any>(null)

const cfg = reactive<any>({
  enabled: false,
  provider: 'openai',
  base_url: '',
  model: '',
  api_key: '',
  api_key_set: false,
  api_key_mask: '',
  temperature: 0.3,
  max_tokens: 2048,
  timeout_sec: 30,
  stream: true,
  test_ok: false,
})

const baseUrlPlaceholder = computed(() => {
  const map: Record<string, string> = {
    openai: 'https://api.openai.com/v1',
    deepseek: 'https://api.deepseek.com/v1',
    azure: 'https://<resource>.openai.azure.com/openai/deployments/<name>',
    ollama: 'http://127.0.0.1:11434/v1',
  }
  return map[cfg.provider] || 'https://...'
})

function applyCfg(data: any) {
  if (!data) return
  Object.assign(cfg, {
    enabled: data.enabled ?? false,
    provider: data.provider || 'openai',
    base_url: data.base_url || '',
    model: data.model || '',
    api_key: '',
    api_key_set: !!(data.api_key_set ?? data.api_key),
    api_key_mask: data.api_key_mask || (data.api_key ? '****' : ''),
    temperature: data.temperature ?? 0.3,
    max_tokens: data.max_tokens ?? 2048,
    timeout_sec: data.timeout_sec ?? 30,
    stream: data.stream !== false,
    test_ok: !!data.test_ok,
  })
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
  saving.value = true
  try {
    const body: any = { ...cfg }
    delete body.api_key_set
    delete body.api_key_mask
    delete body.test_ok
    if (!body.api_key) delete body.api_key
    await put('/system/ai-config', body)
    ElMessage.success('AI 配置已保存')
    await load()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

function clearKey() {
  cfg.api_key = ''
  cfg.api_key_set = false
  ElMessage.info('已清空密钥输入，保存后生效')
}

async function doTest() {
  testing.value = true
  testResult.value = null
  const body: any = { ...cfg, prompt: testPrompt.value }
  if (!body.api_key) delete body.api_key
  delete body.api_key_set
  delete body.api_key_mask
  delete body.test_ok
  try {
    const res = await post<any>('/system/ai-config/test', body, true)
    testResult.value = {
      ok: res?.ok !== false && res?.success !== false,
      latency_ms: res?.latency_ms ?? res?.latency,
      model: res?.model,
      reply: res?.reply || res?.content || res?.output || res?.message || '（无返回内容）',
    }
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
const logQuery = reactive<any>({ page: 1, page_size: 10, status: undefined })
const aiStats = ref<any>({})
const logVisible = ref(false)
const logDetail = ref<any>(null)

function sceneLabel(s?: string) {
  const map: Record<string, string> = {
    task_generate: '任务生成',
    task_polish: '任务润色',
    alert_summary: '预警摘要',
    test: '连通测试',
    generate: '生成',
    polish: '润色',
  }
  return map[s || ''] || s || '-'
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

function reloadLogs() {
  logQuery.page = 1
  loadLogs()
}

function openLog(row: any) {
  logDetail.value = row
  logVisible.value = true
}

onMounted(async () => {
  await load()
  loadLogs()
  aiStats.value = await safeGet<any>('/system/ai-logs/stats', { days: 7 }, {})
})
</script>

<style scoped lang="scss">
.layout { display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr); gap: 16px; align-items: start; }
.form { max-width: 720px; }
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
.sub-title { font-size: 13px; font-weight: 600; margin: 0 0 6px; }
:deep(.el-table__row) { cursor: pointer; }
@media (max-width: 1400px) { .layout { grid-template-columns: minmax(0, 1fr); } .log-card { position: static; } }
</style>
