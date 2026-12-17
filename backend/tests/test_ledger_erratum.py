"""勘误台账（`ledger_erratum`）业务断言 + 任务分类「数据勘误」+ 迁移 0028 / 0029 / 0030。

通用能力（CRUD / 筛选 / 排序 / 导出 / 导入 / 权限 / 路由顺序）已由框架参数化套件覆盖，
这里断言「勘误台账特有」的口径：
- 字段清单 / 顺序 / 只读列（Id、创建时间、更新时间）/ 派生列（关联任务名称）；
- 只读列：进 meta/列表/导出/排序筛选，但不进写 schema / 表单 / 导入模板；
- 任务挂接**只允许「数据勘误」（`ops_errata`）分类**，上限 10；
- 任务分类「数据勘误」口径（内置、运维任务、sort=8、模板/变量）与迁移 0028
  （建表幂等、已存在同名分类不重复新增、downgrade 清理）。
"""
from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core.errors import AppError  # noqa: E402
from app.core.permissions import CurrentUser  # noqa: E402
from app.db.seed_templates import seed_task_categories  # noqa: E402
from app.modules.ledger import service_base as svc  # noqa: E402
from app.modules.ledger.import_adapter import build_import_template  # noqa: E402
from app.modules.ledger.schemas_base import build_in_schema  # noqa: E402
from app.modules.ledger.spec import get_spec  # noqa: E402
from app.modules.ledger.specs.erratum import (  # noqa: E402
    ERRATUM_FIELDS,
    ERRATUM_LINK_TABLE,
    ERRATUM_SPEC,
    ERRATUM_TABLE,
    ERRATUM_TASK_LIMIT,
    ErratumLedger,
    ErratumLedgerTask,
)
from app.modules.task import categories as cat  # noqa: E402
from app.modules.task.models import Task, TaskCategory  # noqa: E402

BASE = "/api/v1"
ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = ROOT / "migrations" / "versions" / "0028_ledger_erratum.py"
MIGRATION_0029_PATH = ROOT / "migrations" / "versions" / "0029_erratum_jz_case_text.py"
MIGRATION_0030_PATH = ROOT / "migrations" / "versions" / "0030_erratum_long_text_cols.py"
DRAWER = ROOT.parent / "web" / "src" / "views" / "ledger" / "components" / "LedgerFormDrawer.vue"
API_TS = ROOT.parent / "web" / "src" / "api" / "ledger.ts"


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
        "city_name": "某某市",
        "data_source": "政务数据共享平台",
        "erratum_cert_no": "330102199001011234",
        "js_person_no": "JS-001",
        "js_sys_name": "张三",
        "js_cert_no": "330102199001011234",
        "jz_person_no": "JZ-001",
        "jz_case_no": "AJ-2026-001",
        "jz_sys_name": "张三",
        "jz_cert_no": "330102199001011234",
        "dz_person_no": "DZ-001",
        "dz_case_no": "DZAJ-2026-001",
        "dz_sys_name": "张三",
        "dz_cert_no": "330102199001011234",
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


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_0028_ledger_erratum", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


