<template>
  <PageContainer
    title="运维日历"
    sub="节日 / 法定节假日 / 请假 / 值班 / 分类负责人 —— 也是预警判定的输入（节假日不判定、休假人跳过通知）"
  >
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="loadAll">刷新</el-button>
      <el-button v-if="canManage" :icon="Calendar" @click="holidayVisible = true">维护节假日</el-button>
      <el-button v-if="canManageDuty" :icon="Clock" @click="dutyVisible = true">排班</el-button>
    </template>

    <!-- 某年节假日未录入：黄色提醒（docs/17 §3.4） -->
    <el-alert
      v-if="yearWarning"
      type="warning"
      :closable="false"
      show-icon
      class="mb-12"
      :title="yearWarning"
    >
      <template #default>
        <div class="flex gap-8">
          <span class="text-12">{{ yearWarningDetail }}</span>
          <el-link v-if="canManage" type="primary" :underline="false" @click="holidayVisible = true">立即补录 →</el-link>
        </div>
      </template>
    </el-alert>
    <el-alert
      v-if="nextYearWarning"
      type="warning"
      :closable="false"
      show-icon
      class="mb-12"
      :title="nextYearWarning"
    >
      <template #default>
        <span class="text-12">{{ nextYearWarningDetail }}</span>
        <el-link v-if="canManage" type="primary" :underline="false" style="margin-left: 8px" @click="goYear(nextYear!)">
          去补录 {{ nextYear }} →
        </el-link>
      </template>
    </el-alert>

    <!-- 工具栏 -->
    <div class="toolbar">
      <el-button :icon="ArrowLeft" circle @click="goShift(-1)" />
      <div class="month-title">{{ monthTitle(year, month) }}</div>
      <el-button :icon="ArrowRight" circle @click="goShift(1)" />
      <el-button :disabled="isThisMonth" @click="goToday">今天</el-button>
      <div class="spacer" />
      <el-input v-model="keyword" placeholder="通讯录找电话（姓名/手机号）" size="default" clearable style="width: 210px" :prefix-icon="Search" @keyup.enter="searchDirectory" />
      <el-button :icon="User" @click="router.push('/ops/directory')">通讯录</el-button>
    </div>

    <div class="cal-layout">
      <!-- 左：月历网格（CSS Grid 自绘，不依赖任何日历库） -->
      <section class="card cal-card">
        <div class="week-head">
          <div v-for="(w, i) in WEEK_LABELS" :key="w" class="week-cell" :class="{ weekend: i >= 5 }">周{{ w }}</div>
        </div>

        <el-skeleton v-if="firstLoading" :rows="8" animated style="padding: 12px" />

        <div v-else class="grid-wrap">
          <div class="cal-grid">
            <div
              v-for="cell in cells"
              :key="cell.date"
              class="cal-cell"
              :class="cellClasses(cell)"
              @click="selectDate(cell.date)"
            >
              <div class="cell-head">
                <span class="solar num">{{ cell.day }}</span>
                <!-- 农历小字：每个日期都显示日序（初一…三十）；命中节日时节日名由下方 🎉 角标展示 -->
                <span v-if="lunarText(cell.date)" class="lunar ellipsis">{{ lunarText(cell.date) }}</span>
                <el-tag v-if="cell.date === todayIso" size="small" effect="dark" type="primary" class="today-tag">今天</el-tag>
              </div>

              <!-- 事件条（Apple 日历风格）：请假与值班不再用斜纹，改为可读的文字事件
                   「张三 休假一天」/「李四 上午病假」/「王五 值班一天」 -->
              <div v-if="cellEvents(cell.date).length" class="events">
                <el-tooltip
                  v-for="ev in cellEvents(cell.date).slice(0, maxCellEvents)"
                  :key="ev.key"
                  :content="ev.tip"
                  placement="top"
                  :show-after="300"
                >
                  <span class="ev" :class="`ev-${ev.kind}`">
                    <span class="ev-text ellipsis">{{ ev.text }}</span>
                  </span>
                </el-tooltip>
                <span
                  v-if="cellEvents(cell.date).length > maxCellEvents"
                  class="ev ev-more"
                  @click.stop="selectDate(cell.date)"
                >
                  +{{ cellEvents(cell.date).length - maxCellEvents }}
                </span>
              </div>

              <div class="marks">
                <!-- 节日 🎉（浅色角标，只读） -->
                <el-tooltip v-for="f in festivalMarks(cell.date).slice(0, 1)" :key="`f-${f.name}`" :content="`节日 · ${f.name}（自动生成，只读）`" placement="top">
                  <span class="mark mark-festival">🎉 {{ f.name }}</span>
                </el-tooltip>
                <!-- 法定节假日 / 调休 / 维护 / 月结 📅（深色实心块，人工维护） -->
                <el-tooltip v-for="e in entryMarks(cell.date).slice(0, 1)" :key="`e-${e.id}`" :content="`${e.kind_label || kindLabel(e.kind)} · ${e.name}`" placement="top">
                  <span class="mark mark-entry" :class="`mark-${e.kind}`">
                    <span class="mk-ico">{{ kindIcon(e.kind) }}</span>{{ e.name }}
                  </span>
                </el-tooltip>
                <!-- 值班已改为上方事件条展示（「王五 值班一天」），这里不再重复 -->
                <!-- 格子内最多 2 个标记，其余折叠为 +N -->
                <span v-if="overflowCount(cell.date) > 0" class="mark mark-more" @click.stop="selectDate(cell.date)">+{{ overflowCount(cell.date) }}</span>
              </div>
            </div>
          </div>

          <div v-if="loadError" class="cal-error">
            <EmptyState description="日历数据加载失败（后端可能未启动）">
              <el-button size="small" @click="loadAll">重试</el-button>
            </EmptyState>
          </div>
        </div>

        <div class="legend">
          <span class="lg"><span class="mark mark-festival">🎉 节日</span>自动生成 · 只读 · 不影响判定</span>
          <span class="lg"><span class="mark mark-entry mark-holiday">📅 法定节假日</span>人工维护 · 影响判定</span>
          <span class="lg"><span class="mark mark-entry mark-workday">🔧 调休补班</span></span>
          <span class="lg"><span class="mark mark-entry mark-maintenance">🏢 计划维护</span></span>
          <span class="lg"><span class="ev ev-leave" style="display: inline-flex"><span class="ev-text">张三 休假一天</span></span>请假（已生效）</span>
          <span class="lg"><span class="ev ev-leave-pending" style="display: inline-flex"><span class="ev-text">李四 上午病假</span></span>待审核</span>
          <span class="lg"><span class="ev ev-duty" style="display: inline-flex"><span class="ev-text">王五 值班一天</span></span>值班</span>
        </div>
      </section>

      <!-- 右：今日面板 -->
      <aside class="card panel-card">
        <div class="panel-head">
          <div>
            <div class="panel-date">{{ shortDate(selectedDate) }} <span class="text-3">{{ weekdayLabel(selectedDate) }}</span></div>
            <div class="panel-lunar">{{ selectedLunar }} <span v-if="selectedFestivals.length" class="fest-node">🎉 {{ selectedFestivals.join(' · ') }}</span></div>
          </div>
          <el-button v-if="selectedDate !== todayIso" size="small" text @click="selectDate(todayIso)">回到今天</el-button>
        </div>

        <el-skeleton v-if="detailLoading" :rows="6" animated />

        <template v-else>
          <!-- 冲突提示 -->
          <div v-if="dayConflicts.length" class="panel-sec conflict-sec">
            <div class="sec-title">⚠️ 冲突提示</div>
            <div v-for="(c, i) in dayConflicts" :key="i" class="conflict-item" :class="c.severity === 'error' ? 'is-error' : 'is-warn'">
              <span class="dot" :class="c.severity === 'error' ? 'dot-red' : 'dot-yellow'" />
              <span>{{ c.msg }}</span>
            </div>
          </div>

          <!-- 值班 -->
          <div class="panel-sec">
            <div class="sec-title">🛡 今日值班</div>
            <div v-if="dayDuties.length" class="person-list">
              <div v-for="d in dayDuties" :key="d.id" class="person">
                <UserAvatar :name="d.name || '?'" :size="22" />
                <span class="p-name">{{ d.name || `用户${d.user_id}` }}</span>
                <span v-if="phoneOf(d.user_id)" class="p-phone mono">{{ phoneOf(d.user_id) }}</span>
                <span v-else class="text-3 text-12">无手机号</span>
                <el-button v-if="phoneOf(d.user_id)" size="small" text :icon="CopyDocument" @click="copy(phoneOf(d.user_id)!)" />
              </div>
            </div>
            <div v-else class="empty-line">当天未安排值班人</div>
          </div>

          <!-- 休假 -->
          <div class="panel-sec">
            <div class="sec-title">😴 休假中</div>
            <div v-if="dayLeaves.length" class="person-list">
              <div v-for="l in dayLeaves" :key="l.id" class="person">
                <UserAvatar :name="l.name || '?'" :size="22" />
                <span class="p-name">{{ l.name || `用户${l.user_id}` }}</span>
                <el-tag size="small" effect="plain" :type="l.status === 'pending' ? 'warning' : 'info'">
                  {{ l.type_label || leaveTypeLabel(l.type) }} · {{ l.period_label || periodLabel(l.period) }}
                </el-tag>
                <span v-if="l.status === 'pending'" class="text-warning text-12">未审核</span>
                <span class="text-3 text-12">{{ dateRangeText(l.start_date, l.end_date) }}</span>
              </div>
            </div>
            <div v-else class="empty-line">无人休假（休假人不会被派预警通知）</div>
          </div>

          <!-- 分类 A/B 角 -->
          <div class="panel-sec">
            <div class="sec-title">👥 资源分类负责人（A / B 角）</div>
            <div v-if="categoryOwners.length" class="owner-list">
              <div v-for="c in categoryOwners" :key="c.category_id" class="owner-row">
                <span class="own-cat ellipsis">{{ c.category_name || `分类${c.category_id}` }}</span>
                <span class="own-a">A：{{ personText(c.A) }}</span>
                <span class="own-b">B：{{ personText(c.B) }}</span>
              </div>
            </div>
            <div v-else class="empty-line">
              未配置分类 A/B 角
              <el-link v-if="canSetOwner" type="primary" :underline="false" @click="ownerVisible = true">去设置 →</el-link>
            </div>
          </div>

          <!-- 当日条目 -->
          <div class="panel-sec">
            <div class="sec-title">📅 日历条目</div>
            <div v-if="dayEntries.length" class="entry-list">
              <div v-for="e in dayEntries" :key="e.id" class="entry-row">
                <span class="entry-name">{{ e.name }}</span>
                <el-tag size="small" effect="plain">{{ e.kind_label || kindLabel(e.kind) }}</el-tag>
                <span class="text-3 text-12">{{ effectText(e.effect) }}</span>
              </div>
            </div>
            <div v-else class="empty-line">当天无节假日/维护/月结条目</div>
          </div>

          <div class="panel-foot">
            <el-button v-if="canApply" size="small" :icon="Document" @click="leaveVisible = true">请假</el-button>
            <el-button v-if="canManageDuty" size="small" :icon="Clock" @click="dutyVisible = true">排班</el-button>
            <el-button size="small" :icon="Refresh" @click="selectDate(selectedDate)">刷新</el-button>
          </div>
        </template>
      </aside>
    </div>

    <HolidayEntryDialog v-model="holidayVisible" :year="year" :can-manage="canManage" @changed="onHolidayChanged" />
    <DutyFillDialog v-model="dutyVisible" :default-date="selectedDate" @saved="loadAll" />
    <LeaveApplyDialog v-model="leaveVisible" :default-date="selectedDate" @saved="loadAll" />
    <CategoryOwnerDialog v-model="ownerVisible" />
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowLeft, ArrowRight, Calendar, Clock, CopyDocument, Document, Refresh, Search, User } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { safeGet } from '@/api/http'
import {
  getCalendar,
  getCalendarDay,
  getOnDutyPanel,
  getYearStatus,
  kindLabel,
  leaveTypeLabel,
  periodLabel,
  type CalendarDay,
  type CalendarDayDetail,
  type CalendarEntry,
  type CategoryOwnerContact,
  type DayConflict,
  type DayDuty,
  type DayLeave,
  type OnDutyPanel,
  type OwnerPerson,
  type YearStatus,
} from '@/api/ops'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { dateRangeText, monthCells, monthTitle, shiftMonth, shortDate, todayISO, weekdayLabel, WEEK_LABELS } from '@/views/ops/dateUtils'
import CategoryOwnerDialog from '@/views/ops/CategoryOwnerDialog.vue'
import DutyFillDialog from '@/views/ops/DutyFillDialog.vue'
import HolidayEntryDialog from '@/views/ops/HolidayEntryDialog.vue'
import LeaveApplyDialog from '@/views/ops/LeaveApplyDialog.vue'

