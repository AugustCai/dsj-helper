<template>
  <div class="page detail-page">
    <!-- 顶部 sticky 状态条 -->
    <div class="statusbar sticky-bar">
      <div class="sb-left">
        <el-button text :icon="ArrowLeft" class="back" @click="goBack" />
        <div class="title-wrap">
          <div class="title-row">
            <CopyText :text="fullName" :mono="true" class="res-title" />
            <StateTag v-if="detail" :state="detail.state" glow />
            <el-tag v-if="detail" size="small" effect="plain" class="mono">模式 {{ detail.update_mode }}</el-tag>
            <el-tag v-if="detail?.level === 'important'" size="small" type="danger" effect="plain">重点</el-tag>
            <el-tag v-if="detail && detail.enabled === false" size="small" type="info">已停用</el-tag>
          </div>
          <div v-if="detail" class="title-sub text-3">
            <span>{{ detail.ds_name || '-' }}</span>
            <span class="sep">·</span>
            <span>最近更新 {{ fromNow(detail.last_update_time) }}</span>
            <span class="sep">·</span>
            <span>负责人 {{ detail.owner_name || '-' }}</span>
          </div>
        </div>
      </div>
      <div class="sb-right">
        <el-button :icon="Refresh" size="small" :loading="checking" v-has-perm="'inspect:run_now'" @click="checkNow">立即巡检</el-button>
        <el-button :icon="Edit" size="small" v-has-perm="'resource:write'" @click="editVisible = true">编辑</el-button>
        <el-button :icon="DocumentAdd" size="small" v-has-perm="'task:edit'" @click="toTask">转任务</el-button>
        <el-dropdown trigger="click" @command="onCommand">
          <el-button size="small" :icon="MoreFilled" />
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="links">相关系统</el-dropdown-item>
              <el-dropdown-item command="batch-toggle" v-has-perm="'resource:write'">
                {{ detail?.enabled === false ? '启用资源' : '停用资源' }}
              </el-dropdown-item>
              <el-dropdown-item command="copy">复制表名</el-dropdown-item>
              <el-dropdown-item command="delete" v-has-perm="'resource:delete'" divided>删除资源</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </div>

    <!-- 加载 / 错误 -->
    <div v-if="loading && !detail" class="card mt-16"><el-skeleton :rows="8" animated /></div>
    <PageError v-else-if="loadError" class="mt-16" :error="loadError" @retry="loadAll" />

    <template v-else-if="detail">
      <!-- 快捷指标条 -->
      <div class="kpis">
        <div class="kpi-card mini">
          <div class="kpi-label">最近更新</div>
          <div class="kpi-value sm">{{ fromNow(detail.last_update_time) }}</div>
          <div class="kpi-sub">{{ fmtTimeSec(detail.last_update_time) }}</div>
        </div>
        <div class="kpi-card mini">
          <div class="kpi-label">当日增量</div>
          <div class="kpi-value sm" :class="deltaClass"><DeltaNumber :value="detail.today_delta" compact /></div>
          <div class="kpi-sub" title="环比昨日">较昨日 <DeltaNumber :value="dayOverDay" compact pct /></div>
        </div>
        <div class="kpi-card mini">
          <div class="kpi-label">
            全表数据量
            <el-tooltip v-if="detail.row_count_exact === false" content="估算值（元数据统计）" placement="top">
              <el-icon class="text-3"><InfoFilled /></el-icon>
            </el-tooltip>
          </div>
          <div class="kpi-value sm">{{ fmtNumber(detail.row_count) }}</div>
          <div class="kpi-sub">统计策略 {{ labelOf(COUNT_STRATEGIES, detail.count_strategy) }}</div>
        </div>
        <div class="kpi-card mini">
          <div class="kpi-label">连续正常天数</div>
          <div class="kpi-value sm text-success">{{ detail.normal_streak_days ?? '-' }}</div>
          <div class="kpi-sub">上次巡检耗时 {{ fmtDuration(detail.last_check_duration_ms) }}</div>
        </div>
      </div>

      <el-tabs v-model="tab" class="tabs" @tab-change="onTabChange">
        <!-- 概览 -->
        <el-tab-pane label="概览" name="overview">
          <div class="grid grid-2">
            <div class="card">
              <div class="card-head"><h3 class="card-title">基本信息</h3></div>
              <el-descriptions :column="2" border size="small" class="desc">
                <el-descriptions-item label="数据源">
                  <CopyText :text="detail.ds_name" />
                  <span class="text-3 text-12"> · {{ (detail.ds_type || '').toUpperCase() }}</span>
                </el-descriptions-item>
                <el-descriptions-item label="库/Schema">{{ detail.schema_name || '-' }}</el-descriptions-item>
                <el-descriptions-item label="表名"><span class="mono">{{ detail.object_name }}</span></el-descriptions-item>
                <el-descriptions-item label="更新模式">{{ labelOf(UPDATE_MODES, detail.update_mode) }}</el-descriptions-item>
                <el-descriptions-item label="更新判定列"><span class="mono">{{ detail.time_column || '-' }}</span></el-descriptions-item>
                <el-descriptions-item label="巡检周期">{{ fmtSeconds(detail.inspect_interval_sec) }}</el-descriptions-item>
                <el-descriptions-item label="负责人">{{ detail.owner_name || '-' }}</el-descriptions-item>
                <el-descriptions-item label="备份负责人">{{ detail.backup_owner_name || '-' }}</el-descriptions-item>
                <el-descriptions-item label="分类">{{ detail.category_name || categoryPath || '-' }}</el-descriptions-item>
                <el-descriptions-item label="标签">
                  <template v-if="(detail.tags || []).length">
                    <el-tag v-for="t in detail.tags" :key="t" size="small" type="info" effect="plain" class="mr-4">{{ t }}</el-tag>
                  </template>
                  <span v-else class="text-3">-</span>
                </el-descriptions-item>
                <el-descriptions-item label="维护时间" :span="2">{{ fmtTimeSec(detail.updated_at) }}</el-descriptions-item>
                <el-descriptions-item label="备注" :span="2">{{ detail.description || '-' }}</el-descriptions-item>
              </el-descriptions>
            </div>
            <div class="card">
              <div class="card-head">
                <h3 class="card-title">相关外部系统</h3>
                <span class="text-3 text-12">仅跳转，不携带参数</span>
              </div>
              <div v-if="appLinks.length" class="links">
                <el-button v-for="l in appLinks" :key="l.id" @click="openLink(l)">
                  <el-icon class="mr-4"><Link /></el-icon>{{ l.name }}
                  <el-icon class="ml-4 ext"><TopRight /></el-icon>
                </el-button>
              </div>
              <EmptyState v-else description="管理员可在「应用导航」中配置挂载到资源的系统" />
              <el-divider />
              <div class="card-head"><h3 class="card-title">最近状态事件</h3></div>
              <el-timeline v-if="events.length" class="event-timeline">
                <el-timeline-item
                  v-for="e in events.slice(0, 5)"
                  :key="e.id"
                  :timestamp="fmtTimeSec(e.occurred_at || e.created_at)"
                  :color="eventColor(e)"
                  placement="top"
                >
                  <div class="event-text">
                    <span class="bold">{{ eventLabel(e) }}</span>
                    <span v-if="e.detail" class="text-3"> · {{ e.detail }}</span>
                  </div>
                </el-timeline-item>
              </el-timeline>
              <EmptyState v-else description="暂无状态变化事件" :image-size="60" />
            </div>
          </div>
          <div class="card mt-16">
            <div class="card-head">
              <h3 class="card-title">近 7 天走势</h3>
              <el-link type="primary" :underline="false" @click="tab = 'timeline'">查看完整轨迹 →</el-link>
            </div>
            <EChart v-if="hasSeries" :option="miniTrendOption" height="220px" />
            <EmptyState v-else description="暂无采集数据" />
          </div>
        </el-tab-pane>

        <!-- 更新轨迹 -->
        <el-tab-pane label="更新轨迹" name="timeline" lazy>
          <div class="card">
            <div class="card-head">
              <div class="flex gap-8">
                <el-radio-group v-model="range" size="small" @change="loadSeries">
                  <el-radio-button value="24h">24 小时</el-radio-button>
                  <el-radio-button value="7d">7 天</el-radio-button>
                  <el-radio-button value="30d">30 天</el-radio-button>
                  <el-radio-button value="90d">90 天</el-radio-button>
                </el-radio-group>
                <el-select v-model="metric" size="small" style="width: 130px">
                  <el-option label="日增量" value="delta" />
                  <el-option label="全表量" value="row_count" />
                  <el-option label="检查次数" value="checks" />
                </el-select>
              </div>
              <span class="text-3 text-12">数据来自巡检快照，悬停查看明细</span>
            </div>
            <EChart v-if="hasSeries" :option="trendOption" height="260px" />
            <EmptyState v-else :description="seriesFailed ? '轨迹接口暂不可用' : '所选时间窗内暂无采集数据'" />
          </div>

          <div class="card mt-16">
            <div class="card-head">
              <h3 class="card-title">更新日历热力图</h3>
              <div class="flex gap-8 text-12 text-3">
                <span>未更新</span>
                <span class="heat-legend">
                  <span v-for="lv in heatScale" :key="lv.v" class="heat-sq" :style="{ background: lv.color }" />
                </span>
                <span>高更新量</span>
              </div>
            </div>
            <div v-if="heatDays.length" class="heat-grid">
              <el-tooltip
                v-for="d in heatDays"
                :key="d.date"
                placement="top"
                :content="`${d.date}　${d.updated ? `更新 ${fmtNumber(d.value)} 行` : d.checked ? '采集正常但无更新' : '未采集'}`"
              >
                <div class="heat-cell" :style="{ background: d.color }" :class="{ today: d.isToday }" />
              </el-tooltip>
            </div>
            <EmptyState v-else description="暂无日历数据" :image-size="60" />
            <div class="heat-axis text-3 text-12">
              <span v-if="heatDays.length">{{ heatDays[0].date }}</span>
              <span>（每天一格，颜色深浅=当日更新量）</span>
              <span v-if="heatDays.length">{{ heatDays[heatDays.length - 1].date }}</span>
            </div>
          </div>

          <!-- 数据差异面板 -->
          <div class="card mt-16">
            <div class="card-head">
              <h3 class="card-title">数据差异分析</h3>
              <div class="flex gap-8">
                <el-date-picker
                  v-model="diffDate"
                  type="date"
                  size="small"
                  value-format="YYYY-MM-DD"
                  placeholder="选择日期"
                  :clearable="false"
                  style="width: 150px"
                  @change="loadPartitions"
                />
                <el-button size="small" :icon="Refresh" :loading="partLoading" @click="loadPartitions">刷新</el-button>
              </div>
            </div>
            <div v-loading="partLoading">
              <div v-if="partition" class="diff-cards">
                <div class="diff-card">
                  <div class="k">分区总数</div>
                  <div class="v num">{{ fmtNumber(partition.total ?? partition.expected ?? '-') }}</div>
                </div>
                <div class="diff-card">
                  <div class="k">新增分区</div>
                  <div class="v num text-success">{{ fmtNumber((partition.added || []).length) }}</div>
                  <div v-if="(partition.added || []).length" class="tags">
                    <el-tag v-for="p in (partition.added || []).slice(0, 6)" :key="p" size="small" type="success" effect="plain">{{ p }}</el-tag>
                  </div>
                </div>
                <div class="diff-card">
                  <div class="k">缺失分区</div>
                  <div class="v num" :class="{ 'text-danger': (partition.missing || []).length }">{{ fmtNumber((partition.missing || []).length) }}</div>
                  <div v-if="(partition.missing || []).length" class="tags">
                    <el-tag v-for="p in (partition.missing || []).slice(0, 6)" :key="p" size="small" type="danger" effect="plain">{{ p }}</el-tag>
                  </div>
                </div>
                <div class="diff-card">
                  <div class="k">行数差异 △rows</div>
                  <div class="v num"><DeltaNumber :value="partition.delta_rows" compact /></div>
                  <div class="text-3 text-12">△% {{ partition.delta_pct != null ? `${Number(partition.delta_pct).toFixed(2)}%` : '-' }}</div>
                </div>
                <div class="diff-card">
                  <div class="k">基线日期</div>
                  <div class="v num sm">{{ partition.baseline_date || '-' }}</div>
                  <div class="text-3 text-12">对比口径：上一自然日</div>
                </div>
              </div>
              <EmptyState v-else :description="partFailed ? '分区接口暂不可用' : '该日期无分区明细（可能未配置分区列或为模式 A/B 资源）'" />
            </div>
          </div>

          <!-- 检查明细表 -->
          <div class="card mt-16 no-pad">
            <div class="card-head px">
              <h3 class="card-title">检查明细</h3>
              <span class="text-3 text-12">共 {{ timelineTotal }} 条</span>
            </div>
            <el-table v-loading="timelineLoading" :data="timeline" size="small" :row-class-name="rowClass" empty-text="暂无检查记录">
              <el-table-column label="检查时间" width="170">
                <template #default="{ row }">
                  <div>{{ fmtTimeSec(row.checked_at || row.created_at) }}</div>
                  <div class="text-3 text-12">{{ fromNow(row.checked_at || row.created_at) }}</div>
                </template>
              </el-table-column>
              <el-table-column label="结果" width="100">
                <template #default="{ row }">
                  <el-tag v-if="row.status === 'failed' || row.error_msg" size="small" type="danger">失败</el-tag>
                  <el-tag v-else-if="row.changed" size="small" type="success">有更新</el-tag>
                  <el-tag v-else size="small" type="info">无变化</el-tag>
                </template>
              </el-table-column>
              <el-table-column label="全表行数" align="right" width="120">
                <template #default="{ row }"><span class="num">{{ fmtNumber(row.row_count) }}</span></template>
              </el-table-column>
              <el-table-column label="较上次" align="right" width="110">
                <template #default="{ row }"><DeltaNumber :value="row.delta_rows" compact /></template>
              </el-table-column>
              <el-table-column label="统计值" width="150" align="right">
                <template #default="{ row }"><span class="num">{{ fmtNumber(row.volume_value) }}</span></template>
              </el-table-column>
              <el-table-column label="最大时间/ID" width="170" show-overflow-tooltip>
                <template #default="{ row }"><span class="mono">{{ row.max_value ?? '-' }}</span></template>
              </el-table-column>
              <el-table-column label="耗时" width="90" align="right">
                <template #default="{ row }"><span class="num text-2">{{ fmtDuration(row.duration_ms) }}</span></template>
              </el-table-column>
              <el-table-column label="采样" width="70" align="center">
                <template #default="{ row }">
                  <el-tooltip v-if="row.sampled" content="估算/采样计数" placement="top">
                    <el-tag size="small" type="warning" effect="plain">采样</el-tag>
                  </el-tooltip>
                  <span v-else class="text-3">-</span>
                </template>
              </el-table-column>
              <el-table-column label="错误 / 备注" min-width="160" show-overflow-tooltip>
                <template #default="{ row }"><span :class="{ 'text-danger': row.error_msg }">{{ row.error_msg || row.error_type || '-' }}</span></template>
              </el-table-column>
            </el-table>
            <div class="pager">
              <el-pagination
                v-model:current-page="timelinePage"
                :page-size="20"
                :total="timelineTotal"
                layout="prev, pager, next"
                background
                small
                @current-change="loadTimeline"
              />
            </div>
          </div>
        </el-tab-pane>

        <!-- 巡检计划 -->
        <el-tab-pane label="巡检计划" name="plans" lazy>
          <div class="card no-pad">
            <div class="card-head px">
              <h3 class="card-title">计划列表</h3>
              <div class="flex gap-8">
                <el-button size="small" :icon="Refresh" :loading="planLoading" @click="loadPlans">刷新</el-button>
                <el-button size="small" type="primary" v-has-perm="'inspect:plan'" @click="$router.push('/resource/plans?resource_id=' + id)">计划管理</el-button>
              </div>
            </div>
            <el-table :data="plans" size="small" empty-text="暂无巡检计划">
              <el-table-column label="计划名" min-width="160">
                <template #default="{ row }"><span class="bold">{{ row.name }}</span></template>
              </el-table-column>
              <el-table-column label="执行周期" width="200">
                <template #default="{ row }">
                  <span class="mono">{{ row.cron_expr }}</span>
                  <span class="text-3 text-12"> · {{ cronText(row.cron_expr) }}</span>
                </template>
              </el-table-column>
              <el-table-column label="下次执行" width="170">
                <template #default="{ row }">{{ fmtTimeSec(row.next_run_at) }}</template>
              </el-table-column>
              <el-table-column label="最近结果" width="130">
                <template #default="{ row }">
                  <template v-if="row.last_status">
                    <el-tag size="small" :type="row.last_status === 'success' ? 'success' : 'danger'">
                      {{ row.last_status === 'success' ? '成功' : '失败' }}
                    </el-tag>
                  </template>
                  <RelativeTime v-else :value="row.last_run_at" />
                </template>
              </el-table-column>
              <el-table-column label="连续失败" width="100" align="right">
                <template #default="{ row }"><span class="num" :class="{ 'text-danger': row.consecutive_fail }">{{ row.consecutive_fail ?? 0 }}</span></template>
              </el-table-column>
              <el-table-column label="启用" width="80" align="center">
                <template #default="{ row }">
                  <el-switch :model-value="row.enabled" size="small" v-has-perm="'inspect:plan'" @change="(v) => togglePlan(row, Boolean(v))" />
                </template>
              </el-table-column>
              <el-table-column label="操作" width="110" fixed="right">
                <template #default="{ row }">
                  <el-link :underline="false" type="primary" v-has-perm="'inspect:run_now'" @click="runPlan(row)">立即执行</el-link>
                </template>
              </el-table-column>
              <template #empty>
                <EmptyState description="该资源还没有巡检计划，可在「巡检计划」页创建">
                  <el-button size="small" type="primary" @click="$router.push('/resource/plans')">去创建</el-button>
                </EmptyState>
              </template>
            </el-table>
          </div>
        </el-tab-pane>

        <!-- 预警规则 -->
        <el-tab-pane label="预警规则" name="rules" lazy>
          <div class="grid rule-grid">
            <div class="card">
              <div class="card-head">
                <h3 class="card-title">规则配置</h3>
                <el-tag v-if="ruleInfo?.template_name" size="small" type="info" effect="plain">
                  继承模板：{{ ruleInfo.template_name }}
                </el-tag>
              </div>
              <RuleEditor
                v-if="ruleInfo"
                :resource-id="id"
                :rule="ruleInfo"
                :readonly="!canWriteRule"
                @saved="loadRule"
              />
              <EmptyState v-else description="尚未配置规则，将使用系统默认模板" />
            </div>
            <div class="card">
              <div class="card-head"><h3 class="card-title">生效说明</h3></div>
              <el-descriptions :column="1" border size="small">
                <el-descriptions-item label="模板">{{ ruleInfo?.template_name || '系统默认' }}</el-descriptions-item>
                <el-descriptions-item label="覆盖方式">{{ ruleInfo?.override ? '本资源覆盖' : '完全继承模板' }}</el-descriptions-item>
                <el-descriptions-item label="更新时间">{{ fmtTimeSec(ruleInfo?.updated_at) }}</el-descriptions-item>
                <el-descriptions-item label="更新人">{{ ruleInfo?.updated_by_name || '-' }}</el-descriptions-item>
              </el-descriptions>
              <el-alert class="mt-12" type="info" :closable="false" show-icon
                title="规则变更只影响之后的巡检；可用「用历史数据模拟」验证阈值是否合理。" />
              <el-divider />
              <h4 class="sub-title">最近命中记录（近 30 天）</h4>
              <el-table :data="ruleHits" size="small" empty-text="近 30 天未命中">
                <el-table-column label="时间" width="150">
                  <template #default="{ row }">{{ fmtTime(row.fired_at) }}</template>
                </el-table-column>
                <el-table-column label="规则" width="120">
                  <template #default="{ row }">{{ labelOf(ALERT_CATEGORIES, row.category) }}</template>
                </el-table-column>
                <el-table-column label="观测 / 基线" prop="detail" show-overflow-tooltip />
              </el-table>
            </div>
          </div>
        </el-tab-pane>

        <!-- 预警记录 -->
        <el-tab-pane :label="`预警记录${alertTotal ? ` (${alertTotal})` : ''}`" name="alerts" lazy>
          <div class="card no-pad">
            <el-table v-loading="alertLoading" :data="alerts" size="small" empty-text="该资源暂无预警记录">
              <el-table-column label="单号" width="160">
                <template #default="{ row }"><CopyText :text="row.alert_no" mono /></template>
              </el-table-column>
              <el-table-column label="类型" width="110">
                <template #default="{ row }">
                  <el-tag size="small" :type="typeOf(ALERT_CATEGORIES, row.category)">{{ labelOf(ALERT_CATEGORIES, row.category) }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column label="级别" width="70">
                <template #default="{ row }"><SeverityTag :value="row.severity" /></template>
              </el-table-column>
              <el-table-column prop="title" label="标题" min-width="200" show-overflow-tooltip />
              <el-table-column label="首次发生" width="150">
                <template #default="{ row }">{{ fmtTime(row.first_fired_at) }}</template>
              </el-table-column>
              <el-table-column label="状态" width="100">
                <template #default="{ row }">
                  <el-tag size="small" :type="typeOf(ALERT_STATUS, row.status)">{{ labelOf(ALERT_STATUS, row.status) }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column label="处理人" width="90">
                <template #default="{ row }">{{ row.owner_name || row.handler_name || '-' }}</template>
              </el-table-column>
              <el-table-column label="操作" width="90" fixed="right">
                <template #default="{ row }">
                  <el-link type="primary" :underline="false" @click="$router.push(`/alert/list?alert_id=${row.id}`)">查看</el-link>
                </template>
              </el-table-column>
            </el-table>
            <div class="pager">
              <el-pagination
                v-model:current-page="alertPage"
                :page-size="10"
                :total="alertTotal"
                layout="prev, pager, next"
                background
                small
                @current-change="loadAlerts"
              />
            </div>
          </div>
        </el-tab-pane>

        <!-- 配置 -->
        <el-tab-pane label="配置" name="config" lazy>
          <div class="card cfg-card">
            <div class="card-head">
              <h3 class="card-title">巡检与统计配置</h3>
              <el-tag v-if="cfgDirty" size="small" type="warning" effect="plain">有未保存修改</el-tag>
            </div>
            <el-form :model="cfg" label-width="120px" class="cfg-form">
              <el-form-item label="更新判定列">
                <el-input v-model="cfg.time_column" class="mono" placeholder="如 updated_at" />
              </el-form-item>
              <el-form-item label="计数策略">
                <el-select v-model="cfg.count_strategy" style="width: 100%">
                  <el-option v-for="c in COUNT_STRATEGIES" :key="c.value" :label="c.label" :value="c.value" />
                </el-select>
              </el-form-item>
              <el-form-item label="巡检周期">
                <el-input-number v-model="cfg.inspect_interval_sec" :min="60" :step="300" />
                <span class="text-3 unit">{{ fmtSeconds(cfg.inspect_interval_sec) }}</span>
              </el-form-item>
              <el-form-item label="查询超时">
                <el-input-number v-model="cfg.timeout_sec" :min="1" :max="600" />
                <span class="text-3 unit">秒</span>
              </el-form-item>
              <el-form-item label="维护窗口">
                <el-input v-model="cfg.maintenance_window" placeholder="如 02:00-03:00（期间不判未更新）" />
                <div class="form-hint">维护窗口内不触发"未更新"预警</div>
              </el-form-item>
              <el-form-item label="启用巡检">
                <el-switch v-model="cfg.enabled" />
              </el-form-item>
              <el-form-item>
                <el-button type="primary" :loading="cfgSaving" :disabled="!canWriteRes" @click="saveCfg">保存配置</el-button>
                <el-button @click="resetCfg">重置</el-button>
              </el-form-item>
            </el-form>
          </div>
        </el-tab-pane>

        <!-- 操作日志 -->
        <el-tab-pane label="操作日志" name="logs" lazy>
          <div class="card no-pad">
            <el-table v-loading="logLoading" :data="logs" size="small" empty-text="暂无操作日志">
              <el-table-column label="时间" width="170">
                <template #default="{ row }">{{ fmtTimeSec(row.created_at) }}</template>
              </el-table-column>
              <el-table-column label="操作人" width="110">
                <template #default="{ row }">{{ row.user_name || row.actor_name || '-' }}</template>
              </el-table-column>
              <el-table-column label="动作" width="130">
                <template #default="{ row }">
                  <el-tag size="small" effect="plain">{{ actionLabel(row.action) }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column label="内容" min-width="240" show-overflow-tooltip>
                <template #default="{ row }">{{ row.summary || row.message || shortJson(row.after) }}</template>
              </el-table-column>
              <el-table-column label="IP" width="130" prop="ip" />
            </el-table>
            <div class="pager">
              <el-pagination
                v-model:current-page="logPage"
                :page-size="20"
                :total="logTotal"
                layout="prev, pager, next"
                background
                small
                @current-change="loadLogs"
              />
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </template>

    <ResourceEditDrawer
      v-model="editVisible"
      :row="detail"
      :datasources="[]"
      :users="users"
      :categories="categories"
      @saved="loadAll"
    />

    <!-- 相关系统 -->
    <el-dialog v-model="linksVisible" title="相关外部系统" width="420px">
      <div v-if="appLinks.length" class="links col">
        <el-button v-for="l in appLinks" :key="l.id" @click="openLink(l)">{{ l.name }}</el-button>
      </div>
      <EmptyState v-else description="暂无关联的外部系统" />
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ArrowLeft, DocumentAdd, Edit, InfoFilled, Link, MoreFilled, Refresh, TopRight } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { get, post, put, safeGet, safePage } from '@/api/http'
import { fetchUserOptions } from '@/api/users'
import EChart from '@/components/charts/EChart.vue'
import CopyText from '@/components/common/CopyText.vue'
import DeltaNumber from '@/components/common/DeltaNumber.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import PageError from '@/components/common/PageError.vue'
import RelativeTime from '@/components/common/RelativeTime.vue'
import SeverityTag from '@/components/common/SeverityTag.vue'
import StateTag from '@/components/common/StateTag.vue'
import { useAuthStore } from '@/stores/auth'
import { ALERT_CATEGORIES, ALERT_STATUS, AUDIT_ACTIONS, COUNT_STRATEGIES, UPDATE_MODES, labelOf, typeOf } from '@/utils/constants'
import { copyText, cronText, fmtDuration, fmtNumber, fmtSeconds, fmtTime, fmtTimeSec, fromNow, shortJson } from '@/utils/format'
import ResourceEditDrawer from '@/views/resource/ResourceEditDrawer.vue'
import RuleEditor from '@/views/resource/RuleEditor.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const id = computed(() => String(route.params.id))

const loading = ref(true)
const loadError = ref<any>(null)
const detail = ref<any>(null)
const tab = ref((route.query.tab as string) || 'overview')
const checking = ref(false)
const editVisible = ref(false)
const linksVisible = ref(false)

const appLinks = ref<any[]>([])
const events = ref<any[]>([])
const users = ref<any[]>([])
const categories = ref<any[]>([])

const canWriteRes = computed(() => auth.has('resource:write'))
const canWriteRule = computed(() => auth.has('alert_rule:write') || auth.has('resource:write') || auth.isAdmin)

const fullName = computed(() =>
  detail.value ? (detail.value.schema_name ? `${detail.value.schema_name}.${detail.value.object_name}` : detail.value.object_name) : '',
)
const categoryPath = computed(() => detail.value?.category_name || '')

const dayOverDay = computed(() => {
  const series = rawSeries.value
  const ds = (series.deltas || []).filter((d) => d !== null && d !== undefined) as number[]
  if (ds.length < 2 || !ds[ds.length - 2]) return null
  const today = detail.value?.today_delta ?? ds[ds.length - 1]
  return Math.round(((today - ds[ds.length - 2]) / Math.abs(ds[ds.length - 2])) * 1000) / 10
})
const deltaClass = computed(() => {
  const v = dayOverDay.value
  if (v === null) return ''
  return v < 0 ? 'text-danger' : 'text-success'
})

// ---------- 系列数据 ----------
const range = ref<'24h' | '7d' | '30d' | '90d'>('7d')
const metric = ref<'delta' | 'row_count' | 'checks'>('delta')
const rawSeries = ref<{ dates: string[]; row_counts: (number | null)[]; deltas: (number | null)[]; checks: (number | null)[]; raw?: any }>({
  dates: [],
  row_counts: [],
  deltas: [],
  checks: [],
})
const seriesFailed = ref(false)
const seriesLoading = ref(false)

const hasSeries = computed(() => rawSeries.value.dates.length > 0)

const trendOption = computed(() => {
  const s = rawSeries.value
  const dataMap: Record<string, { name: string; data: (number | null)[]; type: string; color: string }> = {
    delta: { name: '日增量', data: s.deltas, type: 'bar', color: '#2f6bff' },
    row_count: { name: '全表量', data: s.row_counts, type: 'line', color: '#16a34a' },
    checks: { name: '检查次数', data: s.checks, type: 'line', color: '#f59e0b' },
  }
  const cur = dataMap[metric.value]
  return {
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'line', lineStyle: { color: '#c3d3ff' } },
      valueFormatter: (v: number) => (v === null ? '-' : fmtNumber(v)),
    },
    grid: { left: 68, right: 24, top: 24, bottom: 36 },
    xAxis: {
      type: 'category',
      data: s.dates,
      boundaryGap: metric.value === 'delta',
      axisLine: { lineStyle: { color: '#e5e7eb' } },
      axisLabel: { color: '#9ca3af', fontSize: 11 },
    },
    yAxis: {
      type: 'value',
      splitLine: { lineStyle: { type: 'dashed', color: '#f0f2f5' } },
      axisLabel: { color: '#9ca3af', fontSize: 11, formatter: (v: number) => fmtNumber(v) },
    },
    series: [
      {
        name: cur.name,
        type: cur.type,
        smooth: true,
        showSymbol: false,
        barMaxWidth: 18,
        data: cur.data,
        itemStyle: { color: cur.color },
        areaStyle: cur.type === 'line' ? { opacity: 0.08, color: cur.color } : undefined,
        markLine: metric.value === 'delta'
          ? {
              silent: true,
              symbol: 'none',
              lineStyle: { type: 'dashed', color: '#f59e0b' },
              data: baselineLine.value ? [{ yAxis: baselineLine.value, label: { formatter: '7日均值', fontSize: 11 } }] : [],
            }
          : undefined,
      },
    ],
    textStyle: { fontSize: 12 },
  }
})