# ====================================================================== 1. spec / meta / 权限目录
class TestErratumSpec:
    def test_registered_and_meta(self):
        assert get_spec("ledger_erratum") is ERRATUM_SPEC
        meta = ERRATUM_SPEC.meta()
        assert meta["title"] == "勘误台账"
        assert meta["base_path"] == "/ledger/erratum"
        assert meta["pageKey"] == "ledger.erratum"
        assert meta["menuGroup"] == "menu.ledger"
        assert meta["defaultSort"] == "-created_at"
        assert meta["sort"] == 30
        assert meta["taskLink"] is not None
        assert meta["taskLink"]["categoryCode"] == "ops_errata"
        assert meta["taskLink"]["limit"] == ERRATUM_TASK_LIMIT == 10

    def test_fields_exactly_as_required(self):
        labels = [(f.key, f.label, f.kind) for f in ERRATUM_SPEC.fields]
        assert labels == [
            ("id", "Id", "int"),
            ("city_name", "地市名称", "str"),
            ("data_source", "数据来源", "str"),
            ("erratum_cert_no", "勘误证件号码", "str"),
            ("js_person_no", "JS人员编号", "str"),
            ("js_sys_name", "JS系统内姓名", "str"),
            ("js_cert_no", "JS证件号码", "str"),
            ("jz_person_no", "JZ人员编号", "str"),
            ("jz_case_no", "JZ案件编号", "str"),
            ("jz_sys_name", "JZ系统内姓名", "str"),
            ("jz_cert_no", "JZ证件号码", "str"),
            ("dz_person_no", "DZ人员编号", "str"),
            ("dz_case_no", "DZ案件编号", "str"),
            ("dz_sys_name", "DZ系统内姓名", "str"),
            ("dz_cert_no", "DZ证件号码", "str"),
            ("created_at", "创建时间", "datetime"),
            ("updated_at", "更新时间", "datetime"),
            ("tasks", "关联任务名称", "multilink"),
        ]
        assert len(ERRATUM_FIELDS) == 18

    def test_readonly_audit_fields_and_derived_tasks(self):
        by_key = ERRATUM_SPEC.field_map
        for key in ("id", "created_at", "updated_at"):
            f = by_key[key]
            assert f.readonly is True, f"{key} 必须是只读列"
            assert f.importable is False, f"{key} 不得进导入模板"
            assert f.exportable is True, f"{key} 需要导出"
            assert f.is_writable is False
        assert by_key["id"].filterable is False and by_key["id"].sortable is True
        assert by_key["created_at"].filterable is True and by_key["created_at"].sortable is True
        assert by_key["updated_at"].filterable is True and by_key["updated_at"].sortable is True

        tasks = by_key["tasks"]
        assert tasks.kind == "multilink"
        assert tasks.importable is False and tasks.exportable is True
        assert tasks.filterable is False and tasks.sortable is False

    def test_business_fields_are_optional_and_searchable(self):
        """用户未指定必填 → 业务字段全部非必填、可筛选排序搜索。"""
        for f in ERRATUM_SPEC.fields:
            if f.key in ("id", "created_at", "updated_at", "tasks"):
                continue
            assert f.kind == "str" and f.required is False
            assert f.filterable is True and f.sortable is True and f.searchable is True
            assert f.max_len and f.max_len > 0

    def test_long_text_fields_support_16000(self):
        """JS/JZ/DZ 人员编号 + JZ/DZ 案件编号 共 5 列：列/上限统一放宽到 TEXT（迁移 0029/0030）。"""
        from sqlalchemy import Text

        from app.modules.ledger.import_service import parse_cell

        long_text_keys = ("js_person_no", "jz_person_no", "jz_case_no", "dz_person_no", "dz_case_no")
        long_text = "A" * 1800
        for key in long_text_keys:
            f = ERRATUM_SPEC.field_map[key]
            assert f.max_len == 16000, f"{key} max_len 应放宽到 16000"
            assert isinstance(ErratumLedger.__table__.c[key].type, Text), f"{key} 列必须是 TEXT"
            assert parse_cell(f, long_text) == long_text  # 导入解析：1800 字通过
            with pytest.raises(AppError) as ei:
                parse_cell(f, "A" * 16001)
            assert ei.value.status_code == 422 and "超长" in str(ei.value)
        # 其余业务字段仍保持 255
        for key in (
            "city_name", "data_source", "erratum_cert_no",
            "js_sys_name", "js_cert_no", "jz_sys_name", "jz_cert_no", "dz_sys_name", "dz_cert_no",
        ):
            assert ERRATUM_SPEC.field_map[key].max_len == 255, f"{key} 不应放宽"

    def test_permission_and_menu_catalog_generated(self):
        from app.modules.user import permission_def as pd

        assert "ledger.erratum" in pd.PAGE_BY_KEY
        page = pd.PAGE_BY_KEY["ledger.erratum"]
        assert page.name == "勘误台账"
        assert page.group == "台账管理"
        assert page.route_path == "/ledger/erratum"
        for verb in ("read", "write", "delete", "import", "export"):
            assert f"ledger_erratum:{verb}" in pd.PERMISSION_CODE_SET
        menu = pd.MENU_BY_KEY["menu.ledger.erratum"]
        assert menu.page_key == "ledger.erratum"
        assert menu.group_key == "menu.ledger"
        assert "menu:ledger.erratum" in pd.ROLE_DEFAULT_CODES["leader"]
        assert "menu:ledger.erratum" in pd.ROLE_DEFAULT_CODES["operator"]

    def test_frontend_contract_readonly(self):
        """前端表单必须排除只读列（Id / 创建时间 / 更新时间不进表单）。"""
        assert "readonly?: boolean" in API_TS.read_text(encoding="utf-8")
        src = DRAWER.read_text(encoding="utf-8")
        assert "!f.readonly" in src, "LedgerFormDrawer 的 editableFields 必须过滤只读列"


