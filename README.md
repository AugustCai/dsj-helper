# 运维支撑平台（dsj-helper）

面向大数据平台运维团队的**运维支撑平台**：数据资源巡检 → 未更新/数据波动预警 → AI 辅助运维任务闭环 → 可定制可视化看板 → 统一跳转已有运维系统。

- 方案设计文档：[docs/README.md](docs/README.md)（需求分析、架构、数据模型、接口、界面等 17 篇）
- 开发约定与分工：[DEVDOC.md](DEVDOC.md)、[docs/dev/UNIT-README.md](docs/dev/UNIT-README.md)
- 项目结构与更新规则：**[AGENTS.md](AGENTS.md)**

## 快速开始（开发）

```bash
# 1. 依赖服务（Docker）
#    MySQL 8.4 / Redis 复用已有容器：dsj-test-mysql(3306, root/dsj_root_pwd) / dsj-test-redis(6379)
docker exec dsj-test-mysql mysql -uroot -pdsj_root_pwd -e "CREATE DATABASE IF NOT EXISTS dsj_helper DEFAULT CHARSET utf8mb4"

# 2. 后端（Python 3.10+，依赖已装在系统环境）
cd backend
python3 -m app.cli init-db          # 迁移 + 种子（管理员 admin / 见日志或 .env INIT_ADMIN_PASSWORD）
python3 -m uvicorn app.main:app --port 8000 --reload

# 3. 后台 worker（巡检调度/采集/预警）
python3 -m app.worker

# 4. 前端
cd ../web && npm run dev            # http://127.0.0.1:5173
```

## 生产部署

> **不再打离线包（2026-12-07 起）**：`deploy/build-offline.sh` 已停用，仓库不再产出 / 保留 `dist/` 离线安装包，
> 部署直接使用本仓库代码 + `deploy/` 下的 Compose 编排。不要再执行打包脚本，也不要再往仓库或共享目录放打包产物。

```bash
# 服务器
git clone <仓库地址> dsj-helper && cd dsj-helper
cp deploy/.env.example deploy/.env && vi deploy/.env     # DB_* / APP_BASE_URL / HTTP_PORT / SECRET_KEY / MASTER_KEY
docker compose -f deploy/compose.yaml up -d --build      # 或在构建机构建镜像后推送镜像仓库再 pull
```

详见 [docs/13-部署与运维.md](docs/13-部署与运维.md)。