const baselineLine = computed(() => {
  const vals = rawSeries.value.deltas.filter((d) => d !== null) as number[]
  if (!vals.length) return 0
  return Math.round(vals.reduce((a, b) => a + b, 0) / vals.length)
})

const miniTrendOption = computed(() => ({
  tooltip: { trigger: 'axis', valueFormatter: (v: number) => fmtNumber(v) },
  grid: { left: 60, right: 20, top: 30, bottom: 28 },
  legend: { top: 0, icon: 'roundRect', itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 12 } },
  xAxis: {
    type: 'category',
    data: rawSeries.value.dates.slice(-7),
    boundaryGap: false,
    axisLabel: { color: '#9ca3af', fontSize: 11 },
    axisLine: { lineStyle: { color: '#e5e7eb' } },
  },
  yAxis: [
    { type: 'value', splitLine: { lineStyle: { type: 'dashed', color: '#f0f2f5' } }, axisLabel: { color: '#9ca3af', fontSize: 11 } },
    { type: 'value', splitLine: { show: false }, axisLabel: { color: '#9ca3af', fontSize: 11 } },
  ],
  series: [
    {
      name: '全表量',
      type: 'line',
      smooth: true,
      showSymbol: false,
      data: rawSeries.value.row_counts.slice(-7),
      areaStyle: { opacity: 0.08 },
      color: '#2f6bff',
    },
    { name: '日增量', type: 'bar', yAxisIndex: 1, barMaxWidth: 14, data: rawSeries.value.deltas.slice(-7), color: '#16a34a' },
  ],
  textStyle: { fontSize: 12 },
}))

