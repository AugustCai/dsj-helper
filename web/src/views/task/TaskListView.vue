<template>
  <PageContainer title="任务列表" :sub="subTitle">
    <template #actions>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      <el-button :icon="Picture" v-has-perm="'task:create'" @click="imageVisible = true">从图片创建</el-button>
      <el-button type="primary" :icon="Plus" v-has-perm="'task:create'" @click="openCreate">新建任务</el-button>
    </template>

    <div class="toolbar">
      <!-- 范围切换（docs/19 v1.3）：默认「与我有关」，组长/管理员可切「全部」 -->
      <el-select v-model="scopeMode" style="width: 150px" @change="onScopeChange">
        <el-option label="与我有关" value="mine" />
        <el-option v-if="canSeeAll" label="全部任务" value="all" />
      </el-select>
      <!-- docs/18 §3.4：运维/专项的区分放在页面内（下拉筛选），默认「全部」 -->
      <el-select v-model="typeFilter" placeholder="任务类型" style="width: 140px" @change="onTypeChange">
        <el-option label="全部类型" value="all" />
        <el-option v-for="t in TASK_TYPES" :key="t.value" :label="t.label" :value="t.value">
          <div class="opt-row">
            <span>{{ t.label }}</span>
            <span class="opt-help">{{ t.help }}</span>
          </div>
        </el-option>
      </el-select>
      <el-select v-model="statusList" multiple collapse-tags clearable placeholder="状态（可多选）" style="width: 220px" @change="reload">
        <el-option v-for="s in TASK_STATUS" :key="s.value" :label="s.label" :value="s.value" />
      </el-select>
      <el-select v-model="query.priority" placeholder="优先级" clearable style="width: 150px" @change="reload">
        <el-option v-for="s in SEVERITY_OPTIONS" :key="s.value" :label="s.label" :value="s.value">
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
      <el-button :icon="Search" @click="reload">查询</el-button>
      <div class="spacer" />
      <el-radio-group v-model="viewMode" size="small" @change="onViewChange">
        <el-radio-button value="list"><el-icon style="margin-right: 4px"><List /></el-icon>列表</el-radio-button>
        <el-radio-button value="group"><el-icon style="margin-right: 4px"><User /></el-icon>按人分组</el-radio-button>
      </el-radio-group>
    </div>

    <!-- 骨架屏 -->
    <div v-if="firstLoading" class="card"><el-skeleton :rows="10" animated /></div>

    <!-- 列表视图 -->
    <div v-else-if="viewMode === 'list'" class="card" style="padding: 0">
      <el-table :data="displayRows" size="default" :row-class-name="rowClass" @row-click="goDetail">
        <el-table-column label="单号" width="160">
          <template #default="{ row }"><span class="mono text-2">{{ row.task_no }}</span></template>
        </el-table-column>
        <el-table-column label="标题" min-width="280" show-overflow-tooltip>
          <template #default="{ row }">
            <el-icon v-if="row.ai_generated" class="ai-flag" title="AI 生成初稿"><MagicStick /></el-icon>
            <span>{{ row.title }}</span>
          </template>
        </el-table-column>
        <el-table-column label="任务类型" width="96" align="center">
          <template #default="{ row }">
            <el-tooltip :content="taskTypeHelp(row.task_type)" placement="top">
              <el-tag size="small" :type="row.task_type === 'project' ? 'warning' : 'primary'" effect="plain">
                {{ row.task_type === 'project' ? '专项' : '运维' }}
              </el-tag>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="110">
          <template #default="{ row }"><TaskStatusTag :value="row.status" /></template>
        </el-table-column>
        <!-- 总体进度（docs/19 v1.1）：后端算好，这里只渲染 -->
        <el-table-column label="进度" width="132">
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
          <template #default="{ row }"><SeverityTag :value="row.priority" /></template>
        </el-table-column>
        <el-table-column label="反馈人" width="130" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.reporter?.name">
              {{ row.reporter.name }}
              <span v-if="row.reporter.org" class="text-3">· {{ row.reporter.org }}</span>
            </span>
            <span v-else class="text-3">—</span>
          </template>
        </el-table-column>
        <el-table-column label="接收/处理" width="130">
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
        <el-table-column label="实施人" width="128">
          <template #default="{ row }">
            <span v-if="row.assignee_name" class="who">
              <UserAvatar :name="row.assignee_name" :size="20" />
              <span class="ellipsis">{{ row.assignee_name }}</span>
            </span>
            <span v-else class="text-3">未派发</span>
          </template>
        </el-table-column>
        <!-- 最近进展（v1.4）：处理记录最后一条，悬停看详情 -->
        <el-table-column label="最近进展" min-width="180">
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
        <el-table-column label="协作者" width="110">
          <template #default="{ row }">
            <div v-if="row.members?.length" class="avatars">
              <UserAvatar v-for="m in row.members.slice(0, 3)" :key="m.id || m.user_id" :name="m.name || m.display_name" :size="20" />
              <span v-if="row.members.length > 3" class="text-3 more">+{{ row.members.length - 3 }}</span>
            </div>
            <span v-else class="text-3">—</span>
          </template>
        </el-table-column>
        <el-table-column label="截止日期" width="120">
          <template #default="{ row }">
            <span :class="{ 'text-danger': overdue(row) }">{{ fmtDate(row.due_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="更新时间" width="120">
          <template #default="{ row }"><RelativeTime :value="row.updated_at" /></template>
        </el-table-column>
        <!-- 操作列（docs/18 §14.2）：按当前状态动态显示主操作 -->
        <el-table-column label="操作" width="210" fixed="right">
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
              <el-dropdown trigger="click" @command="(cmd: string) => onMoreCommand(row, cmd)">
                <el-button size="small" text>更多</el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="detail">查看详情</el-dropdown-item>
                    <el-dropdown-item command="copy">复制链接</el-dropdown-item>
                    <el-dropdown-item v-if="row.status === 'received'" command="assign">派发（改人）</el-dropdown-item>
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
                <template #default="{ row }"><SeverityTag :value="row.priority" /></template>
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
      width="640px"
      top="6vh"
      @closed="resetCreate"
    >
      <!--
        表单顺序按「填资料时的思考逻辑」排列（docs/18 §13.4 修订）：
        ① 是什么类型 → ② 要说明什么（标题、优先级：最紧急的先说清楚）
        → ③ 谁报的问题（提出人、截止日期：来源与时限）→ ④ 问题具体是什么（描述、截图）
        → ⑤ 我怎么跟进（由我负责/指派、关联资源、协作者）
      -->
      <el-form ref="formRef" :model="createForm" :rules="rules" label-width="104px" label-position="right">

        <!-- ① 任务类型 -->
        <el-form-item label="任务类型">
          <el-radio-group v-model="createForm.task_type">
            <el-radio-button v-for="t in TASK_TYPES" :key="t.value" :value="t.value" :disabled="t.value === 'project' && projectDisabled">
              {{ t.label }}
            </el-radio-button>
          </el-radio-group>
          <div class="form-hint term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>{{ TASK_TYPES.find((t) => t.value === createForm.task_type)?.help }}</span>
          </div>
        </el-form-item>

        <!-- ② 标题 + 优先级（先讲清楚"什么事、多急"） -->
        <el-form-item label="标题" prop="title">
          <el-input v-model="createForm.title" placeholder="一句话描述问题，如：【数据异常】dws_order_daily 日增量骤降" maxlength="255" show-word-limit />
        </el-form-item>
        <el-form-item label="优先级" prop="priority">
          <el-radio-group v-model="createForm.priority">
            <el-radio-button v-for="p in SEVERITY_OPTIONS" :key="p.value" :value="p.value">{{ p.label }}</el-radio-button>
          </el-radio-group>
          <div class="form-hint term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>{{ SEVERITY_HELP[createForm.priority] }}</span>
          </div>
        </el-form-item>

        <!-- ============ 运维任务：结构化表单 ============ -->
        <template v-if="createForm.task_type === 'ops'">
          <!-- ③ 谁报的问题 + 什么时候要 -->
          <el-form-item label="提出人" prop="reporter_name">
            <el-input v-model="createForm.reporter_name" placeholder="任意输入，如「张伟」；三方人员无需系统账号" maxlength="64" />
            <div class="form-hint term-hint">反馈人可以是系统外人员（业务方/供应商），直接填写姓名即可</div>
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
            <el-input v-model="createForm.problem" type="textarea" :rows="4" placeholder="纯文本描述问题现象，不需要写 Markdown" maxlength="5000" show-word-limit />
          </el-form-item>
          <!-- 问题描述附件（v1.8）：不再只限图片，图片可预览、其它格式可下载 -->
          <el-form-item label="问题描述附件">
            <el-upload :show-file-list="false" :auto-upload="false" multiple :on-change="onPickProblemFile as any">
              <el-button size="small" :icon="Paperclip" :loading="uploadingProblem">
                上传附件（最多 10 个，{{ createForm.file_ids.length }}/10）
              </el-button>
            </el-upload>
            <div class="form-hint term-hint">截图、日志、导出的明细都可以附上；图片支持在线查看，其它格式可下载</div>
            <div v-if="problemAttachments.length" class="thumbs">
              <div v-for="(f, i) in problemAttachments" :key="f.id" class="att-item">
                <AuthImage
                  v-if="f.is_image"
                  :file-id="f.id"
                  :preview-i-ds="previewIdList"
                  :preview-start="i"
                  fit="cover"
                  cls="thumb"
                />
                <el-icon v-else class="att-doc"><Document /></el-icon>
                <div class="att-meta">
                  <a class="att-name" href="javascript:void(0)" @click="onOpenAttachment(f)">{{ f.name }}</a>
                  <el-button size="small" text type="danger" :icon="Close" @click="removeAttachment(i)" />
                </div>
              </div>
            </div>
          </el-form-item>

          <!-- ⑤ 我怎么跟进 -->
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
        </template>

        <!-- ============ 专项任务：沿用模板 + Markdown（§15） ============ -->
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
          <el-form-item label="任务模板" prop="template_code">
            <el-select v-model="createForm.template_code" style="width: 100%">
              <el-option v-for="t in templates" :key="t.code" :label="t.name || t.label || t.code" :value="t.code">
                <div class="tpl-opt">
                  <span>{{ t.name || t.label || t.code }}</span>
                  <span class="text-3">{{ t.description || '' }}</span>
                </div>
              </el-option>
            </el-select>
          </el-form-item>
          <el-form-item label="说明">
            <el-input v-model="createForm.description" type="textarea" :rows="3" placeholder="补充说明（可选，AI 生成初稿时会作为上下文）" />
          </el-form-item>
          <el-form-item label="AI 生成初稿">
            <el-switch v-model="createForm.ai_generate" />
            <span class="text-3" style="margin-left: 8px">AI 不可用时后端自动降级为定式模板</span>
          </el-form-item>
        </template>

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
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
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
  </PageContainer>
</template>

<script setup lang="ts">
import { ArrowDown, ArrowRight, Close, Document, InfoFilled, List, MagicStick, Paperclip, Picture, Plus, Refresh, Search, User } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type UploadFile } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { get, post, upload, downloadFile } from '@/api/http'
import { fetchUserOptions, type UserOption } from '@/api/users'
import AuthImage from '@/components/common/AuthImage.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import SeverityTag from '@/components/common/SeverityTag.vue'
import TaskStatusTag from '@/components/common/TaskStatusTag.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import AddProgressDialog from '@/components/task/AddProgressDialog.vue'
import ImageTaskDialog from '@/views/task/ImageTaskDialog.vue'

import { useAuthStore } from '@/stores/auth'
import { SEVERITY_HELP, SEVERITY_OPTIONS, TASK_ACTIVE_STATUSES, TASK_STATUS, TASK_TYPES } from '@/utils/constants'
import { dueText, fmtDate, fmtTime, isOverdue } from '@/utils/format'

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
const canSeeAll = computed(() => auth.isAdmin || auth.has('task:edit'))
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
const typeFilter = ref<'all' | 'ops' | 'project'>((route.query.type as any) || 'all')
/** 本期 project 类型无数据时置灰（§3.4）：有数据后自动可点 */
const projectDisabled = ref(false)
const groupFilter = ref<'all' | 'active' | 'overdue'>('all')
const collapseAll = ref(false)
const collapsedKeys = ref<Set<string>>(new Set())

const userOptions = ref<UserOption[]>([])
const userOptionsAll = ref<UserOption[]>([])
const userLoading = ref(false)
const resourceOptions = ref<{ id: number; label: string }[]>([])
const resLoading = ref(false)
const templates = ref<any[]>([])

const creating = ref(false)
const createVisible = ref(false)
const imageVisible = ref(false)
const formRef = ref()
const createForm = reactive<any>({
  task_type: 'ops',
  title: '',
  template_code: '',
  priority: 'P2',
  owner_id: undefined,
  collaborator_ids: [],
  resource_id: undefined,
  due_at: defaultDueAt(),
  description: '',
  ai_generate: true,
  // docs/18（D5 / D10 / §13.4）
  reporter_name: '',
  receive_by_self: true,
  assignee_id: undefined,
  problem: '',
  file_ids: [] as number[],
})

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
    title: [{ required: true, message: '请输入标题', trigger: 'blur' }],
    priority: [{ required: true, message: '请选择优先级', trigger: 'change' }],
    // 运维任务结构化字段必填（docs/18 §13.4）
    reporter_name: isOps ? [{ required: true, message: '请填写提出人', trigger: 'blur' }] : [],
    problem: isOps ? [{ required: true, message: '请填写问题描述', trigger: 'blur' }] : [],
    due_at: isOps ? [{ required: true, message: '请选择截止时间', trigger: 'change' }] : [],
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
    if (typeFilter.value !== 'all') params.task_type = typeFilter.value
    if (query.reporter_name) params.reporter_name = query.reporter_name
    if (query.my_role) params.my_role = query.my_role
    if (scopeMode.value === 'mine') params.mine = true
    const res = await get<any>('/tasks', params).catch(() => ({ items: [], total: 0 }))
    rows.value = res.items || []
    total.value = res.total || 0
    // 本期「专项任务」无数据时置灰（§3.4）；一旦拉到 project 数据就放开
    if ((res.items || []).some((r: TaskRow) => r.task_type === 'project')) projectDisabled.value = false
  } finally {
    loading.value = false
    firstLoading.value = false
  }
}

