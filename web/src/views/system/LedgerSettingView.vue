<template>
  <PageContainer
    title="台账设置"
    sub="动态台账：给已有台账页面挂只读 Tab（数据源 + 只读 SQL）；内置台账：字段显示名 / 显隐 / 顺序 / 排序筛选开关 / Tab 文案"
  >
    <div class="mode-bar">
      <el-radio-group v-model="activeMode" size="small">
        <el-radio-button value="dynamic">动态台账</el-radio-button>
        <el-radio-button value="builtin">内置台账</el-radio-button>
      </el-radio-group>
      <span class="text-3 text-12">
        {{
          activeMode === 'builtin'
            ? '配置内置台账（下发台账 / 天算台账等）的显示与字段行为：保存后在台账页立即生效，不改表结构、不改侧栏菜单'
            : '动态台账 = 绑定数据源 + 只读 SQL 投影，以不可关闭的 Tab 挂在已有台账页面下'
        }}
      </span>
    </div>

    <template #actions>
      <template v-if="activeMode === 'dynamic'">
        <el-button :icon="Refresh" :loading="loading" @click="reload()">刷新</el-button>
        <el-button v-if="canWrite" type="primary" :icon="Plus" @click="startCreate">新建动态台账</el-button>
      </template>
    </template>

    <BuiltinLedgerSetting v-if="activeMode === 'builtin'" :can-write="canBuiltinWrite" />

    <template v-else>
    <el-alert
      v-if="loadError"
      class="mb-12"
      type="error"
      :closable="false"
      show-icon
      :title="`台账配置加载失败：${loadError}`"
    >
      <el-button size="small" @click="reload()">重试</el-button>
    </el-alert>

    <el-skeleton v-if="loading && !loadedOnce" :rows="10" animated />

    <div v-else class="settings-layout">
      <!-- ============================================ 左：按宿主台账页面分组 -->
      <aside class="settings-nav">
        <template v-for="g in groups" :key="g.host_ledger_code">
          <div class="nav-group">
            <span class="ellipsis">{{ g.host_title || g.host_ledger_code }}</span>
            <el-tag v-if="g.orphan" size="small" type="warning" effect="plain">页面已下线</el-tag>
            <span v-else class="text-3 text-12">{{ g.items.length }}</span>
          </div>
          <div
            v-for="it in g.items"
            :key="it.id"
            class="nav-item"
            :class="{ active: form?.id === it.id }"
            @click="selectDef(it)"
          >
            <span class="ellipsis">{{ it.name }}</span>
            <el-tag v-if="!it.enabled" size="small" type="info" effect="plain">停用</el-tag>
            <span
              v-else-if="it.last_verified_ok === false"
              class="dot dot-bad"
              title="最近一次试跑失败（保存前需重新试跑）"
            />
          </div>
        </template>
        <div v-if="!groups.length" class="nav-empty text-3">
          还没有动态台账。点右上「新建动态台账」开始配置。
        </div>
      </aside>

      <!-- ============================================ 右：编辑区 -->
      <div class="editor">
        <div v-if="!form" class="card">
          <el-empty :image-size="72" description="从左侧选一张台账，或右上「新建动态台账」" />
        </div>

        <template v-else>
          <!-- ① 基本信息 -->
          <div class="card">
            <div class="card-head">
              <h3 class="card-title">① 基本信息</h3>
              <div class="head-extra">
                <el-tag v-if="form.id" size="small" effect="plain" class="mono">{{ form.code }}</el-tag>
                <el-tag v-else size="small" type="success" effect="plain">新建</el-tag>
              </div>
            </div>

            <el-form label-width="128px" label-position="right">
              <el-form-item label="挂到台账页面" required>
                <el-select
                  v-model="form.host_ledger_code"
                  filterable
                  placeholder="选择宿主台账页面"
                  style="width: 320px"
                >
                  <el-option
                    v-for="h in hostOptions"
                    :key="h.code"
                    :label="h.title"
                    :value="h.code"
                  >
                    <span>{{ h.title }}</span>
                    <span class="text-3 text-12 mono opt-code">{{ h.code }}</span>
                  </el-option>
                </el-select>
                <div class="form-hint">
                  Tab 会出现在这个台账页面的标签栏里；<b>可见性 = 该页面的权限</b>（动态台账没有自己的菜单）。
                </div>
              </el-form-item>

              <el-form-item label="Tab 名称" required>
                <el-input v-model="form.name" maxlength="64" show-word-limit placeholder="如：订单日报" style="width: 320px" />
                <div class="form-hint">同一台账页面内不能重名（其他页面可以同名）。</div>
              </el-form-item>

              <el-form-item v-if="!form.id" label="台账编码" required>
                <el-input v-model="form.code" maxlength="48" placeholder="dl_order_daily" style="width: 320px" class="mono" />
                <div class="form-hint">
                  需形如 <code>dl_order_daily</code>（<code>dl_</code> + 小写字母开头，≤48 字符）。
                  <b>创建后不可修改</b>：它是接口路径与前端 Tab key。
                </div>
              </el-form-item>

              <el-form-item label="数据源" required>
                <el-select
                  v-model="form.ds_id"
                  filterable
                  placeholder="选择数据源"
                  style="width: 320px"
                >
                  <el-option
                    v-for="d in dsOptions"
                    :key="d.id"
                    :label="dsOptionLabel(d)"
                    :value="d.id"
                  >
                    <span>{{ d.name }}</span>
                    <span class="text-3 text-12 opt-code">{{ d.type_label || d.type }}</span>
                  </el-option>
                </el-select>
                <span v-if="currentDs" class="ds-state" :class="`ds-${currentDs.status}`">
                  {{ dsStateText(currentDs) }}
                </span>
                <div class="form-hint">
                  只列<b>启用</b>的数据源；动态台账只读查询，用的仍是该数据源配置的只读账号。
                </div>
              </el-form-item>

              <el-form-item label="说明">
                <el-input v-model="form.description" maxlength="255" placeholder="可选：这个 Tab 统计什么" style="width: 480px" />
              </el-form-item>

              <div class="grid grid-3">
                <el-form-item label="Tab 排序" label-width="88px">
                  <el-input-number v-model="form.sort" :min="0" :max="9999" :step="10" controls-position="right" />
                </el-form-item>
                <el-form-item label="单页上限" label-width="88px">
                  <el-input-number v-model="form.max_rows" :min="100" :max="50000" :step="500" controls-position="right" />
                </el-form-item>
                <el-form-item label="启用" label-width="60px">
                  <el-switch v-model="form.enabled" />
                </el-form-item>
              </div>
              <div class="form-hint indent-128">
                单页上限实际生效 <b>{{ effectiveRows }}</b> 行（服务端硬顶 5000）；导出上限
                <b>{{ Math.min(form.max_rows, 10000) }}</b> 行。停用后 Tab 从台账页面消失，但配置保留。
              </div>
            </el-form>
          </div>

          <!-- ② 查询语句 + 试跑 -->
          <div class="card">
            <div class="card-head">
              <h3 class="card-title">② 查询语句</h3>
              <div class="head-extra">
                <span v-if="lastVerified" class="text-12" :class="lastVerified.ok ? 'text-success' : 'text-danger'">
                  上次试跑 {{ lastVerified.ok ? '通过' : '失败' }} · {{ fmtTime(lastVerified.at) }}
                </span>
                <el-button
                  type="primary"
                  plain
                  :icon="VideoPlay"
                  :loading="verifying"
                  :disabled="!canVerify || !form.ds_id || !form.sql_text.trim()"
                  @click="verify()"
                >
                  试跑
                </el-button>
              </div>
            </div>

            <el-input
              v-model="form.sql_text"
              type="textarea"
              :rows="10"
              maxlength="20000"
              class="sql-input"
              placeholder="SELECT stat_date, shop_name, amount FROM ods.t_order_daily WHERE stat_date >= '2026-12-01'"
            />
            <div class="sql-meta">
              <span class="text-3 text-12">
                只允许 <code>SELECT</code> / <code>WITH</code> 单条只读语句（服务端会再校验一次：禁写、禁 DDL、禁多语句）。
                试跑由服务端执行并包一层 <code>LIMIT</code>，前端不经手任何数据库连接。
              </span>
              <span class="text-3 text-12 num">{{ form.sql_text.length }} / 20000</span>
            </div>

            <!-- 试跑结果 -->
            <div v-if="verifyResult" class="verify-box">
              <el-alert
                v-if="!verifyResult.ok"
                type="error"
                :closable="false"
                show-icon
                :title="verifyResult.message || '试跑失败'"
              >
                <div class="text-12">
                  <span v-if="verifyResult.error_code" class="mono">{{ verifyResult.error_code }}</span>
                  <span v-if="verifyResult.error_type" class="text-3"> · {{ verifyResult.error_type }}</span>
                </div>
              </el-alert>

              <template v-else>
                <div class="verify-head">
                  <el-tag type="success" size="small" effect="dark">试跑通过</el-tag>
                  <span class="text-2 text-12">
                    {{ verifyResult.columns.length }} 列 · {{ verifyResult.sample.length }} 行样例 · 耗时
                    <b class="num">{{ verifyResult.elapsed_ms }}</b> ms
                  </span>
                  <span v-if="verifyResult.truncated" class="text-3 text-12">（结果已截断，仅取前 20 行）</span>
                  <div class="spacer" />
                  <el-button size="small" :icon="MagicStick" @click="generateColumns()">
                    按此结果生成字段映射
                  </el-button>
                </div>
                <div class="verify-cols">
                  <el-tag v-for="c in verifyResult.columns" :key="c" size="small" effect="plain" class="mono">{{ c }}</el-tag>
                </div>
                <el-table :data="verifyResult.sample" size="small" border max-height="240" class="mt-8">
                  <el-table-column
                    v-for="c in verifyResult.columns"
                    :key="c"
                    :prop="c"
                    :label="c"
                    min-width="130"
                    show-overflow-tooltip
                  />
                </el-table>
              </template>
            </div>

            <el-alert
              v-else-if="!sqlVerified && form.id && form.last_verified_ok === false"
              class="mt-8"
              type="warning"
              :closable="false"
              show-icon
              title="这张台账最近一次试跑是失败的：修好 SQL 并试跑通过后才能保存。"
            />
          </div>

          <!-- ③ 字段映射 -->
          <div class="card">
            <div class="card-head">
              <h3 class="card-title">③ 字段映射</h3>
              <div class="head-extra">
                <span class="text-3 text-12">{{ form.columns.length }} 列</span>
                <el-button
                  size="small"
                  :icon="MagicStick"
                  :disabled="!verifyResult?.ok || !sqlVerified"
                  @click="generateColumns()"
                >
                  从试跑结果生成
                </el-button>
                <el-button size="small" :icon="Plus" @click="addCol()">添加一行</el-button>
              </div>
            </div>

            <el-table :data="form.columns" size="small" border row-key="_key" max-height="460" empty-text="点「从试跑结果生成」，或「添加一行」">
              <el-table-column label="#" width="86" align="center">
                <template #default="{ $index }">
                  <el-button
                    size="small"
                    text
                    :icon="ArrowUp"
                    :disabled="$index === 0"
                    title="上移"
                    @click="moveCol($index, -1)"
                  />
                  <el-button
                    size="small"
                    text
                    :icon="ArrowDown"
                    :disabled="$index === form.columns.length - 1"
                    title="下移"
                    @click="moveCol($index, 1)"
                  />
                </template>
              </el-table-column>

              <el-table-column label="SQL 列名" min-width="170">
                <template #default="{ row }">
                  <el-select
                    v-model="row.alias"
                    size="small"
                    filterable
                    allow-create
                    default-first-option
                    placeholder="选择或输入"
                    @change="onAliasChange(row as ColRow)"
                  >
                    <el-option v-for="c in verifyColumnNames" :key="c" :label="c" :value="c" />
                  </el-select>
                </template>
              </el-table-column>

              <el-table-column label="中文标题" min-width="150">
                <template #default="{ row }">
                  <el-input v-model="row.label" size="small" maxlength="64" placeholder="表头显示名" />
                </template>
              </el-table-column>

              <el-table-column label="类型" width="122">
                <template #default="{ row }">
                  <el-select v-model="row.kind" size="small" @change="onKindChange(row as ColRow)">
                    <el-option v-for="k in KIND_OPTIONS" :key="k.value" :label="k.label" :value="k.value" />
                  </el-select>
                </template>
              </el-table-column>

              <el-table-column label="可见" width="66" align="center">
                <template #default="{ row }">
                  <el-switch v-model="row.visible" size="small" @change="onVisibleChange(row as ColRow)" />
                </template>
              </el-table-column>

              <el-table-column label="导出" width="66" align="center">
                <template #default="{ row }">
                  <el-switch v-model="row.exportable" size="small" />
                </template>
              </el-table-column>

              <el-table-column label="可排序" width="76" align="center">
                <template #default="{ row }">
                  <el-switch v-model="row.sortable" size="small" @change="onSortableChange(row as ColRow)" />
                </template>
              </el-table-column>

              <el-table-column label="筛选" width="112">
                <template #default="{ row }">
                  <el-select v-model="row.filter_mode" size="small" :disabled="!row.visible">
                    <el-option
                      v-for="o in filterOptions(row.kind)"
                      :key="o.value"
                      :label="o.label"
                      :value="o.value"
                      :disabled="o.disabled"
                    />
                  </el-select>
                </template>
              </el-table-column>

              <el-table-column label="表头提示" min-width="140">
                <template #default="{ row }">
                  <el-input v-model="row.hint" size="small" maxlength="200" placeholder="可空" />
                </template>
              </el-table-column>

              <el-table-column label="" width="52" align="center">
                <template #default="{ $index }">
                  <el-button size="small" text type="danger" :icon="Delete" title="删除该列" @click="removeCol($index)" />
                </template>
              </el-table-column>
            </el-table>

            <el-form label-width="128px" class="mt-12">
              <el-form-item label="默认排序">
                <el-select
                  v-model="form.default_sort"
                  size="small"
                  clearable
                  placeholder="不预设（按源库返回顺序）"
                  style="width: 260px"
                >
                  <el-option
                    v-for="o in defaultSortOptions"
                    :key="o.value"
                    :label="o.label"
                    :value="o.value"
                  />
                </el-select>
                <div class="form-hint">只能选「可排序」的列；选中后按它排序（Tab 打开时不带 sort 参数就用它）。</div>
              </el-form-item>
            </el-form>
          </div>

          <!-- 底部操作 -->
          <div class="form-footer">
            <span v-if="!sqlVerified" class="text-3 text-12 footer-tip">
              保存前必须先用当前数据源与 SQL 试跑通过（防止存进必然报错的 SQL）。
            </span>
            <span v-else class="text-success text-12 footer-tip">当前 SQL 已试跑通过</span>
            <div class="spacer" />
            <el-button v-if="form.id && canDelete" type="danger" plain :loading="deleting" @click="askDelete">删除</el-button>
            <el-button v-if="canWrite" type="primary" :loading="saving" :disabled="!canSave" @click="save">保存</el-button>
          </div>
        </template>
      </div>
    </div>
    </template>

    <DangerConfirm
      v-model="deleteDlg"
      title="删除动态台账"
      :message="`将删除「${form?.name || ''}」及其全部列映射，源库数据不受影响。`"
      :warning="`删除后该 Tab 立刻从「${form?.host_ledger_code || ''}」页面消失，历史配置不可恢复。`"
      :expect-text="form?.code || ''"
      :loading="deleting"
      @confirm="doDelete"
    />
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowUp, Delete, MagicStick, Plus, Refresh, VideoPlay } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, ref } from 'vue'

