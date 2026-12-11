/**
 * 专项中心 · 类型化 API（docs/20 §9、docs/FE-CONTRACT-project-center.md）。
 *
 * **列表页（ProjectListView）与详情页（ProjectDetailView）共用本文件**——函数名与类型
 * 已由前端 D/E 约定冻结，改动前先对齐调用方。
 *
 * 三条硬约束（AGENTS.md §4.2 / docs/20 §10.7）：
 * 1. **下载/预览必须走鉴权 blob**：`downloadDocument` / `fetchDocumentBlob` 内部用
 *    `http.get(url, { responseType: 'blob' })`（拦截器自动带 Authorization）。
 *    **禁止**把 `/api/v1/...` 直接写进 `<iframe src>` / `<img src>` —— 浏览器不带头 → 401 → 跳登录。
 * 2. **上传必须 multipart**：`uploadDocument` / `replaceDocument` 用 `FormData`，并透传 `onUploadProgress`。
 * 3. **能力快照由后端给**：`capabilities` / `my_capabilities` 是按钮显隐的唯一依据，
 *    前端**不要**自己按 `status` 推断能不能写（已归档/已到期后端已把写能力剔除）。
 *
 * 错误码文案见契约 §6（`PROJECT_ARCHIVE_ONLY` / `VERSION_CONFLICT` / `LOCK_HELD` …），
 * 拦截器 `http.ts` 已统一 toast，页面只处理"需要交互"的少数码。
 */
import { http, del, get, patch, post, put, type PageResult } from './http'

/* ====================================================================== 基础字面量类型 */

/** 专项状态（`expired` 是**派生态**，由 `end_at` 派生；`status` 与 `effective_status` 两个字段都返回） */
export type ProjectStatusValue = 'active' | 'expired' | 'archived'
export type DurationTypeValue = 'ongoing' | 'fixed'
export type LeaderPolicyValue = 'supervise' | 'assist'
export type ProjectMemberRole = 'owner' | 'manager' | 'member' | 'viewer'
export type ProjectMemberStatus = 'active' | 'pending' | 'left'
export type DocKind = 'editable' | 'preview' | 'legacy' | 'binary'
/**
 * 渲染方式（后端 `GET /projects/doc-kinds` 的 `render` 字段，**唯一事实来源**）。
 *
 * - `server_html`：服务端渲染成 HTML（xlsx / csv / docx），前端只负责排版；
 * - `client_pptx`：**前端**自己解析（`PptxViewer.vue` / pptx-preview），服务端没有 PPT 渲染器；
 * - `native`：浏览器原生（图片 / PDF / HTML）；
 * - `editable`：纯文本（只读 `<pre>` 或编辑器）；
 * - `none`：没有可用的渲染路径，只下载。
 *
 * ⚠️ `client_mammoth` 是**历史值**（v1 计划用 mammoth 渲染 docx，最终没用），保留只为兼容老字典缓存。
 */
export type DocRenderMode = 'native' | 'editable' | 'server_html' | 'client_mammoth' | 'client_pptx' | 'none'
export type PhaseStatusValue = 'planned' | 'active' | 'achieved' | 'closed'
export type PhaseKindValue = 'phase' | 'maintenance'
export type LockEol = 'lf' | 'crlf'

/**
 * 专项内**能力名**（docs/20 §4.3 / §9.1）。
 *
 * 注意是"能力名"而不是权限码：权限码（`proj.doc.upload` 等）决定"这个角色能不能做"，
 * 能力名决定"这个人能不能对**这个**专项做"。前端按能力名显隐按钮，后端仍二次校验。
 */
export type ProjectCapability =
  | 'view' // 看专项/成员/文档列表
  | 'upload' // 上传 / 重传
  | 'download' // 下载 / 预览字节
  | 'edit' // 在线编辑 / 重命名 / 移动 / 建文件夹
  | 'delete_doc' // 移入回收站（普通成员仅限自己上传的）
  | 'purge_doc' // 彻底删除（仅负责人/管理员）
  | 'manage_member' // 确认待加入 / 移出 / 改角色
  | 'invite' // 拉人
  | 'archive' // 归档 / 恢复
  | 'settings' // 期限续期 / 组长策略 / 邀请开关
  | 'manage_phase' // 期与里程碑
  | 'link_task' // 专项内建任务 / 关联任务

/* ====================================================================== §1 项目（专项） */

/** 列表/详情共用的专项对象（`GET /projects`、`GET /projects/{id}`、写操作返回值） */
export interface Project {
  id: number
  code: string
  name: string
  description?: string | null
  owner_id: number
  owner_name?: string | null
  /** DB 值：`active` / `archived`（`expired` 不落库，别用它判断"是否到期"） */
  status: string
  /** **展示口径**：`active` / `expired` / `archived`（已按 `end_at` 派生）。列表徽标、筛选均用这个 */
  effective_status: string
  duration_type: string
  leader_policy: string
  member_invite: boolean
  archived_at?: string | null
  archived_by?: number | null
  archive_note?: string | null
  start_at?: string | null
  /** `YYYY-MM-DD` */
  end_at?: string | null
  /** 距结束日期还有几天（负数=已超期；长期/无结束日为 null） */
  days_left?: number | null
  resource_count: number
  member_count: number
  pending_member_count: number
  /** 当前用户的能力快照（列表已返回，可直接用于行内按钮显隐） */
  my_capabilities: string[]
  /** 详情额外返回（列表页不保证有）——与 `my_capabilities` 内容一致 */
  capabilities?: string[]
  templates_json?: Record<string, unknown> | null
  created_at?: string | null
  updated_at?: string | null
  /** 详情额外返回 */
  members?: ProjectMember[]
  /** 文档汇总（`{docs, folders, bytes}`，后端就绪后才有） */
  doc_summary?: ProjectDocSummary | null
  /** 当前进行中的期（后端就绪后才有） */
  active_phase?: ProjectPhase | null
  /** 存储占用字节数（后端就绪后才有；缺失时列表页按"无数据"处理，不臆造） */
  storage_bytes?: number | null
  /** 文档数（后端就绪后才有） */
  doc_count?: number | null
  /** 未闭环任务数（后端就绪后才有） */
  task_open_count?: number | null
}