async function loadSeries() {
  seriesLoading.value = true
  seriesFailed.value = false
  try {
    const granularity = range.value === '24h' ? 'hour' : 'day'
    const days = range.value === '24h' ? 1 : range.value === '7d' ? 7 : range.value === '30d' ? 30 : 90
    const params: Record<string, unknown> = { granularity, days }
    if (range.value === '24h') params.hours = 24
    const res = await get<any>(`/resources/${id.value}/series`, params, true)
    rawSeries.value = normalizeSeries(res)
  } catch {
    seriesFailed.value = true
    rawSeries.value = { dates: [], row_counts: [], deltas: [], checks: [] }
  } finally {
    // 概览的迷你图用 7 天；若在轨迹 Tab 切了大窗口，概览保持不变亦可接受
    seriesLoading.value = false
  }
}

/** 兼容：{dates,row_count,delta,checks} | [{date,row_count,delta,checks}] | {items:[...]} */
function normalizeSeries(res: any) {
  const pick = (o: any, keys: string[]) => {
    for (const k of keys) if (o?.[k] !== undefined) return o[k]
    return null
  }
  if (!res) return { dates: [], row_counts: [], deltas: [], checks: [] }
  if (Array.isArray(res.dates)) {
    return {
      dates: res.dates,
      row_counts: res.row_count || res.row_counts || [],
      deltas: res.delta || res.deltas || [],
      checks: res.checks || res.check_count || [],
    }
  }
  const items: any[] = Array.isArray(res) ? res : res.items || res.points || []
  return {
    dates: items.map((i) => i.date || i.day || i.dt || i.label || ''),
    row_counts: items.map((i) => pick(i, ['row_count', 'rows', 'total']) ?? null),
    deltas: items.map((i) => pick(i, ['delta', 'delta_rows', 'today_delta']) ?? null),
    checks: items.map((i) => pick(i, ['checks', 'check_count', 'count']) ?? null),
  }
}

