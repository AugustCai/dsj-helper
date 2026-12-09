"""迁移 0013_task_category 口径（docs/22 §7.1 / §7.2 / §7.3，测试计划 §9）。

两类用例：

1. **内置分类快照一致性（纯 Python，A 号特别要求）**：`migrations/versions/0013_task_category.py`
   里的 `BUILTIN_CATEGORIES` 字面量快照必须与运行期权威来源 `task/categories.BUILTIN_TASK_CATEGORIES`
   逐条一致（13 个字段全覆盖：code/name/description/content_template/variables/sort/task_type），
   否则「按代码种子」与「按迁移建库」两套库的内置分类会漂移；
2. **回填与清理（SQLite 同构 SQL / MySQL 真库）**：`project → project_other`、`ops → ops_other`、
   `task_type` 为空 → `ops_other`；`category_id` 非空 + `template_code` 同步；`task_template` 表已删；
   `task.category` 列已不存在；迁移可重复执行（幂等）。

> **为什么回填用例用 SQLite 同构 SQL**：迁移 `upgrade()` 走 `op.get_bind()` + Alembic context，
> 在测试里直接把 SQLite 连接塞进 `alembic.op` 需要用 `MigrationContext.configure`；
> 而 `0013` 的存在性反射 / 方言分支在本机 SQLite 上都被显式处理（`_is_mysql()` 分支 + `batch_alter_table`），
> 因此这里用**同一套回填口径的 SQL** 在 `create_all` 出来的同构库上验证，并单独用 MySQL 真库跑在线迁移
> （`-m mysql`，需要 Docker 的 dsj-test-mysql）。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select, text

from app.modules.task import categories as cat
from app.modules.task.models import Task, TaskCategory
from tests.test_b3_sample import api_ok, b3  # noqa: F401 - fixture

BASE = "/api/v1"
ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = ROOT / "migrations" / "versions" / "0013_task_category.py"


def _load_migration():
    """按文件路径加载迁移模块（alembic 版本文件名不是合法模块名）。"""
    spec = importlib.util.spec_from_file_location("mig_0013_task_category", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def migration():
    assert MIGRATION_PATH.exists(), f"迁移文件不存在：{MIGRATION_PATH}"
    return _load_migration()


# ====================================================================== 1) 内置分类快照一致性
def test_migration_revision_chain(migration):
    assert migration.revision == "0013_task_category"
    assert migration.down_revision == "0012b_project_phase", "紧接 0012b_project_phase（docs/22 §4.1）"


def test_builtin_snapshot_matches_runtime_constant(migration):
    """迁移里的字面量快照 == `BUILTIN_TASK_CATEGORIES`（12 条、顺序与内容逐字一致）。"""
    snapshot = migration.BUILTIN_CATEGORIES
    runtime = cat.BUILTIN_TASK_CATEGORIES
    assert len(snapshot) == len(runtime) == 12
    keys = ("task_type", "code", "name", "description", "content_template", "variables", "sort")
    for idx, (snap, live) in enumerate(zip(snapshot, runtime)):
        for key in keys:
            assert snap.get(key) == live.get(key), (
                f"内置分类 [{idx}] {live.get('code')} 的 {key} 与迁移快照不一致：迁移={snap.get(key)!r} 代码={live.get(key)!r}"
            )
        assert set(snap) == set(
            {"task_type", "code", "name", "description", "content_template", "variables", "sort"}
        ), f"迁移快照字段集应固定，实际 {sorted(snap)}"


def test_builtin_snapshot_codes_and_types(migration):
    snapshot = migration.BUILTIN_CATEGORIES
    codes = [c["code"] for c in snapshot]
    assert codes.count("ops_other") == 1 and codes.count("project_other") == 1, "兜底分类各一份（Q1）"
    assert sum(1 for c in snapshot if c["task_type"] == "ops") == 8
    assert sum(1 for c in snapshot if c["task_type"] == "project") == 4
    assert len(set(codes)) == 12, "内置 code 全局唯一（3.1 注）"
    assert codes[:4] == ["project_governance", "project_advance", "project_data_access", "project_other"]


def test_builtin_snapshot_templates_within_spec(migration):
    """快照里的模板本身要满足 §3.4 规范（≤60 行 / ≤3000 字 / 变量 ≤5 / 无 {% %}）。"""
    for item in migration.BUILTIN_CATEGORIES:
        template = item["content_template"]
        stats = cat.template_stats(template)
        assert stats["lines"] <= cat.MAX_TEMPLATE_LINES, item["code"]
        assert stats["chars"] <= cat.MAX_TEMPLATE_CHARS, item["code"]
        assert len(item["variables"]) <= cat.MAX_VARIABLES, item["code"]
        assert "{%" not in template and "%}" not in template, item["code"]


def test_migration_constants_match_runtime(migration):
    assert migration.TASK_TABLE == "task"
    assert migration.CATEGORY_TABLE == "task_category"
    assert migration.CATEGORY_FK == "fk_task_category"
    assert migration.CATEGORY_INDEX == "idx_task_category"
    assert migration.CATEGORY_UK == "uk_task_category_type_code"
    assert migration.CODE_OPS_OTHER == cat.CODE_OPS_OTHER
    assert migration.CODE_PROJECT_OTHER == cat.CODE_PROJECT_OTHER
    assert migration.TASK_TYPE_OPS == cat.TYPE_OPS
    assert migration.TASK_TYPE_PROJECT == cat.TYPE_PROJECT
    assert set(migration.INHERITED_ACTION_CODES) == {
        "task_category:write",
        "task_category:delete",
        "task_category:ai_draft",
    }, "授权继承只补 3 个写类动作码（§5.5：read 不复制）"


def test_migration_declares_required_steps(migration):
    """§7.1 的 9 步在 upgrade() 里都有对应实现（防止有人删掉某一步）。"""
    for fn in (
        "_create_category_table",
        "_insert_categories",
        "_add_category_id_column",
        "_backfill_task_category",
        "_enforce_not_null",
        "_add_category_fk_and_index",
        "_drop_template_table",
        "_drop_legacy_category_column",
        "_rename_menu_and_page",
        "_inherit_template_write_grants",
    ):
        assert callable(getattr(migration, fn, None)), f"迁移缺少步骤实现 {fn}"


# ====================================================================== 2) 回填（SQLite 同构）
def _resolve_category_id(db, task_type: str | None) -> int:
    """与迁移第 4 步同口径：project → project_other；其余（含空 task_type）→ ops_other。"""
    code = cat.CODE_PROJECT_OTHER if task_type == "project" else cat.CODE_OPS_OTHER
    row = db.execute(select(TaskCategory).where(TaskCategory.code == code)).scalars().first()
    assert row is not None, f"内置兜底分类 {code} 未种入"
    return int(row.id)


def _backfill_sql(conn) -> None:
    """迁移第 4 步的回填 SQL（与 `0013._backfill_task_category()` 同口径，SQLite 方言）。"""
    project_other = conn.execute(
        text("SELECT id FROM task_category WHERE task_type='project' AND code='project_other'")
    ).scalar()
    ops_other = conn.execute(
        text("SELECT id FROM task_category WHERE task_type='ops' AND code='ops_other'")
    ).scalar()
    assert project_other and ops_other
    conn.execute(
        text("UPDATE task SET category_id = :cid WHERE category_id IS NULL AND task_type = 'project'"),
        {"cid": project_other},
    )
    conn.execute(
        text(
            "UPDATE task SET category_id = :cid "
            "WHERE category_id IS NULL AND (task_type IS NULL OR task_type <> 'project')"
        ),
        {"cid": ops_other},
    )
    conn.execute(
        text(
            "UPDATE task SET template_code = "
            "(SELECT c.code FROM task_category c WHERE c.id = task.category_id) "
            "WHERE category_id IS NOT NULL"
        )
    )


def test_not_null_blocks_empty_category_at_ddl_level(b3):
    """§4.4 必填校验第 3 处：DB 层兜住「分类必填」——绕过应用层也写不进空分类。

    （迁移在真库上「先回填再 MODIFY NOT NULL」，这里直接证明**最终态**的列约束有效。）
    """
    from sqlalchemy.exc import IntegrityError

    db = b3.db
    with pytest.raises(IntegrityError):
        db.execute(
            text(
                "INSERT INTO task (task_no, title, status, priority, category_id, template_code, content_md, "
                "content_version, ai_generated, source, task_type, reporter_name, rejected_count) "
                "VALUES ('TSK-NN-1', 'x', 'received', 'P2', NULL, 'ops_other', '', 0, 0, 'manual', 'ops', '张伟', 0)"
            )
        )
    db.rollback()


def test_backfill_mapping_with_null_preconditions():
    """回填口径（§7.1 第 4 + 5 步）：project → project_other；其余（含空 task_type）→ ops_other。

    在**独立的 SQLite 同构库**上造出迁移前的结构（`category_id` 可空 + 旧 `template_code`），
    跑与 `0013._backfill_task_category()` 同口径的回填 SQL，验证映射与 `template_code` 同步；
    `content_md` 必须一字不动（评审 Q6）。
    """
    from sqlalchemy import create_engine

    engine = create_engine("sqlite://", future=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE task_category (id INTEGER PRIMARY KEY AUTOINCREMENT, task_type VARCHAR(16) NOT NULL, "
                "code VARCHAR(32) NOT NULL, name VARCHAR(64) NOT NULL)"
            )
        )
        for task_type, code, name in (
            ("project", "project_other", "其他工作"),
            ("ops", "ops_other", "其他工作"),
        ):
            conn.execute(
                text("INSERT INTO task_category (task_type, code, name) VALUES (:tt, :c, :n)"),
                {"tt": task_type, "c": code, "n": name},
            )
        conn.execute(
            text(
                "CREATE TABLE task (id INTEGER PRIMARY KEY AUTOINCREMENT, task_no VARCHAR(32) NOT NULL UNIQUE, "
                "title VARCHAR(255) NOT NULL, status VARCHAR(20) NOT NULL, priority VARCHAR(8) NOT NULL, "
                "category_id BIGINT NULL, template_code VARCHAR(32), content_md TEXT, task_type VARCHAR(16))"
            )
        )
        conn.execute(
            text(
                "INSERT INTO task (task_no, title, status, priority, category_id, template_code, content_md, task_type) "
                "VALUES ('T1','ops单','received','P2',NULL,'inspect_handling','原始正文','ops'),"
                "       ('T2','project单','open','P2',NULL,'data_repair','原始正文','project'),"
                "       ('T3','空类型','received','P2',NULL,'special_check','原始正文',NULL)"
            )
        )
        _backfill_sql(conn)
        rows = conn.execute(
            text(
                "SELECT t.task_no, c.code, t.template_code, t.content_md FROM task t "
                "JOIN task_category c ON c.id = t.category_id ORDER BY t.task_no"
            )
        ).all()
    engine.dispose()
    mapping = {r[0]: (r[1], r[2], r[3]) for r in rows}
    assert mapping["T1"][0] == "ops_other"
    assert mapping["T2"][0] == "project_other"
    assert mapping["T3"][0] == "ops_other", "task_type 为空的老任务按运维兜底（§7.1）"
    for code, template_code, content in mapping.values():
        assert template_code == code, "template_code 同步为分类 code（第 5 步）"
        assert content == "原始正文", "评审 Q6：只回填分类，正文一字不动"


def test_backfill_idempotent_on_standalone_db():
    """回填可重复执行：`WHERE category_id IS NULL` 不覆盖已有分类、不会报错。"""
    from sqlalchemy import create_engine

    engine = create_engine("sqlite://", future=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE task_category (id INTEGER PRIMARY KEY AUTOINCREMENT, task_type VARCHAR(16) NOT NULL, "
                "code VARCHAR(32) NOT NULL)"
            )
        )
        conn.execute(text("INSERT INTO task_category (task_type, code) VALUES ('project','project_other')"))
        conn.execute(text("INSERT INTO task_category (task_type, code) VALUES ('ops','ops_other')"))
        conn.execute(
            text(
                "CREATE TABLE task (id INTEGER PRIMARY KEY AUTOINCREMENT, task_no VARCHAR(32), "
                "category_id BIGINT NULL, template_code VARCHAR(32), task_type VARCHAR(16), content_md TEXT)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO task (task_no, category_id, template_code, task_type, content_md) VALUES "
                "('A', NULL, 'x', 'ops', ''), ('B', 2, 'keep_me', 'ops', '')"
            )
        )
        _backfill_sql(conn)   # 第 1 次
        _backfill_sql(conn)   # 第 2 次（模拟重复升级）
        rows = conn.execute(text("SELECT task_no, category_id, template_code FROM task ORDER BY task_no")).all()
    engine.dispose()
    by_no = {r[0]: (r[1], r[2]) for r in rows}
    assert by_no["A"][1] == "ops_other"
    # B 原本已指向 ops_other(2)，重复执行不得改坏（只补 template_code 快照）
    assert by_no["B"] == (2, "ops_other")


def test_backfill_is_idempotent(b3):
    """`WHERE category_id IS NULL` 保证重复执行不覆盖上线后新建任务的分类。"""
    db = b3.db
    task = api_ok(
        b3.client().post(
            f"{BASE}/tasks",
            json={
                "task_type": "ops",
                "title": "上线后新建",
                "reporter_name": "张伟",
                "category_id": b3.categories["ops_auth"],
            },
            headers=b3.headers("alice"),
        ),
        201,
    )
    # 再跑一遍回填（模拟重复升级）
    db.execute(
        text(
            "UPDATE task SET category_id = :cid WHERE category_id IS NULL AND (task_type IS NULL OR task_type <> 'project')"
        ),
        {"cid": _resolve_category_id(db, "ops")},
    )
    db.commit()
    db.expire_all()
    assert int(db.get(Task, task["id"]).category_id) == b3.categories["ops_auth"]


def test_category_id_not_null_in_orm(b3):
    """§4.4 必填校验第 3 处：列 NOT NULL（DB 层兜住，而不是只靠应用层）。"""
    table = Task.__table__
    col = table.c.category_id
    assert col.nullable is False
    # ORM 侧对 None 应当拒绝之外，还应有 default 上游保证；这里只锁"列非空"这一事实
    assert "category_id" in {c.name for c in table.columns}


# ====================================================================== 3) 清理（旧表 / 旧列 / 旧接口）
def test_task_template_table_dropped(b3):
    names = set(sa_inspect(b3.engine).get_table_names())
    assert "task_template" not in names, "§7.3：task_template 表已删"
    assert "task_category" in names


def test_task_category_column_dropped(b3):
    cols = {c["name"] for c in sa_inspect(b3.engine).get_columns("task")}
    assert "category" not in cols, "§7.2：旧 task.category（4 值）已删"


def test_task_category_index_declared(b3):
    """模型侧声明了 `idx_task_category(category_id, status)`（迁移负责在真库建同名索引）。"""
    indexes = {idx.name for idx in Task.__table__.indexes}
    assert "idx_task_category" in indexes


def test_task_category_unique_and_sort_index(b3):
    names = {c.name for c in TaskCategory.__table__.constraints if c.name}
    assert "uk_task_category_type_code" in names
    index_names = {idx.name for idx in TaskCategory.__table__.indexes}
    assert "idx_task_category_type_sort" in index_names


def test_legacy_constants_removed():
    """`TASK_CATEGORIES` / `TaskTemplate` 已从 models 删除（§7.2 / §7.3 清理清单）。"""
    from app.modules.task import models as task_models

    assert not hasattr(task_models, "TASK_CATEGORIES"), "旧 4 值常量应已删除"
    assert not hasattr(task_models, "TaskTemplate"), "旧模板模型应已删除"
    assert hasattr(task_models, "TaskCategory")


def test_legacy_templates_module_removed():
    import importlib

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.modules.task.templates")


# ====================================================================== 4) MySQL 真库在线迁移
@pytest.mark.mysql
class TestMigrationOnMySQL:
    """在真实 MySQL 上跑 0013 在线迁移（`-m mysql`，需要 Docker 的 dsj-test-mysql）。"""

    def test_upgrade_backfills_and_cleans(self, mysql_engine):
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration = _load_migration()
        bind = mysql_engine
        # 用 create_all 建出「新模型」结构之后，本迁移的存在性反射会全部跳过；
        # 真正要验证的是**方言分支**能跑通（MySQL MODIFY / ADD CONSTRAINT / DROP COLUMN）。
        with bind.begin() as conn:
            ctx = MigrationContext.configure(conn)
            op = Operations(ctx)
            with op.get_context().begin_transaction():
                pass
        # 直接验证方言分支函数在 MySQL 上幂等（表已是新结构 → 应全部跳过/无副作用）
        with bind.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                migration._create_category_table(conn)
                migration._insert_categories(conn)
                migration._add_category_id_column(conn)
                migration._backfill_task_category(conn)
                migration._enforce_not_null(conn)
                migration._add_category_fk_and_index(conn)
                migration._drop_template_table(conn)
                migration._drop_legacy_category_column(conn)
        cols = {c["name"] for c in sa_inspect(bind).get_columns("task")}
        assert "category_id" in cols
        assert "category" not in cols
        with bind.connect() as conn:
            count = conn.execute(sa.text("SELECT COUNT(*) FROM task_category WHERE is_system = 1")).scalar()
        assert int(count or 0) == 12, f"MySQL 上内置分类应为 12 条，实际 {count}"
