<template>
  <!--
    处理记录 / 流转动作的「说明 + 附件」弹窗（docs/18 §13.3 / 第 13 轮需求 1）。

    ⚠️ 第 13 轮改动：**「截图」→「附件」**。原来只允许 `accept="image/*"`、上限 5 张，
    实际运维场景里要传的是日志、SQL、Excel 导出、压测报告……只能截图既传不了也看不清。
    现在：任意文件、上限 `ATTACHMENT_LIMIT`（20 个）、图片仍可点开大图、其它文件走
    `AttachmentList` 的类型徽标 + 预览/下载（与问题描述 / 子任务附件同一套渲染）。
  -->
  <el-dialog :model-value="modelValue" :title="title" width="620px" append-to-body :before-close="beforeClose" @update:model-value="onVisibleChange">
    <el-form ref="formRef" :model="form" :rules="rules" label-width="92px">
      <el-form-item :label="fieldLabel" prop="content">
        <el-input
          v-model="form.content"
          type="textarea"
          :rows="5"
          :maxlength="5000"
          show-word-limit
          :placeholder="placeholder"
          @paste="onPasteImage"
        />
      </el-form-item>

      <!-- 附件：统一走 `AttachmentUploader`（点选 + **拖拽** + 上限 + 预览/删除，第 14 轮） -->
      <el-form-item label="附件">
        <AttachmentUploader
          ref="uploaderRef"
          v-model="fileIds"
          :files="files"
          :limit="ATTACHMENT_LIMIT.task"
          variant="thumb"
          hint="可点选 / 拖拽上传；截图也可以直接在说明框里 Ctrl+V 粘贴"
          @update:files="(v) => (files = v)"
        />
      </el-form-item>
      <!-- 动作的补充说明（如"接收后你将成为责任人"），放在按钮前让用户提交前就知道后果 -->
      <el-alert v-if="hint" :title="hint" type="info" :closable="false" show-icon class="action-hint" />
    </el-form>

    <template #footer>
      <el-button @click="requestClose">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submit">{{ confirmText || '提交' }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import type { FormInstance, FormRules } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'
import { post } from '@/api/http'
import AttachmentUploader from '@/components/task/AttachmentUploader.vue'
import type { AttachmentFile } from '@/components/task/AttachmentList.vue'
import { ATTACHMENT_LIMIT } from '@/utils/constants'
import { extractClipboardImages } from '@/utils/pasteImage'
import { useUnsavedGuard } from '@/utils/unsavedGuard'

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
    /** 说明字段的中文名（打回理由 / 停止原因…）；不传按 `field` 推断 */
    label?: string
    /** 提交按钮文案（默认为「提交」；如「接收」「确认完成」） */
    confirmText?: string
    /**
     * 额外随请求发送的字段（第 13 轮）：
     * 例如 `receive` 需要 `{receive_and_start: true}` —— 附件/说明与动作参数**一次**提交，
     * 而不是"先传附件再单独发动作"（那样网络上会有两步、第二步失败时附件已上传成孤儿）。
     */
    extra?: Record<string, unknown>
    /** 按钮下方的补充提示（可选，例如"接收后你将成为责任人"） */
    hint?: string
  }>(),
  {
    url: '',
    title: '添加处理记录',
    placeholder: '例如：已联系 DBA，等待授权…',
    field: 'content',
    required: true,
    label: '',
    confirmText: '',
    extra: () => ({}),
    hint: '',
  },
)

const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void; (e: 'done', result: unknown): void }>()

const formRef = ref<FormInstance>()
const form = reactive({ content: '' })
/** 已选附件（由 `AttachmentUploader` 维护并回写；提交时直接取这里） */
const files = ref<AttachmentFile[]>([])
const fileIds = ref<number[]>([])
const saving = ref(false)
/** 附件上传器（粘贴截图时调 `uploadFiles`） */
const uploaderRef = ref<InstanceType<typeof AttachmentUploader> | null>(null)

