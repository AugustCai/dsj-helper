"""建单时任务分类的必填/一致性/模板落点（docs/22 §4.4，测试计划 §9）。

三处必填校验（方案 R5，**缺一不可**）：
1. `TaskCreateIn.category_id: int`（无默认值）→ 缺字段直接 422；
2. `service.create_task()` 校验存在（`CATEGORY_NOT_FOUND`）/ 启用（`CATEGORY_DISABLED`）/
   与 `task_type` 一致（`CATEGORY_TYPE_MISMATCH`）；
3. `task.category_id` 列 `NOT NULL`（DB 层兜底，由迁移 0013 保证）。

模板落点（§4.4）：
- **运维任务** → 渲染正文**合并进「问题描述」**（`content_md` 兼容字段 + 首条 `task_progress`），
  **不是** Markdown 正文；
- **专项任务** → 渲染正文进 `content_md`（Markdown 编辑器初值）；
- 写 `category_id` + `template_code = 分类 code`（审计快照）。
"""
from __future__ import annotations

from sqlalchemy import select

from app.modules.task import categories as cat
from tests.test_b3_sample import api_ok, b3, category_id_of  # noqa: F401 - fixture

BASE = "/api/v1"


def _raw_post(ctx, payload: dict, who: str = "alice"):
    return ctx.client().post(f"{BASE}/tasks", json=payload, headers=ctx.headers(who))


def _body(**overrides) -> dict:
    body = {"task_type": "ops", "title": "建单分类测试", "reporter_name": "张伟", "description": "问题"}
    body.update(overrides)
    return body


def _create(ctx, who: str = "alice", **overrides) -> dict:
    body = _body(**overrides)
    if "category_id" not in body:
        tt = body.get("task_type") or "ops"
        body["category_id"] = category_id_of(ctx, "project_other" if tt == "project" else "ops_other")
    return api_ok(_raw_post(ctx, body, who), 201)


def _err(resp) -> tuple[str, dict]:
    data = resp.json()
    return data.get("code"), data.get("detail") or {}


# ====================================================================== 必填（第 1 处）
def test_missing_category_id_rejected_422(b3):
    resp = _raw_post(b3, _body())
    assert resp.status_code == 422, resp.text
    detail = resp.json().get("detail")
    assert isinstance(detail, list) or isinstance(detail, dict)
    # FastAPI 缺必填字段 → 422，且错误定位到 category_id
    text = resp.text
    assert "category_id" in text, "缺必填字段的错误必须指向 category_id，而不是笼统 422"


def test_category_id_cannot_be_null(b3):
    resp = _raw_post(b3, _body(category_id=None))
    assert resp.status_code == 422, resp.text


# ====================================================================== 存在 / 启用 / 一致性（第 2 处）
def test_unknown_category_rejected(b3):
    resp = _raw_post(b3, _body(category_id=987654))
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_NOT_FOUND"
    assert detail.get("category_id") == 987654


def test_disabled_category_rejected(b3):
    cid = category_id_of(b3, "ops_platform")
    api_ok(
        b3.client().patch(f"{BASE}/task-categories/{cid}", json={"enabled": False}, headers=b3.headers("admin"))
    )
    resp = _raw_post(b3, _body(category_id=cid))
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_DISABLED"
    assert detail.get("category_id") == cid


def test_ops_category_with_project_type_rejected(b3):
    resp = _raw_post(b3, _body(task_type="project", category_id=category_id_of(b3, "ops_auth")))
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_TYPE_MISMATCH"
    assert detail["category_task_type"] == "ops"
    assert detail["task_type"] == "project"


def test_project_category_with_ops_type_rejected(b3):
    resp = _raw_post(b3, _body(task_type="ops", category_id=category_id_of(b3, "project_governance")))
    assert resp.status_code == 422, resp.text
    code, detail = _err(resp)
    assert code == "CATEGORY_TYPE_MISMATCH"
    assert detail["category_task_type"] == "project"


def test_task_type_inferred_from_category_when_omitted(b3):
    """§4.4：前端不传 task_type 时按分类一级决定（选专项分类即专项任务）。"""
    task = api_ok(
        _raw_post(
            b3,
            {
                "title": "专项分类自动定类型",
                "reporter_name": "张伟",
                "category_id": category_id_of(b3, "project_governance"),
            },
        ),
        201,
    )
    assert task["task_type"] == "project"
    assert task["category_type"] == "project"
    # v1.17 两类任务流程统一：专项任务也走 7 态（建单默认「由我负责」→ received），不再有旧 6 态 open
    assert task["status"] == "received", "专项任务走统一的 7 态（v1.17）"


# ====================================================================== 落库字段
def test_category_id_and_template_code_written(b3):
    from app.modules.task.models import Task

    cid = category_id_of(b3, "ops_service")
    task = _create(b3, category_id=cid)
    assert task["category_id"] == cid
    assert task["category_code"] == "ops_service"
    assert task["category_name"] == "数据服务"
    assert task["category_type"] == "ops"
    assert task["category_path"] == "运维任务 / 数据服务"
    assert task["template_code"] == "ops_service", "template_code 是分类 code 的审计快照（§3.3）"

    db = b3.fresh()
    try:
        row = db.execute(select(Task).where(Task.id == task["id"])).scalars().first()
        assert int(row.category_id) == cid
        assert row.template_code == "ops_service"
    finally:
        db.close()


