# AGENTS.md — 运维支撑平台（dsj-helper）

> **本文件是项目的唯一权威说明。任何人（含 AI 智能体）对项目做出任何结构、接口、配置、部署方式的变更，都必须在同一次变更中同步更新本文件。**
> 规则详见文末「§9 更新规则（强制）」。

---

## 1. 项目是什么

大数据平台运维团队的**运维支撑平台**（核心能力：数据资源巡检与预警处置）：

```
多数据源定时巡检 → 未更新 / 数据同比波动预警 → 通知负责人
      → 预警一键转 AI 运维任务 / 聊天记录截图 AI 识别建任务（Markdown 定式 + 编辑锁 + 编辑记录 + 免登录分享）
      → 个人 / 专项 / 全体可定制看板 → 周报月报 → 统一跳转已有运维系统
```

- 角色：管理员（系统管理、基础配置）/ 组长（可看可编辑本组成员任务）/ 运维人员（管自己负责的资源）
- 数据源：MySQL、PostgreSQL（含 **PG 9.2** 老内核）、Doris、**Libra（PostgreSQL 9.2.4 内核）**；Kafka 为 V2 规划
- 技术栈：**Python 3.10+ / FastAPI / SQLAlchemy 2 / Alembic / APScheduler** + **Vue 3.5 / TypeScript / Vite / Element Plus / ECharts / md-editor-v3** + **MySQL 8.4（复用现有）** + Redis（可选）+ MinIO（附件）
- 部署：Docker Compose，内网 **HTTP（不使用 HTTPS）**，只交付系统自身 4 个容器（web / api / worker / minio）
- 配置约定：`database_url` 对用户名/密码做 URL 编码（密码含 `@ : # /` 时必须）；worker 不监听端口，健康检查用进程探活（`pgrep app.worker`）
- 路由约定：**静态子路径必须定义在 `{id}` 动态路由之前**（如 `/resources/export` 必须早于 `/resources/{resource_id}`，否则被当成 id 解析 → 422）
- 登录安全：新建用户 / 管理员重置密码后 `must_change_password=true`，前端登录后强制跳 `/profile` 改密
- **系统名称统一为「运维支撑平台」**（旧称"数据资源巡检运维平台"已废弃）：页面标题取 `system_config.pref.brand_name`（默认值见 `settings.APP_NAME`、`audit/schemas.PreferencesOut.brand_name`），登录页/分享页/侧栏兜底文案均为「运维支撑平台」
- 详细设计：`docs/`（17 篇，从需求到部署）｜开发约定：`DEVDOC.md`、`docs/dev/`

---

## 2. 快速开始

### 2.1 依赖服务（开发）

| 服务 | 说明 |
|------|------|
| MySQL 8.4 | 复用开发机 Docker 容器 `dsj-test-mysql`：`127.0.0.1:3306`，`root / dsj_root_pwd`；系统库 `dsj_helper`；测试库 `dsj_t_b1/b2/b3/it` |
| Redis 7 | 复用容器 `dsj-test-redis`：`127.0.0.1:6379`（无密码，可选，不可用时自动降级） |
| MinIO | **开发机网络拉不到镜像** → 开发/测试使用 `STORAGE_BACKEND=local`（`app/core/storage.py` 的 `LocalFileStore`，接口与 MinIO 一致）；生产用 `S3FileStore` |

```bash
# 首次：建库
docker exec dsj-test-mysql mysql -uroot -pdsj_root_pwd -e "CREATE DATABASE IF NOT EXISTS dsj_helper DEFAULT CHARSET utf8mb4; CREATE DATABASE IF NOT EXISTS dsj_t_it DEFAULT CHARSET utf8mb4"
```

### 2.2 后端

```bash
cd backend
python3 -m app.cli init-db        # Alembic 迁移 + 种子（角色/权限/管理员/任务模板/规则模板/看板模板）
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
python3 -m app.worker            # 另开终端：巡检调度 + 采集 + 预警评估 + 清理
```

- 初始管理员：`admin`，密码见首次种子日志（或 `python3 -m app.cli create-admin --username admin --password 'Dev@12345'`）
- 接口文档：`http://127.0.0.1:8000/api/docs`；健康检查：`/api/v1/healthz`
- 配置文件：`backend/.env`（模板见 `backend/.env.example`）

