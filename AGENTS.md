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
- 登录有效期：**access_token 7 天**（`ACCESS_TOKEN_EXPIRE_MINUTES=10080`，refresh 同 7 天）。**前端只保存 access_token、没有静默续期**，原有 120 分钟会让用户每 2 小时被迫重登；调整有效期=只改 `core/config.py` 默认值，不要在前端另写过期逻辑
- 登录安全：新建用户 / 管理员重置密码后 `must_change_password=true`，前端登录后强制跳 `/profile?tab=pwd&redirect=<原目标>` 改密，**改密成功后自动跳回原目标**；**同一用户名在 `CAPTCHA_WINDOW_SECONDS`（默认 10 分钟）内登录失败累计 ≥ `CAPTCHA_TRIGGER_FAILS`（默认 3）次后登录必须带图形验证码**（`GET /auth/captcha` 发 SVG data URI，一次性消费、180s 过期、只存 sha256），失败 ≥ `LOGIN_MAX_FAIL`（5）次锁定 15 分钟。**验证码门禁窗口与锁定窗口解耦**（`login:gate:*`，短窗口），避免"输错一次就要验证码 15 分钟"
  - **验证码失败必须区分原因**：`core/captcha.consume_reason()` 返回 `MISSING/EXPIRED/MISMATCH`，登录接口据此返回**不同错误码**——`CAPTCHA_MISMATCH`（"验证码填写错误"，400）与 `CAPTCHA_EXPIRED`（"已过期或已使用"，400），`detail` 带 `captcha_reason`，前端**不再按单一 `CAPTCHA_INVALID` 判断**（旧码已废弃）。两者最初统一报"错误或已过期"，用户填错时误以为图片过期，反复刷新永远过不去；`tests/test_auth_captcha.py` 守回归
  - **一次性消费 + 数量对不上 = 假性过期**：登录成功后每次都换了新图、但前端拿到的 `captcha_id` 与图不同步时也会报过期。前端约定：① 回车只绑在用户名/密码/验证码**输入框**上（`el-form` 不绑表单级 `keyup.enter`）；② 用户点图换图必须 toast「已更换验证码」；③ 验证码被拒（`detail.need_captcha`）后自动换图；④ 密码错但已填了验证码时也要换图（那张图已被消费）；⑤ **锁定（423）在消费验证码之前返回**，不消费图片
- 前端 401 约定：`http.ts` 只在**请求带了 token** 且非 `/auth/login|refresh|logout` 时按"会话过期"处理（清 token + 跳 `#/login`）；登录接口的 401 正常弹 toast，否则用户看不到"用户名或密码错误"
- 侧边栏约定：分组**手风琴**（任意时刻最多展开一个，`el-menu` 的 `unique-opened`），登录后默认全收起，路由变化时展开项跟随当前页面所在分组；`el-menu-item` **不支持 `#title` 插槽**（仅 `el-sub-menu` 支持），顶层菜单标题必须内联，否则只渲染图标没有文字
- **权限码唯一口径（强制）**：菜单 `perm`、路由 `meta.perm`、页面 `v-has-perm` 用到的码**必须存在于 `backend/app/modules/user/permissions_def.py` 的 `PERMISSIONS`**，否则该菜单/按钮对非管理员**永远不显示**（`auth.has()` 恒为 false）。
  - 前端**不要臆造** `xxx:read` / `xxx:manage` 这类"读权限"码——本系统按**动作**授权：`resource:read`、`inspect:plan`、`alert:ack`、`task:create|edit|share|close`、`board:personal`、`report:view:team|all`、`project:write`、`datasource:write`、`system:config`。
  - 常用映射：巡检计划/采集记录→`inspect:plan`，预警列表→`alert:ack`，我的任务→`task:create`，全部任务→`task:edit`，我的/专项看板→`board:personal`，报告中心→`report:view:team`，专项管理→`project:write`，分类与标签→`system:config`。
  - `tests/test_permission_catalog.py` 会校验"每个权限点都有分组"，**新增菜单/页面时必须同步** ①`PERMISSIONS` ②`ROLE_MATRIX` ③前端引用同一 code。
