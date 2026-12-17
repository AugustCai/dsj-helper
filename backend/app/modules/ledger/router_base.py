"""通用台账路由工厂（docs/23a §4.2）：由 spec 生成 **12 个接口**。

```python
# app/modules/ledger/router.py
for spec in SPECS:
    APP_ROUTER.include_router(build_router(spec))
```

## 13 个接口（12 个 + 可选批量挂接额外项）

| 方法 | 路径 | 鉴权 |
|---|---|---|
| GET    | `{base}`                          | `require_page(spec.page_key)` |
| GET    | `{base}/{id}`                     | 同上 |
| POST   | `{base}`                          | `require_action(spec.action_key("write"))` |
| PUT    | `{base}/{id}`                     | 同上 |
| DELETE | `{base}/{id}`                     | `require_action(spec.action_key("delete"))` |
| GET    | `{base}/template`                 | `require_page(spec.page_key)` |
| POST   | `{base}/import`                   | `require_action(spec.action_key("import"))` |
| GET    | `{base}/export`                   | `require_action(spec.action_key("export"))` |
| GET    | `{base}/task-options`             | 仅 `task_link` 非空；`require_page` |
| POST   | `{base}/{id}/tasks`               | 仅 `task_link` 非空；`write` |
| DELETE | `{base}/{id}/tasks/{task_id}`     | 同上 |
| POST   | `{base}/bulk-link`                | 同上 |

## ★ 路由顺序机制化（框架的核心价值，`tests/test_ledger_framework.py` 守 G5）

AGENTS.md 反复记录过同一类事故：静态子路径被 `{id}` 抢占 → `GET /resources/export`
被当成 `resource_id=export` 解析 → **422**。

这里**不靠约定、不靠 review**，而是靠代码结构：

1. `build_router()` 函数体内**先注册全部静态路径**（`template / import / export / task-options / bulk-link`），
   **再注册** `{id}` 系列；
2. `_STATIC_PATHS` 常量把这条顺序**固化并可在测试中断言**；
3. `verify_route_order()` 提供运行时自检（`tests` 里对每个 spec 调用）。

FastAPI 的路由匹配是**按注册顺序**的（`Starlette Router.routes` 顺序遍历），因此"先注册"就等价于"先匹配"。
只要走 `build_router`，新台账**不可能**再踩这个坑 —— 这正是从"复制粘贴"改为"工厂"的收益。

> ⚠️ 本模块**刻意不使用 `from __future__ import annotations`**：处理函数的参数类型注解里引用了
> `build_router()` 的**局部变量**（`schema_with_tasks` / `bulk_payload` 等由 spec 动态生成的 Pydantic 模型）。
> 注解字符串化后 FastAPI 在运行期解析不到这些名字，直接 `PydanticUserError: not fully defined`。
> Python 3.10+ 的 `X | None` 原生写法不需要该 import，删掉即可。
"""
from typing import Any, Sequence

from fastapi import APIRouter, Body, Depends, File, Query, Request, Response, UploadFile
from sqlalchemy.orm import Session

from app.core.errors import AppError, validation_error
from app.core.logging import get_logger
from app.core.permissions import CurrentUser, require_action, require_page
from app.db.session import get_db
from app.modules.ledger import service_base as svc
from app.modules.ledger.constants import DEFAULT_PAGE_SIZE, IMPORT_MAX_BYTES
from app.modules.ledger.schemas_base import LedgerTaskIdsMixin, build_in_schema
from app.modules.ledger.spec import (
    KIND_BOOL,
    KIND_CHOICE,
    KIND_DATE,
    KIND_DATETIME,
    KIND_INT,
    KIND_STR,
    KIND_TEXT,
    LedgerSpec,
)

logger = get_logger(__name__)

EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