### 2.3 前端

```bash
cd web
npm run dev                        # http://127.0.0.1:5173（Vite 代理 /api → 127.0.0.1:8000）
npm run build                      # 生产构建（产物 dist/）
npm run type-check                 # tsc --noEmit
npm run check:views                # 全量 .vue 单文件编译检查（懒加载页面也覆盖）
node devcheck.mjs /src/views/x.vue # 单个页面编译检查
```

> 前端工具链锁定 **Vite 6 / @vitejs/plugin-vue 5 / vue-tsc 2**（Node 20.9 可用；Vite 8 需要 Node ≥20.19）。
> 开发机 npm 默认源 `r.cnpmjs.org` 证书过期，安装依赖时加 `--registry=https://registry.npmjs.org/`。

### 2.4 测试

```bash
cd backend
python3 -m pytest tests -q                                   # 全量（SQLite 内存库），当前 33 passed
TEST_DB_NAME=dsj_t_it python3 -m pytest tests -q -m mysql    # 真实 MySQL 用例，当前 6 passed
```

**Linux 一致性验证（推荐在交付前跑一次）**：本机已构建 `dsj-helper/pydeps-amd64:3.10`（linux/amd64 Python 3.10 + 全部依赖 + pytest），可在容器里跑同一套测试，消除 macOS 与 Linux 差异：

```bash
docker exec dsj-test-mysql mysql -uroot -pdsj_root_pwd -e "CREATE DATABASE IF NOT EXISTS dsj_docker DEFAULT CHARSET utf8mb4"
cd backend && docker run --rm --platform linux/amd64 -v "$PWD":/app -w /app \
  -e DB_HOST=dsj-test-mysql -e DB_NAME=dsj_docker -e REDIS_URL= -e STORAGE_BACKEND=local \
  --network dsj-ops-test_default dsj-helper/pydeps-amd64:3.10 \
  sh -c "python -m pytest tests -q; TEST_DB_NAME=dsj_docker python -m pytest tests -q -m mysql"
```

> `tests/conftest.py` 的 MySQL 连接默认取 `DB_HOST`/`DB_PORT` 环境变量（默认 `127.0.0.1:3306`），方便在容器内指向 MySQL 容器名。

测试文件：`test_b3_task_flow.py`（任务/编辑锁/编辑记录）、`test_b3_share.py`（分享/口令/撤销/脱敏）、`test_b3_sample.py`（AI 降级/看板空结构）、`test_b3_image_task.py`（图片识别降级/JSON 解析/建任务挂图）、`test_b2_worker_evaluator.py`（同比波动/学习期/调度 tick）、`test_integration_smoke.py`（简单端到端）、**`test_api_sweep.py`（全接口巡检：33 个只读接口 + 15 类看板组件 + 各模块 CRUD 生命周期，含静态路由不被 `{id}` 抢占等回归用例）**。
> 前后端联调前先跑 `TEST_DB_NAME=dsj_t_it python3 -m pytest tests/test_api_sweep.py -q`，能覆盖"前端调用了但后端没有 / 后端 500 / 表漏建"这类问题。
新增测试请按模块前缀命名，禁止改他人已有断言。

---

## 3. 项目结构

