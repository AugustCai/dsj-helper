<template>
  <PageContainer title="专项管理" sub="按专项组织成员与文档；专项只能归档、不能删除">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <!-- 新建绑 `project:create`（操作码，**不是动作 key `proj.create`**）：
           没被管理员授权的角色看不到按钮是**正确行为**，不做兜底放开。
           写错成动作 key 会让 v-has-perm 永远查不到（授权里存的是操作码）→ 配了权限也不显示按钮。 -->
      <el-button v-has-perm="'project:create'" type="primary" :icon="Plus" @click="openCreate">新建专项</el-button>
    </template>

    <!-- 筛选条 -->
    <div class="toolbar">
      <el-radio-group v-model="scope" @change="reload">
        <el-radio-button value="mine">我参与的</el-radio-button>
        <el-radio-button value="owner">我负责的</el-radio-button>
        <el-radio-button value="all">全部</el-radio-button>
      </el-radio-group>

      <el-select v-model="query.status" placeholder="状态（默认不含已归档）" clearable style="width: 170px" @change="reload">
        <el-option v-for="s in PROJECT_STATUS" :key="s.value" :label="s.label" :value="s.value">
          <div class="opt-row">
            <span>{{ s.label }}</span>
            <span class="opt-help">{{ s.help }}</span>
          </div>
        </el-option>
      </el-select>

      <el-select v-model="query.duration_type" placeholder="期限" clearable style="width: 140px" @change="reload">
        <el-option v-for="d in DURATION_TYPE" :key="d.value" :label="d.label" :value="d.value">
          <div class="opt-row">
            <span>{{ d.label }}</span>
            <span class="opt-help">{{ d.help }}</span>
          </div>
        </el-option>
      </el-select>

      <el-input
        v-model="query.keyword"
        placeholder="专项名称 / 编码 / 说明"
        clearable
        :prefix-icon="Search"
        style="width: 240px"
        @keyup.enter="reload"
        @clear="reload"
      />
      <el-button :icon="Search" @click="reload">查询</el-button>

      <div class="spacer" />
      <el-radio-group v-model="view" size="small">
        <el-radio-button value="card">卡片</el-radio-button>
        <el-radio-button value="table">表格</el-radio-button>
      </el-radio-group>
      <span class="text-3">共 {{ total }} 个专项</span>
    </div>

    <!-- 加载失败：区分"加载失败"与"没有数据"（静默兜底会把故障伪装成空态） -->
    <el-alert
      v-if="loadError"
      type="error"
      :closable="false"
      show-icon
      class="mb-12"
      :title="`专项列表加载失败：${loadError}`"
    >
      <template #default>
        <el-button size="small" @click="load">重试</el-button>
      </template>
    </el-alert>

    <!-- ============================================================ 卡片视图（默认） -->
    <template v-if="view === 'card'">
      <div v-if="loading && !rows.length" class="grid grid-3">
        <div v-for="i in 6" :key="i" class="card skeleton-card"><el-skeleton :rows="4" animated /></div>
      </div>

      <div v-else-if="!rows.length && !loadError" class="card">
        <EmptyState :description="emptyText">
          <el-button v-has-perm="'project:create'" type="primary" @click="openCreate">新建专项</el-button>
        </EmptyState>
      </div>

      <div v-else class="grid grid-3 pj-grid">
        <div
          v-for="p in rows"
          :key="p.id"
          class="card pj-card"
          :class="{ archived: isArchived(p) }"
          role="button"
          tabindex="0"
          @click="openDetail(p)"
          @keyup.enter="openDetail(p)"
        >
          <!-- 头部：名称 + 状态 -->
          <div class="pj-head">
            <div class="pj-title">
              <span class="flag">◈</span>
              <span class="name ellipsis" :title="p.name">{{ p.name }}</span>
            </div>
            <el-tooltip v-if="PROJECT_STATUS_HELP[p.effective_status]" v-bind="TOOLTIP_DENSE" :content="PROJECT_STATUS_HELP[p.effective_status]" placement="top">
              <el-tag size="small" :type="statusType(p)" effect="plain">{{ statusLabel(p) }}</el-tag>
            </el-tooltip>
            <el-tag v-else size="small" :type="statusType(p)" effect="plain">{{ statusLabel(p) }}</el-tag>
          </div>

          <!-- 编码 + 说明 -->
          <div class="pj-sub">
            <span class="mono text-3 ellipsis">{{ p.code || '—' }}</span>
            <el-tooltip v-if="p.description" :content="p.description" placement="top" v-bind="TOOLTIP_DENSE">
              <span class="text-3 ellipsis desc">{{ p.description }}</span>
            </el-tooltip>
          </div>

          <!-- 期限徽标 -->
          <div class="pj-line">
            <span
              class="due-badge"
              :class="dueTone(p)"
              :title="dueHelp(p)"
            >{{ dueText(p) }}</span>
            <span v-if="!isOngoing(p) && p.start_at" class="text-3 text-12">起 {{ fmtDate(p.start_at) }}</span>
          </div>

          <!-- 当前期进度 -->
          <div class="pj-section">
            <template v-if="p.active_phase">
              <div class="pj-sec-head">
                <span class="text-2">当前期：{{ p.active_phase.name || `第 ${p.active_phase.phase_no} 期` }}</span>
                <span class="num text-2">
                  {{ p.active_phase.task_done }}/{{ p.active_phase.task_total }}
                  · {{ Math.round(p.active_phase.progress || 0) }}%
                </span>
              </div>
              <el-progress
                :percentage="clampPct(p.active_phase.progress)"
                :stroke-width="6"
                :color="phaseColor"
                :show-text="false"
              />
            </template>
            <div v-else class="pj-sec-head">
              <span class="text-3">当前期：—</span>
              <el-tooltip v-bind="TOOLTIP_DELAY" content="一期一组任务，全部闭环即达成" placement="top">
                <span class="text-3 text-12">什么是期</span>
              </el-tooltip>
            </div>
          </div>

          <!-- 存储占用 -->
          <div class="pj-section">
            <div class="pj-sec-head">
              <span class="text-2">存储占用</span>
              <span class="num text-2">
                <template v-if="hasStorage(p)">{{ sizeText(p.storage_bytes) }}<span class="text-3"> / {{ storageCapText }}</span></template>
                <template v-else><span class="text-3">暂未统计</span></template>
              </span>
            </div>
            <el-tooltip v-if="hasStorage(p)" v-bind="TOOLTIP_DENSE" :content="`已用 ${sizeText(p.storage_bytes)} / 上限 ${storageCapText}`" placement="top">
              <el-progress
                :percentage="storagePct(p)"
                :stroke-width="6"
                :color="storageColor"
                :show-text="false"
                :status="storagePct(p) >= 100 ? 'exception' : undefined"
              />
            </el-tooltip>
            <div v-else class="storage-track" />
          </div>

          <!-- 底部：成员头像堆叠 + 计数 + 操作 -->
          <div class="pj-foot" @click.stop>
            <div class="pj-counts">
              <el-tooltip v-bind="TOOLTIP_DENSE" :content="`成员 ${p.member_count ?? 0} 人${p.pending_member_count ? `，另 ${p.pending_member_count} 人待确认` : ''}`" placement="top">
                <el-avatar-group>
                  <UserAvatar v-for="m in memberHeads(p)" :key="m.key" :name="m.name" :size="22" />
                  <el-avatar v-if="moreMembers(p)" :size="22" class="more">+{{ (p.member_count || 0) - memberHeads(p).length }}</el-avatar>
                  <el-avatar v-if="!memberHeads(p).length && !moreMembers(p)" :size="22" class="more">—</el-avatar>
                </el-avatar-group>
              </el-tooltip>
              <!-- 纯计数徽标：图标 + 数字已自解释，原来各挂一个 tooltip（文案就是「文档数」等重复信息），直接删 -->
              <span class="num text-3" title="已加入成员数">{{ p.member_count ?? 0 }} 人</span>
              <span class="num text-3" title="文档数">📄 {{ p.doc_count ?? '—' }}</span>
              <span class="num text-3" title="未闭环任务数">⏱ {{ p.task_open_count ?? '—' }}</span>
            </div>
            <div class="pj-ops">
              <el-link type="primary" :underline="false" @click="openDetail(p)">详情</el-link>
              <el-dropdown trigger="click" @command="(c: string) => onCommand(c, p)">
                <el-link :underline="false">更多</el-link>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="edit" :disabled="!canEdit(p)">编辑</el-dropdown-item>
                    <el-dropdown-item v-if="canRenew(p)" command="renew">续期</el-dropdown-item>
                    <el-dropdown-item v-if="canArchive(p)" command="archive" divided>归档</el-dropdown-item>
                    <el-dropdown-item v-if="canRestore(p)" command="restore">恢复为进行中</el-dropdown-item>
                    <el-dropdown-item command="board">查看专项看板</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- ============================================================ 表格视图 -->
    <div v-else class="card no-pad">
      <el-table :data="rows" size="default" row-key="id" v-loading="loading" @row-click="openDetail">
        <el-table-column label="专项" min-width="240">
          <template #default="{ row }">
            <div class="pj-cell">
              <div class="pj-name">
                <span class="flag">◈</span>
                <span class="ellipsis">{{ row.name }}</span>
              </div>
              <div class="pj-desc text-3 ellipsis">{{ row.description || row.code || '—' }}</div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="编码" width="150">
          <template #default="{ row }"><span class="mono text-3">{{ row.code || '-' }}</span></template>
        </el-table-column>
        <el-table-column label="状态" width="96">
          <template #default="{ row }">
            <el-tooltip v-if="PROJECT_STATUS_HELP[row.effective_status]" v-bind="TOOLTIP_DENSE" :content="PROJECT_STATUS_HELP[row.effective_status]" placement="top">
              <el-tag size="small" :type="statusType(row)" effect="plain">{{ statusLabel(row) }}</el-tag>
            </el-tooltip>
            <el-tag v-else size="small" :type="statusType(row)" effect="plain">{{ statusLabel(row) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="期限" width="180">
          <template #default="{ row }">
            <span class="due-badge" :class="dueTone(row)" :title="dueHelp(row)">{{ dueText(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="当前期" min-width="170">
          <template #default="{ row }">
            <template v-if="row.active_phase">
              <el-tooltip
                v-bind="TOOLTIP_DENSE"
                :content="`${row.active_phase.name || `第 ${row.active_phase.phase_no} 期`}：${row.active_phase.task_done}/${row.active_phase.task_total} 个任务闭环`"
                placement="top"
              >
                <el-progress
                  :percentage="clampPct(row.active_phase.progress)"
                  :stroke-width="6"
                  :color="phaseColor"
                  :format="() => `${Math.round(row.active_phase?.progress || 0)}%`"
                />
              </el-tooltip>
            </template>
            <span v-else class="text-3">—</span>
          </template>
        </el-table-column>
        <el-table-column label="存储占用" width="150">
          <template #default="{ row }">
            <template v-if="hasStorage(row)">
              <el-tooltip v-bind="TOOLTIP_DENSE" :content="`已用 ${sizeText(row.storage_bytes)} / 上限 ${storageCapText}`" placement="top">
                <el-progress
                  :percentage="storagePct(row)"
                  :stroke-width="6"
                  :color="storageColor"
                  :format="() => sizeText(row.storage_bytes)"
                />
              </el-tooltip>
            </template>
            <span v-else class="text-3">暂未统计</span>
          </template>
        </el-table-column>
        <el-table-column label="负责人" width="120">
          <template #default="{ row }">
            <span class="who"><UserAvatar :name="row.owner_name" :size="20" /><span class="ellipsis">{{ row.owner_name || '—' }}</span></span>
          </template>
        </el-table-column>
        <el-table-column label="成员" width="90" align="center">
          <template #default="{ row }">
            <span class="num">{{ row.member_count ?? 0 }}</span>
            <el-tooltip v-if="row.pending_member_count" v-bind="TOOLTIP_DENSE" :content="`${row.pending_member_count} 人待确认加入`" placement="top">
              <el-tag size="small" type="warning" effect="plain" class="ml-4">+{{ row.pending_member_count }}</el-tag>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="文档" width="80" align="right">
          <template #default="{ row }"><span class="num">{{ row.doc_count ?? '—' }}</span></template>
        </el-table-column>
        <el-table-column label="操作" width="140" fixed="right">
          <template #default="{ row }">
            <div class="row-ops" @click.stop>
              <el-link type="primary" :underline="false" @click="openDetail(row)">详情</el-link>
              <el-dropdown trigger="click" @command="(c: string) => onCommand(c, row)">
                <el-link :underline="false">更多</el-link>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="edit" :disabled="!canEdit(row)">编辑</el-dropdown-item>
                    <el-dropdown-item v-if="canRenew(row)" command="renew">续期</el-dropdown-item>
                    <el-dropdown-item v-if="canArchive(row)" command="archive" divided>归档</el-dropdown-item>
                    <el-dropdown-item v-if="canRestore(row)" command="restore">恢复为进行中</el-dropdown-item>
                    <el-dropdown-item command="board">查看专项看板</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState :description="emptyText">
            <el-button v-has-perm="'project:create'" type="primary" @click="openCreate">新建专项</el-button>
          </EmptyState>
        </template>
      </el-table>
      <div class="pager">
        <el-pagination
          v-model:current-page="query.page"
          v-model:page-size="query.page_size"
          :total="total"
          :page-sizes="[20, 50]"
          layout="total, sizes, prev, pager, next"
          background
          @current-change="load"
          @size-change="reload"
        />
      </div>
    </div>

    <!-- ============================================================ 新建 / 编辑 -->
    <el-drawer v-model="drawer" :title="editingId ? '编辑专项' : '新建专项'" size="600px">
      <el-form ref="formRef" :model="form" :rules="formRules" label-width="92px" v-loading="formLoading">
        <el-divider content-position="left">基本信息</el-divider>
        <el-form-item label="专项名称" prop="name">
          <el-input v-model="form.name" maxlength="128" show-word-limit placeholder="如：双十一大促数据保障专项" />
        </el-form-item>
        <el-form-item label="专项编码" prop="code">
          <el-input v-model="form.code" :disabled="!!editingId" placeholder="留空自动生成，如 special-2026-1111" />
        </el-form-item>
        <el-form-item label="负责人" prop="owner_id">
          <el-select v-model="form.owner_id" filterable clearable placeholder="默认当前用户" style="width: 100%">
            <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="form.description" type="textarea" :rows="2" maxlength="512" show-word-limit placeholder="专项目标与范围" />
        </el-form-item>

        <el-divider content-position="left">期限</el-divider>
        <el-form-item label="期限类型">
          <el-radio-group v-model="form.duration_type" @change="onDurationChange">
            <el-radio-button v-for="d in DURATION_TYPE" :key="d.value" :value="d.value">{{ d.label }}</el-radio-button>
          </el-radio-group>
          <div class="term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>{{ DURATION_TYPE_HELP[form.duration_type] }}</span>
          </div>
        </el-form-item>
        <el-form-item label="开始日期">
          <el-date-picker v-model="form.start_at" type="date" value-format="YYYY-MM-DD" placeholder="开始" style="width: 100%" />
        </el-form-item>
        <el-form-item v-if="form.duration_type === 'fixed'" label="结束日期" prop="end_at">
          <el-date-picker v-model="form.end_at" type="date" value-format="YYYY-MM-DD" placeholder="结束（必填）" style="width: 100%" />
        </el-form-item>

        <el-divider content-position="left">协作策略</el-divider>
        <el-form-item label="组长策略">
          <el-radio-group v-model="form.leader_policy">
            <el-radio value="supervise">只读监督</el-radio>
            <el-radio value="assist">可协同上传</el-radio>
          </el-radio-group>
          <div class="term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>组长（负责本组组员）能否在此专项上传/编辑文档；两种策略下组长都可查看与下载</span>
          </div>
        </el-form-item>
        <el-form-item label="成员可拉人">
          <el-switch v-model="form.member_invite" />
          <span class="form-hint" style="margin-left: 8px">开启后普通成员可邀请他人，被邀请人需负责人确认后才进入文档库</span>
        </el-form-item>

        <template v-if="!editingId">
          <el-divider content-position="left">初始成员（可选）</el-divider>
          <el-form-item label="成员">
            <el-select v-model="form.member_ids" multiple filterable placeholder="选择成员（你将成为负责人）" style="width: 100%">
              <el-option v-for="u in users" :key="u.id" :label="u.display_name" :value="u.id" />
            </el-select>
          </el-form-item>
        </template>
      </el-form>

      <template #footer>
        <el-button @click="drawer = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-drawer>
  </PageContainer>
</template>

<script setup lang="ts">
import { InfoFilled, Plus, Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'

import { errorMessage } from '@/api/http'
import {
  archiveProject,
  createProject,
  listProjects,
  renewProject,
  restoreProject,
  updateProject,
  type Project,
  type ProjectCreatePayload,
  type ProjectUpdatePayload,
} from '@/api/project'
import { fetchUserOptions, type UserOption } from '@/api/users'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useDocKindStore } from '@/stores/docKind'
import {
  DURATION_TYPE,
  DURATION_TYPE_HELP,
  PROJECT_STATUS,
  PROJECT_STATUS_HELP,
  labelOf,
  typeOf,
} from '@/utils/constants'
import { fmtDate } from '@/utils/format'
import { fmtBytes } from '@/views/project/components/docMeta'
import { TOOLTIP_DELAY, TOOLTIP_DENSE } from '@/utils/tooltip'

/**
 * 专项列表（docs/20 §10.5 改造要点）
 *
 * - **卡片 / 表格双视图**，默认卡片（"像网盘"的观感）；
 * - 期限徽标：长期 / 至 YYYY-MM-DD（剩 N 天）/ 已到期 / 已归档；
 * - 筛选：我参与的 / 我负责的 / 全部、状态（含已到期）、长期 / 有期限；
 * - 成员头像堆叠、存储占用进度、当前期进度；
 * - **新建按钮绑操作码 `project:create`**（不再用动作 key `proj.create`，也不再是 `project:write`）：
 *   `v-has-perm` 必须写**数据库里真实存在的权限码**，动作 key 在 `permissions` 里永远查不到；
 * - **没有删除入口**——专项只能归档；
 * - 点卡片 / 行 → 跳 `/project/:id`。
 *
 * 能力判定口径：行内「编辑 / 续期 / 归档 / 恢复」看后端返回的 `my_capabilities`
 *（已归档/已到期的专项后端已把写能力剔除，前端不再自己判状态）。
 */

/**
 * 模板里 `el-table` 插槽的 `row` 是宽泛的 `DefaultRow`，用 `Project` 做形参会 TS2345。
 * 所以展示类 helper 统一收 `ProjectRow`（= `Project` 加上"字段可能缺失"的宽松视图），
 * **只有需要调接口的地方**再用 {@link asProject} 收窄成 `Project`。
 */
type ProjectRow = Partial<Project> & { effective_status?: string }

function asProject(p: ProjectRow): Project {
  return p as unknown as Project
}

const router = useRouter()
const docKind = useDocKindStore()

const loading = ref(false)
const loadError = ref('')
const rows = ref<Project[]>([])
const total = ref(0)
const users = ref<UserOption[]>([])

/** 顶部范围切换（我参与的 / 我负责的 / 全部） */
const scope = ref<'mine' | 'owner' | 'all'>('mine')
/** 视图：默认卡片 */
const view = ref<'card' | 'table'>('card')

const query = reactive<{ page: number; page_size: number; status?: string; duration_type?: string; keyword: string }>({
  page: 1,
  page_size: 20,
  status: undefined,
  duration_type: undefined,
  keyword: '',
})

/* ------------------------------------------------------------- 列表 */
async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const res = await listProjects({
      page: query.page,
      page_size: query.page_size,
      status: query.status || undefined,
      duration_type: query.duration_type || undefined,
      keyword: query.keyword.trim() || undefined,
      ...(scope.value === 'mine' ? { mine: true } : {}),
      ...(scope.value === 'owner' ? { role: 'owner' as const } : {}),
    })
    rows.value = res.items || []
    total.value = res.total ?? rows.value.length
  } catch (e) {
    rows.value = []
    total.value = 0
    loadError.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}

function reload() {
  query.page = 1
  return load()
}

const emptyText = computed(() => {
  if (query.keyword || query.status || query.duration_type) return '没有符合条件的专项'
  return scope.value === 'mine' ? '还没有你参与的专项' : scope.value === 'owner' ? '还没有你负责的专项' : '还没有专项'
})

/* ------------------------------------------------------------- 展示：状态 / 期限 */
const statusOf = (p: ProjectRow) => p.effective_status || p.status
const isArchived = (p: ProjectRow) => statusOf(p) === 'archived'
const isOngoing = (p: ProjectRow) => (p.duration_type || 'ongoing') === 'ongoing'

function statusLabel(p: ProjectRow) {
  return labelOf(PROJECT_STATUS, statusOf(p))
}
function statusType(p: ProjectRow) {
  return typeOf(PROJECT_STATUS, statusOf(p))
}

/**
 * 期限徽标文案（docs/20 §10.5）：
 * 长期 / 至 YYYY-MM-DD（剩 N 天）/ 已到期 / 已归档。
 * **已归档优先**（归档后到期与否都不重要，显示"已归档"才是用户最需要的信息）。
 */
function dueText(p: ProjectRow) {
  if (isArchived(p)) return '已归档'
  if (isOngoing(p) || !p.end_at) return '长期'
  const left = p.days_left
  if (statusOf(p) === 'expired') return '已到期'
  if (left == null) return `至 ${fmtDate(p.end_at)}`
  if (left < 0) return '已到期'
  if (left === 0) return `至 ${fmtDate(p.end_at)}（今天到期）`
  return `至 ${fmtDate(p.end_at)}（剩 ${left} 天）`
}

/** 徽标配色：已归档灰 / 已到期橙 / 7 天内到期橙 / 长期灰 / 其它中性 */
function dueTone(p: ProjectRow) {
  if (isArchived(p)) return 'tone-muted'
  if (statusOf(p) === 'expired') return 'tone-danger'
  if (isOngoing(p) || !p.end_at) return 'tone-muted'
  const left = p.days_left
  if (left != null && left >= 0 && left <= 7) return 'tone-warn'
  return 'tone-normal'
}

function dueHelp(p: ProjectRow) {
  if (isArchived(p)) {
    const note = p.archive_note ? `；归档原因：${p.archive_note}` : ''
    return `已归档，只读；可恢复为进行中，专项不支持删除${note}`
  }
  if (isOngoing(p) || !p.end_at) return '长期专项：不设结束日期，长期有效'
  if (statusOf(p) === 'expired') return `已超过结束日期 ${fmtDate(p.end_at)}，只读；可续期或归档`
  const left = p.days_left
  return `结束日期 ${fmtDate(p.end_at)}${left != null && left >= 0 ? `，还剩 ${left} 天` : ''}；到期后转为只读`
}

/* ------------------------------------------------------------- 展示：进度 / 存储 */
const clampPct = (v?: number | null) => Math.max(0, Math.min(100, Math.round(v || 0)))

/** 期进度配色（docs/20 §10.4）：<30% 灰、30~80% 主蓝、≥80% 绿 */
function phaseColor(pct: number) {
  const v = clampPct(pct)
  if (v >= 80) return '#16a34a'
  if (v >= 30) return '#2F6BFF'
  return '#9ca3af'
}

/** 后端暂未提供 `storage_bytes`（文档模块就绪后才算），此时**显示"暂未统计"而不是 0** */
function hasStorage(p: ProjectRow) {
  return p.storage_bytes != null
}

/** 单专项存储上限（MB，`system_config` 可调；前端不写死，取 doc-kinds 的 `upload_limit_mb` × 20 作展示上限） */
const storageCapMb = computed(() => (docKind.limits.upload_limit_mb || 200) * 20)
const storageCapText = computed(() => fmtBytes(storageCapMb.value * 1024 * 1024))

function storagePct(p: ProjectRow) {
  const bytes = Number(p.storage_bytes || 0)
  const cap = storageCapMb.value * 1024 * 1024
  return Math.max(0, Math.min(100, Math.round((bytes / cap) * 100)))
}

function storageColor(pct: number) {
  const v = clampPct(pct)
  if (v >= 90) return '#dc2626'
  if (v >= 70) return '#f59e0b'
  return '#2F6BFF'
}

function sizeText(bytes?: number | null) {
  return bytes == null ? '—' : fmtBytes(bytes)
}

/* ------------------------------------------------------------- 展示：成员头像堆叠 */
interface Head {
  key: string
  name: string
}

/**
 * 成员头像：详情已带 `members[]` 时取真实成员名，否则只能显示负责人 + 数量。
 * 列表接口通常不带成员明细，此处按"有则显示、无则退化"处理（不臆造名字）。
 */
function memberHeads(p: ProjectRow): Head[] {
  const list = (p.members || []).filter((m) => m.status === 'active').slice(0, 5)
  if (list.length) {
    return list.map((m) => ({
      key: `u-${m.user_id}`,
      name: m.display_name || m.username || `用户${m.user_id}`,
    }))
  }
  return p.owner_name ? [{ key: `o-${p.id}`, name: `${p.owner_name}（负责人）` }] : []
}

function moreMembers(p: ProjectRow) {
  return (p.member_count || 0) > memberHeads(p).length
}

/* ------------------------------------------------------------- 能力（按钮显隐） */
function can(p: ProjectRow, cap: string) {
  const caps = p.my_capabilities || p.capabilities || []
  return caps.includes(cap) || caps.includes('*')
}
/** 编辑：名称/说明改写走 `proj.write`（负责人/专项管理员/管理员；组长默认只有只读监督） */
const canEdit = (p: ProjectRow) => can(p, 'settings')
const canArchive = (p: ProjectRow) => can(p, 'archive') && !isArchived(p)
/** 恢复：已归档才需要 */
const canRestore = (p: ProjectRow) => can(p, 'archive') && isArchived(p)
/** 续期：settings 能力 + 有期限 */
const canRenew = (p: ProjectRow) => can(p, 'settings') && !isOngoing(p)

/* ------------------------------------------------------------- 打开详情 */
function openDetail(p: ProjectRow) {
  router.push({ name: 'project-detail', params: { id: p.id as number } })
}

/* ------------------------------------------------------------- 新建 / 编辑 */
const drawer = ref(false)
const formRef = ref()
const formLoading = ref(false)
const saving = ref(false)
const editingId = ref<number | null>(null)

const form = reactive({
  name: '',
  code: '',
  owner_id: undefined as number | undefined,
  description: '',
  duration_type: 'ongoing' as 'ongoing' | 'fixed',
  start_at: null as string | null,
  end_at: null as string | null,
  leader_policy: 'supervise' as 'supervise' | 'assist',
  member_invite: true,
  member_ids: [] as number[],
})

const formRules = {
  name: [{ required: true, message: '请输入专项名称', trigger: 'blur' }],
  code: [{ pattern: /^[a-zA-Z0-9_-]{2,32}$/, message: '2~32 位字母/数字/下划线/横线（留空自动生成）', trigger: 'blur' }],
  end_at: [{ required: true, message: '有期限专项必须选择结束日期', trigger: 'change' }],
}

function resetForm() {
  form.name = ''
  form.code = ''
  form.owner_id = undefined
  form.description = ''
  form.duration_type = 'ongoing'
  form.start_at = null
  form.end_at = null
  form.leader_policy = 'supervise'
  form.member_invite = true
  form.member_ids = []
}

function onDurationChange() {
  // 长期专项不能填结束日期（后端会 422 DURATION_MISMATCH），切换时清空，避免"看着设了但没生效"
  if (form.duration_type === 'ongoing') form.end_at = null
  formRef.value?.clearValidate?.('end_at')
}

function openCreate() {
  editingId.value = null
  resetForm()
  drawer.value = true
  formRef.value?.clearValidate?.()
}

function openEdit(p: ProjectRow) {
  const row = asProject(p)
  editingId.value = row.id
  resetForm()
  Object.assign(form, {
    name: row.name,
    code: row.code || '',
    owner_id: row.owner_id || undefined,
    description: row.description || '',
    duration_type: (row.duration_type as 'ongoing' | 'fixed') || 'ongoing',
    start_at: row.start_at ? String(row.start_at).slice(0, 10) : null,
    end_at: row.end_at ? String(row.end_at).slice(0, 10) : null,
    leader_policy: (row.leader_policy as 'supervise' | 'assist') || 'supervise',
    member_invite: row.member_invite !== false,
  })
  drawer.value = true
  formRef.value?.clearValidate?.()
}

async function save() {
  const ok = await formRef.value?.validate().catch(() => false)
  if (!ok) return
  if (form.duration_type === 'fixed' && !form.end_at) {
    ElMessage.warning('有期限专项必须选择结束日期')
    return
  }
  saving.value = true
  try {
    if (editingId.value) {
      // 只提交要改的字段：后端 ProjectUpdateIn 是 extra=forbid，整行提交会 422
      const payload: ProjectUpdatePayload = {
        name: form.name,
        description: form.description || '',
        start_at: form.start_at,
        duration_type: form.duration_type,
        leader_policy: form.leader_policy,
        member_invite: form.member_invite,
      }
      // `end_at`：有期限传日期；改回长期时传 null 清空（undefined = 不改，两者语义不同）
      payload.end_at = form.duration_type === 'fixed' ? form.end_at : null
      const origOwner = rows.value.find((r) => r.id === editingId.value)?.owner_id
      if (form.owner_id && form.owner_id !== origOwner) {
        payload.owner_id = form.owner_id
      }
      await updateProject(editingId.value, payload)
      ElMessage.success('专项已更新')
    } else {
      const payload: ProjectCreatePayload = {
        name: form.name,
        code: form.code.trim() || null,
        description: form.description || '',
        owner_id: form.owner_id || null,
        start_at: form.start_at,
        duration_type: form.duration_type,
        end_at: form.duration_type === 'fixed' ? form.end_at : null,
        leader_policy: form.leader_policy,
        member_invite: form.member_invite,
        member_ids: form.member_ids,
      }
      await createProject(payload)
      ElMessage.success('专项已创建')
    }
    drawer.value = false
    await load()
  } catch {
    /* 拦截器已 toast（403 表示管理员尚未授予 project:create / project:write，属预期） */
  } finally {
    saving.value = false
  }
}

/* ------------------------------------------------------------- 行内操作 */
async function onCommand(cmd: string, p: ProjectRow) {
  if (cmd === 'board') {
    router.push({ path: '/board/projects', query: { project_id: p.id } })
    return
  }
  if (cmd === 'edit') {
    openEdit(p)
    return
  }
  if (cmd === 'renew') {
    await doRenew(p)
    return
  }
  if (cmd === 'archive') {
    await doArchive(p)
    return
  }
  if (cmd === 'restore') {
    await doRestore(p)
  }
}

/**
 * 归档：**必须先填原因**（`ElMessageBox.prompt`）。
 *
 * 组长归档后端要求 ≥5 字（组长不是负责人，归档是越界治理动作，必须留痕可追溯），
 * 这里统一按"必填 ≥5 字"校验——负责人多写几个字无副作用，组长则不会走到后端 422。
 */
async function doArchive(p: ProjectRow) {
  const row = asProject(p)
  const res = await ElMessageBox.prompt(`归档「${row.name}」：将转为只读，可随时恢复。请填写归档原因（≥5 字）`, '归档专项', {
    confirmButtonText: '确认归档',
    cancelButtonText: '取消',
    inputType: 'textarea',
    inputPlaceholder: '如：专项目标已完成，资料转入归档留存',
    inputValidator: (v: string) => (v && v.trim().length >= 5 ? true : '请填写至少 5 个字的归档原因'),
    type: 'warning',
  }).catch(() => null)
  if (!res) return
  try {
    await archiveProject(row.id, String(res.value || '').trim())
    ElMessage.success('已归档（只读，可恢复）')
    await load()
  } catch {
    /* 拦截器已 toast */
  }
}

async function doRestore(p: ProjectRow) {
  const row = asProject(p)
  const ok = await ElMessageBox.confirm(`恢复「${row.name}」为进行中？恢复后成员可继续上传文档、新增任务。`, '恢复专项', {
    type: 'info',
    confirmButtonText: '确认恢复',
    cancelButtonText: '取消',
  }).catch(() => null)
  if (!ok) return
  try {
    await restoreProject(row.id)
    ElMessage.success('已恢复为进行中')
    await load()
  } catch {
    /* 拦截器已 toast */
  }
}

async function doRenew(p: ProjectRow) {
  const row = asProject(p)
  const res = await ElMessageBox.prompt(
    `「${row.name}」当前结束日期 ${fmtDate(row.end_at)}。请输入新的结束日期（YYYY-MM-DD，须晚于今天）`,
    '续期',
    {
      confirmButtonText: '确认续期',
      cancelButtonText: '取消',
      inputValue: row.end_at ? String(row.end_at).slice(0, 10) : '',
      inputValidator: (v: string) => {
        if (!/^\d{4}-\d{2}-\d{2}$/.test((v || '').trim())) return '请输入 YYYY-MM-DD 格式的日期'
        const today = new Date()
        const todayStr = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
        return (v || '').trim() > todayStr ? true : '新结束日期必须晚于今天'
      },
      type: 'info',
    },
  ).catch(() => null)
  if (!res) return
  try {
    await renewProject(row.id, String(res.value || '').trim())
    ElMessage.success('已续期')
    await load()
  } catch {
    /* 拦截器已 toast */
  }
}

/* ------------------------------------------------------------- 初始化 */
onMounted(async () => {
  // 文件类型字典：存储占用上限展示要用（失败也继续，页面自己降级）
  docKind.ensureLoaded().catch(() => undefined)
  fetchUserOptions()
    .then((list) => (users.value = list))
    .catch(() => (users.value = []))
  await load()
})
</script>

<style scoped lang="scss">
.pager { display: flex; justify-content: flex-end; padding: 12px; }

/* ---------- 卡片视图 ---------- */
.pj-grid { align-items: stretch; }
.pj-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  cursor: pointer;
  transition: box-shadow 0.15s, transform 0.15s;
  height: 100%;
  &:hover { box-shadow: var(--dsj-shadow-hover); transform: translateY(-1px); }
  &:focus-visible { outline: 2px solid var(--dsj-primary); outline-offset: 2px; }
  &.archived { opacity: 0.72; }
}
.pj-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0; }
.pj-title { display: flex; align-items: center; gap: 6px; min-width: 0; }
.pj-title .name { font-size: 14px; font-weight: 600; }
.flag { color: var(--dsj-primary); font-size: 12px; flex-shrink: 0; }
.pj-sub { display: flex; align-items: center; gap: 8px; min-width: 0; font-size: 12px; }
.pj-sub .desc { flex: 1; min-width: 0; max-width: none; }
.pj-line { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pj-section { display: flex; flex-direction: column; gap: 4px; }
.pj-sec-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 12px; min-height: 18px; }
.storage-track { height: 6px; border-radius: 3px; background: var(--dsj-border-soft, #eef1f5); }
.pj-foot {
  margin-top: auto;
  padding-top: 10px;
  border-top: 1px solid var(--dsj-border-soft, #eef1f5);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.pj-counts { display: flex; align-items: center; gap: 8px; min-width: 0; font-size: 12px; flex-wrap: wrap; }
.pj-ops { display: flex; align-items: center; gap: 10px; flex-shrink: 0; }
.more { background: #eef1f5 !important; color: var(--dsj-text-3); font-size: 11px !important; }
:deep(.el-avatar-group) { display: inline-flex; }

/* ---------- 期限徽标 ---------- */
.due-badge {
  display: inline-flex;
  align-items: center;
  padding: 0 8px;
  height: 20px;
  border-radius: 10px;
  font-size: 12px;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
  border: 1px solid transparent;
  &.tone-normal { background: #eef4ff; color: #2f6bff; }
  &.tone-warn { background: #fff7e6; color: #b45309; border-color: #fde2b3; }
  &.tone-danger { background: #fef2f2; color: #b91c1c; border-color: #fecaca; }
  &.tone-muted { background: #f4f5f7; color: var(--dsj-text-3); }
}

/* ---------- 表格视图 ---------- */
.pj-cell { display: flex; flex-direction: column; min-width: 0; line-height: 1.35; }
.pj-name { display: flex; align-items: center; gap: 6px; font-weight: 500; min-width: 0; }
.pj-desc { font-size: 12px; margin-top: 2px; }
.who { display: inline-flex; align-items: center; gap: 6px; min-width: 0; }
.row-ops { display: flex; gap: 10px; align-items: center; }
.ml-4 { margin-left: 4px; }
</style>