const router = useRouter()
const auth = useAuthStore()

const canManage = computed(() => auth.has('calendar:manage'))
const canManageDuty = computed(() => auth.has('duty:manage'))
const canApply = computed(() => auth.has('leave:apply'))
const canSetOwner = computed(() => auth.has('category:owner'))

const now = new Date()
const year = ref(now.getFullYear())
const month = ref(now.getMonth() + 1)
const todayIso = todayISO()

const loading = ref(false)
const firstLoading = ref(true)
const loadError = ref(false)
const keyword = ref('')

const daysMap = ref<Record<string, CalendarDay>>({})
const yearStatus = ref<YearStatus | null>(null)

const selectedDate = ref(todayIso)
const detail = ref<CalendarDayDetail | null>(null)
const detailLoading = ref(false)
const panelByDate = ref<Record<string, OnDutyPanel>>({})

const holidayVisible = ref(false)
const dutyVisible = ref(false)
const leaveVisible = ref(false)
const ownerVisible = ref(false)

/* ------------------------------------------------------------ 网格 */
const cells = computed(() => monthCells(year.value, month.value))
const isThisMonth = computed(() => {
  const d = new Date()
  return d.getFullYear() === year.value && d.getMonth() + 1 === month.value
})

function cellClasses(cell: { date: string; inMonth: boolean; isWeekend: boolean; isToday: boolean }) {
  const day = daysMap.value[cell.date]
  return {
    'out-month': !cell.inMonth,
    weekend: cell.isWeekend,
    today: cell.isToday,
    selected: cell.date === selectedDate.value,
    'is-holiday': !!day?.is_holiday,
    'is-workday-override': !!day?.is_workday_override,
    'is-maintenance': !!day?.is_maintenance,
  }
}