// ---------- 热力图 ----------
const heatScale = [
  { v: 0, color: '#f0f2f5' },
  { v: 1, color: '#dae3ff' },
  { v: 2, color: '#97b4ff' },
  { v: 3, color: '#2f6bff' },
  { v: 4, color: '#1f5af0' },
]

const heatDays = computed(() => {
  const s = rawSeries.value
  if (!s.dates.length) return []
  const maxDelta = Math.max(...s.deltas.filter((d) => d !== null) as number[], 1)
  const today = new Date().toISOString().slice(0, 10)
  return s.dates.map((date, i) => {
    const delta = s.deltas[i]
    const checked = s.checks[i] !== null && s.checks[i] !== undefined && (s.checks[i] as number) > 0
    const updated = (delta || 0) > 0
    let color = '#f7f8fa'
    if (checked) {
      if (!updated) color = heatScale[0].color
      else {
        const ratio = (delta as number) / maxDelta
        const idx = ratio > 0.66 ? 4 : ratio > 0.33 ? 3 : ratio > 0.1 ? 2 : 1
        color = heatScale[idx].color
      }
    }
    return { date, value: delta || 0, updated, checked, color, isToday: date.slice(0, 10) === today }
  })
})

// ---------- 轨迹明细 ----------
const timeline = ref<any[]>([])
const timelineTotal = ref(0)
const timelinePage = ref(1)
const timelineLoading = ref(false)

