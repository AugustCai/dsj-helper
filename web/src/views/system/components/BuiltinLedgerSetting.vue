<template>
  <!--
    内置台账配置（docs/33 P1）：显示配置（Tab 文案 / 默认排序）+ 字段设置（显示名 / 显隐 / 顺序 / 排序筛选开关）。

    约束（与后端 docs/33 一致）：
    - 仅改 Tab 文案（不改侧栏菜单名 / 页面标题 / 权限名）；默认排序只能引用可见可排序字段；
    - 隐藏必填字段后端会 422（`LEDGER_FIELD_REQUIRED_HIDE_FORBIDDEN`），前端直接禁用开关；
    - 隐藏字段自动关闭排序/筛选/搜索；派生列不可配置排序/筛选；text 不可筛选；非文本不可搜索；
    - 保存后配置即生效（每次请求解析），无需重启；字段显示名不能与可见字段重名。
  -->
  <div class="settings-layout">
    <aside class="settings-nav">
      <div class="nav-group">
        <span class="ellipsis">内置台账</span>
        <span class="text-3 text-12">{{ items.length }}</span>
      </div>
      <div
        v-for="it in items"
        :key="it.code"
        class="nav-item"
        :class="{ active: current?.code === it.code }"
        @click="selectLedger(it.code)"
      >
        <span class="ellipsis">{{ it.title }}</span>
        <el-tag v-if="it.overridden_fields" size="small" type="warning" effect="plain">
          {{ it.overridden_fields }} 项
        </el-tag>
      </div>
      <div v-if="!items.length && !loading" class="nav-empty text-3">还没有内置台账</div>
    </aside>

    <div class="editor">
      <el-alert
        v-if="error"
        class="mb-12"
        type="error"
        :closable="false"
        show-icon
        :title="`内置台账配置加载失败：${error}`"
      >
        <el-button size="small" @click="reload()">重试</el-button>
      </el-alert>

      <el-skeleton v-if="loading && !current" :rows="8" animated />

      <div v-else-if="!current" class="card">
        <el-empty :image-size="72" description="从左侧选择一张内置台账" />
      </div>

      <template v-else>
        <!-- ① 显示设置 -->
        <div class="card">
          <div class="card-head">
            <h3 class="card-title">① 显示设置</h3>
            <div class="head-extra">
              <el-tag size="small" effect="plain" class="mono">{{ current.code }}</el-tag>
              <span v-if="current.updated_at" class="text-3 text-12">最近保存 {{ fmtTime(current.updated_at) }}</span>
            </div>
          </div>

          <el-form label-width="100px" label-position="right">
            <el-form-item label="Tab 文案">
              <el-input
                v-model="tabName"
                maxlength="64"
                clearable
                show-word-limit
                :placeholder="`默认：${current.title}`"
                style="width: 320px"
              />
              <div class="form-hint">
                仅改台账页的 Tab 文案（留空恢复默认）。<b>不改</b>侧栏菜单名、页面标题、抽屉标题与导出文件名；
                本页没有任何动态台账 Tab 时，页面不显示 Tab 栏（此时改文案不可见，属预期）。
              </div>
            </el-form-item>

            <el-form-item label="默认排序">
              <el-select
                v-model="defaultSort"
                clearable
                filterable
                :placeholder="`跟随默认（${current.spec_default_sort}）`"
                style="width: 320px"
              >
                <el-option v-for="o in sortOptions" :key="o.value" :label="o.label" :value="o.value" />
              </el-select>
              <div class="form-hint">
                留空 = 跟随默认（<code>{{ current.spec_default_sort }}</code>）。只能选「显示且可排序」的字段；
                隐藏或关闭排序前请先把默认排序改到别的字段，否则后端会 422。
              </div>
            </el-form-item>
          </el-form>

          <div class="card-foot">
            <el-button
              v-if="canWrite"
              type="primary"
              :loading="savingView"
              :disabled="!viewDirty"
              @click="saveView()"
            >
              保存显示设置
            </el-button>
            <span v-if="!canWrite" class="text-3 text-12">需要「配置内置台账」（ledger_builtin:write）权限</span>
          </div>
        </div>

        <!-- ② 字段设置 -->
        <div class="card">
          <div class="card-head">
            <h3 class="card-title">② 字段设置</h3>
            <div class="head-extra">
              <span class="text-3 text-12">{{ fields.length }} 个字段（自定义 {{ customCount }} 个）</span>
              <el-button
                v-if="canWrite"
                size="small"
                type="primary"
                plain
                :icon="Plus"
                @click="openCreateCustom()"
              >
                新增字段
              </el-button>
              <el-button
                v-if="canWrite"
                size="small"
                plain
                :icon="RefreshLeft"
                :loading="resetting"
                @click="resetFields()"
              >
                恢复内置默认
              </el-button>
              <el-button
                v-if="canWrite"
                size="small"
                type="primary"
                :loading="savingFields"
                :disabled="!fieldsDirty"
                @click="saveFields()"
              >
                保存字段设置
              </el-button>
            </div>
          </div>

          <el-table :data="fields" row-key="key" size="small" border max-height="560">
            <el-table-column label="顺序" width="98" align="center">
              <template #default="{ $index, row }">
                <template v-if="!row.is_custom">
                  <el-button
                    size="small"
                    text
                    :icon="ArrowUp"
                    :disabled="$index === 0 || !canWrite"
                    title="上移"
                    @click="moveField($index, -1)"
                  />
                  <el-button
                    size="small"
                    text
                    :icon="ArrowDown"
                    :disabled="$index === fields.length - 1 || !canWrite"
                    title="下移"
                    @click="moveField($index, 1)"
                  />
                </template>
                <span v-else class="text-3 text-12" title="自定义字段顺序在编辑弹窗里调整">{{ row.sort_value }}</span>
              </template>
            </el-table-column>

            <el-table-column label="显示名称" min-width="170">
              <template #default="{ row }">
                <el-input
                  v-if="!row.is_custom"
                  v-model="row.label"
                  size="small"
                  maxlength="64"
                  :disabled="!canWrite"
                  :placeholder="row.defaults.label"
                />
                <span v-else class="field-label">{{ row.label }}</span>
              </template>
            </el-table-column>

            <el-table-column label="字段" min-width="180">
              <template #default="{ row }">
                <div class="field-id">
                  <span class="mono">{{ row.key }}</span>
                  <el-tag size="small" effect="plain" type="info">{{ row.kind }}</el-tag>
                  <el-tag v-if="row.required" size="small" effect="plain" type="warning">必填</el-tag>
                  <el-tag v-if="row.is_derived" size="small" effect="plain">派生</el-tag>
                  <el-tag v-if="row.is_custom" size="small" effect="plain" type="primary">自定义</el-tag>
                  <el-tag v-else-if="row.overridden" size="small" effect="plain" type="success">已覆盖</el-tag>
                </div>
              </template>
            </el-table-column>

            <el-table-column label="显示" width="70" align="center">
              <template #default="{ row }">
                <el-switch
                  v-if="!row.is_custom"
                  v-model="row.visible"
                  size="small"
                  :disabled="!canWrite || (row.required && row.visible)"
                  @change="onVisibleChange(row as FieldRow)"
                />
                <el-tag v-else size="small" effect="plain" :type="row.visible ? 'success' : 'info'">
                  {{ row.visible ? '显示' : '隐藏' }}
                </el-tag>
              </template>
            </el-table-column>

            <el-table-column label="可排序" width="82" align="center">
              <template #default="{ row }">
                <el-switch
                  v-if="!row.is_custom"
                  v-model="row.sortable"
                  size="small"
                  :disabled="!canWrite || !row.visible || !row.allowed.sortable"
                />
                <span v-else class="text-3 text-12">{{ row.sortable ? '可排序' : '—' }}</span>
              </template>
            </el-table-column>

            <el-table-column label="可筛选" width="82" align="center">
              <template #default="{ row }">
                <el-switch
                  v-if="!row.is_custom"
                  v-model="row.filterable"
                  size="small"
                  :disabled="!canWrite || !row.visible || !row.allowed.filterable"
                />
                <span v-else class="text-3 text-12">{{ row.filterable ? '可筛选' : '—' }}</span>
              </template>
            </el-table-column>

            <el-table-column label="进搜索" width="82" align="center">
              <template #default="{ row }">
                <el-switch
                  v-if="!row.is_custom"
                  v-model="row.searchable"
                  size="small"
                  :disabled="!canWrite || !row.visible || !row.allowed.searchable"
                />
                <span v-else class="text-3 text-12">{{ row.searchable ? '可搜索' : '—' }}</span>
              </template>
            </el-table-column>

            <el-table-column label="操作" width="112" align="center">
              <template #default="{ row }">
                <el-button
                  v-if="!row.is_custom"
                  size="small"
                  text
                  type="primary"
                  :disabled="!canWrite"
                  @click="resetRow(row as FieldRow)"
                >
                  重置
                </el-button>
                <template v-else>
                  <el-button size="small" text type="primary" :disabled="!canWrite" @click="openEditCustom(row as FieldRow)">
                    编辑
                  </el-button>
                  <el-button size="small" text type="danger" :disabled="!canWrite" @click="removeCustom(row as FieldRow)">
                    删除
                  </el-button>
                </template>
              </template>
            </el-table-column>
          </el-table>

          <div class="form-hint mt-8">
            规则：必填字段<b>不可隐藏</b>；隐藏后「可排序 / 可筛选 / 进搜索」自动关闭；派生列不可配置排序/筛选；
            长文本（text）不可筛选；仅文本/长文本可进关键词搜索。字段标识与类型不可改；保存立即生效（无需重启）。
          </div>
        </div>
      </template>
    </div>
  </div>

  <!-- 新增 / 编辑自定义字段弹窗 -->
  <el-dialog
    v-model="customDlg"
    :title="customEditingId ? `编辑自定义字段 · ${customKey}` : '新增自定义字段'"
    width="620px"
    :close-on-click-modal="false"
    destroy-on-close
  >
    <el-form label-width="104px" label-position="right">
      <el-form-item label="显示名称" required>
        <el-input v-model="customForm.label" maxlength="64" show-word-limit placeholder="如：下发批次" />
      </el-form-item>
      <el-form-item label="字段类型" required>
        <el-select v-model="customForm.kind" :disabled="!!customEditingId" style="width: 240px" @change="onCustomKindChange">
          <el-option v-for="o in CUSTOM_KIND_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
        <div class="form-hint">创建后类型与字段标识不可修改；需要换类型请新建字段并隐藏旧字段。</div>
      </el-form-item>

      <el-form-item label="开关">
        <div class="switch-grid">
          <label class="sw-item"><el-switch v-model="customForm.visible" size="small" /> 显示</label>
          <label class="sw-item"><el-switch v-model="customForm.required" size="small" /> 必填</label>
          <label class="sw-item"><el-switch v-model="customForm.sortable" size="small" :disabled="!customForm.visible" /> 可排序</label>
          <label class="sw-item">
            <el-switch v-model="customForm.filterable" size="small" :disabled="!customForm.visible || customForm.kind === 'text'" />
            可筛选
          </label>
          <label class="sw-item">
            <el-switch
              v-model="customForm.searchable"
              size="small"
              :disabled="!customForm.visible || !['str', 'text'].includes(customForm.kind)"
            />
            进关键词搜索
          </label>
        </div>
        <div class="form-hint">隐藏后字段不参与界面/筛选/导入导出（数据保留）；必填字段需历史空值行数为 0 才能开启。</div>
      </el-form-item>

      <el-form-item label="显示顺序">
        <el-input-number v-model="customForm.sort" :min="0" :max="9999" :controls="false" placeholder="留空排最后" style="width: 160px" />
        <span class="form-hint ml-8">数值越小越靠前；留空自动追加到末尾。</span>
      </el-form-item>

      <!-- 类型专属配置 -->
      <template v-if="customForm.kind === 'str' || customForm.kind === 'text'">
        <el-form-item label="最大长度">
          <el-input-number
            v-model="customForm.max_len"
            :min="1"
            :max="customForm.kind === 'text' ? 2000 : 1024"
            :controls="false"
            style="width: 160px"
          />
        </el-form-item>
        <el-form-item v-if="customForm.kind === 'str'" label="正则校验">
          <el-input v-model="customForm.pattern" maxlength="255" placeholder="可空，如 ^[A-Z0-9-]+$" />
        </el-form-item>
      </template>

      <template v-if="customForm.kind === 'int'">
        <el-form-item label="最小值 / 最大值">
          <el-input-number v-model="customForm.min_value" :controls="false" placeholder="不限" style="width: 150px" />
          <span class="ml-8 text-3">~</span>
          <el-input-number v-model="customForm.max_value" :controls="false" placeholder="不限" style="width: 150px; margin-left: 8px" />
        </el-form-item>
      </template>

      <template v-if="customForm.kind === 'choice'">
        <el-form-item label="选项" required>
          <div class="choice-list">
            <div v-for="(c, i) in customForm.choices" :key="i" class="choice-row">
              <el-input v-model="c.value" size="small" maxlength="32" placeholder="码值（入库）" style="width: 160px" />
              <el-input v-model="c.label" size="small" maxlength="64" placeholder="中文显示" style="width: 200px" />
              <el-button
                size="small"
                text
                type="danger"
                :icon="Delete"
                :disabled="customForm.choices.length <= 1"
                @click="customForm.choices.splice(i, 1)"
              />
            </div>
            <el-button size="small" plain :icon="Plus" @click="customForm.choices.push({ value: '', label: '' })">
              添加选项
            </el-button>
          </div>
        </el-form-item>
      </template>

      <el-form-item :label="customForm.kind === 'choice' ? '提示文案' : '提示文案'" :required="customForm.kind === 'choice'">
        <el-input v-model="customForm.hint" maxlength="200" :placeholder="customForm.kind === 'choice' ? '必填：说明该枚举含义' : '可空：表头 tooltip 说明'" />
      </el-form-item>

      <el-form-item label="默认值">
        <el-input
          v-model="customForm.default_value"
          maxlength="2000"
          :placeholder="defaultPlaceholder()"
          clearable
        />
        <div class="form-hint">可留空；新建/导入未填时使用（不回溯历史数据）。</div>
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button @click="customDlg = false">取消</el-button>
      <el-button type="primary" :loading="savingCustom" @click="saveCustom()">
        {{ customEditingId ? '保存修改' : '创建字段' }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowUp, Delete, Plus, RefreshLeft } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, ref } from 'vue'

