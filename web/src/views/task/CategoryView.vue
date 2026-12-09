<template>
  <!--
    任务分类维护（docs/22 §5.3）——取代原「任务模板」页。
    一句话：**分类 = 一级（运维/专项）+ 名字 + 一句话说明 + 一段简化版 Markdown 模板 + ≤5 个变量**。
    不做 code / 排序 / 适用类型的自由输入（code 自动生成、类型由一级决定、排序用上下箭头），让新同学 3 分钟能加一个分类。
  -->
  <PageContainer title="任务分类" :sub="`维护任务分类及其问题描述模板：建单时选分类，问题描述按模板自动铺好（模板 ≤ ${LIMITS.maxLines} 行、变量 ≤ ${LIMITS.maxVariables} 个）`">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-button v-if="canWrite" type="primary" :icon="Plus" @click="openCreate">新建分类</el-button>
      <el-tooltip v-else content="没有「新建/编辑分类」权限：可查看，修改请在「权限配置」里授权 task_category:write" placement="bottom">
        <span><el-button type="primary" :icon="Plus" disabled>新建分类</el-button></span>
      </el-tooltip>
    </template>

    <!-- 顶部说明：解释"分类"与旧"模板"的关系，避免管理员找不到原来的功能 -->
    <el-alert type="info" :closable="false" show-icon class="mb-12"
      title="原来的「任务模板」已合并为「任务分类」：建单时先选分类，问题描述就会按该分类的正文模板自动铺好；内置分类可改模板、可恢复默认，不能删除。" />

    <div class="card">
      <el-tabs v-model="activeType" @tab-change="onTabChange">
        <el-tab-pane v-for="t in TYPE_TABS" :key="t.value" :name="t.value">
          <template #label>
            <span class="tab-label">
              {{ t.label }}
              <span class="text-3 tab-count">{{ countOf(t.value) }}</span>
            </span>
          </template>
        </el-tab-pane>
      </el-tabs>

      <div class="toolbar">
        <el-input v-model="keyword" placeholder="搜索分类名 / 说明" clearable :prefix-icon="Search" style="width: 240px" />
        <el-checkbox v-model="showDisabled" label="显示已停用" />
        <div class="spacer" />
        <span class="text-3">共 {{ filteredRows.length }} 个分类</span>
      </div>

      <el-table v-loading="loading" :data="filteredRows" size="default" row-key="id">
        <el-table-column label="分类名" min-width="150">
          <template #default="{ row }: { row: any }">
            <span class="cat-name">{{ row.name }}</span>
            <el-tag v-if="row.is_system" size="small" type="info" effect="plain" class="cat-badge">内置</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="一句话说明" min-width="220" show-overflow-tooltip>
          <template #default="{ row }: { row: any }">
            <span :class="{ 'text-3': !row.description }">{{ row.description || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="变量数" width="86" align="center">
          <template #default="{ row }: { row: any }">
            <span :class="{ 'text-3': !(row.variables || []).length }">{{ (row.variables || []).length }}</span>
          </template>
        </el-table-column>
        <el-table-column label="正文模板" width="96" align="center">
          <template #default="{ row }: { row: any }">
            <el-tooltip :content="row.content_template ? `共 ${tplStats(row).lines} 行 / ${tplStats(row).chars} 字` : '该分类不预填正文（兜底分类，避免用户还要删模板字）'" placement="top">
              <el-tag size="small" :type="row.content_template ? 'success' : 'info'" effect="plain">
                {{ row.content_template ? `${tplStats(row).lines} 行` : '无模板' }}
              </el-tag>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="任务数" width="90" align="center">
          <template #default="{ row }: { row: any }">
            <el-tooltip v-if="Number(row.task_count) > 0" content="已引用该分类的任务数：>0 时不能删除，也不能改所属一级" placement="top">
              <span class="num">{{ row.task_count }}</span>
            </el-tooltip>
            <span v-else class="text-3">0</span>
          </template>
        </el-table-column>
        <el-table-column label="排序" width="112" align="center">
          <template #default="{ row, $index }: { row: any; $index: number }">
            <div class="sort-cell">
              <span class="mono text-3 sort-no">{{ row.sort }}</span>
              <el-button v-if="canWrite" link :icon="Top" :disabled="$index === 0" @click="move(row, -1)" />
              <el-button v-if="canWrite" link :icon="Bottom" :disabled="$index === filteredRows.length - 1" @click="move(row, 1)" />
            </div>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="80" align="center">
          <template #default="{ row }: { row: any }">
            <el-switch
              v-model="row.enabled"
              :disabled="!canWrite || patchBusy === row.id"
              :loading="patchBusy === row.id"
              @change="(v: any) => toggleEnabled(row, v)"
            />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="240" fixed="right">
          <template #default="{ row }: { row: any }">
            <div class="row-ops">
              <el-button v-if="canWrite" size="small" text type="primary" @click="openEdit(row)">编辑</el-button>
              <el-button v-if="canWrite && row.is_system" size="small" text @click="resetToDefault(row)">恢复默认</el-button>
              <el-button
                v-if="canDelete && !row.is_system"
                size="small"
                text
                type="danger"
                :disabled="Number(row.task_count) > 0"
                @click="removeCategory(row)"
              >删除</el-button>
              <el-button v-if="canWrite" size="small" text :icon="View" @click="previewRow(row)">预览</el-button>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState :description="keyword ? '没有匹配的分类' : '这个一级下还没有分类'">
            <el-button v-if="canWrite" type="primary" :icon="Plus" @click="openCreate">新建分类</el-button>
          </EmptyState>
        </template>
      </el-table>
    </div>

    <!-- ============================ 新建 / 编辑弹窗 ============================ -->
    <el-dialog
      v-model="dialogVisible"
      :title="isNew ? '新建任务分类' : `编辑分类：${form.name}`"
      width="1080px"
      top="4vh"
      @closed="onDialogClosed"
    >
      <!-- AI 降级黄条（docs/22 §5.3）：AI 不可用时用内置骨架生成，必须明确告诉用户要手工调整 -->
      <el-alert
        v-if="aiDegraded"
        type="warning"
        :closable="false"
        show-icon
        class="mb-12"
        title="AI 不可用，已用内置骨架生成模板，请手工调整"
      >
        <div v-if="aiWarnings.length" class="ai-warn">
          <div v-for="(w, i) in aiWarnings" :key="i">· {{ w }}</div>
        </div>
      </el-alert>

      <el-form ref="formRef" :model="form" :rules="rules" label-width="104px" label-position="right">
        <el-row :gutter="16">
          <el-col :span="10">
            <el-form-item label="分类名称" prop="name">
              <el-input v-model="form.name" :maxlength="LIMITS.maxName" show-word-limit placeholder="如：数据授权、专项治理" />
            </el-form-item>
          </el-col>
          <el-col :span="14">
            <el-form-item label="所属一级" prop="task_type">
              <el-radio-group v-model="form.task_type" :disabled="typeLocked">
                <el-radio-button v-for="t in TASK_CATEGORY_TYPE_OPTIONS" :key="t.value" :value="t.value">{{ t.label }}</el-radio-button>
              </el-radio-group>
              <div class="form-hint term-hint">
                <el-icon><InfoFilled /></el-icon>
                <span v-if="typeLocked">已有 {{ form.task_count }} 个任务引用该分类，所属一级已锁定（改一级会让历史任务口径突变；要换请新建分类）</span>
                <span v-else>{{ typeHelp }}</span>
              </div>
            </el-form-item>
          </el-col>
        </el-row>

        <el-form-item label="一句话说明">
          <el-input
            v-model="form.description"
            :maxlength="LIMITS.maxDescription"
            show-word-limit
            placeholder="在下拉里给同事看的一句话，如：授权申请、权限变更、回收"
          />
          <div class="form-hint">建单选分类时，这里的内容显示在分类名右侧，帮助同事选对分类（可留空）</div>
        </el-form-item>

        <el-divider content-position="left">
          问题描述模板
          <el-tooltip placement="top">
            <template #content>
              简化版 Jinja2：用 <code v-pre>{{ 变量名 }}</code> 留空位；系统变量 title / today / reporter / due_date 自动带入，不用声明。
              不支持 <code v-pre>{% %}</code> 控制语句。
            </template>
            <el-icon class="divider-help"><QuestionFilled /></el-icon>
          </el-tooltip>
        </el-divider>

        <!-- AI 一键生成（docs/22 §5.3 / §4.7）：结果**不自动保存**，只灌进编辑区 -->
        <div class="ai-panel">
          <el-input
            v-model="aiBrief"
            type="textarea"
            :rows="2"
            :maxlength="500"
            show-word-limit
            placeholder="一句话描述你想要什么，如：数据授权类任务，需要申请人、权限范围、生效时间，处理结论写在后面"
          />
          <div class="ai-actions">
            <el-tooltip :content="canAiDraft ? 'AI 生成/润色模板与变量（生成后仍需你点保存）' : '没有 task_category:ai_draft 权限'" placement="top">
              <span>
                <el-button type="primary" :icon="MagicStick" :loading="aiRunning" :disabled="!canAiDraft" @click="runAiDraft">
                  {{ form.content_template?.trim() ? '✨ AI 润色/精简当前模板' : '✨ AI 一键生成模板和变量' }}
                </el-button>
              </span>
            </el-tooltip>
            <span class="text-3 ai-tip">AI 只生成草稿，不会自动保存；生成后请核对行数、变量是否贴切</span>
          </div>
        </div>

        <el-row :gutter="16">
          <el-col :span="14">
            <el-form-item label="正文模板" prop="content_template">
              <el-input
                v-model="form.content_template"
                type="textarea"
                :rows="14"
                class="mono tpl-input"
                :placeholder="TPL_PLACEHOLDER"
              />
              <div class="tpl-meta" :class="{ over: tplOver }">
                <span>{{ stats.lines }} / {{ LIMITS.maxLines }} 行</span>
                <span>{{ stats.chars }} / {{ LIMITS.maxChars }} 字</span>
                <span v-if="tplOver" class="text-danger">超出上限，保存前请精简</span>
                <span v-if="undeclaredVars.length" class="text-warning">
                  模板里用到但未声明的变量：{{ undeclaredVars.join('、') }}
                </span>
              </div>
            </el-form-item>
          </el-col>
          <el-col :span="10">
            <el-form-item label="实时预览">
              <div class="preview-box">
                <MarkdownView v-if="previewText" :content="previewText" />
                <div v-else class="preview-empty text-3">模板为空：建单选到该分类时不会预填正文</div>
              </div>
            </el-form-item>
          </el-col>
        </el-row>

        <el-form-item label="变量">
          <div class="vars">
            <div v-if="!form.variables.length" class="text-3 vars-empty">
              没有变量时，模板就是一段固定文字（标题/日期等用系统变量自动带入即可）
            </div>
            <div v-for="(v, i) in form.variables" :key="i" class="var-row">
              <el-input v-model="v.name" placeholder="变量名，如 applicant" size="small" style="width: 150px" class="mono"
                :class="{ 'is-bad': !!varNameError(v) }" />
              <el-input v-model="v.label" placeholder="界面上的中文名" size="small" style="width: 140px" />
              <el-select v-model="v.type" size="small" style="width: 110px">
                <el-option v-for="t in TASK_CATEGORY_VAR_TYPES" :key="t.value" :label="t.label" :value="t.value" />
              </el-select>
              <el-checkbox v-model="v.required" size="small">必填</el-checkbox>
              <el-input v-model="v.placeholder" placeholder="输入提示（可选）" size="small" style="width: 170px" />
              <el-tooltip content="插入到模板光标所在的变量占位（追加到末尾）" placement="top">
                <el-button size="small" text :icon="Position" @click="appendVarPlaceholder(v)" />
              </el-tooltip>
              <el-button size="small" text type="danger" :icon="Delete" @click="form.variables.splice(i, 1)" />
              <span v-if="varNameError(v)" class="var-err text-danger">{{ varNameError(v) }}</span>
            </div>
            <div class="vars-foot">
              <el-tooltip :content="form.variables.length >= LIMITS.maxVariables ? `最多 ${LIMITS.maxVariables} 个变量（后端强校验，超过会被 422 拒绝）` : '再添加一个变量'" placement="top">
                <span>
                  <el-button size="small" :icon="Plus" :disabled="form.variables.length >= LIMITS.maxVariables" @click="addVar">
                    添加变量（{{ form.variables.length }}/{{ LIMITS.maxVariables }}）
                  </el-button>
                </span>
              </el-tooltip>
              <span class="text-3 vars-hint">
                变量名规则：小写字母开头，只含小写字母/数字/下划线；系统变量
                <code v-for="s in SYSTEM_VARS" :key="s.name" v-pre>{{ title }}</code>
                由系统自动填，不要在此声明
              </span>
            </div>
            <div class="sys-vars">
              可用系统变量（点击插入，自动带入真实值）：
              <el-tooltip
                v-for="s in SYSTEM_VARS"
                :key="s.name"
                :content="`${s.help}；点击插入 {{ ${s.name} }}`"
                placement="top"
              >
                <span class="sys-var" @click="insertSystemVar(s.name)">
                  {{ s.label }} <code>{{ sysVarPlaceholder(s.name) }}</code>
                </span>
              </el-tooltip>
            </div>
          </div>
        </el-form-item>

        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
          <span class="text-3" style="margin-left: 8px">停用后建单下拉不再出现（存量任务仍显示该分类并标「已停用」）</span>
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button v-if="canWrite" type="primary" :loading="saving" @click="save">保存</el-button>
        <el-tooltip v-else content="没有 task_category:write 权限，只能查看" placement="top">
          <span><el-button type="primary" disabled>保存</el-button></span>
        </el-tooltip>
      </template>
    </el-dialog>

    <!-- 预览（只读）：看模板渲染后的样子 + 变量控件形态 -->
    <el-dialog v-model="previewVisible" :title="`预览：${previewRowData?.name || ''}`" width="760px">
      <div class="preview-wrap">
        <div v-if="(previewRowData?.variables || []).length" class="preview-vars">
          <div class="preview-vars-title">建单时这里会出现 {{ (previewRowData?.variables || []).length }} 个填空控件</div>
          <div class="preview-vars-grid">
            <div v-for="v in previewRowData?.variables || []" :key="v.name" class="pv-item">
              <span class="vf-label">{{ v.label || v.name }}<span v-if="v.required" class="req">*</span></span>
              <el-input size="small" disabled :placeholder="v.placeholder || (v.type === 'date' ? '选择日期' : '填写')" />
            </div>
          </div>
        </div>
        <MarkdownView v-if="previewRowText" :content="previewRowText" class="preview-md" />
        <EmptyState v-else description="该分类不预填正文（兜底分类）" />
      </div>
    </el-dialog>
  </PageContainer>
</template>

<script setup lang="ts">
import { Bottom, Delete, InfoFilled, MagicStick, Plus, Position, QuestionFilled, Refresh, Search, Top, View } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { FormInstance, FormRules } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import {
  aiDraftTaskCategory,
  createTaskCategory,
  deleteTaskCategory,
  getTaskCategory,
  listTaskCategories,
  patchTaskCategory,
  resetTaskCategory,
  templateStats,
  updateTaskCategory,
  usedVarsInTemplate,
  type TaskCategory,
  type TaskCategoryType,
  type TaskCategoryVariable,
} from '@/api/taskCategory'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import MarkdownView from '@/components/markdown/MarkdownView.vue'
import { useAuthStore } from '@/stores/auth'
import { TASK_CATEGORY_LIMITS, TASK_CATEGORY_SYSTEM_VARS, TASK_CATEGORY_TYPE_OPTIONS, TASK_CATEGORY_VAR_TYPES } from '@/utils/constants'

/**
 * 任务分类维护（docs/22 §5.3）。接口：
 * - GET    /task-categories?include_disabled=1        列表（含 `task_count`）
 * - POST   /task-categories                           新建
 * - PUT    /task-categories/{id}                      更新（内置只能改说明/模板/变量/启用/排序）
 * - PATCH  /task-categories/{id}  {enabled, sort}     启用停用 / 排序
 * - POST   /task-categories/{id}/reset                内置恢复默认
 * - DELETE /task-categories/{id}                      删除自定义（有任务引用 → 409）
 * - POST   /task-categories/ai-draft                  一句话 → 模板 + 变量（不自动保存）
 *
 * 权限：页面码 `task.category`（路由守卫已拦）；按钮按 3 个动作码显隐
 * （`task_category:write` / `task_category:delete` / `task_category:ai_draft`）。
 */
const auth = useAuthStore()
const canWrite = computed(() => auth.has('task_category:write'))
const canDelete = computed(() => auth.has('task_category:delete'))
const canAiDraft = computed(() => auth.has('task_category:ai_draft'))

const LIMITS = TASK_CATEGORY_LIMITS
const SYSTEM_VARS = TASK_CATEGORY_SYSTEM_VARS
const SYSTEM_VAR_NAMES = SYSTEM_VARS.map((s) => s.name)

const TYPE_TABS = TASK_CATEGORY_TYPE_OPTIONS
const activeType = ref<TaskCategoryType>('ops')
const rows = ref<TaskCategory[]>([])
const loading = ref(false)
const keyword = ref('')
const showDisabled = ref(true)
/** 单行 PATCH（启用/排序）进行中的行 id，避免连点 */
const patchBusy = ref<number | null>(null)

const TPL_PLACEHOLDER = `# {{title}}

#### 背景
- 工单类型：数据授权
- 提出人：{{reporter}}

#### 需要什么
- 申请人：{{applicant}}
- 所需权限：{{scope}}

#### 处理结论
（处理完成后填写）`

/* ------------------------------------------------------------------ 列表 */
function countOf(type: TaskCategoryType) {
  return rows.value.filter((r) => r.task_type === type).length
}

const filteredRows = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  const list = rows.value
    .filter((r) => r.task_type === activeType.value)
    .filter((r) => showDisabled.value || r.enabled)
    .filter((r) => !kw || `${r.name} ${r.description || ''} ${r.code}`.toLowerCase().includes(kw))
  // 后端按 sort 返回；这里再稳一手（本地排序不影响后端顺序，箭头移动后本地即时反映）
  return [...list].sort((a, b) => Number(a.sort) - Number(b.sort) || a.id - b.id)
})

