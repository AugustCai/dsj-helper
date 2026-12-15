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

# 构建信息：镜像标签里写入 commit，便于现场核对"装的是哪份代码"
GIT_COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
GIT_DIRTY="$(git status --porcelain 2>/dev/null | head -1 || true)"
[ -n "$GIT_DIRTY" ] && echo -e "\033[1;33m[WARN]\033[0m 工作区有未提交改动，镜像内容将包含这些改动（commit=${GIT_COMMIT}）"
BUILD_TIME="$(date '+%Y-%m-%d %H:%M:%S %z')"
BUILD_INFO="v${VERSION} / commit ${GIT_COMMIT} / ${BUILD_TIME} / ${PLATFORM}"
echo "构建信息：${BUILD_INFO}"

# 离线包里的版本号必须与镜像标签一致（install.sh 从 .env.example 读 VERSION 并据此查找镜像）
CUR_ENV_VER="$(grep -s '^VERSION=' deploy/.env.example | cut -d= -f2 || true)"
if [ "${CUR_ENV_VER:-}" != "$VERSION" ]; then
  echo -e "\033[1;33m[WARN]\033[0m deploy/.env.example 的 VERSION=${CUR_ENV_VER:-<未设置>} 与本次 ${VERSION} 不一致，已在副本中修正（不修改仓库文件）"
fi

step "1/6 下载后端依赖 wheel（linux/amd64 + py3.11，用于完全离线安装）"
if [ "${SKIP_WHEELS:-0}" = "1" ]; then
  echo "SKIP_WHEELS=1，跳过 wheel 下载（镜像构建时将联网 pip install）"
else
  bash backend/scripts/download-wheels.sh || die "wheel 下载失败；可设置 SKIP_WHEELS=1 跳过"
fi

step "2/6 构建后端镜像"
docker build --platform "${PLATFORM}" \
  -f deploy/Dockerfile.api \
  -t "dsj-helper/api:${VERSION}" --build-arg "BUILD_INFO=${BUILD_INFO}" --build-arg "APP_VERSION=${VERSION}" \
  --label "org.opencontainers.image.version=${VERSION}" \
  --label "org.opencontainers.image.revision=${GIT_COMMIT}" \
  --label "org.opencontainers.image.created=${BUILD_TIME}" \
  backend

step "3/6 构建前端镜像"
docker build --platform "${PLATFORM}" \
  -f deploy/Dockerfile.web \
  -t "dsj-helper/web:${VERSION}" --build-arg "BUILD_INFO=${BUILD_INFO}" \
  --build-arg "APP_VERSION=${VERSION}" --build-arg "APP_COMMIT=${GIT_COMMIT}" \
  --label "org.opencontainers.image.version=${VERSION}" \
  --label "org.opencontainers.image.revision=${GIT_COMMIT}" \
  --label "org.opencontainers.image.created=${BUILD_TIME}" \
  .