export interface ProjectDocSummary {
  docs: number
  folders: number
  bytes: number
}

export interface ProjectListQuery {
  keyword?: string
  /** `active` / `expired` / `archived`；空 = 不含已归档 */
  status?: string
  /** `ongoing` 长期 / `fixed` 有期限 */
  duration_type?: string
  owner_id?: number
  /** true = 只看我负责/参与 */
  mine?: boolean
  /** 我在此专项的角色 */
  role?: ProjectMemberRole
  /** `status` 为空时是否把已归档也带出来 */
  include_archived?: boolean
  page?: number
  page_size?: number
}

/** 新建专项入参（建者自动成为 owner + manager） */
export interface ProjectCreatePayload {
  name: string
  code?: string | null
  description?: string | null
  owner_id?: number | null
  start_at?: string | null
  /** `duration_type=fixed` 时必填；`ongoing` 时必须为空（否则 422 DURATION_MISMATCH） */
  end_at?: string | null
  duration_type?: DurationTypeValue
  leader_policy?: LeaderPolicyValue
  member_invite?: boolean
  /** 建单时一并拉入的成员（建者是 owner，直接 active） */
  member_ids?: number[]
}

/**
 * 更新专项入参。后端 `ProjectUpdateIn` 开了 `extra="forbid"`：
 * **只传要改的字段**，整行 `{...row}` 会 422。
 */
export interface ProjectUpdatePayload {
  code?: string | null
  name?: string | null
  description?: string | null
  owner_id?: number | null
  /** 只允许人工置 `active` / `archived`（`expired` 由日期派生，传了 422） */
  status?: 'active' | 'archived'
  start_at?: string | null
  /**
   * ⚠️ 传 `undefined` = 不改；传 `null` = 清空（长期专项清结束日期）。
   * 两者语义不同，不要写成 `end_at: v || null`。
   */
  end_at?: string | null
  duration_type?: DurationTypeValue
  leader_policy?: LeaderPolicyValue
  member_invite?: boolean
  templates_json?: Record<string, unknown> | null
}

/** 列表（分页）。`all=true` 的变体见 {@link listAllProjects} */
export function listProjects(query: ProjectListQuery = {}): Promise<PageResult<Project>> {
  return get<PageResult<Project>>('/projects', query as Record<string, unknown>)
}

/** 列表（全量裸数组，下拉选择用；上限 500 条） */
export function listAllProjects(query: Omit<ProjectListQuery, 'page' | 'page_size'> = {}): Promise<Project[]> {
  return get<Project[]>('/projects', { ...query, all: true } as Record<string, unknown>)
}

/* ---------------------------------------------------------------- 任务标题带专项前缀（需求 4c） */

/**
 * `project_id → 专项名` 映射（`projectNameMap()` 的返回值）。
 *
 * 任务接口（列表 `serialize_brief` / 详情 `serialize_detail`）**只返回 `project_id`，不返回专项名**，
 * 所以标题前缀需要的名字由调用方用 {@link projectNameMap} 一次性拉全后做缓存。
 */
export type ProjectNameMap = Map<number, string>

/**
 * 拉全量专项并生成 `id → name` 映射（下拉选择 + 标题前缀共用，**进页面时拉一次**）。
 *
 * `listAllProjects()` 走 `GET /projects?all=true`，需要 `proj.list` 页面码——没被授权的角色
 * （运维人员默认没有专项菜单）会 403。这里**吞掉错误返回空 Map**，不让"没有专项权限"的人
 * 打开任务列表就吃一个红色 toast；代价是标题不加前缀（本来就看不到那个专项，符合预期）。
 */
export async function projectNameMap(): Promise<ProjectNameMap> {
  const map: ProjectNameMap = new Map()
  try {
    const list = await listAllProjects()
    for (const p of list || []) map.set(Number(p.id), p.name)
  } catch {
    /* 无专项权限 / 接口暂时不可用：退化为不加前缀 */
  }
  return map
}

/** 横幅里包裹专项名的左/右括号（全角方括号，与需求文案「【xx专项】xx任务」一致） */
const PROJECT_TITLE_OPEN = '【'
const PROJECT_TITLE_CLOSE = '】'

/**
 * 展示层标题前缀：有归属专项时返回 `【专项名】原标题`，否则原样返回。
 *
 * **只用于展示**——数据库里存的仍是原始 `task.title`，不要把本函数的结果写回 `title`
 * 再提交（否则每保存一次就多一层前缀）。
 *
 * @param title      任务原始标题（`task.title`）
 * @param projectId  任务归属专项 id（`task.project_id`，可为空）
 * @param names      {@link projectNameMap} 得到的 `id → name` 映射
 * @param projectName 后端偶尔会直接带 `project_name`（有就优先用，省一次映射）
 */
export function taskTitleWithProject(
  title: string | null | undefined,
  projectId?: number | string | null,
  names?: ProjectNameMap | null,
  projectName?: string | null,
): string {
  const raw = title ?? ''
  if (!projectId) return raw
  const id = Number(projectId)
  const name = (projectName || '').trim() || names?.get(id) || ''
  if (!name) return raw
  // 已经带了前缀的不重复加（详情页/分享页可能复用同一份已处理过的字符串）
  const prefix = `${PROJECT_TITLE_OPEN}${name}${PROJECT_TITLE_CLOSE}`
  if (raw.startsWith(prefix)) return raw
  return `${prefix}${raw}`
}

/** 新建专项（页面按钮绑操作码 `project:create`；没被授权的角色后端 403，前端不做兜底放开） */
export function createProject(payload: ProjectCreatePayload): Promise<Project> {
  return post<Project>('/projects', payload)
}

