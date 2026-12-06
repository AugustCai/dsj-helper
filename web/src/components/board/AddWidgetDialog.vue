<template>
  <el-drawer
    v-model="visible"
    :title="mode === 'create' ? '添加组件' : '编辑组件配置'"
    size="520px"
    class="widget-editor"
    :close-on-click-modal="false"
    destroy-on-close
    @closed="reset"
  >
    <div class="editor-body">
      <!-- 1) 选择组件类型（仅新增时） -->
      <template v-if="mode === 'create'">
        <div class="step-label">选择组件</div>
        <el-input v-model="keyword" placeholder="搜索组件…" clearable size="small" class="search" :prefix-icon="Search" />
        <div v-loading="loadingTypes" class="type-list">
          <template v-for="group in groupedTypes" :key="group.name">
            <div class="group-title">{{ group.name }}</div>
            <div class="type-grid">
              <button
                v-for="t in group.items"
                :key="t.type"
                type="button"
                class="type-card"
                :class="{ selected: draft.widget_type === t.type }"
                @click="selectType(t)"
              >
                <span class="type-name">{{ t.name }}</span>
                <span class="type-desc">{{ t.description || t.dataset || '' }}</span>
                <span class="type-badge">{{ renderTypeLabel(resolveRenderType(t.type, t.render_type)) }}</span>
              </button>
            </div>
          </template>
          <el-empty v-if="!loadingTypes && !flatTypes.length" :image-size="60" description="没有可用的组件类型" />
        </div>
      </template>

      <!-- 2) 配置 + 预览 -->
      <template v-if="draft.widget_type">
        <el-divider class="divider" />
        <el-form label-position="left" label-width="104px" size="default" class="cfg-form">
          <el-form-item label="标题" required>
            <el-input v-model="draft.title" maxlength="64" show-word-limit placeholder="组件标题" />
          </el-form-item>
          <ConfigFieldForm
            :fields="fields"
            :model="draft.config"
            :resources="resources"
            :projects="projects"
            :categories="categories"
            @update:model="(v) => (draft.config = v)"
          />
          <el-form-item label="自动刷新">
            <el-select v-model="draft.auto_refresh" style="width: 100%">
              <el-option v-for="o in REFRESH_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
            </el-select>
          </el-form-item>
        </el-form>

        <div class="preview">
          <div class="preview-head">
            <span class="step-label">预览</span>
            <el-button size="small" text :icon="Refresh" :loading="previewing" @click="refreshPreview">刷新预览</el-button>
          </div>
          <div class="preview-box">
            <div v-if="previewError" class="preview-state">
              <span>预览加载失败</span>
              <el-button size="small" text type="primary" @click="refreshPreview">重新加载</el-button>
            </div>
            <div v-else-if="previewing || !previewData" class="preview-state">
              <span>正在加载预览…</span>
            </div>
            <WidgetRenderer v-else :data="previewData" :widget-type="draft.widget_type" />
          </div>
        </div>
      </template>
    </div>

    <template #footer>
      <div class="editor-footer">
        <el-button @click="visible = false">取消</el-button>
        <el-button type="primary" :disabled="!draft.widget_type || !draft.title" @click="submit">
          {{ mode === 'create' ? '添加到看板' : '保存' }}
        </el-button>
      </div>
    </template>
  </el-drawer>
</template>

<script setup lang="ts">
/**
 * 添加 / 编辑组件抽屉：
 * 组件注册表（GET /boards/widget-types）→ 选类型 → 按 config_schema 动态渲染表单 → 预览（POST /boards/widgets/query）→ 添加/保存。
 */
import { Refresh, Search } from '@element-plus/icons-vue'
import { computed, reactive, ref, watch } from 'vue'

import { queryWidget, type ConfigField, type WidgetQueryResult, type WidgetTypeMeta } from '@/api/board'
import { REFRESH_OPTIONS, renderTypeLabel, resolveRenderType, widgetGroup } from '@/utils/boardWidgets'

import WidgetRenderer from './WidgetRenderer.vue'
import ConfigFieldForm from './ConfigFieldForm.vue'

export interface EditorDraft {
  widget_type: string
  title: string
  config: Record<string, any>
  auto_refresh: number
  id?: string | number
}

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    mode?: 'create' | 'edit'
    widgetTypes: WidgetTypeMeta[]
    loadingTypes?: boolean
    initial?: Partial<EditorDraft> | null
    scope?: { type: string; id?: number | null }
    mock?: boolean
    resources?: Array<{ id: number | string; name: string }>
    projects?: Array<{ id: number | string; name: string }>
    categories?: Array<{ id: number | string; name: string }>
  }>(),
  { mode: 'create', loadingTypes: false, initial: null, mock: false, resources: () => [], projects: () => [], categories: () => [], scope: undefined },
)

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'submit', draft: EditorDraft): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

const keyword = ref('')
const draft = reactive<EditorDraft>({ widget_type: '', title: '', config: {}, auto_refresh: 0 })
const previewData = ref<WidgetQueryResult | null>(null)
const previewing = ref(false)
const previewError = ref(false)

const flatTypes = computed(() => props.widgetTypes || [])

const groupedTypes = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  const list = flatTypes.value.filter(
    (t) => !kw || t.name?.toLowerCase().includes(kw) || t.type?.toLowerCase().includes(kw) || (t.description || '').toLowerCase().includes(kw),
  )
  const map = new Map<string, WidgetTypeMeta[]>()
  for (const t of list) {
    const g = t.category || widgetGroup(t.type)
    if (!map.has(g)) map.set(g, [])
    map.get(g)!.push(t)
  }
  return Array.from(map.entries()).map(([name, items]) => ({ name, items }))
})

