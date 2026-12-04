"""数据源 HTTP 接口（docs/10 §3）。密码永不回显。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.permissions import CurrentUser, require_perm
from app.db.session import get_db
from app.modules.audit.service import record
from app.modules.datasource import service
from app.modules.datasource.schemas import (
    ConnectionTestOut,
    DatasourceCreateIn,
    DatasourceOut,
    DatasourceTestIn,
    DatasourceUpdateIn,
    DsObjectOut,
    ProbeOut,
)

router = APIRouter()


@router.get("/datasources", response_model=list[DatasourceOut])
def list_datasources(
    keyword: str | None = None,
    type: str | None = None,
    status: str | None = None,
    enabled: bool | None = None,
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_perm("datasource:read")),
):
    return service.list_ds(db, keyword=keyword, type=type, status=status, enabled=enabled)


@router.post("/datasources", response_model=DatasourceOut, status_code=201)
def create_datasource(payload: DatasourceCreateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("datasource:write"))):
    ds = service.create_ds(db, payload.model_dump(), created_by=current.id)
    db.commit()
    db.refresh(ds)
    record(
        db,
        user=current,
        action="datasource.create",
        target_type="datasource",
        target_id=str(ds.id),
        after={"name": ds.name, "type": ds.type, "host": ds.host, "port": ds.port},
    )
    db.commit()
    return service.serialize_ds(ds)


@router.post("/datasources/test", response_model=ConnectionTestOut)
def test_datasource(payload: DatasourceTestIn, db: Session = Depends(get_db), _: CurrentUser = Depends(require_perm("datasource:read"))):
    return service.test_unsaved(db, payload.model_dump(exclude_unset=True))


@router.get("/datasources/{ds_id}", response_model=DatasourceOut)
def get_datasource(ds_id: int, db: Session = Depends(get_db), _: CurrentUser = Depends(require_perm("datasource:read"))):
    ds = service.get_ds(db, ds_id)
    counts = service._resource_counts(db, [ds.id])
    return service.serialize_ds(ds, counts.get(ds.id))


@router.put("/datasources/{ds_id}", response_model=DatasourceOut)
def update_datasource(ds_id: int, payload: DatasourceUpdateIn, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("datasource:write"))):
    before = service.serialize_ds(service.get_ds(db, ds_id))
    ds = service.update_ds(db, ds_id, payload.model_dump(exclude_unset=True))
    db.commit()
    db.refresh(ds)
    after = service.serialize_ds(ds)
    record(db, user=current, action="datasource.update", target_type="datasource", target_id=str(ds_id), before=before, after=after)
    db.commit()
    return after


@router.delete("/datasources/{ds_id}")
def delete_datasource(ds_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("datasource:write"))):
    before = service.serialize_ds(service.get_ds(db, ds_id))
    service.delete_ds(db, ds_id)
    db.commit()
    record(db, user=current, action="datasource.delete", target_type="datasource", target_id=str(ds_id), before=before)
    db.commit()
    return {"ok": True}


@router.post("/datasources/{ds_id}/test", response_model=ConnectionTestOut)
def test_saved_datasource(ds_id: int, db: Session = Depends(get_db), current: CurrentUser = Depends(require_perm("datasource:read"))):
    result = service.test_saved(db, ds_id)
    record(
        db,
        user=current,
        action="datasource.test",
        target_type="datasource",
        target_id=str(ds_id),
        extra={"ok": result.get("ok"), "latency_ms": result.get("latency_ms")},
        result="success" if result.get("ok") else "failed",
    )
    db.commit()
    return result


@router.post("/datasources/{ds_id}/probe", response_model=ProbeOut)
def probe_datasource(ds_id: int, db: Session = Depends(get_db), _: CurrentUser = Depends(require_perm("datasource:read"))):
    return service.probe(db, ds_id)


@router.get("/datasources/{ds_id}/objects", response_model=list[DsObjectOut])
def list_objects(
    ds_id: int,
    schema: str | None = Query(default=None, description="库名/schema；MySQL 不传则列出全部库"),
    db: Session = Depends(get_db),
    _: CurrentUser = Depends(require_perm("datasource:read")),
):
    return service.list_objects(db, ds_id, schema)
