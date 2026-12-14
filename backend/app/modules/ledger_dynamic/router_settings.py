"""「台账设置」配置端路由（docs/31 §7.1 A 组）：**7 个接口，集中在一个前缀**。

```
GET    /ledger/dynamic/settings            读（require_page("sys.ledger_setting")）
POST   /ledger/dynamic/settings            写
GET    /ledger/dynamic/settings/{def_id}   读
PUT    /ledger/dynamic/settings/{def_id}   写
DELETE /ledger/dynamic/settings/{def_id}   删（require_action("sys.ledger_setting.delete")）
POST   /ledger/dynamic/settings/verify     试跑（require_action("sys.ledger_setting.verify")）
GET    /ledger/dynamic/hosts               读（宿主台账下拉）
```

## 路由顺序（AGENTS.md 硬约定，这里有 **1 处**真冲突）

`POST /settings/verify` 必须注册在 `GET|PUT|DELETE /settings/{def_id}` **之前**。
虽然方法不同时 FastAPI 不会误匹配，但同前缀下"静态在前"是本项目的固定写法，
`tests/test_dynamic_ledger_routes.py` 会断言 `verify` 的注册索引小于 `{def_id}`。

## 为什么配置端路由与查看端分开（§7.1）

配置端的路径里**没有宿主段**：管理员改的是"这条定义"，鉴权常量固定（`sys.ledger_setting.*`），
与"它现在挂在哪个台账页面下"无关。查看端相反，宿主段必须在路径里（见 `router_host.py`）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Path
from sqlalchemy.orm import Session

from app.core.permissions import CurrentUser, require_action, require_page
from app.db.session import get_db
from app.modules.ledger_dynamic import config_service as svc
from app.modules.ledger_dynamic import query_service as qsvc
from app.modules.ledger_dynamic.schemas import (
    DynamicDefCreateIn,
    DynamicDefUpdateIn,
    DynamicVerifyIn,
)

router = APIRouter(prefix="/ledger/dynamic", tags=["ledger-dynamic"])

read_dep = require_page("sys.ledger_setting")
write_dep = require_action("sys.ledger_setting.write")
delete_dep = require_action("sys.ledger_setting.delete")
verify_dep = require_action("sys.ledger_setting.verify")


def _grouped(db: Session) -> dict[str, Any]:
    """配置页列表：**按 `host_ledger_code` 分组**（左树是台账页面，右侧是该页下的 Tab）。"""
    defs = svc.list_defs(db)
    colmap = svc.columns_of(db, [int(d.id) for d in defs]) if defs else {}
    host_titles = {h["code"]: h["title"] for h in svc.hosts()}
    groups: dict[str, dict[str, Any]] = {}
    for defn in defs:
        code = defn.host_ledger_code
        group = groups.setdefault(
            code,
            {
                "host_ledger_code": code,
                # 宿主 spec 已下线时 title 为空 → 前端高亮"所属台账已下线"（§5.1 注，不 500）
                "host_title": host_titles.get(code),
                "orphan": code not in host_titles,
                "items": [],
            },
        )
        group["items"].append(svc.def_payload(defn, colmap.get(int(defn.id), [])))
    ordered = sorted(groups.values(), key=lambda g: (g["orphan"], g["host_ledger_code"]))
    return {"groups": ordered, "total": len(defs), "hosts": svc.hosts()}


# ====================================================================== ① 静态路径（必须在 {def_id} 之前）
@router.get("/settings", summary="动态台账-配置列表", response_model=None)
def list_settings(
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(read_dep),
) -> dict[str, Any]:
    return _grouped(db)


@router.post("/settings/verify", summary="动态台账-试跑", response_model=None)
def verify_sql(
    payload: DynamicVerifyIn = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(verify_dep),
) -> dict[str, Any]:
    """试跑（只读闸门下执行 `SELECT`，包一层 `LIMIT`）。

    `def_id` 传了就顺带记录"最近一次试跑结论"（配置页据此显示"这张台账还能跑通吗"）；
    新建时还没有 id，前端不传即可。
    """
    defn = None
    if payload.def_id:
        defn = svc.get_def(db, int(payload.def_id))
    result = qsvc.verify(db, ds_id=payload.ds_id, sql_text=payload.sql_text, limit=payload.limit, defn=defn)
    db.commit()
    return result


@router.get("/hosts", summary="动态台账-可选宿主页面", response_model=None)
def list_hosts(
    user: CurrentUser = Depends(read_dep),
) -> dict[str, Any]:
    items = svc.hosts()
    return {"items": items, "total": len(items)}


# ====================================================================== ② 集合
@router.post("/settings", summary="动态台账-新建", status_code=201, response_model=None)
def create_setting(
    payload: DynamicDefCreateIn = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(write_dep),
) -> dict[str, Any]:
    defn, cols = svc.create_def(db, payload, user)
    db.commit()
    db.refresh(defn)
    return svc.def_payload(defn, cols)


# ====================================================================== ③ 单体（{def_id} 系列）
@router.get("/settings/{def_id}", summary="动态台账-详情", response_model=None)
def get_setting(
    def_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(read_dep),
) -> dict[str, Any]:
    defn = svc.get_def(db, def_id)
    return svc.def_payload(defn, svc.columns_of(db, [def_id]).get(def_id, []))


@router.put("/settings/{def_id}", summary="动态台账-更新", response_model=None)
def update_setting(
    def_id: int = Path(..., ge=1),
    payload: DynamicDefUpdateIn = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(write_dep),
) -> dict[str, Any]:
    defn, cols = svc.update_def(db, def_id, payload, user)
    db.commit()
    db.refresh(defn)
    return svc.def_payload(defn, cols)


@router.delete("/settings/{def_id}", summary="动态台账-删除", response_model=None)
def delete_setting(
    def_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(delete_dep),
) -> dict[str, Any]:
    svc.delete_def(db, def_id, user)
    db.commit()
    return {"ok": True, "id": def_id}


__all__ = ["router"]
