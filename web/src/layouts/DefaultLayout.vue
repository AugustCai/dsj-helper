<template>
  <div class="layout" :class="{ collapsed, mobile }">
    <aside class="sidebar">
      <div class="brand" @click="router.push('/workbench')">
        <img src="/favicon.svg" alt="logo" class="logo" />
        <span v-show="!collapsed" class="brand-name">{{ brandName }}</span>
      </div>
      <el-scrollbar class="menu-scroll">
        <el-menu
          ref="menuRef"
          :default-active="activeMenu"
          :default-openeds="openeds"
          :unique-opened="true"
          :collapse="collapsed"
          :collapse-transition="false"
          router
          class="side-menu"
        >
          <template v-for="node in menuStore.nav" :key="node.menu_key">
            <el-sub-menu v-if="node.children?.length" :index="node.menu_key">
              <template #title>
                <el-icon v-if="node.icon"><component :is="iconOf(node.icon)" /></el-icon>
                <span>{{ node.title }}</span>
              </template>
              <el-menu-item v-for="child in node.children" :key="child.menu_key" :index="child.path || child.menu_key">
                <span class="menu-text">{{ child.title }}</span>
                <!-- 请假待审角标：与菜单文字**同一基线**右对齐（不用 el-badge 的悬浮红点，
                     那个是绝对定位的，和文字永远对不齐） -->
                <span
                  v-if="child.page_key === 'ops.leave' && leaveToApprove > 0"
                  class="menu-count"
                  :title="`${leaveToApprove} 条待你审核`"
                >{{ leaveToApprove > 99 ? '99+' : leaveToApprove }}</span>
              </el-menu-item>
            </el-sub-menu>
            <el-menu-item v-else :index="node.path || node.menu_key">
              <el-icon v-if="node.icon"><component :is="iconOf(node.icon)" /></el-icon>
              <!-- el-menu-item 不支持 #title 插槽（只有 el-sub-menu 支持），
                   标题必须直接内联，否则该菜单项只渲染图标、没有文字 -->
              <span>{{ node.title }}</span>
            </el-menu-item>
          </template>
        </el-menu>
      </el-scrollbar>
      <!-- 版本号取**本次打包**的真实版本（`vite.config.ts` 注入的 `__APP_VERSION__`），
           不要写死：写死的那份必然与镜像标签 / 离线包名对不上，用户报障时说不清装的哪一版。
           悬停可看到 commit 与打包时间，便于唯一对应到一份代码。 -->
      <div v-if="!collapsed" class="side-foot text-3">
        <span :title="versionTip">v{{ appVersion.version }} · 内网部署</span>
      </div>
    </aside>

    <div class="main">
      <!-- 菜单加载失败：**不能静默降级**，否则管理员会以为自己的权限配置没生效 -->
      <div v-if="menuStore.degraded" class="menu-degraded" role="alert">
        <el-icon class="tb-icon"><WarningFilled /></el-icon>
        <span class="tb-text">
          <b>菜单加载失败</b>：当前显示的是内置兜底菜单，实际权限配置可能更少/更多。
        </span>
        <el-button size="small" type="danger" plain @click="reloadMenu">重新加载</el-button>
      </div>
      <!-- 试运行模式：常驻黄色横幅（docs/06 §9：只记录不通知，只能手动关闭，关闭不补发） -->
      <div v-if="trialMode?.enabled" class="trial-banner" role="status">
        <el-icon class="tb-icon"><WarningFilled /></el-icon>
        <span class="tb-text">
          <b>试运行模式已开启</b>：预警照常记录，但<b>全渠道静默不通知</b>（{{ trialScopeText }}）。
          在此期间不会有人收到预警消息，请确认这是预期状态。
        </span>
        <span v-if="trialMode.started_at" class="tb-since">自 {{ fmtTime(trialMode.started_at) }}</span>
        <el-button v-if="canTrialConfig" size="small" type="warning" plain @click="disableTrial">关闭试运行</el-button>
        <el-button v-else size="small" text @click="router.push('/workbench')">了解详情</el-button>
      </div>
      <header class="header">        <div class="left">
          <el-icon class="collapse-btn" @click="toggleCollapse">
            <Expand v-if="collapsed" />
            <Fold v-else />
          </el-icon>
          <el-breadcrumb separator="/">
            <el-breadcrumb-item :to="{ path: '/workbench' }">首页</el-breadcrumb-item>
            <el-breadcrumb-item v-for="(b, i) in breadcrumb.items.value" :key="i" :to="i < breadcrumb.items.value.length - 1 ? undefined : undefined">
              {{ b.title }}
            </el-breadcrumb-item>
          </el-breadcrumb>
        </div>
        <div class="right">
          <el-tooltip content="全局搜索资源 / 单号（⌘K / Ctrl+K）" placement="bottom">
            <el-input
              ref="searchInput"
              v-model="keyword"
              class="global-search"
              placeholder="搜索资源 / 单号  ⌘K"
              :prefix-icon="Search"
              clearable
              @keyup.enter="doSearch"
            />
          </el-tooltip>
          <el-popover placement="bottom-end" :width="280" trigger="click">
            <template #reference>
              <el-button text :icon="Grid" class="app-btn">应用</el-button>
            </template>
            <div class="app-pop">
              <div class="bold mb-8">外部系统</div>
              <div v-if="appLinks.length" class="app-list">
                <el-button v-for="link in appLinks" :key="link.id" size="small" @click="openLink(link)">
                  {{ link.name }}
                </el-button>
              </div>
              <div v-else class="text-3 text-12">暂无外部系统，管理员可在「应用导航」配置</div>
              <el-divider style="margin: 10px 0" />
              <el-link type="primary" :underline="false" @click="router.push('/applink')">进入应用导航 →</el-link>
            </div>
          </el-popover>
          <el-tooltip
            :content="unreadFailed ? '通知未读数加载失败，点击查看详情' : '站内通知（点击查看）'"
            placement="bottom"
          >
            <el-badge
              :value="unreadFailed ? '!' : unread"
              :hidden="!unread && !unreadFailed"
              :max="99"
              :type="unreadFailed ? 'danger' : 'primary'"
              class="bell"
            >
              <el-button text :icon="Bell" @click="openNotify" />
            </el-badge>
          </el-tooltip>
          <!--
            浏览器桌面通知（第 11 轮）——**已按用户要求屏蔽**（第 15 轮）。
            原因：越来越多主流浏览器已收紧/禁用网页桌面通知（内网 HTTP 更是不满足安全上下文），
            开关点了也发不出来，留着只会让用户以为"系统坏了"。
            代码保留但**整体不渲染**，通过 `DESKTOP_NOTIFY_ENABLED=false` 一处开关控制；
            要恢复时改成 `true` 即可（不需要改模板）。
          -->
          <el-tooltip v-if="DESKTOP_NOTIFY_ENABLED" :content="deskNotifyTip" placement="bottom">
            <el-button
              text
              class="desk-notify-btn"
              :class="{ on: deskNotifyOn }"
              @click="onDeskNotifyButton"
            >
              <el-icon><BellFilled /></el-icon>
            </el-button>
          </el-tooltip>
          <!-- 请假待审角标（点铃铛旁独立入口，避免与通知未读混淆） -->
          <el-tooltip v-if="leaveToApprove > 0" :content="`有 ${leaveToApprove} 条请假待你审核`" placement="bottom">
            <el-badge :value="leaveToApprove" :max="99" class="leave-badge">
              <el-button text :icon="Document" @click="router.push('/ops/leaves')" />
            </el-badge>
          </el-tooltip>
          <el-dropdown trigger="click" @command="onUserCommand">
            <div class="user">
              <el-avatar :size="26" :style="{ background: avatarColor }">{{ (auth.displayName || 'U').slice(0, 1) }}</el-avatar>
              <span class="name">{{ auth.displayName || '未登录' }}</span>
              <el-icon><CaretBottom /></el-icon>
            </div>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item disabled>
                  <span class="text-3 text-12">{{ auth.user?.org_name || '未分配组织' }} · {{ roleText }}</span>
                </el-dropdown-item>
                <el-dropdown-item command="profile" divided>个人中心</el-dropdown-item>
                <el-dropdown-item command="pwd" @click="router.push('/profile?tab=pwd')">修改密码</el-dropdown-item>
                <el-dropdown-item command="logout" divided>退出登录</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </header>

      <main class="content">
        <router-view v-slot="{ Component }">
          <keep-alive :max="10" :include="keepAliveNames">
            <component :is="Component" :key="route.fullPath" />
          </keep-alive>
        </router-view>
      </main>
    </div>

    <!-- 右上角站内通知卡片（第 12 轮）：新通知到达即弹出，**必须手动关闭** -->
    <NotifyCards
      :cards="cardList"
      :folded="cardFolded"
      @dismiss="onCardDismiss"
      @open="onCardOpen"
      @more="openNotify"
    />

    <!-- 站内通知抽屉 -->
    <el-drawer v-model="notifyVisible" title="站内通知" size="420px">
      <div v-loading="notifyLoading">
        <!-- 全部 / 未读 筛选（第 12 轮）：抽屉里能翻全部历史，不只最近 20 条 -->
        <div class="notify-filter">
          <el-radio-group v-model="notifyFilter" size="small" @change="onNotifyFilterChange">
            <el-radio-button value="all">全部</el-radio-button>
            <el-radio-button value="unread">未读{{ unread ? `（${unread}）` : '' }}</el-radio-button>
          </el-radio-group>
          <el-button size="small" text :loading="notifyLoading" @click="loadNotify()">刷新</el-button>
        </div>
        <div v-if="notifications.length" class="notify-list">
          <div
            v-for="n in notifications"
            :key="n.id"
            class="notify-item"
            :class="{ unread: !n.is_read }"
            @click="openNotification(n)"
          >
            <div class="top">
              <span class="bold">{{ n.title || '通知' }}</span>
              <span class="text-3 text-12">{{ fromNow(n.created_at) }}</span>
            </div>
            <div class="body text-2">{{ n.content }}</div>
            <el-link v-if="n.link" type="primary" :underline="false" @click.stop="router.push(n.link!)">查看 →</el-link>
          </div>
          <div v-if="notifyHasMore" class="notify-more">
            <el-button size="small" text type="primary" :loading="notifyLoadingMore" @click="loadMoreNotify">
              加载更多
            </el-button>
          </div>
        </div>
        <EmptyState v-else :description="notifyFilter === 'unread' ? '没有未读通知' : '暂无通知'" />
      </div>
      <template #footer>
        <div class="notify-foot">
          <!-- 站内卡片开关（第 12 轮）：页面在前台时的提醒，与下面的桌面通知互补 -->
          <div class="bn-row" :class="{ on: cardEnabled }">
            <el-switch
              :model-value="cardEnabled"
              size="small"
              @change="(v: boolean | string | number) => notifyCards.setEnabled(!!v)"
            />
            <div class="bn-text">
              <span class="bn-title">
                <el-icon><BellFilled /></el-icon>
                新通知在右上角弹卡片
              </span>
              <span class="bn-help">
                {{
                  cardEnabled
                    ? '已开启：本页面有新的未读通知时，右上角弹出提醒卡片（需手动关闭）'
                    : '已关闭：新通知只会增加铃铛角标，不再弹卡片'
                }}
              </span>
            </div>
          </div>
          <!-- 浏览器桌面通知开关 + 免打扰时段（第 11 轮）—— **已按用户要求屏蔽**（第 15 轮），
               见顶栏图标处的说明；`DESKTOP_NOTIFY_ENABLED=false` 时整块不渲染 -->
          <template v-if="DESKTOP_NOTIFY_ENABLED">
            <div class="bn-row" :class="{ warn: !!deskNotifyProblem, on: deskNotifyOn }">
              <el-switch
                v-model="deskNotifyOn"
                size="small"
                :disabled="!deskNotifySupported && deskNotifyPerm === 'unsupported' && !!deskNotifyProblem"
                @change="onDeskNotifySwitch"
              />
              <div class="bn-text">
                <span class="bn-title">
                  <el-icon><BellFilled /></el-icon>
                  新通知弹到桌面（浏览器通知）
                </span>
                <span class="bn-help">{{ deskNotifyProblem || deskNotifyHelp }}</span>
              </div>
            </div>
            <div class="bn-quiet">
              <span class="text-3 text-12">免打扰时段（不弹桌面通知，站内信照常记录）</span>
              <el-time-picker
                v-model="quietRange"
                is-range
                size="small"
                format="HH:mm"
                value-format="HH:mm"
                :clearable="false"
                range-separator="至"
                start-placeholder="开始"
                end-placeholder="结束"
                style="width: 180px"
                @change="onQuietChange"
              />
            </div>
          </template>
          <div class="bn-actions">
            <el-button :disabled="!unread" @click="markAllRead">全部标记已读</el-button>
            <el-button type="primary" @click="router.push('/alert/list')">查看预警</el-button>
          </div>
        </div>
      </template>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { Bell, BellFilled, CaretBottom, Document, Expand, Fold, Grid, Search, WarningFilled } from '@element-plus/icons-vue'
