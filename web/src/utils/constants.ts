/**
 * 资源更新模式（docs/05 §3）——**三种"记录粒度"**，决定巡检采集什么、能出什么图表。
 * 选择依据：只想知道"有没有按时更新"选 A；关心"每天多少量"选 B；关心"每次的量和差异"选 C。
 * `desc` 用于下拉项副标题/悬浮提示，`detail` 用于表单下方的说明条。
 */
export const UPDATE_MODES = [
  {
    value: 'A',
    label: 'A · 只关注更新',
    desc: '只记录最近更新时间',
    detail: '每次巡检只查「最后一次更新时间」。数据量小、开销最低，适合"只要知道有没有更新"的表。',
  },
  {
    value: 'B',
    label: 'B · 持续更新',
    desc: '记录每天更新的量',
    detail: '按自然日汇总「当天更新了多少行」，并参与同比波动判定。适合日更/小时更的常规数仓表。',
  },
  {
    value: 'C',
    label: 'C · 存量更新',
    desc: '记录每次更新量、全表量、轨迹与差异',
    detail: '每次巡检都记录全表行数、增量、分区变化与更新轨迹。信息最全但查询开销最大，适合重点存量表。',
  },
]

export const DS_TYPES = [
  { value: 'mysql', label: 'MySQL', port: 3306 },
  { value: 'pgsql', label: 'PostgreSQL', port: 5432 },
  { value: 'doris', label: 'Doris', port: 9030 },
  { value: 'libra', label: 'Libra (PG 9.2.4)', port: 5432 },
]

export const RESOURCE_LEVELS = [
  { value: 'important', label: '重点资源', type: 'danger', help: '核心业务表，告警优先处理，默认更高采集频率' },
  { value: 'normal', label: '普通资源', type: 'info', help: '常规纳管资源' },
  { value: 'project', label: '专项资源', type: 'warning', help: '属于某个专项监测的资源' },
]

export const RESOURCE_STATES = [
  { value: 'ok', label: '正常', color: '#16a34a' },
  { value: 'warn', label: '预警', color: '#f59e0b' },
  { value: 'alert', label: '严重', color: '#dc2626' },
  { value: 'unknown', label: '未知', color: '#9ca3af' },
  { value: 'disabled', label: '停用', color: '#d1d5db' },
]

