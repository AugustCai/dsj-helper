<template>
  <el-dialog
    :model-value="modelValue"
    title="设置分类 A/B 角"
    width="680px"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <el-alert type="info" :closable="false" show-icon class="mb-12">
      分类的 A 角 / B 角是<b>四层通知链的第 2、3 层</b>：资源未单独指定负责人时，预警先找 A 角，A 角休假/禁用再找 B 角。
      两人<b>必须都填、不能是同一人、账号必须启用</b>。
    </el-alert>

    <div class="toolbar-inline mb-8">
      <el-input v-model="keyword" placeholder="筛选分类" clearable size="small" style="width: 200px" :prefix-icon="Search" />
      <el-checkbox v-model="onlyIncomplete" size="small">只看未配置完整</el-checkbox>
      <div class="spacer" />
      <span class="text-3 text-12">共 {{ filtered.length }} 个分类，未完成 {{ incompleteCount }}</span>
      <el-button size="small" :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
    </div>

    <el-table v-loading="loading" :data="filtered" size="small" max-height="420" border>
      <el-table-column label="分类" min-width="150" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="bold">{{ row.category_name || `分类${row.category_id}` }}</span>
        </template>
      </el-table-column>
      <el-table-column label="A 角" min-width="150">
        <template #default="{ row }">
          <span v-if="row.a" :class="{ 'on-leave': row.a.on_leave }">
            {{ row.a.name || `用户${row.a.user_id}` }}
            <span v-if="row.a.phone" class="text-3 mono text-12">{{ row.a.phone }}</span>
            <el-tag v-if="row.a.on_leave" size="small" type="warning" effect="plain">休假中</el-tag>
          </span>
          <span v-else class="text-danger">未设置</span>
        </template>
      </el-table-column>
      <el-table-column label="B 角" min-width="150">
        <template #default="{ row }">
          <span v-if="row.b" :class="{ 'on-leave': row.b.on_leave }">
            {{ row.b.name || `用户${row.b.user_id}` }}
            <span v-if="row.b.phone" class="text-3 mono text-12">{{ row.b.phone }}</span>
            <el-tag v-if="row.b.on_leave" size="small" type="warning" effect="plain">休假中</el-tag>
          </span>
          <span v-else class="text-danger">未设置</span>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="120">
        <template #default="{ row }">
          <el-tag v-if="row.complete" size="small" type="success" effect="plain">已配置</el-tag>
          <el-tooltip v-else :content="row.issue || 'A/B 角未配置完整'">
            <el-tag size="small" type="warning" effect="plain">{{ row.issue || '未配置' }}</el-tag>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="90" fixed="right">
        <template #default="{ row }">
          <el-link type="primary" :underline="false" @click="openEdit(row as CategoryOwnerSnapshot)">设置</el-link>
        </template>
      </el-table-column>
      <template #empty>
        <EmptyState description="暂无资源分类（可先在「系统管理 → 分类与标签」创建）" />
      </template>
    </el-table>

    <!-- 设置弹窗 -->
    <el-dialog v-model="editVisible" :title="`设置 A/B 角 · ${editing?.category_name || ''}`" width="460px" append-to-body>
      <el-form :model="editForm" label-width="70px">
        <el-form-item label="A 角">
          <el-select
            v-model="editForm.a_user_id"
            filterable
            clearable
            :loading="usersLoading"
            :no-data-text="usersLoadError || '暂无可选人员'"
            placeholder="选择 A 角负责人"
            style="width: 100%"
          >
            <el-option v-for="u in users" :key="u.id" :label="u.label" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="B 角">
          <el-select
            v-model="editForm.b_user_id"
            filterable
            clearable
            :loading="usersLoading"
            :no-data-text="usersLoadError || '暂无可选人员'"
            placeholder="选择 B 角负责人"
            style="width: 100%"
          >
            <el-option v-for="u in users" :key="u.id" :label="u.label" :value="u.id" :disabled="u.id === editForm.a_user_id" />
          </el-select>
        </el-form-item>
        <el-alert v-if="usersLoadError" type="error" :closable="false" show-icon :title="usersLoadError" class="mb-8" />
        <el-alert v-if="editError" type="error" :closable="false" show-icon :title="editError" />
        <div class="form-hint mt-8">A 角与 B 角不能是同一个人；账号已禁用的人不会出现在列表里。</div>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </el-dialog>