```
dsj-helper/
├── AGENTS.md                     # 本文件（项目说明 + 更新规则）
├── README.md                     # 对外简介与快速开始
├── DEVDOC.md                     # 开发约定（技术栈、模块边界、公共能力清单）
├── docs/                         # 方案设计文档（01~16 + README 索引）
│   └── dev/                      # 开发期协作文档：UNIT-README、DOMAIN-MAP、各单元交付说明
├── backend/                      # Python 后端（api + worker 同一代码库）
│   ├── app/
│   │   ├── main.py               # FastAPI 入口：全局错误/trace/CORS/健康检查 + 挂载各模块路由
│   │   ├── core/                 # 公共能力（见 §4.1）
│   │   ├── db/                   # Base/Session/模型集中导入/base_import/seed/seed_templates
│   │   ├── adapters/             # 数据源适配器 SPI：base/registry/mysql/pg/doris/libra
│   │   ├── modules/              # 业务模块（每个含 models/schemas/service/router），路由注册表 registry.py
│   │   ├── worker/               # 后台进程：scheduler/runner/evaluator/retention
│   │   └── cli/                  # 命令行：init-db / seed / create-admin / check
│   ├── migrations/               # Alembic（env.py + versions/0001_initial.py：全量建表）
│   ├── scripts/                  # 构建机辅助脚本：download-wheels.sh（离线 wheel）、build-frontend-dist.sh
│   ├── tests/                    # pytest（conftest 提供 sqlite_engine/db/mysql_engine/mysql_db/client）
│   ├── requirements.txt          # 运行依赖（版本锁定）
│   └── requirements-dev.txt      # 测试依赖
├── web/                          # Vue 3 前端
│   └── src/
│       ├── api/                  # http.ts（axios 封装）+ 各模块 api 文件
│       ├── router/               # 路由 + menuTree 菜单（按权限过滤）
│       ├── stores/               # Pinia（auth）
│       ├── layouts/              # DefaultLayout（侧边栏+顶栏）
│       ├── directives/           # v-has-perm
│       ├── utils/                # format/constants
│       ├── styles/               # tokens.scss（设计令牌）+ index.scss
│       ├── components/           # common / charts / markdown / board
│       └── views/                # 页面：workbench/resource/alert/task/board/report/project/applink/system/share/login
├── deploy/                       # Docker 部署
│   ├── Dockerfile.api / Dockerfile.web / nginx.conf
│   ├── compose.yaml              # 生产编排（4 容器，复用宿主机 MySQL/Redis）
│   ├── .env.example              # 部署配置模板
│   ├── docker-compose.dev.yaml   # 开发用 MinIO（有镜像时可选用）
│   └── install.sh / upgrade.sh / backup.sh / restore.sh / build-offline.sh
└── web/devcheck.mjs              # 在 web/ 下运行的 SFC 编译检查脚本（npm run check:views）
```

### 3.1 后端模块与表（详见 `docs/dev/DOMAIN-MAP.md`）

| 模块 | 拥有的表 | 接口前缀 |
|------|----------|----------|
| `user` | `sys_organization/sys_user/sys_role/sys_permission/sys_role_permission/sys_user_role/sys_refresh_token` | `/auth/*`, `/users*`（含 `POST /users/{id}/reset-password`）, `/roles*`（含 `GET/PUT /roles/{id}/permissions`）, `/orgs*` |
| `datasource` | `ds_datasource` | `/datasources*` |
| `resource` | `resource_category/tag/resource/resource_owner/resource_tag` | `/resources*`, `/categories*`, `/tags*` |
| `project` | `project/project_member/project_resource` | `/projects*` |
| `applink` | `app_link` | `/app-links*` |
| `audit` | `audit_log`, `system_config`（含 `/system/preferences`） | `/audit-logs`, `/system/preferences`；写审计统一调用 `audit.service.record()` |
| `inspect` | `inspect_plan/inspect_job/inspect_snapshot/resource_daily_metric/resource_state_event` | `/inspect/*`, `/resources/{id}/timeline|series|partitions|check-now` |
| `alert` | `alert_rule_template/alert_rule/alert/alert_event/notify_log/sys_heartbeat` | `/alerts*`, `/alert-rules/*` |
| `notify` | `sys_notify_config`（渠道配置，模型在 `notify/channels.py`，已登记到 `base_import`）+ 复用 `notify_log` | `/notifications*`, `/system/notify-config` |
| `task` | `task/task_alert/task_version/task_member/task_edit_lock/task_edit_log/task_comment/task_activity/task_share/task_template` | `/tasks*`（含 `/tasks/recognize-image`、`/tasks/from-image`）, `/shares/{id}`, `/task-templates`, `/public/shares/*` |
| `ai` | `ai_call_log` | `/system/ai-config`, `/system/ai-logs`, `/tasks/{id}/ai/*` |
| `file` | `file_object` | `/files*` |
| `report` | `report` | `/reports*` |
| `dashboard` | `board/board_widget` | `/boards*`, `/home/*` |

> 新增模块：在 `app/modules/<name>/` 实现 4 件套 → 在 `app/modules/registry.py` 注册 → 在 `app/db/base_import.py` 的 `_MODELS` 登记 → 写 Alembic 迁移 → **更新本文件**。

---