# ====================================================================== 2. CRUD / 只读 / 筛选排序
class TestErratumCrud:
    def test_create_detail_readonly_fields(self, db):
        row = svc.create_row(
            db,
            ERRATUM_SPEC,
            {
                "city_name": "某某市",
                "data_source": "共享平台",
                "erratum_cert_no": "330102199001011234",
                "js_person_no": "JS-1",
                "jz_case_no": "AJ-1",
                "dz_cert_no": "DZ-CERT-1",
            },
            _admin(),
        )
        db.flush()
        assert row.id > 0
        detail = svc.get_detail(db, ERRATUM_SPEC, row.id)
        assert detail["id"] == row.id
        assert detail["city_name"] == "某某市"
        assert detail["jz_case_no"] == "AJ-1"
        assert detail["dz_cert_no"] == "DZ-CERT-1"
        assert detail["js_sys_name"] is None
        # created_at / updated_at：UTC ISO + `_on` 业务时区完整时间（YYYY-MM-DD HH:mm:ss）
        assert detail["created_at"] and detail["created_at"].endswith("Z")
        assert detail["updated_at"] and detail["updated_at"].endswith("Z")
        assert len(detail["created_at_on"]) == 19 and detail["created_at_on"][10] == " "
        assert len(detail["updated_at_on"]) == 19 and detail["updated_at_on"][10] == " "
        assert detail["tasks"] == [] and detail["task_count"] == 0

    def test_readonly_fields_not_writable(self, db):
        In = build_in_schema(ERRATUM_SPEC)
        for key in ("id", "created_at", "updated_at", "tasks"):
            assert key not in In.model_fields, f"只读/派生列 {key} 不得出现在写 schema"
        assert "city_name" in In.model_fields

        # 只读字段不出现在归一化 payload（写接口传入会被 extra=forbid 拒 422）
        payload = svc.build_payload(
            ERRATUM_SPEC, {"id": 99, "created_at": "2020-01-01T00:00:00", "city_name": "A"}, require_all=False
        )
        assert payload == {"city_name": "A"}

        row = svc.create_row(db, ERRATUM_SPEC, {"city_name": "原值"}, _admin())
        db.flush()
        svc.update_row(db, ERRATUM_SPEC, row.id, {"city_name": "新值", "updated_at": "2020-01-01"}, _admin())
        db.flush()
        detail = svc.get_detail(db, ERRATUM_SPEC, row.id)
        assert detail["city_name"] == "新值"
        assert detail["updated_at"] != "2020-01-01T00:00:00Z"

    def test_filter_sort_keyword_and_datetime_range(self, db):
        svc.create_row(db, ERRATUM_SPEC, _body(city_name="甲市", data_source="来源A", erratum_cert_no="C-001"), _admin())
        svc.create_row(db, ERRATUM_SPEC, _body(city_name="乙市", data_source="来源B", erratum_cert_no="C-002"), _admin())
        svc.create_row(
            db,
            ERRATUM_SPEC,
            _body(city_name="丙市", data_source="来源A", erratum_cert_no="C-003", jz_case_no="AJ-SPECIAL"),
            _admin(),
        )
        db.flush()

        assert svc.list_rows(ERRATUM_SPEC, db, filters={"city_name": "乙市"})["total"] == 1
        assert svc.list_rows(ERRATUM_SPEC, db, filters={"data_source": "来源A"})["total"] == 2
        kw = svc.list_rows(ERRATUM_SPEC, db, keyword="AJ-SPECIAL")
        assert kw["total"] == 1 and kw["items"][0]["city_name"] == "丙市"

        # 字符串排序 + 默认排序 -created_at（最后创建的在前）
        desc = svc.list_rows(ERRATUM_SPEC, db, sort="-city_name")
        assert [i["city_name"] for i in desc["items"]] == sorted(["甲市", "乙市", "丙市"], reverse=True)
        default_items = svc.list_rows(ERRATUM_SPEC, db)["items"]
        assert [i["city_name"] for i in default_items] == ["丙市", "乙市", "甲市"]
        asc = svc.list_rows(ERRATUM_SPEC, db, sort="id")
        assert asc["items"][0]["id"] < asc["items"][-1]["id"]

        # 只读时间列可筛选/排序（datetime 区间按业务自然日）
        today = svc.now_utc().date().isoformat()
        assert svc.list_rows(
            ERRATUM_SPEC, db, filters={"created_at_from": today, "created_at_to": today}
        )["total"] == 3
        assert svc.list_rows(ERRATUM_SPEC, db, sort="-updated_at")["total"] == 3