import * as Icons from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, markRaw, nextTick, onBeforeUnmount, onMounted, ref, watch, type Component } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { get, post, safeGet } from '@/api/http'
import { getLeavePendingCount, getTrialMode, setTrialMode, type TrialMode } from '@/api/ops'
import EmptyState from '@/components/common/EmptyState.vue'
import NotifyCards from '@/components/common/NotifyCards.vue'
import { useAuthStore } from '@/stores/auth'
import { useMenuStore } from '@/stores/menu'
import {
  explainUnavailable,
  inQuietHours,
  isEnabled,
  isSupported,
  permission,
  quietHours,
  requestPermission,
  setEnabled,
  setQuietHours,
  showDesktop,
  type PermissionState,
} from '@/utils/browserNotify'
import {
  pollNotifications,
  useNotifyCards,
  type NotifyItem,
} from '@/utils/notifyCards'
import { fmtTime, fromNow } from '@/utils/format'
import { useBreadcrumb } from '@/utils/useBreadcrumb'

interface AppLink {
  id: number
  name: string
  url: string
  open_mode?: string
}
interface Notification {
  id: number
  title?: string
  content?: string
  is_read?: boolean
  created_at?: string
  link?: string
}

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
/** 侧栏菜单：**服务端下发**（GET /nav/menu），不再是前端常量（见 stores/menu.ts） */
const menuStore = useMenuStore()

