# UNIT-integration · 联调与验收（root）

> 日期：2026-12-04 ｜ 环境：macOS + Docker（`dsj-test-mysql` 8.4 / `dsj-test-redis` 7.4）+ Python 3.10 + Node 20

## 1. 环境行为记录（影响后续开发）

| 现象 | 结论 / 处理 |
|------|-------------|
| `pip install` 到系统 Python 极慢且部分包（pydantic/sqlalchemy/cryptography 等）走镜像一直挂起 | 已安装成功；**离线 wheel 未拿到**；`backend/wheels/` 未生成，`deploy/build-offline.sh` 需在可联网构建机补 wheel |
| Docker Hub 拉不到 `minio/minio`、`python:3.10-slim` | 开发/测试统一用 `STORAGE_BACKEND=local`；生产镜像构建在有网构建机执行 |
| npm 默认 registry 指向 `r.cnpmjs.org`（证书过期） | 本机用 `--registry=https://registry.npmjs.org/` 安装成功；**交付机需配内网 npm 源** |
| Vite 8 需要 Node 20.19+ / 22.12+ | 已降级为 **Vite 6.3.5 + @vitejs/plugin-vue 5.2.4 + vue-tsc 2.2**（Node 20.9 可用） |
| FastAPI 新版要求 Python ≥3.11 | 锁定 **fastapi==0.115.6**（支持 3.10）；生产镜像用 Python 3.11 |
| SQLite 下 `BIGINT` 主键不自增 | 新增 `app/core/dbtypes.py: PK_TYPE`（MySQL=BIGINT，SQLite=INTEGER），全部模型改用 |

## 2. 修复的问题（联调中发现）

1. `file/models.py` 缺 `DateTime` 导入 → 整个 app 无法 import（致命）
2. `datasource/service.py: create_ds` `port` 重复传参 → 新建数据源 500
3. `alert/service.py: template_dict` 对数组形态 `rules_json` 调 `dict()` → 规则模板列表 500
4. `alert/service.py` 未把数组形态模板合并进 spec + `_match_template` 只认 `match_json.update_mode` → 规则永远不生效；已支持"无模式限定的全局模板兜底"
5. `evaluator.py` 在"无资源级规则"时抛 `AttributeError` → 已加 `rule is None` 守卫
6. `permissions.py` 变量遮蔽（perms 集合被覆盖为 int）→ 已修正
7. 全模型主键类型统一（见上表）

## 3. 验证结果

| 项 | 命令 | 结果 |
|----|------|------|
| 后端编译 | `python3 -m compileall app -q` | ✅ |
| 模块注册 | `python3 -c "import app.main; print(app.main._registered)"` | ✅ 14 个模块全部挂载 |
| 单元测试 | `python3 -m pytest tests -q` | ✅ 29 passed |
| MySQL 用例 | `TEST_DB_NAME=dsj_t_it python3 -m pytest tests -q -m mysql` | ✅ 6 passed |
| 全新库迁移 | `DB_NAME=dsj_fresh alembic upgrade head` + `app.cli check` + `seed` | ✅ 45 表，种子齐全 |
| 前端类型 | `npx tsc --noEmit` | ✅ 0 error |
| 前端构建 | `npx vite build` | ✅ |
| 全量 SFC 编译 | `node devcheck.mjs $(find src -name '*.vue')` | ✅ 65/65 |
| 端到端链路 | 真实 MySQL 建表 → 数据源 → 资源 → worker 巡检 → 日指标 → 预警(同比骤降) → 转任务(AI 降级模板) → 编辑锁/自动保存/编辑记录 → 免登录分享 | ✅ |

## 4. 端到端实测记录（手工）

```
巡检：resource 1 (dws_order_daily, 500 行) → 状态 ok，row_count=500，last_update_time 正确
预警：resource 1 今日增量 0 vs 昨日 1,248,000 → ratio 0.00 ≤ 0.3 → P2 VOLUME_ABNORMAL/yoy_dev
转任务：ALT-0001 → TSK-0002，内容含定式章节（一、概述…五、后续改进），AI 关闭时走模板降级
分享：token 生成 → GET /public/shares/{token}（无鉴权）返回 content_html
看板：/home/overview、/home/trend、/boards/widgets/query、/boards/widget-types 全部 200
```

## 5. 遗留 / 后续

- [ ] `backend/wheels/` 离线依赖包需在可联网构建机上生成（`pip download -d wheels -r requirements.txt --platform manylinux2014_x86_64 --only-binary=:all:`）
- [ ] Docker 镜像构建与 `install.sh` 全流程只能在有网构建机与内网服务器验证（本机 Docker Hub 不可用）
- [ ] MinIO 实机验证（当前用 LocalFileStore 等价替换）
- [ ] 真实 Libra / Doris / Kafka 环境联调（本机无环境）
- [ ] 前端浏览器人工点检（构建与编译检查已通过，缺少真实浏览器回归）

## 6. Linux（linux/amd64 容器）一致性验证 —— 2026-12-04 11:18

构建镜像 `dsj-helper/pydeps-amd64:3.10`（`python:3.10-slim` linux/amd64 + requirements + pytest），挂载项目代码、
连接 MySQL 容器（`dsj-test-mysql`，库 `dsj_docker`）运行同一套测试：

```
python -m pytest tests -q            → 29 passed
TEST_DB_NAME=dsj_docker python -m pytest tests -q -m mysql → 6 passed
```

说明：
- 过程中发现 `tests/conftest.py` 的 MySQL 连接写死 `127.0.0.1`，容器内无法访问 → 改为读取 `DB_HOST`/`DB_PORT` 环境变量（默认仍 127.0.0.1:3306，不影响本机）。
- 该镜像可复用：后续任何"疑似环境差异"的问题，优先在容器里复现/验证。
- **仍未验证**：`deploy/Dockerfile.api`（基于 `python:3.11-slim`）的实际构建（本机 Docker Hub 仅能拉到 `python:3.10-slim`），以及 MinIO 实机（镜像拉不到）。
