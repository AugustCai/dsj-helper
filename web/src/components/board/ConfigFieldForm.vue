<template>
  <div class="cfg-fields">
    <template v-for="f in fields" :key="f.key">
      <!-- 开关 -->
      <el-form-item v-if="f.type === 'switch' || f.type === 'boolean'" :label="f.label">
        <el-switch :model-value="!!getValue(f)" @update:model-value="(v) => setValue(f, v)" />
        <span v-if="f.help" class="help">{{ f.help }}</span>
      </el-form-item>

      <!-- 单值下拉 -->
      <el-form-item v-else-if="f.type === 'select'" :label="f.label">
        <el-select :model-value="getValue(f)" :placeholder="placeholder(f)" clearable style="width: 100%" @update:model-value="(v) => setValue(f, v)">
          <el-option v-for="o in optionsOf(f)" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
        <div v-if="f.help" class="help">{{ f.help }}</div>
      </el-form-item>

      <!-- 多选 -->
      <el-form-item v-else-if="f.type === 'multi_select'" :label="f.label">
        <div class="chips">
          <button
            v-for="o in optionsOf(f)"
            :key="o.value"
            type="button"
            class="chip"
            :class="{ on: isPicked(f, o.value) }"
            @click="togglePicked(f, o.value)"
          >
            {{ o.label }}
          </button>
          <span v-if="!optionsOf(f).length" class="help">无可选项</span>
        </div>
        <div v-if="f.help" class="help">{{ f.help }}</div>
      </el-form-item>

      <!-- 资源多选 -->
      <el-form-item v-else-if="f.type === 'resource_multi'" :label="f.label">
        <el-select
          :model-value="getValue(f) || []"
          multiple
          filterable
          collapse-tags
          collapse-tags-tooltip
          :placeholder="placeholder(f)"
          style="width: 100%"
          @update:model-value="(v) => setValue(f, v)"
        >
          <el-option v-for="r in resources" :key="r.id" :label="r.name" :value="r.id" />
        </el-select>
        <div v-if="f.help" class="help">{{ f.help }}</div>
      </el-form-item>

      <!-- 分类 -->
      <el-form-item v-else-if="f.type === 'category'" :label="f.label">
        <el-select :model-value="getValue(f)" :placeholder="placeholder(f)" clearable filterable style="width: 100%" @update:model-value="(v) => setValue(f, v)">
          <el-option v-for="c in categories" :key="c.id" :label="c.name" :value="c.id" />
        </el-select>
      </el-form-item>

      <!-- 专项 -->
      <el-form-item v-else-if="f.type === 'project'" :label="f.label">
        <el-select :model-value="getValue(f)" :placeholder="placeholder(f)" clearable filterable style="width: 100%" @update:model-value="(v) => setValue(f, v)">
          <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
        </el-select>
      </el-form-item>

      <!-- 时间窗 -->
      <el-form-item v-else-if="f.type === 'time_window'" :label="f.label">
        <div class="time-window">
          <button
            v-for="opt in TIME_WINDOWS"
            :key="opt.days"
            type="button"
            class="chip"
            :class="{ on: currentDays(f) === opt.days }"
            @click="setValue(f, { type: 'relative', days: opt.days })"
          >
            {{ opt.label }}
          </button>
          <el-input-number
            :model-value="customDays(f)"
            :min="1"
            :max="365"
            :controls="false"
            size="small"
            class="custom-days"
            @update:model-value="(v) => setValue(f, { type: 'relative', days: v || 7 })"
          />
          <span class="help">天</span>
        </div>
      </el-form-item>

      <!-- 数字 -->
      <el-form-item v-else-if="f.type === 'number'" :label="f.label">
        <el-input-number
          :model-value="getValue(f)"
          :min="f.min"
          :max="f.max"
          :step="f.step || 1"
          style="width: 100%"
          @update:model-value="(v) => setValue(f, v)"
        />
        <div v-if="f.help" class="help">{{ f.help }}</div>
      </el-form-item>

      <!-- 文本兜底 -->
      <el-form-item v-else :label="f.label">
        <el-input :model-value="getValue(f)" @update:model-value="(v) => setValue(f, v)" />
        <div v-if="f.help" class="help">{{ f.help }}</div>
      </el-form-item>
    </template>
    <div v-if="!fields.length" class="no-config">该组件无需配置参数</div>
  </div>
</template>

