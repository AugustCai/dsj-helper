#!/usr/bin/env python3
"""
独立修复脚本：历史子任务附件缺少 biz_type/biz_id（v1.18）

背景
----
`file.can_read()` 判定：管理员 / 上传者本人 / (biz_type='task' 且能看该任务) → 允许，否则 403。
历史上子任务附件上传时没带 `biz_type` / `biz_id`，落库后为 NULL，
于是**除上传者和管理员外任何人读都会 403**——被指派人打不开自己步骤上的附件。

本脚本按 `task_subtask.file_ids`（JSON 数组）回填：
    biz_type = 'task'
    biz_id   = 该子任务所属的 task_id

用法（在 backend/ 目录下执行，需能连到目标库）
-----------------------------------------------
    # 1) 正式环境先试运行（只读，不写库）
    python3 scripts/fix_subtask_file_scope.py --dry-run

    # 2) 确认清单无误后执行
    python3 scripts/fix_subtask_file_scope.py

    # 3) 只修指定文件（可选）
    python3 scripts/fix_subtask_file_scope.py --file-ids 12,15,20

安全保证
--------
- `--dry-run` **绝不写库**；
- **幂等**：只改 `biz_type IS NULL AND biz_id IS NULL` 的行，重复执行无副作用；
- **只动两列**（biz_type / biz_id），不碰文件名/大小/内容/上传者；
- 整体一个事务，失败自动回滚，不会留半截；
- 结束打印涉及的文件 id，便于回滚：
      UPDATE file_object SET biz_type=NULL, biz_id=NULL WHERE id IN (...);
"""
from __future__ import annotations

import argparse
import json
import os
import sys

# 允许 `python3 scripts/xxx.py` 直接运行（把 backend/ 加入 sys.path）
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="修复历史子任务附件归属（v1.18）")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写库")
    parser.add_argument("--file-ids", default=None, help="只修指定文件 id，逗号分隔")
    args = parser.parse_args(argv)

    try:
        from app.cli.fix_subtask_files import run
    except Exception as exc:  # noqa: BLE001
        print(f"[错误] 无法导入修复模块（请在 backend/ 目录下执行）：{exc}", file=sys.stderr)
        return 1

    only = None
    if args.file_ids:
        try:
            only = {int(x.strip()) for x in args.file_ids.split(",") if x.strip()}
        except ValueError:
            print("[错误] --file-ids 必须是逗号分隔的数字", file=sys.stderr)
            return 2

    try:
        result = run(dry_run=args.dry_run, only_file_ids=only)
    except Exception as exc:  # noqa: BLE001
        print(f"[错误] 执行失败，已回滚：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        print("\n以上为试运行结果，未写入数据库。确认无误后去掉 --dry-run 再执行一次。")
    else:
        print("\n执行完成。如需回滚，按上面列出的文件 id 执行：")
        print("  UPDATE file_object SET biz_type = NULL, biz_id = NULL WHERE id IN (...);")
    return 0


if __name__ == "__main__":
    sys.exit(main())