# ====================================================================== 3. HTTP / 导入导出
class TestErratumHttp:
    def test_http_crud_meta_export_template(self, b3):
        h = b3.headers("admin")
        client = b3.client()

        meta = client.get(f"{BASE}/ledger/meta/ledger_erratum", headers=h).json()
        assert meta["title"] == "勘误台账"
        by_key = {f["key"]: f for f in meta["fields"]}
        assert by_key["id"]["readonly"] is True and by_key["id"]["importable"] is False
        assert by_key["created_at"]["kind"] == "datetime" and by_key["created_at"]["readonly"] is True
        assert meta["taskLink"]["categoryCode"] == "ops_errata"
        # 分类名由路由层按 task_category 表补齐（b3 夹具已种 13 条内置分类）
        assert meta["taskLink"]["categoryName"] == "数据勘误"

        # 写只读字段 → 422 extra_forbidden
        bad = client.post(
            f"{BASE}/ledger/erratum",
            json={"city_name": "某某市", "id": 123, "created_at": "2020-01-01T00:00:00"},
            headers=h,
        )
        assert bad.status_code == 422
        errs = bad.json()["detail"]["errors"]
        assert any(e["type"] == "extra_forbidden" and e["loc"][-1] in ("id", "created_at") for e in errs), errs

        # 正常新建（业务字段全可选；这里填代表性字段）
        created = client.post(
            f"{BASE}/ledger/erratum",
            json=_body(city_name="杭州", erratum_cert_no="C-HTTP-1", jz_case_no="AJ-HTTP-1"),
            headers=h,
        )
        assert created.status_code == 201, created.text
        row = created.json()
        assert row["id"] > 0 and row["city_name"] == "杭州" and row["jz_case_no"] == "AJ-HTTP-1"
        assert row["created_at_on"] and len(row["created_at_on"]) == 19

        # 列表 + 关键词
        listed = client.get(f"{BASE}/ledger/erratum", params={"keyword": "AJ-HTTP-1"}, headers=h)
        assert listed.status_code == 200 and listed.json()["total"] == 1

        # 模板：只含可导入业务列；不含 Id/创建时间/更新时间/关联任务名称；无必填星号
        tpl = client.get(f"{BASE}/ledger/erratum/template", headers=h)
        assert tpl.status_code == 200
        ws = load_workbook(io.BytesIO(tpl.content)).active
        tpl_headers = [c.value for c in ws[1] if c.value is not None]
        assert tpl_headers == [
            "地市名称",
            "数据来源",
            "勘误证件号码",
            "JS人员编号",
            "JS系统内姓名",
            "JS证件号码",
            "JZ人员编号",
            "JZ案件编号",
            "JZ系统内姓名",
            "JZ证件号码",
            "DZ人员编号",
            "DZ案件编号",
            "DZ系统内姓名",
            "DZ证件号码",
        ]
        for forbidden in ("Id", "创建时间", "更新时间", "关联任务名称"):
            assert forbidden not in tpl_headers

        # 导出：表头含全部字段（Id/创建时间/更新时间/关联任务名称），只读时间写 datetime 单元格
        exp = client.get(f"{BASE}/ledger/erratum/export", headers=h)
        assert exp.status_code == 200
        ews = load_workbook(io.BytesIO(exp.content)).active
        exp_headers = [str(c.value) for c in ews[1]]
        assert exp_headers[:3] == ["Id", "地市名称", "数据来源"]
        assert exp_headers[-3:] == ["创建时间", "更新时间", "关联任务名称"]
        cells = {exp_headers[i]: c.value for i, c in enumerate(ews[2])}
        assert cells["Id"] == row["id"]
        assert cells["地市名称"] == "杭州"
        assert cells["JZ案件编号"] == "AJ-HTTP-1"
        assert cells["创建时间"] is not None and cells["更新时间"] is not None

    def test_long_text_fields_http(self, b3):
        h = b3.headers("admin")
        client = b3.client()
        long_fields = ("js_person_no", "jz_person_no", "jz_case_no", "dz_person_no", "dz_case_no")
        long_text = "案件" * 900  # 1800 字
        assert len(long_text) == 1800

        payload = {k: long_text for k in long_fields}
        payload["erratum_cert_no"] = "LONG-1"
        created = client.post(f"{BASE}/ledger/erratum", json=_body(**payload), headers=h)
        assert created.status_code == 201, created.text
        row = created.json()
        for key in long_fields:
            assert row[key] == long_text, key

        # 编辑同样放宽（5 列一起改）
        updated_text = "案" * 1800
        upd = client.put(
            f"{BASE}/ledger/erratum/{row['id']}",
            json={k: updated_text for k in long_fields},
            headers=h,
        )
        assert upd.status_code == 200, upd.text
        for key in long_fields:
            assert upd.json()[key] == updated_text, key

        # 超过应用层上限（16000 字）仍 422
        for key in long_fields:
            too_long = client.post(f"{BASE}/ledger/erratum", json=_body(**{key: "A" * 16001}), headers=h)
            assert too_long.status_code == 422, key
            assert any(e["loc"][-1] == key for e in too_long.json()["detail"]["errors"]), key

        # 导出不截断（Excel 单元格上限 32767，1800 字完整写出）
        exp = client.get(f"{BASE}/ledger/erratum/export", headers=h)
        ws = load_workbook(io.BytesIO(exp.content)).active
        headers = [str(c.value) for c in ws[1]]
        for label in ("JS人员编号", "JZ人员编号", "JZ案件编号", "DZ人员编号", "DZ案件编号"):
            col = headers.index(label) + 1
            assert ws.cell(row=2, column=col).value == updated_text, label

    def test_template_builder_excludes_readonly(self):
        content = build_import_template(ERRATUM_SPEC)
        ws = load_workbook(io.BytesIO(content)).active
        headers = [c.value for c in ws[1] if c.value is not None]
        assert "Id" not in headers and "创建时间" not in headers and "更新时间" not in headers
        assert "地市名称" in headers and "DZ证件号码" in headers


