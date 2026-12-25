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
  // 挂起（第 13 轮需求 5）：暂时停下，**未闭环**；列表里自动排到最后，恢复后回到挂起前的状态
  {
    value: 'suspended',
    label: '已挂起',
    type: 'warning',
    help: '暂时停下（等外部条件 / 等人），未闭环；列表里排到最后，可随时恢复',
  },
  { value: 'resolved', label: '待确认', type: 'success', help: '处理人已提交结果，等接收人确认' },
  { value: 'closed', label: '已关闭', type: 'info', help: '确认通过或已停止，闭环结束（可重新打开）' },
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

/**
 * 状态语义色名 → hex（docs/21 §7.3）。
 *
 * 为什么需要：`TASK_STATUS[].type` 是 Element Plus 的**语义名**（primary/warning/...），
 * 而 ECharts / canvas 渲染**只认 hex**，不能直接用语义名。
 *
 * 原则：**颜色只有一处来源**——本表必须与 `styles/tokens.scss` 的 `--dsj-*` 一致，
 * 导图（canvas）与降级列表（el-tag）共用本表，不允许各写一套。
 * （数值直接抄 tokens.scss，因为 canvas 读不到 CSS 变量。）
 */
export const STATUS_HEX: Record<string, string> = {
  primary: '#2f6bff', // received / assigned / processing / open / in_progress  ← --dsj-primary
  success: '#16a34a', // resolved                                              ← --dsj-success
  warning: '#f59e0b', // pending_receive / pending                             ← --dsj-warning
  danger: '#dc2626', //                                                       ← --dsj-danger
  info: '#6b7280', // closed / draft                                          ← --dsj-info
}

/** 按状态码取 hex（找不到时返回灰色兜底，避免节点没有颜色） */
export function statusHex(status?: string): string {
  const item = TASK_STATUS.find((i) => i.value === status)
  return STATUS_HEX[item?.type || 'info'] || STATUS_HEX.info
}

/**
 * 任务分类的一级（docs/22 §3.2 / §5.2）——**代号 `ops` / `project` 只出现在这里**，
 * 界面上必须展示中文名 + 一句话说明（AGENTS.md §4.0 F1）。
 *
 * 建单时「任务分类」的选择**同时决定任务类型**：选了运维分类就是运维任务，
 * 选了专项分类就是专项任务，因此建单表单里**不再单独给一个「任务类型」单选**（docs/22 §5.2）。
 */
export const TASK_CATEGORY_TYPE_OPTIONS: { value: 'ops' | 'project'; label: string; type: string; help: string }[] = [
  {
    value: 'ops',
    label: '运维任务',
    type: 'primary',
    help: '工单闭环：提出 → 接收 → 派发 → 处理 → 确认 → 关闭',
  },
  {
    value: 'project',
    label: '专项任务',
    type: 'warning',
    help: '专项下的长文档协作：Markdown 正文 + 编辑锁 + 版本记录',
  },
]

/** 一级代号 → 中文名（`categoryPath` 拼路径用，也是 show 在标签上的字） */
export const TASK_CATEGORY_TYPE_LABEL: Record<string, string> = Object.fromEntries(
  TASK_CATEGORY_TYPE_OPTIONS.map((i) => [i.value, i.label]),
)

/** 一级代号 → 徽标色（运维=蓝，专项=橙，与既有「任务类型」列口径一致） */
export const TASK_CATEGORY_TYPE_TAG: Record<string, 'primary' | 'warning'> = {
  ops: 'primary',
  project: 'warning',
}

/**
 * 任务附件数量上限（第 14 轮统一）。
 *
 * **口径只有一处**：后端 `service.MAX_TASK_ATTACHMENTS` = `MAX_PROGRESS_ATTACHMENTS`
 * = `subtasks.MAX_FILES` = **10**；前端所有附件上传点都必须传对应的这一个值，
 * **禁止在调用点写裸数字**（历史上 5 / 10 / 20 混用，前端按一个渲染、后端按另一个校验）。
 *
 * 例外 `image`：图片识别建单的**识别输入图**限 5 张 —— 那是 Vision 模型的输入限制，
 * 与"附件"不是同一回事，不要把它当成附件上限去改。
 */
