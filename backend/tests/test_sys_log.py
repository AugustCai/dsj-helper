"""运行日志落库（docs/25 P3）：脱敏 + DBLogHandler + 熔断。

守三条硬约束：
1. **脱敏**：密码 / token / 连接串 / 手机号 / 邮箱 / 身份证**落库前**已脱敏（安全红线）；
2. **绝不阻塞业务**：写库失败时请求照常，业务异常不被日志吞掉；
3. **绝不刷屏**：表不存在这类结构性错误**一次即熔断**，不逐条打印 SQL 与参数。
"""
from __future__ import annotations

import logging

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool

from app.core import log_db
from app.core.log_db import DBLogHandler, redact


# ====================================================================== 脱敏
class TestRedact:
    """安全红线：漏脱一次就等于把生产密钥展示给管理员。"""

    def test_password_equals(self):
        assert "hunter2" not in redact("password=hunter2 user=bob")
        assert "***" in redact("password=hunter2 user=bob")

    def test_password_json_double_quote(self):
        """JSON 形式 `"password": "xxx"` —— 老正则只认 `password=xxx`，会原样留下密码。"""
        out = redact('{"password": "s3cret!", "user": "bob"}')
        assert "s3cret!" not in out
        assert "**" in out
        # 用户字段不能跟着被吃掉
        assert "bob" in out

    def test_authorization_bearer(self):
        """`Authorization: Bearer xxx` 的值含空格，必须整段吃掉，不能只剩 `Bearer`。"""
        out = redact("Authorization: Bearer abcdefgh12345678")
        assert "abcdefgh12345678" not in out

    def test_bearer_token_alone(self):
        out = redact("header bearer abcdefgh12345678xyz")
        assert "abcdefgh12345678xyz" not in out

    def test_url_credential(self):
        out = redact("mysql+pymysql://root:p@ss@127.0.0.1:3306/db")
        assert "root:***@" in out

    def test_phone(self):
        out = redact("phone 13812345678")
        assert out == "phone 138****5678"

    def test_email(self):
        out = redact("mail bob@corp.com")
        assert "bob@corp.com" not in out
        assert "bo***@corp.com" in out

    def test_idcard(self):
        out = redact("id 110101199001011234")
        assert "110101199001011234" not in out

    def test_none_and_empty(self):
        assert redact(None) == ""
        assert redact("") == ""

    def test_plain_text_untouched(self):
        """普通文案不能被误伤（否则日志页面全是 *** 就失去排查价值）。"""
        text = "任务 T-2026-001 确认失败：状态 pending_receive 不能直接 confirm"
        assert redact(text) == text


# ====================================================================== Handler
@pytest.fixture()
def _restore_session(monkeypatch):
    """**全局引擎必须还原**。

    `app.db.session.set_engine()` 改的是模块级全局 `engine` / `SessionLocal`，
    不还原会**污染后续所有用例**：它们拿到的是已经 dispose 的 SQLite 内存库，
    表现为莫名其妙的 `no such table: task`（实测：全量跑时
    `test_task_reporter_candidates` 挂、单独跑却全过）。
    这里在用例前后保存/恢复这两个全局。
    """
    from app.db import session as dbsession

    saved_engine = dbsession.engine
    saved_factory = dbsession.SessionLocal
    yield
    dbsession.engine = saved_engine
    dbsession.SessionLocal = saved_factory


@pytest.fixture()
def store_db(_restore_session):
    """把全局会话指向一个建好 sys_log 的 SQLite 内存库。"""
    from app.db.base import Base
    from app.db.base_import import import_all_models
    from app.db.session import set_engine

    import_all_models()
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    set_engine(engine)
    yield engine


def _logger_with(handler: logging.Handler) -> logging.Logger:
    lg = logging.getLogger(f"test.syslog.{id(handler)}")
    lg.setLevel(logging.DEBUG)
    lg.handlers = [handler]
    lg.propagate = False
    return lg


def _rows(engine) -> list:
    from app.db.session import SessionLocal
    from app.modules.audit.models import SysLog

    with SessionLocal() as db:
        return list(db.execute(select(SysLog).order_by(SysLog.id)).scalars().all())


