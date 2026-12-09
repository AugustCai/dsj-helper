<template>
  <el-dialog v-model="visible" title="回收站" width="min(980px, 94vw)" top="6vh" destroy-on-close @closed="onClosed">
    <div class="trash">
      <div class="tb">
        <el-alert
          type="info"
          :closable="false"
          show-icon
          :title="`回收站中的文档保留 ${trashDays} 天，到期后系统自动清理。回收站内的文档不占用在线预览与编辑。`"
        />
        <div class="spacer" />
        <el-input v-model="keyword" placeholder="按文件名搜索" clearable style="width: 200px" @keyup.enter="reload" @clear="reload" />
        <el-button :icon="Refresh" :loading="loading" @click="reload">刷新</el-button>
      </div>

      <el-table :data="rows" v-loading="loading" size="default" row-key="id" style="width: 100%">
        <el-table-column label="名称" min-width="240">
          <template #default="{ row }">
            <div class="name-cell">
              <span class="doc-icon" :class="docIcon(row).cls">{{ docIcon(row).text }}</span>
              <span class="ellipsis">{{ row.name }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="大小" width="100">
          <template #default="{ row }"><span class="num">{{ fmtBytes(row.size) }}</span></template>
        </el-table-column>
        <el-table-column label="删除人" width="110">
          <template #default="{ row }">{{ row.updated_by_name || row.uploaded_by_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="删除时间" width="120">
          <template #default="{ row }"><RelativeTime :value="row.deleted_at" /></template>
        </el-table-column>
        <el-table-column label="剩余天数" width="110">
          <template #default="{ row }">
            <el-tag v-if="trashDaysLeft(row.trash_expire_at) !== null" size="small" :type="(trashDaysLeft(row.trash_expire_at) ?? 0) <= 3 ? 'danger' : 'info'" effect="plain">
              剩 {{ trashDaysLeft(row.trash_expire_at) }} 天
            </el-tag>
            <span v-else class="text-3">—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="170" fixed="right">
          <template #default="{ row }">
            <div class="row-ops">
              <el-link type="primary" :underline="false" @click="onRestore(row)">恢复</el-link>
              <!-- 原文案 16 字，属于「为什么点不了」的解释：改短，只保留结论 -->
              <el-tooltip v-if="!canPurge" v-bind="TOOLTIP_DELAY" content="仅负责人可彻底删除" placement="top">
                <span class="text-3">彻底删除</span>
              </el-tooltip>
              <el-link v-else type="danger" :underline="false" @click="onPurge(row)">彻底删除</el-link>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState description="回收站是空的" />
        </template>
      </el-table>

      <div class="pager">
        <span class="pager-tip">共 {{ total }} 个文档</span>
        <el-pagination
          v-model:current-page="page"
          :page-size="pageSize"
          :total="total"
          layout="prev, pager, next"
          background
          small
          @current-change="load"
        />
      </div>
    </div>
  </el-dialog>
</template>

<script setup lang="ts">
import { Refresh } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { errorMessage } from '@/api/http'
import { listTrash, purgeDocument, restoreDocument, type ProjectDocument } from '@/api/project'

/** `el-table` 插槽的 `row` 是 `DefaultRow`（无字段），统一收成宽松视图再取字段 */
type Row = Partial<ProjectDocument>
import EmptyState from '@/components/common/EmptyState.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import { useDocKindStore } from '@/stores/docKind'
import { docIcon, fmtBytes, trashDaysLeft } from '@/views/project/components/docMeta'
import { TOOLTIP_DELAY } from '@/utils/tooltip'

/**
 * 回收站（docs/20 §8.3）。
 *
 * - 剩余天数取 `trash_expire_at`；
 * - **恢复**：`POST /documents/{id}/restore`（回到原文件夹）；
 * - **彻底删除**：`DELETE /documents/{id}/purge?confirm_name=` —— 后端要求 `confirm_name`
 *   与文件名**完全一致**，所以这里用「输入文件名确认」的弹窗，不是普通 confirm（docs/20 §9.3）。
 */
const props = defineProps<{ modelValue: boolean; projectId: number; canPurge: boolean }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void; (e: 'changed'): void }>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})
const docKind = useDocKindStore()
const trashDays = computed(() => docKind.trashDays)

const loading = ref(false)
const rows = ref<Row[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const keyword = ref('')

async function load() {
  loading.value = true
  try {
    const res = await listTrash(props.projectId, { page: page.value, page_size: pageSize })
    const kw = keyword.value.trim()
    rows.value = kw ? (res.items || []).filter((d) => d.name.includes(kw)) : res.items || []
    total.value = res.total ?? rows.value.length
  } catch {
    rows.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

function reload() {
  page.value = 1
  void load()
}

async function onRestore(row: Row) {
  try {
    await restoreDocument(row.id as number)
    ElMessage.success(`已恢复「${row.name}」`)
    emit('changed')
    void load()
  } catch (e) {
    ElMessage.error(`恢复失败：${errorMessage(e)}`)
  }
}

async function onPurge(row: Row) {
  let input = ''
  try {
    const res = await ElMessageBox.prompt(
      `彻底删除不可恢复（文件与全部历史版本都会被清理）。请输入文件名「${row.name}」以确认：`,
      '彻底删除',
      {
        type: 'warning',
        confirmButtonText: '彻底删除',
        cancelButtonText: '取消',
        inputPlaceholder: row.name,
        inputValue: '',
        inputValidator: (v: string) => (v || '').trim() === row.name || '文件名不一致',
      },
    )
    input = (res.value || '').trim()
  } catch {
    return
  }
  try {
    await purgeDocument(row.id as number, input)
    ElMessage.success('已彻底删除')
    emit('changed')
    void load()
  } catch (e) {
    ElMessage.error(`彻底删除失败：${errorMessage(e)}`)
  }
}

watch(
  () => props.modelValue,
  (v) => {
    if (v) reload()
  },
  { immediate: true },
)

function onClosed() {
  rows.value = []
  total.value = 0
  keyword.value = ''
}
</script>

<style scoped lang="scss">
/* 文件图标 `doc-icon.*` 的定义在 ProjectDetailView 的全局样式里（多处共用，避免各写一份） */
.tb { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
.name-cell { display: flex; align-items: center; gap: 8px; min-width: 0; }
.row-ops { display: flex; align-items: center; gap: 12px; }
.pager { display: flex; align-items: center; justify-content: flex-end; padding-top: 10px; }
.pager-tip { margin-right: auto; color: var(--dsj-text-3); font-size: 12px; }
</style>