const collapsed = ref(localStorage.getItem('dsj_sidebar_collapsed') === '1')
const mobile = ref(false)
const keyword = ref('')
const appLinks = ref<AppLink[]>([])
const unread = ref(0)
/** 未读数拉取失败（铃铛上显示 ! 而不是假装 0） */
const unreadFailed = ref(false)
const brandName = ref('运维支撑平台')
const searchInput = ref<any>()

/**
 * 本次**打包**的真实版本（构建期常量，由 `vite.config.ts` 的 `buildAppInfo()` 注入）。
 *
 * 来源优先级：`VITE_APP_VERSION` / `APP_VERSION` 环境变量 > `deploy/.env.example` 的 `VERSION`
 * > `web/package.json` 的 version。打包时会连同 commit 与构建时间一起注入。
 */
const appVersion = __APP_VERSION__
/** 悬停提示：让"左下角的版本"能唯一对应到一份代码（报障时直接截图即可） */
const versionTip = computed(() => {
  const t = appVersion.buildTime
  const when = t ? fmtTime(t) : ''
  return `版本 v${appVersion.version}\n提交 ${appVersion.commit}${when ? `\n构建 ${when}` : ''}`
})

const notifyVisible = ref(false)
const notifyLoading = ref(false)
const notifications = ref<Notification[]>([])
const localRead = ref<number[]>([])

const avatarColor = computed(() => '#2f6bff')
const roleText = computed(() => (auth.roles?.length ? auth.roles.join('、') : auth.isAdmin ? '管理员' : '普通用户'))
const keepAliveNames = ref<string[]>([])