/** 专项详情（含 `members[]`、`capabilities[]`） */
export function getProject(projectId: number): Promise<Project> {
  return get<Project>(`/projects/${projectId}`)
}

/** 更新专项（名称/说明/负责人/期限/策略；后端按字段走 `proj.write` 或 `proj.settings`） */
export function updateProject(projectId: number, payload: ProjectUpdatePayload): Promise<Project> {
  return put<Project>(`/projects/${projectId}`, payload)
}

/** 归档（`proj.archive`）。**组长归档必须填原因**（后端要求 ≥5 字）——页面用 prompt 收集 */
export function archiveProject(projectId: number, note?: string | null): Promise<Project> {
  return post<Project>(`/projects/${projectId}/archive`, { note: note || null })
}

/** 恢复为进行中（已过期的 fixed 专项恢复后仍是 `expired`） */
export function restoreProject(projectId: number): Promise<Project> {
  return post<Project>(`/projects/${projectId}/restore`)
}

/** 续期（`proj.settings`）：`endAt` 必须 > 今天，`YYYY-MM-DD` */
export function renewProject(projectId: number, endAt: string): Promise<Project> {
  return post<Project>(`/projects/${projectId}/renew`, { end_at: endAt })
}

/**
 * ⚠️ **专项不支持删除**（docs/20 §8.1）。
 *
 * 后端 `DELETE /projects/{id}` 一律返回 **410 `PROJECT_ARCHIVE_ONLY`**。这里只为"旧代码/旧链接"
 * 保留一个**显式失败**的函数，**界面不得提供删除入口**——请改调 {@link archiveProject}。
 */
export function deleteProject_ArchiveOnly(projectId: number): Promise<never> {
  return del<never>(`/projects/${projectId}`)
}

/** 专项动态时间线（`/projects/{id}/logs`，后端就绪后可用） */
export interface ProjectLog {
  id: number
  project_id?: number
  action?: string
  action_label?: string
  actor_id?: number | null
  actor_name?: string | null
  summary?: string | null
  detail?: Record<string, unknown> | null
  created_at?: string | null
}

export function listProjectLogs(
  projectId: number,
  params: { page?: number; page_size?: number } = {},
): Promise<PageResult<ProjectLog>> {
  return get<PageResult<ProjectLog>>(`/projects/${projectId}/logs`, params as Record<string, unknown>)
}

/* ------------------------------------------------------------ 纳管资源（沿用旧接口） */

/** 专项纳管资源（列表页/详情页的资源区块） */
export interface ProjectResource {
  id: number
  /** 展示名（`schema.table`） */
  label?: string | null
  ds_name?: string | null
  state?: string | null
  owner_name?: string | null
}

export function listProjectResources(projectId: number): Promise<ProjectResource[]> {
  return get<ProjectResource[]>(`/projects/${projectId}/resources`)
}

export function addProjectResources(projectId: number, resourceIds: number[]): Promise<unknown> {
  return post(`/projects/${projectId}/resources`, { resource_ids: resourceIds })
}

export function removeProjectResources(projectId: number, resourceIds: number[]): Promise<unknown> {
  return del(`/projects/${projectId}/resources`, { resource_ids: resourceIds.join(',') })
}

/* ====================================================================== §2 成员 */

/** 专项成员。`user_id` 是主键口径；`display_name` 可能为空，回退 `username` */
export interface ProjectMember {
  user_id: number
  username?: string | null
  display_name?: string | null
  role: ProjectMemberRole
  status: ProjectMemberStatus
  joined_at?: string | null
  invited_by?: number | null
  invited_by_name?: string | null
  left_at?: string | null
  note?: string | null
}

/** `GET /projects/{id}/member-capabilities` 响应 */
export interface ProjectMemberCapabilities {
  project_id: number
  capabilities: ProjectCapability[] | string[]
  /** 我在本专项的角色；非成员（管理员/组长）为 null */
  role: ProjectMemberRole | null
  member_status: ProjectMemberStatus | null
  /** 专项实际状态（派生口径） */
  status?: ProjectStatusValue | string
  is_admin: boolean
  is_leader: boolean
  leader_policy: LeaderPolicyValue | string
}

export function memberCapabilities(projectId: number): Promise<ProjectMemberCapabilities> {
  return get<ProjectMemberCapabilities>(`/projects/${projectId}/member-capabilities`)
}

/** 成员列表。`status` 空 = 不含已移出（`left`） */
export function listMembers(
  projectId: number,
  params: { status?: ProjectMemberStatus } = {},
): Promise<ProjectMember[]> {
  return get<ProjectMember[]>(`/projects/${projectId}/members`, params as Record<string, unknown>)
}

/**
 * 拉人（`proj.member.manage`）。
 *
 * 负责人/专项管理员拉 → 直接 `active`；**普通成员邀请 → `pending`**，需负责人确认后才进文档库。
 */
export function addMembers(
  projectId: number,
  userIds: number[],
  role: ProjectMemberRole = 'member',
  note?: string,
): Promise<unknown> {
  return post(`/projects/${projectId}/members`, { user_ids: userIds, role, note: note || null })
}

/** 确认待加入成员（`pending → active`，幂等） */
export function confirmMember(projectId: number, userId: number): Promise<{ ok: boolean; user_id: number; status: string }> {
  return post(`/projects/${projectId}/members/${userId}/confirm`)
}

/** 改成员角色 / 确认（`status='active'`）/ 拒绝（`status='left'`）；负责人行不可改（409） */
export function updateMember(
  projectId: number,
  userId: number,
  payload: { role?: ProjectMemberRole; status?: ProjectMemberStatus; note?: string | null },
): Promise<{ user_id: number; role: string; status: string; note?: string | null }> {
  return put(`/projects/${projectId}/members/${userId}`, payload)
}

