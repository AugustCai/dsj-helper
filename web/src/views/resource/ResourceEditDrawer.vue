<template>
  <el-drawer
    :model-value="modelValue"
    :title="isEdit ? '编辑资源' : '新建资源'"
    size="560px"
    :close-on-click-modal="false"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @closed="reset"
  >
    <el-form ref="formRef" :model="form" :rules="rules" label-width="106px" label-position="right">
      <el-divider content-position="left">基本信息</el-divider>
      <el-form-item label="数据源" prop="ds_id">
        <el-select v-model="form.ds_id" filterable placeholder="选择数据源" style="width: 100%" :disabled="isEdit">
          <el-option v-for="d in datasources || []" :key="d.id" :label="`${d.name}（${d.type}）`" :value="d.id">
            <div class="opt-row">
              <span>{{ d.name }}</span>
              <span class="text-3 text-12">{{ (d.type || '').toUpperCase() }} · {{ d.host || d.hostname || '' }}</span>
            </div>
          </el-option>
        </el-select>
        <div v-if="!(datasources?.length)" class="form-hint">
          还没有数据源，先到 <el-link type="primary" :underline="false" @click="$router.push('/system/datasources')">系统管理 · 数据源</el-link> 添加
        </div>
      </el-form-item>
      <el-form-item label="库 / Schema">
        <el-input v-model="form.schema_name" placeholder="如 dws（MySQL 可留空）" />
      </el-form-item>
      <el-form-item label="表名" prop="object_name">
        <el-input v-model="form.object_name" placeholder="如 dws_order_daily" class="mono" />
      </el-form-item>
      <el-form-item label="备注">
        <el-input v-model="form.description" type="textarea" :rows="2" placeholder="业务含义、口径说明" />
      </el-form-item>

      <el-divider content-position="left">更新模式</el-divider>
      <el-form-item label="模式" prop="update_mode">
        <!-- 注意：只在按钮上标 A/B/C 会让新用户困惑，必须同时显示中文含义 + 完整说明 -->
        <el-radio-group v-model="form.update_mode" class="mode-group">
          <el-radio-button v-for="m in UPDATE_MODES" :key="m.value" :value="m.value">
            {{ m.value }} · {{ m.label.replace(/^[A-C] · /, '') }}
          </el-radio-button>
        </el-radio-group>
        <div class="form-hint mode-hint">
          <el-icon><InfoFilled /></el-icon>
          <span>{{ UPDATE_MODES.find((m) => m.value === form.update_mode)?.detail }}</span>
        </div>
      </el-form-item>
      <el-form-item label="更新判定列">
        <el-input v-model="form.time_column" placeholder="如 updated_at / id（留空则按行数变化判定）" class="mono" />
        <div class="form-hint">用于判断"最近一次更新时间"的列；模式 A 必填</div>
      </el-form-item>
      <el-form-item label="计数策略">
        <el-select v-model="form.count_strategy" style="width: 100%">
          <el-option v-for="c in COUNT_STRATEGIES" :key="c.value" :label="c.label" :value="c.value">
            <div class="opt-row">
              <span>{{ c.label }}</span>
              <span class="opt-help">{{ c.help }}</span>
            </div>
          </el-option>
        </el-select>
      </el-form-item>
      <el-form-item label="统计列" v-if="form.update_mode === 'C'">
        <el-input v-model="form.volume_column" placeholder="如 amount（留空则按行数统计增量）" class="mono" />
        <div class="form-hint">模式 C 可指定一个数值列做增量/全量求和</div>
      </el-form-item>
      <el-form-item label="分区列" v-if="form.update_mode !== 'A'">
        <el-input v-model="form.partition_column" placeholder="如 dt（用于分区热力图与差异分析）" class="mono" />
      </el-form-item>

      <el-divider content-position="left">巡检与预警</el-divider>
      <el-form-item label="巡检周期">
        <el-input-number v-model="form.inspect_interval_sec" :min="60" :step="300" />
        <span class="text-3 unit">{{ fmtSeconds(form.inspect_interval_sec) }}</span>
      </el-form-item>
      <el-form-item label="查询超时">
        <el-input-number v-model="form.timeout_sec" :min="1" :max="600" />
        <span class="text-3 unit">秒</span>
      </el-form-item>
      <el-form-item label="级别">
        <el-select v-model="form.level" style="width: 100%">
          <el-option v-for="m in RESOURCE_LEVELS" :key="m.value" :label="m.label" :value="m.value" />
        </el-select>
      </el-form-item>

      <el-divider content-position="left">归属</el-divider>
      <el-form-item label="负责人">
        <el-select v-model="form.owner_id" filterable clearable placeholder="选择负责人" style="width: 100%">
          <el-option v-for="u in users" :key="u.id" :label="`${u.display_name}${u.org_name ? ' · ' + u.org_name : ''}`" :value="u.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="备份负责人">
        <el-select v-model="form.backup_owner_id" filterable clearable placeholder="可选" style="width: 100%">
          <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="分类">
        <el-tree-select
          v-model="form.category_id"
          :data="categories"
          placeholder="选择分类"
          clearable
          check-strictly
          :props="{ label: 'name', children: 'children' }" node-key="id"
          style="width: 100%"
        />
      </el-form-item>
      <el-form-item label="标签">
        <el-select v-model="form.tag_ids" multiple filterable allow-create default-first-option placeholder="选择或输入标签" style="width: 100%">
          <el-option v-for="t in tags" :key="t.id" :label="t.name" :value="t.id" />
        </el-select>
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" @click="save">{{ isEdit ? '保存修改' : '创建资源' }}</el-button>
    </template>
  </el-drawer>