async function load() {
  loading.value = true
  try {
    const list = await listTaskCategories({ include_disabled: true })
    rows.value = Array.isArray(list) ? list : ((list as any)?.items || [])
  } catch {
    rows.value = []
  } finally {
    loading.value = false
  }
}

function onTabChange() {
  keyword.value = ''
}

function tplStats(row: TaskCategory) {
  return templateStats(row.content_template)
}

/** 上下箭头调整排序（docs/22 §5.3：首版用 sort 数字即可） */
async function move(row: TaskCategory, dir: -1 | 1) {
  const list = filteredRows.value
  const i = list.findIndex((r) => r.id === row.id)
  const j = i + dir
  if (i < 0 || j < 0 || j >= list.length) return
  const other = list[j]
  // 两条互换 sort 值（挨得近时补一个偏移，避免同值）
  const a = Number(row.sort)
  const b = Number(other.sort)
  const ns = a === b ? b + dir * -1 : b
  const no = a === b ? ns - dir * -1 : a
  patchBusy.value = row.id
  try {
    await Promise.all([patchTaskCategory(row.id, { sort: ns }), patchTaskCategory(other.id, { sort: no })])
    row.sort = ns
    other.sort = no
    rows.value = [...rows.value]
  } catch {
    /* http.ts 已 toast；重新拉一次保证与后端一致 */
    await load()
  } finally {
    patchBusy.value = null
  }
}