#: **静态子路径清单**（相对 base 路径）。注册顺序 = 本元组顺序，**恒定先于 `{id}`**。
#: 顺序本身不重要（彼此不冲突），但"全部在 {id} 之前"是硬约束。
_STATIC_PATHS: tuple[str, ...] = (
    "template",
    "import",
    "export",
    "task-options",
    "bulk-link",
)

#: `{id}` 系列路径（必须在 `_STATIC_PATHS` 之后注册）
_ID_PATHS: tuple[str, ...] = (
    "/{row_id}",
    "/{row_id}/tasks",
    "/{row_id}/tasks/{task_id}",
)


# ====================================================================== 查询参数构造
def _filter_query_params(spec: LedgerSpec) -> list[Any]:
    """按 spec 生成筛选查询参数（**前端筛选条由 `/ledger/meta` 的 `filterable` 决定**）。"""
    params: list[Any] = []
    for f in spec.fields:
        if not f.filterable:
            continue
        if f.kind in (KIND_DATE, KIND_DATETIME):
            params.append(Query(default=None, alias=f"{f.key}_from", description=f"{f.label}起（含，业务自然日）"))
            params.append(Query(default=None, alias=f"{f.key}_to", description=f"{f.label}止（含，业务自然日）"))
        elif f.kind == KIND_INT:
            params.append(Query(default=None, alias=f"{f.key}_min", description=f"{f.label}最小值"))
            params.append(Query(default=None, alias=f"{f.key}_max", description=f"{f.label}最大值"))
        elif f.kind == KIND_BOOL:
            params.append(Query(default=None, description=f"{f.label}（true/false）"))
        elif f.kind == KIND_CHOICE:
            params.append(Query(default=None, description=f"{f.label}（码值）"))
        elif f.kind == KIND_STR:
            params.append(Query(default=None, description=f"{f.label}（精确匹配；模糊请用 keyword）"))
        # text 列不做精确筛选（无意义，走 keyword）
    return params


def collect_filters(request: Request, spec: LedgerSpec) -> dict[str, Any]:
    """从 query 里按生效字段收集筛选值（**只认当前可见且可筛选的字段**，其它参数忽略）。

    `spec` 可以是 `ResolvedLedger`（隐藏字段不在 `.fields` 中 → 天然被忽略）。
    """
    qp = request.query_params
    out: dict[str, Any] = {}
    for f in spec.fields:
        if not f.filterable:
            continue
        if f.kind in (KIND_DATE, KIND_DATETIME):
            for suffix in (svc.RANGE_FROM, svc.RANGE_TO):
                key = f"{f.key}_{suffix}"
                if (val := qp.get(key)) not in (None, ""):
                    out[key] = val
        elif f.kind == KIND_INT:
            for suffix in ("min", "max"):
                key = f"{f.key}_{suffix}"
                if (val := qp.get(key)) not in (None, ""):
                    out[key] = val
        elif f.kind in (KIND_BOOL, KIND_CHOICE, KIND_STR):
            if (val := qp.get(f.key)) not in (None, ""):
                out[f.key] = val
        # text 列不做精确筛选（无意义，走 keyword）；派生列不在可筛选之列
    return out


def _validate_body(model_cls: Any, raw: dict[str, Any]):
    """运行期按生效字段生成的写 schema 校验请求体（错误格式对齐全局 422 handler）。

    为什么不能沿用启动时的 `InSchema = build_in_schema(spec)`：
    内置台账现在允许**隐藏字段 / 改显示名 / 调顺序 / 开关排序筛选**（docs/33），
    `extra="forbid"` 的入参 schema 必须随配置变化 —— 启动时固化的类会把隐藏字段继续放行。
    """
    from pydantic import ValidationError

    try:
        return model_cls.model_validate(raw)
    except ValidationError as exc:
        errors = [
            {
                "loc": ["body"] + [str(x) for x in e.get("loc", ())],
                "msg": e.get("msg", ""),
                "type": e.get("type", ""),
            }
            for e in exc.errors()
        ]
        raise AppError("VALIDATION_ERROR", "参数校验失败", 422, {"errors": errors}) from exc


