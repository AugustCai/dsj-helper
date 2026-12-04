<template>
  <el-dialog :model-value="modelValue" title="管理协作者" width="520px" @update:model-value="close" @open="loadUsers">
    <div class="members">
      <div v-if="members.length" class="member-list">
        <div v-for="m in members" :key="m.user_id ?? m.id" class="member">
          <UserAvatar :name="m.name || m.display_name" :size="26" />
          <div class="m-body">
            <div class="m-name">{{ m.name || m.display_name }}</div>
            <div class="text-3 m-role">{{ roleLabel(m.role) }}</div>
          </div>
          <el-tag v-if="m.role === 'owner' || isOwner(m)" size="small" type="primary" effect="plain">负责人</el-tag>
          <el-button v-else link type="danger" size="small" @click="remove(m)">移除</el-button>
        </div>
      </div>
      <EmptyState v-else description="暂无协作者，添加成员后他们可查看/编辑并收到通知" />
    </div>

    <div class="add">
      <el-select v-model="selected" multiple filterable placeholder="选择要添加的成员（可搜索）" style="flex: 1">
        <el-option v-for="u in candidates" :key="u.id" :label="u.display_name" :value="u.id">
          <div class="opt">
            <UserAvatar :name="u.display_name" :size="18" />
            <span>{{ u.display_name }}</span>
            <span class="text-3 opt-org">{{ u.org_name || u.username || '' }}</span>
          </div>
        </el-option>
      </el-select>
      <el-button type="primary" :loading="adding" :disabled="!selected.length" @click="add">添加</el-button>
    </div>
    <div class="text-3 tip">提示：组长/管理员编辑组员任务前需先加入为协作者，以保证编辑日志完整。</div>
  </el-dialog>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'

import { del, post } from '@/api/http'
import { fetchUserOptions, type UserOption } from '@/api/users'
import EmptyState from '@/components/common/EmptyState.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'

/**
 * 协作者管理：GET/POST/DELETE /tasks/{id}/members
 * - POST body: {user_ids: number[]}；DELETE /tasks/{id}/members/{user_id}
 */
const props = defineProps<{ modelValue: boolean; taskId?: number; members: any[]; ownerId?: number }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; changed: [] }>()

const users = ref<UserOption[]>([])
const selected = ref<number[]>([])
const adding = ref(false)

const existIds = computed(() => new Set(props.members.map((m) => m.user_id ?? m.id)))
const candidates = computed(() => users.value.filter((u) => !existIds.value.has(u.id)))

function close() {
  emit('update:modelValue', false)
}

function isOwner(m: any) {
  return props.ownerId && (m.user_id ?? m.id) === props.ownerId
}

function roleLabel(role?: string) {
  return { owner: '负责人', collaborator: '协作者', follower: '关注者', viewer: '只读' }[role || 'collaborator'] || '协作者'
}

async function loadUsers() {
  users.value = await fetchUserOptions()
}

async function add() {
  if (!props.taskId || !selected.value.length) return
  adding.value = true
  try {
    await post(`/tasks/${props.taskId}/members`, { user_ids: selected.value })
    selected.value = []
    ElMessage.success('已添加协作者')
    emit('changed')
  } catch {
    /* 拦截器已提示 */
  } finally {
    adding.value = false
  }
}

async function remove(m: any) {
  await del(`/tasks/${props.taskId}/members/${m.user_id ?? m.id}`)
  ElMessage.success('已移除')
  emit('changed')
}
</script>

<style scoped lang="scss">
.members { margin-bottom: 14px; max-height: 280px; overflow: auto; }
.member {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 4px;
  border-bottom: 1px solid #f1f3f6;
  .m-body { flex: 1; min-width: 0; }
  .m-name { font-size: 13px; }
  .m-role { font-size: 12px; }
}
.add { display: flex; gap: 8px; }
.opt { display: flex; align-items: center; gap: 6px; }
.opt-org { margin-left: auto; font-size: 12px; }
.tip { font-size: 12px; margin-top: 10px; }
</style>
