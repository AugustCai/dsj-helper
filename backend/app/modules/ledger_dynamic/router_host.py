"""动态台账查看端路由（docs/31 §7.1 B 组）：**挂在每个宿主台账 base 下**。

```python
for spec in SPECS:
    include_router(build_host_router(spec))   # ← 必须先
    include_router(build_router(spec))        # ← 框架的 12 个接口（含 /{row_id}）
```

| 方法 | 路径 | 鉴权 |
|---|---|---|
| GET | `{base}/tabs` | `require_page(spec.page_key)` |
| GET | `{base}/dynamic/{code}/rows` | 同上 |
| GET | `{base}/dynamic/{code}/export` | `require_action(spec.action_key("export"))` |

## 为什么查看端不是全局 `/ledger/dynamic/{code}/...`（D3 的核心）

**路径里的宿主段决定鉴权常量**：`/ledger/delivery/tabs` 的权限检查用的是 `ledger.delivery`，
这张动态台账"挂在哪"于是变成**路径的一部分**，而不是"查库才知道"。后果是：

- 没有 `menu:ledger.delivery` 的角色，连 `/ledger/delivery/tabs` 都进不去（403），
  自然拿不到挂在它下面的任何动态 Tab —— **不需要**在动态台账侧再写一遍数据权限；
- 有人把某张动态台账改挂到别的页面 → 该角色的访问**立刻**失效（路径变了、鉴权常量也变了）。

服务层还会再校验一次"这个 code 确实属于路径里的宿主"（`query_service.resolve()`），
从别的 base 访问 → **404**（`tests/test_dynamic_ledger_query.py::TestHostIsolation`）。

## ⚠️ 注册顺序（AGENTS.md 第 1 类事故，这里是最容易复发的一处）

`GET {base}/tabs` 与框架的 `GET {base}/{row_id}`（`row_id: int`）**同层**。
FastAPI 按注册顺序匹配，且把 `"tabs"` 转 int 失败时**直接 422**、不会继续往后找，
所以本路由必须 `include_router` 在 `build_router(spec)` **之前**
（`tests/test_dynamic_ledger_routes.py::TestRouteOrder` 断言全局路由表里的下标关系）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.core.permissions import CurrentUser, require_action, require_page
from app.db.session import get_db
from app.modules.ledger.spec import LedgerSpec
from app.modules.ledger_dynamic import export_service as xsvc
from app.modules.ledger_dynamic import query_service as qsvc

#: 静态子路径（相对 base）。注册顺序 = 本元组顺序，**全部早于框架的 `/{row_id}`**
_STATIC_PATHS: tuple[str, ...] = ("/tabs",)


def build_host_router(spec: LedgerSpec) -> APIRouter:
    """按宿主 spec 生成 3 个查看端接口（prefix 与框架一致 = `spec.base_path`）。"""
    router = APIRouter(prefix=spec.base_path, tags=["ledger-dynamic"])
    read_dep = require_page(spec.page_key)
    export_dep = require_action(spec.action_key("export"))

    @router.get("/tabs", summary=f"{spec.title}-Tab栏", response_model=None)
    def list_tabs(
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(read_dep),
    ) -> dict[str, Any]:
        """Tab 栏（宿主自身 + 本页挂的动态台账，含列定义）。"""
        return qsvc.tabs(db, spec, user=user)

    @router.get("/dynamic/{code}/rows", summary=f"{spec.title}-动态台账-查询", response_model=None)
    def query_dynamic_rows(
        code: str,
        page: int = Query(1, ge=1, le=100000, description="页码"),
        page_size: int = Query(50, ge=1, le=200, description="每页行数（上限 200）"),
        sort: str | None = Query(None, description="排序：col 或 -col（非法时静默回落默认排序）"),
        filters: str | None = Query(None, description="筛选条件 JSON 字符串"),
        with_total: bool = Query(False, description="是否统计总数（默认不统计，避免全表扫描）"),
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(read_dep),
    ) -> dict[str, Any]:
        page_v, size_v = qsvc.validate_page(page, page_size)
        return qsvc.query_rows(
            db,
            host_spec=spec,
            code=code,
            page=page_v,
            page_size=size_v,
            sort=sort,
            filters=qsvc.clean_filters(filters),
            with_total=bool(with_total),
        )

    @router.get("/dynamic/{code}/export", summary=f"{spec.title}-动态台账-导出", response_model=None)
    def export_dynamic_rows(
        code: str,
        sort: str | None = Query(None),
        filters: str | None = Query(None),
        picked: str | None = Query(
            None,
            description="导出选中：当前筛选+排序结果中的全局行号（0 起，逗号分隔，如 0,3,7）；不传=整表导出",
        ),
        db: Session = Depends(get_db),
        user: CurrentUser = Depends(export_dep),
    ) -> Response:
        """导出 xlsx（上限 = `min(台账 max_rows, 10000)`，超限 422 而不是静默截断）。

        `picked` 用于「导出选中」：动态台账没有主键，行号 = 列表的 `(page-1)*page_size + 行下标`。
        """
        defn, cols, items, _meta = qsvc.export_data(
            db,
            host_spec=spec,
            code=code,
            sort=sort,
            filters=qsvc.clean_filters(filters),
            picked=qsvc.parse_picked(picked),
        )
        content = xsvc.build_workbook(defn.name, cols, items)
        headers = {
            "Content-Disposition": _content_disposition(xsvc.filename_of(defn.name)),
            "Content-Length": str(len(content)),
        }
        return Response(content=content, media_type=xsvc.EXCEL_MIME, headers=headers)

    return router


def _content_disposition(filename: str) -> str:
    """中文文件名按 RFC 5987 编码（与台账框架 `router_base._content_disposition` 同口径）。"""
    from urllib.parse import quote

    return f"attachment; filename*=UTF-8''{quote(filename)}"


__all__ = ["build_host_router"]
