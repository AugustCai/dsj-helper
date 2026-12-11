/**
 * 站内通知卡片（第 12 轮）：右上角弹出的「通知提醒」卡片。
 *
 * 背景与分工（**两者互补，不要合并成一个 switch**）：
 * - **站内卡片**（本文件）：页面在前台时也能看到 —— 用户挂在系统里看别的页面，
 *   新派单/新评论要立刻在右上角浮出来，点一下直达；**必须手动关闭**，不会自动消失。
 * - **浏览器桌面通知**（`utils/browserNotify.ts`）：页面在后台/切走时的兜底。
 *
 * 硬约束（每条都对应一个真实会踩的坑）：
 * 1. **一张订阅源、一套去重表**：两个通道都消费同一次轮询结果（`subscribeNotifications`），
 *    否则卡片与桌面通知会重复弹同一条。去重表是**模块级**的，与浏览器通知共用
 *    `dsj_browser_notify_seen`（同一个 localStorage key），只是各自决定"怎么展示"。
 * 2. **首次进入不刷屏**：第一个快照只建基线（把当前未读记为已见），之后新增的才弹。
 *    否则用户一登录就是几十张卡片糊满屏幕。
 * 3. **必须手动关闭**：卡片不设自动消失计时器（用户明确要求）。为防止糊屏，
 *    **同时最多显示 `MAX_CARDS` 张**，多的折叠成「还有 N 条」一行，点开进抽屉看。
 * 4. **同一业务对象只提示一次**：按 `biz_type + biz_id` 合并（一条任务的多条通知只弹一张卡片，
 *    卡片上显示「共 N 条」），避免"派发 + 状态更新 + 评论"三条把屏幕塞满。
 * 5. **不阻塞任何业务**：订阅/渲染失败一律静默，站内信本身（铃铛 + 抽屉）不受影响。
 */
import { onBeforeUnmount, ref } from 'vue'

import { get, post } from '@/api/http'

/** 站内卡片开关（用户级、浏览器级；默认开启） */
export const CARD_ENABLED_KEY = 'dsj_inapp_card_enabled'
/** 与 `browserNotify` 共用同一张"已提示"表，保证两个通道不会重复弹同一条 */
const SEEN_KEY = 'dsj_browser_notify_seen'
/** 最多同时展示的卡片数（超出折叠为「还有 N 条」） */
export const MAX_CARDS = 3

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

/** 一张卡片（可能合并了同一业务对象的多条通知） */
export interface NotifyCard {
  /** 卡片唯一键：`${biz_type}-${biz_id}`（没有 biz 信息的用通知 id） */
  key: string
  title: string
  content: string
  link?: string | null
  biz_type: string
  biz_id: number
  level: 'info' | 'warning' | 'danger'
  /** 该卡片代表的通知 id（点「知道了」时整体标记已读） */
  ids: number[]
  /** 合并了几条通知（>1 时卡片右上角显示「共 N 条」） */
  count: number
  created_at?: string | null
}

/** 业务类型 → 中文名（F1：卡片上不出现 alert/task 这种代号） */
const BIZ_LABEL: Record<string, string> = {
  alert: '数据预警',
  task: '运维任务',
  report: '报告',
  system: '系统',
  notice: '通知',
}

const LEVEL_ICON: Record<string, string> = {
  danger: '🚨',
  warning: '⚠️',
  info: '🔔',
}

export function bizLabel(bizType?: string | null): string {
  return BIZ_LABEL[bizType || ''] || '通知'
}

export function levelIcon(level?: string | null): string {
  return LEVEL_ICON[level || 'info'] || '🔔'
}

/** 站内卡片是否开启（默认开：它是页面上唯一"看得见"的提醒，不该默认静默） */
export function isCardEnabled(): boolean {
  return localStorage.getItem(CARD_ENABLED_KEY) !== '0'
}

export function setCardEnabled(on: boolean) {
  localStorage.setItem(CARD_ENABLED_KEY, on ? '1' : '0')
}

function readSeen(): Set<number> {
  try {
    const raw = JSON.parse(localStorage.getItem(SEEN_KEY) || '[]')
    return new Set(Array.isArray(raw) ? raw.map(Number).filter((n: number) => Number.isFinite(n)) : [])
  } catch {
    return new Set()
  }
}

function writeSeen(seen: Set<number>) {
  // 只留最近 300 个，防止 localStorage 无限增长（与 browserNotify 一致）
  localStorage.setItem(SEEN_KEY, JSON.stringify([...seen].slice(-300)))
}

/**
 * 把一条通知压成卡片显示用的纯文本（卡片不渲染富文本）。
 *
 * ⚠️ **只去掉行首的 Markdown 记号，绝不删正文里的 `*` `_` `` ` ``**：
 * 这些字符在本系统里是**表名/字段名的一部分**（`ods_order_detail`、`dws_*`、`__init__`），
 * 早先一把 `replace(/[*_`#>]/g, '')` 把标题变成了 `odsorderdetail`（用户会以为数据错了）。
 */