/** 移出成员（软删：`status='left'`，不删行；对方已上传文档保留） */
export function removeMember(projectId: number, userId: number): Promise<{ ok: boolean }> {
  return del(`/projects/${projectId}/members/${userId}`)
}

/** 退出专项。**负责人不可退出**（422 `OWNER_CANNOT_LEAVE`，须先转移负责人） */
export function leaveProject(projectId: number): Promise<{ ok: boolean; status: string }> {
  return post(`/projects/${projectId}/leave`)
}

/* ====================================================================== §3 文档库 */

/* ------------------------------------------------------------ 3.1 文件夹 */

export interface ProjectFolder {
  id: number
  project_id: number
  parent_id: number | null
  name: string
  /** `normal` / `intake`（资料收集箱） */
  kind: string
  sort: number
  created_by?: number | null
  created_at?: string | null
  updated_at?: string | null
  deleted_at?: string | null
}

/** 文件夹树节点（`children` 递归） */
export interface ProjectFolderNode extends ProjectFolder {
  doc_count: number
  children: ProjectFolderNode[]
}

/** `GET /projects/{id}/folders/tree` 响应（≤500 个文件夹一次返回） */
export interface FolderTree {
  project_id: number
  total: number
  truncated: boolean
  root_doc_count: number
  folders: ProjectFolderNode[]
}

/** 文件夹上传规则（委派上传，docs/20 §3.6） */
export interface FolderRule {
  members: number[]
  allow_upload: boolean
  allow_delegate: boolean
  allow_download: boolean
}

export function fetchFolderTree(projectId: number): Promise<FolderTree> {
  return get<FolderTree>(`/projects/${projectId}/folders/tree`)
}

export function createFolder(
  projectId: number,
  payload: { name: string; parent_id?: number | null; kind?: string; sort?: number },
): Promise<ProjectFolder> {
  return post<ProjectFolder>(`/projects/${projectId}/folders`, payload)
}

/** 改名 / 移动文件夹（`parent_id` 传 null 表示移到根） */
export function updateFolder(
  folderId: number,
  payload: { name?: string; parent_id?: number | null; sort?: number },
): Promise<ProjectFolder> {
  return put<ProjectFolder>(`/folders/${folderId}`, payload)
}

/** 删除文件夹。非空 → 409 `FOLDER_NOT_EMPTY`（`force=true` 强制） */
export function deleteFolder(folderId: number, force = false): Promise<unknown> {
  return del(`/folders/${folderId}`, force ? { force: true } : undefined)
}

export function getFolderRule(folderId: number): Promise<FolderRule | null> {
  return get<FolderRule | null>(`/folders/${folderId}/rule`)
}

export function setFolderRule(folderId: number, rule: FolderRule | null): Promise<FolderRule | null> {
  return put<FolderRule | null>(`/folders/${folderId}/rule`, rule)
}

/* ------------------------------------------------------------ 3.2 文档 */

/** 文档对象（契约 §3.2 字段） */
export interface ProjectDocument {
  id: number
  project_id: number
  folder_id: number | null
  name: string
  /** 类型三档：`editable` 可编辑 / `preview` 可预览 / `legacy` 老格式 / `binary` 仅下载 */
  kind: DocKind
  /** 小写扩展名（不含点） */
  ext: string
  mime?: string | null
  size: number
  sha256?: string | null
  current_version: number
  description?: string | null
  tags: string[]
  uploaded_by?: number | null
  uploaded_by_name?: string | null
  updated_by?: number | null
  updated_by_name?: string | null
  created_at?: string | null
  updated_at?: string | null
  deleted_at?: string | null
  deleted_by?: number | null
  trash_expire_at?: string | null
  preview_status?: string | null
  download_count?: number
  /** 前端据此选预览组件（docs/20 §6.3） */
  render: DocRenderMode | string
  in_trash: boolean
}

export interface DocumentListQuery {
  folder_id?: number
  /** 只看根目录文件（与 `folder_id` 互斥，`folder_id` 优先） */
  root_only?: boolean
  kind?: DocKind
  ext?: string
  keyword?: string
  uploaded_by?: number
  /** true = 回收站（也可用 `listTrash`） */
  trash?: boolean
  /** `name` / `size` / `updated_at` / `created_at`，前缀 `-` 倒序 */
  sort?: string
  page?: number
  page_size?: number
}

/** 上传冲突策略：`rename` 自动改名 / `overwrite` 覆盖（新版本） */
export type UploadConflictPolicy = 'rename' | 'overwrite'

/** 上传进度回调（axios `onUploadProgress` 的 event） */
export type UploadProgressHandler = (percent: number, loaded: number, total: number) => void

export function listDocuments(projectId: number, query: DocumentListQuery = {}): Promise<PageResult<ProjectDocument>> {
  return get<PageResult<ProjectDocument>>(`/projects/${projectId}/documents`, query as Record<string, unknown>)
}

export function getDocument(docId: number): Promise<ProjectDocument> {
  return get<ProjectDocument>(`/documents/${docId}`)
}

/**
 * 改名 / 改说明 / 改标签。
 *
 * ⚠️ **`name` 改扩展名会重新判定档位**（后端 `classify()`）：把 `方案.md` 改成 `方案.png`
 * 之后它就不再可编辑——前端下拉菜单按新名字重算能做什么，不要沿用原名缓存的 kind。
 */
export function updateDocument(
  docId: number,
  payload: { name?: string; description?: string | null; tags?: string[] },
): Promise<ProjectDocument> {
  return put<ProjectDocument>(`/documents/${docId}`, payload)
}

/** 新建文本文档时与服务端 `MAX_DOC_BYTES` 对齐的保守上限（只用于前端预检，最终以后端为准） */
export const NEW_DOC_MAX_BYTES = 200 * 1024 * 1024