async function toggleEnabled(row: TaskCategory, val: boolean) {
  if (!canWrite.value) return
  patchBusy.value = row.id
  try {
    await patchTaskCategory(row.id, { enabled: val })
    ElMessage.success(val ? `已启用「${row.name}」` : `已停用「${row.name}」`)
  } catch {
    row.enabled = !val // 失败回滚，别让界面显示成"已停用"
  } finally {
    patchBusy.value = null
  }
}

/* ------------------------------------------------------------------ 新建 / 编辑 */
const dialogVisible = ref(false)
const isNew = ref(false)
const editingId = ref<number | null>(null)
const saving = ref(false)
const formRef = ref<FormInstance>()
const form = reactive<any>({
  name: '',
  task_type: 'ops' as TaskCategoryType,
  description: '',
  content_template: '',
  variables: [] as TaskCategoryVariable[],
  enabled: true,
  /** 编辑时后端给的任务引用数：>0 → 一级锁定（docs/22 §4.6.3） */
  task_count: 0,
})
const typeLocked = computed(() => !isNew.value && Number(form.task_count) > 0)

const typeHelp = computed(() => TASK_CATEGORY_TYPE_OPTIONS.find((t) => t.value === form.task_type)?.help || '')

const rules: FormRules = {
  name: [
    { required: true, message: '请输入分类名称', trigger: 'blur' },
    { max: LIMITS.maxName, message: `最多 ${LIMITS.maxName} 个字`, trigger: 'blur' },
  ],
  task_type: [{ required: true, message: '请选择所属一级', trigger: 'change' }],
}

