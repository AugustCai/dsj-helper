"""天算台账（`ledger_tiansuan`）业务断言（docs/23a §13 第 7 步）。

通用能力（CRUD / 筛选 / 排序 / 导出 / 导入 / 权限 / 路由顺序）已由框架参数化套件覆盖，
这里只断言「天算台账特有」的口径：
- 字段清单 / 中文表头 / 必填 / 状态枚举；
- 任务挂接**只允许「数据授权」（`ops_auth`）分类**，上限 10；
- 日期只到日、状态默认未开始、导出状态写中文、导入模板不含派生列；
- 台账挂在「台账管理」菜单下（页面码 / 路由 / 权限码生成式生效）。
"""
from __future__ import annotations

import importlib.util
import io
import sys
from datetime import date
from pathlib import Path

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core.errors import AppError  # noqa: E402
from app.core.permissions import CurrentUser  # noqa: E402
from app.core.timeutil import local_day_start_utc  # noqa: E402
from app.db.seed_templates import seed_task_categories  # noqa: E402
from app.modules.ledger import excel  # noqa: E402
from app.modules.ledger import service_base as svc  # noqa: E402
from app.modules.ledger.import_adapter import build_import_template  # noqa: E402
from app.modules.ledger.spec import get_spec  # noqa: E402
from app.modules.ledger.specs.tiansuan import TIANSUAN_SPEC, TiansuanLedger  # noqa: E402
from app.modules.task.models import Task, TaskCategory  # noqa: E402


def _admin() -> CurrentUser:
    return CurrentUser(
        id=7,
        username="tester",
        display_name="测试用户",
        org_id=None,
        is_admin=True,
        roles=["admin"],
        permissions=set(),
        data_scope="ALL",
    )


def _body(**over) -> dict:
    base = {
        "involved_unit": "某市大数据中心",
        "work_content": "天算资源授权申请",
        "involved_resources": "dwd_order_detail\nods_trade_order",
        "resource_count": 12,
        "returned_count": 2,
        "applied_at": "2026-12-10",
        "authorized_at": "2026-12-12",
        "status": "in_progress",
        "applicant": "张伟",
        "reviewer": "李娜",
        "remark": "加急处理",
    }
    base.update(over)
    return base


def _task(db, category_id: int, no: str, *, task_type: str = "ops") -> Task:
    row = Task(
        task_no=no,
        title=f"任务 {no}",
        task_type=task_type,
        category_id=category_id,
        template_code="",
        content_md="",
        owner_id=7,
        created_by=7,
        reporter_name="测试",
    )
    db.add(row)
    db.flush()
    return row


# ====================================================================== 1. spec
class TestTiansuanSpec:
    def test_registered_and_meta(self):
        assert get_spec("ledger_tiansuan") is TIANSUAN_SPEC
        meta = TIANSUAN_SPEC.meta()
        assert meta["title"] == "天算台账"
        assert meta["base_path"] == "/ledger/tiansuan"
        assert meta["pageKey"] == "ledger.tiansuan"
        assert meta["menuGroup"] == "menu.ledger"
        assert meta["defaultSort"] == "-applied_at"

    def test_fields_exactly_as_required(self):
        labels = [(f.key, f.label, f.kind) for f in TIANSUAN_SPEC.fields]
        assert labels == [
            ("involved_unit", "涉及单位", "str"),
            ("work_content", "工作内容", "text"),
            ("involved_resources", "涉及资源", "text"),
            ("resource_count", "资源数量", "int"),
            ("returned_count", "退回数量", "int"),
            ("applied_at", "申请时间", "date"),
            ("authorized_at", "授权时间", "date"),
            ("status", "状态", "choice"),
            ("applicant", "申请人", "str"),
            ("reviewer", "审核人", "str"),
            ("remark", "备注", "text"),
            ("tasks", "关联任务名称", "multilink"),
        ]

    def test_status_choices_and_default(self):
        status = TIANSUAN_SPEC.field_map["status"]
        assert status.choices == (
            ("not_started", "未开始"),
            ("in_progress", "进行中"),
            ("completed", "已完成"),
        )
        assert status.default == "not_started"
        assert status.hint

    def test_task_link_limited_to_data_auth_category(self):
        tl = TIANSUAN_SPEC.task_link
        assert tl is not None
        assert tl.task_category_code == "ops_auth"
        assert tl.limit == 10
        assert tl.table == "ledger_tiansuan_task"

    def test_derived_tasks_column_not_importable(self):
        tasks = TIANSUAN_SPEC.field_map["tasks"]
        assert tasks.kind == "multilink"
        assert tasks.importable is False
        assert tasks.exportable is True

    def test_permission_and_menu_catalog_generated(self):
        from app.modules.user import permission_def as pd

        assert "ledger.tiansuan" in pd.PAGE_BY_KEY
        page = pd.PAGE_BY_KEY["ledger.tiansuan"]
        assert page.name == "天算台账"
        assert page.group == "台账管理"
        assert page.route_path == "/ledger/tiansuan"
        for verb in ("read", "write", "delete", "import", "export"):
            code = f"ledger_tiansuan:{verb}"
            assert code in pd.PERMISSION_CODE_SET
        menu = pd.MENU_BY_KEY["menu.ledger.tiansuan"]
        assert menu.page_key == "ledger.tiansuan"
        assert menu.group_key == "menu.ledger"
        assert "menu:ledger.tiansuan" in pd.ROLE_DEFAULT_CODES["leader"]
        assert "menu:ledger.tiansuan" in pd.ROLE_DEFAULT_CODES["operator"]


