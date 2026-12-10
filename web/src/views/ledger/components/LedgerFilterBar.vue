<template>
  <!--
    台账筛选条：**完全由 meta.fields[].filterable 生成**，前端不认识任何具体台账。

    控件映射（与 docs/23a §13.4 + `service_base.build_where()` 的参数口径一一对应）：
      时间列  → 日期区间 → `{key}_from` / `{key}_to`（闭区间，按业务自然日）
      整数列  → 数字区间 → `{key}_min` / `{key}_max`
      choice → 下拉（.opt-row/.opt-help 双列，显示中文 + 说明）
      bool   → 下拉（是/否）
      str    → 输入框（**等值匹配**，说明里写清楚，模糊请用关键词）
    `text` 列**不做筛选**（对长文本精确匹配没有意义，走 keyword）—— 与后端 `collect_filters()` 同口径。
  -->
  <div class="toolbar filter-bar">
    <template v-for="f in controls" :key="f.key">
      <!-- 时间区间 -->
      <div v-if="isTimeKind(f.kind)" class="range">
        <span class="range-label">{{ f.label }}</span>
        <el-date-picker
          :model-value="rangeOf(f.key).from || ''"
          type="date"
          value-format="YYYY-MM-DD"
          :placeholder="f.kind === 'datetime' ? '起始日期' : '起始'"
          clearable
          class="range-input"
          @update:model-value="(v: string | null) => setRange(f.key, 'from', v)"
        />
        <span class="range-sep">至</span>
        <el-date-picker
          :model-value="rangeOf(f.key).to || ''"
          type="date"
          value-format="YYYY-MM-DD"
          :placeholder="f.kind === 'datetime' ? '结束日期' : '截止'"
          clearable
          class="range-input"
          @update:model-value="(v: string | null) => setRange(f.key, 'to', v)"
        />
      </div>

      <!-- 整数区间 -->
      <div v-else-if="f.kind === 'int'" class="range">
        <span class="range-label">{{ f.label }}</span>
        <el-input-number
          :model-value="numOf(f.key, 'min')"
          :min="f.min ?? undefined"
          :max="f.max ?? undefined"
          :controls="false"
          placeholder="最小"
          class="range-num"
          @update:model-value="(v: number | null | undefined) => setNum(f.key, 'min', v)"
        />
        <span class="range-sep">~</span>
        <el-input-number
          :model-value="numOf(f.key, 'max')"
          :min="f.min ?? undefined"
          :max="f.max ?? undefined"
          :controls="false"
          placeholder="最大"
          class="range-num"
          @update:model-value="(v: number | null | undefined) => setNum(f.key, 'max', v)"
        />
      </div>

      <!-- 枚举 / 布尔 -->
      <el-select
        v-else-if="f.kind === 'choice' || f.kind === 'bool'"
        :model-value="(filtersOf[f.key] as string | number | undefined) ?? undefined"
        :placeholder="f.label"
        clearable
        filterable
        :style="{ width: f.kind === 'bool' ? '110px' : '150px' }"
        @update:model-value="(v: unknown) => setValue(f.key, v)"
      >
        <el-option v-for="o in optionsOf(f)" :key="o.value" :label="o.label" :value="o.value">
          <div class="opt-row">
            <span>{{ o.label }}</span>
            <span class="opt-help">{{ o.help || '' }}</span>
          </div>
        </el-option>
      </el-select>

      <!-- 字符串（等值匹配） -->
      <el-input
        v-else
        :model-value="(filtersOf[f.key] as string | undefined) ?? ''"
        :placeholder="`${f.label}（精确匹配）`"
        clearable
        style="width: 160px"
        @update:model-value="(v: string) => setValue(f.key, v === '' ? undefined : v)"
        @keyup.enter="emitSearch"
        @clear="emitSearch"
      />
    </template>

    <el-input
      :model-value="(filtersOf.keyword as string | undefined) ?? ''"
      placeholder="关键词（模糊搜索）"
      clearable
      style="width: 200px"
      :prefix-icon="Search"
      @update:model-value="(v: string) => setValue('keyword', v === '' ? undefined : v)"
      @keyup.enter="emitSearch"
      @clear="emitSearch"
    />
    <el-button :icon="Search" @click="emitSearch">查询</el-button>
    <el-button text :icon="RefreshLeft" @click="reset">重置</el-button>

    <div class="spacer" />
    <el-tooltip v-if="!controls.length" content="该台账没有声明可筛选的字段" placement="top">
      <span class="text-3 text-12">仅关键词筛选</span>
    </el-tooltip>
    <span v-else class="text-3 text-12">共 {{ controls.length }} 个筛选字段</span>
  </div>
