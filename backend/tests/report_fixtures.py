"""报告中心（docs/25 个人周报）测试公共夹具。

## 为什么不用 `db` / `client` 全局夹具

`conftest.py` 的 `db` 没有预置用户与权限；本模块的接口都需要登录态与权限码。
这里复用 `test_b3_sample.b3`（已有 3 个用户 + 角色 + 权限 + 任务分类），
并在其基础上：

1. 补齐周报相关权限码（`REPORT_PERMS`）；
2. 提供 `stub_ai()` —— **不真的调 AI**（`AI_ENABLED=false` 时天然降级，但我们要测 AI 成功分支）；
3. 提供 `make_task()` —— 造一条"本周他干的活"的任务（含处理记录）；
4. 提供 `run_worker()` —— 同步消费一条队列（`report_jobs.run_tick(block=False)`）。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

# 周报相关权限码（以**权限码**形式授予角色；前端 v-has-perm 用的也是这些字符串）
#
# 注意：这里**刻意不含 `report:view:all`**——b3 夹具里 alice/bob 共用同一个角色，
# 一旦给角色授了 view:all，"他人周报不可见"的用例就永远过不了（两人互相可见）。
# 需要看全部的用例（管理员视角）走 `admin` 账号（`is_admin` 短路）。
REPORT_PERMS = [
    "menu:report",
    "menu:sys.report_template",
    "report:view:team",
    "report:regenerate",
    "report:edit",
    "report:manage",
    "report:delete",
    "report_template:read",
    "report_template:write",
    "menu:task.list",
    "menu:task.detail",
    "task:create",
    "task:edit",
    "task:receive",
    "task:start",
    "task:progress",
    "task:submit",
    "task:confirm",
    "task:reject",
]


@pytest.fixture()
def rp(request):
    """在 b3 基础上：给 alice/bob/admin 补周报权限，并返回同一个 ctx。

    ⚠️ `b3` 定义在 `test_b3_sample.py` 里（**不是 conftest**），pytest 只能通过
    "同名 fixture 在被导入到 conftest 的那个文件"发现它。这里**自己请求 `b3`**——
    `b3` 已被 conftest 间接导入，所以能解析到。
    """
    b3 = request.getfixturevalue("b3")
    from app.modules.user.models import SysPermission, SysRole, SysRolePermission

    db = b3.db
    role = db.execute(select(SysRole).where(SysRole.code == "b3_operator")).scalars().first()
    assert role is not None
    for code in REPORT_PERMS:
        perm = db.execute(select(SysPermission).where(SysPermission.code == code)).scalars().first()
        if perm is None:
            perm = SysPermission(code=code, name=code, module=code.split(":")[0])
            db.add(perm)
            db.flush()
        exists = db.execute(
            select(SysRolePermission).where(
                SysRolePermission.role_id == role.id, SysRolePermission.permission_id == perm.id
            )
        ).scalars().first()
        if exists is None:
            db.add(SysRolePermission(role_id=role.id, permission_id=perm.id))
    db.commit()
    return b3


def this_week_monday() -> date:
    """**业务口径**的本周周一（北京时间自然日）。"""
    from app.core.timeutil import today_local

    today = today_local()
    return today - timedelta(days=today.weekday())


def make_task(
    db: Any,
    *,
    owner_id: int,
    title: str = "测试任务",
    closed: bool = True,
    actor_id: int | None = None,
    task_type: str = "ops",
    category_id: int | None = None,
    stop_reason: str | None = None,
    created_offset_days: int = 0,
    with_progress: bool = True,
) -> Any:
    """造一条任务；`closed=True` 时本周闭环，并写一条本周的处理记录（归属 `actor_id`）。"""
    from app.core.timeutil import local_day_start_utc, now_utc
    from app.db.seed_templates import seed_task_categories
    from app.modules.task.models import Task, TaskCategory, TaskProgress

    if category_id is None:
        seed_task_categories(db)
        row = db.execute(select(TaskCategory).where(TaskCategory.task_type == task_type).limit(1)).scalars().first()
        assert row is not None, "没有可用的任务分类"
        category_id = int(row.id)

    now = now_utc()
    closed_at = now if closed else None
    payload: dict[str, Any] = dict(
        task_no=f"TSK-{now.strftime('%Y%m%d')}-{abs(hash(title)) % 10000:04d}",
        title=title,
        task_type=task_type,
        category_id=category_id,
        status="closed" if closed else "processing",
        priority="P2",
        source="manual",
        content_md="",
        owner_id=owner_id,
        assignee_id=owner_id,
        received_by=owner_id,
        created_by=owner_id,
        created_at=now - timedelta(days=created_offset_days),
        updated_at=now,
        closed_at=closed_at,
        submitted_at=now if closed else None,
    )
    # `stop_reason` 属于 `0016_task_stop_suspend`（本分支可能还没有该列）→ 有才设
    from app.modules.task.models import Task as _Task

    if stop_reason is not None and hasattr(_Task, "stop_reason"):
        payload["stop_reason"] = stop_reason
    task = Task(**payload)
    db.add(task)
    db.flush()

    if with_progress:
        db.add(
            TaskProgress(
                task_id=int(task.id),
                actor_id=int(actor_id or owner_id),
                action="confirm" if closed else "process",
                content="本周处理：定位并修复",
                created_at=now - timedelta(minutes=30),
            )
        )
        db.flush()
    return task


class FakeAI:
    """`ai_provider.call_ai` 的测试替身：可控成功 / 失败 / 降级。"""

    def __init__(self, content: str = "本周完成巡检与修复工作。", *, degraded: bool = False) -> None:
        self.content = content
        self.degraded = degraded
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, db, **kwargs) -> Any:
        from app.modules.ai.provider import AiResult

        self.calls.append(kwargs)
        if self.degraded:
            return AiResult(content="", model="fake", degraded=True, error="boom", status="failed")
        return AiResult(content=self.content, model="fake-model", degraded=False, status="success")


@pytest.fixture()
def stub_ai(monkeypatch):
    """把 AI 调用替换成假实现，返回 `FakeAI` 实例（可改内容 / 断言被调用参数）。"""
    from app.modules.ai import provider as ai_provider

    fake = FakeAI()
    monkeypatch.setattr(ai_provider, "call_ai", fake)
    return fake


def run_worker(db: Any) -> dict[str, Any] | None:
    """同步消费一条队列（无睡眠、不起线程）。"""
    from app.worker import report_jobs

    return report_jobs.run_tick(db, block=False)


def drain_worker(db: Any, limit: int = 20) -> list[dict[str, Any]]:
    outs: list[dict[str, Any]] = []
    for _ in range(limit):
        out = run_worker(db)
        if out is None:
            break
        outs.append(out)
    return outs


__all__ = [
    "REPORT_PERMS",
    "rp",
    "this_week_monday",
    "make_task",
    "stub_ai",
    "FakeAI",
    "run_worker",
    "drain_worker",
]
