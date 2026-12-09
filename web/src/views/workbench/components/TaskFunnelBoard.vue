<template>
  <div class="card funnel-card">
    <div class="card-head">
      <h3 class="card-title">
        任务状态漏斗
        <el-tooltip placement="top" :show-after="200">
          <template #content>
            按运维任务 7 态统计当前手上所有单的分布（含已关闭）。<br />
            数字越大说明卡在这一环的单越多。
          </template>
          <el-icon class="help"><QuestionFilled /></el-icon>
        </el-tooltip>
      </h3>
      <div class="head-extra">
        <span class="text-3 text-12">共 {{ total }} 单</span>
        <el-link type="primary" :underline="false" @click="$router.push('/task/list')">任务列表 →</el-link>
      </div>
    </div>

    <div v-if="!stages.length" class="empty-wrap"><EmptyState description="暂无任务数据" /></div>

    <template v-else>
      <!-- 内容区撑满：与右侧「专项进展」等高时，处理时长贴底，卡片不会被撑出空白 -->
      <div class="funnel-body">
        <!-- 漏斗条：宽度按各阶段计数占比，点击直达该状态的列表 -->
        <div class="funnel">
          <el-tooltip v-for="s in stages" :key="s.key" placement="top" :show-after="150">
            <template #content>
              <div class="tip-title">{{ s.label }} · {{ s.count }} 单（{{ pct(s.count) }}%）</div>
              <div class="tip-help">{{ s.help }}</div>
            </template>
            <div class="stage" :style="{ flexGrow: Math.max(s.count, 0.35), background: colorOf(s.key) }" @click="goStatus(s.key)">
              <span class="stage-count">{{ s.count }}</span>
              <span class="stage-label">{{ s.label }}</span>
            </div>
          </el-tooltip>
        </div>

        <!-- 进度分布：未闭环任务处在哪一档 -->
        <div class="sub-head">
          <span class="sub-title">未闭环任务进度分布</span>
          <span class="text-3 text-12">{{ activeTotal }} 单未闭环</span>
        </div>
        <div class="buckets">
          <div v-for="b in buckets" :key="b.key" class="bucket-row">
            <span class="b-label">{{ b.label }}</span>
            <div class="b-track">
              <div class="b-fill" :style="{ width: barWidth(b.count), background: bucketColor(b.key) }" />
            </div>
            <span class="b-num">{{ b.count }}</span>
          </div>
        </div>

        <!-- 处理时长（贴底） -->
        <div class="handle">
          <template v-if="handleSample > 0">
            <span class="h-num">{{ handleText }}</span>
            <span class="text-3 text-12">近 30 天关闭单平均处理时长（{{ handleSample }} 单样本）</span>
          </template>
          <span v-else class="text-3 text-12">近 30 天还没有关闭的单，暂无平均处理时长</span>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { QuestionFilled } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useRouter } from 'vue-router'

import EmptyState from '@/components/common/EmptyState.vue'

/**
 * 工作台看板①：**任务状态漏斗 + 进度分布**（第二轮重设计新增）。
 *
 * 数据全部来自后端 `GET /home/board` 的 `funnel` 块，**本组件不做任何业务判定**：
 * - `stages`：后端按 7 态顺序给好的阶段与计数；
 * - `active_percent`：后端按 `compute_progress()` 的口径分桶；
 * - `avg_handle_hours` / `handle_sample`：样本为 0 时后端给 null，这里显示人话。
 *
 * 颜色沿用 `TaskStatusTag` 的「冷→热→收」色阶（与任务列表保持一致，不另造一套）。
 */
const props = defineProps<{
  stages: { key: string; label: string; help?: string; count: number }[]
  buckets: { key: string; label: string; count: number }[]
  avgHandleHours: number | null
  handleSample: number
}>()

const router = useRouter()