# ====================================================================== 4. 任务挂接 / 分类
class TestErratumTaskLink:
    def test_only_ops_errata_category_and_limit(self, db):
        seed_task_categories(db)
        cats = {c.code: c.id for c in db.execute(select(TaskCategory)).scalars().all()}
        assert "ops_errata" in cats, "seed_task_categories 必须种入「数据勘误」分类"
        errata_cat = db.execute(select(TaskCategory).where(TaskCategory.code == "ops_errata")).scalars().one()
        assert errata_cat.task_type == "ops" and errata_cat.name == "数据勘误" and errata_cat.sort == 8
        other_other = db.execute(select(TaskCategory).where(TaskCategory.code == "ops_other")).scalars().one()
        assert other_other.sort == 9

        errata_tasks = [_task(db, cats["ops_errata"], f"TSK-ERR-{i}") for i in range(11)]
        delivery_task = _task(db, cats["ops_delivery"], "TSK-DELIV-1")
        project_task = _task(db, cats["project_governance"], "TSK-PROJ-1", task_type="project")

        # 正确分类挂接
        row = svc.create_row(db, ERRATUM_SPEC, _body(), _admin(), task_ids=[errata_tasks[0].id])
        db.flush()
        detail = svc.get_detail(db, ERRATUM_SPEC, row.id)
        assert [t["id"] for t in detail["tasks"]] == [errata_tasks[0].id]
        assert detail["tasks"][0]["is_delivery"] is True

        # 非「数据勘误」分类 → 422 TASK_NOT_DELIVERY_CATEGORY（同类型其他分类）
        with pytest.raises(AppError) as ei:
            svc.create_row(db, ERRATUM_SPEC, _body(), _admin(), task_ids=[delivery_task.id])
        assert ei.value.status_code == 422 and ei.value.code == "TASK_NOT_DELIVERY_CATEGORY"
        # 专项任务（task_type 不匹配）→ 404 TASK_NOT_FOUND（不暴露存在性）
        with pytest.raises(AppError) as ei:
            svc.create_row(db, ERRATUM_SPEC, _body(), _admin(), task_ids=[project_task.id])
        assert ei.value.status_code == 404

        # 超过上限 10 → 422 LEDGER_TASK_LIMIT
        with pytest.raises(AppError) as ei:
            svc.create_row(db, ERRATUM_SPEC, _body(), _admin(), task_ids=[t.id for t in errata_tasks[:11]])
        assert ei.value.status_code == 422 and ei.value.code == "LEDGER_TASK_LIMIT"

        # 删除行：关联表级联清理
        svc.delete_row(db, ERRATUM_SPEC, row.id, _admin())
        db.flush()
        assert db.execute(select(ErratumLedgerTask)).scalars().all() == []