## 4. 公共能力（不要重复实现）

### 4.1 后端 `app/core/`

| 文件 | 能力 |
|------|------|
| `config.py` | `settings`（全部配置项集中定义；`database_url` 属性） |
| `errors.py` | `AppError / not_found / forbidden / unauthorized / validation_error / conflict / not_implemented`；全局 handler 输出 `{code,message,detail,trace_id}` |
| `security.py` | bcrypt 密码、JWT（access/refresh）、Fernet 凭据加解密、分享 token、`mask_secret/sha256_text` |
| `permissions.py` | `CurrentUser`、`get_current_user`、`require_perm`、`require_admin`、数据范围 `apply_resource_scope / visible_resource_ids_subquery / team_user_ids`（SELF/TEAM/ALL） |
| `pagination.py` | `parse_page / apply_sort / make_page`；列表统一返回 `{items,total,page,page_size,pages}` |
| `timeutil.py` | 全系统 UTC 存储、`as_iso()` 输出 ISO8601 Z、`today_local()` 按北京时间算自然日 |
| `storage.py` | `get_store()`（Local / S3-MinIO 同接口：put/get/exists/delete/presigned_url）、`validate_upload` |
| `cache.py` | Redis 优先、自动降级进程内 TTL；`get_json/set_json/delete/incr_window` |
| `textdiff.py` | 编辑记录用：`diff_stats/unified_diff/make_summary` |
| `ids.py` | 业务单号 `ALT-20261204-0001 / TSK-...` |
| `logging.py` | JSON/明文日志 + `trace_id_var` |
| `modules/ai/image_recognize.py` | 图片识别建任务：`recognize()`（Vision 调用 + 容错归一 + 降级 `needs_manual`）、`generate_content()`、`build_task_content()`（定式正文渲染） |
| `dbtypes.py` | `PK_TYPE`：主键类型（MySQL `BIGINT` / SQLite `INTEGER`），**所有模型主键统一用 `PkMixin`，不要直接写 `BigInteger` 主键**（否则 SQLite 单测不自增） |

### 4.2 前端骨架

- `api/http.ts`：`get/post/put/del`，自动带 token、401 跳登录、统一错误 toast；`PageResult<T>`
- `stores/auth.ts`：token / me / permissions / isAdmin / dataScope
- `router/index.ts`：全部路由 + `menuTree`（带 `perm`，无权限的菜单自动隐藏）；**使用 hash 路由（`createWebHashHistory`，URL 形如 `/#/workbench`）**——菜单跳转只切 hash 不整页刷新，内网 Nginx 无需 history fallback；分享链接为 `{APP_BASE_URL}/#/s/{token}`
- `utils/format.ts`（fmtTime/fromNow/fmtNumber/fmtCompact/pct）、`utils/constants.ts`（资源状态/预警类型/任务状态等枚举与 `labelOf/typeOf`）
- 组件：`PageContainer/StateTag/EmptyState/DeltaNumber/RelativeTime/EChart/MarkdownView/DiffView/BoardShell/GridBoard/WidgetCard/WidgetRenderer/AddWidgetDialog/ConfigFieldForm`
- `api/board.ts` / `api/applink.ts`：看板（board/widget/types/query/home）与外部系统跳转的类型化封装；看板查询返回结构：`kpi{items}` / `line{x_axis,series}` / `bar{categories,series}` / `pie{data}` / `table{columns,rows}` / `grid{cells}` / `heatmap{heatmap,calendar,max}`
- 设计令牌 `styles/tokens.scss`：主色 `#2F6BFF`、背景 `#F5F7FA`、卡片圆角 8、正文 13px；状态语义色（正常绿/预警橙/严重红/未知灰）

---

## 5. 关键业务规则（改代码前必读）