/* ------------------------------------------------------------ 格子内标记 */
/**
 * 农历小字（docs/17 §3.3）：**每个日期都显示完整农历（含月份）**。
 * - 命中节日：由 🎉 角标展示节日名，农历位留空避免重复；
 * - 其余日期：显示 `lunar`（后端已给出"冬月十三"/"腊月初一"这类含月份的完整文案）。
 *
 * 后端 `lunar` 已处理闰月与月名（正月/冬月/腊月），前端**不再自行拼月份**，避免两套口径。
 */
function lunarText(iso: string): string {
  const d = daysMap.value[iso]
  if (!d) return ''
  if (d.festivals?.length) return ''
  return d.lunar || d.lunar_day || ''
}

function festivalMarks(iso: string) {
  return daysMap.value[iso]?.festivals || []
}

function entryMarks(iso: string): CalendarEntry[] {
  return daysMap.value[iso]?.entries || []
}

function dutyMarks(iso: string): DayDuty[] {
  return daysMap.value[iso]?.duties || []
}

/** 网格里每天最多显示几条事件条，其余折叠为 +N（Apple 日历同款做法） */
const maxCellEvents = 3

interface CellEvent {
  key: string
  kind: 'leave' | 'leave-pending' | 'duty'
  /** 格子内的短文案：`张三 休假一天` / `李四 上午病假` / `王五 值班一天` */
  text: string
  /** 悬浮提示：补充类型全称、跨天区间、状态等 */
  tip: string
}