import {
  createDynamicSetting,
  deleteDynamicSetting,
  fetchDynamicSetting,
  fetchDynamicSettings,
  updateDynamicSetting,
  verifyDynamicSql,
  type DynamicColIn,
  type DynamicDef,
  type DynamicFilterMode,
  type DynamicGroup,
  type DynamicHost,
  type DynamicKind,
  type DynamicPayload,
  type DynamicVerifyResult,
} from '@/api/ledgerDynamic'
import { errorMessage, safeGet } from '@/api/http'
import DangerConfirm from '@/components/common/DangerConfirm.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import { useAuthStore } from '@/stores/auth'
import { fmtTime } from '@/utils/format'
import BuiltinLedgerSetting from '@/views/system/components/BuiltinLedgerSetting.vue'

/**
 * 「台账设置」= 动态台账的**配置端**（docs/31 §8.4）。
 *
 * 三条硬约束（与后端契约一一对应，改动前先看 docs/31 §8.4）：
 *
 * 1. **未试跑成功前不能保存**：`canSave` 依赖 `verifiedKey === 当前 ds_id + sql_text`。
 *    只要改了数据源或 SQL，试跑结论立即作废（键不等），必须重跑 —— 避免把必然报错的 SQL 存进库，
 *    那种配置在查看端表现为"Tab 点了就报错"，比保存失败更难排查。
 * 2. **试跑只走后端**：`verifyDynamicSql()` 传 `ds_id + sql_text`，前端**没有任何数据库连接**。
 * 3. **提交体只能是后端 schema 的字段**（`extra="forbid"`）：`buildPayload()` 里多写一个
 *    `id` / `code` / `filterable` 就 422。`tests/test_dynamic_ledger_settings_view.py` 会解析它。
 */

