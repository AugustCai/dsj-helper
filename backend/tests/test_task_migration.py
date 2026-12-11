"""历史数据映射与回填（docs/18 §6.1 / D3 / R5）。

覆盖：
1. 旧状态 → 新状态：`open→pending_receive`、`in_progress→processing`、`pending→processing`，
   `draft/resolved/closed` 保持不变；
2. `assignee_id` 按 `owner_id` 回填、`assigned_at` 按 `updated_at`；
3. `received_by` 按「谁创建谁负责」回填（`COALESCE(created_by, owner_id)`）；
4. **`reminder_sent_at` 不回填**（§6.1 注意 2）；
5. 迁移幂等：重复执行不报错。

迁移实现见 `migrations/versions/0005_ops_task_flow.py`；这里直接复刻其中的 SQL 逻辑在 SQLite 上验证，
并断言 ORM 默认值 / 状态常量与文档一致。
"""
from __future__ import annotations

from sqlalchemy import text

from app.modules.task.models import (
    LEGACY_TASK_STATUSES,
    OPS_STATUSES,
    TASK_STATUS_ACTIVE,
    TASK_STATUSES,
    TASK_TYPES,
)



def _ops_other_id(db) -> int:
    """取「运维任务 / 其他工作」分类 id（docs/22 起 `task.category_id` NOT NULL）。"""
    from app.modules.task.categories import get_default_category
    from app.modules.task.models import TaskCategory

    row = get_default_category(db, "ops")
    if row is not None:
        return int(row.id)
    row = TaskCategory(task_type="ops", code="ops_other", name="其他工作", is_system=True, enabled=True, sort=8)
    db.add(row)
    db.flush()
    return int(row.id)

# ====================================================================== 常量口径
def test_status_constants_match_docs():
    """7 态（docs/18 §4.1）+ 挂起（第 13 轮需求 5）+ 旧 6 态（专项任务）都必须在合法集合里。

    ⚠️ 第 13 轮新增 `suspended`：它是**未闭环**的独立状态（挂起后列表排最后、可恢复），
    因此进入 `OPS_STATUSES`，但不属于旧的 7 态集合，这里单独断言以保持历史语义清晰。
    """
    assert OPS_STATUSES == [
        "pending_receive",
        "received",
        "assigned",
        "processing",
        "suspended",
        "resolved",
        "closed",
    ]
    assert "suspended" in TASK_STATUS_ACTIVE, "挂起是未闭环状态，必须算进待办/漏斗口径"
    for s in ("draft", "open", "in_progress", "pending"):
        assert s in LEGACY_TASK_STATUSES
        assert s in TASK_STATUSES
    assert set(OPS_STATUSES) | set(LEGACY_TASK_STATUSES) == set(TASK_STATUSES)
    assert TASK_TYPES == ["ops", "project"]

def test_status_mapping_table():
    """docs/18 §6.1 状态映射（旧状态 → 新状态）。"""
    mapping = {
        "open": "pending_receive",
        "in_progress": "processing",
        "pending": "processing",
    }
    assert mapping["open"] == "pending_receive"
    for old, new in mapping.items():
        assert new in OPS_STATUSES
        assert old not in OPS_STATUSES


# ====================================================================== 迁移 SQL（复刻 0005 的逻辑）
def _seed_legacy_rows(db):
    from datetime import datetime

    from app.modules.task.models import Task

    rows = {}
    for i, (status, owner, creator) in enumerate(
        [
            ("open", 11, 11),
            ("in_progress", 12, 11),
            ("pending", 13, None),
            ("draft", 14, 14),
            ("resolved", 15, 11),
            ("closed", 16, 16),
        ]
    ):
        row = Task(
            task_no=f"LEGACY-{i}",
            title=f"历史任务 {status}",
            status=status,
            priority="P2",
            category_id=_ops_other_id(db),  # docs/22：分类必填（旧 category 列已删除）
            source="manual",
            content_md="历史正文",
            reporter_name="",
            owner_id=owner,
            created_by=creator,
            due_at=datetime(2026, 1, 1),
            updated_at=datetime(2026, 1, 2),
            created_at=datetime(2026, 1, 2),
        )
        db.add(row)
        db.flush()
        rows[status] = row
    db.commit()
    return rows


