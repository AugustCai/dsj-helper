<template>
  <div class="task-tab">
    <div class="card-head">
      <h3 class="card-title">
        专项任务
        <!--
          原 tooltip：「任务只对参与人（创建人 / 接收人 / 处理人 / 协作者）可见；文档与资料对全体成员开放」
          —— 2 行以上解释，悬停就弹很干扰。按约定改成**页面内可见的灰字提示**（.term-hint），
          用户不需要悬停就能看到，且不会遮挡任务列表。
        -->
      </h3>
      <div class="head-extra">
        <el-input v-model="keyword" placeholder="搜索任务标题 / 单号" clearable style="width: 200px" @keyup.enter="reload" @clear="reload" />
        <el-select v-model="status" placeholder="状态" clearable style="width: 140px" @change="reload">
          <el-option v-for="s in TASK_STATUS" :key="s.value" :label="s.label" :value="s.value">
            <div class="opt-row">
              <span>{{ s.label }}</span>
              <span class="opt-help">{{ s.help || '' }}</span>
            </div>
          </el-option>
        </el-select>
        <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
        <el-button v-if="canCreate" type="primary" :icon="Plus" @click="createVisible = true">新建任务</el-button>
      </div>
    </div>

    <!-- 可见性口径（原 tooltip 长文案改到这里，不需悬停即可读到） -->
    <div class="task-visibility-hint">
      <el-icon><View /></el-icon>
      <span>任务仅<b>参与人</b>（创建人 / 接收人 / 处理人 / 协作者）可见；文档与资料对全体成员开放。</span>
    </div>

    <!-- 分期聚合进度：只有数字，不含任务标题（非参与成员同样可见，不泄露细节） -->
    <div v-if="phases.length" class="phase-strip">
      <el-tooltip
        v-for="p in phases"
        :key="p.id"
        placement="top"
        :content="`${p.name || '第 ' + p.phase_no + ' 期'}：${p.task_done}/${p.task_total} 个任务闭环（${Math.round(p.progress || 0)}%）`"
      >
        <div class="ps-item">
          <span class="ps-name ellipsis">{{ p.kind === 'maintenance' ? '🔧' : '' }}{{ p.name || `第 ${p.phase_no} 期` }}</span>
          <el-progress :percentage="Math.min(100, Math.max(0, Math.round(p.progress || 0)))" :stroke-width="6" :show-text="false" />
          <span class="text-3 text-12 num">{{ p.task_done }}/{{ p.task_total }}</span>
        </div>
      </el-tooltip>
    </div>

    <!-- 空态：**必须解释原因**，不能显示成"本专项还没有任务"（docs/20 §7.1 / §10.5 硬要求） -->
    <div v-if="!loading && !rows.length" class="card-vacant">
      <EmptyState description="本专项下你看不到任务">
        <div class="vacant-explain">
          <p>
            任务只对<b>参与人</b>（创建人 / 接收人 / 处理人 / 协作者）可见——任务里可能包含排查过程、出错细节等信息，
            与文档资料分开对待。
          </p>
          <p class="text-3">文档与资料对全体成员开放，可在「文档库」查看。</p>
          <div class="vacant-ops">
            <el-button v-if="canCreate" type="primary" :icon="Plus" @click="createVisible = true">新建任务</el-button>
            <el-button @click="emit('go-documents')">去文档库</el-button>
            <el-button @click="load">重新加载</el-button>
          </div>
        </div>
      </EmptyState>
    </div>

    <div v-if="loading && !rows.length" class="tk-skeleton"><el-skeleton :rows="5" animated /></div>

    <el-table v-else :data="rows" v-loading="loading" size="default" row-key="id" style="width: 100%" @row-click="onRowClick">
      <el-table-column label="任务" min-width="260">
        <template #default="{ row }">
          <div class="tk-cell">
            <span class="tk-title ellipsis">{{ row.title || `#${row.id}` }}</span>
            <span class="text-3 text-12 mono">{{ row.task_no || `#${row.id}` }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="110">
        <template #default="{ row }">
          <el-tooltip v-if="TASK_STATUS_HELP[row.status]" v-bind="TOOLTIP_DENSE" :content="TASK_STATUS_HELP[row.status]" placement="top">
            <el-tag size="small" :type="taskType(row.status)" effect="plain">{{ taskLabel(row.status) }}</el-tag>
          </el-tooltip>
          <el-tag v-else size="small" :type="taskType(row.status)" effect="plain">{{ taskLabel(row.status) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="优先级" width="86">
        <template #default="{ row }">
          <!-- 高/中/低的含义已在「新建任务」表单里用 term-hint 说明（F1），行内标签不再重复解释 -->
          <el-tag size="small" :type="priorityType(row.priority)" effect="plain">{{ taskPriorityLabel(row.priority) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="处理人" width="110">
        <template #default="{ row }">{{ row.assignee_name || row.owner_name || '—' }}</template>
      </el-table-column>
      <el-table-column label="截止" width="110">
        <template #default="{ row }">{{ row.due_at ? fmtDate(row.due_at) : '未设置' }}</template>
      </el-table-column>
      <el-table-column label="进度" width="140">
        <template #default="{ row }">
          <el-tooltip v-if="row.progress_info" v-bind="TOOLTIP_DENSE" :content="row.progress_info.stage" placement="top">
            <el-progress :percentage="Math.min(100, row.progress_info.percent || 0)" :stroke-width="6" :show-text="false" />
          </el-tooltip>
          <span v-else class="text-3">—</span>
        </template>
      </el-table-column>
      <el-table-column label="更新时间" width="120">
        <template #default="{ row }"><RelativeTime :value="row.updated_at" /></template>
      </el-table-column>
    </el-table>

    <div v-if="rows.length" class="pager">
      <span class="pager-tip">共 {{ total }} 个任务（仅显示你参与的）</span>
      <el-pagination
        v-model:current-page="page"
        :page-size="pageSize"
        :total="total"
        layout="prev, pager, next"
        background
        small
        @current-change="load"
      />

    </div>

    <!-- 新建任务（用户反馈"无法新增任务"：原来这个 tab 根本没有建单入口）。
         ⚠️ 必须放在 `.pager`（`v-if="rows.length"`）**外面**：
         之前误放在分页 div 内部，导致「专项里一条任务都没有时弹窗根本不挂载」，
         点「新建任务」只改了 createVisible 却没有任何反应——这正是"点击无效"的根因。 -->
    <CreateTaskDialog
      v-if="canCreate"
      v-model="createVisible"
      :project-id="projectId"
      :project-name="projectName"
      :phase-id="activePhaseId"
      @created="onTaskCreated"
    />
  </div>
</template>

<script setup lang="ts">
import { Plus, Refresh, View } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { listProjectTasks, type ProjectPhase, type ProjectTaskRow } from '@/api/project'
import EmptyState from '@/components/common/EmptyState.vue'
import CreateTaskDialog from '@/components/task/CreateTaskDialog.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import { TASK_PRIORITY_META, TASK_STATUS, TASK_STATUS_HELP, taskPriorityLabel } from '@/utils/constants'
import { fmtDate } from '@/utils/format'
import { TOOLTIP_DENSE } from '@/utils/tooltip'

/**
 * 专项「任务」tab。
 *
 * ⚠️ **用户决策 D2：任务只对参与人可见**（docs/20 §7.1）。
 * `GET /projects/{id}/tasks` 内部转调 `task_service.list_tasks(project_id=...)`，
 * 返回的是「我可见 ∩ 本专项」，**不是全量**。因此：
 * 1. 空列表**必须**显示「任务只对参与人可见」+ 跳「文档库」按钮；
 *    **绝不能**显示"本专项还没有任务"（会让人以为漏数据 / 专项没在用）。
 * 2. 可以用 `listPhases` 的聚合 `task_total/task_done` 展示进度（只有数字），
 *    但**不显示任务标题**（非参与成员看不到标题）。
 */
const props = defineProps<{
  projectId: number
  /** 专项名称：传给建单弹窗，作为「所属专项」只读展示 */
  projectName?: string
  phases: ProjectPhase[]
  /** 是否可建单/关联任务（详情页按 capabilities 里的 link_task 传进来；默认 false 保守） */
  canLink?: boolean
}>()
const emit = defineEmits<{ (e: 'go-documents'): void }>()

/** 新建任务入口：需要后端给 `link_task` 能力（负责人/专项管理员/成员/管理员） */
const canCreate = computed(() => !!props.canLink)
const createVisible = ref(false)

/** 默认把新任务归入「进行中的期」；没有就落在未分期池 */
const activePhaseId = computed<number | null>(() => {
  const a = (props.phases || []).find((p) => String(p.status) === 'active')
  return a ? a.id : null
})

/** 建完刷新列表：**必须 wait 一下再拉**，否则后端事务刚提交、列表可能读到旧快照 */
async function onTaskCreated(task: Record<string, unknown>) {
  const id = task?.id
  page.value = 1
  await load()
  if (id != null) {
    ElMessage.success('任务已创建，可在下方列表查看')
  }
}

const router = useRouter()
const loading = ref(false)
const rows = ref<ProjectTaskRow[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 50
const keyword = ref('')
const status = ref('')

const activePhases = computed(() => (props.phases || []).filter((p) => ['active', 'planned', 'achieved'].includes(String(p.status))))

function taskLabel(s?: string | null) {
  return TASK_STATUS.find((x) => x.value === s)?.label || s || '-'
}
function taskType(s?: string | null): 'info' | 'primary' | 'success' | 'danger' | 'warning' {
  return (TASK_STATUS.find((x) => x.value === s)?.type as 'info' | 'primary' | 'success') || 'info'
}
const priorityMeta = (p?: string | null) => TASK_PRIORITY_META[p || ''] || { label: taskPriorityLabel(p), type: 'info', color: '' }
function priorityType(p?: string | null): 'danger' | 'warning' | 'primary' | 'info' {
  return (priorityMeta(p).type as 'danger' | 'warning' | 'primary') || 'info'
}

async function load() {
  loading.value = true
  try {
    const res = await listProjectTasks(props.projectId, {
      page: page.value,
      page_size: pageSize,
      keyword: keyword.value.trim() || undefined,
      status: status.value || undefined,
    })
    rows.value = res.items || []
    total.value = res.total ?? rows.value.length
  } catch {
    rows.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

function reload() {
  page.value = 1
  void load()
}

function openTask(row: Partial<ProjectTaskRow>) {
  if (row.id == null) return
  router.push(`/task/${row.id}`)
}

/** 行点击进详情（与任务列表一致：点行即进） */
function onRowClick(row: ProjectTaskRow) {
  openTask(row)
}

watch(
  () => props.projectId,
  () => {
    page.value = 1
    void load()
  },
  { immediate: true },
)

defineExpose({ reload: load })
</script>

<style scoped lang="scss">
.task-tab { padding: 16px; }
/* 原先在标题旁 ❓ 里的长文案，改为常显灰字提示 */
.task-visibility-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: -4px 0 10px;
  color: var(--dsj-text-3);
  font-size: 12px;
  line-height: 1.5;
}
.phase-strip { display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 12px; }
.ps-item {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 200px;
  max-width: 260px;
  padding: 8px 10px;
  background: var(--dsj-bg);
  border-radius: var(--dsj-radius-sm);
  font-size: 12px;
  .ps-name { max-width: 90px; }
  :deep(.el-progress) { flex: 1; }
}
.tk-cell { display: flex; flex-direction: column; min-width: 0; line-height: 1.4; cursor: pointer; }
.tk-title { font-weight: 500; }
.card-vacant { padding: 12px 0; }
.vacant-explain {
  max-width: 560px;
  text-align: left;
  line-height: 1.7;
  font-size: 13px;
  p { margin: 0 0 8px; }
  .vacant-ops { display: flex; gap: 8px; justify-content: center; margin-top: 12px; }
}
.tk-skeleton { padding: 12px; }
.pager { display: flex; align-items: center; justify-content: flex-end; padding-top: 10px; }
.pager-tip { margin-right: auto; color: var(--dsj-text-3); font-size: 12px; }
</style>
