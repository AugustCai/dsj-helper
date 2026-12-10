"""
修复：历史子任务附件缺少 `biz_type` / `biz_id`，导致「被指派人无权查看附件」(v1.18)

## 问题

`file.can_read()` 的判定是：

    管理员 → 允许
    上传者本人 → 允许
    biz_type == "task" 且能看该任务 → 允许
    否则 → 403「无权访问该文件」

历史上 `TaskSubtaskPanel.vue` 上传子任务附件时**没传 `biz_type` / `biz_id`**，
文件落库后 `biz_type IS NULL`，于是除上传者与管理员外**任何人读都会 403**——
典型受害者是「被指派人」（子任务处理人）打不开自己步骤上的附件。

前端已修复（上传时带 `{ biz_type: 'task', biz_id: taskId }`），本脚本修复**存量数据**。

## 回填依据（可靠性从高到低）

1. **`task_subtask.file_ids`（JSON 数组）** —— 最可靠：它就是子任务持有附件的权威记录。
   对每个 `file_ids` 里的 id，回填 `biz_type='task'`, `biz_id=<该子任务的 task_id>`。
2. **`task.screenshots` 类字段 / `task_progress` 附件** —— 本脚本**不处理**（它们本来就带 biz 或另有链路）。

⚠️ 脚本**只填 `biz_type IS NULL` 且 `biz_id IS NULL` 的行**，绝不覆盖已有归属。

## 用法

```bash
# 1) 先查影响面（只读，不写库）—— 正式环境先跑这个
python3 -m app.cli fix-subtask-files --dry-run

# 2) 确认无误后执行（默认只在 biz_type 为空时改，可重复执行）
python3 -m app.cli fix-subtask-files

# 3) 只修某几条（可选）
python3 -m app.cli fix-subtask-files --file-ids 12,15,20
```

也支持直接当脚本跑：

```bash
cd backend && python3 scripts/fix_subtask_file_scope.py --dry-run
```

## 安全性

- **只读探测优先**：`--dry-run` 不执行任何 UPDATE；
- **幂等**：条件里有 `biz_type IS NULL`，重复执行不会重复改；
- **只动 `biz_type`/`biz_id` 两列**，不碰文件名/大小/内容/上传者；
- **逐条 flush + 整体 commit**：任何一条失败整体回滚（不会留半截数据）；
- 输出每条改动的前后值，便于事后核对与回滚（回滚 = 把这些行的 `biz_type`/`biz_id` 置回 NULL）。

## 回滚

脚本会在结束时打印被改动行的 id 列表。如需回滚：

```sql
UPDATE file_object SET biz_type = NULL, biz_id = NULL WHERE id IN (...);
```
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.base import Base  # noqa: F401 - 确保模型注册
from app.db.session import SessionLocal
from app.modules.file.models import FileObject
from app.modules.task.models import TaskSubtask

logger = get_logger(__name__)

BIZ_TYPE_TASK = "task"


def _parse_file_ids(raw: Any) -> list[int]:
    """解析 `task_subtask.file_ids`。数据库里是 JSON，驱动可能返回 list/str/None。"""
    if raw is None:
        return []
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            raw = json.loads(text)
        except (ValueError, TypeError):
            return []
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[int] = []
    for item in raw:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return out


def build_plan(db: Session, only_file_ids: set[int] | None = None) -> list[tuple[int, int]]:
    """返回 `[(file_id, task_id), ...]`：待回填的附件及其应归属的任务。

    只收集 `biz_type IS NULL AND biz_id IS NULL` 的文件；同一文件被多个子任务引用时，
    取**最早出现的那个任务**（通常是真实归属），并记录冲突（同一文件跨任务引用属异常数据）。
    """
    # 1) 取所有「未归属」的附件 id
    unowned = set(
        db.execute(
            select(FileObject.id).where(
                FileObject.biz_type.is_(None),
                FileObject.biz_id.is_(None),
            )
        )
        .scalars()
        .all()
    )
    if only_file_ids:
        unowned &= {int(i) for i in only_file_ids}
    if not unowned:
        return []

    # 2) 扫子任务的 file_ids，建立 file_id → task_id 映射
    plan: list[tuple[int, int]] = []
    seen: dict[int, int] = {}
    conflicts: list[tuple[int, int, int]] = []

    rows = db.execute(select(TaskSubtask.task_id, TaskSubtask.file_ids).order_by(TaskSubtask.id.asc())).all()
    for task_id, raw in rows:
        if task_id is None:
            continue
        for fid in _parse_file_ids(raw):
            if fid not in unowned:
                continue
            if fid in seen:
                if seen[fid] != int(task_id):
                    conflicts.append((fid, seen[fid], int(task_id)))
                continue
            seen[fid] = int(task_id)

    for fid, tid in seen.items():
        plan.append((fid, tid))

    if conflicts:
        logger.warning(
            "发现 %d 个附件被多个子任务引用（已取最先出现的任务，请人工复核）：%s",
            len(conflicts),
            conflicts[:10],
        )
    return sorted(plan)


def apply_plan(db: Session, plan: list[tuple[int, int]], *, dry_run: bool = False) -> dict[str, Any]:
    """执行回填。`dry_run=True` 时只打印不写库。"""
    changed: list[dict[str, Any]] = []
    for fid, tid in plan:
        row = db.get(FileObject, fid)
        if row is None:
            continue
        # 二次确认（防并发/重复执行时被别的流程改过）
        if row.biz_type is not None or row.biz_id is not None:
            continue
        before = {"biz_type": row.biz_type, "biz_id": row.biz_id}
        if not dry_run:
            # 用 UPDATE 而非 setattr，避免触发模型层其它副作用；条件里再挡一次并发
            db.execute(
                update(FileObject)
                .where(
                    FileObject.id == fid,
                    FileObject.biz_type.is_(None),
                    FileObject.biz_id.is_(None),
                )
                .values(biz_type=BIZ_TYPE_TASK, biz_id=int(tid))
            )
        changed.append(
            {
                "file_id": fid,
                "filename": row.filename,
                "task_id": tid,
                "before": before,
                "after": {"biz_type": BIZ_TYPE_TASK, "biz_id": int(tid)},
            }
        )
    if not dry_run:
        db.commit()
    return {"total": len(changed), "dry_run": dry_run, "items": changed}


def run(*, dry_run: bool = False, only_file_ids: set[int] | None = None) -> dict[str, Any]:
    """脚本入口（CLI 与 `python scripts/...` 共用）。"""
    db = SessionLocal()
    try:
        plan = build_plan(db, only_file_ids)
        if not plan:
            print("没有需要修复的子任务附件（全部已归属，或没有历史数据）")
            return {"total": 0, "dry_run": dry_run, "items": []}
        result = apply_plan(db, plan, dry_run=dry_run)
        mode = "【试运行·未写库】" if dry_run else "【已执行】"
        # ⚠️ 明细用 print 而不是 logger：日志 handler 在部分终端下会把中文打成乱码，
        # 而这份输出是给运维人员核对/回滚用的，必须可读。
        print(f"{mode} 计划修复 {result['total']} 个附件的归属：")
        for item in result["items"]:
            print(
                f"  file#{item['file_id']}  {item['filename']}  →  "
                f"biz_type={item['after']['biz_type']}  biz_id={item['after']['biz_id']}"
            )
        ids = [i["file_id"] for i in result["items"]]
        print(f"涉及文件 id（回滚用）：{','.join(str(i) for i in ids)}")
        return result
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="修复历史子任务附件缺少 biz_type/biz_id 的问题（v1.18）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写库（正式环境建议先跑这个）")
    parser.add_argument("--file-ids", default=None, help="只修指定的文件 id，逗号分隔（如 12,15,20）")
    args = parser.parse_args(argv)

    only: set[int] | None = None
    if args.file_ids:
        try:
            only = {int(x.strip()) for x in args.file_ids.split(",") if x.strip()}
        except ValueError:
            print("--file-ids 必须是逗号分隔的数字", file=sys.stderr)
            return 2

    result = run(dry_run=args.dry_run, only_file_ids=only)
    print(
        f"{'[DRY-RUN] ' if args.dry_run else ''}完成：修复候选 {result['total']} 条"
        + ("（未写库）" if args.dry_run else "")
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