const stats = computed(() => templateStats(form.content_template))
const tplOver = computed(() => stats.value.lines > LIMITS.maxLines || stats.value.chars > LIMITS.maxChars)

/** 模板里用到、但没在变量表声明的业务变量（保存前提示，后端也会 422） */
const undeclaredVars = computed(() => {
  const declared = (form.variables || []).map((v: TaskCategoryVariable) => v.name).filter(Boolean)
  return usedVarsInTemplate(form.content_template, SYSTEM_VAR_NAMES).filter((n) => !declared.includes(n))
})

/** 变量名合法性（后端规则：^[a-z][a-z0-9_]{0,19}$，且不能与系统变量重名） */
function varNameError(v: TaskCategoryVariable): string {
  const name = String(v.name || '').trim()
  if (!name) return '变量名必填'
  if (SYSTEM_VAR_NAMES.includes(name)) return `${name} 是系统变量，无需声明`
  if (!/^[a-z][a-z0-9_]{0,19}$/.test(name)) return '需小写字母开头，只含小写字母/数字/下划线'
  const dup = (form.variables || []).filter((x: TaskCategoryVariable) => x.name === name).length > 1
  if (dup) return '变量名重复'
  return ''
}

/** 预览：把变量替换成示例值（`{{x}}` → `[中文名]`），系统变量替换成真实示例 */
const previewText = computed(() => {
  let md = form.content_template || ''
  const sys: Record<string, string> = {
    title: '【示例】dws_order_daily 今日未更新',
    today: new Date().toISOString().slice(0, 10),
    reporter: '张伟',
    due_date: new Date().toISOString().slice(0, 10),
  }
  for (const [k, v] of Object.entries(sys)) {
    md = md.replace(new RegExp(`\\{\\{\\s*${k}\\s*\\}\\}`, 'g'), v)
  }
  for (const v of form.variables || []) {
    if (!v.name) continue
    md = md.replace(new RegExp(`\\{\\{\\s*${v.name}\\s*\\}\\}`, 'g'), `【${v.label || v.name}】`)
  }
  return md
})

