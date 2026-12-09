<template>
  <div class="ov">
    <!-- ============================================================ 首屏统计卡（复用 StatCard，等高对齐靠 .grid） -->
    <div class="grid grid-3">
      <StatCard label="文档" :value="docStats.docs" unit="个" tone="primary">
        <template #hint>
          文件夹 {{ docStats.folders }} 个 · <span class="num">{{ docStats.bytesText }}</span>
        </template>
      </StatCard>
      <StatCard label="存储占用" :value="docStats.bytesText" tone="default">
        <template #hint>
          上限 {{ quotaText }}<template v-if="quotaPct !== null"> · 已用 {{ quotaPct }}%</template>
        </template>
      </StatCard>
      <StatCard label="未闭环任务" :value="project?.task_open_count ?? '—'" unit="个" tone="warning">
        <template #hint>
          {{ project?.task_open_count == null ? '后端暂未提供该统计' : '只统计你可见的任务（任务只对参与人可见）' }}
        </template>
      </StatCard>
      <StatCard label="到期倒计时" :value="daysLeftText" :tone="daysLeftTone" >
        <template #hint>{{ daysLeftHint }}</template>
      </StatCard>
      <StatCard label="成员" :value="memberCount" unit="人" tone="success">
        <template #hint>
          <template v-if="pendingCount">另有 {{ pendingCount }} 人待确认</template>
          <template v-else>已全部确认</template>
        </template>
      </StatCard>
    </div>

    <div class="grid grid-2 mt-16">
      <!-- ============================================================ 当前期进度 -->
      <div class="card">
        <h3 class="card-title">
          当前期
          <el-tooltip v-bind="TOOLTIP_DELAY" content="一期一组任务，全部闭环即达成" placement="top">
            <el-icon class="text-3"><QuestionFilled /></el-icon>
          </el-tooltip>
        </h3>
        <template v-if="activePhase">
          <div class="ap-head">
            <span class="ap-name">{{ activePhase.name || `第 ${activePhase.phase_no} 期` }}</span>
            <el-tooltip v-if="PHASE_STATUS_HELP[activePhase.status]" v-bind="TOOLTIP_DENSE" :content="PHASE_STATUS_HELP[activePhase.status]" placement="top">
              <el-tag size="small" :type="(PHASE_STATUS.find((x) => x.value === activePhase?.status)?.type as any) || 'info'" effect="plain">
                {{ PHASE_STATUS.find((x) => x.value === activePhase?.status)?.label || activePhase.status }}
              </el-tag>
            </el-tooltip>
          </div>
          <el-progress :percentage="clamp(activePhase.progress)" :stroke-width="10" :color="phaseColor(activePhase)" />
          <div class="ap-foot text-3 text-12">
            {{ activePhase.task_done }}/{{ activePhase.task_total }} 个任务闭环 ·
            {{ activePhase.start_at ? fmtDate(activePhase.start_at) : '—' }} ~ {{ activePhase.end_at ? fmtDate(activePhase.end_at) : '—' }}
          </div>
        </template>
        <EmptyState v-else description="还没有进行中的期" />
      </div>

      <!-- ============================================================ 期限 -->
      <div class="card">
        <h3 class="card-title">期限</h3>
        <div class="due-row">
          <span class="due-badge" :class="dueTone">{{ dueText }}</span>
          <span class="text-3 text-12">{{ durationText }}</span>
        </div>
        <div v-if="project" class="due-detail">
          <div class="dd-item">
            <span class="text-3">开始</span>
            <span>{{ project.start_at ? fmtDate(project.start_at) : '—' }}</span>
          </div>
          <div class="dd-item">
            <span class="text-3">结束</span>
            <span>{{ project.end_at ? fmtDate(project.end_at) : '长期（无结束日期）' }}</span>
          </div>
          <div class="dd-item">
            <span class="text-3">组长策略</span>
            <!-- 原文案 10~12 字，且标签「协助（可编辑）/监督（只读）」已自解释 → 直接删掉 tooltip -->
            <span>{{ project.leader_policy === 'assist' ? '协助（可编辑）' : '监督（只读）' }}</span>
          </div>
        </div>
        <div class="text-3 text-12 mt-8">专项不支持删除，到期/结束后只能归档（可恢复）。</div>
      </div>
    </div>

    <!-- ============================================================ 说明 -->
    <div class="card mt-16">
      <div class="card-head">
        <h3 class="card-title">专项说明</h3>
        <span class="text-3 text-12">
          {{ project?.code || '—' }} · 负责人 {{ project?.owner_name || '—' }}
          <template v-if="project?.created_at"> · 创建于 {{ fmtDate(project.created_at) }}</template>
        </span>
      </div>
      <div v-if="project?.description" class="ov-desc">{{ project.description }}</div>
      <div v-else class="text-3">（未填写说明）</div>
    </div>

    <!-- ============================================================ 动态时间线 -->
    <div class="card mt-16">
      <div class="card-head">
        <h3 class="card-title">专项动态</h3>
        <el-button :icon="Refresh" size="small" :loading="logLoading" @click="loadLogs">刷新</el-button>
      </div>
      <div v-if="logLoading && !logs.length" class="log-skeleton"><el-skeleton :rows="4" animated /></div>
      <el-timeline v-else-if="logs.length" class="ov-timeline">
        <el-timeline-item
          v-for="l in logs"
          :key="l.id"
          :timestamp="fmtTime(l.created_at)"
          placement="top"
          size="normal"
        >
          <div class="log-item">
            <UserAvatar :name="l.actor_name || '系统'" :size="20" />
            <span class="log-actor">{{ l.actor_name || '系统' }}</span>
            <span class="log-action">{{ l.action_label || l.action || '动作' }}</span>
            <span v-if="l.summary" class="text-2 log-summary">{{ l.summary }}</span>
            <span class="spacer" />
            <RelativeTime :value="l.created_at" />
          </div>
        </el-timeline-item>
      </el-timeline>
      <EmptyState v-else description="暂无动态" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { QuestionFilled, Refresh } from '@element-plus/icons-vue'
