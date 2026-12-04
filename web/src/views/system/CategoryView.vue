<template>
  <PageContainer title="分类与标签" sub="资源分类树用于台账筛选与看板分组；标签用于灵活标注">
    <div class="two-col">
      <!-- ============ 分类树 ============ -->
      <div class="card cat-card">
        <div class="card-head">
          <h3 class="card-title">资源分类</h3>
          <div class="head-extra">
            <el-input v-model="catFilter" placeholder="搜索分类" clearable size="small" :prefix-icon="Search" style="width: 140px" />
            <el-button size="small" type="primary" :icon="Plus" v-has-perm="'category:manage'" @click="openCatEdit()">新建</el-button>
          </div>
        </div>
        <el-tree
          ref="treeRef"
          v-loading="catLoading"
          :data="catTree"
          node-key="id"
          :props="{ label: 'name', children: 'children' }"
          :filter-node-method="filterCat"
          :expand-on-click-node="false"
          default-expand-all
          highlight-current
          class="cat-tree"
          @node-click="(d: any) => (currentCat = d)"
        >
          <template #default="{ data }">
            <div class="tree-node">
              <span class="node-label">
                <el-icon class="text-3"><Folder v-if="data.children?.length" /><Document v-else /></el-icon>
                {{ data.name }}
                <span v-if="data.code" class="text-3 text-12 mono">{{ data.code }}</span>
              </span>
              <span class="node-actions" v-has-perm="'category:manage'">
                <el-tooltip content="添加子分类" placement="top">
                  <el-icon @click.stop="openCatEdit(undefined, data)"><Plus /></el-icon>
                </el-tooltip>
                <el-tooltip content="编辑" placement="top">
                  <el-icon @click.stop="openCatEdit(data)"><Edit /></el-icon>
                </el-tooltip>
                <el-tooltip content="删除" placement="top">
                  <el-icon class="danger" @click.stop="askDeleteCat(data)"><Delete /></el-icon>
                </el-tooltip>
              </span>
            </div>
          </template>
        </el-tree>
        <EmptyState v-if="!catTree.length && !catLoading" description="暂无分类，创建一个（例如 交易/交易DWS）">
          <el-button size="small" type="primary" v-has-perm="'category:manage'" @click="openCatEdit()">创建分类</el-button>
        </EmptyState>
        <div v-if="currentCat" class="cat-detail">
          <el-descriptions :column="1" size="small" border>
            <el-descriptions-item label="路径">{{ catPath(currentCat.id) }}</el-descriptions-item>
            <el-descriptions-item label="编码">{{ currentCat.code || '-' }}</el-descriptions-item>
            <el-descriptions-item label="资源数">{{ currentCat.resource_count ?? '-' }}</el-descriptions-item>
            <el-descriptions-item label="排序">{{ currentCat.sort ?? 0 }}</el-descriptions-item>
          </el-descriptions>
          <el-button size="small" class="mt-8" @click="$router.push(`/resource/list?category_id=${currentCat.id}`)">查看该分类资源</el-button>
        </div>
      </div>

      <!-- ============ 标签 ============ -->
      <div class="card tag-card">
        <div class="card-head">
          <h3 class="card-title">资源标签</h3>
          <div class="head-extra">
            <el-input v-model="tagKeyword" placeholder="搜索标签" clearable size="small" :prefix-icon="Search" style="width: 140px" @keyup.enter="loadTags" @clear="loadTags" />
            <el-button size="small" :icon="Refresh" @click="loadTags" />
          </div>
        </div>

        <div class="tag-create">
          <el-input
            v-model="newTag"
            placeholder="输入新标签后回车创建，如：核心链路、新表"
            :prefix-icon="PriceTag"
            maxlength="20"
            show-word-limit
            @keyup.enter="createTag"
          >
            <template #append>
              <el-button v-has-perm="'category:manage'" :loading="tagSaving" @click="createTag">添加</el-button>
            </template>
          </el-input>
        </div>

        <div class="color-row">
          <span class="text-3 text-12">标签颜色</span>
          <span
            v-for="c in COLORS"
            :key="c"
            class="color-dot"
            :class="{ active: newTagColor === c }"
            :style="{ background: c }"
            @click="newTagColor = c"
          />
        </div>

        <div v-loading="tagLoading" class="tag-list">
          <div v-for="t in filteredTags" :key="t.id" class="tag-item">
            <el-tag :color="t.color || '#6b7280'" effect="dark" size="default" class="tag-chip" @close="askDeleteTag(t)" closable>
              {{ t.name }}
            </el-tag>
            <span class="text-3 text-12">{{ t.resource_count ?? 0 }} 个资源</span>
            <div class="spacer" />
            <el-link :underline="false" type="primary" @click="$router.push(`/resource/list?keyword=${encodeURIComponent(t.name)}`)">查看</el-link>
            <el-link :underline="false" v-has-perm="'category:manage'" @click="openTagRename(t)">重命名</el-link>
          </div>
          <EmptyState v-if="!filteredTags.length && !tagLoading" description="还没有标签" :image-size="60" />
        </div>
      </div>
    </div>

    <!-- 分类编辑 -->
    <el-dialog v-model="catEditVisible" :title="catEditing ? '编辑分类' : '新建分类'" width="440px">
      <el-form ref="catFormRef" :model="catForm" :rules="catRules" label-width="90px">
        <el-form-item label="上级分类">
          <el-tree-select
            v-model="catForm.parent_id"
            :data="catTree"
            clearable
            check-strictly
            placeholder="不选则为顶级分类"
            :props="{ label: 'name', value: 'id', children: 'children' }"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="名称" prop="name"><el-input v-model="catForm.name" placeholder="如：交易DWS" /></el-form-item>
        <el-form-item label="编码"><el-input v-model="catForm.code" class="mono" placeholder="可选，英文标识" /></el-form-item>
        <el-form-item label="排序"><el-input-number v-model="catForm.sort" :min="0" /></el-form-item>
        <el-form-item label="说明"><el-input v-model="catForm.description" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="catEditVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveCat">保存</el-button>
      </template>
    </el-dialog>

    <DangerConfirm
      v-model="catDelVisible"
      title="删除分类"
      :message="`确认删除分类「${catDelTarget?.name || ''}」？`"
      warning="分类下仍有资源或子分类时会被拒绝，请先迁移。"
      :expect-text="catDelTarget?.name"
      :loading="saving"
      @confirm="doDeleteCat"
    />

    <DangerConfirm
      v-model="tagDelVisible"
      title="删除标签"
      :message="`确认删除标签「${tagDelTarget?.name || ''}」？删除后将从所有资源上移除。`"
      :loading="saving"
      @confirm="doDeleteTag"
    />

    <el-dialog v-model="tagRenameVisible" title="重命名标签" width="380px">
      <el-input v-model="tagRenameValue" placeholder="新名称" maxlength="20" @keyup.enter="doRenameTag" />
      <template #footer>
        <el-button @click="tagRenameVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="doRenameTag">保存</el-button>
      </template>
    </el-dialog>
  </PageContainer>
