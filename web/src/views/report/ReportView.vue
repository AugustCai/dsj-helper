<template>
  <PageContainer title="报告中心" sub="周报 / 月报自动生成，支持在线预览与导出">
    <template #actions>
      <el-button :icon="Refresh" :loading="listLoading" @click="loadList()">刷新</el-button>
      <el-button type="primary" :icon="Plus" @click="openGenerate">生成报告</el-button>
    </template>

    <div class="report-layout">
      <!-- 左：报告列表 -->
      <aside class="card list-panel">
        <div class="list-head">
          <el-radio-group v-model="typeFilter" size="small" @change="reload">
            <el-radio-button value="">全部</el-radio-button>
            <el-radio-button value="weekly">周报</el-radio-button>
            <el-radio-button value="monthly">月报</el-radio-button>
          </el-radio-group>
        </div>

        <el-skeleton v-if="listLoading && !reports.length" :rows="8" animated style="padding: 12px" />

        <el-scrollbar v-else class="list-scroll">
          <div
            v-for="r in reports"
            :key="r.id"
            class="report-item"
            :class="{ active: current?.id === r.id }"
            @click="select(r)"
          >
            <div class="ri-top">
              <span class="ri-type" :class="r.report_type">{{ labelOf(REPORT_TYPES, r.report_type) }}</span>
              <span class="ri-title ellipsis" :title="r.title">{{ r.title || defaultTitle(r) }}</span>
            </div>
            <div class="ri-meta">
              <span>{{ fmtPeriod(r) }}</span>
              <span class="ri-right">
                <el-tag v-if="r.status && r.status !== 'success'" size="small" :type="typeOf(REPORT_STATUS, r.status)" effect="plain">
                  {{ labelOf(REPORT_STATUS, r.status) }}
                </el-tag>
                <span class="text-3">{{ fmtTime(r.created_at, 'MM-DD HH:mm') }}</span>
              </span>
            </div>
            <div v-if="r.scope_type" class="ri-scope text-3">
              范围：{{ labelOf(REPORT_SCOPES, r.scope_type) }}{{ r.scope_name ? ` · ${r.scope_name}` : '' }}
            </div>
          </div>

          <EmptyState v-if="!reports.length" description="还没有生成任何报告">
            <el-button type="primary" size="small" @click="openGenerate">生成第一份报告</el-button>
          </EmptyState>
        </el-scrollbar>

        <div v-if="total > reports.length" class="list-more">
          <el-button link type="primary" size="small" :loading="listLoading" @click="loadMore">
            加载更多（{{ reports.length }}/{{ total }}）
          </el-button>
        </div>
      </aside>

      <!-- 右：报告详情 -->
      <section class="card detail-panel">
        <div v-if="!current" class="detail-empty">
          <EmptyState description="从左侧选择一份报告查看" />
        </div>

        <template v-else>
          <div class="detail-head">
            <div class="dh-main">
              <div class="dh-sub">
                <el-tag size="small" :type="current.report_type === 'weekly' ? 'primary' : 'warning'" effect="plain">
                  {{ labelOf(REPORT_TYPES, current.report_type) }}
                </el-tag>
                <span class="text-3">{{ fmtPeriod(current) }}</span>
                <el-tag v-if="current.status" size="small" :type="typeOf(REPORT_STATUS, current.status)" effect="plain">
                  {{ labelOf(REPORT_STATUS, current.status) }}
                </el-tag>
                <el-tag v-if="current.ai_generated" size="small" type="success" effect="plain">AI 撰写</el-tag>
              </div>
              <h2 class="dh-title">{{ current.title || defaultTitle(current) }}</h2>
              <div class="dh-meta text-3">
                <span v-if="current.scope_type">范围：{{ labelOf(REPORT_SCOPES, current.scope_type) }}{{ current.scope_name ? ` · ${current.scope_name}` : '' }}</span>
                <span>生成人：{{ current.created_by_name || '-' }}</span>
                <span>生成时间：{{ fmtTime(current.created_at) }}</span>
              </div>
            </div>
            <div class="dh-ops">
              <el-button size="small" :icon="Refresh" :loading="detailLoading" @click="loadDetail(current.id)">刷新</el-button>
              <el-dropdown trigger="click" :disabled="!current.content_md" @command="doExport">
                <el-button size="small" type="primary" plain :icon="Download">
                  导出 <el-icon style="margin-left: 2px"><ArrowDown /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="md">导出 Markdown (.md)</el-dropdown-item>
                    <el-dropdown-item command="html">导出 HTML (.html)</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </div>

          <el-alert
            v-if="current.status === 'generating'"
            type="info"
            :closable="false"
            show-icon
            style="margin-bottom: 12px"
            title="报告正在后台生成（统计 + AI 撰写），完成后自动刷新"
          />
          <el-alert
            v-if="current.status === 'failed'"
            type="error"
            :closable="false"
            show-icon
            style="margin-bottom: 12px"
            :title="current.error || '报告生成失败，可重试生成'"
          />

          <div v-if="detailLoading" class="detail-body"><el-skeleton :rows="12" animated /></div>
          <div v-else class="detail-body">
            <div v-if="statsCards.length" class="stats-grid">
              <div v-for="s in statsCards" :key="s.label" class="sg-item">
                <div class="k">{{ s.label }}</div>
                <div class="v num">{{ s.value }}</div>
              </div>
            </div>

            <!-- 运维任务专项（docs/18 §16.4）：口径已修正为「本期有过工作发生的任务」并集 -->
            <div v-if="opsCard" class="ops-panel">
              <div class="ops-title">
                运维任务专项
                <el-tooltip placement="top">
                  <template #content>
                    统计口径：本期新建 ∪ 本期关闭（跨期也算）∪ 本期有处理动作的任务，
                    不再是"只统计本期创建"，避免周报出现「本周完成 0 单」
                  </template>
                  <el-icon class="text-3"><InfoFilled /></el-icon>
                </el-tooltip>
              </div>
              <div class="ops-grid">
                <div v-for="i in opsCard.items" :key="i.label" class="ops-item">
                  <div class="k">{{ i.label }}</div>
                  <div class="v num">{{ i.value }}</div>
                </div>
              </div>
              <div v-if="opsCard.byOrg.length" class="ops-sub">
                <div class="ops-sub-title">按反馈来源</div>
                <el-table :data="opsCard.byOrg" size="small" style="max-width: 460px">
                  <el-table-column prop="org" label="反馈人所属" />
                  <el-table-column prop="count" label="数量" width="90" align="right" />
                  <el-table-column label="占比" width="90" align="right">
                    <template #default="{ row }">{{ (row.ratio * 100).toFixed(0) }}%</template>
                  </el-table-column>
                </el-table>
              </div>
              <div v-if="opsCard.overdue.length" class="ops-sub">
                <div class="ops-sub-title">超期未关闭（需关注）</div>
                <el-table :data="opsCard.overdue" size="small">
                  <el-table-column prop="task_no" label="单号" width="170" />
                  <el-table-column prop="title" label="标题" show-overflow-tooltip />
                  <el-table-column prop="status" label="状态" width="90" />
                  <el-table-column prop="hours" label="已超期(h)" width="100" align="right" />
                </el-table>
              </div>
            </div>

            <!--
              按任务分类分布（docs/22 §4.5.2，「报告中心」落点）。
              口径由后端在生成报告时**快照**进 `stats_json.tasks.by_category`（历史报告不漂移），
              后端没返回这项时整块不渲染（不造假数据、不显示空表）。
              ⚠️ 2026-12-09 用户要求**隐藏**（"没用"）：只加 `SHOW_CATEGORY_DIST` 开关，实现与后端快照全保留。
            -->
            <div v-if="SHOW_CATEGORY_DIST && byCategory.length" class="ops-panel">
              <div class="ops-title">
                按任务分类分布
                <el-tooltip placement="top">
                  <template #content>
                    统计口径与任务列表一致（本期新建 ∪ 本期关闭 ∪ 本期有处理动作），
                    按任务当前分类分组；报告生成时快照，历史报告不会因分类调整而变
                  </template>
                  <el-icon class="text-3"><InfoFilled /></el-icon>
                </el-tooltip>
              </div>
              <div class="cat-dist">
                <el-table :data="byCategory" size="small" class="cat-dist-table">
                  <el-table-column prop="category_path" label="任务分类" min-width="180">
                    <template #default="{ row }">{{ row.category_path || row.category_name || '未分类' }}</template>
                  </el-table-column>
                  <el-table-column prop="total" label="任务数" width="90" align="right" />
                  <el-table-column label="占比" width="90" align="right">
                    <template #default="{ row }">{{ ((row.ratio ?? 0) * 100).toFixed(0) }}%</template>
                  </el-table-column>
                  <el-table-column label="未闭环" width="86" align="right">
                    <template #default="{ row }">{{ row.active ?? '-' }}</template>
                  </el-table-column>
                  <el-table-column label="平均处理时长" width="120" align="right">
                    <template #default="{ row }">
                      {{ row.avg_hours == null ? '-' : `${Number(row.avg_hours).toFixed(1)} h` }}
                    </template>
                  </el-table-column>
                </el-table>
                <!-- 饼图：直接用 CSS conic-gradient，避免为一张小图引入额外图表实例 -->
                <div class="cat-pie-wrap">
                  <div class="cat-pie" :style="{ background: pieBackground }" />
                  <div class="cat-legend">
                    <div v-for="(c, i) in byCategory.slice(0, 8)" :key="c.category_id ?? i" class="legend-row">
                      <span class="legend-dot" :style="{ background: PIE_COLORS[i % PIE_COLORS.length] }" />
                      <span class="legend-name ellipsis">{{ c.category_path || c.category_name || '未分类' }}</span>
                      <span class="text-3 legend-num">{{ c.total }}</span>
                    </div>
                  </div>
                </div>
              </div>
            </div>
            <article class="md-preview" v-html="renderedHtml" />
          </div>
        </template>
      </section>
    </div>

    <!-- 生成报告 -->
    <el-dialog v-model="genVisible" title="生成报告" width="560px">
      <el-form :model="genForm" label-width="96px">
        <el-form-item label="报告类型">
          <el-radio-group v-model="genForm.report_type" @change="onTypeChange">
            <el-radio-button value="weekly">周报</el-radio-button>
            <el-radio-button value="monthly">月报</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="统计范围">
          <el-select v-model="genForm.scope_type" style="width: 100%" @change="onScopeChange">
            <el-option v-for="s in scopeOptions" :key="s.value" :label="s.label" :value="s.value" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="genForm.scope_type === 'user'" label="成员">
          <el-select v-model="genForm.scope_id" filterable style="width: 100%" placeholder="选择成员">
            <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="genForm.scope_type === 'project'" label="专项">
          <el-select v-model="genForm.scope_id" filterable style="width: 100%" placeholder="选择专项">
            <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item :label="genForm.report_type === 'weekly' ? '统计周' : '统计月'">
          <el-date-picker
            v-model="genForm.period"
            :type="genForm.report_type === 'weekly' ? 'week' : 'month'"
            :format="genForm.report_type === 'weekly' ? 'YYYY 第 ww 周' : 'YYYY 年 MM 月'"
            placeholder="选择周期（默认上一周期）"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="AI 撰写">
          <el-switch v-model="genForm.use_ai" />
          <span class="text-3" style="margin-left: 8px; font-size: 12px">AI 不可用时仅生成统计部分</span>
        </el-form-item>
      </el-form>
      <el-alert type="info" :closable="false" show-icon>
        统计口径：巡检覆盖率 / 采集成功率 / 新增预警 / 闭环率 / MTTA·MTTR / 任务统计 / Top 问题资源。
      </el-alert>
      <template #footer>
        <el-button @click="genVisible = false">取消</el-button>
        <el-button type="primary" :loading="generating" @click="doGenerate">开始生成</el-button>
      </template>
    </el-dialog>
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowDown, Download, Plus, Refresh, InfoFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'