function plain(text?: string | null): string {
  return String(text || '')
    // 行首的标题/引用记号（`## ` / `> ` / `- ` / `1. `）与围栏
    .replace(/^\s*(?:[>#]+\s*|[-*+]\s+|\d+\.\s+|```\S*\s*)/gm, '')
    // **成对**的粗体/斜体记号才去掉（`**粗体**` / `*斜体*` / `` `代码` ``）；
    // 单个 `_` 不动，避免把 `order_id` 变成 `orderld`
    .replace(/\*\*([^*\n]+)\*\*/g, '$1')
    .replace(/(?<![\w*])\*([^*\n]+)\*(?![\w*])/g, '$1')
    .replace(/`([^`\n]+)`/g, '$1')
    .replace(/\s+/g, ' ')
    .trim()
}

/**
 * 把"新到达的未读通知"合并成卡片：
 * 同一 `biz_type + biz_id` 只出一张卡，标题取最新那条，正文取最新的非空正文，`count` 是合并条数。
 *
 * @param items 后端按时间**倒序**返回的未读通知
 */
export function buildCards(items: NotifyItem[]): NotifyCard[] {
  const order: string[] = []
  const byKey = new Map<string, NotifyCard>()
  for (const n of items) {
    if (!n || !n.id) continue
    const bizType = n.biz_type || 'notice'
    const bizId = Number(n.biz_id || 0)
    const key = bizId ? `${bizType}-${bizId}` : `notice-${n.id}`
    const existing = byKey.get(key)
    if (existing) {
      existing.count += 1
      existing.ids.push(Number(n.id))
      // 倒序遍历：先到的更新，正文若为空则用后面那条补上
      if (!existing.content && plain(n.content)) existing.content = plain(n.content)
      // 级别取最严重的那条（同一对象里既有 info 又有 danger 时按 danger 显示）
      if (n.level === 'danger' || (n.level === 'warning' && existing.level === 'info')) {
        existing.level = (n.level as NotifyCard['level']) || existing.level
      }
      continue
    }
    byKey.set(key, {
      key,
      title: plain(n.title) || bizLabel(bizType),
      content: plain(n.content),
      link: n.link || null,
      biz_type: bizType,
      biz_id: bizId,
      level: (n.level as NotifyCard['level']) || 'info',
      ids: [Number(n.id)],
      count: 1,
      created_at: n.created_at || null,
    })
    order.push(key)
  }
  // 保持"最新在最上面"（后端倒序 → byKey 插入顺序 = 时间倒序）
  return order.map((k) => byKey.get(k)!).filter(Boolean)
}

/** 订阅回调签名：拿到一次新的未读快照（已过滤掉"本会话已提示过"的） */
export type NotifySnapshotHandler = (fresh: NotifyItem[], all: NotifyItem[]) => void

const handlers = new Set<NotifySnapshotHandler>()
/** 本模块是否已建过基线（每次进入系统只建一次，避免刷新页面后又把历史未读全弹一遍） */
let baselined = false
/**
 * **进入页面的时刻**（模块求值 = 页面加载那一刻），作为"哪些通知算新到"的分界线。
 *
 * 这是本功能最核心的一处口径，踩过两次：
 * ① 按「已见 id 集合」判定 → `unread_only` 只返回最新 20 条，基线轮询到达时已经躺在列表里的
 *    新通知会被一并写成"已见"，**永久吞掉**；
 * ② 按「基线那一批里最新的 created_at」判定 → 基线轮询发生在页面加载后 60 秒，
 *    这 60 秒里到达的通知会被当成"基线时刻之前"，**同样被吞掉**
 *    （用户实测"新通知没弹卡片"就是这个：他在打开系统后才推的通知，正好落在这 60 秒里）。
 *
 * 正确口径：**进入页面的那一刻**为界。之后到达的（`created_at >= 进入时刻`）一律要提醒；
 * 之前的属于"打开系统前积压的存量"，只记不弹。这样"我打开系统之后才来的通知"永远不会丢。
 */
const enteredAt = Date.now()

/**
 * 拉一次未读，把"本会话新出现的"分发给所有订阅者。
 *
 * **这是站内卡片与浏览器桌面通知共用的唯一轮询入口**：只调这一个函数，
 * 两个通道各自决定怎么展示，去重表是同一条。
 *
 * @param opts.baseline 强制只建基线（首次开启某个通道时用）
 */
export async function pollNotifications(opts?: { baseline?: boolean }): Promise<{
  fresh: NotifyItem[]
  all: NotifyItem[]
}> {
  const res = await get<{ items?: NotifyItem[] }>(
    '/notifications',
    { page: 1, page_size: 20, unread_only: true },
    true,
  ).catch(() => null)
  if (!res) return { fresh: [], all: [] } // 接口失败：不动去重表，下轮再试
  const all = (res?.items || []).filter((n) => n && n.id)
  const seen = readSeen()

  if (opts?.baseline || !baselined) {
    baselined = true
    // 基线：把**进入页面之前**就存在的未读记为"已见"，只记录不弹（否则一进系统就是几十张卡片）。
    // 进入之后到达的**不写已见**，留给下一轮当 fresh 弹出来。
    for (const n of all) {
      if (timeOf(n) < enteredAt) seen.add(Number(n.id))
    }
    writeSeen(seen)
    return { fresh: [], all }
  }

  // 新到达 = 不在已见表 **且** 是进入页面之后产生的。
  // 后半个条件既兜住"基线那一批里漏记的"，也兜住"别的标签页把 id 提前写进已见表"的情况 ——
  // 只要它确实是在我进入之后到的，就应该提醒我。
  const fresh = all.filter((n) => !seen.has(Number(n.id)) && timeOf(n) >= enteredAt)

  // 标记为已提示（无论订阅者最终展示不展示 —— 展示与否由各自开关决定，不该重复提示）
  for (const n of fresh) seen.add(Number(n.id))
  writeSeen(seen)

  for (const h of handlers) {
    try {
      h(fresh, all)
    } catch {
      /* 单个订阅者出错不影响其他人 */
    }
  }
  return { fresh, all }
}

/**
 * `created_at` → 毫秒时间戳。
 *
 * ⚠️ **解析失败返回 `Infinity`（不是 0）**：后端给的是 `as_iso()` 的 ISO8601，正常都能解析；
 * 一旦某条解析不了，把它当成"老存量"（0）会让它被静默吞掉，当成"最新的"（Infinity）则最多多弹一张卡。
 * 宁可多弹也别漏 —— 这是通知类功能的底线。
 */
function timeOf(item: NotifyItem): number {
  const t = Date.parse(String(item.created_at || ''))
  return Number.isFinite(t) ? t : Number.POSITIVE_INFINITY
}

/** 订阅新的未读通知（组件卸载时自动退订） */
export function onNotifications(handler: NotifySnapshotHandler): () => void {
  handlers.add(handler)
  return () => handlers.delete(handler)
}

/** 标记若干条为已读（卡片点「知道了」时用） */
export async function markRead(ids: number[]): Promise<void> {
  const wanted = ids.filter((i) => i > 0)
  if (!wanted.length) return
  await post('/notifications/read', { ids: wanted }).catch(() => undefined)
}

/**
 * 站内卡片状态（在布局层 `setup` 里调用一次即可）。
 *
 * 返回的 `cards` 直接渲染；`dismiss` 关闭单张（并把它代表的未读标为已读）；
 * `clearAll` 一次关掉全部（**不**标已读，用户可能只是想先清屏）。
 */
export function useNotifyCards(opts: { onOpen?: (link: string) => void } = {}) {
  const cards = ref<NotifyCard[]>([])
  const enabled = ref(isCardEnabled())
  /** 因超出 `MAX_CARDS` 被折叠的条数 */
  const folded = ref(0)

  function repush(next: NotifyCard[]) {
    cards.value = next.slice(0, MAX_CARDS)
    folded.value = Math.max(0, next.length - MAX_CARDS)
  }

  function push(items: NotifyItem[]) {
    if (!enabled.value || !items.length) return
    const incoming = buildCards(items)
    if (!incoming.length) return
    // 已经显示着的同 key 卡片：合并成一张（计数累加），不新增一条
    const merged = cards.value.map((c) => ({ ...c }))
    for (const card of incoming) {
      const hit = merged.find((c) => c.key === card.key)
      if (hit) {
        hit.count += card.count
        hit.ids = [...hit.ids, ...card.ids]
        hit.title = card.title
        hit.content = card.content || hit.content
        hit.link = card.link || hit.link
        if (card.level === 'danger' || (card.level === 'warning' && hit.level === 'info')) hit.level = card.level
      } else {
        merged.unshift(card)
      }
    }
    repush(merged)
  }

  /** 关闭单张卡片；`read` 为真时同时把该业务对象的这些通知标为已读 */
  async function dismiss(key: string, read = true) {
    const hit = cards.value.find((c) => c.key === key)
    repush(cards.value.filter((c) => c.key !== key))
    if (hit && read) await markRead(hit.ids)
  }

  function clearAll() {
    // 只清屏，不标已读：用户可能只是想先看清楚手头的事，未读仍留在铃铛里
    repush([])
  }

  /** 点卡片正文/「查看」：跳转并关闭（视为已看过 → 标已读） */
  async function open(key: string) {
    const hit = cards.value.find((c) => c.key === key)
    if (!hit) return
    repush(cards.value.filter((c) => c.key !== key))
    if (hit.link && hit.link.startsWith('/')) opts.onOpen?.(hit.link)
    await markRead(hit.ids)
  }

  function setEnabled(on: boolean) {
    enabled.value = on
    setCardEnabled(on)
    if (!on) repush([])
  }

  const off = onNotifications((fresh) => push(fresh))
  onBeforeUnmount(off)

  return { cards, folded, enabled, push, dismiss, clearAll, open, setEnabled }
}