const auth = useAuthStore()
/** 顶部模式：dynamic（现有动态台账配置，默认）/ builtin（docs/33 P1 内置台账配置） */
const activeMode = ref<'dynamic' | 'builtin'>('dynamic')
/** 内置台账配置写权限（默认仅 admin，docs/33 §9.2） */
const canBuiltinWrite = computed(() => auth.has('ledger_builtin:write') || auth.isAdmin)
/** 权限码（前端用**码**，不是 action_key —— 与 `auth.has('backup:create')` 同口径） */
const canWrite = computed(() => auth.has('ledger_dynamic:write') || auth.isAdmin)
const canDelete = computed(() => auth.has('ledger_dynamic:delete') || auth.isAdmin)
const canVerify = computed(() => auth.has('ledger_dynamic:verify') || auth.isAdmin)

const KIND_OPTIONS: { value: DynamicKind; label: string }[] = [
  { value: 'str', label: '文本' },
  { value: 'int', label: '整数' },
  { value: 'decimal', label: '小数' },
  { value: 'date', label: '日期' },
  { value: 'datetime', label: '日期时间' },
  { value: 'bool', label: '是/否' },
]

/** 表格行：列定义 + 稳定 key（列可上下移、删除，不能拿 index 当 key） */
interface ColRow extends DynamicColIn {
  _key: number
  id?: number | null
  /** 上一次的 alias：用于判断「中文标题是不是还等于旧列名的自动拷贝」 */
  _prevAlias?: string
}