/**
 * 把某天的请假 / 值班摊平成事件条（Apple 日历风格，docs/17 §3.2）。
 *
 * 文案规则：
 * - 请假整天：`张三 休假一天`（类型为年假/事假等通用假时用"休假"，病假直接说"病假"）
 * - 请假半天：`李四 上午病假` / `李四 下午事假`
 * - 值班：`王五 值班一天`
 * - 待审核的请假加「待审核」后缀并降低不透明度，避免误当成已批准
 */
function cellEvents(iso: string): CellEvent[] {
  const day = daysMap.value[iso]
  if (!day) return []
  const out: CellEvent[] = []

  for (const l of (day.leaves || []) as DayLeave[]) {
    const who = l.name || `用户${l.user_id}`
    const typeLabel = l.type_label || leaveTypeLabel(l.type)
    const period = l.period || 'full'
    const pending = l.status === 'pending'
    // 年假/调休 语义最泛，用「休假」统称更自然；病假/事假/出差/培训等**保留具体假别**（用户要能一眼看出是病假还是事假）
    const isLeaveWord = typeLabel === '年假' || typeLabel === '调休'
    const noun = isLeaveWord ? '休假' : typeLabel
    let text: string
    if (period === 'full') {
      text = `${who} ${noun}一天`
    } else {
      text = `${who} ${l.period_label || periodLabel(period)}${noun}`
    }
    if (pending) text += '（待审）'
    const spanTip =
      l.start_date === l.end_date ? l.start_date : `${l.start_date} ~ ${l.end_date}`
    out.push({
      key: `l-${l.id}-${l.user_id}`,
      kind: pending ? 'leave-pending' : 'leave',
      text,
      tip: `${typeLabel} · ${spanTip}${pending ? ' · 待审核' : ' · 已生效'}`,
    })
  }

  for (const d of (day.duties || []) as DayDuty[]) {
    const who = d.name || `用户${d.user_id}`
    out.push({
      key: `d-${d.id}`,
      kind: 'duty',
      text: `${who} 值班一天`,
      tip: `值班 · ${iso}${d.note ? ' · ' + d.note : ''}`,
    })
  }

  return out
}