/* ------------------------------------------------ 试运行模式 + 请假待审角标 */
const trialMode = ref<TrialMode | null>(null)
const leaveToApprove = ref(0)
const canTrialConfig = computed(() => auth.has('system:config'))

const trialScopeText = computed(() => {
  const scope = trialMode.value?.scope
  if (!scope) return '全平台'
  if (scope.all) return '全平台'
  const parts: string[] = []
  if (scope.ds_ids?.length) parts.push(`${scope.ds_ids.length} 个数据源`)
  if (scope.category_ids?.length) parts.push(`${scope.category_ids.length} 个资源分类`)
  return parts.length ? parts.join(' + ') : '全平台'
})

async function loadTrialMode() {
  // 静默：后端未启动时不要弹 toast，也不要让横幅误显示
  trialMode.value = await safeGet<TrialMode | null>('/system/trial-mode', undefined, null)
}

async function loadLeaveBadge() {
  if (!auth.has('leave:approve')) {
    leaveToApprove.value = 0
    return
  }
  const res = await getLeavePendingCount().catch(() => null)
  leaveToApprove.value = res?.to_approve || 0
}

async function disableTrial() {
  const ok = await ElMessageBox.confirm(
    '关闭后预警将恢复全渠道通知；\n试运行期间积压的预警**不会补发**（只能手动关闭，关闭不补发）。确认关闭？',
    '关闭试运行模式',
    { type: 'warning', confirmButtonText: '确认关闭' },
  ).catch(() => null)
  if (!ok) return
  try {
    trialMode.value = await setTrialMode(false)
    ElMessage.success('试运行模式已关闭，通知恢复正常')
  } catch {
    /* 拦截器已提示 */
  }
}

function iconOf(name: string): Component {
  const c = (Icons as unknown as Record<string, Component>)[name]
  return markRaw(c || Icons.Menu)
}

/**
 * 侧边栏高亮项。
 *
 * ⚠️ 只能返回**真实存在的菜单 path**。历史上这里把 `/task/*` 一并映射到 `/task/all`，
 * 后来「我的任务 / 全部任务」合并成单入口 `/task/list`、`/task/all` 变成重定向，
 * 于是 `parentOf('/task/all')` 匹配不到任何分组 → `syncOpened()` 拿到 undefined
 * → **点「工作任务」下任何菜单都会把分组折叠掉**。
 * 详情页同理映射到 `/task/list`。
 */
const activeMenu = computed(() => {
  if (route.path.startsWith('/task/')) return '/task/list'
  if (route.path.startsWith('/resource/') && route.name === 'resource-detail') return '/resource/list'
  return route.path
})

/** 侧边栏手风琴：任意时刻最多只展开一个分组（`unique-opened` + 手动 open/close 同步） */
const menuRef = ref<any>()
const openeds = ref<string[]>([])

/**
 * 当前路由所属的分组（用于首帧定位和路由变化后同步）。
 *
 * ⚠️ 比较的是**菜单项的真实 path**，不是 `path.startsWith(子路径)`：
 * 历史实现用前缀匹配，把 `/task/mine` 之类重定向路径匹配错，导致"点分组内任何菜单都会把分组折叠"。
 */
function parentOf(path: string): string | undefined {
  return menuStore.nav.find((n) => (n.children || []).some((c) => c.path === path))?.menu_key
}

/** 只保留和当前路由相关的那个分组，其余一律收起 */
async function syncOpened() {
  const parent = parentOf(activeMenu.value)
  openeds.value = parent ? [parent] : []
  await nextTick()
  const menu = menuRef.value
  if (!menu) return
  // 先关掉其它分组，再打开目标分组，保证任何时刻最多一个展开
  for (const node of menuStore.nav) {
    if (node.children?.length && node.menu_key !== parent) menu.close?.(node.menu_key)
  }
  if (parent) menu.open?.(parent)
}

// 路由变化后把展开项切到新页面所属的分组（无分组即全部收起）
watch(() => route.path, syncOpened, { immediate: true })

// 菜单树异步加载完成 / 权限变更后重建时，也要重新定位展开项
watch(() => menuStore.nav, syncOpened, { deep: false })

const breadcrumb = useBreadcrumb(menuStore.nav, route.path, route.meta?.title as string)

function doSearch() {
  const kw = keyword.value.trim()
  if (!kw) return
  // 单号直达
  if (/^(ALT|TSK)-\d{8}-\d{4}$/i.test(kw)) {
    if (/^ALT/i.test(kw)) router.push({ path: '/alert/list', query: { keyword: kw } })
    else router.push({ path: '/task/all', query: { keyword: kw } })
    return
  }
  router.push({ path: '/resource/list', query: { keyword: kw } })
}

function onKeydown(e: KeyboardEvent) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    searchInput.value?.focus?.()
  }
}

function toggleCollapse() {
  collapsed.value = !collapsed.value
}

function responsive() {
  mobile.value = window.innerWidth < 992
  if (mobile.value) collapsed.value = true
}

function onUserCommand(cmd: string) {
  if (cmd === 'logout') {
    auth.logout().then(() => router.push('/login'))
  } else if (cmd === 'profile') {
    router.push('/profile')
  }
}

function openLink(link: AppLink) {
  // 外部系统只做固定 URL 跳转，不做任何参数替换（docs/10 §12.1）
  window.open(link.url, link.open_mode === 'same_tab' ? '_self' : '_blank', 'noopener,noreferrer')
}

