# 专项中心 · 前后端接口契约（施工用，非最终文档）

> 本文件是**并行开发的临时契约**，由根目录根据后端实际实现整理，供前端 D/E 直接照抄。
> 最终以 `docs/20-专项中心设计方案.md` §9 与后端路由为准；本文件与实现不一致时以实现为准并回报根。

前缀 `/api/v1`。响应错误统一 `{code, message, detail, trace_id}`。

---

## 1. 项目（专项）

| 方法 | 路径 | 权限码 | 要点 |
|------|------|--------|------|
| GET | `/projects` | 页面 `proj.list` | 分页 `{items,total,page,page_size,pages}`；筛选 `keyword,status,duration_type,owner_id,mine,role,page,page_size`；`all=true` 返回裸数组 |
| GET | `/projects/doc-kinds` | 页面 `proj.detail` | **文件类型三档字典**，见 §5 |
| POST | `/projects` | `proj.create` | body: `name,code,owner_id,description,start_at,end_at,duration_type,leader_policy,member_invite` |
| GET | `/projects/{id}` | `proj.detail` | 详情，含 `members[]`、`capabilities[]`、`doc_summary`、`phases[]` |
| PUT | `/projects/{id}` | `proj.write` / `proj.settings` | 同上字段 |
| DELETE | `/projects/{id}` | — | **410 `PROJECT_ARCHIVE_ONLY`**，前端**不展示删除入口** |
| POST | `/projects/{id}/archive` | `proj.archive` | body `{note}`；组长必填原因 |
| POST | `/projects/{id}/restore` | `proj.archive` | |
| POST | `/projects/{id}/renew` | `proj.settings` | body `{end_at}` |
| GET | `/projects/{id}/member-capabilities` | `proj.detail` | `{capabilities:[...], role, status}` |
| GET | `/projects/{id}/logs` | `proj.detail` | 动态时间线，分页 |

**`capabilities` 取值（**权威 12 个**，前端据此显隐按钮）**：
`view` 看专项/成员/文档列表 · `upload` 上传/重传 · `download` 下载与预览字节 · `edit` 在线编辑/重命名/移动/建文件夹 ·
`delete_doc` 移入回收站（普通成员仅限自己上传的） · `purge_doc` 彻底删除（仅负责人/管理员） ·
`manage_member` 确认待加入/移出/改角色 · `invite` 拉人 · `archive` 归档/恢复 · `settings` 期限续期/组长策略/邀请开关 ·
`manage_phase` 期与里程碑 · `link_task` 专项内建任务/关联任务

> 已归档 / 已到期的专项，后端会把写类能力（upload/edit/delete_doc/purge_doc/manage_member/invite/manage_phase/link_task）全部剔除，
> 前端**直接用返回的 capabilities 显隐即可，不要再自己判断 status**。

**项目对象关键字段**：
```
id, code, name, description, owner_id, owner_name,
status(DB 原值 active|expired|archived), effective_status(展示口径，含惰性派生的 expired),
duration_type(ongoing|fixed), start_at, end_at, days_left,   ← days_left 负数=已超期
leader_policy(supervise|assist), member_invite(bool),
archived_at, archived_by, archive_note,
resource_count, member_count, pending_member_count,
doc_count, storage_bytes, storage_quota_bytes,     ← ✅ 已实现（未删文档计数 + 字节数 + 配额）
my_capabilities[],   ← 列表页用；详情页另有同内容的 capabilities[]
created_at, updated_at
```
> ⚠️ **状态展示请用 `effective_status`**（`status` 保留 DB 原值以兼容老筛选）。
> ⚠️ `active_phase` / `task_open_count` **未实现**（不进本期）；期进度请调 `listPhases(projectId)` 取聚合的 `task_total/task_done/progress`。

---

## 2. 成员

| 方法 | 路径 | 权限码 | 说明 |
|------|------|--------|------|
| GET | `/projects/{id}/members` | `proj.detail` | `[{user_id,username,display_name,role,status,joined_at,invited_by}]` |
| POST | `/projects/{id}/members` | `proj.member.manage` 或 `proj.member.invite` | `{user_ids:[], role?}`；普通成员邀请 → `status=pending` |
| POST | `/projects/{id}/members/{uid}/confirm` | `proj.member.manage` | 确认待加入（`pending → active`） |
| PUT | `/projects/{id}/members/{uid}` | `proj.member.manage` | `{role}` 改角色 |
| DELETE | `/projects/{id}/members/{uid}` | `proj.member.manage` | 软移出 `status=left`；负责人不可移出 |
| POST | `/projects/{id}/leave` | 登录成员 | 自己退出 |

`role`: `owner|manager|member|viewer`；`status`: `active|pending|left`

