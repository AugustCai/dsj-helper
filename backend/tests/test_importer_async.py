"""异步导入 + 流式上传回归（docs/10 §14、AGENTS.md §5 规则 15）。

覆盖：
1. 创建任务 → queued；手动 `run_one` 消费 → success，成功/失败行数正确；
2. 超过 `MAX_IMPORT_BYTES` → 413；
3. 已有 running 任务再提交 → 429 `IMPORT_BUSY`；
4. 失败行明细可下载（Excel 内容可解析）；
5. **逐行改造回归**：现有 200 行 Excel 导入仍成功（`/resources/import` 同步接口）；
6. `openpyxl(read_only=True)` 逐行迭代：不得 `list(iter_rows())`；内存占用不随行数线性增长；
7. `put_stream` 1MB 分块、不整体读内存；保留旧 `put(data: bytes)`；
8. 取消：queued 立即取消，running 在批边界退出。
"""
from __future__ import annotations

import io
import os
import tracemalloc
import uuid
from pathlib import Path as _Path

import pytest
from openpyxl import Workbook

# 本文件的用例共享同一 SQLite 连接（StaticPool）且提交可见 → 全局"并发 1"守卫对残留状态敏感，
# 用 autouse fixture `_clean_jobs` 在每个用例开头清空 import_job 保证隔离。

# 台账模板表头（与 resource.service.IMPORT_COLUMNS 的标签一致）
HEADERS = [
    "数据源名称*", "库/Schema", "表名/视图名*", "展示名", "对象类型(TABLE/VIEW)",
    "更新模式(A/B/C)*", "资源级别(important/normal/project)", "分类名称",
    "时间列/自增列", "时间列类型(updated_at/id/biz_time)", "计数策略(auto/exact/estimate/partition/none)",
    "巡检周期(秒)", "采集超时(秒)", "主负责人(用户名)", "备负责人(用户名)", "标签(逗号分隔)", "说明",
]


