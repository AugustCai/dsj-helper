<template>
  <PageContainer title="报告中心" sub="每周自动生成个人周报；可重新生成、在线编辑、整篇复制">
    <template #actions>
      <el-button :icon="Refresh" :loading="listLoading" @click="loadAll">刷新</el-button>
      <el-button type="primary" :icon="Plus" @click="openGenerate">生成我的周报</el-button>
    </template>

    <!-- 调度说明（F1：把"什么时候自动生成/生成哪一周"讲清楚；时间来自后端，前端不自算） -->
    <el-alert v-if="schedule" type="info" :closable="false" show-icon class="sched-tip">
      <template #title>
        每周自动生成：<b>{{ schedule.cron_label }}</b>
        · 生成 <b>本周（周一~周日）</b> 的周报
        <span class="text-3">（下次 {{ schedule.next_run_at_local }}，将生成 {{ schedule.next_period.start }} ~ {{ schedule.next_period.end }}）</span>
        <span class="text-3">· 由管理员在「系统管理 → 周报模板 → 生成设置」维护</span>
      </template>
    </el-alert>

    <!-- 批次进度 -->
    <ReportJobProgress :job="activeJob" @open="openJobDetail" @retried="loadAll" />

    <!--
      布局（2026-12-12 用户要求）：**先看列表、点进去看全文**，不再是左右分栏。
      周报是正文型内容（大段文字 + 表格），右侧栏被挤到 600px 宽时读起来很难受；
      改成整宽列表 → 点进去整宽正文，符合"读文档"的直觉。
    -->
    <div v-show="viewMode === 'list'" class="list-view">
      <div class="card list-card">
        <div class="list-head">
          <div class="lh-left">
            <el-radio-group v-model="scope" size="small" @change="reload()">
              <el-radio-button value="mine">我的周报</el-radio-button>
              <el-radio-button v-if="canViewAll" value="all">全部周报</el-radio-button>
            </el-radio-group>
            <el-select
              v-model="statusFilter"
              size="small"
              placeholder="全部状态"
              clearable
              style="width: 120px"
              @change="reload()"
            >
              <el-option v-for="s in REPORT_STATUS" :key="s.value" :label="s.label" :value="s.value" />
            </el-select>
          </div>
          <span class="text-3 lh-count">共 {{ total }} 份</span>
        </div>

        <el-skeleton v-if="listLoading && !reports.length" :rows="8" animated style="padding: 16px" />

        <EmptyState v-else-if="!reports.length" description="还没有周报">
          <el-button type="primary" size="small" @click="openGenerate">生成本周周报</el-button>
        </EmptyState>

        <!-- 列表用表格：整宽下信息密度更高，"点进去看全文"也更明确 -->
        <el-table v-else :data="reports" class="report-table" @row-click="onRowOpen">
          <el-table-column label="周次" min-width="200">
            <template #default="{ row }">
              <div class="cell-week">
                <span class="week-label">{{ row.period_label || '-' }}</span>
                <span class="text-3 week-range">{{ row.period_range }}</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column v-if="scope === 'all'" prop="user_name" label="报告人" width="110" />
          <el-table-column label="状态" width="150">
            <template #default="{ row }">
              <el-tag size="small" :type="(typeOf(REPORT_STATUS, row.status) || 'info') as any" effect="plain">
                {{ labelOf(REPORT_STATUS, row.status) || row.status }}
              </el-tag>
              <el-tag v-if="row.is_edited" size="small" type="warning" effect="plain" style="margin-left: 4px">已编辑</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="本周完成" width="100" align="right">
            <template #default="{ row }">
              <b>{{ row.done_count || 0 }}</b> <span class="text-3">项</span>
            </template>
          </el-table-column>
          <el-table-column label="生成时间" width="150">
            <template #default="{ row }">
              <span class="text-3">{{ fmtTime(row.finished_at || row.created_at, 'YYYY-MM-DD HH:mm') }}</span>
            </template>
          </el-table-column>
          <el-table-column label="" width="110" align="right">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click.stop="openReport(row as Report)">查看全文</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div v-if="total > reports.length" class="list-more">
          <el-button link type="primary" size="small" :loading="listLoading" @click="loadMore">
            加载更多（{{ reports.length }}/{{ total }}）
          </el-button>
        </div>
      </div>
    </div>

    <!-- 详情页：整宽正文 -->
    <div v-show="viewMode === 'detail'" class="detail-view">
      <div v-if="!current" class="card detail-empty">
        <EmptyState description="请选择一份周报">
          <el-button size="small" @click="backToList">返回列表</el-button>
        </EmptyState>
      </div>

      <section v-else class="card detail-panel">
        <template v-if="current">
          <div class="detail-head">
            <div class="dh-main">
              <div class="dh-sub">
                <el-button link type="primary" size="small" :icon="ArrowLeft" @click="backToList">返回列表</el-button>
                <el-tag size="small" type="primary" effect="plain">周报</el-tag>
                <span class="text-3">
                  {{ current.period_label }}<template v-if="current.period_range">（{{ current.period_range }}）</template>
                </span>
                <el-tag size="small" :type="statusMeta(current).type as any" effect="plain">{{ statusMeta(current).label }}</el-tag>
                <el-tag v-if="current.is_edited" size="small" type="warning" effect="plain">已编辑</el-tag>
                <el-tag v-if="current.ai_degraded" size="small" type="info" effect="plain">
                  <el-tooltip content="AI 未产出内容，仅「本周工作总结」是占位句，其余章节完整" placement="top">
                    <span>AI 总结未生成</span>
                  </el-tooltip>
                </el-tag>
              </div>
              <h2 class="dh-title">{{ current.title || defaultTitle(current) }}</h2>
              <div class="dh-meta text-3">
                <span v-if="current.user_name">报告人：{{ current.user_name }}</span>
                <span>本周完成：{{ current.done_count || 0 }} 项</span>
                <span v-if="current.finished_at">生成于：{{ fmtTime(current.finished_at) }}</span>
                <span v-if="current.template_version">模板 v{{ current.template_version }}</span>
              </div>
            </div>
            <div class="dh-ops">
              <el-button
                v-if="editing"
                size="small"
                @click="cancelEdit"
              >
                取消编辑
              </el-button>
              <template v-else>
                <el-button
                  v-if="canRegenerate"
                  size="small"
                  :loading="regenerating"
                  :icon="Refresh"
                  @click="onRegenerate"
                >
                  重新生成
                </el-button>
                <el-button v-if="canEdit" size="small" type="primary" :icon="Edit" @click="startEdit">编辑</el-button>
              </template>
              <el-button v-if="!editing" size="small" type="primary" plain :icon="DocumentCopy" :loading="copying" @click="copyAll">
                复制全文
              </el-button>
              <el-button
                v-if="!editing && current.content_md"
                size="small"
                :icon="Share"
                :loading="qrcodeLoading"
                @click="openQrcode"
              >
                二维码
              </el-button>
              <el-dropdown v-if="!editing && current.content_md" trigger="click" @command="doExport">
                <el-button size="small" :icon="Download">
                  导出 <el-icon style="margin-left: 2px"><ArrowDown /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="md">导出 Markdown (.md)</el-dropdown-item>
                    <el-dropdown-item command="txt">导出纯文本 (.txt)</el-dropdown-item>
                    <el-dropdown-item command="html">导出 HTML (.html)</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
              <el-button v-if="editing" size="small" type="primary" :loading="saving" @click="saveEdit">保存</el-button>
            </div>
          </div>

          <!-- 状态条 -->
          <el-alert v-if="isPending" type="info" :closable="false" show-icon class="mb12">
            <template #title>
              {{ current.queue_status === 'queued'
                ? `已进入生成队列（第 ${current.queue_position || '-'} 位），完成后自动刷新`
                : `正在生成：${stageLabel}` }}
            </template>
          </el-alert>
          <el-alert v-if="current.status === 'failed'" type="error" :closable="false" show-icon class="mb12">
            <template #title>
              生成失败：{{ current.error_msg || '未知原因' }}
              <span v-if="current.error_code" class="text-3">（{{ current.error_code }}）</span>
            </template>
          </el-alert>
          <el-alert
            v-if="current.missing_sections?.length"
            type="warning"
            :closable="false"
            show-icon
            class="mb12"
            :title="`待补充：${current.missing_sections.join('、')}（带 * 的必填章节）`"
          />
          <el-alert
            v-if="current.is_edited"
            type="success"
            :closable="false"
            show-icon
            class="mb12"
            title="这份周报已被本人编辑过；点「重新生成」只会更新系统数据，**不会覆盖**你的编辑内容"
          />

          <div v-if="detailLoading" class="detail-body"><el-skeleton :rows="12" animated /></div>

          <!-- 编辑模式 -->
          <div v-else-if="editing" class="detail-body">
            <div class="edit-tip text-3">
              按章节填写（推荐）：日期与正文四段都由系统按任务自动生成（「难题与痛点」取耗时较长任务的最后处理记录），可以逐段修改。
              <el-button link type="primary" size="small" @click="toggleSource">
                {{ sourceMode ? '切换为按章节填写' : '切换为源码编辑' }}
              </el-button>
            </div>

            <template v-if="!sourceMode">
              <div class="section-block readonly">
                <div class="sb-title">工作周报日期</div>
                <div class="sb-body">{{ current.period_label }}（{{ current.period_range }}）</div>
              </div>
              <div class="section-block">
                <div class="sb-title">
                  本周完成工作
                  <span class="text-3 req-help">系统从已完成/关闭的任务汇总，可改</span>
                </div>
                <el-input v-model="form.done_summary" type="textarea" :rows="4" />
              </div>
              <div class="section-block">
                <div class="sb-title">
                  下周工作计划
                  <span class="text-3 req-help">系统从进行中的任务自动生成，可改</span>
                </div>
                <el-input v-model="form.next_plan" type="textarea" :rows="4" />
              </div>
              <div class="section-block">
                <div class="sb-title">
                  本周工作总结
                  <span class="text-3 req-help">按进度 / 角色 / 专项三个维度生成，可改</span>
                </div>
                <el-input v-model="form.weekly_summary" type="textarea" :rows="8" />
              </div>
              <div class="section-block">
                <div class="sb-title">
                  本周工作中遇到的难题与痛点 <span class="req">*</span>
                  <span class="text-3 req-help">系统自动取耗时较长任务的最后处理记录，可改</span>
                </div>
                <el-input v-model="form.pain_points" type="textarea" :rows="3" />
              </div>
            </template>

            <MarkdownEditor v-else v-model="form.content_md" height="560px" />
          </div>

          <!-- 只读模式：只显示生成的周报正文（用户 2026-12-12 反馈：不单独列「本周任务明细」表） -->
          <div v-else class="detail-body">
            <div v-if="current.sections?.length" class="section-badges">
              <span v-for="s in current.sections" :key="s.key" class="sb-badge">
                {{ s.title }}
                <el-tag size="small" :type="sourceMeta(s.source).type as any" effect="plain">
                  {{ sourceMeta(s.source).label }}
                </el-tag>
                <span v-if="s.required" class="req">*</span>
              </span>
            </div>

            <article class="md-preview">
              <MarkdownView :content="current.content_md || ''" />
            </article>
          </div>
        </template>
      </section>
    </div>

    <!-- 「生成我的周报」弹窗 -->
    <el-dialog v-model="genVisible" title="生成我的周报" width="520px">
      <el-form label-width="96px">
        <el-form-item label="周次">
          <el-select v-model="genWeek" style="width: 100%">
            <el-option v-for="w in weekOptions" :key="w.value" :label="w.label" :value="w.value" />
          </el-select>
        </el-form-item>
      </el-form>
      <el-alert type="info" :closable="false" show-icon>
        生成在**后台排队**进行（不阻塞页面），可在顶部进度条查看。「本周」与过去 8 周都可以生成；未来周不可选。
      </el-alert>
      <template #footer>
        <el-button @click="genVisible = false">取消</el-button>
        <el-button type="primary" :loading="generating" @click="doGenerate">开始生成</el-button>
      </template>
    </el-dialog>

    <!-- 批次明细抽屉 -->
    <el-drawer v-model="jobDrawer" title="生成批次明细" size="560px">
      <template v-if="jobDetail">
        <div class="job-detail-head text-3">
          {{ jobDetail.period_start }} ~ {{ jobDetail.period_end }} ·
          {{ jobDetail.trigger === 'cron' ? '系统自动' : jobDetail.trigger === 'cli' ? '命令行' : '手动' }} ·
          成功 {{ jobDetail.succeeded }} / 失败 {{ jobDetail.failed }} / 共 {{ jobDetail.total }}
        </div>
        <el-table :data="jobDetail.items || []" size="small" style="margin-top: 10px">
          <el-table-column prop="user_name" label="报告人" width="110" />
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag size="small" :type="(typeOf(REPORT_STATUS, row.status) || 'info') as any" effect="plain">
                {{ labelOf(REPORT_STATUS, row.status) || row.status }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="原因" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">
              <span :class="{ 'text-3': !row.error_msg }">{{ row.error_msg || (row.status === 'success' ? '—' : '') }}</span>
            </template>
          </el-table-column>
        </el-table>
      </template>
      <el-skeleton v-else :rows="6" animated />
    </el-drawer>

    <!-- 手动复制兜底（内网 HTTP 下 clipboard API 不可用的最终手段） -->
    <el-dialog v-model="manualCopyVisible" title="请手动复制（Ctrl+C）" width="620px">
      <el-alert type="warning" :closable="false" show-icon style="margin-bottom: 10px">
        当前浏览器不允许自动复制，请在下面文本框里全选后按 Ctrl+C。
      </el-alert>
      <el-input v-model="manualCopyText" type="textarea" :rows="16" readonly />
    </el-dialog>

    <!-- 周报二维码：按模块（章节）分别生成；可先改内容再重新生成（只影响二维码，不改周报正文） -->
    <el-dialog v-model="qrVisible" title="周报二维码（按模块生成）" width="560px" @closed="onQrClosed">
      <div v-if="qr && qr.sections.length" class="qr-wrap">
        <el-alert type="info" :closable="false" show-icon class="qr-hint">
          整篇内容较长时二维码会放不下，因此按周报的每个模块分别生成。可先在下面修改内容，再点「重新生成二维码」。
        </el-alert>
        <el-tabs v-model="qrActiveKey" class="qr-tabs">
          <el-tab-pane v-for="(sec, i) in qr.sections" :key="`${sec.title}-${i}`" :label="sec.title" :name="String(i)" />
        </el-tabs>
        <template v-if="qrActiveSection">
          <div v-if="qrDisplaySvg" class="qr-img" v-html="qrDisplaySvg" />
          <el-alert
            v-else
            type="warning"
            :closable="false"
            show-icon
            :title="qrActiveSection.over_capacity ? '该模块内容超过二维码容量，请删减下面内容后重新生成' : '暂无二维码'"
          />
          <div class="qr-title">{{ qrActiveSection.title }}</div>
          <div class="qr-tip text-3">
            手机扫码直接显示该模块纯文本内容（{{ qrDisplayBytes }} / {{ qrActiveSection.capacity }} 字节）
          </div>
          <el-alert v-if="qrDirty" type="warning" :closable="false" show-icon class="qr-dirty" title="文本已修改，当前二维码仍是上一次生成的内容，点「重新生成二维码」更新" />
          <el-input
            v-model="qrDraft"
            type="textarea"
            :rows="6"
            class="qr-text"
            placeholder="可在这里修改该模块内容后再生成二维码"
          />
          <div class="qr-ops">
            <el-button type="primary" size="small" :icon="Refresh" :loading="qrRegenerating" @click="regenerateQrcode">
              重新生成二维码
            </el-button>
            <el-button size="small" :icon="DocumentCopy" :disabled="!qrDisplayItem?.text" @click="copyQrText">
              复制文本
            </el-button>
            <el-button size="small" :icon="Download" :disabled="!qrDisplaySvg" @click="downloadQrSvg">
              下载二维码
            </el-button>
          </div>
        </template>
      </div>
      <el-empty v-else-if="qr" description="该周报没有可生成二维码的内容" :image-size="60" />
      <el-skeleton v-else :rows="6" animated />
    </el-dialog>
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowLeft, DocumentCopy, Download, Edit, Plus, Refresh, Share } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { del, get } from '@/api/http'
import {
  createReport,
  exportReportUrl,
  fetchJob,
  fetchJobs,
  fetchPlain,
  fetchReport,
  fetchReportQrcode,
  fetchReports,
  fetchSchedule,
  generateReportQrcode,
  plainFromMd,
  regenerateReport,
  resetReportContent,
  updateReportContent,
  type Report,
  type ReportJob,
  type ReportQrcode,
  type ReportQrcodeItem,
  type ReportScheduleInfo,
} from '@/api/report'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import MarkdownEditor from '@/components/markdown/MarkdownEditor.vue'
import MarkdownView from '@/components/markdown/MarkdownView.vue'
import ReportJobProgress from '@/components/report/ReportJobProgress.vue'
import { useAuthStore } from '@/stores/auth'
import { copyText } from '@/utils/clipboard'
import { REPORT_SECTION_SOURCE, REPORT_STAGES, REPORT_STATUS, labelOf, typeOf } from '@/utils/constants'
import { fmtTime } from '@/utils/format'

