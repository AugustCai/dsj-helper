"""动态台账 · 定义层（docs/31 P1）：迁移 / CRUD / 校验 / 数据源引用拦截。

这一组用例**不执行任何用户 SQL**（查询引擎在 P2）：
- 迁移 `0021` 可升可降、幂等，且页面/菜单/动作/权限码快照与 `permission_def` 一致；
- 定义 CRUD（列映射整体替换、改挂宿主、审计落库）；
- 静态校验：宿主台账 / 数据源 / 只读 SQL（含 CTE 放行）/ 列映射（**看不见的筛选条件**、
  `like` 配在非文本列、`default_sort` 指向不存在或不可排序列）；
- 唯一约束：编码全局唯一、**同一宿主 Tab 名唯一（不同宿主可同名）**；
- 生效行数口径：列表取 `min(max_rows, 5000)`，导出取 `min(max_rows, 10000)`；
- 删除数据源被引用 → 409 `DATASOURCE_IN_USE_BY_LEDGER`。
"""
from __future__ import annotations

import importlib.util
import pathlib

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.pool import StaticPool

from app.core.errors import AppError

ROOT = pathlib.Path(__file__).resolve().parents[1]
MIGRATION_PATH = ROOT / "migrations" / "versions" / "0021_ledger_dynamic.py"


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_0021_ledger_dynamic", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def migration():
    assert MIGRATION_PATH.exists(), f"迁移文件不存在：{MIGRATION_PATH}"
    return _load_migration()


@pytest.fixture()
def ds(db):
    """一个启用的 MySQL 数据源 + 一个停用的（校验"停用不可绑定"）。"""
    from app.modules.datasource.models import Datasource

    ok = Datasource(name="ds_ok", type="mysql", host="127.0.0.1", port=3306, enabled=True)
    off = Datasource(name="ds_off", type="mysql", host="127.0.0.1", port=3307, enabled=False)
    db.add_all([ok, off])
    db.flush()
    return {"ok": ok.id, "off": off.id}


@pytest.fixture()
def tmp_host():
    """临时登记第二张台账 spec（**只进 `REGISTRY`、不进 `SPECS`**）。

    为什么需要：当前只装了 `ledger_delivery` 一张台账，而"同一宿主内 Tab 名唯一、
    不同宿主可同名"必须有两个宿主才能验证。只放 REGISTRY 就不产生菜单/页面/接口，
    用完即删，不影响其他用例。
    """
    from app.modules.ledger.spec import REGISTRY, FieldDef, LedgerSpec

    code = "ledger_tmp_host"
    spec = LedgerSpec(
        code=code,
        title="临时台账",
        model=object,
        page_key="res.list",
        route_path="/ledger/tmp-host",
        fields=(FieldDef("name", "名称", "str"),),
    )
    assert code not in REGISTRY, "临时台账 code 与其他 spec 撞车了"
    REGISTRY[code] = spec
    try:
        yield code
    finally:
        REGISTRY.pop(code, None)


def _payload(**kw):
    from app.modules.ledger_dynamic.schemas import DynamicDefCreateIn

    base = dict(
        code="dl_order_daily",
        name="订单日报",
        host_ledger_code="ledger_delivery",
        ds_id=1,
        sql_text="SELECT 1 AS stat_date, '华为' AS shop_name",
        columns=[
            {"alias": "stat_date", "label": "统计日期", "kind": "date", "sortable": True, "filter_mode": "exact"},
            {"alias": "shop_name", "label": "店铺", "kind": "str", "filter_mode": "like"},
        ],
    )
    base.update(kw)
    return DynamicDefCreateIn(**base)


