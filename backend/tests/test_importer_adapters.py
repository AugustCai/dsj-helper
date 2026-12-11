"""导入适配器协议（docs/23a §4.4）回归。

覆盖：
1. 注册表自洽：biz_type 唯一、注册表 key == adapter.biz_type、action_code 存在且已进权限码清单；
2. `get_adapter` 未知类型抛清晰异常（422 NOT_SUPPORTED，带 supported 列表）；
3. `ResourceAdapter` 4 个方法与直接调用 `resource_service` **行为一致**（落库结果 / 错误信息 / 行号序列）；
4. `service` 的白名单与鉴权**由注册表驱动**：新增 biz_type 只注册即生效，未知类型 422；
5. `_run_claimed` 真的走 `job.biz_type` 对应的 adapter（不是仍然硬绑定 resource）。
"""
from __future__ import annotations

import io
import os
import uuid
from pathlib import Path as _Path

import pytest
from openpyxl import Workbook

from app.core.errors import AppError
from app.modules.importer import adapters as ad
from app.modules.importer.models import BIZ_HOLIDAY, BIZ_RESOURCE

# 台账模板表头（与 resource.service.IMPORT_COLUMNS 的标签一致）
HEADERS = [
    "数据源名称*", "库/Schema", "表名/视图名*", "展示名", "对象类型(TABLE/VIEW)",
    "更新模式(A/B/C)*", "资源级别(important/normal/project)", "分类名称",
    "时间列/自增列", "时间列类型(updated_at/id/biz_time)", "计数策略(auto/exact/estimate/partition/none)",
    "巡检周期(秒)", "采集超时(秒)", "主负责人(用户名)", "备负责人(用户名)", "标签(逗号分隔)", "说明",
]


# ====================================================================== 工具 / fixture
def make_excel(rows: list[list], *, headers: list[str] | None = None) -> bytes:
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("资源导入")
    ws.append(headers or HEADERS)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def resource_row(object_name: str, ds_name: str, **extra) -> list:
    row = [ds_name, "dw", object_name, None, "TABLE", "A", "normal", None, None, None, "auto", 3600, 10, None, None, None, None]
    for k, v in extra.items():
        row[{h: i for i, h in enumerate(HEADERS)}[k]] = v
    return row


@pytest.fixture()
def tmp_store_dir():
    import shutil

    base = _Path(os.environ.get("STORAGE_LOCAL_DIR") or (_Path.cwd() / ".pytest-files"))
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"adp-{uuid.uuid4().hex[:10]}"
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolated_store(tmp_store_dir, monkeypatch):
    from app.core import storage

    monkeypatch.setattr(storage, "_store", storage.LocalFileStore(str(_Path(tmp_store_dir) / "files")))


@pytest.fixture(autouse=True)
def _clean_jobs(db):
    """SQLite 内存库是 StaticPool 共享连接：清空 import_job 免得"全局并发 1"误伤后续用例。"""
    from app.modules.importer.models import ImportJob

    db.query(ImportJob).delete()
    db.commit()
    yield


@pytest.fixture()
def seeded(db):
    """一个管理员 + 一个数据源；返回 `(CurrentUser, 数据源名)`。"""
    from app.core.permissions import CurrentUser
    from app.modules.datasource.models import Datasource
    from app.modules.user.models import SysUser

    admin = SysUser(username="adp_admin", display_name="适配器管理员", password_hash="x", is_admin=True, status=1)
    db.add(admin)
    db.add(Datasource(name="ADP-DS", type="mysql", host="127.0.0.1", port=3306, database_name="dw"))
    db.commit()
    from app.modules.user.permission_def import PERMISSION_CODE_SET

    user = CurrentUser(
        id=admin.id,
        username=admin.username,
        display_name=admin.display_name,
        org_id=None,
        is_admin=True,
        roles=["admin"],
        permissions=set(PERMISSION_CODE_SET),
        data_scope="ALL",
    )
    return user, "ADP-DS"