const STAGE_COLORS: Record<string, string> = {
  pending_receive: '#F97316',
  received: '#F59E0B',
  assigned: '#0EA5E9',
  processing: '#2F6BFF',
  resolved: '#8B5CF6',
  closed: '#16A34A',
}
const BUCKET_COLORS: Record<string, string> = {
  '0-19': '#F97316',
  '20-49': '#0EA5E9',
  '50-89': '#2F6BFF',
  '90-99': '#8B5CF6',
}

const total = computed(() => props.stages.reduce((a, b) => a + (b.count || 0), 0))
const activeTotal = computed(() => props.buckets.reduce((a, b) => a + (b.count || 0), 0))
const maxBucket = computed(() => Math.max(1, ...props.buckets.map((b) => b.count || 0)))

const handleText = computed(() => {
  const h = props.avgHandleHours
  if (h === null || h === undefined) return '-'
  if (h < 1) return `${Math.round(h * 60)} 分钟`
  if (h < 48) return `${h.toFixed(1)} 小时`
  return `${(h / 24).toFixed(1)} 天`
})

function pct(n: number) {
  if (!total.value) return 0
  return Math.round((n / total.value) * 100)
}
function colorOf(key: string) {
  return STAGE_COLORS[key] || '#9CA3AF'
}
function bucketColor(key: string) {
  return BUCKET_COLORS[key] || '#9CA3AF'
}
function barWidth(n: number) {
  return `${Math.max(0, Math.round((n / maxBucket.value) * 100))}%`
}

/** 点阶段条 → 任务列表按状态筛选（状态码与后端一致，列表页已支持逗号分隔） */
function goStatus(key: string) {
  router.push({ path: '/task/list', query: { status: key } })
}
</script>

<style scoped lang="scss">
/* 撑满父级网格单元格：父组件是 scoped 样式，管不到本组件根节点（AGENTS.md F2 等高）。 */
.funnel-card { display: flex; flex-direction: column; height: 100%; }
.help { color: var(--dsj-text-3); cursor: help; font-size: 13px; }
.empty-wrap { flex: 1; display: flex; align-items: center; justify-content: center; }
/* 内容区撑满余高；处理时长用 margin-top:auto 贴底，与右卡底部对齐 */
.funnel-body { flex: 1 1 auto; display: flex; flex-direction: column; }

.funnel { display: flex; gap: 4px; height: 76px; margin: 4px 0 16px; flex: 0 0 auto; }
.stage {
  position: relative;
  flex-basis: 0;
  min-width: 44px;
  border-radius: var(--dsj-radius-sm);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  color: #fff;
  cursor: pointer;
  transition: filter 0.15s;
  overflow: hidden;
  &:hover { filter: brightness(1.08); }
}
.stage-count { font-size: 20px; font-weight: 700; line-height: 22px; }
.stage-label { font-size: 11px; opacity: 0.92; white-space: nowrap; }
.tip-title { font-weight: 600; }
.tip-help { font-size: 12px; opacity: 0.85; margin-top: 2px; }

.sub-head {
  display: flex; align-items: baseline; justify-content: space-between;
  margin-bottom: 8px; padding-top: 4px; border-top: 1px solid var(--dsj-border-soft);
}
.sub-title { font-size: 13px; font-weight: 600; color: var(--dsj-text-1); }

.buckets { display: flex; flex-direction: column; gap: 8px; }
.bucket-row { display: flex; align-items: center; gap: 10px; }
.b-label { width: 108px; font-size: 12px; color: var(--dsj-text-2); white-space: nowrap; }
.b-track { flex: 1; height: 8px; background: var(--dsj-border-soft); border-radius: 4px; overflow: hidden; }
.b-fill { height: 100%; border-radius: 4px; transition: width 0.3s; }
.b-num { width: 28px; text-align: right; font-size: 12px; font-weight: 600; font-variant-numeric: tabular-nums; }

.handle { display: flex; align-items: baseline; gap: 8px; margin-top: auto; padding-top: 14px; }
.h-num { font-size: 18px; font-weight: 700; color: var(--dsj-primary); }
</style>
