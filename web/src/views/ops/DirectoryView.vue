<template>
  <PageContainer title="通讯录" sub="部门通讯录：姓名 / 手机号 / 所属分类 A-B 角 / 今日值班 / 今日休假（禁用账号不显示 · 不提供导出）">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-button v-if="canSetOwner" :icon="Setting" @click="ownerVisible = true">设置分类 A/B 角</el-button>
    </template>

    <div class="toolbar">
      <el-input
        v-model="query.keyword"
        placeholder="搜索姓名 / 手机号 / 用户名"
        clearable
        style="width: 280px"
        :prefix-icon="Search"
        @keyup.enter="reload"
        @clear="reload"
      />
      <el-checkbox v-model="query.on_duty" @change="reload">只看今日值班</el-checkbox>
      <el-checkbox v-model="query.on_leave" @change="reload">只看今日休假</el-checkbox>
      <el-button type="primary" :icon="Search" @click="reload">搜索</el-button>
      <div class="spacer" />
      <!-- 不提供导出：避免通讯录扩散到部门外（docs/17 §7.2） -->
      <span class="text-3 text-12">共 {{ total }} 人 · 手机号仅限部门内使用，请勿外传</span>
    </div>

    <div class="card table-card">
      <el-table v-loading="loading" :data="rows" size="default" row-key="user_id" border>
        <el-table-column label="姓名" width="150">
          <template #default="{ row }">
            <div class="person">
              <UserAvatar :name="row.display_name || '?'" :size="24" />
              <span class="bold">{{ row.display_name }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="手机号" width="160">
          <template #default="{ row }">
            <template v-if="row.phone">
              <span class="mono">{{ row.phone }}</span>
              <el-button size="small" text :icon="CopyDocument" @click="copy(row.phone)" />
            </template>
            <span v-else class="text-3">未填写</span>
          </template>
        </el-table-column>
        <el-table-column label="所属组织" width="140" show-overflow-tooltip>
          <template #default="{ row }"><span class="text-2">{{ row.org_name || '-' }}</span></template>
        </el-table-column>
        <el-table-column label="分类 A/B 角" min-width="240">
          <template #default="{ row }">
            <div v-if="row.category_roles?.length" class="roles">
              <el-tag v-for="(r, i) in row.category_roles" :key="`${r.category_id}-${r.role}-${i}`" size="small" effect="plain" :type="r.role === 'A' ? 'primary' : 'info'">
                {{ r.category_name || `分类${r.category_id}` }} · {{ r.role }} 角
              </el-tag>
            </div>
            <span v-else class="text-3">-</span>
          </template>
        </el-table-column>
        <el-table-column label="今日值班" width="100" align="center">
          <template #default="{ row }">
            <el-tag v-if="row.on_duty" size="small" type="success" effect="plain">值班</el-tag>
            <span v-else class="text-3">-</span>
          </template>
        </el-table-column>
        <el-table-column label="今日休假" width="120" align="center">
          <template #default="{ row }">
            <el-tag v-if="row.on_leave" size="small" type="warning" effect="plain">{{ row.leave_period_label || '休假' }}</el-tag>
            <span v-else class="text-3">-</span>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState :description="hasFilter ? '没有匹配的联系人' : '通讯录为空（后端可能未启动）'">
            <el-button v-if="hasFilter" size="small" @click="clearFilter">清除筛选</el-button>
          </EmptyState>
        </template>
      </el-table>
      <div class="pager">
        <el-pagination
          v-model:current-page="query.page"
          v-model:page-size="query.page_size"
          :total="total"
          :page-sizes="[20, 50, 100]"
          layout="total, sizes, prev, pager, next"
          background
          @current-change="load"
          @size-change="reload"
        />
      </div>
    </div>

    <CategoryOwnerDialog v-model="ownerVisible" />
  </PageContainer>
</template>

<script setup lang="ts">
import { CopyDocument, Refresh, Search, Setting } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { listDirectory, type DirectoryEntry } from '@/api/ops'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useAuthStore } from '@/stores/auth'
import { copyText } from '@/utils/format'
import CategoryOwnerDialog from '@/views/ops/CategoryOwnerDialog.vue'

const auth = useAuthStore()
const canSetOwner = computed(() => auth.has('category:owner'))

const loading = ref(false)
const rows = ref<DirectoryEntry[]>([])
const total = ref(0)
const ownerVisible = ref(false)

const query = reactive({
  page: 1,
  page_size: 20,
  keyword: '',
  on_duty: false,
  on_leave: false,
})

const hasFilter = computed(() => !!query.keyword.trim() || query.on_duty || query.on_leave)

async function load() {
  loading.value = true
  try {
    const res = await listDirectory({
      keyword: query.keyword.trim() || undefined,
      on_duty: query.on_duty || undefined,
      on_leave: query.on_leave || undefined,
      page: query.page,
      page_size: query.page_size,
      sort: 'display_name',
    }).catch(() => ({ items: [], total: 0 }))
    rows.value = (res as { items: DirectoryEntry[] }).items || []
    total.value = (res as { total: number }).total || 0
  } finally {
    loading.value = false
  }
}

function reload() {
  query.page = 1
  return load()
}

function clearFilter() {
  query.keyword = ''
  query.on_duty = false
  query.on_leave = false
  reload()
}

async function copy(text: string) {
  const ok = await copyText(text)
  ElMessage[ok ? 'success' : 'warning'](ok ? `已复制 ${text}` : '复制失败，请手动选择')
}

onMounted(load)
</script>

<style scoped lang="scss">
.person { display: flex; align-items: center; gap: 6px; min-width: 0; }
.roles { display: flex; flex-wrap: wrap; gap: 4px; }
.table-card { padding: 0; }
</style>
