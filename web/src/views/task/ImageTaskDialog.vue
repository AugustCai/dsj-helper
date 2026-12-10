<template>
  <el-dialog
    :model-value="modelValue"
    title="从图片识别创建任务"
    width="1080px"
    top="5vh"
    destroy-on-close
    class="image-task-dialog"
    @update:model-value="close"
  >
    <div class="tip">
      <el-icon><InfoFilled /></el-icon>
      <span>
        支持聊天记录截图、报错截图、监控告警截图。识别出「反馈人 / 问题 / 反馈时间」，确认（可修改）后一键生成运维任务。
      </span>
      <el-tag v-if="aiDisabled" size="small" type="warning" effect="plain" class="tip-tag">
        AI 未启用：将只创建空表单，需手工填写
      </el-tag>
    </div>

    <!-- ========== 第一步：上传（独占整行，最多 5 张） ========== -->
    <div class="upload-zone">
      <div class="upload-head">
        <div class="upload-title">
          上传截图
          <span class="count" :class="{ full: atLimit }">{{ fileList.length }} / 5</span>
        </div>
        <span class="upload-sub">
          {{ atLimit ? '已达上限，移除后可重新选择' : '可一次选择多张（滚屏截图可连续截取后一并上传），单张 ≤ 20MB' }}
        </span>
      </div>

      <el-upload
        v-model:file-list="fileList"
        drag
        multiple
        :limit="MAX_IMAGES"
        :auto-upload="true"
        accept="image/png,image/jpeg,image/gif,image/webp"
        :http-request="doUpload"
        :on-remove="onRemove"
        :on-exceed="onExceed"
        list-type="picture-card"
        class="uploader"
      >
        <div class="upload-slot">
          <el-icon class="upload-icon"><Plus /></el-icon>
          <span class="upload-slot-text">选择图片</span>
        </div>
      </el-upload>
    </div>

    <el-input
      v-model="hint"
      type="textarea"
      :rows="2"
      maxlength="500"
      show-word-limit
      placeholder="补充说明（可选），如：这是交易群今天的聊天记录，缺数从第三个截图开始"
      class="hint-input"
    />
    <div class="step-actions">
      <el-button type="primary" :loading="recognizing" :disabled="!uploadedIds.length" @click="recognize">
        {{ recognized ? '重新识别' : '开始识别（AI 解析图片）' }}
      </el-button>
      <span v-if="!uploadedIds.length" class="form-hint">先上传至少 1 张图片</span>
      <span v-else class="form-hint">已上传 {{ uploadedIds.length }} 张，识别约需 5~15 秒</span>
    </div>

    <!-- ========== 第二步：确认识别结果 ========== -->
    <template v-if="recognized">
      <el-divider content-position="left">核对识别结果</el-divider>
      <el-alert
        v-if="result?.needs_manual"
        type="warning"
        :closable="false"
        show-icon
        :title="result?.notice"
        class="mb-12"
      />
      <el-alert
        v-else-if="result?.degraded"
        type="warning"
        :closable="false"
        show-icon
        :title="result?.notice"
        class="mb-12"
      />
      <div v-else class="recognized-bar">
        <el-icon color="#16A34A"><CircleCheck /></el-icon>
        <span>识别完成</span>
        <el-tag size="small" effect="plain" type="info">{{ kindLabel }}</el-tag>
        <el-tag v-if="confidence" size="small" effect="plain">置信度 {{ (confidence * 100).toFixed(0) }}%</el-tag>
      </div>

      <el-form ref="formRef" :model="form" label-width="86px" size="default" class="recog-form">
        <el-form-item label="标题" prop="title" required>
          <el-input v-model="form.title" maxlength="255" show-word-limit />
        </el-form-item>
        <!-- 反馈人结构化（docs/18 §4.6）：三方人员无账号，自由输入即可 -->
        <el-row :gutter="8">
          <el-col :span="8">
            <el-form-item label="反馈人" required>
              <el-input v-model="form.reporter" placeholder="图片里识别到的反馈人，识别不到请手填" maxlength="64" />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="所属">
              <el-input v-model="form.reporter_org" placeholder="如：交易组（可选）" maxlength="128" />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="反馈时间">
              <el-input v-model="form.reported_at" placeholder="如 2026-12-04 09:30" maxlength="32" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="联系方式">
          <el-input v-model="form.reporter_contact" placeholder="电话 / 企微群名（可选）" maxlength="128" />
        </el-form-item>
        <el-form-item label="问题摘要">
          <el-input v-model="form.problem" maxlength="255" />
        </el-form-item>
        <el-form-item label="详细经过">
          <el-input v-model="form.detail" type="textarea" :rows="4" maxlength="4000" />
        </el-form-item>
        <el-row :gutter="8">
          <el-col :span="12">
            <el-form-item label="任务分类" required>
              <!-- docs/22 §5.2：图片识别建单同样要选任务分类（必填，两级），默认「运维任务 / 其他工作」 -->
              <el-cascader
                v-model="form.category_id"
                :options="categoryCascaderOptions"
                :props="CASCADER_PROPS"
          popper-class="cat-cascader-popper"
                filterable
                :loading="catLoading"
                placeholder="运维任务 / 专项任务 → 具体分类"
                style="width: 100%"
              >
                <template #default="{ data }">
                  <div class="cascader-opt">
                    <span class="co-label">{{ data.label }}</span>
                    <span v-if="data.description" class="co-help">{{ data.description }}</span>
                  </div>
                </template>
              </el-cascader>
              <div class="form-hint term-hint">
                <el-icon><InfoFilled /></el-icon>
                <span>识别结果只是辅助，分类决定这条任务按哪套模板与流程走，请确认</span>
              </div>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="优先级">
              <!-- P1P2P3 必须带中文与说明，否则新用户不知道选哪个 -->
              <el-radio-group v-model="form.priority">
                <el-radio-button v-for="p in SEVERITY_OPTIONS" :key="p.value" :value="p.value">{{ p.label }}</el-radio-button>
              </el-radio-group>
              <div class="form-hint term-hint">
                <el-icon><InfoFilled /></el-icon>
                <span>{{ SEVERITY_HELP[form.priority] }}</span>
              </div>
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
            <el-form-item label="由我负责处理">
              <el-switch v-model="form.receive_by_self" />
              <span class="text-3" style="margin-left: 8px">
                {{ form.receive_by_self ? '创建后我即接收人，可直接派发或处理' : '不勾选 → 落到「待接收」，等待他人认领' }}
              </span>
            </el-form-item>
            <el-form-item label="AI 润色">
              <el-switch v-model="form.ai_polish" :disabled="aiDisabled" />
              <span class="text-3" style="margin-left: 8px">把识别结果整理成「起因/经过/结果」定式正文（不可用时自动用模板）</span>
            </el-form-item>
          </el-form>
    </template>

    <template #footer>
      <el-button @click="close">取消</el-button>
      <el-button v-if="!recognized" disabled>请先识别</el-button>
      <el-button v-else type="primary" :loading="creating" @click="createTask">创建任务</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { CircleCheck, InfoFilled, Plus } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'

