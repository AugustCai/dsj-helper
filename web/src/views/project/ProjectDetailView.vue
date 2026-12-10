<template>
  <PageContainer :title="project?.name || '专项详情'" :sub="subTitle" back="/project" class="proj-detail">
    <template #badge>
      <el-tooltip v-if="project" :content="PROJECT_STATUS_HELP[statusOf] || ''" placement="bottom">
        <el-tag :type="statusTagType" effect="plain" size="small">{{ statusLabel }}</el-tag>
      </el-tooltip>
      <el-tag v-if="project && isArchived" type="info" size="small" effect="plain">只读</el-tag>
    </template>
    <template #actions>
      <el-button :icon="Refresh" :loading="headerRefreshing" @click="refreshCurrent">刷新</el-button>
      <el-button v-if="can('invite')" :icon="UserFilled" @click="inviteVisible = true">邀请成员</el-button>
    </template>

    <!--
      拖拽上传容器：`capture` 保证子元素（表格/树）先 preventDefault，浏览器才不会把文件当成页面导航打开；
      真正的 drop 处理在下方 `.lib` 的遮罩与 `@dragover`/`@drop` 上。
    -->
    <div class="drag-scope" @dragenter.capture="onDragEnter" @dragover.capture.prevent="onDragOverCapture" @dragleave="onDragLeave" @drop.prevent="onMainDrop">
    <!-- 加载骨架 -->
    <div v-if="loading && !project" class="card"><el-skeleton :rows="6" animated /></div>

    <!-- 错误态：区分"加载失败"与"没数据"，失败必须能重试（不能白屏） -->
    <div v-else-if="loadError && !project" class="card">
      <el-result icon="warning" title="专项加载失败" :sub-title="loadError">
        <template #extra>
          <el-button type="primary" @click="loadProject()">重试</el-button>
          <el-button @click="router.push('/project')">返回专项列表</el-button>
        </template>
      </el-result>
    </div>

    <template v-else-if="project">
      <!-- 只读横幅（已归档 / 已到期）：说明"为什么不能写"，而不是按钮莫名消失 -->
      <el-alert
        v-if="readonlyBanner"
        :type="isArchived ? 'info' : 'warning'"
        :closable="false"
        show-icon
        class="mb-12"
        :title="readonlyBanner"
      >
        <template #default>
          <div class="banner-ops">
            <span class="text-2">{{ readonlyBannerDesc }}</span>
            <el-button v-if="can('archive')" size="small" @click="goTab('settings')">去设置</el-button>
          </div>
        </template>
      </el-alert>

      <!-- ================================================================ Tab 导航 -->
      <div class="toolbar tabs-bar">
        <el-tabs v-model="activeTab" class="proj-tabs" @tab-change="onTabChange">
          <el-tab-pane name="documents">
            <template #label><span class="tab-label"><el-icon><FolderOpened /></el-icon>文档库</span></template>
          </el-tab-pane>
          <el-tab-pane name="overview">
            <template #label><span class="tab-label"><el-icon><DataLine /></el-icon>概览</span></template>
          </el-tab-pane>
          <el-tab-pane name="tasks">
            <template #label><span class="tab-label"><el-icon><List /></el-icon>任务</span></template>
          </el-tab-pane>
          <el-tab-pane name="phases">
            <template #label><span class="tab-label"><el-icon><Calendar /></el-icon>分期</span></template>
          </el-tab-pane>
          <el-tab-pane name="members">
            <template #label>
              <span class="tab-label">
                <el-icon><UserFilled /></el-icon>成员
                <el-badge v-if="pendingMembers" :value="pendingMembers" type="warning" class="tab-badge" />
              </span>
            </template>
          </el-tab-pane>
          <el-tab-pane v-if="can('settings') || can('archive') || canWriteProject" name="settings">
            <template #label><span class="tab-label"><el-icon><Setting /></el-icon>设置</span></template>
          </el-tab-pane>
        </el-tabs>
        <div class="spacer" />
        <!--
          我的能力：原先是「每个 chip 一个 el-tooltip」，一排密集小标签划过就连弹，
          且内容里带括号长解释（如「移入回收站（普通成员仅限自己上传的）」）。
          改为**一个 popover 点开看**：chip 本身已是中文短标签，自解释；详细口径点「?」一次性看全。
        -->
        <div class="cap-chips">
          <span v-for="c in caps" :key="c" class="cap-chip">{{ PROJECT_CAPABILITY_LABEL[c] || c }}</span>
          <el-popover v-if="caps.length" placement="bottom-end" :width="300" trigger="click">
            <template #reference>
              <span class="cap-help" role="button" aria-label="查看我的权限说明">
                <el-icon><QuestionFilled /></el-icon>
              </span>
            </template>
            <div class="cap-pop">
              <div class="cap-pop-title">我在本专项的权限</div>
              <ul>
                <li v-for="c in caps" :key="c">
                  <b>{{ PROJECT_CAPABILITY_LABEL[c] || c }}</b>
                </li>
              </ul>
              <div class="cap-pop-foot">没有列出的操作不可用；需要更多权限请联系专项负责人。</div>
            </div>
          </el-popover>
        </div>
      </div>

      <!-- ================================================================ 文档库（网盘） -->
      <div v-if="activeTab === 'documents'" class="lib" :class="{ dragging: dragActive }">
        <!-- 面包屑 + 操作 -->
        <div class="lib-head">
          <el-button
            class="tree-toggle"
            text
            :icon="treeCollapsed ? Expand : Fold"
            :title="treeCollapsed ? '展开文件夹树' : '折叠文件夹树'"
            @click="treeCollapsed = !treeCollapsed"
          />
          <el-breadcrumb separator="/" class="crumbs">
            <el-breadcrumb-item>
              <el-link :underline="false" :type="libFolderId == null ? 'info' : 'primary'" @click="lib.selectFolder(null)">
                全部文件
              </el-link>
            </el-breadcrumb-item>
            <el-breadcrumb-item v-for="n in libFolderPath" :key="n.id">
              <el-link
                :underline="false"
                :type="n.id === libFolderId ? 'info' : 'primary'"
                @click="lib.selectFolder(n.id)"
              >{{ n.name }}</el-link>
            </el-breadcrumb-item>
          </el-breadcrumb>
          <div class="spacer" />
          <el-input
            v-model="libSearch.keyword"
            placeholder="搜索文档名…"
            clearable
            :prefix-icon="Search"
            style="width: 220px"
            @keyup.enter="lib.doSearch"
            @clear="lib.doSearch"
          />
          <el-select v-model="libSearch.kind" placeholder="类型" clearable style="width: 130px" @change="lib.doSearch">
            <el-option v-for="k in DOC_KINDS" :key="k.value + k.label" :label="k.label" :value="k.value">
              <div class="opt-row">
                <span>{{ k.label }}</span>
                <span class="opt-help">{{ k.help }}</span>
              </div>
            </el-option>
          </el-select>
          <el-select v-model="libSearch.sort" style="width: 130px" @change="lib.doSearch">
            <el-option label="按修改时间（新→旧）" value="-updated_at" />
            <el-option label="按修改时间（旧→新）" value="updated_at" />
            <el-option label="按名称 A→Z" value="name" />
            <el-option label="按大小（大→小）" value="-size" />
          </el-select>
          <el-button v-if="libCanEdit" :icon="FolderAdd" @click="openCreateFolder(null)">新建文件夹</el-button>
          <!-- 需求 5：新建文档（txt / sql / md … 可编辑类型），建完直接进编辑器。
               tooltip 只在**置灰时**给原因（可用时按钮文字已自解释，不再加提示） -->
          <el-tooltip v-if="libCanEdit && newDocDisabledHint" v-bind="TOOLTIP_DELAY" :content="newDocDisabledHint" placement="bottom">
            <span class="btn-wrap">
              <el-button :icon="DocumentAdd" disabled @click="newDocVisible = true">新建文档</el-button>
            </span>
          </el-tooltip>
          <el-button v-else-if="libCanEdit" :icon="DocumentAdd" @click="newDocVisible = true">新建文档</el-button>
          <el-button v-if="libCanUpload" type="primary" :icon="Upload" @click="pickFiles">上传</el-button>
          <el-button v-if="libCanDelete" :icon="Delete" @click="trashVisible = true">
            回收站<template v-if="libTrashCount">（{{ libTrashCount }}）</template>
          </el-button>
          <!-- 需求 1：列表 / 网格双视图（选择记在 localStorage）。
               原 tooltip 文案（"列表视图（信息更全）"/"网格视图（缩略图，适合按类型找文件）"）
               已改为短标签：按钮只是图标，没有 tooltip 就无文字线索，故保留但压到 4~5 字。 -->
          <el-radio-group v-model="libView" class="view-switch" size="default">
            <el-tooltip v-bind="TOOLTIP_DELAY" content="列表视图" placement="bottom">
              <el-radio-button value="list" aria-label="列表视图">
                <el-icon><List /></el-icon>
              </el-radio-button>
            </el-tooltip>
            <el-tooltip v-bind="TOOLTIP_DELAY" content="网格视图" placement="bottom">
              <el-radio-button value="grid" aria-label="网格视图">
                <el-icon><Grid /></el-icon>
              </el-radio-button>
            </el-tooltip>
          </el-radio-group>
        </div>

        <!--
          需求 4：文档**拖拽移动**的落点提示条。
          只在"内部拖拽"时出现（`lib.dragState.active`）；拖系统文件时走下方的上传遮罩，两者互斥。
        -->
        <div v-if="lib.dragState.active" class="move-hint-bar">
          <el-icon><Rank /></el-icon>
          <span>正在拖移<b>{{ lib.dragState.docs.length + lib.dragState.folders.length }}</b> 项 —— 松手到左侧「文件夹树」或网格里的文件夹卡片即可移动</span>
        </div>

        <!-- 批量操作栏：勾选后出现（列表 / 网格**共用**，两个视图都能看到"选了哪些"） -->
        <div v-if="libSelected.length" class="batch-bar">
          <span class="count">已选 {{ libSelected.length }} 项</span>
          <el-button size="small" :icon="Download" :disabled="!libCanDownload" @click="lib.downloadSelected">下载</el-button>
          <el-button size="small" :icon="Rank" :disabled="!libCanEdit" @click="openMoveSelected">移动</el-button>
          <el-button size="small" type="danger" plain :icon="Delete" :disabled="!libCanDelete" @click="lib.trashSelected">
            删除
          </el-button>
          <div class="spacer" />
          <span class="batch-tip text-3">提示：把勾选项拖到左侧文件夹即可批量移动</span>
          <el-button size="small" text @click="lib.clearSelection">取消选择</el-button>
        </div>

        <div class="lib-body">
          <!-- 左侧文件夹树（同时也是"拖拽移动"的放置目标） -->
          <aside class="lib-tree" :class="{ hidden: treeCollapsed }">
            <DocFolderTree
              v-if="!treeCollapsed"
              v-model:drop-folder-id="treeDropFolderId"
              :nodes="libTree?.folders || []"
              :selected-id="libFolderId"
              :root-doc-count="libTree?.root_doc_count || 0"
              :truncated="libTreeTruncated"
              :can-edit="libCanEdit"
              @select="lib.selectFolder"
              @create-child="openCreateFolder"
              @rename="openRenameFolder"
              @remove="lib.removeFolder"
              @files-dropped="onTreeDrop"
              @docs-dropped="onTreeDocsDrop"
            />
          </aside>

          <!-- 右侧：表格 / 网格 -->
          <section
            class="lib-main"
            @contextmenu="onTableContextMenu"
            @dragstart="onTableDragStart"
            @mousedown="onTableRowMousedown"
          >
            <!-- 错误态：接口失败不能显示成"空文件夹" -->
            <div v-if="libLoadError" class="card mb-12">
              <el-alert type="error" :closable="false" show-icon :title="`文档列表加载失败：${libLoadError}`">
                <template #default><el-button size="small" @click="lib.loadDocs">重试</el-button></template>
              </el-alert>
            </div>

            <!-- ============================== 列表视图 ============================== -->
            <el-table
              v-if="libView === 'list'"
              ref="tableRef"
              :key="`tbl-${tableRefreshKey}-${libView}`"
              :data="libDocs"
              v-loading="libLoading"
              size="default"
              row-key="id"
              class="doc-table"
              :row-class-name="rowClass"
              @selection-change="onTableSelectionChange"
              @row-click="onRowClick"
            >
              <!--
                需求 3：整行右键 → 文件菜单；需求 4：整行可拖 → 拖到文件夹树/网格卡片移动。
                两者都由 `.lib-main` 上的**行级委托**处理（见脚本 `onTableContextMenu` /
                `onTableRowMousedown` / `onTableDragStart`）：`el-table` 不给 `<tr>` 透传属性和事件，
                靠 `row-class-name` 里的 `doc-row-{id}` 把行认回来。
              -->
              <el-table-column type="selection" width="44" :reserve-selection="false" />
              <el-table-column label="名称" min-width="280" sortable>
                <template #default="{ row }">
                  <div class="name-cell" :class="{ 'is-dragging': draggingDocIdSet.has(row.id) }">
                    <span class="doc-icon" :class="docIcon(row).cls">{{ docIcon(row).text }}</span>
                    <span class="doc-name ellipsis" :title="row.name" @click.stop="onNameClick(row)">{{ row.name }}</span>
                    <el-tooltip v-if="row.current_version > 1" v-bind="TOOLTIP_DENSE" :content="`当前版本 v${row.current_version}`" placement="top">
                      <span class="ver-chip num">v{{ row.current_version }}</span>
                    </el-tooltip>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="类型" width="160">
                <template #header>
                  <span class="th-help">
                    类型
                    <el-popover placement="bottom-start" :width="320" trigger="click">
                      <template #reference>
                        <el-icon class="ml-4" role="button" aria-label="文件类型三档说明"><QuestionFilled /></el-icon>
                      </template>
                      <div class="kind-pop">
                        <div class="kind-pop-title">文件类型三档</div>
                        <div v-for="k in DOC_KINDS" :key="k.value + k.label" class="kind-pop-row">
                          <el-tag size="small" :type="k.type as any" effect="plain">{{ k.label }}</el-tag>
                          <span>{{ k.help }}</span>
                        </div>
                      </div>
                    </el-popover>
                  </span>
                </template>
                <template #default="{ row }">
                  <div class="type-cell">
                    <!-- 档位说明是长文案（如「老版 Office 格式…不支持在线打开」），移到**列头**一次说清，
                         行内只留短标签，避免鼠标扫过表格时逐行弹出一大段字 -->
                    <el-tag size="small" :type="kindTagType(kindOfDoc(row))" effect="plain">{{ kindLabel(kindOfDoc(row)) }}</el-tag>
                    <span class="text-3 text-12">{{ extLabel(row) }}</span>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="大小" width="96" sortable>
                <template #default="{ row }"><span class="num">{{ fmtBytes(row.size) }}</span></template>
              </el-table-column>
              <!--
                需求 2：创建人 / 创建时间 / 修改人 / 修改时间 **四列都要**（原先只有"修改人/修改时间"，
                现在补前两列，且不合并——审计时"谁建的"和"谁最后改的"是两个问题）。
                列宽紧张 → 全部 `show-overflow-tooltip`；时间列用 `RelativeTime`，
                hover 显示完整时间（`<time datetime>` + tooltip 到秒）。
              -->
              <el-table-column label="创建人" width="110" show-overflow-tooltip>
                <template #default="{ row }">
                  <div class="who">
                    <UserAvatar :name="row.uploaded_by_name" :size="20" />
                    <span class="ellipsis">{{ row.uploaded_by_name || '-' }}</span>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="创建时间" width="112" show-overflow-tooltip>
                <!-- RelativeTime 自带 tooltip（悬停显示 `YYYY-MM-DD HH:mm:ss`），不要再套一层 el-tooltip -->
                <template #default="{ row }"><RelativeTime :value="row.created_at" /></template>
              </el-table-column>
              <el-table-column label="修改人" width="110" show-overflow-tooltip>
                <template #default="{ row }">
                  <div class="who">
                    <UserAvatar :name="row.updated_by_name || row.uploaded_by_name" :size="20" />
                    <span class="ellipsis">{{ row.updated_by_name || row.uploaded_by_name || '-' }}</span>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="修改时间" width="112" show-overflow-tooltip>
                <template #default="{ row }"><RelativeTime :value="row.updated_at || row.created_at" /></template>
              </el-table-column>
              <el-table-column label="操作" width="230" fixed="right">
                <template #default="{ row }">
                  <!-- 行操作**按 kind 给按钮**：binary/legacy 不给"预览"，避免"点了没反应" -->
                  <div class="row-ops" @click.stop>
                    <el-link
                      v-if="canEditDoc(row) && libCanEdit"
                      type="primary"
                      :underline="false"
                      @click="openEditor(row)"
                    >编辑</el-link>
                    <el-link
                      v-if="canPreviewDoc(row) && libCanDownload"
                      type="primary"
                      :underline="false"
                      @click="openPreview(row)"
                    >预览</el-link>
                    <el-link
                      v-if="libCanDownload"
                      :type="canPreviewDoc(row) ? 'info' : 'primary'"
                      :underline="false"
                      @click="lib.downloadOne(row)"
                    >下载</el-link>
                    <el-dropdown trigger="click" @command="(c: string) => onRowCommand(c, row)">
                      <el-link :underline="false" @click.stop>更多</el-link>
                      <template #dropdown>
                        <el-dropdown-menu>
                          <el-dropdown-item command="rename" :disabled="!libCanEdit">重命名</el-dropdown-item>
                          <el-dropdown-item command="move" :disabled="!libCanEdit">移动到…</el-dropdown-item>
                          <el-dropdown-item command="download" :disabled="!libCanDownload">下载</el-dropdown-item>
                          <el-dropdown-item command="versions" divided>历史版本</el-dropdown-item>
                          <el-dropdown-item command="trash" divided :disabled="!libCanDelete">移入回收站</el-dropdown-item>
                          <el-dropdown-item command="purge" :disabled="!libCanPurge">彻底删除</el-dropdown-item>
                        </el-dropdown-menu>
                      </template>
                    </el-dropdown>
                  </div>
                </template>
              </el-table-column>

              <template #empty>
                <!-- 空态（区分搜索无结果 / 目录为空 / 无数据） -->
                <div class="lib-empty">
                  <EmptyState :description="emptyText">
                    <div class="empty-ops">
                      <el-button v-if="libCanEdit" :icon="DocumentAdd" @click="newDocVisible = true">新建文档</el-button>
                      <el-button v-if="libCanUpload" type="primary" @click="pickFiles">上传第一个文档</el-button>
                      <el-button v-if="libCanEdit" @click="openCreateFolder(null)">新建文件夹</el-button>
                    </div>
                    <div class="empty-hint text-3">
                      也可以直接把文件拖到左侧文件夹或表格区域上传（不支持拖入文件夹）；
                      把已有的文件行拖到左侧文件夹 = 移动
                    </div>
                  </EmptyState>
                </div>
              </template>
            </el-table>

            <!-- ============================== 网格视图 ============================== -->
            <template v-else>
              <div v-if="libLoading && !libDocs.length" class="grid-skeleton">
                <div v-for="i in 12" :key="i" class="gs-card"><el-skeleton animated :rows="3" /></div>
              </div>
              <DocGrid
                v-else-if="(libSubFolders?.length || 0) + libDocs.length"
                :docs="libDocs"
                :folders="libSubFolders || []"
                :selected-ids="libSelectedIdSet"
                :selected-folder-ids="libGridSelectedFolderIds"
                :can-edit="libCanEdit"
                :drop-folder-id="gridDropFolderId"
                :dragged-ids="draggingDocIds"
                :dragged-folder-ids="draggingFolderIds"
                @doc-click="onGridDocClick"
                @doc-open="(d) => onGridDocOpen(d)"
                @doc-menu="onGridDocMenu"
                @check="(d, c) => lib.toggleDocById(d.id, !!c)"
                @folder-open="(f) => lib.selectFolder(f.id)"
                @folder-select="(f) => onFolderCardSelect(f)"
                @folder-menu="onGridFolderMenu"
                @folder-check="(f, c) => toggleFolderSelect(f.id, !!c)"
                @drag-start="onGridDragStart"
                @drag-end="lib.endDrag"
                @drop-move="onGridDropMove"
                @drop-upload="onGridDropUpload"
            @folder-hover="(key) => (gridDropFolderId = key)"

              />
              <div v-else class="grid-empty">
                <EmptyState :description="emptyText">
                  <div class="empty-ops">
                    <el-button v-if="libCanEdit" :icon="DocumentAdd" @click="newDocVisible = true">新建文档</el-button>
                    <el-button v-if="libCanUpload" type="primary" @click="pickFiles">上传第一个文档</el-button>
                    <el-button v-if="libCanEdit" @click="openCreateFolder(null)">新建文件夹</el-button>
                  </div>
                </EmptyState>
              </div>
            </template>

            <div class="pager">
              <span class="pager-tip">
                共 {{ libTotal }} 个文档
                <template v-if="libFolderPath.length">（当前目录）</template>
                <template v-if="libView === 'grid' && (libSubFolders?.length || 0)">· 含 {{ libSubFolders?.length }} 个文件夹</template>
              </span>
              <el-pagination
                v-model:current-page="libPage"
                :page-size="lib.pageSize"
                :total="libTotal"
                layout="prev, pager, next, jumper"
                background
                small
                @current-change="lib.onPage"
              />
            </div>
          </section>
        </div>

        <!-- 拖拽整片区域高亮（仅"从系统拖入文件"的上传；内部拖移由上方提示条表示） -->
        <div v-if="dragActive && !lib.dragState.active" class="drop-mask" @dragover.prevent @dragleave="onDragLeave" @drop.prevent="onMainDrop">
          <el-icon class="drop-ic"><UploadFilled /></el-icon>
          <div class="drop-text">松开鼠标上传到「{{ libCurrentFolder?.name || '全部文件' }}」</div>
          <div class="drop-sub text-3">仅支持文件；拖入文件夹会被忽略并提示</div>
        </div>

        <!-- 上传队列浮层 -->
        <UploadQueuePanel
          :items="libUploadQueue"
          :running="libUploading"
          @retry="lib.retryUpload"
          @retry-all-failed="lib.retryAllFailed"
          @skip="lib.skipUpload"
          @remove="lib.removeUpload"
          @clear-finished="lib.clearFinishedUploads"
        />
      </div>

      <!-- ================================================================ 其他 tab -->
      <ProjectOverviewTab v-else-if="activeTab === 'overview'" :project="project" />
      <ProjectTasksTab
        v-else-if="activeTab === 'tasks'"
        :project-id="project.id"
        :project-name="project.name"
        :phases="phases"
        :can-link="can('link_task')"
        @go-documents="goTab('documents')"
      />
      <ProjectPhasePanel
        v-else-if="activeTab === 'phases'"
        :project-id="project.id"
        :phases="phases"
        :loading="phasesLoading"
        :load-error="phasesError"
        :can-manage="can('manage_phase')"
        @refresh="loadPhases"
      />
      <ProjectMemberPanel
        v-else-if="activeTab === 'members'"
        :project-id="project.id"
        :owner-id="project.owner_id"
        :can-manage="can('manage_member')"
        :can-invite="can('invite')"
        @invite="inviteVisible = true"
        @changed="loadProject({ silent: true })"
      />
      <ProjectSettingsTab
        v-else-if="activeTab === 'settings'"
        :project="project"
        :can-settings="can('settings')"
        :can-archive="can('archive')"
        :can-write="canWriteProject"
        @refresh="loadProject({ silent: true })"
      />
    </template>

    <!-- ================================================================ 隐藏文件选择器（上传） -->
    <input ref="fileInput" type="file" multiple class="hidden-input" @change="onFilesPicked" />

    <!-- ================================================================ 弹窗与抽屉 -->
    <DocPreviewDialog
      v-model="previewVisible"
      :doc="previewDoc"
      :can-edit="libCanEdit"
      @edit="(d) => { previewVisible = false; openEditor(d) }"
    />
    <DocEditor
      v-model="editorVisible"
      :doc="editorDoc"
      :can-edit="libCanEdit"
      @saved="onDocSaved"
      @created="onCopyCreated"
      @ready="syncTableSelection"
    />
    <DocVersionDrawer v-model="versionsVisible" :doc="versionDoc" @changed="onDocSaved" />
    <DocTrashDialog
      v-model="trashVisible"
      :project-id="project?.id || 0"
      :can-purge="libCanPurge"
      @changed="onTrashChanged"
    />
    <DocMoveDialog
      v-model="moveVisible"
      :folders="libTree?.folders || []"
      :docs="moveDocs"
      :mode="moveMode"
      :folder-id="moveFolderNode?.id ?? null"
      @ok="onMoved"
    />
    <FolderDialog
      v-model="folderDialogVisible"
      :mode="folderDialogMode"
      :project-id="project?.id || 0"
      :parent="folderParent"
      :folder="folderEditing"
      @ok="onFolderDialogOk"
    />
    <MemberInviteDialog
      v-model="inviteVisible"
      :project-id="project?.id || 0"
      :is-manager="can('manage_member')"
      :existing-ids="memberIds"
      @ok="loadProject({ silent: true })"
    />

    <!-- 需求 5：新建文档（建完直接进编辑器） -->
    <NewDocDialog
      v-if="project"
      v-model="newDocVisible"
      :project-id="project.id"
      :folder-id="libFolderId"
      :folder-name="libCurrentFolder?.name || '全部文件'"
      @created="onNewDocCreated"
    />

    <!-- 需求 3：文件 / 文件夹 / 空白区域的右键菜单（受控；点击/滚动/Esc 关闭在组件内） -->
    <DocContextMenu
      v-model:visible="ctx.visible"
      :x="ctx.x"
      :y="ctx.y"
      :items="ctxItems"
      @select="onCtxSelect"
    />
    </div>
  </PageContainer>