export interface NewTextDocOptions {
  /** 目标文件夹（`null` / 省略 = 当前根目录） */
  folderId?: number | null
  /** 同名时的策略：默认 `rename`（后端自动改名 `xxx (2).md`） */
  onConflict?: UploadConflictPolicy
  description?: string
}

/**
 * 新建文本文档（工具栏「新建文档」）。
 *
 * **实现 = 用 `uploadDocument` 传一份"模板内容"的文本文件**，而不是另造一个后端接口：
 * 1. 后端没有 `POST /documents`（新建只会发生在上传、编辑保存、版本回滚三处），
 *    为"新建空文档"单开一个接口会引入第二条落库/写版本/写审计的路径，容易与上传口径漂移；
 * 2. 上传接口已经处理好：类型判定（`classify(name)`）、同名自动改名、首版本 `change_type=upload`、配额校验。
 *
 * ⚠️ **同一份字节 + 同名 = 秒传**：后端 `upload_document` 遇到「同名同 sha256」会直接返回**已有文档**
 * （`deduplicated=true`，不新建）。所以调用方必须用 `isDeduplicated()` 判断，并在命中时
 * **换一句唯一内容**（如插入当前时间）重试一次，否则会把用户"新建"变成"打开了旧文件"。
 */
export function createTextDocument(
  projectId: number,
  filename: string,
  content: string,
  opts: NewTextDocOptions = {},
): Promise<ProjectDocument> {
  const file = new File([content], filename, { type: 'text/plain;charset=utf-8' })
  return uploadDocument(projectId, file, {
    folderId: opts.folderId ?? null,
    onConflict: opts.onConflict || 'rename',
    description: opts.description,
  })
}

/** 上传/新建接口返回里的"秒传"标记（类型上没有该字段，集中一处做类型收窄） */
export function isDeduplicated(doc: ProjectDocument | null | undefined): boolean {
  return Boolean((doc as unknown as { deduplicated?: boolean } | null | undefined)?.deduplicated)
}

/** 移动文档（`folderId=null` 表示移到根目录） */
export function moveDocument(docId: number, folderId: number | null): Promise<ProjectDocument> {
  return put<ProjectDocument>(`/documents/${docId}/move`, { folder_id: folderId })
}

function progressAdapter(onUploadProgress?: UploadProgressHandler) {
  if (!onUploadProgress) return {}
  return {
    onUploadProgress: (evt: { loaded: number; total?: number }) => {
      const total = evt.total || 0
      const percent = total ? Math.min(100, Math.round((evt.loaded / total) * 100)) : 0
      onUploadProgress(percent, evt.loaded, total)
    },
  }
}

/**
 * 上传文档（**multipart**，流式落盘；单文件上限见 `useDocKindStore().upload_limit_mb`）。
 *
 * 失败码：413 `FILE_TOO_LARGE` / `PROJECT_QUOTA_EXCEEDED`，409 `NAME_CONFLICT`，422 `PROJECT_ARCHIVED`。
 */
export async function uploadDocument(
  projectId: number,
  file: File,
  opts: {
    folderId?: number | null
    onConflict?: UploadConflictPolicy
    description?: string
    onUploadProgress?: UploadProgressHandler
  } = {},
): Promise<ProjectDocument> {
  const fd = new FormData()
  fd.append('file', file)
  if (opts.folderId != null) fd.append('folder_id', String(opts.folderId))
  fd.append('on_conflict', opts.onConflict || 'rename')
  if (opts.description) fd.append('description', opts.description)
  const resp = await http.post<ProjectDocument>(`/projects/${projectId}/documents`, fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 0, // 大文件（≤200MB）不走 30s 默认超时
    ...progressAdapter(opts.onUploadProgress),
  })
  return resp.data
}

/** 重传为新版本（multipart；不传 `onConflict`——同一文档不会重名） */
export async function replaceDocument(
  docId: number,
  file: File,
  opts: { onUploadProgress?: UploadProgressHandler } = {},
): Promise<ProjectDocument> {
  const fd = new FormData()
  fd.append('file', file)
  const resp = await http.post<ProjectDocument>(`/documents/${docId}/replace`, fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 0,
    ...progressAdapter(opts.onUploadProgress),
  })
  return resp.data
}

/** 移入回收站（软删；`trash_days` 天后才真正清理） */
export function trashDocument(docId: number): Promise<ProjectDocument> {
  return del<ProjectDocument>(`/documents/${docId}`)
}

/** 从回收站恢复 */
export function restoreDocument(docId: number): Promise<ProjectDocument> {
  return post<ProjectDocument>(`/documents/${docId}/restore`)
}

/**
 * 彻底删除（不可恢复）。`confirmName` **必须与文件名完全一致**，否则 422。
 * 前端请用「输入文件名确认」的弹窗收集，不要用普通 confirm。
 */
export function purgeDocument(docId: number, confirmName: string): Promise<{ ok: boolean; id: number }> {
  return del<{ ok: boolean; id: number }>(`/documents/${docId}/purge`, { confirm_name: confirmName })
}

/** 回收站分页（与 `listDocuments({trash:true})` 同口径，二选一） */
export function listTrash(
  projectId: number,
  params: { page?: number; page_size?: number } = {},
): Promise<PageResult<ProjectDocument>> {
  return get<PageResult<ProjectDocument>>(`/projects/${projectId}/trash`, params as Record<string, unknown>)
}

/* ------------------------------------------------------------ 3.2 字节：下载 / 预览（鉴权 blob） */

function blobIsJson(blob: Blob) {
  return blob.type.includes('application/json')
}

async function throwIfJsonError(blob: Blob): Promise<void> {
  if (!blobIsJson(blob)) return
  const text = await blob.text()
  let msg = '文件读取失败'
  try {
    msg = JSON.parse(text)?.message || msg
  } catch {
    /* 保持默认文案 */
  }
  throw new Error(msg)
}