# ====================================================================== 1) 迁移
class TestMigration0021:
    def test_revision_chain(self, migration):
        assert migration.revision == "0021_ledger_dynamic"
        assert migration.down_revision == "0020_sys_backup", "必须紧接 0020（当前 head）"

    def test_no_seed_rows(self, migration):
        """不预置任何台账定义（§5.5：避免"配错了还以为是系统自带"）。"""
        assert not hasattr(migration, "SEED_DEFS")
        source = MIGRATION_PATH.read_text(encoding="utf-8")
        assert "INSERT INTO ledger_dynamic_def" not in source

    def test_catalog_snapshot_matches_permission_def(self, migration):
        """迁移里的页面/动作/权限码快照必须与运行期权威来源一致（防两处漂移）。"""
        from app.modules.user import permission_def as pd

        page = pd.PAGE_BY_KEY[migration.PAGE_KEY]
        assert migration.PAGE_PATH == page.route_path
        assert migration.PAGE_ROUTE == page.route_name
        menu = pd.MENU_BY_KEY[migration.MENU_KEY]
        assert menu.group_key == migration.PARENT_MENU_KEY
        assert menu.sort == migration.MENU_SORT, "菜单 sort 必须与代码一致（99，夹在 sys.log 与周报模板之间）"
        for action_key, code, name, _sort in migration.NEW_ACTIONS:
            act = pd.ACTION_BY_KEY[action_key]
            assert act.code == code and act.name == name, action_key
            assert act.pages == (migration.PAGE_KEY,), f"{action_key} 的宿主页面必须是 {migration.PAGE_KEY}"
        for code, name, perm_type, _sort, _desc in migration.NEW_PERMISSION_CODES:
            assert code in pd.PERMISSION_CODE_SET, f"{code} 不在权限码清单里"
            assert pd.PERMISSION_DEF_BY_CODE[code].perm_type == perm_type
            assert pd.PERMISSION_DEF_BY_CODE[code].name == name

    def test_upgrade_creates_tables_and_catalog_rows(self, migration):
        """在 SQLite 上真实跑 upgrade：两张表 + 菜单/页面/4 动作/4 权限码，且幂等。"""
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import inspect as sa_inspect

        from app.db.base import Base
        from app.db.base_import import import_all_models

        import_all_models()
        # 只建 sys_* 表（模拟"升级前的老库"）：**不**建 ledger_dynamic_*，否则测不出迁移建表
        sys_tables = [t for name, t in Base.metadata.tables.items() if name.startswith("sys_")]
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine, tables=sys_tables)

        with engine.begin() as conn:
            # 模拟"升级前的老库"：`menu.system` 分组已存在（迁移对不存在的父分组不硬造悬空菜单）
            conn.execute(
                text(
                    "INSERT INTO sys_menu (menu_key, parent_menu_key, title, icon, sort, is_group, page_key, "
                    "perm_code, status, source, is_builtin, is_dirty) VALUES "
                    "('menu.system', NULL, '系统管理', 'Setting', 90, 1, NULL, 'menu:menu.system', 1, 'code', 1, 0)"
                )
            )
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                migration.upgrade()
                migration.upgrade()  # 幂等：第二次不报错、不重复插

            names = set(sa_inspect(conn).get_table_names())
            assert {"ledger_dynamic_def", "ledger_dynamic_col"} <= names
            idx = {i["name"] for i in sa_inspect(conn).get_indexes("ledger_dynamic_def")}
            assert {"idx_ledger_dynamic_ds", "idx_ledger_dynamic_host"} <= idx
            assert "idx_ledger_dynamic_col_def" in {i["name"] for i in sa_inspect(conn).get_indexes("ledger_dynamic_col")}

            assert conn.execute(
                text("SELECT COUNT(*) FROM sys_menu WHERE menu_key = :k"), {"k": migration.MENU_KEY}
            ).scalar() == 1
            assert conn.execute(
                text("SELECT COUNT(*) FROM sys_page WHERE page_key = :k"), {"k": migration.PAGE_KEY}
            ).scalar() == 1
            assert conn.execute(
                text("SELECT COUNT(*) FROM sys_action WHERE page_key = :k"), {"k": migration.PAGE_KEY}
            ).scalar() == len(migration.NEW_ACTIONS)
            assert conn.execute(
                text("SELECT COUNT(*) FROM sys_permission WHERE code LIKE 'ledger_dynamic:%'")
            ).scalar() == len(migration.NEW_PERMISSION_CODES)

            # downgrade 必须把表与目录行一起收走
            with Operations.context(ctx):
                migration.downgrade()
            names = set(sa_inspect(conn).get_table_names())
            assert "ledger_dynamic_def" not in names and "ledger_dynamic_col" not in names
            assert conn.execute(
                text("SELECT COUNT(*) FROM sys_menu WHERE menu_key = :k"), {"k": migration.MENU_KEY}
            ).scalar() == 0
            assert conn.execute(
                text("SELECT COUNT(*) FROM sys_permission WHERE code LIKE 'ledger_dynamic:%'")
            ).scalar() == 0
        engine.dispose()


