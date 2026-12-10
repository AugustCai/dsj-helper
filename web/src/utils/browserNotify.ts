/**
 * 浏览器桌面通知（第 11 轮）。
 *
 * 背景（用户反馈）：「目前的系统站内通知效果很差」—— 站内信只有顶栏铃铛的小红点，
 * 且**只在页面打开时才轮询**，运维人员一整天在做别的事、或者浏览器挂在另一个标签页，
 * 预警 / 派单根本看不到。这里用 Web Notifications API 把"新通知到达"直接弹到桌面。
 *
 * 关键设计（每条都对应一个真实坑）：
 * 1. **权限只能由用户手势申请**：`Notification.requestPermission()` 在非用户手势的调用里
 *    会被 Chrome 直接忽略（返回 default 且不弹框）。所以这里只提供 `requestPermission()`
 *    给按钮调用；轮询里拿到 `default` 一律**不申请**，只记一笔"未开启"。
 * 2. **内网 HTTP 不是安全上下文**：`Notification` 只在 https / localhost 可用。
 *    内网 `http://10.x.x.x` 下 `'Notification' in window` 直接为 false —— 这不是 bug，
 *    必须**明确告诉用户原因**，否则会以为"按钮点了没反应"。
 * 3. **去重**：轮询每 30s 一次，必须记住"已经弹过的通知 id"（localStorage，
 *    跨刷新保留），否则同一条通知每次轮询都会再弹一次。
 * 4. **首次启用不刷屏**：刚打开开关时，历史未读可能有几十条。此时只记录基线不弹窗，
 *    之后**新增**的才弹。
 * 5. **尊重免打扰**：与后端 `quiet_hours` 同一套语义（默认 22:00–08:00，本地时间），
 *    夜间不弹桌面通知（免得半夜把人吵醒，但站内信照常记录）。
 * 6. **窗口可见时降级**：页面在前台时不弹系统通知（用户已经能看到铃铛），改为静默刷新未读数。
 */
import { get } from '@/api/http'

/** 桌面通知开关（用户级、浏览器级） */
export const BROWSER_NOTIFY_KEY = 'dsj_browser_notify_enabled'
/** 已弹过的通知 id（跨刷新去重，只留最近 300 个） */
const SEEN_KEY = 'dsj_browser_notify_seen'
/** 免打扰时段（本地时间，"HH:MM"），与后端 `notify-config.inapp.quiet_hours` 默认值一致 */
export const QUIET_HOURS_KEY = 'dsj_browser_notify_quiet'

export interface NotifyItem {
  id: number
  biz_type?: string
  biz_id?: number
  title?: string | null
  content?: string | null
  link?: string | null
  level?: string | null
  is_read?: boolean
  created_at?: string | null
}

export type PermissionState = 'granted' | 'denied' | 'default' | 'unsupported'

/** 环境是否支持（HTTP 内网会 false） */
export function isSupported(): boolean {
  return typeof window !== 'undefined' && 'Notification' in window
}

/** 是否处于安全上下文（https 或 localhost）。内网 HTTP 直接部署时这里会 false */
export function isSecureContextOk(): boolean {
  if (typeof window === 'undefined') return false
  return window.isSecureContext !== false
}

export function permission(): PermissionState {
  if (!isSupported()) return 'unsupported'
  return Notification.permission as PermissionState
}

/** 用户是否打开了「浏览器桌面通知」开关（注意：开关打开 ≠ 浏览器已授权） */
export function isEnabled(): boolean {
  return localStorage.getItem(BROWSER_NOTIFY_KEY) === '1'
}

export function setEnabled(on: boolean) {
  localStorage.setItem(BROWSER_NOTIFY_KEY, on ? '1' : '0')
}

/** 免打扰时段，默认 22:00–08:00；返回 null 表示不设 */
export function quietHours(): [string, string] | null {
  const raw = localStorage.getItem(QUIET_HOURS_KEY)
  if (raw === 'off') return null
  if (!raw) return ['22:00', '08:00']
  const [a, b] = raw.split('-')
  return a && b ? [a, b] : ['22:00', '08:00']
}

export function setQuietHours(v: [string, string] | null) {
  localStorage.setItem(QUIET_HOURS_KEY, v ? `${v[0]}-${v[1]}` : 'off')
}

/** 当前是否处于免打扰（支持跨天） */
export function inQuietHours(now = new Date()): boolean {
  const win = quietHours()
  if (!win) return false
  const cur = `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`
  const [start, end] = win
  if (start <= end) return cur >= start && cur < end
  return cur >= start || cur < end
}

/**
 * 申请通知权限。**必须在用户点击事件里调用**（否则 Chrome 静默忽略）。
 * 返回最终状态；不支持时返回 `unsupported`。
 */
