<template>
  <!-- 新建文件夹 / 重命名为文件夹（同一个弹窗，标题与初始值不同） -->
  <el-dialog v-model="visible" :title="mode === 'create' ? '新建文件夹' : '重命名文件夹'" width="420px" @closed="reset">
    <el-form @submit.prevent>
      <el-form-item label="上级文件夹">
        <span class="text-2">{{ parentName || '全部文件（根目录）' }}</span>
      </el-form-item>
      <el-form-item label="名称" required>
        <el-input
          ref="inputRef"
          v-model="name"
          maxlength="100"
          show-word-limit
          placeholder="例如：01-设计"
          @keyup.enter="submit"
        />
        <div class="term-hint">同层不能重名；最多 5 层、500 个文件夹</div>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="submitting" :disabled="!name.trim()" @click="submit">确定</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, nextTick, ref, watch } from 'vue'

import { errorMessage } from '@/api/http'
import { createFolder, updateFolder, type ProjectFolder, type ProjectFolderNode } from '@/api/project'

/**
 * 文件夹「新建 / 重命名」弹窗。
 *
 * 只做一件事：收名字 → 调 `createFolder` / `updateFolder` → 抛 `ok` 让父页面刷树。
 * 失败文案由 `errorMessage` 统一取出（后端 `NAME_CONFLICT` / `FOLDER_TOO_DEEP` 都有明确 message）。
 */
const props = defineProps<{
  modelValue: boolean
  mode: 'create' | 'rename'
  projectId: number
  /** 新建时的上级（null = 根） */
  parent?: ProjectFolderNode | null
  /** 重命名时的目标文件夹 */
  folder?: ProjectFolder | null
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'ok'): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})
const name = ref('')
const submitting = ref(false)
const inputRef = ref<{ focus: () => void } | null>(null)

const parentName = computed(() => (props.mode === 'create' ? props.parent?.name || '' : props.folder?.name || ''))

watch(
  () => props.modelValue,
  (v) => {
    if (!v) return
    name.value = props.mode === 'rename' ? props.folder?.name || '' : ''
    void nextTick(() => inputRef.value?.focus())
  },
)

function reset() {
  name.value = ''
  submitting.value = false
}

async function submit() {
  const n = name.value.trim()
  if (!n) return
  submitting.value = true
  try {
    if (props.mode === 'create') {
      await createFolder(props.projectId, { name: n, parent_id: props.parent ? props.parent.id : null })
      ElMessage.success(`已创建文件夹「${n}」`)
    } else if (props.folder) {
      if (n === props.folder.name) {
        visible.value = false
        return
      }
      await updateFolder(props.folder.id, { name: n })
      ElMessage.success('已重命名')
    }
    visible.value = false
    emit('ok')
  } catch (e) {
    ElMessage.error(`操作失败：${errorMessage(e)}`)
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.term-hint { font-size: 12px; color: var(--dsj-text-3); margin-top: 4px; }
</style>
