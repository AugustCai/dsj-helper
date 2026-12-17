"""backend-3 测试公共夹具（模块名不带 test_ 前缀之外的作品：`test_b3_sample.py` 里只有夹具/工具函数，
没有 test 函数，因此 pytest 收集到它也不会产生用例）。

被 `test_b3_task_flow.py` / `test_b3_share.py` / `test_b3_ai.py` / `test_b3_dashboard.py` 复用。

**SQLite 主键坑**：公共 `app/db/base.PkMixin` 是裸 `BigInteger`，SQLite 下 `BIGINT PRIMARY KEY`
不会自增（`NOT NULL constraint failed: task.id`）。backend-1 已在 `app/modules/user/pk.py` 给出
`BigInteger().with_variant(Integer, "sqlite")` 的兼容写法——backend-3 各 models 直接用它。

为什么不用 conftest.py 的 `client`：`app.dependency_overrides` 是进程级全局，多个用例同时挂
`get_db` override 会互相串会话。这里每个用例自建 SQLite 引擎 + 自己的 override，用完即清。
"""
from __future__ import annotations

import os
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("REDIS_URL", "")  # 缓存走进程内，测试不依赖 Redis
os.environ.setdefault("AI_ENABLED", "false")


# ====================================================================== 引擎
def make_sqlite_engine():
    from app.db.base import Base
    from app.db.base_import import import_all_models

    import_all_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)
    Base.metadata.create_all(engine)
    return engine


class B3Ctx:
    """一个用例的上下文：engine + Session + TestClient + 预置用户。"""

    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.Session = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
        self.db: Session = self.Session()
        self.users: dict[str, dict[str, Any]] = {}
        self.categories: dict[str, int] = {}
        self.app: Any = None

    # ------------------------------------------------------------ HTTP
    def client(self) -> TestClient:
        return TestClient(self.app)

    def headers(self, who: str) -> dict[str, str]:
        u = self.users.get(who)
        assert u is not None, f"未知用户 {who}"
        return {"Authorization": f"Bearer {u['token']}"}

    # ------------------------------------------------------------ DB
    def fresh(self) -> Session:
        """独立会话（避免断言依赖 API 会话的身份映射缓存）。"""
        return self.Session()

    def close(self) -> None:
        self.db.close()


def api_ok(resp, status: int = 200):
    assert resp.status_code == status, f"期望 {status}，实际 {resp.status_code}: {resp.text}"
    return resp.json()


# ====================================================================== 用户 / 角色
def _make_user(db: Session, *, username: str, display_name: str, is_admin: bool = False) -> int:
    from app.core.security import hash_password
    from app.modules.user.models import SysUser

    row = SysUser(
        username=username,
        display_name=display_name,
        password_hash=hash_password("Passw0rd!"),
        is_admin=is_admin,
        status=1,
    )
    db.add(row)
    db.flush()
    return row.id


def _make_role_with_perms(db: Session, *, code: str, data_scope: str, perm_codes: list[str]) -> int:
    """建角色并挂真实权限点（与生产 `require_perm()` 取权限的路径完全一致）。"""
    from app.modules.user.models import SysPermission, SysRole, SysRolePermission

    role = SysRole(code=code, name=code, data_scope=data_scope, is_builtin=False, sort=9)
    db.add(role)
    db.flush()
    for pc in perm_codes:
        perm = db.execute(select(SysPermission).where(SysPermission.code == pc)).scalars().first()
        if perm is None:
            perm = SysPermission(code=pc, name=pc, module=pc.split(":")[0])
            db.add(perm)
            db.flush()
        db.add(SysRolePermission(role_id=role.id, permission_id=perm.id))
    db.flush()
    return role.id


def _assign_role(db: Session, user_id: int, role_id: int) -> None:
    from app.modules.user.models import SysUserRole

    db.add(SysUserRole(user_id=user_id, role_id=role_id))
    db.flush()


def _token_for(user_id: int) -> str:
    from app.core.security import create_access_token

    return create_access_token(str(user_id))


