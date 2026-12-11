"""台账框架出来的**通用能力**回归（docs/23a §10 的 `test_ledger_framework.py`）。

## 这份测试证明什么（对应 docs/23a §14 的 G1 / G5 闸门）

| 覆盖 | 断言要点 |
|---|---|
| **G5 路由顺序机制化** | `template/import/export/task-options/bulk-link` 全部注册在 `{row_id}` **之前**；静态路径不会被当成 id 解析（199 行 `test_static_route_not_shadowed` 实证） |
| **G1 零业务代码跑通** | 只用测试内构造的 demo spec + model 就能建/改/删/查/筛选/排序/分页 |
| `extra="forbid"` | 写错字段名 → 422，而不是"提示保存成功但没生效" |
| 排序 NULL 恒排最后 | MySQL 默认 NULL 最前是项目踩过的坑，基类用 CASE 抹平 |
| 日期零时点 | 任何入参都归一为北京时间当日 00:00（存 UTC 前一天 16:00） |
| 审计 | 增/改/删各写一条 before/after 摘要 |
| 分页结构 | 统一 `{items,total,page,page_size,pages}` |
| 排序白名单 | `?sort=` 注入非法列 → 静默忽略，不 500 |
| 关联任务 | 上限取 `spec.task_link.limit`（本题 = 3），超限 422 |

> 真实台账装进 `SPECS` 后，把 `DEMO_SPEC` 换成 `@@pytest.mark.parametrize("spec", SPECS)` 即可
> 自动覆盖（docs/23a §10 关键点：通用测试是参数化的）。
"""
from __future__ import annotations

import io
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _ledger_fixtures import DEMO_LINK_TABLE, DEMO_SPEC, PLAIN_SPEC, DemoLedger, DemoLedgerTask  # noqa: E402

from app.core.permissions import CurrentUser  # noqa: E402
from app.core.timeutil import local_day_start_utc, to_local  # noqa: E402
from app.modules.ledger import service_base as svc  # noqa: E402
from app.modules.ledger.router_base import (  # noqa: E402
    _STATIC_PATHS,
    build_router,
    route_paths,
    static_paths_of,
    verify_route_order,
)
from app.modules.ledger.schemas_base import build_in_schema  # noqa: E402
from app.modules.user.models import SysUser  # noqa: E402


# ====================================================================== 权限夹具
class _FakeUser(CurrentUser):
    """可控的 CurrentUser（避免为了测框架去建角色/授权数据）。"""

    def __init__(self, *, admin: bool = True, pages: set[str] | None = None, perms: set[str] | None = None) -> None:
        super().__init__(
            id=1,
            username="tester",
            display_name="测试用户",
            org_id=None,
            is_admin=admin,
            roles=["admin"] if admin else ["operator"],
            permissions=set(perms or set()),
            data_scope="ALL" if admin else "SELF",
        )
        self._pages = set(pages or set())

    def has_page(self, page_key: str) -> bool:
        return self.is_admin or page_key in self._pages

    def has_action(self, action_key: str) -> bool:
        return self.is_admin or action_key in self._perms_keys()

    def _perms_keys(self) -> set[str]:
        return set()

    def has(self, perm: str) -> bool:
        return self.is_admin or perm in self.permissions


@pytest.fixture()
def admin():
    return _FakeUser(admin=True)


@pytest.fixture()
def demo_db(db):
    """建 demo 主表 + 关联表的 SQLite 库（`Base.metadata.create_all` 在 conftest 里做完，

    但 demo 模型是测试内定义的 → 需在本用例内补建表）。
    """
    from app.db.base import Base

    Base.metadata.create_all(db.get_bind(), tables=[DemoLedger.__table__, DemoLedgerTask.__table__])
    return db


def _make_rows(db, spec, user, rows: list[dict]):
    out = []
    for data in rows:
        out.append(svc.create_row(db, spec, data, user))
    db.commit()
    return out


def _body(**over):
    base = {"subject": "主题 A", "demo_at": "2026-12-10"}
    base.update(over)
    return base