/**
 * 报告中心（docs/27 报告中心改版 · 个人周报）
 *
 * 关键约定：
 * - 生成一律**入队**（202），进度靠轮询 `GET /reports/jobs?status=active`；
 * - 「复制全文」拿的是**服务端转换好的纯文本**，本页只负责写剪贴板（`utils/clipboard.ts`）；
 * - 一切时间/周次文案都由后端给（`period_label` / `next_run_at_local`），前端不自己算；
 * - 轮询**离开页面即停**，且页面不可见时暂停（不无谓打请求）。
 */
const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const listLoading = ref(false)
const detailLoading = ref(false)
const reports = ref<Report[]>([])
const total = ref(0)
const page = ref(1)
const scope = ref<'mine' | 'all'>('mine')
const statusFilter = ref<string>('')
const current = ref<Report | null>(null)
const schedule = ref<ReportScheduleInfo | null>(null)
const activeJob = ref<ReportJob | null>(null)

/**
 * 视图模式（2026-12-12 用户要求：先看列表、点进去看全文）。
 * - `list`：整宽周报列表（表格）
 * - `detail`：整宽正文 + 操作按钮
 *
 * **为什么不用路由参数**：报告中心是单页查询，切列表/详情不需要 URL 变化，
 * 用本地状态更轻；但要支持浏览器后退 → 见 `backToList()` 的 history 处理。
 */