- 农历显示（docs/17 §3.3）：月历格子**每天都显示完整农历（含月份）**，取后端 `days[].lunar`（如"冬月十三"/"腊月初一"，已处理闰月与正月/冬月/腊月月名），前端**不自行拼月份**；命中节日时格子农历位留空，节日名由 🎉 角标展示。
- 日历请假/值班展示（docs/17 §3.1.1）：**不使用斜纹底纹**，改为 Apple 日历风格**事件条**——`张三 休假一天` / `李四 上午病假` / `王五 值班一天`；待审核加「（待审）」+ 虚线边框；超过 3 条折叠为 `+N`。假别命名：**年假/调休**用"休假"统称，**病假/事假/出差/培训/其他**保留具体假别。实现见 `CalendarView.vue` 的 `cellEvents()`。
- **系统名称统一为「运维支撑平台」**（旧称"数据资源巡检运维平台"已废弃）：页面标题取 `system_config.pref.brand_name`（默认值见 `settings.APP_NAME`、`audit/schemas.PreferencesOut.brand_name`），登录页/分享页/侧栏兜底文案均为「运维支撑平台」
- 详细设计：`docs/`（18 篇，从需求到部署）｜开发约定：`DEVDOC.md`、`docs/dev/`
- **单部门单租户**：只服务一个运维部门，**只有一张部门级运维日历**（管理员与组长维护同一张表，不存在多组口径冲突）
- **运维日历与排班**（本轮新增）：农历重大节日展示 + 法定节假日/调休维护 + 请假审核 + 值班排班 + 资源分类 A/B 角与通讯录，见 `docs/17`

---

## 2. 快速开始

### 2.1 依赖服务（开发）

| 服务 | 说明 |
|------|------|
| MySQL 8.4 | 复用开发机 Docker 容器 `dsj-test-mysql`：`127.0.0.1:3306`，`root / dsj_root_pwd`；系统库 `dsj_helper`；测试库 `dsj_t_b1/b2/b3/it` |
| Redis 7 | 复用容器 `dsj-test-redis`：`127.0.0.1:6379`（无密码，可选，不可用时自动降级） |
| MinIO | **开发机网络拉不到镜像** → 开发/测试使用 `STORAGE_BACKEND=local`（`app/core/storage.py` 的 `LocalFileStore`，接口与 MinIO 一致）；生产用 `S3FileStore` |

#### 2.1.1 数据库归属约定（**强制，违反会污染他人数据**）

> **事故记录（2026-12-05）**：曾把 `dsj_ops`（另一个系统的库，仅因名字含 ops）误判为空库并执行
> `alembic upgrade head`，本系统 52 张表建进他人库。已清理并加入守卫，**绝不允许重演**。

| 库名 | 归属 | 用途 | 允许 DDL/迁移 |
|------|------|------|--------------|
| **`dsj_helper`** | 本系统 | **生产 / 开发系统库（唯一）** | ✅ |
| `dsj_t_it` / `dsj_t_b1..b3` / `dsj_t_*` | 本系统 | 测试库 | ✅ |
| `dsj_ops` | **另一个系统（AI 助手平台）** | **与本系统无关，禁止任何操作** | ❌ |
| `restaurantdb` / `mysql` / `sys` / `information_schema` / `performance_schema` | 他人 / 系统 | — | ❌ |

**规则**：
1. 本系统**只有一个生产/开发库：`dsj_helper`**。`backend/.env` 的 `DB_NAME` 默认就是它。
2. **执行任何 DDL / 迁移 / DROP 前，先确认目标库**。不知道是不是本系统的库 → **默认不是**，先查清再动。
3. 守卫已内置：`app/core/dbguard.py`（`assert_owned_database`），并在 `migrations/env.py` **迁移前强制校验**、
   `python -m app.cli check` 启动自检时提示。连错库时 `alembic` 直接 `[ABORT]`。
4. 确需临时验证库：名字必须带 `dsj_t_` 前缀，或用 `DSJ_ALLOW_TEMP_DB=1` 显式放行（会打印 WARN），**用完立即删除**。
5. **不要用库名推测用途**（`dsj_ops` 不是"运维支撑平台"）。认库只认上表。
6. 新增已知他系统库时，加入 `dbguard.FORBIDDEN_DBS` 并更新本表。