</template>

<script setup lang="ts">
import { RefreshLeft, Search } from '@element-plus/icons-vue'
import { computed } from 'vue'

import { isTimeKind, type LedgerChoice, type LedgerFieldMeta } from '@/api/ledger'

/**
 * 筛选条（docs/23a §5.1）。
 *
 * **受控组件**：筛选值由父页面持有并作为 `filters` 传进来（一个 `reactive` 对象），
 * 键就是后端查询参数名（`{key}` / `{key}_from` / `{key}_to` / `{key}_min` / `{key}_max` / `keyword`）。
 * 这样"界面筛选条件 → 请求参数"是**同一份**数据，不可能出现"界面清了、请求还带着旧条件"。
 *
 * ⚠️ 父组件**直接传对象本身**（`:filters="filters"`），不要传 `:filters="{...}"` 新建字面量：
 * `reactive` 对象被 props 转发时仍是同一个代理，这里就地改 key 才能让父组件看到。
 */
const props = defineProps<{
  /** 参与筛选的字段（父组件已按 `filterable` 过滤；text 列不在其中） */
  fields: LedgerFieldMeta[]
  /** 筛选值容器：键为后端参数名，就地读写 */
  filters: Record<string, unknown>
}>()

const emit = defineEmits<{ search: []; reset: [] }>()

/**
 * 就地读写筛选容器。
 *
 * 这里"改 props 的子属性"是**有意为之**：`filters` 是父页面持有的 `reactive` 对象，
 * 本组件只负责渲染控件；用 `emit('update:xxx')` 逐键回传会让 20+ 个筛选键各写一套事件。
 * 因为改的是同一个代理对象的属性（不是替换 props 本身），父组件的 `filters` 会同步变化，
 * 这也是 Vue 官方认可的"传入响应式对象、子组件就地改"的用法。
 */
const filtersOf = props.filters
const controls = computed(() => (props.fields || []).filter((f) => f.filterable && f.kind !== 'text'))

function optionsOf(f: LedgerFieldMeta): (LedgerChoice & { help?: string })[] {
  if (f.kind === 'bool') {
    return [
      { value: 'true', label: '是', help: '只看该列为「是」的记录' },
      { value: 'false', label: '否', help: '只看该列为「否」的记录' },
    ]
  }
  const hint = f.hint || ''
  return (f.choices || []).map((c) => ({ ...c, help: hint }))
}

function rangeOf(key: string): { from?: string; to?: string } {
  return {
    from: (filtersOf[`${key}_from`] as string | undefined) ?? undefined,
    to: (filtersOf[`${key}_to`] as string | undefined) ?? undefined,
  }
}

function numOf(key: string, edge: 'min' | 'max'): number | undefined {
  const v = filtersOf[`${key}_${edge}`]
  return v === undefined || v === null || v === '' ? undefined : Number(v)
}

function setValue(key: string, v: unknown) {
  filtersOf[key] = v
}

function setRange(key: string, edge: 'from' | 'to', v: string | null | undefined) {
  filtersOf[`${key}_${edge}`] = v || undefined
}

function setNum(key: string, edge: 'min' | 'max', v: number | null | undefined) {
  filtersOf[`${key}_${edge}`] = v === null || v === undefined ? undefined : v
}

function emitSearch() {
  emit('search')
}

function reset() {
  emit('reset')
}

defineExpose({ reset })
</script>

<style scoped>
.filter-bar :deep(.el-form-item) {
  margin-bottom: 0;
}
.range {
  display: flex;
  align-items: center;
  gap: 6px;
}
.range-label {
  color: var(--dsj-text-2);
  font-size: 13px;
  white-space: nowrap;
}
.range-sep {
  color: var(--dsj-text-3);
  font-size: 12px;
}
.range-input {
  width: 132px;
}
.range-num {
  width: 84px;
}
.range-num :deep(.el-input__inner) {
  text-align: left;
}
</style>
