<template>
  <!--
    运维任务详情（docs/18 §13.2 / D13）
    与专项任务的关键差异：**没有 Markdown 正文、没有编辑锁**；
    内容 = 基本信息 + 协作与责任人 + 问题描述（含附件）+ 实施步骤 + 处理记录时间线 + 按状态显示的操作区。
    第 13 轮：处理记录附件由「截图」改为「附件（≤20，任意类型）」；新增「协作与责任人」卡片、
    标题/优先级修改入口、停止 / 挂起 / 恢复（docs/24）。
  -->
  <div class="ops-detail">
    <!-- 顶部 -->
    <div class="head">
      <span class="mono text-3">{{ task.task_no }}</span>
      <el-tag size="small" type="primary" effect="plain">运维任务</el-tag>
      <TaskStatusTag :value="task.status" />
      <el-tooltip :content="TASK_PRIORITY_HELP[task.priority] || '优先级'" placement="top">
        <span class="prio-wrap">
          <SeverityTag :value="task.priority" kind="task" />
          <!-- 优先级只能升级（第 13 轮需求 3）：低→中→高，降级被后端 422 拒绝 -->
          <el-button
            v-if="canEditMeta && upgradeTargets.length > 1 && task.status !== 'closed'"
            class="prio-up"
            size="small"
            text
            :icon="Top"
            :loading="busy === 'priority'"
            @click="openPriorityDialog"
          >
            升级
          </el-button>
        </span>
      </el-tooltip>
      <el-tag v-if="task.source === 'alert'" size="small" type="warning" effect="plain">来自预警</el-tag>
      <el-tag v-else-if="task.source === 'ai'" size="small" type="success" effect="plain">来自图片识别</el-tag>
      <span class="spacer" />
      <el-button size="small" :icon="Refresh" :loading="refreshing" @click="reload">刷新</el-button>
      <el-button size="small" :icon="Share" v-has-perm="'task:share'" @click="emit('share')">分享</el-button>
      <!-- 「更多」下拉（次级操作不占主视觉）：运维任务 → 专项任务转换（docs/22 §4.6） -->
      <el-dropdown v-if="canConvertToProject" trigger="click" @command="onMoreCommand">
        <el-button size="small" :icon="MoreFilled" />
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="convert-to-project">
              <el-icon><Switch /></el-icon>转为专项任务
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>

    <h1 class="title">
      <span class="title-text">{{ displayTitle }}</span>
      <!-- 标题可改（第 13 轮需求 2）：只有能编辑任务的人看到笔形入口；已关闭任务不可改 -->
      <el-tooltip v-if="canEditMeta" v-bind="TOOLTIP_DELAY" :content="titleEditHint" placement="top">
        <span class="title-edit-wrap">
          <el-button class="title-edit" text :icon="EditPen" :disabled="task.status === 'closed'" @click="openTitleDialog">
            改标题
          </el-button>
        </span>
      </el-tooltip>
    </h1>

    <!-- 挂起横幅（第 13 轮需求 5）：挂起中的任务在详情页顶部明确告知原因与恢复方式 -->
    <el-alert v-if="task.status === 'suspended'" type="warning" :closable="false" show-icon class="suspend-banner">
      <template #title>
        任务已挂起<template v-if="task.suspended_by_name">（{{ task.suspended_by_name }}）</template>
        <template v-if="task.suspended_at">：{{ fmtTime(task.suspended_at) }}</template>
      </template>
      <div class="sb-body">
        <span v-if="suspendReasonText">原因：{{ suspendReasonText }}</span>
        <span v-else>挂起期间不能添加处理记录；恢复后任务回到挂起前的状态。</span>
      </div>
    </el-alert>

    <!-- 总体进度（docs/19 v1.1）：后端算好，前端只渲染 -->
    <div class="progress-bar-wrap">
      <div class="pb-head">
        <span class="pb-stage">{{ task.progress_info?.stage || '—' }}</span>
        <span class="pb-percent">{{ task.progress_info?.percent ?? 0 }}%</span>
        <span v-if="task.progress_info?.subtask_total" class="text-3 pb-sub">
          子任务 {{ task.progress_info.subtask_done }}/{{ task.progress_info.subtask_total }}
        </span>
      </div>
      <el-progress
        :percentage="task.progress_info?.percent ?? 0"
        :stroke-width="8"
        :show-text="false"
        :status="task.status === 'closed' ? 'success' : undefined"
      />
    </div>

    <!-- 流程图（§5）：判定全部由后端算，前端只渲染 -->
    <div class="card flow-card">
      <TaskFlowChart :flow="task.flow" :task-id="task.id" :subtask-stats="task.subtasks?.stats" @step-click="onStepClick" />
    </div>

    <!--
      单列纵向排布（docs/19 v1.2）：原来左右两列等宽，会出现「问题描述长 → 右边空一大片；
      子任务多 → 左边空一大片」的阅读断层。改为按阅读顺序从上到下流动，宽度吃满。
    -->
    <div class="stack">
      <div class="card">
          <div class="card-title">基本信息</div>
          <el-descriptions :column="3" size="small" border>
            <!-- 谁报的 / 什么时候报的 -->
            <el-descriptions-item label="提出人">
              {{ task.reporter?.name || task.reporter_name || '未记录' }}
              <span v-if="task.reporter?.org" class="text-3">（{{ task.reporter.org }}）</span>
            </el-descriptions-item>
            <el-descriptions-item label="提出时间">{{ fmtTime(task.created_at) }}</el-descriptions-item>

            <!-- 责任与实施：责任人=接收人，实施人=被派发的处理人 -->
            <el-descriptions-item label="责任人">
              <el-tooltip v-bind="TOOLTIP_DELAY" content="认领问题并最终确认关闭" placement="top">
                <span :class="{ 'text-3': !task.received_by_name }">{{ task.received_by_name || '待接收' }}</span>
              </el-tooltip>
            </el-descriptions-item>
            <el-descriptions-item label="接收时间">{{ fmtTime(task.received_at) }}</el-descriptions-item>
            <el-descriptions-item label="实施人">
              <el-tooltip v-bind="TOOLTIP_DELAY" content="负责实施的人；未派发时由责任人自办" placement="top">
                <span :class="{ 'text-3': !task.assignee_name }">{{ task.assignee_name || '未派发' }}</span>
              </el-tooltip>
            </el-descriptions-item>
            <el-descriptions-item label="实际完成时间">
              <!-- 闭环后取确认时间；待确认时显示提交时间并标注 -->
              <template v-if="task.confirmed_at">{{ fmtTime(task.confirmed_at) }}</template>
              <span v-else-if="task.submitted_at" class="text-3">{{ fmtTime(task.submitted_at) }}（待确认）</span>
              <span v-else class="text-3">未完成</span>
            </el-descriptions-item>

            <!-- 时限与质量 -->
            <el-descriptions-item label="截止日期">
              <span :class="{ danger: overdue }">{{ task.due_at ? fmtDate(task.due_at) : '未设置' }}</span>
              <el-tag v-if="overdue" size="small" type="danger" effect="plain" style="margin-left: 6px">已超期</el-tag>
              <el-link
                v-if="canEditMeta && task.status !== 'closed'"
                type="primary"
                :underline="false"
                class="meta-edit"
                @click="openDueDialog"
              >修改</el-link>
            </el-descriptions-item>
            <el-descriptions-item label="打回次数">{{ task.rejected_count || 0 }}</el-descriptions-item>

            <!-- 来源与关联 -->
            <el-descriptions-item label="来源">{{ sourceLabel(task.source) }}</el-descriptions-item>
            <!--
              任务分类（docs/22 §5.2）：显示「运维任务 / 数据接入」完整路径。
              为什么不是 `template_code`：模板已并入任务分类，用户要看的是"这是哪一类工作"，不是内部编码。
            -->
            <el-descriptions-item label="任务分类">
              <span v-if="task.category_path || task.category_name">{{ task.category_path || task.category_name }}</span>
              <span v-else class="text-3">未设置</span>
              <el-link
                v-if="canEditMeta && task.status !== 'closed'"
                type="primary"
                :underline="false"
                class="meta-edit"
                @click="requestCategoryEdit"
              >修改</el-link>
            </el-descriptions-item>
            <el-descriptions-item v-if="task.resource_name" label="关联资源">{{ task.resource_name }}</el-descriptions-item>
            <el-descriptions-item v-if="task.alert_no" label="关联预警">{{ task.alert_no }}</el-descriptions-item>
            <!-- 归属专项（v1.17）：两类任务流程已统一，专项任务在这里显示它属于哪个专项 -->
            <el-descriptions-item v-if="task.project_id" label="所属专项">
              <router-link v-if="canSeeProjects" :to="`/project/${task.project_id}`" class="proj-link">
                {{ projectNameOf }}
              </router-link>
              <span v-else>{{ projectNameOf }}</span>
            </el-descriptions-item>
        </el-descriptions>
      </div>

      <!--
        协作与责任人（第 13 轮需求 2）。
        用户原话：「任务的协作者没有显示到详情，而且目前没法改协作人」——
        这里把**协作者**（可编辑）与**责任人/处理人/创建人/主责人**（只读）分两排展示：
        协作者 = 被拉进来一起看/一起干的人；责任人 = 对这张单的最终结果负责的人。
        以前详情页完全没有协作人，只能在列表页看头像，也根本没有任何修改入口。
      -->
      <div class="card">
        <div class="card-title">
          协作与责任人
          <el-button
            v-if="membersEditable"
            size="small"
            type="primary"
            plain
            :icon="User"
            style="margin-left: 8px"
            @click="openMemberDialog"
          >
            编辑协作人
          </el-button>
        </div>

        <div class="member-block">
          <span class="mb-label">责任人</span>
          <div class="mb-chips">
            <el-tooltip
              v-for="r in responsibleList"
              :key="`${r.role}-${r.user_id}`"
              v-bind="TOOLTIP_DELAY"
              :content="responsibleHelp(r)"
              placement="top"
            >
              <span class="mb-chip" :class="`mb-chip--${r.role}`">
                <UserAvatar :name="r.name" :size="18" />
                <span class="chip-name">{{ r.name }}</span>
                <span class="chip-role">{{ r.label }}</span>
              </span>
            </el-tooltip>
          </div>
        </div>

        <div class="member-block">
          <span class="mb-label">协作人</span>
          <div v-if="collaborators.length" class="mb-chips">
            <el-tag v-for="m in collaborators" :key="m.user_id" size="small" effect="plain" class="collab-tag">
              <UserAvatar :name="m.name" :size="16" class="tag-av" />
              {{ m.name }}
              <span v-if="m.is_owner" class="tag-role">主责人</span>
            </el-tag>
          </div>
          <span v-else class="text-3 mb-empty">暂无协作人{{ membersEditable ? '，点右上「编辑协作人」添加' : '' }}</span>
        </div>
      </div>

      <div class="card">
        <!-- 问题描述：可编辑 + 可加附件（docs/19 v1.1） -->
        <TaskProblemCard
          :task-id="task.id"
          :content="problemText"
          :files="task.screenshots || []"
          :can-edit="canManageSubtasks"
          :review="task.review"
          @changed="emit('updated', { reason: 'silent' })"
        />
      </div>

      <div v-if="reminderVisible" class="card warn-card">
        <el-icon><BellFilled /></el-icon>
        任务已提交处理结果超过 {{ remindDays }} 天仍未确认，系统已自动通知组长兜底。请尽快「确认完成」或「打回」。
      </div>

      <div class="card">
        <TaskSubtaskPanel
          :task-id="task.id"
          :task-status="task.status"
          :can-manage="canManageSubtasks"
          :me-id="meId"
          :initial-items="task.subtasks?.items"
          :initial-stats="task.subtasks?.stats"
          @changed="emit('updated')"
        />
      </div>

      <div class="card">
        <div class="card-title">
          处理记录
          <el-button
            v-if="canAddProgress"
            size="small"
            type="primary"
            plain
            :icon="Plus"
            style="margin-left: 8px"
            @click="openDialog('progress')"
          >
            添加处理记录
          </el-button>
        </div>
        <TaskProgressList :items="task.progress || []" />
      </div>

      <!-- 三方任务系统（TMS，docs/34）：总开关关闭（tms.enabled=false）或未关联时同步按钮一律不渲染 -->
      <div v-if="tmsInfo" class="card tms-card">
        <div class="card-title">
          三方系统（TMS）
          <template v-if="tmsInfo.enabled && auth.has('task:tms_sync')">
            <el-button
              v-if="tmsInfo.can_push"
              size="small"
              type="primary"
              plain
              :loading="busy === 'tms'"
              style="margin-left: 8px"
              @click="doTmsSync('local')"
            >
              {{ tmsInfo.linked ? '同步到三方系统' : '同步到三方系统（创建并关联）' }}
            </el-button>
            <el-button v-if="tmsInfo.can_resolve" size="small" plain :loading="busy === 'tms'" @click="doTmsSync('remote')">按三方覆盖</el-button>
            <el-button v-if="tmsInfo.linked" size="small" :loading="busy === 'tms-refresh'" @click="doTmsRefresh">刷新三方状态</el-button>
            <el-button v-if="tmsInfo.state === 'missing'" size="small" type="warning" plain :loading="busy === 'tms'" @click="doTmsSync('recreate')">解除关联并重新创建</el-button>
          </template>
        </div>
        <div v-if="!tmsInfo.enabled" class="term-hint">三方对接未开启（开启后可在 系统设置 → 工作任务 配置；当前同步入口已屏蔽）。</div>
        <template v-else>
          <div v-if="tmsInfo.linked" class="tms-info-row">
            <el-tag size="small" type="primary" effect="plain">TMS #{{ tmsInfo.tms_task_id }}</el-tag>
            <el-tag v-if="tmsInfo.tms_status" size="small" effect="plain">三方状态：{{ tmsInfo.tms_status_label || tmsInfo.tms_status }}</el-tag>
            <el-tag v-if="tmsInfo.tms_progress_percent != null" size="small" type="info" effect="plain">三方进度 {{ tmsInfo.tms_progress_percent }}%</el-tag>
            <span v-if="tmsInfo.synced_at" class="term-hint">最近同步：{{ fmtTime(tmsInfo.synced_at) }}</span>
          </div>
          <div v-else class="term-hint">未关联三方任务。<template v-if="tmsInfo.can_push_reason">（{{ tmsInfo.can_push_reason }}）</template></div>
          <div v-if="tmsInfo.pending_local_change" class="term-hint">本地有未同步到三方的修改，可点「同步到三方系统」。</div>
          <div v-if="tmsInfo.error" class="text-danger tms-error">{{ tmsInfo.error }}</div>
        </template>
      </div>
    </div>

    <!-- 操作区（按当前状态显示，§13.2）
         ⚠️ 第 13 轮补充：**所有会写处理记录的动作都走同一个「说明 + 附件」弹窗**
         （接收 / 接收并处理 / 开始处理 / 派发 / 提交完成 / 确认完成 / 打回 / 重新打开 /
         撤销 / 停止 / 挂起 / 恢复）。原来接收、开始、确认、恢复是直接 POST，导致这些动作
         永远带不了附件 —— 后端其实一直收 `file_ids`，是前端没给上传入口。
         「附件要能挂到这一步的处理记录上」比"少点一次"重要得多。 -->
    <div class="action-bar">
      <template v-if="task.status === 'pending_receive'">
        <el-button type="primary" @click="openDialog('receive')">接收</el-button>
        <el-button @click="openDialog('receive_and_start')">接收并开始处理</el-button>
        <el-button v-if="isCreator" text type="danger" @click="openDialog('cancel')">撤销（误报）</el-button>
      </template>

      <template v-else-if="task.status === 'received'">
        <el-button type="primary" :disabled="hasSubtasks" @click="openAssignDialog">派发</el-button>
        <el-button @click="openDialog('start')">我开始处理</el-button>
        <el-tooltip v-if="hasSubtasks" v-bind="TOOLTIP_DELAY" content="已有实施步骤：实施人请在下方「实施步骤」里逐个指派" placement="top">
          <span class="text-3">已有实施步骤，请在步骤里指派</span>
        </el-tooltip>
      </template>

      <template v-else-if="task.status === 'assigned'">
        <el-button type="primary" @click="openDialog('start')">开始处理</el-button>
      </template>

      <template v-else-if="task.status === 'processing'">
        <el-button v-if="canSubmit" type="primary" @click="openDialog('submit')">提交完成</el-button>
        <el-button :icon="Plus" @click="openDialog('progress')">添加处理记录</el-button>
      </template>

      <template v-else-if="task.status === 'resolved'">
        <template v-if="canConfirm">
          <el-button type="primary" @click="openDialog('confirm')">确认完成</el-button>
          <el-button type="danger" plain @click="openDialog('reject')">打回</el-button>
        </template>
        <span v-else class="text-3">等待负责人确认</span>
      </template>

      <template v-else-if="task.status === 'suspended'">
        <el-button
          v-if="resumeAllowed"
          type="primary"
          :icon="VideoPlay"
          @click="openDialog('resume')"
        >
          恢复任务
        </el-button>
        <span v-else class="text-3">{{ capability('resume').reason || '任务已挂起' }}</span>
      </template>

      <template v-else-if="task.status === 'closed'">
        <span class="text-3">
          任务已关闭<template v-if="task.stop_reason === 'stop'">（停止）</template
          ><template v-else-if="task.confirmed_at">（{{ fmtTime(task.confirmed_at) }} 确认）</template>
        </span>
        <el-button @click="openDialog('reopen')">重新打开</el-button>
      </template>

      <!--
        催办（第 18 轮）：仅任务负责人可见（后端 `urge.is_responsible`，业务层同样只允许负责人）；
        可用性（状态 / 今日是否已催办 / 是否有可通知对象 / 负责人判定）全部来自后端 `task.urge`。
        每个任务每天只能催办一次，手动与系统 08:00 超期自动催办共用额度。
      -->
      <el-tooltip
        v-if="urgeVisible"
        v-bind="TOOLTIP_DELAY"
        :content="urgeTooltip"
        placement="top"
      >
        <span class="btn-wrap">
          <el-button :icon="Bell" :disabled="!urgeAllowed" :loading="busy === 'urge'" @click="doUrge">
            {{ urgeToday ? '今日已催办' : '催办' }}
          </el-button>
        </span>
      </el-tooltip>

      <!--
        挂起 / 停止（第 13 轮需求 4、5）：**放在所有状态之后**统一渲染，
        避免在每个 status 分支里重复一遍。显隐/可用性完全由后端 `task.actions` 决定
        （`actions.suspend.allowed` / `actions.stop.allowed`），前端不自己猜资格。
      -->
      <template v-if="task.status !== 'closed'">
        <el-tooltip
          v-if="suspendVisible"
          v-bind="TOOLTIP_DELAY"
          :content="capability('suspend').allowed ? '先把任务暂停（等外部条件/等人），列表里自动排到最后，可随时恢复' : capability('suspend').reason"
          placement="top"
        >
          <span class="btn-wrap">
            <el-button :icon="VideoPause" :disabled="!capability('suspend').allowed" @click="openDialog('suspend')">
              挂起
            </el-button>
          </span>
        </el-tooltip>
        <el-tooltip
          v-if="stopVisible"
          v-bind="TOOLTIP_DELAY"
          :content="capability('stop').allowed ? '直接关闭任务（不需要确认）。用于误报、重复单、需求取消等' : capability('stop').reason"
          placement="top"
        >
          <span class="btn-wrap">
            <el-button type="danger" plain :icon="CircleClose" :disabled="!capability('stop').allowed" @click="openDialog('stop')">
              停止任务
            </el-button>
          </span>
        </el-tooltip>
      </template>

      <span class="text-3 action-hint">{{ actionHint }}</span>
    </div>

    <!-- 派发弹窗 -->
    <el-dialog v-model="assignVisible" title="派发任务" width="480px" append-to-body :before-close="assignGuard.beforeClose">
      <el-form label-width="88px">
        <el-form-item label="处理人" required>
          <el-select v-model="assignForm.assignee_id" filterable placeholder="选择处理人" style="width: 100%">
            <el-option v-for="u in userOptions" :key="u.id" :label="u.display_name" :value="u.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="截止日期">
          <el-date-picker
            v-model="assignForm.due_at"
            type="date"
            format="YYYY-MM-DD"
            value-format="YYYY-MM-DD"
            style="width: 100%"
            placeholder="可选，默认不变"
          />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="assignForm.content" type="textarea" :rows="3" placeholder="可填写派发说明；截图可直接 Ctrl+V 粘贴" @paste="onAssignPaste" />
        </el-form-item>
        <!-- 派发附件：统一走 `AttachmentUploader`（点选 + 拖拽 + 上限 10，第 14 轮） -->
        <el-form-item label="附件">
          <AttachmentUploader
            ref="assignUploaderRef"
            v-model="assignFileIds"
            :files="assignFiles"
            :limit="ATTACHMENT_LIMIT.task"
            variant="thumb"
            hint="可点选 / 拖拽上传；截图也可以直接在说明框里 Ctrl+V 粘贴"
            @update:files="(v) => (assignFiles = v)"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="assignGuard.requestClose()">取消</el-button>
        <el-button type="primary" :loading="busy === 'assign'" @click="doAssign">确认派发</el-button>
      </template>
    </el-dialog>

    <!-- 通用「说明 + 附件」弹窗：**所有流程动作共用**（接收/开始/派发/提交/确认/打回/重开/撤销/停止/挂起/恢复） -->
    <AddProgressDialog
      v-model="dialogVisible"
      :url="dialogMeta.url"
      :title="dialogMeta.title"
      :placeholder="dialogMeta.placeholder"
      :field="dialogMeta.field"
      :required="dialogMeta.required"
      :label="dialogMeta.label"
      :confirm-text="dialogMeta.confirmText"
      :extra="dialogMeta.extra"
      :hint="dialogMeta.hint"
      @done="onDialogDone"
    />

    <!--
      运维任务 → 专项任务：两步确认（docs/22 §4.6）
      ① 选目标专项分类（选分类即决定 task_type，没有「任务类型」开关）
      ② DangerConfirm 二次确认（v1.17：仅改分类，流程/状态/正文/记录均不变，可改回）
    -->
    <el-dialog v-model="convertVisible" title="转为专项任务" width="520px" append-to-body :close-on-click-modal="false" :before-close="convertGuard.beforeClose">
      <el-alert type="info" :closable="false" show-icon class="mb-12" title="转换只改「任务分类」，流程、状态、正文与处理记录全部保持原样。" />
      <el-form label-width="88px">
        <el-form-item label="当前分类">
          <span class="text-2">{{ task.category_path || task.category_name || '未设置' }}</span>
        </el-form-item>
        <el-form-item label="目标分类" required>
          <el-select
            v-model="convertCategoryId"
            filterable
            placeholder="选择专项任务分类"
            :loading="categoryLoading"
            style="width: 100%"
          >
            <el-option v-for="c in projectCategories" :key="c.id" :label="c.name" :value="c.id">
              <div class="cat-opt">
                <span>{{ c.name }}</span>
                <span v-if="c.description" class="co-help">{{ c.description }}</span>
              </div>
            </el-option>
          </el-select>
          <div class="form-hint term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>转换后流程与运维任务一致（同为 7 态闭环），仅分类语义变为「专项任务」；可随时改回</span>
          </div>
        </el-form-item>
        <!--
          所属专项（用户反馈"转换专项任务没法选专项"）：
          `project_id` 与 `task_type` 正交，转换后可以把任务**同时**挂进某个专项。
          可选——不选则只是分类变为专项任务、不归属任何专项。
        -->
        <el-form-item label="所属专项">
          <el-select
            v-model="convertProjectId"
            filterable
            clearable
            :loading="projLoading"
            :placeholder="projectOptions.length ? '可选：转换后归属哪个专项' : '暂无可用专项'"
            :disabled="!projectOptions.length"
            style="width: 100%"
          >
            <el-option v-for="p in projectOptions" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
          <div class="form-hint term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>留空 = 不归属任何专项；选好后该任务会出现在该专项的任务列表里</span>
          </div>
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="convertNote" type="textarea" :rows="2" maxlength="200" show-word-limit placeholder="可选：记录为什么转成专项任务" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="convertGuard.requestClose()">取消</el-button>
        <el-button type="danger" :disabled="!convertCategoryId" @click="askConvertConfirm">下一步</el-button>
      </template>
    </el-dialog>

    <DangerConfirm
      v-model="convertConfirmVisible"
      title="确认转为专项任务？"
      :message="convertConfirmText"
      warning="转换只改分类语义，流程与状态不受影响。"
      confirm-text="确认转换"
      :loading="converting"
      @confirm="doConvert"
    />

    <!-- 改标题（第 13 轮需求 2） -->
    <el-dialog v-model="titleDialogVisible" title="修改任务标题" width="520px" append-to-body :before-close="titleGuard.beforeClose">
      <el-form label-width="72px" @submit.prevent>
        <el-form-item label="标题" required>
          <el-input
            v-model="titleDraft"
            maxlength="255"
            show-word-limit
            placeholder="一句话说清这件事，例如：交易库主从延迟超过 30 秒"
            @keyup.enter="saveTitle"
          />
        </el-form-item>
      </el-form>
      <div class="form-hint">
        <el-icon><InfoFilled /></el-icon>
        <span>改名会通知相关人（责任人 / 处理人 / 创建人 / 协作人），并在处理记录里留痕。</span>
      </div>
      <template #footer>
        <el-button @click="titleGuard.requestClose()">取消</el-button>
        <el-button type="primary" :loading="busy === 'title'" @click="saveTitle">保存</el-button>
      </template>
    </el-dialog>

    <!-- 升优先级（第 13 轮需求 3）：只列「同级或更高」，降级选项直接不出现 -->
    <el-dialog v-model="priorityDialogVisible" title="升级任务优先级" width="520px" append-to-body :before-close="priorityGuard.beforeClose">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        class="mb-12"
        title="优先级只能升级、不能降级：已承诺的紧急度不能事后悄悄撤回。若这件事已不紧急，请用「停止任务」或「挂起」。"
      />
      <el-form label-width="88px">
        <el-form-item label="当前优先级">
          <SeverityTag :value="task.priority" kind="task" />
          <span class="text-3 ml-8">{{ TASK_PRIORITY_HELP[task.priority] || '' }}</span>
        </el-form-item>
        <el-form-item label="升级为" required>
          <el-radio-group v-model="priorityDraft" class="prio-options">
            <el-radio
              v-for="opt in upgradeTargets.filter((p) => p !== task.priority)"
              :key="opt"
              :value="opt"
              border
            >
              {{ TASK_PRIORITY_OPTIONS.find((o) => o.value === opt)?.label || opt }}
            </el-radio>
          </el-radio-group>
          <div v-if="!upgradeTargets.filter((p) => p !== task.priority).length" class="text-3 form-hint">
            已是最高优先级「高」，无法再升级
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="priorityGuard.requestClose()">取消</el-button>
        <el-button
          type="primary"
          :loading="busy === 'priority'"
          :disabled="!priorityDraft || priorityDraft === task.priority"
          @click="savePriority"
        >
          确认升级
        </el-button>
      </template>
    </el-dialog>

    <!-- 修改截止日期（任务详情页基本信息里「截止日期」旁的修改入口） -->
    <el-dialog v-model="dueDialogVisible" title="修改截止日期" width="440px" append-to-body>
      <el-form label-width="96px" @submit.prevent>
        <el-form-item label="当前截止日期">
          <span :class="{ 'text-3': !task.due_at }">{{ task.due_at ? fmtDate(task.due_at) : '未设置' }}</span>
        </el-form-item>
        <el-form-item label="新截止日期" required>
          <el-date-picker
            v-model="dueDraft"
            type="date"
            format="YYYY-MM-DD"
            value-format="YYYY-MM-DD"
            placeholder="选择截止日期"
            style="width: 100%"
          />
        </el-form-item>
      </el-form>
      <div class="form-hint">
        <el-icon><InfoFilled /></el-icon>
        <span>截止日期按当日 23:59（北京时间）生效；修改会写入处理记录与审计日志。</span>
      </div>
      <template #footer>
        <el-button @click="dueDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="busy === 'due'" :disabled="!dueDraft" @click="saveDueDate">保存</el-button>
      </template>
    </el-dialog>

    <!--
      编辑协作人（第 13 轮加入；第 16 轮改造语义）。
      **第 16 轮的口径**：协作者 = 当前干活的人，由**子任务指派权威决定**。
      因此这里显示两类、且只有两类可分别操作：
      - 「来自步骤指派」：只读，标灰 + 不可移除（要移出请去改派他的步骤，否则会被自动加回来）；
      - 「手动添加」：可移除。
      新加的人走「添加协作人」选择框。
    -->
    <el-dialog v-model="memberDialogVisible" title="编辑协作人" width="600px" append-to-body :before-close="memberGuard.beforeClose" @open="loadMemberCandidates">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        class="mb-12"
        title="协作人 = 当前干活的人，由子任务的指派自动决定。"
        description="被指派到任何实施步骤的人会自动成为协作者（改派后自动移出）。这里只补充「不干活但要跟进的旁观者」。"
      />

      <el-form label-width="88px">
        <!-- ① 来自步骤指派：只读 -->
        <el-form-item label="步骤指派">
          <div v-if="memberFromSubtask.length" class="member-source-list">
            <el-tag v-for="m in memberFromSubtask" :key="m.user_id" size="small" type="primary" effect="plain" class="member-source-tag">
              <UserAvatar :name="m.name" :size="16" class="tag-av" />
              {{ m.name }}
            </el-tag>
            <div class="form-hint term-hint">
              <el-icon><InfoFilled /></el-icon>
              <span>由实施步骤自动带入、<b>不可在此移除</b>；要减少请到「实施步骤」里改派</span>
            </div>
          </div>
          <span v-else class="text-3">暂无（还没有指派任何实施步骤）</span>
        </el-form-item>

        <!-- ② 手动添加的旁观者：可移除；主责人只读展示（后端自动保留、不可移除） -->
        <el-form-item label="手动添加">
          <div v-if="memberManual.length || memberOwner" class="member-source-list">
            <el-tag v-if="memberOwner" size="small" type="info" effect="plain" class="member-source-tag">
              <UserAvatar :name="memberOwner.name" :size="16" class="tag-av" />
              {{ memberOwner.name }}
              <span class="tag-role">主责人</span>
            </el-tag>
            <el-tag
              v-for="m in memberManual"
              :key="m.user_id"
              size="small"
              type="info"
              effect="plain"
              closable
              class="member-source-tag"
              @close="removeManualMember(m.user_id)"
            >
              <UserAvatar :name="m.name" :size="16" class="tag-av" />
              {{ m.name }}
            </el-tag>
          </div>
          <span v-else class="text-3">暂无</span>
        </el-form-item>

        <!-- ③ 新增旁观者 -->
        <el-form-item label="添加协作人">
          <el-select
            v-model="memberToAdd"
            multiple
            filterable
            clearable
            :loading="memberLoading"
            :placeholder="`选择要补充的旁观者（已选 ${memberManual.length + memberFromSubtask.length}/${memberMax}）`"
            style="width: 100%"
          >
            <el-option v-for="u in memberAddCandidates" :key="u.id" :label="u.display_name" :value="u.id">
              <div class="opt">
                <UserAvatar :name="u.display_name" :size="18" />
                <span>{{ u.display_name }}</span>
                <span class="text-3 opt-org">{{ u.org_name || u.username || '' }}</span>
              </div>
            </el-option>
          </el-select>
          <div class="form-hint term-hint">
            <el-icon><InfoFilled /></el-icon>
            <span>主责人 {{ ownerName || '（无）' }} 会被自动保留；新增的人会收到通知，被移除的人也会收到「已移出任务」。</span>
          </div>
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="memberGuard.requestClose()">取消</el-button>
        <el-button type="primary" :loading="busy === 'member'" @click="saveMembers">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import {
  Bell,
  BellFilled,
  CircleClose,
  EditPen,
  InfoFilled,
  MoreFilled,
  Plus,
  Refresh,
  Share,
  Switch,
  Top,
  User,
  VideoPause,
  VideoPlay,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { patch, post, put } from '@/api/http'
import { refreshTmsTask, syncTmsTask } from '@/api/tms'
import { listAllProjects, taskTitleWithProject, type ProjectNameMap } from '@/api/project'
import { listTaskCategories, type TaskCategory } from '@/api/taskCategory'
import { fetchUserOptions, type UserOption } from '@/api/users'
import { useAuthStore } from '@/stores/auth'
import AddProgressDialog from '@/components/task/AddProgressDialog.vue'
import AttachmentList, { type AttachmentFile } from '@/components/task/AttachmentList.vue'
import AttachmentUploader from '@/components/task/AttachmentUploader.vue'
import DangerConfirm from '@/components/common/DangerConfirm.vue'
import SeverityTag from '@/components/common/SeverityTag.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import TaskFlowChart, { type FlowStep } from '@/components/task/TaskFlowChart.vue'
import TaskProblemCard from '@/components/task/TaskProblemCard.vue'
import TaskProgressList from '@/components/task/TaskProgressList.vue'
import TaskSubtaskPanel from '@/components/task/TaskSubtaskPanel.vue'
import {
  ATTACHMENT_LIMIT,
  TASK_PRIORITY_HELP,
  TASK_PRIORITY_OPTIONS,
  isPriorityUpgrade,
  upgradeablePriorities,
} from '@/utils/constants'
import { fmtDate, fmtTime } from '@/utils/format'
import { extractClipboardImages } from '@/utils/pasteImage'
import { TOOLTIP_DELAY } from '@/utils/tooltip'
import { useUnsavedGuard } from '@/utils/unsavedGuard'

const props = withDefaults(
  defineProps<{
    task: Record<string, any>
    meId?: number
    isAdmin?: boolean
    refreshing?: boolean
    /** 需求 4c：`project_id → 专项名` 映射（任务接口不带专项名，由父页面进页面时拉一次） */
    projectNames?: ProjectNameMap | null
    /**
     * 是否持有 `task:meta_edit`（变更分类 / 转为专项任务同一个操作码，由父页面 `auth.has()` 判定）。
     * 权限码只有一处口径（后端 `permission_def.py`），组件里不重复判断角色。
     */
    canMetaEdit?: boolean
  }>(),
  { meId: undefined, isAdmin: false, refreshing: false, projectNames: null, canMetaEdit: false },
)
const emit = defineEmits<{
  (e: 'updated', payload?: unknown): void
  (e: 'share'): void
  (e: 'step-click', step: FlowStep): void
  /** 已成功转为专项任务：父页面据此重新拉详情（`task_type` 变了要切到 Markdown 分支） */
  (e: 'converted'): void
  /** 请求修改任务分类：由父页面弹出分类选择弹窗（完整分类级联 + 所属专项） */
  (e: 'edit-category'): void
}>()

/**
 * 需求 4c：有归属专项时标题显示为「【专项名】原标题」。
 *
 * **只在展示层加前缀**，`task.title`（数据库里的原始标题）保持不变；
 * 后端若直接在任务对象里带了 `project_name` 则优先用它，省掉一次映射查找。
 */
const displayTitle = computed(() =>
  taskTitleWithProject(props.task?.title, props.task?.project_id, props.projectNames, props.task?.project_name),
)

/**
 * 归属专项名（v1.17 基本信息里的「所属专项」）。
 * 优先用后端直接带的 `project_name`，否则查父页面传入的 `projectNames` 映射，
 * 都取不到时兜底「专项 #id」——**不要显示空白**，否则用户以为没归属。
 */
const projectNameOf = computed(() => {
  const t = props.task
  if (!t?.project_id) return ''
  return (
    (t.project_name as string) ||
    props.projectNames?.get(Number(t.project_id)) ||
    `专项 #${t.project_id}`
  )
})

/** 有没有专项菜单权限：有才把专项名做成可点链接，否则纯文本（避免点进去 403） */
const canSeeProjects = computed(() => auth.hasPage('proj.list'))

const auth = useAuthStore()

const busy = ref('')

/* ------------------------------------------------ 三方任务系统（TMS，docs/34） */
const tmsInfo = computed(() => (props.task?.tms as Record<string, any> | undefined) || null)

async function doTmsSync(resolve: 'local' | 'remote' = 'local') {
  if (!props.task?.id) return
  const linked = !!tmsInfo.value?.linked
  const tip = resolve === 'remote'
    ? '将用三方系统的字段覆盖本地任务（标题/分类/优先级/负责人/截止时间/需求描述），确定继续？'
    : resolve === 'recreate'
      ? '将解除与当前三方任务的关联，并在三方系统重新创建一个任务，确定继续？'
      : linked
        ? '将把本地任务当前信息更新到三方任务系统（TMS），确定继续？'
        : '将在三方任务系统（TMS）创建任务并关联，确定继续？'
  try {
    await ElMessageBox.confirm(tip, '同步到三方系统', { type: 'warning', confirmButtonText: '确定同步', cancelButtonText: '取消' })
  } catch {
    return
  }
  busy.value = 'tms'
  try {
    const payload = resolve === 'local' ? {} : { resolve }
    const res = await syncTmsTask(props.task.id, payload)
    if (res?.ok) {
      ElMessage.success(`已同步到三方系统${res.tms_task_id ? `（TMS #${res.tms_task_id}）` : ''}`)
      emit('updated')
    } else {
      ElMessage.warning(res?.error || '同步失败')
      emit('updated')
    }
  } catch {
    /* 拦截器已提示 */
  } finally {
    busy.value = ''
  }
}

async function doTmsRefresh() {
  if (!props.task?.id) return
  busy.value = 'tms-refresh'
  try {
    const res = await refreshTmsTask(props.task.id)
    if (res?.ok) {
      const extra = res.progress_added ? `，新增三方进度 ${res.progress_added} 条` : ''
      ElMessage.success(`已刷新三方状态${extra}`)
      emit('updated')
    } else {
      ElMessage.warning(res?.error || '刷新失败')
      emit('updated')
    }
  } catch {
    /* 拦截器已提示 */
  } finally {
    busy.value = ''
  }
}
const dialogVisible = ref(false)
const assignForm = reactive<{ assignee_id: number | null; due_at: string | null; content: string }>({
  assignee_id: null,
  due_at: null,
  content: '',
})

/**
 * 派发附件（第 14 轮：统一走 `AttachmentUploader`）。
 * 本组件只保留「已选附件」这一份状态，上传/拖拽/上限/预览全部交给组件。
 */
const assignFiles = ref<AttachmentFile[]>([])
const assignFileIds = ref<number[]>([])
/** 派发附件上传器（说明框粘贴截图时调 `uploadFiles`） */
const assignUploaderRef = ref<InstanceType<typeof AttachmentUploader> | null>(null)

/** 派发说明框粘贴图片 → 直接上传进派发附件；纯文本粘贴不拦截 */
function onAssignPaste(evt: ClipboardEvent) {
  const picked = extractClipboardImages(evt)
  if (!picked.length || !assignUploaderRef.value) return
  evt.preventDefault()
  void assignUploaderRef.value.uploadFiles(picked).then((n) => {
    if (n > 0) ElMessage.success(`已粘贴并上传 ${n} 张图片到附件`)
  })
}
/** 派发弹窗未保存保护（与「新建运维任务」一致） */
const assignGuard = useUnsavedGuard({
  label: '派发任务',
  snapshot: () => ({
    assignee_id: assignForm.assignee_id,
    due_at: assignForm.due_at,
    content: assignForm.content,
    file_ids: [...assignFileIds.value],
  }),
})
const assignVisible = assignGuard.visible

/** 打开派发弹窗时重置上一次的残留（附件/说明不该跨次带入） */
function openAssignDialog() {
  assignForm.assignee_id = null
  assignForm.due_at = null
  assignForm.content = ''
  assignFiles.value = []
  assignFileIds.value = []
  assignVisible.value = true
  void assignGuard.markClean()
}

const task = computed(() => props.task)
const userOptions = ref<UserOption[]>([])

onMounted(async () => {
  userOptions.value = await fetchUserOptions()
})

/* ==================================================================== 协作与责任人（第 13 轮需求 2）
 * 数据来源：详情接口 `task.members_detail`（后端 `service.member_overview()`）：
 * - `collaborators[]`：`task_member` 里的协作者（可编辑）；
 * - `responsible[]`  ：责任人 / 处理人 / 创建人 / 主责人（只读，流程身份）；
 * - `can_edit` / `max`。
 * 老接口没有这个字段时退化为 `task.members`（列表页那份扁平数据），保证不白屏。
 */
const membersDetail = computed<any>(() => {
  const d = task.value?.members_detail
  if (d && typeof d === 'object') return d
  return { collaborators: task.value?.members || [], responsible: [], can_edit: false, max: 50 }
})
const collaborators = computed<any[]>(() => membersDetail.value?.collaborators || [])
const responsibleList = computed<any[]>(() => membersDetail.value?.responsible || [])
const memberMax = computed(() => Number(membersDetail.value?.max || 50))
/** 能否编辑协作人 = 后端判定 × 前端页面权限（`task:member`） —— 双闸门，两边都要过 */
const membersEditable = computed(() => Boolean(membersDetail.value?.can_edit) && auth.has('task:member'))
const ownerName = computed(() => {
  const owner = responsibleList.value.find((r: any) => r.role === 'owner')
  return owner?.name || task.value?.owner_name || ''
})

function responsibleHelp(r: any) {
  const map: Record<string, string> = {
    received_by: '责任人（接收人）：认领这张单、负责最终确认关闭 / 停止的人',
    assignee: '处理人：被指派负责实施的人；有实施步骤时以步骤指派为准',
    created_by: '创建人：录入这张单的人，可直接撤销 / 停止',
    owner: '主责人：任务归属人（列表按它归属可见范围）',
  }
  return map[r.role] || r.label || ''
}

/**
 * 编辑协作人（第 16 轮改造）。
 *
 * 后端 `members_detail.collaborators[].from_subtask` 标出每个人是"被派了步骤"还是"手动加的"：
 * - **来自步骤指派**：只读，不可在此移除 —— 手动删掉也会在下次改步骤时被自动加回来；
 * - **手动添加**：可以移除。
 *
 * 提交仍走 `PUT /members` 的整体设置：传 `手动添加的人 + 本次新增的人`
 * （步骤派生的人由后端自行保留，传不传都不影响，这里不传以免混淆）。
 */
/** 本次要保留/新增的「手动旁观者」id（步骤派生的人不在其中） */
const memberManualIds = ref<number[]>([])
/** 选择框里刚挑中、尚未提交的新增人 */
const memberToAdd = ref<number[]>([])
/** 编辑协作人弹窗未保存保护 */
const memberGuard = useUnsavedGuard({
  label: '编辑协作人',
  snapshot: () => ({ manual_ids: [...memberManualIds.value], to_add: [...memberToAdd.value] }),
})
const memberDialogVisible = memberGuard.visible
const memberCandidates = ref<UserOption[]>([])
const memberLoading = ref(false)

/** 来自步骤指派的协作者（只读展示） */
const memberFromSubtask = computed<any[]>(() => collaborators.value.filter((m: any) => m.from_subtask))

/** 主责人（只读展示：后端自动保留，不可在「编辑协作人」里移除） */
const memberOwner = computed<any | null>(
  () => collaborators.value.find((m: any) => m.is_owner && !m.from_subtask) || null,
)

/** 手动添加的协作者（可移除）—— 初始集合来自后端，用户移除后同步收窄（不含主责人） */
const memberManual = computed<any[]>(() =>
  collaborators.value.filter(
    (m: any) =>
      !m.from_subtask && !m.is_owner && memberManualIds.value.includes(Number(m.user_id)),
  ),
)

/** 下拉候选：排除已在协作者里的人 */
const memberAddCandidates = computed(() => {
  const taken = new Set([
    ...collaborators.value.map((m: any) => Number(m.user_id)),
    ...memberToAdd.value,
  ])
  return memberCandidates.value.filter((u) => !taken.has(u.id))
})

function openMemberDialog() {
  // 只装"手动"的那部分（不含主责人）；步骤派生的人不进入可编辑集合（后端会自行保留）
  memberManualIds.value = collaborators.value
    .filter((m: any) => !m.from_subtask && !m.is_owner)
    .map((m: any) => Number(m.user_id))
    .filter(Boolean)
  memberToAdd.value = []
  memberDialogVisible.value = true
  void memberGuard.markClean()
}

/** 从"手动添加"里移除一个（提交后才真正生效） */
function removeManualMember(uid: number) {
  memberManualIds.value = memberManualIds.value.filter((x) => x !== uid)
}

async function loadMemberCandidates() {
  memberLoading.value = true
  try {
    if (!memberCandidates.value.length) memberCandidates.value = await fetchUserOptions()
  } finally {
    memberLoading.value = false
  }
}

async function saveMembers() {
  busy.value = 'member'
  try {
    // 步骤派生的协作者也一并回传：后端已按"不可在此移除"保留它们，这里再显式带上，
    // 避免"只想加一个协作人，原来的协作人却被整体设置删掉"（本 bug 的回归保障）
    const derivedIds = memberFromSubtask.value.map((m: any) => Number(m.user_id)).filter(Boolean)
    const ids = [...new Set([...derivedIds, ...memberManualIds.value, ...memberToAdd.value])]
    await put(`/tasks/${task.value.id}/members`, { user_ids: ids })
    ElMessage.success('协作人已更新')
    memberGuard.closeSilently()
    memberToAdd.value = []
    emit('updated')
  } catch {
    /* http.ts 已 toast */
  } finally {
    busy.value = ''
  }
}

/* ==================================================================== 改标题（第 13 轮需求 2） */
const canEditMeta = computed(() => Boolean(props.canMetaEdit))
const titleDraft = ref('')
/** 改标题弹窗未保存保护 */
const titleGuard = useUnsavedGuard({
  label: '修改任务标题',
  snapshot: () => ({ title: titleDraft.value }),
})
const titleDialogVisible = titleGuard.visible

/** 标题为何不能改（给按钮的 tooltip；空串表示可改） */
const titleEditHint = computed(() => {
  if (task.value?.status === 'closed') return '任务已关闭，如需修改请先「重新打开」'
  return '修改标题（会通知相关人并留痕）'
})

function openTitleDialog() {
  if (task.value?.status === 'closed') {
    ElMessage.warning('任务已关闭，如需修改请先「重新打开」')
    return
  }
  titleDraft.value = task.value?.title || ''
  titleDialogVisible.value = true
  void titleGuard.markClean()
}

async function saveTitle() {
  const text = (titleDraft.value || '').trim()
  if (!text) {
    ElMessage.warning('标题不能为空')
    return
  }
  if (text === (task.value?.title || '')) {
    titleDialogVisible.value = false
    return
  }
  busy.value = 'title'
  try {
    await patch(`/tasks/${task.value.id}`, { title: text })
    ElMessage.success('标题已修改')
    titleGuard.closeSilently()
    emit('updated')
  } catch {
    /* http.ts 已 toast */
  } finally {
    busy.value = ''
  }
}

/* ==================================================================== 升优先级（第 13 轮需求 3）
 * **只能升级**：`upgradeTargets` 只含"同级或更高"，降级选项根本不出现在界面上；
 * 后端仍会 422 `PRIORITY_DOWNGRADE`（前端预判不替代后端裁决）。
 */
const priorityDraft = ref('')
/** 升级优先级弹窗未保存保护 */
const priorityGuard = useUnsavedGuard({
  label: '升级任务优先级',
  snapshot: () => ({ priority: priorityDraft.value }),
})
const priorityDialogVisible = priorityGuard.visible
const upgradeTargets = computed<string[]>(() => upgradeablePriorities(task.value?.priority))

function openPriorityDialog() {
  const candidates = upgradeTargets.value.filter((p) => p !== task.value?.priority)
  if (!candidates.length) {
    ElMessage.info('已是最高优先级「高」，无需升级')
    return
  }
  priorityDraft.value = candidates[0]
  priorityDialogVisible.value = true
  void priorityGuard.markClean()
}

async function savePriority() {
  const to = priorityDraft.value
  if (!to || to === task.value?.priority) return
  if (!isPriorityUpgrade(task.value?.priority, to)) {
    ElMessage.warning('优先级只能升级，不能降级')
    return
  }
  busy.value = 'priority'
  try {
    await patch(`/tasks/${task.value.id}`, { priority: to })
    ElMessage.success(`优先级已升级为「${TASK_PRIORITY_OPTIONS.find((o) => o.value === to)?.label || to}」`)
    priorityGuard.closeSilently()
    emit('updated')
  } catch {
    /* http.ts 已 toast；后端 422 PRIORITY_DOWNGRADE 的 message 会直接显示 */
  } finally {
    busy.value = ''
  }
}

/* ==================================================================== 挂起 / 恢复 / 停止（第 13 轮需求 4、5）
 * **资格判定全部来自后端 `task.actions`**（`service.task_action_capability`），
 * 与 `flow.flow_stop/flow_suspend/flow_resume` 是同一个函数 —— 前端不自己推资格，
 * 避免"按钮能点但 403"或"能操作却灰掉"。
 */
function capability(key: 'stop' | 'suspend' | 'resume'): { allowed: boolean; reason: string } {
  const a = task.value?.actions?.[key]
  if (!a || typeof a !== 'object') {
    // 老后端没有 actions 字段：退化为"能编辑就能操作"，不至于把入口整体藏掉
    return { allowed: Boolean(canEditMeta.value) && key !== 'resume', reason: '' }
  }
  return { allowed: Boolean(a.allowed), reason: String(a.reason || '') }
}

/** 挂起入口：非闭环且不是"待确认"（活已干完只剩确认）才显示 */
const suspendVisible = computed(() => ['pending_receive', 'received', 'assigned', 'processing'].includes(task.value?.status || ''))
/** 停止入口：非闭环都显示（后端会再判资格与状态） */
const stopVisible = computed(() => Boolean(task.value?.status) && task.value.status !== 'closed')
const resumeAllowed = computed(() => capability('resume').allowed)

/* ==================================================================== 催办（第 18 轮）
 * 规则：只能任务负责人催办；每任务每天 1 次（手动与系统 08:00 自动催办共用 `task_urge_log` 唯一键）。
 * 显隐/可用性/原因均由后端 `task.urge` 下发（`urge_brief`），前端不自己推资格。
 */
const urgeInfo = computed<any>(() => task.value?.urge || {})
const urgeVisible = computed(() => Boolean(urgeInfo.value?.is_responsible) && auth.has('task:urge'))
const urgeAllowed = computed(() => Boolean(urgeInfo.value?.allowed))
const urgeToday = computed(() => Boolean(urgeInfo.value?.today))
const urgeTooltip = computed(() => {
  if (urgeAllowed.value) return '催办任务相关人员（处理人、协作人、步骤实施人），每个任务每天只能催办一次'
  return urgeInfo.value?.reason || '当前不可催办'
})

async function doUrge() {
  if (!urgeAllowed.value) {
    if (urgeInfo.value?.reason) ElMessage.warning(urgeInfo.value.reason)
    return
  }
  const count = Number(urgeInfo.value?.recipient_count || 0)
  try {
    await ElMessageBox.confirm(
      `将通知本任务的处理人、协作人、步骤实施人，共 ${count} 人；每个任务每天只能催办一次。`,
      '催办任务',
      { confirmButtonText: '确认催办', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  busy.value = 'urge'
  try {
    const res = await post<any>(`/tasks/${task.value.id}/urge`)
    ElMessage.success(`已催办，已通知 ${Number(res?.notified_count || 0)} 人`)
    emit('updated', { reason: 'silent' })
  } catch {
    /* http.ts 已 toast（409 今日已催办 / 403 仅负责人可催办等） */
  } finally {
    busy.value = ''
  }
}

/** 挂起原因（从处理记录里取最近一条 suspend 的说明，显示在顶部横幅） */
const suspendReasonText = computed(() => {
  const recs = (task.value?.progress || []).filter((r: any) => r.action === 'suspend')
  const last = recs[recs.length - 1]
  return last?.content || ''
})

const remindDays = computed(() => Number(task.value?.flow?.steps?.find((s: any) => s.key === 'confirm')?.detail?.remind_days || 7))

const reminderVisible = computed(() => {
  const confirm = (task.value?.flow?.steps || []).find((s: any) => s.key === 'confirm')
  return Boolean(task.value?.status === 'resolved' && confirm?.detail?.overdue_reminder)
})

const overdue = computed(() => {
  if (!task.value?.due_at || ['closed'].includes(task.value?.status)) return false
  return new Date(task.value.due_at).getTime() < Date.now()
})

/** 问题描述：建单时的纯文本（来自首条 process 记录或 content_md 兼容字段） */
/**
 * 「问题描述」文本（docs/19 v1.6）。
 *
 * ⚠️ **必须以 `content_md` 为准**。历史实现是"先取第一条 process 处理记录、没有再回退 content_md"，
 * 结果 AI 拆分子任务会写一条「【实施步骤】…」的 process 记录 → 第二天进来问题描述就变成了那条记录的内容，
 * 看起来像"AI 拆分把问题描述改掉了"（实际 DB 没变，是**显示层串了**）。
 * 只有 `content_md` 真的为空时，才回退到处理记录（兼容极早期只把问题写进记录的数据）。
 */
const problemText = computed(() => {
  const content = (task.value?.content_md || '').trim()
  if (content) return content
  const first = (task.value?.progress || []).find((r: any) => r.action === 'process')
  return (first?.content || '').trim()
})

const isCreator = computed(() => props.meId != null && task.value?.created_by === props.meId)

/** 谁能增删改实施步骤：责任人（接收人）/ 组长 / 管理员，与后端 _can_manage_subtasks 同口径 */
const canManageSubtasks = computed(() => {
  if (props.isAdmin) return true
  const me = props.meId
  if (me == null) return false
  if (task.value?.received_by === me) return true
  // 接收人缺失时由创建人兜住
  if (task.value?.received_by == null && task.value?.created_by === me) return true
  return false
})

/**
 * 能否点「完成/提交」（docs/19 v1.5）——与后端 `flow._may_submit` 同口径：
 * 首/末子任务的实施人 + 负责人(received_by) + 被指派人(assignee_id) + 组长/管理员。
 */
const canSubmit = computed(() => {
  if (props.meId == null) return false
  const me = props.meId
  const t = task.value || {}
  if (props.isAdmin) return true
  if (t.received_by === me || t.assignee_id === me) return true
  const subs = (t.subtasks?.items || []).filter((x: any) => x.status !== 'canceled')
  if (!subs.length) return false
  const edge = [subs[0], subs[subs.length - 1]]
  return edge.some((x: any) => (x.assignee_ids || (x.assignee_id ? [x.assignee_id] : [])).includes(me))
})

/**
 * 能否「确认完成 / 打回」（docs/19 v1.5）——与后端 `flow._may_confirm` 同口径：
 * **只有负责人**（接收人）+ 组长/管理员；处理人/实施人永不可。
 */
const canConfirm = computed(() => {
  if (props.meId == null) return false
  const me = props.meId
  const t = task.value || {}
  if (t.received_by === me) return true
  if (t.received_by == null && t.created_by === me) return true
  if (t.assignee_id === me) return false
  return Boolean(props.isAdmin)
})

const canAddProgress = computed(() => ['assigned', 'processing'].includes(task.value?.status))

/**
 * 有无实施步骤（需求 v2.4）：有步骤时**禁止整单派发**（实施人由步骤指派决定，
 * 两处都写 `task.assignee_id` 会互相覆盖）。后端 `has_subtasks` 已算好，前端只读。
 */
const hasSubtasks = computed(() => Boolean(task.value?.has_subtasks))

const actionHint = computed(() => {
  switch (task.value?.status) {
    case 'pending_receive':
      return '点击「接收」认领；若你同时是处理人，可直接「接收并开始处理」'
    case 'received':
      return '接收人负责最终确认；可派发给他人，也可自己开始处理'
    case 'assigned':
      return '等待处理人开始处理'
    case 'processing':
      return canSubmit.value ? '步骤完成后由你提交，接收人确认闭环' : '等待首/末步实施人或负责人提交完成'
    case 'resolved':
      return canConfirm.value ? '请确认处理结果：确认完成则闭环，打回则退回处理人' : '确认完成 / 打回 由责任人操作'
    case 'suspended':
      return resumeAllowed.value ? '任务已挂起：恢复后回到挂起前的状态；挂起期间不能补记处理记录' : '任务已挂起，等待责任人恢复'
    case 'closed':
      return task.value?.stop_reason === 'stop' ? '任务已被停止；如仍需处理，可重新打开' : '如问题复现，可重新打开'
    default:
      return ''
  }
})

/**
 * 动作弹窗元数据（**所有会写处理记录的动作共用**）。
 *
 * 每个条目：说明字段（`field`/`label`/必填）、按钮文案（`confirmText`）、
 * 动作参数（`extra`，如 `receive_and_start`）、提交前后果提示（`hint`）。
 * 附件永远可选、上限 20，由 `AddProgressDialog` 统一处理。
 */
const dialogMeta = computed(() => {
  const prefix = `/tasks/${task.value?.id}`
  type Meta = {
    url: string
    title: string
    placeholder: string
    field: 'content' | 'summary' | 'reason'
    required: boolean
    label: string
    confirmText: string
    extra: Record<string, unknown>
    hint: string
  }
  const base = { field: 'content' as const, required: true, confirmText: '', extra: {}, hint: '' }
  const map: Record<string, Meta> = {
    progress: {
      ...base,
      url: `${prefix}/progress`,
      title: '添加处理记录',
      placeholder: '同步进展，不改变任务状态（例如：已联系 DBA）',
      label: '处理说明',
      confirmText: '提交记录',
    },
    // ---- 接收 / 开始处理（原来直接 POST，带不了附件）
    receive: {
      ...base,
      url: `${prefix}/receive`,
      title: '接收任务',
      placeholder: '可选：说明为什么由你接这张单、需要收集哪些信息',
      label: '接收说明',
      required: false,
      confirmText: '确认接收',
      extra: { receive_and_start: false },
      hint: '接收后你将成为责任人，负责最终确认关闭或停止该任务。',
    },
    receive_and_start: {
      ...base,
      url: `${prefix}/receive`,
      title: '接收并开始处理',
      placeholder: '可选：说明你的初步判断与处理计划',
      label: '处理说明',
      required: false,
      confirmText: '接收并开始',
      extra: { receive_and_start: true },
      hint: '接收后任务直接进入「处理中」，你同时成为责任人与处理人。',
    },
    start: {
      ...base,
      url: `${prefix}/start`,
      title: '开始处理',
      placeholder: '可选：说明从哪里开始、需要哪些配合',
      label: '处理说明',
      required: false,
      confirmText: '开始处理',
      hint: '任务状态将进入「处理中」。',
    },
    submit: {
      ...base,
      url: `${prefix}/submit`,
      title: '提交完成',
      placeholder: '说明本次处理做了什么、结果如何（必填）',
      label: '处理说明',
      field: 'summary',
      confirmText: '提交结果',
      hint: '提交后任务进入「待确认」，由责任人确认或打回。建议把验证结果、日志一并作为附件上传。',
    },
    confirm: {
      ...base,
      url: `${prefix}/confirm`,
      title: '确认完成',
      placeholder: '可选：确认意见（如"已核对监控，指标恢复正常"）',
      label: '确认意见',
      required: false,
      confirmText: '确认完成',
      hint: '确认后任务关闭，将通知处理人与提出人。如有核验截图可一并附上。',
    },
    reject: {
      ...base,
      url: `${prefix}/reject`,
      title: '打回（退回处理人处理）',
      placeholder: '填写打回备注：哪里不符合要求、需要怎么改（必填）',
      label: '打回理由',
      field: 'reason',
      confirmText: '确认打回',
      hint: '打回后任务退回处理人，退回给实际提交结果的人。可附上不符合要求的证据。',
    },
    reopen: {
      ...base,
      url: `${prefix}/reopen`,
      title: '重新打开',
      placeholder: '可选：说明重开原因',
      label: '重开说明',
      field: 'reason',
      required: false,
      confirmText: '重新打开',
      hint: '任务回到「处理中」，保留原打回次数。',
    },
    cancel: {
      ...base,
      url: `${prefix}/cancel`,
      title: '撤销任务',
      placeholder: '说明撤销原因（如：误报、重复单）',
      label: '撤销理由',
      field: 'reason',
      confirmText: '撤销任务',
      hint: '仅创建人可撤销、仅待接收任务可撤销；撤销即关闭，不会进入待办。',
    },
    stop: {
      ...base,
      url: `${prefix}/stop`,
      title: '停止任务',
      placeholder: '说明为什么停止（如：重复单 / 误报 / 需求取消）。停止后任务关闭，不再显示在待办里（必填）',
      label: '停止原因',
      field: 'reason',
      confirmText: '停止任务',
      hint: '停止是一次性关闭：不经过处理与确认，将通知处理人与相关人。',
    },
    suspend: {
      ...base,
      url: `${prefix}/suspend`,
      title: '挂起任务',
      placeholder: '说明为什么挂起（如：等待上游重跑 / 等待厂商回复）。恢复的人需要知道原因（必填）',
      label: '挂起原因',
      field: 'reason',
      confirmText: '挂起',
      hint: '挂起后任务自动排到列表最后，但仍算未闭环；挂起期间不能补记处理记录、不能改实施步骤。',
    },
    resume: {
      ...base,
      url: `${prefix}/resume`,
      title: '恢复任务',
      placeholder: '可选：说明恢复后从哪里继续',
      label: '恢复说明',
      required: false,
      confirmText: '恢复任务',
      hint: '任务将回到挂起前的状态，相关人会收到通知。',
    },
  }
  return map[dialogKind.value] || map.progress
})

const dialogKind = ref<
  'progress' | 'receive' | 'receive_and_start' | 'start' | 'submit' | 'confirm' | 'reject' | 'reopen' | 'cancel' | 'stop' | 'suspend' | 'resume'
>('progress')

function openDialog(kind: typeof dialogKind.value) {
  dialogKind.value = kind
  dialogVisible.value = true
}

function sourceLabel(source?: string) {
  return { manual: '手工创建', alert: '预警转任务', ai: '图片识别' }[source || ''] || source || '-'
}

/** 统一二次确认（docs/19 v1.3 / 需求 5）：改状态、发通知的动作不能误点 */
async function confirmStep(title: string, msg: string): Promise<boolean> {
  const ok = await ElMessageBox.confirm(msg, title, {
    type: 'warning',
    confirmButtonText: '确认',
    cancelButtonText: '取消',
  }).catch(() => false)
  return Boolean(ok)
}

async function callAction(action: string, fn: () => Promise<unknown>, okMsg: string) {
  busy.value = action
  try {
    await fn()
    ElMessage.success(okMsg)
    emit('updated')
  } catch {
    // http.ts 已 toast
  } finally {
    busy.value = ''
  }
}

/**
 * 第 13 轮补充：**接收 / 开始处理 / 确认完成 / 恢复 不再直接 POST**，
 * 统一走「说明 + 附件」弹窗（`openDialog`），否则这些动作永远带不了附件。
 * 上面只剩下「派发」这一个独立弹窗（它有自己的表单：处理人 + 截止日期）。
 */
async function doAssign() {
  if (!assignForm.assignee_id) {
    ElMessage.warning('请选择处理人')
    return
  }
  const who = userOptions.value.find((u) => u.id === assignForm.assignee_id)?.display_name || '所选人员'
  if (!(await confirmStep('派发任务', `确认将该任务派发给「${who}」处理？对方将收到通知并加入协作者。`))) return
  // 「截止日期 YYYY-MM-DD」→ 当日 23:59:59（本地）的 ISO
  let due: string | null = null
  if (assignForm.due_at) {
    const [y, m, d] = String(assignForm.due_at).split('-').map(Number)
    if (y && m && d) due = new Date(y, m - 1, d, 23, 59, 59, 0).toISOString()
  }
  await callAction(
    'assign',
    () =>
      post(`/tasks/${task.value.id}/assign`, {
        assignee_id: assignForm.assignee_id,
        due_at: due,
        content: assignForm.content || null,
        // 派发附件：挂到这条派发记录上，处理人打开任务就能看到
        file_ids: assignFileIds.value,
      }),
    '已派发',
  )
  assignGuard.closeSilently()
  assignFiles.value = []
}

function onDialogDone() {
  emit('updated')
}

function onStepClick(step: FlowStep) {
  emit('step-click', step)
}

/** 刷新：交给父组件加载（父组件负责 loading 与结果提示），这里不带参数 */
function reload() {
  emit('updated', { reason: 'manual' })
}

/* ==================================================================== 运维任务 → 专项任务（docs/22 §4.6）
 * 后端 `POST /tasks/{id}/category` + `can_change_category` 详情字段已完整实现单向转换与
 * 7 态 → 6 态状态映射；前端**只渲染入口**，规则判定一律以后端为准：
 * - 按钮显隐 = `task.can_change_category.allowed`（后端算）× `task:meta_edit`（权限码）；
 * - 转换失败直接 toast 后端 message（`HAS_SUBTASKS_CANNOT_CONVERT` / `TASK_IN_PROJECT` 等子码）。
 */

function requestCategoryEdit() {
  if (!categoryChangeFlag.value.allowed) {
    ElMessage.warning(categoryChangeFlag.value.reason || '当前任务不能变更分类')
    return
  }
  emit('edit-category')
}

/* ==================================================================== 修改截止日期
 * 任务详情页「基本信息 → 截止日期」旁的修改入口：只改日期，统一按业务自然日当日 23:59（本地/北京时间）
 * 转成 UTC ISO 提交给 `PATCH /tasks/{id}`（与建单/派发的截止日期口径一致）。
 */
const dueDialogVisible = ref(false)
const dueDraft = ref('')

function localDateYmd(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

function openDueDialog() {
  dueDraft.value = localDateYmd(task.value?.due_at)
  dueDialogVisible.value = true
}

async function saveDueDate() {
  if (!dueDraft.value || !task.value?.id) return
  const [y, m, d] = String(dueDraft.value).split('-').map(Number)
  if (!y || !m || !d) {
    ElMessage.warning('请选择正确的截止日期')
    return
  }
  // 当日 23:59:59（浏览器本地时区）→ UTC ISO；与建单表单 `dueAtToIso` 同口径
  const iso = new Date(y, m - 1, d, 23, 59, 59, 0).toISOString()
  busy.value = 'due'
  try {
    await patch(`/tasks/${task.value.id}`, { due_at: iso })
    ElMessage.success(`截止日期已修改为 ${dueDraft.value}`)
    dueDialogVisible.value = false
    emit('updated', { reason: 'silent' })
  } catch {
    /* http.ts 已按后端 message toast */
  } finally {
    busy.value = ''
  }
}

/** 后端算好的「可变更分类」判定（详情接口 `can_change_category`），缺省视为可（老数据兼容） */
const categoryChangeFlag = computed<{ allowed: boolean; reason: string }>(() => {
  const flag = task.value?.can_change_category
  if (!flag || typeof flag !== 'object') return { allowed: true, reason: '' }
  return { allowed: Boolean(flag.allowed), reason: String(flag.reason || '') }
})

/** 「转为专项任务」只在**运维任务 + 有权限 + 后端放行 + 未闭环**时出现 */
const canConvertToProject = computed(() => {
  if (!task.value?.id) return false
  if ((task.value?.task_type || 'ops') !== 'ops') return false
  if (task.value?.status === 'closed') return false
  if (!props.canMetaEdit) return false
  return categoryChangeFlag.value.allowed
})

const convertConfirmVisible = ref(false)
const convertCategoryId = ref<number | null>(null)
const convertNote = ref('')
/** 转换后归属的专项（可选，留空 = 不归属）——用户反馈"转换专项任务没法选专项" */
const convertProjectId = ref<number | null>(null)
/** 转为专项任务弹窗未保存保护 */
const convertGuard = useUnsavedGuard({
  label: '转为专项任务',
  snapshot: () => ({
    category_id: convertCategoryId.value,
    note: convertNote.value,
    project_id: convertProjectId.value,
  }),
})
const convertVisible = convertGuard.visible
const projectOptions = ref<{ id: number; name: string }[]>([])
const projLoading = ref(false)
const converting = ref(false)
const categoryLoading = ref(false)
const categories = ref<TaskCategory[]>([])

/** 目标分类只能是**专项任务**的启用分类（选分类即决定 task_type） */
const projectCategories = computed(() => categories.value.filter((c) => c.task_type === 'project' && c.enabled))

const convertTargetName = computed(() => {
  const hit = categories.value.find((c) => c.id === convertCategoryId.value)
  return hit ? hit.name : ''
})

/** 二次确认文案：说清「变成什么分类 / 状态与记录不变 / 可改回」（v1.17 流程已统一，不再有状态映射） */
const convertConfirmText = computed(() => {
  const t = task.value?.task_no || `#${task.value?.id}`
  return (
    `任务 ${t} 将转为专项任务分类「${convertTargetName.value || '（未选择）'}」。` +
    `v1.17 起两类任务流程一致：**任务状态不变、处理记录/协作者/附件全部保留**，` +
    `问题描述与实施步骤照常可用。该操作可随时改回运维任务。`
  )
})

/** 拉专项下拉（转换弹窗用；无 `proj.list` 权限时退化为空列表，不弹错误 toast） */
async function loadProjectsForConvert() {
  if (projectOptions.value.length || projLoading.value) return
  projLoading.value = true
  try {
    const list = await listAllProjects()
    projectOptions.value = (list || []).map((p: any) => ({ id: Number(p.id), name: String(p.name) }))
  } catch {
    projectOptions.value = []
  } finally {
    projLoading.value = false
  }
}

const onMoreCommand = async (command: string) => {
  if (command !== 'convert-to-project') return
  if (!categoryChangeFlag.value.allowed) {
    ElMessage.warning(categoryChangeFlag.value.reason || '当前任务不能变更分类')
    return
  }
  convertCategoryId.value = null
  convertNote.value = ''
  convertProjectId.value = null
  convertVisible.value = true
  void convertGuard.markClean()
  void loadProjectsForConvert()
  if (categories.value.length) return
  categoryLoading.value = true
  try {
    const list = await listTaskCategories({ include_disabled: false }).catch(() => [] as TaskCategory[])
    categories.value = Array.isArray(list) ? list : ((list as any)?.items || [])
  } finally {
    categoryLoading.value = false
  }
}

/** 第一步 → 第二步：进二次确认（DangerConfirm），此时不提交 */
function askConvertConfirm() {
  if (!convertCategoryId.value) return
  convertGuard.closeSilently()
  convertConfirmVisible.value = true
}

/** 第二步：真正提交。成功后通知父页面重新拉详情（`task_type` 已变成 project → 切渲染分支） */
async function doConvert() {
  const id = convertCategoryId.value
  if (!id || !task.value?.id) return
  converting.value = true
  try {
    const out = await post<any>(`/tasks/${task.value.id}/category`, {
      category_id: id,
      note: convertNote.value || undefined,
    })
    // 所属专项与分类正交：选了专项就再写一次 `project_id`（接口只收 category_id）
    const wantProject = convertProjectId.value || null
    const curProject = task.value?.project_id ? Number(task.value.project_id) : null
    if (wantProject !== curProject) {
      await patch(`/tasks/${task.value.id}`, { project_id: wantProject })
    }
    ElMessage.success(`已转为专项任务${out?.category_name ? `「${out.category_name}」` : ''}`)
    convertConfirmVisible.value = false
    convertGuard.closeSilently()
    emit('converted')
    emit('updated')
  } catch {
    /* http.ts 已按后端 message toast（TASK_CLOSED_IMMUTABLE / HAS_SUBTASKS_CANNOT_CONVERT / CATEGORY_TYPE_DOWNGRADE 等） */
  } finally {
    converting.value = false
  }
}
</script>

<style scoped>
.ops-detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

/* 基本信息里的行内「修改」入口（任务分类 / 截止日期） */
.meta-edit {
  margin-left: 8px;
  font-size: 12px;
  vertical-align: baseline;
}

/* 归属专项名：做成可点链接（有专项菜单权限时），点击进专项详情 */
.proj-link {
  color: var(--dsj-primary);
  text-decoration: none;
  &:hover { text-decoration: underline; }
}

/* 目标分类下拉选项：纵向两行（名称 + 说明）。
 * ⚠️ 不要用全局 `.opt-row` / `.opt-help`：说明是长句，横向 flex + `flex-shrink:0` + nowrap
 * 会把下拉面板撑出弹窗（v1.14 实测「任务分类显示超出弹窗」的根因）。 */
.cat-opt {
  display: flex;
  flex-direction: column;
  line-height: 1.35;
  min-width: 0;
}
.cat-opt > span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cat-opt .co-help {
  font-size: 11px;
  color: var(--dsj-text-3);
}

.head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
}

.spacer {
  flex: 1;
}

.title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--el-text-color-primary, #303133);
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

/* 标题文字可换行（长标题不溢出），"改标题"按钮贴着标题但不撑破布局 */
.title-text {
  min-width: 0;
  word-break: break-word;
}

.title-edit-wrap {
  flex: none;
}

.title-edit {
  padding: 0 4px !important;
  height: auto !important;
  font-size: 12px;
  font-weight: 400;
}

/* 优先级 + 升级入口 */
.prio-wrap {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.prio-up {
  padding: 0 4px !important;
  height: 20px !important;
  font-size: 12px;
}

.prio-options {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

/* 挂起横幅（需求 5）：顶部明确告知"现在是挂起状态" */
.suspend-banner {
  align-items: flex-start;
}

.suspend-banner :deep(.el-alert__title) {
  font-size: 13px;
  font-weight: 600;
}

.sb-body {
  font-size: 12px;
  line-height: 1.6;
  margin-top: 2px;
}

/* 协作与责任人（需求 2） */
.member-block {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 4px 0;

  & + .member-block {
    border-top: 1px dashed var(--el-border-color-lighter, #ebeef5);
    margin-top: 6px;
    padding-top: 10px;
  }
}

.mb-label {
  flex: none;
  width: 56px;
  font-size: 12px;
  color: var(--el-text-color-secondary, #909399);
  line-height: 24px;
}

.mb-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.mb-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 8px;
  border-radius: 12px;
  background: var(--el-fill-color-light, #f5f7fa);
  font-size: 12px;

  .chip-name {
    color: var(--el-text-color-primary, #303133);
  }

  .chip-role {
    color: var(--el-text-color-secondary, #909399);
  }

  /*
   * ⚠️ 不要写 `&--received_by`：Sass 会把 `--received_by` 当成"类型选择器"紧跟 `&`，
   * 报 `Cannot use type selector "--received_by" directly after nesting selector "&"`（构建 warning），
   * 且生成的选择器也不会命中。这里显式写完整类名。
   */
  &.mb-chip--received_by {
    background: var(--el-color-primary-light-9, #ecf5ff);
  }

  &.mb-chip--assignee {
    background: var(--el-color-success-light-9, #f0f9eb);
  }
}

/* 编辑协作人弹窗（第 16 轮）：两组来源的标签列表 */
.member-source-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  width: 100%;
}

.member-source-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;

  .tag-av {
    margin-right: 2px;
  }

  .tag-role {
    margin-left: 4px;
    color: var(--el-text-color-secondary, #909399);
  }
}

/* 「来自步骤指派」那组下方的说明要独占一行 */
.member-source-list .form-hint {
  flex-basis: 100%;
  margin-top: 2px;
}

.collab-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;

  .tag-av {
    margin-right: 2px;
  }

  .tag-role {
    margin-left: 4px;
    color: var(--el-text-color-secondary, #909399);
  }
}

.mb-empty {
  font-size: 12px;
  line-height: 24px;
}

.btn-wrap {
  display: inline-flex;
}

.opt {
  display: flex;
  align-items: center;
  gap: 6px;
}

.opt-org {
  margin-left: auto;
  font-size: 12px;
}

.ml-8 {
  margin-left: 8px;
}

.mb-12 {
  margin-bottom: 12px;
}

.card {
  background: var(--el-bg-color, #fff);
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 8px;
  padding: 12px 16px;
}

.flow-card {
  padding: 12px 16px 8px;
}

.card-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 10px;
  display: flex;
  align-items: center;
  color: var(--el-text-color-primary, #303133);
}

/* 单列纵向流动：内容多的卡片自然撑高，不再出现「一边长一边空」 */
.stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.desc-text {
  font-size: 13px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--el-text-color-primary, #303133);
}

.warn-card {
  display: flex;
  align-items: center;
  gap: 8px;
  background: var(--el-color-warning-light-9, #fdf6ec);
  border-color: var(--el-color-warning-light-5, #f5dab1);
  color: var(--el-color-warning-dark-2, #b88230);
  font-size: 13px;
}

/**
 * 底部操作栏（sticky）。
 * ⚠️ `position: sticky` 会与页面里 el-checkbox / el-input 等自带层叠上下文的控件抢层级，
 * 不加 z-index 时会被它们**遮挡**（表现为"操作栏被勾选框盖住"）。
 * 这里给足 z-index（低于 el-dialog 的 2000 / popper 的 2000+），并让背景不透明。
 */
.action-bar {
  position: sticky;
  bottom: 0;
  z-index: 10;
  /* flex 父容器里 sticky item 会被 align-items 拉伸，显式声明避免高度异常 */
  align-self: stretch;
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 16px;
  background: var(--el-bg-color, #fff);
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 8px;
  box-shadow: 0 -4px 12px rgba(0, 0, 0, 0.08);
}

/* 提示文字不要被挤到按钮下面，窄屏自动换行 */
.action-bar .action-hint {
  margin-left: auto;
}

.action-hint {
  font-size: 12px;
  margin-left: auto;
}

.text-3 {
  color: var(--el-text-color-secondary, #909399);
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.danger {
  color: var(--el-color-danger, #f56c6c);
  font-weight: 600;
}



.progress-bar-wrap {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 0 0;
}

.pb-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
}

.pb-stage {
  font-weight: 600;
  color: var(--el-text-color-regular, #606266);
}

.pb-percent {
  font-weight: 600;
  color: var(--el-color-primary, #2f6bff);
}

.pb-sub {
  margin-left: auto;
}
</style>
