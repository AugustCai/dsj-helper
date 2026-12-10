"""AI 评审问题描述（docs/19 §3.15）。

覆盖（方案定稿的三条硬约束 + 工程边界）：
1. **可选、不改变流程**：评审不推进 7 态状态机、不发通知；未评审不阻塞其他功能（只要 AI 判定清晰即完成）；
2. **仅「一键并入」写 `content_md`**：`answer` 只落会话，`apply` 才写任务并留处理记录；
3. **没有 AI 就不提供**：`AI_ENABLED=false` 或 AI 返回不可解析 → 503 `AI_UNAVAILABLE`，且**不建会话、不编造问题**；
4. 工程边界：权限同 `update_problem`、会话幂等、轮次上限后端强制、会话不可跨任务、静态路由不被 `{id}` 抢占。
"""
from __future__ import annotations

import json

import pytest

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"

ASKING = {
    "status": "asking",
    "questions": [
        {"id": "q1", "text": "「没更新」的具体表现是什么？", "why": "区分现象", "options": ["没有今天增量", "有分区无数据", "表空"]},
        {"id": "q2", "text": "影响范围与首次发现时间？", "why": "评估影响", "options": []},
        {"id": "q3", "text": "是否已重跑过调度？", "why": "避免重复排查", "options": ["已重跑无效", "未重跑"]},
        {"id": "q4", "text": "第四个问题（超过每轮上限，应被截断）", "options": []},
    ],
}
DONE = {"status": "done", "questions": [], "summary": "表：dws.dws_order_daily；表现：无今日增量；影响：下游报表；已重跑无效。"}


# ====================================================================== fixtures / helpers
@pytest.fixture()
def ai_on(monkeypatch):
    """开启 AI 且把 `call_ai` 换成可编排的假实现（测试不依赖网络）。"""
    from app.modules.ai import provider

    state: dict = {"enabled": True, "payload": ASKING, "degraded": False, "calls": 0, "bad": False}
    cfg = provider.AiConfig(enabled=True, base_url="http://mock", api_key="k", model="mock-model")
    monkeypatch.setattr(provider, "load_config", lambda db=None: cfg)

    async def fake_call_ai(db, **kw):
        from app.modules.ai.provider import AiResult

        state["calls"] += 1
        if state["degraded"]:
            return AiResult(content="", model="mock-model", degraded=True, status="failed", error="boom")
        content = "这不是 JSON" if state["bad"] else json.dumps(state["payload"], ensure_ascii=False)
        return AiResult(content=content, model="mock-model", degraded=False, duration_ms=5)

    monkeypatch.setattr(provider, "call_ai", fake_call_ai)
    return state


@pytest.fixture()
def ai_off(monkeypatch):
    """显式关闭 AI（默认配置就是关闭，这里再兜一次，防止外部 env 打开）。"""
    from app.modules.ai import provider

    async def fake_call_ai(db, **kw):  # pragma: no cover - 降级时不应调用
        raise AssertionError("AI 关闭时不应调用 call_ai")

    cfg = provider.AiConfig(enabled=False)
    monkeypatch.setattr(provider, "load_config", lambda db=None: cfg)
    monkeypatch.setattr(provider, "call_ai", fake_call_ai)
    return cfg


def _create(ctx, who="alice", **payload):
    """alice 创建并**由自己接收**（received_by=alice），保证她有评审权限。"""
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）
    body = {
        "task_type": "ops",
        "title": "订单表数据未更新",
        "reporter_name": "张伟",
        "description": "昨日订单表数据未更新",
        "receive_by_self": True,
    }
    # docs/22：建单必填任务分类（夹具已种 12 条内置分类）；
    # **分类一级必须与 task_type 一致**（project 任务要配专项分类，否则 422 CATEGORY_TYPE_MISMATCH）
    _tt = payload.get("task_type") or body.get("task_type") or "ops"
    body.setdefault("category_id", ctx.categories["project_other" if _tt == "project" else "ops_other"])
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _detail(ctx, tid, who="alice"):
    return api_ok(ctx.client().get(f"{BASE}/tasks/{tid}", headers=ctx.headers(who)))


def _start(ctx, tid, who="alice", **body):
    return ctx.client().post(f"{BASE}/tasks/{tid}/problem-ai/review/start", json=body or {}, headers=ctx.headers(who))


