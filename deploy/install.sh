#!/usr/bin/env bash
# ============================================================
# 运维支撑平台 —— 一键安装（内网离线部署）
#   用法：./install.sh
#   前置：
#     1) 已安装 Docker（20.10+）与 Docker Compose v2（docker compose 命令可用）
#     2) 已导入镜像：docker load -i images/dsj-helper-<版本>.tar
#     3) 部署机已有 MySQL 8.4（或可达的 MySQL 实例）、可选 Redis
#   脚本会：检查环境 → 生成 .env（随机密钥）→ 检查 MySQL 连通 → 启动容器
#            → 等待健康 → 初始化管理员账号
# ============================================================
set -euo pipefail
cd "$(dirname "$0")"

GREEN='\033[0;32m'; RED='\033[0;31m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC} $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $*"; }
fail()  { echo -e "${RED}[FAIL]${NC} $*"; exit 1; }
step()  { echo -e "\n${BLUE}==> $*${NC}"; }

VERSION="$(grep -s '^VERSION=' .env.example 2>/dev/null | cut -d= -f2 || echo 1.0.0)"

# ------------------------------------------------------------ 1. 环境检查
step "1/7 检查 Docker 环境"
command -v docker >/dev/null 2>&1 || fail "未安装 Docker"
docker info >/dev/null 2>&1 || fail "Docker 未运行或无权限（试试 sudo 或把用户加入 docker 组）"
docker compose version >/dev/null 2>&1 || fail "缺少 Docker Compose v2（需要 'docker compose' 命令）"
# 容器内运行用户（见 deploy/Dockerfile.api：uid/gid 10001）
APP_UID=10001
APP_GID=10001

# 确保挂载给容器的目录对容器内 app 用户可写（否则上传附件会 500）
ensure_writable_dirs() {
  if [ "$(id -u)" != "0" ]; then
    # 非 root：属主已是当前用户时，容器内 10001 仍可能写不了，提示即可
    if [ ! -w data/files ] || [ ! -w data/backups ] || [ ! -w logs ] || [ ! -w app/worker/logs ]; then
      warn "data/files、logs 或 app/worker/logs 当前用户不可写；若上传附件报 500 / 日志不落盘，请用 root 执行：chown -R ${APP_UID}:${APP_GID} data logs app/worker/logs"
    fi
    return 0
  fi
  chown -R "${APP_UID}:${APP_GID}" data/files data/backups logs app/worker/logs 2>/dev/null || true
  chmod -R u+rwX data/files data/backups logs app/worker/logs 2>/dev/null || true
  info "已将 data/files、logs、app/worker/logs 属主设为 ${APP_UID}:${APP_GID}（容器内 app 用户）"
}

info "Docker: $(docker version --format '{{.Server.Version}}')  Compose: $(docker compose version --short)"
# app/worker/logs：worker 容器日志独立目录（docs/25 P2，与 api 的 logs/ 分开）
mkdir -p data/files data/backups logs app/worker/logs
# 附件/日志目录挂进容器，而容器内以 uid 10001 非 root 运行（Dockerfile.api）。
# 若安装脚本是 root 执行的，目录会属 root:root → 容器内写入被拒 → 上传附件 500。
# 这里统一把属主改成 10001:10001（宿主无该用户时用数字 id，chown 依然生效）。
ensure_writable_dirs


# ------------------------------------------------------------ 2. 配置文件
step "2/7 准备配置文件 .env"
if [ ! -f .env ]; then
  cp .env.example .env
  SECRET_KEY=$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 48)
  MASTER_KEY=$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 48)
  if sed --version >/dev/null 2>&1; then SEDI=(sed -i); else SEDI=(sed -i ''); fi
  "${SEDI[@]}" "s|^SECRET_KEY=.*|SECRET_KEY=${SECRET_KEY}|" .env
  "${SEDI[@]}" "s|^MASTER_KEY=.*|MASTER_KEY=${MASTER_KEY}|" .env
  warn "已生成 .env（含随机 SECRET_KEY / MASTER_KEY）"
  warn "请务必先编辑 .env 填写 DB_HOST/DB_USER/DB_PASSWORD，然后重新执行本脚本"
  echo
  echo "    需要修改的项：APP_BASE_URL、DB_HOST、DB_PORT、DB_USER、DB_PASSWORD、DB_NAME、REDIS_URL"
  echo "    编辑命令：vi $PWD/.env"
  echo
  read -r -p "已经确认 .env 配置无误，继续安装？[Y/n] " ans
  [ "${ans:-Y}" = "n" ] && exit 0
else
  info ".env 已存在，跳过生成（如需重置请备份后删除重跑）"
fi

set -a; source ./.env; set +a
[ -n "${SECRET_KEY:-}" ] || fail ".env 中 SECRET_KEY 为空"
[ -n "${MASTER_KEY:-}" ] || fail ".env 中 MASTER_KEY 为空（缺失将无法解密数据源密码）"