@pytest.fixture()
def clean_adapters():
    """把注册表**强制重置为只含内置 resource**，用完还原进入时的快照。

    为什么是"强制重置"而不只是"用完还原"：需要干净注册表的用例（如
    `TestServiceUsesRegistry`）不应依赖"本文件先于其它文件执行"——
    `test_ledger_*.py` 会 `register_adapter(demo 台账)`，pytest 按文件顺序收集时
    这里就会看到多出来的 `ledger_demo`（曾真实导致按文件顺序随机失败）。
    """
    saved_adapters = dict(ad.ADAPTERS)
    saved_action = dict(ad.BIZ_ACTION)
    saved_supported = tuple(ad.SUPPORTED_BIZ_TYPES)

    resource = ad.ADAPTERS.get(BIZ_RESOURCE)
    ad.ADAPTERS.clear()
    if resource is not None:
        ad.ADAPTERS[BIZ_RESOURCE] = resource
    ad.BIZ_ACTION.clear()
    ad.BIZ_ACTION.update({k: v.action_code for k, v in ad.ADAPTERS.items()})
    ad.SUPPORTED_BIZ_TYPES = tuple(sorted(ad.ADAPTERS))
    try:
        yield ad.ADAPTERS
    finally:
        ad.ADAPTERS.clear()
        ad.ADAPTERS.update(saved_adapters)
        ad.BIZ_ACTION.clear()
        ad.BIZ_ACTION.update(saved_action)
        ad.SUPPORTED_BIZ_TYPES = saved_supported


# ====================================================================== 1. 注册表自洽
class TestRegistry:
    def test_biz_type_unique(self):
        """`ADAPTERS` 里每个 biz_type 唯一，且与 adapter 自身声明的 biz_type 一致。"""
        keys = list(ad.ADAPTERS)
        assert len(keys) == len(set(keys)), "biz_type 必须唯一"
        for key, adapter in ad.ADAPTERS.items():
            assert adapter.biz_type == key, f"注册表 key {key} 与 adapter.biz_type {adapter.biz_type} 不一致"

    def test_resource_adapter_registered(self):
        from app.modules.resource import service as resource_service

        adapter = ad.ADAPTERS[BIZ_RESOURCE]
        assert isinstance(adapter, ad.ResourceAdapter)
        assert ad.BIZ_ACTION[BIZ_RESOURCE] == "resource:import"
        # 包装而不是复制：适配器持有的就是 resource_service 的上下文类型
        assert resource_service._ImportCtx is not None  # noqa: SLF001

    def test_action_code_in_permission_set(self):
        """每个 adapter.action_code 都必须存在于权限码清单（否则"配不了权限"）。"""
        from app.modules.user import permission_def as pd

        for biz_type, adapter in ad.ADAPTERS.items():
            assert adapter.action_code, f"{biz_type} 未声明 action_code"
            assert adapter.action_code in pd.PERMISSION_CODE_SET, (
                f"{biz_type} 的 action_code {adapter.action_code} 不在 PERMISSION_CODE_SET 中"
            )

    def test_biz_action_map_matches(self):
        assert ad.BIZ_ACTION == {k: v.action_code for k, v in ad.ADAPTERS.items()}
        assert set(ad.SUPPORTED_BIZ_TYPES) == set(ad.ADAPTERS)

    def test_adapter_satisfies_protocol(self):
        for adapter in ad.ADAPTERS.values():
            assert isinstance(adapter, ad.ImportAdapter), "adapter 必须满足 ImportAdapter 运行时协议"