def _run_migration_sql(db):
    """复刻 `0005_ops_task_flow._migrate_status` + `_backfill`。"""
    for old, new in (("open", "pending_receive"), ("in_progress", "processing"), ("pending", "processing")):
        db.execute(text(f"UPDATE task SET status='{new}' WHERE status='{old}'"))
    db.execute(
        text(
            "UPDATE task SET assignee_id=owner_id, assigned_at=updated_at "
            "WHERE status IN ('processing','resolved','closed') AND assignee_id IS NULL AND owner_id IS NOT NULL"
        )
    )
    db.execute(
        text(
            "UPDATE task SET received_by=COALESCE(created_by, owner_id), received_at=created_at "
            "WHERE status IN ('received','assigned','processing','resolved','closed') AND received_by IS NULL"
        )
    )
    db.commit()


def test_legacy_status_mapping_and_backfill(db):
    rows = _seed_legacy_rows(db)
    _run_migration_sql(db)

    for row in rows.values():
        db.refresh(row)

    assert rows["open"].status == "pending_receive"
    assert rows["in_progress"].status == "processing"
    assert rows["pending"].status == "processing"
    assert rows["draft"].status == "draft", "draft 保持不变"
    assert rows["resolved"].status == "resolved"
    assert rows["closed"].status == "closed"

    # assignee 回填
    assert rows["in_progress"].assignee_id == rows["in_progress"].owner_id
    assert rows["in_progress"].assigned_at is not None
    assert rows["open"].assignee_id is None, "pending_receive 不应有处理人"

    # received_by 回填（谁创建谁负责；创建人为空用 owner 兜底）
    assert rows["in_progress"].received_by == 11
    assert rows["pending"].received_by == 13, "创建人为空时用 owner_id 兜底"
    assert rows["closed"].received_by == 16

    # reminder_sent_at 不回填
    assert all(r.reminder_sent_at is None for r in rows.values())


def test_migration_is_idempotent(db):
    _seed_legacy_rows(db)
    _run_migration_sql(db)
    _run_migration_sql(db)  # 第二次不应报错或改变结果
    rows = db.execute(text("SELECT status, COUNT(*) FROM task GROUP BY status")).all()
    counts = dict(rows)
    assert counts.get("pending_receive") == 1
    assert counts.get("processing") == 2
    assert counts.get("draft") == 1


def test_new_column_defaults(db):
    """新列默认值：task_type=ops、rejected_count=0、reporter_name=''。"""
    from app.modules.task.models import Task

    row = Task(
        task_no="DEFAULTS-1",
        title="默认值",
        status="received",
        priority="P2",
        category_id=_ops_other_id(db),  # docs/22：分类必填（旧 category 列已删除）
        source="manual",
        content_md="",
        owner_id=1,
    )
    db.add(row)
    db.flush()
    db.refresh(row)
    assert row.task_type == "ops"
    assert row.rejected_count == 0
    assert row.reporter_name == ""
    assert row.reminder_sent_at is None
    assert row.confirmed_by is None


def test_template_table_removed_by_task_category_refactor(db):
    """docs/22 §7.3：`TaskTemplate` / `task_template` 已整体删除，改为 `TaskCategory`。

    （原用例断言 `task_template.task_type` 默认 project；模板表已删除，改为守"模板类不再存在 +
    分类表的 `task_type` 默认仍是 ops"这条新口径。）
    """
    import app.modules.task.models as task_models

    assert not hasattr(task_models, "TaskTemplate"), "TaskTemplate 应已随 docs/22 删除"

    from app.modules.task.models import TaskCategory

    row = TaskCategory(code="c_newcat", name="新分类")
    db.add(row)
    db.flush()
    db.refresh(row)
    assert row.task_type == "ops"  # 一级默认运维任务（docs/22 §3.1）
