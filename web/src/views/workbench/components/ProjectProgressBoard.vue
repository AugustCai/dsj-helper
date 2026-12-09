<template>
  <div class="card project-card">
    <div class="card-head">
      <h3 class="card-title">
        专项任务进展
        <el-tooltip placement="top" :show-after="200">
          <template #content>
            每个专项下挂的任务完成情况（进度 = 已关闭 ÷ 任务总数）。<br />
            按进度从低到高排，先把"推进慢、超期多"的专项摆在最前面。
          </template>
          <el-icon class="help"><QuestionFilled /></el-icon>
        </el-tooltip>
      </h3>
      <div class="head-extra">
        <el-tag v-if="summary.overdue" size="small" type="danger" effect="plain">超期 {{ summary.overdue }}</el-tag>
        <el-tag v-if="summary.expiring" size="small" type="warning" effect="plain">7 天内到期 {{ summary.expiring }}</el-tag>
        <el-link type="primary" :underline="false" @click="$router.push('/project')">专项管理 →</el-link>
      </div>
    </div>

    <div v-if="!projects.length" class="empty-wrap">
      <EmptyState description="还没有参与任何未归档的专项" />
      <el-button size="small" type="primary" plain class="mt-8" @click="$router.push('/project')">去专项管理</el-button>
    </div>

    <div v-else class="proj-list">
      <div v-for="p in visible" :key="p.id" class="proj-row" @click="openProject(p.id)">
        <div class="row-main">
          <div class="row-name">
            <span class="name ellipsis">{{ p.name }}</span>
            <span class="status" :style="statusStyle(p.status)">{{ statusLabel(p.status) }}</span>
            <span v-if="p.days_left !== null && p.days_left <= 7" class="due-hint" :class="{ overdue: p.days_left < 0 }">
              {{ p.days_left < 0 ? `已过期 ${-p.days_left} 天` : `剩 ${p.days_left} 天` }}
            </span>
          </div>
          <div class="row-meta text-3 text-12">
            {{ p.owner_name || '-' }} · 任务 {{ p.task_done }}/{{ p.task_total }} 完成
            <span v-if="p.task_active"> · 未闭环 {{ p.task_active }}</span>
            <span v-if="p.overdue" class="text-danger"> · 超期 {{ p.overdue }}</span>
          </div>
          <div class="row-prog">
            <el-progress :percentage="p.progress" :stroke-width="6" :show-text="false" :color="progressColor(p.progress)" />
            <span class="p-num">{{ p.progress }}%</span>
          </div>
          <!-- 期（里程碑）：只显示未关闭的期，避免长列表 -->
          <div v-if="openPhases(p).length" class="phases">
            <span v-for="ph in openPhases(p)" :key="ph.id" class="phase-chip" :title="phaseTitle(ph)">
              <span class="ph-dot" :style="{ background: phaseColor(ph.status) }" />
              {{ ph.name }} {{ ph.progress }}%
            </span>
          </div>
        </div>
      </div>
      <div v-if="projects.length > limit" class="more text-3 text-12" @click="expanded = !expanded">
        {{ expanded ? '收起' : `还有 ${projects.length - limit} 个专项，展开全部` }}
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { QuestionFilled } from '@element-plus/icons-vue'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'

import EmptyState from '@/components/common/EmptyState.vue'
import { PROJECT_STATUS } from '@/utils/constants'

export interface ProjectBoardPhase {
  id: number
  name: string
  status: string
  task_total: number
  task_done: number
  progress: number
}
export interface ProjectBoardRow {
  id: number
  name: string
  code: string
  status: string
  owner_name?: string | null
  duration_type: string
  end_at?: string | null
  days_left?: number | null
  task_total: number
  task_done: number
  task_active: number
  overdue: number
  progress: number
  phases: ProjectBoardPhase[]
}

/**
 * 工作台看板②：**专项任务进展**（第二轮重设计新增）。
 *
 * 数据来自后端 `GET /home/board` 的 `project_board` 块；排序（进度低的在前）也由后端完成，
 * 本组件只负责渲染 + 折叠。状态中文名走 `constants.PROJECT_STATUS`（F1：不裸奔代号）。
 */
