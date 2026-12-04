export const UPDATE_MODES = [
  { value: 'A', label: 'A · 只关注更新', desc: '只记录最近更新时间' },
  { value: 'B', label: 'B · 持续更新', desc: '记录每天更新的量' },
  { value: 'C', label: 'C · 存量更新', desc: '记录每次更新量、全表量、轨迹与差异' },
]

export const DS_TYPES = [
  { value: 'mysql', label: 'MySQL', port: 3306 },
  { value: 'pgsql', label: 'PostgreSQL', port: 5432 },
  { value: 'doris', label: 'Doris', port: 9030 },
  { value: 'libra', label: 'Libra (PG 9.2.4)', port: 5432 },
]

export const RESOURCE_LEVELS = [
  { value: 'important', label: '重点资源', type: 'danger' },
  { value: 'normal', label: '普通资源', type: 'info' },
  { value: 'project', label: '专项资源', type: 'warning' },
]

export const RESOURCE_STATES = [
  { value: 'ok', label: '正常', color: '#16a34a' },
  { value: 'warn', label: '预警', color: '#f59e0b' },
  { value: 'alert', label: '严重', color: '#dc2626' },
  { value: 'unknown', label: '未知', color: '#9ca3af' },
  { value: 'disabled', label: '停用', color: '#d1d5db' },
]

export const COUNT_STRATEGIES = [
  { value: 'auto', label: '自动（按引擎能力）' },
  { value: 'exact', label: '精确 COUNT(*)' },
  { value: 'estimate', label: '估算（元数据）' },
  { value: 'partition', label: '按分区汇总' },
  { value: 'none', label: '不统计行数' },
]

export const ALERT_CATEGORIES = [
  { value: 'NO_UPDATE', label: '未更新', type: 'danger', icon: 'Timer' },
  { value: 'VOLUME_ABNORMAL', label: '数据波动', type: 'warning', icon: 'TrendCharts' },
  { value: 'CHECK_FAILED', label: '采集异常', type: 'info', icon: 'Warning' },
  { value: 'RECOVERED', label: '已恢复', type: 'success', icon: 'CircleCheck' },
]

export const ALERT_STATUS = [
  { value: 'open', label: '未处理', type: 'danger' },
  { value: 'acknowledged', label: '已认领', type: 'warning' },
  { value: 'tasked', label: '已转任务', type: 'primary' },
  { value: 'resolved', label: '已关闭', type: 'success' },
  { value: 'silenced', label: '已静默', type: 'info' },
]

export const TASK_STATUS = [
  { value: 'draft', label: '草稿', type: 'info' },
  { value: 'open', label: '待处理', type: 'primary' },
  { value: 'in_progress', label: '进行中', type: 'primary' },
  { value: 'pending', label: '等待中', type: 'warning' },
  { value: 'resolved', label: '已解决', type: 'success' },
  { value: 'closed', label: '已关闭', type: 'info' },
]

/** 检查任务（采集记录）状态 */
export const JOB_STATUS = [
  { value: 'queued', label: '排队中', type: 'info' },
  { value: 'running', label: '执行中', type: 'primary' },
  { value: 'success', label: '成功', type: 'success' },
  { value: 'failed', label: '失败', type: 'danger' },
  { value: 'timeout', label: '超时', type: 'warning' },
  { value: 'skipped', label: '跳过', type: 'info' },
]

/** 采集错误类型（docs/05 适配器） */
export const JOB_ERROR_TYPES = [
  { value: 'conn', label: '连接失败' },
  { value: 'auth', label: '认证失败' },
  { value: 'permission', label: '权限不足' },
  { value: 'timeout', label: '超时' },
  { value: 'sql', label: 'SQL 错误' },
  { value: 'unsupported', label: '不支持' },
]

export const SEVERITIES = ['P1', 'P2', 'P3']

/** 预警级别色彩（P1=红 P2=橙 P3=蓝，docs/11 §2.1 语义固定） */
export const SEVERITY_COLORS: Record<string, string> = { P1: '#DC2626', P2: '#F59E0B', P3: '#2F6BFF' }

/** 任务分类（docs/04 §7 task.category） */
export const TASK_CATEGORIES = [
  { value: 'incident', label: '故障处置' },
  { value: 'inspect', label: '巡检处置' },
  { value: 'optimize', label: '优化改进' },
  { value: 'special', label: '专项排查' },
]

/** 编辑记录类型徽标（docs/07 §5.3 save_type） */
export const SAVE_TYPES = [
  { value: 'autosave', label: '自动保存', type: 'info' },
  { value: 'manual', label: '保存版本', type: 'primary' },
  { value: 'ai_generate', label: 'AI 生成', type: 'success' },
  { value: 'ai_polish', label: 'AI 润色', type: 'success' },
  { value: 'restore', label: '恢复版本', type: 'warning' },
]