import {
  createCustomField,
  deleteCustomField,
  fetchBuiltinDetail,
  fetchBuiltinSettings,
  resetBuiltinFields,
  updateBuiltinFields,
  updateBuiltinView,
  updateCustomField,
  type BuiltinFieldChoice,
  type BuiltinFieldItemPayload,
  type BuiltinFieldSetting,
  type BuiltinFieldsPayload,
  type BuiltinLedgerDetail,
  type BuiltinLedgerSummary,
  type BuiltinViewPayload,
  type CustomFieldCreatePayload,
  type CustomFieldKind,
  type CustomFieldUpdatePayload,
} from '@/api/ledgerBuiltin'
import { errorMessage } from '@/api/http'
import { fmtTime } from '@/utils/format'

defineProps<{ canWrite: boolean }>()

interface FieldRow extends BuiltinFieldSetting {}

interface CustomFieldForm {
  label: string
  kind: CustomFieldKind
  required: boolean
  visible: boolean
  sort: number | null
  sortable: boolean
  filterable: boolean
  searchable: boolean
  max_len: number | null
  min_value: number | null
  max_value: number | null
  pattern: string
  choices: BuiltinFieldChoice[]
  hint: string
  default_value: string
}

const CUSTOM_KIND_OPTIONS: { value: CustomFieldKind; label: string }[] = [
  { value: 'str', label: '文本（单行）' },
  { value: 'text', label: '长文本（多行）' },
  { value: 'int', label: '整数' },
  { value: 'date', label: '日期' },
  { value: 'datetime', label: '日期时间' },
  { value: 'choice', label: '枚举（下拉单选）' },
  { value: 'bool', label: '是 / 否' },
]