/** 计数策略（docs/05 §2）——**多快好省的取舍**：精确最准但最慢，估算最快但可能偏差 */
export const COUNT_STRATEGIES = [
  { value: 'auto', label: '自动（按引擎能力）', help: '由系统根据数据源类型自动选择，推荐' },
  { value: 'exact', label: '精确 COUNT(*)', help: '最准确，但大表会扫全表、拖慢源库' },
  { value: 'estimate', label: '估算（元数据）', help: '读系统元数据显示的行数估算，几乎零开销，但有误差' },
  { value: 'partition', label: '按分区汇总', help: '逐个分区求和，分区表上比全表 COUNT 快' },
  { value: 'none', label: '不统计行数', help: '只判更新、不关心行数（最省资源）' },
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

/**
 * 任务状态（docs/18 §4.1）——**运维任务 7 态** + **专项任务旧 6 态**。
 * 遵守 AGENTS.md §4.0 F1：代号必须配中文名 + 一句话说明（`help`）。
 */
export const TASK_STATUS = [
  // ---- 运维任务 7 态（pending_receive ~ closed）
  { value: 'pending_receive', label: '待接收', type: 'warning', help: '已反馈，等运维接单' },
  { value: 'received', label: '已接收', type: 'primary', help: '有人认领，待决定谁处理' },
  { value: 'assigned', label: '已派发', type: 'primary', help: '已指派给处理人，等待开始' },
  { value: 'processing', label: '处理中', type: 'primary', help: '处理人正在处理' },
  { value: 'resolved', label: '待确认', type: 'success', help: '处理人已提交结果，等接收人确认' },
  { value: 'closed', label: '已关闭', type: 'info', help: '确认通过，闭环结束（可重新打开）' },
  // ---- 专项任务旧 6 态（draft / open / in_progress / pending）
  { value: 'draft', label: '草稿', type: 'info', help: '专项任务草稿' },
  { value: 'open', label: '待处理', type: 'primary', help: '专项任务：待开始' },
  { value: 'in_progress', label: '进行中', type: 'primary', help: '专项任务：正在推进' },
  { value: 'pending', label: '等待中', type: 'warning', help: '专项任务：等待外部条件' },
]

/** 状态说明（代号 → 一句话解释；表单/列表 tooltip 用） */
export const TASK_STATUS_HELP: Record<string, string> = Object.fromEntries(
  TASK_STATUS.filter((i) => i.help).map((i) => [i.value, i.help]),
)

/** 任务类型（docs/18 §3）：本期只做 ops，project 下期上线后自动出现 */
export const TASK_TYPES = [
  { value: 'ops', label: '运维任务', type: 'primary', help: '工单闭环：提出 → 接收 → 派发 → 处理 → 确认 → 关闭' },
  { value: 'project', label: '专项任务', type: 'warning', help: '长文档协作：Markdown 正文 + 编辑锁 + 版本记录' },
]

/** 运维流程动作（docs/18 §4.4）——日志/处理记录里显示中文名 */
export const FLOW_ACTIONS = [
  { value: 'receive', label: '接收' },
  { value: 'assign', label: '派发' },
  { value: 'start', label: '开始处理' },
  { value: 'process', label: '处理记录' },
  { value: 'submit', label: '提交完成' },
  { value: 'confirm', label: '确认完成' },
  { value: 'reject', label: '打回' },
  { value: 'reopen', label: '重新打开' },
  { value: 'cancel', label: '撤销' },
]

export const FLOW_ACTION_LABELS: Record<string, string> = Object.fromEntries(
  FLOW_ACTIONS.map((i) => [i.value, i.label]),
)

/** 运维任务「未闭环」状态（看板/待办口径，与后端 TASK_STATUS_ACTIVE 对齐） */
export const TASK_ACTIVE_STATUSES = [
  'pending_receive',
  'received',
  'assigned',
  'processing',
  'open',
  'in_progress',
  'pending',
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

/**
 * 优先级（预警级别 / 任务优先级共用）——**P1 最严重**。
 * docs/11 §2.1：P1 红（需立即处理，会升级给值班人）、P2 橙（当天处理）、P3 蓝（可排期）。
 */
export const SEVERITIES = ['P1', 'P2', 'P3']

/** 优先级说明（下拉/单选旁必须展示，避免用户只看到 P1P2P3 不知所云） */
export const SEVERITY_HELP: Record<string, string> = {
  P1: '紧急：影响业务，需立即处理（超过时限自动升级给值班人/组长）',
  P2: '重要：当天内处理',
  P3: '一般：可排期处理',
}

/** 优先级完整元数据（label 用于选项文本，help 用于提示） */
export const SEVERITY_OPTIONS = [
  { value: 'P1', label: 'P1 · 紧急', help: SEVERITY_HELP.P1 },
  { value: 'P2', label: 'P2 · 重要', help: SEVERITY_HELP.P2 },
  { value: 'P3', label: 'P3 · 一般', help: SEVERITY_HELP.P3 },
]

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
 * 权限点目录（`PermGroup` 类型）。
 *
 * **重要（AGENTS.md §4.1 / §8）**：权限点的**唯一事实来源是后端**
 * `backend/app/modules/user/permissions_def.py` 的 `PERMISSIONS`。
 * 前端**不得**硬编码权限清单——历史上前端另写了一套 `PERMISSION_CATALOG`，
 * 结果与后端大面积不一致（前端勾的码后端不认、后端校验的码界面没有），
 * 新增权限点也永远不会出现在权限矩阵里。
 *
 * 现在统一改为：`GET /api/v1/roles/permissions` 拉取后按 `group` 分组渲染
 * （见 `api/user.ts#fetchPermissionCatalog` 与 `components/common/PermMatrix.vue`）。
 */
export interface PermGroup {
  group: string
  items: { code: string; label: string; description?: string }[]
}

/**
 * 后端权限清单 → 前端分组结构。
 *
 * 入参形如 `[{ code, name, group, description }]`（来自 `GET /roles/permissions`）。
 * 按 `group` 分组，组顺序沿用后端返回顺序（后端已按 `PERMISSION_GROUP_ORDER` 排好）。
 */
export function groupPermissions(
  rows: Array<{ code: string; name?: string; label?: string; group?: string; description?: string | null }>,
): PermGroup[] {
  const order: string[] = []
  const buckets = new Map<string, PermGroup['items']>()
  for (const r of rows) {
    if (!r?.code) continue
    const g = r.group || '其他'
    if (!buckets.has(g)) {
      buckets.set(g, [])
      order.push(g)
    }
    buckets.get(g)!.push({
      code: r.code,
      label: r.name || r.label || r.code,
      description: r.description || undefined,
    })
  }
  return order.map((g) => ({ group: g, items: buckets.get(g)! }))
}

/**
 * @deprecated 前端不再维护权限目录（AGENTS.md §4.1）。
 * 请用 `api/user.ts#fetchPermissionCatalog()` 从后端拉取，再用 `groupPermissions()` 分组。
 * 保留空数组只为兼容旧引用，**不要在业务代码里读它**。
 */
export const PERMISSION_CATALOG: PermGroup[] = []

/**
 * @deprecated 同 `PERMISSION_CATALOG`。权限码集合必须来自后端。
 */
export const ALL_PERM_CODES: string[] = []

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
