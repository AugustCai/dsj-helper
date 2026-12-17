"""内置台账配置端接口（docs/33 §9.2，P1）。

前缀 `/ledger/builtin`，由 `app/modules/registry.py` 挂在 `ledger.router` **之前**
（`/ledger/builtin/...` 与 `/ledger/{base}` 同前缀，按注册顺序稳定匹配）。

| 方法 | 路径 | 权限 |
|---|---|---|
| GET | `/ledger/builtin/settings` | `require_page("sys.ledger_setting")` |
| GET | `/ledger/builtin/settings/{code}` | 同上 |
| PUT | `/ledger/builtin/settings/{code}` | `require_action("sys.ledger_setting.builtin_write")` |
| PUT | `/ledger/builtin/settings/{code}/fields` | 同上 |
| PUT | `/ledger/builtin/settings/{code}/fields/reset` | 同上 |

写接口使用新操作码 `ledger_builtin:write`（默认仅 admin，进 `SYS_ONLY_CODES`），
**不复用** `ledger_dynamic:write`（语义是"能从源库搬数"）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.permissions import CurrentUser, require_action, require_page
from app.db.session import get_db
from app.modules.ledger_config import service as svc
from app.modules.ledger_config.schemas import (
    BuiltinFieldsUpdateIn,
    BuiltinViewUpdateIn,
    CustomFieldCreateIn,
    CustomFieldUpdateIn,
)

router = APIRouter(prefix="/ledger/builtin", tags=["ledger-builtin"])

read_dep = require_page("sys.ledger_setting")
write_dep = require_action("sys.ledger_setting.builtin_write")


def _validate(model_cls: type[BaseModel], raw: dict[str, Any]):
    """手动执行 Pydantic 校验，错误格式对齐全局 RequestValidationError handler。"""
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


# ====================================================================== 读
@router.get("/settings", summary="内置台账-配置列表", response_model=None)
def list_settings(
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(read_dep),
) -> dict[str, Any]:
    return svc.list_settings(db)


@router.get("/settings/{code}", summary="内置台账-配置详情", response_model=None)
def get_setting(
    code: str,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(read_dep),
) -> dict[str, Any]:
    return svc.get_detail(db, code)


# ====================================================================== 写：静态路径先于同前缀参数路由
@router.put("/settings/{code}/fields/reset", summary="内置台账-恢复字段默认", response_model=None)
def reset_fields(
    code: str,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(write_dep),
) -> dict[str, Any]:
    detail = svc.reset_fields(db, code, user)
    db.commit()
    return detail


@router.put("/settings/{code}/fields", summary="内置台账-保存字段覆盖", response_model=None)
def update_fields(
    code: str,
    payload: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(write_dep),
) -> dict[str, Any]:
    data: BuiltinFieldsUpdateIn = _validate(BuiltinFieldsUpdateIn, payload)
    detail = svc.replace_fields(db, code, data, user)
    db.commit()
    return detail


@router.put("/settings/{code}", summary="内置台账-保存显示配置", response_model=None)
def update_setting(
    code: str,
    payload: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(write_dep),
) -> dict[str, Any]:
    data: BuiltinViewUpdateIn = _validate(BuiltinViewUpdateIn, payload)
    detail = svc.update_view(db, code, data, user)
    db.commit()
    return detail


# ====================================================================== P2 自定义字段
@router.post("/settings/{code}/custom-fields", summary="内置台账-新增自定义字段", status_code=201, response_model=None)
def create_custom_field(
    code: str,
    payload: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(write_dep),
) -> dict[str, Any]:
    data: CustomFieldCreateIn = _validate(CustomFieldCreateIn, payload)
    detail = svc.create_custom_field(db, code, data, user)
    db.commit()
    return detail


@router.put(
    "/settings/{code}/custom-fields/{field_id}", summary="内置台账-编辑自定义字段", response_model=None
)
def update_custom_field(
    code: str,
    field_id: int,
    payload: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(write_dep),
) -> dict[str, Any]:
    data: CustomFieldUpdateIn = _validate(CustomFieldUpdateIn, payload)
    detail = svc.update_custom_field(db, code, field_id, data, user)
    db.commit()
    return detail


@router.delete(
    "/settings/{code}/custom-fields/{field_id}", summary="内置台账-删除自定义字段", response_model=None
)
def delete_custom_field(
    code: str,
    field_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(write_dep),
) -> dict[str, Any]:
    detail = svc.delete_custom_field(db, code, field_id, user)
    db.commit()
    return detail


__all__ = ["router"]
