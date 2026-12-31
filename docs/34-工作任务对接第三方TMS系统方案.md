# 34. 工作任务对接第三方 TMS 任务管理系统方案

> 状态：**已实施（2026-12-31，v1.4）** · 编写日期：2026-12-31 · v1.1（2026-12-31 业务确认：大类同名映射 / 紧急程度映射 / 拉取全部 / 确认完成不推终态 / `task:tms_sync` 默认授 operator，见 §14 D1~D5） · v1.2（增：系统日志 → 三方接口日志 Tab + `task_tms_api_log` 表，§4.5 / §8.3 / §10.6）
> 依据：《TMS 开放接口对接文档（批次34 R11/R12，批次38/38.1/38.2/批次39/批次40/批次41 修订）》（2026-12-29 版）
> 范围：把系统现有「工作任务」（`task` 模块）与第三方 TMS 任务管理系统双向打通，覆盖 4 项需求：
> ① 系统设置新增「工作任务」Tag（对接配置 + 自动同步）；② 列表同步按钮 / 新建勾选同步 / 详情同步按钮；
> ③ 用户名称权限口径适配；④ 本地处理记录 / 提交完成 / 任务进度 = 三方进度汇报。

---

## 1. 背景与目标

第三方 TMS 提供了一组**免登录、秘钥鉴权**的开放接口，可查询任务、创建/更新任务、汇报任务进展。
本系统「工作任务」是运维团队日常建单、派发、跟进的主入口，两边长期并存会出现「同一件事记两遍」。

目标：

1. **一个入口，两处可见**：在本地建单可勾选同步到 TMS；TMS 里已有的任务可一键拉回本地；
2. **进展自动外发**：本地「添加处理记录 / 提交完成 / 打回 / 挂起 / 恢复 / 开始处理 / 确认完成」自动以 TMS「进度汇报」形式写回；
3. **权限按用户名称对齐**：TMS 用「显示名」区分责任人/实施人/提出人，本系统用 `user_id`，需要一张**用户名称映射**把两边的人对上，天然解决"谁能看到/归属谁"；
4. **可配置、可观测、可降级**：配置集中在「系统设置 → 工作任务」；每次同步有日志、有状态、有失败原因；TMS 不可用**绝不阻塞**本地建单与流转。

---

## 2. TMS 开放接口速览与硬限制（决定设计边界）

### 2.1 可用端点（前缀 `/api/v1/integration`，别名 `/api/v1/openapi`，两边等价）

| 能力 | 方法与路径 | 关键入参 | 关键返回 |
|---|---|---|---|
| 查询任务 | `GET/POST /openapi/query` | 二选一：`taskStartFrom`+`taskStartTo`（**任务接收时间**，YYYY-MM-DD）或 `taskId`；可选 `reporter/owner/assignee/keyword` | `data.total` + `data.items[]`（含 `status/progressPercent/receivedDate/planStartDate/planEndDate/reporterName/ownerName/assigneeNames`、`progresses[]` 近 20 条、`subtasks[]`） |
| 新建任务 | `POST /openapi/save`（不带 taskId） | 必填 `title`(2~120)/`categoryName`/`urgencyName`/`ownerName`/`receivedDate`；可选 `reporterName/assigneeNames/planStartDate/planEndDate/requirement`(≤5000)`/requirementType` | **HTTP 201**，`data.task.taskId`（后续主键） |
| 更新任务 | `POST /openapi/save`（带 `taskId`/`seqNo`） | **部分更新**：只传要改的字段 | HTTP 200，`data.action="update"` |
| 进度汇报 | `POST /openapi/progress` | `taskId`/`seqNo` 二选一必有；`content`(≤2000)；`percentAfter`(0~98 整数)；`statusAfter`(∈`DOING/BLOCKED/PENDING_CONFIRM`)；`BLOCKED` 时 `blockReason`≥5 字；`progressDate`≤今天；`reporterName` 可选 | **HTTP 201**；同日同内容重复 → **409 / 40902** |

鉴权四通道任选：`X-Api-Key` 头 / `Authorization: Bearer` / 查询串 `?secret=` / 请求体 `secret`。
统一信封 `{code, msg, data, traceId}`；错误码：`40001` 参数缺失/非法、`40002` 业务规则拒绝、`40301` 秘钥错误或未配置、`40401` 不存在、`40902` 重复汇报。

### 2.2 硬限制（设计必须接受的事实）

| # | 限制 | 设计影响 |
|---|---|---|
| L1 | **`status`、`progressPercent` 不能通过 `save` 修改**（40002） | 状态/进度只能走 `progress`；且只能流转到 `DOING/BLOCKED/PENDING_CONFIRM` |
| L2 | **`progress` 不能把任务置为完成/取消**；100% 只能由 TMS 内「已确认完成」写入 | 本地「确认完成」无法让 TMS 完结 → 只能汇报到 98% 并留提示，TMS 内仍需人工确认（见 §5.4、§14） |
| L3 | `progress` 的 `reporterName` 必须是 TMS 内存在的用户显示名，否则 40001；不传则留痕为「第三方对接」 | 必须做用户名称映射（§6）；映射不到时**省略**该字段而不是乱传 |
| L4 | `save` 的 `categoryName/urgencyName/ownerName/assigneeNames/reporterName` 必须与 TMS 内**名称完全一致**（含空格/简称），不存在 → 40001 | 分类/紧急程度/用户三张映射表 + 前端可配置；错误要翻译成"哪个名字不对" |
| L5 | `progress` 同任务同日同内容 → **409/40902** | 重试遇到它视为**成功（幂等命中）**，不记为失败 |
| L6 | 已「完成/取消」的 TMS 任务不再接受进展汇报（40002） | 本地后续动作对该任务记 `skipped`，不重试 |
| L7 | `query` **不分页**、无状态/大类筛选、字段名白名单只有 8 个（批次41：多传即 400） | 只能按 `taskStartFrom/taskStartTo` 时间窗增量拉取 + 本地过滤；绝不传 `status/pageSize/ownerName` |
| L8 | 没有「字典/用户」查询接口 | 合法大类名/紧急程度名/用户名只能从 `query` 结果里收集；配置页提供「测试连接」把样例值回显出来 |
| L9 | `progressDate` 不能晚于今天；早于任务创建日会被标补录 | 推送时**不传** `progressDate`（默认今天） |
| L10 | 标题 2~120 字、`requirement` ≤5000、`content` ≤2000 | 发送前逐项校验/截断（标题超长直接拒绝并提示，不静默截断） |
| L11 | `query` 的时间范围按**任务接收时间** `receivedDate` 过滤 | 增量窗口用 `receivedDate`；"按创建时间"不对齐会漏单（文档 §9.9 明确此坑） |

---

## 3. 总体设计

### 3.1 模块与文件划分（全部落在 `task` 模块内，不新建顶层模块）

```
backend/app/modules/task/
├── tms_client.py      纯 HTTP 客户端：TmsClient（query/save/progress）+ 信封解析 + 错误分类；
│                      每次 HTTP 尝试（含失败/超时）落一行 task_tms_api_log（§4.5），独立事务、写失败不影响业务
├── tms_config.py      配置读写：system_config 的 task.tms.config / task.tms.state；secret 加密/掩码；校验
├── tms_usermap.py     用户名称映射：解析顺序、反向查本地用户、唯一性校验、已知 TMS 名单缓存
├── tms_mapping.py     字段/状态/优先级/进度百分比映射（纯函数，单测主战场）
├── tms_sync.py        同步引擎：pull（三向合并）、push_task（create/update）、progress 构建、日志与 outbox 重试
├── tms_hooks.py       本地动作 → outbox 的钩子（被 flow.py / service.py 调用，同事务写入）
└── tms_router.py      独立路由（不并入 task/router.py）：
                       /tasks/tms/meta、/tasks/tms/sync（静态，必须先于 /tasks/{id}）
                       /tasks/{task_id}/tms/sync
                       /system/tms-config*（配置 / 测试 / 立即同步 / 用户映射 / 同步日志）
                       /system/tms-api-logs*（系统日志 → 三方接口日志：列表 / 详情）
backend/app/worker/tms_sync.py   自动同步线程（配置调度 + outbox 重试 + 心跳 tms_sync）
```

注册要点（沿用 AGENTS.md 既有约定）：
- `task/tms_router.py` 在 `app/modules/registry.py` 中**排在 `task.router` 之前**注册（`/tasks/tms/*` 与 `/tasks/{task_id}` 同前缀，后注册会被 `{task_id}` 抢去按 int 解析 → 422）；`tests` 里加路由顺序用例（参照 `test_dynamic_ledger_routes.py`）。
- `worker/__main__.py` 的 `run_threads([...])` 增加 `("tms_sync", tms_sync.run_forever)`；`app/worker/__init__.py` 顶部说明补一行。
- 表模型登记 `app/db/base_import.py` 的 `_MODELS`；新迁移 **`0032_task_tms.py`**（接在 `0031_tiansuan_longtext` 之后）。

### 3.2 四条数据流

```
┌────────────────────────────── 本系统（dsj-helper） ──────────────────────────────┐        ┌──────── TMS ────────┐
│                                                                                  │        │                     │
│  ① 配置：系统设置 → 工作任务 (tms_config)  ── TmsClient(X-Api-Key) ───────────────┼──测试──▶│ GET /openapi/query  │
│                                                                                  │        │                     │
│  ② 拉取（手动按钮 / worker 定时）：                                               │        │                     │
│     选 window(receivedDate) → query → 字段映射 → 三向合并 → 建/改本地任务         │        │                     │
│     ← progress/subtasks 摘要 ─ 去重入 task_progress(source='tms')  ◀──────────────┼────────│ query(data.items)   │
│                                                                                  │        │                     │
│  ③ 推送任务（新建勾选 / 详情按钮 / 自动回推）：                                    │        │                     │
│     task → 映射 payload → save(create/update) → 回写 tms_task_id/hash/snapshot    │──POST─▶│ /openapi/save       │
│                                                                                  │        │                     │
│  ④ 进度外发（本地流转实时）：                                                      │        │                     │
│     flow 动作 → 同事务写 outbox(task_tms_sync_log=pending) → 提交后异步投递        │──POST─▶│ /openapi/progress   │
│     worker 兜底重试（指数退避；40902 记 duplicate=成功；40002 记 skipped）          │        │                     │
└──────────────────────────────────────────────────────────────────────────────────┘        └─────────────────────┘
```

### 3.3 设计原则

1. **本地事务优先，三方不阻塞**：TMS 失败永不回滚本地建单/流转；所有外发走 **outbox**（本地事务内插入 `task_tms_sync_log`），事务提交后投递，失败重试。
2. **三向合并，冲突可解释**：以「上次成功同步的字段快照 `tms_snapshot`」为 base，比较「本地现值」与「三方现值」，按字段判定谁改的；双方都改 → 冲突（可配置策略）。
3. **幂等**：拉取按 `tms_task_id` 关联、进度按 `tms_ref` 去重、进度汇报 40902 视为成功、推送 create 重试前先按 `keyword` 查一次防重复建单。
4. **名称映射显式化**：所有发给 TMS 的「人/大类/紧急程度」都走映射表并**先校验再发送**；错误信息点名具体名字。
5. **本地权限模型不变**：TMS 秘钥是"全量数据钥匙"（文档明确"数据不按角色过滤"），拉回后仍由本系统 `scope_clause / can_view` 控制可见性；对接配置与日志仅管理员可见。
6. **一期不做**：子任务双向同步、附件同步（TMS 无附件接口）、本地删除同步到 TMS（TMS 无删除接口）、TMS 状态反向驱动本地状态（拉取后本地状态以本地流程为准，仅展示三方状态徽标）。

---

## 4. 数据模型（迁移 `0032_task_tms`）

### 4.1 `task` 表新增列（全部可空，存量零影响）

