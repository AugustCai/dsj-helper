"""建单「提出人」历史候选（第 11 轮）。

用户需求原话：「任务的提出人优化，加载之前任务填过的反馈人，可以选可以填」。

契约（`GET /tasks/reporter-candidates`）：
- 按 `reporter_name` 聚合，**最近用过的在前**，带 `org/contact/user_id/times`；
- `scope=mine`（默认）只统计当前用户建过的任务，**不能看到别人建的单的提出人**；
- `scope=all` 需 `can_see_all_tasks()`（data_scope 为 TEAM/ALL 或管理员），否则 403 **不静默降级**；
- `keyword` 支持姓名/所属/联系方式模糊搜索；
- 路由必须排在 `/tasks/{task_id}` 之前（否则 `reporter-candidates` 被当成 id → 422）；
- 空数据返回空列表而不是 500；提出人为空串的历史任务不参与聚合。
"""
from __future__ import annotations

import uuid

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


def _create(ctx, who="alice", **payload):
    body = {"task_type": "ops", "title": "候选测试任务", "reporter_name": "张伟", "description": "问题"}
    body.setdefault("category_id", ctx.categories["ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _candidates(ctx, who="alice", **params):
    return ctx.client().get(f"{BASE}/tasks/reporter-candidates", params=params, headers=ctx.headers(who))


# ====================================================================== 路由 / 鉴权
def test_route_not_shadowed_by_task_id(b3):
    """`/tasks/reporter-candidates` 不能被 `{task_id}` 抢占（抢占了就是 422）。"""
    r = _candidates(b3)
    assert r.status_code == 200, r.text
    assert "items" in r.json()


def test_requires_login(b3):
    assert b3.client().get(f"{BASE}/tasks/reporter-candidates").status_code == 401


# ====================================================================== 聚合口径
def test_empty_when_no_tasks(b3):
    assert _candidates(b3).json()["items"] == []


def test_aggregates_by_name_with_latest_contact(b3):
    _create(b3, reporter_name="张伟", reporter_org="老组织")
    _create(b3, reporter_name="张伟", reporter_org="交易组", reporter_contact="wx-zhangwei")
    _create(b3, reporter_name="李娜")

    items = _candidates(b3).json()["items"]
    names = [i["name"] for i in items]
    assert names == ["李娜", "张伟"], names  # 最近的在前
    zhang = [i for i in items if i["name"] == "张伟"][0]
    assert zhang["times"] == 2
    # 同姓名取**最新一次**的所属/联系方式（选了就能一起带出来）
    assert zhang["org"] == "交易组"
    assert zhang["contact"] == "wx-zhangwei"
    assert zhang["last_task_id"] > 0
    assert zhang["last_used_at"]


def test_blank_reporter_excluded(b3):
    """提出人为空串的历史任务（预警转任务可能留空）不参与聚合。"""
    _create(b3, reporter_name="王强")
    from app.db.session import SessionLocal
    from app.modules.task.models import Task

    db = SessionLocal()
    try:
        # 唯一单号 + 幂等：MySQL 测试库是模块级复用的，固定单号第二次跑会撞 uk_task_no
        db.add(
            Task(
                task_no=f"TSK-20990101-{uuid.uuid4().int % 10000:04d}",
                title="空提出人",
                status="pending_receive",
                priority="P3",
                category_id=b3.categories["ops_other"],
                task_type="ops",
                reporter_name="",
                owner_id=b3.users["alice"]["id"],
                created_by=b3.users["alice"]["id"],
                content_md="",
            )
        )
        db.commit()
    finally:
        db.close()
    names = [i["name"] for i in _candidates(b3).json()["items"]]
    assert "" not in names
    assert "王强" in names


# ====================================================================== scope
def test_scope_mine_isolated_from_others(b3):
    _create(b3, who="bob", reporter_name="bob的人")
    _create(b3, who="alice", reporter_name="alice的人")
    mine = [i["name"] for i in _candidates(b3, who="alice").json()["items"]]
    assert "alice的人" in mine
    assert "bob的人" not in mine, "默认只能看到自己建过的单的提出人"


def test_scope_all_requires_data_scope(b3):
    """ob/运维人员 data_scope=SELF，`scope=all` 必须 403（不静默降级成 mine）。"""
    r = _candidates(b3, who="bob", scope="all")
    assert r.status_code == 403, r.text
    admin = _candidates(b3, who="admin", scope="all")
    assert admin.status_code == 200, admin.text
    assert admin.json()["scope"] == "all"


def test_invalid_scope_422(b3):
    assert _candidates(b3, scope="whatever").status_code == 422


# ====================================================================== keyword
def test_keyword_matches_org(b3):
    _create(b3, reporter_name="张伟", reporter_org="交易组")
    _create(b3, reporter_name="李娜", reporter_org="风控组")
    hit = [i["name"] for i in _candidates(b3, keyword="交易").json()["items"]]
    assert "张伟" in hit and "李娜" not in hit


def test_limit_capped(b3):
    for i in range(5):
        _create(b3, reporter_name=f"人{i}")
    items = _candidates(b3, limit=2).json()["items"]
    assert len(items) == 2


# ====================================================================== 选中即落库（建单链路）
def test_selected_candidate_roundtrip(b3):
    """从历史里选中一个提出人 → 建单把 org/contact/user_id 一起写进去 → 下次候选里还是它。"""
    first = _create(
        b3,
        reporter_name="周敏",
        reporter_org="产品组",
        reporter_contact="dingtalk-zhoumin",
        reporter_user_id=b3.users["bob"]["id"],
    )
    detail = ctx_get(b3, first["id"])
    assert detail["reporter"]["name"] == "周敏"
    assert detail["reporter"]["org"] == "产品组"
    assert detail["reporter"]["contact"] == "dingtalk-zhoumin"
    assert detail["reporter"]["user_id"] == b3.users["bob"]["id"]
    assert detail["reporter"]["is_internal"] is True

    cand = [i for i in _candidates(b3, who="alice").json()["items"] if i["name"] == "周敏"][0]
    assert cand["org"] == "产品组"
    assert cand["contact"] == "dingtalk-zhoumin"
    assert cand["user_id"] == b3.users["bob"]["id"]


def ctx_get(ctx, task_id):
    r = ctx.client().get(f"{BASE}/tasks/{task_id}", headers=ctx.headers("alice"))
    assert r.status_code == 200, r.text
    return r.json()