def _content_disposition(filename: str) -> dict[str, str]:
    from urllib.parse import quote

    return {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}


def _declared_size(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


# ====================================================================== 工厂
def build_router(spec: LedgerSpec) -> APIRouter:
    """按 spec 生成一张台账的完整路由（**静态路径恒定先于 `{id}`**）。

    返回的 APIRouter 已带好 `prefix=spec.base_path`，直接 `include_router` 即可。
    """
    router = APIRouter(prefix=spec.base_path, tags=["ledger"])
    read_perm = require_page(spec.page_key)
    from app.modules.ledger_config.resolver import resolve_spec

    write_dep = require_action(spec.action_key("write"))
    delete_dep = require_action(spec.action_key("delete"))
    import_dep = require_action(spec.action_key("import"))
    export_dep = require_action(spec.action_key("export"))
    task_payload = _build_task_ids_schema(spec)
    bulk_payload = _build_bulk_link_schema()

    # ================================================================== ① 静态路径
    # ⚠️ 顺序铁律：这一段必须在 ② 之前。不要"整理代码"把它们挪到后面。
    @router.get(f"/{'template'}", summary=f"{spec.title}-导入模板", response_model=None)
    def import_template(
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(read_perm),
    ):
        """导入模板 xlsx（表头取自**生效字段**，与导出同源；时间列文本格式）。"""
        from app.modules.ledger.import_adapter import build_import_template

        resolved = resolve_spec(db, spec)
        content = build_import_template(resolved)
        headers = _content_disposition(f"{spec.title}导入模板.xlsx")
        headers["Content-Length"] = str(len(content))
        return Response(content=content, media_type=EXCEL_MIME, headers=headers)

    @router.post("/import", summary=f"{spec.title}-导入", status_code=202, response_model=None)
    async def import_file(
        request: Request,
        file: UploadFile = File(...),
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(import_dep),
    ):
        """上传 Excel → **流式落盘 + 建 queued 记录 → 202 `{import_job_id}`**。

        实现由 S1-c 提供（`importer.adapters` 按 `biz_type` 分派到 `import_adapter`）。
        这里只做**前置拦截与契约校验**，保证路由存在、顺序正确、参数形状固定。
        """
        declared = _declared_size(request)
        if declared is not None and declared > IMPORT_MAX_BYTES:
            raise AppError(
                "FILE_TOO_LARGE",
                f"导入文件不能超过 {IMPORT_MAX_BYTES // (1024 * 1024)}MB",
                413,
                {"limit_bytes": IMPORT_MAX_BYTES, "declared_bytes": declared},
            )
        from app.modules.ledger.import_service import submit_import

        # ⚠️ **不能写 `await submit_import(...)`**：它是同步函数、返回 dict，
        # `await dict` 会抛 `TypeError: object dict can't be used in 'await' expression` → 500。
        # （S1-c 当时的注释说"await 非 awaitable 原样返回"是错的——那只对已被 async 函数包装的情况成立。）
        # 上传流是 SpooledTemporaryFile，`put_stream` 内部按 1MB 分块阻塞读、没有 await 点，
        # 同步调用即可；FastAPI 的 `async def` 端点里直接 return 同步结果也是合法的。
        resolved = resolve_spec(db, spec)
        # resolved 已绑定当前生效字段（隐藏列不在匹配表 → 旧文件里的该列被忽略）
        return submit_import(db, user, resolved, file)

    @router.get("/export", summary=f"{spec.title}-导出", response_model=None)
    def export_file(
        request: Request,
        ids: str | None = Query(default=None, description="导出选中行（逗号分隔）"),
        sort: str | None = Query(default=None),
        keyword: str | None = Query(default=None),
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(export_dep),
    ):
        """导出 xlsx（筛选与列表**同一套** `build_query`，不信任前端）。"""
        resolved = resolve_spec(db, spec)
        filters = collect_filters(request, resolved)
        id_list = _parse_ids(ids)
        stmt = svc.build_query(resolved, db, filters=filters, keyword=keyword, ids=id_list, sort=sort)
        rows = db.execute(stmt.limit(_export_limit() + 1)).scalars().all()
        items = svc.serialize_many(db, resolved, rows)
        if len(items) > _export_limit():
            raise AppError(
                "EXPORT_TOO_LARGE",
                f"导出数据超过 {_export_limit()} 行，请缩小筛选范围后再导出",
                422,
                {"limit": _export_limit()},
            )
        from app.modules.ledger.excel import filename_of

        content = _render_export(resolved, items, rows)
        headers = _content_disposition(filename_of(resolved))
        headers["Content-Length"] = str(len(content))
        return Response(content=content, media_type=EXCEL_MIME, headers=headers)

    # ================================================================== ② 任务挂接（仅 task_link）
    # ⚠️ **仍属静态路径段**：`task-options`（GET）与 `bulk-link`（POST）必须继续留在 `{row_id}`
    # 之前；只有 `/{row_id}/tasks...` 是动态路径。为此把两条静态路由放在这里（③ 之前）。
    # `_static_route_order()` 有断言守，`verify_route_order()` 有运行时自检。
    if spec.task_link is not None:

        @router.get("/task-options", summary=f"{spec.title}-可选任务", response_model=None)
        def task_options(
            keyword: str | None = Query(default=None),
            page: int = Query(default=1, ge=1),
            page_size: int = Query(default=20, ge=1, le=50),
            db: Session = Depends(get_db),
            user: CurrentUser = Depends(read_perm),
        ):
            from app.modules.ledger import task_link

            return task_link.task_options(spec, db, user, keyword=keyword, page=page, page_size=page_size)

        @router.post("/bulk-link", summary=f"{spec.title}-批量挂接", response_model=None)
        def bulk_link(
            payload: bulk_payload = Body(...),  # type: ignore[valid-type]
            db: Session = Depends(get_db),
            user: CurrentUser = Depends(write_dep),
        ):
            from app.modules.ledger import task_link

            result = task_link.bulk_link(
                db,
                spec,
                payload.ids,
                task_id=payload.task_id,
                user=user,
                match_by_title=bool(payload.match_by_title),
            )
            db.commit()
            return result

    # ================================================================== ③ {id} 系列
    @router.get("", summary=f"{spec.title}-列表", response_model=None)
    def list_items(
        request: Request,
        keyword: str | None = Query(default=None, description="关键词（生效 searchable 列模糊）"),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=200),
        sort: str | None = Query(default=None, description="排序（生效 sortable 白名单，- 前缀降序；缺省用生效默认排序）"),
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(read_perm),
    ):
        # 筛选参数不再在启动时固化为 Query 声明：`collect_filters` 按生效字段从
        # `request.query_params` 白名单提取（隐藏字段/非法参数忽略；名字与语义保持不变）
        resolved = resolve_spec(db, spec)
        filters = collect_filters(request, resolved)
        return svc.list_rows(
            resolved,
            db,
            filters=filters,
            keyword=keyword,
            page=page,
            page_size=page_size,
            sort=sort,
        )

    @router.get("/{row_id}", summary=f"{spec.title}-详情", response_model=None)
    def get_item(
        row_id: int,
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(read_perm),
    ):
        resolved = resolve_spec(db, spec)
        return svc.get_detail(db, resolved, row_id)

    @router.post("", summary=f"{spec.title}-新建", status_code=201, response_model=None)
    def create_item(
        payload: dict[str, Any] = Body(...),
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(write_dep),
    ):
        resolved = resolve_spec(db, spec)
        InSchema = build_in_schema(resolved)
        schema_with_tasks = _build_with_tasks_schema(spec, InSchema)
        validated = _validate_body(schema_with_tasks, payload)
        data = validated.model_dump(exclude_unset=True)
        task_ids = data.pop("task_ids", None)
        row = svc.create_row(db, resolved, data, user, task_ids=task_ids)
        db.commit()
        db.refresh(row)
        return svc.get_detail(db, resolved, row.id)

    @router.put("/{row_id}", summary=f"{spec.title}-更新", response_model=None)
    def update_item(
        row_id: int,
        payload: dict[str, Any] = Body(...),
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(write_dep),
    ):
        resolved = resolve_spec(db, spec)
        PatchSchema = build_in_schema(resolved, partial=True)
        patch_with_tasks = _build_with_tasks_schema(spec, PatchSchema)
        validated = _validate_body(patch_with_tasks, payload)
        data = validated.model_dump(exclude_unset=True)
        task_ids = data.pop("task_ids", None)
        svc.update_row(db, resolved, row_id, data, user, task_ids=task_ids)
        db.commit()
        return svc.get_detail(db, resolved, row_id)

    @router.delete("/{row_id}", summary=f"{spec.title}-删除", response_model=None)
    def delete_item(
        row_id: int,
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(delete_dep),
    ):
        resolved = resolve_spec(db, spec)
        svc.delete_row(db, resolved, row_id, user)
        db.commit()
        return {"ok": True, "id": row_id}

    # ================================================================== ④ 任务挂接的动态子路径
    if spec.task_link is not None:

        @router.post("/{row_id}/tasks", summary=f"{spec.title}-追加挂接", response_model=None)
        def append_tasks(
            row_id: int,
            payload: task_payload = Body(...),  # type: ignore[valid-type]
            db: Session = Depends(get_db),
            user: CurrentUser = Depends(write_dep),
        ):
            from app.modules.ledger import task_link

            svc.get_row(db, spec, row_id)  # 台账不存在 → 404（先于任何写入）
            result = task_link.append_links(db, spec, row_id, payload.task_ids or [], user)
            db.commit()
            result["tasks"] = task_link.links_of(db, spec, [row_id]).get(int(row_id), [])
            return result

        @router.delete("/{row_id}/tasks/{task_id}", summary=f"{spec.title}-解除挂接", response_model=None)
        def remove_task(
            row_id: int,
            task_id: int,
            db: Session = Depends(get_db),
            user: CurrentUser = Depends(write_dep),
        ):
            from app.modules.ledger import task_link

            svc.get_row(db, spec, row_id)
            task_link.unlink_one(db, spec, row_id, task_id)
            db.commit()
            return {"ok": True, "tasks": task_link.links_of(db, spec, [row_id]).get(int(row_id), [])}

    # 标记：供测试断言"这是工厂产物"以及定位顺序问题
    router.__dict__["_ledger_spec"] = spec
    return router


