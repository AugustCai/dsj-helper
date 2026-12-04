# 开发约定（所有人必读，尤其子智能体）

> 本文件是**开发阶段的约定与边界**。项目根目录的 `AGENTS.md` 是交付期的项目说明（结构与更新规则）。
> 全局设计文档在 `../docs/`（17 篇），**以文档为准**；如实现与文档冲突，先按本文约定处理并在交付说明里注明。

## 1. 目录与所有权

```
dsj-helper/
├── docs/                  # 方案文档（只读，除 root 外不要改）
├── backend/
│   ├── app/
│   │   ├── main.py        # [root] FastAPI 入口
│   │   ├── core/          # [root] 配置/安全/权限/错误/分页/日志/加密
│   │   ├── db/            # [root] Base、Session、种子数据
│   │   ├── modules/       # [各 owner] 业务模块：router+service+model+schema
│   │   ├── adapters/      # [backend-1] 数据源适配器 SPI
│   │   ├── worker/        # [backend-2] 调度/采集/预警/报告/清理
│   │   └── cli/           # [root] 命令行（create-admin、seed 等）
│   ├── migrations/        # [root] Alembic（直接写 SQL 迁移脚本）
│   ├── tests/             # [各 owner] pytest
│   └── requirements*.txt
├── web/                   # [frontend-1..3] Vue3 + Vite + Element Plus
├── deploy/                # [root] Dockerfile、compose、离线安装脚本
└── AGENTS.md              # [root] 交付说明
```

**只改自己拥有的文件**。需要别人文件的改动 → 在 `docs/dev/UNIT-<unit>.md` 里写明"需要 XXX 修改 YYY"，不要直接改。

## 2. 后端技术栈与硬性约定

- Python 3.10（开发） / 3.11（镜像）；FastAPI + SQLAlchemy 2.0 **同步** Session（PyMySQL 连系统库）。
- 依赖已装在 `/tmp/.venv-dsj`（pip 下载很慢，**不要再 pip install**；缺包告诉 root）。
- 配置：`app.core.config.Settings`（pydantic-settings，读 `.env` / 环境变量）。
- DB：`app.db.session.SessionLocal` + FastAPI 依赖 `get_db`。**表前缀**：系统表 `sys_`，其余按文档（如 `ds_datasource`）。
- 错误：抛 `app.core.errors.AppError(code, message, status)`，全局 handler 输出 `{code,message,detail,trace_id}`。
- 分页：`app.core.pagination`（`page`/`page_size`/`sort`）→ `{items,total,page,page_size}`。
- 时间：DB 存 UTC（`DateTime` naive UTC），接口输出 ISO8601 带 Z；业务"自然日"用 `Asia/Shanghai`（`app.core.timeutil`）。
- 鉴权：`Authorization: Bearer <jwt>`；依赖 `Depends(require_perm("resource:read"))`；数据范围在 repository 层 `apply_scope(query, current_user)`。
- **全部 SQL 参数化**；标识符（库/表/列名）拼接前必须过 `quote_ident()` 校验白名单字符。
- 每个模块必须提供 `service` 层函数，便于 worker 复用；router 只做参数校验与鉴权。

## 3. 数据库

- 开发/测试使用 **Docker `dsj-test-mysql`（MySQL 8.4）**，连接：`127.0.0.1:3306`，用户 `root` / 密码 `dsj_root_pwd`。
- **注意：MySQL 容器必须监听 0.0.0.0**，若 `docker exec` 新建库后在宿主机连不上，先 `docker port dsj-test-mysql` 确认端口映射。
- **每个子智能体使用独立库，避免互相覆盖**：
  - backend-1：`dsj_t_b1`
  - backend-2：`dsj_t_b2`
  - backend-3：`dsj_t_b3`
  - integration：`dsj_t_it`
  - 建库命令：`docker exec dsj-test-mysql mysql -uroot -pdsj_root_pwd -e "CREATE DATABASE IF NOT EXISTS xxx DEFAULT CHARSET utf8mb4"`
- 集成测试/运行时用 DB=MySQL；**单元测试允许 SQLite 内存库**（注意：不要用 MySQL 专有函数，JSON 字段用 SQLAlchemy `JSON` 类型）。
- 开发环境 Redis：`127.0.0.1:6379`（无密码）。
- **MinIO**：本机 Docker Hub 拉不到镜像（网络受限）。开发/测试使用 **`StubFileStore`**（本地文件系统，实现与 MinIO 相同的 `FileStore` 接口，行为等价：put/get/presign/delete）；生产用 MinIO 实现（`app/core/storage.py` 中 `S3FileStore`，未在本地验证，代码评审即可）。**不要让测试依赖真实 MinIO**。
- **迁移**：root 维护一个"全量建表"迁移 `migrations/versions/0001_initial.py`（用 `op.create_table` 或 `op.execute(DDL)`）。你在测试里可以用 `Base.metadata.create_all()`，但**新增列/表时必须追加 Alembic 迁移脚本**并在交付说明写清楚。

## 4. API 前缀

所有接口 `/api/v1/...`；公开接口 `/api/v1/public/...`；健康检查 `/api/v1/healthz`（无需登录）。

## 5. 前端约定

- Vue 3.5 + `<script setup lang="ts">`、Vite、Element Plus（**按需自动导入** unplugin-vue-components / unplugin-auto-import）、Pinia、Vue Router 4、ECharts、dayjs。
- 目录：`src/api`（按模块一个文件）、`src/stores`、`src/layouts`、`src/views/<模块>`、`src/components`、`src/styles`。
- 统一请求封装 `src/api/http.ts`：自动带 token、401 跳登录、统一错误 toast。
- 权限：`v-has-perm="'resource:write'"` 指令 + `router` 动态菜单（按 `me.permissions` 过滤）。
- 设计规范严格按 `docs/11-前端界面设计.md`：主色 `#2F6BFF`、背景 `#F5F7FA`、卡片圆角 8、正文 13px。
- 组件：Element Plus 的 `ElTable/ElForm/ElDrawer/ElDialog`；图表统一封装 `components/charts/EChart.vue`。
- 本地开发：`npm run dev`（vite proxy `/api` → `http://127.0.0.1:8000`）。

## 6. 交付要求（每个子智能体）

1. 代码可 `python -m compileall` 通过 / `npm run build` 通过；
2. 至少覆盖核心逻辑的 pytest（后端）或可运行的页面（前端）；
3. 在 `docs/dev/UNIT-<unit>.md` 写：已实现接口清单、未完成/已知问题、需要他人配合的点、如何本地跑；
4. 不要修改他人文件；不要 `git commit`；不要改 `docs/*.md`（除 `docs/dev/`）。
