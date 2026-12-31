<template>
  <div class="settings-page">
    <PageContainer title="系统设置" sub="通知配置 / AI 配置 / 系统偏好 / 数据备份 / 工作任务 全局配置集中在这里">

      <!-- ============ Tags（用户说的"用多个 Tags 装下这几个页面"） ============ -->
      <div class="tag-bar" role="tablist">
        <div
          v-for="t in visibleTabs"
          :key="t.name"
          class="tag-item"
          :class="{ active: t.name === current }"
          role="tab"
          :aria-selected="t.name === current"
          @click="switchTab(t.name)"
        >
          <el-icon class="tag-icon"><component :is="t.icon" /></el-icon>
          <span class="tag-label">{{ t.label }}</span>
          <span v-if="t.name === 'ai'" class="tag-badge" :class="{ on: aiEnabled }">
            {{ aiEnabled ? '已启用' : '未启用' }}
          </span>
        </div>
      </div>

      <!-- 无权限的 Tag 也要说清楚，不能"点不动也没解释" -->
      <el-alert
        v-if="hiddenTabs.length"
        class="mt-8"
        type="info"
        :closable="false"
        show-icon
        :title="`当前账号看不到：${hiddenTabs.map((t) => t.label).join('、')}`"
        description="需要对应权限才能查看/修改。请联系管理员在「系统管理 → 权限配置」中授权。"
      />

      <!-- ============ 内容区：子页面以 embedded 模式渲染（不重复渲染页头） ============ -->
      <div v-if="canOpen" class="settings-body">
        <component :is="activeComp" v-if="activeComp" :key="current" embedded />
      </div>
      <el-empty v-else class="mt-8" description="没有可查看的系统设置项（缺少权限）" />
    </PageContainer>
  </div>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { Connection, FolderOpened, MagicStick, Message, Setting } from '@element-plus/icons-vue'
import { computed, defineAsyncComponent, ref, watch, type Component } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import PageContainer from '@/components/common/PageContainer.vue'
import { safeGet } from '@/api/http'
import { useAuthStore } from '@/stores/auth'

/**
 * 系统设置（第 17 轮菜单重组）。
 *
 * 原来的「通知配置」「AI 配置」「系统偏好」是三个独立菜单项，全挤在侧栏的系统管理下；
 * 现在合并成**一个菜单 + 页内多个 Tag**，三块的页面组件原样复用（只是以 `embedded` 模式渲染，
 * 不再各自渲染自己的页头与标题）。
 *
 * 权限口径（关键）：
 * - 能不能**进这个页面** = 页面码 `menu:sys.settings`（由路由守卫与后端 `require_page` 把关）；
 * - 每个 Tag 里**能不能看/改** = 各自的原有操作码（`notify:config` / `ai:view` + `system:config` /
 *   `system:config`）。所以「能进系统设置但只能改偏好」仍然配得出来 ——
 *   **Tag 按权限过滤显示**，而不是一律显示然后点进去 403。
 * - 三个 Tab 页（`sys.notify` / `sys.ai` / `sys.pref`）在后端是 `TabHiddenPageDef`（无页面码，
 *   跟随本页面），前端因此**不**把它们的 page_key 塞进 NO_CODE_PAGES；这里也不做页面级判定，
 *   只判操作码（`auth.has`）。
 */
interface SettingsTab {
  /** 与路由 query `?tab=` 一致；旧路由 /system/notify → tab=notify 等靠它落位 */
  name: 'notify' | 'ai' | 'pref' | 'backup' | 'tms'
  label: string
  icon: Component
  /** 任一权限码满足即可见（空数组 = 人人可见；本页目前没有这种 Tag） */
  codes: string[]
  comp: Component
}

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const TABS: SettingsTab[] = [
  {
    name: 'notify',
    label: '通知配置',
    icon: Message,
    codes: ['notify:config', 'system:config'],
    comp: defineAsyncComponent(() => import('@/views/system/NotifyView.vue')),
  },
  {
    name: 'ai',
    label: 'AI 配置',
    icon: MagicStick,
    // ⚠️ 只写**真实存在的权限码**：`ai:config` 仅存在于后端 `ALIASES`（兼容老配置），
    //    不在 `ACTIONS`/`PERMISSION_CODE_SET` 里，写进来永远是 false（会白给一个不可见的 Tab）。
    //    改 AI 配置的权限码实际是 `system:config`（见 `permission_def.ACTIONS` 的 `sys.ai.write`）。
    codes: ['ai:view', 'system:config'],
    comp: defineAsyncComponent(() => import('@/views/system/AiView.vue')),
  },
  {
    name: 'pref',
    label: '系统偏好',
    icon: Setting,
    codes: ['system:config'],
    comp: defineAsyncComponent(() => import('@/views/system/PreferenceView.vue')),
  },
  {
    // 数据备份（docs/29）：整库快照，**默认只给 admin**（五个 backup:* 码都在 SYS_ONLY_CODES）
    name: 'backup',
    label: '数据备份',
    icon: FolderOpened,
    codes: ['backup:view'],
    comp: defineAsyncComponent(() => import('@/views/system/BackupView.vue')),
  },
  {
    // 工作任务对接三方 TMS（docs/34）：配置/用户映射/同步日志，权限码 `tms:config`（默认仅 admin）
    name: 'tms',
    label: '工作任务',
    icon: Connection,
    codes: ['tms:config'],
    comp: defineAsyncComponent(() => import('@/views/system/TmsView.vue')),
  },
]

