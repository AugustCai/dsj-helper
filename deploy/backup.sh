#!/usr/bin/env bash
# 备份本系统自身资产：附件（./data/files）+ .env（含 MASTER_KEY）+ 镜像版本信息
# 注意：系统库 MySQL 由部署机已有实例的 DBA 备份体系负责，本脚本不处理数据库
set -euo pipefail
cd "$(dirname "$0")"
TS=$(date +%Y%m%d-%H%M%S)
DEST="backup/${TS}"
mkdir -p "$DEST"

echo "备份 .env"
[ -f .env ] && cp .env "$DEST/.env"

echo "备份附件 data/files"
[ -d data/files ] && tar czf "$DEST/files.tar.gz" -C data files

echo "记录版本"
docker compose -f compose.yaml images > "$DEST/images.txt" 2>/dev/null || true

# 保留最近 14 份
ls -1dt backup/*/ 2>/dev/null | tail -n +15 | xargs -r rm -rf
echo "备份完成：$DEST"
