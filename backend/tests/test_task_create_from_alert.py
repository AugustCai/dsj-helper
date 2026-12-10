"""预警转任务的默认分类映射（docs/22 §4.4 / §4.6，测试计划 §9）。

映射表（`categories.CATEGORY_FOR_ALERT_CATEGORY`，预警类别 `alert.category` → 任务分类 code）：

| 预警类别 | 默认任务分类 |
|---|---|
| `NO_UPDATE` | `ops_inspection`（运维任务 / 运维巡检） |
| `VOLUME_ABNORMAL` | `ops_governance`（运维任务 / 数据治理） |
| `CHECK_FAILED` | `ops_inspection`（运维任务 / 运维巡检） |
| `STATE_RECOVERED` | `ops_other`（运维任务 / 其他工作） |
| `SPECIAL` | `project_other`（专项任务 / 其他工作） |

口径要点：
- **显式 `category_id` 优先**于预警类别映射；
- `SPECIAL` 映射到专项分类 → 任务类型必须是 `project`（否则 `CATEGORY_TYPE_MISMATCH`）；
- 未命中映射的类别按运维「其他工作」兜底；
- 建单走 `create_task_from_alert()`（`POST /alerts/{id}/to-task` 与 worker 共用）。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.modules.task import categories as cat
from tests.test_b3_sample import api_ok, b3, category_id_of  # noqa: F401 - fixture

BASE = "/api/v1"


def _current_user(ctx, who: str = "alice"):
    from app.core.permissions import CurrentUser

    return CurrentUser(
        id=ctx.users[who]["id"],
        username=who,
        display_name=who,
        org_id=None,
        is_admin=who == "admin",
        roles=[],
        permissions={"*"} if who == "admin" else {"task:create"},
        data_scope="ALL" if who == "admin" else "SELF",
    )


def _alert(*, alert_id: int = 9001, category: str = "NO_UPDATE", **extra):
    payload = {
        "id": alert_id,
        "alert_no": f"ALT-{alert_id}",
        "resource_id": None,
        "category": category,
        "severity": "P2",
        "title": "订单表未更新",
        "message": "最近更新 2026-12-01",
        "assignee_id": None,
    }
    payload.update(extra)
    return SimpleNamespace(**payload)


def _from_alert(ctx, alert, who: str = "alice", **kwargs):
    from app.modules.task import service as task_service

    db = ctx.fresh()
    try:
        task = task_service.create_task_from_alert(db, alert, _current_user(ctx, who), **kwargs)
        db.commit()
        return {
            "id": int(task.id),
            "task_no": task.task_no,
            "status": task.status,
            "task_type": task.task_type,
            "category_id": int(task.category_id),
            "template_code": task.template_code,
            "content_md": task.content_md,
            "source": task.source,
            "reporter_name": task.reporter_name,
            "received_by": task.received_by,
            "assignee_id": task.assignee_id,
        }
    finally:
        db.close()


# ====================================================================== 映射表
@pytest.mark.parametrize(
    ("alert_category", "expected_code", "expected_type"),
    [
        ("NO_UPDATE", "ops_inspection", "ops"),
        ("VOLUME_ABNORMAL", "ops_governance", "ops"),
        ("CHECK_FAILED", "ops_inspection", "ops"),
        ("STATE_RECOVERED", "ops_other", "ops"),
        ("SPECIAL", "project_other", "project"),
    ],
)
def test_alert_category_maps_to_default_task_category(b3, alert_category, expected_code, expected_type):
    task = _from_alert(b3, _alert(category=alert_category))
    assert task["category_id"] == category_id_of(b3, expected_code)
    assert task["task_type"] == expected_type
    assert task["template_code"] == expected_code, "template_code 记录分类 code（审计快照）"
    assert task["source"] == "alert"


def test_mapping_table_matches_doc():
    """映射表本身与文档逐条一致（防止有人改码不更新方案）。"""
    assert cat.CATEGORY_FOR_ALERT_CATEGORY == {
        "NO_UPDATE": "ops_inspection",
        "VOLUME_ABNORMAL": "ops_governance",
        "CHECK_FAILED": "ops_inspection",
        "STATE_RECOVERED": "ops_other",
        "SPECIAL": "project_other",
    }
    for code in cat.CATEGORY_FOR_ALERT_CATEGORY.values():
        assert code in cat.BUILTIN_CATEGORY_BY_CODE, f"映射目标 {code} 必须是内置分类"


def test_alert_default_category_code_case_insensitive():
    assert cat.alert_default_category_code("no_update") == "ops_inspection"
    assert cat.alert_default_category_code("Volume_Abnormal") == "ops_governance"


def test_unknown_alert_category_falls_back_to_ops_other(b3):
    """未命中映射（或历史脏值）→ 运维「其他工作」兜底，绝不建出无分类任务。"""
    assert cat.alert_default_category_code("SOMETHING_NEW") == "ops_other"
    assert cat.alert_default_category_code(None) == "ops_other"
    task = _from_alert(b3, _alert(category="SOMETHING_NEW"))
    assert task["category_id"] == category_id_of(b3, "ops_other")
    assert task["task_type"] == "ops"


def test_special_alert_creates_project_task(b3):
    """`SPECIAL`（专项预警）→ 专项分类 → 任务类型必须同时变成 `project`，否则类型不一致。"""
    task = _from_alert(b3, _alert(category="SPECIAL"))
    assert task["task_type"] == "project"
    assert task["category_id"] == category_id_of(b3, "project_other")
    # v1.17 两类任务流程统一：专项任务也走 7 态，不再有旧 6 态 open
    assert task["status"] == "received"
    assert task["template_code"] == "project_other"


# ====================================================================== 显式 category_id 优先
def test_explicit_category_id_wins(b3):
    explicit = category_id_of(b3, "ops_auth")
    task = _from_alert(b3, _alert(category="VOLUME_ABNORMAL"), category_id=explicit)
    assert task["category_id"] == explicit, "显式 category_id 优先于预警类别映射"
    assert task["template_code"] == "ops_auth"


def test_explicit_project_category_for_ops_alert(b3):
    """显式传专项分类时，任务类型跟随分类一级（§4.4 建单一致性：选专项分类即专项任务）。"""
    explicit = category_id_of(b3, "project_governance")
    task = _from_alert(b3, _alert(category="NO_UPDATE"), category_id=explicit)
    assert task["category_id"] == explicit
    assert task["task_type"] == "project", "显式传专项分类时 task_type 必须跟随分类一级"
    assert task["status"] == "received", "v1.17：专项任务走统一 7 态"


def test_explicit_ops_category_for_project_alert(b3):
    """反过来：显式传运维分类时，任务类型回到 ops（不会出现 project 任务挂运维分类）。"""
    task = _from_alert(
        b3,
        _alert(category="SPECIAL"),
        category_id=category_id_of(b3, "ops_service"),
        task_type="project",
    )
    assert task["task_type"] == "ops"
    assert task["template_code"] == "ops_service"


def test_explicit_category_with_task_type_override(b3):
    """调用方显式指定 `task_type=project` + 专项分类 → 成功。"""
    task = _from_alert(
        b3,
        _alert(category="NO_UPDATE"),
        category_id=category_id_of(b3, "project_advance"),
        task_type="project",
    )
    assert task["task_type"] == "project"
    assert task["category_id"] == category_id_of(b3, "project_advance")


# ====================================================================== 模板 / 问题描述
def test_alert_task_gets_category_template_in_problem(b3):
    """分类模板正文合并进问题描述（预警 message 在前）。"""
    task = _from_alert(b3, _alert(category="VOLUME_ABNORMAL", message="分区数据量为 0"))
    assert "分区数据量为 0" in task["content_md"]
    assert "问题现象：" in task["content_md"], "数据治理模板的字段名必须出现"
    assert "{{" not in task["content_md"]


def test_alert_fallback_category_has_no_template(b3):
    task = _from_alert(b3, _alert(category="STATE_RECOVERED", message="已恢复"))
    assert task["content_md"] == "已恢复", "「其他工作」不预填模板（§3.2 末注）"


# ====================================================================== 与预警联动 / 幂等
def test_alert_task_links_alert_and_activity(b3):
    from app.modules.task.models import TaskActivity, TaskAlert

    alert = _alert(alert_id=9002, category="CHECK_FAILED")
    task = _from_alert(b3, alert)
    db = b3.fresh()
    try:
        links = db.execute(select(TaskAlert).where(TaskAlert.task_id == task["id"])).scalars().all()
        assert len(links) == 1 and int(links[0].alert_id) == 9002
        acts = db.execute(select(TaskActivity).where(TaskActivity.task_id == task["id"])).scalars().all()
        actions = {a.action for a in acts}
        assert "from_alert" in actions
        from_alert_act = next(a for a in acts if a.action == "from_alert")
        assert (from_alert_act.detail or {}).get("category") == "CHECK_FAILED", "活动里记的是**预警类别**"
    finally:
        db.close()


def test_repeated_conversion_returns_same_task(b3):
    """幂等：同一预警已转过任务（未关闭）→ 返回已有任务，不重复建单。"""
    alert = _alert(alert_id=9003, category="NO_UPDATE")
    first = _from_alert(b3, alert)
    second = _from_alert(b3, alert)
    assert second["id"] == first["id"]
    assert second["category_id"] == first["category_id"]


def test_alert_conversion_sets_receiver_and_assignee(b3):
    """操作人即接收人；原预警负责人落到处理人（docs/18 §4.7）。"""
    task = _from_alert(b3, _alert(assignee_id=b3.users["bob"]["id"]), who="alice")
    assert task["received_by"] == b3.users["alice"]["id"]
    assert task["assignee_id"] == b3.users["bob"]["id"]


# ====================================================================== HTTP 入口
def _seed_alert(ctx, *, category: str = "VOLUME_ABNORMAL", alert_no: str = "ALT-HTTP-1"):
    from app.modules.alert.models import Alert

    db = ctx.db
    row = Alert(
        alert_no=alert_no,
        resource_id=1,
        category=category,
        severity="P2",
        title="HTTP 入口预警",
        message="分区数据量为 0",
        dedup_key=f"{alert_no}-dedup",
        status="open",
    )
    db.add(row)
    db.commit()
    return int(row.id)


def test_to_task_endpoint_uses_alert_mapping(b3):
    """`POST /alerts/{id}/to-task` 不传分类 → 按预警类别映射（docs/22 §4.4）。

    该入口在 `alert_service.to_task()` 里做映射后调用 `create_task()`（映射落点有两处：
    本函数 + task 侧 `create_task_from_alert()`），所以这里断言的是**用户可见结果**。
    """
    from sqlalchemy import select

    from app.modules.task.models import Task

    alert_id = _seed_alert(b3, category="VOLUME_ABNORMAL")
    resp = b3.client().post(f"{BASE}/alerts/{alert_id}/to-task", json={}, headers=b3.headers("admin"))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data.get("task_id")
    db = b3.fresh()
    try:
        row = db.execute(select(Task).where(Task.id == data["task_id"])).scalars().first()
        assert row is not None
        # 绿：映射生效；红：说明 alert 入口把"按预警类别映射"漏了（方案 §4.4 要求两端一致）
        assert int(row.category_id) == category_id_of(b3, "ops_governance"), (
            f"预警类别 VOLUME_ABNORMAL 应映射到运维/数据治理，实际 category_id={row.category_id}"
            f"（template_code={row.template_code}）——检查 alert/service.to_task 的分类映射"
        )
        assert row.task_type == "ops"
    finally:
        db.close()
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{data['task_id']}", headers=b3.headers("admin")))
    assert detail["category_path"] == "运维任务 / 数据治理"


def test_to_task_endpoint_explicit_category(b3):
    alert_id = _seed_alert(b3, category="NO_UPDATE", alert_no="ALT-HTTP-2")
    resp = b3.client().post(
        f"{BASE}/alerts/{alert_id}/to-task",
        json={"category_id": category_id_of(b3, "ops_service")},
        headers=b3.headers("admin"),
    )
    assert resp.status_code == 200, resp.text
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{resp.json()['task_id']}", headers=b3.headers("admin")))
    assert detail["category_code"] == "ops_service", "显式 category_id 优先于映射"


def test_to_task_endpoint_rejects_disabled_category(b3):
    cid = category_id_of(b3, "ops_delivery")
    api_ok(b3.client().patch(f"{BASE}/task-categories/{cid}", json={"enabled": False}, headers=b3.headers("admin")))
    alert_id = _seed_alert(b3, category="NO_UPDATE", alert_no="ALT-HTTP-3")
    resp = b3.client().post(
        f"{BASE}/alerts/{alert_id}/to-task", json={"category_id": cid}, headers=b3.headers("admin")
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "CATEGORY_DISABLED"


def test_to_task_endpoint_rejects_unknown_category(b3):
    alert_id = _seed_alert(b3, category="NO_UPDATE", alert_no="ALT-HTTP-4")
    resp = b3.client().post(
        f"{BASE}/alerts/{alert_id}/to-task", json={"category_id": 555444}, headers=b3.headers("admin")
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "CATEGORY_NOT_FOUND"