const props = withDefaults(
  defineProps<{
    projects: ProjectBoardRow[]
    summary: { active_projects: number; active_tasks: number; overdue: number; expiring: number }
  }>(),
  { summary: () => ({ active_projects: 0, active_tasks: 0, overdue: 0, expiring: 0 }) },
)

const router = useRouter()
const expanded = ref(false)
const limit = 4

const visible = computed(() => (expanded.value ? props.projects : props.projects.slice(0, limit)))

const STATUS_COLORS: Record<string, string> = { active: '#16A34A', expired: '#DC2626', archived: '#9CA3AF' }
const PHASE_COLORS: Record<string, string> = {
  planned: '#9CA3AF',
  active: '#2F6BFF',
  achieved: '#16A34A',
  closed: '#6B7280',
}

/** 专项状态中文名**只从这里取**（后端只返回状态码；F1：界面上不裸奔代号） */
function statusLabel(code: string) {
  return PROJECT_STATUS.find((i) => i.value === code)?.label || code
}
function statusStyle(code: string) {
  const c = STATUS_COLORS[code] || '#6B7280'
  return { color: c, background: `${c}14`, borderColor: `${c}33` }
}
function progressColor(v: number) {
  if (v >= 80) return '#16A34A'
  if (v >= 40) return '#2F6BFF'
  return '#F59E0B'
}
function phaseColor(s: string) {
  return PHASE_COLORS[s] || '#9CA3AF'
}
function phaseTitle(ph: ProjectBoardPhase) {
  return `${ph.name}：${ph.task_done}/${ph.task_total} 任务完成`
}
/** 只露未完成的期：已达成/已关闭的期不再占工作台位置 */
function openPhases(p: ProjectBoardRow) {
  return (p.phases || []).filter((ph) => ph.status !== 'achieved' && ph.status !== 'closed').slice(0, 3)
}
function openProject(id: number) {
  router.push(`/project/${id}`)
}
</script>

<style scoped lang="scss">
/* 撑满父级网格单元格：父组件是 scoped 样式，管不到本组件根节点（AGENTS.md F2 等高）。 */
.project-card { display: flex; flex-direction: column; height: 100%; }
.help { color: var(--dsj-text-3); cursor: help; font-size: 13px; }
.empty-wrap {
  flex: 1; display: flex; flex-direction: column;
  align-items: center; justify-content: center; gap: 4px;
}
.mt-8 { margin-top: 8px; }

.proj-list { display: flex; flex-direction: column; }
.proj-row {
  padding: 10px 8px;
  border-radius: var(--dsj-radius-sm);
  cursor: pointer;
  transition: background 0.15s;
  & + .proj-row { border-top: 1px solid var(--dsj-border-soft); }
  &:hover { background: var(--dsj-bg); }
}
.row-name { display: flex; align-items: center; gap: 8px; min-width: 0; }
.name { font-size: 13px; font-weight: 600; color: var(--dsj-text-1); }
.status {
  flex: 0 0 auto;
  font-size: 11px;
  padding: 0 6px;
  height: 18px;
  line-height: 18px;
  border: 1px solid transparent;
  border-radius: 3px;
}
.due-hint {
  flex: 0 0 auto; font-size: 11px; color: var(--dsj-warning);
  &.overdue { color: var(--dsj-danger); }
}
.row-meta { margin-top: 3px; }
.row-prog { display: flex; align-items: center; gap: 8px; margin-top: 6px; }
.row-prog :deep(.el-progress) { flex: 1; }
.p-num { width: 34px; text-align: right; font-size: 12px; font-weight: 600; font-variant-numeric: tabular-nums; }
.phases { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.phase-chip {
  display: inline-flex; align-items: center; gap: 4px;
  font-size: 11px; color: var(--dsj-text-2);
  background: var(--dsj-bg); border-radius: 3px; padding: 1px 6px;
}
.ph-dot { width: 6px; height: 6px; border-radius: 50%; }
.more { text-align: center; padding: 8px 0 2px; cursor: pointer; &:hover { color: var(--dsj-primary); } }
</style>