function openCreate() {
  isNew.value = true
  editingId.value = null
  aiDegraded.value = false
  aiWarnings.value = []
  aiBrief.value = ''
  Object.assign(form, {
    name: '',
    task_type: activeType.value,
    description: '',
    content_template: '',
    variables: [],
    enabled: true,
    task_count: 0,
  })
  dialogVisible.value = true
}

async function openEdit(row: TaskCategory) {
  isNew.value = false
  editingId.value = row.id
  aiDegraded.value = false
  aiWarnings.value = []
  aiBrief.value = ''
  // 列表已带 content_template/variables；若后端列表省略了模板，再取详情
  let detail: any = row
  if (row.content_template === undefined) {
    detail = await getTaskCategory(row.id).catch(() => ({}) as TaskCategory)
  }
  Object.assign(form, {
    name: detail.name || '',
    task_type: detail.task_type || 'ops',
    description: detail.description || '',
    content_template: detail.content_template || '',
    variables: JSON.parse(JSON.stringify(detail.variables || [])),
    enabled: detail.enabled !== false,
    task_count: Number(detail.task_count ?? row.task_count ?? 0),
  })
  dialogVisible.value = true
}

async function getDetail(id: number): Promise<any> {
  return await getTaskCategory(id).catch(() => ({}))
}