1. **数据范围强制在服务端**：资源/预警/任务/看板统计一律经 `apply_resource_scope` 等过滤，禁止信任前端传参。
2. **巡检只读且限量**：适配器使用只读会话 + `statement_timeout` + 每数据源并发信号量；大表默认估算计数（`count_strategy=auto`）。
3. **更新模式 A/B/C**：A 只记最近更新时间；B 记每日增量；C 记每次增量 + 全表量 + 轨迹 + 分区差异。
4. **预警口径 = 同比**：`ratio = 本期/上期`，`<=deviation_factor_low` 骤降 / `>=deviation_factor_high` 激增，且绝对变化 `>= min_abs_rows`；上期缺失/为 0 回退滚动基线；学习期不告警；同源同类同日只保留一条 open（`dedup_key`）。
5. **任务协作 = 一人编辑多人查看**：`task_edit_lock`（心跳 30s、TTL 90s、可请求移交）；**每次保存（自动保存与手动）都写 `task_edit_log`**（操作人/时间/±行数/摘要/unified diff），并同步审计摘要。
6. **分享免登录但受限**：token 只存 sha256；默认 7 天、脱敏、水印、禁下载；可口令、可撤销；`/api/v1/public/shares/*` 不返回任何内部数据源地址。
7. **AI 必须可降级**：`AI_ENABLED=false` 或接口失败时，用 Jinja2 模板 + 事实字段生成初稿（`degraded=true`），不得阻塞业务。
8. **外部系统只做跳转**：`app_link.url` 是管理员配置的固定地址，仅允许 http/https，**不做任何参数替换、不内嵌 iframe**。
9. **不使用 HTTPS**：Nginx 只监听 80；页面资源全部本地化（禁止引外部 CDN）。
10. **图片识别建任务**：`POST /tasks/recognize-image`（图片→结构化信息，不落库）→ 前端表单可人工修正 → `POST /tasks/from-image` 落库。识别走 OpenAI 兼容 Vision（`profiles.image_recognize` 可单独指定模型）；**AI 不可用时返回空表单并提示手工填写，绝不编造聊天内容**；`ai_polish` 失败降级为 `build_task_content` 模板渲染；原图挂到任务并在正文追加「问题反馈截图」。

---

## 6. 部署（内网离线）

### 6.1 一键打包（在可联网的构建机执行）

```bash
./deploy/build-offline.sh 1.0.0     # → dist/dsj-helper-offline-1.0.0.tar.gz（约 110MB，含 api/web 两个镜像）
```

产物结构：

```
dsj-helper-offline-1.0.0/
├── images/dsj-helper-1.0.0.tar   # dsj-helper/api:1.0.0（355MB 解压）+ dsj-helper/web:1.0.0
├── compose.yaml                  # api / worker / web 三个容器
├── .env.example                  # 配置模板
├── install.sh upgrade.sh backup.sh restore.sh nginx.conf
└── README.md                     # 部署手册
```

- 构建走国内镜像加速（`PIP_INDEX_URL`、`NPM_REGISTRY` 可用 --build-arg 覆盖）；
- 若能联网，用 `bash deploy/build-offline.sh` 会自动下载 `backend/wheels/`（linux-amd64 + py3.11）实现**镜像内完全离线安装依赖**；下载失败可 `SKIP_WHEELS=1` 跳过（镜像内直接 pip 安装）；
- 导出镜像用 `docker save --platform linux/amd64`，避免 ARM 构建机产物在 x86 服务器 import 报错。

### 6.2 内网部署

```bash
tar xzf dsj-helper-offline-1.0.0.tar.gz && cd dsj-helper-offline-1.0.0
docker load -i images/dsj-helper-1.0.0.tar
cp .env.example .env && vi .env      # 填 DB_* / APP_BASE_URL / HTTP_PORT；密码含 @ : # 等特殊字符时用引号包裹
./install.sh
```

- 容器：`dsj-api`（8000，启动时自动 `alembic upgrade head`）/ `dsj-worker`（巡检调度、采集、预警评估、清理）/ `dsj-web`（Nginx:80，前端 + `/api` 反代）
- 外部依赖：**已有 MySQL 8.0/8.4**（DBA 预建库 `dsj_helper` 与账号）；Redis 可选（不配置自动降级）
- 附件：默认本地卷 `./data/files`（`STORAGE_BACKEND=local`），如需对象存储改 `STORAGE_BACKEND=minio`
- 接口文档：`http://<IP>/api/docs`（ReDoc/OpenAPI：`/api/openapi.json`）
- 管理员：`install.sh` 结束时用 `INIT_ADMIN_PASSWORD` 创建，或随机密码打印在输出里
- 备份：`./backup.sh`（附件 + .env）；**MySQL 由 DBA 体系备份**；**`MASTER_KEY` 丢失=数据源密码全部失效，必须另存 .env**
- 升级：`./upgrade.sh 1.0.1`（自动备份 → load 新镜像 → 滚动重启 → 健康检查）；迁移只允许向后兼容变更