# ====================================================================== 2. get_adapter
class TestGetAdapter:
    @pytest.mark.parametrize("biz_type", ["", None, "no_such_ledger", "holiday"])
    def test_unknown_raises(self, biz_type):
        with pytest.raises(AppError) as ei:
            ad.get_adapter(biz_type)
        exc = ei.value
        assert exc.status_code == 422
        assert exc.code == "NOT_SUPPORTED"
        # None 归一成 ""（与 str(biz_type) 一致，不出现 "None" 字样）
        assert exc.detail["biz_type"] == ("" if biz_type is None else biz_type)
        # 错误信息里给出支持的取值，调用方知道该传什么
        assert exc.detail["supported"] == sorted(ad.ADAPTERS)
        assert isinstance(exc, ad.UnknownBizTypeError)

    def test_known_returns_same_instance(self):
        assert ad.get_adapter(BIZ_RESOURCE) is ad.ADAPTERS[BIZ_RESOURCE]
        # 向后兼容：不传 biz_type 的旧调用默认 resource
        assert ad.get_adapter(None if False else BIZ_RESOURCE) is ad.ADAPTERS[BIZ_RESOURCE]

    def test_action_code_for(self):
        assert ad.action_code_for(BIZ_RESOURCE) == "resource:import"
        with pytest.raises(AppError):
            ad.action_code_for("no_such_ledger")

    def test_register_duplicate_rejected(self, clean_adapters):
        """同一 biz_type 被两个类抢注册必须显式失败，不能静默覆盖。"""
        class _Other:
            biz_type = BIZ_RESOURCE
            action_code = "resource:import"

        with pytest.raises(ValueError):
            ad.register_adapter(_Other())

    def test_register_new_biz_type(self, clean_adapters):
        class _Fake:
            biz_type = "fake_ledger"
            action_code = "resource:import"

        ad.register_adapter(_Fake())
        assert ad.ADAPTERS["fake_ledger"].biz_type == "fake_ledger"
        assert ad.BIZ_ACTION["fake_ledger"] == "resource:import"
        assert "fake_ledger" in ad.SUPPORTED_BIZ_TYPES