/* ================================================================== 站内通知卡片（第 12 轮）
 * 右上角弹卡片 + 浏览器桌面通知**共用同一次轮询**（`pollNotifications`），
 * 去重表也是同一条 —— 否则两个通道会各弹一次、或者一个弹了另一个不弹。
 */
const notifyCards = useNotifyCards({ onOpen: (link) => router.push(link) })

/**
 * 卡片列表 / 折叠数：**必须用 computed 转发**，不能直接在模板里写 `notifyCards.cards.value`。
 *
 * 为什么：`notifyCards` 是 `useNotifyCards()` 返回的**普通对象**（不是 ref/Pinia store），
 * Vue 模板不会对它内部属性做代理。直接写 `notifyCards.cards.value` 时，模板编译器把
 * `notifyCards.cards` 当成 ref 自动解包、再取 `.value`，拿到的是一个**一次性的值**，
 * 后续 `cards.value = [...]` 的赋值不会触发这个绑定重新求值 ——
 * 表现为「数据已经进 ref 了（`cards.value.length` 有值），但组件 props 永远是空数组，DOM 一张卡都没有」。
 * 本轮用户实测"新通知没弹卡片"就是这个原因，且 `console` 里完全没有任何报错，极难发现。
 */
const cardList = computed(() => notifyCards.cards.value)
const cardFolded = computed(() => notifyCards.folded.value)
/** 站内卡片开关的当前值（同上：普通对象里的 ref 必须经 computed 转发才响应式） */
const cardEnabled = computed(() => notifyCards.enabled.value)

function onCardDismiss(key: string) {
  void notifyCards.dismiss(key).then(() => refreshUnread())
}

function onCardOpen(key: string) {
  void notifyCards.open(key).then(() => refreshUnread())
}

/** 抽屉筛选：`all` 全部历史 / `unread` 只看未读 */
const notifyFilter = ref<'all' | 'unread'>('all')
const notifyHasMore = ref(false)
const notifyLoadingMore = ref(false)
const NOTIFY_PAGE_SIZE = 20
/** 已加载到第几页（加载更多时递增） */
const notifyPage = ref(1)

async function loadNotify(reset = true) {
  notifyLoading.value = true
  if (reset) notifyPage.value = 1
  try {
    const params: Record<string, unknown> = { page: notifyPage.value, page_size: NOTIFY_PAGE_SIZE }
    if (notifyFilter.value === 'unread') params.unread_only = true
    const res = await safeGet<any>('/notifications', params, { items: [] })
    const items = (res.items || []).map((n: Notification) => ({
      ...n,
      is_read: n.is_read || localRead.value.includes(n.id),
    }))
    notifications.value = reset ? items : [...notifications.value, ...items]
    // 后端返回 `{items,total,page,page_size,pages}`：还有下一页才显示「加载更多」
    const total = Number(res.total ?? items.length)
    notifyHasMore.value = notifications.value.length < total
  } finally {
    notifyLoading.value = false
  }
}

async function loadMoreNotify() {
  if (notifyLoadingMore.value || !notifyHasMore.value) return
  notifyLoadingMore.value = true
  notifyPage.value += 1
  try {
    await loadNotify(false)
  } finally {
    notifyLoadingMore.value = false
  }
}

async function onNotifyFilterChange() {
  localRead.value = []
  await loadNotify()
}

/** 点抽屉里的一条通知：置读 + 有链接就跳转 */
async function openNotification(n: Notification) {
  if (!n.is_read) {
    localRead.value = [...localRead.value, n.id]
    notifications.value = notifications.value.map((x) => (x.id === n.id ? { ...x, is_read: true } : x))
    await post('/notifications/read', { ids: [n.id] }).catch(() => undefined)
    await refreshUnread()
  }
  if (n.link && n.link.startsWith('/')) router.push(n.link)
}

async function openNotify() {
  notifyVisible.value = true
  // 打开抽屉时把卡片收起来：用户已经进来看完整列表了，卡片没必要继续挂着
  notifyCards.clearAll()
  // 打开抽屉时同步刷新未读数：否则看完通知铃铛红点还是旧数字
  await Promise.all([loadNotify(), refreshUnread()])
}

async function markAllRead() {
  try {
    await post('/notifications/read', { all: true })
    localRead.value = notifications.value.map((n) => n.id)
    notifications.value = notifications.value.map((n) => ({ ...n, is_read: true }))
    // 重新查一次而不是硬置 0：期间可能有新通知到达
    await refreshUnread()
  } catch {
    ElMessage.warning('标记失败，请稍后重试')
  }
}

/**
 * 刷新顶栏未读数。
 *
 * - 失败时**不清零**：把 `unreadFailed` 置真并在铃铛上显示「!」，而不是看起来"没有新通知"。
 *   接口挂掉却显示 0 是预警类系统最危险的误导。
 * - 30 秒轮询（与 NotifyView 的界面文案一致），页面隐藏时暂停以省流量。
 */
async function refreshUnread() {
  try {
    const r = await get<{ count: number }>('/notifications/unread-count', undefined, true)
    unread.value = r?.count || 0
    unreadFailed.value = false
  } catch {
    unreadFailed.value = true
  }
}

let unreadTimer: ReturnType<typeof setInterval> | null = null

