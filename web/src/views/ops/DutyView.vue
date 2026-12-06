<template>
  <PageContainer title="值班排班" sub="整天值班（无班次）· 排班日历 · 批量选日期 / 每 N 周交替填充 · 休假冲突分级提示">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-button v-if="canManage" type="primary" :icon="Plus" @click="openFill">批量填充</el-button>
    </template>

    <!-- 冲突分级：warning 红 / hint 黄点 -->
    <el-alert
      v-if="warnCount"
      type="warning"
      :closable="false"
      show-icon
      class="mb-12"
      :title="`本区间有 ${warnCount} 条休假冲突提示（${hardCount} 条严重 / ${hintCount} 条仅提示）`"
    >
      <template #default>
        <span class="text-12">严重 = 排班人当天整天或下午休假（当天大部分时间不在岗）；仅提示 = 只请了上午（下午在岗，仍可值班）。</span>
      </template>
    </el-alert>

    <div class="toolbar">
      <el-button :icon="ArrowLeft" circle @click="shiftMonthBy(-1)" />
      <div class="month-title">{{ monthTitle(year, month) }}</div>
      <el-button :icon="ArrowRight" circle @click="shiftMonthBy(1)" />
      <el-button @click="goToday">本月</el-button>
      <div class="spacer" />
      <el-select v-model="filterUser" clearable filterable placeholder="只看某人" size="default" style="width: 180px" @change="load">
        <el-option v-for="u in users" :key="u.id" :label="u.label" :value="u.id" />
      </el-select>
    </div>

    <div class="duty-layout">
      <!-- 排班日历（CSS Grid） -->
      <section class="card cal-card">
        <el-skeleton v-if="loading && !loaded" :rows="7" animated />
        <template v-else>
          <div class="week-head">
            <div v-for="(w, i) in WEEK_LABELS" :key="w" class="week-cell" :class="{ weekend: i >= 5 }">周{{ w }}</div>
          </div>
          <div class="cal-grid">
            <div v-for="cell in cells" :key="cell.date" class="cal-cell" :class="{ 'out-month': !cell.inMonth, weekend: cell.isWeekend, today: cell.isToday, selected: cell.date === selectedDate }" @click="selectDate(cell.date)">
              <div class="cell-head">
                <span class="solar num">{{ cell.day }}</span>
                <el-tag v-if="cell.isToday" size="small" effect="dark" type="primary" class="today-tag">今天</el-tag>
              </div>
              <div class="cell-body">
                <div v-for="s in shiftsOf(cell.date).slice(0, 2)" :key="s.id" class="duty-chip" :class="chipClass(cell.date, s.user_id)">
                  <span>{{ s.user_name || `用户${s.user_id}` }}</span>
                  <span v-if="levelOf(cell.date, s.user_id) === 'warning'" class="warn-mark">!</span>
                  <span v-else-if="levelOf(cell.date, s.user_id) === 'hint'" class="dot dot-yellow" />
                </div>
                <span v-if="shiftsOf(cell.date).length > 2" class="chip-more">+{{ shiftsOf(cell.date).length - 2 }}</span>
                <span v-if="!shiftsOf(cell.date).length" class="no-duty">未排班</span>
              </div>
            </div>
          </div>
        </template>
      </section>

      <!-- 右侧：选中日详情 + 冲突列表 -->
      <aside class="side">
        <div class="card side-card">
          <div class="side-title">{{ shortDate(selectedDate) }} {{ weekdayLabel(selectedDate) }}</div>
          <div v-if="selectedShifts.length" class="shift-list">
            <div v-for="s in selectedShifts" :key="s.id" class="shift-row">
              <UserAvatar :name="s.user_name || '?'" :size="24" />
              <div class="shift-main">
                <div class="bold">{{ s.user_name || `用户${s.user_id}` }}</div>
                <div v-if="s.phone" class="text-3 mono text-12">{{ s.phone }}</div>
                <div v-if="s.note" class="text-3 text-12">{{ s.note }}</div>
              </div>
              <span v-if="levelOf(selectedDate, s.user_id) === 'warning'" class="sev-red">休假冲突</span>
              <span v-else-if="levelOf(selectedDate, s.user_id) === 'hint'" class="sev-yellow">上午休假</span>
              <el-button v-if="canManage" size="small" text :icon="Delete" @click="removeShift(s)" />
            </div>
          </div>
          <div v-else class="empty-line">当天未安排值班</div>
          <div class="side-actions">
            <el-button v-if="canManage" size="small" type="primary" plain :icon="Plus" @click="openAddSingle">加值班人</el-button>
          </div>
        </div>

        <div class="card side-card">
          <div class="side-title">冲突提示（{{ warnings.length }}）</div>
          <div v-if="warnings.length" class="warn-list">
            <div v-for="(w, i) in warnings" :key="`${w.date}-${w.user_id}-${i}`" class="warn-row" @click="selectDate(w.date)">
              <span class="dot" :class="w.level === 'warning' ? 'dot-red' : 'dot-yellow'" />
              <span class="mono text-2">{{ w.date.slice(5) }}</span>
              <span :class="w.level === 'warning' ? 'text-danger' : 'text-warning'">{{ w.message }}</span>
            </div>
          </div>
          <div v-else class="empty-line">本区间无休假冲突</div>
        </div>
      </aside>
    </div>

    <!-- 单人加值班 -->
    <el-dialog v-model="addVisible" :title="`加值班人 · ${selectedDate}`" width="440px">
      <el-form label-width="80px">
        <el-form-item label="值班人">
          <el-select v-model="addUserIds" multiple filterable style="width: 100%">
            <el-option v-for="u in users" :key="u.id" :label="u.label" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="addNote" maxlength="255" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="addVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="addSingle">保存</el-button>
      </template>
    </el-dialog>

    <DutyFillDialog v-model="fillVisible" :default-date="selectedDate" @saved="load" />
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowLeft, ArrowRight, Delete, Plus, Refresh } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, ref } from 'vue'