/** 说明框粘贴图片 → 直接上传进附件；纯文本粘贴不拦截 */
function onPasteImage(evt: ClipboardEvent) {
  const picked = extractClipboardImages(evt)
  if (!picked.length || !uploaderRef.value) return
  evt.preventDefault()
  void uploaderRef.value.uploadFiles(picked).then((n) => {
    if (n > 0) ElMessage.success(`已粘贴并上传 ${n} 张图片到附件`)
  })
}

/**
 * 未保存保护（与「新建运维任务」一致）：
 * 填了说明或传了附件后，误点遮罩 / ESC / × / 取消 → 提示「是否放弃未保存的内容？」；
 * 未编辑直接关闭不提示。受控组件（`:model-value`）用 `confirmClose()` 拦截关闭，不走 `before-close`。
 */
const guard = useUnsavedGuard({
  label: () => props.title || '添加处理记录',
  snapshot: () => ({ content: form.content, file_ids: fileIds.value }),
})

/** 说明字段的中文标签（F1：别让界面出现 `summary` / `reason` 这种代号） */
const fieldLabel = computed(() => {
  if (props.label) return props.label
  return { content: '处理说明', summary: '处理说明', reason: '理由' }[props.field] || '说明'
})

const rules: FormRules = {
  content: [{ required: props.required, message: `请填写${fieldLabel.value}`, trigger: 'blur' }],
}

// 每次打开都清空（附件与说明不跨次带入），清空后再拍干净基线
watch(
  () => props.modelValue,
  (v) => {
    if (v) {
      form.content = ''
      files.value = []
      fileIds.value = []
      void guard.markClean()
    }
  },
)

async function submit() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    // ⚠️ 顺序：先铺 extra（动作参数，如 receive_and_start），再写说明与附件 ——
    // 后写的字段优先，避免 extra 里意外带的 content/file_ids 覆盖用户在弹窗里填的内容。
    const payload: Record<string, unknown> = {
      ...props.extra,
      [props.field]: form.content.trim(),
      file_ids: fileIds.value,
    }
    const res = await post(props.url, payload)
    emit('done', res)
    // 提交成功：程序化关闭，跳过未保存提示
    emit('update:modelValue', false)
  } catch {
    // http.ts 已 toast
  } finally {
    saving.value = false
  }
}

/**
 * el-dialog 的 `before-close`：遮罩 / ESC / × 触发时先弹未保存确认，**主弹窗此时仍保持打开**。
 * 不能只靠 `@update:model-value`——el-dialog 没有 before-close 时会先把自己的内部 visible 置 false，
 * 确认框弹出来时主弹窗已关闭，点「取消」也回不来。
 */
async function beforeClose(done: () => void) {
  if (!(await guard.confirmClose())) return
  emit('update:modelValue', false)
  done()
}

/** 受控关闭：遮罩 / ESC / × 已由 beforeClose 拦截，这里只兜底（含 afterLeave 回传） */
function onVisibleChange(v: boolean) {
  if (v) {
    emit('update:modelValue', true)
    return
  }
  // ⚠️ el-dialog 在离场动画结束（afterLeave）时还会再 emit 一次 `update:modelValue(false)`：
  // 提交成功 / 程序化关闭时父组件早已把 modelValue 置为 false，这次回传不能当成"用户主动关闭"
  // 再走 confirmClose，否则提交记录后会误弹「放弃未保存内容」。
  if (!props.modelValue) return
  void requestClose()
}

async function requestClose() {
  if (!(await guard.confirmClose())) return
  emit('update:modelValue', false)
}
</script>

<style scoped>
/* 附件区的样式全部由 `AttachmentUploader` 自带，这里不再维护 .uploader / .hint */

/* 动作后果提示：位于提交按钮上方，与附件说明区分开 */
.action-hint {
  margin-top: 4px;
}

.action-hint :deep(.el-alert__title) {
  font-size: 12px;
  line-height: 1.6;
}
</style>
