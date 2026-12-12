"""`sys_log` 查询接口（docs/25 P3）。

守的边界：
1. **粘贴整段错误文本能抽出 trace_id** —— 用户从群里复制的是整句提示，不是裸 ID；
2. **抽不出 ID 要 422 而不是空列表** —— 空列表会让用户以为"日志真的没有"；
3. **权限**：只有 `sys.log.read` 能查，组长/运维 403；
4. **路由顺序**：`/system/logs/meta`、`/system/logs/trace/{id}` 不被 `/audit-logs/{log_id}` 之类抢占；
5. **查询写审计**：谁查了什么 trace。
"""
from __future__ import annotations

import pytest

from tests.test_b3_sample import api_ok, b3  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("b3")


def _seed_log(db, **kw):
    """直接往 sys_log 插一行（模拟 DBLogHandler 写过）。"""
    from app.core.timeutil import now_utc
    from app.modules.audit.models import SysLog

    row = SysLog(
        trace_id=kw.get("trace_id"),
        level=kw.get("level", "ERROR"),
        logger=kw.get("logger", "app.modules.task.flow"),
        message=kw.get("message", "确认失败"),
        exc_text=kw.get("exc_text"),
        path=kw.get("path"),
        method=kw.get("method"),
        status_code=kw.get("status_code"),
        duration_ms=kw.get("duration_ms"),
        user_id=kw.get("user_id"),
        created_at=kw.get("created_at") or now_utc(),
    )
    db.add(row)
    db.flush()
    return row


def _grant(b3, who: str, codes: list[str]) -> None:
    """给某个用户追加一组权限码。"""
    from tests.test_b3_sample import _assign_role, _make_role_with_perms

    db = b3.db
    role_id = _make_role_with_perms(db, code=f"grant_{who}_{len(codes)}", data_scope="SELF", perm_codes=codes)
    _assign_role(db, b3.users[who]["id"], role_id)
    db.commit()


class TestExtractTraceId:
    """`service.extract_trace_id()` 是接口的核心输入解析（唯一实现处）。"""

    def test_bare_id(self):
        from app.modules.audit.service import extract_trace_id

        assert extract_trace_id("a3f8c2d1e4b5a697") == "a3f8c2d1e4b5a697"

    def test_uppercase_normalized(self):
        from app.modules.audit.service import extract_trace_id

        assert extract_trace_id("A3F8C2D1E4B5A697") == "a3f8c2d1e4b5a697"

    def test_from_full_sentence(self):
        """用户实际粘贴的是整句提示（P4 的提示文案）。"""
        from app.modules.audit.service import extract_trace_id

        text = "系统繁忙，请稍后重试\n错误编号：a3f8c2d1e4b5a697（已复制，请发给管理员）"
        assert extract_trace_id(text) == "a3f8c2d1e4b5a697"

    def test_from_log_line(self):
        from app.modules.audit.service import extract_trace_id

        assert extract_trace_id("[2026-12-12T10:00:00] ERROR task.flow [d2b5e1a8c3f40a19] 炸了") == "d2b5e1a8c3f40a19"

    def test_no_id(self):
        from app.modules.audit.service import extract_trace_id

        assert extract_trace_id("随便一段没有编号的文字") is None
        assert extract_trace_id("") is None
        assert extract_trace_id(None) is None


