#!/usr/bin/env bash
# ============================================================
# 在【可联网】的构建机执行：构建镜像 → 导出 → 生成离线部署包
#   产物：dist/dsj-helper-offline-<VERSION>.tar.gz
#   用法：./deploy/build-offline.sh [版本号]        （默认 1.0.0）
# ============================================================
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
VERSION="${1:-1.0.0}"
PKG_NAME="dsj-helper-offline-${VERSION}"
PKG_DIR="dist/${PKG_NAME}"
TAR="dist/${PKG_NAME}.tar.gz"
PLATFORM="${PLATFORM:-linux/amd64}"

step() { echo -e "\n\033[1;34m==> $*\033[0m"; }
die()  { echo -e "\033[0;31m[FAIL]\033[0m $*"; exit 1; }

step "0/6 环境检查"
command -v docker >/dev/null || die "未安装 docker"
docker info >/dev/null 2>&1 || die "docker 未运行"
[ -d web/node_modules ] || echo "提示：web/node_modules 不存在，将使用 Docker 内构建（推荐）"

step "1/6 下载后端依赖 wheel（linux/amd64 + py3.11，用于完全离线安装）"
if [ "${SKIP_WHEELS:-0}" = "1" ]; then
  echo "SKIP_WHEELS=1，跳过 wheel 下载（镜像构建时将联网 pip install）"
else
  bash backend/scripts/download-wheels.sh || die "wheel 下载失败；可设置 SKIP_WHEELS=1 跳过"
fi

step "2/6 构建后端镜像"
docker build --platform "${PLATFORM}" \
  -f deploy/Dockerfile.api \
  -t "dsj-helper/api:${VERSION}" \
  backend

step "3/6 构建前端镜像"
docker build --platform "${PLATFORM}" \
  -f deploy/Dockerfile.web \
  -t "dsj-helper/web:${VERSION}" \
  .

step "4/6 校验镜像可启动"
docker run --rm --platform "${PLATFORM}" "dsj-helper/api:${VERSION}" \
  sh -c "python -c 'import fastapi, sqlalchemy, pymysql, psycopg2, jwt, bcrypt, apscheduler, redis, minio, alembic, openpyxl, jinja2, croniter; print(\"后端依赖 OK\")'"
docker run --rm --platform "${PLATFORM}" "dsj-helper/web:${VERSION}" \
  sh -c "test -f /usr/share/nginx/html/index.html && echo '前端静态文件 OK'"

step "5/6 导出镜像"
rm -rf "${PKG_DIR}" && mkdir -p "${PKG_DIR}/images"
# 跨架构导入修复：--provenance=false 避免导出多平台 manifest list（ARM 构建机导出的包在 x86 服务器 import 会报 unknown/unknown）
docker save --platform "${PLATFORM}" "dsj-helper/api:${VERSION}" "dsj-helper/web:${VERSION}" \
  -o "${PKG_DIR}/images/dsj-helper-${VERSION}.tar"
echo "镜像包大小：$(du -h "${PKG_DIR}/images/dsj-helper-${VERSION}.tar" | cut -f1)"

step "6/6 组装离线包"
cp deploy/compose.yaml deploy/.env.example deploy/nginx.conf \
   deploy/install.sh deploy/upgrade.sh deploy/backup.sh deploy/restore.sh \
   "${PKG_DIR}/"
chmod +x "${PKG_DIR}/"*.sh
# 隐藏文件（.env.example）单独确认一次
[ -f "${PKG_DIR}/.env.example" ] || die "离线包缺少 .env.example"
cp docs/13-部署与运维.md "${PKG_DIR}/部署说明-详细版.md" 2>/dev/null || true
cat > "${PKG_DIR}/README.md" <<MD
# 运维支撑平台 离线部署包 v${VERSION}

## 一、包内容

\`\`\`
dsj-helper-offline-${VERSION}/
├── images/dsj-helper-${VERSION}.tar   # 镜像：dsj-helper/api、dsj-helper/web
├── compose.yaml                       # 服务编排（api / worker / web，共 3 个容器）
├── .env.example                       # 配置模板（复制为 .env 后修改）
├── install.sh                         # 一键安装（推荐）
├── upgrade.sh / backup.sh / restore.sh
└── nginx.conf
\`\`\`

## 二、部署前置条件

| 项 | 要求 |
|----|------|
| 操作系统 | Linux x86_64 |
| Docker | 20.10+，且可用 \`docker compose\`（Compose v2） |
| MySQL | **8.0 / 8.4**（复用已有实例，本包不包含） |
| Redis | 可选（不装则自动降级为进程内缓存） |
| 端口 | 默认 80（可在 .env 改 HTTP_PORT） |
| 资源 | 2 核 4G 起，建议 4 核 8G |

## 三、部署步骤

\`\`\`bash
# 1. 解压
tar xzf dsj-helper-offline-${VERSION}.tar.gz
cd dsj-helper-offline-${VERSION}

# 2. 导入镜像
docker load -i images/dsj-helper-${VERSION}.tar

# 3. 准备数据库（在 MySQL 上执行，由 DBA 完成）
#    CREATE DATABASE dsj_helper DEFAULT CHARSET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
#    CREATE USER 'dsj'@'%' IDENTIFIED BY '<强密码>';
#    GRANT ALL PRIVILEGES ON dsj_helper.* TO 'dsj'@'%';

# 4. 配置并安装
cp .env.example .env
vi .env          # 必改：DB_HOST/DB_USER/DB_PASSWORD、APP_BASE_URL、HTTP_PORT
./install.sh
\`\`\`

安装完成后访问 \`http://<服务器IP>\`，用 install.sh 输出的管理员账号登录。

## 四、常用运维命令

\`\`\`bash
docker compose ps                 # 查看状态
docker compose logs -f api worker # 查看日志
docker compose down               # 停止
docker compose restart api        # 重启后端
./backup.sh                       # 备份附件与密钥配置
./upgrade.sh 1.0.1                # 升级（需先 docker load 新版本镜像）
\`\`\`

## 五、注意事项

1. **务必妥善备份 \`.env\` 中的 \`MASTER_KEY\`**：丢失后所有数据源密码无法解密，需重新录入。
2. 系统库 MySQL 的备份请纳入现有 DBA 备份体系（本包只备份附件与配置）。
3. 本系统默认使用 **HTTP**（内网部署），如需 HTTPS 请在 Nginx 层额外配置。
4. 附件默认存本地卷 \`./data/files\`；如需对象存储，在 .env 设 \`STORAGE_BACKEND=minio\`。
5. 内网无外网时，AI 功能默认关闭（\`AI_ENABLED=false\`），系统会自动降级为模板生成。
MD

tar -czf "${TAR}" -C dist "${PKG_NAME}"
echo
echo -e "\033[0;32m离线包已生成：${ROOT}/${TAR}\033[0m"
echo "大小：$(du -h "${TAR}" | cut -f1)"
echo "校验：sha256sum ${TAR} > ${TAR}.sha256"
sha256sum "${TAR}" > "${TAR}.sha256" 2>/dev/null || shasum -a 256 "${TAR}" > "${TAR}.sha256"
cat "${TAR}.sha256"