---

## 3. 文档库

### 3.1 文件夹

| 方法 | 路径 | 权限码 |
|------|------|--------|
| GET | `/projects/{id}/folders/tree` | `proj.detail` |
| POST | `/projects/{id}/folders` | `project_doc:upload` |
| PUT | `/folders/{fid}` | `project_doc:edit` |
| DELETE | `/folders/{fid}?force=` | `project_doc:delete` |
| GET/PUT | `/folders/{fid}/rule` | 上传规则（委派上传） |

**树响应**：
```jsonc
{ "project_id": 1, "total": 12, "truncated": false, "root_doc_count": 3,
  "folders": [ { "id":1, "parent_id":null, "name":"需求资料", "kind":"normal", "sort":0,
                 "doc_count":5, "children":[ ... ] } ] }
```

### 3.2 文档

| 方法 | 路径 | 权限码 | 说明 |
|------|------|--------|------|
| GET | `/projects/{id}/documents` | `proj.detail` | 分页；`folder_id,root_only,kind,ext,keyword,uploaded_by,trash,sort,page,page_size`；`sort` 支持 `name/size/updated_at/created_at`，前缀 `-` 倒序 |
| POST | `/projects/{id}/documents` | `project_doc:upload` | **multipart**：`file`、`folder_id`、`on_conflict(rename|overwrite)`、`description` |
| GET | `/documents/{did}` | `proj.detail` | 详情 |
| PUT | `/documents/{did}` | `project_doc:edit` | `{name,folder_id,description,tags}` |
| PUT | `/documents/{did}/move` | `project_doc:edit` | `{folder_id}` |
| POST | `/documents/{did}/replace` | `project_doc:upload` | multipart 重传为新版本 |
| DELETE | `/documents/{did}` | `project_doc:delete` | 移入回收站 |
| DELETE | `/documents/{did}/purge` | `project_doc:delete` | `{confirm_name}` 必须与文件名完全一致 |
| POST | `/documents/{did}/restore` | `project_doc:delete` | |
| GET | `/projects/{id}/trash` | `project_doc:delete` | 回收站分页 |
| GET | `/documents/{did}/download` | `project_doc:download` | **流式，RFC5987 中文名** |
| GET | `/documents/{did}/raw` | `proj.detail` | inline 预览字节（CSP sandbox） |
| GET | `/documents/{did}/render/html` | `proj.detail` | xlsx/csv → `{sheets:[{name,html,truncated}]}` |

**文档对象字段**：
```
id, project_id, folder_id, name, kind(editable|preview|legacy|binary), ext, mime, size, sha256,
current_version, description, tags[], uploaded_by, uploaded_by_name, updated_by, updated_by_name,
created_at, updated_at, deleted_at, deleted_by, trash_expire_at, preview_status, download_count,
render(client_mammoth|server_html|none), in_trash
```

### 3.3 文本在线编辑

| 方法 | 路径 | 权限码 |
|------|------|--------|
| GET | `/documents/{did}/content` | `project_doc:edit` |
| PUT | `/documents/{did}/content` | `project_doc:edit` |

`GET` 返回：
```
{ document_id, name, text, encoding, eol(lf|crlf), bom, version, size, sha256,
  truncated, editable, max_bytes, lock: null | {owner_id, owner_name, base_version,
  acquired_at, heartbeat_at, expire_at, client_info} }
```

`PUT` body：`{text, base_version, lock_token, note, is_auto, encoding, eol}`
- 成功：`{changed:true, document:{...}, version:<新版本号>, diff_stat:"+12/-3", trimmed}`
- 无变化：`{changed:false, document:{...}}`
- `base_version` 不一致 → **409 `VERSION_CONFLICT`**（前端弹「载入最新 / 另存副本」）
- 编码无法回写 → 422 `TEXT_ENCODE_FAILED`