import { get, http, post } from '@/api/http'
import { listTaskCategories, type TaskCategory } from '@/api/taskCategory'
import { SEVERITY_HELP, SEVERITY_OPTIONS, TASK_CATEGORY_TYPE_OPTIONS } from '@/utils/constants'

/** 单次识别的图片上限（与后端 /tasks/recognize-image 的 5 张限制一致） */
const MAX_IMAGES = 5

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; created: [number] }>()
const router = useRouter()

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
/** 是否已达 5 张上限（用于提示文案与视觉反馈） */
const atLimit = computed(() => fileList.value.length >= MAX_IMAGES)

/* ------------------------------------------------ 任务分类（docs/22 §5.2：必填，替换旧的「问题分类」） */
const categoryOptions = ref<TaskCategory[]>([])
const catLoading = ref(false)
const CASCADER_PROPS = { expandTrigger: 'hover', emitPath: true, checkStrictly: true } as const

const categoryCascaderOptions = computed(() =>
  TASK_CATEGORY_TYPE_OPTIONS.map((t) => ({
    value: t.value,
    label: t.label,
    description: t.help,
    children: categoryOptions.value
      .filter((c) => c.task_type === t.value)
      .map((c) => ({
        value: c.id,
        label: c.name,
        description: c.description || '',
        disabled: !c.enabled,
      })),
  })),
)

