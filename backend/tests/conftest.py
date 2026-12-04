"""pytest 公共 fixture。

默认使用 SQLite 内存库（快、隔离）；需要真实 MySQL 的测试请自行标记 @pytest.mark.mysql 并用
`mysql_session` fixture（库名见 DEVDOC.md，按 unit 分配，避免互相覆盖）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("STORAGE_LOCAL_DIR", str(ROOT / ".pytest-files"))
os.environ.setdefault("REDIS_URL", "")


@pytest.fixture()
def sqlite_engine():
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from app.db.base_import import import_all_models
    from app.db.base import Base

    import_all_models()
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)


@pytest.fixture()
def db(sqlite_engine):
    from sqlalchemy.orm import sessionmaker

    Session = sessionmaker(bind=sqlite_engine, expire_on_commit=False, autoflush=False)
    session = Session()
    try:
        yield session
        session.commit()
    finally:
        session.close()


@pytest.fixture()
def mysql_engine():
    """真实 MySQL 8.4（Docker）。默认库名 via TEST_DB_NAME，未设置则用 dsj_t_it。"""
    from sqlalchemy import create_engine

    from app.db.base_import import import_all_models
    from app.db.base import Base

    db_name = os.environ.get("TEST_DB_NAME", "dsj_t_it")
    url = os.environ.get("TEST_DB_URL", f"mysql+pymysql://root:dsj_root_pwd@{os.environ.get('DB_HOST', '127.0.0.1')}:{os.environ.get('DB_PORT', '3306')}/{db_name}?charset=utf8mb4")
    import_all_models()
    engine = create_engine(url, pool_pre_ping=True, future=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def mysql_db(mysql_engine):
    from sqlalchemy.orm import sessionmaker

    Session = sessionmaker(bind=mysql_engine, expire_on_commit=False, autoflush=False)
    session = Session()
    try:
        yield session
        session.commit()
    finally:
        session.close()


@pytest.fixture()
def client(db):
    """FastAPI TestClient：使用 SQLite 会话。"""
    from fastapi.testclient import TestClient

    from app.db.session import get_db
    from app.main import app

    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