export const ATTACHMENT_LIMIT = {
  /** 任务附件通用上限（建单 / 问题描述 / 实施步骤 / 处理记录 / 派发 全部用它） */
  task: 10,
  /** 图片识别建单的识别图（Vision 输入限制） */
  image: 5,
} as const

/** 分类正文模板的硬约束（docs/22 §3.4，前端**预校验**，后端仍是最终裁决） */
export const TASK_CATEGORY_LIMITS = {
  /** 正文模板最多行数 */
  maxLines: 60,
  /** 正文模板最多字数 */
  maxChars: 3000,
  /** 变量最多 5 个（超过后端 422 TOO_MANY_VARIABLES） */
  maxVariables: 5,
  /** 一句话说明最多字数 */
  maxDescription: 120,
  /** 分类名最多字数 */
  maxName: 32,
} as const

/** 模板变量类型（docs/22 §3.4：只有 text / date / textarea 三种，前端只渲染这 3 种控件） */
export const TASK_CATEGORY_VAR_TYPES: { value: 'text' | 'date' | 'textarea'; label: string }[] = [
  { value: 'text', label: '单行文本' },
  { value: 'date', label: '日期' },
  { value: 'textarea', label: '多行文本' },
]

/**
 * 系统变量（docs/22 §3.4）：**不需要在变量表里声明、也不让用户填**，
 * 渲染时由后端自动带入。分类模板里可以直接用 `{{title}}` / `{{today}}` / `{{reporter}}` / `{{due_date}}`。
 */
export const TASK_CATEGORY_SYSTEM_VARS: { name: string; label: string; help: string }[] = [
  { name: 'title', label: '任务标题', help: '建单时填的标题' },
  { name: 'today', label: '今天', help: '当天日期 YYYY-MM-DD' },
  { name: 'reporter', label: '提出人', help: '建单时填的提出人' },
  { name: 'due_date', label: '截止日期', help: '截止日期 YYYY-MM-DD，未设置则为空' },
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
  // 第 13 轮：停止（责任人/创建人直接关闭）、挂起 / 恢复
  { value: 'stop', label: '停止任务' },
  { value: 'suspend', label: '挂起' },
  { value: 'resume', label: '恢复' },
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
  // 挂起（第 13 轮）：仍是未闭环的活，必须继续算进「我的待办」，否则挂起 = 变相消失
  'suspended',
  'open',
  'in_progress',
  'pending',
]

/**
 * 可挂起的状态（第 13 轮需求 5）：与后端 `flow_suspend` 的起状态集合一致。
 * `resolved`（已提交结果待确认）不能挂起——活已干完，只剩确认；`closed` 已闭环。
 */
export const TASK_SUSPENDABLE_STATUSES = ['pending_receive', 'received', 'assigned', 'processing'] as const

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
 * 预警级别（仅用于预警模块）——**P1 最严重**。
 * docs/11 §2.1：P1 红（需立即处理，会升级给值班人）、P2 橙（当天处理）、P3 蓝（可排期）。
 *
 * ⚠️ 任务优先级（task.priority）**不再复用这套展示**：任务紧急度界面展示为 高/中/低
 * （内部码仍为 P1/P2/P3），请用下方 `TASK_PRIORITY_*` 常量。
 */
export const SEVERITIES = ['P1', 'P2', 'P3']

/** 预警级别说明（下拉/单选旁必须展示，避免用户只看到 P1P2P3 不知所云） */
export const SEVERITY_HELP: Record<string, string> = {
  P1: '紧急：影响业务，需立即处理（超过时限自动升级给值班人/组长）',
  P2: '重要：当天内处理',
  P3: '一般：可排期处理',
}