interface FormState {
  id: number | null
  code: string
  name: string
  host_ledger_code: string
  ds_id: number | null
  sql_text: string
  description: string
  default_sort: string
  max_rows: number
  enabled: boolean
  sort: number
  columns: ColRow[]
  /** 后端记的最近一次试跑（只用于展示"上次试跑"） */
  last_verified_ok: boolean | null
}

const loading = ref(false)
const loadedOnce = ref(false)
const loadError = ref('')
const saving = ref(false)
const verifying = ref(false)
const deleting = ref(false)
const deleteDlg = ref(false)

const groups = ref<DynamicGroup[]>([])
const hosts = ref<DynamicHost[]>([])
const dsRows = ref<any[]>([])
const form = ref<FormState | null>(null)

/** 试跑通过时对应的 `ds_id::sql_text`；改任一项都会让它不匹配（= 结论作废） */
const verifiedKey = ref<string | null>(null)
const verifyResult = ref<DynamicVerifyResult | null>(null)
const lastVerified = ref<{ at: string; ok: boolean; msg: string } | null>(null)

/** 改挂宿主 = 改可见性，保存前要二次确认（docs/31 §8.4 末条） */
const originHost = ref<string | null>(null)

let seq = 0
const nextKey = () => ++seq

/* ====================================================================== 派生 */
const hostOptions = computed(() => {
  const known = new Set(hosts.value.map((h) => h.code))
  // 宿主 spec 已下线的老配置也要能显示（否则下拉看起来是空的，管理员不知道该改哪儿）
  const extra = groups.value
    .filter((g) => g.orphan && !known.has(g.host_ledger_code))
    .map((g) => ({ code: g.host_ledger_code, title: `${g.host_ledger_code}（页面已下线）` } as DynamicHost))
  return [...hosts.value, ...extra]
})