function onTypeChange() {
  router.replace({ query: { ...route.query, type: typeFilter.value === 'all' ? undefined : typeFilter.value } })
  reload()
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
      return { code: 'assign', label: '派发' }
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
  openFlowDialog(row, cmd)
}

async function copyLink(row: any) {
  const url = `${location.origin}${location.pathname}#/task/${row.id}`
  try {
    await navigator.clipboard.writeText(url)
    ElMessage.success('链接已复制（内部协作链接，对方需登录且有权限）')
  } catch {
    ElMessage.warning(url)
  }
}

/* ------------------------------------------------ 行内流转弹窗（图省事复用 AddProgressDialog） */
const flowDialog = reactive({ visible: false, url: '', title: '', placeholder: '', field: 'content' as 'content' | 'summary' | 'reason', required: true })

function openFlowDialog(row: any, kind: string) {
  const base = `/tasks/${row.id}`
  const map: Record<string, { url: string; title: string; placeholder: string; field: 'content' | 'summary' | 'reason'; required: boolean }> = {
    progress: { url: `${base}/progress`, title: '添加处理记录', placeholder: '同步进展，不改变状态', field: 'content', required: true },
    submit: { url: `${base}/submit`, title: '提交完成', placeholder: '说明本次处理做了什么、结果如何（必填）', field: 'summary', required: true },
    reject: { url: `${base}/reject`, title: '打回（退回接收人处理）', placeholder: '填写打回备注：哪里不符合要求、需要怎么改（必填）', field: 'reason', required: true },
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
function openCreate() {
  createVisible.value = true
  if (!createForm.template_code && templates.value.length) createForm.template_code = templates.value[0].code
}

function resetCreate() {
  formRef.value?.clearValidate?.()
  Object.assign(createForm, {
    task_type: 'ops',
    title: '',
    template_code: '',
    priority: 'P2',
    owner_id: undefined,
    collaborator_ids: [],
    resource_id: undefined,
    due_at: defaultDueAt(),
    description: '',
    ai_generate: true,
    reporter_name: '',
    receive_by_self: true,
    assignee_id: undefined,
    problem: '',
    file_ids: [],
  })
  problemAttachments.value = []
}

/* ------------------------------------------------ 问题描述附件（v1.8）
 * ⚠️ 缩略图**不能**用 `<el-image :src="/api/v1/files/N">` 直连：文件接口要 Bearer token，
 * 浏览器发 `<img>` 请求不带 token → 401 → 看起来就是「上传图片失败」。
 * 统一走 `AuthImage`（axios 取 blob 再预览）与 `downloadFile()`。
 */
interface Attachment {
  id: number
  name: string
  size?: number | null
  is_image: boolean
}
const problemAttachments = ref<Attachment[]>([])
const uploadingProblem = ref(false)
const MAX_ATTACHMENTS = 10
/** 可预览的图片 id 列表（供 AuthImage 左右切换） */
const previewIdList = computed(() => problemAttachments.value.filter((f) => f.is_image).map((f) => f.id))

async function onPickProblemFile(file: UploadFile) {
  if (!file.raw) return
  if (createForm.file_ids.length >= MAX_ATTACHMENTS) {
    ElMessage.warning(`最多 ${MAX_ATTACHMENTS} 个附件`)
    return
  }
  uploadingProblem.value = true
  try {
    const res = await upload<{ id: number; filename?: string; size?: number; is_image?: boolean }>('/files', file.raw)
    createForm.file_ids.push(res.id)
    problemAttachments.value.push({
      id: res.id,
      name: res.filename || file.name,
      size: res.size ?? file.size,
      is_image: res.is_image ?? /^image\//.test(file.raw.type),
    })
  } catch {
    // http.ts 已 toast
  } finally {
    uploadingProblem.value = false
  }
}

function removeAttachment(i: number) {
  const f = problemAttachments.value[i]
  if (!f) return
  problemAttachments.value.splice(i, 1)
  createForm.file_ids = createForm.file_ids.filter((id: number) => id !== f.id)
}

/** 图片 → 预览由 AuthImage 负责；其它格式 → 下载 */
async function onOpenAttachment(f: Attachment) {
  if (f.is_image) return
  await downloadFile(f.id, f.name)
}

async function doCreate() {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return
  creating.value = true
  try {
    const isOps = createForm.task_type === 'ops'
    const payload: Record<string, unknown> = {
      title: createForm.title,
      task_type: createForm.task_type,
      priority: createForm.priority,
      collaborator_ids: createForm.collaborator_ids?.length ? createForm.collaborator_ids : undefined,
      resource_id: createForm.resource_id || undefined,
      due_at: dueAtToIso(createForm.due_at),
    }
    if (isOps) {
      // docs/18 §13.4：运维任务结构化字段（无 Markdown）
      payload.reporter_name = createForm.reporter_name?.trim() || ''
      payload.description = createForm.problem?.trim() || undefined
      payload.receive_by_self = createForm.receive_by_self
      payload.assignee_id = createForm.receive_by_self ? createForm.assignee_id || undefined : undefined
      payload.file_ids = createForm.file_ids
    } else {
      payload.template_code = createForm.template_code || undefined
      payload.ai_generate = createForm.ai_generate
      payload.description = createForm.description || undefined
    }
    const res = await post<any>('/tasks', payload)
    createVisible.value = false
    ElMessage.success(res?.ai_generated ? '任务已创建，AI 初稿已生成' : '任务已创建')
    if (res?.id) router.push(`/task/${res.id}`)
    else load()
  } catch {
    /* 拦截器已提示 */
  } finally {
    creating.value = false
  }
}

onMounted(async () => {
  if (route.query.view === 'group') viewMode.value = 'group'
  if (route.query.status) statusList.value = String(route.query.status).split(',')
  await Promise.all([
    load(),
    (async () => {
      templates.value = await get<any>('/task-templates', undefined, true)
        .then((r: any) => (Array.isArray(r) ? r : r?.items || []))
        .catch(() => [])
      createForm.template_code = templates.value[0]?.code || 'inspect_handling'
    })(),
    (async () => {
      userOptionsAll.value = await fetchUserOptions()
      userOptions.value = userOptionsAll.value
    })(),
  ])
})
</script>

<style scoped lang="scss">
.pager { display: flex; justify-content: flex-end; padding: 12px; }
.who { display: inline-flex; align-items: center; gap: 6px; min-width: 0; }
.avatars { display: flex; align-items: center; }
.avatars > * { margin-right: -4px; border: 1.5px solid #fff; }
.avatars .more { margin-left: 8px; font-size: 12px; }
.ai-flag { color: var(--dsj-success); vertical-align: -2px; margin-right: 4px; }
:deep(.row-overdue td) { background: #fffafa; }
.tpl-opt { display: flex; justify-content: space-between; gap: 12px; font-size: 13px; }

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

.thumbs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  width: 100%;
  margin-top: 6px;
}

.thumb {
  width: 64px;
  height: 64px;
  border-radius: 4px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
}

/* 附件条目（v1.8）：图片显缩略图，其它格式显文件名 */
.att-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 88px;
}

.att-doc {
  width: 64px;
  height: 64px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 26px;
  color: var(--el-text-color-secondary, #909399);
  background: var(--el-fill-color-lighter, #fafafa);
  border-radius: 4px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
}

.att-meta {
  display: flex;
  align-items: center;
  gap: 2px;
  min-width: 0;
}

.att-name {
  flex: 1;
  min-width: 0;
  font-size: 11px;
  color: var(--el-color-primary, #2f6bff);
  text-decoration: none;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.att-name:hover {
  text-decoration: underline;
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
</style>