| 列 | 类型 | 说明 |
|---|---|---|
| `tms_task_id` | BIGINT NULL | TMS 主键（`save` 返回 `data.task.taskId`）；**唯一索引 `uk_task_tms_task_id`**（MySQL 允许多个 NULL） |
| `tms_seq_no` | VARCHAR(32) NULL | TMS 编号（展示用） |
| `tms_origin` | VARCHAR(8) NOT NULL DEFAULT '' | 来源：`push`=本地建单推送；`pull`=从 TMS 拉取入库；空=未关联 |
| `tms_sync_state` | VARCHAR(16) NOT NULL DEFAULT '' | `''`未关联 / `linked`已关联 / `conflict`冲突 / `failed`最近失败 / `missing`三方任务不存在 / `syncing`推送中（CAS 占位） |
| `tms_status` | VARCHAR(24) NULL | TMS 侧状态码（`NOT_STARTED/DOING/BLOCKED/PENDING_CONFIRM/DONE/CANCELED`） |
| `tms_progress_percent` | INT NULL | TMS 侧进度（0~100；本地 `progress_info.percent` 不改，详情分开展示） |
| `tms_synced_at` | DATETIME NULL | 最近一次成功同步（UTC） |
| `tms_sync_hash` | VARCHAR(64) NULL | 最近一次双方一致的映射字段指纹（sha256） |
| `tms_snapshot` | JSON NULL | 最近一次双方一致的**映射字段快照**（三向合并的 base；含 `subtasks` 只读摘要、`progress_seen` 可选） |
| `tms_sync_error` | VARCHAR(500) NULL | 最近一次失败/冲突原因（中文，直接展示在详情） |
| `tms_received_date` | DATE NULL | TMS 任务接收日（列表可选展示/排序用） |

索引：`idx_task_tms_state(tms_sync_state)`（worker 扫待处理/冲突）、`uk_task_tms_task_id(tms_task_id)`。

### 4.2 `task_tms_sync_log`（执行日志 + outbox 一体）

一次「逻辑同步操作」一行，重试只更新该行（`attempts`、`next_retry_at`、`status`），不刷多行；详情页「同步记录」读最近 N 条。

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | PK | |
| `direction` | VARCHAR(8) | `in`（拉取/入库）/ `out`（推送/汇报） |
| `action` | VARCHAR(24) | `pull` / `task_create` / `task_update` / `progress` / `config_test` |
| `task_id` | BIGINT NULL | 本地任务 id（拉取新增时回填） |
| `tms_task_id` | BIGINT NULL | TMS 任务 id |
| `trigger` | VARCHAR(8) | `manual`（按钮）/ `auto`（worker）/ `hook`（本地动作联动） |
| `local_action` | VARCHAR(16) NULL | 触发此条进度汇报的本地动作（`process/submit/confirm/...`） |
| `status` | VARCHAR(12) | `pending` → `success` / `failed` / `skipped` / `duplicate` / `conflict` |
| `attempts` | INT NOT NULL DEFAULT 0 | 已尝试次数（上限 5） |
| `next_retry_at` | DATETIME NULL | 下次重试时间（UTC）；空=不重试 |
| `http_status` | INT NULL | TMS HTTP 状态码 |
| `biz_code` | INT NULL | 信封 `code`（0/40001/40002/40301/40401/40902…） |
| `trace_id` | VARCHAR(64) NULL | TMS `traceId`（排障给 TMS 管理员） |
| `request_payload` | TEXT NULL | 发送体摘要（**已脱敏，不含 secret**；截断 4000） |
| `response_summary` | TEXT NULL | 响应摘要（截断 4000） |
| `error_msg` | VARCHAR(500) NULL | 中文错误（翻译后的，如「用户『张三』在三方系统不存在」） |
| `duration_ms` | INT NULL | 耗时 |
| `operator_id` | BIGINT NULL | 触发人（worker 为 NULL） |
| `created_at` / `updated_at` | DATETIME | UTC |

索引：`idx_tms_log_task(task_id, created_at)`、`idx_tms_log_status(status, next_retry_at)`、`idx_tms_log_time(created_at)`。

### 4.3 `task_tms_user_map`（用户名称映射，需求 ③）

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | PK | |
| `user_id` | BIGINT NOT NULL | 本地 `sys_user.id`，唯一索引 |
| `tms_name` | VARCHAR(64) NOT NULL | TMS 显示名（**全表唯一索引**，防两人映射同名） |
| `verified` | TINYINT NOT NULL DEFAULT 0 | 0=未验证 / 1=在 TMS 已知名单中命中 |
| `verified_at` | DATETIME NULL | 最近验证时间 |
| `updated_by` / `updated_at` | | |

> 不直接改 `sys_user` 加列：① 用户模块的编辑 schema 全量 `extra="forbid"`（新增字段要连带动 `UserUpdateIn` 与用户管理 UI）；② 映射是"对接配置"，应随对接配置一起启停/清理；③ 有独立校验状态与批量维护入口。

### 4.4 `task_progress` 表新增列（`progresses[]` 入站 + 来源徽标）

| 列 | 类型 | 说明 |
|---|---|---|
| `source` | VARCHAR(8) NOT NULL DEFAULT 'local' | `local` 本地 / `tms` 三方拉取 / `tms_push` 本地动作已外发（仅标记） |
| `tms_ref` | VARCHAR(64) NULL | 入站去重指纹 `sha1(task_id|createdAt|authorName|content)`；索引 `idx_task_progress_tms_ref(task_id, tms_ref)`；本地记录为 NULL |
| `tms_author` | VARCHAR(64) NULL | 三方汇报人原始显示名（本地用户映射不到时仍可展示） |
| `tms_percent` | INT NULL | 该条进展同时汇报的进度（0~98） |

新增动作常量 `ACT_TMS_PROGRESS = "tms_progress"`（`task_progress.action` 列为 `String(16)` 够用）；前端 `TaskProgressList.vue` 增加该动作的中文标签「三方进度」与徽标（F1：含说明 tooltip「来自三方任务管理系统的进度汇报」）。

### 4.5 `task_tms_api_log`（三方接口调用日志，append-only，供「系统日志 → 三方接口日志」排查）

**与 `task_tms_sync_log`（§4.2）的分工**：`sync_log` 记**业务**（哪张任务、哪个动作、outbox 状态/重试次数/是否冲突）；`api_log` 记**调用**——`TmsClient` 每发一次 HTTP 请求就落一行（含 outbox 重试的每次尝试、测试连接、手动同步、自动同步），用于"接口为什么报错"。一条 `sync_log` 可对应多行 `api_log`（`sync_log_id` 关联）。

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | PK | |
| `endpoint` | VARCHAR(16) | `query` / `save` / `progress` |
| `method` | VARCHAR(8) | `GET` / `POST` |
| `url` | VARCHAR(512) | 请求 URL（**不含 secret**，统一走 `X-Api-Key` 头） |
| `http_status` | INT NULL | HTTP 状态码（超时/连接失败为 NULL） |
| `biz_code` | INT NULL | 信封 `code`（0/40001/40002/40301/40401/40902；解析失败为 NULL） |
| `ok` | TINYINT NOT NULL DEFAULT 0 | `http 2xx && biz_code==0` |
| `trace_id` | VARCHAR(64) NULL | TMS `traceId`（排障时交给 TMS 管理员） |
| `duration_ms` | INT NULL | 耗时 |
| `request_body` | TEXT NULL | 请求体（**脱敏**：`secret` 字段替换为 `***`、截断 4000 字；不记录请求头） |
| `response_body` | TEXT NULL | 响应体（截断 4000 字；`data.items` 过大时只截断，不做结构改写） |
| `error_msg` | VARCHAR(500) NULL | 传输层错误/解析失败的中文摘要（超时、连接拒绝、非 JSON 等） |
| `error_kind` | VARCHAR(16) NULL | `ok` / `auth` / `biz` / `param` / `not_found` / `duplicate` / `http` / `timeout` / `network` / `parse` |
| `sync_log_id` | BIGINT NULL | 关联 `task_tms_sync_log.id`（测试连接等无业务日志时为 NULL） |
| `task_id` | BIGINT NULL | 本地任务 id（构建调用上下文时传入，便于「按任务查全部调用」） |
| `operator_id` | BIGINT NULL | 触发人（worker 自动同步/重试为 NULL） |
| `trigger` | VARCHAR(8) | `manual` / `auto` / `hook` / `test` |
| `created_at` | DATETIME NOT NULL | 调用时间（UTC） |

索引：`idx_tms_api_log_time(created_at)`、`idx_tms_api_log_trace(trace_id)`、`idx_tms_api_log_task(task_id, created_at)`、`idx_tms_api_log_sync(sync_log_id)`。

**写入规则**：① 在 `TmsClient.request()` 的 `finally` 里写（成功、HTTP 错误、信封非 0、超时、连接异常、非 JSON 全部覆盖）；② 使用**独立 DB session**（`SessionLocal()`）提交，避免业务事务回滚把日志一起回滚；③ 写日志本身 `try/except` 吞掉，绝不影响业务返回；④ 落库前经过 `tms_config.redact_payload()`（`secret`/`tok`/`key` 等键 → `***`；`url` 重写去掉 query 中的 `secret=`，防有人把秘钥拼进地址）；⑤ `query` 的 GET 请求 `request_body` 记 `{"params": {...}}`（脱敏后）。
**保留期**：`worker/retention.py` 增加清理：启动时与每日清理中删除 90 天前的 `task_tms_api_log`（与 `api_request_log` / `message_push_log` 同口径，静默执行）。

### 4.6 配置与运行态存储（复用 `system_config`）

| key | 内容 |
|---|---|
| `task.tms.config` | 对接配置 JSON（见 §8.1 字段表；`secret_enc` 为 `encrypt_secret()` 后的密文，**明文永不落库、永不回显**） |
| `task.tms.state` | 运行态：`last_sync_at / last_sync_status / last_sync_error / last_sync_stats / next_run_at / last_slot / known_users[] / known_categories[] / known_urgencies[] / auth_error(bool)` |

> 复用 `audit/router.py` 的 `get_config / set_config`（模块内直接 `db.get(SystemConfig, key)` 亦可）；`known_*` 名单由「测试连接 / 每次拉取成功」后刷新，用于用户映射校验与大类映射下拉，是 L8（无字典接口）的落地方式。

### 4.7 DDL 草案（Alembic 0032 要点）

```sql
ALTER TABLE task ADD COLUMN tms_task_id BIGINT NULL, ADD COLUMN tms_seq_no VARCHAR(32) NULL,
  ADD COLUMN tms_origin VARCHAR(8) NOT NULL DEFAULT '', ADD COLUMN tms_sync_state VARCHAR(16) NOT NULL DEFAULT '',
  ADD COLUMN tms_status VARCHAR(24) NULL, ADD COLUMN tms_progress_percent INT NULL,
  ADD COLUMN tms_synced_at DATETIME NULL, ADD COLUMN tms_sync_hash VARCHAR(64) NULL,
  ADD COLUMN tms_snapshot JSON NULL, ADD COLUMN tms_sync_error VARCHAR(500) NULL,
  ADD COLUMN tms_received_date DATE NULL;
CREATE UNIQUE INDEX uk_task_tms_task_id ON task (tms_task_id);
CREATE INDEX idx_task_tms_state ON task (tms_sync_state);
-- task_tms_sync_log / task_tms_user_map / task_tms_api_log 新建（字段见 4.2 / 4.3 / 4.5）
ALTER TABLE task_progress ADD COLUMN source VARCHAR(8) NOT NULL DEFAULT 'local', ADD COLUMN tms_ref VARCHAR(64) NULL,
  ADD COLUMN tms_author VARCHAR(64) NULL, ADD COLUMN tms_percent INT NULL;
CREATE INDEX idx_task_progress_tms_ref ON task_progress (task_id, tms_ref);
```

SQLite 单测由 `create_all` 生成，模型列与迁移保持一致（本项目既有约定）。

---

## 5. 字段与状态映射（`tms_mapping.py` 纯函数）

### 5.1 任务字段双向映射

