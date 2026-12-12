<template>
  <PageContainer title="数据备份" sub="数据库整库快照：手动 / 定时 / 升级前自动备份" :embedded="embedded">
    <!-- ==================== ① 定时备份设置 ==================== -->
    <el-card shadow="never" class="sched-card">
      <template #header>
        <div class="card-head">
          <span class="card-title">定时备份</span>
          <div class="head-right">
            <span v-if="sched.enabled && sched.next_run_at" class="next-run">
              下次执行：{{ fmtLocal(sched.next_run_at) }}
            </span>
            <el-switch
              v-model="sched.enabled"
              :disabled="!canConfig"
              active-text="已开启"
              inactive-text="已关闭"
              inline-prompt
            />
          </div>
        </div>
      </template>

      <el-form :model="sched" label-width="88px" :disabled="!canConfig" class="sched-form">
        <el-row :gutter="16">
          <el-col :span="6">
            <el-form-item label="周期">
              <el-select v-model="sched.freq" :disabled="!sched.enabled || !canConfig" class="w-full">
                <el-option label="每天" value="daily" />
                <el-option label="每周" value="weekly" />
                <el-option label="每月" value="monthly" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="6">
            <el-form-item label="时间">
              <el-time-select
                v-model="sched.time"
                start="00:00"
                step="00:30"
                end="23:30"
                :disabled="!sched.enabled || !canConfig"
                placeholder="选择时间"
                class="w-full"
              />
            </el-form-item>
          </el-col>
          <el-col v-if="sched.freq === 'weekly'" :span="6">
            <el-form-item label="星期几">
              <el-select v-model="sched.dow" :disabled="!sched.enabled || !canConfig" class="w-full">
                <el-option v-for="(label, i) in DOW_LABELS" :key="i" :label="`周${label}`" :value="i" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col v-if="sched.freq === 'monthly'" :span="6">
            <el-form-item label="每月几号">
              <el-input-number
                v-model="sched.dom"
                :min="1"
                :max="sched.max_dom"
                :disabled="!sched.enabled || !canConfig"
                class="w-full"
              />
            </el-form-item>
          </el-col>
          <el-col :span="6">
            <el-form-item label="保留份数">
              <el-input-number v-model="sched.keep" :min="1" :max="100" :disabled="!canConfig" class="w-full" />
            </el-form-item>
          </el-col>
        </el-row>

        <div class="hint-row">
          <el-text size="small" type="info">
            {{ sched.enabled ? `将于 ${sched.cron_label} 自动备份` : '定时备份已关闭，仅在手动或升级前触发' }}
            · 保留最近 {{ sched.keep }} 份{{ lastSizeHint }}
          </el-text>
          <el-button v-if="canConfig" type="primary" :loading="saving" @click="saveSchedule">保存设置</el-button>
        </div>
      </el-form>
    </el-card>

    <!-- ==================== ② 手动备份 + 列表 ==================== -->
    <el-card shadow="never" class="list-card">
      <template #header>
        <div class="card-head">
          <span class="card-title">备份记录</span>
          <div class="head-right">
            <el-text size="small" :type="diskDanger ? 'danger' : 'info'">
              磁盘剩余 {{ fmtSize(meta.disk_free_bytes) }}
            </el-text>
            <el-tooltip
              :disabled="!hasRunning"
              content="已有备份在进行中，请等待完成"
              placement="top"
            >
              <span>
                <el-button
                  v-if="canCreate"
                  type="primary"
                  :loading="creating"
                  :disabled="hasRunning"
                  @click="startBackup"
                >
                  立即备份
                </el-button>
              </span>
            </el-tooltip>
            <el-button :loading="loading" @click="refreshAll">刷新</el-button>
          </div>
        </div>
      </template>

      <el-alert
        v-if="meta.last_success"
        class="mb-8"
        type="success"
        :closable="false"
        show-icon
        :title="`上次成功备份：${fmtLocal(meta.last_success.created_at)}（${fmtSize(meta.last_success.size_bytes)}）`"
      />

      <el-table v-loading="loading" :data="items" stripe empty-text="还没有备份记录">
        <el-table-column label="时间" min-width="160">
          <template #default="{ row }">{{ fmtLocal(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="大小" width="110">
          <template #default="{ row }">{{ row.size_bytes ? fmtSize(row.size_bytes) : '-' }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="90">
          <template #default="{ row }">{{ row.duration_ms ? `${(row.duration_ms / 1000).toFixed(1)}s` : '-' }}</template>
        </el-table-column>
        <el-table-column label="状态" width="120">
          <template #default="{ row }">
            <el-tooltip :disabled="!row.error_msg" :content="row.error_msg || ''" placement="top">
              <el-tag :type="statusType(row.status)" size="small">
                <span v-if="row.status === 'running'" class="spin">●</span>
                {{ statusLabel(row.status) }}
              </el-tag>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="触发" width="130">
          <template #default="{ row }">
            <span class="trigger">{{ triggerLabel(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="note" label="备注" min-width="140" show-overflow-tooltip />
        <el-table-column label="操作" width="150" align="right">
          <template #default="{ row }">
            <el-button
              v-if="canDownload && row.status === 'success'"
              link
              type="primary"
              size="small"
              @click="onDownload(row)"
            >
              下载
            </el-button>
            <el-button
              v-if="canDelete && row.status !== 'running'"
              link
              type="danger"
              size="small"
              @click="onDelete(row)"
            >
              删除
            </el-button>
            <span v-if="!canDownload && !canDelete" class="muted">—</span>
          </template>
        </el-table-column>
      </el-table>

      <div class="pager">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :total="total"
          :page-sizes="[10, 20, 50]"
          layout="total, sizes, prev, pager, next"
          background
          @current-change="loadList"
          @size-change="loadList"
        />
      </div>
    </el-card>
  </PageContainer>
</template>

<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'

import PageContainer from '@/components/common/PageContainer.vue'
import {
  createBackup,
  deleteBackup,
  downloadBackup,
  getBackupMeta,
  getBackupSchedule,
  listBackups,
  updateBackupSchedule,
  type BackupItem,
  type BackupMeta,
  type BackupSchedule,
  type BackupStatus,
} from '@/api/backup'
import { useAuthStore } from '@/stores/auth'

// 第 17 轮起的 Tab 页约定：由父页面渲染页头，子页面只渲染内容
withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false })

const DOW_LABELS = ['一', '二', '三', '四', '五', '六', '日']

const auth = useAuthStore()
const canCreate = computed(() => auth.isAdmin || auth.has('backup:create'))
const canDownload = computed(() => auth.isAdmin || auth.has('backup:download'))
const canDelete = computed(() => auth.isAdmin || auth.has('backup:delete'))
const canConfig = computed(() => auth.isAdmin || auth.has('backup:config'))

const loading = ref(false)
const creating = ref(false)
const saving = ref(false)
const items = ref<BackupItem[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)

const meta = reactive<BackupMeta>({
  disk_total_bytes: 0,
  disk_free_bytes: 0,
  counts: {},
  keep: 10,
  last_success: null,
  next_scheduled_at: null,
})

const sched = reactive<BackupSchedule>({
  enabled: false,
  freq: 'daily',
  freq_label: '每天',
  time: '02:00',
  dow: 0,
  dom: 1,
  keep: 10,
  catchup_hours: 24,
  cron_label: '每天 02:00',
  next_run_at: null,
  max_dom: 28,
})

const hasRunning = computed(() => items.value.some((r) => r.status === 'running' || r.status === 'queued'))
const diskDanger = computed(() => meta.disk_total_bytes > 0 && meta.disk_free_bytes / meta.disk_total_bytes < 0.1)
const lastSizeHint = computed(() =>
  meta.last_success?.size_bytes ? `（每份约 ${fmtSize(meta.last_success.size_bytes)}）` : '',
)

// ---------------------------------------------------------------- 格式化
function fmtSize(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let v = bytes
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i += 1
  }
  return `${v.toFixed(v >= 10 || i === 0 ? 0 : 1)} ${units[i]}`
}