# ====================================================================== 2. CRUD / 筛选
class TestTiansuanCrud:
    def test_create_defaults_and_date_normalization(self, db):
        row = svc.create_row(
            db,
            TIANSUAN_SPEC,
            {
                "involved_unit": "单位A",
                "work_content": "内容A",
                "involved_resources": "资源A\n资源B",
                "applied_at": "2026-12-10T15:30",
                "applicant": "张三",
            },
            _admin(),
        )
        db.flush()
        assert row.status == "not_started"
        assert row.applied_at == local_day_start_utc(date(2026, 12, 10))
        detail = svc.get_detail(db, TIANSUAN_SPEC, row.id)
        assert detail["status"] == "not_started"
        assert detail["status_label"] == "未开始"
        assert detail["applied_at_on"] == "2026-12-10"
        assert detail["involved_resources"] == "资源A\n资源B"

    def test_filter_status_and_keyword(self, db):
        svc.create_row(db, TIANSUAN_SPEC, _body(status="in_progress", involved_unit="单位甲"), _admin())
        svc.create_row(db, TIANSUAN_SPEC, _body(status="completed", involved_unit="单位乙", applicant="王五"), _admin())
        svc.create_row(
            db,
            TIANSUAN_SPEC,
            _body(status="not_started", involved_unit="单位丙", involved_resources="ods_special_table"),
            _admin(),
        )
        db.flush()

        assert svc.list_rows(TIANSUAN_SPEC, db, filters={"status": "completed"})["total"] == 1
        by_kw = svc.list_rows(TIANSUAN_SPEC, db, keyword="ods_special_table")
        assert by_kw["total"] == 1
        assert by_kw["items"][0]["involved_unit"] == "单位丙"

    def test_date_range_filter(self, db):
        svc.create_row(db, TIANSUAN_SPEC, _body(applied_at="2026-12-01"), _admin())
        svc.create_row(db, TIANSUAN_SPEC, _body(applied_at="2026-12-10"), _admin())
        svc.create_row(db, TIANSUAN_SPEC, _body(applied_at="2026-12-20"), _admin())
        db.flush()
        out = svc.list_rows(TIANSUAN_SPEC, db, filters={"applied_at_from": "2026-12-05", "applied_at_to": "2026-12-15"})
        assert out["total"] == 1
        assert out["items"][0]["applied_at_on"] == "2026-12-10"


# ====================================================================== 3. 任务挂接
class TestTiansuanTaskLink:
    def test_only_data_auth_category_can_link_and_limit(self, db):
        seed_task_categories(db)
        cats = {c.code: c.id for c in db.execute(select(TaskCategory)).scalars().all()}
        auth_tasks = [_task(db, cats["ops_auth"], f"TSK-AUTH-{i}") for i in range(11)]
        delivery_task = _task(db, cats["ops_delivery"], "TSK-DELIV-1")

        # 正确分类挂接成功
        row = svc.create_row(db, TIANSUAN_SPEC, _body(), _admin(), task_ids=[auth_tasks[0].id])
        db.flush()
        detail = svc.get_detail(db, TIANSUAN_SPEC, row.id)
        assert [t["id"] for t in detail["tasks"]] == [auth_tasks[0].id]
        assert detail["task_count"] == 1

        # 非「数据授权」分类 → 422 TASK_NOT_DELIVERY_CATEGORY
        with pytest.raises(AppError) as ei:
            svc.create_row(db, TIANSUAN_SPEC, _body(), _admin(), task_ids=[delivery_task.id])
        assert ei.value.status_code == 422
        assert ei.value.code == "TASK_NOT_DELIVERY_CATEGORY"

        # 超过上限 10 → 422 LEDGER_TASK_LIMIT
        with pytest.raises(AppError) as ei2:
            svc.create_row(db, TIANSUAN_SPEC, _body(), _admin(), task_ids=[t.id for t in auth_tasks])
        assert ei2.value.status_code == 422
        assert ei2.value.code == "LEDGER_TASK_LIMIT"

        # 恰好 10 个成功
        row2 = svc.create_row(db, TIANSUAN_SPEC, _body(), _admin(), task_ids=[t.id for t in auth_tasks[:10]])
        db.flush()
        assert svc.get_detail(db, TIANSUAN_SPEC, row2.id)["task_count"] == 10


