import dayjs from 'dayjs'

/** ISO8601(UTC) -> 本地 'YYYY-MM-DD HH:mm' */
export function fmtTime(v?: string | null, pattern = 'YYYY-MM-DD HH:mm') {
  if (!v) return '-'
  const d = dayjs(v)
  return d.isValid() ? d.format(pattern) : String(v)
}

export function fmtTimeSec(v?: string | null) {
  return fmtTime(v, 'YYYY-MM-DD HH:mm:ss')
}

export function fmtDate(v?: string | null) {
  return fmtTime(v, 'YYYY-MM-DD')
}

/** 相对时间：3 分钟前 */
export function fromNow(v?: string | null) {
  if (!v) return '-'
  const d = dayjs(v)
  return d.isValid() ? d.fromNow() : '-'
}

export function fmtNumber(v?: number | null) {
  if (v === null || v === undefined) return '-'
  return Number(v).toLocaleString('zh-CN')
}

/** 大数字缩写：12.34万 / 1.20亿 */
export function fmtCompact(v?: number | null) {
  if (v === null || v === undefined) return '-'
  const abs = Math.abs(v)
  if (abs >= 1e8) return `${(v / 1e8).toFixed(2)}亿`
  if (abs >= 1e4) return `${(v / 1e4).toFixed(2)}万`
  return String(v)
}

/** 比率 0~1 -> 百分数 */
export function pct(v?: number | null, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(v)) return '-'
  return `${(v * 100).toFixed(digits)}%`
}

/** 已经是百分数的值（后端有时直接给 95.2） */
export function pctMaybe(v?: number | null, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(v)) return '-'
  return `${Number(v).toFixed(digits)}%`
}

export function ratioText(v?: number | null) {
  if (v === null || v === undefined) return '-'
  return v.toFixed(2)
}

/** 带符号的增量：+1,234 / -12 */
export function signed(v?: number | null) {
  if (v === null || v === undefined) return '-'
  const s = Number(v).toLocaleString('zh-CN')
  return v > 0 ? `+${s}` : s
}

/** 耗时：1,234 ms -> 1.23s；>60s -> 1m2s */
export function fmtDuration(ms?: number | null) {
  if (ms === null || ms === undefined) return '-'
  if (ms < 1000) return `${Math.round(ms)} ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(2)} s`
  const m = Math.floor(ms / 60000)
  const s = Math.round((ms % 60000) / 1000)
  return `${m}m${s}s`
}

/** 秒 -> 人类可读周期：3600 -> 1 小时 */
export function fmtSeconds(sec?: number | null) {
  if (!sec) return '-'
  if (sec % 86400 === 0) return `${sec / 86400} 天`
  if (sec % 3600 === 0) return `${sec / 3600} 小时`
  if (sec % 60 === 0) return `${sec / 60} 分钟`
  return `${sec} 秒`
}

/** cron 描述（简单可读化，复杂表达式原样返回） */
export function cronText(expr?: string | null) {
  if (!expr) return '-'
  const map: Record<string, string> = {
    '0 * * * *': '每小时整点',
    '*/5 * * * *': '每 5 分钟',
    '*/10 * * * *': '每 10 分钟',
    '*/15 * * * *': '每 15 分钟',
    '*/30 * * * *': '每 30 分钟',
    '0 */2 * * *': '每 2 小时',
    '0 0 * * *': '每天 00:00',
    '0 2 * * *': '每天 02:00',
    '0 */6 * * *': '每 6 小时',
    '0 8 * * *': '每天 08:00',
    '0 2 * * 1': '每周一 02:00',
    '0 0 1 * *': '每月 1 日 00:00',
  }
  return map[expr.trim()] || expr
}

/** 复制到剪贴板（离线环境兜底 execCommand） */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    /* fallthrough */
  }
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    ta.remove()
    return ok
  } catch {
    return false
  }
}

/** 行数差异百分比：delta / base */
export function deltaPct(delta?: number | null, base?: number | null) {
  if (delta === null || delta === undefined || !base) return null
  return delta / base
}

/** 旧值 -> 新值 的展示（审计 diff） */
export function shortJson(v: unknown, max = 120): string {
  if (v === null || v === undefined) return '-'
  const s = typeof v === 'string' ? v : JSON.stringify(v)
  if (!s) return '-'
  return s.length > max ? `${s.slice(0, max)}…` : s
}

export function prettyJson(v: unknown): string {
  if (v === null || v === undefined) return '-'
  if (typeof v === 'string') {
    try {
      return JSON.stringify(JSON.parse(v), null, 2)
    } catch {
      return v
    }
  }
  try {
    return JSON.stringify(v, null, 2)
  } catch {
    return String(v)
  }
}

/** 时长（分钟）→ "3 天 4 小时" / "25 分钟" */
export function fmtMinutes(mins?: number | null) {
  if (mins === null || mins === undefined || Number.isNaN(Number(mins))) return '-'
  const m = Math.max(0, Math.round(mins))
  if (m < 60) return `${m} 分钟`
  if (m < 60 * 24) {
    const h = Math.floor(m / 60)
    const mm = m % 60
    return mm ? `${h} 小时 ${mm} 分` : `${h} 小时`
  }
  const d = Math.floor(m / 1440)
  const h = Math.round((m % 1440) / 60)
  return h ? `${d} 天 ${h} 小时` : `${d} 天`
}

/** HH:mm（用于"已自动保存 15:03"这类浮标） */
export function fmtClock(v?: string | Date | null) {
  if (!v) return '-'
  return dayjs(v).format('HH:mm')
}

/** 是否已超期（相对 now，排除已解决/已关闭由调用方判断） */
export function isOverdue(due?: string | null) {
  if (!due) return false
  return dayjs(due).valueOf() < Date.now()
}

/** 距截止的简短描述：逾期 2 小时 / 还剩 1 天 */
export function dueText(due?: string | null) {
  if (!due) return ''
  const d = dayjs(due)
  const diffMin = Math.round(d.diff(dayjs(), 'minute'))
  const abs = fmtMinutes(Math.abs(diffMin))
  return diffMin < 0 ? `逾期 ${abs}` : `还剩 ${abs}`
}