/**
 * 取文档字节（预览用；`raw` 端点，`Content-Disposition: inline` + CSP sandbox）。
 *
 * 调用方负责 `URL.createObjectURL(blob)` 并在卸载时 `URL.revokeObjectURL`（防内存泄漏）。
 */
export async function fetchDocumentBlob(docId: number): Promise<Blob> {
  const resp = await http.get<Blob>(`/documents/${docId}/raw`, {
    responseType: 'blob',
    timeout: 120000,
  })
  await throwIfJsonError(resp.data)
  return resp.data
}

/** 取文档内容但不下载（用于"在线查看"）；等价于 {@link fetchDocumentBlob} 的语义别名 */
export const fetchDocumentBytes = fetchDocumentBlob

/**
 * 取**任务附件**（`file_object`）字节：`GET /files/{id}/raw`（docs/19 §3.23.4 S1）。
 *
 * 为什么不复用 {@link fetchDocumentBlob}：文档库的 `/documents/{id}/raw` 走
 * `project._capability()`（专项成员能力），任务附件走 `file.can_read()`（上传者 / 管理员 /
 * 任务可见人）——**两套鉴权不可互换**（20a §4.1），拿文件 id 去打文档端点只会 404。
 * 放在 `project.ts` 而不是新开 `api/files.ts`：这个函数唯一的调用方是
 * `DocPreviewDialog` 的 `source='file'` 分支（与文档预览同一个文件、同一套 blob 约定），
 * 单独建文件反而把"两处预览共用一条链路"的事实拆散了。
 *
 * 调用方负责 `URL.createObjectURL` / `blob.text()`，本函数不持有任何 URL。
 */
export async function fetchFileBlob(fileId: number): Promise<Blob> {
  const resp = await http.get<Blob>(`/files/${fileId}/raw`, {
    responseType: 'blob',
    timeout: 120000,
  })
  await throwIfJsonError(resp.data)
  return resp.data
}

/**
 * 取**任务附件**（`file_object`）的服务端渲染结果：`GET /files/{id}/render/html`
 * （docs/19 §3.23 补充：Word / Excel 只读预览）。
 *
 * 为什么不能复用 {@link renderDocumentHtml}：文档库端点走 `project._capability()` 鉴权、
 * 吃的是"文档 id"；任务附件走 `file.can_read()`、吃"文件 id"，两套鉴权不可互换。
 * 后端渲染代码是同一份（`document_service.render_docx/render_xlsx/render_csv`），
 * 所以**响应结构完全同构**，前端渲染逻辑一行不用分叉。
 */
export async function renderFileHtml(fileId: number): Promise<RenderHtmlResult> {
  const resp = await http.get<RenderHtmlResult>(`/files/${fileId}/render/html`, { timeout: 120000 })
  return resp.data
}

/** 从 `Content-Disposition` 取文件名（`filename*=UTF-8''...` 优先，中文名才正确） */
function filenameFromDisposition(cd: string | undefined, fallback: string): string {
  if (!cd) return fallback
  const ext = /filename\*\s*=\s*([\w-]+)?'[\w-]*'([^;]+)/i.exec(cd)
  if (ext?.[2]) {
    const raw = ext[2].trim().replace(/^"|"$/g, '')
    try {
      return decodeURIComponent(raw)
    } catch {
      /* 落回下一个分支 */
    }
  }
  const plain = /filename\s*=\s*("([^"]*)"|([^;]+))/i.exec(cd)
  const name = (plain?.[2] ?? plain?.[3] ?? '').trim()
  if (!name) return fallback
  try {
    return decodeURIComponent(name)
  } catch {
    return name
  }
}

/**
 * 下载文档（**带 Authorization 的 blob 下载**，会写 `download_count`）。
 *
 * `filename` 传界面上显示的名字（用户要求"下载名 = 界面名"）；传 `undefined` 时用响应头里的名字。
 */
export async function downloadDocument(docId: number, filename?: string): Promise<void> {
  const resp = await http.get<Blob>(`/documents/${docId}/download`, {
    responseType: 'blob',
    timeout: 0,
  })
  await throwIfJsonError(resp.data)
  const cd = resp.headers?.['content-disposition'] as string | undefined
  const name = filename || filenameFromDisposition(cd, `document-${docId}`)
  const href = URL.createObjectURL(resp.data)
  const a = document.createElement('a')
  a.href = href
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(href), 4000)
}

/* ------------------------------------------------------------ 3.6 预览渲染（xlsx / csv） */

export interface SheetHtml {
  name: string
  html: string
  truncated?: boolean
}

/** `GET /documents/{id}/render/html`：服务端转义后的 HTML 表格 */
export interface RenderHtmlResult {
  document_id: number
  name: string
  ext: string
  kind: string
  size: number
  supported: boolean
  reason?: string
  message?: string
  limit_bytes?: number
  sheets: SheetHtml[]
  limits?: { max_rows: number; max_cols: number }
}

export function renderDocumentHtml(docId: number): Promise<RenderHtmlResult> {
  return get<RenderHtmlResult>(`/documents/${docId}/render/html`)
}

/* ------------------------------------------------------------ 3.3 文本在线编辑 */

/** 文档当前编辑锁（TTL 90s；过期锁视为无人持有） */
export interface DocLockState {
  owner_id: number
  owner_name: string
  base_version: number
  acquired_at?: string | null
  heartbeat_at?: string | null
  expire_at?: string | null
  client_info?: string | null
}

/** `GET /documents/{id}/content` */
export interface DocTextContent {
  document_id: number
  name: string
  text: string
  encoding: string
  eol: LockEol
  bom: boolean
  version: number
  size: number
  sha256: string
  /** 行数超 5 万被截断（此时 `editable=false`，禁止保存） */
  truncated: boolean
  editable: boolean
  max_bytes: number
  lock: DocLockState | null
}

/** `PUT /documents/{id}/content` 入参 */
export interface DocTextSavePayload {
  text: string
  /** 载入时的版本号；不一致 → 409 `VERSION_CONFLICT` */
  base_version: number
  lock_token?: string | null
  note?: string | null
  is_auto?: boolean
  encoding?: string | null
  eol?: LockEol | null
}