# ====================================================================== 1. 路由顺序（G5）
class TestRouteOrder:
    """**框架的核心价值**：静态子路径恒定先于 `{id}`，新台账不可能再踩 422。"""

    @pytest.mark.parametrize("spec", [DEMO_SPEC, PLAIN_SPEC], ids=lambda s: s.code)
    def test_verify_route_order_passes(self, spec):
        problems = verify_route_order(spec, build_router(spec))
        assert not problems, "路由顺序有问题：\n" + "\n".join(problems)

    def test_all_static_paths_registered(self):
        """有 task_link 的台账：5 个静态子路径**全部注册**。"""
        router = build_router(DEMO_SPEC)
        assert static_paths_of(router) == set(_STATIC_PATHS), (
            f"缺少静态路径：{set(_STATIC_PATHS) - static_paths_of(router)}"
        )

    def test_static_routes_precede_id_routes(self):
        """逐条断言：每一个静态路径的注册下标都小于第一个 `{row_id}` 路由。"""
        paths = [p for _m, p in route_paths(build_router(DEMO_SPEC))]
        first_id = next(i for i, p in enumerate(paths) if "{row_id}" in p)
        for static in _STATIC_PATHS:
            idx = next((i for i, p in enumerate(paths) if p.strip("/") == static), None)
            assert idx is not None, f"静态路径 /{static} 未注册"
            assert idx < first_id, (
                f"/{static}（index={idx}）在 {paths[first_id]!r}（index={first_id}）之后 → "
                f"会被当成 row_id 解析 → 必然 422"
            )

    def test_plain_spec_has_no_task_link_routes(self):
        """没有 task_link 的台账不注册 task-options / bulk-link / {id}/tasks。"""
        paths = [p for _m, p in route_paths(build_router(PLAIN_SPEC))]
        assert "/task-options" not in paths
        assert "/bulk-link" not in paths
        assert not any("/tasks" in p for p in paths)

    def test_route_canary_detects_misorder(self):
        """**反向验证**：如果有人把静态路由挪到 {id} 后面，`verify_route_order` 必须报出来。

        这是对"守门器本身"的测试 —— 否则守门器坏了也没人知道。
        """
        from fastapi import APIRouter

        bad = APIRouter(prefix="/ledger/bad")
        bad.get("/{row_id}")(lambda row_id: row_id)
        bad.get("/export")(lambda: None)  # ← 静态路径错误地排在 {id} 之后
        problems = verify_route_order(DEMO_SPEC, bad)
        assert any("/export" in p for p in problems), f"守门器没抓到错序路由：{problems}"

    def test_12_endpoints_exist(self):
        """docs/23a §4.2：有 task_link 的台账 = 12 个接口。"""
        n = len(route_paths(build_router(DEMO_SPEC)))
        assert n == 12, f"接口数应为 12，实际 {n}：{[p for _m, p in route_paths(build_router(DEMO_SPEC))]}"


# ====================================================================== 2. extra="forbid"（AGENTS.md v1.12）
class TestSchemaForbid:
    def test_generated_schema_forbids_extra(self):
        S = build_in_schema(DEMO_SPEC)
        assert S.model_config.get("extra") == "forbid", (
            "build_in_schema 生成的模型必须 extra='forbid'："
            "Pydantic 默认 ignore 会把写错的字段静默丢弃（AGENTS.md v1.12 连踩三次）"
        )

    def test_unknown_field_rejected(self):
        from pydantic import ValidationError

        S = build_in_schema(DEMO_SPEC)
        with pytest.raises(ValidationError) as ei:
            S(**_body(), bogus_field=1)
        assert ei.value.errors()[0]["type"] == "extra_forbidden"

    def test_patch_schema_also_forbids(self):
        from pydantic import ValidationError

        P = build_in_schema(DEMO_SPEC, partial=True)
        assert P.model_config.get("extra") == "forbid"
        with pytest.raises(ValidationError):
            P(nonexistent=1)

    def test_derived_columns_not_writable(self):
        """派生列（tasks）库里没有，不能出现在写 schema 里（否则落库 AttributeError）。"""
        S = build_in_schema(DEMO_SPEC)
        assert "tasks" not in S.model_fields
        assert "subject" in S.model_fields

    def test_choice_accepts_cn_label_and_outputs_code(self):
        S = build_in_schema(DEMO_SPEC)
        assert S(**_body(), level="紧急").level == "p1"
        assert S(**_body(), level="p1").level == "p1"

    def test_choice_rejects_unknown_value(self):
        from pydantic import ValidationError

        S = build_in_schema(DEMO_SPEC)
        with pytest.raises(ValidationError):
            S(**_body(), level="火星")

    def test_required_field_enforced(self):
        from pydantic import ValidationError

        S = build_in_schema(DEMO_SPEC)
        with pytest.raises(ValidationError):
            S(subject="x")  # 缺 demo_at

    def test_optional_str_empty_becomes_none(self):
        S = build_in_schema(DEMO_SPEC)
        assert S(**_body(), receiver="   ").receiver is None