class TestQueryApi:
    def test_admin_can_query(self, b3):
        _seed_log(b3.db, trace_id="aaaa1111bbbb2222", message="确认失败")
        b3.db.commit()
        r = b3.client().get("/api/v1/system/logs", headers=b3.headers("admin"))
        body = api_ok(r)
        assert body["total"] == 1
        assert body["items"][0]["trace_id"] == "aaaa1111bbbb2222"

    def test_query_by_pasted_sentence(self, b3):
        """**核心入口**：整段粘贴也能查。"""
        _seed_log(b3.db, trace_id="aaaa1111bbbb2222")
        _seed_log(b3.db, trace_id="cccc3333dddd4444")
        b3.db.commit()
        c = b3.client()
        r = c.get(
            "/api/v1/system/logs",
            params={"trace_id": "系统繁忙，请稍后重试\n错误编号：aaaa1111bbbb2222（已复制）"},
            headers=b3.headers("admin"),
        )
        body = api_ok(r)
        assert body["total"] == 1
        assert body["items"][0]["trace_id"] == "aaaa1111bbbb2222"

    def test_unparseable_trace_id_is_422_not_empty(self, b3):
        """抽不出 ID 必须 422：返回空列表会让用户以为"日志真的没有"。"""
        r = b3.client().get("/api/v1/system/logs", params={"trace_id": "完全不是编号"}, headers=b3.headers("admin"))
        assert r.status_code == 422
        assert r.json()["code"] == "VALIDATION_ERROR"

    def test_level_filter(self, b3):
        _seed_log(b3.db, level="WARNING", message="慢请求")
        _seed_log(b3.db, level="ERROR", message="炸了")
        b3.db.commit()
        body = api_ok(b3.client().get("/api/v1/system/logs", params={"level": "ERROR"}, headers=b3.headers("admin")))
        assert body["total"] == 1
        assert body["items"][0]["level"] == "ERROR"

    def test_keyword_searches_exc_text(self, b3):
        """研发常拿异常类型名来搜，堆栈里命中也算。"""
        _seed_log(b3.db, message="处理失败", exc_text="Traceback ...\nRuntimeError: 验收失败")
        _seed_log(b3.db, message="无关记录")
        b3.db.commit()
        body = api_ok(b3.client().get("/api/v1/system/logs", params={"keyword": "RuntimeError"}, headers=b3.headers("admin")))
        assert body["total"] == 1

    def test_operator_forbidden(self, b3):
        """**默认只有 admin**：堆栈含表名/SQL/内部路径。"""
        r = b3.client().get("/api/v1/system/logs", headers=b3.headers("alice"))
        assert r.status_code == 403

    def test_granted_user_can_query(self, b3):
        """授权后普通用户可用（双闸门：只授操作码不够，还要页面码）。"""
        _grant(b3, "alice", ["menu:sys.log", "log:view"])
        r = b3.client().get("/api/v1/system/logs", headers=b3.headers("alice"))
        api_ok(r)

    def test_query_writes_audit(self, b3):
        """每次查询都要留痕（docs/25 §4.3.6）。"""
        from sqlalchemy import select

        from app.modules.audit.models import AuditLog

        _seed_log(b3.db, trace_id="aaaa1111bbbb2222")
        b3.db.commit()
        c = b3.client()
        api_ok(c.get("/api/v1/system/logs", params={"trace_id": "aaaa1111bbbb2222"}, headers=b3.headers("admin")))
        rows = b3.db.execute(
            select(AuditLog).where(AuditLog.action == "system.log.query")
        ).scalars().all()
        assert len(rows) >= 1
        assert rows[-1].target_type == "sys_log"
        assert rows[-1].target_id == "aaaa1111bbbb2222"


class TestTimelineApi:
    def test_timeline_ordered_asc(self, b3):
        """同一 trace 的链路要按**时间正序**，形成"这次请求发生了什么"的叙事。"""
        from datetime import timedelta

        from app.core.timeutil import now_utc

        t0 = now_utc()
        _seed_log(b3.db, trace_id="eeee5555ffff6666", level="INFO", message="进入", created_at=t0)
        _seed_log(b3.db, trace_id="eeee5555ffff6666", level="ERROR", message="炸开", created_at=t0 + timedelta(milliseconds=50))
        _seed_log(b3.db, trace_id="eeee5555ffff6666", level="WARNING", message="兜底", created_at=t0 + timedelta(milliseconds=90))
        b3.db.commit()
        body = api_ok(b3.client().get("/api/v1/system/logs/trace/eeee5555ffff6666", headers=b3.headers("admin")))
        assert [i["message"] for i in body["items"]] == ["进入", "炸开", "兜底"]

    def test_timeline_not_swallowed_by_other_routes(self, b3):
        """路由顺序：`/system/logs/trace/xxx` 不能被别的前缀吃掉。"""
        r = b3.client().get("/api/v1/system/logs/trace/aaaa1111bbbb2222", headers=b3.headers("admin"))
        api_ok(r)

    def test_meta_route(self, b3):
        """`/system/logs/meta` 必须存在且不被 `{id}` 抢占（否则 422）。"""
        body = api_ok(b3.client().get("/api/v1/system/logs/meta", headers=b3.headers("admin")))
        assert "ERROR" in body["levels"]
        assert "db_handler_disabled_reason" in body


class TestRetention:
    def test_prune_removes_only_old(self, b3):
        from datetime import timedelta

        from app.core.timeutil import now_utc
        from app.modules.audit.service import prune_sys_log

        now = now_utc()
        _seed_log(b3.db, message="三天前", created_at=now - timedelta(days=3))
        _seed_log(b3.db, message="十天前", created_at=now - timedelta(days=10))
        b3.db.flush()
        n = prune_sys_log(b3.db, days=7)
        b3.db.commit()
        assert n == 1
        body = api_ok(b3.client().get("/api/v1/system/logs", headers=b3.headers("admin")))
        assert [i["message"] for i in body["items"]] == ["三天前"]