function startUnreadPolling() {
  stopUnreadPolling()
  unreadTimer = setInterval(() => {
    if (document.visibilityState === 'visible') void refreshUnread()
  }, 30_000)
}

function stopUnreadPolling() {
  if (unreadTimer) {
    clearInterval(unreadTimer)
    unreadTimer = null
  }
}

/* ================================================================== 浏览器桌面通知（第 11 轮）
 * 背景：站内信只有铃铛红点，且只在页面可见时轮询 —— 运维同事在做别的事时根本收不到。
 * 运行时状态在 `utils/browserNotify.ts`（权限/去重/免打扰），这里只管 UI 与生命周期。
 *
 * ⚠️ **第 15 轮已按用户要求整体屏蔽**：
 *   主流浏览器陆续收紧/禁用网页桌面通知（内网 HTTP 更不满足安全上下文），
 *   开关点了也发不出去，留着只会让人以为"系统坏了"。
 *   屏蔽方式是一处常量 `DESKTOP_NOTIFY_ENABLED = false`：
 *     ① 顶栏图标不渲染；② 抽屉里的开关与免打扰设置不渲染；③ 轮询不再调 `showDesktop()`。
 *   **站内卡片不受影响**，仍是主要的提醒方式。要恢复就把常量改成 `true`，不用改模板。
 */
const DESKTOP_NOTIFY_ENABLED = false

// 屏蔽期间把历史开关状态也归零：以前开过桌面通知的账号 localStorage 里还留着 `=1`，
// 恢复功能时会让这些账号**静默地**重新开始弹桌面通知（本人毫不知情）。
// 这里清掉更符合预期 —— 恢复后所有人都从"关闭"开始，需要自己再打开。
if (!DESKTOP_NOTIFY_ENABLED && isEnabled()) setEnabled(false)

const deskNotifyOn = ref(isEnabled())
const deskNotifyPerm = ref<PermissionState>(permission())
const quietRange = ref<[string, string] | null>(quietHours())

const deskNotifySupported = computed(() => isSupported())
const deskNotifyTip = computed(() => {
  if (!isEnabled()) return '浏览器桌面通知：已关闭（点开通知抽屉可开启）'
  if (deskNotifyPerm.value === 'granted') return '浏览器桌面通知：已开启，新通知会弹到桌面'
  return '浏览器桌面通知：需要先允许通知权限（点开通知抽屉）'
})
/** 不可用原因（HTTP 内网 / 被拒绝）：null 表示没毛病 */
const deskNotifyProblem = computed<string | null>(() => {
  if (!deskNotifySupported.value) return explainUnavailable()
  if (deskNotifyPerm.value === 'denied') return explainUnavailable()
  if (deskNotifyPerm.value === 'default' && deskNotifyOn.value) {
    return '还差一步：点上面的开关允许浏览器通知'
  }
  return null
})
const deskNotifyHelp = computed(() =>
  deskNotifyOn.value
    ? '已开启：新通知会弹到桌面，点通知卡片可直接打开对应页面'
    : '开启后，不盯着这个标签页也能收到新预警 / 派单提醒（浏览器需允许通知）',
)

/** 切换开关：**必须在这个点击事件里申请权限**（非用户手势的 requestPermission 会被 Chrome 忽略） */
async function onDeskNotifySwitch(on: boolean | string | number) {
  const want = !!on
  if (!want) {
    setEnabled(false)
    ElMessage.info('已关闭浏览器桌面通知')
    return
  }
  if (!isSupported()) {
    deskNotifyOn.value = false
    setEnabled(false)
    ElMessageBox.alert(explainUnavailable() || '当前浏览器不支持系统通知', '浏览器通知不可用', {
      type: 'warning',
      confirmButtonText: '知道了',
    }).catch(() => {})
    return
  }
  const perm = await requestPermission()
  deskNotifyPerm.value = perm
  if (perm !== 'granted') {
    deskNotifyOn.value = false
    setEnabled(false)
    ElMessageBox.alert(
      explainUnavailable() ||
        '浏览器没有授予通知权限。请点击地址栏左侧的站点图标 → 通知 → 允许，然后重新开启。',
      perm === 'denied' ? '通知被拒绝' : '需要通知权限',
      { type: 'warning', confirmButtonText: '知道了' },
    ).catch(() => {})
    return
  }
  setEnabled(true)
  // ⚠️ 这里必须用 `.value` 赋值：`deskNotifyOn` 是 ref，模板里自动解包、脚本里**不会**。
  // 漏了 `.value` 会直接覆盖掉这个 ref（后续所有读写都变成对普通属性的操作），
  // 表现为"开关点了、localStorage 也存了，但按钮不亮、再点一次关不掉"（真实踩到）。
  deskNotifyOn.value = true
  // 首次开启：把当前未读全部记为"已见"，之后**新增**的才弹（否则一开就刷屏几十张卡片）
  await pollBrowserNotify({ baseline: true })
  ElMessage.success('浏览器通知已开启，新通知会弹到桌面')
}

function onQuietChange(v: any) {
  const next = Array.isArray(v) && v.length === 2 ? ([v[0], v[1]] as [string, string]) : null
  quietRange.value = next
  setQuietHours(next)
}

/**
 * 顶栏那个小铃铛按钮：开 → 关，关 → 开（走同一条权限申请路径）。
 * 这里**不能直接改 `deskNotifyOn`**：开关的值由浏览器权限最终决定，先申请再回填。
 */
