#!/usr/bin/env python3
"""把**历史平铺对象**整理进按业务分目录的新结构（一次性、幂等、可 dry-run）。

## 背景

本轮之前所有上传都平铺在 `STORAGE_LOCAL_DIR/` 根目录（`{uuid}.ext`）；
现在新写入已按业务分目录（见 `app/core/storage_paths.py`）：

```
projects/<pid>/docs/            专项文档
projects/<pid>/task-<tid>/      专项下某任务的附件
tasks/<tid>/                    非专项任务的附件
imports/<job_id>/               导入临时文件
```

本脚本把**已存在的**对象搬到对应目录，并回写 `project_document.object_key` /
`project_document_version.object_key` / `file_object.object_key`。

## 用法

```bash
cd backend
python3 scripts/reorganize_storage.py --dry-run    # 只看要搬什么（默认行为，安全）
python3 scripts/reorganize_storage.py --apply      # 真正执行
```

## 安全设计

- **默认 dry-run**：不加 `--apply` 只打印计划，不动任何字节/记录。
- **幂等**：已在目标目录的对象跳过；重复执行无副作用。
- **先搬成功再改库**：`relocate` 返回新 key 后才写 `object_key`，中途失败保持旧 key（对象仍在旧位置可读）。
- **只读搬运**：不改内容、不改文件名语义（新 key 保留原扩展名）。
- **库名守卫**：复用 `core/dbguard`，连错库直接退出。
- 每个对象独立 try/except：单个异常不影响整体。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core import storage_paths  # noqa: E402
from app.core.logging import get_logger  # noqa: E402
from app.core.storage import get_store  # noqa: E402

logger = get_logger(__name__)


def _plan(db) -> list[tuple[str, object, str | None]]:
    """生成搬迁计划：`[(说明, ORM 行, 目标前缀)]`。"""
    plan: list[tuple[str, object, str | None]] = []

    # ---- 专项文档 + 历史版本
    try:
        from app.modules.project.document_models import ProjectDocument, ProjectDocumentVersion

        docs = db.execute(select(ProjectDocument)).scalars().all()
        by_id = {d.id: d for d in docs}
        for d in docs:
            plan.append((f"专项文档 #{d.id} {d.name}", d, storage_paths.project_docs(d.project_id)))
        for v in db.execute(select(ProjectDocumentVersion)).scalars().all():
            parent = by_id.get(v.document_id)
            if parent is None:
                continue
            plan.append((f"文档版本 #{v.id} (doc {v.document_id})", v, storage_paths.project_docs(parent.project_id)))
    except Exception as exc:  # noqa: BLE001
        logger.warning("跳过专项文档（模型未就绪）：%s", exc)

    # ---- 任务附件（file_object）
    try:
        from app.modules.file.models import FileObject
        from app.modules.task.models import Task

        task_project: dict[int, int | None] = {}
        for t in db.execute(select(Task.id, Task.project_id)).all():
            task_project[int(t[0])] = int(t[1]) if t[1] else None
        for f in db.execute(select(FileObject).where(FileObject.biz_type == "task")).scalars().all():
            pid = task_project.get(int(f.biz_id)) if f.biz_id else None
            plan.append((f"任务附件 #{f.id} {f.filename}", f, storage_paths.project_task(pid, f.biz_id)))
    except Exception as exc:  # noqa: BLE001
        logger.warning("跳过任务附件（模型未就绪）：%s", exc)

    return plan


def run(apply: bool = False) -> dict[str, int]:
    from app.core.config import settings
    from app.core.dbguard import assert_owned_database
    from app.db.session import SessionLocal

    assert_owned_database(settings.DB_NAME, operation="reorganize_storage")
    db = SessionLocal()
    stats = {"total": 0, "moved": 0, "skipped": 0, "failed": 0}
    try:
        plan = _plan(db)
        stats["total"] = len(plan)
        store = get_store()
        for label, row, prefix in plan:
            key = getattr(row, "object_key", None)
            if not key:
                stats["skipped"] += 1
                continue
            clean = str(prefix or "")
            if clean and key.startswith(clean + "/"):
                stats["skipped"] += 1
                continue
            if not apply:
                print(f"[dry-run] {label}: {key}  ->  {prefix or '(root)'}/")
                continue
            try:
                new_key = store.relocate(key, prefix)
                if new_key and new_key != key:
                    row.object_key = new_key
                    db.flush()
                    stats["moved"] += 1
                    print(f"[moved] {label}: {key} -> {new_key}")
                else:
                    stats["skipped"] += 1
            except Exception as exc:  # noqa: BLE001 - 单个失败不影响其它
                db.rollback()
                stats["failed"] += 1
                logger.warning("搬迁失败 %s (%s)：%s", label, key, exc)
        db.commit()
    finally:
        db.close()
    return stats


def main() -> int:
    apply = "--apply" in sys.argv
    if not apply:
        print("（dry-run 模式，不修改任何数据；加 --apply 真正执行）\n")
    stats = run(apply=apply)
    print("\n结果：", stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
