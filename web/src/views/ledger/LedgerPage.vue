<!--
  台账页（docs/23a §5 + docs/31 P4）：**唯一**的台账页面。

  ## 它现在有两个身份

  1. **宿主台账页**：`props.code` 是 spec code（如 `ledger_delivery`），路由一行复用它
     （`{ path: 'ledger/delivery', props: { code: 'ledger_delivery' } }`）。
  2. **Tab 容器**（docs/31 D1）：管理员在「系统管理 → 台账设置」里给这张页面挂若干
     **只读动态台账**，它们以**不可关闭**的 Tab 出现在这里（`GET {base}/tabs` 下发，
     配置即生效，**不加前端路由、不改代码**）。

  ## 三条不能破的线

  - **空态不渲染 `el-tabs`**：本页一张动态台账都没有时，直接渲染内置台账面板 ——
    与改造前**外观完全一致**（A7：侧栏也不会多出任何菜单项）。判断前必须**先过滤掉
    `/tabs` 恒返回的宿主项**（`items[0]`），否则每张台账页都会多一个孤立的宿主 Tab。
  - **降级不牵连宿主**（A12）：`/tabs` 拉不到时只显示宿主台账 + 一条黄条「重试」，
    宿主的 刷新/新建/导入/导出 照常可用；动态 Tab 自己加载失败也只在自己面板里报错。
  - **页头只有一个**：标题/副标题/4 个按钮都由这里渲染，内容面板通过 `defineExpose`
    把 `state` 与动作抛上来（见 `components/paneHeader.ts` 的说明）。**不要**在面板里
    再套一层 `PageContainer`，否则会出现两个标题。
-->
<template>
  <PageContainer :title="header.title" :sub="header.sub">
    <template #actions>
      <!--
        内置台账：按钮的行为与权限都在面板里（它持有 meta），这里只负责"摆放"。
        没有面板实例时不渲染任何按钮（宁可不给，也不误放权）。
      -->
      <template v-if="activeKind === 'builtin'">
        <el-button :icon="Refresh" :loading="header.loading" @click="builtinPane?.reload()">刷新</el-button>
        <el-button v-if="header.canImport" :icon="Upload" @click="builtinPane?.openImport?.()">导入</el-button>
        <el-button v-if="header.canExport" :icon="Download" :loading="header.exporting" @click="builtinPane?.exportNow()">导出</el-button>
        <el-button v-if="header.canWrite" type="primary" :icon="Plus" @click="builtinPane?.openCreate?.()">新建</el-button>
      </template>

      <!-- 动态台账：**只有** 刷新 / 导出（R10 / A9：无新建、无导入、无编辑、无删除） -->
      <template v-else>
        <el-button :icon="Refresh" :loading="header.loading" @click="activeDynamicPane?.reload()">刷新</el-button>
        <el-button v-if="header.canExport" :icon="Download" :loading="header.exporting" @click="activeDynamicPane?.exportNow()">导出</el-button>
      </template>
    </template>

    <!-- Tabs 拉取失败：**只降级附加功能**，宿主台账照常可用（A12） -->
    <el-alert
      v-if="tabsError"
      class="mb-12"
      type="warning"
      :closable="false"
      show-icon
      :title="`动态台账加载失败：${tabsError}`"
    >
      <template #default>
        <div class="degrade-body">
          <span>本页的宿主台账不受影响；挂在这张页面上的动态台账暂时看不到。</span>
          <el-button size="small" type="primary" plain :loading="tabsLoading" @click="loadTabs">重试</el-button>
        </div>
      </template>
    </el-alert>

    <!--
      在等 `/tabs` 的这一小会儿先不出内容：**不是**为了好看，而是为了让"空态 / 有 Tab"
      这个结构决定只做一次 —— 否则面板会先挂到文档根、再被挪进 `el-tabs`，白跑一遍
      meta + 列表请求，用户还会看到表格闪一下。
    -->
    <el-skeleton v-if="!tabsReady" :rows="6" animated />

    <!-- 空态：本页没有任何动态台账 → **不渲染 el-tabs**，直接就是改造前的台账页（A7） -->
    <LedgerBuiltinPane v-else-if="!dynamicTabs.length" ref="builtinPane" :code="code" />

    <!--
      `el-tabs` **不设** `closable` / `editable`（D1：Tab 不可关闭，全部由后端配置决定）。
      每个 pane 都 `lazy`：动态 Tab 首次切到才挂载 → 不会一进页面就打出 N 个查询（§8.2）。
    -->
    <el-tabs v-else v-model="activeTab" class="main-tabs" @tab-change="onTabChange">
      <el-tab-pane :label="builtinLabel" :name="code" lazy>
        <LedgerBuiltinPane ref="builtinPane" :code="code" />
      </el-tab-pane>
      <el-tab-pane v-for="t in dynamicTabs" :key="t.code" :label="t.name" :name="t.code" lazy>
        <DynamicLedgerTable :ref="dynRefOf(t.code)" :base-path="basePath" :tab="t" :can-export="hostCanExport" />
      </el-tab-pane>
    </el-tabs>
  </PageContainer>