const viewMode = ref<'list' | 'detail'>('list')

const canViewAll = computed(() => auth.isAdmin || auth.has('report:view:all') || auth.has('report:view:team'))
const canEdit = computed(() => Boolean(current.value?.permissions?.can_edit))
const canRegenerate = computed(() => Boolean(current.value?.permissions?.can_regenerate))
const isPending = computed(() => ['queued', 'running'].includes(current.value?.queue_status || ''))
const stageLabel = computed(() => labelOf(REPORT_STAGES, current.value?.stage) || '正在生成')

// ---- 生成弹窗
const genVisible = ref(false)
const generating = ref(false)
const genWeek = ref<string>('')

// ---- 编辑
//
// v1.6（2026-12-12）：三段正文都由系统按规则生成（见后端 `report/narrative.py`），
// 编辑器里是**可改的多行文本**，不再是"系统只读表格 + 本人填两段"的旧形态。
const editing = ref(false)
const sourceMode = ref(false)
const saving = ref(false)
const regenerating = ref(false)
const copying = ref(false)
const form = reactive({
  content_md: '',
  done_summary: '',
  next_plan: '',
  weekly_summary: '',
  pain_points: '',
})

// ---- 批次抽屉 / 手动复制
const jobDrawer = ref(false)
const jobDetail = ref<ReportJob | null>(null)
const manualCopyVisible = ref(false)
const manualCopyText = ref('')

