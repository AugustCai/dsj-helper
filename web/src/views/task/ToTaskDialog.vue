<template>
  <el-dialog :model-value="modelValue" title="转为运维任务" width="520px" @update:model-value="close">
    <el-form :model="form" label-width="100px">
      <el-form-item label="关联预警">
        <span class="mono">{{ alert?.alert_no }}</span>
        <span class="text-3" style="margin-left: 8px">{{ alert?.title }}</span>
      </el-form-item>
      <el-form-item label="任务模板">
        <el-select v-model="form.template_code" style="width: 100%">
          <el-option v-for="t in templates" :key="t.code" :label="t.name" :value="t.code" />
        </el-select>
      </el-form-item>
      <el-form-item label="优先级">
        <el-radio-group v-model="form.priority">
          <el-radio-button v-for="p in ['P1', 'P2', 'P3']" :key="p" :value="p">{{ p }}</el-radio-button>
        </el-radio-group>
      </el-form-item>
      <el-form-item label="协作者">
        <el-select v-model="form.collaborator_ids" multiple filterable style="width: 100%">
          <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="截止时间">
        <el-date-picker v-model="form.due_at" type="datetime" style="width: 100%" />
      </el-form-item>
      <el-form-item label="AI 生成初稿"><el-switch v-model="form.ai_generate" /></el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="close">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submit">创建任务</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, reactive, ref, watch } from 'vue'

import { get, post } from '@/api/http'

const props = defineProps<{ modelValue: boolean; alert: any }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; created: [number] }>()

const saving = ref(false)
const templates = ref<any[]>([])
const users = ref<any[]>([])
const form = reactive<any>({ template_code: 'inspect_handling', priority: 'P2', collaborator_ids: [], due_at: null, ai_generate: true })

function close() {
  emit('update:modelValue', false)
}

watch(
  () => props.alert,
  (a) => {
    if (a) form.priority = a.severity || 'P2'
  },
)

async function submit() {
  saving.value = true
  try {
    const res = await post<any>(`/alerts/${props.alert.id}/to-task`, {
      ...form,
      due_at: form.due_at ? new Date(form.due_at).toISOString() : null,
    })
    ElMessage.success('任务已创建')
    emit('created', res.task_id)
  } finally {
    saving.value = false
  }
}

onMounted(async () => {
  ;[templates.value, users.value] = await Promise.all([
    get<any>('/task-templates', undefined, true).catch(() => []),
    get<any>('/users/options', undefined, true).catch(() => []),
  ])
})
</script>