| 本地字段 | TMS 字段 | 方向 | 规则 |
|---|---|---|---|
| `title` | `title` | 双向 | 推送前校验 2~120 字，超长**拒绝**并返回可用字数（不静默截断）；拉取直接写入（本地上限 255） |
| `category_id` → `categoryName` | `categoryName` | 双向 | **仅中文名称相同即同义（已确认）**：两边**只有中文名字符串一致**，无 ID/编码/层级的对应关系。默认按「本地 `task_category.name` **精确等于** TMS 大类名」自动匹配（不做去空格/全半角/简繁/别名归一——TMS 校验本身就是精确字符串，归一反而会造出"本地能匹配、推送被 400"的假阳性）；`category_map` 只作个别不一致时的覆盖项。推送：本地分类名不在 TMS 已知大类（`known_categories`）→ 阻断并报 `TMS_CATEGORY_NOT_MAPPED`（点名分类名，提示改本地分类名或配覆盖项）；拉取：按名称精确匹配本地 `task_category`（同名多条时优先同 `task_type` 且启用），未命中 → `config.default_category_id`（默认「其他工作」）+ 日志提示 |
| `priority`（P1/P2/P3）→ `config.urgency_map` | `urgencyName` | 双向 | **已确认映射**：`P1高→紧急优先`、`P2中→每日盯办`、`P3低→重要任务`（本地「低」对应 TMS 的 `重要任务`/`常规排期` 两档，入站两者均映射 `P3`，出站 `P3` 默认发 `重要任务`，配置页可改为 `常规排期`）；拉取未识别 → `P2` |
| `received_by`（负责人/接收人；空则 `owner_id`） | `ownerName` | 双向 | 推送取"负责人"的 TMS 名；拉取：`owner_id = 映射用户`，状态 ≥ 已接收则同时 `received_by = 该用户`（详见 §6） |
| `assignee_id` + 子任务实施人去重 | `assigneeNames` | 双向 | 本地多人用 `、` 拼接；TMS 要求每个名字都存在 → 先校验；拉取取**首个能映射到本地用户的名字**写 `assignee_id`，其余留在快照并在详情显示 |
| `reporter_name` / `reporter_user_id` | `reporterName` | 双向 | 推送：`reporter_name` 非空且命中 TMS 已知用户才发，否则**省略**（避免 L4 40001）；拉取：命中本地映射则回填 `reporter_user_id`，始终保留文本 `reporter_name` |
| `content_md`（问题描述正文） | `requirement` | 双向 | 推送：取 `content_md` 纯文本（去 Markdown 标记可选，截断 5000 并附「…（已截断）」）；拉取：仅当该字段为 base（未本地修改）时覆盖，且 `content_md` 为空时直接写入 |
| 来源/分类 → `config.requirement_type_map` | `requirementType` | → | 默认 `新增需求`；`source='alert'` 或分类为运维报障类可映射 `问题报障` |
| `created_at` 的本地自然日（或 `tms_received_date`） | `receivedDate` | 双向 | 推送 `receivedDate = tms_received_date or date(created_at, Asia/Shanghai)`；拉取存 `tms_received_date` |
| `due_at` 的日期 | `planEndDate` | 双向 | 推送 `YYYY-MM-DD`（`due_at` 空则不发）；拉取回填 `due_at = planEndDate 23:59:59`（本地时区） |
| `received_at` 日期（或 `receivedDate`） | `planStartDate` | 双向 | 本地无独立「计划开始」字段：推送取 `received_at` 自然日，空则同 `receivedDate`；拉取仅存快照/展示，不落本地 |
| `tms_task_id` ↔ `id`/`seqNo` | `taskId`/`seqNo` | 关联键 | `save` 返回 `data.task.taskId` 落库；后续 update/progress 都用它 |
| `tms_status` / `tms_progress_percent` | `status`/`progressPercent` | ←（展示） | 仅展示，**不回写本地状态机**；本地状态仍由本地流程决定 |
| `progresses[]` | `task_progress`（`source='tms'`） | ← | 见 §7.1；TMS 只回近 20 条 → 入库是"尽力而为"（历史更早的不补） |
| `subtasks[]` | 一期**只读** | ← | 存 `tms_snapshot.subtasks` 并在详情「三方信息」卡片列出；不建 `task_subtask`（避免与本地实施步骤冲突） |
| 附件 | 无对应 | — | 不同步 |

### 5.2 状态映射

**入站（TMS → 本地，仅用于首次导入建单；已关联任务不改本地状态）**

| TMS `status` | 本地 `status` | 附带字段 |
|---|---|---|
| `NOT_STARTED` | `pending_receive` | `received_by=NULL`、`assignee_id` 取首个可映射实施人 |
| `DOING` | `processing` | `received_by=owner_id`、`received_at=actualStartAt||createdAt`、`assignee_id=首个可映射实施人` |
| `BLOCKED` | `suspended` | `resume_status='processing'`、`suspended_at=updatedAt`、`tms_sync_error` 附加原始受阻说明（详情可见）；`tms_status` 保留 `BLOCKED` 徽标 |
| `PENDING_CONFIRM` | `resolved` | `received_by=owner_id`、`submitted_at=updatedAt` |
| `DONE` | `closed` | `stop_reason='confirm'`、`confirmed_at=actualEndAt`、`closed_at=actualEndAt` |
| `CANCELED` | `closed` | `stop_reason='cancel'`、`closed_at=actualEndAt||updatedAt` |

> 导入建单走 `task/tms_sync.py::create_local_from_tms()` 专用入口（直接设置状态与时间戳），**不伪造 `flow` 动作记录**；在 `task_progress` 写一条 `action='tms_import'` 的说明行（「由三方系统 TMS 导入（TMS 编号 #177，状态 开展中）」），串起本地时间线；`source='tms'`、`tms_origin='pull'`。

**出站（本地动作 → TMS，一律走 `progress`）**

| 本地 `status` | TMS 可表达 | 说明 |
|---|---|---|
| `pending_receive`/`received`/`assigned` | `NOT_STARTED`（仅创建时） | 不主动发状态汇报 |
| `processing` | `DOING` | 开始处理 / 恢复 / 打回后回到 DOING |
| `suspended` | `BLOCKED` + `blockReason` | 挂起 |
| `resolved` | `PENDING_CONFIRM` | 提交完成 |
| `closed` | **无法表达**（L2） | 确认完成/停止/撤销/取消：只发 `content` 说明，不改 TMS 状态；TMS 侧由人工确认完成/取消 |

### 5.3 进度百分比

- **出站**：`percentAfter = clamp(round(本地 progress_info.percent), 0, 98)`；`resolved`（本地 90）→ `90`，`closed`（本地 100）→ `98`（100 由 TMS 内确认写入，L2）；`processing` 0~89 原样；`pending_receive` 0 可不传（仅在状态推进/补记时传当前值）。
- **入站**：`task.tms_progress_percent = item.progressPercent` 仅存展示；本地 `progress_info.percent` 仍由 `compute_progress()` 按本地状态/子任务计算，**不被覆盖**（否则看板/周报口径被外部污染）。
- 详情「三方信息」卡片同时显示「本地进度 X% · 三方进度 Y%」，不一致不报错（正常现象：两边各自推进）。

### 5.4 本地动作 → TMS 进度汇报（需求 ④，`tms_hooks.py` + `tms_mapping.progress_payload()`）

| 本地动作（`task_progress.action`） | 是否入 outbox | `content` | `percentAfter` | `statusAfter` | `blockReason` / 备注 |
|---|---|---|---|---|---|
| `process` 添加处理记录 / 补记 | ✅ | 处理说明（>2000 截断并注明） | 当前本地进度 clamp 0~98 | 不传 | 纯补记，不改 TMS 状态 |
| `start` 开始处理 | ✅ | 说明（或「开始处理任务」） | 当前进度 | `DOING` | TMS 未启动任务会自动记实际开始时间 |
| `submit` 提交完成 | ✅ | 完成说明（必填） | 当前进度（90） | `PENDING_CONFIRM` | 完成说明超 2000 截断 |
| `confirm` 确认完成 | ✅ | 「本地已确认完成：{comment}（三方系统内请确认完成）」 | `98` | **不传**（L2） | 页面提示 TMS 内仍需人工确认 |
| `reject` 打回 | ✅ | `打回原因：{reason}` | 当前进度（打回后回落后的值） | `DOING` | — |
| `suspend` 挂起 | ✅ | 挂起原因 | 当前进度 | `BLOCKED` | `blockReason`：原因不足 5 字自动补成 `挂起：{原因}` 保证 ≥5 字 |
| `resume` 恢复 | ✅ | 恢复说明（或「恢复处理」） | 当前进度 | `DOING` | — |
| `reopen` 重开 | ✅ | 重开原因 | 当前进度 | `DOING` | — |
| `stop` 停止 / `cancel` 撤销 | ✅ | 「本地已{停止/撤销}：{原因}」 | 不传 | 不传 | TMS 无终态接口（L1/L2）；若 TMS 已完结返回 40002 → `skipped` |
| `receive` 接收 / `assign` 派发 | ❌ 不进进度；`assign` 变更处理人 → 入一条**任务更新** outbox（`task_update`，改 `assigneeNames`） | — | — | — | 若任务未关联 TMS 则跳过 |
| 子任务增删改 | ❌ 一期不同步 | — | — | — | — |

**`reporterName` 统一规则**：取**操作人**在映射表里的 TMS 名；没有映射则**省略该字段**（TMS 记为「第三方对接」，不报 40001）；有映射但该名字未在已知名单中 → 仍可发送（由 TMS 判定），失败信息进日志。

**去重**：`content` 若与同日同任务已发内容完全一致（例如用户连点两次补记相同文本），先本地查 `task_tms_sync_log(action='progress')` 最近成功记录，命中则直接 `duplicate` 不再请求（也是 L5 的本地前置幂等）。

### 5.5 已确认的类别与紧急程度映射（2026-12-31）

**大类**：两边**只有中文名称字符串相同**（无 ID/编码/层级对应）。默认按「本地 `task_category.name` 精确等于 TMS 大类名」自动匹配，无需人工维护映射表；比较为**精确字符串相等**（区分大小写/空格/全半角，不做归一变体匹配），因为 TMS `save` 同样按精确名称校验。配置页「字段映射 → 大类」默认显示「自动（按中文名称精确匹配）」并列出匹配结果：本地分类在 `known_categories` 中找不到同名 → 标红提示「三方无此大类，请改本地分类名或配置覆盖」；仅出现同名歧义/改名时用 `category_map` 覆盖项。

**紧急程度 → 本地 `priority`（入站）**：

| TMS `urgencyName` | 本地 `priority` | 说明 |
|---|---|---|
| `紧急优先` | `P1`（界面「高」） | 本地 P1 出站发 `紧急优先` |
| `每日盯办` | `P2`（界面「中」） | 本地 P2 出站发 `每日盯办` |
| `重要任务` | `P3`（界面「低」） | 本地 P3 出站**默认**发这个 |
| `常规排期` | `P3`（界面「低」） | 本地「低」的另一档；出站可在配置页切为 `常规排期` |
| 其它 / 空 | `P2` | 兜底并在同步日志提示「未识别的紧急程度」 |

**本地 `priority` → `urgencyName`（出站）**：`P1→紧急优先`、`P2→每日盯办`、`P3→重要任务`（可配 `常规排期`）；未配置映射时用这组默认值。

---

## 6. 用户名称权限适配（需求 ③）

### 6.1 口径

TMS 侧**没有账号/角色接口**，它的"权限"体现在三处「按显示名办事」：
1. `query` 的 `reporter/owner/assignee` 过滤按显示名；
2. `save` 的 `ownerName`（责任人）、`assigneeNames`（实施人）、`reporterName`（提出人）按显示名落人；
3. `progress` 的 `reporterName` 按显示名记汇报人。
本系统的人以 `sys_user.id` 为准（负责人 `received_by`、处理人 `assignee_id`、提出人 `reporter_user_id`、协作者 `task_member`）。
因此做一张 **`task_tms_user_map(local_user_id ↔ tms_name)`**，两边在"人"上对齐：

```
本地用户 张三（id=12, 显示名 张三） ── task_tms_user_map(tms_name='张三（运维）') ── TMS 用户『张三（运维）』
```

### 6.2 解析顺序（`tms_usermap.py`）