# ====================================================================== 顺序自检
def route_paths(router: APIRouter) -> list[tuple[str, str]]:
    """返回 `(METHOD, 相对 path 模板)` 列表，**顺序即注册顺序**。"""
    out: list[tuple[str, str]] = []
    for r in router.routes:
        methods = getattr(r, "methods", None) or set()
        path = getattr(r, "path", "")
        for m in sorted(methods):
            if m in ("HEAD", "OPTIONS"):
                continue
            out.append((m, path[len(router.prefix):] if router.prefix and path.startswith(router.prefix) else path))
    return out


def static_paths_of(router: APIRouter) -> set[str]:
    """路由里出现的静态子路径（去掉 base 前缀与首斜杠），用于断言。"""
    found: set[str] = set()
    for _method, path in route_paths(router):
        seg = path.strip("/")
        if not seg:
            continue
        head, _, rest = seg.partition("/")
        if head in _STATIC_PATHS and "{" not in head:
            found.add(head)
    return found


def verify_route_order(spec: LedgerSpec, router: APIRouter | None = None) -> list[str]:
    """检查路由顺序：**所有静态子路径必须出现在任何 `{row_id}` 路径之前**。

    返回问题列表（空 = 正确）。`tests/test_ledger_framework.py` 对每个 spec 调用（G5 闸门）。
    """
    router = router or build_router(spec)
    problems: list[str] = []
    paths = route_paths(router)
    first_id_index = next((i for i, (_m, p) in enumerate(paths) if "{row_id}" in p), None)
    static_seen: set[str] = set()
    for idx, (_method, path) in enumerate(paths):
        seg = path.strip("/").split("/")[0]
        if seg in _STATIC_PATHS:
            static_seen.add(seg)
            if first_id_index is not None and idx > first_id_index:
                problems.append(
                    f"静态路径 /{seg}（index={idx}）注册在 {{row_id}} 路径（index={first_id_index}）之后 → 会被当成 id 抢占"
                )
    expected = set(_STATIC_PATHS)
    if spec.task_link is None:
        # 无挂接的台账不注册 task-options / bulk-link；template/import/export 恒有
        expected -= {"task-options", "bulk-link"}
    missing = expected - static_seen
    if missing:
        problems.append(f"缺少静态路径：{sorted(missing)}")
    return problems