/** `PUT /documents/{id}/content` 响应 */
export interface DocTextSaveResult {
  /** false = 内容未变化（不建版本） */
  changed: boolean
  document: ProjectDocument
  version?: number
  diff_stat?: string | null
  summary?: string | null
  encoding?: string
  eol?: LockEol
  trimmed?: number
}

export function getDocumentText(docId: number): Promise<DocTextContent> {
  return get<DocTextContent>(`/documents/${docId}/content`)
}

export function saveDocumentText(docId: number, payload: DocTextSavePayload): Promise<DocTextSaveResult> {
  return put<DocTextSaveResult>(`/documents/${docId}/content`, payload)
}

/* ------------------------------------------------------------ 3.4 编辑锁 */

export interface DocLockAcquired {
  lock_token: string
  expire_at?: string | null
  user_name: string
  base_version?: number
}

/** `GET /documents/{id}/lock`：进编辑器前查"谁在编辑" */
export interface DocLockStatus {
  document_id: number
  held: boolean
  lock: DocLockState | null
  can_edit: boolean
  version: number
  ttl_seconds: number
}

/** 拿锁。被占 → 409 `LOCK_HELD`（`detail` 带持有人） */
export function acquireDocLock(docId: number): Promise<DocLockAcquired> {
  return post<DocLockAcquired>(`/documents/${docId}/lock`)
}

export function getDocLock(docId: number): Promise<DocLockStatus> {
  return get<DocLockStatus>(`/documents/${docId}/lock`)
}

/** 心跳（默认 30s 一次）。token 不符 → 409 `LOCK_LOST` */
export function heartbeatDocLock(
  docId: number,
  lockToken: string,
  baseVersion?: number,
): Promise<{ ok: boolean; expire_at?: string | null; base_version?: number }> {
  return patch(`/documents/${docId}/lock`, { lock_token: lockToken, base_version: baseVersion })
}

/** 释放锁。`force=true` = 负责人强制释放（会踢掉他人） */
export function releaseDocLock(
  docId: number,
  lockToken?: string | null,
  force = false,
): Promise<{ ok: boolean; released: boolean }> {
  return del(`/documents/${docId}/lock`, {
    ...(lockToken ? { lock_token: lockToken } : {}),
    ...(force ? { force: true } : {}),
  })
}

/* ------------------------------------------------------------ 3.5 版本 */

export type DocChangeType = 'upload' | 'edit' | 'replace' | 'rename' | 'restore'

export interface DocumentVersion {
  id: number
  document_id: number
  version: number
  size: number
  sha256?: string | null
  mime?: string | null
  change_type: DocChangeType | string
  diff_stat?: string | null
  summary?: string | null
  is_auto: boolean
  created_by?: number | null
  created_by_name?: string | null
  created_at?: string | null
}

export interface VersionDiff {
  from: number
  to: number
  diff_stat: string
  unified_diff: string
  summary?: string | null
}

export function listDocumentVersions(
  docId: number,
  params: { page?: number; page_size?: number } = {},
): Promise<PageResult<DocumentVersion>> {
  return get<PageResult<DocumentVersion>>(`/documents/${docId}/versions`, params as Record<string, unknown>)
}

/** 版本 diff（`to` 是目标版本号） */
export function diffDocumentVersions(docId: number, from: number, to: number): Promise<VersionDiff> {
  return get<VersionDiff>(`/documents/${docId}/versions/${from}/diff`, { to })
}

/** 回滚到历史版本（以历史内容**新建**一个版本，不删除历史） */
export function restoreDocumentVersion(
  docId: number,
  version: number,
  baseVersion?: number,
): Promise<{ ok: boolean; version: number; document: ProjectDocument }> {
  return post(`/documents/${docId}/versions/${version}/restore`, {
    ...(baseVersion != null ? { base_version: baseVersion } : {}),
  })
}

/* ====================================================================== §5 文件类型字典 */

export interface DocLockConfig {
  ttl_seconds: number
  heartbeat_seconds: number
}

/** `GET /projects/doc-kinds` 响应（docs/20 §5.1 / 契约 §5）——**扩展名的唯一事实来源** */
export interface DocKindsPayload {
  version: number
  kind_order: DocKind[]
  kinds: Record<DocKind, string[]>
  /** 只能下载的扩展名（压缩包、宏文档等）：判定优先级高于 `kinds` */
  binary_only: string[]
  /** 扩展名 → 渲染方式 */
  render: Record<string, string>
  edit_limits: { max_bytes: number; max_lines: number }
  preview_limits: {
    server_render_max_bytes: number
    csv_max_rows: number
    sheet_max_rows: number
    sheet_max_cols: number
  }
  upload_limit_mb: number
  upload_batch_max: number
  folder: { max_depth: number; max_count: number }
  version_keep: number
  trash_days: number
  lock: DocLockConfig
  /**
   * 前端渲染**能力位**（docs/20a §4）：前端按能力位决定用哪个渲染器，**不要按扩展名硬编码**。
   * 后端加一个渲染器时只翻这里，前端无需发版即可感知。
   */
  features: {
    html_preview: boolean
    lo_convert: boolean
    /** `PdfViewer.vue`（pdfjs-dist）是否可用 */
    pdf_js?: boolean
    /** 预留：客户端 docx 渲染器（当前 docx 走服务端） */
    docx_client?: boolean
    /** `PptxViewer.vue`（pptx-preview）是否可用 */
    pptx_client?: boolean
    /** `ExcelViewer.vue`（exceljs 高保真）是否可用 */
    xlsx_client?: boolean
  }
}

/** 文件类型三档字典（页面一般通过 `useDocKindStore()` 取缓存，不必直接调） */
export function fetchDocKinds(): Promise<DocKindsPayload> {
  return get<DocKindsPayload>('/projects/doc-kinds')
}