// ---- 二维码（按模块生成；可先改内容再重新生成）
const qrVisible = ref(false)
const qrcodeLoading = ref(false)
const qr = ref<ReportQrcode | null>(null)
const qrActiveKey = ref('0')
const qrDraft = ref('')
const qrResult = ref<ReportQrcodeItem | null>(null)
const qrRegenerating = ref(false)

/* ------------------------------------------------------------------ 工具 */
function statusMeta(r: Report) {
  // 编辑过但状态仍是 success → 文案用「已生成」+ 单独的「已编辑」标签
  return { label: labelOf(REPORT_STATUS, r.status) || r.status, type: typeOf(REPORT_STATUS, r.status) || 'info' }
}
function sourceMeta(source: string) {
  return REPORT_SECTION_SOURCE[source] || { label: source, type: 'info' }
}
function defaultTitle(r: Report) {
  return `周报 · ${r.period_label || ''}${r.period_range ? `（${r.period_range}）` : ''}`
}

/** 可选的周次：本周 + 过去 8 周（未来周由后端 422 拒绝，这里提前不给选项） */
const weekOptions = computed(() => {
  const out: { value: string; label: string }[] = []
  const base = new Date()
  const monday = new Date(base)
  const day = monday.getDay() || 7
  monday.setDate(monday.getDate() - (day - 1))
  for (let i = 0; i < 9; i++) {
    const s = new Date(monday)
    s.setDate(monday.getDate() - i * 7)
    const e = new Date(s)
    e.setDate(s.getDate() + 6)
    out.push({
      value: fmtDay(s),
      label: `${i === 0 ? '本周 · ' : ''}${fmtDay(s)} ~ ${fmtDay(e)}`,
    })
  }
  return out
})