const loading = ref(false)
const error = ref('')
const items = ref<BuiltinLedgerSummary[]>([])
const current = ref<BuiltinLedgerDetail | null>(null)
const fields = ref<FieldRow[]>([])

const tabName = ref('')
const defaultSort = ref('')

const savingView = ref(false)
const savingFields = ref(false)
const resetting = ref(false)

/* ====================================================================== 自定义字段弹窗状态 */
const customDlg = ref(false)
const customEditingId = ref<number | null>(null)
const customKey = ref('')
const savingCustom = ref(false)
const customForm = ref<CustomFieldForm>(newCustomForm())

function newCustomForm(kind: CustomFieldKind = 'str'): CustomFieldForm {
  return {
    label: '',
    kind,
    required: false,
    visible: true,
    sort: null,
    sortable: true,
    filterable: kind !== 'text',
    searchable: false,
    max_len: kind === 'text' ? 2000 : kind === 'str' ? 255 : null,
    min_value: null,
    max_value: null,
    pattern: '',
    choices: [{ value: '', label: '' }],
    hint: '',
    default_value: '',
  }
}

const customCount = computed(() => fields.value.filter((f) => f.is_custom).length)

const viewDirty = computed(() => {
  const c = current.value
  if (!c) return false
  return (
    (tabName.value.trim() || null) !== (c.tab_name_override || null) ||
    (defaultSort.value.trim() || null) !== (c.default_sort_override || null)
  )
})