class TestErrataCategory:
    def test_builtin_category_definition(self):
        item = cat.get_builtin_category("ops_errata")
        assert item is not None
        assert item["task_type"] == cat.TYPE_OPS
        assert item["name"] == "数据勘误"
        assert item["sort"] == 8
        assert item["description"]
        assert "city_name" in item["content_template"]
        assert [v["name"] for v in item["variables"]] == ["city_name", "data_source", "cert_no"]
        # 模板规范自检
        stats = cat.template_stats(item["content_template"])
        assert stats["lines"] <= cat.MAX_TEMPLATE_LINES and stats["chars"] <= cat.MAX_TEMPLATE_CHARS
        assert "{%" not in item["content_template"]
        # 「其他工作」已顺延到 9，保证「数据勘误」在其前
        other = cat.get_builtin_category("ops_other")
        assert other["sort"] == 9

    def test_seed_idempotent_no_duplicate(self, db):
        assert seed_task_categories(db) >= 13
        seed_task_categories(db)
        rows = db.execute(select(TaskCategory).where(TaskCategory.task_type == "ops", TaskCategory.name == "数据勘误")).scalars().all()
        assert len(rows) == 1 and rows[0].code == "ops_errata"


# ====================================================================== 5. 迁移 0028
class TestMigration0028:
    def test_chain_and_snapshot(self):
        m = _load_migration()
        assert m.revision == "0028_ledger_erratum"
        assert m.down_revision == "0027_ledger_custom_fields"
        live = cat.get_builtin_category("ops_errata")
        assert m.CODE_OPS_ERRATA == "ops_errata"
        assert m.CATEGORY_NAME == live["name"]
        assert m.CATEGORY_DESC == live["description"]
        assert m.CATEGORY_SORT == live["sort"]
        assert m.CATEGORY_TPL == live["content_template"]
        assert m.CATEGORY_VARS == live["variables"]

    def test_sqlite_upgrade_idempotent_and_downgrade(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import inspect as sa_inspect
        from sqlalchemy import text

        m = _load_migration()
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE task_category (id INTEGER PRIMARY KEY AUTOINCREMENT, task_type VARCHAR(16) NOT NULL, "
                    "code VARCHAR(32) NOT NULL, name VARCHAR(64) NOT NULL, description VARCHAR(255) DEFAULT '', "
                    "content_template TEXT DEFAULT '', variables_json TEXT, is_system BOOLEAN DEFAULT 0, "
                    "enabled BOOLEAN DEFAULT 1, sort INTEGER DEFAULT 0, "
                    "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                    "UNIQUE(task_type, code))"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO task_category (task_type, code, name, description, content_template, is_system, enabled, sort) "
                    "VALUES ('project', 'project_other', '其他工作', '', '', 1, 1, 4), "
                    "('ops', 'ops_other', '其他工作', '', '', 1, 1, 8)"
                )
            )
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m.upgrade()
                m.upgrade()  # 幂等：重复执行不报错、不重复插分类
            names = set(sa_inspect(conn).get_table_names())
            assert {ERRATUM_TABLE, ERRATUM_LINK_TABLE} <= names
            cols = {c["name"] for c in sa_inspect(conn).get_columns(ERRATUM_TABLE)}
            assert {"id", "city_name", "erratum_cert_no", "dz_cert_no", "created_at", "updated_at"} <= cols
            # ORM 模型列与迁移一致（防漂移）
            orm_cols = {c.name for c in ErratumLedger.__table__.columns}
            assert cols == orm_cols, f"迁移列与 ORM 漂移：迁移多 {cols - orm_cols}，ORM 多 {orm_cols - cols}"
            link_cols = {c["name"] for c in sa_inspect(conn).get_columns(ERRATUM_LINK_TABLE)}
            assert link_cols == {c.name for c in ErratumLedgerTask.__table__.columns}
            idx = {i["name"] for i in sa_inspect(conn).get_indexes(ERRATUM_TABLE)}
            assert {m.IDX_CITY, m.IDX_CERT, m.IDX_CREATED, m.IDX_UPDATED} <= idx
            assert m.IDX_LINK_TASK in {i["name"] for i in sa_inspect(conn).get_indexes(ERRATUM_LINK_TABLE)}
            rows = conn.execute(
                text("SELECT code, name, sort, is_system, enabled, content_template, variables_json FROM task_category WHERE task_type='ops' ORDER BY sort")
            ).all()
            by_code = {r[0]: r for r in rows}
            assert "ops_errata" in by_code
            assert by_code["ops_errata"][1] == "数据勘误"
            assert by_code["ops_errata"][2] == 8
            assert by_code["ops_errata"][3] == 1 and by_code["ops_errata"][4] == 1
            assert "{{city_name}}" in by_code["ops_errata"][5]
            assert "city_name" in by_code["ops_errata"][6]
            assert by_code["ops_other"][2] == 9, "新增后 ops_other 顺延到 9"

            with Operations.context(ctx):
                m.downgrade()
            names2 = set(sa_inspect(conn).get_table_names())
            assert ERRATUM_TABLE not in names2 and ERRATUM_LINK_TABLE not in names2
            remaining = conn.execute(text("SELECT code FROM task_category WHERE task_type='ops'")).scalars().all()
            assert "ops_errata" not in remaining
            other_sort = conn.execute(text("SELECT sort FROM task_category WHERE code='ops_other'")).scalar()
            assert other_sort == 8
        engine.dispose()

    def test_existing_same_name_category_not_duplicated(self):
        """库里已存在同名「数据勘误」分类（哪怕 code 不同）→ 迁移不新增第二条。"""
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import text

        m = _load_migration()
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE task_category (id INTEGER PRIMARY KEY AUTOINCREMENT, task_type VARCHAR(16) NOT NULL, "
                    "code VARCHAR(32) NOT NULL, name VARCHAR(64) NOT NULL, description VARCHAR(255) DEFAULT '', "
                    "content_template TEXT DEFAULT '', variables_json TEXT, is_system BOOLEAN DEFAULT 0, "
                    "enabled BOOLEAN DEFAULT 1, sort INTEGER DEFAULT 0, "
                    "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                    "UNIQUE(task_type, code))"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO task_category (task_type, code, name, description, content_template, is_system, enabled, sort) "
                    "VALUES ('ops', 'c_custom01', '数据勘误', '管理员自建', '', 0, 1, 8), "
                    "('ops', 'ops_other', '其他工作', '', '', 1, 1, 8)"
                )
            )
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m.upgrade()
            rows = conn.execute(
                text("SELECT code, name, sort FROM task_category WHERE task_type='ops' AND name='数据勘误'")
            ).all()
            assert len(rows) == 1 and rows[0][0] == "c_custom01", "已存在同名分类时不得新增"
            # 未新增 ops_errata 时不应顺延 ops_other
            assert conn.execute(text("SELECT sort FROM task_category WHERE code='ops_other'")).scalar() == 8
        engine.dispose()