import { get, http, post } from '@/api/http'
import { fetchUserOptions, type UserOption } from '@/api/users'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import { REPORT_SCOPES, REPORT_STATUS, REPORT_TYPES, labelOf, typeOf } from '@/utils/constants'
import { fmtCompact, fmtTime } from '@/utils/format'

/**
 * 报告中心（docs/10 §9 / docs/07 §8）
 * - GET  /reports?report_type=&page=&page_size=  列表（按时间倒序）
 * - GET  /reports/{id}                           详情（含 content_md 与 stats_json）
 * - POST /reports                                手动生成 {report_type, scope_type, scope_id, period_start, period_end, use_ai}
 * - GET  /reports/{id}/export?format=md|html     导出
 */
interface Report {
  id: number
  report_type: string
  period_start?: string
  period_end?: string
  scope_type?: string
  scope_id?: number
  scope_name?: string
  title?: string
  content_md?: string
  content_html?: string
  stats_json?: Record<string, any>
  status?: string
  ai_generated?: number | boolean
  created_by_name?: string
  created_at?: string
  error?: string
}

const route = useRoute()
const listLoading = ref(false)
const detailLoading = ref(false)
const reports = ref<Report[]>([])
const total = ref(0)
const page = ref(1)
const typeFilter = ref<string>((route.query.type as string) || '')
const current = ref<Report | null>(null)
const genVisible = ref(false)
const generating = ref(false)
const users = ref<UserOption[]>([])
const projects = ref<any[]>([])