async function loadTimeline() {
  timelineLoading.value = true
  try {
    const res = await safePage<any>(`/resources/${id.value}/timeline`, { page: timelinePage.value, page_size: 20 })
    timeline.value = res.items || []
    timelineTotal.value = res.total || 0
  } finally {
    timelineLoading.value = false
  }
}

function rowClass({ row }: any) {
  if (row.error_msg || row.status === 'failed') return 'row-failed'
  return row.changed ? '' : 'no-change'
}

// ---------- 分区差异 ----------
const diffDate = ref(new Date().toISOString().slice(0, 10))
const partition = ref<any>(null)
const partLoading = ref(false)
const partFailed = ref(false)

async function loadPartitions() {
  partLoading.value = true
  partFailed.value = false
  try {
    partition.value = await get<any>(`/resources/${id.value}/partitions`, { date: diffDate.value }, true)
  } catch {
    partFailed.value = true
    partition.value = null
  } finally {
    partLoading.value = false
  }
}

// ---------- 计划 ----------
const plans = ref<any[]>([])
const planLoading = ref(false)

async function loadPlans() {
  planLoading.value = true
  try {
    const res = await safePage<any>('/inspect/plans', { resource_id: id.value, page: 1, page_size: 50 })
    plans.value = res.items || []
    if (!plans.value.length && Array.isArray(detail.value?.plans)) plans.value = detail.value.plans
  } finally {
    planLoading.value = false
  }
}