```bash
# 首次：建库（只建本系统的库）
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
python3 -m pytest tests -q                                   # 全量（SQLite 内存库），当前 231 passed / 1 skipped
TEST_DB_NAME=dsj_t_it python3 -m pytest tests -q -m mysql    # 真实 MySQL 用例，当前 17 passed / 1 skipped
```

> **Windows 沙箱注意**：`.pytest-files` / `.pytest_cache` 可能被写权限拦截，跑测试前设
> `STORAGE_LOCAL_DIR=$env:TEMP\dsj-pytest-files`、`PYTHONDONTWRITEBYTECODE=1`、`-p no:cacheprovider`。
> **Python 用 `backend\.venv\Scripts\python.exe`**（系统 `python` 没装依赖）。

**Linux 一致性验证（推荐在交付前跑一次）**：本机已构建 `dsj-helper/pydeps-amd64:3.10`（linux/amd64 Python 3.10 + 全部依赖 + pytest），可在容器里跑同一套测试，消除 macOS 与 Linux 差异：

```bash
docker exec dsj-test-mysql mysql -uroot -pdsj_root_pwd -e "CREATE DATABASE IF NOT EXISTS dsj_t_docker DEFAULT CHARSET utf8mb4"
cd backend && docker run --rm --platform linux/amd64 -v "$PWD":/app -w /app \
  -e DB_HOST=dsj-test-mysql -e DB_NAME=dsj_t_docker -e REDIS_URL= -e STORAGE_BACKEND=local \
  --network dsj-ops-test_default dsj-helper/pydeps-amd64:3.10 \
  sh -c "python -m pytest tests -q; TEST_DB_NAME=dsj_t_docker python -m pytest tests -q -m mysql"
```

> 容器验证库必须用 `dsj_t_` 前缀（如 `dsj_t_docker`），否则 `dbguard` 会拦截迁移（§2.1.1）。

> `tests/conftest.py` 的 MySQL 连接默认取 `DB_HOST`/`DB_PORT` 环境变量（默认 `127.0.0.1:3306`），方便在容器内指向 MySQL 容器名。

测试文件：`test_b3_task_flow.py`（任务/编辑锁/编辑记录）、`test_b3_share.py`（分享/口令/撤销/脱敏）、`test_b3_sample.py`（AI 降级/看板空结构）、`test_b3_image_task.py`（图片识别降级/JSON 解析/建任务挂图）、`test_b2_worker_evaluator.py`（同比波动/学习期/调度 tick）、`test_integration_smoke.py`（简单端到端）、**`test_api_sweep.py`（全接口巡检：33 个只读接口 + 15 类看板组件 + 各模块 CRUD 生命周期，含静态路由不被 `{id}` 抢占等回归用例）**。

**第二轮新增测试（运维日历 / 告警合并 / 异步导入）**：
- `test_ops_calendar.py`（72）农历往返、2026/2027 节日、`effective_hours`、条目优先级、静态路由
- `test_ops_leave_duty.py`（52）跨天时长、半天精度重叠、`is_on_leave`、排班冲突、A/B 角校验、通讯录
- `test_alert_batch.py`（23）批次合并只通知一次、P1 单独升级、四层通知链下探、试运行静默
- `test_importer_async.py`（32）异步导入生命周期、413/429、逐行解析回归
- **`test_ops_api_sweep.py`（8）新模块接口巡检**：日历/请假/值班/通讯录/导入/告警事件/试运行，含静态路由不被 `{id}` 抢占、**管理员请假免审生效 + 已通过单再审核返回 409**、排班生效
- **`test_ai_config_logs.py`（14）AI 配置与调用日志**：温度 0 值落库、旧 provider 值归一、请求体里的温度/max_tokens、Azure/Ollama 的 URL 与鉴权、256M 上限、`call_ai` 写入 prompt/response/token/温度/用户名、失败时记录链路错误、列表与场景字典

> **Windows 沙箱下跑测试**：`$env:TEMP` 目录可能不可写（`PermissionError: WinError 5`），把
> `STORAGE_LOCAL_DIR` 指到工作区内临时目录（如 `D:\...\dsj-helper\.tmp-pytest-files`），跑完删除。

