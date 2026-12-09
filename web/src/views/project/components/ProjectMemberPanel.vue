<template>
  <div class="member-panel">
    <div class="card-head">
      <h3 class="card-title">
        成员
        <span class="text-3 text-12">
          {{ activeCount }} 人已加入
          <template v-if="(counts.pending ?? pending.length) > 0"> · {{ counts.pending ?? pending.length }} 人待确认</template>
        </span>
      </h3>
      <div class="head-extra">
        <el-button :icon="Refresh" size="small" :loading="loading" @click="load">刷新</el-button>
        <el-button v-if="canInvite" type="primary" size="small" :icon="Plus" @click="emit('invite')">邀请成员</el-button>
      </div>
    </div>

    <!-- 待确认：负责人/管理员才能操作 -->
    <div v-if="pending.length" class="pending-block">
      <div class="pending-title"><el-icon><Bell /></el-icon> 待确认（{{ pending.length }}）</div>
      <div v-for="m in pending" :key="m.user_id" class="pending-row">
        <UserAvatar :name="nameOf(m)" :size="26" />
        <div class="pr-main">
          <span class="pr-name">{{ nameOf(m) }}</span>
          <span class="text-3 text-12">
            由 {{ m.invited_by_name || '成员' }} 邀请 · <RelativeTime :value="m.joined_at" />
            <template v-if="m.note"> · 备注：{{ m.note }}</template>
          </span>
        </div>
        <el-tag size="small" type="warning" effect="plain">{{ roleLabel(m.role) }}</el-tag>
        <div class="spacer" />
        <template v-if="canManage">
          <el-button size="small" type="primary" @click="onConfirm(m)">确认</el-button>
          <el-button size="small" @click="onReject(m)">拒绝</el-button>
        </template>
        <span v-else class="text-3 text-12">等待负责人确认</span>
      </div>
    </div>

    <el-table :data="active" v-loading="loading" size="default" row-key="user_id" style="width: 100%">
      <el-table-column label="成员" min-width="200">
        <template #default="{ row }">
          <div class="who">
            <UserAvatar :name="nameOf(row)" :size="26" />
            <span class="ellipsis">{{ nameOf(row) }}</span>
            <span v-if="row.user_id === ownerId" class="owner-flag">负责人</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="角色" width="150">
        <template #default="{ row }">
          <el-tooltip v-if="roleHelp(row.role)" v-bind="TOOLTIP_DENSE" :content="roleHelp(row.role)" placement="top">
            <el-tag size="small" :type="roleType(row.role)" effect="plain">{{ roleLabel(row.role) }}</el-tag>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column label="加入时间" width="140">
        <template #default="{ row }"><RelativeTime :value="row.joined_at" /></template>
      </el-table-column>
      <el-table-column label="邀请人" width="120">
        <template #default="{ row }">{{ row.invited_by_name || '—' }}</template>
      </el-table-column>
      <el-table-column v-if="canManage" label="操作" width="170" fixed="right">
        <template #default="{ row }">
          <div v-if="row.user_id !== ownerId" class="row-ops">
            <el-dropdown trigger="click" @command="(r: string) => onChangeRole(row, r as ProjectMemberRole)">
              <el-link :underline="false">改角色</el-link>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item v-for="r in roleOptions" :key="r.value" :command="r.value" :disabled="r.value === row.role">
                    {{ r.label }}
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
            <el-link type="danger" :underline="false" @click="onRemove(row)">移出</el-link>
          </div>
          <span v-else class="text-3 text-12">负责人不可移出</span>
        </template>
      </el-table-column>
      <template #empty>
        <EmptyState description="还没有成员" />
      </template>
    </el-table>

    <div class="mp-foot text-3 text-12">
      说明：成员可以上传与编辑文档；「只读成员」只能查看与下载。成员是否能看到任务由任务参与关系决定，
      与是否为专项成员无关（任务只对参与人可见）。
    </div>
  </div>
</template>

<script setup lang="ts">
import { Bell, Plus, Refresh } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { errorMessage } from '@/api/http'
import {
  confirmMember,
  listMembers,
  removeMember,
  updateMember,
  type ProjectMember,
  type ProjectMemberRole,
} from '@/api/project'
import EmptyState from '@/components/common/EmptyState.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { PROJECT_MEMBER_ROLE } from '@/utils/constants'
import { TOOLTIP_DENSE } from '@/utils/tooltip'

/**
 * 成员管理（docs/20 §9.2 / §4.4）。
 *
 * - 列表含 `pending`（普通成员邀请的加入申请），负责人/管理员可「确认 / 拒绝」；
 * - 角色修改与移出都走 `updateMember` / `removeMember`（软移出 `status=left`，不删记录，其上传的文档保留）；
 * - **负责人行不可改角色、不可移出**（后端 409，前端直接不显示按钮，避免"点了报错"）。
 */
const props = defineProps<{
  projectId: number
  ownerId?: number | null
  canManage?: boolean
  canInvite?: boolean
}>()
const emit = defineEmits<{ (e: 'invite'): void; (e: 'changed'): void }>()