/** 节日/假期标记最多 2 个，其余折叠为 +N（请假与值班已在事件条里单独展示，不占这里的名额） */
function overflowCount(iso: string): number {
  const total = festivalMarks(iso).length + entryMarks(iso).length
  return total > 2 ? total - 2 : 0
}

function kindIcon(kind: string): string {
  if (kind === 'holiday') return '📅'
  if (kind === 'workday') return '🔧'
  if (kind === 'maintenance') return '🏢'
  if (kind === 'month_end') return '📊'
  return '📌'
}

function effectText(effect?: string | null) {
  if (effect === 'skip') return '不判定'
  if (effect === 'degrade') return '降级判定'
  if (effect === 'none') return '不受影响'
  return ''
}

/* ------------------------------------------------------------ 右侧面板 */
const selectedDay = computed(() => daysMap.value[selectedDate.value] || null)
const dayEntries = computed<CalendarEntry[]>(() => detail.value?.entries || selectedDay.value?.entries || [])
const dayDuties = computed<DayDuty[]>(() => detail.value?.duties || selectedDay.value?.duties || [])
const dayLeaves = computed<DayLeave[]>(() => detail.value?.leaves || selectedDay.value?.leaves || [])
const categoryOwners = computed<CategoryOwnerContact[]>(() => detail.value?.category_owners || [])

const dayConflicts = computed<DayConflict[]>(() => {
  const fromDetail = detail.value?.conflicts || []
  if (fromDetail.length) return fromDetail
  // 详情接口不可用时，退回 /directory/on-duty 的冲突提示
  const fb = panelByDate.value[selectedDate.value]?.conflicts || []
  return fb.map((c) => ({ date: c.date, type: c.type, severity: c.level, msg: c.message }))
})

const selectedLunar = computed(() => {
  const d = selectedDay.value
  if (!d) return ''
  if (d.lunar) return `农历${d.lunar}`
  if (d.lunar_month) return `农历${d.lunar_month}月`
  return ''
})

const selectedFestivals = computed(() => (selectedDay.value?.festivals || []).map((f) => f.name))

function personText(p: OwnerPerson | null | undefined) {
  if (!p) return '未设置'
  const phone = p.phone ? ` ${p.phone}` : ''
  return `${p.name || `用户${p.user_id}`}${phone}`
}

/**
 * 值班人手机号。
 *
 * 日历月视图/某日详情里的 `duties[]` 只有 `{id, user_id, name, note}`（后端 `DutySpan.as_dict`），
 * **不含手机号**；手机号来自 `GET /directory/on-duty?date=` 的 `on_duty[].phone`。
 * 这里用 date+user_id 建索引合并，详情接口与兜底面板都能命中。
 */