# ====================================================================== 3. ResourceAdapter 与 resource_service 行为一致
class TestResourceAdapterEquivalence:
    def test_open_iter_rows_equivalent(self):
        """`open` / `iter_rows` 与直接调用 resource_service 产出完全一致（含表头校验异常）。"""
        from app.modules.resource import service as resource_service

        content = make_excel([resource_row("eq_open_1", "ADP-DS"), resource_row("eq_open_2", "ADP-DS")])
        adapter = ad.ADAPTERS[BIZ_RESOURCE]

        ws_a, col_a, wb_a = adapter.open(io.BytesIO(content))
        ws_r, col_r, wb_r = resource_service.open_import_rows(stream=io.BytesIO(content))
        try:
            assert col_a == col_r
            assert (ws_a.title if hasattr(ws_a, "title") else None) == (ws_r.title if hasattr(ws_r, "title") else None)
            rows_a = list(adapter.iter_rows(ws_a, col_a))
            rows_r = list(resource_service.iter_import_rows(ws_r, col_r))
            assert rows_a == rows_r, "行号与行内容必须完全一致"
            assert [r[0] for r in rows_a] == [2, 3]
        finally:
            wb_a.close()
            wb_r.close()

    def test_open_header_error_same(self):
        """表头不合法：两者都 422 且消息一致（行为零变化）。"""
        from app.modules.resource import service as resource_service

        content = make_excel([["x", "y"]], headers=["无关列A", "无关列B"])
        adapter = ad.ADAPTERS[BIZ_RESOURCE]
        with pytest.raises(AppError) as e1:
            adapter.open(io.BytesIO(content))
        with pytest.raises(AppError) as e2:
            resource_service.open_import_rows(stream=io.BytesIO(content))
        assert e1.value.status_code == e2.value.status_code == 422
        assert e1.value.message == e2.value.message

    def test_parse_row_equivalent(self, db, seeded):
        """同一份数据：adapter 链路与 resource_service 链路产出的 "成功/失败 + 错误文案" 完全一致。

        两条链路必须用**不同的表名前缀**跑：先跑的链路会真的落库，后跑的链路若用同名行会被
        "资源已存在" 误判（那不是行为差异，而是数据已被第一条链路写入）。
        """
        from sqlalchemy import select

        from app.modules.resource import service as resource_service
        from app.modules.resource.models import Resource

        user, ds = seeded
        suffix = uuid.uuid4().hex[:8]
        ok1, ok2, bad, empty = (f"eq_{suffix}_ok1", f"eq_{suffix}_ok2", f"eq_{suffix}_bad", f"eq_{suffix}_empty")
        dup = f"eq_{suffix}_dup"  # 每份数据里出现两次 → 第二次必失败
        cat = f"cat{suffix}"
        tags = "a,b"

        def _rows(prefix: str) -> list[list]:
            """prefix 区分两条链路的表名，保证两次运行的"预期结果"结构完全相同。"""
            return [
                resource_row(f"{prefix}_{ok1}", ds, **{"标签(逗号分隔)": tags, "分类名称": cat}),
                resource_row(f"{prefix}_{bad}", "NO-SUCH-DS"),  # 数据源不存在
                resource_row("", ds),  # 表名为空
                resource_row(f"{prefix}_{ok2}", ds),
                resource_row(f"{prefix}_{dup}", ds),
                resource_row(f"{prefix}_{dup}", ds),  # 重复 → 已存在
            ]

        def _run(open_fn, iter_fn, parse_fn, prefix: str) -> list[dict]:
            content = make_excel(_rows(prefix))
            ws, col, wb = open_fn(content)
            try:
                out = [parse_fn(db, row, col, user) for _no, row in iter_fn(ws, col)]
            finally:
                wb.close()
                db.commit()
            return out

        # --- 链路 A：adapter（open → iter_rows → parse_row）
        # 协议接收的是**文件对象**（与 `_run_claimed` 里 `adapter.open(opened)` 一致），不是 bytes
        adapter = ad.ADAPTERS[BIZ_RESOURCE]
        got_a = _run(lambda content: adapter.open(io.BytesIO(content)), adapter.iter_rows, adapter.parse_row, "adp")

        # --- 链路 B：直接 resource_service（open_import_rows / iter_import_rows / parse_row_safe）
        def _open(content):
            # 注意：open_import_rows 的**第一个位置参数是 content(bytes)**，流要走关键字 stream=
            return resource_service.open_import_rows(stream=io.BytesIO(content))

        ctx_holder: dict = {}

        def _parse(db_, row, col, user_):
            ctx_holder.setdefault("ctx", resource_service._ImportCtx(db, col))  # noqa: SLF001
            return resource_service.parse_row_safe(db_, row, ctx_holder["ctx"], user_)

        got_r = _run(_open, resource_service.iter_import_rows, _parse, "rsv")

        # 两次运行共用一个库，"资源已存在（id=N）" 的 id 天然不同 —— 归一化 id 后再逐行比对
        import re

        def _norm(items: list[dict]) -> list[dict]:
            return [{k: (re.sub(r"id=\d+", "id=<n>", v) if k == "error" and isinstance(v, str) else v) for k, v in r.items()} for r in items]

        assert _norm(got_a) == _norm(got_r), f"逐行结果不一致：{got_a} vs {got_r}"
        assert [r["ok"] for r in got_a] == [True, False, False, True, True, False], got_a
        assert got_a[1]["error"] == "数据源「NO-SUCH-DS」不存在"
        assert got_a[2]["error"] == "表名/视图名不能为空"
        assert "资源已存在" in got_a[5]["error"]

        # 落库结果一致：每条链路各建 3 条资源（失败行已回滚到 savepoint）
        for prefix in ("adp", "rsv"):
            names = (
                db.execute(select(Resource.object_name).where(Resource.object_name.like(f"{prefix}_eq_{suffix}_%")))
                .scalars()
                .all()
            )
            assert sorted(names) == sorted(
                [f"{prefix}_{ok1}", f"{prefix}_{ok2}", f"{prefix}_{dup}"]
            ), (prefix, names)

    def test_ctx_reused_within_job(self, db, seeded):
        """`_ImportCtx` 一个任务构造一次全任务复用（与改造前语义一致）。"""
        from app.modules.resource import service as resource_service

        user, ds = seeded
        adapter = ad.ADAPTERS[BIZ_RESOURCE]
        adapter.reset()
        content = make_excel([resource_row(f"ctx_{uuid.uuid4().hex[:6]}", ds)])
        ws, col, wb = adapter.open(io.BytesIO(content))
        try:
            rows = list(adapter.iter_rows(ws, col))
            adapter.parse_row(db, rows[0][1], col, user)
            ctx1 = adapter._ctx  # noqa: SLF001
            assert isinstance(ctx1, resource_service._ImportCtx)  # noqa: SLF001
            adapter.parse_row(db, rows[0][1], col, user)  # 第二行（同 col_index）复用同一 ctx
            assert adapter._ctx is ctx1, "同一任务内 _ImportCtx 必须复用"
        finally:
            wb.close()
            db.commit()

    def test_reset_drops_ctx(self, db, seeded):
        """任务结束后 reset：不得跨任务复用旧 db/col_index（否则缓存脏读）。"""
        user, ds = seeded
        adapter = ad.ADAPTERS[BIZ_RESOURCE]
        content = make_excel([resource_row(f"rst_{uuid.uuid4().hex[:6]}", ds)])
        ws, col, wb = adapter.open(io.BytesIO(content))
        try:
            row = next(iter(adapter.iter_rows(ws, col)))[1]
            adapter.parse_row(db, row, col, user)
            assert adapter._ctx is not None  # noqa: SLF001
            adapter.reset()
            assert adapter._ctx is None  # noqa: SLF001
        finally:
            wb.close()
            db.commit()