import { computed, ref, watch } from 'vue'

import { listPhases, listProjectLogs, type Project, type ProjectLog, type ProjectPhase } from '@/api/project'
import EmptyState from '@/components/common/EmptyState.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import StatCard from '@/components/common/StatCard.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { PHASE_STATUS, PHASE_STATUS_HELP, PROJECT_STATUS_HELP } from '@/utils/constants'
import { TOOLTIP_DELAY, TOOLTIP_DENSE } from '@/utils/tooltip'
import { fmtDate, fmtTime } from '@/utils/format'
import { fmtBytes } from '@/views/project/components/docMeta'

/**
 * 专项概览 tab（docs/20 §10.1）。
 *
 * 统计卡**只用后端给的字段**：`doc_summary{docs,folders,bytes}` / `storage_bytes` / `doc_count` /
 * `task_open_count` / `member_count` / `pending_member_count` / `active_phase` / `days_left`。
 * 字段缺失（后端未就绪）时显示 `—` 并说明，**不臆造 0**——"0 篇文档"和"没统计"是两回事。
 */
const props = defineProps<{ project: Project | null }>()

const logLoading = ref(false)
const logs = ref<ProjectLog[]>([])
/** 配额：优先后端 `storage_quota_bytes`，缺失时按契约默认 20GB（并在 tip 里说明是默认值） */
const quotaGb = 20
/**
 * `storage_quota_bytes` 由后端本轮新增（lead 已确认 `GET /projects/{id}` 返回），
 * 但共享类型文件 `api/project.ts` 尚未补字段（该文件不在本页面的写权限范围），
 * 故这里用**结构化视图**读取：字段缺失时自然落回默认配额，不影响其它字段的类型安全。
 */
type QuotaView = Partial<Project> & { storage_quota_bytes?: number | null }

const project = computed(() => props.project)
const memberCount = computed(() => project.value?.member_count ?? project.value?.members?.filter((m) => m.status === 'active').length ?? '—')
const pendingCount = computed(() => project.value?.pending_member_count ?? 0)

const docStats = computed(() => {
  const p = project.value
  const summary = p?.doc_summary
  const bytes = summary?.bytes ?? p?.storage_bytes ?? null
  return {
    docs: summary?.docs ?? p?.doc_count ?? '—',
    folders: summary?.folders ?? '—',
    bytes,
    bytesText: bytes == null ? '—' : fmtBytes(bytes),
  }
})
const quotaView = computed<QuotaView>(() => (project.value || {}) as QuotaView)
const quotaBytes = computed(() => quotaView.value.storage_quota_bytes ?? quotaGb * 1024 ** 3)
const quotaText = computed(() => (quotaView.value.storage_quota_bytes ? fmtBytes(quotaView.value.storage_quota_bytes) : `${quotaGb} GB（默认）`))
const quotaPct = computed<number | null>(() => {
  const used = docStats.value.bytes
  const cap = quotaBytes.value
  if (used == null || !cap) return null
  return Math.min(999, Math.round((Number(used) / cap) * 100))
})