function phoneOf(userId: number): string | null {
  const key = selectedDate.value
  const panel: OnDutyPanel | null = panelByDate.value[key] || null
  const hit = panel?.on_duty?.find((d) => d.user_id === userId)
  if (hit?.phone) return hit.phone
  // 休假名单里也带手机号（同一份通讯录口径）
  const leaveHit = panel?.on_leave?.find((d) => d.user_id === userId)
  if (leaveHit?.phone) return leaveHit.phone
  for (const c of categoryOwners.value) {
    if (c.A?.user_id === userId && c.A.phone) return c.A.phone
    if (c.B?.user_id === userId && c.B.phone) return c.B.phone
  }
  return null
}

async function copy(text: string) {
  const { copyText } = await import('@/utils/format')
  const ok = await copyText(text)
  ElMessage[ok ? 'success' : 'warning'](ok ? '已复制' : '复制失败，请手动选择')
}

/* ------------------------------------------------------------ 年度提醒 */
const yearWarning = computed(() => {
  const s = yearStatus.value
  if (!s || s.complete) return ''
  return `${s.year} 年节假日未录入完整（缺：${(s.missing_reasons || []).join('、') || '法定节假日'}）`
})

const yearWarningDetail = computed(() => {
  const s = yearStatus.value
  if (!s) return ''
  return `已录 ${s.holiday_count} 条节假日（${s.holiday_days} 天）/ ${s.workday_count} 条调休补班。节假日起止由国务院每年发文确定，必须人工补录，否则节后误报会集中爆发。`
})

const nextYear = computed(() => yearStatus.value?.reminder?.next_year ?? null)
const nextYearWarning = computed(() => {
  const r = yearStatus.value?.reminder
  if (!r?.need_remind || !r.next_year) return ''
  return `${r.next_year} 年法定节假日尚未录入`
})
const nextYearWarningDetail = computed(() => `每年 10 月 1 日起若下一年度未录入即提醒，请尽快补录 ${nextYear.value ?? ''} 年放假与调休安排。`)

/* ------------------------------------------------------------ 数据加载 */
function monthRange(yearNo: number, monthNo: number) {
  const last = new Date(yearNo, monthNo, 0).getDate()
  const pad = (n: number) => String(n).padStart(2, '0')
  return { from: `${yearNo}-${pad(monthNo)}-01`, to: `${yearNo}-${pad(monthNo)}-${pad(last)}` }
}

async function loadCalendar() {
  loading.value = true
  loadError.value = false
  try {
    const res = await getCalendar(year.value, month.value)
    const map: Record<string, CalendarDay> = {}
    for (const d of res?.days || []) map[d.date] = d
    daysMap.value = map
    yearStatus.value = res?.year_status || null
    if (!daysMap.value[selectedDate.value]) {
      // 当前选中日不在本月：选中今天（若今天在本月）或本月 1 号
      selectedDate.value = isThisMonth.value ? todayIso : `${year.value}-${String(month.value).padStart(2, '0')}-01`
    }
  } catch {
    loadError.value = true
    daysMap.value = {}
    yearStatus.value = null
  } finally {
    loading.value = false
    firstLoading.value = false
  }
  // 月视图没带年份状态（接口异常）时单独补一次，保证顶部黄色提醒可用
  if (!yearStatus.value) {
    yearStatus.value = await safeGet<YearStatus | null>('/calendar/year-status', { year: year.value }, null)
  }
  // 次年状态：docs/17 §3.4「每年 10/1 起提醒补录下一年」
  if (year.value < 2100) {
    const next = await safeGet<YearStatus | null>('/calendar/year-status', { year: year.value + 1 }, null)
    if (next && !next.complete) yearStatus.value = { ...(yearStatus.value as YearStatus), reminder: { ...(yearStatus.value?.reminder || {}), next_year: next.year, next_year_complete: false, need_remind: new Date().getMonth() + 1 >= 10 } }
  }
}

async function loadDetail() {
  if (!selectedDate.value) return
  detailLoading.value = true
  try {
    detail.value = await getCalendarDay(selectedDate.value)
  } catch {
    detail.value = null
  } finally {
    detailLoading.value = false
  }
  // 值班人手机号来自 /directory/on-duty（日历接口的 duties[] 不带电话）
  const panel = await safeGet<OnDutyPanel | null>('/directory/on-duty', { date: selectedDate.value }, null)
  if (panel) panelByDate.value = { ...panelByDate.value, [selectedDate.value]: panel }
}