async function loadCategories() {
  catLoading.value = true
  try {
    const list = await listTaskCategories({ include_disabled: true }).catch(() => [] as TaskCategory[])
    categoryOptions.value = Array.isArray(list) ? list : ((list as any)?.items || [])
  } finally {
    catLoading.value = false
  }
}

/** 默认「运维任务 / 其他工作」（没有就取第一个启用的运维分类） */
function defaultCategoryPath(): (string | number)[] {
  const ops = categoryOptions.value.filter((c) => c.task_type === 'ops' && c.enabled)
  const cat = ops.find((c) => c.code === 'ops_other') || ops[0]
  return cat ? [cat.task_type, cat.id] : []
}

/** cascader 值 → 具体分类 id（只选到一级时返回 null） */
function pickCategoryId(v: any): number | null {
  if (!Array.isArray(v) || v.length < 2) {
    if (typeof v === 'number') return v
    if (typeof v === 'string' && /^\d+$/.test(v)) return Number(v)
    return null
  }
  const last = v[v.length - 1]
  return typeof last === 'number' || /^\d+$/.test(String(last)) ? Number(last) : null
}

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
  ElMessage.warning(`最多上传 ${MAX_IMAGES} 张图片，请先移除不用的再添加`)
}

function resetFormFromInfo(info: any, title: string) {
  Object.assign(form, {
    title: title || '',
    reporter: info.reporter || '',
    reporter_org: info.reporter_org || '',
    reporter_contact: info.reporter_contact || '',
    receive_by_self: true,
    reported_at: info.reported_at || '',
    problem: info.problem || '',
    detail: info.detail || '',
    // docs/22 §5.2：图片识别建单默认「运维任务 / 其他工作」，不再有旧的 7 值「问题分类」
    category_id: defaultCategoryPath(),
    priority: info.priority || 'P2',
    related_tables: [...(info.related_tables || [])],
    expected: info.expected || '',
    resource_id: null,
    ai_polish: true,
  })
}

