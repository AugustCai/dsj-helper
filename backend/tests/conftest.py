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
    from sqlalchemy import create_engine, text

    from app.db.base_import import import_all_models
    from app.db.base import Base

    db_name = os.environ.get("TEST_DB_NAME", "dsj_t_it")
    url = os.environ.get("TEST_DB_URL", f"mysql+pymysql://root:dsj_root_pwd@{os.environ.get('DB_HOST', '127.0.0.1')}:{os.environ.get('DB_PORT', '3306')}/{db_name}?charset=utf8mb4")
    import_all_models()
    engine = create_engine(url, pool_pre_ping=True, future=True)
    _drop_all_mysql(engine)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _drop_all_mysql(engine) -> None:
    """`Base.metadata.drop_all()` 的 MySQL 版：先关外键检查，避免「谁依赖谁」排序问题。

    **为什么必须关**：项目约定「不使用物理外键」，但迁移 `0013_task_category` 显式建了
    `fk_task_category(task.category_id → task_category.id)`（docs/22 §3.3，FK 是唯一例外，
    用来在 DB 层兜住"写进一个不存在的分类"）。而模型侧**不声明** ForeignKey，
    所以 SQLAlchemy 的 `drop_all` 不知道这张表被引用，按自己的顺序 DROP 时抛：
    `(3730) Cannot drop table 'task_category' referenced by a foreign key constraint`
    → **任何**走 `mysql_engine` 的用例在 setup 阶段就挂。

    用 `SET FOREIGN_KEY_CHECKS=0` 包住 `drop_all` 是标准做法（会话级，只影响本连接）。
    以后再有类似的"迁移建了模型没声明的 FK"也不会重演。
    """
    from sqlalchemy import text

    from app.db.base import Base

    with engine.begin() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        try:
            Base.metadata.drop_all(conn)
        finally:
            conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))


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


# ------------------------------------------------------------------ 报告中心夹具（docs/27）
# pytest 只会自动发现 conftest 与 test_*.py 里的 fixture；`tests/report_fixtures.py` 不是 test_ 前缀，
# 必须在这里显式**导入名字**注册，否则用例里写 `def test_x(rp)` 会报 "fixture 'rp' not found"。
# `rp` 依赖 `b3`，而 `b3` 定义在 `test_b3_sample.py` 里 → 这里把 `b3` 也一并导入（同一对象的 module 级导入即可）。
from tests.test_b3_sample import b3  # noqa: E402,F401  - 注册 b3（其他用例文件共用的基础夹具）
from tests.report_fixtures import rp, stub_ai  # noqa: E402,F401  - 注册报告夹具