async function loadAll() {
  await loadCalendar()
  await loadDetail()
}

function selectDate(iso: string) {
  selectedDate.value = iso
  // 点到补位格子（相邻月）时切换月份
  const [y, m] = iso.split('-').map((x) => Number(x))
  if (y !== year.value || m !== month.value) {
    year.value = y
    month.value = m
    loadCalendar().then(loadDetail)
    return
  }
  loadDetail()
}

function goShift(delta: number) {
  const next = shiftMonth(year.value, month.value, delta)
  year.value = next.year
  month.value = next.month
  firstLoading.value = false
  loadCalendar().then(loadDetail)
}

function goToday() {
  const d = new Date()
  year.value = d.getFullYear()
  month.value = d.getMonth() + 1
  selectedDate.value = todayIso
  loadAll()
}

function goYear(y: number) {
  year.value = y
  month.value = 1
  loadAll()
}

function onHolidayChanged(_y: number) {
  loadAll()
}

async function searchDirectory() {
  const kw = keyword.value.trim()
  if (!kw) return
  const res = await safeGet<{ items: { user_id: number; display_name: string; phone?: string | null }[] }>(
    '/directory',
    { keyword: kw, page: 1, page_size: 5 },
    { items: [] },
  )
  const items = res?.items || []
  if (!items.length) {
    ElMessage.info('未找到匹配的联系人')
    return
  }
  const lines = items.map((u) => `${u.display_name}：${u.phone || '无手机号'}`)
  ElMessage({ type: 'success', message: lines.join('；'), duration: 8000, showClose: true })
}

onMounted(loadAll)
</script>

<style scoped lang="scss">
.mb-12 { margin-bottom: 12px; }
.cal-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 340px;
  gap: 16px;
  align-items: start;
}
@media (max-width: 1200px) {
  .cal-layout { grid-template-columns: minmax(0, 1fr); }
}
.month-title { font-size: 16px; font-weight: 600; min-width: 120px; text-align: center; }