> 前后端联调前先跑 `TEST_DB_NAME=dsj_t_it python3 -m pytest tests/test_api_sweep.py tests/test_ops_api_sweep.py -q`，能覆盖"前端调用了但后端没有 / 后端 500 / 表漏建"这类问题。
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
| `user` | `sys_organization/sys_user/sys_role/sys_permission/sys_role_permission/sys_user_role/sys_refresh_token` | `/auth/*`, `/users*`（含 `POST /users/{id}/reset-password`）, `/roles*`（`POST /roles` 新建自定义角色、`DELETE /roles/{id}` 删自定义角色（内置/在用 → 409）、`GET/PUT /roles/{id}/permissions`）, `/orgs*` |
| `datasource` | `ds_datasource` | `/datasources*` |
| `resource` | `resource_category/tag/resource/resource_owner/resource_tag` | `/resources*`, `/categories*`, `/tags*` |
| `project` | `project/project_member/project_resource` | `/projects*` |
| `applink` | `app_link` | `/app-links*` |
| `audit` | `audit_log`, `system_config`（含 `/system/preferences`） | `/audit-logs`, `/system/preferences`；写审计统一调用 `audit.service.record()` |
| `inspect` | `inspect_plan/inspect_job/inspect_snapshot/resource_daily_metric/resource_state_event` | `/inspect/*`, `/resources/{id}/timeline|series|partitions|check-now` |
| `alert` | `alert_rule_template/alert_rule/alert/alert_event/alert_event_batch/notify_log/sys_heartbeat` | `/alerts*`, `/alert-events/*`, `/alert-rules/*` |
| `notify` | `sys_notify_config`（渠道配置，模型在 `notify/channels.py`，已登记到 `base_import`）+ 复用 `notify_log` | `/notifications*`, `/system/notify-config` |
| `ops` | `ops_calendar/ops_holiday_import/ops_leave_request/ops_duty_shift/category_owner` | `/calendar*`, `/leaves*`, `/duty-shifts*`, `/directory*`, `/categories/{id}/owners`（值班**整天无班次**，无 `/duty-config`）<br>**公共函数**（供 alert 通知链）：`leave_service.is_on_leave(uid, at=None, db=None)`、`duty_service.on_duty_user_ids(day=None, db=None)`、`directory_service.owner_chain(resource_id, *, db=None, day=None)` |
| `importer` | `import_job` | `/imports*`（异步导入：台账 500MB / 节假日） |
| `task` | `task/task_alert/task_version/task_member/task_edit_lock/task_edit_log/task_comment/task_activity/task_share/task_template` | `/tasks*`（含 `/tasks/recognize-image`、`/tasks/from-image`）, `/shares/{id}`, `/task-templates`, `/public/shares/*` |
| `ai` | `ai_call_log` | `/system/ai-config`（GET/PUT/`POST test`）、`/system/ai-logs`（含 `/stats`、`/scenes`、`/{id}` 详情）、`/tasks/{id}/ai/*` |
| `file` | `file_object` | `/files*` |
| `report` | `report` | `/reports*` |
| `dashboard` | `board/board_widget` | `/boards*`, `/home/*` |

> 新增模块：在 `app/modules/<name>/` 实现 4 件套 → 在 `app/modules/registry.py` 注册 → 在 `app/db/base_import.py` 的 `_MODELS` 登记 → 写 Alembic 迁移 → **更新本文件**。

---

## 4. 公共能力（不要重复实现）

### 4.0 三条前端强制约定（2026-12-06 新增，违反会导致功能残缺）

> 背景：本轮发现三类系统性问题——① 图片识别建任务多图布局拥挤；② ABC 更新模式、P1P2P3 优先级等术语在界面上没有任何解释，新用户看不懂；③ 工作台 KPI 卡片因内容行数不同而高低不齐；④ **新增权限点没有进入角色权限配置**（前端另写了一份权限目录，与后端大面积不一致）。

