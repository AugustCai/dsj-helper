<template>
  <el-dialog v-model="visible" title="邀请成员" width="520px" @closed="reset">
    <div class="inv">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        :title="pendingHint"
      />
      <el-form label-width="86px" class="mt-12">
        <el-form-item label="选择成员" required>
          <el-select
            v-model="userIds"
            multiple
            filterable
            remote
            reserve-keyword
            :remote-method="searchUsers"
            :loading="userLoading"
            placeholder="输入姓名 / 用户名搜索"
            style="width: 100%"
          >
            <el-option v-for="u in users" :key="u.id" :label="`${u.display_name}${u.username ? `（${u.username}）` : ''}`" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="角色">
          <el-select v-model="role" style="width: 100%">
            <el-option v-for="r in roleOptions" :key="r.value" :label="r.label" :value="r.value">
              <div class="opt-row">
                <span>{{ r.label }}</span>
                <span class="opt-help">{{ r.help }}</span>
              </div>
            </el-option>
          </el-select>
          <div class="term-hint">{{ roleHelp }}</div>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="note" maxlength="100" placeholder="选填，会显示在待确认列表" />
        </el-form-item>
      </el-form>
    </div>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="submitting" :disabled="!userIds.length" @click="submit">邀请</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { errorMessage } from '@/api/http'
import { addMembers, type ProjectMemberRole } from '@/api/project'
import { fetchUserOptions, type UserOption } from '@/api/users'
import { PROJECT_MEMBER_ROLE } from '@/utils/constants'

/**
 * 邀请成员（docs/20 §4.4）。
 *
 * **拉人规则由后端决定**：负责人/专项管理员拉 → 直接 `active`；
 * **普通成员邀请 → `pending`**，需负责人确认才进文档库。前端文案必须如实说明，
 * 不能让普通成员以为"邀请完没生效"是 bug。
 */
const props = withDefaults(
  defineProps<{ modelValue: boolean; projectId: number; isManager: boolean; existingIds?: number[] }>(),
  { existingIds: () => [] },
)
const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void; (e: 'ok'): void }>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const users = ref<UserOption[]>([])
const userLoading = ref(false)
const userIds = ref<number[]>([])
const role = ref<ProjectMemberRole>('member')
const note = ref('')
const submitting = ref(false)

const roleOptions = computed(() => PROJECT_MEMBER_ROLE.filter((r) => r.value !== 'owner'))
const roleHelp = computed(() => PROJECT_MEMBER_ROLE.find((r) => r.value === role.value)?.help || '')
const pendingHint = computed(() =>
  props.isManager
    ? '你是专项负责人 / 管理员：被邀请人会直接成为成员（已加入），立即可以查看和上传文档。'
    : '普通成员邀请的成员需要负责人确认后才会生效（状态为「待确认」）。',
)

async function searchUsers(kw: string) {
  userLoading.value = true
  try {
    const list = await fetchUserOptions(kw || undefined)
    users.value = list.filter((u) => !props.existingIds.includes(u.id))
  } finally {
    userLoading.value = false
  }
}

watch(
  () => props.modelValue,
  (v) => {
    if (!v) return
    userIds.value = []
    note.value = ''
    role.value = 'member'
    void searchUsers('')
  },
)

async function submit() {
  if (!userIds.value.length) return
  submitting.value = true
  try {
    await addMembers(props.projectId, userIds.value, role.value, note.value.trim() || undefined)
    ElMessage.success(props.isManager ? '已加入专项' : '已发送加入申请（待负责人确认）')
    visible.value = false
    emit('ok')
  } catch (e) {
    ElMessage.error(`邀请失败：${errorMessage(e)}`)
  } finally {
    submitting.value = false
  }
}

function reset() {
  users.value = []
  userIds.value = []
  submitting.value = false
}
</script>

<style scoped>
.term-hint { font-size: 12px; color: var(--dsj-text-3); margin-top: 4px; }
</style>
