<template>
  <PageContainer title="预警规则模板">
    <template #actions>
      <el-button type="primary" :icon="Plus" @click="openCreate">新建模板</el-button>
    </template>
    <div class="card" style="padding: 0">
      <el-table v-loading="loading" :data="rows" size="default">
        <el-table-column prop="name" label="模板名称" min-width="180" />
        <el-table-column prop="scope" label="作用域" width="140" />
        <el-table-column prop="description" label="说明" show-overflow-tooltip />
        <el-table-column label="启用" width="90">
          <template #default="{ row }"><el-tag size="small" :type="row.enabled ? 'success' : 'info'">{{ row.enabled ? '启用' : '停用' }}</el-tag></template>
        </el-table-column>
        <el-table-column label="操作" width="140">
          <template #default="{ row }">
            <el-link :underline="false" style="margin-right: 10px" @click="edit(row)">编辑</el-link>
            <el-link type="danger" :underline="false" @click="remove(row)">删除</el-link>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <el-dialog v-model="dialog" :title="form.id ? '编辑模板' : '新建模板'" width="760px">
      <el-form :model="form" label-width="100px">
        <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
        <el-form-item label="作用域">
          <el-select v-model="form.scope" style="width: 200px">
            <el-option label="全局" value="global" /><el-option label="资源默认" value="resource_default" /><el-option label="专项" value="project" />
          </el-select>
        </el-form-item>
        <el-form-item label="说明"><el-input v-model="form.description" /></el-form-item>
        <el-form-item label="规则参数">
          <el-input v-model="rulesText" type="textarea" :rows="14" class="mono" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </PageContainer>
</template>

<script setup lang="ts">
import { Plus } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'

import { del, get, post, put } from '@/api/http'
import PageContainer from '@/components/common/PageContainer.vue'

const loading = ref(false)
const rows = ref<any[]>([])
const dialog = ref(false)
const form = reactive<any>({ id: null, name: '', scope: 'global', description: '', enabled: true, rules_spec: {} })
const rulesText = ref('{}')

async function load() {
  loading.value = true
  try {
    rows.value = await get<any[]>('/alert-rules/templates')
  } finally {
    loading.value = false
  }
}

function openCreate() {
  Object.assign(form, { id: null, name: '', scope: 'global', description: '', enabled: true })
  rulesText.value = JSON.stringify(
    {
      no_update: { enabled: true, expected_interval_minutes: 1440, tolerance_factor: 1.5, severity: 'P2' },
      volume: {
        enabled: true,
        baseline: { method: 'yoy', compare_unit: 'day', learn_days: 7, fallback: 'rolling' },
        deviation_factor_low: 0.3,
        deviation_factor_high: 2.0,
        min_abs_rows: 1000,
        zero_days: 2,
      },
      check_failed: { enabled: true, consecutive: 2, severity: 'P2' },
    },
    null,
    2,
  )
  dialog.value = true
}

function edit(row: any) {
  Object.assign(form, row)
  rulesText.value = JSON.stringify(row.rules_spec || {}, null, 2)
  dialog.value = true
}

async function save() {
  try {
    form.rules_spec = JSON.parse(rulesText.value)
  } catch {
    return ElMessage.error('规则 JSON 格式不正确')
  }
  if (form.id) await put(`/alert-rules/templates/${form.id}`, form)
  else await post('/alert-rules/templates', form)
  ElMessage.success('已保存')
  dialog.value = false
  load()
}

async function remove(row: any) {
  await ElMessageBox.confirm(`确认删除模板「${row.name}」？`, '提示', { type: 'warning' })
  await del(`/alert-rules/templates/${row.id}`)
  ElMessage.success('已删除')
  load()
}

onMounted(load)
</script>