| # | 约定 | 做法 |
|---|------|------|
| **F1 术语必须自解释** | 界面上出现**字母/代码/缩写**（`A/B/C` 更新模式、`P1/P2/P3` 优先级、`auto/exact/estimate` 计数策略、`SELF/TEAM/ALL`、`NO_UPDATE` 等）时，**必须同时给出中文名称 + 一句话说明**，不得只显示代号 | 术语元数据统一放 `web/src/utils/constants.ts`（如 `UPDATE_MODES[].detail`、`SEVERITY_OPTIONS[].help`、`SEVERITY_HELP`、`COUNT_STRATEGIES[].help`）；下拉用 `.opt-row/.opt-help` 双列，表单项用 `.term-hint`；**新增任何代号枚举必须在这里同时补中文与说明** |
| **F2 卡片必须对齐** | 同一排的卡片（KPI 卡、指标卡、统计卡）**内容行数不同也必须等高、文字基线对齐** | 复用 `.kpi-card` / `StatCard.vue` 的等高样式（已内置 `height:100% + space-between + 最小行高`）；容器加 `align-items: stretch`；**不要自己另写一套卡片** |
| **F3 新增页面/权限必须进权限体系** | **任何新增页面、菜单、按钮级功能，都必须同时定义权限点并接入角色权限矩阵**，否则"配不了权限" | ① 后端 `app/modules/user/permissions_def.py` 的 `PERMISSIONS` 加权限点（**必须带 `group`**）；② 加入 `ROLE_MATRIX` 对应角色；③ 路由 `meta.perm` / 菜单 `perm` 用同一 code；④ 前端**不得硬编码权限目录**——权限矩阵从 `GET /roles/permissions` 拉取（`groupPermissions()` 分组渲染）。⑤ `tests/test_permission_catalog.py` 会校验"每个权限点都有分组且接口能返回"，新增权限点漏了会红 |

### 4.1 后端 `app/core/`

| 文件 | 能力 |
|------|------|
| `config.py` | `settings`（全部配置项集中定义；`database_url` 属性） |
| `dbguard.py` | **库名白名单守卫**：`assert_owned_database(name, operation=)` / `is_owned_database(name)` / `FORBIDDEN_DBS`。**执行任何 DDL/迁移前必须校验目标库**（§2.1.1 事故后强制） |
| `errors.py` | `AppError / not_found / forbidden / unauthorized / validation_error / conflict / not_implemented`；全局 handler 输出 `{code,message,detail,trace_id}` |
| `security.py` | bcrypt 密码、JWT（access/refresh）、Fernet 凭据加解密、分享 token、`mask_secret/sha256_text` |
| `permissions.py` | `CurrentUser`、`get_current_user`、`require_perm`、`require_admin`、数据范围 `apply_resource_scope / visible_resource_ids_subquery / team_user_ids`（SELF/TEAM/ALL） |
| `pagination.py` | `parse_page / apply_sort / make_page`；列表统一返回 `{items,total,page,page_size,pages}` |
| `timeutil.py` | 全系统 UTC 存储、`as_iso()` 输出 ISO8601 Z、`today_local()` 按北京时间算自然日 |
| `storage.py` | `get_store()`（Local / S3-MinIO 同接口：put/get/exists/delete/presigned_url）、`validate_upload`、**`put_stream(fp,...)` / `open_stream(key)`（流式，禁止整体读入内存）** |
| `cache.py` | Redis 优先、自动降级进程内 TTL；`get_json/set_json/delete/incr_window` |
| `captcha.py` | 图形验证码：`issue()`（零依赖 SVG 点阵渲染，**不引 Pillow/字体**）、`to_data_uri()`、`consume()`（一次性、常量时间比较）、**`consume_reason()`（区分 `MISSING/EXPIRED/MISMATCH`，供登录接口给出准确提示）**；答案只存 sha256 |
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
   - **绝不写数据源（硬承诺）**：所有发往源库的 SQL 必须过 `app/adapters/base.py:assert_readonly_sql()`（首关键字 SELECT/SHOW/DESC、禁 `;`、禁写/DDL/`INTO OUTFILE|DUMPFILE`/`FOR UPDATE`/`SET SESSION` 等关键字，先剔除字面量与注释），`probe()` 组装出的业务 SQL 在执行前会再校验一遍（只读会话设置语句在 `_execute` 内部、不经该闸门）；`dialect_json.templates` 模板覆盖同样受限（占位符白名单 `{table}{table_full}{schema}{col}{raw_col}{count_expr}`）；数据源配置项 `readonly`（默认 1）决定会话是否强制只读，**但只影响会话、绝不影响闸门**：关闭只读账号也照样过 `assert_readonly_sql()`。**任何新增方言或执行入口都必须调用该闸门**，回归用例 `tests/test_adapter_readonly.py`。