/* ====================================================================== §4 期与里程碑 */

/** 期对象（`status`: planned/active/achieved/closed；`kind`: phase 执行期 / maintenance 维护期） */
export interface ProjectPhase {
  id: number
  project_id: number
  phase_no: number
  name: string
  goal?: string | null
  acceptance?: string | null
  start_at?: string | null
  end_at?: string | null
  status: PhaseStatusValue | string
  kind: PhaseKindValue | string
  task_total: number
  task_done: number
  /** 0-100 */
  progress: number
  achieved_at?: string | null
  achieved_by?: number | null
  achieved_by_name?: string | null
  /** `auto` 任务全闭环自动达成 / `manual` 人工达成 */
  achieved_source?: 'auto' | 'manual' | null
  summary_md?: string | null
  created_by?: number | null
  created_by_name?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export interface PhaseCreatePayload {
  name?: string | null
  goal?: string | null
  acceptance?: string | null
  kind?: PhaseKindValue
  start_at?: string | null
  end_at?: string | null
}

export type PhaseUpdatePayload = Partial<PhaseCreatePayload> & { summary_md?: string | null }

export interface PhaseAchieveResult {
  phase: ProjectPhase
  forced: boolean
  already: boolean
}

export interface PhaseCloseResult {
  phase: ProjectPhase
  already: boolean
  open_count: number
}

export function listPhases(projectId: number): Promise<ProjectPhase[]> {
  return get<ProjectPhase[]>(`/projects/${projectId}/phases`)
}

export function createPhase(projectId: number, payload: PhaseCreatePayload): Promise<ProjectPhase> {
  return post<ProjectPhase>(`/projects/${projectId}/phases`, payload)
}

export function getPhase(phaseId: number): Promise<ProjectPhase> {
  return get<ProjectPhase>(`/phases/${phaseId}`)
}

export function updatePhase(phaseId: number, payload: PhaseUpdatePayload): Promise<ProjectPhase> {
  return put<ProjectPhase>(`/phases/${phaseId}`, payload)
}

/** `planned → active` */
export function startPhase(phaseId: number): Promise<ProjectPhase> {
  return post<ProjectPhase>(`/phases/${phaseId}/start`)
}

/** 人工达成。有未闭环任务 → 409 `PHASE_HAS_OPEN_TASKS`（`force=true` 强制达成并留痕） */
export function achievePhase(
  phaseId: number,
  payload: { summary_md?: string; force?: boolean } = {},
): Promise<PhaseAchieveResult> {
  return post<PhaseAchieveResult>(`/phases/${phaseId}/achieve`, payload)
}

/** 关闭期（遗留任务不删，`open_count` 是提示数量） */
export function closePhase(phaseId: number, reason?: string): Promise<PhaseCloseResult> {
  return post<PhaseCloseResult>(`/phases/${phaseId}/close`, { reason: reason || null })
}

/** 开启下一期 / 维护期（当前期必须 achieved 或 closed） */
export function nextPhase(
  phaseId: number,
  payload: { kind?: PhaseKindValue; name?: string; goal?: string; start_at?: string; end_at?: string } = {},
): Promise<ProjectPhase> {
  return post<ProjectPhase>(`/phases/${phaseId}/next`, payload)
}

/** 批量归期（只能归入 `active` 的期） */
export function addPhaseTasks(
  phaseId: number,
  taskIds: number[],
): Promise<{ phase_id: number; added: number; moved: number; skipped: number }> {
  return post(`/phases/${phaseId}/tasks`, { task_ids: taskIds })
}

/** 把任务移出期（任务本身不删） */
export function removePhaseTask(phaseId: number, taskId: number): Promise<unknown> {
  return del(`/phases/${phaseId}/tasks/${taskId}`)
}

/** 期内任务列表（**参与口径**：非参与成员为空列表，属预期，不是"没有任务"） */
export function listPhaseTasks(
  phaseId: number,
  params: { page?: number; page_size?: number; sort?: string } = {},
): Promise<PageResult<ProjectTaskRow>> {
  return get<PageResult<ProjectTaskRow>>(`/phases/${phaseId}/tasks`, params as Record<string, unknown>)
}

/* ====================================================================== §4/§5 任务联动 */

/**
 * 专项下的任务行。
 *
 * 字段是任务模块 `serialize_brief` 的子集 + 宽松兼容（`[key: string]: unknown`），
 * 详情页可把它当 `TaskRow` 用；**不要**在这里复制 task 模块的全部字段（会与之漂移）。
 */
export interface ProjectTaskRow {
  id: number
  task_no?: string
  title?: string
  status?: string
  priority?: string
  task_type?: string
  owner_id?: number | null
  owner_name?: string | null
  assignee_id?: number | null
  assignee_name?: string | null
  due_at?: string | null
  updated_at?: string | null
  progress_info?: { percent: number; stage: string; subtask_total: number; subtask_done: number } | null
  [key: string]: unknown
}

export interface ProjectTaskQuery {
  status?: string
  priority?: string
  keyword?: string
  task_type?: string
  /** 默认 `priority,due_at` */
  sort?: string
  page?: number
  page_size?: number
}

export function listProjectTasks(
  projectId: number,
  query: ProjectTaskQuery = {},
): Promise<PageResult<ProjectTaskRow>> {
  return get<PageResult<ProjectTaskRow>>(`/projects/${projectId}/tasks`, query as Record<string, unknown>)
}

/**
 * 把已有任务关联进专项（`proj.task.link`）。
 *
 * 只能关联"我可见且有权编辑归属"的 `ops` 任务；`project` 类任务 → 422 `PROJECT_TASK_TYPE`。
 */
export function linkProjectTasks(projectId: number, taskIds: number[]): Promise<unknown> {
  return post(`/projects/${projectId}/tasks/link`, { task_ids: taskIds })
}