# ====================================================================== 3. CRUD + 审计
class TestCrudAndAudit:
    def test_create_read_update_delete(self, demo_db, admin):
        row = svc.create_row(demo_db, DEMO_SPEC, _body(), admin)
        demo_db.commit()
        rid = row.id
        assert rid

        detail = svc.get_detail(demo_db, DEMO_SPEC, rid)
        assert detail["subject"] == "主题 A"

        svc.update_row(demo_db, DEMO_SPEC, rid, {"subject": "改过的主题", "volume": 88}, admin)
        demo_db.commit()
        assert svc.get_detail(demo_db, DEMO_SPEC, rid)["subject"] == "改过的主题"

        svc.delete_row(demo_db, DEMO_SPEC, rid, admin)
        demo_db.commit()
        from app.core.errors import AppError

        with pytest.raises(AppError) as ei:
            svc.get_detail(demo_db, DEMO_SPEC, rid)
        assert ei.value.status_code == 404 and ei.value.code == "LEDGER_NOT_FOUND"

    def test_audit_written_per_operation(self, demo_db, admin):
        """增/改/删**逐条**写审计，`target_type` = spec.code（导入写汇总，由 S1-c 负责）。"""
        from app.modules.audit.models import AuditLog

        row = svc.create_row(demo_db, DEMO_SPEC, _body(), admin)
        demo_db.commit()
        svc.update_row(demo_db, DEMO_SPEC, row.id, {"subject": "新主题"}, admin)
        demo_db.commit()
        svc.delete_row(demo_db, DEMO_SPEC, row.id, admin)
        demo_db.commit()

        logs = (
            demo_db.execute(select(AuditLog).where(AuditLog.target_type == DEMO_SPEC.code).order_by(AuditLog.id))
            .scalars()
            .all()
        )
        actions = [log.action for log in logs]
        assert actions == ["ledger.create", "ledger.update", "ledger.delete"], actions
        # before/after 摘要都在
        upd = logs[1]
        assert upd.before_json and upd.after_json
        assert upd.after_json["subject"] == "新主题"
        # 删除保留存量快照
        assert logs[2].before_json["subject"] == "新主题"

    def test_audit_redact_hides_sensitive_column(self, demo_db, admin):
        """`audit_redact=True` 的列不进审计全文（可能含敏感路径/私密备注，docs/23 §7.11）。"""
        from app.modules.audit.models import AuditLog
        from app.modules.ledger.spec import FieldDef, LedgerSpec

        spec = LedgerSpec(
            code="ledger_redact",
            title="脱敏台账",
            model=DemoLedger,
            page_key="ledger.redact",
            route_path="/ledger/redact",
            fields=(
                FieldDef("subject", "主题", "str", required=True, max_len=255),
                FieldDef("remark", "备注", "text", max_len=2000, audit_redact=True),
            ),
        )
        svc.create_row(demo_db, spec, {"subject": "s", "remark": "内部机密备注"}, admin)
        demo_db.commit()
        log = (
            demo_db.execute(select(AuditLog).where(AuditLog.target_type == "ledger_redact").order_by(AuditLog.id.desc()))
            .scalars()
            .first()
        )
        assert log is not None
        assert log.after_json["remark"] == "***"
        assert "机密" not in str(log.after_json)


# ====================================================================== 4. 排序（NULL 恒排最后）
class TestSorting:
    @pytest.fixture()
    def rows(self, demo_db, admin):
        _make_rows(
            demo_db,
            DEMO_SPEC,
            admin,
            [
                {"subject": "早", "demo_at": "2026-12-01", "volume": 30},
                {"subject": "中", "demo_at": "2026-12-05", "volume": 10},
                {"subject": "晚", "demo_at": "2026-12-09", "volume": 20},
            ],
        )
        # 造一个 NULL 时间（模拟历史/导入数据缺值）—— 必须**恒排最后**
        null_row = DemoLedger(subject="无时间", demo_at=None, created_by=1)
        demo_db.add(null_row)
        demo_db.commit()
        return demo_db

    def _subjects(self, db, sort):
        return [i["subject"] for i in svc.list_rows(DEMO_SPEC, db, sort=sort)["items"]]

    def test_asc_null_last(self, rows):
        assert self._subjects(rows, "demo_at") == ["早", "中", "晚", "无时间"]

    def test_desc_null_last(self, rows):
        """★ 关键：MySQL 默认 DESC 时 NULL **排最前**（本项目踩过），基类必须抹平。"""
        assert self._subjects(rows, "-demo_at") == ["晚", "中", "早", "无时间"]

    def test_default_sort_applied(self, rows):
        """不传 sort → 用 `spec.default_sort`（本题 `-demo_at`）。"""
        assert self._subjects(rows, None) == ["晚", "中", "早", "无时间"]

    def test_non_time_sort(self, rows):
        assert self._subjects(rows, "-volume")[:3] == ["早", "晚", "中"]

    def test_illegal_sort_is_ignored(self, rows):
        """`?sort=` 注入非法列 → 静默回退默认排序，不 500（不信任前端）。"""
        for bad in ("subject; drop table x", "__class__", "not_a_column"):
            out = svc.list_rows(DEMO_SPEC, rows, sort=bad)
            assert out["total"] == 4, f"非法排序 {bad!r} 不应改变结果集"

    def test_sort_whitelist_from_spec(self):
        """不在 `sortable` 里的字段不参与排序（白名单只来自 spec）。"""
        from app.modules.ledger.service_base import parse_sort

        assert parse_sort(DEMO_SPEC, "subject") == [("subject", False)]
        assert parse_sort(DEMO_SPEC, "-volume") == [("volume", True)]
        # receiver 未标 sortable → 被忽略，回退默认
        assert parse_sort(DEMO_SPEC, "receiver") == [("demo_at", True)]