const dsOptions = computed(() =>
  (dsRows.value || []).filter((d) => d.enabled).map((d) => ({ ...d, type_label: d.type_label || d.type })),
)

const currentDs = computed(() => dsOptions.value.find((d) => d.id === form.value?.ds_id) || null)

const verifyColumnNames = computed(() => (verifyResult.value?.columns || []) as string[])

const currentKey = computed(() => {
  const f = form.value
  if (!f || !f.ds_id) return ''
  return `${f.ds_id}::${f.sql_text}`
})

/** 当前 SQL 是否"已试跑通过"（改 ds / 改 SQL 都作废） */
const sqlVerified = computed(() => !!currentKey.value && verifiedKey.value === currentKey.value)

const canSave = computed(() => {
  const f = form.value
  if (!f || !canWrite.value) return false
  if (!f.name.trim() || !f.host_ledger_code || !f.ds_id || !f.sql_text.trim()) return false
  if (!f.id && !/^dl_[a-z][a-z0-9_]{0,44}$/.test(f.code.trim())) return false
  if (!f.columns.length) return false
  return sqlVerified.value
})

const effectiveRows = computed(() => Math.min(Math.max(Number(form.value?.max_rows || 0), 100), 5000))

/** 默认排序候选：只有 sortable 列，正反两个方向 */
const defaultSortOptions = computed(() => {
  const cols = form.value?.columns.filter((c) => c.sortable && c.alias) || []
  return cols.flatMap((c) => [
    { value: c.alias, label: `${c.label || c.alias} ↑` },
    { value: `-${c.alias}`, label: `${c.label || c.alias} ↓` },
  ])
})

/* ====================================================================== 工具 */
function colRow(c: Partial<DynamicColIn> & { id?: number | null }): ColRow {
  return {
    _key: nextKey(),
    id: c.id ?? null,
    alias: c.alias || '',
    label: c.label || '',
    kind: (c.kind as DynamicKind) || 'str',
    visible: c.visible !== false,
    exportable: c.exportable !== false,
    sortable: !!c.sortable,
    filter_mode: (c.filter_mode as DynamicFilterMode) || 'none',
    hint: c.hint || '',
  }
}

/** 数据源下拉文案：**非 ok 的源也列出来但标出来**（否则"刚建还没检测"的源会凭空消失，管理员以为没建成） */
function dsOptionLabel(d: any): string {
  const kind = d.type_label || d.type
  if (d.status === 'ok') return `${d.name}（${kind}）`
  return `${d.name}（${kind}）· ${d.status === 'fail' ? '最近检测失败' : '未检测'}`
}

function dsStateText(d: any): string {
  const when = d.last_check_at ? fmtTime(d.last_check_at) : '从未检测'
  if (d.status === 'ok') return `连接正常 · ${when}`
  if (d.status === 'fail') return `最近检测失败 · ${when}`
  return `未检测 · ${when}`
}

