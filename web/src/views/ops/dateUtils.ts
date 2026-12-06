/**
 * 日历展示用日期工具（docs/17 §2 / §3.3）。
 *
 * 只用 `dayjs` 的纯日期能力，**不引入任何日历/图表库**；月历网格由 `CalendarView.vue`
 * 用 CSS Grid 自己画。农历换成由后端 `calendar_service._day_payload` 一并返回
 * （`lunar` / `lunar_day` / `festivals`），前端**不重复实现农历算法**，避免两套口径。
 */
import dayjs from 'dayjs'

export const WEEK_LABELS = ['一', '二', '三', '四', '五', '六', '日']

export interface MonthCell {
  date: string
  day: number
  inMonth: boolean
  isWeekend: boolean
  isToday: boolean
}

/** `YYYY-MM-DD`（本地日期，不走 UTC 换算，避免时区把日期挪一天） */
export function toISODate(d: dayjs.Dayjs | Date | string): string {
  return dayjs(d).format('YYYY-MM-DD')
}

export function todayISO(): string {
  return dayjs().format('YYYY-MM-DD')
}

/**
 * 6×7 = 42 个格子（周一起始），包含上月补位与下月补位。
 *
 * 固定 42 格是为了让不同月份的日历高度一致，切换月份时右侧面板不跳动。
 */
export function monthCells(year: number, month: number): MonthCell[] {
  const first = dayjs(new Date(year, month - 1, 1))
  // dayjs: 0=周日 … 6=周六 → 转成周一起始（周一 0 … 周日 6）
  const offset = (first.day() + 6) % 7
  const start = first.subtract(offset, 'day')
  const today = todayISO()
  const cells: MonthCell[] = []
  for (let i = 0; i < 42; i += 1) {
    const d = start.add(i, 'day')
    const iso = d.format('YYYY-MM-DD')
    cells.push({
      date: iso,
      day: d.date(),
      inMonth: d.month() + 1 === month && d.year() === year,
      isWeekend: d.day() === 0 || d.day() === 6,
      isToday: iso === today,
    })
  }
  return cells
}

/** 月份前后移动（正确处理跨年） */
export function shiftMonth(year: number, month: number, delta: number): { year: number; month: number } {
  const base = dayjs(new Date(year, month - 1, 1)).add(delta, 'month')
  return { year: base.year(), month: base.month() + 1 }
}

export function monthTitle(year: number, month: number): string {
  return `${year} 年 ${month} 月`
}

export function weekdayLabel(iso: string): string {
  const idx = (dayjs(iso).day() + 6) % 7
  return `周${WEEK_LABELS[idx]}`
}

/** `2026-03-07` → `3月7日` */
export function shortDate(iso?: string | null): string {
  if (!iso) return '-'
  const d = dayjs(iso)
  return d.isValid() ? `${d.month() + 1}月${d.date()}日` : String(iso)
}

/** 日期区间文案：单日 `3月5日`，跨天 `3月5日 ~ 3月9日` */
export function dateRangeText(start?: string | null, end?: string | null): string {
  if (!start) return '-'
  if (!end || end === start) return shortDate(start)
  return `${shortDate(start)} ~ ${shortDate(end)}`
}

/** 日期是否落在区间内（含首尾，ISO 字符串比较即可） */
export function inRange(iso: string, start: string, end: string): boolean {
  return iso >= start && iso <= end
}

/** 该日期是否属于「今天」之后（含）——日历里给"未来"的日期加浅色 */
export function isFuture(iso: string): boolean {
  return iso > todayISO()
}