async function recognize() {
  if (!uploadedIds.value.length) return ElMessage.warning('请先上传图片')
  // 分类还没拉到时先补一次（弹窗 destroy-on-close，每次打开都要重新拉）
  if (!categoryOptions.value.length) await loadCategories()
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
  const categoryId = pickCategoryId(form.category_id)
  if (!categoryId) return ElMessage.warning('请选择任务分类（要到具体分类，一级只是分组）')
  creating.value = true
  try {
    const payload = {
      title: form.title,
      // docs/22 §4.4：图片识别建单 `category_id` 必填，去掉 `template_code`
      category_id: categoryId,
      task_type: 'ops',
      receive_by_self: form.receive_by_self,
      reporter_org: form.reporter_org || undefined,
      reporter_contact: form.reporter_contact || undefined,
      file_ids: uploadedIds.value.slice(0, 5),
      priority: form.priority,
      resource_id: form.resource_id,
      ai_polish: form.ai_polish,
      info: {
        kind: result.value?.info?.kind || 'other',
        reporter: form.reporter,
        reporter_org: form.reporter_org,
        reporter_contact: form.reporter_contact,
        reported_at: form.reported_at,
        problem: form.problem,
        detail: form.detail,
        category_id: categoryId,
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

onMounted(loadCategories)
</script>

<style scoped lang="scss">
.tip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  color: var(--dsj-text-2);
  font-size: 13px;
  background: #f6f8fc;
  border-radius: 6px;
  padding: 8px 12px;
  margin-bottom: 14px;
}
.tip-tag { margin-left: 8px; }

/* ---------- 上传区：独占整行，固定 5 个槽位 ---------- */
.upload-zone {
  border: 1px solid var(--dsj-border-soft);
  border-radius: 8px;
  padding: 12px 14px 14px;
  background: #fbfcfe;
}
.upload-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}
.upload-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--dsj-text-1);
}
.count {
  display: inline-block;
  margin-left: 8px;
  padding: 0 8px;
  border-radius: 10px;
  background: var(--dsj-primary-soft, #eef3ff);
  color: var(--dsj-primary, #2f6bff);
  font-size: 12px;
  font-weight: 500;
  &.full {
    background: #fff4e5;
    color: #d97706;
  }
}
.upload-sub { font-size: 12px; color: var(--dsj-text-3); }

/* 上传槽：宽 132px，5 个正好一行铺满 1080 宽的弹窗内区 */
.uploader {
  :deep(.el-upload--picture-card),
  :deep(.el-upload-list--picture-card .el-upload-list__item) {
    width: 132px;
    height: 132px;
    margin: 0 10px 10px 0;
    border-radius: 8px;
  }
  :deep(.el-upload--picture-card) {
    border: 1px dashed var(--dsj-border);
    background: #fff;
    transition: border-color 0.2s;
    &:hover {
      border-color: var(--dsj-primary, #2f6bff);
    }
  }
  :deep(.el-upload-list--picture-card .el-upload-list__item-thumbnail) {
    object-fit: cover;
  }
}
.upload-slot {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  height: 100%;
}
.upload-icon { font-size: 24px; color: var(--dsj-text-3); }
.upload-slot-text { font-size: 12px; color: var(--dsj-text-3); }

.hint-input { margin-top: 12px; }
.step-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 10px;
}

/* ---------- 识别结果 ---------- */
.recog-form { margin-top: 4px; }

/* 级联选项：纵向两行（分类名 + 说明），块级 + 省略。
 * ⚠️ 不要用全局 `.opt-row` / `.opt-help`：说明是长句，横向 flex + nowrap 会把
 * 级联面板撑出弹窗（v1.14 实测「任务分类显示超出弹窗」的根因）。 */
.cascader-opt {
  display: block;
  width: 100%;
  min-width: 0;
  line-height: 1.35;
}
.cascader-opt .co-label {
  display: block;
  font-size: 13px;
  color: var(--dsj-text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cascader-opt .co-help {
  display: block;
  font-size: 11px;
  line-height: 1.3;
  color: var(--dsj-text-3);
  /* 必须允许换行：nowrap 会让节点最小宽度 = 整句长度，把级联面板顶出弹窗（v1.14） */
  white-space: normal;
  word-break: break-word;
}

/* 级联面板兜底约束（popper 挂在 body 上，必须 :global）。
 * 列的宽度由节点「最小内容宽度」决定，只改外层 min-width 无效 —— 真正的修法是
 * `.co-help` 允许换行；这里再给单列一个上限，保证任何长度的分类说明都不溢出弹窗。 */
:global(.cat-cascader-popper) {
  /* 用 Sass 插值包住 min()：否则 Sass 会把它当内置函数解析并报 unmatched ")" */
  max-width: #{min(460px, calc(100vw - 32px))};
}
:global(.cat-cascader-popper .el-cascader-menu) {
  max-width: 240px;
}
.recognized-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  color: var(--dsj-success);
  font-size: 13px;
}
.mb-12 { margin-bottom: 12px; }
</style>