</template>

<script setup lang="ts">
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { InfoFilled } from '@element-plus/icons-vue'
import { computed, reactive, ref, watch } from 'vue'

import { post, put, safeGet } from '@/api/http'
import { COUNT_STRATEGIES, RESOURCE_LEVELS, UPDATE_MODES } from '@/utils/constants'
import { fmtSeconds } from '@/utils/format'

const props = defineProps<{
  modelValue: boolean
  row?: any
  datasources?: any[]
  users?: any[]
  categories?: any[]
}>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; saved: [] }>()

const formRef = ref<FormInstance>()
const saving = ref(false)
const tags = ref<any[]>([])
const isEdit = computed(() => !!props.row?.id)

const emptyForm = () => ({
  ds_id: undefined as number | undefined,
  schema_name: '',
  object_name: '',
  update_mode: 'B',
  time_column: '',
  count_strategy: 'auto',
  volume_column: '',
  partition_column: '',
  inspect_interval_sec: 3600,
  timeout_sec: 30,
  level: 'important',
  owner_id: undefined as number | undefined,
  backup_owner_id: undefined as number | undefined,
  category_id: undefined as number | undefined,
  tag_ids: [] as any[],
  description: '',
})

const form = reactive<any>(emptyForm())

const rules: FormRules = {
  ds_id: [{ required: true, message: '请选择数据源', trigger: 'change' }],
  object_name: [
    { required: true, message: '请输入表名', trigger: 'blur' },
    { pattern: /^[\w$.-]+$/, message: '仅支持字母、数字、下划线、$、点、横线', trigger: 'blur' },
  ],
  update_mode: [{ required: true, message: '请选择更新模式', trigger: 'change' }],
}

watch(
  () => props.modelValue,
  (v) => {
    if (!v) return
    Object.assign(form, emptyForm())
    if (props.row) {
      Object.assign(form, {
        ds_id: props.row.ds_id,
        schema_name: props.row.schema_name || '',
        object_name: props.row.object_name || '',
        update_mode: props.row.update_mode || 'B',
        time_column: props.row.time_column || '',
        count_strategy: props.row.count_strategy || 'auto',
        volume_column: props.row.volume_column || '',
        partition_column: props.row.partition_column || '',
        inspect_interval_sec: props.row.inspect_interval_sec || 3600,
        timeout_sec: props.row.timeout_sec || 30,
        level: props.row.level || 'important',
        owner_id: props.row.owner_id,
        backup_owner_id: props.row.backup_owner_id,
        category_id: props.row.category_id,
        tag_ids: props.row.tag_ids || [],
        description: props.row.description || '',
      })
    }
    loadTags()
  },
)

async function loadTags() {
  const res = await safeGet<any>('/tags', undefined, [])
  tags.value = Array.isArray(res) ? res : (res as any)?.items || []
}

function reset() {
  formRef.value?.clearValidate()
}

async function save() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    if (isEdit.value) {
      await put(`/resources/${props.row.id}`, { ...form, version: props.row.version })
      ElMessage.success('已保存')
    } else {
      await post('/resources', form)
      ElMessage.success('资源已创建')
    }
    emit('saved')
    emit('update:modelValue', false)
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

</script>

<style scoped>
.opt-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.opt-help { color: var(--dsj-text-3); font-size: 12px; margin-left: 12px; flex-shrink: 0; }
.unit { margin-left: 8px; }
.mode-group :deep(.el-radio-button__inner) { padding: 8px 14px; }
.mode-hint { display: flex; align-items: flex-start; gap: 6px; line-height: 1.6; margin-top: 8px; }
.mode-hint .el-icon { margin-top: 3px; flex-shrink: 0; }
:deep(.el-divider__text) { font-size: 13px; font-weight: 600; color: var(--dsj-text-2); background: #fff; }
</style>
