#!/usr/bin/env bash
# 从 backup/<TS> 恢复附件与 .env（数据库请按 DBA 流程另外恢复）
set -euo pipefail
cd "$(dirname "$0")"
SRC="${1:?用法：./restore.sh backup/20261204-160000}"
[ -d "$SRC" ] || { echo "目录不存在：$SRC"; exit 1; }

docker compose -f compose.yaml stop api worker || true
[ -f "$SRC/files.tar.gz" ] && tar xzf "$SRC/files.tar.gz" -C data
[ -f "$SRC/.env" ] && cp "$SRC/.env" .env
docker compose -f compose.yaml up -d
echo "恢复完成"