</template>

<script setup lang="ts">
import {
  Calendar,
  DataLine,
  Delete,
  DocumentAdd,
  Download,
  Expand,
  Fold,
  FolderAdd,
  FolderOpened,
  Grid,
  List,
  Rank,
  Refresh,
  Search,
  Setting,
  Upload,
  UploadFilled,
  UserFilled,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'

import { errorMessage } from '@/api/http'
import { getProject, listPhases, type Project, type ProjectCapability, type ProjectDocument, type ProjectFolderNode, type ProjectPhase } from '@/api/project'
import DocPreviewDialog from '@/components/common/DocPreviewDialog.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageContainer from '@/components/common/PageContainer.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { useDocKindStore } from '@/stores/docKind'
import { storageGet, storageSet } from '@/utils/common'
import { DOC_KINDS, PROJECT_CAPABILITY_LABEL, PROJECT_STATUS_HELP } from '@/utils/constants'
import { fmtDate } from '@/utils/format'
import DocContextMenu from './components/DocContextMenu.vue'
import DocEditor from './components/DocEditor.vue'
import DocFolderTree from './components/DocFolderTree.vue'
import DocGrid from './components/DocGrid.vue'
import DocMoveDialog from './components/DocMoveDialog.vue'
import DocTrashDialog from './components/DocTrashDialog.vue'
import DocVersionDrawer from './components/DocVersionDrawer.vue'
import FolderDialog from './components/FolderDialog.vue'
import MemberInviteDialog from './components/MemberInviteDialog.vue'
import NewDocDialog from './components/NewDocDialog.vue'
import ProjectMemberPanel from './components/ProjectMemberPanel.vue'
import ProjectOverviewTab from './components/ProjectOverviewTab.vue'
import ProjectPhasePanel from './components/ProjectPhasePanel.vue'
import ProjectSettingsTab from './components/ProjectSettingsTab.vue'
import ProjectTasksTab from './components/ProjectTasksTab.vue'
import UploadQueuePanel from './components/UploadQueuePanel.vue'
import {
  buildBlankMenu,
  buildDocMenu,
  buildFolderMenu,
  toMenuCaps,
  type DocMenuItem,
  type DocMenuAction,
} from './components/docContextItems'
import {
  canEditDoc,
  canPreviewDoc,
  docIcon,
  extLabel,
  fmtBytes,
  kindLabel,
  kindOfDoc,
} from './components/docMeta'
import { useDocLibrary } from './components/useDocLibrary'
import { TOOLTIP_DELAY, TOOLTIP_DENSE } from '@/utils/tooltip'

/**
 * 专项详情页（docs/20 §10.1 / §10.2）：网盘式文档库 + 概览 / 任务 / 分期 / 成员 / 设置。
 *
 * 设计要点（验收重点）：
 * - **能力驱动**：所有写按钮都看后端 `capabilities` / `my_capabilities`（12 个能力名），
 *   **不自己判 `status`**——已归档/已到期时后端已把写能力剔除。
 * - **文档库 = 左树 + 面包屑 + 表格 + 拖拽上传 + 批量栏**，交互对齐成熟网盘。
 * - **预览/下载一律走鉴权 blob**（`DocPreviewDialog` / `AuthBlobFrame` / `downloadDocument`），
 *   严禁 `<iframe src="/api/v1/...">`（无 token → 401 → 拦截器跳登录，docs/19 v1.2 真实踩坑）。
 * - **任务 tab 空态必须解释"只对参与人可见"**（用户决策 D2），不能显示成"还没有任务"。
 * - **没有"删除专项"按钮**：只能归档（`ElMessageBox.prompt` 填原因）。
 */

const route = useRoute()
const router = useRouter()
const docKind = useDocKindStore()

const TABS = ['documents', 'overview', 'tasks', 'phases', 'members', 'settings'] as const
type TabName = (typeof TABS)[number]

const projectId = computed(() => Number(route.params.id) || 0)
const project = ref<Project | null>(null)
const loading = ref(false)
const loadError = ref('')
const headerRefreshing = ref(false)
const activeTab = ref<TabName>('documents')

const phases = ref<ProjectPhase[]>([])
const phasesLoading = ref(false)
const phasesError = ref('')

/** 能力快照：优先 `capabilities`，退回 `my_capabilities`（列表与详情都返回后者） */
const caps = computed<ProjectCapability[]>(() => {
  const p = project.value
  const list = (p?.capabilities?.length ? p.capabilities : p?.my_capabilities) || []
  return list as ProjectCapability[]
})
const can = (c: ProjectCapability) => caps.value.includes(c)
/** 名称/说明/负责人可改：后端 `proj.write` 的能力口径 = `settings`（负责人）或 `manage_member`（管理员兜底） */
const canWriteProject = computed(() => can('settings') || can('manage_member'))

const lib = useDocLibrary(projectId, caps)
/**
 * 模板里直接解构：Vue 3.5 `<script setup>` 支持"把 ref 解包后再在模板里用"，
 * 但 `lib.folderId.value` 这种嵌套写法在模板中既啰嗦又容易被误判；
 * 这里解构出用到的字段，模板里就当普通值用（`x` 而不是 `lib.x.value`）。
 */
const {
  folderId: libFolderId,
  folderPath: libFolderPath,
  currentFolder: libCurrentFolder,
  subFolders: libSubFolders,
  treeTruncated: libTreeTruncated,
  canUpload: libCanUpload,
  canEdit: libCanEdit,
  canDelete: libCanDelete,
  canPurge: libCanPurge,
  canDownload: libCanDownload,
  docs: libDocs,
  total: libTotal,
  page: libPage,
  loading: libLoading,
  loadError: libLoadError,
  search: libSearch,
  isSearching: libIsSearching,
  selected: libSelected,
  selectedIds: libSelectedIds,
  uploadQueue: libUploadQueue,
  uploading: libUploading,
  trashCount: libTrashCount,
  folderTree: libTree,
} = lib

/* ------------------------------------------------------------------ 基础数据 */
async function loadProject(opts: { silent?: boolean } = {}) {
  if (!projectId.value) {
    loadError.value = '路由参数缺少专项 id'
    return
  }
  const silent = !!opts.silent
  if (silent) headerRefreshing.value = true
  else loading.value = true
  loadError.value = ''
  try {
    project.value = await getProject(projectId.value)
    if (activeTab.value === 'members') pendingMembersRefresh()
  } catch (e) {
    if (!silent) {
      project.value = null
      loadError.value = errorMessage(e)
    } else {
      ElMessage.error(`刷新失败：${errorMessage(e)}`)
    }
  } finally {
    loading.value = false
    headerRefreshing.value = false
  }
}

async function loadPhases() {
  if (!projectId.value) return
  phasesLoading.value = true
  phasesError.value = ''
  try {
    phases.value = await listPhases(projectId.value)
  } catch (e) {
    phasesError.value = errorMessage(e)
  } finally {
    phasesLoading.value = false
  }
}

const pendingMembers = computed(() => project.value?.pending_member_count || 0)
function pendingMembersRefresh() {
  /* 成员 tab 的待确认数来自 project，刷新由 loadProject 完成；此处仅保留调用点便于扩展 */
}

const memberIds = computed(() => (project.value?.members || []).map((m) => m.user_id))

/* ------------------------------------------------------------------ 头部信息 */
const STATUS_LABEL: Record<string, string> = { active: '进行中', expired: '已到期', archived: '已归档' }
/** ⚠️ 展示口径一律用 `effective_status`（`status` 是 DB 原值，不含派生的 expired） */
const statusOf = computed(() => project.value?.effective_status || project.value?.status || 'active')
const isArchived = computed(() => statusOf.value === 'archived')
const isExpired = computed(() => statusOf.value === 'expired')
const statusLabel = computed(() => STATUS_LABEL[statusOf.value] || statusOf.value || '-')
const statusTagType = computed(() => (statusOf.value === 'archived' ? 'info' : statusOf.value === 'expired' ? 'warning' : 'primary'))

const subTitle = computed(() => {
  const p = project.value
  if (!p) return '专项中心'
  const parts: string[] = []
  if (p.code) parts.push(p.code)
  parts.push(`负责人 ${p.owner_name || '—'}`)
  parts.push(`${p.member_count ?? 0} 名成员`)
  if ((p.duration_type || 'ongoing') === 'fixed' && p.end_at) {
    parts.push(p.days_left != null ? `至 ${fmtDate(p.end_at)}（剩 ${p.days_left} 天）` : `至 ${fmtDate(p.end_at)}`)
  } else {
    parts.push('长期专项')
  }
  return parts.join(' · ')
})

const readonlyBanner = computed(() => {
  if (isArchived.value) return '该专项已归档：只读保留，可恢复'
  if (isExpired.value) return '该专项已到期：当前只读，续期或归档后恢复写权限'
  return ''
})
const readonlyBannerDesc = computed(() =>
  isArchived.value
    ? '文档可下载、可预览；上传 / 编辑 / 成员管理 / 分期等写操作已关闭。恢复到「进行中」后可继续维护。'
    : '文档可下载、可预览；如需继续上传或编辑，请负责人在「设置」里续期（延长结束日期）。',
)

/* ------------------------------------------------------------------ Tab 切换（URL 同步） */
function goTab(tab: TabName) {
  activeTab.value = tab
  void router.replace({ query: { ...route.query, tab } })
}

function onTabChange(name: string | number) {
  const t = String(name) as TabName
  activeTab.value = t
  void router.replace({ query: { ...route.query, tab: t } })
  if (t === 'phases' && !phases.value.length) void loadPhases()
  if (t === 'documents' && !lib.tree.value) void lib.reloadAll()
  // 从别的 tab 回来：表格被重建，勾选要按 `selectedIds` 回填（否则"批量栏还在、行没勾上"）
  if (t === 'documents') void nextTick().then(() => syncTableSelection())
}

function initialTab(): TabName {
  const q = String(route.query.tab || '')
  if ((TABS as readonly string[]).includes(q)) return q as TabName
  return 'documents'
}

/**
 * 离开页面保护：编辑器/预览打开了没有？
 * 编辑器自身有未保存确认（DocEditor 内部 beforeunload + 关闭确认），
 * 这里只挡住"正在编辑还整页跳走"这一种最危险的情况。
 */
onBeforeRouteLeave(async () => {
  if (editorVisible.value) {
    try {
      await ElMessageBox.confirm('编辑器还开着，离开页面会关闭编辑器（未保存的修改会丢失）。是否继续？', '离开页面', {
        type: 'warning',
        confirmButtonText: '仍要离开',
        cancelButtonText: '留在本页',
      })
      return true
    } catch {
      return false
    }
  }
  return true
})

async function refreshCurrent() {
  await loadProject({ silent: true })
  if (activeTab.value === 'documents') await lib.reloadAll()
  if (activeTab.value === 'phases') await loadPhases()
  ElMessage.success('已刷新')
}

/* ------------------------------------------------------------------ 文档库交互 */
const treeCollapsed = ref(false)
const tableRef = ref<{
  clearSelection: () => void
  toggleRowSelection: (row: ProjectDocument, selected?: boolean) => void
} | null>(null)
const dragActive = ref(false)
let dragDepth = 0

const emptyText = computed(() => {
  if (lib.loadError.value) return '加载失败'
  if (lib.isSearching.value) return '没有符合条件的文档'
  if (lib.folderId.value != null) return '这个文件夹还是空的'
  return '还没有上传任何文档'
})

/**
 * 行类名：**同时承担"行 → 文档"的索引**（需求 3/4 的行级委托靠它把 `<tr>` 认回来）。
 * `el-table` 不会给 `<tr>` 写 `data-row-key`，`row-class-name` 是唯一稳定的钩子。
 */
function rowClass({ row }: { row: Record<string, unknown> }) {
  const d = row as unknown as ProjectDocument
  return `${ROW_CLASS_PREFIX}${d.id}${d.in_trash ? ' is-trash' : ''}`
}

function kindTagType(kind: string): 'primary' | 'success' | 'warning' | 'info' {
  if (kind === 'editable') return 'primary'
  if (kind === 'preview') return 'success'
  if (kind === 'legacy') return 'warning'
  return 'info'
}

/** el-table 勾选变化：写回 composable（`selected` / `selectedIds` 由 composable 统一维护） */
function onTableSelectionChange(rows: ProjectDocument[]) {
  lib.onSelectionChange(rows)
}

/**
 * 文档库写操作后的统一刷新（删除/移动/改名/回收站后调用）。
 * ⚠️ `loadDocs()` 会清空勾选：表格内部还留着旧的 selection，必须同时 `clearSelection()`，
 * 否则会出现"批量栏消失了、但行还是高亮的"错位（composable 与组件两份状态不一致）。
 */
async function refreshDocsList() {
  await lib.loadDocs()
  tableRef.value?.clearSelection()
}

/** 点行 = 预览（kind 决定预览器；不支持预览的类型给提示而不是静默） */
function onRowClick(row: ProjectDocument, column?: { type?: string } | null) {
  if (column?.type === 'selection') return
  if (!canPreviewDoc(row)) return
  if (!lib.canDownload.value) {
    ElMessage.warning('当前没有预览/下载权限')
    return
  }
  openPreview(row)
}

function onNameClick(row: Partial<ProjectDocument>) {
  if (canPreviewDoc(row) && lib.canDownload.value) openPreview(row)
  else if (!canPreviewDoc(row)) ElMessage.info(`「${extLabel(row)}」不支持在线预览，请点击「下载」后用本地软件打开`)
}

/* ------------------------------------------------------------------ 需求 1：列表 / 网格视图切换（localStorage 记忆） */
/**
 * 视图偏好按**用户 + 专项无关**存（`dsj_doc_view`）：同一个人的浏览习惯在哪个专项里都一样，
 * 且用 `storageGet` 兜底坏数据（隐私模式 / 手改 localStorage 不会让页面白屏）。
 */
const VIEW_KEY = 'dsj_doc_view'
const savedView = storageGet<string>(VIEW_KEY, 'list')
const libView = ref<'list' | 'grid'>(savedView === 'grid' ? 'grid' : 'list')
/**
 * 切换视图时 el-table 会重建（`v-if`）：用 key 强制重建，重建完成后把"当前勾选"回填进去，
 * 保证"在网格里勾了 3 个 → 切回列表仍是这 3 个被选中"（反之亦然）。
 */
const tableRefreshKey = ref(0)

/** 把 `selectedIds` 回灌到 el-table 的 selection 列（切换视图/刷新数据后勾选不丢） */
function syncTableSelection() {
  const tbl = tableRef.value
  if (!tbl || libView.value !== 'list') return
  const ids = libSelectedIds.value
  tbl.clearSelection()
  if (!ids.length) return
  for (const d of libDocs.value) {
    if (ids.includes(d.id)) tbl.toggleRowSelection(d, true)
  }
}

/**
 * 列表视图的行级委托（右键菜单 + 整行拖拽移动）。
 *
 * 为什么不用 `el-table` 的 `@row-contextmenu`：
 * 该事件在行内**任意子元素**上右键都会触发，而"空白区域菜单"依赖行上 `@contextmenu.prevent`
 * （= preventDefault + stopPropagation）——两个都接会互相覆盖（实测右键行弹出的是空白菜单）。
 * `el-table` 又没有"行 draggable"的透传，所以统一用**外层容器上的一个委托监听**：
 *
 * - `mousedown`：命中数据行 → 给该 `<tr>` 补 `draggable`（无 `edit` 能力时补 `false`）；
 * - `dragstart`：冒泡上来 → 按行找文档 → `beginDrag`（拖整行，不限于名字列）；
 * - `contextmenu`：命中行 = 文件菜单；没命中 = 空白区域菜单。
 *
 * 行与文档的对应靠 `el-table` 的 **`row-class-name`**：el-table 不会给 `<tr>` 加 `data-row-key`，
 * 但 `row-class-name` 会写进 `<tr class>`，所以这里把文档 id 编进类名（`doc-row-{id}`），
 * 委托时用 `closest('[class*="doc-row-"]')` 取回（比给每个单元格挂监听稳定得多）。
 */
const ROW_CLASS_PREFIX = 'doc-row-'
const tableDocIndex = new Map<number, ProjectDocument>()

function syncTableDocIndex() {
  tableDocIndex.clear()
  for (const d of libDocs.value) tableDocIndex.set(d.id, d)
}

/** 从事件目标找"所在行"的文档；不在数据行里返回 `null` */
function rowDocOf(evt: Event): ProjectDocument | null {
  const target = evt.target as HTMLElement | null
  if (!target || typeof target.closest !== 'function') return null
  const tr = target.closest('tr.el-table__row') as HTMLElement | null
  if (!tr) return null
  const m = /(?:^|\s)doc-row-(\d+)(?:\s|$)/.exec(tr.className || '')
  if (!m) return null
  return tableDocIndex.get(Number(m[1])) || null
}

function onTableContextMenu(evt: MouseEvent) {
  const target = evt.target as HTMLElement
  if (!target || typeof target.closest !== 'function') return
  // 表头/分页/空态：保留浏览器默认菜单（用户可能只是想复制文字）
  if (target.closest('.pager, .lib-empty, .grid-empty, .el-table__header-wrapper')) return
  const doc = rowDocOf(evt)
  if (doc) {
    evt.preventDefault()
    evt.stopPropagation()
    openContextMenu({ x: evt.clientX, y: evt.clientY, kind: 'doc', doc })
    return
  }
  // 没命中行 = 表格空白（最后一页行数少时的留白等）
  onBlankContextMenu(evt)
}

/** 整行拖拽：`dragstart` 冒泡上来后按行找文档 */
function onTableDragStart(evt: DragEvent) {
  const doc = rowDocOf(evt)
  if (!doc) return
  onDocDragStart(doc, evt)
}

/**
 * 整行拖拽的"使能"：浏览器只认**发起拖拽的元素自身**的 `draggable`。
 * `el-table` 不支持给 `<tr>` 传该属性，所以按下那一刻给命中行补上；
 * 无 `edit` 能力时补 `false`（拖动只会得到"禁止"光标，不如直接不给拖）。
 */
function onTableRowMousedown(evt: MouseEvent) {
  const target = evt.target as HTMLElement
  if (!target || typeof target.closest !== 'function') return
  if (target.closest('.el-checkbox, .el-link, .el-dropdown, .el-button')) return
  const doc = rowDocOf(evt)
  if (!doc) return
  const tr = target.closest('tr') as HTMLElement | null
  if (!tr) return
  tr.setAttribute('draggable', libCanEdit.value ? 'true' : 'false')
  // 拖拽结束 / 取消 / 普通点击松手后撤掉属性，避免残留状态影响下一次
  const cleanup = () => {
    tr.removeAttribute('draggable')
    window.removeEventListener('dragend', cleanup)
    window.removeEventListener('mouseup', cleanup)
  }
  window.addEventListener('dragend', cleanup)
  window.addEventListener('mouseup', cleanup)
}

/**
 * 行委托用的 id 索引：`libDocs` 一变就重建（id 才是稳定 key）。
 * `immediate: true` 让首屏渲染前索引就绪——委托监听读不到索引时只是"当空白区域处理"，
 * 不会抛错，但要保证右键/拖拽第一时间可用。
 */
watch(libDocs, () => syncTableDocIndex(), { immediate: true })

/** 记住用户选择（localStorage）+ 切换后回填勾选 */
watch(libView, async (v) => {
  storageSet(VIEW_KEY, v)
  tableRefreshKey.value += 1
  await nextTick()
  syncTableSelection()
})

/**
 * `libSelectedIds`（composable 里是 ref）在模板中会被解包成数组，
 * 但 script 里读取必须用 `.value`；这里派生一个只读集合，给模板 / 判断共用。
 */
const libSelectedIdSet = computed(() => new Set(libSelectedIds.value))
/** 正在拖拽的 id 集合（模板里不能用 `computed.includes`） */
const draggingDocIds = computed(() => lib.draggingDocIds.value)
const draggingFolderIds = computed(() => lib.draggingFolderIds.value)
const draggingDocIdSet = computed(() => new Set(draggingDocIds.value))

/* ------------------------------------------------------------------ 需求 3：右键菜单 */

interface CtxState {
  visible: boolean
  x: number
  y: number
  /** 目标类型：决定"点了之后把动作作用在谁身上" */
  kind: 'doc' | 'folder' | 'blank'
  doc: ProjectDocument | null
  folder: ProjectFolderNode | null
  /** 网格里右键文件夹卡片时的 id（树里找不到时也能用） */
  folderId: number | null
  folderName: string
}
const ctx = ref<CtxState>({ visible: false, x: 0, y: 0, kind: 'blank', doc: null, folder: null, folderId: null, folderName: '' })

const menuCaps = computed(() => toMenuCaps(caps.value))
/** 可编辑类型为空（字典没加载 / 后端把 editable 清空）时，"新建文档"置灰并说明原因 */
const newDocDisabledHint = computed(() => {
  if (!docKind.ready) return '文件类型字典未加载，暂时无法新建文档（可刷新页面重试）'
  const exts = docKind.extsOf('editable')
  return exts && exts.length ? '' : '后端没有配置可在线编辑的文件类型'
})

const ctxItems = computed<DocMenuItem[]>(() => {
  const c = menuCaps.value
  if (ctx.value.kind === 'doc' && ctx.value.doc) return buildDocMenu(ctx.value.doc, c)
  if (ctx.value.kind === 'folder') return buildFolderMenu(c)
  return buildBlankMenu(c, { newDocDisabledHint: newDocDisabledHint.value })
})

/** 通用打开：先关掉上一次的，再定位（`contextmenu` 自带 clientX/Y，无需自己算） */
function openContextMenu(payload: Partial<CtxState> & { x: number; y: number }) {
  ctx.value = {
    visible: true,
    x: payload.x,
    y: payload.y,
    kind: payload.kind || 'blank',
    doc: payload.doc ?? null,
    folder: payload.folder ?? null,
    folderId: payload.folderId ?? payload.folder?.id ?? null,
    folderName: payload.folderName ?? payload.folder?.name ?? '',
  }
}

/**
 * 列表：整行右键 → 文件菜单。
 *
 * ⚠️ **逐个文件行挂原生 `@contextmenu`**，而不用 el-table 的 `@row-contextmenu`：
 * 该事件在行内**任意子元素**上右键都会触发（包括表头/固定列/名字链接……），
 * 而空白区域的菜单又依赖"行上的 `.prevent` 会 stopPropagation"——
 * 两者都接会互相覆盖（实测：右键行出的却是"新建文件夹/上传文件"这一套空白菜单）。
 * 原生监听 + `.prevent`（= preventDefault + stopPropagation）+ `@click.stop` 不干扰行点击，
 * 语义最清楚：**这一行**上的右键只属于这一行。
 */
/** 网格：文件卡片右键 */
function onGridDocMenu(doc: ProjectDocument, evt: MouseEvent) {
  openContextMenu({ x: evt.clientX, y: evt.clientY, kind: 'doc', doc })
}

/** 网格：文件夹卡片右键 */
function onGridFolderMenu(folder: ProjectFolderNode, evt: MouseEvent) {
  openContextMenu({ x: evt.clientX, y: evt.clientY, kind: 'folder', folder })
}

/**
 * 表格 / 网格**空白区域**右键（需求 3）。
 *
 * 命中判断：行/卡片上的 `@contextmenu.prevent`（Vue 修饰符会 `stopPropagation`）不会冒泡到这里，
 * 所以"能收到这个事件"本身就说明右键落在空白处；再用 `defaultPrevented` 兜一层
 * （表格内部某些区域自己 preventDefault 了，不该再叠一个菜单）。
 * 表头/分页/空态/批量栏保留浏览器默认菜单（用户可能只是想复制文字）。
 */
function onBlankContextMenu(evt: MouseEvent) {
  if (evt.defaultPrevented) return
  const target = evt.target as HTMLElement | null
  if (!target) return
  // 表头、分页、空态按钮上右键不接管（保留浏览器默认，避免"想复制文件名却弹菜单"）
  if (target.closest('.el-table__header-wrapper, .pager, .batch-bar, .grid-empty, .lib-empty')) return
  evt.preventDefault()
  ctx.value = { visible: false, x: evt.clientX, y: evt.clientY, kind: 'blank', doc: null, folder: null, folderId: null, folderName: '' }
  // 同一帧里连续打开会被 `watch` 合并：先关再开，保证"再次右键空白处"也能定位
  void nextTick(() => openContextMenu({ x: evt.clientX, y: evt.clientY, kind: 'blank' }))
}

/** 菜单项分发（**能力已在构造时过滤/置灰**，这里只负责执行 + 复用现有 action） */
function onCtxSelect(action: string) {
  const a = action as DocMenuAction
  const st = ctx.value
  const doc = st.doc
  switch (a) {
    case 'preview':
      if (doc) openPreview(doc)
      break
    case 'edit':
      if (doc) openEditor(doc)
      break
    case 'download':
      if (doc) void lib.downloadOne(doc)
      break
    case 'rename':
      if (st.kind === 'folder') {
        const node = folderNodeOf(st.folderId)
        if (node) openRenameFolder(node)
      } else if (doc) {
        void lib.renameDoc(doc)
      }
      break
    case 'move':
      if (doc) openMove(doc)
      break
    case 'versions':
      if (doc) {
        versionDoc.value = doc
        versionsVisible.value = true
      }
      break
    case 'trash':
      if (st.kind === 'folder') removeFolderById(st.folderId)
      else if (doc) void lib.trashOne(doc)
      break
    case 'purge':
      if (doc) void lib.purgeOne(doc)
      break
    case 'restore':
      if (doc) void lib.restoreOne(doc)
      break
    case 'open-folder':
      if (st.folderId != null) lib.selectFolder(st.folderId)
      break
    case 'new-folder':
      openCreateFolder(null)
      break
    case 'new-doc':
      newDocVisible.value = true
      break
    case 'upload':
      pickFiles()
      break
    default:
      break
  }
}

/** 在树的扁平列表里按 id 找回文件夹节点（右键网格文件夹卡片时用） */
function folderNodeOf(folderId: number | null): ProjectFolderNode | null {
  if (folderId == null) return null
  const walk = (list: ProjectFolderNode[]): ProjectFolderNode | null => {
    for (const n of list) {
      if (n.id === folderId) return n
      const hit = walk(n.children || [])
      if (hit) return hit
    }
    return null
  }
  return walk(libTree.value?.folders || [])
}

function removeFolderById(folderId: number | null) {
  if (folderId == null) return
  // 树里可能找不到（例如搜索态）：用最小形状兜底；`removeFolder` 只用 id 与 name
  const node = folderNodeOf(folderId) || ({ id: folderId, name: ctx.value.folderName || '该文件夹' } as ProjectFolderNode)
  void lib.removeFolder(node)
}

/* ------------------------------------------------------------------ 需求 4：拖拽移动 */

/** 左侧树上的放置目标（由 DocFolderTree 通过 `v-model:drop-folder-id` 双向同步） */
const treeDropFolderId = ref<number | string | null>(null)
/** 网格里拖到文件夹卡片上的目标 */
const gridDropFolderId = ref<number | string | null>(null)

/** 列表视图：文件行开始拖（插槽里的 `row` 是 ep 的 `DefaultRow`，这里收紧成 `ProjectDocument`） */
function onDocDragStart(row: Partial<ProjectDocument>, evt: DragEvent) {
  const doc = row as ProjectDocument
  if (!libCanEdit.value || !evt.dataTransfer) {
    evt.preventDefault()
    return
  }
  evt.dataTransfer.effectAllowed = 'move'
  // 这两个自定义类型是"内部移动"的标记（文件夹树 / 网格靠它区分上传，见 onTreeDrop 的说明）
  evt.dataTransfer.setData('application/x-dsj-doc', String(doc.id))
  // 勾选多行时拖任意一行 = 拖整批（`beginDrag` 内部判定），这里只把 draggable 的 text/plain 摘要带上
  const batch = libSelectedIds.value.includes(doc.id) && libSelectedIds.value.length > 1
  evt.dataTransfer.setData('text/plain', batch ? `移动 ${libSelectedIds.value.length} 项` : doc.name)
  lib.beginDrag('list', { docs: [doc] })
}

/** 网格：卡片开始拖（文档 / 文件夹） */
function onGridDragStart(payload: { docs: ProjectDocument[]; folders: ProjectFolderNode[] }) {
  lib.beginDrag('grid', payload)
}

/**
 * 需求 4：**拖拽移动 vs 拖拽上传**的判据（页面级唯一实现）。
 * ① `types` 含 `Files` → 系统文件（上传）；
 * ② 否则若能读出我们自己的 `application/x-dsj-doc|folder` 标记 → 库内移动。
 *
 * 两侧都做了**交叉校验**：
 * - 左侧树：`types.includes('Files')` 判上传，且 drop 时还会再 `getData` 确认不是内部移动
 *   （见 `DocFolderTree.vue: onDropOnNode`）——反过来若某浏览器在 `types` 里丢了自定义类型，
 *   `getData` 仍能读出 → 按移动处理；
 * - 列表行：`dragstart` 只来自本页面设置 `draggable` 的元素，不可能是系统文件，故只 `setData` 标记。
 */
function readDragPayload(dt: DataTransfer | null): { docs: ProjectDocument[]; folders: ProjectFolderNode[] } | null {
  if (!dt) return null
  const types = Array.from(dt.types || [])
  if (types.includes('Files')) return null
  const docIds = (dt.getData('application/x-dsj-doc') || '').split(',').filter(Boolean).map(Number).filter((n) => Number.isFinite(n))
  const folderIds = (dt.getData('application/x-dsj-folder') || '').split(',').filter(Boolean).map(Number)
  if (!docIds.length && !folderIds.length) return null
  const docs: ProjectDocument[] = docIds.length ? libDocs.value.filter((d) => docIds.includes(d.id)) : [...lib.dragState.docs]
  const folders: ProjectFolderNode[] = folderIds.length
    ? folderIds.map((id) => folderNodeOf(id)).filter((f): f is ProjectFolderNode => !!f)
    : [...lib.dragState.folders]
  return { docs, folders }
}


/** 左侧树接收"拖移过来的文档/文件夹"：**先确认，再移动**（需求 4 的核心交互） */
async function onTreeDocsDrop(payload: { folderId: number | null; folder: ProjectFolderNode | null }) {
  treeDropFolderId.value = null
  // 先拷贝再结束拖拽态（`endDrag` 会清空 dragState；且树上的"可放置"高亮必须立刻消失）
  const moving = { docs: [...lib.dragState.docs], folders: [...lib.dragState.folders] }
  lib.endDrag()
  if (!moving.docs.length && !moving.folders.length) return
  const target = payload.folder || (payload.folderId != null ? folderNodeOf(payload.folderId) : null)
  // ⚠️ 用 `folderNodeOf` 找到的是**树里的完整节点**（含 `children`）：
  //    `isSelfOrDescendant` 靠 children 判断"不能移到自己的子树"，传一个只有 id/name 的薄对象会漏判。
  // `payload.folderId === null` 表示根目录「全部文件」——`target` 为 null 是合法的
  await confirmAndMove(moving.docs, moving.folders, target, payload.folderId == null)
}

/** 网格：把文件/文件夹拖到网格里某个文件夹卡片上 */
async function onGridDropMove(payload: { docs: ProjectDocument[]; folders: ProjectFolderNode[]; targetId: number }) {
  gridDropFolderId.value = null
  const moving = { docs: payload.docs, folders: payload.folders }
  lib.endDrag()
  const target = folderNodeOf(payload.targetId)
  await confirmAndMove(moving.docs, moving.folders, target)
}

/**
 * **确认 + 执行移动**（需求 4 的"确认后才调 `moveDocument`"）。
 *
 * 文案对齐网盘：
 * - 只有文件：`确认将 3 个文件移动到「XX 文件夹」？`
 * - 混有文件夹：`确认将 2 个文件、1 个文件夹移动到「XX 文件夹」？`
 * - 文件夹移动会提醒"下属文件一起移过去"（用户最容易误操作的一种）
 */
async function confirmAndMove(
  docs: ProjectDocument[],
  folders: ProjectFolderNode[],
  target: ProjectFolderNode | null,
  allowRoot = false,
) {
  if (target == null && !allowRoot) {
    // 目标节点刚被别人删掉 / 树已刷新：给出原因而不是"拖了没反应"
    ElMessage.warning('目标文件夹已不存在，请刷新后重试')
    return
  }
  const plan = lib.planDragMove(docs, folders, target)
  if (!plan) {
    // 全部已在目标位置 / 移动到自己下面 → 给出明确原因，不要"松手了但什么也没发生"
    ElMessage.info(folders.length ? '目标位置与当前位置相同（或不能移到自身）' : '这些文件已经在目标文件夹里了')
    return
  }
  const parts: string[] = []
  if (plan.docs.length) parts.push(`${plan.docs.length} 个文件`)
  if (plan.folders.length) parts.push(`${plan.folders.length} 个文件夹`)
  const targetText = plan.targetId == null ? '「全部文件」（根目录）' : `「${plan.targetName} 文件夹」`
  const extra = plan.folders.length ? '（文件夹下属的文件会一起移动）' : ''
  try {
    await ElMessageBox.confirm(`确认将 ${parts.join('、')}移动到${targetText}？${extra}`, '移动确认', {
      type: 'info',
      confirmButtonText: '移动',
      cancelButtonText: '取消',
      distinguishCancelAndClose: true,
    })
  } catch {
    return
  }
  await lib.applyDragMove(plan)
}

/** 网格里把文件拖到文件夹卡片上的"上传"分支（拖的是系统文件） */
function onGridDropUpload(payload: { targetId: number | null; files: FileList }) {
  gridDropFolderId.value = null
  onTreeDrop({ folderId: payload.targetId, files: payload.files })
}

/* ------------------------------------------------------------------ 网格：点击/勾选 */

/**
 * 网格里的文件夹勾选（文件夹不是文档，不进 `libSelectedIds`——批量下载/回收站只对文档有意义，
 * 混进来会让"删除 3 项"只删了 2 个文档 + 静默忽略 1 个文件夹）。仅用于视觉与"拖整批文件夹"。
 */
const gridSelectedFolderIds = ref<number[]>([])
const libGridSelectedFolderIds = computed(() => gridSelectedFolderIds.value)
function toggleFolderSelect(folderId: number, checked: boolean) {
  if (checked) gridSelectedFolderIds.value = [...gridSelectedFolderIds.value.filter((id) => id !== folderId), folderId]
  else gridSelectedFolderIds.value = gridSelectedFolderIds.value.filter((id) => id !== folderId)
}

/**
 * 网格里点卡片：
 * - 单击 = 预览（与列表"点行预览"一致）；
 * - 按住 Ctrl/⌘ 单击 = 勾选/取消（快速多选，不必先 hover 找勾选框）；
 * - 双击 = 打开（文件夹进入 / 文件进编辑器；不可编辑的文件退回预览）。
 */
function onGridDocClick(doc: ProjectDocument, evt: MouseEvent) {
  if (evt.ctrlKey || evt.metaKey || evt.shiftKey) {
    lib.toggleDocById(doc.id, !libSelectedIds.value.includes(doc.id))
    return
  }
  if (evt.detail > 1) return // 双击的第二下不再触发预览
  onRowClick(doc)
}

function onGridDocOpen(doc: ProjectDocument) {
  if (canEditDoc(doc) && libCanEdit.value) openEditor(doc)
  else if (canPreviewDoc(doc) && libCanDownload.value) openPreview(doc)
  else ElMessage.info(`「${extLabel(doc)}」不支持在线打开，请下载后用本地软件打开`)
}

/**
 * 网格里单击文件夹卡片：交给父组件"只清文档勾选、文件夹勾选保持"的语义——
 * 单击文件夹只做选中态切换（双击才进入，见 `@folder-open`），避免"想看一眼就跳走"。
 * 这里同时清掉**已勾选的文档**，防止"点了文件夹但批量栏还挂着 3 个文件"的错位。
 */
function onFolderCardSelect(folder: ProjectFolderNode) {
  lib.clearSelection()
  // 文件夹的选中是独立的视觉态；再次单击同一张卡片取消选中
  const idx = gridSelectedFolderIds.value.indexOf(folder.id)
  if (idx >= 0) gridSelectedFolderIds.value = gridSelectedFolderIds.value.filter((id) => id !== folder.id)
  else gridSelectedFolderIds.value = [...gridSelectedFolderIds.value, folder.id]
}

/* ------------------------------------------------------------------ 需求 5：新建文档 */
const newDocVisible = ref(false)

/**
 * 新建成功：刷新列表/树，**直接打开编辑器**（需求 5：点"创建"后立刻有内容可编辑）。
 *
 * ⚠️ `DocEditor` 是靠 `props.doc?.id` 触发 `init()` 的，
 * 所以必须传**后端返回的完整 doc**（含 `kind/ext/current_version`）——本地拼的对象会被判成不可编辑。
 * 同名冲突时后端自动改名 `xxx (2).md`，对话框已 toast 过实际文件名，这里不再重复提示。
 */
async function onNewDocCreated(doc: ProjectDocument) {
  if (!doc) return
  await Promise.all([lib.loadDocs(), lib.loadTree()])
  openEditor(doc)
}

/* 预览 */
const previewVisible = ref(false)
const previewDoc = ref<ProjectDocument | null>(null)
function openPreview(doc: Partial<ProjectDocument>) {
  if (!canPreviewDoc(doc)) {
    ElMessage.info('该格式不支持在线预览，请下载')
    return
  }
  previewDoc.value = doc as ProjectDocument
  previewVisible.value = true
}

/* 编辑器 */
const editorVisible = ref(false)
const editorDoc = ref<ProjectDocument | null>(null)
function openEditor(doc: Partial<ProjectDocument>) {
  if (!canEditDoc(doc)) {
    ElMessage.warning('该文件类型不支持在线编辑，请下载后用本地编辑器修改')
    return
  }
  editorDoc.value = doc as ProjectDocument
  editorVisible.value = true
}

/* 版本 */
const versionsVisible = ref(false)
const versionDoc = ref<ProjectDocument | null>(null)

/* 回收站 */
const trashVisible = ref(false)

/* 移动 */
const moveVisible = ref(false)
const moveDocs = ref<ProjectDocument[]>([])
const moveMode = ref<'doc' | 'folder'>('doc')
const moveFolderNode = ref<ProjectFolderNode | null>(null)

function openMoveSelected() {
  moveMode.value = 'doc'
  moveDocs.value = [...lib.selected.value]
  moveVisible.value = true
}

function openMove(doc: Partial<ProjectDocument>) {
  moveMode.value = 'doc'
  moveDocs.value = [doc as ProjectDocument]
  moveVisible.value = true
}

async function onMoved(targetId: number | null) {
  if (moveMode.value === 'folder' && moveFolderNode.value) {
    await lib.moveFolderTo(moveFolderNode.value, targetId)
    moveFolderNode.value = null
    return
  }
  await lib.moveSelected(targetId)
  // `moveSelected` 内部已 `loadDocs()` 并清空 `selectedIds`：表格内部的 selection 必须同步清掉
  tableRef.value?.clearSelection()
}

/* 文件夹弹窗 */
const folderDialogVisible = ref(false)
const folderDialogMode = ref<'create' | 'rename'>('create')
const folderParent = ref<ProjectFolderNode | null>(null)
const folderEditing = ref<ProjectFolderNode | null>(null)

function openCreateFolder(parent: ProjectFolderNode | null = null) {
  folderDialogMode.value = 'create'
  folderParent.value = parent
  folderEditing.value = null
  folderDialogVisible.value = true
}

function openRenameFolder(node: ProjectFolderNode) {
  folderDialogMode.value = 'rename'
  folderEditing.value = node
  folderDialogVisible.value = true
}

function onFolderDialogOk() {
  void lib.loadTree()
  void lib.loadDocs()
}

/* 行更多操作（与右键菜单走同一批 action；刷新后清掉表格内部勾选，避免"选中行已不在列表"） */
function onRowCommand(cmd: string, row: Partial<ProjectDocument>) {
  switch (cmd) {
    case 'rename':
      void lib.renameDoc(row)
      break
    case 'move':
      openMove(row)
      break
    case 'download':
      void lib.downloadOne(row)
      break
    case 'versions':
      versionDoc.value = row as ProjectDocument
      versionsVisible.value = true
      break
    case 'trash':
      void lib.trashOne(row)
      break
    case 'purge':
      void lib.purgeOne(row)
      break
    default:
      break
  }
}

function onDocSaved() {
  // 刷新后行对象被替换，el-table 的勾选会跟着丢：重新回填一次
  void lib.loadDocs().then(() => nextTick(() => syncTableSelection()))
  void lib.loadTree()
  void loadProject({ silent: true })
}

/**
 * 「另存为副本」成功后：**关闭编辑器**并刷新列表。
 * 原因：原文档已被他人改过（冲突场景），继续在原文档上编辑仍会 409；
 * 副本已经是新文档，用户在列表里打开它即可。DocEditor 内部已 toast 过一次，
 * 这里不再重复提示，避免出现两条相同的成功消息。
 */
async function onCopyCreated() {
  editorVisible.value = false
  await Promise.all([lib.loadDocs(), lib.loadTree()])
}

function onTrashChanged() {
  void lib.loadDocs()
  void lib.loadTree()
  void lib.loadTrashCount()
}

/* ------------------------------------------------------------------ 上传 */
const fileInput = ref<HTMLInputElement | null>(null)

function pickFiles() {
  if (!lib.canUpload.value) {
    ElMessage.warning('当前没有上传权限')
    return
  }
  fileInput.value?.click()
}

function onFilesPicked(evt: Event) {
  const input = evt.target as HTMLInputElement
  const files = input.files ? Array.from(input.files) : []
  input.value = ''
  if (!files.length) return
  lib.enqueue(files)
}

/** 拖拽进树上的文件夹：传给对应目录 */
function onTreeDrop(payload: { folderId: number | null; files: FileList }) {
  if (!lib.canUpload.value) {
    ElMessage.warning('当前没有上传权限（已归档 / 已到期 / 非成员）')
    return
  }
  if (payload.folderId !== lib.folderId.value) lib.selectFolder(payload.folderId)
  lib.enqueue(Array.from(payload.files), payload.folderId)
}

function isDirectoryItem(dt: DataTransfer | null): boolean {
  if (!dt) return false
  const items = dt.items
  for (let i = 0; i < items.length; i++) {
    const entry = (items[i] as DataTransferItem & { webkitGetAsEntry?: () => FileSystemEntry | null }).webkitGetAsEntry?.()
    if (entry && (entry as FileSystemDirectoryEntry).isDirectory) return true
  }
  return false
}

function onDragEnter(evt: DragEvent) {
  if (!lib.canUpload.value) return
  if (!evt.dataTransfer || !Array.from(evt.dataTransfer.types || []).includes('Files')) return
  dragDepth++
  dragActive.value = true
}

function onDragLeave() {
  dragDepth = Math.max(0, dragDepth - 1)
  if (dragDepth === 0) dragActive.value = false
}

function onMainDrop(evt: DragEvent) {
  dragDepth = 0
  dragActive.value = false
  if (!lib.canUpload.value) {
    ElMessage.warning('当前没有上传权限（已归档 / 已到期 / 非成员）')
    return
  }
  // 禁止拖入文件夹：浏览器不给目录路径，只有"文件"才有内容可传
  if (isDirectoryItem(evt.dataTransfer)) {
    ElMessage.warning('请上传文件，暂不支持拖入文件夹（可先打包成 zip，或进入该文件夹后逐个上传）')
    return
  }
  const files = evt.dataTransfer?.files
  if (!files || !files.length) return
  lib.enqueue(Array.from(files))
}

/* 成员邀请弹窗 */
const inviteVisible = ref(false)

/** 拖拽遮罩内也要阻止默认行为（否则 drop 不触发） */
function onDragOverCapture() {
  /* 仅用于在 capture 阶段 preventDefault，由模板上的 `.prevent` 完成 */
}

/* ------------------------------------------------------------------ 装载 */
onMounted(async () => {
  activeTab.value = initialTab()
  await docKind.ensureLoaded()
  await loadProject()
  if (project.value) {
    await lib.reloadAll()
    void lib.loadTrashCount()
  }
  if (activeTab.value === 'phases') void loadPhases()
})

watch(projectId, async (id, old) => {
  if (!id || id === old) return
  project.value = null
  phases.value = []
  lib.selectFolder(null)
  await loadProject()
  await lib.reloadAll()
})

onBeforeUnmount(() => {
  dragActive.value = false
})
</script>

<style lang="scss">
/*
 * 文件图标是**跨组件共用**的（文档表格 / 回收站 / 预览弹窗），
 * 因此放在**非 scoped** 的全局样式里——scoped 会让回收站之类的子组件用不上。
 * 命名统一 `doc-icon` 前缀，避免污染全局。
 */
.doc-icon {
  flex-shrink: 0;
  width: 30px;
  height: 22px;
  border-radius: 3px;
  font-size: 9px;
  font-weight: 700;
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  letter-spacing: 0.3px;
  font-family: var(--dsj-font-mono);
}
.doc-icon.i-img { background: #0ea5e9; }
.doc-icon.i-pdf { background: #dc2626; }
.doc-icon.i-sheet { background: #16a34a; }
.doc-icon.i-doc { background: #2f6bff; }
.doc-icon.i-ppt { background: #ea580c; }
.doc-icon.i-zip { background: #a16207; }
.doc-icon.i-txt { background: #64748b; }
.doc-icon.i-other { background: #94a3b8; }
</style>

<style scoped lang="scss">
.proj-detail { padding: 16px; }
.banner-ops { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }

/* ---------- Tab 栏（放入 .toolbar 以复用同一套卡片样式） ---------- */
.tabs-bar { align-items: center; flex-wrap: nowrap; padding: 4px 12px; }
.proj-tabs {
  :deep(.el-tabs__header) { margin: 0; }
  :deep(.el-tabs__nav-wrap::after) { display: none; }
  :deep(.el-tabs__content) { display: none; }
}
.tab-label { display: inline-flex; align-items: center; gap: 4px; }
.tab-badge { margin-left: 2px; :deep(.el-badge__content) { transform: translateY(-8px); } }
/* 我的能力 chips：短标签常显；详细口径改为点「?」看 popover（原来每个 chip 一个 tooltip，密集且文案长） */
.cap-chips {
  display: flex;
  align-items: center;
  gap: 4px;
  overflow: hidden;
  max-width: 46%;
  .cap-chip {
    font-size: 11px;
    color: var(--dsj-text-3);
    background: var(--dsj-bg);
    border-radius: 9px;
    padding: 0 6px;
    height: 18px;
    line-height: 18px;
    white-space: nowrap;
    flex-shrink: 0;
  }
  .cap-help {
    color: var(--dsj-text-3);
    cursor: pointer;
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    &:hover { color: var(--dsj-primary); }
  }
}
.cap-pop {
  font-size: 12px;
  line-height: 1.6;
  .cap-pop-title { font-weight: 600; margin-bottom: 6px; }
  ul { margin: 0; padding-left: 16px; }
  li { margin: 2px 0; }
  .cap-pop-foot { margin-top: 8px; color: var(--dsj-text-3); }
}
/* 「类型」列头的三档说明 popover */
.th-help { display: inline-flex; align-items: center; gap: 2px; cursor: pointer; }
.kind-pop {
  font-size: 12px;
  line-height: 1.6;
  .kind-pop-title { font-weight: 600; margin-bottom: 6px; }
  .kind-pop-row { display: flex; align-items: flex-start; gap: 8px; margin: 4px 0; }
}

/* ---------- 文档库布局：左树 + 右表 ---------- */
.lib { position: relative; }
.lib-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  background: var(--dsj-surface);
  border-radius: var(--dsj-radius);
  padding: 10px 12px;
  margin-bottom: 12px;
  box-shadow: var(--dsj-shadow);
}
.tree-toggle { margin-right: -4px; }
.crumbs { display: flex; align-items: center; min-width: 0; }
.lib-body { display: flex; gap: 12px; align-items: flex-start; }
.lib-tree {
  width: 248px;
  flex-shrink: 0;
  background: var(--dsj-surface);
  border-radius: var(--dsj-radius);
  box-shadow: var(--dsj-shadow);
  padding: 10px;
  max-height: calc(100vh - 300px);
  overflow: auto;
  position: sticky;
  top: 12px;
  &.hidden { display: none; }
}
.lib-main {
  flex: 1;
  min-width: 0;
  background: var(--dsj-surface);
  border-radius: var(--dsj-radius);
  box-shadow: var(--dsj-shadow);
  overflow: hidden;
}

/* ---------- 表格 ---------- */
.doc-table { width: 100%; }
.name-cell { display: flex; align-items: center; gap: 8px; min-width: 0; }
.doc-name {
  cursor: pointer;
  color: var(--dsj-text-1);
  &:hover { color: var(--dsj-primary); text-decoration: underline; }
}
.ver-chip {
  font-size: 10px;
  color: var(--dsj-text-3);
  background: var(--dsj-bg);
  border-radius: 3px;
  padding: 0 4px;
  flex-shrink: 0;
}
.type-cell { display: flex; align-items: center; gap: 6px; }
.who { display: flex; align-items: center; gap: 6px; min-width: 0; font-size: 12px; }
.row-ops { display: flex; align-items: center; gap: 12px; }
:deep(.el-table__row) { cursor: pointer; }
:deep(.el-table__row.is-trash) { opacity: 0.6; }

.lib-empty { padding: 8px 0; }
.empty-ops { display: flex; gap: 8px; justify-content: center; margin-bottom: 8px; }
.empty-hint { font-size: 12px; }

/* ---------- 需求 1：视图切换 ---------- */
.view-switch {
  flex-shrink: 0;
  :deep(.el-radio-button__inner) {
    padding: 8px 10px;
    display: inline-flex;
    align-items: center;
  }
  :deep(.el-radio-button__original-radio:checked + .el-radio-button__inner) {
    box-shadow: -1px 0 0 0 var(--dsj-primary);
  }
}

/* ---------- 需求 4：拖移提示条 / 源行半透明 ---------- */
.move-hint-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  padding: 8px 12px;
  border-radius: var(--dsj-radius);
  background: var(--dsj-primary-soft);
  border: 1px dashed var(--dsj-primary);
  color: var(--dsj-primary);
  font-size: 12px;
  b { margin: 0 2px; }
}
.name-cell {
  border-radius: var(--dsj-radius-sm);
  &.is-dragging { opacity: 0.45; }
}
:deep(.el-table__row:has(.name-cell.is-dragging)) { opacity: 0.5; }

/* ---------- 网格骨架 / 空态 ---------- */
.grid-skeleton {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(168px, 1fr));
  gap: 12px;
  padding: 14px 16px;
}
.gs-card {
  border: 1px solid var(--dsj-border-soft);
  border-radius: 10px;
  padding: 12px;
  min-height: 132px;
}
.grid-empty { padding: 32px 0; }

/* ---------- 拖拽遮罩 ---------- */
.drop-mask {
  position: absolute;
  inset: 0;
  z-index: 1500;
  background: rgba(47, 107, 255, 0.06);
  border: 2px dashed var(--dsj-primary);
  border-radius: var(--dsj-radius);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  pointer-events: none;
  .drop-ic { font-size: 42px; color: var(--dsj-primary); }
  .drop-text { font-size: 15px; font-weight: 600; color: var(--dsj-primary); }
  .drop-sub { font-size: 12px; }
}
.hidden-input { display: none; }
.pager {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  padding: 10px 16px;
  border-top: 1px solid var(--dsj-border-soft);
}
.pager-tip { margin-right: auto; color: var(--dsj-text-3); font-size: 12px; }
</style>