# ====================================================================== 2) CRUD
class TestDefCrud:
    def test_create_list_and_columns(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        defn, cols = cs.create_def(db, _payload(ds_id=ds["ok"]), None)
        db.flush()
        assert defn.sql_text.startswith("SELECT 1 AS stat_date")
        body = cs.def_payload(defn, cols)
        assert body["host_ledger_code"] == "ledger_delivery"
        assert [c["alias"] for c in body["columns"]] == ["stat_date", "shop_name"]
        assert body["columns"][0]["filterable"] is True
        assert len(cs.list_defs(db)) == 1

    def test_trailing_semicolon_is_stripped_once(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        defn, _ = cs.create_def(db, _payload(ds_id=ds["ok"], sql_text="  SELECT 1 AS stat_date ;  "), None)
        assert defn.sql_text == "SELECT 1 AS stat_date"

    def test_cte_is_allowed(self, db, ds):
        """D2 的验收：`WITH ... SELECT` 必须能保存（P0 已让闸门放行）。"""
        from app.modules.ledger_dynamic import config_service as cs

        sql = "WITH t AS (SELECT 1 AS stat_date) SELECT stat_date FROM t"
        defn, _ = cs.create_def(db, _payload(ds_id=ds["ok"], sql_text=sql), None)
        assert defn.sql_text == sql

    def test_update_replaces_columns_wholesale(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs
        from app.modules.ledger_dynamic.models import LedgerDynamicCol
        from app.modules.ledger_dynamic.schemas import DynamicDefUpdateIn

        defn, _ = cs.create_def(db, _payload(ds_id=ds["ok"]), None)
        db.flush()
        upd = DynamicDefUpdateIn(
            name="订单日报 V2",
            host_ledger_code="ledger_delivery",
            ds_id=ds["ok"],
            sql_text="SELECT 2 AS cnt",
            max_rows=800,
            columns=[{"alias": "cnt", "label": "数量", "kind": "int", "sortable": True}],
        )
        defn2, cols2 = cs.update_def(db, defn.id, upd, None)
        db.flush()
        assert defn2.name == "订单日报 V2"
        assert [c.alias for c in cols2] == ["cnt"], "列映射是整体替换，旧列必须消失"
        remaining = db.execute(select(LedgerDynamicCol).where(LedgerDynamicCol.def_id == defn.id)).scalars().all()
        assert len(remaining) == 1

    def test_sql_change_resets_verify_state(self, db, ds):
        """改 SQL / 换数据源 → 上次试跑结论失效（配置页提示重新试跑）。"""
        from app.modules.ledger_dynamic import config_service as cs
        from app.modules.ledger_dynamic.schemas import DynamicDefUpdateIn

        defn, _ = cs.create_def(db, _payload(ds_id=ds["ok"]), None)
        cs.mark_verified(db, defn, ok=True, message=None)
        assert defn.last_verified_ok is True
        cs.update_def(
            db,
            defn.id,
            DynamicDefUpdateIn(
                name=defn.name,
                host_ledger_code="ledger_delivery",
                ds_id=ds["ok"],
                sql_text="SELECT 3 AS stat_date",
                columns=[{"alias": "stat_date", "label": "统计日期", "kind": "date"}],
            ),
            None,
        )
        assert defn.last_verified_ok is None and defn.last_verified_at is None

    def test_delete_cascades_columns(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs
        from app.modules.ledger_dynamic.models import LedgerDynamicCol

        defn, _ = cs.create_def(db, _payload(ds_id=ds["ok"]), None)
        db.flush()
        cs.delete_def(db, defn.id, None)
        db.flush()
        assert db.execute(select(LedgerDynamicCol)).scalars().all() == []

    def test_audit_written_for_create_update_delete(self, db, ds):
        from app.modules.audit.models import AuditLog
        from app.modules.ledger_dynamic import config_service as cs
        from app.modules.ledger_dynamic.schemas import DynamicDefUpdateIn

        defn, _ = cs.create_def(db, _payload(ds_id=ds["ok"]), None)
        cs.update_def(
            db,
            defn.id,
            DynamicDefUpdateIn(
                name=defn.name,
                host_ledger_code="ledger_delivery",
                ds_id=ds["ok"],
                sql_text=defn.sql_text,
                columns=[{"alias": "stat_date", "label": "统计日期", "kind": "date", "sortable": True}],
            ),
            None,
        )
        cs.delete_def(db, defn.id, None)
        db.flush()
        actions = [
            r.action
            for r in db.execute(select(AuditLog).where(AuditLog.target_type == "ledger_dynamic")).scalars().all()
        ]
        assert actions == ["ledger_dynamic.create", "ledger_dynamic.update", "ledger_dynamic.delete"]
        # 改挂宿主 = 改可见性，after 里必须能看到 host
        update_row = db.execute(
            select(AuditLog).where(AuditLog.action == "ledger_dynamic.update")
        ).scalars().first()
        assert update_row.after_json["host_ledger_code"] == "ledger_delivery"


# ====================================================================== 3) 校验
class TestValidation:
    def test_unknown_host_rejected(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        with pytest.raises(AppError) as ei:
            cs.create_def(db, _payload(ds_id=ds["ok"], host_ledger_code="ledger_not_exist"), None)
        assert ei.value.status_code == 422 and ei.value.code == "DYNAMIC_LEDGER_HOST_INVALID"
        assert "ledger_delivery" in ei.value.detail["available"]

    def test_missing_datasource_404(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        with pytest.raises(AppError) as ei:
            cs.create_def(db, _payload(ds_id=99999), None)
        assert ei.value.status_code == 404

    def test_disabled_datasource_409(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        with pytest.raises(AppError) as ei:
            cs.create_def(db, _payload(ds_id=ds["off"]), None)
        assert ei.value.status_code == 409 and ei.value.code == "DYNAMIC_LEDGER_DS_DISABLED"

    @pytest.mark.parametrize(
        "sql,label",
        [
            ("UPDATE t SET a = 1", "写数据"),
            ("DELETE FROM t", "删数据"),
            ("DROP TABLE t", "DDL"),
            ("SELECT 1; DROP TABLE t", "多语句"),
            ("SHOW TABLES", "SHOW 不是台账数据（Q6）"),
            ("DESC t", "DESC 不是台账数据（Q6）"),
            ("SELECT nextval('s')", "写副作用函数（P0 T2）"),
            ("SELECT \"nextval\"('s')", "引号包裹函数（P0 T2'）"),
            ("/*!50000 UPDATE t SET a=1*/", "可执行注释（P0 T5）"),
            ("SELECT * FROM t INTO OUTFILE '/tmp/x'", "写文件"),
            ("SELECT * FROM t FOR UPDATE", "加锁"),
        ],
    )
    def test_non_readonly_sql_rejected(self, db, ds, sql, label):
        from app.modules.ledger_dynamic import config_service as cs

        with pytest.raises(AppError) as ei:
            cs.create_def(db, _payload(ds_id=ds["ok"], sql_text=sql), None)
        assert ei.value.status_code == 422, label
        assert ei.value.code == "DYNAMIC_LEDGER_SQL_NOT_READONLY", label

    def test_hidden_column_cannot_filter(self, db, ds):
        """§5.4 定死：`visible=0` 时 `filter_mode` 必须为 none（否则"看不见的筛选条件"）。"""
        from app.modules.ledger_dynamic import config_service as cs

        with pytest.raises(AppError) as ei:
            cs.create_def(
                db,
                _payload(
                    ds_id=ds["ok"],
                    columns=[{"alias": "x", "label": "X", "kind": "str", "visible": False, "filter_mode": "exact"}],
                ),
                None,
            )
        assert ei.value.code == "DYNAMIC_LEDGER_HIDDEN_FILTER" and ei.value.status_code == 422

    def test_hidden_column_without_filter_is_ok(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        defn, cols = cs.create_def(
            db,
            _payload(
                ds_id=ds["ok"],
                columns=[{"alias": "x", "label": "X", "kind": "str", "visible": False, "exportable": True}],
            ),
            None,
        )
        assert cols[0].visible is False and cols[0].filter_mode == "none"

    def test_like_only_on_text_column(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        with pytest.raises(AppError) as ei:
            cs.create_def(
                db,
                _payload(ds_id=ds["ok"], columns=[{"alias": "n", "label": "N", "kind": "int", "filter_mode": "like"}]),
                None,
            )
        assert ei.value.code == "DYNAMIC_LEDGER_FILTER_KIND"

    @pytest.mark.parametrize("default_sort", ["-not_exist", "not_exist", "n"])  # `n` 未开 sortable
    def test_default_sort_must_be_sortable_alias(self, db, ds, default_sort):
        from app.modules.ledger_dynamic import config_service as cs

        with pytest.raises(AppError) as ei:
            cs.create_def(
                db,
                _payload(
                    ds_id=ds["ok"],
                    default_sort=default_sort,
                    columns=[{"alias": "n", "label": "N", "kind": "int"}],
                ),
                None,
            )
        assert ei.value.code == "DYNAMIC_LEDGER_DEFAULT_SORT"

    def test_empty_columns_rejected(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        with pytest.raises(AppError) as ei:
            cs.create_def(db, _payload(ds_id=ds["ok"], columns=[]), None)
        assert ei.value.code == "DYNAMIC_LEDGER_COLUMN_INVALID"

    def test_duplicate_alias_rejected(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        with pytest.raises(AppError) as ei:
            cs.create_def(
                db,
                _payload(
                    ds_id=ds["ok"],
                    columns=[
                        {"alias": "a", "label": "A", "kind": "str"},
                        {"alias": "a", "label": "A2", "kind": "str"},
                    ],
                ),
                None,
            )
        assert ei.value.code == "DYNAMIC_LEDGER_COLUMN_DUPLICATE" and ei.value.status_code == 409

    def test_kind_whitelist_has_no_choice_or_text(self, db, ds):
        """`kind` 是 6 种封闭集（比台账框架少 choice/text，§5.2）。"""
        from app.modules.ledger_dynamic.constants import KINDS

        assert set(KINDS) == {"str", "int", "decimal", "date", "datetime", "bool"}
        from app.modules.ledger_dynamic.schemas import DynamicColIn

        with pytest.raises(Exception):
            DynamicColIn(alias="a", label="A", kind="choice")


# ====================================================================== 4) 唯一约束
class TestUniqueness:
    def test_code_is_global_unique(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        cs.create_def(db, _payload(ds_id=ds["ok"]), None)
        db.flush()
        with pytest.raises(AppError) as ei:
            cs.create_def(
                db,
                _payload(ds_id=ds["ok"], name="另一个名字", host_ledger_code="ledger_delivery"),
                None,
            )
        assert ei.value.code == "DYNAMIC_LEDGER_CODE_EXISTS" and ei.value.status_code == 409

    def test_name_unique_per_host_but_reusable_across_hosts(self, db, ds, tmp_host):
        """同一台账页面内 Tab 名不重名；不同页面可以各有一个「订单日报」。"""
        from app.modules.ledger_dynamic import config_service as cs

        cs.create_def(db, _payload(ds_id=ds["ok"]), None)
        db.flush()
        with pytest.raises(AppError) as ei:
            cs.create_def(db, _payload(ds_id=ds["ok"], code="dl_other"), None)
        assert ei.value.code == "DYNAMIC_LEDGER_NAME_EXISTS"

        defn, _ = cs.create_def(
            db, _payload(ds_id=ds["ok"], code="dl_other", host_ledger_code=tmp_host), None
        )
        assert defn.host_ledger_code == tmp_host


# ====================================================================== 5) 行数口径
class TestEffectiveLimits:
    def test_list_and_export_caps(self):
        from app.modules.ledger_dynamic.constants import effective_export_rows, effective_max_rows

        # 台账自选 2000：列表 2000、导出 2000（不再被 10000 抬高）
        assert effective_max_rows(2000) == 2000
        assert effective_export_rows(2000) == 2000
        # 台账自选 50000：列表被全局硬顶 5000、导出被 10000 顶住
        assert effective_max_rows(50000) == 5000
        assert effective_export_rows(50000) == 10000
        # 缺省 / 非法值都回落默认 5000（`max_rows` 的合法区间由 schema 的 ge/le 把关）
        assert effective_max_rows(None) == 5000
        assert effective_export_rows(None) == 5000
        assert effective_export_rows(0) == 5000

    def test_payload_reports_effective_rows(self, db, ds):
        from app.modules.ledger_dynamic import config_service as cs

        defn, cols = cs.create_def(db, _payload(ds_id=ds["ok"], max_rows=20000), None)
        assert cs.def_payload(defn, cols)["effective_max_rows"] == 5000


# ====================================================================== 6) 数据源删除拦截
class TestDatasourceDeleteGuard:
    def test_delete_datasource_used_by_ledger_is_409(self, db, ds):
        from app.modules.datasource.service import delete_ds
        from app.modules.ledger_dynamic import config_service as cs

        cs.create_def(db, _payload(ds_id=ds["ok"]), None)
        db.flush()
        with pytest.raises(AppError) as ei:
            delete_ds(db, ds["ok"])
        assert ei.value.status_code == 409
        assert ei.value.code == "DATASOURCE_IN_USE_BY_LEDGER"
        assert ei.value.detail["ledger_names"] == ["订单日报"]

    def test_delete_unused_datasource_still_works(self, db, ds):
        from app.modules.datasource.service import delete_ds
        from app.modules.datasource.models import Datasource

        delete_ds(db, ds["off"])
        db.flush()
        assert db.get(Datasource, ds["off"]) is None