const loading = ref(false)
const members = ref<ProjectMember[]>([])
const roleOptions = computed(() => PROJECT_MEMBER_ROLE.filter((r) => r.value !== 'owner'))

const counts = ref<{ active?: number; pending?: number; left?: number; total?: number }>({})
const active = computed(() => members.value.filter((m) => m.status === 'active'))
const pending = computed(() => members.value.filter((m) => m.status === 'pending'))
const activeCount = computed(() => counts.value.active ?? active.value.length)

/** `el-table` 插槽的 row 类型是 `DefaultRow`，这里收成宽松视图（展示层不需要强类型） */
type MemberRow = Partial<ProjectMember>

function nameOf(m: MemberRow) {
  return m.display_name || m.username || `用户${m.user_id}`
}
function roleLabel(role: string) {
  return PROJECT_MEMBER_ROLE.find((r) => r.value === role)?.label || role
}
function roleHelp(role: string) {
  return PROJECT_MEMBER_ROLE.find((r) => r.value === role)?.help || ''
}
function roleType(role: string): 'danger' | 'warning' | 'primary' | 'info' {
  const t = PROJECT_MEMBER_ROLE.find((r) => r.value === role)?.type
  return (t as 'danger' | 'warning' | 'primary' | 'info') || 'info'
}

/**
 * 成员列表。
 *
 * 契约写的是裸数组 `ProjectMember[]`，但**后端实际返回 `{items, counts, project_id, demote_invite}`**
 * （见 router_member.`list_members`）。接口比契约多包了一层，前端必须两种都认——
 * 否则 `members.filter is not a function` 会把整个成员 tab 打成空白。
 */
async function load() {
  loading.value = true
  try {
    const res = (await listMembers(props.projectId)) as unknown as
      | ProjectMember[]
      | { items?: ProjectMember[]; counts?: { active?: number; pending?: number; left?: number; total?: number } }
    members.value = Array.isArray(res) ? res : res?.items || []
    counts.value = Array.isArray(res) ? {} : res?.counts || {}
  } catch {
    members.value = []
    counts.value = {}
  } finally {
    loading.value = false
  }
}

async function onConfirm(m: MemberRow) {
  try {
    await confirmMember(props.projectId, m.user_id as number)
    ElMessage.success(`已确认 ${nameOf(m)} 加入`)
    emit('changed')
    void load()
  } catch (e) {
    ElMessage.error(`确认失败：${errorMessage(e)}`)
  }
}

async function onReject(m: MemberRow) {
  try {
    await updateMember(props.projectId, m.user_id as number, { status: 'left' })
    ElMessage.success('已拒绝加入申请')
    emit('changed')
    void load()
  } catch (e) {
    ElMessage.error(`操作失败：${errorMessage(e)}`)
  }
}

async function onChangeRole(m: MemberRow, role: ProjectMemberRole) {
  if (role === m.role) return
  try {
    await updateMember(props.projectId, m.user_id as number, { role })
    ElMessage.success(`已把 ${nameOf(m)} 的角色改为「${roleLabel(role)}」`)
    emit('changed')
    void load()
  } catch (e) {
    ElMessage.error(`改角色失败：${errorMessage(e)}`)
  }
}

async function onRemove(m: MemberRow) {
  try {
    await ElMessageBox.confirm(
      `将把「${nameOf(m)}」移出专项（不删除其上传的文档）。对方将看不到本专项的文档与成员列表。是否继续？`,
      '移出成员',
      { type: 'warning', confirmButtonText: '移出', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await removeMember(props.projectId, m.user_id as number)
    ElMessage.success('已移出')
    emit('changed')
    void load()
  } catch (e) {
    ElMessage.error(`移出失败：${errorMessage(e)}`)
  }
}

watch(
  () => props.projectId,
  () => load(),
  { immediate: true },
)

defineExpose({ reload: load })
</script>

<style scoped lang="scss">
.member-panel { padding: 16px; }
.pending-block {
  background: #fff7e6;
  border: 1px solid #fde2b3;
  border-radius: var(--dsj-radius);
  padding: 10px 12px;
  margin-bottom: 12px;
}
.pending-title { display: flex; align-items: center; gap: 6px; font-weight: 600; margin-bottom: 8px; font-size: 13px; }
.pending-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 0;
  border-top: 1px dashed #f3d9a4;
  &:first-of-type { border-top: 0; }
}
.pr-main { display: flex; flex-direction: column; min-width: 0; }
.pr-name { font-weight: 500; }
.who { display: flex; align-items: center; gap: 8px; min-width: 0; }
.owner-flag {
  font-size: 10px;
  padding: 0 4px;
  border-radius: 3px;
  background: #fef2f2;
  color: var(--dsj-danger);
  flex-shrink: 0;
}
.row-ops { display: flex; align-items: center; gap: 12px; }
.mp-foot { padding-top: 10px; line-height: 1.7; }
</style>
