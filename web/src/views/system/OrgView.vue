<template>
  <PageContainer title="组织架构" sub="组织树用于数据范围（本组）与按组统计">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-button :icon="Sort" @click="toggleAll">{{ expandAll ? '收起全部' : '展开全部' }}</el-button>
      <el-button type="primary" :icon="Plus" v-has-perm="'user:manage'" @click="openEdit()">新建组织</el-button>
    </template>

    <div class="org-layout">
      <div class="card no-pad tree-card">
        <div class="card-head px">
          <h3 class="card-title">组织树</h3>
          <span class="text-3 text-12">{{ count }} 个节点</span>
        </div>
        <el-input v-model="filterText" placeholder="搜索组织名" clearable :prefix-icon="Search" class="search" />
        <el-table
          ref="tableRef"
          v-loading="loading"
          :data="tree"
          row-key="id"
          size="default"
          :default-expand-all="expandAll"
          :tree-props="{ children: 'children' }"
          :indent="18"
          empty-text="暂无组织，先创建一个根组织"
        >
          <el-table-column label="组织名称" min-width="220">
            <template #default="{ row }">
              <div class="flex gap-8">
                <el-icon class="text-3"><OfficeBuilding /></el-icon>
                <span class="bold">{{ row.name }}</span>
                <el-tag v-if="row.code" size="small" effect="plain" type="info" class="mono">{{ row.code }}</el-tag>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="负责人" width="120">
            <template #default="{ row }">{{ row.leader_name || '-' }}</template>
          </el-table-column>
          <el-table-column label="成员数" width="90" align="right">
            <template #default="{ row }"><span class="num">{{ row.user_count ?? '-' }}</span></template>
          </el-table-column>
          <el-table-column label="排序" width="70" align="right">
            <template #default="{ row }"><span class="num text-3">{{ row.sort ?? 0 }}</span></template>
          </el-table-column>
          <el-table-column label="操作" width="170" fixed="right">
            <template #default="{ row }">
              <div class="row-actions">
                <el-link type="primary" :underline="false" v-has-perm="'user:manage'" @click="openEdit(undefined, row)">添加下级</el-link>
                <el-link :underline="false" v-has-perm="'user:manage'" @click="openEdit(row)">编辑</el-link>
                <el-link type="danger" :underline="false" v-has-perm="'user:manage'" @click="askDelete(row)">删除</el-link>
              </div>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <div class="card preview">
        <div class="card-head"><h3 class="card-title">说明</h3></div>
        <el-alert type="info" :closable="false" show-icon title="组织层级影响「数据范围=本组」的用户可见范围（含下级组织）。" />
        <el-divider />
        <div class="preview-tree">
          <el-tree :data="tree" :props="{ label: 'name', children: 'children' }" default-expand-all :expand-on-click-node="false" />
        </div>
        <EmptyState v-if="!tree.length" description="暂无组织" :image-size="60" />
      </div>
    </div>

    <el-dialog v-model="editVisible" :title="editing ? '编辑组织' : '新建组织'" width="460px">
      <el-form ref="formRef" :model="form" :rules="rules" label-width="90px">
        <el-form-item label="上级组织">
          <el-tree-select
            v-model="form.parent_id"
            :data="tree"
            placeholder="不选则为根组织"
            clearable
            check-strictly
            :props="{ label: 'name', children: 'children' }" node-key="id"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="名称" prop="name"><el-input v-model="form.name" placeholder="如：数据平台组" /></el-form-item>
        <el-form-item label="编码"><el-input v-model="form.code" class="mono" placeholder="可选，如 data_platform" /></el-form-item>
        <el-form-item label="负责人">
          <el-select v-model="form.leader_id" filterable clearable placeholder="可选" style="width: 100%">
            <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="排序"><el-input-number v-model="form.sort" :min="0" /></el-form-item>
        <el-form-item label="备注"><el-input v-model="form.description" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>

    <DangerConfirm
      v-model="delVisible"
      title="删除组织"
      :message="`确认删除组织「${delTarget?.name || ''}」？`"
      warning="删除前请确保该组织下没有用户与下级组织，否则会被拒绝。"
      :expect-text="delTarget?.name"
      :loading="saving"
      @confirm="doDelete"
    />
  </PageContainer>
</template>

