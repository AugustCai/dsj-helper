# 子智能体总览与分工（root 维护）

> 所有子智能体先读：`DEVDOC.md`（约定）、`docs/dev/DOMAIN-MAP.md`（模块→文件→表→owner）、`docs/`（设计文档）。
> **开始工作前先创建自己的 unit 文档** `docs/dev/UNIT-<unit>.md`，结束时填完"交付说明"。

## 0. 已就绪的环境与公共代码（不要再改）

| 项 | 状态 |
|----|------|
| 后端依赖 | 已装在系统 Python 3.10（`python3 -c "import fastapi,sqlalchemy,psycopg2,pymysql,jwt,bcrypt,apscheduler,redis,minio,alembic,croniter,freezegun,pytest"` 全部可导入）。**不要再 pip install**（网络极慢，会卡住） |
| 前端依赖 | `web/node_modules` 已装好（Vue3.5 / ElementPlus2.14 / ECharts6 / Vite6 / md-editor-v3 7 / vue-grid-layout 2.4）。**不要再 npm install** |
| MySQL | Docker `dsj-test-mysql`（8.4），`127.0.0.1:3306` root/`dsj_root_pwd`；系统库 `dsj_helper`，测试库 `dsj_t_b1/b2/b3/it` 已建 |
| Redis | Docker `dsj-test-redis`，`127.0.0.1:6379` 无密码 |
| MinIO | **本机无法拉取镜像** → 用 `STORAGE_BACKEND=local`（`app/core/storage.py` 的 `LocalFileStore`，接口与 MinIO 完全一致） |
| 前端启动 | `cd web && npm run dev`（Vite 代理 `/api` → `127.0.0.1:8000`） |
| 后端启动 | `cd backend && python3 -m uvicorn app.main:app --port 8000 --reload` |

## 1. 已提供的公共能力（直接 import，有问题找 root，不要自己另起一套）

```
app/core/config.py       settings（含所有配置项，见文件）
app/core/errors.py       AppError / not_found / forbidden / validation_error / conflict / unauthorized
app/core/pagination.py   parse_page / apply_sort / make_page / PageParams
app/core/timeutil.py     now_utc / as_iso / today_local / local_date_of / local_day_start_utc
app/core/security.py     hash_password / verify_password / create_access_token / create_refresh_token /
                         decode_token / encrypt_secret / decrypt_secret / mask_secret / new_share_token / sha256_text
app/core/permissions.py  CurrentUser / get_current_user / require_perm / require_admin /
                         apply_resource_scope / visible_resource_ids_subquery / team_user_ids
app/core/storage.py      get_store().put/get/exists/delete ；validate_upload()
app/core/cache.py        get_json / set_json / delete / incr_window
app/core/logging.py      get_logger
app/core/ids.py          next_no(db, Model, Model.col, 'ALT') → ALT-20261203-0001
app/core/textdiff.py     diff_stats / unified_diff / make_summary（编辑记录用）
app/db/base.py           Base / PkMixin / TimestampMixin
app/db/session.py        get_db / SessionLocal / session_scope / engine
app/main.py              已注册全局错误处理、trace、CORS、/api/v1/healthz、模块路由（app/modules/registry.py）
app/modules/registry.py  模块路由注册表（已有全部模块占位；模块未实现会自动跳过）
backend/tests/conftest.py  pytest fixtures：sqlite_engine / db / mysql_engine / mysql_db / client
```

## 2. 前端已就绪的骨架（owner: frontend-1 统一维护，其他人只在自己的 views/* 里写）

- `src/router/index.ts`（含 `menuTree` 菜单与全部路由，路由指向的 view 文件即各自交付文件）
- `src/layouts/DefaultLayout.vue`（侧边栏 + 顶栏 + 应用下拉 + 通知）
- `src/api/http.ts`（axios 封装：get/post/put/del、401 跳登录、错误 toast、`PageResult<T>`）
- `src/stores/auth.ts`（token/me/permissions/isAdmin/data_scope）、`src/directives/permission.ts`（`v-has-perm`）
- `src/utils/format.ts`（fmtTime/fmtNumber/fmtCompact/pct）、`src/utils/constants.ts`（枚举与 labelOf/typeOf）
- 组件：`components/common/{PageContainer,StateTag,EmptyState,DeltaNumber,RelativeTime}.vue`、`components/charts/EChart.vue`、`components/markdown/MarkdownView.vue`
- 样式：`styles/tokens.scss` + `styles/index.scss`（`.page/.card/.toolbar/.card-title` 等类已定义，页面直接用）

