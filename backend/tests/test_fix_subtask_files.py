"""子任务附件归属修复脚本回归（v1.18）

覆盖 `app/cli/fix_subtask_files.py`：

1. `_parse_file_ids()` 能解析 MySQL JSON / 字符串 / None / 脏数据；
2. `build_plan()` 只收集 `biz_type IS NULL AND biz_id IS NULL` 的文件；
3. `apply_plan()` 正确回填 `biz_type='task'` + `biz_id=task_id`；
4. **不覆盖已有归属**（幂等的前提）；
5. `dry_run` 不写库；
6. 同一文件被多个子任务引用时取最先出现的任务、不报错。
"""
from __future__ import annotations

import json

import pytest

from app.cli.fix_subtask_files import BIZ_TYPE_TASK, _parse_file_ids, apply_plan, build_plan
from app.modules.file.models import FileObject
from app.modules.task.models import Task, TaskSubtask


def _file(db, *, fid_note: str = "f", biz_type=None, biz_id=None, uploader=1) -> FileObject:
    row = FileObject(
        object_key=f"fix-test/{fid_note}-{biz_type}-{biz_id}",
        filename=f"{fid_note}.txt",
        mime="text/plain",
        size=10,
        is_image=False,
        biz_type=biz_type,
        biz_id=biz_id,
        uploaded_by=uploader,
    )
    db.add(row)
    db.flush()
    return row


def _category_id(db) -> int:
    """取/建一个可用分类（`task.category_id` NOT NULL，本测试不关心分类语义）。"""
    from app.modules.task.models import TaskCategory

    row = db.query(TaskCategory).first()
    if row is None:
        row = TaskCategory(
            task_type="ops",
            code="ops_other",
            name="其他工作",
            enabled=True,
            is_system=False,
            sort=0,
        )
        db.add(row)
        db.flush()
    return int(row.id)


def _task(db) -> Task:
    row = Task(
        task_no=f"FIX-{db.query(Task).count() + 1}",
        title="修复脚本测试",
        status="received",
        owner_id=1,
        category_id=_category_id(db),
    )
    db.add(row)
    db.flush()
    return row


def _subtask(db, task: Task, file_ids: list[int] | None = None) -> TaskSubtask:
    row = TaskSubtask(
        task_id=task.id,
        title="步骤",
        status="todo",
        sort=0,
        source="manual",
        created_by=1,
        file_ids=file_ids,
    )
    db.add(row)
    db.flush()
    return row


# ====================================================================== 1. 解析
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, []),
        ([1, 2], [1, 2]),
        ("[1, 2]", [1, 2]),
        ('[3]', [3]),
        (b"[4]", [4]),
        ("", []),
        ("not-json", []),
        ([1, "2", "x", None], [1, 2]),
        ({"a": 1}, []),
    ],
)
def test_parse_file_ids(raw, expected):
    assert _parse_file_ids(raw) == expected


# ====================================================================== 2/3. 计划与回填
def test_build_and_apply_plan(db):
    task = _task(db)
    f1 = _file(db, fid_note="a")
    f2 = _file(db, fid_note="b")
    _subtask(db, task, [f1.id, f2.id])

    plan = build_plan(db)
    assert sorted(plan) == sorted([(f1.id, task.id), (f2.id, task.id)])

    out = apply_plan(db, plan)
    assert out["total"] == 2
    db.expire_all()
    for fid in (f1.id, f2.id):
        row = db.get(FileObject, fid)
        assert row.biz_type == BIZ_TYPE_TASK
        assert row.biz_id == task.id


def test_skips_already_owned_files(db):
    """已有归属的文件**绝不能被覆盖**（否则会把别人的附件改走）。"""
    task = _task(db)
    owned = _file(db, fid_note="owned", biz_type="task", biz_id=999)
    free = _file(db, fid_note="free")
    _subtask(db, task, [owned.id, free.id])

    plan = build_plan(db)
    assert plan == [(free.id, task.id)]

    apply_plan(db, plan)
    db.expire_all()
    assert db.get(FileObject, owned.id).biz_id == 999, "已有归属必须保持原样"
    assert db.get(FileObject, free.id).biz_id == task.id


def test_dry_run_does_not_write(db):
    task = _task(db)
    f = _file(db, fid_note="dry")
    _subtask(db, task, [f.id])

    plan = build_plan(db)
    out = apply_plan(db, plan, dry_run=True)
    assert out["total"] == 1
    assert out["dry_run"] is True

    db.expire_all()
    row = db.get(FileObject, f.id)
    assert row.biz_type is None and row.biz_id is None, "dry-run 不得写库"


def test_idempotent_second_run(db):
    """重复执行：第一次改完，第二次计划为空。"""
    task = _task(db)
    f = _file(db, fid_note="idem")
    _subtask(db, task, [f.id])

    apply_plan(db, build_plan(db))
    db.expire_all()
    assert build_plan(db) == [], "第二次执行不应再有待修复项"


def test_conflicting_references_use_first(db):
    """同一文件被两个子任务引用：取最先出现的任务，不抛异常。"""
    t1 = _task(db)
    t2 = _task(db)
    f = _file(db, fid_note="conflict")
    _subtask(db, t1, [f.id])
    _subtask(db, t2, [f.id])

    plan = build_plan(db)
    assert plan == [(f.id, t1.id)]


def test_only_file_ids_filter(db):
    task = _task(db)
    f1 = _file(db, fid_note="pick1")
    f2 = _file(db, fid_note="pick2")
    _subtask(db, task, [f1.id, f2.id])

    plan = build_plan(db, only_file_ids={f1.id})
    assert plan == [(f1.id, task.id)]


def test_files_not_referenced_by_any_subtask_untouched(db):
    """没有任何子任务引用的附件（如问题描述附件）保持原样，脚本不猜。"""
    task = _task(db)
    referenced = _file(db, fid_note="ref")
    orphan = _file(db, fid_note="orphan")
    _subtask(db, task, [referenced.id])

    plan = build_plan(db)
    assert plan == [(referenced.id, task.id)]

    apply_plan(db, plan)
    db.expire_all()
    assert db.get(FileObject, orphan.id).biz_type is None