</template>

<script setup lang="ts">
import { Delete, Document, Edit, Folder, Plus, PriceTag, Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'

import { del, post, put, safeGet } from '@/api/http'
import DangerConfirm from '@/components/common/DangerConfirm.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'

const COLORS = ['#2f6bff', '#16a34a', '#f59e0b', '#dc2626', '#8b5cf6', '#0ea5e9', '#6b7280', '#ec4899']

const saving = ref(false)
const catLoading = ref(false)
const tagLoading = ref(false)
const tagSaving = ref(false)

const catTree = ref<any[]>([])
const catFilter = ref('')
const treeRef = ref<any>()
const currentCat = ref<any>(null)

const tags = ref<any[]>([])
const tagKeyword = ref('')
const newTag = ref('')
const newTagColor = ref(COLORS[0])

watch(catFilter, (v) => treeRef.value?.filter?.(v))

function filterCat(value: string, data: any) {
  if (!value) return true
  return String(data.name || '').includes(value) || String(data.code || '').includes(value)
}

const filteredTags = computed(() => {
  const kw = tagKeyword.value.trim().toLowerCase()
  return kw ? tags.value.filter((t) => String(t.name).toLowerCase().includes(kw)) : tags.value
})

function catPath(id: number): string {
  const walk = (nodes: any[], parents: string[]): string => {
    for (const n of nodes) {
      if (n.id === id) return [...parents, n.name].join(' / ')
      if (n.children?.length) {
        const found = walk(n.children, [...parents, n.name])
        if (found) return found
      }
    }
    return ''
  }
  return walk(catTree.value, []) || '-'
}

async function loadCats() {
  catLoading.value = true
  try {
    const res = await safeGet<any>('/categories', { tree: true }, [])
    catTree.value = normalize(Array.isArray(res) ? res : (res as any)?.items || [])
  } finally {
    catLoading.value = false
  }
}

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

async function loadTags() {
  tagLoading.value = true
  try {
    const res = await safeGet<any>('/tags', tagKeyword.value ? { keyword: tagKeyword.value } : undefined, [])
    tags.value = Array.isArray(res) ? res : (res as any)?.items || []
  } finally {
    tagLoading.value = false
  }
}

// ---------- 分类 CRUD ----------
const catEditVisible = ref(false)
const catEditing = ref<any>(null)
const catFormRef = ref<FormInstance>()
const catForm = reactive<any>({ parent_id: undefined, name: '', code: '', sort: 0, description: '' })
const catRules: FormRules = { name: [{ required: true, message: '请输入分类名称', trigger: 'blur' }] }

function openCatEdit(row?: any, parent?: any) {
  catEditing.value = row || null
  Object.assign(catForm, {
    parent_id: row?.parent_id ?? parent?.id ?? undefined,
    name: row?.name || '',
    code: row?.code || '',
    sort: row?.sort ?? 0,
    description: row?.description || '',
  })
  catEditVisible.value = true
  catFormRef.value?.clearValidate?.()
}

async function saveCat() {
  const ok = await catFormRef.value?.validate().catch(() => false)
  if (!ok) return
  saving.value = true
  try {
    if (catEditing.value) await put(`/categories/${catEditing.value.id}`, catForm)
    else await post('/categories', catForm)
    ElMessage.success('已保存')
    catEditVisible.value = false
    loadCats()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

const catDelVisible = ref(false)
const catDelTarget = ref<any>(null)

function askDeleteCat(row: any) {
  catDelTarget.value = row
  catDelVisible.value = true
}

async function doDeleteCat() {
  saving.value = true
  try {
    await del(`/categories/${catDelTarget.value.id}`)
    ElMessage.success('已删除')
    catDelVisible.value = false
    if (currentCat.value?.id === catDelTarget.value.id) currentCat.value = null
    loadCats()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

// ---------- 标签 ----------
async function createTag() {
  const name = newTag.value.trim()
  if (!name) return
  if (tags.value.some((t) => t.name === name)) return ElMessage.warning('标签已存在')
  tagSaving.value = true
  try {
    await post('/tags', { name, color: newTagColor.value })
    ElMessage.success('标签已创建')
    newTag.value = ''
    loadTags()
  } catch {
    /* toast */
  } finally {
    tagSaving.value = false
  }
}

const tagDelVisible = ref(false)
const tagDelTarget = ref<any>(null)

function askDeleteTag(t: any) {
  tagDelTarget.value = t
  tagDelVisible.value = true
}

async function doDeleteTag() {
  saving.value = true
  try {
    await del(`/tags/${tagDelTarget.value.id}`)
    ElMessage.success('已删除')
    tagDelVisible.value = false
    loadTags()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

const tagRenameVisible = ref(false)
const tagRenameValue = ref('')
const tagRenameTarget = ref<any>(null)

function openTagRename(t: any) {
  tagRenameTarget.value = t
  tagRenameValue.value = t.name
  tagRenameVisible.value = true
}

async function doRenameTag() {
  const name = tagRenameValue.value.trim()
  if (!name) return
  saving.value = true
  try {
    await put(`/tags/${tagRenameTarget.value.id}`, { name })
    ElMessage.success('已重命名')
    tagRenameVisible.value = false
    loadTags()
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}

onMounted(() => {
  loadCats()
  loadTags()
})
</script>

<style scoped lang="scss">
.two-col { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.1fr); gap: 16px; align-items: start; }
.tree-node {
  display: flex; align-items: center; justify-content: space-between; width: 100%; gap: 8px;
  .node-label { display: flex; align-items: center; gap: 6px; min-width: 0; }
  .node-actions { display: flex; gap: 8px; opacity: 0; transition: opacity 0.15s; color: var(--dsj-text-3);
    .el-icon:hover { color: var(--dsj-primary); }
    .danger:hover { color: var(--dsj-danger); }
  }
  &:hover .node-actions { opacity: 1; }
}
.cat-tree { margin-left: -8px; :deep(.el-tree-node__content) { height: 34px; } }
.cat-detail { margin-top: 12px; border-top: 1px solid var(--dsj-border-soft); padding-top: 12px; }
.tag-create { margin-bottom: 8px; }
.color-row { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
.color-dot { width: 16px; height: 16px; border-radius: 50%; cursor: pointer; border: 2px solid transparent;
  &.active { border-color: #fff; box-shadow: 0 0 0 2px var(--dsj-primary); }
}
.tag-list { display: flex; flex-direction: column; gap: 8px; max-height: 460px; overflow: auto; }
.tag-item {
  display: flex; align-items: center; gap: 10px; padding: 8px 12px;
  border: 1px solid var(--dsj-border-soft); border-radius: var(--dsj-radius); background: #fafbfc;
}
.tag-chip { border: none; }
@media (max-width: 1200px) { .two-col { grid-template-columns: minmax(0, 1fr); } }
</style>
