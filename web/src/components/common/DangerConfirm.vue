<template>
  <el-dialog
    :model-value="modelValue"
    :title="title"
    width="480px"
    :close-on-click-modal="false"
    append-to-body
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <el-alert v-if="warning" :title="warning" type="warning" :closable="false" show-icon class="mb-12" />
    <div class="ask">{{ message }}</div>
    <template v-if="requireText">
      <div class="form-hint mb-8">请输入 <span class="mono expect">{{ expectText }}</span> 以确认操作（不可撤销）</div>
      <el-input v-model="input" :placeholder="expectText" @keyup.enter="confirm" />
    </template>
    <template #footer>
      <el-button @click="close">取消</el-button>
      <el-button type="danger" :loading="loading" :disabled="requireText && input !== expectText" @click="confirm">
        {{ confirmText }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'

/**
 * 破坏性操作二次确认（docs/11 §4：删除数据源/用户等需输入名称确认）。
 * v-model 控制显隐；confirm 事件由调用方执行实际删除。
 */
const props = withDefaults(
  defineProps<{
    modelValue: boolean
    title?: string
    message?: string
    warning?: string
    /** 需要输入的名称（如用户名/数据源名）；不传则普通确认 */
    expectText?: string
    confirmText?: string
    loading?: boolean
  }>(),
  { title: '确认删除', message: '', warning: '', expectText: '', confirmText: '确认删除', loading: false },
)

const emit = defineEmits<{ 'update:modelValue': [boolean]; confirm: [] }>()

const input = ref('')
const requireText = ref(false)

watch(
  () => props.modelValue,
  (v) => {
    if (v) {
      input.value = ''
      requireText.value = !!props.expectText
    }
  },
)

function close() {
  emit('update:modelValue', false)
}
function confirm() {
  if (requireText.value && input.value !== props.expectText) return
  emit('confirm')
}
</script>

<style scoped>
.ask { font-size: 13px; color: var(--dsj-text-2); line-height: 22px; margin-bottom: 12px; }
.expect { color: var(--dsj-danger); font-weight: 600; }
</style>