const fieldsDirty = computed(() => {
  const c = current.value
  if (!c) return false
  return JSON.stringify(buildFieldsPayload()) !== JSON.stringify(detailFieldsPayload(c))
})

/** 默认排序可选：当前可见且可排序的字段（双向）+ 审计内置列（升/降） */
const sortOptions = computed(() => {
  const out: { value: string; label: string }[] = []
  for (const f of fields.value) {
    if (!f.visible || !f.sortable) continue
    out.push({ value: f.key, label: `${f.label || f.key} ↑` })
    out.push({ value: `-${f.key}`, label: `${f.label || f.key} ↓` })
  }
  for (const c of [
    { key: 'id', label: '记录 ID' },
    { key: 'created_at', label: '创建时间' },
    { key: 'updated_at', label: '更新时间' },
  ]) {
    out.push({ value: c.key, label: `${c.label} ↑` })
    out.push({ value: `-${c.key}`, label: `${c.label} ↓` })
  }
  return out
})

/* ====================================================================== 加载 */
async function reload(selectCode?: string) {
  loading.value = true
  error.value = ''
  try {
    const res = await fetchBuiltinSettings()
    items.value = res.items || []
    const wanted = selectCode || current.value?.code || items.value[0]?.code
    if (wanted && items.value.some((i) => i.code === wanted)) {
      await selectLedger(wanted)
    } else if (items.value.length) {
      await selectLedger(items.value[0].code)
    } else {
      current.value = null
      fields.value = []
    }
  } catch (e) {
    error.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}

async function selectLedger(code: string) {
  try {
    const detail = await fetchBuiltinDetail(code)
    applyDetail(detail)
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

function applyDetail(d: BuiltinLedgerDetail) {
  current.value = d
  fields.value = (d.fields || []).map((f) => ({ ...f, defaults: { ...f.defaults }, allowed: { ...f.allowed } }))
  tabName.value = d.tab_name_override || ''
  defaultSort.value = d.default_sort_override || ''
}

/* ====================================================================== 字段交互 */
function moveField(index: number, delta: number) {
  const to = index + delta
  if (to < 0 || to >= fields.value.length) return
  const rows = fields.value
  ;[rows[index], rows[to]] = [rows[to], rows[index]]
}

function onVisibleChange(row: FieldRow) {
  if (!row.visible) {
    row.sortable = false
    row.filterable = false
    row.searchable = false
  }
}

function resetRow(row: FieldRow) {
  row.label = row.defaults.label
  row.visible = true
  row.sortable = row.defaults.sortable
  row.filterable = row.defaults.filterable
  row.searchable = row.defaults.searchable
}

/* ====================================================================== 提交体（必须与后端 schema 字段一致） */
/** 显示设置提交体（= `BuiltinViewUpdateIn`：仅 tab_name / default_sort） */
function buildViewPayload(): BuiltinViewPayload {
  return {
    tab_name: tabName.value.trim() || null,
    default_sort: defaultSort.value.trim() || null,
  }
}

function toFieldPayload(f: BuiltinFieldSetting, index: number): BuiltinFieldItemPayload {
  return {
    field_key: f.key,
    label: (f.label || '').trim() || f.defaults.label,
    visible: f.visible,
    sort: index,
    sortable: f.visible && f.sortable,
    filterable: f.visible && f.filterable,
    searchable: f.visible && f.searchable,
  }
}

/** 字段设置提交体（= `BuiltinFieldsUpdateIn`：{ fields: [...] }，顺序即 sort） */
function buildFieldsPayload() {
  return {
    fields: fields.value
      .filter((f) => !f.is_custom)
      .map((f, i) => toFieldPayload(f, i)),
  }
}

function detailFieldsPayload(d: BuiltinLedgerDetail) {
  return {
    fields: (d.fields || [])
      .filter((f) => !f.is_custom)
      .map((f, i) => toFieldPayload(f, i)),
  }
}

/* ====================================================================== 自定义字段提交体（键必须与 schema 一致） */
function buildCustomCreatePayload(): CustomFieldCreatePayload {
  const f = customForm.value
  const visible = !!f.visible
  const isText = f.kind === 'text'
  const canSearch = f.kind === 'str' || f.kind === 'text'
  return {
    label: (f.label || '').trim(),
    kind: f.kind,
    required: !!f.required,
    visible: visible,
    sort: f.sort ?? null,
    sortable: visible && !!f.sortable,
    filterable: visible && !isText && !!f.filterable,
    searchable: visible && canSearch && !!f.searchable,
    max_len: isText || f.kind === 'str' ? (f.max_len ?? null) : null,
    min_value: f.kind === 'int' ? (f.min_value ?? null) : null,
    max_value: f.kind === 'int' ? (f.max_value ?? null) : null,
    pattern: f.kind === 'str' ? ((f.pattern || '').trim() || null) : null,
    choices:
      f.kind === 'choice'
        ? (f.choices || []).map((c) => ({ value: (c.value || '').trim(), label: (c.label || '').trim() }))
        : null,
    hint: (f.hint || '').trim(),
    default_value: (f.default_value || '').trim() || null,
  }
}

function buildCustomUpdatePayload(): CustomFieldUpdatePayload {
  const p = buildCustomCreatePayload()
  return {
    label: p.label,
    required: p.required,
    visible: p.visible,
    sort: p.sort,
    sortable: p.sortable,
    filterable: p.filterable,
    searchable: p.searchable,
    max_len: p.max_len,
    min_value: p.min_value,
    max_value: p.max_value,
    pattern: p.pattern,
    choices: p.choices,
    hint: p.hint,
    default_value: p.default_value,
  }
}

function onCustomKindChange(kind: CustomFieldKind) {
  const f = customForm.value
  if (kind === 'text') {
    f.max_len = f.max_len || 2000
    f.filterable = false
  } else if (kind === 'str') {
    f.max_len = f.max_len || 255
  }
  if (kind !== 'str' && kind !== 'text') f.searchable = false
}

function defaultPlaceholder(): string {
  switch (customForm.value.kind) {
    case 'int':
      return '整数，如 10'
    case 'date':
      return 'YYYY-MM-DD（业务日期）'
    case 'datetime':
      return 'YYYY-MM-DD HH:mm[:ss]'
    case 'choice':
      return '可填码值或中文（如 甲）'
    case 'bool':
      return '是 / 否 / true / false'
    default:
      return '可空'
  }
}

function openCreateCustom() {
  customEditingId.value = null
  customKey.value = ''
  customForm.value = newCustomForm()
  customDlg.value = true
}

function openEditCustom(row: FieldRow) {
  if (!row.custom_id) return
  customEditingId.value = row.custom_id
  customKey.value = row.key
  customForm.value = {
    label: row.label,
    kind: row.kind as CustomFieldKind,
    required: !!row.required,
    visible: !!row.visible,
    sort: row.sort_value ?? null,
    sortable: !!row.sortable,
    filterable: !!row.filterable,
    searchable: !!row.searchable,
    max_len: row.max_len,
    min_value: row.min_value,
    max_value: row.max_value,
    pattern: row.pattern || '',
    choices: row.choices?.length ? row.choices.map((c) => ({ ...c })) : [{ value: '', label: '' }],
    hint: row.hint || '',
    default_value: row.default_value || '',
  }
  customDlg.value = true
}

async function saveCustom() {
  const c = current.value
  if (!c) return
  const f = customForm.value
  if (!(f.label || '').trim()) {
    ElMessage.warning('请填写字段显示名称')
    return
  }
  if (f.kind === 'choice' && !(f.hint || '').trim()) {
    ElMessage.warning('枚举字段必须填写提示文案（hint）')
    return
  }
  savingCustom.value = true
  try {
    const detail = customEditingId.value
      ? await updateCustomField(c.code, customEditingId.value, buildCustomUpdatePayload())
      : await createCustomField(c.code, buildCustomCreatePayload())
    applyDetail(detail)
    customDlg.value = false
    ElMessage.success(customEditingId.value ? '自定义字段已保存（立即生效）' : '自定义字段已创建（立即生效）')
    await syncListSummary()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    savingCustom.value = false
  }
}

async function removeCustom(row: FieldRow) {
  const c = current.value
  if (!c || !row.custom_id) return
  try {
    await ElMessageBox.confirm(
      `将删除自定义字段「${row.label}」（${row.key}）。` +
        (row.has_data
          ? '该字段已有数据，系统会阻止删除，请改用「编辑 → 隐藏」。'
          : '该字段没有数据，删除后不可恢复。'),
      '删除自定义字段？',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    const detail = await deleteCustomField(c.code, row.custom_id)
    applyDetail(detail)
    ElMessage.success('自定义字段已删除')
    await syncListSummary()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

/* ====================================================================== 保存 / 重置 */
async function saveView() {
  const c = current.value
  if (!c) return
  savingView.value = true
  try {
    const detail = await updateBuiltinView(c.code, buildViewPayload())
    applyDetail(detail)
    ElMessage.success('显示设置已保存（立即生效）')
    await syncListSummary()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    savingView.value = false
  }
}

async function saveFields() {
  const c = current.value
  if (!c) return
  savingFields.value = true
  try {
    const detail = await updateBuiltinFields(c.code, buildFieldsPayload())
    applyDetail(detail)
    ElMessage.success('字段设置已保存（立即生效）')
    await syncListSummary()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    savingFields.value = false
  }
}

async function resetFields() {
  const c = current.value
  if (!c) return
  try {
    await ElMessageBox.confirm(
      `将「${c.title}」的全部字段恢复为代码默认（显示名 / 显隐 / 顺序 / 排序筛选开关），不影响已存数据与台账级显示设置。`,
      '恢复字段默认？',
      { type: 'warning', confirmButtonText: '恢复默认', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  resetting.value = true
  try {
    const detail = await resetBuiltinFields(c.code)
    applyDetail(detail)
    ElMessage.success('已恢复字段默认')
    await syncListSummary()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    resetting.value = false
  }
}

/** 保存/重置后同步左侧摘要（覆盖项数量等） */
async function syncListSummary() {
  try {
    const res = await fetchBuiltinSettings()
    items.value = res.items || []
  } catch {
    // 摘要刷新失败不影响当前编辑区
  }
}

onMounted(() => {
  void reload()
})
</script>

<style scoped>
.editor {
  min-width: 0;
}
.nav-group {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 12px 4px;
  font-size: 12px;
  color: var(--dsj-text-3);
  font-weight: 600;
}
.nav-empty {
  padding: 12px;
  font-size: 12px;
}
.card-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 4px;
}
.field-id {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
</style>