class TestDBLogHandler:
    def test_writes_warning_and_above(self, store_db):
        handler = DBLogHandler()
        lg = _logger_with(handler)
        lg.info("不该进库的 INFO")
        lg.warning("W 进库")
        lg.error("E 进库")
        rows = _rows(store_db)
        assert [r.level for r in rows] == ["WARNING", "ERROR"]
        assert handler.disabled_reason is None

    def test_message_is_redacted_before_insert(self, store_db):
        """**落库的内容**必须已脱敏（不是只在界面上遮）。"""
        handler = DBLogHandler()
        lg = _logger_with(handler)
        lg.error("连接失败 password=hunter2 token=abcd1234 -> http://u:p@host/db")
        rows = _rows(store_db)
        assert len(rows) == 1
        assert "hunter2" not in rows[0].message
        assert "abcd1234" not in rows[0].message

    def test_exc_text_recorded_and_redacted(self, store_db):
        handler = DBLogHandler()
        lg = _logger_with(handler)
        try:
            raise RuntimeError("db password=hunter2 炸了")
        except RuntimeError:
            lg.exception("处理失败")
        rows = _rows(store_db)
        assert len(rows) == 1
        assert "RuntimeError" in rows[0].exc_text
        assert "hunter2" not in rows[0].exc_text

    def test_trace_id_and_request_fields(self, store_db):
        """中间件/错误 handler 通过 extra 传的字段要落进对应列。"""
        handler = DBLogHandler()
        lg = _logger_with(handler)
        lg.error(
            "请求炸了",
            extra={
                "trace_id": "a3f8c2d1e4b5a697",
                "path": "/tasks/12/confirm",
                "method": "POST",
                "status_code": 500,
                "duration_ms": 1523,
                "user_id": 7,
            },
        )
        row = _rows(store_db)[0]
        assert row.trace_id == "a3f8c2d1e4b5a697"
        assert row.path == "/tasks/12/confirm"
        assert row.method == "POST"
        assert row.status_code == 500
        assert row.duration_ms == 1523
        assert row.user_id == 7

    def test_non_request_log_has_null_trace(self, store_db):
        """worker / 定时任务没有 HTTP 中间件，trace_id 必须是 NULL 而不是 "-"。"""
        handler = DBLogHandler()
        lg = _logger_with(handler)
        lg.warning("定时任务失败")
        assert _rows(store_db)[0].trace_id is None

    def test_long_message_truncated(self, store_db):
        """超长消息截断而不是整条丢弃，也不能把表撑爆。"""
        handler = DBLogHandler()
        lg = _logger_with(handler)
        lg.error("x" * (log_db.MAX_MESSAGE_LEN + 500))
        msg = _rows(store_db)[0].message
        assert len(msg) < log_db.MAX_MESSAGE_LEN + 200
        assert "已截断" in msg


class TestBreaker:
    """表不存在时**一次**就要熔断：否则 pytest 每个用例都刷一大段 SQL。"""

    def test_missing_table_disables_immediately(self, _restore_session, capsys):
        from app.db.base import Base
        from app.db.base_import import import_all_models
        from app.db.session import set_engine

        import_all_models()
        engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        # 故意**不建** sys_log；只建一张无关表避免 create_all 报错
        from app.modules.user.models import SysUser  # noqa: F401

        Base.metadata.create_all(engine, tables=[SysUser.__table__])
        set_engine(engine)

        handler = DBLogHandler()
        lg = _logger_with(handler)
        for i in range(5):
            lg.error("no table %s", i)

        capsys.readouterr()  # 清掉前面的输出
        lg.error("再写一条")
        assert handler.disabled_reason is not None
        assert "alembic" in handler.disabled_reason
        # 熔断后不应再有任何 stderr 输出（不刷屏）
        captured = capsys.readouterr()
        assert "DBLogHandler" not in captured.err

    def test_business_not_blocked_by_handler_failure(self, monkeypatch):
        """handler 抛异常也必须被自己吞掉，业务的异常要继续往上抛。"""
        handler = DBLogHandler()

        def _boom(*a, **kw):
            raise RuntimeError("库挂了")

        monkeypatch.setattr(handler, "_record_to_row", _boom)
        # _record_to_row 抛异常时 emit 不能把异常传播出去
        try:
            handler.emit(logging.LogRecord("x", logging.ERROR, __file__, 1, "msg %s", ("a",), None))
        except Exception as exc:  # noqa: BLE001
            pytest.fail(f"emit 不应向外抛异常：{exc!r}")

    def test_disabled_handler_skips_to_row(self, monkeypatch):
        handler = DBLogHandler()
        handler._disable("测试禁用")
        called = {"n": 0}

        def _spy(record):
            called["n"] += 1
            return {}

        monkeypatch.setattr(handler, "_record_to_row", _spy)
        handler.emit(logging.LogRecord("x", logging.ERROR, __file__, 1, "msg", (), None))
        assert called["n"] == 0


class TestWorkerScope:
    """worker 默认不写表（docs/25 §4.3.7）：它不是请求驱动，且会与 api 争锁。"""

    def test_is_worker_process_detection(self, monkeypatch):
        from app.core import logging as applog

        monkeypatch.setattr(applog.sys, "argv", ["python", "-m", "app.worker"])
        assert applog._is_worker_process() is True
        monkeypatch.setattr(applog.sys, "argv", ["python", "-m", "uvicorn", "app.main:app"])
        assert applog._is_worker_process() is False

    def test_worker_does_not_attach_db_handler_by_default(self, monkeypatch):
        from app.core import logging as applog
        from app.core.config import settings

        monkeypatch.setattr(applog.sys, "argv", ["python", "-m", "app.worker"])
        monkeypatch.setattr(settings, "LOG_TO_DB", True)
        monkeypatch.setattr(settings, "LOG_TO_DB_WORKER", False)
        assert applog._db_handler() is None

    def test_worker_attaches_when_explicitly_enabled(self, monkeypatch):
        from app.core import logging as applog
        from app.core.config import settings

        monkeypatch.setattr(applog.sys, "argv", ["python", "-m", "app.worker"])
        monkeypatch.setattr(settings, "LOG_TO_DB", True)
        monkeypatch.setattr(settings, "LOG_TO_DB_WORKER", True)
        handler = applog._db_handler()
        assert handler is not None
        assert handler.source == "worker"
