<template>
  <PageContainer title="任务列表" :sub="subTitle">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <!-- 三方任务系统（docs/34）：仅当「开启三方」总开关打开（tmsMeta.enabled）且有 task:tms_sync 权限时渲染 -->
      <el-button v-if="tmsMeta.enabled && auth.has('task:tms_sync')" :icon="Connection" :loading="tmsSyncing" @click="openTmsSync">
        同步三方任务
      </el-button>
      <el-button :icon="Picture" v-has-perm="'task:create'" @click="imageVisible = true">从图片创建</el-button>
      <el-button type="primary" :icon="Plus" v-has-perm="'task:create'" @click="openCreate">新建任务</el-button>
    </template>

    <div class="toolbar">
      <!-- 范围切换（docs/19 v1.3）：默认「与我有关」，组长/管理员可切「全部」 -->
      <el-select v-model="scopeMode" style="width: 150px" @change="onScopeChange">
        <el-option label="与我有关" value="mine" />
        <el-option v-if="canSeeAll" label="全部任务" value="all" />
      </el-select>
      <!-- docs/22 §5.2：任务类型不再单独筛（一级=分类的一级，见下方分类筛选）；保留「任务类型」快捷筛选 -->
      <el-select v-model="categoryTypeQuick" placeholder="任务类型" clearable style="width: 140px" @change="onTypeQuickChange">
        <el-option v-for="t in TASK_CATEGORY_TYPE_OPTIONS" :key="t.value" :label="t.label" :value="t.value">
          <div class="opt-row">
            <span>{{ t.label }}</span>
            <span class="opt-help">{{ t.help }}</span>
          </div>
        </el-option>
      </el-select>
      <el-select v-model="statusList" multiple collapse-tags clearable placeholder="状态（可多选）" style="width: 220px" @change="reload">
        <el-option v-for="s in TASK_STATUS" :key="s.value" :label="s.label" :value="s.value" />
      </el-select>
      <!-- 任务分类筛选（docs/22 §5.2 / §5.1）：两级下拉，选到一级即按 task_type 筛，选到二级按 category_id 筛 -->
      <el-cascader
        v-model="categoryFilter"
        :options="categoryCascaderOptions"
        :props="CASCADER_PROPS"
        clearable
        filterable
        placeholder="任务分类"
        style="width: 210px"
        popper-class="cat-cascader-popper"
        @change="onCategoryFilterChange"
      >
        <template #default="{ data }">
          <div class="cascader-opt">
            <span class="co-label">{{ data.label }}</span>
            <span v-if="data.description" class="co-help">{{ data.description }}</span>
          </div>
        </template>
      </el-cascader>

      <el-select v-model="query.priority" placeholder="优先级" clearable style="width: 150px" @change="reload">
        <el-option v-for="s in TASK_PRIORITY_OPTIONS" :key="s.value" :label="s.label" :value="s.value">
          <div class="opt-row">
            <span>{{ s.label }}</span>
            <span class="opt-help">{{ s.help }}</span>
          </div>
        </el-option>
      </el-select>
      <el-input
        v-model="query.keyword"
        placeholder="标题 / 单号 / 资源"
        clearable
        :prefix-icon="Search"
        style="width: 240px"
        @keyup.enter="reload"
        @clear="reload"
      />
      <el-select
        v-model="query.owner_id"
        placeholder="负责人"
        clearable
        filterable
        remote
        :remote-method="searchUsers"
        :loading="userLoading"
        style="width: 160px"
        @change="reload"
      >
        <el-option v-for="u in userOptions" :key="u.id" :label="u.display_name" :value="u.id" />
      </el-select>
      <el-input
        v-model="query.reporter_name"
        placeholder="反馈人"
        clearable
        style="width: 130px"
        @keyup.enter="reload"
        @clear="reload"
      />
      <el-select v-model="query.my_role" placeholder="我的角色" clearable style="width: 130px" @change="reload">
        <el-option label="我是接收人" value="receiver" />
        <el-option label="我是处理人" value="assignee" />
        <el-option label="我是创建人" value="creator" />
      </el-select>
      
      <el-switch
        v-if="scopeMode === 'all'"
        v-model="actionableOnly"
        active-text="只看待我处理"
        inline-prompt
        style="--el-switch-on-color: var(--dsj-primary)"
        @change="reload"
      />
      <!-- 排序（需求 1）：默认「优先级 → 截止日期」；置顶任务恒排最前 -->
      <div class="sort-box">
        <el-select v-model="sortField" style="width: 132px" @change="reload">
          <el-option v-for="s in SORT_OPTIONS" :key="s.value" :label="s.label" :value="s.value">
            <div class="opt-row">
              <span>{{ s.label }}</span>
              <span class="opt-help">{{ s.help }}</span>
            </div>
          </el-option>
        </el-select>
        <el-tooltip :content="sortDesc ? '当前：降序（点击切换为升序）' : '当前：升序（点击切换为降序）'" placement="top">
          <el-button :icon="sortDesc ? SortDown : SortUp" @click="toggleSortDir" />
        </el-tooltip>
      </div>
      <el-button :icon="Search" @click="reload">查询</el-button>
      <div class="spacer" />
      <!-- 低频列开关：默认只显示核心列（列表原来 13 列、总宽 2018px 超出可视区）。
           打开后追加「实施人 / 最近进展 / 协作者」，选择记到 localStorage。 -->
      <el-tooltip placement="top" content="显示/隐藏低频列（实施人、最近进展、协作者）" :show-after="300">
        <el-button size="small" text :icon="Grid" @click="toggleExtraCols">列设置</el-button>
      </el-tooltip>
      <el-radio-group v-model="viewMode" size="small" @change="onViewChange">
        <el-radio-button value="list"><el-icon style="margin-right: 4px"><List /></el-icon>列表</el-radio-button>
        <el-radio-button value="group"><el-icon style="margin-right: 4px"><User /></el-icon>按人分组</el-radio-button>
      </el-radio-group>
    </div>

    <!-- 批量操作栏（需求 2）：**常驻显示**，勾选后按钮按选中任务的状态启用/禁用 -->
    <!--
      ⚠️ 不要在勾选变化时把状态 tag 隐藏再显示（loading 分支会让它消失一帧再出现），
      用户看到的就是"一闪一闪"。这里只在**确实拿到新结果**后更新 tagText，
      加载期间保持上一次的值不变。
    -->
    <div class="batch-bar">
      <span class="batch-count">已选 <b>{{ selectedIds.length }}</b> 条</span>
      <el-tag v-if="selectedIds.length && batchTagText" size="small" effect="plain" :type="batchTagType" class="batch-tag">
        {{ batchTagText }}
      </el-tag>
      <el-tooltip v-for="b in BATCH_BUTTONS" :key="b.action" :content="batchHint(b.action)" placement="top" :disabled="canBatch(b.action)">
        <span class="batch-btn-wrap">
          <el-button
            size="small"
            :disabled="!canBatch(b.action)"
            :loading="batchBusy === b.action"
            @click="onBatchClick(b.action)"
          >{{ b.label }}</el-button>
        </span>
      </el-tooltip>
      <el-button size="small" text :disabled="!selectedIds.length" @click="clearSelection">清空选择</el-button>
      <el-tooltip :content="batchMessage" placement="top" :disabled="!batchMessageOverflow">
        <span class="batch-hint" :class="{ warn: batchMessageWarn }">{{ batchMessage }}</span>
      </el-tooltip>
    </div>

    <!--
      分类统计 KPI 条（docs/22 §4.5.2 / §5.1）：按一级分组展示各分类的「任务数 / 未闭环 / 超期」，点分类=直接筛选。
      对齐（AGENTS.md §4.0 F2）：12 个数字等高——外层 flex + `stretch`，卡片内部纵向 `space-between`、
      每行都设了最小行高，所以名称长短、有没有徽标都不会让同一排卡片高低不齐。
      ⚠️ 2026-12-09 用户要求**隐藏**（"没用"）：保留整段实现与 `/task-categories/stats` 接口，
      只把入口收进 `SHOW_CATEGORY_STATS_KPI` 开关。要恢复时把它改成 true 即可，**不要再重写一套**。
    -->
    <div v-if="SHOW_CATEGORY_STATS_KPI && statsReady && !firstLoading" class="cat-kpi card">
      <div class="cat-kpi-head">
        <span class="ck-title">
          按任务分类统计
          <el-tooltip placement="top" :content="`统计口径：当前筛选条件下各分类的任务数、未闭环数、超期数（由后端统一计算，与列表口径一致）`">
            <el-icon class="ck-info"><QuestionFilled /></el-icon>
          </el-tooltip>
        </span>
        <span class="ck-total text-3">共 {{ statsTotal }} 个任务 · 点分类卡片可直接筛选</span>
        <el-button v-if="query.category_id || categoryTypeFilter" size="small" text @click="clearCategoryFilter">清除分类筛选</el-button>
      </div>
      <div v-for="group in KPI_GROUPS" :key="group.value" class="cat-kpi-group">
        <div class="ckg-label">
          <el-tag size="small" :type="TASK_CATEGORY_TYPE_TAG[group.value]" effect="plain">{{ group.label }}</el-tag>
          <span class="text-3">{{ group.stats.length }} 个分类</span>
        </div>
        <div class="ckg-cards">
          <el-tooltip
            v-for="s in group.stats"
            :key="s.category_id"
            placement="top"
            :content="`${s.category_path}｜任务 ${s.total} · 未闭环 ${s.active} · 已关闭 ${s.closed} · 超期 ${s.overdue}`"
            :show-after="250"
          >
            <div
              class="ck-card"
              :class="{ active: query.category_id === s.category_id, disabled: !s.enabled }"
              @click="applyCategoryFilter(s)"
            >
              <div class="ck-name">
                {{ s.category_name || s.category_path }}
                <el-tag v-if="!s.enabled" size="small" type="info" effect="plain" class="ck-off">已停用</el-tag>
              </div>
              <div class="ck-nums">
                <span class="ck-row">
                  <span class="ck-k">任务</span>
                  <span class="ck-v num">{{ s.total }}</span>
                </span>
                <span class="ck-row">
                  <span class="ck-k">未闭环</span>
                  <span class="ck-v num text-primary">{{ s.active }}</span>
                </span>
                <span class="ck-row">
                  <span class="ck-k">超期</span>
                  <span class="ck-v num" :class="{ 'text-danger': s.overdue > 0 }">{{ s.overdue }}</span>
                </span>
              </div>
            </div>
          </el-tooltip>
        </div>
      </div>
    </div>

    <!-- 骨架屏 -->
    <div v-if="firstLoading" class="card"><el-skeleton :rows="10" animated /></div>

    <!-- 列表视图 -->
    <div v-else-if="viewMode === 'list'" class="card" style="padding: 0">
      <el-table
        ref="tableRef"
        :data="displayRows"
        size="default"
        :row-class-name="rowClass"
        @row-click="onRowClick"
        @selection-change="onSelectionChange"
      >
        <!-- 勾选列（需求 2）：用于批量处理 -->
        <el-table-column type="selection" width="44" :selectable="() => true" />
        <!-- 置顶列（需求 1）：列头图钉是说明，行内图钉是开关（点一下置顶，再点取消） -->
        <!-- tooltip 用 placement="right"：放 top 会盖住上面一行的内容，用户看不到"置顶"被挡住 -->
        <el-table-column width="44" align="center" class-name="pin-col">
          <template #header>
            <el-tooltip content="点击行内图钉置顶任务（只影响你自己的列表顺序）" placement="right" :show-after="350">
              <span class="pin-head-wrap"><PinIcon class="pin-head" /></span>
            </el-tooltip>
          </template>
          <template #default="{ row }">
            <el-tooltip
              :content="row.pinned ? '取消置顶' : '置顶'"
              placement="right"
              :show-after="350"
              :hide-after="0"
            >
              <span class="pin-btn-wrap" @click.stop="togglePin(row)">
                <PinIcon class="pin-btn" :class="{ on: row.pinned }" :filled="row.pinned" />
              </span>
            </el-tooltip>
          </template>
        </el-table-column>
        <!-- 单号 + 标题合并为一列（与「专项管理 → 专项任务」同款：标题在上、单号小字在下）。
             原来单号独占 160px，任务列表列太多、横向过宽；合并后省下一列宽度给标题。
             ⚠️ 单号不能丢：任务沟通/报障都认 `TSK-...` 单号，所以放在第二行而不是移除。 -->
        <el-table-column label="任务" min-width="280" show-overflow-tooltip>
          <template #default="{ row }">
            <div class="tk-cell">
              <span class="tk-title ellipsis">
                <el-icon v-if="row.ai_generated" class="ai-flag" title="AI 生成初稿"><MagicStick /></el-icon>
                <!-- 需求 4c：属于某专项的任务显示「【专项名】原任务标题」。**只在展示层加**，task.title 不变 -->
                <template v-if="row.project_id">
                  <span class="proj-prefix">【{{ projectNames.get(Number(row.project_id)) || '专项' }}】</span
                  >{{ row.title }}
                </template>
                <template v-else>{{ row.title }}</template>
              </span>
              <span class="tk-no mono">{{ row.task_no || `#${row.id}` }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="任务分类" width="150">
          <template #default="{ row }">
            <el-tooltip
              placement="top"
              :content="`${taskTypeHelp(row.task_type)}；该任务所属分类：${categoryPath(row) || '未设置'}`"
              :show-after="250"
            >
              <el-tag size="small" :type="TASK_CATEGORY_TYPE_TAG[row.task_type || 'ops']" effect="plain" class="cat-cell">
                {{ categoryPath(row) || '未设置分类' }}
              </el-tag>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }"><TaskStatusTag :value="row.status" /></template>
        </el-table-column>
        <!-- 总体进度（docs/19 v1.1）：后端算好，这里只渲染 -->
        <el-table-column label="进度" width="120">
          <template #default="{ row }">
            <div class="prog-cell" :title="progressTitle(row)">
              <el-progress
                :percentage="row.progress_info?.percent ?? 0"
                :stroke-width="6"
                :show-text="false"
                :status="row.status === 'closed' ? 'success' : undefined"
                class="prog-bar"
              />
              <span class="prog-num">{{ row.progress_info?.percent ?? 0 }}%</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="优先级" width="80" align="center">
          <template #default="{ row }"><SeverityTag :value="row.priority" kind="task" /></template>
        </el-table-column>
        <el-table-column label="反馈人" width="110" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.reporter?.name">
              {{ row.reporter.name }}
              <span v-if="row.reporter.org" class="text-3">· {{ row.reporter.org }}</span>
            </span>
            <span v-else class="text-3">—</span>
          </template>
        </el-table-column>
        <el-table-column label="接收/处理" width="120">
          <template #default="{ row }">
            <span class="who">
              <UserAvatar :name="row.received_by_name" :size="20" />
              <span class="ellipsis">{{ row.received_by_name || '待接收' }}</span>
            </span>
            <div v-if="row.assignee_name && row.assignee_name !== row.received_by_name" class="text-3 assignee">
              → {{ row.assignee_name }}
            </div>
          </template>
        </el-table-column>
        <!-- 实施人（v1.4）：由子任务实施人自动汇总 -->
        <el-table-column v-if="showExtraCols" label="实施人" width="110">
          <template #default="{ row }">
            <span v-if="row.assignee_name" class="who">
              <UserAvatar :name="row.assignee_name" :size="20" />
              <span class="ellipsis">{{ row.assignee_name }}</span>
            </span>
            <span v-else class="text-3">未派发</span>
          </template>
        </el-table-column>
        <!-- 最近进展（v1.4）：处理记录最后一条，悬停看详情 -->
        <!-- 低频列：默认收起（v1.16 列表过宽），需要时用列设置打开 -->
        <el-table-column v-if="showExtraCols" label="最近进展" min-width="180">
          <template #default="{ row }">
            <el-tooltip placement="top-start" :show-after="200" popper-class="progress-tip">
              <template #content>
                <div class="tip-wrap">
                  <div class="tip-head">
                    <span>{{ latestOf(row)?.actor_name || '-' }}</span>
                    <span class="text-3">{{ latestOf(row) ? fmtTime(latestOf(row)!.created_at) : '' }}</span>
                  </div>
                  <div class="tip-actions">
                    <el-tag size="small" effect="plain">{{ latestOf(row)?.action_label || '—' }}</el-tag>
                  </div>
                  <div class="tip-body">{{ latestOf(row)?.content || '（无说明）' }}</div>
                </div>
              </template>
              <div v-if="latestOf(row)" class="progress-cell">
                <span class="pg-actor">{{ latestOf(row)!.actor_name }}</span>
                <span class="pg-text">{{ latestOf(row)!.content || latestOf(row)!.action_label }}</span>
              </div>
              <span v-else class="text-3">—</span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column v-if="showExtraCols" label="协作者" width="110">
          <template #default="{ row }">
            <div v-if="row.members?.length" class="avatars">
              <UserAvatar v-for="m in row.members.slice(0, 3)" :key="m.id || m.user_id" :name="m.name || m.display_name" :size="20" />
              <span v-if="row.members.length > 3" class="text-3 more">+{{ row.members.length - 3 }}</span>
            </div>
            <span v-else class="text-3">—</span>
          </template>
        </el-table-column>
        <el-table-column label="截止日期" width="110">
          <template #default="{ row }">
            <span :class="{ 'text-danger': overdue(row) }">{{ fmtDate(row.due_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="更新时间" width="110">
          <template #default="{ row }"><RelativeTime :value="row.updated_at" /></template>
        </el-table-column>
        <!-- 操作列（docs/18 §14.2）：按当前状态动态显示主操作 -->
        <el-table-column label="操作" width="180" fixed="right">
          <template #default="{ row }">
            <div class="row-actions" @click.stop>
              <el-button
                v-if="primaryAction(row)"
                size="small"
                type="primary"
                :loading="acting === `${row.id}:${primaryAction(row)!.code}`"
                @click="runRowAction(row, primaryAction(row)!.code)"
              >
                {{ primaryAction(row)!.label }}
              </el-button>
              <!-- 有实施步骤时不显示「派发」，改为引导去步骤面板指派（需求 v2.4） -->
              <el-tooltip
                v-else-if="row.status === 'received' && hasSubtasks(row)"
                content="该任务已有实施步骤，请在任务详情的「实施步骤」里指派给具体的人"
                placement="top"
              >
                <el-button size="small" text type="primary" @click="goDetail(row)">去步骤里指派</el-button>
              </el-tooltip>
              <el-dropdown trigger="click" @command="(cmd: string) => onMoreCommand(row, cmd)">
                <el-button size="small" text>更多</el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="detail">查看详情</el-dropdown-item>
                    <el-dropdown-item command="copy">复制链接</el-dropdown-item>
                    <!-- 有子任务时不给整单派发入口（与主操作同口径） -->
                    <el-dropdown-item
                      v-if="row.status === 'received' && !hasSubtasks(row)"
                      command="assign"
                    >派发（改人）</el-dropdown-item>
                    <el-dropdown-item v-if="row.status === 'received' && hasSubtasks(row)" command="subtasks">
                      去实施步骤指派
                    </el-dropdown-item>
                    <el-dropdown-item v-if="row.status === 'processing'" command="progress">添加处理记录</el-dropdown-item>
                    <el-dropdown-item v-if="row.status === 'resolved'" command="reject">打回</el-dropdown-item>
                    <el-dropdown-item v-if="row.status === 'closed'" command="reopen">重新打开</el-dropdown-item>
                    <el-dropdown-item v-if="row.status === 'pending_receive'" command="cancel">撤销（误报）</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState description="还没有任务">
            <el-button v-has-perm="'task:create'" :icon="Picture" @click="imageVisible = true">从图片创建</el-button>
            <el-button type="primary" v-has-perm="'task:create'" @click="openCreate">新建任务</el-button>
          </EmptyState>
        </template>
      </el-table>
      <div class="pager">
        <el-pagination
          v-model:current-page="query.page"
          v-model:page-size="query.page_size"
          :total="total"
          :page-sizes="[20, 50, 100]"
          layout="total, sizes, prev, pager, next, jumper"
          background
          @current-change="load"
          @size-change="reload"
        />
      </div>
    </div>

    <!-- 按人分组视图（组长视角） -->
    <div v-else class="group-view">
      <div class="toolbar" style="margin-bottom: 12px">
        <el-radio-group v-model="groupFilter" size="small">
          <el-radio-button value="all">全部</el-radio-button>
          <el-radio-button value="active">只看有进行中</el-radio-button>
          <el-radio-button value="overdue">只看有超期</el-radio-button>
        </el-radio-group>
        <el-switch v-model="collapseAll" active-text="全部折叠" @change="onCollapseAll" />
        <div class="spacer" />
        <span class="text-3">共 {{ grouped.length }} 人 · {{ rows.length }} 个任务</span>
      </div>

      <EmptyState v-if="!grouped.length" description="暂无任务" />
      <div v-for="g in grouped" :key="g.key" class="card person-card">
        <div class="person-head" @click="toggleGroup(g.key)">
          <el-icon class="caret" :class="{ open: !g.collapsed }"><ArrowRight v-if="g.collapsed" /><ArrowDown v-else /></el-icon>
          <UserAvatar :name="g.name" :size="30" />
          <div class="pn">
            <div class="name">{{ g.name }}</div>
            <div class="text-3 sub">{{ g.org || `共 ${g.items.length} 个任务` }}</div>
          </div>
          <div class="pstats">
            <div class="ps"><span class="k">进行中</span><span class="v num text-primary">{{ g.active }}</span></div>
            <div class="ps"><span class="k">超期</span><span class="v num" :class="{ 'text-danger': g.overdue > 0 }">{{ g.overdue }}</span></div>
            <div class="ps"><span class="k">近期完成</span><span class="v num text-success">{{ g.done }}</span></div>
          </div>
          <div class="load">
            <el-tooltip :content="`负载：进行中 ${g.active} 个（≥5 视为偏高）`">
              <div class="load-bar"><div class="load-fill" :style="{ width: g.loadPct + '%', background: g.loadColor }" /></div>
            </el-tooltip>
          </div>
        </div>

        <el-collapse-transition>
          <div v-show="!g.collapsed" class="person-body">
            <el-table :data="g.items" size="small" @row-click="goDetail">
              <el-table-column label="单号" width="150">
                <template #default="{ row }"><span class="mono text-3">{{ row.task_no }}</span></template>
              </el-table-column>
              <el-table-column label="标题" min-width="240" show-overflow-tooltip>
                <template #default="{ row }">{{ row.title }}</template>
              </el-table-column>
              <el-table-column label="状态" width="100">
                <template #default="{ row }"><TaskStatusTag :value="row.status" /></template>
              </el-table-column>
              <el-table-column label="进度" width="120">
                <template #default="{ row }">
                  <div class="prog-cell" :title="progressTitle(row)">
                    <el-progress
                      :percentage="row.progress_info?.percent ?? 0"
                      :stroke-width="6"
                      :show-text="false"
                      :status="row.status === 'closed' ? 'success' : undefined"
                      class="prog-bar"
                    />
                    <span class="prog-num">{{ row.progress_info?.percent ?? 0 }}%</span>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="优先级" width="70" align="center">
                <template #default="{ row }"><SeverityTag :value="row.priority" kind="task" /></template>
              </el-table-column>
              <el-table-column label="截止日期" width="140">
                <template #default="{ row }">
                  <span :class="{ 'text-danger': overdue(row) }">
                    {{ fmtDate(row.due_at) }}
                    <span v-if="overdue(row)" class="text-3" style="font-size: 11px"> · {{ dueText(row.due_at) }}</span>
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="更新时间" width="120">
                <template #default="{ row }"><RelativeTime :value="row.updated_at" /></template>
              </el-table-column>
            </el-table>
          </div>
        </el-collapse-transition>
      </div>
    </div>

    <!-- 新建任务 -->
    <el-dialog
      v-model="createVisible"
      :title="createForm.task_type === 'project' ? '新建专项任务' : '新建运维任务'"
      width="680px"
      top="5vh"
      :close-on-click-modal="true"
      :before-close="createGuard.beforeClose"
      @closed="resetCreate"
    >
      <!--
        表单顺序（docs/22 §5.2）：**任务分类提到第一位**——用户只多做一个选择，却少写一大段文字。
        ① 任务分类（一级=任务类型，二级=具体分类；选中即把该分类的正文模板铺进问题描述）
        ② 标题（带 AI 起稿）→ ③ 优先级 → ④ 提出人/截止日期 → ⑤ 问题描述（+ 分类变量填空 + 附件）
        ⑥ 由我负责/指派处理人 → ⑦ 关联资源/协作者
        注意：**不再有「任务类型」单选**——选专项分类就是专项任务，task_type 由分类决定。
      -->
      <el-form ref="formRef" :model="createForm" :rules="rules" label-width="104px" label-position="right" @validate="onFormValidate">

        <!-- ① 任务分类（必填，两级级联） -->
        <el-form-item label="任务分类" prop="category_id">
          <el-cascader
            v-model="createForm.category_id"
            :options="categoryCascaderOptions"
            :props="CASCADER_PROPS"
            filterable
            clearable
            :loading="catLoading"
            placeholder="先选一级（运维任务 / 专项任务），再选具体分类"
            style="width: 100%"
            :popper-class="'cat-cascader-popper'"
            @change="onCreateCategoryChange"
          >
            <!-- 任务分类下拉**只显示分类名，不显示 description**（用户明确要求）。
                 分类名已足够识别；长句说明会把级联面板撑宽，解释统一放在下方 term-hint。 -->
            <template #default="{ data }">
              <div class="cascader-opt">
                <span class="co-label">{{ data.label }}</span>
              </div>
            </template>
          </el-cascader>
          <div class="form-hint term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>{{ createCategoryHelp }}</span>
          </div>
          <div v-if="!catLoading && !categoryOptions.length" class="form-hint">
            任务分类加载失败，请点右上角「刷新」或稍后重试（没有分类无法建单）
          </div>
        </el-form-item>

        <!--
          选「专项任务」分类：额外出现「所属专项 / 所属期」（沿用 docs/20 逻辑，必填不变）。
          口径见后端 `link_project_tasks`：**只有 task_type=ops 的任务能挂 `project_id`**
          （`project` 类型会 422 PROJECT_TASK_TYPE），所以这里提交的 `task_type` 仍是 `ops`——
          语义是"属于某个专项的运维任务"，各专项走同一套 7 态闭环。
          注意：与 docs/22 §5.2 的「分类一级」是两件事——**分类的 project 是「长文档协作」，
          这里的 project_id 是「挂在哪个专项下」**，两者可以同时存在（专项分类 + 归属专项）。
        -->
        <template v-if="createForm.task_type === 'project'">
          <el-form-item label="所属专项" prop="project_id">
            <el-select
              v-model="createForm.project_id"
              filterable
              clearable
              :loading="projLoading"
              :placeholder="projectOptions.length ? '选择这个任务属于哪个专项（必选）' : '暂无可用专项'"
              :disabled="!projectOptions.length"
              style="width: 100%"
              @change="onProjectPick"
            >
              <el-option v-for="p in projectOptions" :key="p.id" :label="p.name" :value="p.id">
                <div class="tpl-opt">
                  <span>{{ p.name }}</span>
                  <span class="text-3">{{ p.status === 'archived' ? '已归档' : p.status === 'expired' ? '已到期' : p.code }}</span>
                </div>
              </el-option>
            </el-select>
            <div class="form-hint term-hint">
              <el-icon><InfoFilled /></el-icon>
              <span v-if="projectOptions.length">
                专项任务 = 归属某个专项的工单，走与运维任务相同的闭环；标题在列表/详情里会显示为「【专项名】原标题」
              </span>
              <span v-else>
                还没有可用的专项：请先在「专项管理」里创建专项，再建专项任务（也可以改选运维任务分类先建单）
              </span>
            </div>
          </el-form-item>
          <el-form-item v-if="createForm.project_id" label="所属期">
            <el-select
              v-model="createForm.phase_id"
              clearable
              filterable
              :loading="phaseLoading"
              placeholder="可选：归到某一期（里程碑）"
              style="width: 100%"
            >
              <el-option v-for="ph in phaseOptions" :key="ph.id" :label="`第 ${ph.phase_no} 期 · ${ph.name}`" :value="ph.id" />
            </el-select>
            <div class="form-hint term-hint">只列「规划中 / 进行中」的期；不选则暂不归期，可在专项详情里再调整</div>
          </el-form-item>
        </template>

        <!-- ② 标题 + 优先级（先讲清楚"什么事、多急"） -->
        <el-form-item label="标题" prop="title">
          <el-input v-model="createForm.title" placeholder="一句话描述问题，如：【数据异常】dws_order_daily 日增量骤降" maxlength="255" show-word-limit />
        </el-form-item>
        <el-form-item label="优先级" prop="priority">
          <el-radio-group v-model="createForm.priority">
            <el-radio-button v-for="p in TASK_PRIORITY_OPTIONS" :key="p.value" :value="p.value">{{ p.label }}</el-radio-button>
          </el-radio-group>
          <div class="form-hint term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>{{ TASK_PRIORITY_HELP[createForm.priority] }}</span>
          </div>
        </el-form-item>

        <!-- ============ 运维任务：结构化表单 ============ -->
        <template v-if="createForm.task_type === 'ops'">
          <!-- ③ 谁报的问题 + 什么时候要 -->
          <el-form-item label="提出人" prop="reporter_name">
            <!-- 第 11 轮：「可以选可以填」——历史填过的反馈人做下拉候选，新名字直接手输 -->
            <ReporterPicker
              v-model="createForm.reporter_name"
              v-model:org="createForm.reporter_org"
              v-model:contact="createForm.reporter_contact"
              placeholder="选择此前填过的提出人，或直接输入姓名（如「张伟」）"
              :can-see-all="canSeeAllTasks"
              :invalid="!!reporterInvalid"
              @pick="onReporterPick"
            />
            <div class="form-hint term-hint">
              点右侧「历史」可选之前填过的提出人（自动带出所属/联系方式）；新名字直接输入即可，三方人员无需系统账号
            </div>
          </el-form-item>
          <el-form-item label="截止日期" prop="due_at">
            <el-date-picker
              v-model="createForm.due_at"
              type="date"
              format="YYYY-MM-DD"
              value-format="YYYY-MM-DD"
              :clearable="false"
              placeholder="选择截止日期"
              style="width: 100%"
            />
            <div class="form-hint term-hint">
              <el-icon><InfoFilled /></el-icon>
              <span>默认当日；当天 23:59 到期，超期会在列表标红</span>
            </div>
          </el-form-item>

          <!-- ④ 问题具体是什么 -->
          <el-form-item label="问题描述" prop="problem">
            <!--
              分类变量填空区（docs/22 §5.2 第 3 条）：分类模板里有 {{ 变量 }} 时，
              在 textarea **上方**渲染 ≤5 个填空控件；填完**实时替换进** textarea 对应位置，
              不覆盖用户在 textarea 里手写的其它内容（只动变量占位符）。
            -->
            <div v-if="createVars.length" class="var-fill">
              <div class="var-fill-title">
                该分类需要补充的信息（填完自动填进下方的「问题描述」）
                <el-tooltip placement="top" content="这些空位由所选分类的正文模板定义；只想手写也可以，不影响提交">
                  <el-icon><QuestionFilled /></el-icon>
                </el-tooltip>
              </div>
              <div class="var-fill-grid">
                <div v-for="v in createVars" :key="v.name" class="var-fill-item">
                  <span class="vf-label">{{ v.label || v.name }}<span v-if="v.required" class="req">*</span></span>
                  <el-date-picker
                    v-if="v.type === 'date'"
                    v-model="createVarValues[v.name]"
                    type="date"
                    format="YYYY-MM-DD"
                    value-format="YYYY-MM-DD"
                    size="small"
                    style="width: 100%"
                    :placeholder="v.placeholder || '选择日期'"
                    @change="applyVarValues"
                  />
                  <el-input
                    v-else-if="v.type === 'textarea'"
                    v-model="createVarValues[v.name]"
                    type="textarea"
                    :rows="2"
                    size="small"
                    :placeholder="v.placeholder || '填写后自动填入问题描述'"
                    @input="applyVarValues"
                  />
                  <el-input
                    v-else
                    v-model="createVarValues[v.name]"
                    size="small"
                    :placeholder="v.placeholder || '填写后自动填入问题描述'"
                    @input="applyVarValues"
                  />
                </div>
              </div>
            </div>

            <!-- AI 起稿入口（docs/22 §5.2 第 7 条）：不会写就先写一句话 -->
            <div class="ai-draft-row">
              <el-input
                v-model="aiBrief"
                size="small"
                placeholder="不会写？用一句话说明要办什么事，如：交易库某表今天没更新，需要排查上游任务"
                @keyup.enter="runCreateAiDraft"
              />
              <el-button size="small" type="primary" plain :icon="MagicStick" :loading="aiDrafting" @click="runCreateAiDraft">
                AI 帮我起稿
              </el-button>
            </div>

            <el-input
              v-model="createForm.problem"
              type="textarea"
              :rows="7"
              placeholder="纯文本描述问题现象，不需要写 Markdown；选中任务分类后这里会按模板自动铺好；截图可直接 Ctrl+V 粘贴"
              maxlength="5000"
              show-word-limit
              @paste="onProblemPaste"
            />
          </el-form-item>
          <!-- 问题描述附件（第 14 轮：统一走 `AttachmentUploader`，点选 + 拖拽 + 上限 10） -->
          <el-form-item label="问题描述附件">
            <AttachmentUploader
              ref="problemUploaderRef"
              v-model="createForm.file_ids"
              :files="problemAttachments"
              :limit="ATTACHMENT_LIMIT.task"
              variant="thumb"
              noun="问题描述附件"
              hint="截图、日志、导出的明细都可以附上；图片可在线查看，PDF 与文本也能直接预览，其它格式请下载后查看。截图也可以直接在「问题描述」里 Ctrl+V 粘贴"
              @update:files="(v) => (problemAttachments = v)"
            />
          </el-form-item>

        </template>

        <!--
          ============ 专项任务：Markdown 正文（§15） ============
          docs/22 §5.2：**删除「任务模板」下拉与 ai_generate**（模板已并入任务分类），
          专项任务只保留所属专项 / 所属期（在上方）+ 正文说明。
        -->
        <template v-else>
          <el-form-item label="截止日期" prop="due_at">
            <el-date-picker
              v-model="createForm.due_at"
              type="date"
              format="YYYY-MM-DD"
              value-format="YYYY-MM-DD"
              placeholder="选择截止日期（可选）"
              style="width: 100%"
            />
          </el-form-item>
          <el-form-item label="说明">
            <el-input v-model="createForm.description" type="textarea" :rows="3" placeholder="补充说明（可选）；创建后会进入 Markdown 正文编辑器" />
          </el-form-item>
        </template>

        <!-- ⑤ 我怎么跟进（两类任务共用：新建专项任务也要能选择自行处理 / 指派他人） -->
        <el-form-item label="由我负责处理">
          <el-switch v-model="createForm.receive_by_self" />
          <span class="text-3" style="margin-left: 8px">
            {{ createForm.receive_by_self ? '创建后我即接收人，可直接派发或处理' : '不勾选 → 落到「待接收」，等待他人认领' }}
          </span>
        </el-form-item>
        <el-form-item v-if="createForm.receive_by_self" label="指派处理人">
          <el-select v-model="createForm.assignee_id" clearable filterable placeholder="不填则稍后派发（填自己=立即开始处理）" style="width: 100%">
            <el-option v-for="u in userOptionsAll" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>

        <!-- 两类任务共用：关联与协作 -->
        <el-form-item label="关联资源">
          <el-select
            v-model="createForm.resource_id"
            clearable
            filterable
            remote
            :remote-method="searchResources"
            :loading="resLoading"
            placeholder="搜索表名（可选）"
            style="width: 100%"
          >
            <el-option v-for="r in resourceOptions" :key="r.id" :label="r.label" :value="r.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="协作者">
          <el-select v-model="createForm.collaborator_ids" multiple filterable placeholder="可选" style="width: 100%">
            <el-option v-for="u in userOptionsAll" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>
        <!-- 三方任务系统（docs/34）：总开关关闭（tmsMeta.enabled=false）或无 task:tms_sync 权限时整行不渲染 -->
        <el-form-item v-if="tmsMeta.enabled && auth.has('task:tms_sync')" label="同步三方任务系统">
          <el-checkbox v-model="createForm.sync_to_tms">同时同步到三方任务系统（TMS）</el-checkbox>
          <div class="term-hint">
            创建后把标题、分类、优先级、负责人、截止时间推送到 TMS；处理记录与进度会自动汇报到 TMS。TMS 不可用不影响建单。
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <!-- 取消也要过脏检查：直接 `createVisible = false` 会绕过 before-close 静默丢弃 -->
        <el-button @click="createGuard.requestClose()">取消</el-button>
        <el-button type="primary" :loading="creating" @click="doCreate">创建任务</el-button>
      </template>
    </el-dialog>

    <!-- 行内流转弹窗（§14.3）：提交完成 / 打回 / 补记 / 重开 / 撤销 -->
    <AddProgressDialog
      v-model="flowDialog.visible"
      :url="flowDialog.url"
      :title="flowDialog.title"
      :placeholder="flowDialog.placeholder"
      :field="flowDialog.field"
      :required="flowDialog.required"
      @done="onFlowDone"
    />

    <!-- 从图片识别创建任务 -->
    <ImageTaskDialog v-model="imageVisible" @created="load" />

    <!-- 同步三方任务（docs/34）：手动拉取 + 可选回推 -->
    <el-dialog v-model="tmsSyncVisible" title="同步三方任务（TMS）" width="480px">
      <el-alert type="info" :closable="false" show-icon class="tms-sync-tip"
        title="从三方任务系统拉取指定接收日期范围内的任务，合并到本系统（已关联的任务按冲突策略处理）"
      />
      <el-form label-width="110px" class="mt-12">
        <el-form-item label="同步方式">
          <el-radio-group v-model="tmsSyncMode">
            <el-radio value="pull">仅拉取三方任务</el-radio>
            <el-radio value="both">拉取并回推本地修改</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="接收日期从">
          <el-date-picker v-model="tmsSyncStart" type="date" value-format="YYYY-MM-DD" placeholder="默认按配置回溯窗口" clearable />
        </el-form-item>
        <el-form-item label="到">
          <el-date-picker v-model="tmsSyncEnd" type="date" value-format="YYYY-MM-DD" placeholder="默认今天" clearable />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="tmsSyncVisible = false">取消</el-button>
        <el-button type="primary" :loading="tmsSyncing" @click="doTmsSync">开始同步</el-button>
      </template>
    </el-dialog>

    <!-- 同步结果 -->
    <el-dialog v-model="tmsResultVisible" title="三方任务同步结果" width="520px">
      <template v-if="tmsResult">
        <el-alert v-if="!tmsResult.ok" type="error" :closable="false" show-icon :title="tmsResult.error || '同步失败'" />
        <div v-else class="tms-result-grid">
          <div><span>拉取</span><b>{{ tmsResult.total }}</b></div>
          <div><span>新增</span><b>{{ tmsResult.created }}</b></div>
          <div><span>更新</span><b>{{ tmsResult.updated }}</b></div>
          <div><span>未变化</span><b>{{ tmsResult.unchanged }}</b></div>
          <div><span>进度入库</span><b>{{ tmsResult.progress_imported }}</b></div>
          <div><span>冲突</span><b>{{ tmsResult.conflicts }}</b></div>
          <div><span>跳过</span><b>{{ tmsResult.skipped }}</b></div>
          <div><span>失败</span><b>{{ tmsResult.errors }}</b></div>
        </div>
        <div v-if="tmsResult.trace_id" class="term-hint">
          traceId：{{ tmsResult.trace_id }}
          <el-button v-if="canViewTmsApiLog" text size="small" type="primary" @click="goTmsApiLog(tmsResult.trace_id!)">查看接口日志</el-button>
        </div>
      </template>
      <template #footer>
        <el-button @click="tmsResultVisible = false">关闭</el-button>
        <el-button type="primary" @click="closeTmsResult">确定并刷新列表</el-button>
      </template>
    </el-dialog>

    <!-- 批量派发（需求 2）：整批派给同一个处理人 -->
    <el-dialog
      v-model="batchAssignVisible"
      title="批量派发"
      width="460px"
      :before-close="batchAssignGuard.beforeClose"
    >
      <el-alert type="info" :closable="false" show-icon class="mb-12"
        :title="`将对勾选的 ${selectedIds.length} 条任务指派同一处理人；状态不符的会被跳过并列出原因`" />
      <el-form label-width="76px">
        <el-form-item label="处理人" required>
          <el-select v-model="batchAssignee" filterable remote :remote-method="searchBatchUsers" :loading="userLoading"
            placeholder="选择处理人" style="width: 100%">
            <el-option v-for="u in batchUserOptions" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="batchAssignGuard.requestClose()">取消</el-button>
        <el-button type="primary" :loading="batchBusy === 'assign'" @click="confirmBatchAssign">确认派发</el-button>
      </template>
    </el-dialog>

    <!-- 批量打回（需求 2）：理由是必填，同一理由作用于整批 -->
    <el-dialog
      v-model="batchRejectVisible"
      title="批量打回"
      width="500px"
      :before-close="batchRejectGuard.beforeClose"
    >
      <el-alert type="warning" :closable="false" show-icon class="mb-12"
        :title="`将对勾选的 ${selectedIds.length} 条任务执行打回（退回处理人）；状态不是「待确认」的会被跳过`" />
      <el-form label-width="76px">
        <el-form-item label="打回理由" required>
          <el-input v-model="batchRejectReason" type="textarea" :rows="4" maxlength="2000" show-word-limit
            placeholder="填写打回原因：哪里不符合要求、需要怎么改（该理由会写入每条任务的处理记录）" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="batchRejectGuard.requestClose()">取消</el-button>
        <el-button type="primary" :loading="batchBusy === 'reject'" @click="confirmBatchReject">确认打回</el-button>
      </template>
    </el-dialog>
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowRight, Connection, Grid, InfoFilled, List, MagicStick, Picture, Plus, QuestionFilled, Refresh, Search, SortDown, SortUp, User } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { get, post } from '@/api/http'
import { getTmsTaskMeta, syncTmsTasks, type TmsPullStats, type TmsTaskMeta } from '@/api/tms'
import { listAllProjects, listPhases, projectNameMap, taskTitleWithProject, type Project, type ProjectPhase } from '@/api/project'
import {
  aiDraftTask,
  categoryPath,
  listTaskCategories,
  renderTaskCategory,
  taskCategoryStats,
  type TaskCategory,
  type TaskCategoryStat,
  type TaskCategoryType,
  type TaskCategoryVariable,
} from '@/api/taskCategory'
import { fetchUserOptions, type UserOption } from '@/api/users'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import PinIcon from '@/components/common/PinIcon.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import SeverityTag from '@/components/common/SeverityTag.vue'
import TaskStatusTag from '@/components/common/TaskStatusTag.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import AttachmentList, { type AttachmentFile } from '@/components/task/AttachmentList.vue'
import AttachmentUploader from '@/components/task/AttachmentUploader.vue'
import ReporterPicker from '@/components/task/ReporterPicker.vue'
import ImageTaskDialog from '@/views/task/ImageTaskDialog.vue'

import { useAuthStore } from '@/stores/auth'
import {
  ATTACHMENT_LIMIT,
  TASK_PRIORITY_HELP,
  TASK_PRIORITY_OPTIONS,
  TASK_ACTIVE_STATUSES,
  TASK_CATEGORY_TYPE_OPTIONS,
  TASK_CATEGORY_TYPE_TAG,
  TASK_STATUS,
} from '@/utils/constants'
import { dueText, fmtDate, fmtTime, isOverdue } from '@/utils/format'
import { DEFAULT_BRAND_NAME, fetchBrandName } from '@/utils/brand'
import { copyText } from '@/utils/clipboard'
import { extractClipboardImages } from '@/utils/pasteImage'
import { useUnsavedGuard } from '@/utils/unsavedGuard'

interface TaskRow {
  id: number
  task_no: string
  title: string
  status: string
  priority: string
  owner_id?: number
  owner_name?: string
  members?: { id?: number; user_id?: number; name?: string; display_name?: string }[]
  resource_id?: number
  resource_name?: string
  due_at?: string | null
  updated_at?: string
  ai_generated?: boolean
  task_type?: string
  reporter?: { name?: string; org?: string | null }
  received_by?: number | null
  received_by_name?: string | null
  assignee_id?: number | null
  assignee_name?: string | null
  rejected_count?: number
  /** 任务分类（docs/22 §4.4：列表 join 一次，**不再有旧的 `category` 字段**） */
  category_id?: number | null
  category_code?: string | null
  category_name?: string | null
  category_type?: string | null
  category_path?: string | null
  progress_info?: { percent: number; stage: string; subtask_total: number; subtask_done: number }
  last_progress?: { id: number; action: string; action_label: string; actor_name: string; content?: string | null; created_at: string } | null
}

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

// 范围：默认「与我有关」，可由组长/管理员切到「全部」。
// **管理员从菜单进入时默认「全部」**（管理员是系统维护者，需要一眼看全量）；
// 组长仍默认「与我有关」——组长日常主要是跟进自己组里的单，切「全部」容易找不到重点。
// 两类入口要区分清楚，不能一律按角色判断：
//   · `/task/list`（菜单、直接打开）        → 管理员默认 all
//   · `/task/mine` 重定向进来（工作台「我的待办」）→ 必须仍按 mine，否则点了"我的待办"却看到全部
//   · URL 显式带 scope                      → 以 URL 为准（刷新、分享链接保持一致）
//
// 可见性口径（docs/21 §5.5 D3）：**以后端 data_scope 为准**，与 `map_service.can_see_all_tasks()` 一致。
// ⚠️ 历史上这里是 `auth.has('task:edit')`，与后端 data_scope 口径不一致——
//    会出现"能编辑但 data_scope=SELF 的角色，列表能切全部、任务导图 403"。
//    「能编辑任务」≠「能看全部任务」，不要再改回去。
const canSeeAll = computed(() => auth.isAdmin || auth.dataScope !== 'SELF')

/* ------------------------------------------------ 提出人历史候选（第 11 轮） */
/**
 * 「看全员历史提出人」是否可用。
 *
 * 与后端 `can_see_all_tasks()`（docs/21 §5.5）同口径：管理员或 data_scope=TEAM/ALL。
 * **不能**用 `task:edit` 判断（能编辑任务 ≠ 能看全部任务，后台会 403）。
 */
const canSeeAllTasks = computed(() => auth.isAdmin || ['TEAM', 'ALL'].includes(auth.dataScope))
/** 提出人校验失败态：`<el-form-item>` 一直包着这个控件，错误文案仍由 `el-form` 渲染；
 *  这里只用来给输入框加红框（ReporterPicker 是普通组件，拿不到 Element 的 `is-error` 类）。 */
const reporterInvalid = ref(false)

/** 从历史里选了某个提出人：带走所属/联系方式/关联用户；输入框后续再手改则清空这些 */
function onReporterPick(it: { name: string; user_id?: number | null }) {
  createForm.reporter_user_id = it.user_id || undefined
  reporterInvalid.value = false
  // 提出人变了 → 模板里的 `{{reporter}}` 要跟着变（用户没动过正文时才重渲染，见 watch）
  void refreshTemplateIfUntouched()
}
function initialScope(): 'mine' | 'all' {
  if (!canSeeAll.value) return 'mine'
  const q = route.query.scope as string | undefined
  if (q === 'all' || q === 'mine') return q
  // 从「我的待办 / 我的」入口或工作台跳过来的，一律保持「与我有关」
  if (route.query.mine === '1' || route.query.mine === 'true') return 'mine'
  if ((route.query as any).from === 'mine') return 'mine'
  // 侧边栏「任务列表」等裸进入：管理员看全部
  return auth.isAdmin ? 'all' : 'mine'
}
const scopeMode = ref<'mine' | 'all'>(initialScope())
// 首次进入若是「因角色默认成 all」，把 scope 同步进 URL：刷新/复制链接都能保持一致
if (scopeMode.value === 'all' && (route.query.scope as any) !== 'all') {
  router.replace({ query: { ...route.query, scope: 'all' } })
}
const subTitle = computed(() =>
  scopeMode.value === 'all' ? '全部任务（组长/管理员视角，可按人分组）' : '与我有关的任务：我创建的 + 我接收的 + 我处理的 + 我参与的需求',
)
function onScopeChange() {
  router.replace({ query: { ...route.query, scope: scopeMode.value === 'all' ? 'all' : undefined } })
  reload()
}
const loading = ref(false)
const firstLoading = ref(true)
const rows = ref<TaskRow[]>([])
const total = ref(0)
const viewMode = ref<'list' | 'group'>('list')

/* ------------------------------------------------ 排序（需求 1） */
/** 排序字段（与后端 TASK_SORT_FIELDS 一致）；默认「优先级 → 截止日期」 */
const SORT_OPTIONS = [
  { value: 'priority,due_at', label: '优先级 → 截止日期', help: '默认：高优先级在前，同级按截止日期由近到远' },
  { value: 'due_at', label: '截止日期', help: '按截止日期由近到远；未设置截止的排最后' },
  { value: 'priority', label: '仅优先级', help: '只按高/中/低排，同级保持更新顺序' },
  { value: 'updated_at', label: '最近更新', help: '按最后更新时间' },
  { value: 'created_at', label: '创建时间', help: '按创建时间' },
]
const sortField = ref('priority,due_at')
const sortDesc = ref(false)

function toggleSortDir() {
  sortDesc.value = !sortDesc.value
  reload()
}

/** 组装 `?sort=`：降序时给每个字段加 `-` 前缀（多字段时以第一个为准更直观） */
function sortParam(): string {
  if (!sortDesc.value) return sortField.value
  return sortField.value
    .split(',')
    .map((f) => (f.startsWith('-') ? f.slice(1) : `-${f}`))
    .join(',')
}
/**
 * 默认显示**全部未闭环**状态（后端 `TASK_STATUS_ACTIVE`；docs/18 §4.1）。
 *
 * 历史默认只勾「待接收/已接收/已派发/处理中」，一旦用户点过状态下拉再清空、或从工作台带 `?status=` 进来，
 * 列表就可能只剩一个很窄的子集，看起来像"我的任务不显示列表"。默认口径要与工作台 KPI「我的待办任务」一致，
 * 需要"待我操作"的任务用下方「只看待我处理」开关过滤，而不是靠猜状态。
 */
// 默认展示「未闭环 + 待确认」（resolved 也算待办：等接收人确认/打回）
const statusList = ref<string[]>([...TASK_ACTIVE_STATUSES, 'resolved'])
/** 只看「待我处理」（与我的人有关且状态等我推进） */
const actionableOnly = ref(false)

/* ================================================================ 任务分类（docs/22 §5）
 * 分类是建单的**第一位**（选分类即决定任务类型），列表里也是筛选维度与展示列。
 * 一级（运维任务 / 专项任务）只做中文展示，代号 `ops/project` 不出现在界面上（F1）。
 */
const categoryOptions = ref<TaskCategory[]>([])
const catLoading = ref(false)

/** 两级分类下拉的选项（`value` 用 id；一级的 value 用 task_type 字符串，见 `onCategoryFilterChange`） */
const categoryCascaderOptions = computed(() => {
  return TASK_CATEGORY_TYPE_OPTIONS.map((t) => ({
    // 一级节点：value 留空，由 `CASCADER_PROPS` 的 `children` 展开
    value: t.value,
    label: t.label,
    description: t.help,
    children: categoryOptions.value
      .filter((c) => c.task_type === t.value)
      .map((c) => ({
        value: c.id,
        label: c.name,
        description: c.description || (c.enabled ? '' : '已停用'),
        disabled: !c.enabled,
        task_type: c.task_type,
        raw: c,
      })),
  }))
})

/** 允许只选到一级（= 按任务类型筛）；叶子允许选到停用分类（存量任务还要看/还要显示） */
const CASCADER_PROPS = {
  expandTrigger: 'hover',
  emitPath: true,
  checkStrictly: true,
} as const

/** 筛选用的 cascader 值：`[task_type]` 或 `[task_type, category_id]` */
const categoryFilter = ref<(string | number)[]>([])
/** 来自 URL 的纯类型筛选（`?category_type=ops`，工作台/看板链接会带） */
const categoryTypeFilter = ref<TaskCategoryType | null>(((route.query.category_type as any) || null) as TaskCategoryType | null)
/** 「任务类型」快捷筛选（只选到一级）：与 `categoryTypeFilter` 同一口径，双向同步 */
const categoryTypeQuick = computed<TaskCategoryType | null>({
  get: () => categoryTypeFilter.value,
  set: (v) => {
    categoryTypeFilter.value = v || null
  },
})

function onTypeQuickChange() {
  // 快捷筛选只选到一级：清掉二级分类，cascader 同步显示为一级
  query.category_id = undefined
  categoryFilter.value = categoryTypeFilter.value ? [categoryTypeFilter.value] : []
  syncCategoryQuery()
  reload()
}

async function loadCategories() {
  catLoading.value = true
  try {
    // 建单下拉 / 筛选都要能看到停用分类（存量任务显示「已停用」，但不允许新选）
    const list = await listTaskCategories({ include_disabled: true }).catch(() => [] as TaskCategory[])
    categoryOptions.value = Array.isArray(list) ? list : ((list as any)?.items || [])
  } finally {
    catLoading.value = false
  }
}

/** 分类名（列表行可能只有 id，兜底用本地分类表；后端已给 `category_name`） */
function categoryNameOf(row: any): string {
  if (row?.category_name) return row.category_name
  if (row?.category_id) return categoryOptions.value.find((c) => c.id === Number(row.category_id))?.name || ''
  return ''
}

/** 建单弹窗里当前选中分类的一句话说明（显示在下拉下方，F1：让用户一眼知道选的是哪一类工作） */
const createCategoryHelp = computed(() => {
  const id = pickCategoryId(createForm.category_id)
  const cat = id ? categoryOptions.value.find((c) => c.id === id) : null
  if (!cat) {
    const typeOpt = TASK_CATEGORY_TYPE_OPTIONS.find((t) => t.value === createForm.task_type)
    return typeOpt ? `${typeOpt.label}：${typeOpt.help}。选好具体分类后，问题描述会按该分类的模板自动铺好` : '请选择任务分类'
  }
  const typeOpt = TASK_CATEGORY_TYPE_OPTIONS.find((t) => t.value === cat.task_type)
  const base = cat.description || typeOpt?.help || ''
  if (!cat.enabled) return `${cat.name}（已停用：存量任务仍保留，但不建议新建）
${base}`
  return `${typeOpt?.label || ''} / ${cat.name}${base ? '：' + base : ''}`
})

/** cascader 的 value：可能是 `[一级, 二级]`、`[二级]`，也可能是直接的数字 id（选中 `checkStrictly` 时） */
function pickCategoryId(v: any): number | null {
  if (v == null || v === '') return null
  if (Array.isArray(v)) {
    const last = v[v.length - 1]
    // 只选到一级（值是 task_type 字符串）→ 还没有具体分类
    return typeof last === 'number' || /^\d+$/.test(String(last)) ? Number(last) : null
  }
  return typeof v === 'number' || /^\d+$/.test(String(v)) ? Number(v) : null
}

function findCategory(id: number | null): TaskCategory | null {
  return id ? categoryOptions.value.find((c) => c.id === Number(id)) || null : null
}

/* ------------------------------------------------ 分类统计 KPI 条（docs/22 §4.5.2） */
/**
 * 是否显示列表页顶部的「按任务分类统计」KPI 条。
 *
 * 2026-12-09 用户明确要求隐藏（"没用"）：**只关入口，不删实现**——
 * `/task-categories/stats` 接口、KPI_GROUPS、卡片样式全部保留，改回 `true` 即可恢复。
 * 原需求（docs/22 §4.5.2）本身是"要分类统计"，但真实使用中它占掉首屏一大块；
 * 分类分布仍可在数据看板里用 `task.category_stats` 组件查看。
 */
const SHOW_CATEGORY_STATS_KPI = false
// ⚠️ `ref` 与后面的 `KPI_GROUPS` / `applyCategoryFilter` 等即使开关关闭也必须保留：
//   模板里仍有 `v-if` 引用它们，删掉会让 vue-tsc / 运行时一起报错（恢复开关时还得再写一遍）。
/* eslint-disable @typescript-eslint/no-unused-vars */

const statsRows = ref<TaskCategoryStat[]>([])
const statsTotal = ref(0)
const statsReady = ref(false)

async function loadStats() {
  // 开关关闭时**不再请求** `/task-categories/stats`，避免每次筛选都白跑一次接口
  if (!SHOW_CATEGORY_STATS_KPI) return
  try {
    const res = await taskCategoryStats({
      status: statusList.value.length ? statusList.value.join(',') : null,
      category_id: query.category_id || null,
      keyword: query.keyword || null,
    }).catch(() => ({ items: [], total: 0 }))
    statsRows.value = (res?.items || []) as TaskCategoryStat[]
    statsTotal.value = Number(res?.total || 0)
    statsReady.value = true
  } catch {
    statsReady.value = false
  }
}

/** KPI 按一级分组（运维任务 / 专项任务）；没有统计的组不显示 */
const KPI_GROUPS = computed(() =>
  TASK_CATEGORY_TYPE_OPTIONS.map((t) => ({
    ...t,
    stats: statsRows.value.filter((s) => s.task_type === t.value),
  })).filter((g) => g.stats.length > 0),
)

/** 点 KPI 卡片 = 直接按该分类筛选（再点一次取消） */
function applyCategoryFilter(s: TaskCategoryStat) {
  if (query.category_id === s.category_id) return clearCategoryFilter()
  query.category_id = s.category_id
  categoryTypeFilter.value = null
  categoryFilter.value = [s.task_type, s.category_id]
  syncCategoryQuery()
  reload()
}

function clearCategoryFilter() {
  query.category_id = undefined
  categoryTypeFilter.value = null
  categoryFilter.value = []
  syncCategoryQuery()
  reload()
}

/** 两级分类筛选变化：选到二级 → `category_id`；只选到一级 → `category_type` */
function onCategoryFilterChange(val: any) {
  const arr: (string | number)[] = Array.isArray(val) ? val : val == null ? [] : [val]
  if (!arr.length) {
    query.category_id = undefined
    categoryTypeFilter.value = null
  } else {
    // 一级值一定是 task_type 字符串（'ops' / 'project'）
    const type = arr.find((x) => x === 'ops' || x === 'project') as TaskCategoryType | undefined
    const id = arr.length > 1 ? pickCategoryId(arr[arr.length - 1]) : null
    query.category_id = id || undefined
    categoryTypeFilter.value = id ? null : type || null
  }
  syncCategoryQuery()
  reload()
}

/** 分类筛选写进 URL：刷新 / 分享链接保持同一视图 */
function syncCategoryQuery() {
  router.replace({
    query: {
      ...route.query,
      category_id: query.category_id ? String(query.category_id) : undefined,
      category_type: categoryTypeFilter.value || undefined,
    },
  })
}

/** 从 URL 恢复分类筛选（首屏 / 浏览器前进后退） */
function restoreCategoryFilterFromQuery() {
  const qid = route.query.category_id
  const qtype = route.query.category_type as string | undefined
  if (qid) {
    const id = Number(qid)
    const cat = findCategory(id)
    query.category_id = id
    categoryFilter.value = cat ? [cat.task_type, id] : []
  } else if (qtype === 'ops' || qtype === 'project') {
    categoryTypeFilter.value = qtype
    categoryFilter.value = [qtype]
  }
}

const groupFilter = ref<'all' | 'active' | 'overdue'>('all')
const collapseAll = ref(false)
const collapsedKeys = ref<Set<string>>(new Set())

const userOptions = ref<UserOption[]>([])
const userOptionsAll = ref<UserOption[]>([])
const userLoading = ref(false)
const resourceOptions = ref<{ id: number; label: string }[]>([])
const resLoading = ref(false)

const creating = ref(false)
/**
 * 低频列开关（实施人 / 最近进展 / 协作者）：默认隐藏，让列表在一屏内放下。
 *
 * 背景：列表原有 13 列、总宽约 2018px，而 1440 宽屏的可视区只有 ~1188px，
 * 右侧「实施人 / 截止日期 / 更新时间」被挤出视野——用户反馈"列表显示太宽"。
 * 现在单号与标题合并成一列、核心列收紧，低频列默认收起，选择持久化到 localStorage。
 */
const EXTRA_COLS_KEY = 'dsj_task_list_extra_cols'
const showExtraCols = ref(localStorage.getItem(EXTRA_COLS_KEY) === '1')
function toggleExtraCols() {
  showExtraCols.value = !showExtraCols.value
  localStorage.setItem(EXTRA_COLS_KEY, showExtraCols.value ? '1' : '0')
}

/**
 * 新建任务弹窗的**未保存编辑保护**。
 * 用户填完内容误点遮罩/取消时不再静默丢弃：提示「保存 / 取消 / ×（继续编辑）」。
 * 接入顺序：v-model 绑 guard.visible、`:before-close` 绑 guard.beforeClose、
 * 打开后 `await markClean()` 拍基线、页脚取消改调 `requestClose()`。
 */
const createGuard = useUnsavedGuard({
  label: '新建任务',
  snapshot: () => createForm,
})
/** 兼容既有代码：所有 `createVisible` 读写等价于 `createGuard.visible` */
const createVisible = createGuard.visible
const imageVisible = ref(false)
/* ------------------------------------------------ 专项（需求 4b / 4c）
 * 专项名只用于「下拉 + 标题前缀」两处展示，进页面拉一次缓存（`project_id → name`），
 * 避免在列表里对每行任务再查一次专项。
 */
const projectNames = ref<Map<number, string>>(new Map())
/** 建单下拉可选的专项（不含已归档：归档专项不再接新任务） */
const projectOptions = ref<Project[]>([])
const projLoading = ref(false)
const phaseOptions = ref<ProjectPhase[]>([])
const phaseLoading = ref(false)

/** 拉全量专项：一次请求，既填标题前缀映射也填下拉选项 */
async function loadProjects() {
  projLoading.value = true
  try {
    const [map, list] = await Promise.all([
      projectNameMap(),
      listAllProjects().catch(() => [] as Project[]),
    ])
    projectNames.value = map
    projectOptions.value = (list || []).filter((p) => p.status !== 'archived')
  } finally {
    projLoading.value = false
  }
}

/** 选中专项 → 拉该专项的期（只列 planned/active，已达成/已关闭的期不再接新任务） */
async function loadPhases(projectId?: number | null) {
  phaseOptions.value = []
  if (!projectId) return
  phaseLoading.value = true
  try {
    const list = await listPhases(projectId).catch(() => [] as ProjectPhase[])
    phaseOptions.value = (list || []).filter((p) => p.status === 'planned' || p.status === 'active')
  } finally {
    phaseLoading.value = false
  }
}

const formRef = ref()

/**
 * 提出人红框跟随校验结果。
 *
 * `ReporterPicker` 是普通组件（不是 `el-*` 表单控件），拿不到 Element 自动加的 `is-error` 类，
 * 所以用 `validate` 事件把当前校验结果翻成 `:invalid`。
 * ⚠️ 捕获阶段监听：Element 的 `validate` 事件是 `emit` 出来的，冒泡阶段也能到；
 * 这里只关心 `reporter_name` 一个字段，其它字段的错误不影响红框。
 */
function onFormValidate(prop: string | string[], isValid: boolean) {
  // `el-form` 的 validate 事件：prop 可能是数组（级联/嵌套字段），这里只认提出人
  const props = Array.isArray(prop) ? prop : [prop]
  if (!props.includes('reporter_name')) return
  reporterInvalid.value = !isValid && !String(createForm.reporter_name || '').trim()
}
const createForm = reactive<any>({
  /** 当前任务类型（由「所选分类的一级」决定，不再让用户单独选） */
  task_type: 'ops',
  /** cascader 的值：`[task_type, category_id]` */
  category_id: [],
  title: '',
  priority: 'P2',
  owner_id: undefined,
  collaborator_ids: [],
  resource_id: undefined,
  due_at: defaultDueAt(),
  description: '',
  // docs/18（D5 / D10 / §13.4）
  reporter_name: '',
  /** 第 11 轮：从历史提出人选中的「所属 / 联系方式」（可手改；手输新名字时为空） */
  reporter_org: '',
  reporter_contact: '',
  reporter_user_id: undefined as number | undefined,
  receive_by_self: true,
  assignee_id: undefined,
  problem: '',
  file_ids: [] as number[],
  sync_to_tms: false,
})

/* ------------------------------------------------ 建单：分类模板铺正文（docs/22 §5.2 核心） */
/**
 * **上一次由模板带出的正文快照**。
 *
 * 用户切分类时，只替换这一段，用户在手写区补充的内容原样保留 —— 否则会出现
 * "把我写的字冲掉了"（方案里专门点名的坑）。同时在 textarea 里保留这份快照的尾部作为
 * 高亮范围（`templateRange`），让用户知道哪部分是模板、哪部分是自己写的。
 */
const lastTemplate = ref('')
/** 本次渲染用的分类 id（切换分类判断"是否需要弹确认"用） */
const renderedCategoryId = ref<number | null>(null)
/** 分类变量值（key=变量名），随输入实时替换进正文 */
const createVarValues = reactive<Record<string, string>>({})
/** 当前分类声明的变量（≤5，按 template 里的出现顺序） */
const createVars = ref<TaskCategoryVariable[]>([])
const renderingTemplate = ref(false)

/** 切换分类：调 render 拿正文，按"空则直接铺 / 有内容则确认后只替换上次模板段"处理 */
async function onCreateCategoryChange(val: any) {
  const id = pickCategoryId(val)
  const cat = findCategory(id)
  if (!cat) {
    // 只选到一级：收掉变量区，正文不动（用户可能只是想改一级）
    applyTaskTypeFromCategory(null)
    return
  }
  // 选分类即决定任务类型（专项分类 → 专项任务，出现所属专项/所属期）
  applyTaskTypeFromCategory(cat)
  await applyCategoryTemplate(cat)
}

function applyTaskTypeFromCategory(cat: TaskCategory | null) {
  const nextType: TaskCategoryType = cat?.task_type || 'ops'
  if (createForm.task_type !== nextType) {
    createForm.task_type = nextType
    // 切到运维任务时清掉专项归属，避免提交了与之矛盾的字段
    if (nextType === 'ops') {
      createForm.project_id = undefined
      createForm.phase_id = undefined
    }
  }
}

/** 把某个分类的模板渲染结果应用进「问题描述」 */
async function applyCategoryTemplate(cat: TaskCategory) {
  renderingTemplate.value = true
  try {
    const res = await renderTaskCategory(cat.id, {
      title: createForm.title || null,
      reporter_name: createForm.reporter_name || null,
      due_at: createForm.due_at || null,
    })
    const next = String(res?.content || '')
    const current = String(createForm.problem || '')
    const prevTpl = lastTemplate.value

    // 1) 没有任何内容 → 直接铺（最常见路径）
    if (!current.trim()) {
      createForm.problem = next
    } else {
      // 2) 已有内容：弹确认；确认后**只替换上次模板带出的那一段**，手写内容保留
      const ok = await ElMessageBox.confirm(
        prevTpl
          ? '切换分类会把「按上一个分类模板带出的正文」换成新模板，你手写的内容会保留。是否继续？'
          : '切换分类会按新模板重排问题描述，已填写的内容会保留在第 3 步生成的正文之后。是否继续？',
        '切换分类并重排问题描述？',
        { type: 'warning', confirmButtonText: '继续（保留我写的内容）', cancelButtonText: '保持现状' },
      ).catch(() => false)
      if (!ok) {
        // 用户选了「保持现状」：分类照切，正文一个字都不动
        lastTemplate.value = ''
        renderedCategoryId.value = cat.id
        setCreateVars(res?.variables, { keepValues: true })
        return
      }
      if (prevTpl && current.includes(prevTpl)) {
        // 只替换模板段，其余（手写部分）原样保留
        createForm.problem = current.replace(prevTpl, next)
      } else {
        // 找不到模板段（用户全删过 / 手工改过）→ 新模板在前，原内容接在后面，不丢字
        createForm.problem = next ? `${next}

${current}` : current
      }
    }

    lastTemplate.value = next
    renderedCategoryId.value = cat.id
    // 变量控件：保留已填的值（同名变量的值在切分类后依然有效），并按新模板重新填充
    setCreateVars(res?.variables, { keepValues: true })
    applyVarValues()
  } catch {
    // http.ts 已 toast；不清空用户已写内容
  } finally {
    renderingTemplate.value = false
  }
}

/** 设置变量列表；`keepValues` 时保留同名变量的已填值 */
function setCreateVars(vars: TaskCategoryVariable[] | undefined, opts: { keepValues?: boolean } = {}) {
  const list = (vars || []).slice(0, 5)
  const old = opts.keepValues ? { ...createVarValues } : {}
  createVars.value = list
  for (const k of Object.keys(createVarValues)) delete createVarValues[k]
  for (const v of list) createVarValues[v.name] = old[v.name] ?? ''
}

/**
 * 变量值变化 → 实时替换进「问题描述」里的 `{{ name }}` 占位符。
 * **只动占位符，不动用户其它编辑**：替换在最新内容上做正则替换，而不是"重新渲染整段正文"。
 */
const varTouched = ref(false)
function applyVarValues() {
  if (!createVars.value.length) return
  varTouched.value = true
  let text = String(createForm.problem || '')
  for (const v of createVars.value) {
    const value = String(createVarValues[v.name] ?? '').trim()
    const re = new RegExp(`\\{\\{\\s*${v.name}\\s*\\}\\}`, 'g')
    text = text.replace(re, value)
  }
  // 变量内容更新后，模板快照也同步（否则下次切换分类时"模板段"对不上，会把用户填写的内容再叠一遍）
  if (lastTemplate.value) {
    let tpl = lastTemplate.value
    for (const v of createVars.value) {
      const value = String(createVarValues[v.name] ?? '').trim()
      tpl = tpl.replace(new RegExp(`\\{\\{\\s*${v.name}\\s*\\}\\}`, 'g'), value)
    }
    lastTemplate.value = tpl
  }
  if (text !== createForm.problem) createForm.problem = text
}

/* ------------------------------------------------ 建单：AI 一句话起稿（docs/22 §5.2 第 7 条） */
const aiBrief = ref('')
const aiDrafting = ref(false)

async function runCreateAiDraft() {
  const brief = aiBrief.value.trim()
  if (!brief) return ElMessage.warning('先用一句话说明要办什么事')
  aiDrafting.value = true
  try {
    const res = await aiDraftTask({
      brief,
      category_id: pickCategoryId(createForm.category_id) || undefined,
      task_type: createForm.task_type as TaskCategoryType,
    })
    if (res?.title) createForm.title = res.title
    if (res?.content) {
      /*
       * AI 起稿写进「问题描述」，遵循与切换分类**完全相同**的替换规则：
       * 正文里的模板快照段被 AI 草稿替换，用户手写的内容原样保留。
       * 这样"AI 起稿后再切分类"不会出现两份内容叠在一起。
       */
      const tpl = lastTemplate.value
      const current = String(createForm.problem || '')
      if (tpl && current.includes(tpl)) {
        createForm.problem = current.replace(tpl, res.content)
        lastTemplate.value = res.content
      } else if (current.trim()) {
        createForm.problem = `${res.content}\n\n${current}`
        lastTemplate.value = res.content
      } else {
        createForm.problem = res.content
        lastTemplate.value = res.content
      }
    }
    if (res?.degraded) {
      ElMessage.warning('AI 不可用，已按该分类的内置骨架生成初稿，请手工补充细节')
    } else {
      ElMessage.success('AI 已生成初稿，可直接修改')
    }
  } catch {
    /* http.ts 已 toast */
  } finally {
    aiDrafting.value = false
  }
}

/** 切换专项 → 清空已选期并重新拉该专项的期列表 */
function onProjectPick() {
  createForm.phase_id = undefined
  loadPhases(createForm.project_id)
}

/** 「截止日期 YYYY-MM-DD」→ 当日 23:59:59（本地时区）的 ISO 字符串；空则返回 null */
function dueAtToIso(dateStr?: string | null): string | null {
  if (!dateStr) return null
  const [y, m, d] = String(dateStr).split('-').map(Number)
  if (!y || !m || !d) return null
  return new Date(y, m - 1, d, 23, 59, 59, 0).toISOString()
}

/** 截止日期默认值 = 今天（YYYY-MM-DD）；后端再补成当日 23:59 落库（D10） */
function defaultDueAt(): string {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

const rules = computed(() => {
  const isOps = createForm.task_type === 'ops'
  return {
    // 分类必填（后端 `TaskCreateIn.category_id` 无默认值，缺了直接 422）
    category_id: [{ required: true, message: '请选择任务分类', trigger: 'change' }],
    title: [{ required: true, message: '请输入标题', trigger: 'blur' }],
    priority: [{ required: true, message: '请选择优先级', trigger: 'change' }],
    // 运维任务结构化字段必填（docs/18 §13.4）
    reporter_name: isOps ? [{ required: true, message: '请填写提出人（可选历史或直接输入）', trigger: ['blur', 'change'] }] : [],
    problem: isOps ? [{ required: true, message: '请填写问题描述', trigger: 'blur' }] : [],
    due_at: isOps ? [{ required: true, message: '请选择截止时间', trigger: 'change' }] : [],
    // 专项分类：必须挂在某个专项下（docs/22 §5.2）
    project_id: !isOps ? [{ required: true, message: '请选择所属专项（没有专项请先创建）', trigger: 'change' }] : [],
  }
})

const query = reactive<any>({
  page: 1,
  page_size: 20,
  priority: undefined,
  keyword: '',
  owner_id: undefined,
  reporter_name: '',
  my_role: undefined,
  /** 分类筛选（docs/22 §4.4：列表支持 `category_id`；一级用 `category_type`） */
  category_id: undefined as number | undefined,
})

/* ------------------------------------------------------------------ 列表 */
async function load() {
  loading.value = true
  try {
    const params: Record<string, unknown> = { page: query.page, page_size: viewMode.value === 'group' ? 200 : query.page_size }
    if (query.priority) params.priority = query.priority
    if (query.keyword) params.keyword = query.keyword
    if (query.owner_id) params.owner_id = query.owner_id
    if (statusList.value.length) params.status = statusList.value.join(',')
    // 分类筛选（docs/22 §4.4）：二级按 category_id、一级按 category_type
    if (query.category_id) params.category_id = query.category_id
    else if (categoryTypeFilter.value) params.category_type = categoryTypeFilter.value
    if (query.reporter_name) params.reporter_name = query.reporter_name
    if (query.my_role) params.my_role = query.my_role
    if (scopeMode.value === 'mine') params.mine = true
    params.sort = sortParam()
    const res = await get<any>('/tasks', params).catch(() => ({ items: [], total: 0 }))
    rows.value = res.items || []
    total.value = res.total || 0
    // KPI 条与列表同口径：筛选一变（状态/关键词/分类）统计也跟着变（静默刷新，不阻塞列表）
    void loadStats()
  } finally {
    loading.value = false
    firstLoading.value = false
  }
}

/** 最近进展：后端返回的最后一条处理记录 */
function latestOf(row: any) {
  return row.last_progress || null
}

/** 进度 tooltip：阶段 + 子任务完成度 */
function progressTitle(row: any) {
  const p = row.progress_info
  if (!p) return ''
  const base = `${p.stage || '进度'} ${p.percent}%`
  return p.subtask_total ? `${base}（子任务 ${p.subtask_done}/${p.subtask_total}）` : base
}

function taskTypeHelp(type?: string) {
  return type === 'project'
    ? '专项任务：长文档协作（Markdown 正文 + 编辑锁 + 版本记录）'
    : '运维任务：工单闭环（提出 → 接收 → 派发 → 处理 → 确认 → 关闭）'
}

/* ------------------------------------------------------- 行内快捷操作（§14.2） */
const acting = ref('')

interface RowAction {
  code: 'receive' | 'assign' | 'start' | 'submit' | 'confirm' | 'progress'
  label: string
}

/** 主操作：按状态给出最显眼的那个（§14.2 表格） */
function primaryAction(row: any): RowAction | null {
  if ((row.task_type || 'ops') !== 'ops') return null
  switch (row.status) {
    case 'pending_receive':
      return { code: 'receive', label: '接收' }
    case 'received':
      // 有实施步骤时不整单派发（需求 v2.4）：实施人由步骤指派决定，
      // 否则会形成双重派发（两处都改 task.assignee_id，互相覆盖）
      return hasSubtasks(row) ? null : { code: 'assign', label: '派发' }
    case 'assigned':
      return { code: 'start', label: '开始处理' }
    case 'processing':
      return { code: 'submit', label: '提交完成' }
    case 'resolved':
      return { code: 'confirm', label: '确认完成' }
    default:
      return null
  }
}

/** 该任务是否有实施步骤（后端 `has_subtasks`，已排除全部取消的情况） */
function hasSubtasks(row: any): boolean {
  return Boolean(row?.has_subtasks)
}

/**
 * 流转类操作先弹确认框（docs/19 v1.3 / 需求 5）。
 * 这些动作有的会改变主任务状态、有的会发通知给相关人，误点代价高，必须二次确认。
 */
const CONFIRM_TEXT: Record<string, { title: string; msg: string; type: 'warning' | 'info' }> = {
  receive: { title: '接收任务', msg: '确认接收该任务？接收后你将成为责任人，负责最终确认关闭。', type: 'warning' },
  start: { title: '开始处理', msg: '确认开始处理该任务？任务状态将进入「处理中」。', type: 'warning' },
  confirm: { title: '确认完成', msg: '确认处理结果无误并关闭该任务？关闭后将通知处理人与提出人。', type: 'warning' },
}

async function confirmAction(code: string): Promise<boolean> {
  const meta = CONFIRM_TEXT[code]
  if (!meta) return true
  const ok = await ElMessageBox.confirm(meta.msg, meta.title, {
    type: meta.type,
    confirmButtonText: '确认',
    cancelButtonText: '取消',
  }).catch(() => false)
  return Boolean(ok)
}

async function runRowAction(row: any, code: string) {
  const base = `/tasks/${row.id}`
  // 一键流转类操作先确认
  if (!(await confirmAction(code))) return
  acting.value = `${row.id}:${code}`
  try {
    if (code === 'receive') {
      await post(`${base}/receive`, { receive_and_start: false })
      ElMessage.success('已接收')
    } else if (code === 'start') {
      await post(`${base}/start`, {})
      ElMessage.success('已开始处理')
    } else if (code === 'confirm') {
      await post(`${base}/confirm`, {})
      ElMessage.success('任务已关闭')
    } else if (code === 'assign') {
      openFlowDialog(row, 'assign')
      return
    } else if (code === 'submit') {
      openFlowDialog(row, 'submit')
      return
    } else if (code === 'progress') {
      openFlowDialog(row, 'progress')
      return
    }
    await load()
  } catch {
    // http.ts 已 toast
  } finally {
    acting.value = ''
  }
}

function onMoreCommand(row: any, cmd: string) {
  if (cmd === 'detail') return goDetail(row)
  if (cmd === 'copy') return copyLink(row)
  // 有实施步骤 → 直接进详情，让用户在步骤面板里指派（需求 v2.4）
  if (cmd === 'subtasks') return goDetail(row)
  openFlowDialog(row, cmd)
}

/**
 * 复制「链接 + 任务摘要」用于内部协作。
 *
 * 格式（任务要求严格两行）：
 *   {链接}
 *   {平台名} 【{单号}】{任务标题}
 *
 * ⚠️ 内网 HTTP 非安全上下文下 `navigator.clipboard` 不可用，**必须走 utils/clipboard 的兜底**，
 * 不要在这里直接调 `navigator.clipboard.writeText`（否则正式环境点了没反应，只在 localhost 能用）。
 */
async function copyLink(row: any) {
  const url = `${location.origin}${location.pathname}#/task/${row.id}`
  // 平台名取系统品牌名（system_config.pref.brand_name，带缓存与默认值兜底）
  const brand = await fetchBrandName().catch(() => DEFAULT_BRAND_NAME)
  // 单号优先（用户沟通时认「TSK-...」）；历史数据缺单号时退回 #id
  const no = String(row?.task_no || '').trim() || `#${row.id}`
  const title = String(row?.title || '').trim() || '未命名任务'
  const summary = `${brand} 【${no}】${title}`
  if (await copyText(`${url}\n${summary}`)) {
    ElMessage.success(`已复制：任务链接 + ${summary}`)
  } else {
    // 兜底也失败（极老浏览器/权限策略）：弹出来让用户手选，别只给个地址
    ElMessageBox.alert(
      `<div style="user-select:all;word-break:break-all;font-size:13px;line-height:1.7">${url}<br/>${summary}</div>`,
      '复制失败，请手动选择下方内容（Ctrl+C）',
      { dangerouslyUseHTMLString: true, confirmButtonText: '关闭' },
    ).catch(() => {})
  }
}

/* ------------------------------------------------ 行内流转弹窗（图省事复用 AddProgressDialog） */
const flowDialog = reactive({ visible: false, url: '', title: '', placeholder: '', field: 'content' as 'content' | 'summary' | 'reason', required: true })

function openFlowDialog(row: any, kind: string) {
  const base = `/tasks/${row.id}`
  const map: Record<string, { url: string; title: string; placeholder: string; field: 'content' | 'summary' | 'reason'; required: boolean }> = {
    progress: { url: `${base}/progress`, title: '添加处理记录', placeholder: '同步进展，不改变状态', field: 'content', required: true },
    submit: { url: `${base}/submit`, title: '提交完成', placeholder: '说明本次处理做了什么、结果如何（必填）', field: 'summary', required: true },
    reject: { url: `${base}/reject`, title: '打回（退回处理人处理）', placeholder: '填写打回备注：哪里不符合要求、需要怎么改（必填）', field: 'reason', required: true },
    reopen: { url: `${base}/reopen`, title: '重新打开', placeholder: '可选：说明重开原因', field: 'reason', required: false },
    cancel: { url: `${base}/cancel`, title: '撤销任务', placeholder: '说明撤销原因（如：误报）', field: 'reason', required: true },
    assign: { url: `${base}/assign`, title: '派发（请到详情页选择处理人）', placeholder: '', field: 'content', required: false },
  }
  if (kind === 'assign') {
    router.push(`/task/${row.id}`)
    return
  }
  const meta = map[kind]
  if (!meta) {
    router.push(`/task/${row.id}`)
    return
  }
  Object.assign(flowDialog, { visible: true, ...meta })
}

async function onFlowDone() {
  ElMessage.success('操作成功')
  await load()
}

function reload() {
  query.page = 1
  return load()
}

function onViewChange() {
  load()
}

function overdue(row: any) {
  return isOverdue(row.due_at) && !['resolved', 'closed'].includes(row.status)
}

/** 「我」的用户 id：优先取登录态，避免依赖后端额外字段 */
const meId = computed(() => auth.user?.id ?? null)

/**
 * 是否「轮到我了」：按任务状态判定"下一个动作是不是我的"（与后端流转规则一致，不改业务、只做排序/过滤）。
 *
 * - pending_receive：任何人可接收 → 都算待处理；
 * - received：接收人（组长/管理员同为可确认人）负责派发；
 * - assigned / processing：处理人推进；组长/管理员可兜底；
 * - resolved：等**接收人**确认（处理人不能确认自己提交的结果）。
 */
function actionable(row: any): boolean {
  if ((row.task_type || 'ops') !== 'ops') return true
  const me = meId.value
  const isLead = auth.isAdmin || auth.dataScope === 'TEAM' || auth.dataScope === 'ALL'
  const isReceiver = me != null && Number(row.received_by) === Number(me)
  const isAssignee = me != null && Number(row.assignee_id) === Number(me)
  switch (row.status) {
    case 'pending_receive':
      return true
    case 'received':
      return isReceiver || isLead
    case 'assigned':
    case 'processing':
      return isAssignee || isLead
    case 'resolved':
      return isReceiver || isLead
    case 'open':
    case 'in_progress':
    case 'pending':
      return true
    default:
      return false
  }
}

/** 列表展示顺序：待我处理的排最前（同组内按截止时间近的在前） */
const displayRows = computed(() => {
  const list = actionableOnly.value && scopeMode.value === 'mine' ? rows.value.filter(actionable) : rows.value
  return [...list].sort((a, b) => Number(actionable(b)) - Number(actionable(a)))
})

function rowClass({ row }: { row: any }) {
  return overdue(row) ? 'row-overdue' : ''
}

function goDetail(row: any) {
  router.push(`/task/${row.id}`)
}

/* ------------------------------------------------ 勾选（需求 2） */
const tableRef = ref<any>()
const selectedRows = ref<any[]>([])
const selectedIds = computed<number[]>(() => selectedRows.value.map((r) => r.id))

function onSelectionChange(rows: any[]) {
  selectedRows.value = rows || []
  refreshBatchPrecheck()
}

function clearSelection() {
  tableRef.value?.clearSelection?.()
  selectedRows.value = []
  refreshBatchPrecheck()
}

/* -------------------------------- 批量状态闸门（需求 v2.2）
 * 规则：**只有同一状态的任务才能批量处理**，且状态必须匹配动作：
 *   待接收 → 批量接收；已接收 → 批量派发；待确认 → 批量确认 / 批量打回。
 * 判定以后端 `GET /tasks/batch/precheck` 为准（前端不重复实现业务规则）。
 */
const BATCH_BUTTONS = [
  { action: 'receive', label: '批量接收', status: 'pending_receive' },
  { action: 'assign', label: '批量派发', status: 'received' },
  { action: 'confirm', label: '批量确认', status: 'resolved' },
  { action: 'reject', label: '批量打回', status: 'resolved' },
] as const

interface BatchPrecheck {
  same_status: boolean
  status: string | null
  status_label: string
  statuses: Record<string, number>
  available_actions: string[]
  blocked_reason: string
  total: number
}

const batchPrecheck = reactive<{ state: 'empty' | 'loading' | 'ok' | 'mixed' | 'none'; data: BatchPrecheck | null }>({
  state: 'empty',
  data: null,
})

/**
 * 状态 tag 的文本 —— **防闪烁的关键**。
 *
 * 不能直接绑 `batchPrecheck.data?.status_label`：勾选一变就进 loading，标签会先消失
 * 再出现，视觉上"一闪一闪"。这里只在**真正拿到新结果**时覆盖，加载期间保留旧值。
 * 并且**不再显示「状态不一致」**（那条信息由右侧提示表达，重复且最容易闪）。
 */
const batchTagText = ref('')
const batchTagType = ref<'info' | 'warning'>('info')
const lastBatchTag = computed(() => {
  if (!selectedIds.value.length) return ''
  const st = batchPrecheck.state
  if (st === 'ok') return batchPrecheck.data?.status_label || ''
  if (st === 'mixed') return '多种状态'
  if (st === 'none') return batchPrecheck.data?.status_label || ''
  return ''
})
watch(lastBatchTag, (v) => {
  // 只在拿到结论（非 loading）时更新，loading 期间保持不动 → 不会消失再出现
  if (batchPrecheck.state !== 'loading') {
    batchTagText.value = v
    batchTagType.value = batchPrecheck.state === 'mixed' ? 'warning' : 'info'
  }
}, { immediate: true })

/** 一句话提示（合并原来分散的两处文案，避免两段文字互相抢位导致跳动） */
const batchMessage = computed(() => {
  if (!selectedIds.value.length) return '勾选任务后可批量处理（要求同一状态）'
  const st = batchPrecheck.state
  if (st === 'mixed') return batchPrecheck.data?.blocked_reason || '勾选的任务状态不一致'
  if (st === 'none') return batchPrecheck.data?.blocked_reason || '当前状态没有可用的批量操作'
  if (st === 'ok') return `只有同一状态的任务才能批量处理`
  return '正在检查所选任务的状态…'
})
const batchMessageWarn = computed(() => batchPrecheck.state === 'mixed' || batchPrecheck.state === 'none')
/** 文案过长时用 tooltip 展示全文（固定行高，不撑动布局） */
const batchMessageOverflow = computed(() => batchMessage.value.length > 0)

let precheckSeq = 0
async function refreshBatchPrecheck() {
  if (!selectedIds.value.length) {
    batchPrecheck.state = 'empty'
    batchPrecheck.data = null
    return
  }
  const seq = ++precheckSeq
  // 只在**首次**（还没有任何结论）时进 loading；
  // 后续勾选变化静默刷新 —— 否则每勾一次，按钮都会先变灰再恢复，视觉上会闪。
  if (!batchPrecheck.data) batchPrecheck.state = 'loading'
  try {
    const res = await get<BatchPrecheck>('/tasks/batch/precheck', { task_ids: selectedIds.value.join(',') })
    if (seq !== precheckSeq) return // 丢了旧请求的响应
    batchPrecheck.data = res
    if (!res.same_status) batchPrecheck.state = 'mixed'
    else if (!res.available_actions.length) batchPrecheck.state = 'none'
    else batchPrecheck.state = 'ok'
  } catch {
    if (seq !== precheckSeq) return
    batchPrecheck.state = 'none'
    batchPrecheck.data = null
  }
}

const STATUS_LABEL: Record<string, string> = {
  pending_receive: '待接收',
  received: '已接收',
  assigned: '已派发',
  processing: '处理中',
  resolved: '待确认',
  closed: '已关闭',
}

/** 按钮是否可用：必须是同一状态、且该状态对此动作开放 */
function canBatch(action: string): boolean {
  if (batchPrecheck.state !== 'ok') return false
  return (batchPrecheck.data?.available_actions || []).includes(action)
}

/** 不可用时的原因提示（悬停显示） */
function batchHint(action: string): string {
  const n = selectedIds.value.length
  if (!n) return '请先勾选任务'
  const d = batchPrecheck.data
  const need = BATCH_BUTTONS.find((b) => b.action === action)?.status || ''
  const needLabel = STATUS_LABEL[need] || need
  if (batchPrecheck.state === 'mixed') return `勾选的任务状态不一致，只有同一状态的任务才能批量处理`
  if (batchPrecheck.state === 'none') return d?.blocked_reason || `「${needLabel}」状态的任务才能执行此操作`
  if (!canBatch(action)) {
    return `当前选中的是「${d?.status_label || ''}」，需要「${needLabel}」状态的任务才能${BATCH_BUTTONS.find((b) => b.action === action)?.label}`
  }
  return ''
}

function onBatchClick(action: string) {
  if (action === 'assign') return openBatchAssign()
  if (action === 'reject') return openBatchReject()
  void runBatch(action)
}

/**
 * 行点击进详情，但**点勾选框/操作区不进详情**。
 *
 * 之前是 `@row-click="goDetail"`：加了勾选列之后，用户点勾选框会连带跳详情，
 * 批量选择变得无法使用。这里排除掉单元格里的可交互元素。
 */
function onRowClick(row: any, column?: any) {
  if (column?.type === 'selection') return
  goDetail(row)
}

/* ------------------------------------------------ 批量处理（需求 2） */
const batchBusy = ref('')

interface BatchResult {
  action: string
  total: number
  success: number
  failed: number
  succeeded: { id: number; task_no?: string; status?: string }[]
  failed_items: { id: number; task_no?: string; code?: string; message?: string }[]
}

const BATCH_LABEL: Record<string, string> = { receive: '批量接收', assign: '批量派发', confirm: '批量确认', reject: '批量打回' }
const BATCH_CONFIRM: Record<string, string> = {
  receive: '确认接收选中的任务？接收后你将成为这些任务的责任人。',
  confirm: '确认关闭选中的任务？关闭后会通知处理人与提出人。',
}

/** 处理批量结果：成功 toast + 失败明细弹窗（失败原因必须让用户看到） */
function showBatchResult(res: BatchResult) {
  const label = BATCH_LABEL[res.action] || res.action
  if (res.failed === 0) {
    ElMessage.success(`${label}完成：${res.success} 条`)
    return
  }
  if (res.success > 0) {
    ElMessage.warning(`${label}：成功 ${res.success} 条，失败 ${res.failed} 条`)
  } else {
    ElMessage.error(`${label}失败：${res.failed} 条`)
  }
  const rows = res.failed_items
    .map((f) => `<tr><td>${f.task_no || `#${f.id}`}</td><td>${f.code || ''}</td><td>${f.message || ''}</td></tr>`)
    .join('')
  ElMessageBox.alert(
    `<div style="max-height:320px;overflow:auto"><table style="width:100%;border-collapse:collapse;font-size:12px">
       <thead><tr><th align="left">单号</th><th align="left">错误码</th><th align="left">原因</th></tr></thead>
       <tbody>${rows}</tbody></table></div>`,
    `未处理的 ${res.failed} 条`,
    { dangerouslyUseHTMLString: true, confirmButtonText: '知道了' },
  ).catch(() => undefined)
}

async function runBatch(action: string, extra: Record<string, unknown> = {}) {
  if (!selectedIds.value.length) return ElMessage.warning('请先勾选任务')
  // 会改状态+发通知的动作先确认
  if (BATCH_CONFIRM[action]) {
    const ok = await ElMessageBox.confirm(BATCH_CONFIRM[action], BATCH_LABEL[action], {
      type: 'warning',
      confirmButtonText: '确认',
      cancelButtonText: '取消',
    }).catch(() => false)
    if (!ok) return
  }
  batchBusy.value = action
  try {
    const res = await post<BatchResult>('/tasks/batch', { action, task_ids: selectedIds.value, ...extra })
    showBatchResult(res)
    clearSelection()
    await load()
  } catch {
    /* http.ts 已 toast（含 422 状态闸门：勾选的任务不是同一状态/状态不匹配） */
    // 被后端拦下时也要刷新预检，避免界面状态与实际不符
    refreshBatchPrecheck()
  } finally {
    batchBusy.value = ''
  }
}

/* 批量派发：选处理人 */
const batchAssignVisible = ref(false)
const batchAssignee = ref<number | undefined>()
/** 批量派发弹窗的未保存保护：选了处理人后误点遮罩不丢 */
const batchAssignGuard = useUnsavedGuard({
  label: '批量派发',
  snapshot: () => ({ assignee: batchAssignee.value }),
})
const batchUserOptions = ref<{ id: number; display_name: string }[]>([])

function openBatchAssign() {
  if (!selectedIds.value.length) return ElMessage.warning('请先勾选任务')
  batchAssignee.value = undefined
  batchUserOptions.value = userOptions.value.slice()
  batchAssignVisible.value = true
  void batchAssignGuard.markClean()
}

/** 批量派发的用户搜索（与列表筛选的 searchUsers 分开，避免互相覆盖选项） */
async function searchBatchUsers(kw: string) {
  batchUserOptions.value = await fetchUserOptions(kw)
}

async function confirmBatchAssign() {
  if (!batchAssignee.value) return ElMessage.warning('请选择处理人')
  batchAssignVisible.value = false
  await runBatch('assign', { assignee_id: batchAssignee.value })
}

/* 批量打回：理由是必填 */
const batchRejectVisible = ref(false)
const batchRejectReason = ref('')
/** 批量打回弹窗的未保存保护：打了理由误点遮罩不丢 */
const batchRejectGuard = useUnsavedGuard({
  label: '批量打回',
  snapshot: () => ({ reason: batchRejectReason.value }),
})

function openBatchReject() {
  if (!selectedIds.value.length) return ElMessage.warning('请先勾选任务')
  batchRejectReason.value = ''
  batchRejectVisible.value = true
  void batchRejectGuard.markClean()
}

async function confirmBatchReject() {
  const reason = batchRejectReason.value.trim()
  if (!reason) return ElMessage.warning('打回理由必填')
  batchRejectVisible.value = false
  await runBatch('reject', { reason })
}

/* ------------------------------------------------ 置顶（需求 1）
 * 交互：**列头的图钉是说明，行内的图钉才是开关**（点一下置顶，再点取消）。
 * 置顶是用户维度的，只影响你自己的列表顺序。
 */
async function togglePin(row: any) {
  const next = !row.pinned
  // 乐观更新：图钉颜色立刻变，不等请求回来（否则点了没反应会让人再点一次）
  row.pinned = next
  try {
    await post<{ pinned: boolean }>(`/tasks/${row.id}/pin`, { pinned: next })
    ElMessage.success(next ? '已置顶' : '已取消置顶')
    // 置顶会改变排序位置，重新拉一次让顺序立刻正确
    await load()
  } catch {
    // 失败回滚乐观更新，别让界面显示成"置顶成功"了
    row.pinned = !next
  }
}

/* ------------------------------------------------------------------ 按人分组 */
const grouped = computed(() => {
  const map = new Map<string, any>()
  for (const r of rows.value) {
    const key = String(r.owner_id ?? r.owner_name ?? 'unassigned')
    if (!map.has(key)) {
      map.set(key, {
        key,
        name: r.owner_name || '未分配',
        org: '',
        items: [] as TaskRow[],
        active: 0,
        overdue: 0,
        done: 0,
      })
    }
    const g = map.get(key)
    g.items.push(r)
    if (['open', 'in_progress', 'pending'].includes(r.status)) g.active++
    if (overdue(r)) g.overdue++
    // "近期完成"：已解决/已关闭且更新时间在 7 天内
    if (['resolved', 'closed'].includes(r.status) && r.updated_at && Date.now() - new Date(r.updated_at).valueOf() < 7 * 864e5) g.done++
  }
  const list = [...map.values()].map((g) => ({
    ...g,
    collapsed: collapsedKeys.value.has(g.key),
    loadPct: Math.min(100, (g.active / 5) * 100),
    loadColor: g.overdue > 0 ? '#DC2626' : g.active >= 5 ? '#F59E0B' : '#2F6BFF',
    items: [...g.items].sort((a: any, b: any) => {
      const rank = (s: string) => (s === 'in_progress' ? 0 : s === 'open' ? 1 : s === 'pending' ? 2 : 3)
      return rank(a.status) - rank(b.status) || (a.due_at || '9').localeCompare(b.due_at || '9')
    }),
  }))
  const filtered = list.filter((g) => (groupFilter.value === 'active' ? g.active > 0 : groupFilter.value === 'overdue' ? g.overdue > 0 : true))
  return filtered.sort((a, b) => b.overdue - a.overdue || b.active - a.active || a.name.localeCompare(b.name))
})

function toggleGroup(key: string) {
  const s = new Set(collapsedKeys.value)
  if (s.has(key)) s.delete(key)
  else s.add(key)
  collapsedKeys.value = s
}

function onCollapseAll(v: boolean | string | number) {
  collapsedKeys.value = v ? new Set(grouped.value.map((g) => g.key)) : new Set()
}

/* ------------------------------------------------------------------ 选择器数据 */
async function searchUsers(kw: string) {
  userLoading.value = true
  try {
    userOptions.value = await fetchUserOptions(kw)
  } finally {
    userLoading.value = false
  }
}

async function searchResources(kw: string) {
  if (!kw) return
  resLoading.value = true
  try {
    const res = await get<any>('/resources', { keyword: kw, page: 1, page_size: 20 }, true).catch(() => ({ items: [] }))
    resourceOptions.value = (res.items || []).map((r: any) => ({
      id: r.id,
      label: `${r.schema_name ? r.schema_name + '.' : ''}${r.object_name || r.name || r.id}`,
    }))
  } finally {
    resLoading.value = false
  }
}

/* ------------------------------------------------------------------ 新建 */
/**
 * 打开建单弹窗（docs/22 §5.2「默认值」）：默认选中「运维任务 / 其他工作」，
 * 但**不自动预填正文**（`ops_other` 的模板为空）——避免用户没选分类就被塞一段模板。
 */
function openCreate() {
  void loadTmsMeta()
  if (!categoryOptions.value.length) {
    // 分类加载失败/还没拉到：先拉一次，避免下拉是空的
    void loadCategories()
  }
  createVisible.value = true
  const other = defaultCategory()
  if (other && !pickCategoryId(createForm.category_id)) {
    createForm.category_id = [other.task_type, other.id]
    applyTaskTypeFromCategory(other)
    // 兜底分类正文模板为空：不调 render，保持问题描述为空
    if (!String(other.content_template || '').trim()) {
      lastTemplate.value = ''
      renderedCategoryId.value = other.id
      setCreateVars([], { keepValues: false })
    }
  }
  // 回填全部完成后再拍"干净"基线：否则默认分类/截止时间这些自动填值会被当成用户编辑，
  // 一打开就提示"有未保存内容"。
  void createGuard.markClean()
}

/** 默认分类：运维任务下的「其他工作」（code `ops_other`）；找不到就取第一个启用的运维分类 */
function defaultCategory(): TaskCategory | null {
  const ops = categoryOptions.value.filter((c) => c.task_type === 'ops' && c.enabled)
  return ops.find((c) => c.code === 'ops_other') || ops[0] || null
}

function resetCreate() {
  formRef.value?.clearValidate?.()
  Object.assign(createForm, {
    task_type: 'ops',
    category_id: [],
    title: '',
    priority: 'P2',
    owner_id: undefined,
    collaborator_ids: [],
    resource_id: undefined,
    due_at: defaultDueAt(),
    description: '',
    reporter_name: '',
    reporter_org: '',
    reporter_contact: '',
    reporter_user_id: undefined,
    receive_by_self: true,
    assignee_id: undefined,
    problem: '',
    file_ids: [],
    sync_to_tms: false,
  })
  problemAttachments.value = []
  // 模板快照/变量值必须一起清，否则下一次建单会拿上一次的快照去"替换"
  lastTemplate.value = ''
  renderedCategoryId.value = null
  createVars.value = []
  for (const k of Object.keys(createVarValues)) delete createVarValues[k]
  aiBrief.value = ''
  varTouched.value = false
  reporterInvalid.value = false
  createForm.project_id = undefined
  createForm.phase_id = undefined
}

/* ------------------------------------------------ 问题描述附件（v1.8）
 * ⚠️ 缩略图**不能**用 `<el-image :src="/api/v1/files/N">` 直连：文件接口要 Bearer token，
 * 浏览器发 `<img>` 请求不带 token → 401 → 看起来就是「上传图片失败」。
 * 渲染与点击分发统一交给 `AttachmentList`（docs/19 §3.23 F6/F10）：图片走 `AuthImage`
 * （axios 取 blob 再预览）、非图片显示文件类型徽标、下载走鉴权 blob。
 */
type Attachment = AttachmentFile
const problemAttachments = ref<Attachment[]>([])
/** 问题描述附件上传器（粘贴截图时调 `uploadFiles`） */
const problemUploaderRef = ref<InstanceType<typeof AttachmentUploader> | null>(null)

/**
 * 问题描述框粘贴图片 → 直接上传到「问题描述附件」。
 * 只拦含图片的粘贴；纯文本粘贴不拦截（`extractClipboardImages` 返回空直接放行）。
 */
function onProblemPaste(evt: ClipboardEvent) {
  const files = extractClipboardImages(evt)
  if (!files.length || !problemUploaderRef.value) return
  evt.preventDefault()
  void problemUploaderRef.value.uploadFiles(files).then((n) => {
    if (n > 0) ElMessage.success(`已粘贴并上传 ${n} 张图片到问题描述附件`)
  })
}


async function doCreate() {
  const valid = await formRef.value?.validate().catch(() => false)
  reporterInvalid.value = !valid && !String(createForm.reporter_name || '').trim()
  if (!valid) return
  // 兜底：cascader 只选到一级时 pickCategoryId 为 null，表单校验已拦，这里再防一次
  const categoryId = pickCategoryId(createForm.category_id)
  const cat = findCategory(categoryId)
  if (!categoryId || !cat) return ElMessage.warning('请选择具体的任务分类（一级只是分组，要选到二级）')
  if (!cat.enabled) return ElMessage.warning(`分类「${cat.name}」已停用，不能用于新建任务`)
  creating.value = true
  try {
    const isOps = createForm.task_type === 'ops'
    const payload: Record<string, unknown> = {
      title: createForm.title,
      // docs/22 §4.4：建单 `category_id` 必填，**task_type 取自所选分类**
      category_id: categoryId,
      task_type: cat.task_type,
      priority: createForm.priority,
      collaborator_ids: createForm.collaborator_ids?.length ? createForm.collaborator_ids : undefined,
      resource_id: createForm.resource_id || undefined,
      due_at: dueAtToIso(createForm.due_at),
      // 需求 4b：专项任务归属（后端约束：只有 task_type=ops 能挂 project_id）
      project_id: createForm.project_id || undefined,
      phase_id: createForm.phase_id || undefined,
    }
    // ⑤ 由我负责处理 / 指派处理人：两类任务共用（新建专项任务也可自行处理或建单即派发）
    payload.receive_by_self = createForm.receive_by_self
    payload.assignee_id = createForm.receive_by_self ? createForm.assignee_id || undefined : undefined
    if (isOps) {
      // docs/18 §13.4：运维任务结构化字段（无 Markdown）
      payload.reporter_name = createForm.reporter_name?.trim() || ''
      // 第 11 轮：从历史提出人带出的所属/联系方式（可手改），一起落库
      payload.reporter_org = createForm.reporter_org?.trim() || undefined
      payload.reporter_contact = createForm.reporter_contact?.trim() || undefined
      payload.reporter_user_id = createForm.reporter_user_id || undefined
      payload.description = createForm.problem?.trim() || undefined
      payload.file_ids = createForm.file_ids
    } else {
      // docs/22 §5.2：专项任务**删除 template_code / ai_generate**（模板已并入分类）
      payload.description = createForm.description || undefined
      payload.content_md = createForm.description || undefined
    }
    if (createForm.sync_to_tms && tmsMeta.enabled && auth.has('task:tms_sync')) {
      payload.sync_to_tms = true
    }
    const res = await post<any>('/tasks', payload)
    createVisible.value = false
    if (res?.tms?.requested) ElMessage.success('任务已创建，正在同步到三方任务系统')
    else ElMessage.success('任务已创建')
    if (res?.id) router.push(`/task/${res.id}`)
    else load()
    void loadStats()
  } catch {
    /* 拦截器已提示 */
  } finally {
    creating.value = false
  }
}

/** 用户改标题/提出人/截止日期后，重新按分类渲染模板（只影响"还没手写任何内容"的场景） */
function refreshTemplateIfUntouched() {
  if (!renderedCategoryId.value || varTouched.value) return
  const cat = findCategory(renderedCategoryId.value)
  if (!cat || !String(cat.content_template || '').trim()) return
  void applyCategoryTemplate(cat)
}

/**
 * 标题 / 提出人 / 截止日期变化 → 重新渲染模板，让 `{{title}}`、`{{reporter}}`、`{{due_date}}`
 * 这些**系统变量**在建单弹窗里就能看到真实值（用户填了标题，"问题描述"顶部不再是空标题）。
 * 用户已经动过变量或手写过内容时不动（避免冲掉他写的东西）。
 */
watch(
  () => [createForm.title, createForm.reporter_name, createForm.due_at, createVisible.value],
  ([title, reporter, due, visible], old) => {
    if (!visible) return
    const o = (old || []) as any[]
    if (o[3] === false) {
      // 刚打开弹窗：默认分类已经铺过，不需要再渲染
      return
    }
    void title
    void reporter
    void due
    refreshTemplateIfUntouched()
  },
)

/* ------------------------------------------------ 三方任务系统（docs/34） */
const tmsMeta = reactive<TmsTaskMeta>({ configured: false, enabled: false, can_sync: false, can_push: false, category_map_ready: true })
const tmsSyncVisible = ref(false)
const tmsResultVisible = ref(false)
const tmsSyncing = ref(false)
const tmsSyncMode = ref<'pull' | 'both'>('pull')
const tmsSyncStart = ref<string>('')
const tmsSyncEnd = ref<string>('')
const tmsResult = ref<TmsPullStats | null>(null)

async function loadTmsMeta() {
  try {
    const m = await getTmsTaskMeta()
    Object.assign(tmsMeta, m)
  } catch {
    tmsMeta.enabled = false
  }
}

function openTmsSync() {
  tmsSyncStart.value = ''
  tmsSyncEnd.value = ''
  tmsSyncMode.value = 'pull'
  tmsSyncVisible.value = true
}

async function doTmsSync() {
  tmsSyncing.value = true
  try {
    const payload: { mode: 'pull' | 'both'; start?: string; end?: string } = { mode: tmsSyncMode.value }
    if (tmsSyncStart.value) payload.start = tmsSyncStart.value
    if (tmsSyncEnd.value) payload.end = tmsSyncEnd.value
    const res = await syncTmsTasks(payload)
    tmsSyncVisible.value = false
    tmsResult.value = res
    tmsResultVisible.value = true
    if (!res.ok) ElMessage.warning(res.error || '同步失败')
  } catch {
    /* 拦截器已提示 */
  } finally {
    tmsSyncing.value = false
  }
}

const canViewTmsApiLog = computed(() => auth.has('log:view') || auth.has('tms:config'))

function goTmsApiLog(traceId: string) {
  tmsResultVisible.value = false
  router.push({ path: '/system/logs', query: { tab: 'tms', keyword: traceId } })
}

function closeTmsResult() {
  tmsResultVisible.value = false
  void loadTmsMeta()
  void load()
  void loadStats()
}

onMounted(async () => {
  void loadTmsMeta()
  void loadProjects() // 需求 4c：一次拉全量专项，填标题前缀映射 + 建单下拉
  if (route.query.view === 'group') viewMode.value = 'group'
  if (route.query.status) statusList.value = String(route.query.status).split(',')
  // 分类先拉：URL 里的分类筛选要靠它还原 cascader 的级联路径
  await loadCategories()
  restoreCategoryFilterFromQuery()
  await Promise.all([
    load(),
    loadStats(),
    (async () => {
      userOptionsAll.value = await fetchUserOptions()
      userOptions.value = userOptionsAll.value
    })(),
  ])
})
</script>

<style scoped lang="scss">
/* 排序控件（需求 1）：字段下拉 + 升降序切换 */
.sort-box { display: inline-flex; align-items: center; gap: 6px; }
/* 批量操作栏（需求 2）：勾选任务后出现，吸顶不遮挡表格 */
.batch-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  margin-bottom: 8px;
  border-radius: var(--dsj-radius);
  background: #eef3ff;
  border: 1px solid #d6e2ff;
  .batch-count { font-size: 13px; color: var(--dsj-text-1); margin-right: 4px; white-space: nowrap; }
  .batch-count b { color: var(--dsj-primary); font-size: 15px; }
  /* 状态 tag：固定宽度区间，内容变化时不撑动后面按钮 */
  .batch-tag { flex: 0 0 auto; min-width: 62px; justify-content: center; }
  /* 提示文案：**单行省略**，避免长短文案切换导致整行高度/宽度跳动 */
  .batch-hint {
    margin-left: auto;
    font-size: 12px;
    color: var(--dsj-text-3);
    max-width: 46%;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    min-width: 0;
    &.warn { color: var(--dsj-warning, #d97706); }
  }
}
/* 置顶列（需求 1）：列头图钉是"说明"，行内图钉才是开关 */
/* 尺寸口径：行内 15px / 列头 13px（第一版尺寸）；形状用 PinIcon 的标准图钉 */
.pin-head-wrap { display: inline-flex; align-items: center; justify-content: center; }
.pin-head { color: var(--dsj-text-3); font-size: 13px; cursor: help; }
.pin-btn-wrap {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 4px;
  cursor: pointer;
  transition: background 0.15s;
  &:hover { background: rgba(47, 107, 255, 0.08); }
}
.pin-btn {
  font-size: 15px;
  color: var(--dsj-text-4, #c0c4cc);
  transition: color 0.15s;
  /* 已置顶：实心蓝色，和描边的未置顶一眼可分 */
  &.on { color: var(--dsj-primary); }
}
.pager { display: flex; justify-content: flex-end; padding: 12px; }
.who { display: inline-flex; align-items: center; gap: 6px; min-width: 0; }
.avatars { display: flex; align-items: center; }
.avatars > * { margin-right: -4px; border: 1.5px solid #fff; }
.avatars .more { margin-left: 8px; font-size: 12px; }
.ai-flag { color: var(--dsj-success); vertical-align: -2px; margin-right: 4px; }
:deep(.row-overdue td) { background: #fffafa; }
.tpl-opt { display: flex; justify-content: space-between; gap: 12px; font-size: 13px; }
/* 级联选项：分类名（单行，超长省略）+ 可选说明。
 *
 * ⚠️ 踩坑记录（v1.13 ~ v1.15）——「任务分类显示超出弹窗」的完整成因链：
 * 1. 起初沿用 `.opt-row`（横向 space-between + `min-width:220px`），级联两列并排时被顶出去；
 * 2. 改成块级两行后仍用全局 `.opt-help`（`flex-shrink:0` + `nowrap`），长句无法收缩，
 *    面板被撑到 293px/列、两列约 710px，**超出建单弹窗 680px 约 160px**
 *    （实测：panel.right 1219 vs dialog.right 1060）；
 * 3. **关键**：级联列的宽度不由 CSS 的 `min-width` 决定，而由 `.el-cascader-node__label`
 *    的**最小内容宽度**决定 —— `nowrap` 的长句让最小宽度 = 整句长度，
 *    只改外层宽度完全无效（这正是前几轮修不掉的原因）。
 *
 * v1.15 定案：**建单弹窗不再显示分类说明**（用户明确要求，见模板注释）；
 * 筛选栏的说明保留，因此 `.co-help` 必须**允许换行**，否则会再次撑破面板。 */
.cascader-opt {
  display: block;
  width: 100%;
  min-width: 0;
  line-height: 1.35;
}
.cascader-opt .co-label {
  display: block;
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cascader-opt .co-help {
  display: block;
  font-size: 11px;
  line-height: 1.3;
  color: var(--dsj-text-3);
  /* 必须允许换行：nowrap 会让节点最小宽度 = 整句长度，把面板顶出弹窗 */
  white-space: normal;
  word-break: break-word;
}
/* 列表「任务分类」列：标签不换行、超长省略（分类路径可能较长） */
.cat-cell {
  max-width: 168px;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: middle;
}

/* ---------------- 分类统计 KPI 条（docs/22 §4.5.2） ----------------
 * F2 对齐铁律：这是「同一排的卡片」——卡片等高、文字基线对齐。
 *   · 外层 `.ckg-cards` 用 flex + `align-items: stretch`；
 *   · `.ck-card` 自己 `height:100%` + 纵向 `space-between`；
 *   · 名称行与每个数字行都给了最小行高，所以名称一行/两行都不会让同一排高低不齐。
 * 间距只靠 `gap`，卡片上不要再加 margin（否则第 2 张起会被 `.card + .card` 推下去）。
 */
.cat-kpi {
  margin-bottom: 12px;
  padding: 12px 14px;
}
.cat-kpi-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
  .ck-title { font-size: 13px; font-weight: 600; display: inline-flex; align-items: center; gap: 4px; }
  .ck-info { color: var(--dsj-text-3); cursor: help; }
  .ck-total { font-size: 12px; margin-left: auto; white-space: nowrap; }
}
.cat-kpi-group {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  & + & { margin-top: 10px; }
}
.ckg-label {
  flex: 0 0 auto;
  width: 96px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: 6px;
  font-size: 12px;
}
.ckg-cards {
  flex: 1;
  min-width: 0;
  display: grid;
  /* 固定 6 列：12 个分类正好两排，每排等高（不用 auto-fit 避免宽度变化时忽高忽低） */
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 8px;
  align-items: stretch;
}
.ck-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  height: 100%;
  min-height: 84px;
  padding: 8px 10px;
  border: 1px solid var(--dsj-border-soft);
  border-radius: var(--dsj-radius-sm);
  background: #fbfcfe;
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s, background 0.15s;
  &:hover { border-color: var(--dsj-primary); background: #fff; box-shadow: var(--dsj-shadow); }
  &.active { border-color: var(--dsj-primary); background: var(--dsj-primary-soft, #eef3ff); }
  /* 停用分类：灰显但照常统计（历史数据要能看见） */
  &.disabled { opacity: 0.72; background: #fafafa; }
}
.ck-name {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--dsj-text-1);
  line-height: 18px;
  min-height: 18px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  .ck-off { flex: 0 0 auto; transform: scale(0.9); transform-origin: left center; }
}
.ck-nums {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 6px;
}
.ck-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
  min-height: 18px;
  .ck-k { font-size: 11px; color: var(--dsj-text-3); }
  .ck-v { font-size: 14px; font-weight: 600; line-height: 18px; font-variant-numeric: tabular-nums; }
}
@media (max-width: 1280px) {
  .ckg-cards { grid-template-columns: repeat(4, minmax(0, 1fr)); }
}
@media (max-width: 900px) {
  .cat-kpi-group { flex-direction: column; }
  .ckg-label { width: auto; flex-direction: row; align-items: center; padding-top: 0; }
  .ckg-cards { grid-template-columns: repeat(3, minmax(0, 1fr)); width: 100%; }
}

/* ---------------- 建单：分类变量填空区（docs/22 §5.2 第 3 条） ---------------- */
.var-fill {
  width: 100%;
  margin-bottom: 6px;
  padding: 8px 10px;
  border: 1px dashed #c7d6ff;
  border-radius: var(--dsj-radius-sm);
  background: #f7f9ff;
}
.var-fill-title {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-weight: 500;
  color: var(--dsj-text-2);
  margin-bottom: 6px;
  .el-icon { color: var(--dsj-text-3); cursor: help; }
}
.var-fill-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
}
.var-fill-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.vf-label {
  font-size: 12px;
  color: var(--dsj-text-2);
  line-height: 16px;
  .req { color: var(--dsj-danger); margin-left: 2px; }
}

/* 建单：AI 起稿一行 */
.ai-draft-row {
  display: flex;
  gap: 8px;
  width: 100%;
  margin-bottom: 6px;
  .el-button { flex: 0 0 auto; }
}

/* 按人分组 */
.person-card { padding: 0; margin-bottom: 12px; overflow: hidden; }
.person-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  cursor: pointer;
  user-select: none;
  &:hover { background: #fafbfc; }
  .caret { color: var(--dsj-text-3); font-size: 12px; transition: transform 0.15s; }
  .pn { min-width: 0; }
  .pn .name { font-weight: 600; font-size: 14px; }
  .pn .sub { font-size: 12px; }
}
.pstats { display: flex; gap: 20px; margin-left: auto; }
.ps {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  .k { font-size: 12px; color: var(--dsj-text-3); }
  .v { font-size: 17px; font-weight: 600; line-height: 1.2; }
}
.load { width: 80px; }
.load-bar { height: 6px; border-radius: 3px; background: #eef1f6; overflow: hidden; }
.load-fill { height: 100%; border-radius: 3px; transition: width 0.3s; }
.person-body { padding: 0 12px 12px; }
.text-primary { color: var(--dsj-primary); }
@media (max-width: 900px) {
  .pstats { gap: 12px; }
  .load { display: none; }
}

.row-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

/* 附件缩略区（v1.8）：容器只负责占满整行、换行；
   单张附件的样式（64×64 缩略图 / `--lg` 徽标 / 两行文件名）全在 `AttachmentList` 里，
   原来这里那套 `.att-item / .att-doc / .att-meta / .att-name` 已随组件一起删掉（F10）。 */
.thumbs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  width: 100%;
  margin-top: 6px;
}

.assignee {
  font-size: 11px;
  line-height: 1.2;
}

.prog-cell {
  display: flex;
  align-items: center;
  gap: 6px;
}

.prog-bar {
  flex: 1;
  min-width: 0;
}

.prog-num {
  font-size: 11px;
  color: var(--el-text-color-secondary, #909399);
  width: 30px;
  text-align: right;
  flex: 0 0 auto;
}

.progress-cell {
  display: flex;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
  font-size: 12px;
}

.pg-actor {
  flex: 0 0 auto;
  color: var(--el-text-color-regular, #606266);
}

.pg-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--el-text-color-secondary, #909399);
}

/* 「最近进展」悬停详情（tooltip 是 body 级元素，样式需全局） */
.progress-tip {
  max-width: 320px;
}

.progress-tip .tip-wrap {
  line-height: 1.6;
}

.progress-tip .tip-head {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 4px;
}

.progress-tip .tip-actions {
  margin-bottom: 4px;
}

.progress-tip .tip-body {
  white-space: pre-wrap;
  word-break: break-word;
}
.proj-prefix { color: var(--dsj-primary); font-weight: 500; }

/* 任务列（单号 + 标题合并）：标题在上、单号小字在下，与「专项管理 → 专项任务」保持一致。
 * 纵向两行让列宽从「160 + 280」压到 300，右侧各列有更多空间（用户反馈列表太宽）。 */
.tk-cell {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.4;
}
.tk-title {
  display: block;
  font-weight: 500;
  min-width: 0;
}
.tk-no {
  display: block;
  font-size: 12px;
  color: var(--dsj-text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.drop-zone {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 8px 12px;
  border: 1px dashed var(--dsj-border);
  border-radius: var(--dsj-radius-sm);
  transition: border-color 0.15s, background-color 0.15s;

  &.is-dragover {
    border-color: var(--dsj-primary);
    background: rgba(47, 107, 255, 0.06);
    .drop-hint { color: var(--dsj-primary); font-weight: 500; }
  }
}
.drop-hint { font-size: 12px; color: var(--dsj-text-3); }

/* 任务分类级联下拉面板（popper 挂在 body 上，需要 :global 才能命中）。
 *
 * ⚠️⚠️ 踩过多次同一个坑，务必读完再改：
 *
 * 【病象】二级分类那一列的右侧有一条透明带，能透出后面的表单（"二级分类背景透明"）。
 *
 * 【真因】白色背景只画在 **popper（`.el-cascader__dropdown.el-popper`）** 上，
 * 而 `.el-cascader-panel` / `.el-cascader-menu` 自身背景是**透明**的。
 * Element Plus 的定位逻辑会给 popper 写**内联** `max-width`（这里 320px，跟随输入框宽度），
 * 而两列 panel 实际要 360px → panel 溢出 popper 10~50px，溢出部分没有白底 → 透出页面。
 *
 * 【解法】popper 宽度必须**跟随内容**（`max-content`），并用 `!important` 压掉内联
 * `max-width`；同时去掉自带 padding 与列宽限制，让白底完整包住两列。
 * **不要再给 popper / `.el-cascader-menu` 设 max-width 去“修”溢出**——那只会让裁切换个地方发生。
 *
 * 面板过宽的根因（长 description 撑爆节点最小内容宽度）已在上游解决：
 * 建单弹窗不显示分类说明；筛选栏的 `.co-help` 允许换行。 */
:global(.cat-cascader-popper) {
  /* 压掉 Element Plus 内联的 max-width（否则白底盖不住面板） */
  max-width: none !important;
  width: max-content !important;
  /* 去掉自带内边距，panel 贴边，白底与面板对齐 */
  padding: 0 !important;
}

/* 视口很窄时的兜底：只收窄 panel，不改变 popper 的盒子关系 */
:global(.cat-cascader-popper .el-cascader-panel) {
  max-width: calc(100vw - 32px);
}

:global(.cat-cascader-popper .el-cascader-menu__wrap) {
  max-height: 320px;
}

:global(.cat-cascader-popper .el-cascader-node) {
  height: auto;
  min-height: 38px;
  padding-top: 5px;
  padding-bottom: 5px;
  line-height: 1.35;
}

/* 选项内容必须撑满整行，背景色才不会被截断成"半透明块" */
:global(.cat-cascader-popper .el-cascader-node__label) {
  flex: 1;
  min-width: 0;
  padding: 0;
}
</style>