async function togglePlan(row: any, v: boolean) {
  try {
    await put(`/inspect/plans/${row.id}`, { enabled: v })
    row.enabled = v
    ElMessage.success(v ? '已启用' : '已停用')
  } catch {
    /* toast */
  }
}

async function runPlan(row: any) {
  try {
    await post(`/inspect/plans/${row.id}/run`)
    ElMessage.success('已提交执行')
    setTimeout(loadTimeline, 1500)
  } catch {
    /* toast */
  }
}

// ---------- 规则 ----------
const ruleInfo = ref<any>(null)
const ruleHits = ref<any[]>([])

async function loadRule() {
  try {
    ruleInfo.value = await get<any>(`/alert-rules/resource/${id.value}`, undefined, true)
  } catch {
    ruleInfo.value = detail.value?.rule || null
  }
  const res = await safePage<any>('/alerts', { resource_id: id.value, days: 30, page: 1, page_size: 5 })
  ruleHits.value = res.items || []
}

// ---------- 预警 ----------
const alerts = ref<any[]>([])
const alertTotal = ref(0)
const alertPage = ref(1)
const alertLoading = ref(false)

async function loadAlerts() {
  alertLoading.value = true
  try {
    const res = await safePage<any>('/alerts', { resource_id: id.value, page: alertPage.value, page_size: 10 })
    alerts.value = res.items || []
    alertTotal.value = res.total || 0
  } finally {
    alertLoading.value = false
  }
}