const genForm = reactive<any>({ report_type: 'weekly', scope_type: 'user', scope_id: undefined, period: null, use_ai: true })

const scopeOptions = computed(() => {
  // 有团队/全部权限才展示团队与全体
  const all = REPORT_SCOPES
  return all
})

const renderedHtml = computed(() => {
  if (current.value?.content_html) return current.value.content_html
  return simpleMarkdown(current.value?.content_md || '')
})

/** 运维任务专项卡片（docs/18 §16.4，字段来自后端 stats_json.ops_task） */
const opsCard = computed(() => {
  const ops = current.value?.stats_json?.ops_task
  if (!ops || typeof ops !== 'object') return null
  if (!(ops.reported || ops.closed || ops.open)) return null
  const h = (v: any) => (v == null ? '-' : `${Number(v).toFixed(1)} 小时`)
  return {
    items: [
      { label: '本期新提出', value: String(ops.reported ?? 0) },
      { label: '本期已关闭', value: String(ops.closed ?? 0) },
      { label: '期末未关闭', value: String(ops.open ?? 0) },
      { label: '平均响应时长', value: h(ops.avg_response_hours) },
      { label: '平均处理时长', value: h(ops.avg_handle_hours) },
      { label: '打回率', value: `${((ops.reject_rate || 0) * 100).toFixed(1)}%` },
    ],
    byOrg: ops.by_reporter_org || [],
    overdue: ops.overdue_list || [],
  }
})