# ------------------------------------------------------------ 3. 镜像检查
step "3/7 检查镜像是否已导入"
for img in "dsj-helper/api:${VERSION}" "dsj-helper/web:${VERSION}"; do
  if docker image inspect "$img" >/dev/null 2>&1; then
    info "找到镜像 $img"
  else
    fail "缺少镜像 $img —— 请先执行：docker load -i images/*.tar"
  fi
done

# ------------------------------------------------------------ 4. MySQL / Redis 连通
step "4/7 检查 MySQL 与 Redis 连通性"
HOST_CHECK="${DB_HOST}"
if [ "$HOST_CHECK" = "host.docker.internal" ]; then HOST_CHECK="127.0.0.1"; fi
if command -v nc >/dev/null 2>&1; then
  if nc -z -w 3 "$HOST_CHECK" "${DB_PORT:-3306}" 2>/dev/null; then
    info "MySQL $DB_HOST:${DB_PORT:-3306} 可连通"
  else
    fail "无法连接 MySQL $DB_HOST:${DB_PORT:-3306}，请确认 .env 与网络/防火墙"
  fi
  REDIS_HOST_PORT="${REDIS_URL#redis://}"
  if [ -n "${REDIS_URL:-}" ]; then
    RHOST="${REDIS_HOST_PORT%%:*}"
    RHOST="${RHOST##*@}"; RHOST="${RHOST%%/*}"
    [ "$RHOST" = "host.docker.internal" ] && RHOST="127.0.0.1"
    RPORT="$(echo "$REDIS_HOST_PORT" | sed -n 's#^[^:]*:\([0-9]*\).*#\1#p')"
    if nc -z -w 3 "$RHOST" "${RPORT:-6379}" 2>/dev/null; then info "Redis $RHOST:${RPORT:-6379} 可连通"; else warn "Redis 不可达，将自动降级为进程内缓存（不影响核心功能）"; fi
  else
    info "未配置 REDIS_URL，使用进程内缓存"
  fi
else
  warn "未安装 nc，跳过端口连通性检查"
fi

# ------------------------------------------------------------ 5. 启动
step "5/7 启动容器"
docker compose -f compose.yaml up -d

# ------------------------------------------------------------ 6. 等待健康
step "6/7 等待服务健康（最长 180 秒）"
ok=0
for i in $(seq 1 90); do
  status=$(docker inspect -f '{{.State.Health.Status}}' dsj-api 2>/dev/null || echo "starting")
  if [ "$status" = "healthy" ]; then ok=1; break; fi
  if [ "$status" = "unhealthy" ]; then break; fi
  sleep 2
done
if [ "$ok" != "1" ]; then
  echo
  docker compose -f compose.yaml logs --tail=80 api || true
  fail "API 未在 180 秒内就绪，请根据上面的日志排查（常见原因：数据库连不上、账号无建表权限）"
fi
info "后端健康检查通过"
docker compose -f compose.yaml ps

# 前端探活
for i in $(seq 1 30); do
  if curl -fs -o /dev/null "http://127.0.0.1:${HTTP_PORT:-80}/" 2>/dev/null; then WEB_OK=1; break; fi
  sleep 1
done
[ "${WEB_OK:-0}" = "1" ] && info "前端可访问" || warn "前端暂未响应，请检查 docker compose logs web"

# ------------------------------------------------------------ 7. 管理员
step "7/7 初始化管理员账号"
if [ -n "${INIT_ADMIN_PASSWORD:-}" ]; then
  docker compose -f compose.yaml exec -T api python -m app.cli create-admin \
    --username "${INIT_ADMIN_USERNAME:-admin}" --password "${INIT_ADMIN_PASSWORD}" || true
  echo -e "${GREEN}管理员：${INIT_ADMIN_USERNAME:-admin} / ${INIT_ADMIN_PASSWORD}${NC}"
else
  echo "未在 .env 设置 INIT_ADMIN_PASSWORD，正在生成随机密码……"
  docker compose -f compose.yaml exec -T api python -m app.cli create-admin \
    --username "${INIT_ADMIN_USERNAME:-admin}" | tee /tmp/dsj-admin-init.log || true
  grep -o '管理员已创建：.*' /tmp/dsj-admin-init.log || true
  if grep -q '管理员已存在' /tmp/dsj-admin-init.log 2>/dev/null; then
    warn "管理员账号已存在（升级安装），请使用原密码登录"
  fi
fi

echo
echo -e "${GREEN}============================================================${NC}"
echo -e "${GREEN} 安装完成！${NC}"
echo -e "   访问地址：${GREEN}http://<本机IP>:${HTTP_PORT:-80}${NC}   （未启用 HTTPS）"
echo -e "   接口文档：http://<本机IP>:${HTTP_PORT:-80}/api/docs"
echo -e "   日志查看：docker compose -f compose.yaml logs -f api worker"
echo -e "   停止服务：docker compose -f compose.yaml down"
echo -e "   备份数据：./backup.sh    密钥备份：${RED}务必另存 .env（含 MASTER_KEY）${NC}"
echo -e "${GREEN}============================================================${NC}"
