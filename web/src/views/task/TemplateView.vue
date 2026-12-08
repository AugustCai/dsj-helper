<template>
  <PageContainer title="任务模板" sub="维护专项任务使用的 Markdown 定式模板（运维任务使用结构化表单，不需要模板）">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-button type="primary" :icon="Plus" @click="openCreate">新建模板</el-button>
    </template>

    <div class="toolbar">
      <el-radio-group v-model="typeFilter" size="small" @change="load">
        <el-radio-button value="">全部</el-radio-button>
        <el-radio-button value="project">专项任务</el-radio-button>
        <el-radio-button value="ops">运维任务</el-radio-button>
      </el-radio-group>
      <div class="spacer" />
      <el-checkbox v-model="includeDisabled" @change="load">显示停用模板</el-checkbox>
    </div>

    <div class="card" style="padding: 0">
      <el-table v-loading="loading" :data="rows" size="default">
        <el-table-column label="编码" width="170">
          <template #default="{ row }">
            <span class="mono">{{ row.code }}</span>
            <el-tag v-if="row.is_system" size="small" type="info" effect="plain" style="margin-left: 6px">内置</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="名称" min-width="150" />
        <el-table-column label="适用类型" width="110" align="center">
          <template #default="{ row }">
            <el-tag size="small" :type="row.task_type === 'ops' ? 'primary' : 'warning'" effect="plain">
              {{ row.task_type === 'ops' ? '运维任务' : '专项任务' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="变量数" width="90" align="center">
          <template #default="{ row }">{{ (row.variables_json || row.variables || []).length }}</template>
        </el-table-column>
        <el-table-column label="状态" width="90" align="center">
          <template #default="{ row }">
            <el-tag size="small" :type="row.enabled ? 'success' : 'info'" effect="plain">{{ row.enabled ? '启用' : '停用' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="更新时间" width="150">
          <template #default="{ row }">{{ fmtTime(row.updated_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="240" fixed="right">
          <template #default="{ row }">
            <el-button size="small" text type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button v-if="row.is_system" size="small" text @click="resetTemplate(row)">恢复默认</el-button>
            <el-button v-else size="small" text type="danger" @click="removeTemplate(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty><EmptyState description="还没有任务模板" /></template>
      </el-table>
    </div>

    <!-- 编辑 / 新建 -->
    <el-dialog v-model="dialogVisible" :title="isNew ? '新建任务模板' : `编辑模板：${form.code}`" width="900px" top="6vh" @closed="onClosed">
      <el-form ref="formRef" :model="form" :rules="rules" label-width="92px">
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="编码" prop="code">
              <el-input v-model="form.code" :disabled="!isNew" placeholder="小写字母/数字/下划线，创建后不可改" maxlength="32" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="名称" prop="name">
              <el-input v-model="form.name" maxlength="64" />
            </el-form-item>
          </el-col>
        </el-row>

        <el-form-item label="适用类型">
          <el-radio-group v-model="form.task_type">
            <el-radio-button value="project">专项任务</el-radio-button>
            <el-radio-button value="ops">运维任务</el-radio-button>
          </el-radio-group>
          <div class="form-hint term-hint">
            运维任务使用结构化表单（提出人/问题描述/截图），只有专项任务使用 Markdown 模板
          </div>
        </el-form-item>

        <el-row :gutter="12">
          <el-col :span="15">
            <el-form-item label="正文模板" prop="content_md">
              <el-input
                v-model="form.content_md"
                type="textarea"
                :rows="18"
                class="mono"
                placeholder="Jinja2 模板，例如：&#10;## 一、概述&#10;{{ title }}"
              />
            </el-form-item>
          </el-col>
          <el-col :span="9">
            <el-form-item label="实时预览">
              <div class="preview">
                <MarkdownView :content="previewText" />
              </div>
            </el-form-item>
          </el-col>
        </el-row>

        <el-form-item label="变量">
          <div class="vars">
            <div v-for="(v, i) in form.variables_json" :key="i" class="var-row">
              <el-input v-model="v.name" placeholder="名称，如 title" size="small" style="width: 140px" />
              <el-input v-model="v.label" placeholder="中文名" size="small" style="width: 120px" />
              <el-select v-model="v.type" size="small" style="width: 110px">
                <el-option label="文本" value="string" />
                <el-option label="数字" value="number" />
                <el-option label="日期" value="date" />
              </el-select>
              <el-checkbox v-model="v.required" size="small">必填</el-checkbox>
              <el-button size="small" text type="danger" @click="form.variables_json.splice(i, 1)">删除</el-button>
            </div>
            <el-button size="small" :icon="Plus" @click="form.variables_json.push({ name: '', label: '', type: 'string', required: false })">
              添加变量
            </el-button>
            <div class="form-hint term-hint">
              保存时会校验正文中使用的 <code v-pre>{{ 变量 }}</code> 是否都在此处声明；未声明会报 422
            </div>
          </div>
        </el-form-item>

        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </PageContainer>
</template>

<script setup lang="ts">
import { Plus, Refresh } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { FormInstance, FormRules } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { del, get, post, put } from '@/api/http'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import MarkdownView from '@/components/markdown/MarkdownView.vue'
import { fmtTime } from '@/utils/format'

/**
 * 任务模板维护（docs/18 §15.2 / D11）
 * - GET /task-templates?include_disabled=1
 * - POST /task-templates 新建；PUT /task-templates/{code} 更新
 * - DELETE /task-templates/{code} 删除自定义（内置 → 409）
 * - POST /task-templates/{code}/reset 恢复默认
 */
const loading = ref(false)
const saving = ref(false)
const rows = ref<any[]>([])
const includeDisabled = ref(true)
const typeFilter = ref('')

const dialogVisible = ref(false)
const isNew = ref(false)
const formRef = ref<FormInstance>()
const form = reactive<any>({ code: '', name: '', task_type: 'project', content_md: '', variables_json: [], enabled: true })

const rules: FormRules = {
  code: [
    { required: true, message: '请输入编码', trigger: 'blur' },
    { pattern: /^[a-z0-9_]+$/, message: '只允许小写字母、数字与下划线', trigger: 'blur' },
  ],
  name: [{ required: true, message: '请输入名称', trigger: 'blur' }],
}

/** 预览：把已声明变量替换为示例值渲染 */
const previewText = computed(() => {
  let md = form.content_md || ''
  for (const v of form.variables_json || []) {
    if (!v.name) continue
    md = md.replace(new RegExp(`\\{\\{\\s*${v.name}\\s*\\}\\}`, 'g'), `[${v.label || v.name}]`)
  }
  return md
})

async function load() {
  loading.value = true
  try {
    const params: Record<string, unknown> = { include_disabled: includeDisabled.value }
    if (typeFilter.value) params.task_type = typeFilter.value
    rows.value = await get<any[]>('/task-templates', params).catch(() => [])
  } finally {
    loading.value = false
  }
}

function openCreate() {
  isNew.value = true
  Object.assign(form, { code: '', name: '', task_type: 'project', content_md: '', variables_json: [], enabled: true })
  dialogVisible.value = true
}

async function openEdit(row: any) {
  isNew.value = false
  const detail = await get<any>(`/task-templates/${row.code}`).catch(() => row)
  Object.assign(form, {
    code: detail.code || row.code,
    name: detail.name || row.name,
    task_type: detail.task_type || 'project',
    content_md: detail.content_md || '',
    variables_json: JSON.parse(JSON.stringify(detail.variables_json || detail.variables || [])),
    enabled: detail.enabled !== false,
  })
  dialogVisible.value = true
}

async function save() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    const payload = {
      name: form.name,
      task_type: form.task_type,
      content_md: form.content_md,
      variables_json: (form.variables_json || []).filter((v: any) => v.name),
      enabled: form.enabled,
    }
    if (isNew.value) {
      await post('/task-templates', { code: form.code, ...payload })
      ElMessage.success('已创建')
    } else {
      await put(`/task-templates/${form.code}`, payload)
      ElMessage.success('已保存')
    }
    dialogVisible.value = false
    await load()
  } catch {
    // http.ts 已 toast（含 422 变量未声明）
  } finally {
    saving.value = false
  }
}

async function resetTemplate(row: any) {
  const ok = await ElMessageBox.confirm(`将模板「${row.name}」恢复为内置默认内容？已保存的修改会丢失。`, '恢复默认', { type: 'warning' }).catch(() => false)
  if (!ok) return
  await post(`/task-templates/${row.code}/reset`)
  ElMessage.success('已恢复默认')
  await load()
}

async function removeTemplate(row: any) {
  const ok = await ElMessageBox.confirm(`删除模板「${row.name}」？`, '删除模板', { type: 'warning' }).catch(() => false)
  if (!ok) return
  try {
    await del(`/task-templates/${row.code}`)
    ElMessage.success('已删除')
    await load()
  } catch {
    // 内置模板 409
  }
}

function onClosed() {
  formRef.value?.clearValidate?.()
}

onMounted(load)
</script>

<style scoped>
.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}

.spacer {
  flex: 1;
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.preview {
  width: 100%;
  height: 420px;
  overflow: auto;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 6px;
  padding: 8px 12px;
  background: var(--el-fill-color-lighter, #fafafa);
}

.vars {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.var-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.term-hint {
  width: 100%;
}
</style>