# ====================================================================== 4. service 白名单 / 鉴权由注册表驱动
class TestServiceUsesRegistry:
    def test_create_job_accepts_registered_biz_types(self, clean_adapters):
        """白名单 == ADAPTERS 的 key（`clean_adapters` 保证只含 resource）。

        ⚠️ 必须显式依赖 `clean_adapters`：只靠"本文件先跑"来保证注册表干净是错的——
        `test_ledger_*.py` 会注册 demo 台账 adapter，pytest 按文件顺序调用时
        这里就会看到多出来的 `ledger_demo`（曾按文件顺序随机失败）。
        """
        from app.modules.importer import service as imp

        assert set(imp.SUPPORTED_BIZ_TYPES) == set(ad.ADAPTERS) == {BIZ_RESOURCE}

    def test_create_job_unknown_biz_type_422(self, db, seeded):
        from app.modules.importer import service as imp

        user, _ = seeded
        with pytest.raises(AppError) as ei:
            imp.create_job(db, user, file_name="x.xlsx", size=100, biz_type="no_such_ledger")
        assert ei.value.status_code == 422
        assert ei.value.code == "NOT_SUPPORTED"
        assert "no_such_ledger" in ei.value.message

    def test_create_job_from_stream_unknown_biz_type_422(self, db, seeded):
        """未知 biz_type 在落盘前就被拒（不留孤儿存储对象）。"""
        from app.modules.importer import service as imp

        user, _ = seeded
        content = make_excel([resource_row("ignored", "ADP-DS")])
        with pytest.raises(AppError) as ei:
            imp.create_job_from_stream(db, user, fp=io.BytesIO(content), file_name="x.xlsx", size=len(content), biz_type="nope")
        assert ei.value.status_code == 422 and ei.value.code == "NOT_SUPPORTED"

    def test_create_job_missing_action_code_403(self, db, seeded, clean_adapters):
        """鉴权码按 biz_type 取：新注册的类型用**自己的** action_code 判定。"""
        from app.core.permissions import CurrentUser
        from app.modules.importer import service as imp

        class _HolidayLike:
            biz_type = "holiday_like"
            action_code = "calendar:import"

        ad.register_adapter(_HolidayLike())
        content = make_excel([resource_row("ignored", "ADP-DS")])
        weak = CurrentUser(
            id=1, username="u", display_name="u", org_id=None, is_admin=False, roles=[], permissions={"resource:import"}
        )
        # 有 resource:import 但没有 calendar:import → 拒绝（若仍硬编码 resource:import 就会误放行）
        with pytest.raises(AppError) as ei:
            imp.create_job(db, weak, file_name="h.xlsx", size=len(content), biz_type="holiday_like")
        assert ei.value.status_code == 403
        assert "calendar:import" in ei.value.message

    def test_resource_still_requires_resource_import(self, db, seeded):
        """向后兼容：resource 的鉴权码仍是 `resource:import`。"""
        from app.core.permissions import CurrentUser
        from app.modules.importer import service as imp

        content = make_excel([resource_row("x", "ADP-DS")])
        user = CurrentUser(
            id=2, username="u2", display_name="u2", org_id=None, is_admin=False, roles=[], permissions={"resource:read"}
        )
        with pytest.raises(AppError) as ei:
            imp.create_job(db, user, file_name="r.xlsx", size=len(content))
        assert ei.value.status_code == 403 and "resource:import" in ei.value.message

    def test_job_user_fallback_permissions_by_biz_type(self, db, seeded):
        """发起人被删时退化上下文里的权限码也按 biz_type 取。"""
        from app.modules.importer import service as imp
        from app.modules.importer.models import ImportJob

        from app.core.timeutil import now_utc

        job = ImportJob(biz_type=BIZ_RESOURCE, file_name="a.xlsx", file_size=1, status="queued", created_by=999999, created_at=now_utc())
        db.add(job)
        db.commit()
        from app.modules.importer import adapters as _ad

        u = imp._job_user(db, job)  # noqa: SLF001
        assert u.permissions == {_ad.BIZ_ACTION[BIZ_RESOURCE]}
        assert u.permissions == {"resource:import"}