# ====================================================================== 5. 日期零时点归一
class TestDateNormalization:
    def test_date_input_stored_as_utc_midnight(self, demo_db, admin):
        """`2026-12-10` → 北京时间当日 00:00 = UTC 前一天 16:00（docs/23 §3.4）。"""
        row = svc.create_row(demo_db, DEMO_SPEC, {"subject": "s", "demo_at": "2026-12-10"}, admin)
        demo_db.commit()
        assert row.demo_at == local_day_start_utc(date(2026, 12, 10))
        assert row.demo_at == datetime(2026, 12, 9, 16, 0, 0)

    def test_datetime_with_time_truncated_to_day(self, demo_db, admin):
        """带时分**一律截断到当日 00:00**，不报错、不留分钟（docs/23 §3.4 Q3 定案）。"""
        row = svc.create_row(demo_db, DEMO_SPEC, {"subject": "s", "demo_at": "2026-12-10 15:30"}, admin)
        demo_db.commit()
        assert row.demo_at == datetime(2026, 12, 9, 16, 0, 0)

    def test_native_datetime_truncated_to_local_day(self, demo_db, admin):
        """传入 naive datetime 也按**业务自然日**归一（不能用 UTC 日期推，跨零点会错一天）。"""
        row = svc.create_row(
            demo_db, DEMO_SPEC, {"subject": "s", "demo_at": datetime(2026, 12, 10, 23, 59)}, admin
        )
        demo_db.commit()
        assert to_local(row.demo_at).date() == date(2026, 12, 10)
        assert to_local(row.demo_at).hour == 0 and to_local(row.demo_at).minute == 0

    def test_slash_and_compact_formats(self, demo_db, admin):
        for raw in ("2026/12/10", "20261210"):
            row = svc.create_row(demo_db, DEMO_SPEC, {"subject": f"s-{raw}", "demo_at": raw}, admin)
            demo_db.commit()
            assert to_local(row.demo_at).date() == date(2026, 12, 10), raw

    def test_serialized_on_field_is_business_day(self, demo_db, admin):
        row = svc.create_row(demo_db, DEMO_SPEC, {"subject": "s", "demo_at": "2026-12-10"}, admin)
        demo_db.commit()
        detail = svc.get_detail(demo_db, DEMO_SPEC, row.id)
        assert detail["demo_at_on"] == "2026-12-10"
        assert detail["demo_at"] == "2026-12-09T16:00:00Z"

    def test_no_custom_timezone_math_in_framework(self):
        """硬约束：框架里**禁止自己写时区换算**，一律走 `core/timeutil`。"""
        src = Path(svc.__file__).read_text(encoding="utf-8")
        for banned in ("timezone(timedelta", "ZoneInfo(", "utcoffset(", "pytz"):
            assert banned not in src, f"service_base.py 出现自写时区换算：{banned}（应改用 core/timeutil）"


# ====================================================================== 6. 分页 + 筛选
class TestPagingAndFilter:
    @pytest.fixture()
    def seeded(self, demo_db, admin):
        _make_rows(
            demo_db,
            DEMO_SPEC,
            admin,
            [
                {"subject": f"行{i:02d}", "demo_at": f"2026-12-{(i % 20) + 1:02d}", "level": "p1", "volume": i * 10}
                for i in range(1, 26)
            ],
        )
        return demo_db

    def test_page_shape(self, seeded):
        """统一 `{items,total,page,page_size,pages}`（复用 core/pagination）。"""
        out = svc.list_rows(DEMO_SPEC, seeded, page=2, page_size=10)
        assert set(out) == {"items", "total", "page", "page_size", "pages"}
        assert out["total"] == 25 and out["page"] == 2 and out["page_size"] == 10 and out["pages"] == 3
        assert len(out["items"]) == 10

    def test_last_page_partial(self, seeded):
        out = svc.list_rows(DEMO_SPEC, seeded, page=3, page_size=10)
        assert len(out["items"]) == 5

    def test_keyword_searches_spec_columns(self, seeded):
        out = svc.list_rows(DEMO_SPEC, seeded, keyword="行01")
        assert out["total"] == 1

    def test_choice_filter(self, seeded):
        assert svc.list_rows(DEMO_SPEC, seeded, filters={"level": "p1"})["total"] == 25
        assert svc.list_rows(DEMO_SPEC, seeded, filters={"level": "p2"})["total"] == 0

    def test_int_range_filter(self, seeded):
        out = svc.list_rows(DEMO_SPEC, seeded, filters={"volume_min": 100, "volume_max": 150})
        assert {i["volume"] for i in out["items"]} == {100, 110, 120, 130, 140, 150}

    def test_date_range_filter_is_inclusive_by_business_day(self, demo_db, admin):
        """`demo_at_from/to` 是**闭区间、按业务自然日**（from=当日 00:00，to=含当日整天）。"""
        for d in ("2026-12-09", "2026-12-10", "2026-12-11"):
            svc.create_row(demo_db, DEMO_SPEC, {"subject": d, "demo_at": d}, admin)
        demo_db.commit()
        out = svc.list_rows(
            DEMO_SPEC, demo_db, filters={"demo_at_from": "2026-12-10", "demo_at_to": "2026-12-10"}
        )
        assert [i["subject"] for i in out["items"]] == ["2026-12-10"]

    def test_filter_ignores_unknown_param(self, seeded):
        """只认 spec 声明过的筛选参数，其它参数忽略（不能穿透明文条件）。"""
        out = svc.list_rows(DEMO_SPEC, seeded, filters={"not_in_spec": "x"})
        assert out["total"] == 25

    def test_list_returns_business_fields(self, seeded):
        item = svc.list_rows(DEMO_SPEC, seeded, page_size=1)["items"][0]
        for key in ("id", "subject", "demo_at", "demo_at_on", "level", "level_label", "created_at", "updated_at"):
            assert key in item, f"列表行缺 {key}"