function onDeskNotifyButton() {
  void onDeskNotifySwitch(!deskNotifyOn.value)
}

/**
 * 拉一次未读，驱动站内卡片（以及——若启用的话——浏览器桌面通知）。
 *
 * 为什么必须只有一个入口：站内卡片和桌面通知是同一批未读的两种展示方式。
 * 各拉各的 = 两个请求 + 两套去重，必然出现"桌面弹了、页面没弹"或"两边各弹一次"。
 * 现在只有 `pollNotifications()` 一处拉取、一处写去重表，各通道各取所需。
 *
 * 两个触发点：
 * - 常规 60s 轮询：**页面隐藏时也跑**（卡片看不见，但去重表要跟上；
 *   页面重新可见时会补一次，所以回到页面不会漏）；
 * - 页面重新可见：立刻补一次，避免"切回来才看到角标变了"。
 */
async function pollBrowserNotify(opts?: { baseline?: boolean }) {
  try {
    const { fresh } = await pollNotifications({ baseline: opts?.baseline })
    // 站内卡片由 `useNotifyCards` 的订阅自行消费（同样来自这一次快照）
    desktopNotify(fresh)
    await refreshUnread()
  } catch {
    /* 通知轮询失败不影响页面（铃铛自己的失败态由 refreshUnread 处理） */
  }
}

/**
 * 把"新到的未读"按需弹成**桌面通知**（站内卡片不在这里，见 `NotifyCards.vue`）。
 *
 * **第 15 轮已屏蔽**：`DESKTOP_NOTIFY_ENABLED = false` 时直接返回，绝不调 `new Notification()`。
 * 保留实现是为了将来浏览器政策变化时能一键恢复（包括权限、免打扰、页面不可见等前置条件）。
 */
function desktopNotify(fresh: NotifyItem[]) {
  if (!DESKTOP_NOTIFY_ENABLED) return
  if (!fresh.length) return
  if (document.visibilityState === 'visible') return // 页面上有卡片就够了，不重复打扰
  if (!isEnabled() || permission() !== 'granted' || inQuietHours()) return
  for (const item of [...fresh].reverse()) showDesktop(item, (link) => router.push(link))
}

let notifyTimer: ReturnType<typeof setInterval> | null = null

function startNotifyPolling() {
  stopNotifyPolling()
  // **挂载后立刻拉一次**（用户要求：刷新页面时有未读就要弹卡片）。
  // 只挂定时器的话，用户刷新后要干等 60 秒才看到卡片，体验上等于"没生效"。
  // 这一次就是本次会话的全量提示（见 `pollNotifications` 的 baseline 口径）。
  void pollBrowserNotify()
  // 之后 60s 一次：比未读数轮询慢一倍，够及时又不至于把接口压满
  notifyTimer = setInterval(() => void pollBrowserNotify(), 60_000)
}

function stopNotifyPolling() {
  if (notifyTimer) {
    clearInterval(notifyTimer)
    notifyTimer = null
  }
}

function onVisibilityChange() {
  if (document.visibilityState === 'visible') {
    void refreshUnread()
    // 切回页面时补一次：隐藏期间到达的通知已经弹过桌面通知，这里只同步角标/去重表
    void pollBrowserNotify()
  }
}

/** 菜单加载失败时的「重新加载」：成功则清掉 degraded 标记 */
async function reloadMenu() {
  await menuStore.refresh()
  if (!menuStore.degraded) ElMessage.success('菜单已更新')
}

async function loadShell() {
  try {
    const links = await safeGet<AppLink[]>('/app-links', undefined, [])
    appLinks.value = Array.isArray(links) ? links : (links as any)?.items || []
  } catch {
    appLinks.value = []
  }
  await refreshUnread()
  const pref = await safeGet<{ system_name?: string; brand_name?: string }>('/system/preferences', undefined, {})
  brandName.value = pref?.system_name || pref?.brand_name || '运维支撑平台'
  document.title = brandName.value
  // 顶栏常量：试运行横幅 + 请假待审角标（后端未启动时静默降级为不显示）
  await Promise.all([loadTrialMode(), loadLeaveBadge()])
}

watch(collapsed, (v) => {
  if (!mobile.value) localStorage.setItem('dsj_sidebar_collapsed', v ? '1' : '0')
})

onMounted(() => {
  responsive()
  window.addEventListener('resize', responsive)
  window.addEventListener('keydown', onKeydown)
  // 未读数轮询：30s 拉一次，页面隐藏时暂停（看 NotifyView 的界面文案也是这么写的）
  startUnreadPolling()
  // 桌面通知轮询：60s 一次，页面隐藏时**照跑**（这正是浏览器通知存在的意义）
  startNotifyPolling()
  document.addEventListener('visibilitychange', onVisibilityChange)
  loadShell()
})

// 路由切换时刷新待审角标（处理完一单回到列表就能看到数字下降）
watch(
  () => route.path,
  (path) => {
    if (path.startsWith('/ops')) loadLeaveBadge()
  },
)

onBeforeUnmount(() => {
  window.removeEventListener('resize', responsive)
  window.removeEventListener('keydown', onKeydown)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  stopUnreadPolling()
  stopNotifyPolling()
})

// 供 keep-alive 用（占位：后续可由路由 meta.keepAlive 控制）
void keepAliveNames
</script>