## 3. 分工

### backend-1 · 身份权限 + 数据源 + 资源 + 专项 + 应用导航 + 审计
拥有：`app/modules/user|datasource|resource|project|applink|audit/`，`backend/tests/test_*_b1.py`
表：`sys_organization/sys_user/sys_role/sys_permission/sys_role_permission/sys_user_role/sys_refresh_token`、
`ds_datasource`、`resource_category/tag/resource/resource_owner/resource_tag`、`project/project_member/project_resource`、
`app_link`、`audit_log`
接口（docs/10 §2~§5、§10）：`/auth/*`、`/users*`、`/roles*`、`/orgs*`、`/datasources*`、`/resources*`（含 import/export/batch/check-now 转发）、
`/categories`、`/tags`、`/projects*`、`/app-links*`、`/audit-logs`、`/system/preferences`
**额外必须提供** `app/db/seed.py`：3 个角色 + 权限点 + 管理员账号 +（任务模板/规则模板留给 backend-3）→ 见 UNIT 文档要求
测试库：`dsj_t_b1`

### backend-2 · 采集巡检 + 预警引擎 + 通知
拥有：`app/modules/inspect|alert|notify/`、`app/adapters/`、`app/worker/`（scheduler/runner/evaluator/retention）
表：`inspect_plan/inspect_job/inspect_snapshot/resource_daily_metric/resource_state_event`、
`alert_rule_template/alert_rule/alert/alert_event/notify_log/sys_heartbeat`
接口（docs/10 §6~§7）：`/inspect/plans*`、`/inspect/jobs`、`/inspect/overview`、`/resources/{id}/timeline|series|partitions|check-now`、
`/alerts*`（ack/resolve/silence/to-task 转发给 task 模块）、`/alert-rules/*`（含 simulate）、`/notifications*`、`/system/notify-config`
适配器：MySQL / PostgreSQL(9.2 方言) / Doris / Libra(继承 PG)，详见 docs/05
预警：未更新 + 同比波动 + 采集失败，详见 docs/06
测试库：`dsj_t_b2`

### backend-3 · 任务协作/AI/文件/报告/看板 + 种子模板
拥有：`app/modules/task|ai|file|report|dashboard|system/`、`backend/tests/test_*_b3.py`
表：`task/task_alert/task_version/task_member/task_edit_lock/task_edit_log/task_comment/task_activity/task_share/task_template`、
`ai_call_log`、`file_object`、`report`、`board/board_widget`
接口（docs/10 §8~§10）：`/tasks*`（含 lock/autosave/versions/edit-logs/comments/members/shares/ai/*）、`/files*`、
`/public/shares/*`（免登录）、`/reports*`、`/boards*`（含 widget-types / widgets/query）、`/home/overview|trend`、
`/task-templates`、`/system/ai-config`、`/system/ai-logs`
测试库：`dsj_t_b3`

### frontend-1 · 骨架 + 工作台 + 资源 + 系统管理页面
`views/workbench/`、`views/resource/`、`views/system/{UserView,OrgView,DatasourceView,CategoryView,NotifyView,AiView,AuditView,PreferenceView}.vue`、`views/ProfileView.vue`
可修改骨架文件（其他前端只在 views 里写）

### frontend-2 · 预警 + 任务（含 MD 编辑器、分享、编辑记录）+ 报告
`views/alert/`、`views/task/`、`views/share/`、`views/report/`、`views/project/`

### frontend-3 · 看板（个人/专项/全体）+ 应用导航
`views/board/`、`views/applink/`、`components/board/`

### integration（最后启动）
端到端联调、种子数据联调、`AGENTS.md` 由 root 写；你负责：跑通全部 pytest + `npm run build` + 用真实 MySQL 起后端并 curl 冒烟，输出 `docs/dev/UNIT-integration.md`

## 4. 协作规则

1. **只改自己的文件**；需要别人改动 → 在 `docs/dev/UNIT-<unit>.md` 的"需要他人配合"写清楚，并给 root 发消息。
2. 后端跨模块只读模型（`from app.modules.x.models import Y`），写操作必须调用对方 `service`。
3. 前端视图只调用 `/api/v1/...` 接口，接口形状以 docs/10 为准；后端若偏离，在后端 UNIT 文档里说明并在 root 汇总时统一。
4. 每个 unit 结束时：`python3 -m compileall app` 通过 + 自己的 pytest 通过 + `npm run build` 通过（前端）。
5. 不要 `git commit`、不要改 `docs/*.md`（只写 `docs/dev/`）。
