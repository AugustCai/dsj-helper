<template>
  <el-dialog :model-value="modelValue" :title="title" width="560px" append-to-body @update:model-value="close">
    <el-form ref="formRef" :model="form" :rules="rules" label-width="92px">
      <el-form-item label="处理说明" prop="content">
        <el-input
          v-model="form.content"
          type="textarea"
          :rows="5"
          :maxlength="5000"
          show-word-limit
          :placeholder="placeholder"
        />
      </el-form-item>

      <el-form-item label="截图">
        <div class="uploader">
          <el-upload
            :show-file-list="false"
            :auto-upload="false"
            accept="image/*"
            multiple
            :on-change="onPick"
          >
            <el-button size="small" :loading="uploading">
              <el-icon style="margin-right: 4px"><Picture /></el-icon>
              选择图片（最多 5 张）
            </el-button>
          </el-upload>
          <div v-if="images.length" class="thumbs">
            <div v-for="(f, i) in images" :key="f.id" class="thumb-wrap">
              <el-image :src="f.url" fit="cover" class="thumb" />
              <el-icon class="remove" @click="images.splice(i, 1)"><Close /></el-icon>
            </div>
          </div>
        </div>
        <div class="hint">截图可选；上传后可点击放大查看。</div>
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button @click="close">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submit">提交</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { Close, Picture } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import type { FormInstance, FormRules, UploadFile } from 'element-plus'
import { reactive, ref, watch } from 'vue'
import { post, upload } from '@/api/http'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    /** 提交 URL：默认「添加处理记录」`/tasks/{id}/progress`；也可传入 submit / confirm / reject 等 */
    url?: string
    title?: string
    placeholder?: string
    /** 字段名：progress 用 content，submit 用 summary，reject 用 reason */
    field?: 'content' | 'summary' | 'reason'
    required?: boolean
  }>(),
  {
    url: '',
    title: '添加处理记录',
    placeholder: '例如：已联系 DBA，等待授权…',
    field: 'content',
    required: true,
  },
)

const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void; (e: 'done', result: unknown): void }>()

const formRef = ref<FormInstance>()
const form = reactive({ content: '' })
const images = ref<Array<{ id: number; url: string }>>([])
const saving = ref(false)
const uploading = ref(false)

const rules: FormRules = {
  content: [{ required: props.required, message: '请填写说明', trigger: 'blur' }],
}

watch(
  () => props.modelValue,
  (v) => {
    if (v) {
      form.content = ''
      images.value = []
    }
  },
)

async function onPick(file: UploadFile) {
  if (!file.raw) return
  if (images.value.length >= 5) {
    ElMessage.warning('最多 5 张截图')
    return
  }
  uploading.value = true
  try {
    const res = await upload<{ id: number }>('/files', file.raw)
    images.value.push({ id: res.id, url: `/api/v1/files/${res.id}` })
  } catch {
    // http.ts 已 toast
  } finally {
    uploading.value = false
  }
}

async function submit() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    const payload: Record<string, unknown> = {
      [props.field]: form.content.trim(),
      file_ids: images.value.map((i) => i.id),
    }
    const res = await post(props.url, payload)
    emit('done', res)
    emit('update:modelValue', false)
  } catch {
    // http.ts 已 toast
  } finally {
    saving.value = false
  }
}

function close() {
  emit('update:modelValue', false)
}
</script>

<style scoped>
.uploader {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.thumbs {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.thumb-wrap {
  position: relative;
}

.thumb {
  width: 64px;
  height: 64px;
  border-radius: 4px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
}

.remove {
  position: absolute;
  top: -6px;
  right: -6px;
  background: var(--el-color-danger, #f56c6c);
  color: #fff;
  border-radius: 50%;
  padding: 2px;
  cursor: pointer;
  font-size: 12px;
}

.hint {
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
  line-height: 1.6;
}
</style>
