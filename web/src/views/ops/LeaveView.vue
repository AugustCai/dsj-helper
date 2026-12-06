<template>
  <PageContainer title="请假" sub="提交休假申请 · 组长审核（休假中的人不再接收预警通知，由 A/B 角与值班人顺延）">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="loadAll">刷新</el-button>
      <el-button v-if="canApply" type="primary" :icon="Plus" @click="openApply">申请休假</el-button>
    </template>

    <div class="stats-row">
      <div class="kpi-card">
        <div class="kpi-label">待我审核</div>
        <div class="kpi-value" :class="{ 'text-warning': counts.to_approve > 0 }">{{ counts.to_approve }}</div>
        <div class="kpi-sub">我所在组的成员申请</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">全部待审核</div>
        <div class="kpi-value">{{ counts.pending_any }}</div>
        <div class="kpi-sub">部门范围</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">我提交的待审核</div>
        <div class="kpi-value">{{ counts.my_pending }}</div>
        <!-- 组长请假免审直接生效，不会进待审；这里对组长说明，避免他等一个不会来的审核 -->
        <div class="kpi-sub">{{ isLeader ? '组长请假免审核，提交即生效' : '等待组长处理' }}</div>
      </div>
    </div>

    <el-tabs v-model="tab" class="mt-12">
      <el-tab-pane v-if="canApprove" name="todo">
        <template #label>
          <span>待我审核 <el-badge v-if="counts.to_approve" :value="counts.to_approve" class="tab-badge" /></span>
        </template>
        <div class="card">
          <el-table v-loading="loading" :data="todoRows" size="default" border>
            <el-table-column label="申请人" width="150">
              <template #default="{ row }">
                <div class="applicant">
                  <UserAvatar :name="row.user_name || '?'" :size="22" />
                  <span class="bold">{{ row.user_name || `用户${row.user_id}` }}</span>
                  <span v-if="row.phone" class="text-3 mono text-12">{{ row.phone }}</span>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="类型" width="90">
              <template #default="{ row }">{{ row.leave_type_label || leaveTypeLabel(row.leave_type) }}</template>
            </el-table-column>
            <el-table-column label="休假区间" min-width="220">
              <template #default="{ row }">
                <span class="mono">{{ row.span_text || dateRangeText(row.start_date, row.end_date) }}</span>
                <div class="text-3 text-12">合计 {{ row.days ?? '-' }} 天</div>
              </template>
            </el-table-column>
            <el-table-column label="事由" min-width="160" show-overflow-tooltip>
              <template #default="{ row }"><span class="text-2">{{ row.reason || '-' }}</span></template>
            </el-table-column>
            <el-table-column label="提交时间" width="130">
              <template #default="{ row }"><RelativeTime :value="row.created_at" /></template>
            </el-table-column>
            <el-table-column label="操作" width="160" fixed="right">
              <template #default="{ row }">
                <el-link type="primary" :underline="false" @click="approve(row as LeaveItem)">通过</el-link>
                <el-link type="danger" :underline="false" style="margin-left: 12px" @click="reject(row as LeaveItem)">驳回</el-link>
              </template>
            </el-table-column>
            <template #empty>
              <EmptyState description="没有待你审核的请假申请" />
            </template>
          </el-table>
        </div>
      </el-tab-pane>

      <el-tab-pane label="我的请假" name="mine">
        <div class="toolbar">
          <el-select v-model="query.status" placeholder="状态" clearable size="default" style="width: 140px" @change="loadMine">
            <el-option v-for="s in LEAVE_STATUSES" :key="s.value" :label="s.label" :value="s.value" />
          </el-select>
          <el-button :icon="Search" @click="loadMine">查询</el-button>
        </div>
        <div class="card">
          <el-table v-loading="loading" :data="mineRows" size="default" border @row-click="openDetail">
            <el-table-column label="类型" width="90">
              <template #default="{ row }">{{ row.leave_type_label || leaveTypeLabel(row.leave_type) }}</template>
            </el-table-column>
            <el-table-column label="休假区间" min-width="230">
              <template #default="{ row }">
                <span class="mono">{{ row.span_text || dateRangeText(row.start_date, row.end_date) }}</span>
                <div class="text-3 text-12">合计 {{ row.days ?? '-' }} 天</div>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="100">
              <template #default="{ row }">
                <el-tag size="small" :type="statusType(row.status)" effect="plain">{{ row.status_label || leaveStatusLabel(row.status) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="审核人" width="130">
              <template #default="{ row }">
                <span v-if="row.approver_name">{{ row.approver_name }}</span>
                <span v-else-if="row.needs_admin" class="text-3">管理员</span>
                <span v-else class="text-3">-</span>
              </template>
            </el-table-column>
            <el-table-column label="驳回理由" min-width="140" show-overflow-tooltip>
              <template #default="{ row }"><span class="text-danger">{{ row.reject_reason || '' }}</span></template>
            </el-table-column>
            <el-table-column label="提交时间" width="130">
              <template #default="{ row }"><RelativeTime :value="row.created_at" /></template>
            </el-table-column>
            <el-table-column label="操作" width="120" fixed="right">
              <template #default="{ row }">
                <el-link v-if="row.status === 'pending'" type="warning" :underline="false" @click.stop="cancel(row as LeaveItem)">撤回</el-link>
                <el-link type="primary" :underline="false" style="margin-left: 12px" @click.stop="openDetail(row as LeaveItem)">详情</el-link>
              </template>
            </el-table-column>
            <template #empty>
              <EmptyState description="还没有提交过请假">
                <el-button v-if="canApply" type="primary" size="small" @click="openApply">申请休假</el-button>
              </EmptyState>
            </template>
          </el-table>
          <div class="pager">
            <el-pagination
              v-model:current-page="query.page"
              v-model:page-size="query.page_size"
              :total="total"
              :page-sizes="[10, 20, 50]"
              layout="total, sizes, prev, pager, next"
              background
              @current-change="loadMine"
              @size-change="loadMine"
            />
          </div>
        </div>
      </el-tab-pane>

      <el-tab-pane v-if="canApprove" label="全部申请（本组/全部）" name="all">
        <div class="card">
          <el-table v-loading="loading" :data="allRows" size="default" border @row-click="openDetail">
            <el-table-column label="申请人" width="130">
              <template #default="{ row }">
                <span class="bold">{{ row.user_name || `用户${row.user_id}` }}</span>
                <div v-if="row.phone" class="text-3 mono text-12">{{ row.phone }}</div>
              </template>
            </el-table-column>
            <el-table-column label="类型" width="90">
              <template #default="{ row }">{{ row.leave_type_label || leaveTypeLabel(row.leave_type) }}</template>
            </el-table-column>
            <el-table-column label="休假区间" min-width="220">
              <template #default="{ row }"><span class="mono">{{ row.span_text || dateRangeText(row.start_date, row.end_date) }}</span></template>
            </el-table-column>
            <el-table-column label="状态" width="100">
              <template #default="{ row }">
                <el-tag size="small" :type="statusType(row.status)" effect="plain">{{ row.status_label || leaveStatusLabel(row.status) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="当前待谁审核" width="140">
              <template #default="{ row }">
                <span v-if="row.status !== 'pending'" class="text-3">-</span>
                <span v-else-if="row.needs_admin" class="text-warning">管理员</span>
                <span v-else>{{ row.pending_approver_name || `用户${row.pending_approver_id}` }}</span>
              </template>
            </el-table-column>
            <el-table-column label="提交时间" width="130">
              <template #default="{ row }"><RelativeTime :value="row.created_at" /></template>
            </el-table-column>
            <template #empty>
              <EmptyState description="暂无请假记录" />
            </template>
          </el-table>
          <div class="pager">
            <el-pagination
              v-model:current-page="allQuery.page"
              v-model:page-size="allQuery.page_size"
              :total="allTotal"
              :page-sizes="[10, 20, 50]"
              layout="total, sizes, prev, pager, next"
              background
              @current-change="loadAllList"
              @size-change="loadAllList"
            />
          </div>
        </div>
      </el-tab-pane>
    </el-tabs>

    <!-- 详情抽屉：逐日粒度 -->
    <el-drawer v-model="drawer" title="请假详情" size="480px">
      <div v-if="detail" class="detail">
        <el-descriptions :column="1" border size="small">
          <el-descriptions-item label="申请人">{{ detail.user_name }} <span v-if="detail.phone" class="text-3 mono">{{ detail.phone }}</span></el-descriptions-item>
          <el-descriptions-item label="类型">{{ detail.leave_type_label || leaveTypeLabel(detail.leave_type) }}</el-descriptions-item>
          <el-descriptions-item label="休假区间">
            <span class="mono">{{ detail.span_text }}</span>
            <div class="text-3 text-12">合计 {{ detail.days }} 天</div>
          </el-descriptions-item>
          <el-descriptions-item label="状态">
            <el-tag size="small" :type="statusType(detail.status)" effect="plain">{{ detail.status_label }}</el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="事由">{{ detail.reason || '-' }}</el-descriptions-item>
          <el-descriptions-item label="紧急联系人">{{ detail.emergency_contact || '-' }}</el-descriptions-item>
          <el-descriptions-item v-if="detail.reject_reason" label="驳回理由">
            <span class="text-danger">{{ detail.reject_reason }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="提交时间">{{ fmtTime(detail.created_at) }}</el-descriptions-item>
        </el-descriptions>

        <div class="sec-title mt-16">逐日粒度（与日历斜纹一致）</div>
        <div class="daily-list">
          <div v-for="d in detail.daily || []" :key="d.date" class="day-row">
            <span class="mono">{{ d.date }}</span>
            <span class="day-stripe" :class="`s-${d.period}`" />
            <span class="bold">{{ d.period_label }}</span>
            <span v-if="!d.is_boundary" class="text-3 text-12">（中间日期按整天）</span>
          </div>
        </div>

        <div v-if="canApprove && detail.status === 'pending' && detail.user_id !== auth.user?.id" class="drawer-actions">
          <el-button type="primary" @click="approve(detail)">通过</el-button>
          <el-button type="danger" plain @click="reject(detail)">驳回</el-button>
        </div>
      </div>
      <el-skeleton v-else :rows="6" animated />
    </el-drawer>

    <LeaveApplyDialog v-model="applyVisible" @saved="loadAll" />
  </PageContainer>
</template>

<script setup lang="ts">
import { Plus, Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'

import { get, post } from '@/api/http'
import {
  cancelLeave,
  getLeave,
  getLeavePendingCount,
  LEAVE_STATUSES,
  leaveStatusLabel,
  leaveTypeLabel,
  listLeaves,
  type LeaveItem,
  type LeavePendingCount,
} from '@/api/ops'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { fmtTime } from '@/utils/format'
import { dateRangeText } from '@/views/ops/dateUtils'
import LeaveApplyDialog from '@/views/ops/LeaveApplyDialog.vue'

const auth = useAuthStore()
const route = useRoute()
const canApply = computed(() => auth.has('leave:apply'))
const canApprove = computed(() => auth.has('leave:approve'))
/** 组长身份：拥有 leave:approve 或角色含 leader。组长请假免审直接生效（docs/17 §4.3）。 */
const isLeader = computed(() => canApprove.value || (auth.roles as string[]).includes('leader'))

const tab = ref<'todo' | 'mine' | 'all'>('mine')
const loading = ref(false)
const counts = ref<LeavePendingCount>({ to_approve: 0, pending_any: 0, my_pending: 0 })

const mineRows = ref<LeaveItem[]>([])
const total = ref(0)
const todoRows = ref<LeaveItem[]>([])
const allRows = ref<LeaveItem[]>([])
const allTotal = ref(0)

const query = reactive({ page: 1, page_size: 20, status: undefined as string | undefined })
const allQuery = reactive({ page: 1, page_size: 20 })

const drawer = ref(false)
const detail = ref<LeaveItem | null>(null)
const applyVisible = ref(false)

function statusType(status?: string) {
  if (status === 'approved') return 'success'
  if (status === 'pending') return 'warning'
  if (status === 'rejected') return 'danger'
  return 'info'
}

async function loadCounts() {
  counts.value = await getLeavePendingCount().catch(() => ({ to_approve: 0, pending_any: 0, my_pending: 0 }))
}

async function loadMine() {
  loading.value = true
  try {
    const res = await listLeaves({
      page: query.page,
      page_size: query.page_size,
      status: query.status,
      user_id: auth.user?.id,
    }).catch(() => ({ items: [], total: 0 }))
    mineRows.value = (res as { items: LeaveItem[] }).items || []
    total.value = (res as { total: number }).total || 0
  } finally {
    loading.value = false
  }
}

async function loadTodo() {
  if (!canApprove.value) return
  loading.value = true
  try {
    const res = await listLeaves({ pending_for_me: true, page: 1, page_size: 50 }).catch(() => ({ items: [] }))
    todoRows.value = (res as { items: LeaveItem[] }).items || []
  } finally {
    loading.value = false
  }
}

async function loadAllList() {
  if (!canApprove.value) return
  loading.value = true
  try {
    const res = await listLeaves({ page: allQuery.page, page_size: allQuery.page_size }).catch(() => ({ items: [], total: 0 }))
    allRows.value = (res as { items: LeaveItem[] }).items || []
    allTotal.value = (res as { total: number }).total || 0
  } finally {
    loading.value = false
  }
}

async function loadAll() {
  await Promise.all([loadCounts(), loadMine(), loadTodo(), loadAllList()])
}

function openApply() {
  applyVisible.value = true
}

async function openDetail(row: LeaveItem) {
  drawer.value = true
  detail.value = null
  detail.value = await getLeave(row.id).catch(() => null)
}

async function approve(row: LeaveItem) {
  const ok = await ElMessageBox.confirm(`通过 ${row.user_name || '该同事'} 的请假（${row.span_text || ''}）？`, '审核通过', {
    type: 'info',
  }).catch(() => null)
  if (!ok) return
  try {
    await post(`/leaves/${row.id}/approve`, {})
    ElMessage.success('已通过，日历斜纹与通知路由即时生效')
    drawer.value = false
    await loadAll()
  } catch {
    /* 拦截器已提示 */
  }
}

async function reject(row: LeaveItem) {
  const { value } = await ElMessageBox.prompt('驳回理由（必填）', `驳回 ${row.user_name || ''} 的请假`, {
    inputType: 'textarea',
    inputValidator: (v: string) => (!!v && v.trim().length > 0) || '驳回必须填写理由',
  }).catch(() => ({ value: '' } as { value: string }))
  if (!value) return
  try {
    await post(`/leaves/${row.id}/reject`, { reason: value.trim() })
    ElMessage.success('已驳回')
    drawer.value = false
    await loadAll()
  } catch {
    /* 拦截器已提示 */
  }
}

async function cancel(row: LeaveItem) {
  const ok = await ElMessageBox.confirm(`撤回 ${row.span_text || '该条'} 请假申请？撤回后需重新提交。`, '撤回请假', {
    type: 'warning',
  }).catch(() => null)
  if (!ok) return
  try {
    await cancelLeave(row.id)
    ElMessage.success('已撤回')
    await loadAll()
  } catch {
    /* 拦截器已提示 */
  }
}

onMounted(async () => {
  await auth.loadMe().catch(() => null)
  // 有审核权限的人默认落在「待我审核」（组长的第一诉求是处理待办）
  tab.value = canApprove.value ? 'todo' : 'mine'
  await loadAll()
  // 从通知链接进入（/ops/leaves?leave_id=123）：自动切到对应 tab 并打开详情
  await openFromQuery()
})

/** 通知/站外链接带 leave_id 时，自动定位到该请假单并打开详情抽屉 */
async function openFromQuery() {
  const raw = route.query.leave_id
  const id = Number(Array.isArray(raw) ? raw[0] : raw)
  if (!Number.isFinite(id) || id <= 0) return
  const row = [...mineRows.value, ...todoRows.value, ...allRows.value].find((r: LeaveItem) => Number(r.id) === id)
  if (row) {
    openDetail(row)
  } else {
    ElMessage.warning('未找到该请假单，可能已被撤回或无权查看')
  }
}
</script>

<style scoped lang="scss">
.stats-row {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
@media (max-width: 900px) {
  .stats-row { grid-template-columns: minmax(0, 1fr); }
}
.applicant { display: flex; align-items: center; gap: 6px; min-width: 0; }
.tab-badge { margin-left: 4px; }
.sec-title { font-size: 12px; font-weight: 600; color: var(--dsj-text-2); }
.daily-list { display: flex; flex-direction: column; gap: 4px; margin-top: 6px; }
.day-row { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.day-stripe {
  width: 40px;
  height: 12px;
  border: 1px solid var(--dsj-border);
  border-radius: 2px;
  position: relative;
  background-image: repeating-linear-gradient(
    -45deg,
    rgba(47, 107, 255, 0.3) 0,
    rgba(47, 107, 255, 0.3) 2px,
    transparent 2px,
    transparent 6px
  );
  &.s-am { clip-path: polygon(0 0, 100% 0, 100% 50%, 0 50%); background-color: #fafbfc; }
  &.s-pm { clip-path: polygon(0 50%, 100% 50%, 100% 100%, 0 100%); }
}
.drawer-actions { display: flex; gap: 8px; margin-top: 20px; }
</style>