/** 预警级别完整元数据（label 用于选项文本，help 用于提示） */
export const SEVERITY_OPTIONS = [
  { value: 'P1', label: 'P1 · 紧急', help: SEVERITY_HELP.P1 },
  { value: 'P2', label: 'P2 · 重要', help: SEVERITY_HELP.P2 },
  { value: 'P3', label: 'P3 · 一般', help: SEVERITY_HELP.P3 },
]

/**
 * 任务优先级（紧急度）——**界面展示为 高 / 中 / 低，内部码仍为 P1 / P2 / P3**。
 * 所有展示任务优先级的地方都必须走这里（不要直接输出 `row.priority`）。
 */
export const TASK_PRIORITY_LABELS: Record<string, string> = {
  P1: '高',
  P2: '中',
  P3: '低',
}

/** 任务优先级展示名（兼容内部码或中文名输入；未知值原样返回） */
export function taskPriorityLabel(value?: string | null): string {
  if (!value) return '—'
  const key = String(value).trim()
  return TASK_PRIORITY_LABELS[key.toUpperCase()] || TASK_PRIORITY_LABELS[key] || key
}

/** 任务优先级说明（下拉/单选旁必须展示；高/中/低必须附一句话解释） */
export const TASK_PRIORITY_HELP: Record<string, string> = {
  P1: '高：影响业务，需立即处理（超过时限自动升级给值班人/组长）',
  P2: '中：当天内处理',
  P3: '低：可排期处理',
}

/** 任务优先级完整元数据（label 用于选项文本，help 用于提示） */
export const TASK_PRIORITY_OPTIONS = [
  { value: 'P1', label: '高', help: TASK_PRIORITY_HELP.P1 },
  { value: 'P2', label: '中', help: TASK_PRIORITY_HELP.P2 },
  { value: 'P3', label: '低', help: TASK_PRIORITY_HELP.P3 },
]

/** 任务优先级色彩（高=红 / 中=橙 / 低=蓝） */
export const TASK_PRIORITY_META: Record<string, { label: string; type: string; color: string }> = {
  P1: { label: '高', type: 'danger', color: '#dc2626' },
  P2: { label: '中', type: 'warning', color: '#f59e0b' },
  P3: { label: '低', type: 'primary', color: '#2f6bff' },
}

/**
 * 优先级**只能升级不能降级**（第 13 轮需求 3：中 → 高，只能越来越紧急）。
 *
 * 为什么不允许降级：优先级决定 SLA 与排期，事后悄悄降级等于撤掉已承诺的紧急度；
 * 真不紧急了应当「停止」或「挂起」，而不是改回去（后端同样 422 `PRIORITY_DOWNGRADE`）。
 *
 * ⚠️ 这是**前端预判**（用于置灰选项 + 给出解释），后端才是最终裁决；
 * 两边口径一致：`rank(P1)=0 < rank(P2)=1 < rank(P3)=2`（展示为 高 < 中 < 低），新值 rank 必须 ≤ 旧值 rank。
 */
export const SEVERITY_RANK: Record<string, number> = { P1: 0, P2: 1, P3: 2 }

/** 从 `current` 出发**允许**改成的优先级（只含同级与更高优先级）。 */
export function upgradeablePriorities(current?: string | null): string[] {
  const cur = SEVERITY_RANK[current || ''] ?? SEVERITY_RANK.P3
  return SEVERITIES.filter((p) => SEVERITY_RANK[p] <= cur)
}

/** 是否属于「升级」（严格更高优先级），用于按钮文案/提示。 */
export function isPriorityUpgrade(from?: string | null, to?: string | null): boolean {
  const a = SEVERITY_RANK[from || '']
  const b = SEVERITY_RANK[to || '']
  if (a === undefined || b === undefined) return false
  return b < a
}

/** 预警级别色彩（P1=红 P2=橙 P3=蓝，docs/11 §2.1 语义固定） */
export const SEVERITY_COLORS: Record<string, string> = { P1: '#DC2626', P2: '#F59E0B', P3: '#2F6BFF' }

