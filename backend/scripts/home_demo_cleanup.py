"""清理 `scripts/seed_home_demo.py` 写入的演示数据（**幂等、可重复执行**）。

删除范围（全部靠 `DEMO-` / `demo_` 前缀精确匹配，不碰真实数据）：

| 表 | 匹配条件 |
|----|----------|
| `task_subtask` | 所属 task 的 `task_no LIKE 'DEMO-TSK-%'` |
| `task` | `task_no LIKE 'DEMO-TSK-%'` |
| `project_member` / `project_phase` / `project` | 所属专项 `code LIKE 'DEMO-SP-%'` |
| `alert` | `alert_no LIKE 'DEMO-ALT-%'` |
| `resource` | `object_name LIKE 'demo_%'` |
| `ds_datasource` | `name = '演示数据源'` |

顺序：先子表后主表（本项目不用物理外键，但顺序仍然按依赖倒着删，便于 MySQL 下也安全）。

用法
----
    cd backend
    python -m scripts.home_demo_cleanup           # 执行
    python -m scripts.home_demo_cleanup --dry-run # 只看会删多少行
"""
from __future__ import annotations

import argparse
import sys


def cleanup(*, verbose: bool = False, dry_run: bool = False) -> dict[str, int]:
    """删除演示数据，返回各表删除行数。`dry_run=True` 只统计不提交。"""
    from sqlalchemy import delete, select

    from app.core.config import settings
    from app.core.dbguard import assert_owned_database
    from app.db.session import SessionLocal

    assert_owned_database(settings.DB_NAME or "", operation="演示数据清理")

    from app.modules.alert.models import Alert
    from app.modules.datasource.models import Datasource
    from app.modules.project.models import Project, ProjectMember
    from app.modules.project.phase_models import ProjectPhase
    from app.modules.resource.models import Resource
    from app.modules.task.models import Task, TaskSubtask

    db = SessionLocal()
    stats: dict[str, int] = {}
    try:
        task_ids = list(db.execute(select(Task.id).where(Task.task_no.like("DEMO-TSK-%"))).scalars().all())
        proj_ids = list(db.execute(select(Project.id).where(Project.code.like("DEMO-SP-%"))).scalars().all())

        # 子表优先
        if task_ids:
            stats["task_subtask"] = db.execute(delete(TaskSubtask).where(TaskSubtask.task_id.in_(task_ids))).rowcount or 0
        if proj_ids:
            stats["project_member"] = db.execute(delete(ProjectMember).where(ProjectMember.project_id.in_(proj_ids))).rowcount or 0
            stats["project_phase"] = db.execute(delete(ProjectPhase).where(ProjectPhase.project_id.in_(proj_ids))).rowcount or 0

        stats["task"] = db.execute(delete(Task).where(Task.task_no.like("DEMO-TSK-%"))).rowcount or 0
        stats["alert"] = db.execute(delete(Alert).where(Alert.alert_no.like("DEMO-ALT-%"))).rowcount or 0
        stats["project"] = db.execute(delete(Project).where(Project.code.like("DEMO-SP-%"))).rowcount or 0
        stats["resource"] = db.execute(delete(Resource).where(Resource.object_name.like("demo_%"))).rowcount or 0
        stats["ds_datasource"] = db.execute(delete(Datasource).where(Datasource.name == "演示数据源")).rowcount or 0

        if dry_run:
            db.rollback()
        else:
            db.commit()
        if verbose:
            total = sum(stats.values())
            tag = "[DRY-RUN] 将删除" if dry_run else "[OK] 已删除"
            print(f"{tag}演示数据 {total} 行：{stats}")
        return stats
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        print(f"[ERROR] 清理失败，已回滚：{exc}")
        raise
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清理工作台演示数据")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不提交")
    args = parser.parse_args(argv)
    cleanup(verbose=True, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
