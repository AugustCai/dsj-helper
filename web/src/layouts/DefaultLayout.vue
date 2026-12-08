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
      <div v-if="!collapsed" class="side-foot text-3">v1.0 · 内网部署</div>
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
            :content="unreadFailed ? '通知未读数加载失败，点击查看详情' : '未读通知'"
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

    <!-- 站内通知抽屉 -->
    <el-drawer v-model="notifyVisible" title="站内通知" size="420px">
      <div v-loading="notifyLoading">
        <div v-if="notifications.length" class="notify-list">
          <div v-for="n in notifications" :key="n.id" class="notify-item" :class="{ unread: !n.is_read }">
            <div class="top">
              <span class="bold">{{ n.title || '通知' }}</span>
              <span class="text-3 text-12">{{ fromNow(n.created_at) }}</span>
            </div>
            <div class="body text-2">{{ n.content }}</div>
            <el-link v-if="n.link" type="primary" :underline="false" @click="router.push(n.link)">查看 →</el-link>
          </div>
        </div>
        <EmptyState v-else description="暂无通知" />
      </div>
      <template #footer>
        <el-button :disabled="!unread" @click="markAllRead">全部标记已读</el-button>
        <el-button type="primary" @click="router.push('/alert/list')">查看预警</el-button>
      </template>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { Bell, CaretBottom, Document, Expand, Fold, Grid, Search, WarningFilled } from '@element-plus/icons-vue'
import * as Icons from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, markRaw, nextTick, onBeforeUnmount, onMounted, ref, watch, type Component } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { get, post, safeGet } from '@/api/http'
import { getLeavePendingCount, getTrialMode, setTrialMode, type TrialMode } from '@/api/ops'
import EmptyState from '@/components/common/EmptyState.vue'
import { useAuthStore } from '@/stores/auth'
import { useMenuStore } from '@/stores/menu'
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

async function loadNotify() {
  notifyLoading.value = true
  try {
    const res = await safeGet<any>('/notifications', { page: 1, page_size: 20 }, { items: [] })
    notifications.value = (res.items || []).map((n: Notification) => ({
      ...n,
      is_read: n.is_read || localRead.value.includes(n.id),
    }))
  } finally {
    notifyLoading.value = false
  }
}

async function openNotify() {
  notifyVisible.value = true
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

function onVisibilityChange() {
  if (document.visibilityState === 'visible') void refreshUnread()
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
.notify-list { display: flex; flex-direction: column; gap: 10px; }
.notify-item {
  padding: 10px 12px; border-radius: 8px; background: #fafbfc; border: 1px solid var(--dsj-border-soft);
  display: flex; flex-direction: column; gap: 4px;
  &.unread { background: var(--dsj-primary-soft); border-color: #dae3ff; }
  .top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .body { font-size: 13px; line-height: 20px; }
}
.header :deep(.el-breadcrumb__inner) { font-size: 13px; }
</style>