/** 筛选方式选项：`like` 只能配文本，其余按"精确/区间"区分（与后端 `FILTER_KINDS` 同口径） */
function filterOptions(kind: DynamicKind) {
  const isRange = kind === 'int' || kind === 'decimal' || kind === 'date' || kind === 'datetime'
  return [
    { value: 'none', label: '不筛选', disabled: false },
    { value: 'exact', label: isRange ? '区间' : '精确', disabled: false },
    { value: 'like', label: '模糊', disabled: kind !== 'str' },
  ]
}

/** 按试跑样例值猜类型（只做默认值，管理员随时能改） */
function guessKind(values: unknown[]): DynamicKind {
  const v = values.find((x) => x !== null && x !== undefined && x !== '')
  if (v === undefined) return 'str'
  if (typeof v === 'boolean') return 'bool'
  if (typeof v === 'number') return Number.isInteger(v) ? 'int' : 'decimal'
  if (typeof v === 'string') {
    if (/^\d{4}-\d{2}-\d{2}$/.test(v)) return 'date'
    if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(v)) return 'datetime'
    if (/^-?\d+$/.test(v)) return 'int'
    if (/^-?\d+\.\d+$/.test(v)) return 'decimal'
  }
  return 'str'
}

/* ====================================================================== 加载 */
async function reload(selectId?: number | null) {
  if (!(await guardLeave())) return
  loading.value = true
  loadError.value = ''
  try {
    const [res, ds] = await Promise.all([
      fetchDynamicSettings(),
      safeGet<any>('/datasources', undefined, []),
    ])
    groups.value = res.groups || []
    hosts.value = res.hosts || []
    dsRows.value = Array.isArray(ds) ? ds : (ds as any)?.items || []

    const all = groups.value.flatMap((g) => g.items)
    const wanted = selectId === undefined ? (form.value?.id ?? null) : selectId
    const hit = wanted ? all.find((d) => d.id === wanted) : null
    if (hit) await selectDef(hit, true)
    else if (all.length) await selectDef(all[0], true)
    else {
      form.value = null
      verifiedKey.value = null
      verifyResult.value = null
      lastVerified.value = null
      originHost.value = null
    }
  } catch (e) {
    loadError.value = errorMessage(e)
  } finally {
    loading.value = false
    loadedOnce.value = true
  }
}

function applyDef(d: DynamicDef) {
  form.value = {
    id: d.id,
    code: d.code,
    name: d.name,
    host_ledger_code: d.host_ledger_code,
    ds_id: d.ds_id,
    sql_text: d.sql_text,
    description: d.description || '',
    default_sort: d.default_sort || '',
    max_rows: d.max_rows || 5000,
    enabled: d.enabled !== false,
    sort: d.sort || 0,
    columns: (d.columns || []).map((c) => colRow(c)),
    last_verified_ok: d.last_verified_ok ?? null,
  }
  originHost.value = d.host_ledger_code
  verifyResult.value = null
  lastVerified.value = d.last_verified_at
    ? { at: d.last_verified_at, ok: !!d.last_verified_ok, msg: d.last_verified_msg || '' }
    : null
  // 服务端记着"这条 SQL 上次跑通了"→ 直接认账，不必每次编辑名字都重跑
  verifiedKey.value = d.last_verified_ok ? `${d.ds_id}::${d.sql_text}` : null
}

async function selectDef(d: DynamicDef, force = false) {
  if (!force && !(await guardLeave())) return
  // 列表里的 items 已含列定义，直接用；但详情接口会带上更完整的元信息，编辑态取详情更稳
  try {
    const detail = await fetchDynamicSetting(d.id)
    applyDef(detail)
  } catch {
    applyDef(d)
  }
}

/** 新建态有未保存内容时，切换/刷新要先确认（避免手写的 SQL 被静默丢掉） */
let guardBypass = false

async function guardLeave(): Promise<boolean> {
  const f = form.value
  if (guardBypass || !f || f.id) return true
  if (!f.sql_text.trim() && !f.name.trim()) return true
  try {
    await ElMessageBox.confirm('正在新建的台账还没保存，继续操作会丢弃已填内容。', '放弃新建？', {
      type: 'warning',
      confirmButtonText: '丢弃并继续',
      cancelButtonText: '留在当前页',
    })
    return true
  } catch {
    return false
  }
}

function startCreate() {
  void (async () => {
    if (!(await guardLeave())) return
    const firstHost = hostOptions.value[0]?.code || ''
    const maxSort = groups.value
      .find((g) => g.host_ledger_code === firstHost)
      ?.items.reduce((m, it) => Math.max(m, it.sort || 0), 0) || 0
    form.value = {
      id: null,
      code: 'dl_',
      name: '',
      host_ledger_code: firstHost,
      ds_id: dsOptions.value[0]?.id ?? null,
      sql_text: '',
      description: '',
      default_sort: '',
      max_rows: 5000,
      enabled: true,
      sort: maxSort + 10,
      columns: [],
      last_verified_ok: null,
    }
    originHost.value = null
    verifiedKey.value = null
    verifyResult.value = null
    lastVerified.value = null
  })()
}