</template>

<script setup lang="ts">
import { Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { errorMessage } from '@/api/http'
import { listCategoryOwners, setCategoryOwners, type CategoryOwnerSnapshot } from '@/api/ops'
import { fetchUserOptions, type UserOption } from '@/api/users'
import EmptyState from '@/components/common/EmptyState.vue'

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; changed: [] }>()

const loading = ref(false)
const saving = ref(false)
const rows = ref<CategoryOwnerSnapshot[]>([])
const keyword = ref('')
const onlyIncomplete = ref(false)

const editVisible = ref(false)
const editing = ref<CategoryOwnerSnapshot | null>(null)
const editError = ref('')
const editForm = reactive<{ a_user_id: number | null; b_user_id: number | null }>({ a_user_id: null, b_user_id: null })

const users = ref<{ id: number; label: string }[]>([])
const usersLoading = ref(false)
const usersLoadError = ref('')

const filtered = computed(() => {
  const kw = keyword.value.trim()
  let list = rows.value
  if (onlyIncomplete.value) list = list.filter((r) => !r.complete)
  if (!kw) return list
  return list.filter((r) => (r.category_name || '').includes(kw))
})

const incompleteCount = computed(() => rows.value.filter((r) => !r.complete).length)

async function load() {
  loading.value = true
  try {
    const res = await listCategoryOwners(false).catch(() => ({ items: [], total: 0, incomplete: 0 }))
    rows.value = res.items || []
  } finally {
    loading.value = false
  }
}

/**
 * 加载可选人员（A/B 角下拉的候选）。
 *
 * 失败时**必须给出可见提示**：否则下拉是空的，用户会误以为是没权限或组织没配人，
 * 而实际是接口挂了——A/B 角配不了会让预警通知链的第 2/3 层直接掉层（docs/06 §5.2）。
 */
async function loadUsers() {
  usersLoading.value = true
  try {
    const opts: UserOption[] = await fetchUserOptions()
    users.value = opts.map((u) => ({
      id: u.id,
      label: u.org_name ? `${u.display_name}（${u.org_name}）` : u.display_name,
    }))
    usersLoadError.value = ''
  } catch {
    users.value = []
    usersLoadError.value = '人员列表加载失败，请刷新页面重试'
  } finally {
    usersLoading.value = false
  }
}

function openEdit(row: CategoryOwnerSnapshot) {
  editing.value = row
  editError.value = ''
  editForm.a_user_id = row.a?.user_id ?? null
  editForm.b_user_id = row.b?.user_id ?? null
  editVisible.value = true
}

async function save() {
  editError.value = ''
  if (!editForm.a_user_id || !editForm.b_user_id) {
    editError.value = 'A 角与 B 角都必须选择'
    return
  }
  if (editForm.a_user_id === editForm.b_user_id) {
    editError.value = 'A 角与 B 角不能是同一个人'
    return
  }
  if (!editing.value) return
  saving.value = true
  try {
    await setCategoryOwners(editing.value.category_id, editForm.a_user_id, editForm.b_user_id)
    ElMessage.success('已保存')
    editVisible.value = false
    await load()
    emit('changed')
  } catch (e) {
    // 后端 422 CATEGORY_OWNER_INVALID 统一提示
    editError.value = errorMessage(e)
  } finally {
    saving.value = false
  }
}

watch(
  () => props.modelValue,
  (v) => {
    if (!v) return
    load()
    if (!users.value.length) loadUsers()
  },
)
</script>

<style scoped lang="scss">
.toolbar-inline {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  .spacer { flex: 1; }
}
.on-leave { color: var(--dsj-text-3); }
:deep(.el-tag) { margin-left: 4px; }
</style>