/** 报告状态（docs/04 §8 report.status） */
export const REPORT_STATUS = [
  { value: 'generating', label: '生成中', type: 'warning' },
  { value: 'success', label: '已生成', type: 'success' },
  { value: 'failed', label: '生成失败', type: 'danger' },
  { value: 'draft', label: '草稿', type: 'info' },
]

export const REPORT_TYPES = [
  { value: 'weekly', label: '周报' },
  { value: 'monthly', label: '月报' },
]

export const REPORT_SCOPES = [
  { value: 'user', label: '个人' },
  { value: 'team', label: '团队' },
  { value: 'project', label: '专项' },
  { value: 'all', label: '全体' },
]

/** 专项状态（docs/04 §5 project.status） */
export const PROJECT_STATUS = [
  { value: 'active', label: '进行中', type: 'primary' },
  { value: 'archived', label: '已归档', type: 'info' },
]

export const SEVERITY_META: Record<string, { label: string; type: string; color: string }> = {
  P1: { label: 'P1', type: 'danger', color: '#dc2626' },
  P2: { label: 'P2', type: 'warning', color: '#f59e0b' },
  P3: { label: 'P3', type: 'primary', color: '#2f6bff' },
}

export function labelOf(list: { value: string; label: string }[], v?: string | null) {
  return list.find((x) => x.value === v)?.label ?? v ?? '-'
}

export function typeOf(list: { value: string; type?: string }[], v?: string | null) {
  return (list.find((x) => x.value === v)?.type || 'info') as 'success' | 'warning' | 'danger' | 'info' | 'primary'
}

/**
 * 权限点目录：后端 `sys_permission` 未提供时，前端角色权限矩阵用它兜底渲染。
 * code 与后端 `require_perm(...)` 一致。
 */
export interface PermGroup {
  group: string
  items: { code: string; label: string }[]
}

export const PERMISSION_CATALOG: PermGroup[] = [
  {
    group: '数据资源',
    items: [
      { code: 'resource:read', label: '资源查看' },
      { code: 'resource:write', label: '资源新建/编辑' },
      { code: 'resource:delete', label: '资源删除' },
      { code: 'resource:import', label: '资源导入' },
      { code: 'resource:export', label: '资源导出' },
    ],
  },
  {
    group: '巡检',
    items: [
      { code: 'inspect:read', label: '计划/记录查看' },
      { code: 'inspect:write', label: '计划编辑' },
      { code: 'inspect:run_now', label: '立即巡检' },
    ],
  },
  {
    group: '预警',
    items: [
      { code: 'alert:read', label: '预警查看' },
      { code: 'alert:handle', label: '认领/关闭/静默' },
      { code: 'alert_rule:write', label: '规则编辑' },
    ],
  },
  {
    group: '任务',
    items: [
      { code: 'task:read', label: '任务查看' },
      { code: 'task:write', label: '任务编辑' },
      { code: 'task:all:read', label: '全部任务查看' },
      { code: 'task:share', label: '分享' },
    ],
  },
  {
    group: '看板 / 报告',
    items: [
      { code: 'board:read', label: '看板查看' },
      { code: 'board:global:edit', label: '全体大板编辑' },
      { code: 'report:read', label: '报告查看' },
      { code: 'report:write', label: '报告生成' },
    ],
  },
  {
    group: '专项 / 应用导航',
    items: [
      { code: 'project:read', label: '专项查看' },
      { code: 'project:manage', label: '专项管理' },
      { code: 'applink:manage', label: '应用导航管理' },
    ],
  },
  {
    group: '系统',
    items: [
      { code: 'user:manage', label: '用户管理' },
      { code: 'role:manage', label: '角色管理' },
      { code: 'datasource:read', label: '数据源查看' },
      { code: 'datasource:manage', label: '数据源管理' },
      { code: 'category:manage', label: '分类与标签' },
      { code: 'system:config', label: '系统配置' },
      { code: 'audit:view', label: '审计日志' },
    ],
  },
]

export const ALL_PERM_CODES = PERMISSION_CATALOG.flatMap((g) => g.items.map((i) => i.code))

export const DATA_SCOPES = [
  { value: 'SELF', label: '仅本人负责的资源' },
  { value: 'TEAM', label: '本组（组织）范围' },
  { value: 'ALL', label: '全部数据' },
]

/** 常用动作（审计日志） */
export const AUDIT_ACTIONS = [
  'create',
  'update',
  'delete',
  'login',
  'logout',
  'export',
  'import',
  'check_now',
  'ack',
  'resolve',
  'silence',
  'to_task',
  'handover',
  'reset_password',
  'save_config',
  'test',
]