/* ====================================================================== 试跑 */
async function verify() {
  const f = form.value
  if (!f || !f.ds_id || !f.sql_text.trim()) {
    ElMessage.warning('先选数据源并填写查询语句')
    return
  }
  verifying.value = true
  try {
    const res = await verifyDynamicSql({
      ds_id: Number(f.ds_id),
      sql_text: f.sql_text,
      limit: 20,
      // 新建时还没有 id，**不要传 0**（schema 是 ge=1）
      ...(f.id ? { def_id: f.id } : {}),
    })
    verifyResult.value = res
    const key = `${f.ds_id}::${f.sql_text}`
    if (res.ok) {
      verifiedKey.value = key
      lastVerified.value = { at: new Date().toISOString(), ok: true, msg: res.message }
      ElMessage.success(`试跑通过：${res.columns.length} 列 / ${res.elapsed_ms} ms`)
    } else {
      verifiedKey.value = null
      lastVerified.value = { at: new Date().toISOString(), ok: false, msg: res.message }
      ElMessage.error(res.message || '试跑失败')
    }
    f.last_verified_ok = res.ok
    // 左侧角标同步（后端已回写 last_verified_*，本地改一份省一次整表刷新）
    const hit = groups.value.flatMap((g) => g.items).find((d) => d.id === f.id)
    if (hit) {
      hit.last_verified_ok = res.ok
      hit.last_verified_at = lastVerified.value.at
      hit.last_verified_msg = res.message
    }
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    verifying.value = false
  }
}

/* ====================================================================== 字段映射 */
/** 用试跑结果重建映射：**保留**同名列的既有设置，按 SQL 列序排列，已消失的列丢弃（会提示条数） */
function generateColumns() {
  const f = form.value
  const res = verifyResult.value
  if (!f || !res?.ok) return
  const old = new Map(f.columns.filter((c) => c.alias).map((c) => [c.alias, c]))
  const kept = new Set<string>()
  const next: ColRow[] = res.columns.map((alias) => {
    const hit = old.get(alias)
    if (hit) {
      kept.add(alias)
      return { ...hit, _key: nextKey() }
    }
    const values = res.sample.map((r) => r[alias])
    return colRow({ alias, label: alias, kind: guessKind(values) })
  })
  const dropped = f.columns.filter((c) => c.alias && !res.columns.includes(c.alias)).length
  f.columns = next
  prunedDefaultSort()
  ElMessage.success(
    dropped
      ? `已按试跑结果生成 ${next.length} 列（丢弃 ${dropped} 个结果里不存在的列）`
      : `已按试跑结果生成 ${next.length} 列`,
  )
}

function addCol() {
  const f = form.value
  if (!f) return
  f.columns.push(colRow({ alias: '', label: '', kind: 'str' }))
}

function removeCol(index: number) {
  const f = form.value
  if (!f) return
  f.columns.splice(index, 1)
  prunedDefaultSort()
}

function moveCol(index: number, delta: number) {
  const f = form.value
  if (!f) return
  const to = index + delta
  if (to < 0 || to >= f.columns.length) return
  const rows = f.columns
  ;[rows[index], rows[to]] = [rows[to], rows[index]]
}

/** 别名变了：若中文标题还是旧别名的拷贝（说明没手填过），跟着更新 */
function onAliasChange(row: ColRow) {
  if (!row.label || row.label === row._prevAlias || row.label === row.alias) row.label = row.alias
  row._prevAlias = row.alias
  prunedDefaultSort()
}

/** 类型变了：`like` 只能配文本，其余按需回落 `none`（后端会 422 `FILTER_KIND`） */
function onKindChange(row: ColRow) {
  if (row.filter_mode === 'like' && row.kind !== 'str') row.filter_mode = 'none'
}

/** 不可见列不能配筛选（后端 `HIDDEN_FILTER`）；这里不静默改，直接提示用户 */
function onVisibleChange(row: ColRow) {
  if (!row.visible && row.filter_mode !== 'none') {
    row.filter_mode = 'none'
    ElMessage.info('列隐藏后不能同时配置筛选，已改为「不筛选」')
  }
}

function onSortableChange(row: ColRow) {
  prunedDefaultSort()
}

/** 默认排序必须指向可排序的列；映射/排序开关一变就校正（后端 `DEFAULT_SORT` 会 422） */
function prunedDefaultSort() {
  const f = form.value
  if (!f || !f.default_sort) return
  const alias = f.default_sort.replace(/^-/, '')
  const hit = f.columns.find((c) => c.alias === alias)
  if (!hit || !hit.sortable) f.default_sort = ''
}