/**
 * 是否显示报告里的「按任务分类分布」。
 *
 * 2026-12-09 用户要求隐藏（"没用"）：**只关入口、不删实现**——后端 `stats_json.tasks.by_category`
 * 快照、`byCategory` / 饼图 / 表格样式全部保留，改回 `true` 即可恢复。
 */
const SHOW_CATEGORY_DIST = false

/**
 * 「按任务分类分布」（docs/22 §4.5.2）：口径由后端在生成报告时快照进 `stats_json.tasks.by_category`。
 * 后端尚未返回该字段时返回空数组 → 整块不渲染（**不造假数据、不显示空表**）。
 */
interface CategoryDistRow {
  category_id?: number
  category_path?: string
  category_name?: string
  total: number
  active?: number
  closed?: number
  overdue?: number
  ratio?: number
  avg_hours?: number | null
}

const PIE_COLORS = ['#2F6BFF', '#F59E0B', '#16A34A', '#DC2626', '#8B5CF6', '#0EA5E9', '#EC4899', '#64748B']

const byCategory = computed<CategoryDistRow[]>(() => {
  const t = current.value?.stats_json?.tasks
  const raw = t?.by_category || current.value?.stats_json?.by_category
  if (!Array.isArray(raw) || !raw.length) return []
  const rows = raw
    .map((r: any) => ({
      category_id: r.category_id,
      category_path: r.category_path || r.category_name || '',
      category_name: r.category_name || '',
      total: Number(r.total || r.count || 0),
      active: r.active ?? r.open ?? undefined,
      closed: r.closed ?? undefined,
      overdue: r.overdue ?? undefined,
      ratio: r.ratio ?? undefined,
      avg_hours: r.avg_hours ?? r.avg_handle_hours ?? null,
    }))
    .filter((r) => r.total > 0 || r.category_path)
  // 后端没给 ratio 时前端补算（仅展示用，不改口径）
  const sum = rows.reduce((n, r) => n + r.total, 0)
  return rows
    .map((r) => ({ ...r, ratio: r.ratio ?? (sum ? r.total / sum : 0) }))
    .sort((a, b) => b.total - a.total)
})

