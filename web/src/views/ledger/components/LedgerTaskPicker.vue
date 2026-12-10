<template>
  <!--
    任务挂接选择器（仅在 `meta.taskLink` 非空时渲染，见 LedgerPage）。

    交互约定（docs/23 §5.4 + spec.task_link.limit）：
    - **多选 + 远程搜索**：候选池来自 `GET {base}/task-options`（后端已按"分类 + 类型 + 可见性"过滤过，
      前端不再二次过滤 —— 否则会出现"后端能挂、界面看不到"的错位）；
    - 选够 `limit` 个后**禁用下拉**并提示「最多挂 N 个任务」（**先算后写**，超限后端整请求 422）；
    - 已挂上的任务**回显在标签里、且不允许重复选**（重复的会被后端放进 `skipped`，用户会以为没生效）。
  -->
  <div class="task-picker">
    <el-select
      :model-value="modelValue"
      multiple
      filterable
      remote
      :remote-method="search"
      :loading="loading"
      :disabled="disabled || reachedLimit"
      :placeholder="reachedLimit ? `最多挂 ${limit} 个任务` : placeholder"
      style="width: 100%"
      reserve-keyword
      collapse-tags
      collapse-tags-tooltip
      @update:model-value="(v: number[]) => onChange(v)"
      @visible-change="(open: boolean) => open && !options.length && search('')"
    >
      <el-option
        v-for="t in options"
        :key="t.id"
        :label="`${t.task_no || ''} ${t.title || ''}`.trim()"
        :value="t.id"
        :disabled="presetIds.includes(t.id)"
      >
        <div class="opt-row">
          <span class="opt-main">
            <span class="mono task-no">{{ t.task_no || `#${t.id}` }}</span>
            <span class="task-title ellipsis">{{ t.title || '（无标题）' }}</span>
          </span>
          <span class="opt-help"><TaskStatusTag v-if="t.status" :value="t.status" /></span>
        </div>
      </el-option>
      <template #empty>
        <div class="picker-empty">
          <div>{{ keyword ? '没有匹配的任务' : '可挂接的任务池为空' }}</div>
          <div class="text-3 text-12">
            只列出分类为「{{ categoryName }}」{{ taskTypeLabel }}且你有权限查看的任务
          </div>
        </div>
      </template>
    </el-select>

    <!-- 限额与分类提示：F1 术语自解释（「数据下发」是什么、最多几个） -->
    <div class="form-hint picker-hint">
      已选 {{ modelValue.length }} / {{ limit }} 个 ·
      {{ reachedLimit ? `已到上限，最多选 ${limit} 个（要去掉一个才能再加）` : `最多选 ${limit} 个` }}
      · 只允许挂接分类为「{{ categoryName }}」{{ taskTypeLabel }}的任务
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'

import { taskOptions, type LedgerTaskLinkMeta, type LedgerTaskOption } from '@/api/ledger'
import TaskStatusTag from '@/components/common/TaskStatusTag.vue'

/**
 * 台账 ↔ 任务 挂接选择器（`meta.taskLink` 驱动）。
 *
 * 父组件用法（受控）：
 *   <LedgerTaskPicker v-model="pickedTaskIds" :meta="meta" />
 */
const props = withDefaults(
  defineProps<{
    modelValue: number[]
    /** 台账完整 meta（取 base_path + taskLink） */
    meta: { base_path: string; taskLink: LedgerTaskLinkMeta | null } | null
    /** 已挂接（编辑态回显）的任务 id：这些在候选里禁用，避免重复选 */
    presetIds?: number[]
    disabled?: boolean
    placeholder?: string
    /**
     * 本次选择的有效上限（默认取 `taskLink.limit`）。
     *
     * 批量挂接（`bulk-link`）的语义是"把多条台账挂到**同一个**任务"，所以那里传 `1`：
     * 实际生效上限 = `min(taskLink.limit, max)`，界面提示的也是这个数字（不能骗用户）。
     */
    max?: number | null
  }>(),
  { presetIds: () => [], disabled: false, placeholder: '搜索并选择任务（可多选）', max: null },
)

const emit = defineEmits<{ 'update:modelValue': [number[]] }>()

const loading = ref(false)
const options = ref<LedgerTaskOption[]>([])
const keyword = ref('')

/** 有效上限：台账配置的 limit 与本次选择场景的 max 取小 */
const limit = computed(() => {
  const linkLimit = Number(props.meta?.taskLink?.limit || 0)
  const scopeLimit = props.max === null || props.max === undefined ? 0 : Number(props.max)
  const caps = [linkLimit, scopeLimit].filter((n) => n > 0)
  return caps.length ? Math.min(...caps) : 0
})
/** 达到上限：**禁用下拉**（而不是让用户选了再被后端 422 打回） */
const reachedLimit = computed(() => limit.value > 0 && props.modelValue.length >= limit.value)
const categoryName = computed(
  () => props.meta?.taskLink?.categoryName || props.meta?.taskLink?.categoryCode || '指定分类',
)
const taskTypeLabel = computed(() => (props.meta?.taskLink?.taskType === 'ops' ? '运维' : ''))

let seq = 0
async function search(kw: string) {
  if (!props.meta) return
  keyword.value = kw || ''
  const my = ++seq
  loading.value = true
  try {
    const res = await taskOptions(props.meta, { keyword: kw || undefined, page: 1, page_size: 30 })
    if (my !== seq) return // 竞态：丢弃过期响应（远程搜索输入很快）
    options.value = res.items || []
  } catch {
    if (my === seq) options.value = []
  } finally {
    if (my === seq) loading.value = false
  }
}

function onChange(v: number[]) {
  // 超限保护：多选控件本身已禁用，这里再兜一层（粘贴/程序化改值时仍生效）
  const next = limit.value > 0 ? v.slice(0, limit.value) : v
  emit('update:modelValue', next)
}

defineExpose({ search })
</script>

<style scoped>
.task-picker {
  width: 100%;
}
.picker-hint {
  line-height: 18px;
}
.opt-main {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1;
}
.task-no {
  color: var(--dsj-text-3);
  font-size: 12px;
  flex-shrink: 0;
}
.task-title {
  max-width: 300px;
}
.picker-empty {
  padding: 8px 0;
  text-align: center;
  line-height: 20px;
}
</style>