/**
 * 当前期：**后端不返回 `active_phase`**（契约 §1 未提供），改由 `listPhases` 里取第一个 `active`。
 * 没有进行中期时显示"还没有进行中的期"，不臆造数据。
 */
const phaseList = ref<ProjectPhase[]>([])
const activePhase = computed(() => project.value?.active_phase || phaseList.value.find((p) => String(p.status) === 'active') || null)
async function loadPhasesForOverview() {
  const id = project.value?.id
  if (!id) return
  try {
    phaseList.value = await listPhases(id)
  } catch {
    phaseList.value = []
  }
}

/** 到期倒计时（`days_left` 负数 = 已超期；长期/无结束日为 null） */
const daysLeftText = computed(() => {
  const p = project.value
  if (!p || (p.duration_type || 'ongoing') === 'ongoing' || !p.end_at) return '长期'
  const d = p.days_left
  if (d == null) return '—'
  return d < 0 ? `超期 ${Math.abs(d)}` : String(d)
})
const daysLeftTone = computed<'default' | 'warning' | 'danger' | 'success'>(() => {
  const d = project.value?.days_left
  if (project.value?.effective_status === 'expired' || (d != null && d < 0)) return 'danger'
  if (d != null && d <= 7) return 'warning'
  return 'success'
})
const daysLeftHint = computed(() => {
  const p = project.value
  if (!p || (p.duration_type || 'ongoing') === 'ongoing' || !p.end_at) return '长期专项，不设结束日期'
  return p.effective_status === 'expired' ? '已过结束日期，当前只读' : `结束于 ${fmtDate(p.end_at)}`
})
function clamp(v?: number | null) {
  return Math.max(0, Math.min(100, Math.round(Number(v) || 0)))
}
function phaseColor(p: { progress?: number | null; status?: string }) {
  const v = clamp(p.progress)
  if (v >= 80) return 'var(--dsj-success)'
  if (v >= 30) return 'var(--dsj-primary)'
  return '#c0c4cc'
}

const statusOf = computed(() => project.value?.effective_status || project.value?.status || 'active')
const dueTone = computed(() => {
  const s = statusOf.value
  if (s === 'archived') return 'tone-muted'
  if (s === 'expired') return 'tone-danger'
  const d = project.value?.days_left
  if (d != null && d <= 7) return 'tone-warn'
  return 'tone-normal'
})
const dueText = computed(() => {
  const p = project.value
  const s = statusOf.value
  if (s === 'archived') return '已归档'
  if (s === 'expired') return '已到期'
  if ((p?.duration_type || 'ongoing') === 'ongoing' || !p?.end_at) return '长期'
  const d = p.days_left
  return `至 ${fmtDate(p.end_at)}${d != null ? `（剩 ${d} 天）` : ''}`
})
const durationText = computed(() => {
  const s = statusOf.value
  return PROJECT_STATUS_HELP[s] || ''
})

async function loadLogs() {
  const p = project.value
  if (!p) return
  logLoading.value = true
  try {
    const res = await listProjectLogs(p.id, { page: 1, page_size: 20 })
    logs.value = res.items || []
  } catch {
    logs.value = []
  } finally {
    logLoading.value = false
  }
}

watch(
  () => project.value?.id,
  () => {
    logs.value = []
    phaseList.value = []
    void loadLogs()
    void loadPhasesForOverview()
  },
  { immediate: true },
)

defineExpose({ reload: loadLogs })
</script>

<style scoped lang="scss">
.ov { padding: 16px; }
.ap-head { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.ap-name { font-weight: 600; font-size: 14px; }
.ap-foot { margin-top: 6px; }
.due-row { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.due-badge {
  display: inline-flex;
  align-items: center;
  padding: 0 8px;
  height: 22px;
  border-radius: 11px;
  font-size: 12px;
  border: 1px solid transparent;
  &.tone-normal { background: #eef4ff; color: #2f6bff; }
  &.tone-warn { background: #fff7e6; color: #b45309; border-color: #fde2b3; }
  &.tone-danger { background: #fef2f2; color: #b91c1c; border-color: #fecaca; }
  &.tone-muted { background: #f4f5f7; color: var(--dsj-text-3); }
}
.due-detail { display: flex; gap: 24px; flex-wrap: wrap; }
.dd-item { display: flex; flex-direction: column; gap: 2px; font-size: 13px; }
.ov-desc { white-space: pre-wrap; line-height: 1.8; color: var(--dsj-text-2); font-size: 13px; }
.log-skeleton { padding: 8px; }
.ov-timeline { padding-left: 4px; }
.log-item { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 13px; }
.log-actor { font-weight: 500; }
.log-action { color: var(--dsj-text-2); }
.log-summary { max-width: 520px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
