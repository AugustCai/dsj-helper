"""工作任务对接三方 TMS（docs/34）：映射 / 配置 / 客户端日志 / 推送 / 进度 outbox / 拉取 / 总开关。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from tests.test_b3_sample import api_ok, b3  # noqa: F401 - fixture

BASE = "/api/v1"


# ====================================================================== fake httpx
class FakeResp:
    def __init__(self, status_code: int, payload, *, text: str | None = None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload, ensure_ascii=False)

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _install_httpx(monkeypatch, handler):
    calls: list[dict] = []

    def fake_request(method, url, **kwargs):
        rec = {"method": method, "url": url, **kwargs}
        calls.append(rec)
        return handler(rec)

    monkeypatch.setattr(httpx, "request", fake_request)
    return calls


def _ok_save(rec):
    return FakeResp(201, {"code": 0, "msg": "OK", "data": {"id": 101, "seqNo": 101, "action": "create", "task": {"taskId": 101, "seqNo": 101, "status": "NOT_STARTED", "progressPercent": 0}}, "traceId": "tr-save"})


def _ok_progress(rec):
    return FakeResp(201, {"code": 0, "msg": "OK", "data": {"action": "progress", "task": {"taskId": 101, "progressPercent": 40, "status": "DOING", "statusLabel": "开展中"}}, "traceId": "tr-prog"})


def _enable(ctx, **over):
    body = {"enabled": True, "base_url": "http://tms.local:3000/api/v1/integration", "secret": "sec-123"}
    body.update(over)
    return api_ok(ctx.client().put(f"{BASE}/system/tms-config", json=body, headers=ctx.headers("admin")))


def _create(ctx, **over):
    body = {
        "task_type": "ops",
        "title": "TMS 对接测试任务",
        "reporter_name": "张伟",
        "description": "问题描述",
        "category_id": ctx.categories["ops_other"],
    }
    body.update(over)
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers("admin")), 201)


# ====================================================================== 纯函数映射
def test_mapping_urgency_status_and_progress_payloads():
    from app.modules.task import tms_mapping as m

    assert m.urgency_of("P1") == "紧急优先"
    assert m.urgency_of("P2") == "每日盯办"
    assert m.urgency_of("P3") == "重要任务"
    assert m.priority_of_urgency("紧急优先") == "P1"
    assert m.priority_of_urgency("每日盯办") == "P2"
    assert m.priority_of_urgency("重要任务") == "P3"
    assert m.priority_of_urgency("常规排期") == "P3"
    assert m.priority_of_urgency("未知") == "P2"
    assert m.clamp_percent(100) == 98
    assert m.clamp_percent(90) == 90
    assert m.clamp_percent(-3) == 0
    assert m.normalize_block_reason("短") == "挂起：短。"[: len(m.normalize_block_reason("短"))]
    assert len(m.normalize_block_reason("a")) >= 5
    # 确认完成：不传 statusAfter，进度 98
    p = m.build_progress_payload("confirm", percent=100, content="搞定", actor_tms_name="管理员")
    assert p["percentAfter"] == 98 and "statusAfter" not in p and "已确认完成" in p["content"]
    assert p["reporterName"] == "管理员"
    # 提交完成 → PENDING_CONFIRM + 90
    p = m.build_progress_payload("submit", percent=90, content="做完了")
    assert p["statusAfter"] == "PENDING_CONFIRM" and p["percentAfter"] == 90
    # 挂起 → BLOCKED + blockReason ≥5
    p = m.build_progress_payload("suspend", percent=40, reason="等资源")
    assert p["statusAfter"] == "BLOCKED" and len(p["blockReason"]) >= 5
    # 停止：只发 content，不改状态
    p = m.build_progress_payload("stop", percent=40, reason="不做了")
    assert "statusAfter" not in p and "percentAfter" not in p
    # 超过 2000 字截断
    p = m.build_progress_payload("process", percent=10, content="字" * 2500)
    assert len(p["content"]) <= 2000
    # split / join 人名
    assert m.split_names("王五、赵六,李四;王五") == ["王五", "赵六", "李四"]
    assert m.join_names(["王五", "赵六"]) == "王五、赵六"


# ====================================================================== 配置 / 调度 / 脱敏
def test_config_normalize_redact_and_due():
    from app.core.errors import AppError
    from app.modules.task import tms_config as c

    assert c.normalize_base_url("http://h:3000") == "http://h:3000/api/v1/integration"
    assert c.normalize_base_url("http://h:3000/api/v1") == "http://h:3000/api/v1/integration"
    assert c.normalize_base_url("http://h:3000/api/v1/openapi/") == "http://h:3000/api/v1/integration"
    assert c.normalize_base_url("http://h:3000/proxy/api/v1/integration") == "http://h:3000/proxy/api/v1/integration"
    for bad in ("ftp://x", "h:3000", "http://u:p@h:3000", "http://h:3000?x=1"):
        with pytest.raises(AppError):
            c.normalize_base_url(bad)
    # 脱敏
    red = c.redact_payload({"secret": "abc", "nested": {"token": "t", "title": "保留"}})
    assert red["secret"] == "***" and red["nested"]["token"] == "***" and red["nested"]["title"] == "保留"
    assert "***" in c.redact_text("http://h/api?secret=abc&x=1")
    assert "abc" not in c.redact_text("http://h/api?secret=abc&x=1")
    # 调度判定
    now = datetime(2026, 12, 31, 1, 0, 0)  # UTC → 本地 09:00
    cfg = {"enabled": True, "auto_sync_enabled": True, "configured": True, "sync_mode": "interval", "sync_interval_minutes": 30}
    assert c.due(now, cfg, {}) is True
    assert c.due(now, cfg, {"last_run_at": (now - timedelta(minutes=10)).isoformat()}) is False
    assert c.due(now, cfg, {"last_run_at": (now - timedelta(minutes=31)).isoformat()}) is True
    assert c.due(now, {**cfg, "enabled": False}, {}) is False
    daily = {**cfg, "sync_mode": "daily", "sync_times": "08:00,20:00"}
    assert c.due(now, daily, {}) is True
    assert c.due(now, daily, {"last_slot": "2026-12-31 08:00"}) is False
    assert c.current_slot(now, daily) == "2026-12-31 08:00"


# ====================================================================== 配置接口：秘钥掩码 / 权限
def test_config_endpoint_masks_secret_and_requires_admin(b3):
    ctx = b3
    # 非管理员无 tms:config → 403
    r = ctx.client().get(f"{BASE}/system/tms-config", headers=ctx.headers("alice"))
    assert r.status_code == 403
    api_ok(ctx.client().get(f"{BASE}/system/tms-config", headers=ctx.headers("admin")), 200)
    saved = _enable(ctx)
    assert saved["config"]["secret_configured"] is True
    assert "sec-123" not in json.dumps(saved)
    got = api_ok(ctx.client().get(f"{BASE}/system/tms-config", headers=ctx.headers("admin")))
    assert got["config"]["secret_masked"] and "sec-123" not in json.dumps(got)
    # 掩码/空值不覆盖秘钥
    api_ok(ctx.client().put(f"{BASE}/system/tms-config", json={"secret": got["config"]["secret_masked"]}, headers=ctx.headers("admin")))
    from app.modules.task import tms_config

    db = ctx.fresh()
    try:
        assert tms_config.get_config(db)["secret"] == "sec-123"
    finally:
        db.close()
    # meta 不泄露配置值
    meta = api_ok(ctx.client().get(f"{BASE}/tasks/tms/meta", headers=ctx.headers("admin")))
    assert meta["enabled"] is True and meta["can_sync"] is True
    assert "base_url" not in json.dumps(meta) and "secret" not in json.dumps(meta)


# ====================================================================== 推送 + 进度 outbox + 接口日志
def test_push_progress_flow_and_api_logs(b3, monkeypatch):
    ctx = b3
    _enable(ctx)

    def handler(rec):
        url = rec["url"]
        if url.endswith("/openapi/save"):
            return _ok_save(rec)
        if url.endswith("/openapi/progress"):
            return _ok_progress(rec)
        raise AssertionError(f"unexpected url {url}")

    calls = _install_httpx(monkeypatch, handler)

    # 新建任务 + 勾选同步
    out = _create(ctx, sync_to_tms=True)
    assert out["tms"]["requested"] is True and out["tms"]["log_id"]
    task_id = out["id"]
    from app.modules.task import tms_sync

    db = ctx.fresh()
    try:
        st = tms_sync.deliver_pending(db)
        db.commit()
    finally:
        db.close()
    save_call = [c for c in calls if c["url"].endswith("/openapi/save")][0]
    assert save_call["headers"]["X-Api-Key"] == "sec-123"
    assert "secret" not in save_call["json"]
    assert save_call["json"]["title"] == "TMS 对接测试任务"
    assert save_call["json"]["categoryName"] == "其他工作"
    assert save_call["json"]["ownerName"] == "管理员"
    assert "status" not in save_call["json"] and "progressPercent" not in save_call["json"]

    detail = api_ok(ctx.client().get(f"{BASE}/tasks/{task_id}", headers=ctx.headers("admin")))
    assert detail["tms"]["linked"] is True and detail["tms"]["tms_task_id"] == 101
    assert detail["tms"]["can_push"] is True

    # 添加处理记录 → 自动写入 outbox → 投递进度
    api_ok(ctx.client().post(f"{BASE}/tasks/{task_id}/progress", json={"content": "联调联试"}, headers=ctx.headers("admin")))
    db = ctx.fresh()
    try:
        from app.modules.task.tms_models import TaskTmsSyncLog

        logs = db.execute(select(TaskTmsSyncLog).where(TaskTmsSyncLog.task_id == task_id, TaskTmsSyncLog.action == "progress")).scalars().all()
        assert len(logs) == 1 and logs[0].status == "pending" and logs[0].local_action == "process"
        tms_sync.deliver_pending(db)
        db.commit()
        db.refresh(logs[0])
        assert logs[0].status == "success"
    finally:
        db.close()
    prog_calls = [c for c in calls if c["url"].endswith("/openapi/progress")]
    assert prog_calls and prog_calls[-1]["json"]["taskId"] == 101
    assert prog_calls[-1]["json"]["content"] == "联调联试"
    assert prog_calls[-1]["json"].get("statusAfter") is None
    assert prog_calls[-1]["json"].get("percentAfter") == 10

    # 提交完成 → PENDING_CONFIRM / 90
    api_ok(ctx.client().post(f"{BASE}/tasks/{task_id}/start", json={"content": "开始"}, headers=ctx.headers("admin")))
    api_ok(ctx.client().post(f"{BASE}/tasks/{task_id}/submit", json={"summary": "已完成"}, headers=ctx.headers("admin")))
    db = ctx.fresh()
    try:
        tms_sync.deliver_pending(db)
        db.commit()
    finally:
        db.close()
    prog_calls = [c for c in calls if c["url"].endswith("/openapi/progress")]
    submit_call = [c for c in prog_calls if c["json"].get("statusAfter") == "PENDING_CONFIRM"][-1]
    assert submit_call["json"]["percentAfter"] == 90

    # 确认完成 → 仅 percentAfter=98，不传 statusAfter（TMS 不能置完成）
    api_ok(ctx.client().post(f"{BASE}/tasks/{task_id}/confirm", json={"content": "通过"}, headers=ctx.headers("admin")))
    db = ctx.fresh()
    try:
        tms_sync.deliver_pending(db)
        db.commit()
    finally:
        db.close()
    prog_calls = [c for c in calls if c["url"].endswith("/openapi/progress")]
    confirm_call = prog_calls[-1]["json"]
    assert confirm_call["percentAfter"] == 98 and "statusAfter" not in confirm_call

    # 接口日志：每次 HTTP 尝试都有记录，且不含明文秘钥
    logs_api = api_ok(ctx.client().get(f"{BASE}/system/tms-api-logs", headers=ctx.headers("admin")))
    assert logs_api["total"] >= 4
    text = json.dumps(logs_api, ensure_ascii=False)
    assert "sec-123" not in text
    detail_log = api_ok(ctx.client().get(f"{BASE}/system/tms-api-logs/{logs_api['items'][0]['id']}", headers=ctx.headers("admin")))
    assert "requestBody" in detail_log and "responseBody" in detail_log
    meta = api_ok(ctx.client().get(f"{BASE}/system/tms-api-logs/meta", headers=ctx.headers("admin")))
    assert meta["recent24h"]["total"] >= 4


# ====================================================================== 总开关屏蔽
def test_master_switch_blocks_pages_and_api(b3, monkeypatch):
    ctx = b3
    _install_httpx(monkeypatch, _ok_save)
    _enable(ctx)
    api_ok(ctx.client().put(f"{BASE}/system/tms-config", json={"enabled": False}, headers=ctx.headers("admin")))
    meta = api_ok(ctx.client().get(f"{BASE}/tasks/tms/meta", headers=ctx.headers("admin")))
    assert meta["enabled"] is False and meta["can_sync"] is False and meta["can_push"] is False
    r = ctx.client().post(f"{BASE}/tasks/tms/sync", json={}, headers=ctx.headers("admin"))
    assert r.status_code == 422 and r.json()["code"] == "TMS_DISABLED"
    # 关闭时建单仍成功，但不入队同步
    out = _create(ctx, sync_to_tms=True)
    assert out["tms"]["requested"] is False
    detail = api_ok(ctx.client().get(f"{BASE}/tasks/{out['id']}", headers=ctx.headers("admin")))
    assert detail["tms"]["enabled"] is False and detail["tms"]["can_push"] is False
    r = ctx.client().post(f"{BASE}/tasks/{out['id']}/tms/sync", json={}, headers=ctx.headers("admin"))
    assert r.status_code == 422 and r.json()["code"] == "TMS_DISABLED"


# ====================================================================== 拉取 / 导入 / 进度入库 / 幂等
def _query_items():
    return [
        {
            "id": 202, "seqNo": 202, "title": "三方新任务", "requirement": "来自三方的需求",
            "categoryName": "其他工作", "urgencyName": "每日盯办", "status": "DOING", "progressPercent": 40,
            "receivedDate": "2026-12-30", "planStartDate": "2026-12-30", "planEndDate": "2026-12-31",
            "reporterName": "管理员", "ownerName": "管理员", "assigneeNames": "爱丽丝",
            "createdAt": "2026-12-30 09:00:00", "updatedAt": "2026-12-30 10:00:00",
            "progresses": [
                {"content": "三方进度一", "percent": 40, "authorName": "管理员", "createdAt": "2026-12-30 10:00:00"},
            ],
            "subtasks": [],
        }
    ]


def test_pull_imports_task_progress_and_is_idempotent(b3, monkeypatch):
    ctx = b3
    _enable(ctx, strict_user_check=False)
    items = _query_items()

    def handler(rec):
        assert rec["url"].endswith("/openapi/query")
        assert set(rec["params"].keys()) <= {"taskStartFrom", "taskStartTo", "taskId", "reporter", "owner", "assignee", "keyword"}
        return FakeResp(200, {"code": 0, "msg": "OK", "data": {"total": len(items), "items": items}, "traceId": "tr-q"})

    _install_httpx(monkeypatch, handler)
    stats = api_ok(ctx.client().post(f"{BASE}/tasks/tms/sync", json={"mode": "pull", "start": "2026-12-01", "end": "2026-12-31"}, headers=ctx.headers("admin")))
    assert stats["ok"] is True and stats["created"] == 1 and stats["progress_imported"] == 1
    db = ctx.fresh()
    try:
        from app.modules.task.models import Task, TaskProgress

        row = db.execute(select(Task).where(Task.tms_task_id == 202)).scalar_one()
        assert row.tms_origin == "pull" and row.status == "processing" and row.priority == "P2"
        assert row.assignee_id == ctx.users["alice"]["id"]
        progs = db.execute(select(TaskProgress).where(TaskProgress.task_id == row.id)).scalars().all()
        assert any(p.action == "tms_progress" and p.source == "tms" and p.content == "三方进度一" for p in progs)
        assert any(p.action == "tms_import" for p in progs)
        local_id = row.id
    finally:
        db.close()
    # 二次拉取：不重复建单、不重复入库进度
    stats2 = api_ok(ctx.client().post(f"{BASE}/tasks/tms/sync", json={"mode": "pull", "start": "2026-12-01", "end": "2026-12-31"}, headers=ctx.headers("admin")))
    assert stats2["created"] == 0 and stats2["progress_imported"] == 0
    detail = api_ok(ctx.client().get(f"{BASE}/tasks/{local_id}", headers=ctx.headers("admin")))
    prog = [p for p in detail["progress"] if p["action"] == "tms_progress"]
    assert len(prog) == 1 and prog[0]["source"] == "tms" and prog[0]["tms_author"] == "管理员"
    assert detail["tms"]["tms_progress_percent"] == 40


# ====================================================================== 测试连接 + 失败接口日志
def test_connection_failure_logged_and_redacted(b3, monkeypatch):
    ctx = b3
    _enable(ctx)

    def handler(rec):
        return FakeResp(403, {"code": 40301, "msg": "秘钥错误", "data": None, "traceId": "tr-auth"})

    _install_httpx(monkeypatch, handler)
    out = api_ok(ctx.client().post(f"{BASE}/system/tms-config/test", json={}, headers=ctx.headers("admin")))
    assert out["ok"] is False and "秘钥" in out["error"] and out["trace_id"] == "tr-auth"
    logs = api_ok(ctx.client().get(f"{BASE}/system/tms-api-logs?result=fail&keyword=tr-auth", headers=ctx.headers("admin")))
    assert logs["total"] == 1
    item = logs["items"][0]
    assert item["httpStatus"] == 403 and item["bizCode"] == 40301 and item["errorKind"] == "auth"
    assert "sec-123" not in json.dumps(item, ensure_ascii=False)
    full = api_ok(ctx.client().get(f"{BASE}/system/tms-api-logs/{item['id']}", headers=ctx.headers("admin")))
    assert "sec-123" not in json.dumps(full, ensure_ascii=False) and "sec-123" not in (full["url"] or "")
    # 普通用户无 log:view / tms:config → 403
    assert ctx.client().get(f"{BASE}/system/tms-api-logs", headers=ctx.headers("alice")).status_code == 403


# ====================================================================== worker：到点自动同步 + 心跳
def test_worker_tick_runs_auto_pull_when_due(b3, monkeypatch):
    ctx = b3
    _enable(ctx, auto_sync_enabled=True, sync_mode="interval", sync_interval_minutes=5)

    def handler(rec):
        return FakeResp(200, {"code": 0, "msg": "OK", "data": {"total": 0, "items": []}, "traceId": "tr-auto"})

    _install_httpx(monkeypatch, handler)
    from app.worker import tms_sync as worker_tms
    from app.modules.task.tms_models import TaskTmsSyncLog
    from sqlalchemy import select

    db = ctx.fresh()
    try:
        out = worker_tms.tick(db, use_lock=False)
        db.commit()
        assert out["auto"]["ran"] is True and out["auto"]["ok"] is True
        # 未到间隔不重复拉取
        out2 = worker_tms.tick(db, use_lock=False)
        assert out2["auto"]["ran"] is False
        logs = db.execute(select(TaskTmsSyncLog).where(TaskTmsSyncLog.action == "pull")).scalars().all()
        assert logs and logs[-1].status == "success"
    finally:
        db.close()


# ====================================================================== 单任务刷新三方状态 + 路由顺序
def test_refresh_single_task_and_route_order(b3, monkeypatch):
    ctx = b3
    _enable(ctx, strict_user_check=False)
    calls = []

    def handler(rec):
        url = rec["url"]
        calls.append(rec)
        if url.endswith("/openapi/save"):
            return _ok_save(rec)
        if url.endswith("/openapi/query"):
            return FakeResp(200, {"code": 0, "msg": "OK", "data": {"total": 1, "items": [{
                "id": 101, "seqNo": 101, "title": "三方改名后的标题", "requirement": "三方需求",
                "categoryName": "其他工作", "urgencyName": "每日盯办", "status": "DOING", "progressPercent": 55,
                "receivedDate": "2026-12-30", "planStartDate": "2026-12-30", "planEndDate": "2026-12-31",
                "reporterName": "管理员", "ownerName": "管理员", "assigneeNames": "",
                "createdAt": "2026-12-30 09:00:00", "updatedAt": "2026-12-30 10:00:00",
                "progresses": [{"content": "刷新带回来的进度", "percent": 55, "authorName": "管理员", "createdAt": "2026-12-30 10:00:00"}],
                "subtasks": [],
            }]}, "traceId": "tr-refresh"})
        raise AssertionError(url)

    _install_httpx(monkeypatch, handler)
    out = _create(ctx, sync_to_tms=True)
    tid = out["id"]
    from app.modules.task import tms_sync

    db = ctx.fresh()
    try:
        tms_sync.deliver_pending(db)
        db.commit()
    finally:
        db.close()
    res = api_ok(ctx.client().post(f"{BASE}/tasks/{tid}/tms/refresh", json={}, headers=ctx.headers("admin")))
    assert res["ok"] is True and res["updated"] is True and res["progress_added"] == 1
    assert res["tms_progress_percent"] == 55
    detail = api_ok(ctx.client().get(f"{BASE}/tasks/{tid}", headers=ctx.headers("admin")))
    assert detail["title"] == "三方改名后的标题"
    assert any(p.get("source") == "tms" and p.get("content") == "刷新带回来的进度" for p in detail["progress"])

    # 路由顺序：静态子路径必须排在动态之前
    from app.main import app

    paths = [getattr(r, "path", "") for r in app.routes]
    assert paths.index("/api/v1/tasks/tms/meta") < paths.index("/api/v1/tasks/{task_id}")
    assert paths.index("/api/v1/tasks/tms/sync") < paths.index("/api/v1/tasks/{task_id}")
    assert paths.index("/api/v1/system/tms-api-logs/meta") < paths.index("/api/v1/system/tms-api-logs/{log_id}")
