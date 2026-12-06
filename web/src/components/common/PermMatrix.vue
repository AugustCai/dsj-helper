<template>
  <div class="perm-matrix">
    <div class="matrix-head">
      <div class="cell name-col">权限点</div>
      <div v-for="r in roles" :key="r.id" class="cell role-col">
        <div class="bold">{{ r.name }}</div>
        <div class="text-3 text-12">{{ r.code || r.role_code || '' }}</div>
      </div>
    </div>
    <div v-for="g in groups" :key="g.group" class="group">
      <div class="group-head">
        <el-checkbox
          :model-value="groupState(g).all"
          :indeterminate="groupState(g).partial"
          @change="(v: any) => toggleGroup(g, !!v)"
        >
          <span class="bold">{{ g.group }}</span>
        </el-checkbox>
      </div>
      <div v-for="item in g.items" :key="item.code" class="row">
        <div class="cell name-col">
          <span>{{ item.label }}</span>
          <span class="mono text-3 text-12 code">{{ item.code }}</span>
        </div>
        <div v-for="(r, ri) in roles" :key="r.id" class="cell role-col">
          <el-checkbox
            :model-value="checked(ri, item.code)"
            :disabled="!editable"
            @change="(v: any) => toggle(ri, item.code, !!v)"
          />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { PermGroup } from '@/utils/constants'

/**
 * 角色 × 权限点矩阵（系统管理 > 用户与角色 > 权限矩阵）。
 *
 * **权限清单必须由调用方从后端传入**（`GET /roles/permissions` + `groupPermissions()`），
 * 本组件不再内置任何硬编码目录 —— AGENTS.md §4.1：
 * 新增权限点只需改后端 `permissions_def.py`，前端自动出现，保证"可配置"。
 */
const props = withDefaults(
  defineProps<{ roles: any[]; modelValue: Record<number, string[]>; editable?: boolean; groups?: PermGroup[] }>(),
  { editable: true, groups: () => [] },
)
const emit = defineEmits<{ 'update:modelValue': [Record<number, string[]>] }>()

const groups = computed(() => props.groups || [])

const state = ref<Record<number, string[]>>({})

watch(
  () => [props.modelValue, props.roles] as const,
  () => {
    const next: Record<number, string[]> = {}
    for (const r of props.roles) next[r.id] = [...(props.modelValue?.[r.id] || [])]
    state.value = next
  },
  { immediate: true, deep: true },
)

function emitChange() {
  emit('update:modelValue', JSON.parse(JSON.stringify(state.value)))
}

function checked(ri: number, code: string) {
  const r = props.roles[ri]
  return !!r && (state.value[r.id] || []).includes(code)
}

function toggle(ri: number, code: string, on: boolean) {
  const r = props.roles[ri]
  if (!r) return
  const set = new Set(state.value[r.id] || [])
  if (on) set.add(code)
  else set.delete(code)
  state.value = { ...state.value, [r.id]: Array.from(set) }
  emitChange()
}

function groupState(g: PermGroup) {
  const codes = g.items.map((i) => i.code)
  const total = codes.length * props.roles.length
  let hit = 0
  for (const r of props.roles) {
    const set = state.value[r.id] || []
    hit += codes.filter((c) => set.includes(c)).length
  }
  return { all: hit > 0 && hit === total, partial: hit > 0 && hit < total }
}

function toggleGroup(g: PermGroup, on: boolean) {
  const next = { ...state.value }
  for (const r of props.roles) {
    const set = new Set(next[r.id] || [])
    for (const i of g.items) {
      if (on) set.add(i.code)
      else set.delete(i.code)
    }
    next[r.id] = Array.from(set)
  }
  state.value = next
  emitChange()
}

/** 是否有改动（页面用来显示"保存"按钮激活态） */
const dirty = computed(() => JSON.stringify(state.value) !== JSON.stringify(normalize(props.modelValue)))
function normalize(v: Record<number, string[]>) {
  const out: Record<number, string[]> = {}
  for (const r of props.roles) out[r.id] = [...(v?.[r.id] || [])]
  return out
}
defineExpose({ dirty })
</script>

<style scoped lang="scss">
.perm-matrix { border: 1px solid var(--dsj-border-soft); border-radius: var(--dsj-radius); overflow: hidden; }
.matrix-head, .row { display: flex; align-items: center; }
.matrix-head { background: #fafbfc; border-bottom: 1px solid var(--dsj-border-soft); }
.cell { padding: 8px 12px; min-height: 40px; display: flex; align-items: center; }
.name-col { flex: 1; min-width: 200px; gap: 8px; }
.role-col { width: 150px; justify-content: center; text-align: center; flex-direction: column; }
.group-head { background: #f7f9fc; padding: 6px 12px; border-top: 1px solid var(--dsj-border-soft); }
.row { border-top: 1px solid #f7f8fa; }
.row:hover { background: #fafbff; }
.code { font-size: 11px; }
</style>