# ====================================================================== 任务分类（docs/22）
def seed_task_categories(db: Session) -> dict[str, int]:
    """写入 12 条内置任务分类（幂等），返回 `{code: id}`。

    docs/22 起 `task.category_id` 是 **NOT NULL 且建单必填**，所以任何建单用例都必须先有分类。
    B3 系列夹具不走 `app.db.seed.seed_all()`（那会连带跑菜单/角色种子，污染 SQLite 小库），
    这里只调 `seed_task_categories()` 把 12 条内置分类灌进去。

    返回 `{code: id}`，用例里用 `ctx.categories["ops_other"]` 取兜底分类 id。
    """
    from app.db.seed_templates import seed_task_categories as _seed
    from app.modules.task.models import TaskCategory

    _seed(db)
    db.flush()
    rows = db.execute(select(TaskCategory)).scalars().all()
    return {r.code: int(r.id) for r in rows}


def category_id_of(ctx: Any, code: str = "ops_other") -> int:
    """取某个内置分类的 id（夹具已种好），供建单请求体直接用。"""
    assert code in ctx.categories, f"未找到任务分类 {code}，可用：{sorted(ctx.categories)}"
    return int(ctx.categories[code])


# backend-3 测试所需的最小权限集合（task / board / report / ai / file）
# 权限重构后新增了**页面码**（进入页面的门槛）与细化的**操作码**；
# 这里把 B3 测试用到的页面/操作码一并授予，保持原有行为不变。
B3_PERMS = [
    # 页面码（进入页面/详情）
    "menu:task.list",
    "menu:task.detail",
    "menu:board.mine",
    "menu:board.project",
    "menu:board.global",
    "menu:report",
    # 任务操作
    "task:create",
    "task:edit",
    "task:share",
    "task:urge",
    "task:close",
    "task:receive",
    "task:assign",
    "task:start",
    "task:progress",
    "task:submit",
    "task:confirm",
    "task:reject",
    "task:reopen",
    "task:cancel",
    "task:comment",
    "task:follow",
    "task:problem_edit",
    "task:subtask_manage",
    "task:subtask_status",
    "task:meta_edit",
    "task:ai_split",
    "task:ai_review",
    # 看板 / 报告
    "board:create",
    "board:layout",
    "board:delete",
    "board:global_edit",
    "report:view:team",
    "report:view:all",
    # 其他
    "system:config",
    "resource:read",
    "resource:write",
    "resource:edit",
]


@pytest.fixture()
def b3():
    """通用夹具：SQLite 内存库 + TestClient + 3 个用户（admin / alice / bob）。"""
    from app.db.session import get_db
    from app.main import app

    engine = make_sqlite_engine()
    ctx = B3Ctx(engine)
    db = ctx.db

    admin_id = _make_user(db, username="b3_admin", display_name="管理员", is_admin=True)
    alice_id = _make_user(db, username="b3_alice", display_name="爱丽丝")
    bob_id = _make_user(db, username="b3_bob", display_name="鲍勃")

    operator_role = _make_role_with_perms(db, code="b3_operator", data_scope="SELF", perm_codes=B3_PERMS)
    _assign_role(db, alice_id, operator_role)
    _assign_role(db, bob_id, operator_role)
    admin_role = _make_role_with_perms(db, code="b3_admin_role", data_scope="ALL", perm_codes=B3_PERMS)
    _assign_role(db, admin_id, admin_role)
    # 任务分类（docs/22）：建单必填 category_id，夹具统一先种 12 条内置分类
    ctx.categories = seed_task_categories(db)
    db.commit()

    ctx.users = {
        "admin": {"id": admin_id, "token": _token_for(admin_id)},
        "alice": {"id": alice_id, "token": _token_for(alice_id)},
        "bob": {"id": bob_id, "token": _token_for(bob_id)},
    }

    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    ctx.app = app
    try:
        yield ctx
    finally:
        app.dependency_overrides.pop(get_db, None)
        ctx.close()
        engine.dispose()


__all__ = ["B3Ctx", "B3_PERMS", "api_ok", "make_sqlite_engine", "b3", "category_id_of", "seed_task_categories"]