3. **更新模式 A/B/C**：A 只记最近更新时间；B 记每日增量；C 记每次增量 + 全表量 + 轨迹 + 分区差异。
4. **预警口径 = 同比**：`ratio = 本期/上期`，`<=deviation_factor_low` 骤降 / `>=deviation_factor_high` 激增，且绝对变化 `>= min_abs_rows`；上期缺失/为 0 回退滚动基线；学习期不告警；同源同类同日只保留一条 open（`dedup_key`）。
5. **任务协作 = 一人编辑多人查看**：`task_edit_lock`（心跳 30s、TTL 90s、可请求移交）；**每次保存（自动保存与手动）都写 `task_edit_log`**（操作人/时间/±行数/摘要/unified diff），并同步审计摘要。
6. **分享免登录但受限**：token 只存 sha256；默认 7 天、脱敏、水印、禁下载；可口令、可撤销；`/api/v1/public/shares/*` 不返回任何内部数据源地址。
7. **AI 必须可降级**：`AI_ENABLED=false` 或接口失败时，用 Jinja2 模板 + 事实字段生成初稿（`degraded=true`），不得阻塞业务。
   - **Provider 字段口径**：`ai.config.provider` 取值 `openai / deepseek / azure / ollama`，只影响 URL 与鉴权头，协议一律 OpenAI 兼容；旧值 `openai_compat` / `custom_http` 由 `provider.normalize_provider()` 自动归一为 `openai`（前端下拉以后端 `provider_options` 为准，不要另写一套码值）。
   - **温度只有一处口径**：`ai.config.temperature`（0~2）。业务调用 `call_ai(..., temperature=None)` 一律沿用配置值，**禁止在 service/识别代码里写死 0.1/0.3**；只有确实需要固定低温度的场景才显式传值。
   - **最大输出长度**：`ai.config.max_tokens`，上限 **256M tokens**（`provider.MAX_MAX_TOKENS`），AI 配置页支持 `32K` / `1M` 输入（1024 进制，`AiView.vue` 的 `parseTokensInput`）。
   - **保存后必须清熔断**：`PUT /system/ai-config` 改动 enabled/base_url/api_key 后调用 `clear_caches()`，否则改了配置仍按旧的熔断状态降级。
   - **调用审计**：`ai_call_log` 记 prompt（剥内联图片 base64、截断 2 万字符）/response（截断 1.2 万）/duration_ms/temperature/max_tokens/user_name；token 优先取响应 `usage`，缺失时按字符估算并置 `tokens_estimated`。列表接口只返回 `*_preview`，全文走 `GET /system/ai-logs/{id}`。