/* ---------- 月历网格 ---------- */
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
.grid-wrap { position: relative; }
.cal-grid {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  grid-auto-rows: minmax(84px, auto);
  gap: 4px;
}
.cal-cell {
  position: relative;
  border: 1px solid var(--dsj-border-soft);
  border-radius: var(--dsj-radius-sm);
  background: var(--dsj-surface);
  padding: 4px 5px 6px;
  cursor: pointer;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  gap: 2px;
  transition: box-shadow 0.12s, border-color 0.12s;
  &:hover { border-color: #c3d3ff; box-shadow: var(--dsj-shadow-hover); }
  &.out-month { background: #fbfcfd; opacity: 0.55; }
  &.weekend .solar { color: var(--dsj-danger); }
  &.today { border-color: var(--dsj-primary); }
  &.selected { border-color: var(--dsj-primary); box-shadow: 0 0 0 2px var(--dsj-primary-soft) inset; }
  &.is-holiday { background: #fffafa; }
  &.is-maintenance { background: #fffdf5; }
  &.is-workday-override { background: #f5fff9; }
}
.cell-head {
  display: flex;
  align-items: baseline;
  gap: 4px;
  min-height: 20px;
  position: relative;
  z-index: 2;
  .solar { font-size: 17px; font-weight: 600; line-height: 20px; }
  .lunar {
    font-size: 11px;
    color: var(--dsj-text-3);
    // 显示含月份的完整农历（如"冬月十三"），格子较窄时也保持单行不换行、不撑破布局
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    min-width: 0;
    line-height: 1.2;
  }
  .today-tag { margin-left: auto; transform: scale(0.82); transform-origin: right center; }
}

/* 事件条（Apple 日历风格）：请假 / 值班以彩色短条展示，取代原来的斜纹底纹 */
.events {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 2px 0;
  min-width: 0;
}
.ev {
  display: flex;
  align-items: center;
  font-size: 11px;
  line-height: 15px;
  padding: 0 4px;
  border-radius: 3px;
  border-left: 3px solid transparent;
  overflow: hidden;
  white-space: nowrap;
  cursor: default;
  min-width: 0;
  flex: 0 0 auto;

  .ev-text { min-width: 0; }

  &.ev-leave {
    background: rgba(47, 107, 255, 0.10);
    border-left-color: #2f6bff;
    color: #1e40af;
  }
  /* 待审核用虚线边 + 半透明，和已生效区分开 */
  &.ev-leave-pending {
    background: rgba(47, 107, 255, 0.06);
    border-left: 3px dashed #93b0ff;
    color: #4b6bb5;
    font-style: italic;
  }
  &.ev-duty {
    background: rgba(15, 123, 108, 0.10);
    border-left-color: #0f7b6c;
    color: #0b5b50;
  }
  &.ev-more {
    justify-content: center;
    background: #f3f4f6;
    border-left-color: transparent;
    color: var(--dsj-text-2);
    cursor: pointer;
  }
}

.marks {
  position: relative;
  z-index: 2;
  display: flex;
  flex-direction: column;
  gap: 1px;
  margin-top: auto;
  min-width: 0;
}
.mark {
  display: block;
  font-size: 11px;
  line-height: 15px;
  padding: 0 4px;
  border-radius: 3px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 节日：浅色角标（只读，不影响判定） */
.mark-festival {
  background: #fff4e5;
  color: #b45309;
  border: 1px dashed #fcd34d;
}
/* 法定节假日/调休/维护/月结：深色实心块（人工维护、影响判定） */
.mark-entry {
  color: #fff;
  font-weight: 600;
  .mk-ico { margin-right: 2px; }
}
.mark-holiday { background: #dc2626; }
.mark-workday { background: #16a34a; }
.mark-maintenance { background: #6b7280; }
.mark-month_end { background: #7c3aed; }
.mark-custom { background: #2563eb; }
.mark-duty {
  background: var(--dsj-primary-soft);
  color: var(--dsj-primary);
  border: 1px solid #c3d3ff;
}
.mark-more {
  background: #f3f4f6;
  color: var(--dsj-text-2);
  text-align: center;
}
.cal-error {
  position: absolute;
  inset: 0;
  background: rgba(255, 255, 255, 0.92);
  display: flex;
  align-items: center;
  justify-content: center;
}

.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--dsj-border-soft);
  font-size: 11px;
  color: var(--dsj-text-3);
  .lg { display: inline-flex; align-items: center; gap: 4px; }
  .lg .mark { display: inline-block; }
}

/* ---------- 右侧面板 ---------- */
.panel-card { padding: 14px; }
.panel-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--dsj-border-soft);
  margin-bottom: 8px;
  .panel-date { font-size: 16px; font-weight: 600; }
  .panel-lunar { font-size: 12px; color: var(--dsj-text-3); margin-top: 2px; }
  .fest-node { color: #b45309; margin-left: 6px; }
}
.panel-sec { margin-bottom: 14px; }
.sec-title { font-size: 12px; font-weight: 600; color: var(--dsj-text-2); margin-bottom: 6px; }
.person-list { display: flex; flex-direction: column; gap: 6px; }
.person {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  .p-name { font-weight: 600; }
  .p-phone { color: var(--dsj-text-2); }
}
.empty-line { font-size: 12px; color: var(--dsj-text-3); }
.conflict-sec {
  background: #fffdf7;
  border: 1px solid #fde68a;
  border-radius: var(--dsj-radius-sm);
  padding: 8px 10px;
}
.conflict-item {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  font-size: 12px;
  line-height: 18px;
  &.is-error { color: var(--dsj-danger); }
  &.is-warn { color: #b45309; }
  & + .conflict-item { margin-top: 4px; }
}
.dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex-shrink: 0; margin-top: 6px; }
.dot-red { background: var(--dsj-danger); }
.dot-yellow { background: var(--dsj-warning); }
.owner-list { display: flex; flex-direction: column; gap: 4px; }
.owner-row {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr) minmax(0, 1fr);
  gap: 6px;
  font-size: 12px;
  .own-cat { color: var(--dsj-text-2); }
  .own-a { color: var(--dsj-text-1); }
  .own-b { color: var(--dsj-text-2); }
}
.entry-list { display: flex; flex-direction: column; gap: 4px; }
.entry-row { display: flex; align-items: center; gap: 6px; font-size: 12px; }
.entry-name { font-weight: 600; }
.panel-foot {
  display: flex;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid var(--dsj-border-soft);
}
</style>