function addVar() {
  if (form.variables.length >= LIMITS.maxVariables) {
    return ElMessage.warning(`最多 ${LIMITS.maxVariables} 个变量（后端强校验，超过会被拒绝）`)
  }
  form.variables.push({ name: '', label: '', type: 'text', required: false, placeholder: '' })
}

/** 把变量占位符追加到模板末尾（模板编辑器是 textarea，没法精确取光标，追加到末尾最稳） */
function appendVarPlaceholder(v: TaskCategoryVariable) {
  if (!v.name) return ElMessage.warning('先填变量名')
  form.content_template = `${form.content_template || ''}{{${v.name}}}`
}

function insertSystemVar(name: string) {
  form.content_template = `${form.content_template || ''}{{${name}}}`
}

/**
 * 系统变量的占位符文本（界面上显示 `{{ title }}`）。
 * ⚠️ 不能在模板里直接拼 `'{{'` —— Vue 的模板解析器会把 `{{` 当插值起始，报"未闭合字符串"。
 */
function sysVarPlaceholder(name: string) {
  return `{{ ${name} }}`
}

/* ------------------------------------------------------------------ AI 一键生成（docs/22 §4.7 / §5.3） */
const aiBrief = ref('')
const aiRunning = ref(false)
const aiDegraded = ref(false)
const aiWarnings = ref<string[]>([])