def test_custom_category_can_be_used_for_create(b3):
    created = api_ok(
        b3.client().post(
            f"{BASE}/task-categories",
            json={
                "task_type": "ops",
                "name": "备份恢复",
                "description": "备份/恢复相关",
                "content_template": "备份对象：{{target}}\n恢复点：",
                "variables": [{"name": "target", "label": "备份对象", "type": "text", "required": True}],
            },
            headers=b3.headers("admin"),
        ),
        201,
    )
    task = _create(b3, category_id=created["id"])
    assert task["category_id"] == created["id"]
    assert task["template_code"] == created["code"]
    # 默认 description「问题」在前，自定义模板正文跟在后
    assert "备份对象：" in task["content_md"] and "恢复点：" in task["content_md"]


# ====================================================================== 模板落点
def test_ops_template_merges_into_problem_description(b3):
    """**运维任务：模板正文进「问题描述」**，而不是只进 Markdown 正文。"""
    from app.modules.task.models import TaskProgress

    desc = "昨日交易明细表数据未更新"
    task = _create(b3, description=desc, category_id=category_id_of(b3, "ops_governance"))
    builtin = cat.get_builtin_category("ops_governance")
    # 模板首行是「问题现象：{{issue}}」——业务变量渲染成空占位，所以取冒号前的字段名做断言
    field = builtin["content_template"].splitlines()[0].split("：")[0]
    assert f"{field}：" in task["content_md"], "模板正文必须铺进问题描述（content_md 兼容字段）"
    assert "{{" not in task["content_md"], "业务变量渲染为空占位，不能残留占位符"
    assert task["content_md"].startswith(desc), "用户手写内容在前、模板在后"
    progress = task["progress"]
    assert progress and progress[0]["action"] == "process"
    assert f"{field}：" in progress[0]["content"], "问题描述即首条处理记录（docs/18 §13.3.1）"

    db = b3.fresh()
    try:
        rows = (
            db.execute(select(TaskProgress).where(TaskProgress.task_id == task["id"]).order_by(TaskProgress.id))
            .scalars()
            .all()
        )
        assert rows[0].content == task["content_md"]
    finally:
        db.close()


def test_ops_template_used_when_no_description(b3):
    task = _create(b3, description=None, category_id=category_id_of(b3, "ops_auth"))
    assert task["content_md"].startswith("申请人：")
    assert "{{" not in task["content_md"]


def test_ops_fallback_category_leaves_description_bare(b3):
    """兜底分类「其他工作」模板为空 → 问题描述就是用户写的那句（不加多余空行/模板）。"""
    task = _create(b3, description="就是一句话", category_id=category_id_of(b3, "ops_other"))
    assert task["content_md"] == "就是一句话"


def test_project_template_goes_to_content_md(b3):
    task = _create(
        b3,
        task_type="project",
        title="专项治理任务",
        category_id=category_id_of(b3, "project_governance"),
        status="open",
    )
    assert task["content_md"].startswith("# 专项治理任务"), "专项任务：模板进 content_md（Markdown 编辑器初值）"
    assert "#### 治理范围" in task["content_md"]
    assert task["progress"] == [], "专项任务没有处理记录"


def test_project_without_explicit_status_is_received(b3):
    """v1.17：专项任务建单默认走 7 态的第一个有效态（这里「由我负责」→ received）。"""
    task = _create(b3, task_type="project", category_id=category_id_of(b3, "project_other"))
    assert task["status"] == "received"
    assert task["content_md"] == "", "「其他工作」兜底分类不预填正文"


def test_template_values_substituted_into_content(b3):
    task = _create(
        b3,
        category_id=category_id_of(b3, "ops_auth"),
        template_values={"applicant": "张伟（交易组）", "effective_date": "2026-12-31"},
        description=None,
    )
    assert "申请人：张伟（交易组）" in task["content_md"]
    assert "生效时间：2026-12-31" in task["content_md"]


def test_system_variables_filled_in_created_content(b3):
    task = _create(
        b3,
        task_type="project",
        title="订单口径",
        reporter_name="李四",
        category_id=category_id_of(b3, "project_governance"),
        status="open",
    )
    assert "# 订单口径" in task["content_md"]
    assert "提出人：李四" in task["content_md"]


def test_duplicate_category_selection_is_stable(b3):
    """同一分类连建两单：互不干扰、各自 category_id 正确（不串单）。"""
    gov = category_id_of(b3, "ops_governance")
    service = category_id_of(b3, "ops_service")
    t1 = _create(b3, category_id=gov)
    t2 = _create(b3, category_id=service)
    t3 = _create(b3, category_id=gov)
    assert [t1["category_id"], t2["category_id"], t3["category_id"]] == [gov, service, gov]
    # 默认 description 是「问题」，其在正文之前；模板内容仍要在
    assert "服务名称：" in t2["content_md"]


def test_create_notifies_with_category_path(b3):
    from app.modules.alert.models import NotifyLog

    task = _create(b3, category_id=category_id_of(b3, "ops_delivery"), assignee_id=b3.users["bob"]["id"])
    db = b3.fresh()
    try:
        logs = (
            db.execute(
                select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == task["id"])
            )
            .scalars()
            .all()
        )
    finally:
        db.close()
    assert logs, "建单必须真的写站内通知（回归 test_task_notify 的同一缺陷）"
    assert any(f"/task/{task['id']}" == log.link for log in logs)