</template>

<script setup lang="ts">
import { Download, Plus, Refresh, Upload } from '@element-plus/icons-vue'
import { computed, onMounted, ref, shallowReactive, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { fetchLedgerTabs, type LedgerTabDynamic, type LedgerTabsPayload } from '@/api/ledgerTabs'
import PageContainer from '@/components/common/PageContainer.vue'
import DynamicLedgerTable from '@/views/ledger/components/DynamicLedgerTable.vue'
import LedgerBuiltinPane from '@/views/ledger/components/LedgerBuiltinPane.vue'
import { BLANK_HEADER, type LedgerPaneApi, type PaneHeader } from '@/views/ledger/components/paneHeader'

const props = defineProps<{ code: string }>()
/**
 * 台账平台化的核心不变量（docs/23a §5）：页面渲染的**一切**都来自后端
 * （`GET /ledger/meta/{code}` 给内置台账、`GET {base}/tabs` 给动态 Tab 与列定义），
 * 前端不认识任何一张具体台账。
 */

const route = useRoute()
const router = useRouter()

/* ====================================================================== Tab 列表 */
const tabs = ref<LedgerTabsPayload | null>(null)
const tabsLoading = ref(false)
const tabsError = ref('')
/** `/tabs` 是否已结束（成功或失败）—— 决定渲染"空态"还是"Tab 栏" */
const tabsReady = ref(false)

/**
 * 本页挂的动态台账（**必须过滤掉 `items[0]` 的宿主项**）。
 *
 * `/tabs` 的 `items[0]` **恒为宿主台账自身**（`kind="builtin"`）。直接拿 `items.length`
 * 判空态会让每张台账页都多出一个孤立的宿主 Tab（§8.2 特别标注过这一点）。
 */
const dynamicTabs = computed<LedgerTabDynamic[]>(() =>
  (tabs.value?.items || []).filter((i): i is LedgerTabDynamic => i.kind === 'dynamic'),
)
const builtinLabel = computed(() => tabs.value?.host.title || '台账')
const hostCanExport = computed(() => !!tabs.value?.host.can_export)

/**
 * 接口前缀（如 `/ledger/delivery`）。
 *
 * 优先用 `/tabs` 回显的 `host.base_path`（后端权威）；还没拿到时**用当前路由路径**兜底 ——
 * 台账页的路由 `path` 与 `spec.base_path` 是一一对应的（`test_page_route_paths_exist_in_frontend_router`
 * 守着），而前端**绝不**拿 `code` 去拼台账名（`ledger_delivery` ≠ `delivery`）。
 */
const basePath = computed(() => (tabs.value?.host.base_path || route.path || '').replace(/\/+$/, ''))

async function loadTabs() {
  tabsLoading.value = true
  tabsError.value = ''
  try {
    const res = await fetchLedgerTabs(basePath.value)
    tabs.value = res
    // 后端回显的路径与前端算的不一致 → 说明路由与 spec 脱节了，直接用后端的（不弹错，不拦用户）
    if (res.host?.base_path && basePath.value !== res.host.base_path.replace(/\/+$/, '')) {
      console.warn('[ledger] base_path 与路由不一致，已改用后端回显：', res.host.base_path)
    }
  } catch (e) {
    tabsError.value = errText(e)
  } finally {
    tabsLoading.value = false
    tabsReady.value = true // 失败也放行：宿主台账必须可用（A12）
  }
}

/* ====================================================================== Tab 状态 + URL 同步 */
/** 宿主 Tab 的 name 恒为 spec code（= `props.code`），动态 Tab 的 name 是 `dl_xxx` */
const activeTab = ref(props.code)

const activeDynamic = computed(() => dynamicTabs.value.find((t) => t.code === activeTab.value) || null)
const activeKind = computed<'builtin' | 'dynamic'>(() => (activeDynamic.value ? 'dynamic' : 'builtin'))

/**
 * `?tab=<code>` 是唯一事实来源：可分享、可刷新、后退可恢复。
 *
 * 非法 / 无权的 code **回落到宿主 Tab**（不 404 整页）：用户可能是从旧链接进来，
 * 或者刚被收回了某张台账的页面权限 —— 让他看到宿主台账，比给一个白屏友好得多。
 */
function syncFromRoute() {
  const wanted = String(route.query.tab || '')
  activeTab.value = dynamicTabs.value.some((t) => t.code === wanted) ? wanted : props.code
}

function onTabChange(name: string | number) {
  const code = String(name)
  const query = { ...route.query }
  if (code === props.code) delete query.tab
  else query.tab = code
  if (String(query.tab ?? '') === String(route.query.tab ?? '')) return
  // `replace`：切 Tab 不该在浏览器历史里堆一串记录（后退要能直接离开本页）
  router.replace({ path: route.path, query })
}

watch([() => route.query.tab, dynamicTabs], syncFromRoute, { immediate: true })

/* ====================================================================== 页头（由当前 Tab 的面板上提） */
/** 内置面板实例（字符串 ref：v-if 两个分支只有一个存在，切分支时先卸载再挂载） */
const builtinPane = ref<LedgerPaneApi | null>(null)

/**
 * 动态面板实例，按 code 收集。
 *
 * ⚠️ 用**稳定的 setter**（`dynRefOf` 里缓存），不要在模板里写内联箭头函数：
 * 内联函数每次渲染都是新引用 → Vue 每次 patch 都会 `旧ref(null)` + `新ref(el)`，
 * 而这里一改就是响应式写 → 触发重渲染 → 又生成新引用……**死循环**。
 */
const dynPanes = shallowReactive<Record<string, LedgerPaneApi>>({})
const dynSetters = new Map<string, (el: unknown) => void>()

function dynRefOf(code: string): (el: unknown) => void {
  let fn = dynSetters.get(code)
  if (!fn) {
    fn = (el: unknown) => {
      if (el) dynPanes[code] = el as LedgerPaneApi
      else delete dynPanes[code]
    }
    dynSetters.set(code, fn)
  }
  return fn
}

const activeDynamicPane = computed(() => dynPanes[activeTab.value] || null)

/**
 * 页头数据：当前 Tab 的面板没挂载时用 `BLANK_HEADER` 兜底（**一律无权限**）。
 * 动态 Tab 的面板还没起来时，标题先用配置里的中文名（避免页头突然空一帧）。
 */
const header = computed<PaneHeader>(() => {
  if (activeKind.value === 'builtin') return builtinPane.value?.state ?? BLANK_HEADER
  const pane = activeDynamicPane.value
  if (pane?.state) return pane.state
  const t = activeDynamic.value
  return { ...BLANK_HEADER, title: t?.name || '台账', canExport: hostCanExport.value }
})

/* ====================================================================== 生命周期 */
function errText(e: unknown): string {
  const resp = (e as { response?: { data?: { message?: string; detail?: { message?: string } } } })?.response
  return resp?.data?.message || resp?.data?.detail?.message || (e as Error)?.message || '未知错误'
}

// code 变化（同一路由被不同台账复用）时整体重载：不 watch 会一直显示上一张台账的 Tab 与数据
watch(
  () => props.code,
  () => {
    tabs.value = null
    tabsReady.value = false
    activeTab.value = props.code
    loadTabs()
  },
)

onMounted(loadTabs)
</script>

<style scoped>
.degrade-body {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.main-tabs :deep(.el-tabs__header) {
  margin-bottom: 12px;
}
</style>