<script setup lang="ts">
/**
 * 按后端 config_schema 动态渲染配置表单。
 * 支持：resource_multi / multi_select / select / time_window / number / switch / text / project / category
 * 兼容后端两种写法：字段自带 `group`（写入 config[group][subkey]）或扁平 key。
 */
import { computed } from 'vue'

import type { ConfigField, ConfigFieldOption } from '@/api/board'

const props = withDefaults(
  defineProps<{
    fields: ConfigField[]
    model: Record<string, any>
    resources?: Array<{ id: number | string; name: string }>
    projects?: Array<{ id: number | string; name: string }>
    categories?: Array<{ id: number | string; name: string }>
  }>(),
  { resources: () => [], projects: () => [], categories: () => [] },
)

const emit = defineEmits<{
  (e: 'update:model', v: Record<string, any>): void
}>()

const TIME_WINDOWS = [
  { label: '近 7 天', days: 7 },
  { label: '近 30 天', days: 30 },
  { label: '近 90 天', days: 90 },
]

function pathOf(f: ConfigField): string[] {
  if (f.group) {
    const sub = f.key.includes('.') ? f.key.split('.').slice(1).join('.') : f.key
    return [f.group, sub]
  }
  return [f.key]
}

function getValue(f: ConfigField) {
  const [a, b] = pathOf(f)
  const root = props.model || {}
  return b !== undefined ? root[a]?.[b] : root[a]
}

function setValue(f: ConfigField, v: any) {
  const next = JSON.parse(JSON.stringify(props.model || {}))
  const [a, b] = pathOf(f)
  if (b !== undefined) {
    next[a] = next[a] || {}
    next[a][b] = v
  } else {
    next[a] = v
  }
  emit('update:model', next)
}

function optionsOf(f: ConfigField): ConfigFieldOption[] {
  if (f.options?.length) return f.options
  // 常见枚举兜底（后端未给 options 时）
  if (f.key === 'update_mode' || f.key.endsWith('.update_mode')) {
    return [
      { label: 'A · 只关注更新', value: 'A' },
      { label: 'B · 持续更新', value: 'B' },
      { label: 'C · 存量更新', value: 'C' },
    ]
  }
  if (f.key === 'severity') {
    return [
      { label: 'P1', value: 'P1' },
      { label: 'P2', value: 'P2' },
      { label: 'P3', value: 'P3' },
    ]
  }
  return []
}

function isPicked(f: ConfigField, v: string | number) {
  const val = getValue(f)
  return Array.isArray(val) && val.includes(v)
}

function togglePicked(f: ConfigField, v: string | number) {
  const cur: Array<string | number> = Array.isArray(getValue(f)) ? [...getValue(f)] : []
  const i = cur.indexOf(v)
  if (i >= 0) cur.splice(i, 1)
  else cur.push(v)
  setValue(f, cur)
}

function currentDays(f: ConfigField) {
  const v = getValue(f)
  const d = v?.days
  return TIME_WINDOWS.some((t) => t.days === d) ? d : null
}

const customDays = computed(() => {
  const f = props.fields.find((x) => x.type === 'time_window')
  return f ? getValue(f)?.days || 7 : null
})

function placeholder(f: ConfigField) {
  return f.type === 'resource_multi' ? '留空 = 数据范围内全部' : `请选择${f.label}`
}
</script>

<style scoped lang="scss">
.cfg-fields :deep(.el-form-item) {
  margin-bottom: 14px;
}
.cfg-fields :deep(.el-form-item__label) {
  font-size: 12px;
  color: var(--dsj-text-2);
}
.help {
  font-size: 11px;
  color: var(--dsj-text-3);
  line-height: 1.5;
  margin-left: 2px;
}
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.chip {
  font: inherit;
  font-size: 12px;
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--dsj-border);
  background: #fff;
  color: var(--dsj-text-2);
  cursor: pointer;
  transition: all 0.12s ease;
  &:hover {
    border-color: #b9cbf7;
    color: var(--dsj-primary);
  }
  &.on {
    border-color: var(--dsj-primary);
    background: var(--dsj-primary-soft);
    color: var(--dsj-primary);
    font-weight: 500;
  }
  &:focus-visible {
    outline: 2px solid var(--dsj-primary);
    outline-offset: 1px;
  }
}
.time-window {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.custom-days {
  width: 64px;
}
.no-config {
  font-size: 12px;
  color: var(--dsj-text-3);
  padding: 4px 0 10px;
}
</style>
