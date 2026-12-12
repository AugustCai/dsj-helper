#!/usr/bin/env bash
# 升级：备份数据库 → 导入新镜像 → 备份文件 → 滚动重启（api 启动时自动执行数据库迁移）
#   用法：./upgrade.sh 1.0.1        （镜像需已 docker load，且包内有对应 images 文件时自动导入）
#
# ⚠️ **升级前必须备份数据库**（docs/29）：
#   历史版本这一步只跑 backup.sh，而 backup.sh 明确写着"数据库由 DBA 备份体系负责"，
#   等于破坏性升级前**从未**做过数据库备份。现在改为：先用旧镜像的 api 容器执行
#   `python -m app.cli backup --wait`，**失败即中止升级**（用户确认的口径）。
set -euo pipefail
cd "$(dirname "$0")"
VERSION="${1:-}"
[ -z "$VERSION" ] && { echo "用法：./upgrade.sh <新版本号>"; exit 1; }
[ -f .env ] || { echo "缺少 .env"; exit 1; }

echo "[1/7] 备份数据库（升级前安全网，失败即中止）"
# 为什么走 CLI 而不是 HTTP：不需要管理员 token，且能在**旧镜像**容器里执行
# （备份必须发生在 compose up 重建容器之前）。
# 若当前没有在跑的 api 容器（首次安装升上来），退化为直接提示并用 backup.sh 兜底附件。
if docker inspect -f '{{.State.Running}}' dsj-api >/dev/null 2>&1; then
  mkdir -p data/backups
  if docker compose -f compose.yaml exec -T api \
      python -m app.cli backup --wait --note "upgrade to ${VERSION}"; then
    echo "    数据库备份完成"
  else
    echo
    echo "❌ 升级前数据库备份失败，已中止升级（未修改任何容器与版本号）。"
    echo "   排除后重试，或确认可用 DBA 备份后手工升级。"
    echo "   排查：docker compose -f compose.yaml exec -T api python -m app.cli backup --wait --note test"
    exit 1
  fi
else
  echo "    ⚠️ 未检测到运行中的 dsj-api，跳过在线数据库备份（首次安装场景）"
  echo "      若这是升级，请先 docker compose up -d 起旧版本再重跑本脚本"
fi

echo "[2/7] 备份附件与配置"
./backup.sh

echo "[3/7] 导入新版本镜像（若存在 images/dsj-helper-${VERSION}.tar）"
if [ -f "images/dsj-helper-${VERSION}.tar" ]; then
  docker load -i "images/dsj-helper-${VERSION}.tar"
else
  echo "    未找到镜像包，假定已手动 docker load"
fi
for img in "dsj-helper/api:${VERSION}" "dsj-helper/web:${VERSION}"; do
  docker image inspect "$img" >/dev/null 2>&1 || { echo "缺少镜像 $img"; exit 1; }
done

echo "[4/7] 校正附件/日志/备份目录属主（容器内以 uid 10001 运行）"
# app/worker/logs：worker 日志独立目录（docs/25 P2）
# data/backups：数据库备份产物目录（docs/29），worker 以 10001 写入，属主不对会导致备份失败
mkdir -p data/files data/backups logs app/worker/logs
if [ "$(id -u)" = "0" ]; then
  chown -R 10001:10001 data/files data/backups logs app/worker/logs 2>/dev/null || true
else
  echo "    跳过（非 root）；若上传附件报 500 / 日志不落盘 / 备份失败，请执行 chown -R 10001:10001 data logs app/worker/logs"
fi

echo "[5/7] 更新版本号并滚动重启"
if sed --version >/dev/null 2>&1; then SEDI=(sed -i); else SEDI=(sed -i ''); fi
"${SEDI[@]}" "s|^VERSION=.*|VERSION=${VERSION}|" .env
docker compose -f compose.yaml up -d --remove-orphans

echo "[6/7] 等待健康"
for i in $(seq 1 60); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' dsj-api 2>/dev/null || echo starting)" = "healthy" ] && break
  sleep 2
done

echo "[7/7] 升级结果"
docker compose -f compose.yaml ps
if [ "$(docker inspect -f '{{.State.Health.Status}}' dsj-api 2>/dev/null)" != "healthy" ]; then
  echo "升级失败，最近日志："
  docker compose -f compose.yaml logs --tail=100 api
  echo
  echo "回滚（镜像）：把 .env 的 VERSION 改回旧版本后 docker compose up -d"
  echo "回滚（数据库）：用本次升级前生成的备份恢复（data/backups/ 下最新一份）："
  echo "  gunzip -c data/backups/<文件名>.sql.gz | docker exec -i <mysql容器> mysql -u<用户> -p <库名>"
  echo "  ⚠️ 恢复前请先停 api/worker，并先把当前库另存一份"
  exit 1
fi
echo "升级完成：${VERSION}"

# 升级后提示：确认备份功能可用（新版本首次升级后 admin 可在「系统设置 → 数据备份」看到记录）
echo "提示：本次升级前的数据库备份已记录在「系统设置 → 数据备份」中（命令行备份时无触发人）"
