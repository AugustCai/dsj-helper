<template>
  <el-popover placement="bottom-end" :width="220" trigger="click" popper-class="col-setting-pop">
    <template #reference>
      <el-tooltip content="列设置（自动记忆）" placement="top">
        <el-button :icon="Operation" class="col-btn" />
      </el-tooltip>
    </template>
    <div class="head">
      <span class="bold">显示列</span>
      <el-link type="primary" :underline="false" @click="reset">重置</el-link>
    </div>
    <el-scrollbar max-height="320px">
      <el-checkbox-group v-model="visibleKeys" class="list">
        <el-checkbox v-for="c in columns" :key="c.key" :value="c.key" :label="c.label" :disabled="locked(c)" />
      </el-checkbox-group>
    </el-scrollbar>
    <div class="tip">列显隐会自动保存在本机浏览器</div>
  </el-popover>
</template>

<script setup lang="ts">
import { Operation } from '@element-plus/icons-vue'
import { computed } from 'vue'

import { storageGet, storageSet } from '@/utils/common'

export interface ColumnDef {
  key: string
  label: string
  /** 锁定列：不允许隐藏（如"资源"名称列） */
  locked?: boolean
}

/**
 * 表格列设置（docs/11 §3.3：列可自定义显隐，localStorage 记忆）。
 * 用法：<template v-if="cols.visible('owner')"> 包裹 el-table-column。
 */
const props = withDefaults(defineProps<{ storageKey: string; columns: ColumnDef[]; defaultVisible?: string[] }>(), {
  defaultVisible: () => [],
})

const emit = defineEmits<{ change: [string[]] }>()

const allKeys = computed(() => props.columns.map((c) => c.key))
const defaultKeys = computed(() => (props.defaultVisible.length ? props.defaultVisible : allKeys.value))

const visibleKeys = computed({
  get: () => storageGet<string[]>(props.storageKey, defaultKeys.value).filter((k) => allKeys.value.includes(k)),
  set: (v: string[]) => {
    // 锁定列始终保留
    const lockedKeys = props.columns.filter((c) => c.locked).map((c) => c.key)
    const merged = Array.from(new Set([...v, ...lockedKeys]))
    storageSet(props.storageKey, merged)
    emit('change', merged)
  },
})

function visible(key: string) {
  return visibleKeys.value.includes(key)
}

function locked(c: ColumnDef) {
  return !!c.locked
}

function reset() {
  visibleKeys.value = defaultKeys.value
}

defineExpose({ visible })
</script>

<style scoped>
.head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.list { display: flex; flex-direction: column; gap: 2px; }
.tip { margin-top: 8px; font-size: 12px; color: var(--dsj-text-3); }
.col-btn { padding: 8px; }
</style>
