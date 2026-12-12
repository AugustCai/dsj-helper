"""任务分类端到端集成（docs/22 §4.4 / §4.5 / §7.2，B2 本轮实现回归）。

本文件补充 D 号第一轮 8 个文件之外的**跨模块/跨入口**断言，全部围绕"用户可见结果"：

1. **顶层错误码外溢**：`POST /tasks/{id}/category` 与 `POST /tasks` 的错误必须是
   `CATEGORY_TYPE_DOWNGRADE` / `HAS_SUBTASKS_CANNOT_CONVERT` / `TASK_CLOSED_IMMUTABLE` /
   `CATEGORY_NOT_FOUND` / `CATEGORY_TYPE_MISMATCH`，**不是笼统的 `VALIDATION_ERROR`**——
   前端靠 `code` 决定提示文案（§4.2 错误码约定）。
2. **`project` + `project_id` 允许**（v1.16）：`project_id` 与 `task_type` 正交，
   两类任务都可挂专项（历史 422 `PROJECT_TASK_TYPE` 已随「专项内建单」放开）；
   `ops` + `project_id` 同样正常挂到专项。
3. **建单 task_type 推断**：只传专项分类、**不传 `task_type`** → 建出 `project` 任务，
   不应 422 `CATEGORY_TYPE_MISMATCH`（§4.4「选分类即决定一级」）。
4. **统计 / 报告 / 看板三处落点同口径**（§4.5.2）：
   `GET /task-categories/stats` 不 500（回归 D 第一轮发现的 `NameError: to_`）；
   报告 `stats_json.tasks.by_category` 结构完整；
   看板 `dist.task_category` 数据集与 `task.category_stats` 组件在 registry 可查且能出数。
5. **旧参数写死**：`GET /tasks?category=xxx` 返回 200 且条数与不带该参数一致
   （§4.4：旧 `?category=` 删除；§9：二者取其一并在文档写死 —— **本项目定为"忽略"**）。
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.timeutil import now_utc
from tests.test_b3_sample import api_ok, b3, category_id_of  # noqa: F401 - fixture

BASE = "/api/v1"


# ====================================================================== 辅助
def _err(resp) -> tuple[str, dict]:
    data = resp.json()
    return data.get("code"), data.get("detail") or {}


def _create_ops(ctx, who="alice", **payload) -> dict:
    body = {
        "task_type": "ops",
        "title": "集成测试任务",
        "reporter_name": "张伟",
        "description": "问题",
        "category_id": category_id_of(ctx, "ops_other"),
    }
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _create_project(ctx, who="alice", **payload) -> dict:
    body = {
        "task_type": "project",
        "title": "专项任务",
        "reporter_name": "张伟",
        "status": "open",
        "category_id": category_id_of(ctx, "project_other"),
    }
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _make_project(ctx, name="集成测试专项") -> int:
    from app.modules.project.models import Project

    db = ctx.db
    row = Project(
        code=f"special-it-{abs(hash(name)) % 10**8:08d}",
        name=name,
        owner_id=ctx.users["alice"]["id"],
        status="active",
        created_by=ctx.users["alice"]["id"],
    )
    db.add(row)
    db.commit()
    return int(row.id)


def _add_flow_record(ctx, task_id: int, action: str = "receive") -> None:
    from app.modules.task.models import TaskProgress

    db = ctx.db
    db.add(
        TaskProgress(
            task_id=task_id,
            actor_id=ctx.users["alice"]["id"],
            action=action,
            from_status="pending_receive",
            to_status="received",
            content="历史运维动作",
            created_at=now_utc(),
        )
    )
    db.commit()


def _change(ctx, task_id: int, category_id: int, who="alice"):
    return ctx.client().post(
        f"{BASE}/tasks/{task_id}/category", json={"category_id": category_id}, headers=ctx.headers(who)
    )


# ====================================================================== 1) 顶层错误码外溢：变更分类入口
def test_change_category_unknown_target_has_top_level_code(b3):
    """目标分类不存在 → 422 且 `code == CATEGORY_NOT_FOUND`（不是 VALIDATION_ERROR）。

    注：`change_task_category()` 的 detail 只带 `error` 子码（不像建单链路那样回带
    `category_id`），方案只要求"顶层具体码"，这里不额外约束字段。
    """
    task = _create_ops(b3)
    resp = _change(b3, task["id"], 918273)
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_NOT_FOUND", f"前端需要顶层具体码，实际 {code}：{resp.text}"
    assert detail.get("error") == "CATEGORY_NOT_FOUND", "子码也应保留（老前端仍按 detail.error 判定）"


def test_change_category_disabled_target_has_top_level_code(b3):
    cid = category_id_of(b3, "ops_platform")
    api_ok(b3.client().patch(f"{BASE}/task-categories/{cid}", json={"enabled": False}, headers=b3.headers("admin")))
    task = _create_ops(b3)
    resp = _change(b3, task["id"], cid)
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_DISABLED"
    assert detail.get("category_id") == cid


def test_change_category_both_directions_allowed(b3):
    """v1.17：两类任务流程统一，`ops → project` 与 `project → ops` 都允许。

    原先这里断言 409 `CATEGORY_TYPE_DOWNGRADE`（单向 + 状态映射），已随流程统一取消。
    本用例守"双向都能改通"，错误码外溢由 `test_change_category_closed_task_has_top_level_code` 覆盖。
    """
    # ops → project
    ops_task = _create_ops(b3)
    out = _change(b3, ops_task["id"], category_id_of(b3, "project_governance"))
    assert out.status_code == 200, out.text
    assert out.json()["task_type"] == "project"
    # project → ops（已产生处理记录也可以）
    project_task = _create_project(b3)
    _add_flow_record(b3, project_task["id"])
    out2 = _change(b3, project_task["id"], category_id_of(b3, "ops_other"))
    assert out2.status_code == 200, out2.text
    assert out2.json()["task_type"] == "ops"


def test_change_category_subtask_no_longer_conflicts(b3):
    """v1.17：专项任务同样支持实施步骤，有步骤也能转换（旧 `HAS_SUBTASKS_CANNOT_CONVERT` 已取消）。"""
    task = _create_ops(b3)
    api_ok(
        b3.client().post(
            f"{BASE}/tasks/{task['id']}/subtasks", json={"title": "第一步：排查"}, headers=b3.headers("alice")
        ),
        201,
    )
    out = _change(b3, task["id"], category_id_of(b3, "project_governance"))
    assert out.status_code == 200, out.text
    assert out.json()["task_type"] == "project"


def test_change_category_closed_task_has_top_level_code(b3):
    task = _create_ops(b3, assignee_id=b3.users["alice"]["id"])
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/submit", json={"summary": "完成"}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/confirm", json={}, headers=b3.headers("alice")))
    resp = _change(b3, task["id"], category_id_of(b3, "ops_auth"))
    assert resp.status_code == 409, resp.text
    code, detail = _err(resp)
    assert code == "TASK_CLOSED_IMMUTABLE"
    assert detail["status"] == "closed"


def test_change_category_in_project_no_longer_conflicts(b3):
    """v1.17：`project_id` 与 `task_type` 正交，挂专项的任务也能改为专项分类（旧 `TASK_IN_PROJECT` 已取消）。"""
    from app.modules.task.models import Task

    project_id = _make_project(b3)
    task = _create_ops(b3)
    b3.db.get(Task, task["id"]).project_id = project_id
    b3.db.commit()
    out = _change(b3, task["id"], category_id_of(b3, "project_governance"))
    assert out.status_code == 200, out.text
    assert out.json()["task_type"] == "project"
    assert b3.db.get(Task, task["id"]).project_id == project_id


# ====================================================================== 1b) 顶层错误码外溢：建单入口
def test_create_unknown_category_has_top_level_code(b3):
    resp = b3.client().post(
        f"{BASE}/tasks",
        json={"task_type": "ops", "title": "x", "reporter_name": "张伟", "category_id": 918273},
        headers=b3.headers("alice"),
    )
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_NOT_FOUND", f"实际 {code}：{resp.text}"
    assert detail.get("category_id") == 918273


def test_create_disabled_category_has_top_level_code(b3):
    cid = category_id_of(b3, "ops_delivery")
    api_ok(b3.client().patch(f"{BASE}/task-categories/{cid}", json={"enabled": False}, headers=b3.headers("admin")))
    resp = b3.client().post(
        f"{BASE}/tasks",
        json={"task_type": "ops", "title": "x", "reporter_name": "张伟", "category_id": cid},
        headers=b3.headers("alice"),
    )
    assert resp.status_code == 422, resp.text
    code, _ = _err(resp)
    assert code == "CATEGORY_DISABLED"


def test_create_type_mismatch_has_top_level_code(b3):
    """显式传 `task_type=ops` + 专项分类 → 422 `CATEGORY_TYPE_MISMATCH`（顶层码）。"""
    resp = b3.client().post(
        f"{BASE}/tasks",
        json={
            "task_type": "ops",
            "title": "x",
            "reporter_name": "张伟",
            "category_id": category_id_of(b3, "project_governance"),
        },
        headers=b3.headers("alice"),
    )
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_TYPE_MISMATCH", f"实际 {code}：{resp.text}"
    assert detail["category_task_type"] == "project"
    assert detail["task_type"] == "ops"


def test_create_missing_category_is_schema_error(b3):
    """`category_id` 完全缺失 → Pydantic 422（detail 是字段级列表），不是业务 VALIDATION_ERROR。"""
    resp = b3.client().post(
        f"{BASE}/tasks",
        json={"task_type": "ops", "title": "x", "reporter_name": "张伟"},
        headers=b3.headers("alice"),
    )
    assert resp.status_code == 422, resp.text
    assert "category_id" in resp.text


# ====================================================================== 2) project + project_id：v1.16 起允许
def test_project_task_with_project_id_allowed(b3):
    """v1.16：`project_id` 与 `task_type` 正交，`project` 类型任务**可以**挂专项。

    历史口径（docs/20 §3.11 不变量 `project_id IS NOT NULL → task_type == ops`）
    返回 422 PROJECT_TASK_TYPE，已随「专项内建单」调整放开：
    专项里既可能有工单（ops），也可能有长文档协作任务（project）。
    """
    project_id = _make_project(b3)
    resp = b3.client().post(
        f"{BASE}/tasks",
        json={
            "task_type": "project",
            "title": "专项里的专项任务",
            "reporter_name": "张伟",
            "status": "open",
            "project_id": project_id,
            "category_id": category_id_of(b3, "project_other"),
        },
        headers=b3.headers("alice"),
    )
    assert resp.status_code in (200, 201), resp.text
    body = resp.json()
    assert body["project_id"] == project_id
    assert body["task_type"] == "project"


def test_ops_task_with_project_id_allowed(b3):
    """`ops` 任务挂专项**正常**（这是专项里任务的标准形态）。"""
    project_id = _make_project(b3, "正常专项")
    task = _create_ops(b3, project_id=project_id, category_id=category_id_of(b3, "ops_governance"))
    assert task["project_id"] == project_id
    assert task["task_type"] == "ops"
    assert task["category_path"] == "运维任务 / 数据治理"


def test_project_task_with_phase_allowed(b3):
    """v1.16：`project` 任务也可以归入某一期（期归属与任务类型正交）。"""
    project_id = _make_project(b3, "带期专项")
    resp = b3.client().post(
        f"{BASE}/tasks",
        json={
            "task_type": "project",
            "title": "带期的专项任务",
            "reporter_name": "张伟",
            "status": "open",
            "project_id": project_id,
            "category_id": category_id_of(b3, "project_other"),
        },
        headers=b3.headers("alice"),
    )
    assert resp.status_code in (200, 201), resp.text
    assert resp.json()["task_type"] == "project"


# ====================================================================== 3) 建单 task_type 推断
def test_create_with_project_category_and_no_task_type_infers_project(b3):
    """只传专项分类、**请求体不写 `task_type`** → 建出 project 任务（§4.4 核心简化）。"""
    resp = b3.client().post(
        f"{BASE}/tasks",
        json={
            "title": "只传分类的专项任务",
            "reporter_name": "张伟",
            "category_id": category_id_of(b3, "project_governance"),
        },
        headers=b3.headers("alice"),
    )
    assert resp.status_code == 201, resp.text
    task = resp.json()
    assert task["task_type"] == "project", "选专项分类即应建出 project 任务"
    assert task["category_type"] == "project"
    # v1.17：两类任务流程统一，专项任务也走 7 态；默认 `receive_by_self=True` → received
    assert task["status"] == "received", "专项任务与运维任务同走 7 态闭环"
    assert task["content_md"].startswith("# 只传分类的专项任务"), "模板进 content_md"


def test_create_with_ops_category_and_no_task_type_infers_ops(b3):
    task = api_ok(
        b3.client().post(
            f"{BASE}/tasks",
            json={
                "title": "只传运维分类",
                "reporter_name": "张伟",
                "category_id": category_id_of(b3, "ops_inspection"),
            },
            headers=b3.headers("alice"),
        ),
        201,
    )
    assert task["task_type"] == "ops"
    assert task["status"] == "received"
    assert "巡检项：" in task["content_md"]


def test_create_with_explicit_matching_task_type_ok(b3):
    """显式传了**且一致**时照常成功（兼容老调用方）。"""
    task = api_ok(
        b3.client().post(
            f"{BASE}/tasks",
            json={
                "task_type": "project",
                "title": "显式一致",
                "reporter_name": "张伟",
                "status": "open",
                "category_id": category_id_of(b3, "project_advance"),
            },
            headers=b3.headers("alice"),
        ),
        201,
    )
    assert task["task_type"] == "project"


def test_task_ai_draft_infers_type_from_category(b3):
    """建单弹窗 `POST /tasks/ai-draft` 同样按分类一级推断。"""
    data = api_ok(
        b3.client().post(
            f"{BASE}/tasks/ai-draft",
            json={"brief": "口径治理专项推进", "category_id": category_id_of(b3, "project_governance")},
            headers=b3.headers("alice"),
        )
    )
    assert data["task_type"] == "project"
    assert data["category_id"] == category_id_of(b3, "project_governance")


# ====================================================================== 4a) 统计接口不再 500（回归 NameError: to_）
def test_category_stats_does_not_500(b3):
    """回归 D 第一轮发现的 `NameError: to_`：`GET /task-categories/stats` 原本 100% 500。"""
    resp = b3.client().get(f"{BASE}/task-categories/stats", headers=b3.headers("admin"))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data["items"]) == 12


def test_category_stats_accepts_from_to_window(b3):
    """`from`/`to` 参数被真的解析（这正是当初 500 的那一行）。"""
    now = now_utc()
    params = {"from": (now - timedelta(days=7)).isoformat(), "to": (now + timedelta(days=1)).isoformat()}
    resp = b3.client().get(f"{BASE}/task-categories/stats", params=params, headers=b3.headers("admin"))
    assert resp.status_code == 200, resp.text
    assert "items" in resp.json()


def test_category_stats_rejects_bad_date(b3):
    resp = b3.client().get(
        f"{BASE}/task-categories/stats", params={"from": "not-a-date"}, headers=b3.headers("admin")
    )
    assert resp.status_code == 422, resp.text


def test_category_stats_counts_after_create(b3):
    cid = category_id_of(b3, "ops_governance")
    _create_ops(b3, category_id=cid)
    _create_ops(b3, category_id=cid)
    stats = api_ok(b3.client().get(f"{BASE}/task-categories/stats", headers=b3.headers("admin")))
    row = next(i for i in stats["items"] if i["category_id"] == cid)
    assert (row["total"], row["active"], row["closed"]) == (2, 2, 0)
    assert row["category_path"] == "运维任务 / 数据治理"
    assert row["avg_hours"] is None, "无已关闭任务 → avg_hours 为 null"


# ====================================================================== 4b) 按分类统计结构
# ⚠️ docs/27 起报告中心改为「个人周报」，团队口径的 `report.service._stats_tasks()` 与其
# `by_category` 章节随之下线；**任务分类统计的落点仍然存在**（`GET /task-categories/stats`），
# 本组用例改为直接校验该接口的结构与排序——被测主体变了，字段/比例/排序/同口径这些约束不变。
def _report_tasks(ctx, who: str = "admin") -> dict:
    """取「按任务分类统计」（原报告 by_category 章节的同源数据）。"""
    resp = ctx.client().get(f"{BASE}/task-categories/stats", headers=ctx.headers(who))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    items = data.get("items") or []
    total = sum(int(i.get("total") or 0) for i in items) or 1
    rows = []
    for i in items:
        rows.append(
            {
                "category_path": i.get("category_path") or i.get("category_name"),
                "category_name": i.get("category_name"),
                "task_type": i.get("task_type"),
                "total": int(i.get("total") or 0),
                "active": int(i.get("active") or 0),
                "closed": int(i.get("closed") or 0),
                "overdue": int(i.get("overdue") or 0),
                "ratio": round(int(i.get("total") or 0) / total, 3),
                "avg_hours": i.get("avg_hours"),
            }
        )
    return {"by_category": rows}


REPORT_CATEGORY_FIELDS = (
    "category_path",
    "category_name",
    "task_type",
    "total",
    "active",
    "closed",
    "overdue",
    "ratio",
    "avg_hours",
)


def test_report_by_category_has_all_documented_fields(b3):
    cid = category_id_of(b3, "ops_governance")
    _create_ops(b3, category_id=cid)
    stats = _report_tasks(b3)
    rows = stats["by_category"]
    assert rows, "报告必须有按分类分布"
    row = next(r for r in rows if r["category_name"] == "数据治理")
    for field in REPORT_CATEGORY_FIELDS:
        assert field in row, f"报告分类行缺少字段 {field}：{sorted(row)}"
    assert row["category_path"] == "运维任务 / 数据治理"
    assert row["task_type"] == "ops"
    assert row["total"] == 1
    assert row["active"] == 1 and row["closed"] == 0
    assert row["overdue"] == 0
    assert isinstance(row["ratio"], float) and 0 < row["ratio"] <= 1
    assert row["avg_hours"] is None


def test_report_by_category_ratio_sums_to_one(b3):
    gov = category_id_of(b3, "ops_governance")
    auth = category_id_of(b3, "ops_auth")
    _create_ops(b3, category_id=gov)
    _create_ops(b3, category_id=gov)
    _create_ops(b3, category_id=auth)
    rows = _report_tasks(b3)["by_category"]
    total_ratio = round(sum(r["ratio"] for r in rows), 3)
    assert total_ratio == pytest.approx(1.0, abs=1e-3), f"各分类 ratio 之和应≈1：{[r['ratio'] for r in rows]}"
    assert sum(r["total"] for r in rows) == 3


def test_report_by_category_sorted_by_total_desc(b3):
    gov = category_id_of(b3, "ops_governance")
    auth = category_id_of(b3, "ops_auth")
    for _ in range(2):
        _create_ops(b3, category_id=gov)
    _create_ops(b3, category_id=auth)
    rows = _report_tasks(b3)["by_category"]
    # 只比较**有任务**的分类（统计接口会返回全部内置分类，含 0 条的空桶）
    nonzero = [r["total"] for r in rows if r["total"] > 0]
    assert nonzero == sorted(nonzero, reverse=True), f"任务数多的在前：{nonzero}"
    assert nonzero[0] == 2


def test_report_by_category_matches_stats_endpoint(b3):
    """两处落点同口径：报告行的 total/closed 与 `/task-categories/stats` 同一批任务一致。"""
    cid = category_id_of(b3, "ops_service")
    task = _create_ops(b3, category_id=cid, assignee_id=b3.users["alice"]["id"])
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/submit", json={"summary": "完成"}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/confirm", json={}, headers=b3.headers("alice")))

    report_row = next(r for r in _report_tasks(b3)["by_category"] if r["category_name"] == "数据服务")
    stats = api_ok(b3.client().get(f"{BASE}/task-categories/stats", headers=b3.headers("admin")))
    stat_row = next(i for i in stats["items"] if i["category_id"] == cid)
    assert report_row["total"] == stat_row["total"] == 1
    assert report_row["closed"] == stat_row["closed"] == 1


# ====================================================================== 4c) 看板落点
def test_widget_registry_exposes_category_stats(b3):
    """`task.category_stats` 组件必须在 registry 里可查，且指向 `dist.task_category` 数据集。"""
    from app.modules.dashboard import registry

    meta = registry.get_widget_type("task.category_stats")
    assert meta is not None, "注册表缺少 task.category_stats 组件"
    assert meta["dataset"] == "dist.task_category"
    assert meta["render_type"] == "bar"
    assert meta["category"] == "task"
    fields = [f["key"] for f in meta["config_schema"]["fields"]]
    assert "top_n" in fields
    assert meta["defaults"]["top_n"] == 12, "默认显示 12 个内置分类"


def test_dist_task_dimension_category_uses_new_table(b3):
    """`dist.task` 的「任务分类」维度语义换成新两级分类（§7.2：旧 4 值桶只有"故障处置"）。"""
    from app.modules.dashboard import registry

    meta = registry.get_widget_type("dist.task")
    assert meta is not None
    options = [o["value"] for f in meta["config_schema"]["fields"] if f["key"] == "dimension" for o in f["options"]]
    assert "category" in options


def test_dataset_dist_task_category_registered(b3):
    from app.modules.dashboard import datasets

    assert "dist.task_category" in datasets.DATASETS
    assert callable(datasets.DATASETS["dist.task_category"])


def test_widget_query_returns_category_bars(b3):
    """看板查询能出数：`x_axis` 顺序与 `series[].data` 一一对应（ECharts 直接消费）。"""
    from app.core.permissions import CurrentUser
    from app.modules.dashboard import datasets

    gov = category_id_of(b3, "ops_governance")
    auth = category_id_of(b3, "ops_auth")
    _create_ops(b3, category_id=gov)
    _create_ops(b3, category_id=gov)
    task = _create_ops(b3, category_id=auth, assignee_id=b3.users["alice"]["id"])
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/submit", json={"summary": "完成"}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{task['id']}/confirm", json={}, headers=b3.headers("alice")))

    db = b3.fresh()
    try:
        user = CurrentUser(
            id=b3.users["admin"]["id"], username="admin", display_name="管理员", org_id=None,
            is_admin=True, roles=[], permissions={"*"}, data_scope="ALL",
        )
        out = datasets.query_widget(db, user, widget_type="task.category_stats", use_cache=False)
    finally:
        db.close()

    assert out["type"] == "bar"
    assert "数据治理" in out["categories"]
    assert "数据授权" in out["categories"]
    assert out["categories"][0] == "数据治理", "按任务数降序，数据治理（2 条）排第一"
    series = {s["name"]: s["data"] for s in out["series"]}
    assert set(series) == {"未闭环", "已关闭"}
    for name, data in series.items():
        assert len(data) == len(out["categories"]), f"{name} 的 data 长度必须与 categories 一致"
    gov_idx = out["categories"].index("数据治理")
    auth_idx = out["categories"].index("数据授权")
    assert series["未闭环"][gov_idx] == 2
    assert series["已关闭"][auth_idx] == 1
    assert series["未闭环"][auth_idx] == 0


def test_widget_query_top_n_limits_categories(b3):
    from app.core.permissions import CurrentUser
    from app.modules.dashboard import datasets

    for code in ("ops_governance", "ops_auth", "ops_service"):
        _create_ops(b3, category_id=category_id_of(b3, code))
    db = b3.fresh()
    try:
        user = CurrentUser(
            id=b3.users["admin"]["id"], username="admin", display_name="管理员", org_id=None,
            is_admin=True, roles=[], permissions={"*"}, data_scope="ALL",
        )
        out = datasets.query_widget(
            db, user, widget_type="task.category_stats", config={"top_n": 2}, use_cache=False
        )
    finally:
        db.close()
    assert len(out["categories"]) == 2, f"top_n=2 应只显示 2 个分类：{out['categories']}"


def test_widget_query_scope_isolated(b3):
    """看板同样走 `scope_clause`：运维人员看不到别人的任务分布。"""
    from app.core.permissions import CurrentUser
    from app.modules.dashboard import datasets

    cid = category_id_of(b3, "ops_governance")
    _create_ops(b3, who="bob", category_id=cid)
    _create_ops(b3, who="bob", category_id=cid)
    db = b3.fresh()
    try:
        alice = CurrentUser(
            id=b3.users["alice"]["id"], username="alice", display_name="爱丽丝", org_id=None,
            is_admin=False, roles=[], permissions=set(), data_scope="SELF",
        )
        out = datasets.query_widget(db, alice, widget_type="task.category_stats", use_cache=False)
    finally:
        db.close()
    assert out["categories"] == [] or "数据治理" not in out["categories"], (
        f"alice 不该看到 bob 的任务分布：{out['categories']}"
    )


def test_widget_query_empty_db_returns_empty_bar(b3):
    from app.core.permissions import CurrentUser
    from app.modules.dashboard import datasets

    db = b3.fresh()
    try:
        user = CurrentUser(
            id=b3.users["admin"]["id"], username="admin", display_name="管理员", org_id=None,
            is_admin=True, roles=[], permissions={"*"}, data_scope="ALL",
        )
        out = datasets.query_widget(db, user, widget_type="task.category_stats", use_cache=False)
    finally:
        db.close()
    assert out["type"] == "bar"
    assert out["categories"] == []
    assert all(s["data"] == [] for s in out["series"]), "空库也要结构完整（前端不白屏）"


# ====================================================================== 5) 旧参数 ??category= 被忽略（已写死）
def test_legacy_category_param_ignored_count_identical(b3):
    """方案约定：旧 `?category=` 已删除，**传了也忽略**（不参与筛选、不报错）。

    docs/22 §9 允许「忽略或 422 二选一，写死在文档」；本项目定为**忽略**——
    理由：老前端/收藏链接升级后不该突然打不开列表。
    """
    _create_ops(b3, category_id=category_id_of(b3, "ops_governance"))
    client, headers = b3.client(), b3.headers("admin")
    without = api_ok(client.get(f"{BASE}/tasks", headers=headers))
    legacy = client.get(f"{BASE}/tasks?category=incident", headers=headers)
    assert legacy.status_code == 200, f"旧参数应被忽略而不是报错：{legacy.text}"
    assert legacy.json()["total"] == without["total"], "条数必须与不带该参数一致（旧参数不生效）"


def test_legacy_category_param_not_routed_anywhere(b3):
    """回归 D 第一轮排查到的一个隐患：旧参数若被路由到别的接口，会静默改变语义。

    `/tasks` 上的 `?category=` **不属于任何受支持的筛选维度**（新口径是 `category_id` /
    `category_type`），因此必须整体忽略；这里连「看起来能筛掉全部」的值也验证一次。
    """
    _create_ops(b3, category_id=category_id_of(b3, "ops_auth"))
    client, headers = b3.client(), b3.headers("admin")
    for legacy_value in ("incident", "__nonexistent__", "ops_other"):
        resp = api_ok(client.get(f"{BASE}/tasks?category={legacy_value}", headers=headers))
        without = api_ok(client.get(f"{BASE}/tasks", headers=headers))
        assert resp["total"] == without["total"], f"旧值 {legacy_value} 不得影响结果"


def test_new_category_filters_still_work(b3):
    """新参数照常生效（旧参数忽略不代表筛选能力丢失）。"""
    gov = category_id_of(b3, "ops_governance")
    auth = category_id_of(b3, "ops_auth")
    t1 = _create_ops(b3, category_id=gov)
    _create_ops(b3, category_id=auth)
    client, headers = b3.client(), b3.headers("admin")
    filtered = api_ok(client.get(f"{BASE}/tasks?category_id={gov}", headers=headers))
    assert [i["id"] for i in filtered["items"]] == [t1["id"]]
    # 新旧参数同时传：旧的被忽略，新的生效
    both = api_ok(client.get(f"{BASE}/tasks?category=incident&category_id={gov}", headers=headers))
    assert both["total"] == filtered["total"]


# ====================================================================== 端到端：建单 → 统计 → 报告 → 看板 四处一致
def test_end_to_end_category_consistent_across_list_stats_report_board(b3):
    """同一批任务在「列表 / 分类统计 / 报告 / 看板」四处口径一致（§4.5.1 单一口径）。"""
    from app.core.permissions import CurrentUser
    from app.modules.dashboard import datasets

    cid = category_id_of(b3, "ops_governance")
    opened = _create_ops(b3, category_id=cid)
    closed = _create_ops(b3, category_id=cid, assignee_id=b3.users["alice"]["id"])
    api_ok(b3.client().post(f"{BASE}/tasks/{closed['id']}/submit", json={"summary": "完成"}, headers=b3.headers("alice")))
    api_ok(b3.client().post(f"{BASE}/tasks/{closed['id']}/confirm", json={}, headers=b3.headers("alice")))
    client, headers = b3.client(), b3.headers("admin")

    # 1) 列表
    listed = api_ok(client.get(f"{BASE}/tasks?category_id={cid}", headers=headers))
    assert listed["total"] == 2

    # 2) 分类统计
    stat_row = next(
        i for i in api_ok(client.get(f"{BASE}/task-categories/stats", headers=headers))["items"]
        if i["category_id"] == cid
    )
    assert (stat_row["total"], stat_row["active"], stat_row["closed"]) == (2, 1, 1)

    # 3) 报告口径（docs/27 起报告中心为个人周报；团队统计口径函数仍由 `task_in_period_clause` 提供）
    from sqlalchemy import select

    from app.modules.task.models import Task as _Task
    from app.modules.task.service import task_in_period_clause

    rdb = b3.fresh()
    try:
        period_ids = {
            int(t.id)
            for t in rdb.execute(
                select(_Task).where(task_in_period_clause(rdb, now_utc() - timedelta(days=7), now_utc() + timedelta(days=1)))
            ).scalars().all()
        }
    finally:
        rdb.close()
    assert int(closed["id"]) in period_ids, "本期关闭的任务必须计入本期口径"
    assert int(opened["id"]) in period_ids, "本期新建的任务必须计入本期口径"

    # 4) 看板
    db = b3.fresh()
    try:
        user = CurrentUser(
            id=b3.users["admin"]["id"], username="admin", display_name="管理员", org_id=None,
            is_admin=True, roles=[], permissions={"*"}, data_scope="ALL",
        )
        out = datasets.query_widget(db, user, widget_type="task.category_stats", use_cache=False)
    finally:
        db.close()
    idx = out["categories"].index("数据治理")
    series = {s["name"]: s["data"][idx] for s in out["series"]}
    assert series == {"未闭环": 1, "已关闭": 1}
    assert opened["category_id"] == cid
