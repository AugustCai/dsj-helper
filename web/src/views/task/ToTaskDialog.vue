<template>
  <el-dialog :model-value="modelValue" title="转为运维任务" width="540px" @update:model-value="close">
    <el-form :model="form" label-width="100px">
      <el-form-item label="关联预警">
        <span class="mono">{{ alert?.alert_no }}</span>
        <span class="text-3" style="margin-left: 8px">{{ alert?.title }}</span>
      </el-form-item>
      <!--
        docs/22 §5.2：原来的「任务模板」下拉换成「任务分类」，提交 `category_id`（不再有 `template_code`）。
        打开弹窗时按预警类别**预选**默认分类（docs/22 §4.4 的映射），用户可改。
      -->
      <el-form-item label="任务分类" required>
        <el-cascader
          v-model="form.category_id"
          :options="cascaderOptions"
          :props="CASCADER_PROPS"
          filterable
          :loading="catLoading"
          placeholder="运维任务 / 专项任务 → 具体分类"
          style="width: 100%"
        >
          <template #default="{ data }">
            <div class="opt-row cascader-opt">
              <span>{{ data.label }}</span>
              <span v-if="data.description" class="opt-help">{{ data.description }}</span>
            </div>
          </template>
        </el-cascader>
        <div class="form-hint term-hint">
          <el-icon><InfoFilled /></el-icon>
          <span>已按预警类别预选「{{ selectedName || '—' }}」，可改成更贴切的分类</span>
        </div>
      </el-form-item>
      <el-form-item label="优先级">
        <el-radio-group v-model="form.priority">
          <el-radio-button v-for="p in SEVERITY_OPTIONS" :key="p.value" :value="p.value">{{ p.label }}</el-radio-button>
        </el-radio-group>
        <div class="form-hint term-hint">
          <el-icon><InfoFilled /></el-icon>
          <span>{{ SEVERITY_HELP[form.priority] }}</span>
        </div>
      </el-form-item>
      <el-form-item label="协作者">
        <el-select v-model="form.collaborator_ids" multiple filterable style="width: 100%">
          <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="截止时间">
        <el-date-picker v-model="form.due_at" type="datetime" style="width: 100%" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="close">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submit">创建任务</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { InfoFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'

import { get, post } from '@/api/http'
import { listTaskCategories, type TaskCategory } from '@/api/taskCategory'
import { SEVERITY_HELP, SEVERITY_OPTIONS, TASK_CATEGORY_TYPE_OPTIONS } from '@/utils/constants'

const props = defineProps<{ modelValue: boolean; alert: any }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; created: [number] }>()

const saving = ref(false)
const users = ref<any[]>([])
const catLoading = ref(false)
const categories = ref<TaskCategory[]>([])
const form = reactive<any>({
  /** `[task_type, category_id]` */
  category_id: [],
  priority: 'P2',
  collaborator_ids: [],
  due_at: null,
})

const CASCADER_PROPS = { expandTrigger: 'hover', emitPath: true, checkStrictly: true } as const

const cascaderOptions = computed(() =>
  TASK_CATEGORY_TYPE_OPTIONS.map((t) => ({
    value: t.value,
    label: t.label,
    description: t.help,
    children: categories.value
      .filter((c) => c.task_type === t.value)
      .map((c) => ({
        value: c.id,
        label: c.name,
        description: c.description || '',
        disabled: !c.enabled,
      })),
  })),
)

/**
 * 预警类别 → 默认分类编码。
 *
 * **与后端 `task/categories.py:CATEGORY_FOR_ALERT_CATEGORY` 保持一致**（那是权威来源，
 * `create_task_from_alert` 就用它）。前端这里只做**下拉预选**，用户选了什么就提交什么，
 * 所以即使这里写错也不会建错单——但保持一致能让"预选"看起来就是对的。
 */
const ALERT_CATEGORY_TO_CODE: Record<string, string> = {
  NO_UPDATE: 'ops_inspection',
  VOLUME_ABNORMAL: 'ops_governance',
  CHECK_FAILED: 'ops_inspection',
  STATE_RECOVERED: 'ops_other',
  RECOVERED: 'ops_other',
  SPECIAL: 'project_other',
}

const selectedName = computed(() => {
  const id = pickId(form.category_id)
  return categories.value.find((c) => c.id === id)?.name || ''
})

function pickId(v: any): number | null {
  if (!Array.isArray(v) || !v.length) return null
  const last = v[v.length - 1]
  return typeof last === 'number' || /^\d+$/.test(String(last)) ? Number(last) : null
}

function pickDefaultCategoryPath(): (string | number)[] {
  const alertCat = String(props.alert?.category || props.alert?.event_category || '').toUpperCase()
  const wantCode = ALERT_CATEGORY_TO_CODE[alertCat] || 'ops_other'
  const hit = categories.value.find((c) => c.enabled && c.code === wantCode)
  if (hit) return [hit.task_type, hit.id]
  // 兜底：运维任务的其他工作（没有就第一个启用的运维分类）
  const ops = categories.value.filter((c) => c.task_type === 'ops' && c.enabled)
  const fallback = ops.find((c) => c.code === 'ops_other') || ops[0]
  if (fallback) return [fallback.task_type, fallback.id]
  // 再兜底：任何启用的分类（预警转任务不能因为分类缺失而建不出来）
  const any = categories.value.find((c) => c.enabled)
  return any ? [any.task_type, any.id] : []
}

function close() {
  emit('update:modelValue', false)
}

watch(
  () => props.alert,
  async (a) => {
    if (!a) return
    form.priority = a.severity || 'P2'
    if (!categories.value.length) await loadCategories()
    form.category_id = pickDefaultCategoryPath()
  },
)

async function loadCategories() {
  catLoading.value = true
  try {
    const list = await listTaskCategories({ include_disabled: true }).catch(() => [] as TaskCategory[])
    categories.value = Array.isArray(list) ? list : ((list as any)?.items || [])
  } finally {
    catLoading.value = false
  }
}

async function submit() {
  const categoryId = pickId(form.category_id)
  if (!categoryId) return ElMessage.warning('请选择任务分类（要到具体分类）')
  saving.value = true
  try {
    const res = await post<any>(`/alerts/${props.alert.id}/to-task`, {
      // docs/22 §5.2：预警转任务 body 用 `category_id` 替代 `template_code`
      category_id: categoryId,
      priority: form.priority,
      collaborator_ids: form.collaborator_ids,
      due_at: form.due_at ? new Date(form.due_at).toISOString() : null,
    })
    ElMessage.success('任务已创建')
    emit('created', res.task_id)
  } finally {
    saving.value = false
  }
}

onMounted(async () => {
  await loadCategories()
  form.category_id = pickDefaultCategoryPath()
  users.value = await get<any>('/users/options', undefined, true).catch(() => [])
})
</script>

<style scoped>
.cascader-opt { width: 100%; min-width: 220px; }
</style>