def _answer(ctx, tid, sid, answers, who="alice"):
    return ctx.client().post(
        f"{BASE}/tasks/{tid}/problem-ai/review/answer", json={"session_id": sid, "answers": answers}, headers=ctx.headers(who)
    )


def _apply(ctx, tid, sid, who="alice"):
    return ctx.client().post(f"{BASE}/tasks/{tid}/problem-ai/review/apply", json={"session_id": sid}, headers=ctx.headers(who))


def _answers_from(session):
    return [{"question_id": q["id"], "choices": (q.get("options") or [""])[:1], "text": ""} for q in session["questions"]]


ANSWER_ALL = [{"question_id": "q1", "choices": ["没有今天增量"], "text": ""}, {"question_id": "q2", "text": "影响下游报表，09:10 发现"}]


# ====================================================================== 1. 权限
def test_start_forbidden_for_unrelated_user(b3, ai_on):
    task = _create(b3)
    resp = _start(b3, task["id"], who="bob")
    assert resp.status_code in (403, 404), resp.text


def test_start_allowed_for_project_task(b3, ai_on):
    """v1.17：专项任务也使用「问题描述」，因此同样支持 AI 评审。

    历史上这里断言 409 `NOT_OPS_TASK`，已随流程统一放开。
    """
    task = _create(b3, task_type="project")
    resp = _start(b3, task["id"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "active"


def test_admin_can_review_unreceived_task(b3, ai_on):
    """未被接收时创建人可改 → 管理员同样可评审（与 update_problem 同口径）。"""
    task = _create(b3, receive_by_self=False)
    out = api_ok(_start(b3, task["id"], who="admin"))
    assert out["status"] in ("active",)
    assert out["turn"] == 1


# ====================================================================== 2. 轮次
def test_first_turn_questions_capped(b3, ai_on):
    """每轮最多 3 问（AI 返回 4 个也会被截断）。"""
    task = _create(b3)
    out = api_ok(_start(b3, task["id"]))
    assert out["resumed"] is False
    assert out["status"] == "active"
    assert [q["id"] for q in out["questions"]] == ["q1", "q2", "q3"]
    assert out["max_turns"] == 6


def test_answer_goes_to_next_turn(b3, ai_on):
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    out = api_ok(_answer(b3, task["id"], sid, ANSWER_ALL))
    assert out["status"] == "active"
    assert out["turn"] == 2
    # 上一轮的回答被记录下来（供面板回放）
    assert out["turns"][0]["answers"]["q1"]["choices"] == ["没有今天增量"]


def test_answer_marks_done_and_writes_nothing(b3, ai_on):
    """AI 判定清晰 → status=done，但**任务内容此时不变**（只有 apply 才写）。"""
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    ai_on["payload"] = DONE
    out = api_ok(_answer(b3, task["id"], sid, ANSWER_ALL))
    assert out["status"] == "done"
    assert "dws_order_daily" in out["summary"]
    assert "AI 评审补充" in out["merged_text"]

    detail = _detail(b3, task["id"])
    assert detail["content_md"] == "昨日订单表数据未更新"
    assert detail["review"]["status"] == "none"


def test_turn_limit_forces_done(b3, ai_on):
    """第 6 轮无论 AI 怎么说都强制 done（后端兜底）。"""
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    # 第 1 轮在 start 里完成，之后每 answer 一次 +1；模型一直说 asking，必须由后端在第 6 轮收口
    for i in range(2, 7):
        out = api_ok(_answer(b3, task["id"], sid, ANSWER_ALL))
        if out["status"] == "done":
            assert out["turn"] == 6, f"第 {out['turn']} 轮就 done 了，模型自述不应被直接采信"
            assert out["turn"] == i
            break
    else:  # pragma: no cover
        pytest.fail("6 轮后仍未结束")


def test_session_not_shareable_across_tasks(b3, ai_on):
    task_a = _create(b3, title="任务A")
    task_b = _create(b3, title="任务B")
    sid = api_ok(_start(b3, task_a["id"]))["session_id"]
    resp = _answer(b3, task_b["id"], sid, ANSWER_ALL)
    assert resp.status_code == 404, resp.text


def test_answer_rejects_unknown_question(b3, ai_on):
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    resp = _answer(b3, task["id"], sid, [{"question_id": "q999", "text": "x"}])
    # 项目约定：AppError 统一映射 422（见 app/core/errors.py 全局 handler）
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "VALIDATION_ERROR"


def test_answer_requires_at_least_one_filled(b3, ai_on):
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    assert _answer(b3, task["id"], sid, []).status_code == 422  # pydantic：至少一条回答
    assert _answer(b3, task["id"], sid, [{"question_id": "q1", "text": "   "}]).status_code == 422


# ====================================================================== 3. 降级（没有 AI 就不可用）
def test_start_without_ai_returns_503_and_creates_no_session(b3, ai_off):
    task = _create(b3)
    resp = _start(b3, task["id"])
    assert resp.status_code == 503, resp.text
    assert resp.json()["code"] == "AI_UNAVAILABLE"

    from app.modules.task.models import TaskProblemReview

    db = b3.fresh()
    try:
        assert db.query(TaskProblemReview).filter(TaskProblemReview.task_id == task["id"]).count() == 0
    finally:
        db.close()


def test_start_degrades_when_ai_call_fails(b3, ai_on):
    ai_on["degraded"] = True
    task = _create(b3)
    resp = _start(b3, task["id"])
    assert resp.status_code == 503, resp.text
    assert resp.json()["code"] == "AI_UNAVAILABLE"


def test_start_degrades_on_unparsable_ai_output(b3, ai_on):
    """AI 返回非 JSON：绝不编造问题，直接 503。"""
    ai_on["bad"] = True
    task = _create(b3)
    resp = _start(b3, task["id"])
    assert resp.status_code == 503, resp.text


def test_detail_marks_can_review_false_without_ai(b3, ai_off):
    task = _create(b3)
    detail = _detail(b3, task["id"])
    assert detail["review"]["can_review"] is False
    assert "AI" in (detail["review"]["can_review_reason"] or "")


def test_detail_can_review_for_receiver(b3, ai_on):
    task = _create(b3)
    detail = _detail(b3, task["id"])
    assert detail["review"]["can_review"] is True
    assert detail["review"]["status"] == "none"


# ====================================================================== 4. 幂等
def test_start_is_idempotent(b3, ai_on):
    task = _create(b3)
    first = api_ok(_start(b3, task["id"]))
    calls = ai_on["calls"]
    second = api_ok(_start(b3, task["id"]))
    assert second["session_id"] == first["session_id"]
    assert second["resumed"] is True
    assert ai_on["calls"] == calls, "恢复会话不应重复调用 AI"

    forced = api_ok(_start(b3, task["id"], force=True))
    assert forced["session_id"] != first["session_id"]
    assert ai_on["calls"] == calls + 1


# ====================================================================== 5. 应用（唯一写入路径）
def test_apply_writes_problem_and_progress(b3, ai_on):
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    ai_on["payload"] = DONE
    api_ok(_answer(b3, task["id"], sid, ANSWER_ALL))
    before = _detail(b3, task["id"])
    n_progress = len(before["progress"])

    out = api_ok(_apply(b3, task["id"], sid))
    assert "昨日订单表数据未更新" in out["content_md"]  # 原文保留
    assert "AI 评审补充" in out["content_md"]
    assert out["review_status"] == "completed"

    after = _detail(b3, task["id"])
    assert after["content_md"] == out["content_md"]
    assert after["review"]["status"] == "completed"
    assert len(after["progress"]) == n_progress + 1
    assert any("AI 评审" in (p["content"] or "") for p in after["progress"])
    # **不推进状态机**
    assert after["status"] == before["status"]


def test_apply_twice_is_conflict(b3, ai_on):
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    ai_on["payload"] = DONE
    api_ok(_answer(b3, task["id"], sid, ANSWER_ALL))
    api_ok(_apply(b3, task["id"], sid))
    resp = _apply(b3, task["id"], sid)
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "REVIEW_ALREADY_APPLIED"


def test_answer_after_done_is_conflict(b3, ai_on):
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    ai_on["payload"] = DONE
    api_ok(_answer(b3, task["id"], sid, ANSWER_ALL))
    resp = _answer(b3, task["id"], sid, ANSWER_ALL)
    assert resp.status_code == 409, resp.text


# ====================================================================== 6. 放弃
def test_cancel_keeps_problem_untouched(b3, ai_on):
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    out = api_ok(b3.client().delete(f"{BASE}/tasks/{task['id']}/problem-ai/review/{sid}", headers=b3.headers("alice")))
    assert out["status"] == "canceled"
    detail = _detail(b3, task["id"])
    assert detail["content_md"] == "昨日订单表数据未更新"
    assert detail["review"]["status"] == "none"
    # 取消后不能并入
    assert _apply(b3, task["id"], sid).status_code == 409


# ====================================================================== 7. 路由 / 兼容
def test_static_routes_not_shadowed_by_session_id(b3, ai_on):
    """`/review/start` 不能被 `/review/{session_id}` 当成 id 解析（422/404）。"""
    task = _create(b3)
    assert _start(b3, task["id"]).status_code == 200
    resp = b3.client().delete(f"{BASE}/tasks/{task['id']}/problem-ai/review/abc", headers=b3.headers("alice"))
    assert resp.status_code == 422, resp.text


def test_legacy_task_without_review_status(b3, ai_off):
    """历史任务的 `problem_review_status` 为空 → 视同 none，详情不报错。"""
    task = _create(b3)
    from app.modules.task.models import Task

    db = b3.fresh()
    try:
        row = db.get(Task, task["id"])
        row.problem_review_status = None
        db.commit()
    finally:
        db.close()
    detail = _detail(b3, task["id"])
    assert detail["review"]["status"] == "none"
    assert detail["review"]["can_review"] is False  # AI 关闭


# ====================================================================== 8. 回归：审查发现的问题
def test_apply_requires_done_state(b3, ai_on):
    """P2-2：问答还没结束时并入，会把原文原样写回却标「已完成」——必须 409。"""
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    resp = _apply(b3, task["id"], sid)
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "REVIEW_NOT_DONE"
    detail = _detail(b3, task["id"])
    assert detail["content_md"] == "昨日订单表数据未更新"
    assert detail["review"]["status"] == "none"


def test_answer_failure_keeps_user_answers(b3, ai_on):
    """P1-1：AI 调用失败时，用户刚填的回答必须已落库（不能整轮回滚丢答案）。"""
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    ai_on["degraded"] = True
    resp = _answer(b3, task["id"], sid, ANSWER_ALL)
    assert resp.status_code == 503, resp.text

    from app.modules.task.models import TaskProblemReview

    db = b3.fresh()
    try:
        row = db.get(TaskProblemReview, sid)
        db.refresh(row)
        last = (row.turns or [])[-1]
        assert last["answers"]["q1"]["choices"] == ["没有今天增量"]
        assert row.turn == 2  # 轮次已推进，用户重试时不会重复计
        assert row.status == "active"
    finally:
        db.close()


def test_start_force_cancels_old_active(b3, ai_on):
    """P2-3：force 重建后同一任务不能残留多条 active。"""
    task = _create(b3)
    first = api_ok(_start(b3, task["id"]))
    second = api_ok(_start(b3, task["id"], force=True))
    assert second["session_id"] != first["session_id"]

    from app.modules.task.models import TaskProblemReview

    db = b3.fresh()
    try:
        actives = (
            db.query(TaskProblemReview)
            .filter(TaskProblemReview.task_id == task["id"], TaskProblemReview.status == "active")
            .all()
        )
        assert len(actives) == 1
        assert actives[0].id == second["session_id"]
    finally:
        db.close()
    # 旧会话已结束，不能再回答
    assert _answer(b3, task["id"], first["session_id"], ANSWER_ALL).status_code == 409


def test_answer_rejects_choice_not_in_options(b3, ai_on):
    """P3-1：不在可选项里的 choices 会被丢弃（不污染下一轮上下文）。"""
    task = _create(b3)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    out = api_ok(_answer(b3, task["id"], sid, [{"question_id": "q1", "choices": ["不存在的选项XYZ"], "text": "手工补充"}]))
    answers = out["turns"][-2]["answers"]["q1"]
    assert answers["choices"] == []
    assert answers["text"] == "手工补充"


def test_merged_text_not_silently_truncated(b3, ai_on):
    """P3-3：合并后超 2 万字时不静默截断原文，而是明确拒绝并入（422）。"""
    long_problem = "原" * 19990
    task = _create(b3, description=long_problem)
    sid = api_ok(_start(b3, task["id"]))["session_id"]
    ai_on["payload"] = {"status": "done", "questions": [], "summary": "补" * 100}
    out = api_ok(_answer(b3, task["id"], sid, ANSWER_ALL))
    assert out["status"] == "done"
    assert out["merged_text"] == ""  # 不返回被截断的半截文本

    resp = _apply(b3, task["id"], sid)
    assert resp.status_code == 422, resp.text