**本地 → TMS 名 `resolve_tms_name(user_id)`**：
1. `task_tms_user_map` 命中 → 用 `tms_name`；
2. 未配置 → 退回 `sys_user.display_name`（"零配置默认"：多数人两边同名）；
3. 用户不存在/已禁用 → 返回 None（调用方按缺失处理）。

**TMS 名 → 本地用户 `resolve_local_user(tms_name)`**：
1. `task_tms_user_map.tms_name` 精确匹配（全表唯一）；
2. 否则 `sys_user.display_name` 精确匹配且**唯一命中**（同名两人则视为歧义 → 不猜，按未匹配处理）；
3. 否则 None。

### 6.3 出站前校验（避免 TMS 40001「责任人/实施人不存在」）

- 使用运行态缓存的 `state.known_users[]`（来源：测试连接 / 每次 `query` 返回里的 `ownerName/assigneeNames/reporterName` 全集并集）。
- `config.strict_user_check=true`（默认）：`ownerName`/`assigneeNames` 任一不在已知名单 → **不发送**，直接失败并给中文原因：「用户『张三』在三方系统不存在，请到 系统设置 → 工作任务 → 用户名称映射 修正（或先点测试连接刷新三方用户名单）」。
- `strict_user_check=false`：照发，由 TMS 报错（错误信息原样翻译回显）。
- `assigneeNames` 中部分名字查不到：`strict=false` 时可选过滤掉未知名字后发送仍未知的报错；默认 strict 直接阻断。

### 6.4 入站归属

| TMS 字段 | 本地落点 | 未匹配时 |
|---|---|---|
| `ownerName` | `task.owner_id`（必填）＋ 状态≥已接收时 `received_by` | 落 `config.fallback_owner_user_id`（默认对接配置人/管理员；启动校验该用户存在且启用） |
| `assigneeNames` | 首个可映射者 → `assignee_id`；全部名字文本存 `tms_snapshot` | `assignee_id` 留空（待本地派发）；详情显示"三方实施人：王五、赵六（未映射）" |
| `reporterName` | 命中映射 → `reporter_user_id`；文本写入 `reporter_name`（空则「三方系统」） | 仅保留文本 |
| `progresses[].authorName` | 命中映射 → 该 `task_progress.actor_id` | 回退 `task.owner_id`，原文写入 `tms_author` |

> **不自动创建本地账号**：TMS 里出现本系统没有的人，一律走兜底负责人 + 原文展示，由管理员决定是否建号并在设置页补映射。

### 6.5 可见性与数据范围（不新增权限模型）

- 拉取是**共享池**：一次拉回窗口内全部任务（TMS 秘钥即全量授权），但入库后仍走本系统既有 `scope_clause / can_view / task_member`：
  负责人/处理人/协作者映射正确 → 对应的人自然在「与我有关」里看到；无主/兜底负责人的任务出现在管理员的「全部任务」。
- 「同步按钮拉什么」**不按当前用户过滤**（否则同一份数据在不同人点同步时结果不同，不可预期）；如需"只拉我相关的"，由 `config.pull_only_mapped=true`（只导入 `ownerName` 能映射到本地用户的任务，其余跳过并计数）覆盖，默认 `false`。

### 6.6 维护界面

系统设置 → 工作任务 → **用户名称映射**：
- 表格列：本地显示名 / 账号 / 状态（启用/禁用）/ 三方显示名（输入框，默认填本地显示名）/ 校验（`✓ 已确认` / `· 未验证` / `✗ 三方名单未发现`）；
- 操作：「按本地显示名一键填充」「批量校验（用最近一次已知用户名单）」「保存」；
- 保存校验：`tms_name` 非空、≤64 字、全表唯一（重复 → 409 `TMS_USER_MAP_DUPLICATE`）；`user_id` 必须存在；
- 只维护"启用的本地用户"；禁用用户的映射保留但解析时跳过。

---

## 7. 同步引擎（`tms_sync.py`）

### 7.1 拉取（`pull`，手动按钮 / 自动同步 / 设置页立即同步共用）

入参：`window_start/end`（`YYYY-MM-DD`，按 **receivedDate**）、`operator`（当前用户或 None）、`trigger`。

```
for date-window:
  1) TmsClient.query(taskStartFrom=start, taskStartTo=end)
     - 仅传白名单字段；HTTP 层 30s？→ 客户端超时 config.timeout_seconds（默认 10s，上限 60s）
     - code!=0 → 记 failed 日志 + 更新 state.last_sync_status，不抛给页面
  2) 记录 known_users / known_categories / known_urgencies 并集 → state
  3) 逐条 item：
     a. 按 tms_task_id 查本地：
        - 无 → [新增导入]（inbound_enabled=false 时只统计 skipped）
        - 有 → [已关联，走三向合并]
     b. 进度入库：progresses[] 按 tms_ref 去重插入 task_progress(source='tms')
     c. 子任务摘要写 snapshot.subtasks（只读）
  4) 汇总 {total, created, updated, unchanged, conflicts, progress_imported, skipped, errors} → 日志 + state
```

**新增导入 `create_local_from_tms`**：
- 选分类：**优先按 `categoryName` 与本地 `task_category.name` 精确同名匹配**（仅中文名称字符串相同；同名多条时优先同 `task_type` 且启用；`category_map` 覆盖项优先于同名匹配）；仍未命中 → `config.default_category_id`（默认 ops 的「其他工作」）并在同步日志记「大类『XXX』本地无同名分类，已落兜底」；
- 负责人/处理人/提出人：§6.4；
- `title`、`content_md`（= `requirement` 或「由三方系统导入」占位）、`priority`、`reporter_name`、`due_at`、`received_date` → 按 §5.1/§5.2；
- `task_no` 复用 `core/ids.py` 生成；`task_type` 取分类一级；`source = "tms"`（`task.source` 新增取值，只作来源标记，不参与流程判断）；
- `tms_*` 列：`tms_task_id/seq_no/status/progress_percent/origin='pull'/state='linked'/synced_at=now`、`tms_sync_hash/tms_snapshot = 入库后的映射字段快照`；
- 写一条 `task_progress(action='tms_import', source='tms')`；写审计 `target_type="task", action="tms.import"`。

**已关联任务的三向合并**（字段级，base = `task.tms_snapshot`）：

| 本地值 vs base | 三方值 vs base | 结果 |
|---|---|---|
| 未变 | 未变 | 无操作 |
| 未变 | 已变 | 取三方值写回本地（仅 §5.1 标"双向"的字段） |
| 已变 | 未变 | 标记本地待推（`local_dirty=true` 由 hash 对比得出；自动回推开启时入 outbox `task_update`，否则等手动同步） |
| 已变 | 已变且相等 | 视为一致，更新 base |
| 已变 | 已变且不等 | **冲突**：按 `config.conflict_policy` 处理（见下），写 `conflict` 日志 + `tms_sync_error` 说明字段级差异 |

`conflict_policy`：
- `local_first`（默认）：本地值胜出 → 入 outbox `task_update` 推本地值到 TMS；
- `remote_first`：三方值胜出 → 写回本地（对不可覆盖字段如 `content_md` 也覆盖，并在进度时间线记一条"三方覆盖"说明）；
- `skip`：不动任何一边，`tms_sync_state='conflict'`，详情页显示「存在冲突：标题（本地：A / 三方：B）」，提供「按本地覆盖 / 按三方覆盖」两个按钮（对应 `POST /tasks/{id}/tms/sync {resolve:'local'|'remote'}`）。

> 冲突的"字段级"依赖 `tms_snapshot`；实现时 snapshot 只存 §5.1 中参与映射的键（约 10 个）+ `subtasks`，体积可控。

### 7.2 推送任务（`push_task`，新建勾选 / 详情按钮 / 自动回推 / 冲突解决共用）

前置：配置 `enabled && base_url && secret_enc`；任务有 `tms_task_id` → 走 update，否则 create。

1. **构建 payload**（§5.1）：`title/categoryName/urgencyName/ownerName/reporterName?/assigneeNames?/receivedDate/planStartDate?/planEndDate?/requirement?/requirementType`；发送前校验：标题 2~120、必填非空、名称映射命中、`strict_user_check`。
2. **并发保护**：`UPDATE task SET tms_sync_state='syncing' WHERE id=? AND tms_sync_state<>'syncing'`（影响行数 0 → 409「该任务正在同步中」），结束后恢复 `linked/failed`。
3. **create**：
   - 先防重：若该任务从前一次 create 超时的 outbox 重试而来（`tms_sync_log.attempts>0` 且 `tms_task_id IS NULL`）→ 先 `query(keyword=title, owner=ownerName, taskStartFrom=receivedDate, taskStartTo=today)`，若存在 `title` 完全相同且 `ownerName` 相同且 `receivedDate` 相同的项 → 直接**接管**其 `id` 为 `tms_task_id`（不再新建）；
   - `POST /openapi/save`；HTTP 201 且 `code==0` → `tms_task_id = data.task.taskId`、`seqNo`、`tms_origin='push'`、`tms_state='linked'`、`tms_snapshot=payload`、`tms_sync_hash=hash(payload)`、`tms_synced_at=now`；日志 `success`。
4. **update**：`POST /openapi/save` 带 `taskId` + 全部映射字段（部分更新语义，无副作用；**绝不带 `status/progressPercent`**）；200 → 更新 snapshot/hash/synced_at；404/40401 → `tms_sync_state='missing'`、`tms_sync_error='三方任务不存在（可能已被删除）'`，允许用户在详情选择「解除关联后重新创建」。
5. **失败**：保留 `tms_sync_error`（翻译后的中文），日志记 `http_status/biz_code/trace_id`；名称类错误（40001 含"不存在"）不自动重试（重试也不会变），配置/秘钥类错误（40301）同时置 `state.auth_error=true` 并在设置页顶部黄条提示。

### 7.3 进度外发（outbox 状态机）

```
[本地 flow 动作]
   └─(同一 DB 事务)─▶ 若配置 enabled && progress_push_enabled && 任务已关联(tms_task_id 非空) && 动作在 §5.4 名单：
         INSERT task_tms_sync_log(direction='out', action='progress', status='pending', local_action=..., request_payload=payload)
         （payload 在事件当时构建/或仅存构建参数：content、percent、statusAfter、blockReason、operator_id）
   提交事务
   └─▶ 立即投递（BackgroundTasks 线程，3s 短超时，不阻塞响应）
         ├─ 成功 201 → status='success'，回写 task.tms_progress_percent/status/synced_at（仅当响应里的 task 字段）
         ├─ 409/40902 → status='duplicate'（视同成功，不重试）
         ├─ 400/40002、404/40401 → status='skipped'（不重试；error_msg 记原因）
         ├─ 401/403/40301 → status='failed'，不重试，置 state.auth_error
         └─ 超时/网络 → status='failed'，next_retry_at = now + 30s，attempts=1
[worker tms_sync 每 60s]
   └─ 扫 status IN ('pending','failed') AND attempts<5 AND (next_retry_at IS NULL OR <= now)
        → 重投；退避：30s → 2m → 10m → 30m → 1h（第 5 次失败后置 'dead'? 用 failed + next_retry_at=NULL 表示耗尽）
```

- **未关联任务**的本地动作直接跳过（不建 outbox），避免表膨胀；
- **任务已关联但 TMS 侧已 DONE/CANCELED**：TMS 返回 40002 → `skipped`，详情「三方信息」提示「三方任务已完结，后续进展不再上报」；
- `confirm`（确认完成）推送失败不影响本地闭环；详情仍显示本地已确认。
- outbox 构建 payload 时依赖"当时"的本地进度：把 `percent_after` 计算好存进 `request_payload`（而不是重试时重新算，防止本地状态已变导致语义漂移）。

### 7.4 自动同步调度（`worker/tms_sync.py`）

