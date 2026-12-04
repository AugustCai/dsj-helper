"""数据库引擎与会话。

提供：
- `create_engine_from_settings(url)`：外部实现（tests 用 SQLite 时也走这里）
- `SessionLocal`：默认会话工厂
- `set_test_engine(engine)`：测试/工作进程切换引擎（可选）
- `get_db()`：FastAPI 依赖
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings


def build_engine(url: str | None = None, *, echo: bool = False) -> Engine:
    url = url or settings.database_url
    kwargs: dict = {"pool_pre_ping": True, "echo": echo, "future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs.update(pool_recycle=1800, pool_size=settings.DB_POOL_SIZE, max_overflow=settings.DB_MAX_OVERFLOW)
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _sqlite_pragma(dbapi_conn, _):  # pragma: no cover - sqlite only
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    return engine


engine: Engine = build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


def set_engine(new_engine: Engine) -> None:
    """替换全局引擎（测试/独立 worker 进程使用）。"""
    global engine, SessionLocal
    engine = new_engine
    SessionLocal = sessionmaker(bind=new_engine, autoflush=False, expire_on_commit=False, class_=Session)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