/**
 * AI 是否启用只用于 Tags 上的小角标，**故意不额外请求接口**：
 * `AiView` 自己会加载配置；这里从一个轻量请求拿，失败就静默不显示角标（不影响页面可用性）。
 */
const aiEnabled = ref(false)

const visibleTabs = computed(() => TABS.filter((t) => canSee(t)))
const hiddenTabs = computed(() => TABS.filter((t) => !canSee(t)))
const canOpen = computed(() => visibleTabs.value.length > 0)

function canSee(t: SettingsTab): boolean {
  // 管理员 `has()` 恒真；非管理员按权限码判（Tag 级，不做页面码判定）
  return t.codes.length === 0 || auth.isAdmin || t.codes.some((c) => auth.has(c))
}

const current = ref<SettingsTab['name']>('notify')
const activeComp = computed(() => visibleTabs.value.find((t) => t.name === current.value)?.comp ?? null)

/** URL 里的 `?tab=` 是唯一事实来源（可分享、可刷新、可从旧路径重定向进来） */
function tabFromRoute(): SettingsTab['name'] | null {
  const raw = String(route.query.tab ?? '')
  return (['notify', 'ai', 'pref', 'backup', 'tms'] as const).find((t) => t === raw) ?? null
}

/**
 * 选默认 Tag：优先 URL 指定 → 否则第一个**可见**的。
 * ⚠️ 必须按"可见"里选：管理员停在 `tab=pref` 后改成普通账号，若默认值是固定的 notify
 * 而该账号没有 notify 权限，会出现"标签没选中、内容区空白"。
 */
function pickTab(): SettingsTab['name'] {
  const wanted = tabFromRoute()
  if (wanted && visibleTabs.value.some((t) => t.name === wanted)) return wanted
  return visibleTabs.value[0]?.name ?? 'notify'
}

function switchTab(name: SettingsTab['name']) {
  if (name === current.value) return
  // `replace` 而不是 `push`：切 Tag 不该在浏览器历史里堆一串记录（后退要能直接离开本页）
  router.replace({ path: route.path, query: { ...route.query, tab: name } })
}

watch(
  () => [route.query.tab, visibleTabs.value.length] as const,
  () => {
    current.value = pickTab()
  },
  { immediate: true },
)

watch(visibleTabs, (list) => {
  if (!list.length) ElMessage.warning('当前账号没有任何系统设置项的权限')
})

/** 仅用于 Tags 角标：取 AI 配置的 enabled 字段；失败静默（不影响进入页面） */
async function loadAiBadge() {
  if (!canSee(TABS[1])) return
  const cfg = await safeGet<{ enabled?: boolean }>('/system/ai-config', undefined, {})
  aiEnabled.value = !!cfg?.enabled
}
loadAiBadge()
</script>

<style scoped>
.settings-page { display: flex; flex-direction: column; }

/* ---- Tags 栏：仿 Element Plus 的「标签页」但做成胶囊 Tag，更紧凑 ---- */
.tag-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 10px 12px;
  margin-bottom: 12px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
}
.tag-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  font-size: 14px;
  color: var(--el-text-color-regular);
  cursor: pointer;
  background: var(--el-fill-color-blank);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 999px;
  transition: all 0.15s;
  user-select: none;
}
.tag-item:hover { color: var(--el-color-primary); border-color: var(--el-color-primary-light-7); }
.tag-item.active {
  color: var(--el-color-white);
  background: var(--el-color-primary);
  border-color: var(--el-color-primary);
  box-shadow: 0 2px 6px rgb(0 0 0 / 8%);
}
.tag-icon { font-size: 15px; }
.tag-label { font-weight: 500; }
.tag-badge {
  padding: 0 6px;
  font-size: 11px;
  line-height: 16px;
  color: var(--el-text-color-secondary);
  background: var(--el-fill-color);
  border-radius: 8px;
}
.tag-badge.on { color: var(--el-color-success); background: var(--el-color-success-light-9); }
.tag-item.active .tag-badge { color: var(--el-color-white); background: rgb(255 255 255 / 25%); }

.settings-body { min-height: 200px; }
.mt-8 { margin-top: 8px; }
</style>
