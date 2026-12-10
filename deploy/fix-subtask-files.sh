#!/usr/bin/env bash
# 修复历史子任务附件归属（v1.18）
#
# 问题：历史上子任务附件上传时没带 biz_type/biz_id，落库为 NULL；
#       file.can_read 只认「管理员 / 上传者本人 / 挂了任务且能看该任务」，
#       于是**被指派人打不开自己步骤上的附件**（403）。
#
# 本脚本在 api 容器内执行修复命令，按 task_subtask.file_ids 回填归属。
# 幂等、可重复执行；只改 biz_type/biz_id 两列。
#
# 用法：
#   ./fix-subtask-files.sh                # 试运行（只读，先跑这个看清单）
#   ./fix-subtask-files.sh --apply        # 确认后真正执行
#   ./fix-subtask-files.sh --apply --file-ids 12,15   # 只修指定文件
set -euo pipefail
cd "$(dirname "$0")"

DRY=1
ONLY_IDS=""
while [ $# -gt 0 ]; do
  case "$1" in
    --apply) DRY=0; shift ;;
    --file-ids=*) ONLY_IDS="${1#*=}"; shift ;;
    --file-ids) ONLY_IDS="${2:-}"; shift 2 || shift ;;
    *) echo "未知参数：$1"; echo "用法：$0 [--apply] [--file-ids=12,15]"; exit 1 ;;
  esac
done

[ -f .env ] || { echo "缺少 .env（请在 deploy/ 目录执行）"; exit 1; }

# 找 api 容器（compose 项目名可能不同，按镜像/服务名匹配）
CONTAINER="$(docker ps --format '{{.Names}}\t{{.Image}}' | awk -F'\t' '/dsj-helper\/api|api:/ {print $1; exit}')"
if [ -z "${CONTAINER}" ]; then
  echo "未找到运行中的 api 容器，请确认服务已启动（docker compose ps）"
  exit 1
fi
echo "目标容器：${CONTAINER}"

CMD="python -m app.cli fix-subtask-files"
[ "${DRY}" = "1" ] && CMD="${CMD} --dry-run"
[ -n "${ONLY_IDS}" ] && CMD="${CMD} --file-ids ${ONLY_IDS}"

echo "------------------------------------------------------------"
if [ "${DRY}" = "1" ]; then
  echo "【试运行模式】只读，不会修改数据库"
else
  echo "【执行模式】将修改数据库（建议先跑一次不带 --apply 的试运行）"
fi
echo "命令：${CMD}"
echo "------------------------------------------------------------"

docker exec "${CONTAINER}" ${CMD}

echo
if [ "${DRY}" = "1" ]; then
  echo "以上为试运行结果。确认清单无误后执行：  ./fix-subtask-files.sh --apply"
else
  echo "修复完成。回滚方法见上面输出的「涉及文件 id」："
  echo "  UPDATE file_object SET biz_type=NULL, biz_id=NULL WHERE id IN (...);"
fi