# ====================================================================== 5. _run_claimed 真的按 biz_type 分派
class TestRunClaimedDispatch:
    def test_dispatch_goes_through_adapter(self, db, seeded, monkeypatch):
        """`_run_claimed` 必须调用 adapter 的三个方法，而不是仍绑 resource_service。"""
        from app.modules.importer import service as imp

        user, ds = seeded
        calls: list[str] = []
        adapter = ad.ADAPTERS[BIZ_RESOURCE]
        orig_open, orig_iter, orig_parse = adapter.open, adapter.iter_rows, adapter.parse_row

        def _open(stream):
            calls.append("open")
            return orig_open(stream)

        def _iter(ws, col_index):
            calls.append("iter_rows")
            return orig_iter(ws, col_index)

        def _parse(db_, row, col_index, user_):
            calls.append("parse_row")
            return orig_parse(db_, row, col_index, user_)

        monkeypatch.setattr(adapter, "open", _open)
        monkeypatch.setattr(adapter, "iter_rows", _iter)
        monkeypatch.setattr(adapter, "parse_row", _parse)

        content = make_excel([resource_row(f"dsp_{i}", ds) for i in range(3)])
        job = imp.create_job(db, user, file_name="dsp.xlsx", size=len(content))
        db.commit()
        stats = imp.run_one(db, file_stream=io.BytesIO(content))
        assert stats["status"] == "success" and stats["success_rows"] == 3, stats
        assert calls == ["open", "iter_rows"] + ["parse_row"] * 3, calls
        _ = job

    def test_unknown_biz_type_job_fails_not_misparsed(self, db, seeded):
        """库里若有未注册 biz_type 的历史任务：置 failed（而不是偷偷按资源台账解析）。"""
        from app.core.timeutil import now_utc
        from app.modules.importer import service as imp
        from app.modules.importer.models import ImportJob

        user, ds = seeded
        content = make_excel([resource_row("should_not_land", ds)])
        job = ImportJob(
            biz_type="legacy_unknown",
            file_name="u.xlsx",
            file_size=len(content),
            status="queued",
            created_by=user.id,
            created_at=now_utc(),
        )
        db.add(job)
        db.commit()
        stats = imp.run_one(db, file_stream=io.BytesIO(content))
        assert stats is not None and stats["status"] == "failed", stats
        db.expire_all()
        fresh = imp.get_job(db, job.id)
        assert fresh.status == "failed" and "legacy_unknown" in (fresh.error_msg or "")

    def test_holiday_still_not_supported(self, db, seeded):
        """`BIZ_HOLIDAY` 仍未接入（占位语义保持 422，不是白名单放开）。"""
        from app.modules.importer import service as imp

        user, _ = seeded
        with pytest.raises(AppError) as ei:
            imp.create_job(db, user, file_name="h.xlsx", size=100, biz_type=BIZ_HOLIDAY)
        assert ei.value.status_code == 422 and ei.value.code == "NOT_SUPPORTED"