8. **外部系统只做跳转**：`app_link.url` 是管理员配置的固定地址，仅允许 http/https，**不做任何参数替换、不内嵌 iframe**。
9. **不使用 HTTPS**：Nginx 只监听 80；页面资源全部本地化（禁止引外部 CDN）。
10. **图片识别建任务**：`POST /tasks/recognize-image`（图片→结构化信息，不落库）→ 前端表单可人工修正 → `POST /tasks/from-image` 落库。识别走 OpenAI 兼容 Vision（`profiles.image_recognize` 可单独指定模型）；**AI 不可用时返回空表单并提示手工填写，绝不编造聊天内容**；`ai_polish` 失败降级为 `build_task_content` 模板渲染；原图挂到任务并在正文追加「问题反馈截图」。
11. **告警合并（防刷屏）**：`alert_event_batch`（数据源 + 类别 + 时间窗）→ `alert`（单资源）。**同一批次窗口内只通知一次**，后到的预警只挂批次不再通知；`CHECK_FAILED` 默认不合并。列表默认按事件折叠（docs/06 §4.0）。
12. **通知接收人 = 动态四层链**：资源级负责人(primary→secondary) → 分类 A 角 → 分类 B 角 → 当天值班人 → 组长/管理员；每层跳过**休假中**与**禁用**账号；解析结果快照到 `alert.notify_targets`，详情页必须显示"通知谁 + 命中哪层 + 为什么"（docs/06 §5.2）。
13. **日历是判定输入，不只是展示**：节假日按条目 `effect`（skip/degrade/none）处理；**未更新判定用"有效时长"**（扣除假期与维护窗口，`effective_hours()`）；月结日按 `threshold_factor` 放宽波动阈值；假期后生成「假期异常汇总」（docs/06 §6 / docs/17）。
14. **采集频率分档，且与期望更新间隔分离**：档位 `high/standard/normal/daily` 映射 cron（`system_config: collect.tiers`），三层优先级 = 资源级 cron > 资源档位 > 分类默认档；**采集频率 ≠ 期望更新间隔**，两者独立配置（docs/05 §5.1/§5.2）。
15. **大文件上传必须流式**：图片/截图 ≤20MB、台账导入 ≤500MB；**禁止整体读进内存**（`put(data: bytes)` 与 `list(ws.iter_rows())` 都要改），导入走**异步任务**（`import_job` + 轮询进度），**全局并发 1**；Nginx `client_max_body_size` 必须 ≥510m（docs/10 §14、docs/13 §4.1）。
16. **试运行模式**：全局"只记录不通知"开关，开启期间预警照常记录但**全渠道静默**，顶栏常驻黄色横幅；只能手动关闭，关闭不补发（docs/06 §9）。
17. **请假审批口径**（docs/17 §4.3）：**不能代他人请假**（`user_id` 必须等于本人，否则 403）。
    - **免审直接生效**：**组长**与**系统管理员**提交即 `approved`、`approver_id` 记本人、不进任何人的「待我审核」——否则会出现无人可审的挂起单。
    - **普通组员**提交 → `pending` → 本组组长（或管理员）审批。
    - **自审**：管理员 / 本组组长**可以**审自己的单（`_may_self_review()`，防挂起）；**普通组员不能自审**（403，防越权）。
    - 组长身份用 `leave_service.user_is_leader_of(db, user_id, org_id)`（org.leader_id 判定），**不要用角色码判断**（角色可改、组织归属才是审批链依据）。
    - 非 `pending` 状态再审核 → **409**，不会静默成功。
    - 审批通知链接必须是 `/ops/leaves?leave_id={id}`（列表页 + 自动定位）；**写成 `/ops/leaves/{id}` 会 404**（前端无该详情路由）。

---

## 6. 部署（内网离线）

### 6.1 一键打包（在可联网的构建机执行）

```bash
./deploy/build-offline.sh 1.0.0     # → dist/dsj-helper-offline-1.0.0.tar.gz（约 110MB，含 api/web 两个镜像）
```

产物结构：

```
dsj-helper-offline-1.0.0/
├── images/dsj-helper-1.0.0.tar   # dsj-helper/api:1.0.0（355MB 解压）+ dsj-helper/web:1.0.0，仅 linux/amd64
├── compose.yaml                  # api / worker / web 三个容器
├── .env.example                  # 配置模板（VERSION 已自动写成本次版本）
├── install.sh upgrade.sh backup.sh restore.sh nginx.conf
├── BUILD-INFO.txt                # 版本 / 代码 commit / 构建时间 / 目标平台
└── README.md                     # 部署手册
```

- 构建走国内镜像加速（`PIP_INDEX_URL`、`NPM_REGISTRY` 可用 --build-arg 覆盖）；
- 若能联网，用 `bash deploy/build-offline.sh` 会自动下载 `backend/wheels/`（linux-amd64 + py3.11）实现**镜像内完全离线安装依赖**；下载失败可 `SKIP_WHEELS=1` 跳过（镜像内直接 pip 安装）；
- 导出镜像用 `docker save --platform linux/amd64`，避免 ARM 构建机产物在 x86 服务器 import 报错。**构建机是 ARM（如 Apple Silicon）时 Docker 不允许直接构建 amd64 进本地镜像库**（`docker build --platform` 会报 `USE_CONTAINER`），需改用 `docker buildx build --load` 或 x86 构建机；
- 打包脚本会自检：镜像依赖可导入、脚本语法合法、`.env.example` 版本号一致；**前端镜像构建期执行 `nginx -t`**，Nginx 配置错误在打包阶段就失败，不会带病出厂；
- 版本核对：`cat BUILD-INFO.txt` / `curl http://<IP>:<端口>/build-info.txt` / `docker compose exec api printenv APP_BUILD_INFO`。