/**
 * 编辑记录类型徽标（docs/07 §5.3 save_type）
 */
export const SAVE_TYPES = [
  { value: 'autosave', label: '自动保存', type: 'info' },
  { value: 'manual', label: '保存版本', type: 'primary' },
  { value: 'ai_generate', label: 'AI 生成', type: 'success' },
  { value: 'ai_polish', label: 'AI 润色', type: 'success' },
  { value: 'restore', label: '恢复版本', type: 'warning' },
]

/**
 * 周报状态（docs/27 §7.7）
 *
 * **F1（AGENTS.md §4.0）：每个代号都要有中文名 + 一句说明**，不能只显示 queued/running。
 * `incomplete` = 模板里带 `*` 的必填章节还没填（默认是「难题与痛点」未填时才出现，
 * 因为它生成时默认填「无」——所以正常情况下看不到这个状态）。
 */
export const REPORT_STATUS: { value: string; label: string; type: string; help: string }[] = [
  { value: 'queued', label: '排队中', type: 'info', help: '已进入生成队列，等待后台依次处理' },
  { value: 'running', label: '生成中', type: 'warning', help: '后台正在汇总本周任务并撰写「本周工作总结」' },
  { value: 'success', label: '已生成', type: 'success', help: '可查看、编辑、复制全文、导出' },
  { value: 'incomplete', label: '待补充', type: 'warning', help: '带 * 的必填章节还没填写，点「编辑」补齐即可' },
  { value: 'failed', label: '生成失败', type: 'danger', help: '可点「重新生成」再排队一次' },
  { value: 'cancelled', label: '已取消', type: 'info', help: '本次生成已取消' },
  // ⚠️ **不再暴露 `archived`（历史归档）**（2026-12-12 用户要求「分类中的月报删掉」）：
  // 改版前的月报/团队/专项/全体报告统一归为 `archived`，数据仍保留在库里（只读），
  // 但**不进状态分类下拉**、列表默认也不返回 —— 前端把它当作"已下线的历史产物"，
  // 不再作为一个可筛选的"报告类型"存在。需要时由后端 `?status=archived` 直查。
]

/** 生成阶段（"生成中"时给一句人话，避免只转圈） */
export const REPORT_STAGES: { value: string; label: string }[] = [
  { value: 'waiting', label: '排队等待' },
  { value: 'collecting', label: '正在汇总本周任务' },
  { value: 'ai_generating', label: '正在生成本周工作总结' },
  { value: 'rendering', label: '正在生成正文' },
  { value: 'done', label: '已完成' },
]

/**
 * 周报章节（与模板标题一一对应）。
 *
 * 详情页/编辑器按这张表渲染「谁填这一节」，后端 `GET /reports/{id}` 也会返回 `sections`
 * （以**模板实际内容**为准），本常量只作**兜底默认值**与文案说明用。
 */
export const REPORT_SECTIONS: { key: string; title: string; source: string; required?: boolean; help: string }[] = [
  { key: 'period', title: '工作周报日期', source: 'system', help: '系统按周次自动填写，如「十二月第二周（12-07 ~ 12-13）」' },
  {
    key: 'done_summary',
    title: '本周完成工作',
    source: 'system',
    help: '系统从已完成/已关闭的任务汇总成果：完成了几项运维/专项工作、紧急与非紧急各几个',
  },
  {
    key: 'next_plan',
    title: '下周工作计划',
    source: 'system',
    help: '系统从**未闭环**任务的状态自动生成：继续推进哪些运维任务、继续开展哪些专项',
  },
  {
    key: 'weekly_summary',
    title: '本周工作总结',
    source: 'system',
    help: '系统从任务状态（进度）、任务角色（主要负责/参与）、专项三个维度生成；AI 仅在不改动数字的前提下润色',
  },
  {
    key: 'pain_points',
    title: '本周工作中遇到的难题与痛点',
    source: 'system',
    required: true,
    help: '系统自动取耗时较长任务（历时 ≥ 3 天或处理记录 ≥ 5 条）的最后一条处理记录；无符合条件的任务时为「无」，可改',
  },
]