// ---------- 配置 ----------
const cfg = reactive<any>({})
const cfgBaseline = ref<any>({})
const cfgSaving = ref(false)
const cfgDirty = computed(() => JSON.stringify(cfg) !== JSON.stringify(cfgBaseline.value))

function fillCfg() {
  const d = detail.value || {}
  Object.assign(cfg, {
    time_column: d.time_column || '',
    count_strategy: d.count_strategy || 'auto',
    inspect_interval_sec: d.inspect_interval_sec || 3600,
    timeout_sec: d.timeout_sec || 30,
    maintenance_window: d.maintenance_window || '',
    enabled: d.enabled !== false,
  })
  cfgBaseline.value = JSON.parse(JSON.stringify(cfg))
}

async function saveCfg() {
  cfgSaving.value = true
  try {
    await put(`/resources/${id.value}`, { ...cfg, version: detail.value?.version })
    ElMessage.success('配置已保存')
    cfgBaseline.value = JSON.parse(JSON.stringify(cfg))
    loadAll()
  } catch {
    /* toast */
  } finally {
    cfgSaving.value = false
  }
}

function resetCfg() {
  fillCfg()
}

// ---------- 操作日志 ----------
const logs = ref<any[]>([])
const logTotal = ref(0)
const logPage = ref(1)
const logLoading = ref(false)

function actionLabel(a?: string) {
  const map: Record<string, string> = {
    create: '创建',
    update: '修改',
    delete: '删除',
    check_now: '立即巡检',
    import: '导入',
    export: '导出',
    handover: '交接',
    save_config: '保存配置',
  }
  if (map[a || '']) return map[a || '']
  return AUDIT_ACTIONS.includes(a || '') ? a : a || '-'
}

async function loadLogs() {
  logLoading.value = true
  try {
    const res = await safePage<any>('/audit-logs', {
      page: logPage.value,
      page_size: 20,
      object_type: 'resource',
      object_id: id.value,
    })
    logs.value = res.items || []
    logTotal.value = res.total || 0
  } finally {
    logLoading.value = false
  }
}

// ---------- 状态事件 ----------
function eventLabel(e: any) {
  const map: Record<string, string> = {
    ok: '恢复正常',
    warn: '进入预警',
    alert: '升级为严重',
    unknown: '状态未知',
    disabled: '停用',
    enabled: '启用',
  }
  const from = map[e.from_state || e.old_state || ''] || e.from_state || ''
  const to = map[e.to_state || e.new_state || e.state || ''] || e.to_state || ''
  if (from || to) return `${from || '—'} → ${to || '—'}`
  return e.title || e.event || '状态变化'
}

function eventColor(e: any) {
  const s = e.to_state || e.state || ''
  return ({ ok: '#16a34a', warn: '#f59e0b', alert: '#dc2626' } as Record<string, string>)[s] || '#9ca3af'
}

// ---------- 主加载 ----------
async function loadAll() {
  loading.value = true
  loadError.value = null
  try {
    detail.value = await get<any>(`/resources/${id.value}`)
    fillCfg()
    const [links, evs, us, cats] = await Promise.all([
      safeGet<any[]>('/app-links', { mount: 'resource' }, []),
      safeGet<any>(`/resources/${id.value}/timeline`, { page: 1, page_size: 5, only_events: true }, { items: [] }),
      fetchUserOptions(),
      safeGet<any>('/categories', undefined, []),
    ])
    appLinks.value = Array.isArray(links) ? links : (links as any)?.items || []
    const evItems = (evs as any)?.items || []
    events.value = evItems.length ? evItems : detail.value?.state_events || []
    users.value = us
    categories.value = Array.isArray(cats) ? cats : (cats as any)?.items || []
    await Promise.all([loadSeries(), loadTimeline()])
  } catch (e) {
    loadError.value = e
  } finally {
    loading.value = false
  }
}

