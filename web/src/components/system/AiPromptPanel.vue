<!--
  AI 提示词管理面板（docs/26）。

  **为什么单独一个面板**：10 段提示词要能逐个编辑、恢复默认、看到"是否已自定义"，
  塞进 AiView 的表单会把它撑成七八百行。这里做成左列表 + 右编辑器的两栏，
  由 AiView 用 tab 装载。

  ## 两个必须让管理员看见的风险提示
  1. **`${变量}` 是占位符，其余大括号都是正文**（提示词里大量 JSON 输出示例）。
     不写清楚的话，管理员很容易把 `{"steps": ...}` 当占位符去改，改完 AI 就不按格式输出了。
  2. **`risk=high` 的提示词改坏会直接让功能不可用**（JSON 解析失败 / 章节结构乱），
     所以顶部给红字横幅，而不是混在一堆普通说明里。

  ## "清空并保存" = 恢复默认
  后端 `set_prompt()` 对空文本的处理就是删掉覆盖行，所以这里不做额外确认弹窗，
  只在提示区说明。
-->
<template>
  <div class="prompt-panel">
    <div class="layout">
      <!-- 左：提示词列表 -->
      <div class="card list-card">
        <div class="card-head">
          <h3 class="card-title">
            提示词
            <el-tag v-if="customizedCount" size="small" type="warning" effect="plain" class="ml-8">
              已自定义 {{ customizedCount }}
            </el-tag>
          </h3>
          <div class="head-extra">
            <el-button size="small" text :icon="Refresh" :loading="loading" @click="load" />
          </div>
        </div>
        <ul class="prompt-list">
          <li
            v-for="p in items"
            :key="p.key"
            :class="['prompt-item', { active: p.key === activeKey }]"
            @click="select(p.key)"
          >
            <div class="item-head">
              <span class="item-title">{{ p.title }}</span>
              <el-tag v-if="p.customized" size="small" type="warning" effect="plain">已改</el-tag>
              <el-tag v-if="p.risk === 'high'" size="small" type="danger" effect="plain">敏感</el-tag>
            </div>
            <div class="item-desc">{{ p.description }}</div>
          </li>
        </ul>
      </div>

      <!-- 右：编辑器 -->
      <div class="card edit-card">
        <template v-if="current">
          <div class="card-head">
            <h3 class="card-title">{{ current.title }}</h3>
            <div class="head-extra">
              <el-tag v-if="current.customized" size="small" type="warning" effect="plain">已自定义</el-tag>
              <el-tag v-else size="small" effect="plain">出厂默认</el-tag>
            </div>
          </div>

          <!-- 高风险提示（risk=high 才显示） -->
          <el-alert
            v-if="current.risk === 'high'"
            type="error"
            :closable="false"
            show-icon
            class="mb-12"
            title="这段提示词决定 AI 的输出格式，改坏会让该功能直接不可用"
            description="请保留文档要求的 JSON 字段名与章节结构；不确定时先点「恢复默认」。"
          />

          <!-- 变量说明 -->
          <div v-if="current.variables.length" class="var-hint">
            <span class="text-3">可用变量（会被系统自动替换，请原样保留）：</span>
            <el-tag v-for="v in current.variables" :key="v" size="small" effect="plain" class="ml-8 mono">
              <span v-text="varToken(v)" />
            </el-tag>
            <div class="text-3 text-12 mt-4">
              除上面这几个变量占位符外，文本里出现的其它大括号
              （如 JSON 输出示例）都是给 AI 看的正文，<strong>不会被替换</strong>。
            </div>
          </div>
          <div v-else class="var-hint text-3">
            这段提示词没有动态变量，可以自由修改措辞。
          </div>

          <el-input
            v-model="draft"
            type="textarea"
            :rows="18"
            class="mono prompt-editor"
            :disabled="!canEdit"
            placeholder="提示词正文"
          />

          <div class="edit-footer">
            <span class="text-3 text-12">{{ draft.length }} 字</span>
            <div class="spacer" />
            <el-button :disabled="!canEdit || !isDirty" @click="revertDraft">撤销修改</el-button>
            <el-button :disabled="!canEdit || !current.customized" @click="doReset">恢复默认</el-button>
            <el-button type="primary" :disabled="!canEdit || !isDirty" :loading="saving" @click="doSave">
              保存
            </el-button>
          </div>
          <div class="text-3 text-12 mt-4">
            保存后**下一次 AI 调用即生效**（无需重启）。把内容清空并保存，等同于恢复出厂默认。
          </div>
        </template>
        <EmptyState v-else description="左侧选择一段提示词" />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Refresh } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, ref } from 'vue'