step "4/6 校验镜像可启动"
# 注意：仅校验依赖与静态文件可加载；真正的连通性由 docker compose 启动后的健康检查覆盖
docker run --rm --platform "${PLATFORM}" "dsj-helper/api:${VERSION}" \
  python -c "import fastapi, sqlalchemy, pymysql, psycopg2, jwt, bcrypt, apscheduler, redis, minio, alembic, openpyxl, jinja2, croniter; print('后端依赖 OK')"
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
# 离线包内 .env.example 的 VERSION 必须等于本次版本（否则 install.sh 找不到镜像而失败）
if sed --version >/dev/null 2>&1; then SEDI=(sed -i); else SEDI=(sed -i ''); fi
"${SEDI[@]}" "s|^VERSION=.*|VERSION=${VERSION}|" "${PKG_DIR}/.env.example"
# 隐藏文件（.env.example）单独确认一次
[ -f "${PKG_DIR}/.env.example" ] || die "离线包缺少 .env.example"
grep -q "^VERSION=${VERSION}$" "${PKG_DIR}/.env.example" || die "离线包 .env.example 版本号写入失败"
# 校验脚本可被目标 shell 解析（避免换行符/语法问题到现场才暴露）
for f in "${PKG_DIR}"/*.sh; do bash -n "$f" || die "脚本语法错误：$(basename "$f")"; done
# 构建清单（现场核对镜像与代码版本）
cat > "${PKG_DIR}/BUILD-INFO.txt" <<INFO
版本：${VERSION}
代码：${GIT_COMMIT}
构建时间：${BUILD_TIME}
目标平台：${PLATFORM}
镜像：
  dsj-helper/api:${VERSION}
  dsj-helper/web:${VERSION}
INFO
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
├── nginx.conf
├── BUILD-INFO.txt                     # 版本 / 代码 commit / 构建时间 / 目标平台
└── 部署说明-详细版.md                  # docs/13 全文
\`\`\`

> 本包版本：v${VERSION}　代码：${GIT_COMMIT}　构建时间：${BUILD_TIME}　目标平台：${PLATFORM}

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

> **启动时自动做了什么**：\`dsj-api\` 容器的启动命令依次执行
> \`alembic upgrade head\`（建表 / 升级表结构）→ \`python -m app.cli seed\`（写入内置数据：
> 34 个权限点、admin/leader/operator 三个内置角色及其权限矩阵、管理员账号、任务/规则/看板模板、日历节假日）
> → 启动 API。种子是**幂等只增不删**的，重复启动、升级重跑都不会覆盖页面上手工调过的授权。
> 因此**不需要**再手工执行 init-db / seed。

## 四、常用运维命令

\`\`\`bash
docker compose ps                 # 查看状态
docker compose logs -f api worker # 查看日志
docker compose down               # 停止
docker compose restart api        # 重启后端
./backup.sh                       # 备份附件与密钥配置
./upgrade.sh 1.0.1                # 升级（需先 docker load 新版本镜像）
\`\`\`

### 手工补种内置数据（一般用不到）

正常情况下容器启动即自动种子；只有**升级前版本遗留的空库**（\`sys_permission\` / \`sys_role\` 为空、
权限矩阵里勾选保存报"未知权限点"）需要手工补一次。命令幂等，可安全重跑：

\`\`\`bash
# 补齐权限点 / 内置角色 / 角色权限矩阵 / 模板（不覆盖手工调整）
docker compose -f compose.yaml exec -T api python -m app.cli seed

# 如果连管理员账号都没有（无法登录）
docker compose -f compose.yaml exec -T api python -m app.cli create-admin --username admin --password '<强密码>'

# 核对结果（依次应为 34 / 3 / 76 / 1）
docker compose -f compose.yaml exec -T api python -c "from app.db.session import SessionLocal; from sqlalchemy import text; db=SessionLocal(); [print(t, db.execute(text('select count(*) from ' + t)).scalar()) for t in ('sys_permission','sys_role','sys_role_permission','sys_user')]"
\`\`\`

## 五、注意事项

1. **务必妥善备份 \`.env\` 中的 \`MASTER_KEY\`**：丢失后所有数据源密码无法解密，需重新录入。
2. 系统库 MySQL 的备份请纳入现有 DBA 备份体系（本包只备份附件与配置）。
3. 本系统默认使用 **HTTP**（内网部署），如需 HTTPS 请在 Nginx 层额外配置。
4. 附件默认存本地卷 \`./data/files\`；如需对象存储，在 .env 设 \`STORAGE_BACKEND=minio\`。
5. 内网无外网时，AI 功能默认关闭（\`AI_ENABLED=false\`），系统会自动降级为模板生成。

## 六、版本核对（排查"装的是不是新包"）

\`\`\`bash
cat BUILD-INFO.txt                                     # 包内构建信息
docker image inspect dsj-helper/web:${VERSION} -f '{{index .Config.Labels "org.opencontainers.image.revision"}}'
curl -s http://127.0.0.1:<HTTP_PORT>/build-info.txt    # 前端镜像内的构建信息
docker compose exec api printenv APP_BUILD_INFO        # 后端镜像内的构建信息
\`\`\`
MD

tar -czf "${TAR}" -C dist "${PKG_NAME}"
echo
echo -e "\033[0;32m离线包已生成：${ROOT}/${TAR}\033[0m"
echo "大小：$(du -h "${TAR}" | cut -f1)"
# 校验文件里只写文件名（不带 dist/ 前缀），便于现场把 tar.gz 与 .sha256 放在同一目录后
# `sha256sum -c` / `shasum -a 256 -c` 直接校验通过
SHA256="$(sha256sum "${TAR}" 2>/dev/null | cut -d' ' -f1 || shasum -a 256 "${TAR}" | cut -d' ' -f1)"
printf '%s  %s\n' "${SHA256}" "$(basename "${TAR}")" > "${TAR}.sha256"
echo "校验：cd $(dirname "${TAR}") && sha256sum -c $(basename "${TAR}").sha256"
cat "${TAR}.sha256"