- 线程每 **60s** tick（与 `task_urge` 同构），启动注册到 `run_threads`，心跳 `heartbeat(db, "tms_sync", ...)`；
- 每个 tick 两件事：**A. 投递/重试 outbox**（总是执行，与自动同步开关无关）；**B. 到点执行拉取（+ 可选回推）**：
  - 读 `task.tms.config`：`auto_sync_enabled` 关闭 → 跳过 B；
  - 调度判定（`tms_config.due(now, state)`，纯函数可单测）：
    - `sync_mode='interval'`：`now >= last_run_at + sync_interval_minutes`（范围 5~1440 分钟）；
    - `sync_mode='daily'`：`sync_times`（如 `"08:00,20:00"`，最多 6 个）中某个时刻 `<= 本地当前时间` 且该 `(date, HH:MM)` 未执行过（`state.last_slot`）；宕机错过的只补**最近一个**时点，不补历史多个；
  - 窗口：`end = 今天（Asia/Shanghai）`，`start = max(end - (sync_lookback_days-1), first_sync_from)`，`sync_lookback_days` 默认 30（每次重叠拉取，天然补漏；TMS 无更新游标）；`first_sync_from` 默认"配置保存当天 - 30 天"，可改为更早（如 `2026-12-01`）做首次历史导入；
  - 多实例互斥：`try_lock(db, "dsj:tms_sync", 5)`（同 `scheduler`）；拿不到锁直接退出；
  - 拉取成功后：`auto_push_enabled` 为真时，对"已关联且本地待推（local hash != tms_sync_hash）"的任务逐个 `push_task(update)`，再对 `conflict_policy=local_first` 的冲突入队；每个任务独立事务/独立日志，单条失败不影响其它；
  - 结果写 `state.last_sync_at / last_sync_status / last_sync_stats / next_run_at`；失败时保持上次成功时间并写 `last_sync_error`。

### 7.5 与现有模块的衔接点（改动面清单）

| 位置 | 改动 |
|---|---|
| `task/flow.py` | `flow_add_progress / flow_start / flow_submit / flow_confirm / flow_reject / flow_suspend / flow_resume / flow_reopen / flow_stop / flow_cancel / flow_assign` 在写 `task_progress` 之后、返回前调用 `tms_hooks.enqueue_for_action(db, row, action, user, ...)`（**只写本地 outbox 行，不做网络请求**） |
| `task/service.py::create_task` | 参数增加 `sync_to_tms: bool = False`；建单成功后（同事务）若为真则写一条 `task_create` 的 outbox（action create，payload 为映射后的 save 请求体）——**推送在提交后执行**，响应里带 `tms: {requested, log_id}`（建单接口仍 201，不因 TMS 失败而报错） |
| `task/router.py::create_task` | `TaskCreateIn` 增加 `sync_to_tms: bool = False`（该 schema 目前未开 `extra="forbid"`——新增字段即可；若按 F 约定收紧需同步前端与 `test_edit_contract`）；响应附带 `tms` 块（`sync_to_tms` 时） |
| `task/service.py::serialize_detail` | 增加 `"tms": _tms_brief(db, row, user)`（见 §8.2）：`linked/tms_task_id/tms_status/tms_progress_percent/synced_at/state/error/pending_local_change/can_push/can_push_reason/conflict_fields` |
| `task/service.py::serialize_brief` | 列表按需带 `tms_task_id` / `tms_sync_state`（供列表徽标；批量取，不追加查询） |
| `task/models.py` | `Task`/`TaskProgress` 新列；常量 `ACT_TMS_PROGRESS`、`TMS_ORIGINS`、`SYNC_*` 状态常量；`source` 允许值补 `tms` |
| `core/captcha` 无关；`audit` 写日志复用 `audit.service.record()` | 配置变更 / 测试连接 / 手动同步 / 手动推送写审计 |
| `permission_def.py` | 新增 `TabHiddenPageDef("sys.tms", ...)` + 2 个 action（§9） |
| `worker/__main__.py` | 注册 `tms_sync` 线程 |
| `worker/retention.py` | 增加清理：删除 90 天前的 `task_tms_api_log`（与 `api_request_log`/`message_push_log` 同口径） |
| `task/tms_client.py` | `request()` 每次尝试写 `task_tms_api_log`（独立 session、脱敏、try/except 吞错） |
| `task/tms_router.py` | 增加 `/system/tms-api-logs`、`/system/tms-api-logs/meta`、`/system/tms-api-logs/{log_id}`（meta 在 `{log_id}` 之前） |
| 前端 | `SystemSettingsView.vue` 加 Tab；新 `views/system/TmsView.vue`；`TaskListView.vue` 同步按钮；`CreateTaskDialog.vue` 勾选；`TaskOpsDetail.vue` 三方信息卡 + 按钮；`TaskProgressList.vue` 三方记录徽标；`LogsView.vue` 加「三方接口日志」Tab + 新 `components/system/TmsApiLogPanel.vue`；`api/tms.ts`、`api/task.ts` 类型 |
| 文档 | 实施时按 AGENTS.md 更新：§1 模块表 `task` 行、§3.1、§5 关键规则新增条目、迁移编号、`docs/README.md` 索引、`docs/34` 状态改「已实施」 |

---

## 8. 接口设计

> 全部走既有前缀 `/api/v1`。**配置类接口仅管理员权限码可访问**；任务类接口在 `task` 权限体系内。

### 8.1 系统设置「工作任务」配置接口（`tms_router.py` 的 `/system/tms-config*` 组）

配置字段（`GET /system/tms-config` 返回，`PUT` 接收；`PUT` 的 schema **`extra="forbid"`**）：

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `enabled` | bool | **false** | **「开启三方」总开关**（设置页第一个开关）：关闭时——① 业务页面**所有三方同步入口一律不渲染/屏蔽**（列表「同步三方任务」、详情「同步到三方系统 / 刷新三方状态」、新建任务「同步到三方」勾选）；② 后端所有同步/推送/拉取接口直接返回 422 `TMS_DISABLED`（即使绕过前端直接调也拒绝）；③ worker 不拉取、不投递 outbox（pending 保留，重新开启后继续）；④ 已有关联数据与 TMS 徽标保留只读展示。**配置编辑与测试连接不受开关限制**（便于先配好、测通再开启）；设置页「立即同步」在关闭时禁用 |
| `base_url` | str | `""` | 例如 `http://10.0.0.8:3000/api/v1/integration`；校验 http/https、无 userinfo/query/hash；兼容只填到 `/api/v1` 或根地址（保存时规范化：去尾 `/`，若不含 `/openapi` 则按"完整前缀"拼接，见下） |
| `secret` | str | — | **只写字段**：PUT 传明文则加密存 `secret_enc`；传 `""` 或含 `••` 的掩码 = 不改；GET 只返回 `secret_masked` + `secret_configured` |
| `timeout_seconds` | int | 10 | 5~60 |
| `auto_sync_enabled` | bool | false | 自动同步开关 |
| `sync_mode` | str | `"interval"` | `interval` / `daily` |
| `sync_interval_minutes` | int | 30 | 5~1440（`interval` 模式生效） |
| `sync_times` | str | `"08:00"` | 逗号分隔 `HH:MM`，≤6 个（`daily` 模式生效），按 Asia/Shanghai |
| `sync_lookback_days` | int | 30 | 1~365，每次拉取的 receivedDate 窗口 |
| `first_sync_from` | date | null | 首次历史导入起始日（空=今天-回溯天数） |
| `inbound_enabled` | bool | true | 拉取的新任务是否入库（关闭时只做已关联任务合并 + 进度入库） |
| `pull_only_mapped` | bool | false | 仅导入 `ownerName` 能映射到本地用户的任务 |
| `auto_push_enabled` | bool | true | 自动同步时是否回推本地修改 / 本地优先冲突 |
| `conflict_policy` | str | `"local_first"` | `local_first` / `remote_first` / `skip` |
| `progress_push_enabled` | bool | true | 本地动作是否自动汇报进度 |
| `strict_user_check` | bool | true | 发送前用已知名单校验人名 |
| `fallback_owner_user_id` | int | null | 拉取任务负责人无法映射时的兜底用户（保存时校验存在且启用） |
| `default_category_id` | int | null | 拉取任务分类无法映射时的兜底本地分类（默认取 ops「其他工作」） |
| `category_map` | list[{tms_name, category_id}] | `[]` | **可选**覆盖项：默认空 = 按「本地分类名 == TMS 大类名」同名自动匹配；仅同名歧义/改名时配置；`category_id` 必须存在且启用 |
| `urgency_map` | dict | `{"P1":"紧急优先","P2":"每日盯办","P3":"重要任务"}` | **已确认**：本地高/中/低 ↔ TMS 紧急优先/每日盯办/重要任务（P3 可选 `常规排期`）；入站 `重要任务`、`常规排期` 均落 `P3`；页面可改 |
| `requirement_type_map` | dict | `{"default":"新增需求","alert":"问题报障"}` | 本地来源 → `requirementType` |

接口：

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/system/tms-config` | `require_action("tms.config")` | 返回配置（secret 掩码）+ `state`（`configured/enabled/last_sync_at/last_sync_status/last_sync_stats/last_sync_error/next_run_at/auth_error/known_categories/known_urgencies/known_users_count/pending_outbox/conflict_count`） |
| PUT | `/system/tms-config` | `tms.config` | 保存（校验 + 写审计 `target_type="tms_config", action="save"`）；保存后失效进程内配置缓存；`secret` 掩码不覆盖（对齐通知配置踩坑） |
| POST | `/system/tms-config/test` | `tms.config` | 测试连接：用**当前已保存配置**或传入草稿（`base_url`+`secret`）调 `query(今天-7天~今天)`（超时 10s）；返回 `{ok, total, duration_ms, sample_categories[], sample_urgencies[], sample_users[], error, trace_id}`，成功时刷新 `state.known_*`；写日志 `action='config_test'` |
| POST | `/system/tms-config/sync-now` | `tms.config` | 立即执行一次拉取（可选 `{push: bool}` 是否同时回推）；同步返回统计（同 §7.1 汇总）；超时上限由 `timeout_seconds` 决定 |
| GET | `/system/tms-config/user-maps?keyword=` | `tms.config` | 本地用户 + 映射 + 校验状态（分页） |
| PUT | `/system/tms-config/user-maps` | `tms.config` | 批量保存 `[{user_id, tms_name}]`（全量或增量；唯一性校验；写审计） |
| POST | `/system/tms-config/user-maps/verify` | `tms.config` | 用 `state.known_users` 批量刷新 `verified/verified_at`；返回未命中名单 |
| GET | `/system/tms-config/logs?direction=&action=&status=&task_id=&keyword=&from=&to=&page=&page_size=` | `tms.config` | 同步日志分页（`keyword` 匹配 `error_msg/title/...`） |

`base_url` 规范化：接受 `http://host:3000`、`http://host:3000/api/v1`、`http://host:3000/api/v1/integration`、`.../api/v1/openapi` 四种写法，统一成 `{origin}/api/v1/integration` 存库（文档明确两条前缀等价）；无协议的裸 `host:port` 不自动补（避免误连），保存时报格式错误。

