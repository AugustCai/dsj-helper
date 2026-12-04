<template>
  <el-dialog
    :model-value="modelValue"
    title="从图片识别创建任务"
    width="920px"
    top="6vh"
    destroy-on-close
    @update:model-value="close"
  >
    <div class="tip">
      <el-icon><InfoFilled /></el-icon>
      支持聊天记录截图、报错截图、监控告警截图。识别出「反馈人 / 问题 / 反馈时间」，确认（可修改）后一键生成运维任务。
      <el-tag v-if="aiDisabled" size="small" type="warning" effect="plain" style="margin-left: 8px">
        AI 未启用：将只创建空表单，需手工填写
      </el-tag>
    </div>

    <el-row :gutter="16">
      <!-- 左：上传 -->
      <el-col :span="11">
        <el-upload
          v-model:file-list="fileList"
          drag
          multiple
          :limit="5"
          accept="image/png,image/jpeg,image/gif,image/webp"
          :http-request="doUpload"
          :on-remove="onRemove"
          :on-exceed="onExceed"
          list-type="picture-card"
          class="uploader"
        >
          <el-icon class="el-icon--upload"><UploadFilled /></el-icon>
          <div class="el-upload__text">拖拽图片到此处，或 <em>点击选择</em></div>
        </el-upload>
        <div class="text-3 hint">最多 5 张，单张 ≤ 10MB；聊天记录可直接一次选多张滚屏截图。</div>
        <el-input
          v-model="hint"
          type="textarea"
          :rows="2"
          maxlength="500"
          show-word-limit
          placeholder="补充说明（可选），如：这是交易群今天的聊天记录"
          style="margin-top: 10px"
        />
        <el-button
          type="primary"
          :loading="recognizing"
          :disabled="!uploadedIds.length"
          style="margin-top: 10px; width: 100%"
          @click="recognize"
        >
          {{ recognized ? '重新识别' : '开始识别' }}
        </el-button>
      </el-col>

      <!-- 右：识别结果 -->
      <el-col :span="13">
        <div v-if="!recognized" class="placeholder card-inner">
          <el-empty description="上传图片后点击「开始识别」" :image-size="70" />
        </div>
        <template v-else>
          <el-alert
            v-if="result?.needs_manual"
            type="warning"
            :closable="false"
            show-icon
            :title="result?.notice"
            style="margin-bottom: 12px"
          />
          <el-alert
            v-else-if="result?.degraded"
            type="warning"
            :closable="false"
            show-icon
            :title="result?.notice"
            style="margin-bottom: 12px"
          />
          <div v-else class="recognized-bar">
            <el-icon color="#16A34A"><CircleCheck /></el-icon>
            <span>识别完成</span>
            <el-tag size="small" effect="plain" type="info">{{ kindLabel }}</el-tag>
            <el-tag v-if="confidence" size="small" effect="plain">置信度 {{ (confidence * 100).toFixed(0) }}%</el-tag>
          </div>

          <el-form ref="formRef" :model="form" label-width="86px" size="default">
            <el-form-item label="标题" prop="title" required>
              <el-input v-model="form.title" maxlength="255" show-word-limit />
            </el-form-item>
            <el-row :gutter="8">
              <el-col :span="12">
                <el-form-item label="反馈人">
                  <el-input v-model="form.reporter" placeholder="图片里识别到的反馈人" maxlength="64" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="反馈时间">
                  <el-input v-model="form.reported_at" placeholder="如 2026-12-04 09:30" maxlength="32" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-form-item label="问题摘要">
              <el-input v-model="form.problem" maxlength="255" />
            </el-form-item>
            <el-form-item label="详细经过">
              <el-input v-model="form.detail" type="textarea" :rows="4" maxlength="4000" />
            </el-form-item>
            <el-row :gutter="8">
              <el-col :span="12">
                <el-form-item label="问题分类">
                  <el-select v-model="form.category" style="width: 100%">
                    <el-option v-for="c in CATEGORIES" :key="c.value" :label="c.label" :value="c.value" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="优先级">
                  <el-radio-group v-model="form.priority">
                    <el-radio-button v-for="p in SEVERITIES" :key="p" :value="p">{{ p }}</el-radio-button>
                  </el-radio-group>
                </el-form-item>
              </el-col>
            </el-row>
            <el-form-item label="涉及资源">
              <el-select
                v-model="form.related_tables"
                multiple
                filterable
                allow-create
                default-first-option
                placeholder="图片里识别到的表，可手工补充"
                style="width: 100%"
              >
                <el-option v-for="t in form.related_tables" :key="t" :label="t" :value="t" />
              </el-select>
            </el-form-item>
            <el-form-item label="期望结果">
              <el-input v-model="form.expected" maxlength="255" placeholder="如：10 点前恢复" />
            </el-form-item>
            <el-form-item label="关联资源">
              <el-select
                v-model="form.resource_id"
                clearable
                filterable
                remote
                :remote-method="searchResources"
                :loading="resLoading"
                placeholder="可选：关联到资源台账中的表"
                style="width: 100%"
              >
                <el-option v-for="r in resourceOptions" :key="r.id" :label="r.label" :value="r.id" />
              </el-select>
            </el-form-item>
            <el-form-item label="AI 润色">
              <el-switch v-model="form.ai_polish" :disabled="aiDisabled" />
              <span class="text-3" style="margin-left: 8px">把识别结果整理成「起因/经过/结果」定式正文（不可用时自动用模板）</span>
            </el-form-item>
          </el-form>
        </template>
      </el-col>
    </el-row>

    <template #footer>
      <el-button @click="close">取消</el-button>
      <el-button v-if="!recognized" disabled>请先识别</el-button>
      <el-button v-else type="primary" :loading="creating" @click="createTask">创建任务</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { CircleCheck, InfoFilled, UploadFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'

import { get, http, post } from '@/api/http'
import { SEVERITIES } from '@/utils/constants'

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; created: [number] }>()
const router = useRouter()