function fmtDay(d: Date) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/* ------------------------------------------------------------------ 列表 */
async function loadList(append = false) {
  listLoading.value = true
  try {
    if (!append) page.value = 1
    const res = await fetchReports({
      scope: scope.value,
      status: statusFilter.value || undefined,
      page: page.value,
      page_size: 30,
    })
    const items = res.items || []
    reports.value = append ? [...reports.value, ...items] : items
    total.value = res.total ?? items.length
    // **不再自动选中第一份**：v1.7 起是"先看列表、点进去看全文"，
    // 自动跳详情会让用户刚进页面就离开列表（且详情是空的还要等加载）。
  } catch {
    /* 拦截器已提示 */
  } finally {
    listLoading.value = false
  }
}

function reload() {
  // 切换筛选条件 → 回列表（否则会停在上一份详情上，看起来像"筛选没生效"）
  current.value = null
  viewMode.value = 'list'
  return loadList()
}

async function loadMore() {
  page.value += 1
  await loadList(true)
}

async function select(r: Report) {
  editing.value = false
  current.value = r
  await loadDetail(r.id)
}

/** 点「查看全文」/ 点表格行 → 进入详情（整宽正文）。 */
async function openReport(r: Report) {
  viewMode.value = 'detail'
  window.scrollTo({ top: 0, behavior: 'smooth' })
  await select(r)
}

/** el-table 行点击（`@row-click` 的回调第一个参数是 row）。 */
function onRowOpen(row: any) {
  void openReport(row as Report)
}