export async function requestPermission(): Promise<PermissionState> {
  if (!isSupported()) return 'unsupported'
  if (Notification.permission === 'granted') return 'granted'
  if (Notification.permission === 'denied') return 'denied'
  try {
    return (await Notification.requestPermission()) as PermissionState
  } catch {
    return 'default'
  }
}

function readSeen(): number[] {
  try {
    const raw = JSON.parse(localStorage.getItem(SEEN_KEY) || '[]')
    return Array.isArray(raw) ? raw.map(Number).filter((n: number) => Number.isFinite(n)) : []
  } catch {
    return []
  }
}

function writeSeen(ids: number[]) {
  // 只留最近 300 个，防止 localStorage 无限增长
  localStorage.setItem(SEEN_KEY, JSON.stringify(ids.slice(-300)))
}

/** 记录"这些 id 已经处理过"（不弹窗）——用于首次启用时的基线，以及已读同步 */
export function markSeen(ids: number[]) {
  const seen = new Set(readSeen())
  ids.forEach((id) => seen.add(Number(id)))
  writeSeen([...seen])
}

/** 业务类型 → 桌面通知小标题（F1：中文自解释，不显示 alert/task 这种代号） */
const BIZ_LABEL: Record<string, string> = {
  alert: '数据预警',
  task: '运维任务',
  report: '报告',
  notice: '通知',
  system: '系统',
}

/** 单条通知落成桌面通知；`click` 回调由调用方决定跳哪里（统一走 hash 路由） */
function showOne(item: NotifyItem, onClick: (link: string) => void) {
  const title = (item.title || '新通知').toString()
  const biz = BIZ_LABEL[item.biz_type || ''] || '通知'
  const body = `${biz}｜${(item.content || '').replace(/[*#>]/g, '').slice(0, 160)}`
  const tag = `dsj-notify-${item.id}`
  try {
    const opts: NotificationOptions & { requireInteraction?: boolean } = {
      body,
      tag, // 同 tag 覆盖而不是堆叠（同一条通知只留一张卡）
      icon: '/favicon.svg',
      // 严重级（预警 P1）不自动消失，避免用户错过；部分浏览器不支持该字段，传了也会被忽略
      requireInteraction: item.level === 'danger',
      silent: false,
    }
    const n = new Notification(title, opts)
    n.onclick = () => {
      window.focus()
      if (item.link) onClick(item.link)
      n.close()
    }
  } catch {
    // 某些浏览器（如被策略禁用）构造 Notification 会抛错：静默失败，不影响站内信
  }
}

/**
 * 拉一次未读通知并**只弹新到的那几条**。
 *
 * @param opts.baseline 只在首次启用时用：把当前未读全部记为"已见"而不弹窗
 * @param opts.onBadge 拿到未读数时回调（顶栏铃铛同步）
 * @param opts.onClick 点通知卡片时回调（参数是后端给的 `link`，形如 `/task/12`）
 */
export async function pollOnce(opts: {
  baseline?: boolean
  onBadge?: (count: number) => void
  onClick: (link: string) => void
  /** 页面是否在前台（前台时不弹系统通知，只刷新角标） */
  visible?: boolean
}): Promise<{ popped: number; unread: number }> {
  const res = await get<{ items?: NotifyItem[] }>(
    '/notifications',
    { page: 1, page_size: 20, unread_only: true },
    true,
  ).catch(() => null)
  const items = (res?.items || []).filter((n) => n && n.id)
  const seen = new Set(readSeen())
  const fresh = items.filter((n) => !seen.has(Number(n.id)))
  const perms = permission()
  const canPop =
    perms === 'granted' && isEnabled() && !isQuietNow() && !opts.visible
  opts.onBadge?.(items.length)
  let popped = 0
  if (opts.baseline) {
    // 首次启用：只建基线，不刷屏
    markSeen(items.map((n) => Number(n.id)))
    return { popped: 0, unread: items.length }
  }
  if (canPop) {
    // 后端按时间倒序返回：最老的先弹，最新的一张留在最上面
    for (const item of [...fresh].reverse()) {
      showOne(item, opts.onClick)
      popped += 1
    }
  }
  markSeen(fresh.map((n) => Number(n.id)))
  return { popped, unread: items.length }
}

function isQuietNow(): boolean {
  return inQuietHours()
}

/** 通知被拒/不支持时的**可操作**说明（不要只说"请开启权限"） */
export function explainUnavailable(): string | null {
  if (!isSupported()) {
    return isSecureContextOk()
      ? '当前浏览器不支持系统通知，建议使用 Chrome / Edge 最新版'
      : '当前是 HTTP 内网访问，浏览器不允许网页发系统通知。请改用 Chrome / Edge 并把本系统地址加入「允许的不安全来源」后重新打开'
  }
  if (Notification.permission === 'denied') {
    return '通知权限被浏览器拒绝：点地址栏左侧的站点图标 → 通知 → 允许，然后刷新页面'
  }
  return null
}