/** 章节来源的中文名（F1：界面上出现 system/ai/user 必须给中文） */
export const REPORT_SECTION_SOURCE: Record<string, { label: string; type: string }> = {
  system: { label: '系统自动', type: 'info' },
  ai: { label: 'AI 撰写', type: 'success' },
  user: { label: '本人填写', type: 'warning' },
  static: { label: '固定文本', type: 'info' },
}

/** 周报「本周完成工作」的结果标签（与后端 `item_service.OUTCOME_LABELS` 同源） */
export const REPORT_OUTCOMES: { value: string; label: string; type: string }[] = [
  { value: 'done', label: '已完成', type: 'success' },
  { value: 'stopped', label: '已停止', type: 'info' },
  { value: 'cancelled', label: '已撤销', type: 'info' },
  { value: 'pending_confirm', label: '已提交待确认', type: 'warning' },
]

/** 报告类型：**只剩周报**（月报已下线，docs/27 §2.2） */
export const REPORT_TYPES = [{ value: 'weekly', label: '周报' }]

/** 报告范围：**只剩个人**（一份周报 = 一个人 × 一个自然周） */
export const REPORT_SCOPES = [{ value: 'user', label: '个人' }]

/* ====================================================================== 专项中心（docs/20 §10.6）
 *
 * F1（AGENTS.md §4.0）：界面上出现代号就必须给中文名 + 一句话说明，因此下面每个枚举项都带 `help`。
 * `expired` 是**派生态**（由 `end_at` 与今天比较得出，不落库），列表/详情一律用后端
 * `effective_status` 判定，不要自己拿 `status` 去猜。
 */

/** 专项状态（docs/20 §3.1 / §10.6；在旧的 active/archived 上新增 expired） */
export const PROJECT_STATUS: { value: string; label: string; type: string; help: string }[] = [
  { value: 'active', label: '进行中', type: 'primary', help: '成员可上传文档、新增任务' },
  { value: 'expired', label: '已到期', type: 'warning', help: '有期限专项超过了结束日期，只读；可续期或归档' },
  { value: 'archived', label: '已归档', type: 'info', help: '只读保留，可恢复；专项不支持删除' },
]

/** 专项状态说明（代号 → 一句话解释） */
export const PROJECT_STATUS_HELP: Record<string, string> = Object.fromEntries(
  PROJECT_STATUS.map((i) => [i.value, i.help]),
)

/** 专项期限类型 `duration_type`（docs/20 §3.1） */
export const DURATION_TYPE: { value: string; label: string; type: string; help: string }[] = [
  { value: 'ongoing', label: '长期', type: 'info', help: '不设结束日期，长期有效' },
  { value: 'fixed', label: '有期限', type: 'warning', help: '设定结束日期，到期后转为只读' },
]

export const DURATION_TYPE_HELP: Record<string, string> = Object.fromEntries(
  DURATION_TYPE.map((i) => [i.value, i.help]),
)

/**
 * 文档类型三档（docs/20 §5.1 / §10.6）。
 *
 * ⚠️ **扩展名清单不在前端**——由 `GET /projects/doc-kinds` 下发、`stores/docKind.ts` 缓存并判定；
 * 这里只放"档位的中文名与解释"，用于列头 tooltip 与图例（F1）。
 * `legacy`（老 Office 格式 `.doc/.xls/.ppt/.wps`）在界面上归入「仅下载」，但保留独立代号，
 * 因为后端会把它单独分档（将来接 LibreOffice 转换时口径不变）。
 */
export const DOC_KINDS: { value: string; label: string; type: string; help: string }[] = [
  { value: 'editable', label: '可编辑', type: 'primary', help: '在线修改并保留历史版本（文本类）' },
  { value: 'preview', label: '可预览', type: 'success', help: '在线查看，不能修改（Office / PDF / 图片）' },
  { value: 'legacy', label: '仅下载', type: 'warning', help: '老版 Office 格式（.doc/.xls/.ppt），不支持在线打开，请下载后用本地软件查看' },
  { value: 'binary', label: '仅下载', type: 'info', help: '不支持在线打开（压缩包等）' },
]