import {
  createDutyShifts,
  deleteDutyShift,
  listDutyShifts,
  type DutyShift,
  type DutyWarning,
} from '@/api/ops'
import { fetchUserOptions, type UserOption } from '@/api/users'
import PageContainer from '@/components/common/PageContainer.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { monthCells, monthTitle, shiftMonth, shortDate, todayISO, weekdayLabel, WEEK_LABELS } from '@/views/ops/dateUtils'
import DutyFillDialog from '@/views/ops/DutyFillDialog.vue'

const auth = useAuthStore()
const canManage = computed(() => auth.has('duty:manage'))

const now = new Date()
const year = ref(now.getFullYear())
const month = ref(now.getMonth() + 1)
const todayIso = todayISO()
const selectedDate = ref(todayIso)

const loading = ref(false)
const loaded = ref(false)
const saving = ref(false)
const byDate = ref<Record<string, DutyShift[]>>({})
const warnings = ref<DutyWarning[]>([])
const users = ref<{ id: number; label: string }[]>([])
const filterUser = ref<number | undefined>(undefined)

const fillVisible = ref(false)
const addVisible = ref(false)
const addUserIds = ref<number[]>([])
const addNote = ref('')

const cells = computed(() => monthCells(year.value, month.value))

const warnCount = computed(() => warnings.value.length)
const hintCount = computed(() => warnings.value.filter((w) => w.level === 'hint').length)
const hardCount = computed(() => warnings.value.filter((w) => w.level === 'warning').length)

const selectedShifts = computed(() => byDate.value[selectedDate.value] || [])

/** 冲突级别索引：`date:user_id` → level */
const levelIndex = computed(() => {
  const map: Record<string, string> = {}
  for (const w of warnings.value) map[`${w.date}:${w.user_id}`] = w.level
  return map
})

function shiftsOf(iso: string): DutyShift[] {
  return byDate.value[iso] || []
}

function levelOf(iso: string, userId: number): string | undefined {
  return levelIndex.value[`${iso}:${userId}`]
}

function chipClass(iso: string, userId: number) {
  const level = levelOf(iso, userId)
  return { 'chip-warn': level === 'warning', 'chip-hint': level === 'hint' }
}

function monthBounds() {
  const pad = (n: number) => String(n).padStart(2, '0')
  const last = new Date(year.value, month.value, 0).getDate()
  return { from: `${year.value}-${pad(month.value)}-01`, to: `${year.value}-${pad(month.value)}-${pad(last)}` }
}

async function load() {
  loading.value = true
  const { from, to } = monthBounds()
  // 多查前后 7 天覆盖补位格子
  const f = new Date(`${from}T00:00:00`)
  f.setDate(f.getDate() - 7)
  const t = new Date(`${to}T00:00:00`)
  t.setDate(t.getDate() + 7)
  const padDate = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
  try {
    const res = await listDutyShifts({
      from: padDate(f),
      to: padDate(t),
      user_id: filterUser.value || undefined,
    }).catch(() => ({ items: [], by_date: {}, total: 0, from, to, warnings: [] }))
    byDate.value = res.by_date || {}
    warnings.value = res.warnings || []
  } finally {
    loading.value = false
    loaded.value = true
  }
}

function selectDate(iso: string) {
  selectedDate.value = iso
}

function shiftMonthBy(delta: number) {
  const next = shiftMonth(year.value, month.value, delta)
  year.value = next.year
  month.value = next.month
  load()
}

function goToday() {
  const d = new Date()
  year.value = d.getFullYear()
  month.value = d.getMonth() + 1
  selectedDate.value = todayIso
  load()
}

function openFill() {
  fillVisible.value = true
}

