<!--
  系统日志（docs/25 合并页）。

  **为什么合并**：排查一个问题时要在三处之间来回跳——AI 调用失败看「AI 调用日志」、
  谁改了什么看「审计日志」、为什么 500 看「运行日志」。原来它们分散在
  「AI 配置」页底部、独立「审计日志」页、独立「系统日志」页三处，
  用户要先知道"该去哪个菜单"才能查。现在一个页面三个 tab。

  **tab 与权限一一对应**（双闸门：看不到的 tab 不渲染，且接口本身也各自鉴权）：
  - 运行日志 → `menu:sys.log` + `log:view`
  - 审计日志 → `menu:sys.audit` + `audit:view`
  - AI 调用 → `menu:sys.ai` + `ai:view`
  只有第一个 tab 是**必到**的（`sys.log` 是页面码）；另外两个按权限出现。
  一个都没有的用户进不来这个页面（路由守卫用 `sys.log` 挡）。

  **懒加载**：tab 首次切到才挂载（`v-if` + `loaded` 标志），
  避免一进页面就打三个列表接口。
-->
<template>
  <PageContainer title="系统日志" sub="排查用：谁改了什么（审计）、AI 为什么失败（调用日志）、接口为什么报错（运行日志 / 三方接口日志）">
    <div class="card tab-card">
      <el-tabs v-model="active" class="log-tabs">
        <el-tab-pane v-if="canSysLog" name="syslog" :label="`运行日志`">
          <SysLogPanel v-if="loaded.syslog" />
        </el-tab-pane>
        <el-tab-pane v-if="canAudit" name="audit" :label="`审计日志`">
          <AuditLogPanel v-if="loaded.audit" />
        </el-tab-pane>
        <el-tab-pane v-if="canAi" name="ai" :label="`AI 调用日志`">
          <AiCallLogPanel v-if="loaded.ai" />
        </el-tab-pane>
        <!-- 三方任务系统（docs/34）：每次调用 TMS 接口的记录（`task_tms_api_log`） -->
        <el-tab-pane v-if="canTmsApi" name="tms" :label="`三方接口日志`">
          <TmsApiLogPanel v-if="loaded.tms" />
        </el-tab-pane>
      </el-tabs>
    </div>
  </PageContainer>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import AiCallLogPanel from '@/components/system/AiCallLogPanel.vue'
import TmsApiLogPanel from '@/components/system/TmsApiLogPanel.vue'
import AuditLogPanel from '@/components/system/AuditLogPanel.vue'
import SysLogPanel from '@/components/system/SysLogPanel.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import { useAuthStore } from '@/stores/auth'

type TabKey = 'syslog' | 'audit' | 'ai' | 'tms'

const auth = useAuthStore()
const route = useRoute()

const canSysLog = computed(() => auth.hasPage('sys.log') && auth.has('log:view'))
const canAudit = computed(() => auth.hasPage('sys.audit') && auth.has('audit:view'))
const canAi = computed(() => auth.hasPage('sys.ai') && auth.has('ai:view'))
// 三方接口日志：log:view（系统日志同码，默认仅 admin）或 tms:config（三方对接配置）均可看
const canTmsApi = computed(() => auth.has('log:view') || auth.has('tms:config'))

const active = ref<TabKey>('syslog')
const loaded = reactive<Record<TabKey, boolean>>({ syslog: false, audit: false, ai: false, tms: false })

/** 当前可见的 tab（按固定顺序：排查高频的运行日志在前） */
const availableTabs = computed<TabKey[]>(() => {
  const list: TabKey[] = []
  if (canSysLog.value) list.push('syslog')
  if (canAudit.value) list.push('audit')
  if (canAi.value) list.push('ai')
  if (canTmsApi.value) list.push('tms')
  return list
})

function ensureActive() {
  // `?tab=audit`（老书签重定向过来）优先，但**没有该 tab 权限时不许生效**，
  // 否则前端会显示一个空 tab、请求全部 403。
  const wanted = route.query.tab as TabKey | undefined
  if (wanted && availableTabs.value.includes(wanted)) {
    active.value = wanted
  } else if (!availableTabs.value.includes(active.value)) {
    active.value = availableTabs.value[0] || 'syslog'
  }
  if (availableTabs.value.includes(active.value)) loaded[active.value] = true
}

watch(active, (v) => { loaded[v] = true })

onMounted(ensureActive)
</script>

<style scoped lang="scss">
.tab-card { padding: 4px 16px 16px; }
.log-tabs :deep(.el-tabs__header) { margin-bottom: 12px; }
.log-tabs :deep(.el-tabs__item) { font-size: 14px; }
</style>