async function runAiDraft() {
  const brief = aiBrief.value.trim()
  if (!brief && !String(form.content_template || '').trim()) {
    return ElMessage.warning('先用一句话描述你想要什么样的分类/模板')
  }
  aiRunning.value = true
  try {
    const res = await aiDraftTaskCategory({
      brief: brief || form.name || '优化当前模板',
      task_type: form.task_type,
      category_name: form.name || undefined,
      current_template: form.content_template?.trim() || undefined,
    })
    // 结果**只灌进编辑区，不自动保存**（docs/22 §4.7）
    if (res?.name_suggestion && !form.name?.trim()) form.name = res.name_suggestion
    if (res?.description && !form.description?.trim()) form.description = res.description
    if (res?.content_template) form.content_template = res.content_template
    if (Array.isArray(res?.variables)) form.variables = res.variables.slice(0, LIMITS.maxVariables)
    aiDegraded.value = !!res?.degraded
    aiWarnings.value = res?.warnings || []
    if (res?.degraded) {
      ElMessage.warning('AI 不可用，已用内置骨架生成，请手工调整后再保存')
    } else {
      ElMessage.success('AI 已生成草稿，确认无误后点「保存」')
    }
  } catch {
    /* http.ts 已 toast */
  } finally {
    aiRunning.value = false
  }
}

/* ------------------------------------------------------------------ 保存 / 恢复默认 / 删除 */
/** 保存前预校验（后端仍是最终裁决，422 文案要能直接看懂） */
function precheck(): string | null {
  if (!form.name?.trim()) return '请输入分类名称'
  if (tplOver.value) return `正文模板超出上限：最多 ${LIMITS.maxLines} 行 / ${LIMITS.maxChars} 字`
  const vars = (form.variables || []) as TaskCategoryVariable[]
  if (vars.length > LIMITS.maxVariables) return `最多 ${LIMITS.maxVariables} 个变量`
  for (const v of vars) {
    if (!v.name?.trim()) return '变量名不能为空（不需要的变量请删除）'
    if (!v.label?.trim()) return `变量「${v.name}」缺中文名（会显示在建单的填空控件上）`
    // 与后端 `MAX_VARIABLE_LABEL_CHARS = 16` 同口径
    if (v.label.trim().length > 16) return `变量「${v.name}」中文名最多 16 个字`
    const err = varNameError(v)
    if (err) return `变量「${v.name}」：${err}`
  }
  const undeclared = undeclaredVars.value
  if (undeclared.length) return `模板里用到但未声明的变量：${undeclared.join('、')}`
  return null
}

async function save() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  const err = precheck()
  if (err) return ElMessage.warning(err)
  saving.value = true
  try {
    const payload = {
      task_type: form.task_type,
      name: form.name.trim(),
      description: (form.description || '').trim(),
      content_template: form.content_template || '',
      variables: (form.variables || []).map((v: TaskCategoryVariable) => ({
        name: v.name.trim(),
        label: v.label.trim(),
        type: v.type,
        required: !!v.required,
        placeholder: v.placeholder?.trim() || undefined,
      })),
    }
    if (isNew.value) {
      await createTaskCategory(payload)
      ElMessage.success('已创建')
    } else if (editingId.value) {
      // 内置分类：只提交允许改的字段（不传 name/task_type 也无妨，后端会忽略/拒绝；这里直接全量提交，由后端裁决）
      await updateTaskCategory(editingId.value, payload)
      ElMessage.success('已保存')
    }
    dialogVisible.value = false
    await load()
  } catch {
    /* http.ts 已 toast（含 CATEGORY_TYPE_LOCKED / TOO_MANY_VARIABLES / 变量校验 422） */
  } finally {
    saving.value = false
  }
}

async function resetToDefault(row: TaskCategory) {
  const hasTemplate = Boolean(String(row.content_template || '').trim())
  const ok = await ElMessageBox.confirm(
    hasTemplate
      ? `把「${row.name}」的分类说明、正文模板与变量恢复为内置默认？你自己改过的内容会丢失。`
      : `「${row.name}」的内置默认是「空正文模板」（兜底分类不预填）；恢复后现有模板会被清空。是否继续？`,
    '恢复默认',
    { type: 'warning', confirmButtonText: '恢复默认', cancelButtonText: '取消' },
  ).catch(() => false)
  if (!ok) return
  await resetTaskCategory(row.id)
    .then(() => ElMessage.success('已恢复默认'))
    .catch(() => undefined)
  await load()
}