/** 返回列表（回到顶部，并清掉详情态，避免下次进来闪一下旧内容）。 */
function backToList() {
  viewMode.value = 'list'
  editing.value = false
  sourceMode.value = false
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

async function loadDetail(id: number) {
  detailLoading.value = true
  try {
    const res = await fetchReport(id)
    current.value = { ...(current.value || res), ...res }
  } catch {
    /* 拦截器已提示 */
  } finally {
    detailLoading.value = false
  }
}

/* ------------------------------------------------------------------ 生成 / 重新生成 */
function openGenerate() {
  genWeek.value = weekOptions.value[0]?.value || ''
  genVisible.value = true
}

async function doGenerate() {
  generating.value = true
  try {
    const res = await createReport({ period_start: genWeek.value || undefined })
    genVisible.value = false
    ElMessage.success('已进入生成队列，完成后自动刷新')
    await loadAll()
    // 生成后**回到列表**（不跳详情）：此刻内容还在排队，跳过去只会看到空白 + 加载
    backToList()
  } catch {
    /* 拦截器已提示 */
  } finally {
    generating.value = false
  }
}

async function onRegenerate() {
  if (!current.value) return
  regenerating.value = true
  try {
    const res = await regenerateReport(current.value.id)
    ElMessage.success(res.queue_status === 'running' ? '正在生成，已记下「完成后再生成一次」' : '已重新进入队列')
    await loadAll()
  } catch {
    /* 拦截器已提示 */
  } finally {
    regenerating.value = false
  }
}

/* ------------------------------------------------------------------ 编辑 */
function startEdit() {
  if (!current.value) return
  const md = current.value.content_md || ''
  form.content_md = md
  // 三段正文从 Markdown 按章节标题拆出来（与后端 `section_values` 同规则）
  form.done_summary = extractSection(md, '本周完成工作')
  form.next_plan = extractSection(md, '下周工作计划')
  form.weekly_summary = extractSection(md, '本周工作总结')
  form.pain_points = current.value.pain_points || extractSection(md, '本周工作中遇到的难题与痛点')
  sourceMode.value = false
  editing.value = true
}

/** 从 Markdown 里取某个 `## 标题` 的正文（与后端 `section_values` 同规则） */
function extractSection(md: string, title: string): string {
  const re = new RegExp(`^##\\s+\\*?\\s*${title}\\s*$`, 'm')
  const m = re.exec(md)
  if (!m) return ''
  const rest = md.slice(m.index + m[0].length)
  const next = /^##\s+/m.exec(rest)
  return (next ? rest.slice(0, next.index) : rest).trim()
}

/** 把 `## 标题` 的正文替换掉（其余原样） */
function replaceSection(md: string, title: string, body: string): string {
  const re = new RegExp(`^(##\\s+\\*?\\s*${title}\\s*)$`, 'm')
  const m = re.exec(md)
  if (!m) return md
  const startOfBody = m.index + m[0].length
  const rest = md.slice(startOfBody)
  const next = /^##\s+/m.exec(rest)
  const endOfBody = next ? startOfBody + next.index : md.length
  return `${md.slice(0, startOfBody)}\n\n${body.trim()}\n\n${md.slice(endOfBody)}`
}

/** 按章节填写模式 → 拼回完整 Markdown（四段都可改） */
function composeMarkdown(): string {
  let md = current.value?.content_md || ''
  md = replaceSection(md, '本周完成工作', form.done_summary || '本周无已完成的工作。')
  md = replaceSection(md, '下周工作计划', form.next_plan || '')
  md = replaceSection(md, '本周工作总结', form.weekly_summary || '')
  md = replaceSection(md, '本周工作中遇到的难题与痛点', form.pain_points || '无')
  return md
}

function toggleSource() {
  if (!sourceMode.value) {
    // 填写模式 → 源码：先把表单值合并进 Markdown
    form.content_md = composeMarkdown()
  } else {
    // 源码 → 填写：把源码里的四段回填到表单
    form.done_summary = extractSection(form.content_md, '本周完成工作')
    form.next_plan = extractSection(form.content_md, '下周工作计划')
    form.weekly_summary = extractSection(form.content_md, '本周工作总结')
    form.pain_points = extractSection(form.content_md, '本周工作中遇到的难题与痛点') || '无'
  }
  sourceMode.value = !sourceMode.value
}

function cancelEdit() {
  editing.value = false
  sourceMode.value = false
}

async function saveEdit() {
  if (!current.value) return
  saving.value = true
  try {
    const content_md = sourceMode.value ? form.content_md : composeMarkdown()
    const res = await updateReportContent(current.value.id, {
      content_md,
      base_edited_at: current.value.edited_at || null,
      next_plan: sourceMode.value ? undefined : form.next_plan,
      pain_points: sourceMode.value ? undefined : form.pain_points,
      summary: '编辑周报',
    })
    current.value = res
    editing.value = false
    sourceMode.value = false
    ElMessage.success('已保存')
    await loadList()
  } catch (e: any) {
    const msg = e?.response?.data?.message || ''
    if (String(msg).includes('别处')) {
      ElMessage.error('这份周报已在别处修改，请刷新后再改')
    }
  } finally {
    saving.value = false
  }
}

/* ------------------------------------------------------------------ 复制全文 */
async function copyAll() {
  if (!current.value) return
  copying.value = true
  try {
    let text = ''
    if (editing.value) {
      // 编辑态：复制**屏幕上当前内容**（含未保存修改），走服务端转换、不落库
      const md = sourceMode.value ? form.content_md : composeMarkdown()
      const res = await plainFromMd(md)
      text = res.plain_text
    } else {
      const res = await fetchPlain(current.value.id)
      text = res.plain_text
    }
    if (!text.trim()) {
      ElMessage.warning('暂无内容可复制')
      return
    }
    const channel = await copyText(text)
    if (channel === 'failed') {
      manualCopyText.value = text
      manualCopyVisible.value = true
      return
    }
    ElMessage.success('已复制全文，可直接粘贴到钉钉/微信')
  } catch {
    /* 拦截器已提示 */
  } finally {
    copying.value = false
  }
}

/* ------------------------------------------------------------------ 二维码（按模块生成 / 改内容后再生成） */
const qrActiveIndex = computed(() => Number(qrActiveKey.value) || 0)
const qrActiveSection = computed(() => qr.value?.sections[qrActiveIndex.value] || null)
/** 当前二维码展示的内容：优先用「改内容后重新生成」的结果，否则用该模块默认生成结果 */
const qrDisplayItem = computed(() => qrResult.value || qrActiveSection.value)
const qrDisplaySvg = computed(() => qrDisplayItem.value?.svg || '')
const qrDisplayBytes = computed(() => qrDisplayItem.value?.bytes || 0)
/** 输入框文本与当前二维码承载文本不一致 → 提示需重新生成 */
const qrDirty = computed(() => {
  const sec = qrActiveSection.value
  return Boolean(sec) && qrDraft.value.trim() !== (qrDisplayItem.value?.text || '').trim()
})

function syncQrDraft() {
  qrResult.value = null
  qrDraft.value = qrActiveSection.value?.text || ''
}

watch(qrActiveKey, () => {
  if (qrVisible.value) syncQrDraft()
})

function onQrClosed() {
  qr.value = null
  qrResult.value = null
  qrDraft.value = ''
  qrActiveKey.value = '0'
}

async function openQrcode() {
  if (!current.value) return
  qrVisible.value = true
  qrcodeLoading.value = true
  qr.value = null
  qrResult.value = null
  qrDraft.value = ''
  qrActiveKey.value = '0'
  try {
    qr.value = await fetchReportQrcode(current.value.id)
    syncQrDraft()
  } catch {
    // 拦截器已提示
    qrVisible.value = false
  } finally {
    qrcodeLoading.value = false
  }
}

async function regenerateQrcode() {
  if (!current.value || !qrActiveSection.value) return
  const text = qrDraft.value.trim()
  if (!text) {
    ElMessage.warning('二维码内容不能为空')
    return
  }
  qrRegenerating.value = true
  try {
    qrResult.value = await generateReportQrcode(current.value.id, { text, title: qrActiveSection.value.title })
    ElMessage.success('二维码已生成')
  } catch {
    /* 拦截器已提示（如超出容量 422） */
  } finally {
    qrRegenerating.value = false
  }
}

async function copyQrText() {
  const item = qrDisplayItem.value
  if (!item?.text) return
  const channel = await copyText(item.text)
  if (channel === 'failed') {
    manualCopyText.value = item.text
    manualCopyVisible.value = true
    return
  }
  ElMessage.success('二维码文本已复制')
}

function downloadQrSvg() {
  const item = qrDisplayItem.value
  if (!item?.svg) return
  const blob = new Blob([item.svg], { type: 'image/svg+xml;charset=utf-8' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `${item.title || qr.value?.title || '周报'}-二维码.svg`
  a.click()
  URL.revokeObjectURL(a.href)
}

/* ------------------------------------------------------------------ 导出 */
async function doExport(format: string) {
  if (!current.value) return
  const id = current.value.id
  try {
    const resp = await get(`/reports/${id}/export`, { format })
    const text = typeof resp === 'string' ? resp : JSON.stringify(resp)
    const blob = new Blob([text], { type: 'text/plain;charset=utf-8' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `${current.value.title || `report-${id}`}.${format}`
    a.click()
    URL.revokeObjectURL(a.href)
  } catch {
    // 后端不可用 → 直接用浏览器打开下载地址（带 token 由拦截器处理不了，故退化提示）
    window.open(exportReportUrl(id, format as any), '_blank')
  }
}

async function onDelete() {
  if (!current.value) return
  try {
    await ElMessageBox.confirm('确定删除这份周报？删除后不可恢复。', '确认删除', { type: 'warning' })
  } catch {
    return
  }
  try {
    await del(`/reports/${current.value.id}`)
    ElMessage.success('已删除')
    current.value = null
    await loadList()
  } catch {
    /* 拦截器已提示 */
  }
}

/* ------------------------------------------------------------------ 进度轮询 */
let pollTimer: number | null = null

function hasPendingWork() {
  return Boolean(activeJob.value) || isPending.value
}

async function pollOnce() {
  if (document.visibilityState === 'hidden') return
  try {
    // ① 批次进度
    const jobs = await fetchJobs({ status: 'active', page_size: 5 })
    const first = jobs.items?.[0] || null
    const changed = (first?.id !== activeJob.value?.id) || (first?.succeeded !== activeJob.value?.succeeded) || (first?.failed !== activeJob.value?.failed) || (first?.status !== activeJob.value?.status)
    activeJob.value = first
    // ② 当前详情若在生成中，刷新它
    if (current.value && isPending.value) {
      await loadDetail(current.value.id)
      if (!isPending.value) {
        await loadList()
        ElMessage.success('周报已生成')
      }
    } else if (changed && !first) {
      await loadList()
    }
  } catch {
    /* 轮询失败静默（不刷屏） */
  }
}

function ensurePolling() {
  const need = hasPendingWork()
  if (need && pollTimer === null) {
    pollTimer = window.setInterval(pollOnce, 2000)
  } else if (!need && pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

watch([activeJob, isPending], () => ensurePolling())

function onVisibility() {
  if (document.visibilityState === 'visible' && hasPendingWork()) {
    void pollOnce()
  }
}

/* ------------------------------------------------------------------ 生命周期 */
async function loadSchedule() {
  try {
    schedule.value = await fetchSchedule()
  } catch {
    schedule.value = null
  }
}

async function loadActiveJob() {
  try {
    const jobs = await fetchJobs({ status: 'active', page_size: 1 })
    activeJob.value = jobs.items?.[0] || null
  } catch {
    activeJob.value = null
  }
}

async function loadAll() {
  await Promise.all([loadList(), loadActiveJob()])
}

function openJobDetail(jobId: number) {
  jobDrawer.value = true
  jobDetail.value = null
  fetchJob(jobId)
    .then((d) => (jobDetail.value = d))
    .catch(() => (jobDetail.value = null))
}

onMounted(async () => {
  document.addEventListener('visibilitychange', onVisibility)
  await Promise.all([loadSchedule(), loadList(), loadActiveJob()])
  if (route.query.job) openJobDetail(Number(route.query.job))
  // 深链 `?report=123`（批次明细点进来 / 站内信链接）→ 直接进详情
  if (route.query.report) {
    const id = Number(route.query.report)
    const found = reports.value.find((r) => r.id === id)
    await openReport(found || ({ id } as Report))
  }
  ensurePolling()
})

onUnmounted(() => {
  document.removeEventListener('visibilitychange', onVisibility)
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
})
</script>

<style scoped lang="scss">
.sched-tip {
  margin-bottom: 12px;
}
.mb12 {
  margin-bottom: 12px;
}
/* ======================================================================
 * 布局（v1.7，2026-12-12 用户要求）：列表 → 详情 的上下结构
 * 原来是左右分栏（左 320px 列表 + 右详情），周报是正文型内容，
 * 右侧被挤到 600px 读起来很难受；改成整宽列表 + 整宽正文。
 * ====================================================================== */
.list-card {
  padding: 0;
}
.list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  flex-wrap: wrap;
}
.lh-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.lh-count {
  font-size: 12px;
}
.report-table {
  // 行可点击进详情
  :deep(.el-table__row) {
    cursor: pointer;
  }
}
.cell-week {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.week-label {
  font-weight: 500;
  font-size: 13px;
}
.week-range {
  font-size: 12px;
}
.list-more {
  padding: 10px;
  text-align: center;
  border-top: 1px solid var(--el-border-color-lighter);
}
.detail-panel {
  min-height: 60vh;
}
.detail-empty {
  padding: 80px 0;
}
.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  flex-wrap: wrap;
}
.dh-main {
  min-width: 0;
}
.dh-sub {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}
.dh-title {
  margin: 0 0 6px;
  font-size: 17px;
  font-weight: 600;
}
.dh-meta {
  display: flex;
  gap: 16px;
  font-size: 12px;
  flex-wrap: wrap;
}
.dh-ops {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.detail-body {
  padding-top: 12px;
}
.edit-tip {
  margin-bottom: 12px;
  font-size: 12px;
}
.section-block {
  margin-bottom: 14px;
  &.readonly .sb-body {
    color: var(--el-text-color-regular);
    font-size: 13px;
  }
}
.sb-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 6px;
}
.sb-body {
  font-size: 13px;
}
.req {
  color: var(--el-color-danger);
  font-weight: 600;
}
.req-help {
  font-weight: 400;
  font-size: 12px;
}
.section-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.sb-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  font-size: 12px;
  border-radius: 4px;
  background: var(--el-fill-color-light);
}
.md-preview {
  line-height: 1.75;
  font-size: 13px;
}
.job-detail-head {
  font-size: 12px;
}
.qr-wrap {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}
.qr-hint {
  width: 100%;
  text-align: left;
}
.qr-tabs {
  width: 100%;
  :deep(.el-tabs__header) {
    margin-bottom: 10px;
  }
  :deep(.el-tabs__item) {
    font-size: 13px;
  }
}
.qr-dirty {
  width: 100%;
}
.qr-img {
  width: 240px;
  height: 240px;
  padding: 8px;
  background: #fff;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  :deep(svg) {
    width: 100%;
    height: 100%;
    display: block;
  }
}
.qr-title {
  font-size: 14px;
  font-weight: 600;
  text-align: center;
}
.qr-tip {
  font-size: 12px;
}
.qr-text {
  width: 100%;
  :deep(textarea) {
    font-size: 12px;
    line-height: 1.6;
  }
}
.qr-ops {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: center;
}
</style>