/* ====================================================================== 保存 / 删除 */
/**
 * 提交体字段（**必须**与后端 `DynamicDefUpdateIn` 完全一致；`extra="forbid"`，多一个就 422）。
 *
 * ⚠️ `tests/test_dynamic_ledger_settings_view.py` 会解析本函数 `return { ... }` 块的键：
 * 保持"每行一个 `字段: 值,`"的写法，不要改成展开运算符或计算属性名。
 * （历史坑：`def_payload` 的返回体直接回灌 PUT → 带 `id`/`code` → 422，界面看着像"保存失败"却没提示原因。）
 */
function buildPayload(): DynamicPayload {
  const f = form.value as FormState
  return {
    name: f.name.trim(),
    host_ledger_code: f.host_ledger_code,
    ds_id: Number(f.ds_id),
    sql_text: f.sql_text,
    description: f.description.trim() || null,
    default_sort: f.default_sort || null,
    max_rows: f.max_rows,
    enabled: f.enabled,
    sort: f.sort,
    columns: f.columns.map((c, i) => colPayload(c, i)),
  }
}

function colPayload(c: ColRow, index: number): DynamicColIn {
  return {
    alias: c.alias.trim(),
    label: c.label.trim() || c.alias.trim(),
    kind: c.kind,
    visible: c.visible,
    exportable: c.exportable,
    sortable: c.sortable,
    // 不可见列一律不带筛选（前端已提示过，这里兜底保证不会撞 `HIDDEN_FILTER`）
    filter_mode: c.visible ? c.filter_mode : 'none',
    sort: index,
    hint: (c.hint || '').trim(),
  }
}

async function save() {
  const f = form.value
  if (!f || !canSave.value) return
  if (!f.columns.every((c) => c.alias.trim() && c.label.trim())) {
    ElMessage.warning('字段映射里有未填的列名或中文标题')
    return
  }
  // 改挂宿主 = 改可见性（D3）：这里必须让管理员确认一次
  if (f.id && originHost.value && originHost.value !== f.host_ledger_code) {
    const to = hostOptions.value.find((h) => h.code === f.host_ledger_code)
    try {
      await ElMessageBox.confirm(
        `这个 Tab 会从原台账页面移到「${to?.title || f.host_ledger_code}」。` +
          '改挂后只有新页面权限的人能看到它，原页面的读者将看不到。',
        '确认改挂台账页面？',
        { type: 'warning', confirmButtonText: '确认改挂', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
  }
  saving.value = true
  // 保存成功后要重新拉列表并选中自己：此刻还是"新建态"，不能让 guardLeave 再弹一次
  guardBypass = true
  try {
    const payload = buildPayload()
    if (f.id) {
      await updateDynamicSetting(f.id, payload)
      ElMessage.success('已保存')
      await reload(f.id)
    } else {
      const created = await createDynamicSetting({ ...payload, code: f.code.trim() })
      ElMessage.success('已创建')
      await reload(created.id)
    }
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    guardBypass = false
    saving.value = false
  }
}

function askDelete() {
  deleteDlg.value = true
}

async function doDelete() {
  const f = form.value
  if (!f?.id) return
  deleting.value = true
  try {
    await deleteDynamicSetting(f.id)
    ElMessage.success('已删除')
    deleteDlg.value = false
    form.value = null
    verifiedKey.value = null
    await reload(null)
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    deleting.value = false
  }
}

onMounted(() => {
  void reload()
  // 首次进来不预选"新建"：先看列表（没有配置时才由 reload 落到空态）
})
</script>

<style scoped>
.mode-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.editor { min-width: 0; }
.nav-group {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 12px 4px;
  font-size: 12px;
  color: var(--dsj-text-3);
  font-weight: 600;
}
.nav-empty { padding: 12px; font-size: 12px; line-height: 1.8; }
.dot-bad { background: var(--dsj-danger); }
.opt-code { margin-left: 8px; }
.ds-state { margin-left: 10px; font-size: 12px; color: var(--dsj-text-3); }
.ds-state.ds-ok { color: var(--dsj-success); }
.ds-state.ds-fail { color: var(--dsj-danger); }
.indent-128 { margin-left: 128px; }
.sql-input :deep(.el-textarea__inner) {
  font-family: var(--dsj-font-mono);
  font-size: 12.5px;
  line-height: 1.65;
}
.sql-meta {
  display: flex;
  align-items: flex-start;
  gap: 16px;
  margin-top: 6px;
}
.sql-meta > span:first-child { flex: 1; }
.verify-box { margin-top: 12px; }
.verify-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}
.verify-cols { display: flex; flex-wrap: wrap; gap: 6px; }
.form-footer {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  background: var(--dsj-surface);
  border-radius: var(--dsj-radius);
  box-shadow: var(--dsj-shadow);
  margin-top: 16px;
}
.footer-tip { flex: 1; }
</style>