### 8.2 任务侧接口

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/tasks/tms/meta` | `require_page("task.list")` | 轻量状态 `{configured, enabled, can_sync, can_push, category_map_ready}`（**`enabled` 即「开启三方」总开关**；列表/新建弹窗用它决定按钮与勾选框**是否渲染**——`enabled=false` 时三者一律 `false`/不渲染；**不泄露任何配置值**）。返回体带 `no-store`，页面每次进入路由/打开弹窗都重新取一次，避免开关切换后残留旧状态 |
| POST | `/tasks/tms/sync` | `require_action("task.tms_sync")` | 列表「同步三方任务」：body `{mode?: "pull"\|"both", start?: "YYYY-MM-DD", end?: "YYYY-MM-DD", push?: bool}`；默认用配置窗口；同步执行并返回 `{pulled:{created,updated,unchanged}, progress_imported, conflicts, pushed:{success,failed}, skipped, errors, duration_ms, log_id}`；**「开启三方」关闭 → 422 `TMS_DISABLED`** |
| POST | `/tasks/{task_id}/tms/sync` | `require_action("task.tms_sync")` + `get_task_or_404` | 详情「同步到三方系统」：body `{resolve?: "local"\|"remote"}`（仅冲突任务需要）；未关联 → create（并置 `tms_origin='push'`）；已关联 → update；返回 `{ok, action:"create"\|"update"\|"resolve", tms_task_id, tms_seq_no, tms_status, log_id, error}`；任务存在性/可见性沿用 `get_task_or_404`（不能对看不到的任务同步） |
| GET | `/tasks/{task_id}`→`tms` 块 | 同详情 | `{enabled, linked, tms_task_id, tms_seq_no, tms_status, tms_status_label, tms_progress_percent, origin, synced_at, state, error, pending_local_change, conflict_fields:[{field, local, remote}], can_push, can_push_reason, can_resolve}`（**判定全在后端**，前端只显隐；`enabled=false` 时 `can_push=false`、`can_push_reason="三方对接未开启"`，详情卡片的同步按钮不渲染、只保留只读的"未开启"状态说明或整卡隐藏） |
| POST | `/tasks` | `task.list.create`（+ `sync_to_tms` 为真时要求 `task.tms_sync`） | 入参新增 `sync_to_tms: bool = false`；响应新增 `tms: {requested, log_id, reason?}`。总开关关闭时仍正常建单，但**不入队同步**（`requested=false, reason="disabled"`，不因 TMS 阻断建单）；打开时异步投递，TMS 失败同样不影响建单结果 |
| POST | `/tasks/{id}/progress\|start\|submit\|confirm\|reject\|suspend\|resume\|reopen\|stop\|cancel\|assign` | 不变 | 响应新增可选 `tms: {queued: bool, log_id: int\|null}`（未开启/未关联时为 `{queued:false}`），前端据此给轻提示 |

**路由顺序**：`tms_router` 中 `/tasks/tms/meta`、`/tasks/tms/sync` 定义在独立 router，`registry.py` 中 `tms_router.router` **先于** `task.router`；`/tasks/{task_id}/tms/sync` 与 `task.router` 的 `/tasks/{task_id}/*` 同前缀但路径段更多，不会冲突（也可仍放 `tms_router`，注意同文件内静态先于动态）。

**错误码（`AppError`：`code` / `message` / `detail`）**

| HTTP | code | 场景 |
|---|---|---|
| 422 | `TMS_NOT_CONFIGURED` | 未配置地址/秘钥 |
| 422 | `TMS_DISABLED` | 对接总开关关闭 |
| 422 | `TMS_CATEGORY_NOT_MAPPED` / `TMS_URGENCY_NOT_MAPPED` | 分类/优先级未映射到 TMS 名称 |
| 422 | `TMS_USER_NOT_MAPPED` / `TMS_USER_NOT_FOUND` | 责任人/实施人无映射或不在三方名单（`detail: {field, name}`） |
| 422 | `TMS_TITLE_INVALID` | 标题不在 2~120 字 |
| 409 | `TMS_SYNC_CONFLICT` | 存在未解决冲突（`skip` 策略下） |
| 409 | `TMS_SYNC_BUSY` | 该任务正在同步中 |
| 409 | `TMS_USER_MAP_DUPLICATE` | 同一 TMS 名映射到两个本地用户 |
| 502 | `TMS_UPSTREAM_ERROR` | 上游返回错误（`detail: {http_status, biz_code, msg, trace_id}`，同时写日志） |
| 504 | `TMS_UPSTREAM_TIMEOUT` | 超时 |

`tms_sync.py` 内部对 TMS 错误做统一翻译：`40301`→「三方系统秘钥错误或未配置」；`40001`+「不存在」→ 点名哪类名称不存在；`40002`→ 原文 + 建议；`40401`→「三方任务不存在（可能已被删除）」；`40902`→ 幂等命中。

### 8.3 系统日志 · 三方接口日志接口（供排查）

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/system/tms-api-logs` | `require_action("sys.log.read", "tms.config")`（满足其一） | 分页查询：`keyword`（模糊匹配 `url/trace_id/error_msg/request_body/response_body`）、`endpoint`（`query/save/progress`）、`http_status`（如 400/403/409/500）、`biz_code`（40001/40002/40301/40401/40902…）、`error_kind`、`result=ok\|fail`、`task_id`、`sync_log_id`、`from`/`to`（YYYY-MM-DD 或 ISO）、`page`、`page_size`（≤100，默认 50）、`sort`（默认 `-created_at`）。返回 `{total, items:[{id, time, endpoint, method, httpStatus, bizCode, ok, errorKind, durationMs, taskId, taskNo?, traceId, errorMsg, trigger}]}` |
| GET | `/system/tms-api-logs/{log_id}` | 同上 | 单条详情（含完整 `url / request_body / response_body`，均已截断/脱敏） |
| GET | `/system/tms-api-logs/meta` | 同上 | 筛选项与统计：`endpoints[]`、`httpStatuses[]`、`bizCodes[]`（近 30 天出现过的）+ `recent24h {total, failed}`，供筛选下拉与顶部概览 |

- **路由顺序**：`/system/tms-api-logs/meta` 必须定义在 `/system/tms-api-logs/{log_id}` 之前（静态先于动态，防 `meta` 被按 int 解析 → 422），沿用本项目硬约束；`tests/test_tms_route_order.py` 守。
- 详情/列表只读，不写审计；查询权限与「系统日志 → 三方接口日志」Tab 的可见条件一致（见 §9、§10.6）。
- 该接口**不要求「开启三方」总开关**：关闭后仍可查历史日志（排查关闭导致的问题时正需要）。
- 返回时间统一转 Asia/Shanghai 的 `YYYY-MM-DD HH:mm:ss`（与系统日志其它 Tab 一致）。

---

## 9. 权限设计（F3 / F6 强制）

**页面**：不新增菜单/路由页。系统设置「工作任务」为 Tab：
- `permission_def.py` 的 `PageDef`/`TabHiddenPageDef` 新增：
  `TabHiddenPageDef("sys.tms", "工作任务", "system", "/system/settings?tab=tms", "sys-tms", "系统设置", "Connection", tab_of="sys.settings")`
- `_SYS_PAGE_KEYS` 加 `"sys.tms"`（默认不给内置角色）；
- `SystemSettingsView.vue` 的 `TABS` 加 `{ name: 'tms', label: '工作任务', icon: Connection, codes: ['tms:config'], comp: defineAsyncComponent(() => import('@/views/system/TmsView.vue')) }`；`tabFromRoute()` 的合法值数组加 `'tms'`。

**操作码**（`ACTIONS` + `ROLE_DEFAULT_CODES` + `SYS_ONLY_CODES`）：

| action key | 权限码（前端 `v-has-perm` 写这个） | 宿主页 | 默认授权 | 说明 |
|---|---|---|---|---|
| `sys.tms.config` | `tms:config` | `sys.tms` | **仅 admin**（进 `SYS_ONLY_CODES`） | 配置增改、测试连接、立即同步、用户映射维护、日志查看 |
| `task.list.tms_sync` | `task:tms_sync` | `task.list` | **admin + leader + operator（已确认默认授予）** | 任务列表「同步三方任务」、任务详情「同步到三方系统」、新建任务「同步到三方」勾选 |

- 前端所有按钮/勾选一律 `v-has-perm="'task:tms_sync'"` / `auth.has('tms:config')`（权限码，不写 action key，`TestFrontendButtonPermCodes` 守）；
- 双闸门不变：有 `task:tms_sync` 只代表"能做同步动作"，能否对某张单操作仍由 `get_task_or_404` 的业务可见性判定；
- `tests/test_access_catalog.py` 会自动校验新 action 的 `group/page/ROLE_DEFAULT` 完整性，需同步在 `_SYS_PAGE_KEYS`/`SYS_ONLY_CODES` 落位；
- **系统日志 → 三方接口日志 Tab 不新增权限码**：复用 `log:view`（`sys.log.read`，默认仅 admin，与运行日志同码）**或** `tms:config` 均可看；页面本身仍是「系统日志」菜单（页面码 `menu:sys.log`）。接口 `require_action("sys.log.read", "tms.config")` 两个码满足其一即可（既有 `require_action` 支持多 key OR）；
- 不新增别名（老库无对应码）。

---

## 10. 前端设计

### 10.1 系统设置 → 「工作任务」Tab（`web/src/views/system/TmsView.vue`，`embedded` 模式）

自上而下 6 张卡（沿用 `.card` / `.stack` 布局，单列纵向流）：

1. **对接状态卡**：最上方第一个控件就是 **「开启三方」总开关**（`enabled`，默认关）；状态标签（未配置 / 已开启 / 已关闭 / 鉴权失败黄条）、关闭时提示「三方对接已关闭：任务列表 / 详情 / 新建任务的同步按钮已全部屏蔽」、`最近同步：2026-12-31 09:00（成功：新增3 更新2 冲突1）`、`下次自动同步：10:00`、待重试条数、冲突任务数（点击跳任务列表筛选 `?tms_state=conflict`，可选）、`最近错误`（红色文本）。右上角「立即同步」按钮（调 `sync-now`，loading + 结果 toast/摘要；**总开关关闭时禁用并 tooltip「请先开启三方」**）。
2. **基础配置卡**：`启用对接` 开关；`Base URL`（placeholder 示例 + 说明「填到 /api/v1/integration 即可，也可只填服务器根地址」）；`接口秘钥`（password 框；已配置时 placeholder 显示 `••••••`，旁注「留空表示不修改」；提供「测试连接」按钮，测试结果就地展示：连通 / 样例大类 / 样例紧急程度 / 样例用户名数量 / 失败原因 + traceId）。
3. **自动同步卡**：`开启自动同步` 开关；`同步频率` 单选（`每隔 N 分钟` 数字输入 / `每天固定时刻` 可增删的 time 选择器，最多 6 个）；`回溯天数`（默认 30）；`首次同步起始日期`；`自动回推本地修改` 开关；`冲突处理` 下拉（本地优先 / 三方优先 / 跳过并记录，每项带 `.opt-help` 说明，符合 F1）；`拉取新任务入库` 开关、`仅导入负责人可映射的任务` 开关（带说明）。
4. **字段映射卡**：默认折叠为「自动映射（已按确认口径配好）」——**大类**：自动按本地分类名 == 三方大类名同名匹配（只读列表展示匹配结果，仅冲突/改名时展开手工覆盖 `category_map`，选项来自 `known_categories`）；**紧急程度**：默认 `高→紧急优先`、`中→每日盯办`、`低→重要任务`（`低` 可下拉切 `常规排期`，选项来自 `known_urgencies`）；**需求类型**：默认 `新增需求`（预警来源 → `问题报障`）；另配 `兜底负责人`、`兜底分类` 下拉。上方提示「三方名称区分大小写/空格，须完全一致；测试连接可刷新三方已知大类/紧急程度/用户名」。
5. **用户名称映射卡**：见 §6.6；`保存` 与卡片 2~4 的保存按钮合并为一个页级「保存配置」+ 映射独立保存。
6. **同步日志卡**：筛选（方向/动作/结果/时间范围/关键词）+ 分页表格；行展开显示 `request_payload/response_summary/error_msg/trace_id`；无日志时空态。

校验与交互：`PUT` 前前端做必填/范围校验，后端再做一次；保存成功 toast「已保存」并刷新 state；`secret` 掩码提交后值含 `••` 时后端跳过覆盖（与通知配置同口径）。

### 10.2 任务列表（`TaskListView.vue`）

- 顶部操作区（「刷新 / 从图片创建 / 新建任务」旁）新增按钮：`<el-button :icon="Connection" v-has-perm="'task:tms_sync'" @click="openTmsSync">同步三方任务</el-button>`；**仅当 `/tasks/tms/meta` 返回 `enabled && can_sync` 时渲染**——「开启三方」总开关关闭（`enabled=false`）时**直接不渲染（不是置灰）**，页面不出现任何三方同步入口；`enabled=true` 但无 `task:tms_sync` 权限码时同样不渲染。页面 `onMounted` 与路由重新激活时刷新 meta（`cache: 'no-store'`），管理员在设置页关闭开关后返回列表即生效。
- 点击 → 小弹窗（不是一句话确认）：`同步方式`（拉取 / 拉取并回推本地修改）、`接收日期范围`（默认取配置窗口，可改），确认 → `POST /tasks/tms/sync`（loading 态，按钮禁用）→ 结果对话框：`新增 n / 更新 n / 进度 n 条 / 冲突 n / 跳过 n / 失败 n` + 失败摘要（最多 3 条，含 traceId 提示）+ 「刷新列表」。完成后自动 `load()`。
- 列表行可加小徽标：已关联任务在标题旁显示极简 `TMS` 徽标（`task.tms_sync_state` 为 `conflict/failed` 时红色/橙色），tooltip 说明状态（F1：字母缩写必须配中文说明）。

### 10.3 新建任务（`CreateTaskDialog.vue`）

- 在「由我负责 / 指派处理人」区域之后、提交按钮之前，新增复选行（**仅当 `auth.has('task:tms_sync') && meta.enabled` 时渲染**——总开关关闭则整行不出现；打开弹窗时重新取一次 meta）：
  `□ 同时同步到三方任务系统（TMS）`，下方 `.term-hint`：「创建后会把标题、分类、优先级、负责人、截止时间推送到 TMS；处理记录与进度会自动汇报到 TMS」。
- 禁用条件（带 tooltip 原因）：所选分类未配置大类映射 / 负责人未配置 TMS 名称 / 标题不在 2~120 字。提交时传 `sync_to_tms: true`。
- 提交成功：若响应 `tms.requested` 为真，toast 合并提示「任务已创建，正在同步到三方系统」；投递结果（成功/失败）由详情页「三方信息」卡片与列表徽标体现（失败不阻塞建单，不弹错误框打断）。
- 其它建单入口（图片识别建任务、预警转任务、专项内建任务）：一期**不**加勾选，保持默认不同步；文档写明。

### 10.4 任务详情（`TaskDetailView.vue` 引入 `TaskOpsDetail.vue`）

- 「三方系统」信息卡（放在「处理记录」之后或右侧基础信息区，单列纵向流末尾）：
  - 未关联：显示「未关联三方任务」+ 按钮 `同步到三方系统`（`v-if="tms.can_push"`，tooltip 为 `can_push_reason`）；点击确认（说明将创建 TMS 任务）→ `POST /tasks/{id}/tms/sync` → toast「已同步到三方系统（TMS #177）」+ 静默刷新详情。
  - 已关联：显示 `TMS 编号 #177`、`三方状态 开展中`（徽标）、`三方进度 60%`、`最近同步 时间`、`同步状态`；按钮 `同步到三方系统`（更新字段）+ `刷新三方状态`（单任务 `query?taskId=` 拉一次，复用 pull 的合并逻辑，仅该任务）；`pending_local_change=true` 时提示「本地有未同步的修改」；冲突时展示字段差异（本地值 / 三方值）与「按本地覆盖 / 按三方覆盖」按钮（`resolve`）；`state='missing'` 时提示并给「解除关联并重新创建」入口（`{resolve:'recreate'}` 可选）。
- 处理记录时间线（`TaskProgressList.vue`）：`source='tms'` 或 `action='tms_progress'` 的条目显示徽标「三方」+ `tms_author` + `tms_percent`（若有）；`tms_import` 条目显示「三方导入」。
- 本地动作的同步反馈：`confirm/reject/suspend` 等弹窗提交成功后，若响应 `tms.queued` 为真，toast 追加「已提交三方进度汇报」；不额外弹窗。
- 权限与总开关：**先看「开启三方」总开关（后端 `tms.enabled`），再看 `tms.can_push` 与 `v-has-perm="'task:tms_sync'"`**——`enabled=false` 时卡片里的「同步到三方系统 / 刷新三方状态 / 按本地覆盖 / 按三方覆盖」按钮**一律不渲染**；已关联任务只保留只读的三方状态展示（或整张三方卡隐藏，二者取一，推荐保留只读文字并标注「三方对接已开启后可操作」）。`tms` 块缺失（老接口）时卡片不渲染。

### 10.5 文案口径（F1）

- 英文/缩写必须配中文：`TMS` → 首次出现写「三方任务系统（TMS）」；状态码展示中文（`NOT_STARTED`→未启动、`DOING`→开展中、`BLOCKED`→受阻、`PENDING_CONFIRM`→待确认、`DONE`→已完成、`CANCELED`→已取消，这些是 TMS 的 `statusLabel`，入站时存原始码、展示用本地映射表以免 TMS 不发 label 时露码）。
- 不暴露秘钥/traceId 以外的内部 URL；日志仅管理员可见。

### 10.6 系统日志 → 「三方接口日志」Tab（排查入口，`web/src/views/system/LogsView.vue` + 新 `web/src/components/system/TmsApiLogPanel.vue`）

在现有「运行日志 / 审计日志 / AI 调用日志」三个 Tab 之后新增第 4 个 Tab：

- **可见条件**：`canTmsApi = auth.has('log:view') || auth.has('tms:config')`；懒加载（首次切到才请求，沿用 `loaded` 机制）；`?tab=tms` 可直接定位（`LogsView.vue` 的 `TabKey` 与 `wanted` 合法值数组加 `'tms'`）；页面副标题补「三方接口为什么报错（三方接口日志）」。
- **顶部筛选栏**：关键词（URL / traceId / 错误信息 / 请求响应内容）、接口（全部 / 查询 `query` / 新建·更新 `save` / 进度 `progress`）、结果（全部 / 成功 / 失败）、HTTP 状态码（含 400/401/403/404/409/500 与"无响应（超时/网络）"）、时间范围（默认近 7 天，可改）；「查询」「重置」「刷新」按钮；右上角近 24h 概览「共 N 次 · 失败 M 次」。
- **表格列**：时间 / 接口 / 方法 / HTTP / 业务码 / 结果（成功=绿 · 失败=红 · 超时/网络=橙 徽标）/ 耗时 ms / 关联任务（`TSK-…` 链到任务详情，无则 —）/ `traceId`（等宽字体 + 复制按钮）/ 错误摘要（截断，悬停看全文）。
- **行展开（点击行）**：显示完整 `url`、`request_body`（格式化 JSON 代码块，secret 已 `***`）、`response_body`（格式化/截断）、`error_kind`、`trigger`、`sync_log_id`；顶部提供「复制 traceId」「按 traceId 筛关联调用」（把当前 traceId 填入关键词）。
- **与其它入口的联动**：
  - 系统设置 → 工作任务 → 同步日志卡片：每行加「查看接口日志」链接 → 跳 `/system/logs?tab=tms&keyword=<traceId>`（无该 Tab 权限时按钮不显示）；
  - 任务详情「三方系统」卡片错误行：展示 traceId + 同款跳转链接（`v-has-perm="'log:view'"` 以 `tms:config` 兜底判断）；
  - 任务列表同步结果对话框的失败摘要：附「查看接口日志」入口（同上条件）。
- **空态/引导**：无数据时提示「暂无三方接口调用记录；可先在 系统设置 → 工作任务 点『测试连接』产生一条调用」。
- **性能**：列表默认 50 条/页、最多 100 条/页；`request_body/response_body` 仅在列表截断到 200 字返回，详情接口才返回 4000 字全文（避免列表接口传输大字段）。

---

## 11. 安全与审计

- **秘钥**：`encrypt_secret(secret)` 存 `task.tms.config.secret_enc`（Fernet，与通知 webhook / AI key 同机制）；`GET` 只回 `mask_secret` 结果；`PUT` 收到掩码/空值不改写；**禁止**把 secret 拼到 URL 查询串（统一 `X-Api-Key` 头，避免被代理/访问日志记录）；日志 `request_payload` 构建时剔除 secret，`tms_client` 异常信息里也不带请求头。
- **出站限制**：仅后端发起（前端不直连 TMS，内网 HTTP 无混合内容问题）；`base_url` 只允许 http/https、拒绝 userinfo/非标准 scheme；超时 5~60s；响应体截断（日志 4000 字）；不做重定向跟随（如遇 3xx 记错误，防止被引到别处）。
- **审计**（`audit.service.record`）：配置保存/测试连接/立即同步/手动推送/解除关联写审计（`target_type="tms_config"` 或 `"task"`，`action="tms.*"`，`after` 只放非敏感摘要）；日志页查询不写审计（与 API 日志不同，权限已限管理员）。
- **数据面**：TMS 秘钥即全量数据权限 → 对接配置/日志/映射仅 `tms:config`（默认仅 admin）可见；拉取入库后的任务遵守本系统可见性；共享原因已在 §6.5 说明。
- **防循环**：`tms_origin='pull'` 的任务由拉取更新时**不**再产生 `task_update` outbox（否则「拉→推→拉」死循环）；只在其本地字段发生变化（hash 与 snapshot 不同）后才允许回推。
- **接口调用日志脱敏**：`task_tms_api_log.url / request_body / error_msg` 落库前统一过 `redact_payload()`——`secret`（含大小写、`secret_enc`）→ `***`，URL query 中若出现 `secret=` 一律替换，请求头（`X-Api-Key`/`Authorization`）**不入库**；响应体原样截断（不含秘钥）；列表接口只回 200 字摘要、详情才回 4000 字，避免大字段泄漏面扩大。写日志用独立 session，**日志写失败绝不反噬业务**。

---

## 12. 测试与验收

### 12.1 后端单测（`backend/tests/`，mock `httpx`，不连真实 TMS）

| 文件 | 覆盖 |
|---|---|
| `test_tms_mapping.py` | 字段映射纯函数；状态入站/出站映射；`percentAfter` clamp（100→98、90→90、0~89）；`content` 截断 2000 / 标题 2~120 校验 / `blockReason` 补足 5 字；`assigneeNames` 拼接与去重 |
| `test_tms_config.py` | 配置保存校验（base_url 规范化、interval/times 范围、映射引用存在性）；secret 加密落库、GET 掩码、PUT 掩码/空值不覆盖；`due()` 调度判定（interval 到点 / daily 固定时刻 / 宕机只补最近一个 / 当日不重复）；缓存失效 |
| `test_tms_client.py` | 信封解析（成功/40001/40002/40301/40401/40902/网络超时）；`X-Api-Key` 头存在且 URL 不含 secret；base_url 四种写法规范化；3xx 拒绝 |
| `test_tms_usermap.py` | 正/反向解析顺序（映射优先 → 显示名唯一回退）；同名歧义不猜；唯一性冲突 409；`strict_user_check` 拦截与 `detail.field/name` |
| `test_tms_push.py` | create 201 回写 `tms_task_id`；create 超时重试先 `query(keyword)` 防重；update 带 `taskId` 且**不含** `status/progressPercent`；名称不存在翻译为中文；404→`missing` |
| `test_tms_progress_outbox.py` | 每个 flow 动作生成正确 payload（§5.4 表逐行）；未关联/关闭开关不建 outbox；201 成功、40902→duplicate 不再重试、40002→skipped、超时→failed+退避；attempts=5 耗尽；同事务性（flow 回滚则无 outbox） |
| `test_tms_pull.py` | `query` 只传白名单字段；新增导入字段/状态/时间戳；三向合并 5 种组合；冲突策略三选一；`progresses[]` 去重入库（`tms_ref`）且不重复；`subtasks` 只读快照；`tms_origin='pull'` 不回推 |
| `test_tms_route_order.py` / 权限契约 | `/tasks/tms/meta`、`/tasks/tms/sync` 不被 `/tasks/{task_id}` 抢占（404/422 回归）；`/system/tms-api-logs/meta` 不被 `/{log_id}` 抢占；`tms:config`、`task:tms_sync` 在 `permission_def` 存在、默认授权符合 §9、前端源码引用的都是权限码 |
| `test_tms_api_log.py` | 每次 HTTP 尝试必落一行（201 成功 / HTTP 400+40001 / 403+40301 / 409+40902 / 超时 / 连接失败 / 非 JSON 解析失败）；`url`、`request_body`、`error_msg` 均不含 secret（`***`）；写日志异常不影响业务返回；独立 session 不受业务回滚影响；列表筛选（endpoint/result/http_status/biz_code/task_id/trace_id 模糊/时间范围）与分页、详情返回全文、列表只回摘要；权限：`log:view` 或 `tms:config` 可访问、普通用户 403；`/meta` 路由顺序；retention 清理 90 天前记录 |
| `test_tms_worker.py` | 线程 tick：到点拉取、锁互斥、心跳 `tms_sync`、单任务失败不影响其它 |

### 12.2 验收清单（联调时逐项实测）

1. 测试连接：正确秘钥 `ok=true`，样例大类/紧急程度/用户名非空；错秘钥提示「秘钥错误」（含 traceId）；未填地址给格式错误。
2. 新建任务勾选同步 → 本地 201 + TMS `save` 201，回写 `tms_task_id`；详情卡显示 TMS 编号；TMS 侧能看到标题/分类/优先级/负责人/截止日期。
3. 本地「添加处理记录」→ TMS `progress` 201，进度百分比与状态符合 §5.4；同内容再发一次不产生重复（本地 duplicate / TMS 40902 都视成功）。
4. 提交完成 → TMS 状态变 `PENDING_CONFIRM`、进度 90；确认完成 → TMS 进度 98、状态仍待确认（并在 TMS 内可人工确认——文档 L2 已事先说明）。
5. 挂起 → `BLOCKED` 且 `blockReason ≥5 字`；恢复/打回/重开 → `DOING`。
6. 列表「同步三方任务」：拉回 TMS 新任务（`tms_origin='pull'`，负责人/处理人正确映射），进度记录进本地时间线且带「三方」徽标；二次同步不重复建单。
7. 冲突：两边同时改标题 → 按策略处理且详情可见差异/可解决；`skip` 策略下列表徽标红色。
8. 用户名称适配：修改某用户映射为 TMS 另一显示名后，新同步任务归属到该用户（本地「与我有关」可见）；未映射用户推送给出点名错误，不出现"静默发错人"。
9. 降级：TMS 地址不可达时建单/流转全部成功，outbox 留在日志里按退避重试；恢复后自动补发成功。
10. 权限：仅 admin 能进「系统设置→工作任务」；无 `task:tms_sync` 的角色看不到列表/详情同步按钮与新建勾选框（接口 403 兜底）。
11. **总开关屏蔽**：设置页关闭「开启三方」后——任务列表顶部无「同步三方任务」按钮、任务详情无「同步到三方系统 / 刷新三方状态」按钮、新建任务弹窗无「同步到三方」勾选（均是不渲染，不是置灰）；直接调 `POST /tasks/tms/sync` / `POST /tasks/{id}/tms/sync` 返回 422 `TMS_DISABLED`；worker 不再拉取/投递；重新开启后按钮恢复显示、此前 pending 的 outbox 继续投递。
12. **三方接口日志排查**：在设置页用错误秘钥点「测试连接」→ 系统日志 →「三方接口日志」Tab 出现一条失败记录（HTTP 403 / 业务码 40301 / 错误摘要「秘钥错误」/ traceId）；按「结果=失败」筛选、按关键词 traceId 查询、点击行展开可看到已脱敏的请求体（`secret: "***"`）与响应体；从同步日志卡 / 任务详情错误行点「查看接口日志」能带着 traceId 直达该 Tab；关闭「开启三方」后仍能查到历史记录。

---

## 13. 实施计划（建议分 4 个可独立验收的阶段）

| 阶段 | 内容 | 交付/验收 |
|---|---|---|
| P0 基础设施 | 迁移 0032、`tms_client`（含 `task_tms_api_log` 落库）/`tms_config`/`tms_mapping`、`/system/tms-config` GET/PUT/test、`/system/tms-api-logs*` + 系统日志「三方接口日志」Tab、设置页 Tab 骨架、权限码落地 | 设置页能存配置、测试连接通、秘密掩码正确；接口调用在「系统日志→三方接口日志」可查（含失败） |
| P1 出站 | `tms_hooks` + outbox、worker `tms_sync` 投递/重试、新建勾选、详情同步按钮（create/update）、`serialize_detail.tms` | 新建→TMS 可见；本地流转→TMS 进度可见；失败可重试；每次调用在接口日志可追溯 |
| P2 入站 | `pull` + 三向合并 + 导入建单 + 进度入库 + 列表同步按钮 + 立即同步 + 设置页同步日志卡 | 一键拉回任务/进度、二次同步幂等、冲突按策略处理 |
| P3 自动与收口 | worker 定时调度（interval/daily）、用户映射维护页与校验、冲突解决 UI、retention 清理 90 天接口日志、测试补全、AGENTS.md/docs/README 更新 | 自动同步按配置运行；全量 `pytest` 通过；验收清单 12 项过 |

风险与缓解：① TMS 名称字典未知（P0 先用测试连接取样例，再由管理员配映射）；② TMS 无更新游标（靠回溯窗口+hash 去重，窗口 30 天可调）；③ 认证/接口变更（批次号在文档抬头，`tms_client` 把路径与字段集中，便于适配）；④ 重复建单（create 重试前 keyword 查重 + 本地 `tms_task_id` 唯一索引）。

---

## 14. 边界、不做的事与待确认问题

**明确不做（一期）**
- 不把 TMS 状态反向写成本地状态（拉取后本地状态以本地流程为准，仅展示 `tms_status` 徽标）；不把本地终态强推给 TMS（TMS 无接口，L1/L2）。
- 不同步子任务（只读展示 `tms_snapshot.subtasks`）、不同步附件/图片、不同步评论、不支持本地删除同步到 TMS。
- 不在用户管理页新增 TMS 字段（只在「系统设置 → 工作任务 → 用户名称映射」维护）；不自动创建本地账号。
- 不对图片识别建单 / 预警转任务 / 专项内建任务的入口加勾选（仅「新建任务」弹窗）；不改动既有「应用导航」（app_link）口径。

**已确认决策（2026-12-31 业务确认）**

| # | 议题 | 结论 | 落点 |
|---|---|---|---|
| D1 | 大类映射 | TMS 大类与本地任务分类（二级/小类）**仅中文名称字符串相同**（无 ID/编码对应）；默认按中文名称**精确相等**自动匹配，无需手工维护映射表；不一致/同名歧义时用 `category_map` 覆盖，拉取未匹配落兜底分类并记日志 | §5.1、§5.5、§7.1、§8.1 `category_map` 默认空 |
| D2 | 紧急程度映射 | `紧急优先=高(P1)`、`每日盯办=中(P2)`、`重要任务/常规排期=低(P3)`（入站两档均落 P3，出站 P3 默认发 `重要任务`，可切 `常规排期`） | §5.1、§5.5、§8.1 `urgency_map` 默认值 |
| D3 | 本地「确认完成」不能推 TMS 终态（L2） | **接受**：本地确认后只汇报 98% + 说明，TMS 侧人工确认 | §5.4、§10.4 文案提示 |
| D4 | 拉取范围 | **导入全部** TMS 任务（不止负责人可映射的），映射不到落兜底负责人；`pull_only_mapped` 默认 `false` 保留为可选项 | §6.4、§6.5、§7.1、§8.1 |
| D5 | `task:tms_sync` 默认授权 | **授予**：admin + leader + **operator** 默认都拿到 | §9 权限表、`ROLE_DEFAULT_CODES` |

**仍待确认（未回复项，暂按方案默认值，实施前可再改）**
1. 本地「停止 / 撤销 / 取消」在 TMS 侧无对应终态，只发一条说明性进度 —— 是否接受？（默认接受）
2. 三方 `requirement`（纯文本 ≤5000）与本地 `content_md`（Markdown 定式全文）字段级三向合并是否可接受；本地格式化的模板文字会以文本形式推到 TMS。（默认接受，推送取纯文本）
3. 标题超 120 字是阻断还是自动截断？（默认阻断并提示）
4. 自动同步默认关闭、回溯 30 天、频率 30 分钟或每天 08:00 —— 是否符合运维窗口？（默认值可在设置页改）
5. 任务列表是否要新增「三方状态」列（默认只在标题旁加徽标，不加列）。
6. TMS 实际用户显示名清单（联调时用设置页「测试连接」采样刷新 `known_users` 后再批量校验用户映射）。

---

## 15. 与现有约定的衔接（实施时必须同步更新 AGENTS.md）

按 AGENTS.md §9 强制规则，代码落地时同一次变更中更新：
1. §1/§3.1 模块表 `task` 行：新增 `task/tms_*.py`、`worker/tms_sync.py`、三张表/新增列、接口前缀 `/system/tms-config*`、`/tasks/tms/*`、`/tasks/{id}/tms/sync`；路由顺序（`tms_router` 先于 `task.router`）；
2. §5 关键业务规则：新增「工作任务 ↔ TMS 对接」条目（硬限制 L1/L2、outbox 不得阻塞本地事务、确认完成不可推终态、进度百分比不改本地口径、名称映射与 `strict_user_check`、`tms_origin='pull'` 防循环、token：secret 只在服务端）；
3. §4.0 F3：权限表新增 `tms:config` / `task:tms_sync` 及默认授权；
4. 迁移编号（`0032_task_tms`）、`docs/README.md` 文档索引、本文件状态从「方案草案」改为「已实施」并补 §16 实施落地对照。

---

## 16. 实施落地对照（2026-12-31）

| 设计项 | 落点 |
|---|---|
| 迁移 0032 | `backend/migrations/versions/0032_task_tms.py`（`task` 11 列、`task_progress` 4 列、3 张新表） |
| 模型 | `task/models.py`（Task/TaskProgress 新列 + 常量）、`task/tms_models.py`（3 张表，models.py 末尾导入注册） |
| 配置 / 客户端 / 映射 / 用户映射 / 引擎 / 钩子 | `task/tms_config.py`、`tms_client.py`、`tms_mapping.py`、`tms_usermap.py`、`tms_sync.py`、`tms_hooks.py` |
| 接口 | `task/tms_router.py`（配置/测试/立即同步/用户映射/同步日志/接口日志/任务 meta·sync·单任务同步）；`registry.py` 中 **排在 `task.router` 之前** |
| 权限 | `permission_def.py`：`TabHiddenPageDef("sys.tms", ...)`、`task.list.tms_sync`（`task:tms_sync`，默认 admin/leader/operator）、`sys.tms.config`（`tms:config`，仅 admin，入 `SYS_ONLY_CODES`） |
| 任务侧接入 | `flow.py` 各动作返回前 `_tms_after(...)` 写 outbox；`service.create_task(sync_to_tms=)` 入队；`serialize_detail` 增加 `tms` 块、`serialize_brief` 增加 `tms_*` 字段；`list_progress` 返回 `source/tms_author/tms_percent` 与「三方进度/三方导入」标签 |
| worker / 清理 | `worker/tms_sync.py`（outbox 投递 + interval/daily 自动同步 + 心跳），`worker/__main__.py` 注册；`worker/retention.py` 清理 90 天前 `task_tms_api_log` |
| 前端 | `views/system/TmsView.vue` + `SystemSettingsView` 新 Tab「工作任务」；`TaskListView.vue`（同步按钮/同步弹窗/结果弹窗/新建勾选 `sync_to_tms`）；`TaskOpsDetail.vue`（三方信息卡 + 同步/按三方覆盖按钮，总开关关闭不渲染）；`TaskProgressList.vue`（三方徽标）；`LogsView.vue` + `components/system/TmsApiLogPanel.vue`（系统日志 → 三方接口日志）；`api/tms.ts` |
| 测试 | `backend/tests/test_tms_sync.py`（8 例：映射纯函数、配置规范化/脱敏/调度、配置掩码与权限、推送+进度 outbox+接口日志、总开关屏蔽、拉取导入幂等、测试连接失败日志、worker 自动同步）；`test_access_catalog` / `test_edit_contract` / `test_dynamic_ledger_routes` / `test_b3_task_flow` / `test_task_urge` 回归通过（MySQL 用例因本机无 MySQL 未跑） |
| 验证 | 后端 `pytest tests/test_tms_sync.py` 8/8；前端 `npm run build` 通过（`type-check` 仅既有 `useDocLibrary.ts` 无关报错） |
