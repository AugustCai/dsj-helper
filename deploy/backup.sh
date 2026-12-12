#!/usr/bin/env bash
# 备份本系统自身资产：数据库（./data/backups）+ 附件（./data/files）+ .env（含 MASTER_KEY）+ 镜像版本信息
#
# ⚠️ 历史说明：本脚本此前**不处理数据库**（注释写着"由 DBA 备份体系负责"）。
#    docs/29 起，数据库备份由应用自身负责，并顺带在这里调用一次，
#    保证运维只跑脚本也能拿到库快照。
#    跳过数据库备份（只想备附件时）：SKIP_DB=1 ./backup.sh
set -euo pipefail
cd "$(dirname "$0")"
TS=$(date +%Y%m%d-%H%M%S)
DEST="backup/${TS}"
mkdir -p "$DEST"

echo "备份数据库（docs/29）"
if [ "${SKIP_DB:-0}" = "1" ]; then
  echo "    SKIP_DB=1，跳过"
elif docker inspect -f '{{.State.Running}}' dsj-api >/dev/null 2>&1; then
  mkdir -p data/backups
  if docker compose -f compose.yaml exec -T api \
      python -m app.cli backup --wait --note "backup.sh ${TS}"; then
    # 把本次产物额外复制一份到本备份目录，便于和附件/.env 一起整包搬走做异地保存
    # （应用目录里的那份会被保留策略轮转掉，这里的副本不会）
    LATEST=$(ls -1t data/backups/db_*.sql.gz 2>/dev/null | head -1 || true)
    if [ -n "$LATEST" ]; then
      cp "$LATEST" "$DEST/" && echo "    已复制 $(basename "$LATEST") 到 $DEST"
    fi
  else
    echo "    ❌ 数据库备份失败"
    # 是否中断整个脚本由调用方决定：upgrade.sh 会在更早的第 1 步自行做强制备份并中止，
    # 这里不 exit，避免"只想备附件"的场景被数据库问题卡死。
  fi
else
  echo "    ⚠️ 未检测到运行中的 dsj-api，跳过数据库备份"
fi

echo "备份 .env"
[ -f .env ] && cp .env "$DEST/.env"

echo "备份附件 data/files"
[ -d data/files ] && tar czf "$DEST/files.tar.gz" -C data files

echo "记录版本"
docker compose -f compose.yaml images > "$DEST/images.txt" 2>/dev/null || true

# 保留最近 14 份
ls -1dt backup/*/ 2>/dev/null | tail -n +15 | xargs -r rm -rf
echo "备份完成：$DEST"