function onTabChange(name: string | number) {
  const key = String(name)
  router.replace({ query: { ...route.query, tab: key } })
  if (key === 'timeline') {
    loadTimeline()
    loadSeries()
    loadPartitions()
  } else if (key === 'plans') loadPlans()
  else if (key === 'rules') loadRule()
  else if (key === 'alerts') loadAlerts()
  else if (key === 'logs') loadLogs()
}

async function checkNow() {
  checking.value = true
  try {
    await post(`/resources/${id.value}/check-now`)
    ElMessage.success('已提交巡检，稍后刷新查看结果')
  } catch {
    /* toast */
  } finally {
    checking.value = false
  }
}

function toTask() {
  ElMessageBox.prompt('填写任务标题（如：dws_order_daily 数据未更新排查）', '转运维任务', {
    inputValue: `${fullName.value} 数据异常排查`,
    confirmButtonText: '创建任务',
  })
    .then(async ({ value }) => {
      try {
        const res = await post<any>('/tasks', {
          title: value,
          resource_id: Number(id.value),
          priority: 'P2',
          content_md: `## 现象\n\n资源 \`${fullName.value}\` 数据异常，需排查。\n\n## 排查步骤\n\n- [ ] 确认上游任务是否完成\n- [ ] 检查最近更新时间与增量\n- [ ] 确认后更新资源状态`,
        })
        ElMessage.success('任务已创建')
        if (res?.id) router.push(`/task/${res.id}`)
      } catch {
        /* toast */
      }
    })
    .catch(() => {})
}

async function onCommand(cmd: string) {
  if (cmd === 'links') linksVisible.value = true
  else if (cmd === 'copy') {
    const ok = await copyText(fullName.value)
    ElMessage[ok ? 'success' : 'warning'](ok ? '已复制表名' : '复制失败')
  } else if (cmd === 'batch-toggle') {
    try {
      await post('/resources/batch', { ids: [Number(id.value)], action: detail.value?.enabled === false ? 'enable' : 'disable' })
      ElMessage.success('已更新启用状态')
      loadAll()
    } catch {
      /* toast */
    }
  } else if (cmd === 'delete') {
    try {
      await ElMessageBox.confirm(`确认删除资源 ${fullName.value}？此操作不可恢复。`, '删除资源', {
        type: 'warning',
        confirmButtonText: '删除',
      })
      const { del } = await import('@/api/http')
      await del(`/resources/${id.value}`)
      ElMessage.success('已删除')
      router.push('/resource/list')
    } catch {
      /* 取消 */
    }
  }
}

function openLink(l: any) {
  window.open(l.url, l.open_mode === 'same_tab' ? '_self' : '_blank', 'noopener,noreferrer')
}

function goBack() {
  if (window.history.length > 1) router.back()
  else router.push('/resource/list')
}

onMounted(async () => {
  await loadAll()
  // 首屏若直接落在某个 Tab，加载对应数据
  if (tab.value !== 'overview') onTabChange(tab.value)
})
</script>

<style scoped lang="scss">
.detail-page { padding-bottom: 32px; }
.statusbar {
  display: flex; align-items: center; justify-content: space-between; gap: 16px;
  padding: 10px 16px; border-bottom: 1px solid var(--dsj-border-soft);
  .sb-left { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .sb-right { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
  .back { margin-left: -8px; }
  .title-wrap { min-width: 0; }
  .title-row { display: flex; align-items: center; gap: 8px; }
  .res-title { font-size: 16px; font-weight: 600; }
  .title-sub { font-size: 12px; margin-top: 2px; display: flex; gap: 6px; align-items: center; }
  .sep { color: #d1d5db; }
}
.kpis { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px; margin: 16px 0; }
.kpi-card.mini { padding: 12px 16px; }
.kpi-value.sm { font-size: 22px; line-height: 30px; }
.tabs { :deep(.el-tabs__header) { margin-bottom: 12px; } }
.desc { :deep(.el-descriptions__label) { width: 90px; } }
.links { display: flex; flex-wrap: wrap; gap: 8px;
  &.col { flex-direction: column; }
  .ext { font-size: 12px; color: var(--dsj-text-3); }
}
.mr-4 { margin-right: 4px; }
.ml-4 { margin-left: 4px; }
.event-timeline { padding-left: 2px; margin-top: 4px; :deep(.el-timeline-item) { padding-bottom: 12px; } }
.event-text { font-size: 12px; }
.no-pad { padding: 0; }
.px { padding: 12px 16px 0; }
.row-failed :deep(td) { background: #fff7f7; }
.no-change { color: var(--dsj-text-2); }
.heat-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(14px, 1fr)); gap: 3px; }
.heat-cell { aspect-ratio: 1; border-radius: 3px; min-height: 14px; cursor: default; &.today { outline: 1.5px solid var(--dsj-primary); outline-offset: 1px; } }
.heat-legend { display: inline-flex; gap: 2px; }
.heat-sq { width: 10px; height: 10px; border-radius: 2px; }
.heat-axis { display: flex; justify-content: space-between; margin-top: 8px; }
.diff-cards { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 12px; }
.diff-card { background: #fafbfc; border: 1px solid var(--dsj-border-soft); border-radius: var(--dsj-radius); padding: 12px;
  .k { font-size: 12px; color: var(--dsj-text-3); }
  .v { font-size: 20px; font-weight: 600; margin-top: 4px; }
  .v.sm { font-size: 15px; }
  .tags { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; }
}
.rule-grid { grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr); }
.sub-title { font-size: 13px; font-weight: 600; margin: 0 0 8px; }
.cfg-card { max-width: 720px; }
.unit { margin-left: 8px; }
:deep(.el-tabs__content) { overflow: visible; }
@media (max-width: 1440px) { .diff-cards { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 1200px) {
  .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .rule-grid { grid-template-columns: minmax(0, 1fr); }
  .diff-cards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