<script setup lang="ts">
import { OfficeBuilding, Plus, Refresh, Search, Sort } from '@element-plus/icons-vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { computed, nextTick, onMounted, reactive, ref } from 'vue'

import { del, post, put, safeGet } from '@/api/http'
import { fetchUserOptions } from '@/api/users'
import DangerConfirm from '@/components/common/DangerConfirm.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'

const loading = ref(false)
const saving = ref(false)
const tree = ref<any[]>([])
const users = ref<any[]>([])
const filterText = ref('')
const expandAll = ref(true)
const tableRef = ref<any>()

const count = computed(() => {
  let n = 0
  const walk = (nodes: any[]) => {
    for (const x of nodes) {
      n += 1
      if (x.children) walk(x.children)
    }
  }
  walk(tree.value)
  return n
})

async function load() {
  loading.value = true
  try {
    const res = await safeGet<any>('/orgs', { tree: true }, [])
    tree.value = normalize(Array.isArray(res) ? res : (res as any)?.items || [])
    users.value = await fetchUserOptions()
  } finally {
    loading.value = false
  }
}

/** 兼容扁平列表 / 树结构 */
function normalize(list: any[]): any[] {
  if (!list.length) return []
  const hasChildren = list.some((x) => Array.isArray(x.children) && x.children.length)
  const hasParent = list.some((x) => x.parent_id)
  if (hasChildren || !hasParent) return list
  const map = new Map<number, any>()
  for (const x of list) map.set(x.id, { ...x, children: [] })
  const roots: any[] = []
  for (const x of list) {
    const node = map.get(x.id)
    if (x.parent_id && map.has(x.parent_id)) map.get(x.parent_id).children.push(node)
    else roots.push(node)
  }
  for (const n of map.values()) if (!n.children.length) delete n.children
  return roots
}

function toggleAll() {
  expandAll.value = !expandAll.value
  nextTick(() => {
    // Element Plus 表格不提供全局展开 API，用 default-expand-all 重挂载不现实，
    // 这里通过遍历 store 的方式切换（内部 API，失败时静默）
    try {
      const store = tableRef.value?.store
      if (!store?.states?.treeData) return
      const walk = (nodes: any[]) => {
        for (const n of nodes) {
          const st = store.states.treeData[n.rowKey ?? n.id]
          if (st) st.expanded = expandAll.value
          if (n.children) walk(n.children)
        }
      }
      walk(tree.value)
    } catch {
      /* ignore */
    }
  })
}

// ---------- 编辑 ----------
const editVisible = ref(false)
const editing = ref<any>(null)
const formRef = ref<FormInstance>()
const form = reactive<any>({ parent_id: undefined, name: '', code: '', leader_id: undefined, sort: 0, description: '' })
const rules: FormRules = { name: [{ required: true, message: '请输入组织名称', trigger: 'blur' }] }

function openEdit(row?: any, parent?: any) {
  editing.value = row || null
  Object.assign(form, {
    parent_id: row?.parent_id ?? parent?.id ?? undefined,
    name: row?.name || '',
    code: row?.code || '',
    leader_id: row?.leader_id,
    sort: row?.sort ?? 0,
    description: row?.description || '',
  })
  editVisible.value = true
  formRef.value?.clearValidate?.()
}

async function save() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    if (editing.value) await put(`/orgs/${editing.value.id}`, form)
    else await post('/orgs', form)
    ElMessage.success('已保存')
    editVisible.value = false
    load()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

// ---------- 删除 ----------
const delVisible = ref(false)
const delTarget = ref<any>(null)

function askDelete(row: any) {
  delTarget.value = row
  delVisible.value = true
}

async function doDelete() {
  saving.value = true
  try {
    await del(`/orgs/${delTarget.value.id}`)
    ElMessage.success('已删除')
    delVisible.value = false
    load()
  } catch {
    /* toast（后端会提示有用户或下级组织） */
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped lang="scss">
.org-layout { display: grid; grid-template-columns: minmax(0, 1.6fr) minmax(0, 1fr); gap: 16px; align-items: start; }
.no-pad { padding: 0; }
.px { padding: 12px 16px 0; }
.search { width: 220px; margin: 0 16px 8px; }
.preview-tree { margin-top: 4px; }
@media (max-width: 1200px) { .org-layout { grid-template-columns: minmax(0, 1fr); } }
</style>