async function removeCategory(row: TaskCategory) {
  const ok = await ElMessageBox.confirm(
    `删除分类「${row.name}」？删除后无法恢复；如果已有任务引用该分类，请先改为其他分类或停用。`,
    '删除分类',
    { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
  ).catch(() => false)
  if (!ok) return
  try {
    await deleteTaskCategory(row.id)
    ElMessage.success('已删除')
    await load()
  } catch {
    /* 409 CATEGORY_IN_USE：http.ts 已把后端 message（含任务数）toast 出来 */
  }
}

function onDialogClosed() {
  formRef.value?.clearValidate?.()
  aiDegraded.value = false
  aiWarnings.value = []
}

/* ------------------------------------------------------------------ 预览 */
const previewVisible = ref(false)
const previewRowData = ref<TaskCategory | null>(null)
const previewRowText = ref('')

function previewRow(row: TaskCategory) {
  previewRowData.value = row
  previewRowText.value = renderPreview(row.content_template || '', row.variables || [])
  previewVisible.value = true
}

/** 预览用渲染（前端粗渲染，只用于看版式；真实渲染以后端 `render` 为准） */
function renderPreview(tpl: string, vars: TaskCategoryVariable[]) {
  let md = tpl
  const sys: Record<string, string> = {
    title: '【示例】dws_order_daily 今日未更新',
    today: new Date().toISOString().slice(0, 10),
    reporter: '张伟',
    due_date: new Date().toISOString().slice(0, 10),
  }
  for (const [k, v] of Object.entries(sys)) md = md.replace(new RegExp(`\\{\\{\\s*${k}\\s*\\}\\}`, 'g'), v)
  for (const v of vars) {
    if (!v.name) continue
    md = md.replace(new RegExp(`\\{\\{\\s*${v.name}\\s*\\}\\}`, 'g'), `【${v.label || v.name}】`)
  }
  return md
}

onMounted(load)
</script>

<style scoped lang="scss">
.tab-label { display: inline-flex; align-items: center; gap: 6px; }
.tab-count { font-size: 12px; }

.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 10px;
}
.spacer { flex: 1; }

.cat-name { font-weight: 500; }
.cat-badge { margin-left: 6px; }
.sort-cell { display: inline-flex; align-items: center; gap: 2px; }
.sort-no { font-size: 12px; min-width: 18px; text-align: right; }
.row-ops { display: flex; align-items: center; flex-wrap: wrap; }

.mono { font-family: var(--dsj-font-mono); }

/* ---------- AI 面板 ---------- */
.ai-panel {
  margin: 0 0 12px;
  padding: 10px 12px;
  border-radius: var(--dsj-radius-sm);
  border: 1px dashed #c7d6ff;
  background: #f7f9ff;
}
.ai-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 8px;
  .ai-tip { font-size: 12px; }
}
.ai-warn { font-size: 12px; line-height: 1.7; }

/* ---------- 模板与预览（左右等高，F2） ---------- */
.tpl-input :deep(textarea) { font-family: var(--dsj-font-mono); font-size: 12px; line-height: 1.6; }
.tpl-meta {
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
  margin-top: 4px;
  font-size: 12px;
  color: var(--dsj-text-3);
  &.over { color: var(--dsj-danger); }
}
.preview-box {
  width: 100%;
  height: 322px; /* 与 14 行 textarea 视觉等高 */
  overflow: auto;
  padding: 8px 12px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 6px;
  background: var(--el-fill-color-lighter, #fafafa);
  font-size: 12px;
}
.preview-empty { display: flex; align-items: center; justify-content: center; height: 100%; }

/* ---------- 变量表 ---------- */
.vars { width: 100%; display: flex; flex-direction: column; gap: 8px; }
.vars-empty { font-size: 12px; }
.var-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.var-err { font-size: 11px; }
.vars-foot { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.vars-hint { font-size: 12px; }
.sys-vars {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--dsj-text-3);
}
.sys-var {
  cursor: pointer;
  padding: 1px 6px;
  border-radius: 10px;
  background: #eef3ff;
  color: var(--dsj-primary);
  code { font-family: var(--dsj-font-mono); }
  &:hover { background: #e0eaff; }
}
.divider-help { margin-left: 4px; cursor: help; color: var(--dsj-text-3); }

/* ---------- 预览弹窗 ---------- */
.preview-wrap { max-height: 66vh; overflow: auto; }
.preview-vars {
  margin-bottom: 12px;
  padding: 8px 10px;
  border: 1px dashed #c7d6ff;
  border-radius: var(--dsj-radius-sm);
  background: #f7f9ff;
}
.preview-vars-title { font-size: 12px; color: var(--dsj-text-2); margin-bottom: 6px; }
.preview-vars-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 12px; }
.pv-item { display: flex; flex-direction: column; gap: 2px; }
.vf-label {
  font-size: 12px;
  color: var(--dsj-text-2);
  .req { color: var(--dsj-danger); margin-left: 2px; }
}
.preview-md { border: 1px solid var(--dsj-border-soft); border-radius: 6px; padding: 10px 14px; }
</style>