详见 [docs/13-部署与运维.md](docs/13-部署与运维.md) 与离线包内 `README.md`。

## 7. 环境变量（关键项）

| 变量 | 说明 |
|------|------|
| `APP_ENV` / `APP_BASE_URL` / `APP_TIMEZONE` | 运行环境、对外地址（分享链接拼接）、业务时区 |
| `DB_HOST/PORT/USER/PASSWORD/NAME` | 系统库（复用现有 MySQL 8.4） |
| `REDIS_URL` | 留空则降级 |
| `STORAGE_BACKEND` | `local`（默认，数据卷 `./data/files`）或 `minio`（已有 MinIO 时） |
| `SECRET_KEY` / `MASTER_KEY` | JWT 签名 / 凭据加密主密钥（生产必须替换并备份） |
| `AI_ENABLED/AI_BASE_URL/AI_API_KEY/AI_MODEL` | OpenAI 兼容接口（图片识别需 **支持 vision 的模型**，可在 AI 配置页 `profiles.image_recognize` 单独指定） |
| `COLLECTOR_*` / `RETENTION_*` / `SCHEDULER_TICK_SECONDS` | 采集并发与超时、数据保留、调度周期 |

完整清单见 `backend/app/core/config.py`（唯一事实来源）与 `deploy/.env.example`。

---

## 8. 常见开发任务速查

| 任务 | 步骤 |
|------|------|
| 新增一个业务模块 | 建 `app/modules/x/{models,schemas,service,router}.py` → `registry.py` 注册 → `base_import.py` 登记 → Alembic 迁移 → 前端 `views/x` + `router` → 更新本文件 |
| 新增一个数据源适配器 | `app/adapters/xxx.py` 继承 `BaseAdapter` → `adapters/registry.py` 注册 → 前端数据源类型下拉（`utils/constants.ts`）→ 更新本文件 §3.1 |
| 新增看板组件 | `dashboard/registry.py` 注册（type/label/dataset/config_schema）→ `datasets.py` 实现查询 → 前端 `WidgetRenderer.vue` 加分派 → 更新本文件 |
| 改预警口径 | `alert/rulespec.py`（默认值/合并）+ `alert/engine.py`（判定）+ `docs/06` 说明 + 本文件 §5.4 |
| 改前端菜单 | `web/src/router/index.ts` 的 `menuTree`（注意 `perm`） |
| 看板组件布局 | 模板定义在 `backend/app/db/seed_templates.py` 的 `BOARD_TEMPLATES`（行高 40px；**KPI 卡至少 `h:4`**，否则数字会被裁掉）；已有看板改布局需写一次性脚本同步；前端 `WidgetRenderer.vue` 的 `.kpi` 用容器查询自适应字号 |
| 扩展图片识别字段 | `app/modules/ai/image_recognize.py` 的 `SYSTEM_PROMPT_IMAGE` + `_normalize()` → 前端 `views/task/ImageTaskDialog.vue` 表单 → 更新 `docs/10 §8.1` 与本文件 |

---

## 9. 更新规则（强制）

1. **任何影响下列内容的变更，必须在同一次提交中更新本文件**：
   - 目录结构 / 新增或删除模块、适配器、看板组件、页面；
   - 接口前缀、表名、模块归属（§3.1）；
   - 公共能力入口（§4）、关键业务规则（§5）；
   - 启动方式、依赖服务、环境变量（§2、§7）；
   - 部署方式、容器、端口（§6）。
2. **同步更新对应的 `docs/` 设计文档**：接口变了→`docs/10`；表变了→`docs/04`；规则变了→`docs/06`/`docs/07`；界面结构变了→`docs/11`；部署变了→`docs/13`。
3. **`docs/dev/UNIT-*.md`** 记录各开发单元的详细交付与遗留项；单元完成后必须填完。
4. 本文件保持"**当前事实**"，不写历史过程；变更原因写进提交信息或 `docs/dev/`。
5. 若发现本文件与实际代码不一致，**以代码为准并立即修正本文件**（不要放着过期）。