import { get, post, put } from '@/api/http'
import EmptyState from '@/components/common/EmptyState.vue'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const canEdit = computed(() => auth.has('system:config') || auth.isAdmin)

const items = ref<any[]>([])
const activeKey = ref<string>('')
const draft = ref('')
const loading = ref(false)
const saving = ref(false)

const current = computed(() => items.value.find((p) => p.key === activeKey.value) || null)
const customizedCount = computed(() => items.value.filter((p) => p.customized).length)
/** 与"当前已保存值"不同才算脏 */
const isDirty = computed(() => !!current.value && draft.value !== current.value.current)

async function load() {
  loading.value = true
  try {
    const res = await get<any>('/system/ai-prompts', undefined, true)
    items.value = res?.items || []
    if (!activeKey.value && items.value.length) activeKey.value = items.value[0].key
    // 当前选中项的草稿跟随刷新（改了别的项再切回来不会丢）
    if (current.value) draft.value = current.value.current
  } finally {
    loading.value = false
  }
}

function select(key: string) {
  activeKey.value = key
  draft.value = current.value?.current || ''
}

/**
 * 渲染变量占位符字面量（`${facts}`）。
 *
 * ⚠️ 不要在模板里直接写 `${...}`：Vue 模板里 `$` + `{` 容易和插值语法打架，
 * 早先写成 `${{ '{' }}x{{ '}' }}` 既难读又容易因编译器差异出错。
 * 改成在脚本里拼字符串，模板只管展示结果。
 */
function varToken(name: string) {
  return `$${'{'}${name}${'}'}`
}

function revertDraft() {
  draft.value = current.value?.current || ''
}

async function doSave() {
  if (!current.value) return
  saving.value = true
  try {
    const body = { text: draft.value }
    const res = await put<any>(`/system/ai-prompts/${current.value.key}`, body)
    // 用后端返回值覆盖本条（它会把"与默认相同"归一成 customized=false）
    const idx = items.value.findIndex((p) => p.key === current.value!.key)
    if (idx >= 0 && res) items.value[idx] = res
    draft.value = res?.current ?? draft.value
    ElMessage.success(res?.customized ? '已保存，下一次 AI 调用生效' : '内容与出厂默认一致，已回到默认')
  } catch {
    /* toast 由拦截器统一处理 */
  } finally {
    saving.value = false
  }
}

async function doReset() {
  if (!current.value) return
  try {
    await ElMessageBox.confirm(
      `确定把「${current.value.title}」恢复为出厂默认？当前自定义内容会丢失。`,
      '恢复默认',
      { type: 'warning', confirmButtonText: '恢复', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  const res = await post<any>(`/system/ai-prompts/${current.value.key}/reset`, {})
  const idx = items.value.findIndex((p) => p.key === current.value!.key)
  if (idx >= 0 && res) items.value[idx] = { ...items.value[idx], ...res }
  draft.value = res?.current ?? ''
  ElMessage.success('已恢复出厂默认')
}

onMounted(load)

defineExpose({ reload: load })
</script>

<style scoped lang="scss">
.layout { display: grid; grid-template-columns: 300px minmax(0, 1fr); gap: 16px; align-items: start; }
.list-card { padding: 12px; }
.edit-card { padding: 16px; }
.card-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.card-title { font-size: 14px; font-weight: 600; margin: 0; display: flex; align-items: center; }
.head-extra { display: flex; align-items: center; gap: 6px; }
.ml-8 { margin-left: 8px; }
.mt-4 { margin-top: 4px; }
.mb-12 { margin-bottom: 12px; }
.spacer { flex: 1; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }

.prompt-list { list-style: none; margin: 0; padding: 0; }
.prompt-item {
  padding: 8px 10px;
  border-radius: 6px;
  cursor: pointer;
  &:hover { background: var(--el-fill-color-light); }
  &.active { background: var(--el-color-primary-light-9); }
}
.item-head { display: flex; align-items: center; gap: 6px; }
.item-title { font-size: 13px; font-weight: 500; }
.item-desc { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 2px; line-height: 1.5; }

.var-hint {
  font-size: 12px;
  line-height: 1.7;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--el-fill-color-lighter);
  margin-bottom: 10px;
}
.prompt-editor :deep(textarea) { font-size: 12.5px; line-height: 1.7; }
.edit-footer { display: flex; align-items: center; gap: 8px; margin-top: 10px; }

@media (max-width: 1200px) {
  .layout { grid-template-columns: minmax(0, 1fr); }
}
</style>