# ====================================================================== 7. 任务挂接（上限取 spec）
class TestTaskLink:
    def _make_tasks(self, db, n):
        """建 n 个任务（分类 ops_demo 由 `_category_map` 查不到 → 校验要分类匹配，故直接改 code 匹配）。

        为了让 `validate_task` 通过，这里 monkeypatch 掉任务分类与可见性判定 ——
        本测试验证的是**框架的挂接上限/去重/替换语义**，不是任务模块的业务校验（那个由 S2/任务测试覆盖）。
        """
        from app.modules.task.models import Task

        rows = []
        for i in range(n):
            t = Task(
                task_no=f"TSK-T{i}",
                title=f"任务{i}",
                status="processing",
                task_type="ops",
                category_id=1,
                owner_id=1,
                created_by=1,
            )
            db.add(t)
            rows.append(t)
        db.commit()
        return rows

    @pytest.fixture()
    def patched_task_checks(self, monkeypatch):
        import app.modules.ledger.task_link as tl

        monkeypatch.setattr(tl, "validate_task", lambda db, spec, task_id, user: task_id)

    def test_limit_comes_from_spec(self, demo_db, admin, patched_task_checks):
        """上限 = `spec.task_link.limit`（本题 3，不是全局的 10）。"""
        tasks = self._make_tasks(demo_db, 5)
        row = svc.create_row(demo_db, DEMO_SPEC, _body(), admin)
        demo_db.commit()
        ids = [t.id for t in tasks]
        # 3 个：通过
        tl = __import__("app.modules.ledger.task_link", fromlist=["replace_links"])
        assert tl.replace_links(demo_db, DEMO_SPEC, row.id, ids[:3], admin) == 3
        demo_db.commit()
        # 4 个：超限 422，且原有 3 个不受影响（先算后写）
        from app.core.errors import AppError

        with pytest.raises(AppError) as ei:
            tl.replace_links(demo_db, DEMO_SPEC, row.id, ids[:4], admin)
        assert ei.value.code == "LEDGER_TASK_LIMIT"
        assert ei.value.status_code == 422
        assert len(tl.task_ids_of(demo_db, DEMO_SPEC, [row.id])[row.id]) == 3

    def test_dedup_task_ids(self, demo_db, admin, patched_task_checks):
        tasks = self._make_tasks(demo_db, 3)
        tl = __import__("app.modules.ledger.task_link", fromlist=["replace_links"])
        row = svc.create_row(demo_db, DEMO_SPEC, _body(), admin)
        demo_db.commit()
        n = tl.replace_links(demo_db, DEMO_SPEC, row.id, [tasks[0].id, tasks[0].id, tasks[1].id], admin)
        assert n == 2
        demo_db.commit()
        assert sorted(tl.task_ids_of(demo_db, DEMO_SPEC, [row.id])[row.id]) == sorted([tasks[0].id, tasks[1].id])

    def test_no_n_plus_one_batch_serialization(self, demo_db, admin, patched_task_checks):
        """列表一次 `WHERE ledger_id IN (...)` 取关联（docs/23 §7.10 禁 N+1）。"""
        tasks = self._make_tasks(demo_db, 2)
        tl = __import__("app.modules.ledger.task_link", fromlist=["replace_links"])
        for i in range(3):
            row = svc.create_row(demo_db, DEMO_SPEC, _body(subject=f"s{i}"), admin)
            demo_db.commit()
            tl.replace_links(demo_db, DEMO_SPEC, row.id, [t.id for t in tasks], admin)
        demo_db.commit()

        from sqlalchemy import event

        counter = {"n": 0}

        def _count(conn, cursor, statement, params, context, executemany):
            if "ledger_demo_task" in statement and statement.strip().upper().startswith("SELECT"):
                counter["n"] += 1

        event.listen(demo_db.get_bind(), "before_cursor_execute", _count)
        try:
            out = svc.list_rows(DEMO_SPEC, demo_db, page_size=20)
        finally:
            event.remove(demo_db.get_bind(), "before_cursor_execute", _count)
        assert out["total"] == 3
        assert all(i["task_count"] == 2 for i in out["items"])
        assert counter["n"] <= 2, f"关联表被查询了 {counter['n']} 次（N+1）"

    def test_delete_row_clears_links(self, demo_db, admin, patched_task_checks):
        """台账真删时**服务层显式清关联**（不依赖 FK，docs/23 §7.9）。"""
        tl = __import__("app.modules.ledger.task_link", fromlist=["replace_links"])
        tasks = self._make_tasks(demo_db, 2)
        row = svc.create_row(demo_db, DEMO_SPEC, _body(), admin)
        demo_db.commit()
        tl.replace_links(demo_db, DEMO_SPEC, row.id, [t.id for t in tasks], admin)
        demo_db.commit()
        from sqlalchemy import func

        assert demo_db.execute(select(func.count()).select_from(DemoLedgerTask)).scalar() == 2
        svc.delete_row(demo_db, DEMO_SPEC, row.id, admin)
        demo_db.commit()
        assert demo_db.execute(select(func.count()).select_from(DemoLedgerTask)).scalar() == 0