### 6.2 内网部署

```bash
tar xzf dsj-helper-offline-1.0.0.tar.gz && cd dsj-helper-offline-1.0.0
docker load -i images/dsj-helper-1.0.0.tar
cp .env.example .env && vi .env      # 填 DB_* / APP_BASE_URL / HTTP_PORT；密码含 @ : # 等特殊字符时用引号包裹
./install.sh
```

- 容器：`dsj-api`（8000，启动时自动 `alembic upgrade head` → `python -m app.cli seed` → 起服务）/ `dsj-worker`（巡检调度、采集、预警评估、清理）/ `dsj-web`（Nginx:80，前端 + `/api` 反代）
- **启动命令（必须保持）**：`compose.yaml` 里 api 的 command 是
  `alembic -c migrations/alembic.ini upgrade head && python -m app.cli seed && uvicorn app.main:app ...`。
  **少了 `seed` 这一步，`sys_permission` / `sys_role` / `sys_role_permission` 会全空**（只剩表结构）：
  权限矩阵里勾选保存报"未知权限点"422、所有非管理员没有任何权限、可能连管理员都进不去。
  **只执行 alembic 迁移 ≠ 数据就绪**——迁移只建表，内置数据（权限点/内置角色/角色权限矩阵/管理员/模板/节假日）全部来自 `seed`。
  `seed` 幂等且**只增不删**，重复启动 / 升级重跑都安全，不会覆盖页面上手工调过的授权。改启动命令时必须同步本条。
- **升级后必核**：`docker compose -f deploy/compose.yaml exec -T api python -c "...count sys_permission/sys_role..."` 依次为 **34 / 3 / 76**；
  若是低版本（无自动 seed）升级上来的空库，手工补一次 `docker compose exec -T api python -m app.cli seed`（可重跑）。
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
| `ACCESS_TOKEN_EXPIRE_MINUTES` / `REFRESH_TOKEN_EXPIRE_DAYS` | 登录有效期（默认 10080 分钟 = 7 天 / 7 天）；前端不续期，到期即需重登 |
| `AI_ENABLED/AI_PROVIDER/AI_BASE_URL/AI_API_KEY/AI_MODEL` | OpenAI 兼容接口；`AI_PROVIDER` 取 `openai/deepseek/azure/ollama`（只影响 URL 与鉴权头）；图片识别需 **支持 vision 的模型**，可在 AI 配置页 `profiles.image_recognize` 单独指定 |
| `AI_MAX_TOKENS` / `AI_TEMPERATURE` | 最大输出长度默认值（上限 256M）/ 温度默认值（0~2）；**页面保存的值优先**，env 只是兜底 |
| `COLLECTOR_*` / `RETENTION_*` / `SCHEDULER_TICK_SECONDS` | 采集并发与超时、数据保留、调度周期 |
| `MAX_IMAGE_BYTES` / `MAX_IMPORT_BYTES` / `IMPORT_CONCURRENCY` | 图片上限（默认 20MB）/ 导入上限（默认 500MB）/ 导入并发（必须为 1） |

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
| 改日历判定（节假日/月结/请假/值班） | `ops` 模块（`calendar/service.py` 的 `effective_hours` / `is_holiday`）+ `alert/engine.py` 调用点 + `docs/17` + 本文件 §5.13 |
| 改通知接收人 | `alert/service.py:_notify_recipients`（四层链）+ `ops` 的休假/值班缓存 + `docs/06 §5.2` + 本文件 §5.12 |
| 改 Nginx 或上传上限 | `deploy/nginx.conf` 的 `client_max_body_size` + `core/config.py` 的 `MAX_IMAGE_BYTES/MAX_IMPORT_BYTES` + `docs/13 §4.1` |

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