# ====================================================================== 内部工具
def _build_with_tasks_schema(spec: LedgerSpec, base: type):
    """给入参模型追加 `task_ids`（仅 `task_link` 台账）。

    用 `create_model(__base__=...)` 继承，保证 `model_config.extra="forbid"` 与全部校验器都保留，
    并且只多出一个 spec 之外的合法字段。
    """
    if spec.task_link is None:
        return base
    from pydantic import create_model

    return create_model(
        f"{base.__name__}WithTasks",
        __base__=base,
        task_ids=(list[int] | None, None),
    )


def _build_task_ids_schema(spec: LedgerSpec):
    """`POST /{base}/{id}/tasks` 的请求体：`{task_ids: [...]}`（追加上限见 spec.task_link.limit）。"""
    from pydantic import Field, create_model

    limit = int(spec.task_link.limit) if spec.task_link else 0

    model = create_model(
        f"{_pascal(spec.code)}TaskIdsIn",
        __base__=LedgerTaskIdsMixin,
        task_ids=(list[int], Field(default_factory=list, description=f"任务 id 列表（上限 {limit}）")),
    )
    return model


def _build_bulk_link_schema():
    from pydantic import BaseModel, ConfigDict, Field

    class _BulkLinkIn(BaseModel):
        model_config = ConfigDict(extra="forbid")

        ids: list[int] = Field(default_factory=list, description="台账 id 列表（上限见 constants.BULK_MAX_IDS）")
        task_id: int | None = Field(default=None, description="挂接到该任务（与 match_by_title 二选一）")
        match_by_title: bool | None = Field(default=None, description="按台账里保存的任务名文本匹配")

    return _BulkLinkIn


def _parse_ids(raw: str | None) -> list[int] | None:
    if not raw:
        return None
    out: list[int] = []
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError as exc:
            raise validation_error(f"ids 含非法值：{part}") from exc
    return out or None


def _export_limit() -> int:
    from app.modules.ledger.constants import EXPORT_MAX_ROWS

    return EXPORT_MAX_ROWS


def _render_export(spec: LedgerSpec, items: Sequence[dict[str, Any]], rows: Sequence[Any]) -> bytes:
    """导出渲染：委托 S1-c 的 `excel.export_rows`（框架骨架期抛 501）。"""
    from app.modules.ledger.excel import export_rows

    return export_rows(spec, items, link_column="tasks" if spec.task_link is not None else None)


def _pascal(code: str) -> str:
    return "".join(p.capitalize() for p in str(code).replace("-", "_").split("_") if p) or "Ledger"


__all__ = [
    "EXCEL_MIME",
    "build_router",
    "collect_filters",
    "route_paths",
    "static_paths_of",
    "verify_route_order",
]