export const DOC_KIND_HELP: Record<string, string> = Object.fromEntries(
  DOC_KINDS.map((i) => [i.value, i.help]),
)

/** 期（里程碑）状态 `phase.status`（docs/20 §7.2 / §10.6） */
export const PHASE_STATUS: { value: string; label: string; type: string; help: string }[] = [
  { value: 'planned', label: '未开始', type: 'info', help: '计划中，需手动发起' },
  { value: 'active', label: '进行中', type: 'primary', help: '本期任务推进中' },
  { value: 'achieved', label: '已达成', type: 'success', help: '本期任务全部闭环，里程碑达成' },
  { value: 'closed', label: '已关闭', type: 'info', help: '人工结束的本期（遗留任务不删）' },
]

export const PHASE_STATUS_HELP: Record<string, string> = Object.fromEntries(
  PHASE_STATUS.map((i) => [i.value, i.help]),
)

/** 期类型 `phase.kind`（docs/20 §7.3） */
export const PHASE_KIND: { value: string; label: string; type: string; help: string }[] = [
  { value: 'phase', label: '执行期', type: 'primary', help: '一期目标推进：有任务与验收标准，任务全闭环后里程碑达成' },
  { value: 'maintenance', label: '维护期', type: 'info', help: '专项收尾后的日常维护：不设达成判定，随开随用' },
]

/** 专项内角色（docs/20 §4.3 / §9.2） */
export const PROJECT_MEMBER_ROLE: { value: string; label: string; type: string; help: string }[] = [
  { value: 'owner', label: '负责人', type: 'danger', help: '专项唯一负责人：全部操作 + 归档；不可退出，需先转移' },
  { value: 'manager', label: '专项管理员', type: 'warning', help: '协助负责人：文档、成员、期与归档都能做' },
  { value: 'member', label: '成员', type: 'primary', help: '可上传/编辑文档；可邀请他人（邀请需负责人确认）' },
  { value: 'viewer', label: '只读成员', type: 'info', help: '只能查看与下载文档，不能上传、编辑或邀请' },
]

/** 成员状态 `project_member.status`（docs/20 §4.4） */
export const PROJECT_MEMBER_STATUS: { value: string; label: string; type: string; help: string }[] = [
  { value: 'active', label: '已加入', type: 'success', help: '正式成员，可正常访问专项内容' },
  { value: 'pending', label: '待确认', type: 'warning', help: '普通成员邀请的加入申请，需负责人确认后才进文档库' },
  { value: 'left', label: '已移出', type: 'info', help: '已移出（不删记录）；其上传的文档保留在专项内' },
]

/**
 * 专项内**能力名** → 中文（docs/20 §4.3）。
 *
 * 后端返回的 `capabilities` 是能力名数组（`view/upload/...`），前端据此显隐按钮；
 * 排查权限问题时界面上要能看懂"缺的是哪个能力"，所以这里必须给中文（F1）。
 */
export const PROJECT_CAPABILITY_LABEL: Record<string, string> = {
  view: '查看专项/成员/文档列表',
  upload: '上传 / 重传文档',
  download: '下载 / 预览文档',
  edit: '在线编辑 / 重命名 / 移动 / 建文件夹',
  delete_doc: '移入回收站（普通成员仅限自己上传的）',
  purge_doc: '彻底删除文档',
  manage_member: '管理成员（确认待加入 / 移出 / 改角色）',
  invite: '邀请成员',
  archive: '归档 / 恢复专项',
  settings: '专项设置（期限 / 组长策略 / 邀请开关）',
  manage_phase: '维护期与里程碑',
  link_task: '专项内建任务 / 关联任务',
}

/** 预警级别徽标（仅预警模块；任务优先级请用 TASK_PRIORITY_META） */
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