/** 后端返回的是 UTC ISO 串，统一按本地时区展示（与全站口径一致） */
function fmtLocal(iso: string | null | undefined): string {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function statusLabel(s: BackupStatus): string {
  return { queued: '排队中', running: '进行中', success: '成功', failed: '失败' }[s] || s
}

function statusType(s: BackupStatus): 'info' | 'warning' | 'success' | 'danger' {
  return ({ queued: 'info', running: 'warning', success: 'success', failed: 'danger' } as const)[s] || 'info'
}

function triggerLabel(row: BackupItem): string {
  if (row.trigger_source === 'scheduled') return '定时'
  if (row.trigger_source === 'upgrade') return '升级前'
  if (row.trigger_source === 'cli') return '命令行'
  return row.triggered_by ? '手动' : '手动'
}

// ---------------------------------------------------------------- 数据
let timer: number | null = null

async function loadList() {
  loading.value = true
  try {
    const res = await listBackups({ page: page.value, page_size: pageSize.value })
    items.value = res.items
    total.value = res.total
    // 有任务在跑就继续轮询，全部结束就停（不空转请求）
    if (hasRunning.value) schedulePoll()
    else stopPoll()
  } finally {
    loading.value = false
  }
}

async function loadMeta() {
  try {
    const m = await getBackupMeta()
    Object.assign(meta, m)
  } catch {
    /* 顶部信息失败不影响列表 */
  }
}

async function loadSchedule() {
  try {
    Object.assign(sched, await getBackupSchedule())
  } catch {
    /* 设置区失败时保持默认值，保存按钮仍可用 */
  }
}

async function refreshAll() {
  await Promise.all([loadList(), loadMeta(), loadSchedule()])
}

function schedulePoll() {
  if (timer !== null) return
  timer = window.setInterval(async () => {
    await loadList()
    await loadMeta()
  }, 1500)
}

function stopPoll() {
  if (timer !== null) {
    window.clearInterval(timer)
    timer = null
  }
}

// ---------------------------------------------------------------- 操作
async function startBackup() {
  creating.value = true
  try {
    await createBackup()
    ElMessage.success('已提交备份任务，正在执行…')
    await refreshAll()
  } catch {
    /* http.ts 已统一弹错误（含 409「已有备份进行中」） */
  } finally {
    creating.value = false
  }
}

async function saveSchedule() {
  saving.value = true
  try {
    const res = await updateBackupSchedule({
      enabled: sched.enabled,
      freq: sched.freq,
      time: sched.time,
      dow: sched.dow,
      dom: sched.dom,
      keep: sched.keep,
    })
    Object.assign(sched, res)
    ElMessage.success(res.enabled ? `已保存，下次执行：${fmtLocal(res.next_run_at)}` : '已保存，定时备份已关闭')
    await loadMeta()
  } finally {
    saving.value = false
  }
}

async function onDownload(row: BackupItem) {
  try {
    await downloadBackup(row)
  } catch {
    /* http.ts 统一提示 */
  }
}

async function onDelete(row: BackupItem) {
  try {
    await ElMessageBox.confirm(
      `确定删除备份「${row.filename}」吗？删除后无法恢复，且该时间点的数据将不再可回滚。`,
      '删除备份',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await deleteBackup(row.id)
    ElMessage.success('已删除')
    await refreshAll()
  } catch {
    /* http.ts 统一提示 */
  }
}

onMounted(() => {
  refreshAll()
})

onBeforeUnmount(() => {
  stopPoll()
})
</script>

<style scoped>
.w-full { width: 100%; }
.mb-8 { margin-bottom: 8px; }

.sched-card { margin-bottom: 12px; }
.card-head { display: flex; align-items: center; justify-content: space-between; }
.card-title { font-size: 15px; font-weight: 600; }
.head-right { display: flex; align-items: center; gap: 12px; }
.next-run { font-size: 13px; color: var(--el-text-color-secondary); }

.sched-form :deep(.el-form-item) { margin-bottom: 8px; }
.hint-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-top: 4px;
  border-top: 1px dashed var(--el-border-color-lighter);
  margin-top: 4px;
}

.trigger { font-size: 13px; color: var(--el-text-color-regular); }
.muted { color: var(--el-text-color-placeholder); }
.pager { display: flex; justify-content: flex-end; padding-top: 12px; }

/* 进行中的小圆点呼吸一下，避免看起来"卡住了" */
.spin { display: inline-block; animation: pulse 1.2s ease-in-out infinite; margin-right: 2px; }
@keyframes pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.25; }
}
</style>