<style scoped lang="scss">
.layout {
  display: flex;
  height: 100%;
}
.sidebar {
  width: var(--dsj-sidebar-width);
  background: #ffffff;
  border-right: 1px solid var(--dsj-border);
  display: flex;
  flex-direction: column;
  transition: width 0.2s;
  flex-shrink: 0;
}
.collapsed .sidebar {
  width: var(--dsj-sidebar-collapsed);
  :deep(.el-menu--collapse) { width: var(--dsj-sidebar-collapsed); }
}
.brand {
  height: var(--dsj-header-height);
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 16px;
  border-bottom: 1px solid var(--dsj-border);
  cursor: pointer;
  overflow: hidden;
  flex-shrink: 0;
  .logo { width: 26px; height: 26px; flex-shrink: 0; }
  .brand-name { font-weight: 600; font-size: 15px; white-space: nowrap; }
}
.menu-scroll { flex: 1; }
.side-menu { border-right: none; }
.side-foot { padding: 10px 16px; font-size: 11px; border-top: 1px solid var(--dsj-border-soft); }
.main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.header {
  height: var(--dsj-header-height);
  background: #fff;
  border-bottom: 1px solid var(--dsj-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 16px;
  flex-shrink: 0;
  gap: 12px;
  .left { display: flex; align-items: center; gap: 12px; min-width: 0; }
  .collapse-btn { font-size: 18px; cursor: pointer; color: var(--dsj-text-2); }
  .right { display: flex; align-items: center; gap: 12px; flex-shrink: 0; }
  .global-search { width: 230px; }
  .user { display: flex; align-items: center; gap: 6px; cursor: pointer; .name { font-size: 13px; } }
  .app-btn { font-size: 13px; }
}
.content {
  flex: 1;
  overflow: auto;
  background: var(--dsj-bg);
}

/* 菜单加载失败横幅（红色，比试运行黄色横幅更醒目：这是"配置没生效"级别的异常） */
.menu-degraded {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 16px;
  background: #fef2f2;
  border-bottom: 1px solid #fca5a5;
  color: #b91c1c;
  font-size: 12px;
  line-height: 18px;
  flex-shrink: 0;
  .tb-icon { font-size: 16px; flex-shrink: 0; }
  .tb-text { flex: 1; min-width: 0; }
}

/* 试运行模式常驻黄色横幅（docs/06 §9） */
.trial-banner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 16px;
  background: #fef3c7;
  border-bottom: 1px solid #fcd34d;
  color: #92400e;
  font-size: 12px;
  line-height: 18px;
  flex-shrink: 0;
  .tb-icon { font-size: 16px; color: var(--dsj-warning); flex-shrink: 0; }
  .tb-text { flex: 1; min-width: 0; }
  .tb-since { color: #b45309; white-space: nowrap; }
}
/* 菜单待审角标：与菜单文字同基线、右对齐；不用 el-badge 的绝对定位红点（对不齐） */
.menu-count {
  flex-shrink: 0;
  margin-left: auto;
  align-self: center;
  min-width: 18px;
  height: 18px;
  padding: 0 6px;
  border-radius: 9px;
  background: var(--dsj-danger, #dc2626);
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  line-height: 18px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}
:deep(.el-menu-item) { display: flex; align-items: center; }
.menu-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.leave-badge :deep(.el-badge__content) { top: 6px; }
.app-pop { .app-list { display: flex; flex-wrap: wrap; gap: 8px; } }
.bell :deep(.el-badge__content) { top: 6px; }
/* 浏览器桌面通知按钮：开启时实心高亮，一眼看出「我在盯着」 */
.desk-notify-btn {
  color: var(--dsj-text-3);
  &.on { color: var(--dsj-primary, #2f6bff); }
}
/* 通知抽屉底部：桌面通知开关 + 免打扰时段 + 操作按钮 */
.notify-foot {
  display: flex;
  flex-direction: column;
  gap: 10px;
  text-align: left;
  .bn-row {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    padding: 8px 10px;
    border-radius: 8px;
    background: #fafbfc;
    border: 1px solid var(--dsj-border-soft);
    &.on { background: #eef4ff; border-color: #d6e2ff; }
    &.warn { background: #fffbeb; border-color: #fcd34d; }
    .bn-text { display: flex; flex-direction: column; gap: 2px; min-width: 0; flex: 1; }
    .bn-title {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      font-size: 13px;
      font-weight: 500;
      color: var(--dsj-text-1);
    }
    .bn-help { font-size: 12px; line-height: 17px; color: var(--dsj-text-3); }
    &.warn .bn-help { color: #b45309; }
  }
  .bn-quiet { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .bn-actions { display: flex; justify-content: flex-end; gap: 8px; }
}
/* 抽屉筛选栏（第 12 轮）：全部 / 未读 + 手动刷新 */
.notify-filter {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}
.notify-list { display: flex; flex-direction: column; gap: 10px; }
.notify-item {
  padding: 10px 12px; border-radius: 8px; background: #fafbfc; border: 1px solid var(--dsj-border-soft);
  display: flex; flex-direction: column; gap: 4px;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s;
  &:hover { border-color: #dae3ff; }
  &.unread { background: var(--dsj-primary-soft); border-color: #dae3ff; }
  .top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .body { font-size: 13px; line-height: 20px; }
}
/* 「加载更多」：一直显示在列表底部（无更多页时整块不渲染） */
.notify-more { display: flex; justify-content: center; padding-top: 4px; }
.header :deep(.el-breadcrumb__inner) { font-size: 13px; }
</style>