# ====================================================================== 工具
def make_excel(rows: list[list], *, headers: list[str] | None = None) -> bytes:
    """生成台账 Excel（表头 + 数据行）。"""
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("资源导入")
    ws.append(headers or HEADERS)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _uniq(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


@pytest.fixture()
def tmp_store_dir():
    """独立的临时存储目录。

    不用 pytest 的 `tmp_path`，也不用 `tempfile.mkdtemp()`：在受限沙箱（DSH workspace-write）下
    它们新建的一级目录 `listdir/mkdir` 会被拒（WinError 5），而 `STORAGE_LOCAL_DIR`（由运行命令显式
    设置、已存在）下的子目录可正常读写。因此在该目录下建唯一子目录，用完即删。
    """
    import shutil
    import uuid
    from pathlib import Path

    base = Path(os.environ.get("STORAGE_LOCAL_DIR") or (Path.cwd() / ".pytest-files"))
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"imp-{uuid.uuid4().hex[:10]}"
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolated_store(tmp_store_dir, monkeypatch):
    """每个用例独立的本地存储目录（失败明细/临时文件互不干扰，也不污染仓库）。"""
    from app.core import storage

    monkeypatch.setattr(storage, "_store", storage.LocalFileStore(str(_Path(tmp_store_dir) / "files")))


@pytest.fixture(autouse=True)
def _clean_jobs(db):
    """每个用例开头清空 import_job：SQLite 内存库是 StaticPool 共享连接，
    `db` fixture 的提交会把记录留在库里，**全局并发 1** 会让下一个用例的提交被 429 误伤。
    """
    from app.modules.importer.models import ImportJob

    db.query(ImportJob).delete()
    db.commit()
    yield


def resource_row(object_name: str, ds_name: str, **extra) -> list:
    row = [ds_name, "dw", object_name, None, "TABLE", "A", "normal", None, None, None, "auto", 3600, 10, None, None, None, None]
    for k, v in extra.items():
        idx = {h: i for i, h in enumerate(HEADERS)}[k]
        row[idx] = v
    return row


@pytest.fixture()
def seeded(db):
    """建一个管理员 + 一个数据源，返回 (user, datasource_name)。"""
    from app.modules.datasource.models import Datasource
    from app.modules.user.models import SysUser

    admin = SysUser(username="imp_admin", display_name="导入管理员", password_hash="x", is_admin=True, status=1)
    db.add(admin)
    ds = Datasource(name="IMP-DS", type="mysql", host="127.0.0.1", port=3306, database_name="dw")
    db.add(ds)
    db.commit()
    from app.core.permissions import CurrentUser

    user = CurrentUser(
        id=admin.id,
        username=admin.username,
        display_name=admin.display_name,
        org_id=None,
        is_admin=True,
        roles=["admin"],
        permissions={"resource:import", "resource:write"},
        data_scope="ALL",
    )
    return user, "IMP-DS"


@pytest.fixture()
def api(db, seeded):
    """TestClient + login（SQLite 会话）。

    importer 路由由 `app/modules/registry.py` 注册（root 维护）；本测试**自包含地挂载一次**
    （registry 已注册过则跳过），既不依赖注册顺序，也顺带验证「router 可被 include」。
    """
    from fastapi.testclient import TestClient

    from app.db.session import get_db
    from app.main import app
    from app.modules.importer.router import router as importer_router

    if not any(getattr(r, "path", "") == "/api/v1/imports" for r in app.routes):
        app.include_router(importer_router, prefix="/api/v1", tags=["importer"])

    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as client:
        from app.core.security import create_access_token

        user, _ = seeded
        client.headers.update({"Authorization": f"Bearer {create_access_token(str(user.id))}"})
        yield client
    app.dependency_overrides.clear()


def upload_file(client, data: bytes, name: str = "res.xlsx"):
    return client.post(
        "/api/v1/imports/resources",
        files={"file": (name, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )


# ====================================================================== 1. 异步主流程
class TestAsyncImportFlow:
    def test_create_job_is_queued(self, db, seeded):
        """create_job 只建 queued 记录，**不在请求里解析**（API 立即返回，docs/10 §14）。"""
        from app.modules.importer import service as imp

        user, _ = seeded
        content = make_excel([resource_row(f"t_q_{i}", "IMP-DS") for i in range(5)])
        job = imp.create_job(db, user, file_name="res.xlsx", size=len(content))
        db.commit()
        assert job.id and job.status == "queued"
        assert job.processed_rows == 0 and job.success_rows == 0 and job.total_rows == 0
        assert job.created_by == user.id and job.created_at is not None
        # 解析尚未发生：没有任何资源被建
        from sqlalchemy import func, select

        from app.modules.resource.models import Resource

        n = db.execute(select(func.count()).select_from(Resource).where(Resource.object_name.like("t_q_%"))).scalar()
        assert n == 0

    def test_http_upload_returns_202_queued(self, api, db, seeded):
        """HTTP 上传：202 + `{import_job_id,status:'queued'}`，请求内不解析。"""
        from sqlalchemy import func, select

        from app.modules.resource.models import Resource

        data = make_excel([resource_row(f"t_h_{i}", "IMP-DS") for i in range(5)])
        r = upload_file(api, data)
        assert r.status_code == 202, r.text
        body = r.json()
        assert body["status"] == "queued" and body["import_job_id"]
        assert body["file_size"] == len(data), "流式落盘后的字节数应与上传一致"
        got = api.get(f"/api/v1/imports/{body['import_job_id']}")
        assert got.status_code == 200 and got.json()["status"] == "queued"
        n = db.execute(select(func.count()).select_from(Resource).where(Resource.object_name.like("t_h_%"))).scalar()
        assert n == 0, "API 阶段不得解析（解析只由 worker 做）"

    def test_run_one_consumes_and_counts(self, db, seeded):
        """手动调用 run_one 消费 → success，success/failed 行数正确。"""
        from app.modules.importer import service as imp
        from app.modules.resource import service as resource_service

        user, _ds = seeded
        suffix = _uniq("t_ok")
        content = make_excel(
            [
                resource_row(f"{suffix}_1", "IMP-DS"),
                resource_row("t_bad_1", "NO-SUCH-DS"),  # 数据源不存在 → 失败
                resource_row(f"{suffix}_2", "IMP-DS"),
                resource_row("", "IMP-DS"),  # 表名为空 → 失败
                resource_row(f"{suffix}_3", "IMP-DS"),
            ]
        )
        job = imp.create_job(db, user, file_name="ok.xlsx", size=len(content), file_key="ignored")
        db.commit()
        assert job.status == "queued"

        stats = imp.run_one(db, file_stream=io.BytesIO(content))
        assert stats is not None, "应消费到一条 queued 任务"
        assert stats["job_id"] == job.id
        assert stats["status"] == "success", stats
        assert stats["success_rows"] == 3
        assert stats["failed_rows"] == 2
        assert stats["processed_rows"] == 5

        db.expire_all()
        fresh = imp.get_job(db, job.id)
        assert fresh.status == "success"
        assert fresh.success_rows == 3 and fresh.failed_rows == 2 and fresh.processed_rows == 5
        assert fresh.finished_at is not None and fresh.started_at is not None
        assert fresh.result_file_key, "有失败行时必须生成失败明细文件"
        # 真实落库了 3 条资源
        assert resource_service.list_resources(db, user, keyword=suffix, page=1, page_size=50)[1] == 3

    def test_run_one_returns_none_when_empty(self, db, seeded):
        from app.modules.importer import service as imp

        assert imp.run_one(db) is None

    def test_progress_updated_during_run(self, db, seeded):
        """边跑边更新 processed_rows（不是最后一次性写）：跑到一半时库里已有进度。"""
        from sqlalchemy import select

        from app.modules.importer import service as imp

        user, _ = seeded
        n_rows = 1500  # > PROGRESS_FLUSH_ROWS(500) * 2，保证中途至少 flush 两次
        content = make_excel([resource_row(f"t_prog_{i:04d}", "IMP-DS") for i in range(n_rows)])
        job = imp.create_job(db, user, file_name="p.xlsx", size=len(content))
        db.commit()

        mids: list[int] = []

        def on_tick(stage, payload):
            # 每个 PROGRESS_FLUSH_ROWS 边界之后读一次库里的 processed_rows
            if stage == "row" and payload["processed"] and payload["processed"] % 500 == 0:
                mid = db.execute(select(imp.ImportJob.processed_rows).where(imp.ImportJob.id == job.id)).scalar()
                mids.append(int(mid or 0))

        stats = imp.run_one(db, file_stream=io.BytesIO(content), on_tick=on_tick)
        assert stats["status"] == "success" and stats["processed_rows"] == n_rows
        assert mids, "应当在中途读到进度"
        assert all(m > 0 for m in mids), f"运行中应有非零进度，实际 {mids}"
        # 进度单调不回退，且最终值 == 总行数
        assert mids == sorted(mids)
        assert mids[-1] < n_rows, f"中途进度应小于总数（说明是边跑边写），实际 {mids}"


# ====================================================================== 2. 上限 → 413
class TestUploadLimits:
    def test_over_max_import_bytes_returns_413(self, api, monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(settings, "MAX_IMPORT_BYTES", 1024, raising=False)
        data = make_excel([resource_row("t_big_1", "IMP-DS")])
        assert len(data) > 1024, "测试文件需大于被调小的上限"
        r = upload_file(api, data)
        assert r.status_code == 413, r.text
        body = r.json()
        assert body["code"] == "FILE_TOO_LARGE"
        assert body["detail"]["limit_bytes"] == 1024

    def test_service_level_limit(self, db, seeded):
        """service 层同样拦（不依赖 HTTP 层）。"""
        from app.core.config import settings
        from app.core.errors import AppError
        from app.modules.importer import service as imp

        user, _ = seeded
        old = settings.MAX_IMPORT_BYTES
        try:
            settings.MAX_IMPORT_BYTES = 10
            with pytest.raises(AppError) as ei:
                imp.create_job(db, user, file_name="x.xlsx", size=11)
            assert ei.value.status_code == 413 and ei.value.code == "FILE_TOO_LARGE"
        finally:
            settings.MAX_IMPORT_BYTES = old

    def test_invalid_extension_rejected(self, api):
        r = upload_file(api, b"a,b\n1,2", name="res.txt")
        assert r.status_code == 422, r.text
        assert r.json()["code"] == "INVALID_FILE_TYPE"


# ====================================================================== 3. 并发 1 → 429
class TestConcurrencyOne:
    def test_second_submit_while_running_returns_429(self, db, seeded):
        """已有 running 任务时再提交 → 429 `IMPORT_BUSY`（全局并发 1）。"""
        from app.core.errors import AppError
        from app.modules.importer import service as imp

        user, _ = seeded
        data = make_excel([resource_row("t_c_1", "IMP-DS")])
        first = imp.create_job(db, user, file_name="a.xlsx", size=len(data))
        db.commit()
        # 模拟 worker 已领取（running）
        claimed = imp.claim_one(db)
        assert claimed is not None and claimed.id == first.id
        assert imp.get_job(db, first.id).status == "running"

        with pytest.raises(AppError) as ei:
            imp.create_job(db, user, file_name="b.xlsx", size=len(data))
        assert ei.value.status_code == 429
        assert ei.value.code == "IMPORT_BUSY"

    def test_claim_one_blocked_while_running(self, db, seeded):
        """消费侧也守并发 1：已有 running 时 claim_one 不再取新任务。"""
        from app.modules.importer import service as imp

        user, _ = seeded
        data = make_excel([resource_row("t_c_2", "IMP-DS")])
        imp.create_job(db, user, file_name="a.xlsx", size=len(data))
        db.commit()
        # 第二条绕过提交侧并发校验，直接造出 queued（模拟历史遗留/多实例并发提交）
        from app.modules.importer.models import ImportJob

        db.add(ImportJob(biz_type="resource", file_name="b.xlsx", file_size=len(data), status="queued", created_by=user.id))
        db.commit()
        assert imp.active_count(db) == 2
        assert imp.claim_one(db) is not None
        assert imp.claim_one(db) is None, "running 已占满并发槽，不得再取"

    def test_http_busy_returns_429(self, api, db, seeded):
        from app.modules.importer import service as imp

        user, _ = seeded
        data = make_excel([resource_row("t_c_3", "IMP-DS")])
        job = imp.create_job(db, user, file_name="a.xlsx", size=len(data))
        db.commit()
        imp.claim_one(db)
        assert imp.get_job(db, job.id).status == "running"

        r = upload_file(api, data)
        assert r.status_code == 429, r.text
        assert r.json()["code"] == "IMPORT_BUSY"

    def test_after_finish_can_submit_again(self, db, seeded):
        from app.modules.importer import service as imp

        user, _ = seeded
        content = make_excel([resource_row("t_c_4", "IMP-DS")])
        first = imp.create_job(db, user, file_name="a.xlsx", size=len(content))
        db.commit()
        imp.run_one(db, file_stream=io.BytesIO(content))
        assert imp.get_job(db, first.id).status == "success"
        # 槽位释放后可再提交
        second = imp.create_job(db, user, file_name="b.xlsx", size=len(content))
        db.commit()
        assert second.id != first.id and second.status == "queued"


# ====================================================================== 4. 失败明细下载
class TestErrorFile:
    def test_error_file_downloadable(self, db, seeded):
        from openpyxl import load_workbook

        from app.modules.importer import service as imp

        user, _ = seeded
        content = make_excel(
            [resource_row("t_e_ok", "IMP-DS"), resource_row("t_e_bad", "NO-DS"), resource_row("", "IMP-DS")]
        )
        job = imp.create_job(db, user, file_name="err.xlsx", size=len(content))
        db.commit()
        stats = imp.run_one(db, file_stream=io.BytesIO(content))
        assert stats["failed_rows"] == 2 and stats["success_rows"] == 1

        db.expire_all()
        job = imp.get_job(db, job.id)
        assert job.result_file_key
        data, filename = imp.read_result_file(db, job.id, user)
        assert data[:2] == b"PK" and filename.endswith(".xlsx")

        wb = load_workbook(io.BytesIO(data))
        ws = wb.active
        values = [[c.value for c in row] for row in ws.iter_rows()]
        assert values[0][0] == "原始文件"
        assert any("数据源" in str(r[1]) and "不存在" in str(r[1]) for r in values if r and len(r) > 1)
        assert sum(1 for r in values if isinstance(r[0], int)) == 2, "失败明细应恰好 2 行"

    def test_error_file_endpoint(self, api, db, seeded):
        from app.modules.importer import service as imp

        user, _ = seeded
        content = make_excel([resource_row("t_e2_bad", "NO-DS")])
        r = upload_file(api, content)
        job_id = r.json()["import_job_id"]
        imp.run_one(db, file_stream=io.BytesIO(content))

        got = api.get(f"/api/v1/imports/{job_id}/errors")
        assert got.status_code == 200, got.text
        assert got.content[:2] == b"PK"
        assert "attachment" in got.headers["content-disposition"]

    def test_no_errors_returns_404(self, api, db, seeded):
        from app.modules.importer import service as imp

        user, _ = seeded
        content = make_excel([resource_row("t_e3_ok", "IMP-DS")])
        job = imp.create_job(db, user, file_name="nox.xlsx", size=len(content))
        db.commit()
        imp.run_one(db, file_stream=io.BytesIO(content))
        db.expire_all()
        assert imp.get_job(db, job.id).failed_rows == 0
        assert imp.get_job(db, job.id).result_file_key is None
        got = api.get(f"/api/v1/imports/{job.id}/errors")
        assert got.status_code == 404
        assert got.json()["code"] == "IMPORT_ERRORS_NOT_READY"


# ====================================================================== 5. 回归：200 行同步导入
class TestImportExcelRegression:
    def test_200_rows_still_import(self, db, seeded):
        """逐行改造回归：200 行台账经 `import_excel` 仍全部成功。"""
        from sqlalchemy import func, select

        from app.modules.importer import service as imp
        from app.modules.resource import service as resource_service
        from app.modules.resource.models import Resource

        user, _ = seeded
        rows = [resource_row(f"t_200_{i:03d}", "IMP-DS", **{"分类名称": "回归/逐行"}) for i in range(200)]
        content = make_excel(rows)
        result = resource_service.import_excel(db, content, user)
        assert result["success"] == 200, result["errors"][:3]
        assert result["failed"] == 0
        n = db.execute(select(func.count()).select_from(Resource).where(Resource.object_name.like("t_200_%"))).scalar()
        assert n == 200
        # 复用同一份文件走异步链路也应成功
        content2 = make_excel([resource_row(f"t_200b_{i:03d}", "IMP-DS") for i in range(200)])
        job = imp.create_job(db, user, file_name="b200.xlsx", size=len(content2))
        db.commit()
        stats = imp.run_one(db, file_stream=io.BytesIO(content2))
        assert stats["status"] == "success" and stats["success_rows"] == 200, stats

    def test_import_excel_header_error(self, db, seeded):
        """表头缺列仍按原有语义报 422（行为不变）。"""
        from app.core.errors import AppError
        from app.modules.resource import service as resource_service

        user, _ = seeded
        # 表头只有两列且都不是"表名/视图名*"
        content = make_excel([["x", "y"]], headers=["无关列A", "无关列B"])
        with pytest.raises(AppError) as ei:
            resource_service.import_excel(db, content, user)
        assert ei.value.status_code == 422
        assert "表名/视图名" in ei.value.message


# ====================================================================== 6. 逐行迭代（反 OOM）
class TestRowByRowParsing:
    def test_no_list_iter_rows_in_source(self):
        """硬性约束：源码里禁止 `list(ws.iter_rows(...))`（docs/10 §14 约束 2）。"""
        import inspect
        import re

        from app.modules.resource import service as resource_service

        # 去掉 docstring / 注释后再扫，避免"文档里写了禁止"被误判为违规
        src = re.sub(r'"""(?:.|\n)*?"""', "", inspect.getsource(resource_service))
        src = re.sub(r"#.*", "", src)
        assert not re.search(r"list\(\s*(ws\.|worksheet\.)?iter_rows", src), "禁止把整表 list 化"
        assert not re.search(r"\[\s*\*?\s*(ws\.)?iter_rows", src)
        # 应该真的逐行迭代
        assert "iter_rows(min_row=2" in src

    def test_memory_does_not_grow_linearly(self, db, seeded):
        """20000 行文件的解析峰值内存应远小于文件全量展开量级（逐行读）。"""
        from app.modules.resource import service as resource_service

        user, _ = seeded
        rows = [resource_row(f"t_mem_{i:05d}", "IMP-DS", **{"说明": "x" * 200}) for i in range(20000)]
        content = make_excel(rows)
        tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            result = resource_service.import_excel(db, content, user)
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert result["success"] == 20000, result["errors"][:2]
        # 20000 行 × ~17 列全量 list 化会占数十 MB；逐行 + 批提交应显著更低
        assert peak < 60 * 1024 * 1024, f"峰值内存 {peak / 1024 / 1024:.1f}MB，疑似整表读取"


# ====================================================================== 7. 流式存储
class TestStreamStorage:
    def test_put_stream_chunked_and_matches_bytes(self, tmp_store_dir):
        """put_stream 1MB 分块写入：sha/size 与原始一致，且旧 put(bytes) 保留。"""
        import hashlib

        from app.core.storage import LocalFileStore

        store = LocalFileStore(str(_Path(tmp_store_dir) / "s1"))
        payload = b"abc123" * 500_000  # 3MB，跨多个 1MB 分块
        f = store.put_stream(io.BytesIO(payload), "big.xlsx", "application/x", size=len(payload))
        assert f.size == len(payload)
        assert f.sha256 == hashlib.sha256(payload).hexdigest()
        assert f.key.endswith(".xlsx")
        got, _mime = store.get(f.key)
        assert got == payload
        # 逐块读取
        with store.open_stream(f.key) as fp:
            chunk = fp.read(1024 * 1024)
        assert len(chunk) == 1024 * 1024
        # 旧接口签名不变
        small = store.put(b"hello", "a.txt", "text/plain")
        assert small.size == 5 and store.get(small.key)[0] == b"hello"
        store.delete(f.key)
        assert not store.exists(f.key)

    def test_put_stream_rejects_size_mismatch(self, tmp_store_dir):
        from app.core.errors import AppError
        from app.core.storage import LocalFileStore

        base = _Path(tmp_store_dir) / "s2"
        store = LocalFileStore(str(base))
        with pytest.raises(AppError) as ei:
            store.put_stream(io.BytesIO(b"12345"), "a.bin", None, size=99)
        assert ei.value.code == "UPLOAD_INCOMPLETE"
        # 失败不留半截文件（临时 .part 必须清理，正式 key 也不能存在）
        assert not any(p.name.endswith(".part") for p in base.iterdir())
        assert list(base.iterdir()) == []

    def test_upload_does_not_read_whole_file(self):
        """路由层禁止整体读上传内容（`await file.read()` / `file.file.read()`）。"""
        import inspect
        import re

        from app.modules.importer import router as importer_router

        src = re.sub(r'"""(?:.|\n)*?"""', "", inspect.getsource(importer_router))
        src = re.sub(r"#.*", "", src)
        assert not re.search(r"await\s+file\.read\(", src), "禁止 await file.read() 整体读内存"
        assert not re.search(r"file\.file\.read\(\s*\)", src), "禁止一次性读完上传流"
        # 必须走流式落盘
        assert "create_job_from_stream" in src or "put_stream" in src
        # 请求内不得解析 Excel（解析只由 worker 做）
        assert "load_workbook" not in src and "import_excel" not in src

    def test_validate_upload_kind_limits(self):
        """按用途分上限：图片 20MB / 附件 20MB / 导入 500MB（settings 唯一来源）。"""
        from app.core.config import settings
        from app.core.errors import AppError
        from app.core.storage import validate_upload

        assert validate_upload("a.png", "image/png", 1024) == "image/png"
        with pytest.raises(AppError) as e1:
            validate_upload("a.png", "image/png", settings.MAX_IMAGE_BYTES + 1, is_image=True)
        assert e1.value.status_code == 413
        with pytest.raises(AppError) as e2:
            validate_upload("a.zip", "application/zip", settings.MAX_FILE_BYTES + 1)
        assert e2.value.status_code == 413
        # 导入上限按 kind
        assert validate_upload("a.xlsx", "", settings.MAX_FILE_BYTES + 1, kind="import")
        with pytest.raises(AppError) as e3:
            validate_upload("a.xlsx", "", settings.MAX_IMPORT_BYTES + 1, kind="import")
        assert e3.value.status_code == 413
        # 旧签名（位置参数 is_image）继续可用
        with pytest.raises(AppError) as e4:
            validate_upload("a.exe", "application/x-msdownload", 10, True)
        assert e4.value.code == "INVALID_FILE_TYPE"


# ====================================================================== 8. 取消
class TestCancel:
    def test_cancel_queued(self, api, db, seeded):
        from app.modules.importer import service as imp

        user, _ = seeded
        content = make_excel([resource_row("t_x_1", "IMP-DS")])
        job = imp.create_job(db, user, file_name="c.xlsx", size=len(content))
        db.commit()
        r = api.post(f"/api/v1/imports/{job.id}/cancel")
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "cancelled"
        # 取消后已占的并发槽释放
        assert imp.active_count(db) == 0

    def test_cancel_running_at_batch_boundary(self, db, seeded):
        """running 任务在批边界被取消：已处理行入库，状态 cancelled，不再继续。"""
        from app.modules.importer import service as imp

        user, _ = seeded
        content = make_excel([resource_row(f"t_cr_{i}", "IMP-DS") for i in range(6)])
        job = imp.create_job(db, user, file_name="cr.xlsx", size=len(content))
        db.commit()

        state = {"cancelled": False}

        def on_tick(stage, payload):
            if stage == "row" and not state["cancelled"]:
                # 模拟用户在这时点了取消（不 commit，run_one 的 flush 会带上）
                target = db.get(imp.ImportJob, job.id)
                target.status = imp.ST_CANCELLED
                db.commit()
                state["cancelled"] = True

        stats = imp.run_one(db, file_stream=io.BytesIO(content), on_tick=on_tick)
        assert stats["status"] == "cancelled", stats
        db.expire_all()
        fresh = imp.get_job(db, job.id)
        assert fresh.status == "cancelled"
        assert fresh.finished_at is not None
        assert fresh.processed_rows <= 6

    def test_cancel_finished_conflict(self, api, db, seeded):
        from app.modules.importer import service as imp

        user, _ = seeded
        content = make_excel([resource_row("t_x_2", "IMP-DS")])
        job = imp.create_job(db, user, file_name="d.xlsx", size=len(content))
        db.commit()
        imp.run_one(db, file_stream=io.BytesIO(content))
        r = api.post(f"/api/v1/imports/{job.id}/cancel")
        assert r.status_code == 409
        assert r.json()["code"] == "IMPORT_NOT_CANCELLABLE"


# ====================================================================== 9. 列表 / 权限 / worker
class TestListAndWorker:
    def test_list_imports(self, api, db, seeded):
        from app.core.timeutil import now_utc

        user, _ = seeded
        content = make_excel([resource_row("t_l_1", "IMP-DS")])
        # 直接造 3 条历史记录（含已完成），绕过"全局并发 1"的提交侧校验
        from app.modules.importer.models import ImportJob

        for i, st in enumerate(("success", "failed", "cancelled")):
            db.add(
                ImportJob(
                    biz_type="resource",
                    file_name=f"l{i}.xlsx",
                    file_size=len(content),
                    status=st,
                    success_rows=i,
                    created_by=user.id,
                    finished_at=now_utc(),
                )
            )
        db.commit()
        r = api.get("/api/v1/imports")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["total"] == 3
        assert {"items", "total", "page", "page_size", "pages"} <= set(body)
        assert all(item["file_name"].endswith(".xlsx") for item in body["items"])
        # 按创建时间倒序
        assert body["items"][0]["file_name"] == "l2.xlsx"

    def test_get_unknown_job_404(self, api):
        assert api.get("/api/v1/imports/999999").status_code == 404

    def test_worker_run_tick_consumes(self, db, seeded, monkeypatch):
        """worker 的 `run_tick` 能消费 queued 任务（不启动线程）。"""
        from app.modules.importer import service as imp
        from app.worker import importer as worker_importer

        user, _ = seeded
        content = make_excel([resource_row(f"t_w_{i}", "IMP-DS") for i in range(3)])
        # 走真实存储路径：先流式落盘，run_one 从对象存储读取
        imp.create_job_from_stream(db, user, fp=io.BytesIO(content), file_name="w.xlsx", size=len(content))
        db.commit()

        class _Rt:
            class stopping:  # noqa: N801
                @staticmethod
                def is_set() -> bool:
                    return False

            instance = "test"
            stats: dict = {}

        stats = worker_importer.run_tick(db, _Rt)
        assert stats is not None and stats["success_rows"] == 3, stats

    def test_worker_requeues_running_on_stop(self, db, seeded):
        from app.modules.importer import service as imp
        from app.worker import importer as worker_importer

        user, _ = seeded
        content = make_excel([resource_row("t_rq_1", "IMP-DS")])
        job = imp.create_job(db, user, file_name="rq.xlsx", size=len(content))
        db.commit()
        imp.claim_one(db)  # 置 running
        worker_importer._requeue_running(db)  # noqa: SLF001
        db.expire_all()
        assert imp.get_job(db, job.id).status == "queued"

    def test_purge_old_jobs(self, db, seeded):
        """清理：30 天前的临时文件 / 90 天前的失败明细——对象删除且 key 置空（不物理删行）。"""
        from datetime import timedelta

        from app.core.storage import get_store
        from app.core.timeutil import now_utc
        from app.modules.importer import service as imp

        user, _ = seeded
        content = make_excel([resource_row("t_pg_bad", "NO-DS")])
        # 走真实存储路径：file_key 真的落盘，便于断言对象被删除
        job = imp.create_job_from_stream(db, user, fp=io.BytesIO(content), file_name="pg.xlsx", size=len(content))
        db.commit()
        assert job.file_key
        file_key = job.file_key
        stats = imp.run_one(db)
        assert stats["job_id"] == job.id
        db.expire_all()
        job = imp.get_job(db, job.id)
        assert job.result_file_key
        error_key = job.result_file_key

        # 未到期：什么都不清
        assert imp.purge_old_jobs(db) == {"files": 0, "error_files": 0}

        job.finished_at = now_utc() - timedelta(days=100)
        db.commit()
        result = imp.purge_old_jobs(db)
        assert result == {"files": 1, "error_files": 1}, result
        db.expire_all()
        assert imp.get_job(db, job.id).file_key is None
        assert imp.get_job(db, job.id).result_file_key is None
        # 对象真的被删了；行仍在（保留审计线索）
        assert not get_store().exists(file_key)
        assert not get_store().exists(error_key)
        assert imp.get_job(db, job.id) is not None


# ====================================================================== 10. Nginx 配置
class TestNginxConfig:
    def test_client_max_body_size(self):
        """部署配置必须放开 510m（Nginx 默认 1MB 会拦掉截图与台账导入）。"""
        from pathlib import Path

        conf = (Path(__file__).resolve().parents[2] / "deploy" / "nginx.conf").read_text(encoding="utf-8")
        assert "client_max_body_size 510m;" in conf
        assert "client_body_timeout" in conf
        assert "proxy_read_timeout" in conf
        assert "600s" in conf
        # 不能再是旧的 60m
        assert "client_max_body_size 60m" not in conf