### 3.4 编辑锁

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/documents/{did}/lock` | 拿锁 → `{lock_token, expire_at, user_name}`；被占 → 409 `LOCK_HELD` |
| PATCH | `/documents/{did}/lock` | 心跳；token 不符 → 409 `LOCK_LOST` |
| POST | `/documents/{did}/lock/heartbeat` | 同上（兼容） |
| DELETE | `/documents/{did}/lock` | 释放；`?force=1` 负责人强制释放 |

**TTL 90s，前端每 30s 心跳。** 进入编辑器先看 `GET /content` 的 `lock` 字段。

### 3.5 版本

| 方法 | 路径 |
|------|------|
| GET | `/documents/{did}/versions`（分页） |
| GET | `/documents/{did}/versions/{v}/diff?to=` |
| POST | `/documents/{did}/versions/{v}/restore` |

版本对象：`{id,document_id,version,size,sha256,mime,change_type(upload|edit|replace|rename),diff_stat,summary,is_auto,created_by,created_by_name,created_at}`

### 3.6 预览渲染方式（前端据此选组件）

| ext | `render` | 前端做法 |
|-----|----------|----------|
| png/jpg/jpeg/gif/webp/bmp/svg | `native` | `<img>` + blob |
| pdf | `native` | `<iframe>` + blob |
| txt/md/sql/yml/... | `editable` | 只读 CodeMirror 或 `<pre>` |
| xlsx/csv | `server_html` | 调 `/render/html`，用已转义 HTML 渲染 |
| docx | `client_mammoth` | **前端暂不支持** → 提示「请下载」（mammoth 未接入时） |
| pptx/odt/ods/odp/docm/xlsm | `none` | 提示「该格式不支持在线预览，请下载」 |

---

## 4. 分期与里程碑（由 be-phase 实现）

| 方法 | 路径 | 权限 |
|------|------|------|
| GET/POST | `/projects/{id}/phases` | `proj.detail` / `project_phase:manage` |
| PUT | `/phases/{pid}` | `project_phase:manage` |
| POST | `/phases/{pid}/start` | `project_phase:manage` |
| POST | `/phases/{pid}/achieve` | `project_phase:manage` |
| POST | `/phases/{pid}/close` | `project_phase:manage` |
| POST | `/phases/{pid}/next` | `project_phase:manage` |
| POST | `/phases/{pid}/tasks` | `project_phase:manage` |
| DELETE | `/phases/{pid}/tasks/{task_id}` | `project_phase:manage` |
| GET | `/projects/{id}/tasks` | `proj.detail` |
| POST | `/projects/{id}/tasks/link` | `project:task` |

期对象：`{id, project_id, phase_no, name, goal, acceptance, start_at, end_at, status(planned|active|achieved|closed), kind(phase|maintenance), task_total, task_done, progress, achieved_at, achieved_by, achieved_source(auto|manual), summary_md}`

---

## 5. `GET /projects/doc-kinds` 响应（前端不硬编码扩展名）

```jsonc
{
  "version": 1,
  "kind_order": ["editable","preview","legacy","binary"],
  "kinds": {
    "editable": ["txt","md","sql","yml", ...],
    "preview":  ["png","jpg","pdf","xlsx","csv","docx", ...],
    "legacy":   ["doc","xls","ppt","wps","et","dps"],
    "binary":   []
  },
  "binary_only": ["docm","xlsm","pptm","zip","rar","7z", ...],
  "render": { "xlsx":"server_html", "csv":"server_html", "docx":"client_mammoth", "pptx":"none", ... },
  "edit_limits":   { "max_bytes": 2097152, "max_lines": 50000 },
  "preview_limits":{ "server_render_max_bytes": 20971520, "csv_max_rows": 2000, "sheet_max_rows": 5000, "sheet_max_cols": 100 },
  "upload_limit_mb": 200,
  "upload_batch_max": 20,
  "folder": { "max_depth": 5, "max_count": 500 },
  "version_keep": 50,
  "trash_days": 30,
  "lock": { "ttl_seconds": 90, "heartbeat_seconds": 30 },
  "features": { "html_preview": false, "lo_convert": false }
}
```

**判定算法（前端 `kindOf(name)`）**：
1. 取小写文件名**最后一段扩展名**（`a.tar.gz` → `gz`）；
2. 在 `binary_only` 里 → `binary`；
3. 依次查 `kind_order` 的 `kinds[kind]`，命中即返回；
4. 都不在 → `binary`。

---

## 6. 错误码（前端 toast 提示用）

| code | HTTP |
|------|------|
| `PROJECT_ARCHIVE_ONLY` | 410 |
| `PROJECT_ARCHIVED` / `PROJECT_EXPIRED` | 422 |
| `NAME_CONFLICT` / `FOLDER_NOT_EMPTY` | 409 |
| `FOLDER_TOO_DEEP` / `CYCLE_MOVE` | 422 |
| `FILE_KIND_NOT_EDITABLE` / `BINARY_CONTENT` / `TEXT_TOO_LARGE` | 422 |
| `VERSION_CONFLICT` / `LOCK_HELD` / `LOCK_LOST` | 409 |
| `PROJECT_QUOTA_EXCEEDED` / `FILE_TOO_LARGE` | 413 |
| `PHASE_ACTIVE_EXISTS` / `PHASE_HAS_OPEN_TASKS` | 409 |
| `PHASE_NOT_ACHIEVABLE` / `OWNER_CANNOT_LEAVE` / `PROJECT_TASK_TYPE` | 422 |
