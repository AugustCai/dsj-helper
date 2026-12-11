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
import { computed, onBeforeUnmount, ref } from 'vue'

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
/** 本模块是否已建过基线（每次进入系统只跑一次"全量提示"，避免 60s 轮询反复弹同一批） */
let baselined = false

/**
 * 拉一次未读，把"需要提示的"分发给所有订阅者。
 *
 * **这是站内卡片与浏览器桌面通知共用的唯一轮询入口**：只调这一个函数，
 * 两个通道各自决定怎么展示，去重表是同一条。
 *
 * ## 口径（第 14 轮调整，以用户要求为准）
 *
 * **每次刷新/打开页面，把当前的未读全部弹一遍卡片**，不再区分"进入之前"与"进入之后"。
 *
 * 为什么不再按"进入时刻"划线：用户明确要求「每次刷新浏览器页面时，有未读消息也弹出卡片」。
 * 场景很实在 —— 通知是在用户**没开页面的时候**产生的（夜里、通勤路上、在别的系统里忙），
 * 打开系统那一刻正是他最需要看到"有几件事等着我"的时候；如果只提示"进入之后新到的"，
 * 这些恰好是用户最该知道的，反而一张都不弹。
 *
 * 两条必须守住的边界：
 * - **本会话只全量弹一次**：`baselined` 之后走的仍是"增量"分支，所以 60 秒轮询不会把同一批
 *   反复弹出来（去重表 `dsj_browser_notify_seen` 也还在，跨标签页/跨刷新不会重复弹第二次以后）。
 * - **数量有上限**：未读可能有几十条，卡片一次最多 `MAX_CARDS` 张，其余折叠成「还有 N 条」，
 *   不会糊满屏幕。
 *
 * 桌面通知（页面不可见时）**不受此影响**：它仍然只弹"本轮新出现的"（`fresh` 已按去重表过滤），
 * 否则切到后台再回来会被几十条系统通知轰炸。
 *
 * @param opts.baseline 强制重跑一次全量提示（首次开启某个通道时用）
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

  // 不在已见表里的 = 这一轮新出现的（桌面通知只吃这一批，见函数注释）
  const fresh = all.filter((n) => !seen.has(Number(n.id)))

  if (opts?.baseline || !baselined) {
    baselined = true
    // 全量提示：本次会话第一次拿到未读快照时，**全部**交给订阅者弹卡片（用户要求）。
    // 只是把这些 id 记为已提示，避免下一轮 60s 轮询再弹一次。
    for (const n of all) seen.add(Number(n.id))
    writeSeen(seen)
    dispatch(all, all)
    return { fresh, all }
  }

  // 标记为已提示（无论订阅者最终展示不展示 —— 展示与否由各自开关决定，不该重复提示）
  for (const n of fresh) seen.add(Number(n.id))
  writeSeen(seen)
  dispatch(fresh, all)
  return { fresh, all }
}

/** 把一批通知分发给所有订阅者（单个订阅者出错不影响其他人） */
function dispatch(items: NotifyItem[], all: NotifyItem[]) {
  if (!items.length) return
  for (const h of handlers) {
    try {
      h(items, all)
    } catch {
      /* 单个订阅者出错不影响其他人 */
    }
  }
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
 * 返回的 `cards` 直接渲染（最多 `MAX_CARDS` 张）；`dismiss` 关闭单张（并把它代表的未读标为已读）；
 * `clearAll` 一次关掉全部（**不**标已读，用户可能只是想先清屏）。
 */
export function useNotifyCards(opts: { onOpen?: (link: string) => void } = {}) {
  /**
   * **完整待显示队列**（不是"删掉就没了"）。
   *
   * 界面上最多同时显示 `MAX_CARDS` 张，但队列里保留全部待处理的卡片 ——
   * 用户每关掉一张，下一张就自动补位，直到所有通知都被处理完。
   * 历史实现没有队列：第 4 条起只剩「还有 N 条」这行静态文字，关掉前面的卡片后
   * 后面那些**永远不会再弹出来**，只能自己进抽屉翻。
   */
  const queue = ref<NotifyCard[]>([])
  /** 当前展示的卡片 = 队列前 `MAX_CARDS` 张（computed：关掉一张，下一张自动浮上来） */
  const cards = computed(() => queue.value.slice(0, MAX_CARDS))
  /** 队列里超出展示上限的条数（界面上「还有 N 条」用） */
  const folded = computed(() => Math.max(0, queue.value.length - MAX_CARDS))
  const enabled = ref(isCardEnabled())

  function push(items: NotifyItem[]) {
    if (!enabled.value || !items.length) return
    const incoming = buildCards(items)
    if (!incoming.length) return
    // 已经排在队列里的同 key 卡片：合并成一张
    const merged = queue.value.map((c) => ({ ...c, ids: [...c.ids] }))
    for (const card of incoming) {
      const hit = merged.find((c) => c.key === card.key)
      if (hit) {
        // ⚠️ `ids` 必须去重再合并：同一批通知可能因为"全量提示 + 增量提示"被推两次，
        // 直接拼会让这张卡在「知道了」时对同一条通知重复调用标记已读。
        const idSet = new Set([...hit.ids, ...card.ids])
        hit.ids = [...idSet]
        hit.count = idSet.size
        hit.title = card.title
        hit.content = card.content || hit.content
        hit.link = card.link || hit.link
        if (card.level === 'danger' || (card.level === 'warning' && hit.level === 'info')) hit.level = card.level
      } else {
        merged.unshift({ ...card, ids: [...card.ids] })
      }
    }
    queue.value = merged
  }

  /** 从队列里摘掉一张（`dismiss` / `open` 共用） */
  function remove(key: string): NotifyCard | undefined {
    const hit = queue.value.find((c) => c.key === key)
    // 只改 `queue`：`cards` 是 computed，关掉一张后前 3 张会自动补位
    queue.value = queue.value.filter((c) => c.key !== key)
    return hit
  }

  /**
   * 关闭单张卡片。
   *
   * `read = true`（默认，即用户点「知道了」/「×」）时把该业务对象的通知标为已读；
   * 关闭后队列里还有的话，下一张会**立刻补位**。
   */
  async function dismiss(key: string, read = true) {
    const hit = remove(key)
    if (hit && read) await markRead(hit.ids)
  }

  function clearAll() {
    // 只清屏，不标已读：用户可能只是想先看清楚手头的事，未读仍留在铃铛里
    queue.value = []
  }

  /** 点卡片正文/「查看」：跳转并关闭（视为已看过 → 标已读） */
  async function open(key: string) {
    const hit = remove(key)
    if (!hit) return
    if (hit.link && hit.link.startsWith('/')) opts.onOpen?.(hit.link)
    await markRead(hit.ids)
  }

  function setEnabled(on: boolean) {
    enabled.value = on
    setCardEnabled(on)
    if (!on) clearAll()
  }

  const off = onNotifications((fresh) => push(fresh))
  onBeforeUnmount(off)

  return { cards, queue, folded, enabled, push, dismiss, clearAll, open, setEnabled }
}
