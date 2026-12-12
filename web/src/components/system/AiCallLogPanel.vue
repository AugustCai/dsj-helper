<!--
  AI 调用日志面板（从 AiView.vue 抽出，docs/25 合并页用）。

  抽出的原因：docs/25 把「AI 调用日志 / 审计日志 / 系统日志」合并成一个「系统日志」页，
  三个 tab 切换。**逻辑原样搬过来，不做行为改动**——AiView 仍保留「配置」部分，
  日志这块不再在配置页里重复出现。
-->
<template>
  <div class="ai-log-panel">
    <div class="panel-bar">
      <el-select v-model="q.scene" placeholder="场景" clearable size="small" style="width: 150px" @change="reload">
        <el-option v-for="s in scenes" :key="s.value" :label="`${s.label}（${s.count}）`" :value="s.value" />
      </el-select>
      <el-select v-model="q.status" placeholder="状态" clearable size="small" style="width: 110px" @change="reload">
        <el-option label="成功" value="success" />
        <el-option label="失败" value="failed" />
        <el-option label="已降级" value="degraded" />
        <el-option label="未调用" value="skipped" />
      </el-select>
      <el-button size="small" :icon="Refresh" :loading="loading" @click="reload" />
      <div class="spacer" />
      <span class="stats text-12 text-3">
        近 7 天：调用 {{ stats.calls ?? '-' }} 次
        · 成功率 {{ pctText(stats.success_rate) }}
        · 平均耗时 {{ stats.avg_latency_ms != null ? Math.round(stats.avg_latency_ms) + ' ms' : '-' }}
        · tokens {{ stats.total_tokens != null ? fmtCompactNumber(stats.total_tokens) : '-' }}
      </span>
      <el-tag v-if="stats.skipped" size="small" type="info" effect="plain">未调用 {{ stats.skipped }}</el-tag>
      <el-tag v-if="stats.degraded" size="small" type="warning" effect="plain">降级 {{ stats.degraded }}</el-tag>
    </div>

    <el-table v-loading="loading" :data="rows" size="small" empty-text="暂无调用记录" @row-click="openDetail">
      <el-table-column label="时间" width="140">
        <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="场景" width="110">
        <template #default="{ row }">
          <el-tag size="small" effect="plain">{{ row.scene_label || sceneLabel(row.scene || row.biz_type) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="86">
        <template #default="{ row }">
          <el-tag size="small" :type="statusType(row.status)">{{ row.status_label || statusLabel(row.status) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="耗时(ms)" width="92" align="right">
        <template #default="{ row }">
          <span class="num">{{ row.duration_ms != null && row.duration_ms > 0 ? row.duration_ms : '-' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="tokens" width="100" align="right">
        <template #default="{ row }">
          <span class="num">{{ row.total_tokens ? (row.tokens_estimated ? '≈' : '') + row.total_tokens : '-' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="模型" min-width="130" show-overflow-tooltip>
        <template #default="{ row }">{{ row.model || '-' }}</template>
      </el-table-column>
      <el-table-column label="用户" width="96" show-overflow-tooltip>
        <template #default="{ row }">{{ row.user_name || '-' }}</template>
      </el-table-column>
    </el-table>

    <div class="pager">
      <el-pagination
        v-model:current-page="q.page"
        :page-size="q.page_size"
        :total="total"
        :page-sizes="[10, 20, 50]"
        layout="sizes, prev, pager, next, total"
        small
        background
        @current-change="load"
        @size-change="reload"
      />
    </div>

    <el-drawer v-model="detailVisible" title="AI 调用详情" size="680px" append-to-body>
      <div v-loading="detailLoading">
        <template v-if="detail">
          <el-descriptions :column="2" border size="small">
            <el-descriptions-item label="时间">{{ fmtTimeSec(detail.created_at) }}</el-descriptions-item>
            <el-descriptions-item label="场景">
              {{ detail.scene_label || sceneLabel(detail.scene || detail.biz_type) }}
              <span class="text-12 text-3">{{ detail.biz_id ? `#${detail.biz_id}` : '' }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="模型">{{ detail.model || '-' }}</el-descriptions-item>
            <el-descriptions-item label="Provider">{{ detail.provider || '-' }}</el-descriptions-item>
            <el-descriptions-item label="调用耗时">
              {{ detail.duration_ms != null && detail.duration_ms > 0 ? `${detail.duration_ms} ms` : '-' }}
            </el-descriptions-item>
            <el-descriptions-item label="状态">
              <el-tag size="small" :type="statusType(detail.status)">{{ detail.status_label || statusLabel(detail.status) }}</el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="温度">
              {{ detail.temperature != null ? detail.temperature : '未记录（本次改动前的历史记录）' }}
            </el-descriptions-item>
            <el-descriptions-item label="最大输出">
              {{ detail.max_tokens != null ? detail.max_tokens.toLocaleString('en-US') + ' tokens' : '-' }}
            </el-descriptions-item>
            <el-descriptions-item label="tokens">
              <span class="num">
                {{ detail.total_tokens || '-' }}
                （输入 {{ detail.prompt_tokens ?? '-' }} / 输出 {{ detail.completion_tokens ?? '-' }}）
                <el-tag v-if="detail.tokens_estimated" size="small" type="info" effect="plain">估算</el-tag>
              </span>
            </el-descriptions-item>
            <el-descriptions-item label="用户">{{ detail.user_name || '-' }}</el-descriptions-item>
          </el-descriptions>

          <div v-if="detail.error" class="err-box">
            <el-icon><WarningFilled /></el-icon>
            <span>{{ detail.error }}</span>
          </div>

          <h4 class="sub-title">提示词</h4>
          <pre class="code-block">{{ detail.prompt || '（本次调用未记录提示词；该功能上线前的历史记录没有快照）' }}</pre>
          <h4 class="sub-title">响应</h4>
          <pre class="code-block">{{ detail.response || detail.error || '（本次调用未记录响应）' }}</pre>
        </template>
        <StateTag v-else-if="!detailLoading" state="unknown" text="记录不存在或已清理" />
      </div>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { Refresh, WarningFilled } from '@element-plus/icons-vue'
import { onMounted, reactive, ref } from 'vue'

import { get, safeGet, safePage } from '@/api/http'
import StateTag from '@/components/common/StateTag.vue'
import { fmtTime, fmtTimeSec } from '@/utils/format'

/**
 * 紧凑数字（K/M）。原本是 AiView 内的同名局部函数，随日志模块一起搬过来。
 * ⚠️ 注意与 `utils/format.ts` 的 `fmtCompact` **不是同一个**：
 * 那个按 1e4/1e8 走「万/亿」，这个按 1024 走 K/M —— token 数的习惯是后者。
 */
function fmtCompactNumber(n: number): string {
  if (!Number.isFinite(n)) return '-'
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2).replace(/\.00$/, '')}M`
  if (n >= 1024) return `${(n / 1024).toFixed(1).replace(/\.0$/, '')}K`
  return String(n)
}

const rows = ref<any[]>([])
const total = ref(0)
const loading = ref(false)
const scenes = ref<Array<{ value: string; label: string; count: number }>>([])
const stats = ref<any>({})
const q = reactive<any>({ page: 1, page_size: 20, status: undefined, scene: undefined })

// 详情
const detailVisible = ref(false)
const detail = ref<any>(null)
const detailLoading = ref(false)

/**
 * 场景码 → 中文。**F1 约定**：界面上不出现只有代号的标签。
 * 新增场景码时同步补这里（后端 `/system/ai-logs/scenes` 也会带 label，优先用后端的）。
 */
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

async function load() {
  loading.value = true
  try {
    const res = await safePage<any>('/system/ai-logs', { ...q })
    rows.value = res.items || []
    total.value = res.total || 0
  } finally {
    loading.value = false
  }
}

function reload() {
  q.page = 1
  return load()
}

async function loadScenes() {
  const res = await safeGet<any[]>('/system/ai-logs/scenes', undefined, [])
  if (Array.isArray(res) && res.length) scenes.value = res
}

async function loadStats() {
  stats.value = await safeGet<any>('/system/ai-logs/stats', { days: 7 }, {})
}

/** 点行 → 拉详情（列表只有摘要，提示词/响应全文在详情接口） */
async function openDetail(row: any) {
  detail.value = row
  detailVisible.value = true
  if (!row?.id) return
  detailLoading.value = true
  try {
    detail.value = await get<any>(`/system/ai-logs/${row.id}`, undefined, true)
  } catch {
    detail.value = row // 详情失败时至少展示列表摘要
  } finally {
    detailLoading.value = false
  }
}

onMounted(() => {
  load()
  loadScenes()
  loadStats()
})

defineExpose({ reload })
</script>

<style scoped lang="scss">
.panel-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 0 12px;
  flex-wrap: wrap;
}
.spacer { flex: 1; }
.stats { white-space: nowrap; }
.sub-title { font-size: 13px; font-weight: 600; margin: 12px 0 6px; }
.err-box {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin-top: 12px;
  padding: 8px 12px;
  border-radius: 6px;
  background: var(--el-color-danger-light-9);
  color: var(--el-color-danger);
  font-size: 13px;
}
.pager { display: flex; justify-content: flex-end; padding-top: 12px; }
:deep(.el-table__row) { cursor: pointer; }
</style>