# ====================================================================== 6. 迁移 0029（JZ案件编号 TEXT）
class TestMigration0029:
    def test_chain(self):
        spec = importlib.util.spec_from_file_location("mig_0029_erratum_jz_case_text", MIGRATION_0029_PATH)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        assert module.revision == "0029_erratum_jz_case_text"
        assert module.down_revision == "0028_ledger_erratum"
        assert module.COLUMN == "jz_case_no"

    def test_sqlite_upgrade_and_downgrade_noop(self):
        """SQLite 不执行 MODIFY COLUMN（本身不校验长度），upgrade/downgrade 应直接跳过不报错。"""
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location("mig_0029_erratum_jz_case_text", MIGRATION_0029_PATH)
        m = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(m)
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m.upgrade()
                m.downgrade()
        engine.dispose()


# ====================================================================== 7. 迁移 0030（其余 4 列 TEXT）
class TestMigration0030:
    def test_chain_and_columns(self):
        spec = importlib.util.spec_from_file_location("mig_0030_erratum_long_text_cols", MIGRATION_0030_PATH)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        assert module.revision == "0030_erratum_long_text_cols"
        assert module.down_revision == "0029_erratum_jz_case_text"
        assert {c for c, _ in module.COLUMNS} == {"js_person_no", "jz_person_no", "dz_person_no", "dz_case_no"}

    def test_sqlite_upgrade_and_downgrade_noop(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location("mig_0030_erratum_long_text_cols", MIGRATION_0030_PATH)
        m = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(m)
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m.upgrade()
                m.downgrade()
        engine.dispose()
