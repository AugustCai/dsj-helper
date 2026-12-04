<template>
  <div class="layout" :class="{ collapsed, mobile }">
    <aside class="sidebar">
      <div class="brand" @click="router.push('/workbench')">
        <img src="/favicon.svg" alt="logo" class="logo" />
        <span v-show="!collapsed" class="brand-name">{{ brandName }}</span>
      </div>
      <el-scrollbar class="menu-scroll">
        <el-menu
          :default-active="activeMenu"
          :default-openeds="openeds"
          :collapse="collapsed"
          :collapse-transition="false"
          router
          class="side-menu"
        >
          <template v-for="node in visibleMenu" :key="node.path">
            <el-sub-menu v-if="node.children?.length" :index="node.path">
              <template #title>
                <el-icon v-if="node.icon"><component :is="iconOf(node.icon)" /></el-icon>
                <span>{{ node.title }}</span>
              </template>
              <el-menu-item v-for="child in node.children" :key="child.path" :index="child.path">
                {{ child.title }}
              </el-menu-item>
            </el-sub-menu>
            <el-menu-item v-else :index="node.path">
              <el-icon v-if="node.icon"><component :is="iconOf(node.icon)" /></el-icon>
              <template #title>{{ node.title }}</template>
            </el-menu-item>
          </template>
        </el-menu>
      </el-scrollbar>
      <div v-if="!collapsed" class="side-foot text-3">v1.0 · 内网部署</div>
    </aside>

    <div class="main">
      <header class="header">
        <div class="left">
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
          <el-badge :value="unread" :hidden="!unread" :max="99" class="bell">
            <el-button text :icon="Bell" @click="openNotify" />
          </el-badge>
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
import { Bell, CaretBottom, Expand, Fold, Grid, Search } from '@element-plus/icons-vue'
import * as Icons from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, markRaw, onBeforeUnmount, onMounted, ref, watch, type Component } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { post, safeGet } from '@/api/http'
import EmptyState from '@/components/common/EmptyState.vue'
import { menuTree, type MenuNode } from '@/router'
import { useAuthStore } from '@/stores/auth'
import { fromNow } from '@/utils/format'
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

const collapsed = ref(localStorage.getItem('dsj_sidebar_collapsed') === '1')
const mobile = ref(false)
const keyword = ref('')
const appLinks = ref<AppLink[]>([])
const unread = ref(0)
const brandName = ref('运维支撑平台')
const searchInput = ref<any>()

const notifyVisible = ref(false)
const notifyLoading = ref(false)
const notifications = ref<Notification[]>([])
const localRead = ref<number[]>([])

const avatarColor = computed(() => '#2f6bff')
const roleText = computed(() => (auth.roles?.length ? auth.roles.join('、') : auth.isAdmin ? '管理员' : '普通用户'))
const keepAliveNames = ref<string[]>([])

function iconOf(name: string): Component {
  const c = (Icons as unknown as Record<string, Component>)[name]
  return markRaw(c || Icons.Menu)
}

const activeMenu = computed(() => {
  if (route.path.startsWith('/task/') && route.name !== 'task-mine') return '/task/all'
  if (route.path.startsWith('/resource/') && route.name === 'resource-detail') return '/resource/list'
  return route.path
})

function filterMenu(nodes: MenuNode[]): MenuNode[] {
  return nodes
    .map((n) => ({ ...n, children: n.children ? filterMenu(n.children) : undefined }))
    .filter((n) => {
      if (n.perm && !auth.has(n.perm)) return false
      if (n.children && n.children.length === 0) return false
      return true
    })
}

const visibleMenu = computed(() => filterMenu(menuTree))
const openeds = computed(() => visibleMenu.value.filter((n) => n.children?.length).map((n) => n.path))
const breadcrumb = useBreadcrumb(visibleMenu.value, route.path, route.meta?.title as string)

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
  await loadNotify()
}

async function markAllRead() {
  try {
    await post('/notifications/read', { all: true })
    localRead.value = notifications.value.map((n) => n.id)
    notifications.value = notifications.value.map((n) => ({ ...n, is_read: true }))
    unread.value = 0
  } catch {
    ElMessage.warning('标记失败，请稍后重试')
  }
}

async function loadShell() {
  try {
    const links = await safeGet<AppLink[]>('/app-links', undefined, [])
    appLinks.value = Array.isArray(links) ? links : (links as any)?.items || []
  } catch {
    appLinks.value = []
  }
  unread.value = await safeGet<{ count: number }>('/notifications/unread-count', undefined, { count: 0 }).then(
    (r) => r?.count || 0,
    () => 0,
  )
  const pref = await safeGet<{ system_name?: string; brand_name?: string }>('/system/preferences', undefined, {})
  brandName.value = pref?.system_name || pref?.brand_name || '运维支撑平台'
  document.title = brandName.value
}

watch(collapsed, (v) => {
  if (!mobile.value) localStorage.setItem('dsj_sidebar_collapsed', v ? '1' : '0')
})

onMounted(() => {
  responsive()
  window.addEventListener('resize', responsive)
  window.addEventListener('keydown', onKeydown)
  loadShell()
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', responsive)
  window.removeEventListener('keydown', onKeydown)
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