# ====================================================================== 4. 导出 / 导入模板
class TestTiansuanExcel:
    def test_export_headers_and_values(self, db):
        row = svc.create_row(db, TIANSUAN_SPEC, _body(), _admin())
        db.flush()
        items = svc.serialize_many(db, TIANSUAN_SPEC, [row])
        content = excel.export_rows(TIANSUAN_SPEC, items, link_column="tasks")
        ws = load_workbook(io.BytesIO(content)).worksheets[0]
        headers = [c.value for c in ws[1]]
        assert headers == [f.label for f in TIANSUAN_SPEC.exportable_fields]
        assert headers[-1] == "关联任务名称"

        cells = {headers[i]: cell for i, cell in enumerate(ws[2])}
        assert cells["状态"].value == "进行中"  # choice 写中文不写码值
        assert str(cells["申请时间"].value)[:10] == "2026-12-10"
        assert str(cells["授权时间"].value)[:10] == "2026-12-12"
        assert cells["资源数量"].value == 12
        assert cells["退回数量"].value == 2
        assert cells["涉及资源"].value == "dwd_order_detail\nods_trade_order"

    def test_import_template_headers(self):
        content = build_import_template(TIANSUAN_SPEC)
        wb = load_workbook(io.BytesIO(content))
        assert wb.sheetnames[0] == "天算台账导入"
        ws = wb.worksheets[0]
        headers = [c.value for c in ws[1]]
        assert "涉及单位*" in headers
        assert "工作内容*" in headers
        assert "涉及资源*" in headers
        assert "申请时间*" in headers
        assert "申请人*" in headers
        assert "状态" in headers
        assert "授权时间" in headers
        assert "关联任务名称" not in headers  # 派生列不参与导入
        assert "关联任务名称*" not in headers


# ====================================================================== 5. 长文本列（迁移 0031）
MIGRATION_0031_PATH = Path(__file__).resolve().parent.parent / "migrations" / "versions" / "0031_ledger_tiansuan_long_text_cols.py"


class TestTiansuanLongText:
    def test_long_text_fields_are_longtext(self):
        """涉及资源 / 备注 两列：模型为 MySQL LONGTEXT（SQLite 落 TEXT），应用层上限 1_000_000。"""
        from sqlalchemy import Text
        from sqlalchemy.dialects import mysql
        from sqlalchemy.dialects.sqlite import dialect as sqlite_dialect

        from app.modules.ledger.import_service import parse_cell

        long_text = "A" * 10000
        for key in ("involved_resources", "remark"):
            f = TIANSUAN_SPEC.field_map[key]
            assert f.max_len == 1_000_000, f"{key} max_len 应放宽到 1_000_000"
            col_type = TiansuanLedger.__table__.c[key].type
            assert isinstance(col_type, Text), f"{key} 列必须是长文本类型"
            assert col_type.compile(dialect=mysql.dialect()) == "LONGTEXT"
            assert col_type.compile(dialect=sqlite_dialect()) == "TEXT"
            assert parse_cell(f, long_text) == long_text  # 导入解析：10000 字通过
            with pytest.raises(AppError) as ei:
                parse_cell(f, "A" * 1_000_001)
            assert ei.value.status_code == 422 and "超长" in str(ei.value)

    def test_non_long_text_fields_unchanged(self):
        assert TIANSUAN_SPEC.field_map["work_content"].max_len == 2000
        assert TIANSUAN_SPEC.field_map["involved_unit"].max_len == 255
        assert TIANSUAN_SPEC.field_map["applicant"].max_len == 128

    def test_migration_0031_chain_and_sqlite_noop(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine
        from sqlalchemy.pool import StaticPool

        spec = importlib.util.spec_from_file_location("mig_0031_ledger_tiansuan_long_text_cols", MIGRATION_0031_PATH)
        m = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(m)
        assert m.revision == "0031_ledger_tiansuan_long_text_cols"
        assert m.down_revision == "0030_erratum_long_text_cols"
        assert {c for c, *_ in m.COLUMNS} == {"involved_resources", "remark"}

        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m.upgrade()
                m.downgrade()
        engine.dispose()