# ====================================================================== 8. 字段归一
class TestNormalizers:
    def test_trailing_slash_normalizer(self, demo_db, admin):
        """文件目录：多重斜杠折叠、尾部补 `/`（docs/23 §5.2 `file_path`）。"""
        row = svc.create_row(
            demo_db, DEMO_SPEC, _body(file_path="//data//delivery/2026/12"), admin
        )
        demo_db.commit()
        assert row.file_path == "/data/delivery/2026/12/"

    def test_str_is_stripped(self, demo_db, admin):
        row = svc.create_row(demo_db, DEMO_SPEC, {"subject": "  有空格  ", "demo_at": "2026-12-10"}, admin)
        demo_db.commit()
        assert row.subject == "有空格"

    def test_int_accepts_thousand_separator(self, demo_db, admin):
        """导入常见 `1,234,567` 文本，框架统一归一成 int。"""
        row = svc.create_row(demo_db, DEMO_SPEC, _body(volume="1,234,567"), admin)
        demo_db.commit()
        assert row.volume == 1234567

    def test_bool_accepts_cn(self, demo_db, admin):
        row = svc.create_row(demo_db, DEMO_SPEC, _body(enabled="是"), admin)
        demo_db.commit()
        assert row.enabled is True


# ====================================================================== 9. /ledger/meta 接口
@pytest.fixture()
def api(demo_db, monkeypatch):
    """自包含的 TestClient：临时登记 demo spec + 挂 demo 路由 + 临时修 `permission_def`。

    **用例结束全部还原**（否则 `REGISTRY` / `app.routes` 被污染，后续用例出现重复路由）。
    """
    from fastapi.testclient import TestClient

    from app.core.security import create_access_token
    from app.db.session import get_db
    from app.main import app
    from app.modules.ledger import REGISTRY
    from app.modules.ledger.router import build_router
    from app.modules.user import permission_def as pd

    admin = SysUser(username="ledger_meta_admin", display_name="台账管理员", password_hash="x", is_admin=True, status=1)
    demo_db.add(admin)
    demo_db.commit()

    # 1) 临时登记 spec
    REGISTRY[DEMO_SPEC.code] = DEMO_SPEC
    # 2) 临时注入页面定义（require_page 依赖 PAGE_BY_KEY）
    for s in (DEMO_SPEC, PLAIN_SPEC):
        page = pd.PageDef(
            key=s.page_key,
            name=s.title,
            module="ledger",
            route_path=s.route_path,
            route_name=s.route_path.strip("/").replace("/", "-"),
            group="台账管理",
            icon=s.icon,
        )
        monkeypatch.setitem(pd.PAGE_BY_KEY, page.key, page)
    # 3) 临时挂路由（用独立 router 再 include，避免影响全局 router 的 MOUNTED 缓存）
    before = len(app.routes)
    for s in (DEMO_SPEC, PLAIN_SPEC):
        app.include_router(build_router(s), prefix="/api/v1", tags=["ledger"])

    def _override():
        yield demo_db

    app.dependency_overrides[get_db] = _override
    try:
        with TestClient(app) as c:
            c.headers.update({"Authorization": f"Bearer {create_access_token(str(admin.id))}"})
            yield c
    finally:
        app.dependency_overrides.clear()
        REGISTRY.pop(DEMO_SPEC.code, None)
        # 还原 app.routes（include_router 是原地 append）
        del app.routes[before:]


class TestMetaEndpoint:
    def test_meta_returns_doc_shape(self, api):
        """结构见 docs/23a §5.2（S1-d 前端消费）。"""
        r = api.get(f"/api/v1/ledger/meta/{DEMO_SPEC.code}")
        assert r.status_code == 200, r.text
        body = r.json()
        for key in ("code", "title", "base_path", "fields", "taskLink"):
            assert key in body
        assert body["base_path"] == "/ledger/demo"
        assert body["taskLink"]["limit"] == DEMO_SPEC.task_link.limit
        kinds = {f["kind"] for f in body["fields"]}
        assert "choice" in kinds and "date" in kinds
        date_field = next(f for f in body["fields"] if f["key"] == "demo_at")
        assert date_field["hint"], "日期列应带 hint（F1 术语自解释）"

    def test_meta_unknown_code_404(self, api):
        r = api.get("/api/v1/ledger/meta/ledger_nope")
        assert r.status_code == 404
        assert r.json()["code"] == "LEDGER_SPEC_NOT_FOUND"

    def test_meta_requires_login(self, api):
        api.headers.pop("Authorization", None)
        r = api.get(f"/api/v1/ledger/meta/{DEMO_SPEC.code}")
        assert r.status_code == 401

    def test_meta_without_page_permission_403(self, api, demo_db):
        """看不到该台账页面的人拿不到字段定义（避免越权信息泄露），统一 403。"""
        from app.core.security import create_access_token
        from app.modules.ledger import REGISTRY

        plain_user = SysUser(username="ledger_nobody", display_name="无权限", password_hash="x", is_admin=False, status=1)
        demo_db.add(plain_user)
        demo_db.commit()
        REGISTRY[DEMO_SPEC.code] = DEMO_SPEC
        api.headers.update({"Authorization": f"Bearer {create_access_token(str(plain_user.id))}"})
        r = api.get(f"/api/v1/ledger/meta/{DEMO_SPEC.code}")
        assert r.status_code == 403, r.text
        REGISTRY.pop(DEMO_SPEC.code, None)

    def test_specs_catalog(self, api):
        from app.modules.ledger import REGISTRY

        REGISTRY[DEMO_SPEC.code] = DEMO_SPEC
        try:
            r = api.get("/api/v1/ledger/specs")
            assert r.status_code == 200, r.text
            body = r.json()
            assert "items" in body and "total" in body
            codes = {i["code"] for i in body["items"]}
            assert DEMO_SPEC.code in codes
        finally:
            REGISTRY.pop(DEMO_SPEC.code, None)