const currentMeta = computed(() => flatTypes.value.find((t) => t.type === draft.widget_type))

const fields = computed<ConfigField[]>(() => {
  const s = currentMeta.value?.config_schema
  if (!s) return []
  if (Array.isArray(s)) return s
  return s.fields || []
})

function defaultConfig(meta?: WidgetTypeMeta): Record<string, any> {
  const out: Record<string, any> = {}
  if (!meta) return out
  const schema = Array.isArray(meta.config_schema) ? meta.config_schema : meta.config_schema?.fields || []
  for (const f of schema) {
    const val = f.default !== undefined ? JSON.parse(JSON.stringify(f.default)) : f.type === 'switch' ? false : f.type.endsWith('_multi') ? [] : null
    if (f.group) {
      out[f.group] = out[f.group] || {}
      const sub = f.key.includes('.') ? f.key.split('.').slice(1).join('.') : f.key
      out[f.group][sub] = val
    } else {
      out[f.key] = val
    }
  }
  return { ...out, ...(meta.defaults || {}) }
}

function selectType(t: WidgetTypeMeta) {
  draft.widget_type = t.type
  draft.title = t.default_title || t.name || t.label || t.type
  draft.config = defaultConfig(t)
  previewData.value = null
  refreshPreview()
}

let seq = 0
async function refreshPreview() {
  if (!draft.widget_type) return
  const my = ++seq
  previewing.value = true
  previewError.value = false
  try {
    let res: WidgetQueryResult
    if (props.mock) {
      const { mockQuery } = await import('@/utils/boardMock')
      await new Promise((r) => setTimeout(r, 180))
      res = mockQuery(draft.widget_type, draft.config)
    } else {
      res = await queryWidget({ widget_type: draft.widget_type, config: draft.config, scope: props.scope })
    }
    if (my !== seq) return
    previewData.value = res
  } catch {
    if (my !== seq) return
    previewData.value = null
    previewError.value = true
  } finally {
    if (my === seq) previewing.value = false
  }
}

function submit() {
  if (!draft.widget_type || !draft.title) return
  emit('submit', JSON.parse(JSON.stringify(draft)))
  visible.value = false
}

function reset() {
  keyword.value = ''
  draft.widget_type = ''
  draft.title = ''
  draft.config = {}
  draft.auto_refresh = 0
  previewData.value = null
  previewError.value = false
}

watch(
  () => props.modelValue,
  (v) => {
    if (!v) return
    if (props.mode === 'edit' && props.initial) {
      draft.widget_type = props.initial.widget_type || ''
      draft.title = props.initial.title || ''
      draft.config = JSON.parse(JSON.stringify(props.initial.config || {}))
      draft.auto_refresh = props.initial.auto_refresh ?? 0
      draft.id = props.initial.id
      refreshPreview()
    } else {
      reset()
      // 只有一个组件类型时自动选中，减少一次点击
      if (flatTypes.value.length === 1) selectType(flatTypes.value[0])
    }
  },
)

defineExpose({ refreshPreview })
</script>

<style scoped lang="scss">
.editor-body {
  padding: 0 4px 8px;
}
.step-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--dsj-text-2);
  margin-bottom: 8px;
}
.search {
  margin-bottom: 10px;
}
.type-list {
  max-height: 300px;
  overflow: auto;
  min-height: 80px;
}
.group-title {
  font-size: 11px;
  color: var(--dsj-text-3);
  margin: 8px 0 6px;
}
.type-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.type-card {
  position: relative;
  text-align: left;
  border: 1px solid var(--dsj-border);
  background: #fff;
  border-radius: 8px;
  padding: 10px 10px 8px;
  cursor: pointer;
  font: inherit;
  transition: border-color 0.12s ease, box-shadow 0.12s ease, background 0.12s ease;
  &:hover {
    border-color: #b9cbf7;
    background: #fbfcff;
  }
  &:focus-visible {
    outline: 2px solid var(--dsj-primary);
    outline-offset: 1px;
  }
  &.selected {
    border-color: var(--dsj-primary);
    background: var(--dsj-primary-soft);
    box-shadow: 0 0 0 1px var(--dsj-primary) inset;
  }
  .type-name {
    display: block;
    font-size: 13px;
    font-weight: 600;
    color: var(--dsj-text-1);
    margin-bottom: 3px;
  }
  .type-desc {
    display: block;
    font-size: 11px;
    color: var(--dsj-text-3);
    line-height: 1.45;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .type-badge {
    position: absolute;
    top: 8px;
    right: 8px;
    font-size: 10px;
    color: var(--dsj-text-3);
    border: 1px solid var(--dsj-border);
    border-radius: 3px;
    padding: 0 3px;
    background: #fff;
  }
}
.divider {
  margin: 14px 0;
}
.cfg-form :deep(.el-form-item) {
  margin-bottom: 14px;
}
.cfg-form :deep(.el-form-item__label) {
  font-size: 12px;
  color: var(--dsj-text-2);
}
.preview {
  margin-top: 4px;
}
.preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  .step-label {
    margin-bottom: 0;
  }
}
.preview-box {
  height: 220px;
  border: 1px solid var(--dsj-border);
  border-radius: 8px;
  background: #fcfdff;
  padding: 10px 12px;
  overflow: hidden;
}
.preview-state {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--dsj-text-3);
  font-size: 12px;
}
.editor-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