/** 饼图背景：conic-gradient 按占比拼色 */
const pieBackground = computed(() => {
  const rows = byCategory.value
  const total = rows.reduce((n, r) => n + r.total, 0) || 1
  let acc = 0
  const stops: string[] = []
  rows.forEach((r, i) => {
    const start = (acc / total) * 100
    acc += r.total
    const end = (acc / total) * 100
    const color = PIE_COLORS[i % PIE_COLORS.length]
    stops.push(`${color} ${start.toFixed(2)}% ${end.toFixed(2)}%`)
  })
  return `conic-gradient(${stops.join(',')})`
})

const statsCards = computed(() => {
  const s = current.value?.stats_json
  if (!s || typeof s !== 'object') return []
  const pick: { key: string; label: string; fmt?: (v: any) => string }[] = [
    { key: 'inspect_coverage', label: '巡检覆盖率', fmt: (v) => `${(Number(v) * 100).toFixed(1)}%` },
    { key: 'collect_success_rate', label: '采集成功率', fmt: (v) => `${(Number(v) * 100).toFixed(1)}%` },
    { key: 'new_alerts', label: '新增预警' },
    { key: 'close_rate', label: '预警闭环率', fmt: (v) => `${(Number(v) * 100).toFixed(1)}%` },
    { key: 'mtta_min', label: 'MTTA(分)', fmt: (v) => String(Math.round(Number(v))) },
    { key: 'mttr_min', label: 'MTTR(分)', fmt: (v) => String(Math.round(Number(v))) },
    { key: 'tasks_created', label: '新建任务' },
    { key: 'tasks_resolved', label: '完成任务' },
    { key: 'tasks_overdue', label: '超期任务' },
  ]
  return pick
    .filter((p) => s[p.key] !== undefined && s[p.key] !== null)
    .slice(0, 6)
    .map((p) => ({ label: p.label, value: p.fmt ? p.fmt(s[p.key]) : fmtCompact(Number(s[p.key])) }))
})

/* ------------------------------------------------------------------ 工具 */
function fmtPeriod(r: Report) {
  if (!r.period_start) return '-'
  const start = String(r.period_start).slice(0, 10)
  const end = r.period_end ? String(r.period_end).slice(0, 10) : ''
  return end && end !== start ? `${start} ~ ${end}` : start
}

function defaultTitle(r: Report) {
  return `${labelOf(REPORT_TYPES, r.report_type)} ${fmtPeriod(r)}`
}