# ====================================================================== 10. 导入/导出骨架契约（S1-c）
class TestImportExportSkeleton:
    def test_template_endpoint_registered_before_id(self, api):
        """`GET {base}/template` 必须命中模板接口，**不能被 `{row_id}` 抢占**（回归 422）。

        骨架期模板已可用（表头取自 spec，与导出同源）→ 断言真的是 xlsx。
        """
        r = api.get(f"/api/v1/ledger/demo/template")
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        assert r.headers["content-type"].startswith("application/vnd.openxmlformats"), r.headers["content-type"]
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(r.content))
        header = [c.value for c in wb.worksheets[0][1]]
        # 表头来自 spec 的 label（可导入字段，必填带 *），派生列不出现
        assert "主题*" in header and "下发时间*" in header
        assert "关联任务名称" not in header, "派生列不该出现在导入模板里"
        # 「填写说明」sheet 存在（docs/23 §5.3）
        assert "填写说明" in wb.sheetnames

    def test_export_route_reachable_not_shadowed(self, api):
        """导出接口**已注册且顺序正确**（不被 `{row_id}` 抢占），S1-c 已实现 → 返回真 xlsx。

        关键区分：**422 才是"被 {row_id} 抢占"的症状**（`int("export")` 解析失败）；
        200 + xlsx 说明路由命中正确、引擎可用。
        """
        r = api.get("/api/v1/ledger/demo/export")
        assert r.status_code == 200, f"{r.status_code}: {r.text}"
        assert r.headers["content-type"].startswith("application/vnd.openxmlformats"), r.headers["content-type"]
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(r.content))
        header = [c.value for c in wb.worksheets[0][1]]
        assert header == [f.label for f in DEMO_SPEC.exportable_fields]
        assert wb.worksheets[0].freeze_panes == "A2"

    def test_import_route_reachable_not_shadowed(self, api):
        """`POST {base}/import` 同样不能被 `{row_id}` 抢占（POST /demo/import 不是 /demo/{id}）。

        S1-c 已实现：**缺必填列 → 422**（在 open 阶段拦，不进队列）；坏文件同理。
        """
        r = api.post("/api/v1/ledger/demo/import", files={"file": ("a.xlsx", b"x", "application/octet-stream")})
        # 404/501/422 都说明路由命中正确（"被 {row_id} 抢占"会报 int 解析失败的 422，
        # 这里额外断言错误体里没有 "row_id"/"path" 的解析错误）
        assert r.status_code in (422, 501), f"{r.status_code}: {r.text}"
        body = r.json()
        assert "row_id" not in str(body.get("detail") or "").lower()

    def test_task_options_route_not_shadowed(self, api):
        """`GET {base}/task-options` 不被 `{row_id}` 抢占（否则 422）。"""
        r = api.get("/api/v1/ledger/demo/task-options")
        # 有 task_link → 路由存在；返回 200（空候选池）或 200 结构
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        assert "items" in r.json()

    def test_bulk_link_route_not_shadowed(self, api):
        """`POST {base}/bulk-link` 不被 `{row_id}` 抢占（否则 422 且提示 int 解析失败）。"""
        r = api.post("/api/v1/ledger/demo/bulk-link", json={"ids": [], "task_id": 1})
        assert r.status_code == 200, f"{r.status_code} {r.text}"
        assert r.json()["succeeded"] == []

    def test_export_limits(self):
        from app.modules.ledger import excel
        from app.modules.ledger import constants
        from app.modules.ledger.spec import LedgerSpec

        spec = LedgerSpec(
            code="ledger_x",
            title="X",
            model=DemoLedger,
            page_key="x",
            route_path="/x",
            fields=(DEMO_SPEC.fields[0],),
        )
        from app.core.errors import AppError

        with pytest.raises(AppError) as ei:
            excel.export_rows(spec, [{}] * (constants.EXPORT_MAX_ROWS + 1), link_column=None)
        assert ei.value.code == "EXPORT_TOO_LARGE"
        assert ei.value.status_code == 422
        # 未超限 → 正常产出 xlsx（S1-c 已实现，不再是 501 骨架）
        assert excel.export_rows(spec, [{}] * 10, link_column=None)[:2] == b"PK"

    def test_import_adapter_biz_type_and_action(self):
        """S1-c 接入 importer 时要用的两行契约：`biz_type` 与 `action_code`。"""
        from app.modules.ledger.import_adapter import build_ledger_adapter

        ad = build_ledger_adapter(DEMO_SPEC)
        assert ad.biz_type == "ledger_demo"
        assert ad.action_code == "ledger_demo:import"
        # 表头 = 可导入字段的 label（与导出同源）
        assert "主题*" in ad.header_titles()
        assert "关联任务名称" not in ad.header_titles()

    def test_import_adapter_returns_error_not_raises(self):
        """S1-c 实现后：脏行**返回 `{"ok": False, "error": ...}`，绝不抛异常**。

        `importer._run_claimed` 靠返回值继续下一行；抛异常会把整份导入判失败。
        """
        from app.modules.ledger.import_adapter import build_ledger_adapter

        ad = build_ledger_adapter(DEMO_SPEC)
        res = ad.parse_row(None, (), {}, None)
        assert set(res) == {"ok", "error"}
        assert res["ok"] is False and res["error"]

    def test_ledger_adapter_satisfies_importer_protocol(self):
        """**跨模块接口对齐**（S1-b ↔ S1-c）：`LedgerImportAdapter` 必须满足
        `importer.adapters.ImportAdapter` 的结构化协议，S1-c 才能一行 `register_adapter` 接入。

        回归背景：两个子任务并行开发，"我以为的协议"和"他写的协议"很容易错位；
        用 `runtime_checkable` 的 `isinstance` 钉死成员（biz_type / action_code / open / iter_rows / parse_row）。
        """
        from app.modules.importer.adapters import ImportAdapter, register_adapter
        from app.modules.ledger.import_adapter import build_ledger_adapter

        ad = build_ledger_adapter(DEMO_SPEC)
        assert isinstance(ad, ImportAdapter), "LedgerImportAdapter 不满足 importer 的 ImportAdapter 协议"
        assert ad.biz_type == ad.spec.code  # biz_type == spec.code（与 import_job.biz_type 口径一致）
        assert ad.action_code == f"{ad.spec.code}:import"

        # 真实注册一次（模拟 S1-c 的接入方式），然后还原，避免污染其它用例。
        # ⚠️ `register_adapter` 会同时改 ADAPTERS / BIZ_ACTION / SUPPORTED_BIZ_TYPES 三个模块级容器，
        # 还原时**三个都要还原**，且 BIZ_ACTION 必须先 clear 再 update（直接 update 会留下新 key）。
        # 漏还原会让 `test_importer_adapters.TestRegistry::test_biz_action_map_matches`
        # 在按文件顺序执行时看到凭空多出来的 `ledger_demo`（真实发生过）。
        import app.modules.importer.adapters as imp_adapters

        before_adapters = dict(imp_adapters.ADAPTERS)
        before_action = dict(imp_adapters.BIZ_ACTION)
        before_supported = tuple(imp_adapters.SUPPORTED_BIZ_TYPES)
        try:
            register_adapter(ad)
            assert imp_adapters.get_adapter(ad.biz_type) is ad
            assert imp_adapters.action_code_for(ad.biz_type) == ad.action_code
        finally:
            imp_adapters.ADAPTERS.clear()
            imp_adapters.ADAPTERS.update(before_adapters)
            imp_adapters.BIZ_ACTION.clear()
            imp_adapters.BIZ_ACTION.update(before_action)
            imp_adapters.SUPPORTED_BIZ_TYPES = before_supported

    def test_build_adapters_covers_all_specs(self):
        """`build_adapters()` 为每张台账生成 `biz_type → adapter`（S1-c 接 ADAPTERS 时直接消费）。"""
        from app.modules.ledger import SPECS
        from app.modules.ledger.import_adapter import build_adapters

        table = build_adapters()
        assert set(table) == {s.code for s in SPECS}
        for code, ad in table.items():
            assert ad.biz_type == code
            assert ad.action_code == f"{code}:import"


# ====================================================================== 11. 路由表一致性（全局）
class TestRouterTable:
    def test_no_duplicate_path_method_pairs(self):
        """同一个 (method, path) 不能注册两次（FastAPI 会静默只生效第一个）。"""
        from app.main import app

        seen: dict[tuple[str, str], int] = {}
        for route in app.routes:
            methods = getattr(route, "methods", None) or set()
            path = getattr(route, "path", "")
            for m in methods:
                if m in ("HEAD", "OPTIONS"):
                    continue
                key = (m, path)
                seen[key] = seen.get(key, 0) + 1
        dup = {k: v for k, v in seen.items() if v > 1}
        assert not dup, f"重复注册的路由：{dup}"

    def test_ledger_router_mounted_in_app(self):
        """`app/modules/registry.py` 已注册 ledger（框架接线完成的证据）。"""
        from app.main import app

        paths = [getattr(r, "path", "") for r in app.routes]
        assert "/api/v1/ledger/meta/{code}" in paths
        assert "/api/v1/ledger/specs" in paths