function openAddSingle() {
  addUserIds.value = []
  addNote.value = ''
  addVisible.value = true
}

async function addSingle() {
  if (!addUserIds.value.length) {
    ElMessage.warning('请选择值班人')
    return
  }
  saving.value = true
  try {
    const res = await createDutyShifts({ dates: [selectedDate.value], user_ids: addUserIds.value, note: addNote.value.trim() || null })
    if (res.has_warning) ElMessage.warning('已保存，但存在休假冲突（已标红）')
    else if (res.has_hint) ElMessage.info('已保存（有上午休假的提示）')
    else ElMessage.success('已保存')
    addVisible.value = false
    await load()
  } catch {
    /* 拦截器已提示（含 409 DUTY_CONFLICT） */
  } finally {
    saving.value = false
  }
}

async function removeShift(s: DutyShift) {
  const ok = await ElMessageBox.confirm(`取消 ${shortDate(s.duty_date)} ${s.user_name || ''} 的值班？`, '取消值班', {
    type: 'warning',
  }).catch(() => null)
  if (!ok) return
  await deleteDutyShift(s.id)
  ElMessage.success('已取消')
  await load()
}

async function loadUsers() {
  const opts: UserOption[] = await fetchUserOptions()
  users.value = opts.map((u) => ({ id: u.id, label: u.org_name ? `${u.display_name}（${u.org_name}）` : u.display_name }))
}

void shiftMonthBy
onMounted(() => {  load()
  loadUsers()
})
</script>

<style scoped lang="scss">
.mb-12 { margin-bottom: 12px; }
.month-title { font-size: 16px; font-weight: 600; min-width: 120px; text-align: center; }
.duty-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 320px;
  gap: 16px;
  align-items: start;
}
@media (max-width: 1200px) {
  .duty-layout { grid-template-columns: minmax(0, 1fr); }
}
.side { display: flex; flex-direction: column; gap: 16px; }
.side-card { padding: 14px; }
.side-title { font-size: 13px; font-weight: 600; margin-bottom: 10px; }

/* 日历 */
.cal-card { padding: 12px; }
.week-head {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  border-bottom: 1px solid var(--dsj-border);
  margin-bottom: 4px;
  .week-cell {
    text-align: center; font-size: 12px; color: var(--dsj-text-3); padding: 6px 0; font-weight: 600;
    &.weekend { color: var(--dsj-danger); }
  }
}
.cal-grid {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  grid-auto-rows: minmax(76px, auto);
  gap: 4px;
}
.cal-cell {
  border: 1px solid var(--dsj-border-soft);
  border-radius: var(--dsj-radius-sm);
  padding: 4px 5px;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 3px;
  overflow: hidden;
  &:hover { border-color: #c3d3ff; }
  &.out-month { opacity: 0.5; background: #fbfcfd; }
  &.weekend { background: #fcfdfe; }
  &.today { border-color: var(--dsj-primary); }
  &.selected { border-color: var(--dsj-primary); box-shadow: 0 0 0 2px var(--dsj-primary-soft) inset; }
}
.cell-head { display: flex; align-items: center; gap: 4px; .solar { font-size: 15px; font-weight: 600; } .today-tag { transform: scale(0.8); transform-origin: left center; } }
.cell-body { display: flex; flex-direction: column; gap: 2px; }
.duty-chip {
  display: flex;
  align-items: center;
  gap: 3px;
  font-size: 11px;
  line-height: 15px;
  padding: 0 4px;
  border-radius: 3px;
  background: var(--dsj-primary-soft);
  color: var(--dsj-primary);
  overflow: hidden;
  white-space: nowrap;
  span:first-child { overflow: hidden; text-overflow: ellipsis; }
  &.chip-warn { background: #fee2e2; color: var(--dsj-danger); font-weight: 600; }
  &.chip-hint { background: #fef3c7; color: #92400e; }
}
.warn-mark { margin-left: auto; font-weight: 700; }
.chip-more { font-size: 11px; color: var(--dsj-text-3); }
.no-duty { font-size: 11px; color: #d1d5db; }

/* 右侧 */
.shift-list { display: flex; flex-direction: column; gap: 8px; }
.shift-row { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.shift-main { flex: 1; min-width: 0; }
.sev-red { color: var(--dsj-danger); font-size: 11px; font-weight: 600; }
.sev-yellow { color: #92400e; font-size: 11px; }
.empty-line { font-size: 12px; color: var(--dsj-text-3); }
.side-actions { margin-top: 10px; }
.warn-list { display: flex; flex-direction: column; gap: 6px; max-height: 320px; overflow: auto; }
.warn-row { display: flex; align-items: flex-start; gap: 6px; font-size: 12px; line-height: 18px; cursor: pointer; }
.dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex-shrink: 0; margin-top: 6px; }
.dot-red { background: var(--dsj-danger); }
.dot-yellow { background: var(--dsj-warning); }
</style>