function esc(s: string) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}
function inlineMd(s: string) {
  return esc(s)
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/!\[([^\]]*)\]\(([^)]+)\)/g, '<img alt="$1" src="$2" />')
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
}
function simpleMarkdown(md: string) {
  if (!md) return '<p class="text-3" style="padding:24px 0">报告内容为空</p>'
  const out: string[] = []
  let inCode = false
  let inList = false
  let inTable = false
  for (const raw of md.replace(/\r\n/g, '\n').split('\n')) {
    const line = raw
    if (line.trim().startsWith('```')) {
      if (inList) { out.push('</ul>'); inList = false }
      if (inTable) { out.push('</tbody></table>'); inTable = false }
      out.push(inCode ? '</code></pre>' : '<pre><code>')
      inCode = !inCode
      continue
    }
    if (inCode) { out.push(esc(line)); continue }
    if (/^\s*---\s*$/.test(line)) { out.push('<hr/>'); continue }
    const h = line.match(/^(#{1,6})\s+(.*)$/)
    if (h) {
      if (inList) { out.push('</ul>'); inList = false }
      out.push(`<h${h[1].length}>${inlineMd(h[2])}</h${h[1].length}>`)
      continue
    }
    if (/^\s*\|.*\|\s*$/.test(line)) {
      if (/^\s*\|[\s:|-]+\|\s*$/.test(line)) continue
      const cells = line.trim().replace(/^\||\|$/g, '').split('|').map((c) => inlineMd(c.trim()))
      if (!inTable) { out.push('<table><tbody>'); inTable = true }
      out.push(`<tr>${cells.map((c) => `<td>${c}</td>`).join('')}</tr>`)
      continue
    } else if (inTable) { out.push('</tbody></table>'); inTable = false }
    if (/^\s*([-*]|\d+\.)\s+/.test(line)) {
      if (!inList) { out.push('<ul>'); inList = true }
      out.push(`<li>${inlineMd(line.replace(/^\s*([-*]|\d+\.)\s+/, ''))}</li>`)
      continue
    }
    if (inList) { out.push('</ul>'); inList = false }
    if (line.startsWith('>')) { out.push(`<blockquote>${inlineMd(line.replace(/^>\s?/, ''))}</blockquote>`); continue }
    if (!line.trim()) { out.push(''); continue }
    out.push(`<p>${inlineMd(line)}</p>`)
  }
  if (inCode) out.push('</code></pre>')
  if (inList) out.push('</ul>')
  if (inTable) out.push('</tbody></table>')
  return out.join('\n')
}

/* ------------------------------------------------------------------ 列表 */
async function loadList(append = false) {
  listLoading.value = true
  try {
    if (!append) page.value = 1
    const params: Record<string, any> = { page: page.value, page_size: 30, sort: '-created_at' }
    if (typeFilter.value) params.report_type = typeFilter.value
    const res = await get<any>('/reports', params).catch(() => ({ items: [], total: 0 }))
    const items = res.items || (Array.isArray(res) ? res : [])
    reports.value = append ? [...reports.value, ...items] : items
    total.value = res.total ?? items.length
    if (!current.value && reports.value.length) await select(reports.value[0])
  } finally {
    listLoading.value = false
  }
}

function reload() {
  current.value = null
  return loadList()
}

async function loadMore() {
  page.value += 1
  await loadList(true)
}

async function select(r: Report) {
  current.value = r
  if (route.query.id !== String(r.id)) {
    // 不改变路由，避免刷新列表
  }
  await loadDetail(r.id)
}

async function loadDetail(id: number) {
  detailLoading.value = true
  try {
    const res = await get<Report>(`/reports/${id}`, undefined, true).catch(() => null)
    if (res) current.value = { ...current.value, ...res }
  } finally {
    detailLoading.value = false
  }
}

/* ------------------------------------------------------------------ 导出 */
async function doExport(format: string) {
  if (!current.value) return
  const id = current.value.id
  try {
    const resp = await http.get(`/reports/${id}/export`, { params: { format }, responseType: 'blob' })
    const blob = new Blob([resp.data as any], {
      type: format === 'html' ? 'text/html;charset=utf-8' : 'text/markdown;charset=utf-8',
    })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `${current.value.title || `report-${id}`}.${format}`
    a.click()
    URL.revokeObjectURL(a.href)
    ElMessage.success('已开始下载')
  } catch {
    // 后端未就绪：前端本地导出兜底
    const md = current.value.content_md || ''
    if (!md) {
      ElMessage.error('导出失败：暂无内容')
      return
    }
    const content = format === 'html' ? `<html><head><meta charset="utf-8"><title>${current.value.title || ''}</title></head><body>${renderedHtml.value}</body></html>` : md
    const blob = new Blob([content], { type: format === 'html' ? 'text/html;charset=utf-8' : 'text/markdown;charset=utf-8' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `${current.value.title || `report-${id}`}.${format}`
    a.click()
    URL.revokeObjectURL(a.href)
    ElMessage.warning('服务端导出不可用，已使用本地导出')
  }
}

/* ------------------------------------------------------------------ 生成 */
function openGenerate() {
  genForm.period = null
  genVisible.value = true
}

function onTypeChange() {
  genForm.period = null
}

function onScopeChange() {
  genForm.scope_id = undefined
}

function periodRange(): { from?: string; to?: string } {
  const p = genForm.period
  if (!p) return {}
  const d = new Date(p)
  if (genForm.report_type === 'weekly') {
    // 周一为一周开始
    const day = d.getDay() || 7
    const start = new Date(d)
    start.setDate(d.getDate() - day + 1)
    const end = new Date(start)
    end.setDate(start.getDate() + 6)
    return { from: fmtDay(start), to: fmtDay(end) }
  }
  const start = new Date(d.getFullYear(), d.getMonth(), 1)
  const end = new Date(d.getFullYear(), d.getMonth() + 1, 0)
  return { from: fmtDay(start), to: fmtDay(end) }
}

function fmtDay(d: Date) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

async function doGenerate() {
  if (genForm.scope_type !== 'all' && genForm.scope_type !== 'team' && !genForm.scope_id && genForm.scope_type !== 'user') {
    ElMessage.warning('请选择范围对象')
    return
  }
  generating.value = true
  try {
    const range = periodRange()
    const payload: Record<string, any> = {
      report_type: genForm.report_type,
      scope_type: genForm.scope_type,
      scope_id: genForm.scope_id || null,
      use_ai: genForm.use_ai,
      ...range,
    }
    const res = await post<any>('/reports', payload)
    genVisible.value = false
    ElMessage.success(res?.status === 'generating' ? '报告生成中，稍后刷新查看' : '报告已生成')
    await loadList()
    const newId = res?.id || res?.report_id
    if (newId) {
      const found = reports.value.find((r) => r.id === newId)
      if (found) await select(found)
      else await select({ id: newId, report_type: genForm.report_type } as Report)
    }
  } catch {
    /* 拦截器已提示 */
  } finally {
    generating.value = false
  }
}

onMounted(async () => {
  await loadList()
  if (route.query.id) {
    const id = Number(route.query.id)
    const found = reports.value.find((r) => r.id === id)
    await select(found || ({ id } as Report))
  }
  users.value = await fetchUserOptions()
  projects.value = await get<any>('/projects', { page: 1, page_size: 100 }, true)
    .then((r: any) => r?.items || (Array.isArray(r) ? r : []))
    .catch(() => [])
})
</script>

<style scoped lang="scss">
.report-layout {
  display: grid;
  grid-template-columns: 320px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

/* 左列表 */
.list-panel { padding: 0; display: flex; flex-direction: column; position: sticky; top: 72px; max-height: calc(100vh - 88px); }
.list-head { padding: 12px; border-bottom: 1px solid var(--dsj-border); }
.list-scroll { flex: 1; min-height: 0; }
.report-item {
  padding: 11px 14px;
  border-bottom: 1px solid #f1f3f6;
  cursor: pointer;
  border-left: 3px solid transparent;
  transition: background 0.12s;
  &:hover { background: #f8fafc; }
  &.active { background: #f0f5ff; border-left-color: var(--dsj-primary); }
  .ri-top { display: flex; align-items: center; gap: 8px; }
  .ri-type {
    flex: none;
    font-size: 11px;
    padding: 1px 6px;
    border-radius: 3px;
    font-weight: 600;
    &.weekly { background: #eef3ff; color: #2f6bff; }
    &.monthly { background: #fff7e6; color: #b45309; }
  }
  .ri-title { font-size: 13px; font-weight: 500; color: var(--dsj-text-1); }
  .ri-meta { display: flex; justify-content: space-between; align-items: center; margin-top: 5px; font-size: 12px; color: var(--dsj-text-3); }
  .ri-right { display: inline-flex; align-items: center; gap: 6px; }
  .ri-scope { font-size: 12px; margin-top: 3px; }
}
.list-more { padding: 8px; text-align: center; border-top: 1px solid var(--dsj-border); }

/* 右详情 */
.detail-panel { min-height: calc(100vh - 96px); }
.detail-empty { padding: 80px 0; }
.detail-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--dsj-border);
  .dh-sub { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12px; }
  .dh-title { font-size: 19px; font-weight: 600; margin: 8px 0 6px; color: var(--dsj-text-1); }
  .dh-meta { display: flex; gap: 18px; flex-wrap: wrap; font-size: 12px; }
  .dh-ops { display: flex; gap: 8px; flex: none; }
}
.detail-body { padding-top: 16px; }
.stats-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(120px, 1fr));
  gap: 10px;
  margin-bottom: 20px;
  .sg-item {
    border: 1px solid var(--dsj-border);
    border-radius: 6px;
    padding: 10px 12px;
    background: #fafbfc;
    .k { font-size: 12px; color: var(--dsj-text-3); }
    .v { font-size: 19px; font-weight: 600; margin-top: 2px; color: var(--dsj-text-1); }
  }
}
.md-preview {
  font-size: 14px;
  line-height: 1.8;
  color: var(--dsj-text-2);
  :deep(h1) { font-size: 21px; color: var(--dsj-text-1); margin: 26px 0 12px; }
  :deep(h2) { font-size: 17px; color: var(--dsj-text-1); margin: 26px 0 10px; padding-bottom: 6px; border-bottom: 1px solid var(--dsj-border); }
  :deep(h3) { font-size: 15px; color: var(--dsj-text-1); margin: 18px 0 8px; }
  :deep(p) { margin: 0 0 10px; }
  :deep(ul), :deep(ol) { padding-left: 22px; margin: 0 0 12px; }
  :deep(blockquote) { margin: 10px 0; padding: 8px 14px; border-left: 3px solid #c7d7ff; background: #f7f9ff; }
  :deep(table) { width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 13px; }
  :deep(th), :deep(td) { border: 1px solid var(--dsj-border); padding: 7px 10px; text-align: left; }
  :deep(th) { background: #fafbfc; font-weight: 600; }
  :deep(code) { background: #f3f5f8; padding: 1px 5px; border-radius: 3px; font-size: 12.5px; }
  :deep(pre) { background: #f6f8fa; padding: 12px; border-radius: 6px; overflow: auto; }
  :deep(hr) { border: none; border-top: 1px solid var(--dsj-border); margin: 20px 0; }
}
@media (max-width: 1100px) {
  .report-layout { grid-template-columns: 1fr; }
  .list-panel { position: static; max-height: 360px; }
}

.ops-panel {
  margin: 12px 0 16px;
  padding: 12px 16px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 8px;
  background: var(--el-fill-color-lighter, #fafafa);
}

.ops-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 10px;
}

/* 按任务分类分布（docs/22 §4.5.2）：表格 + 饼图并排，窄屏自动堆叠 */
.cat-dist {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 260px;
  gap: 16px;
  align-items: start;
}
.cat-dist-table { background: #fff; border-radius: 6px; }
.cat-pie-wrap {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}
.cat-pie {
  width: 132px;
  height: 132px;
  border-radius: 50%;
  /* 白色内环做成"甜甜圈"，比整饼更易读数 */
  -webkit-mask: radial-gradient(circle at center, transparent 44%, #000 45%);
  mask: radial-gradient(circle at center, transparent 44%, #000 45%);
}
.cat-legend {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.legend-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  min-width: 0;
}
.legend-dot {
  flex: 0 0 auto;
  width: 8px;
  height: 8px;
  border-radius: 2px;
}
.legend-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.legend-num { flex: 0 0 auto; font-variant-numeric: tabular-nums; }
@media (max-width: 1000px) {
  .cat-dist { grid-template-columns: 1fr; }
  .cat-pie-wrap { flex-direction: row; }
}

.ops-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
  gap: 8px;
}

.ops-item {
  background: var(--el-bg-color, #fff);
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 6px;
  padding: 8px 10px;
}

.ops-item .k {
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
}

.ops-item .v {
  font-size: 16px;
  font-weight: 600;
  margin-top: 2px;
}

.ops-sub {
  margin-top: 12px;
}

.ops-sub-title {
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
  margin-bottom: 6px;
}
</style>