const CATEGORIES = [
  { value: 'data_missing', label: '数据缺失' },
  { value: 'data_wrong', label: '数据错误' },
  { value: 'data_delay', label: '数据延迟' },
  { value: 'job_failed', label: '任务失败' },
  { value: 'perf', label: '性能问题' },
  { value: 'permission', label: '权限问题' },
  { value: 'other', label: '其他' },
]
const KIND_LABELS: Record<string, string> = {
  chat: '聊天记录',
  error_screenshot: '报错截图',
  monitor: '监控告警',
  table: '数据表格',
  other: '其他图片',
}

const fileList = ref<any[]>([])
const uploadedIds = ref<number[]>([])
const hint = ref('')
const recognizing = ref(false)
const creating = ref(false)
const recognized = ref(false)
const result = ref<any>(null)
const aiDisabled = ref(false)
const resLoading = ref(false)
const resourceOptions = ref<{ id: number; label: string }[]>([])
const formRef = ref()

const form = reactive<any>({})
const kindLabel = computed(() => KIND_LABELS[result.value?.info?.kind] || '图片')
const confidence = computed(() => Number(result.value?.info?.confidence || 0))

function close() {
  emit('update:modelValue', false)
}

/** 自定义上传：走统一的 /files 接口，拿到 file_id */
async function doUpload(options: any) {
  const fd = new FormData()
  fd.append('file', options.file)
  try {
    const resp = await http.post('/files', fd, { headers: { 'Content-Type': 'multipart/form-data' } })
    uploadedIds.value.push(resp.data.id)
    options.onSuccess?.(resp.data)
  } catch (e) {
    options.onError?.(e)
  }
}

function onRemove(file: any) {
  const id = file?.response?.id
  if (id) uploadedIds.value = uploadedIds.value.filter((x) => x !== id)
}

function onExceed() {
  ElMessage.warning('最多上传 5 张图片')
}

function resetFormFromInfo(info: any, title: string) {
  Object.assign(form, {
    title: title || '',
    reporter: info.reporter || '',
    reported_at: info.reported_at || '',
    problem: info.problem || '',
    detail: info.detail || '',
    category: info.category || 'other',
    priority: info.priority || 'P2',
    related_tables: [...(info.related_tables || [])],
    expected: info.expected || '',
    resource_id: null,
    ai_polish: true,
  })
}

async function recognize() {
  if (!uploadedIds.value.length) return ElMessage.warning('请先上传图片')
  recognizing.value = true
  try {
    const res = await post<any>('/tasks/recognize-image', {
      file_ids: uploadedIds.value.slice(0, 5),
      hint: hint.value || null,
    })
    result.value = res
    aiDisabled.value = !!res.needs_manual
    if (res.needs_manual) form.ai_polish = false
    resetFormFromInfo(res.info || {}, res.title)
    recognized.value = true
    if (res.needs_manual) {
      ElMessage.warning('AI 不可用，请手工填写反馈人 / 问题 / 时间')
    } else {
      ElMessage.success('识别完成，请核对后创建任务')
    }
  } catch {
    /* 错误已由拦截器提示 */
  } finally {
    recognizing.value = false
  }
}

async function searchResources(kw: string) {
  resLoading.value = true
  try {
    const res = await get<any>('/resources', { keyword: kw, page: 1, page_size: 20 }, true).catch(() => ({ items: [] }))
    resourceOptions.value = (res.items || []).map((r: any) => ({
      id: r.id,
      label: `${r.schema_name ? r.schema_name + '.' : ''}${r.object_name}`,
    }))
  } finally {
    resLoading.value = false
  }
}

async function createTask() {
  if (!form.title?.trim()) return ElMessage.warning('请填写标题')
  creating.value = true
  try {
    const payload = {
      title: form.title,
      file_ids: uploadedIds.value.slice(0, 5),
      priority: form.priority,
      resource_id: form.resource_id,
      ai_polish: form.ai_polish,
      info: {
        kind: result.value?.info?.kind || 'other',
        reporter: form.reporter,
        reported_at: form.reported_at,
        problem: form.problem,
        detail: form.detail,
        category: form.category,
        priority: form.priority,
        related_tables: form.related_tables,
        expected: form.expected,
        confidence: confidence.value,
      },
    }
    const res = await post<any>('/tasks/from-image', payload)
    ElMessage.success(`任务已创建：${res.task_no}`)
    emit('created', res.id)
    close()
    router.push(`/task/${res.id}`)
  } catch {
    /* 错误已由拦截器提示 */
  } finally {
    creating.value = false
  }
}

function resetAll() {
  fileList.value = []
  uploadedIds.value = []
  hint.value = ''
  recognized.value = false
  result.value = null
  Object.keys(form).forEach((k) => delete form[k])
}
</script>

<style scoped lang="scss">
.tip {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--dsj-text-2);
  font-size: 13px;
  background: #f6f8fc;
  border-radius: 6px;
  padding: 8px 12px;
  margin-bottom: 12px;
}
.uploader :deep(.el-upload--picture-card) { width: 104px; height: 104px; }
.uploader :deep(.el-upload-list--picture-card .el-upload-list__item) { width: 104px; height: 104px; }
.hint { font-size: 12px; margin-top: 6px; }
.placeholder { display: flex; align-items: center; justify-content: center; min-height: 380px; }
.card-inner { border: 1px dashed var(--dsj-border); border-radius: 8px; }
.recognized-bar { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; color: var(--dsj-success); font-size: 13px; }
</style>
