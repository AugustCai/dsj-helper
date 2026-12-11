#!/usr/bin/env bash
# 升级：导入新镜像 → 备份 → 滚动重启（api 启动时自动执行数据库迁移）
#   用法：./upgrade.sh 1.0.1        （镜像需已 docker load，且包内有对应 images 文件时自动导入）
set -euo pipefail
cd "$(dirname "$0")"
VERSION="${1:-}"
[ -z "$VERSION" ] && { echo "用法：./upgrade.sh <新版本号>"; exit 1; }
[ -f .env ] || { echo "缺少 .env"; exit 1; }

echo "[1/6] 备份现有数据与配置"
./backup.sh

echo "[2/6] 导入新版本镜像（若存在 images/dsj-helper-${VERSION}.tar）"
if [ -f "images/dsj-helper-${VERSION}.tar" ]; then
  docker load -i "images/dsj-helper-${VERSION}.tar"
else
  echo "    未找到镜像包，假定已手动 docker load"
fi
for img in "dsj-helper/api:${VERSION}" "dsj-helper/web:${VERSION}"; do
  docker image inspect "$img" >/dev/null 2>&1 || { echo "缺少镜像 $img"; exit 1; }
done

echo "[3/6] 校正附件/日志目录属主（容器内以 uid 10001 运行）"
# app/worker/logs：worker 日志独立目录（docs/25 P2）
mkdir -p data/files logs app/worker/logs
if [ "$(id -u)" = "0" ]; then
  chown -R 10001:10001 data/files logs app/worker/logs 2>/dev/null || true
else
  echo "    跳过（非 root）；若上传附件报 500 / 日志不落盘，请执行 chown -R 10001:10001 data logs app/worker/logs"
fi

echo "[4/6] 更新版本号并滚动重启"
if sed --version >/dev/null 2>&1; then SEDI=(sed -i); else SEDI=(sed -i ''); fi
"${SEDI[@]}" "s|^VERSION=.*|VERSION=${VERSION}|" .env
docker compose -f compose.yaml up -d --remove-orphans

echo "[5/6] 等待健康"
for i in $(seq 1 60); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' dsj-api 2>/dev/null || echo starting)" = "healthy" ] && break
  sleep 2
done

echo "[6/6] 升级结果"
docker compose -f compose.yaml ps
if [ "$(docker inspect -f '{{.State.Health.Status}}' dsj-api 2>/dev/null)" != "healthy" ]; then
  echo "升级失败，最近日志："
  docker compose -f compose.yaml logs --tail=100 api
  echo "回滚：把 .env 的 VERSION 改回旧版本后 docker compose up -d；数据库如需回滚请用 DBA 备份"
  exit 1
fi
echo "升级完成：${VERSION}"
