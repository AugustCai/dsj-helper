"""backend-3 · 任务协作核心链路（docs/07 §4~§7、docs/10 §8）。

覆盖：
1. 创建 → 认领编辑锁（第二人 409 LOCK_HELD）→ 自动保存产生 task_edit_log（±行数/diff_text）
2. 保存版本 → 版本列表 → 版本 diff → 恢复到指定版本
3. 编辑记录分页/单条 diff/IP 脱敏
4. 版本冲突（VERSION_CONFLICT）、编辑锁丢失（LOCK_LOST）、心跳续期、释放、移交申请
5. `create_task_from_alert`（backend-2 调用入口）
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from types import SimpleNamespace

from app.core.pagination import parse_page
from app.core.timeutil import now_utc
from tests.test_b3_sample import api_ok, b3  # noqa: F401  (fixture 必须在本模块命名空间可见)


BASE = "/api/v1"


def _create_task(ctx, who="alice", **payload):
    # docs/18 D13：本文件覆盖 Markdown 正文 + 编辑锁链路（专项任务），显式指定 task_type=project
    # docs/22（任务分类改造）：建单**必填 category_id**，这里用「专项任务 / 其他工作」兜底分类；
    # `template_code` 入参已删除（降级为审计快照，由分类 code 自动写入）
    body = {
        "title": "华东区订单表更新延迟",
        "priority": "P1",
        "task_type": "project",
        # 用「专项任务 / 专项治理」：**有正文模板**的分类，覆盖"渲染初稿"链路
        # （「其他工作」兜底分类刻意不预填正文，docs/22 §3.2）
        "category_id": ctx.categories["project_governance"],
    }
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _add_member(ctx, task_id, user_key, by="alice"):
    who = ctx.users[user_key]["id"]
    return api_ok(ctx.client().post(f"{BASE}/tasks/{task_id}/members", json={"user_ids": [who]}, headers=ctx.headers(by)))


# ====================================================================== 1. 创建 / 编辑锁
def test_create_task_renders_template_and_owner_member(b3):
    out = _create_task(b3, owner_id=b3.users["alice"]["id"])
    assert out["task_no"].startswith("TSK-")
    assert out["status"] == "open"
    assert out["content_version"] == 0
    # 分类正文模板渲染初稿（docs/22 §3.4「专项治理」四段式）：章节齐全、无未替换变量
    assert "#### 背景" in out["content_md"] and "#### 治理范围" in out["content_md"]
    assert "{{" not in out["content_md"]
    # 分类信息随任务返回（§4.4 的 5 个 category_* 字段）
    assert out["category_id"] == b3.categories["project_governance"]
    assert out["category_path"] == "专项任务 / 专项治理"
    assert out["category_type"] == "project"
    # 主责人自动进成员表
    assert [m["user_id"] for m in out["members"]] == [b3.users["alice"]["id"]]
    assert out["edit_lock"] is None


def test_create_task_requires_title(b3):
    resp = b3.client().post(f"{BASE}/tasks", json={"title": "   "}, headers=b3.headers("alice"))
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "VALIDATION_ERROR"


def test_edit_lock_exclusive_then_heartbeat_release(b3):
    task = _create_task(b3)
    tid = task["id"]

    # alice 拿锁
    lock = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/lock", headers=b3.headers("alice")))
    token = lock["lock_token"]
    assert token and lock["user_name"] == "爱丽丝"

    # 重复获取 → 幂等返回同一 token
    again = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/lock", headers=b3.headers("alice")))
    assert again["lock_token"] == token

    # 第二人（已加入协作者，否则 403）→ 409 LOCK_HELD
    _add_member(b3, tid, "bob")
    resp = b3.client().post(f"{BASE}/tasks/{tid}/lock", headers=b3.headers("bob"))
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == "LOCK_HELD"
    assert body["detail"]["holder"]["user_id"] == b3.users["alice"]["id"]

    # 详情里能看到锁状态
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("bob")))
    assert detail["edit_lock"]["user_id"] == b3.users["alice"]["id"]

    # 心跳续期
    hb = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/lock/heartbeat", json={"lock_token": token}, headers=b3.headers("alice")))
    assert hb["expire_at"]

    # 错误 token → LOCK_LOST
    bad = b3.client().post(f"{BASE}/tasks/{tid}/lock/heartbeat", json={"lock_token": "deadbeef"}, headers=b3.headers("alice"))
    assert bad.status_code == 409 and bad.json()["code"] == "LOCK_LOST"

    # 移交申请（持有人 alice 收到通知；这里只验证接口返回）
    req = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/lock/request", headers=b3.headers("bob")))
    assert req["requested"] is True and req["holder"] == "爱丽丝"

    # 释放
    api_ok(b3.client().delete(f"{BASE}/tasks/{tid}/lock", params={"lock_token": token}, headers=b3.headers("alice")))
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["edit_lock"] is None
    # 释放后 bob 可获取
    assert api_ok(b3.client().post(f"{BASE}/tasks/{tid}/lock", headers=b3.headers("bob")))["lock_token"]


def test_expired_lock_can_be_taken_over(b3):
    from app.modules.task.models import TaskEditLock

    task = _create_task(b3)
    tid = task["id"]
    lock = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/lock", headers=b3.headers("alice")))

    # 人为把锁置为过期
    db = b3.fresh()
    try:
        row = db.get(TaskEditLock, tid)
        row.expire_at = now_utc() - timedelta(seconds=5)
        db.commit()
    finally:
        db.close()

    _add_member(b3, tid, "bob")
    new_lock = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/lock", headers=b3.headers("bob")))
    assert new_lock["lock_token"] != lock["lock_token"]
    assert new_lock["user_name"] == "鲍勃"


def test_non_member_cannot_edit_or_lock(b3):
    task = _create_task(b3)  # 只有 alice 是成员
    tid = task["id"]
    resp = b3.client().post(f"{BASE}/tasks/{tid}/lock", headers=b3.headers("bob"))
    assert resp.status_code in (403, 404), resp.text


# ====================================================================== 2. 自动保存 / 编辑记录
def test_autosave_writes_edit_log_with_correct_line_stats(b3):
    from app.modules.task.models import TaskEditLog

    task = _create_task(b3)
    tid = task["id"]
    token = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/lock", headers=b3.headers("alice")))["lock_token"]

    src = task["content_md"]
    # 在正文末尾追加 3 行
    new_md = src + "\n补充行 A\n补充行 B\n补充行 C\n"
    out = api_ok(
        b3.client().put(f"{BASE}/tasks/{tid}/autosave", json={"content_md": new_md, "lock_token": token}, headers=b3.headers("alice"))
    )
    assert out["changed"] is True
    assert out["added_lines"] >= 3
    assert out["log_id"]

    db = b3.fresh()
    try:
        log = db.get(TaskEditLog, out["log_id"])
        assert log.save_type == "autosave"
        assert log.new_version is None  # 自动保存不产生版本
        assert log.added_lines >= 3
        assert log.removed_lines == 0
        assert log.diff_text and "补充行 A" in log.diff_text and log.diff_text.startswith("---")
        assert log.old_sha256 != log.new_sha256
        assert log.new_len == len(new_md)
    finally:
        db.close()

    # 版本号不变（自动保存不算版本）
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["content_version"] == 0
    assert "补充行 C" in detail["content_md"]

    # 再次自动保存相同内容 → changed=False，不写日志
    same = api_ok(
        b3.client().put(f"{BASE}/tasks/{tid}/autosave", json={"content_md": new_md, "lock_token": token}, headers=b3.headers("alice"))
    )
    assert same["changed"] is False and same["added_lines"] == 0

    # 删除 2 行（覆盖 A/B 两行为一行）
    md2 = new_md.replace("补充行 A\n补充行 B", "合并行 AB")
    out2 = api_ok(
        b3.client().put(f"{BASE}/tasks/{tid}/autosave", json={"content_md": md2, "lock_token": token}, headers=b3.headers("alice"))
    )
    db = b3.fresh()
    try:
        log2 = db.get(TaskEditLog, out2["log_id"])
        assert log2.added_lines == 1 and log2.removed_lines == 2
    finally:
        db.close()

    # 锁 token 错误 → 409 LOCK_LOST；完全不带 lock_token → 422（Pydantic 必填，见 UNIT 文档"已知取舍"）
    lost = b3.client().put(f"{BASE}/tasks/{tid}/autosave", json={"content_md": md2 + "x", "lock_token": "wrong"}, headers=b3.headers("alice"))
    assert lost.status_code == 409 and lost.json()["code"] == "LOCK_LOST"
    missing = b3.client().put(f"{BASE}/tasks/{tid}/autosave", json={"content_md": md2 + "x"}, headers=b3.headers("alice"))
    assert missing.status_code == 422


def test_edit_logs_pagination_and_masked_ip(b3):
    task = _create_task(b3)
    tid = task["id"]
    token = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/lock", headers=b3.headers("alice")))["lock_token"]
    headers = {**b3.headers("alice"), "X-Forwarded-For": "192.168.1.23"}

    md = task["content_md"]
    for i in range(3):
        md += f"\n第 {i} 次自动保存\n"
        api_ok(b3.client().put(f"{BASE}/tasks/{tid}/autosave", json={"content_md": md, "lock_token": token}, headers=headers))

    page = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/edit-logs", params={"page": 1, "page_size": 2}, headers=headers))
    assert page["total"] == 3 and len(page["items"]) == 2
    assert page["items"][0]["save_type"] == "autosave"
    assert page["items"][0]["ip"] == "192.168.*.*"  # IP 脱敏展示

    only_auto = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/edit-logs", params={"save_type": "manual"}, headers=headers))
    assert only_auto["total"] == 0

    log_id = page["items"][0]["id"]
    diff = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/edit-logs/{log_id}/diff", headers=headers))
    assert diff["added_lines"] >= 1 and "@@" in diff["diff_text"]


# ====================================================================== 3. 保存版本 / diff / 恢复
def test_save_version_diff_and_restore(b3):
    task = _create_task(b3)
    tid = task["id"]
    token = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/lock", headers=b3.headers("alice")))["lock_token"]
    h = b3.headers("alice")

    # v1：正文追加经过（docs/22 起专项任务正文来自**分类模板**：治理范围/推进计划/风险与结论）
    md1 = task["content_md"].replace("#### 治理范围", "#### 治理范围\n\n- 09:10 发现延迟，已通知上游", 1)
    v1 = api_ok(
        b3.client().put(f"{BASE}/tasks/{tid}", json={"content_md": md1, "lock_token": token, "base_version": 0, "summary": "补充经过"}, headers=h)
    )
    assert v1["content_version"] == 1 and v1["edit_log_id"]

    # v2
    md2 = md1.replace("#### 风险与结论", "#### 风险与结论\n\n- 09:40 重跑补数完成，延迟恢复", 1)
    v2 = api_ok(
        b3.client().put(f"{BASE}/tasks/{tid}", json={"content_md": md2, "lock_token": token, "base_version": 1, "summary": "补充结果"}, headers=h)
    )
    assert v2["content_version"] == 2

    # 乐观锁冲突：用旧 base_version
    conflict = b3.client().put(f"{BASE}/tasks/{tid}", json={"content_md": md1, "lock_token": token, "base_version": 1}, headers=h)
    assert conflict.status_code == 409 and conflict.json()["code"] == "VERSION_CONFLICT"
    assert conflict.json()["detail"]["current_version"] == 2

    # 版本列表
    versions = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/versions", headers=h))
    assert [v["version"] for v in versions] == [2, 1]
    assert versions[0]["is_current"] is True
    assert versions[0]["summary"] == "补充结果"

    # 版本 diff
    diff = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/versions/1/diff/2", headers=h))
    assert diff["from_version"] == 1 and diff["to_version"] == 2
    assert diff["added_lines"] >= 1
    assert "重跑补数完成" in diff["diff_text"]
    assert "重跑补数完成" not in diff["left_content"] and "重跑补数完成" in diff["right_content"]

    # 恢复到 v1 → 生成新版本 v3（不删除历史）
    restored = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/versions/1/restore", json={"lock_token": token}, headers=h))
    assert restored["content_version"] == 3 and restored["restored_from"] == 1

    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=h))
    assert detail["content_version"] == 3
    assert "重跑补数完成" not in detail["content_md"]  # 回滚掉了 v2 的内容
    assert "已通知上游" in detail["content_md"]

    versions = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/versions", headers=h))
    assert [v["version"] for v in versions] == [3, 2, 1]
    assert versions[0]["summary"] == "恢复至 v1"

    # 恢复也写编辑记录 save_type=restore
    logs = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/edit-logs", params={"save_type": "restore"}, headers=h))
    assert logs["total"] == 1 and logs["items"][0]["new_version"] == 3

    # 版本不存在 → 404
    assert b3.client().get(f"{BASE}/tasks/{tid}/versions/1/diff/99", headers=h).status_code == 404


def test_create_version_snapshot(b3):
    task = _create_task(b3)
    tid = task["id"]
    out = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/versions", json={"summary": "阶段快照"}, headers=b3.headers("alice")))
    assert out["version"] == 1
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("alice")))
    assert detail["content_version"] == 1


# ====================================================================== 4. 状态 / 评论 / 成员
def test_status_flow_requires_note_on_resolve(b3):
    task = _create_task(b3)
    tid = task["id"]
    h = b3.headers("alice")

    api_ok(b3.client().put(f"{BASE}/tasks/{tid}/status", json={"status": "in_progress"}, headers=h))
    bad = b3.client().put(f"{BASE}/tasks/{tid}/status", json={"status": "resolved"}, headers=h)
    assert bad.status_code == 422, bad.text  # 已解决必须填处理结果

    ok = api_ok(b3.client().put(f"{BASE}/tasks/{tid}/status", json={"status": "resolved", "note": "重跑补数完成"}, headers=h))
    assert ok["status"] == "resolved" and ok["resolved_at"]
    # 处理结论写进「## 处理结果」章节（docs/22 §4.8：append_to_result_section 迁到 categories.py）
    detail = api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=h))
    assert "重跑补数完成" in detail["content_md"]

    # 非法流转
    closed = api_ok(b3.client().put(f"{BASE}/tasks/{tid}/status", json={"status": "closed"}, headers=h))
    assert closed["status"] == "closed"
    reopened = api_ok(b3.client().put(f"{BASE}/tasks/{tid}/status", json={"status": "in_progress"}, headers=h))
    assert reopened["status"] == "in_progress"  # closed → in_progress 允许重开
    api_ok(b3.client().put(f"{BASE}/tasks/{tid}/status", json={"status": "resolved", "note": "二次确认"}, headers=h))
    assert api_ok(b3.client().get(f"{BASE}/tasks/{tid}", headers=h))["status"] == "resolved"
    invalid = b3.client().put(f"{BASE}/tasks/{tid}/status", json={"status": "draft"}, headers=h)
    assert invalid.status_code == 409 and invalid.json()["code"] == "INVALID_TRANSITION"


def test_comments_members_activity(b3):
    task = _create_task(b3)
    tid = task["id"]
    h = b3.headers("alice")

    _add_member(b3, tid, "bob")
    members = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/members", headers=h))
    assert {m["user_id"] for m in members} == {b3.users["alice"]["id"], b3.users["bob"]["id"]}

    c = api_ok(b3.client().post(f"{BASE}/tasks/{tid}/comments", json={"content": "已联系上游 @鲍勃"}, headers=h), 201)
    assert c["content"].startswith("已联系上游")
    comments = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/comments", headers=h))
    assert comments["total"] == 1

    acts = api_ok(b3.client().get(f"{BASE}/tasks/{tid}/activity", headers=h))
    assert {a["action"] for a in acts["items"]} >= {"create", "member", "comment"}

    # 不能移除主责人
    resp = b3.client().delete(f"{BASE}/tasks/{tid}/members/{b3.users['alice']['id']}", headers=h)
    assert resp.status_code == 409 and resp.json()["code"] == "OWNER_REQUIRED"


def test_list_tasks_filters(b3):
    _create_task(b3, title="任务甲", priority="P1")
    _create_task(b3, title="任务乙", priority="P3")
    page = api_ok(b3.client().get(f"{BASE}/tasks", params={"priority": "P1"}, headers=b3.headers("alice")))
    assert page["total"] == 1 and page["items"][0]["title"] == "任务甲"
    kw = api_ok(b3.client().get(f"{BASE}/tasks", params={"keyword": "乙"}, headers=b3.headers("alice")))
    assert kw["total"] == 1
    mine = api_ok(b3.client().get(f"{BASE}/tasks", params={"mine": "true"}, headers=b3.headers("alice")))
    assert mine["total"] == 2
    others = api_ok(b3.client().get(f"{BASE}/tasks", headers=b3.headers("bob")))
    assert others["total"] == 0  # 数据范围 SELF：bob 看不到别人的任务


# ====================================================================== 5. 预警 → 任务（backend-2 入口）
def test_create_task_from_alert_service_entry(b3):
    """backend-2 的 `/alerts/{id}/to-task` 调用 `task.service.create_task_from_alert`。

    说明：`alert` 模块由 backend-2 拥有（本分支尚未提供 `alert/service.py`），且其 models 用的是
    公共 `PkMixin`（裸 BigInteger，SQLite 下不自增、插不进去）。这里用 `SimpleNamespace` 模拟
    Alert 实例——契约只依赖属性（id/title/message/category/severity/resource_id/assignee_id/alert_no），
    对 backend-2 是稳定的。
    """
    from app.core.permissions import CurrentUser
    from app.modules.task.models import TaskActivity, TaskAlert
    from app.modules.task.service import create_task_from_alert

    db = b3.fresh()
    try:
        alert = SimpleNamespace(
            id=9001,
            alert_no="ALT-20261203-0001",
            resource_id=101,
            category="NO_UPDATE",
            severity="P1",
            title="order_detail 表 24h 未更新",
            message="最近更新时间 2026-12-02 03:00",
            assignee_id=b3.users["bob"]["id"],
        )
        alice = CurrentUser(
            id=b3.users["alice"]["id"], username="b3_alice", display_name="爱丽丝", org_id=None,
            is_admin=False, roles=[], permissions={"task:create"}, data_scope="SELF",
        )

        # docs/18 D13：Markdown 正文属于专项任务；ops 任务改结构化字段
        # docs/22 §4.4：预警类别 → 默认任务分类（NO_UPDATE → 运维任务/运维巡检 ops_inspection）；
        # 这里显式传「专项任务 / 其他工作」以继续覆盖 Markdown 正文链路
        task = create_task_from_alert(
            db,
            alert,
            alice,
            collaborator_ids=[b3.users["alice"]["id"]],
            category_id=b3.categories["project_governance"],
            task_type="project",
        )
        db.commit()
        assert task.source == "alert"
        assert task.owner_id == b3.users["bob"]["id"]  # 预警处理人 → 任务主责人
        assert task.priority == "P1"  # 预警级别 → 优先级
        assert task.title == "order_detail 表 24h 未更新"
        assert task.category_id == b3.categories["project_governance"]
        assert task.template_code == "project_governance"  # 分类 code 快照（docs/22 §3.3）
        # 分类正文模板已铺进 content_md（专项任务：渲染初稿即正文）
        assert "#### 背景" in task.content_md and "#### 治理范围" in task.content_md
        assert "{{" not in task.content_md
        assert task.resource_id == 101

        # task_alert 关联 + 活动流
        assert db.execute(select(TaskAlert.alert_id).where(TaskAlert.task_id == task.id)).scalars().all() == [9001]
        actions = set(db.execute(select(TaskActivity.action).where(TaskActivity.task_id == task.id)).scalars().all())
        assert {"create", "link_alert", "from_alert"} <= actions

        # 幂等：同一预警再转一次返回同一个任务
        assert create_task_from_alert(db, alert, alice).id == task.id
        db.commit()

        # 类别 → 模板映射；worker 场景（无 CurrentUser）用预警处理人作主责人
        alert2 = SimpleNamespace(
            id=9002, alert_no="ALT-20261203-0002", resource_id=102, category="VOLUME_ABNORMAL", severity="P2",
            title="增量骤降", message="", assignee_id=b3.users["bob"]["id"],
        )
        t2 = create_task_from_alert(db, alert2, None)
        db.commit()
        # docs/22 §4.4：template_code 降级为**分类 code 快照**（旧「模板」已删除）；
        # VOLUME_ABNORMAL 预警 → 默认任务分类「运维任务 / 数据治理」（ops_governance）
        assert t2.template_code == "ops_governance"
        assert t2.owner_id == b3.users["bob"]["id"]

        # 未指定主责人且调用方也没传用户 → 校验错误（不静默建单）
        from app.core.errors import AppError

        alert3 = SimpleNamespace(id=9003, alert_no="ALT-3", resource_id=103, category="CHECK_FAILED", severity="P3", title="采集失败", message="", assignee_id=None)
        try:
            create_task_from_alert(db, alert3, None)
        except AppError as exc:
            assert exc.status_code == 422
        else:  # pragma: no cover
            raise AssertionError("应当抛 422")
        db.rollback()
    finally:
        db.close()


# ====================================================================== 6. 真实 MySQL
@pytest.mark.mysql
def test_task_flow_on_mysql(mysql_db):
    """真实 MySQL 8.4（库名 TEST_DB_NAME=dsj_t_b3）跑一遍创建→锁→自动保存→版本→恢复。"""
    from app.core.permissions import CurrentUser
    from app.modules.task import service as task_service
    from app.modules.task.models import TaskEditLog

    db = mysql_db
    user = CurrentUser(
        id=1, username="u1", display_name="测试员", org_id=None, is_admin=True, roles=["admin"], permissions={"*"}, data_scope="ALL"
    )
    # docs/18：ops 任务不再生成 Markdown 正文（D13），编辑器链路属于专项任务 → 显式建 project 任务
    # docs/22：建单必填任务分类。`mysql_engine` fixture 是 `drop_all + create_all(模型)` 重建的**空库**，
    # 不跑迁移也不跑种子，所以这里显式种 12 条内置分类（幂等），再取「专项任务 / 其他工作」
    from app.db.seed_templates import seed_task_categories
    from app.modules.task.categories import get_category_by_code

    seed_task_categories(db)
    db.flush()
    # 用「专项任务 / 专项治理」：**有正文模板**的分类（下面的断言要检查渲染出的章节）；
    # 「其他工作」兜底分类刻意不预填正文（docs/22 §3.2）
    cat_row = get_category_by_code(db, "project", "project_governance")
    assert cat_row is not None, "测试库缺少内置任务分类种子"
    task = task_service.create_task(
        db, user, title="MySQL 环境任务", priority="P2", task_type="project", category_id=int(cat_row.id)
    )
    db.commit()
    assert task.task_no.startswith("TSK-")
    assert "#### 背景" in task.content_md

    lock = task_service.acquire_lock(db, user, task.id)
    db.commit()
    assert lock["lock_token"]

    md = (task.content_md or "") + "\nMySQL 追加行\n"
    saved = task_service.autosave(db, user, task.id, content_md=md, lock_token=lock["lock_token"])
    db.commit()
    assert saved["added_lines"] >= 1

    ver = task_service.save_version(
        db, user, task.id, content_md=md + "版本行\n", lock_token=lock["lock_token"], base_version=0, summary="v1"
    )
    db.commit()
    assert ver["content_version"] == 1

    logs = task_service.list_edit_logs(db, user, task.id, parse_page(1, 20, "-created_at"))
    assert logs["total"] >= 2
    log_rows = db.execute(select(TaskEditLog).where(TaskEditLog.task_id == task.id)).scalars().all()
    assert all(r.diff_text for r in log_rows)

    restored = task_service.restore_version(db, user, task.id, 1, lock_token=lock["lock_token"])
    db.commit()
    assert restored["content_version"] == 2
