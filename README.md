# 运维支撑平台（dsj-helper）

面向大数据平台运维团队的**运维支撑平台**：数据资源巡检 → 未更新/数据波动预警 → AI 辅助运维任务闭环 → 可定制可视化看板 → 统一跳转已有运维系统。

- 任务按**必选的任务分类**（运维 8 类 + 专项 4 类）组织：建单选分类即自动铺入正文模板（≤60 行 / 变量 ≤5），分类支持一句话 AI 生成模板；详见 [docs/22](docs/22-任务分类改造方案.md)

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

## 生产部署（内网离线）

```bash
# 构建机
./deploy/build-offline.sh 1.0.0                  # 产出 dist/dsj-helper-offline-1.0.0.tgz
# 内网服务器
tar xzf dsj-helper-offline-1.0.0.tgz && cd dsj-helper-offline-1.0.0 && docker load -i images/*.tar
cd deploy && ./install.sh
```

详见 [docs/13-部署与运维.md](docs/13-部署与运维.md)。
