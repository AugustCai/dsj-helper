"""数据源业务层：CRUD + 连接测试 + 方言探测 + 对象发现。

驱动（docs/03 §5）：MySQL/Doris → PyMySQL；PostgreSQL/Libra → psycopg2；单次连接超时 5s。
**密码只在 `_resolve_password()` 内部出现，绝不进入任何返回值/日志。**
"""
from __future__ import annotations

import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.adapters.base import assert_readonly_sql
from app.core.errors import AppError, conflict, not_found, validation_error
from app.core.logging import get_logger
from app.core.pagination import apply_sort
from app.core.security import decrypt_secret, encrypt_secret
from app.core.timeutil import as_iso, now_utc
from app.modules.datasource.models import (
    DEFAULT_PORTS,
    DS_TYPE_LABELS,
    DS_TYPES,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_UNKNOWN,
    Datasource,
)

logger = get_logger(__name__)

CONNECT_TIMEOUT_SEC = 5
MAX_COUNT = 5000


# ====================================================================== 序列化
def serialize_ds(ds: Datasource, resource_count: int | None = None) -> dict[str, Any]:
    """出参：**永远不含 password**，只给 has_password。"""
    return {
        "id": ds.id,
        "name": ds.name,
        "type": ds.type,
        "type_label": DS_TYPE_LABELS.get(ds.type, ds.type),
        "host": ds.host,
        "port": ds.port,
        "database_name": ds.database_name,
        "username": ds.username,
        "has_password": bool(ds.password_enc),
        "extra_json": ds.extra_json,
        "dialect_json": ds.dialect_json,
        "conn_options": ds.conn_options,
        "status": ds.status or STATUS_UNKNOWN,
        "last_check_at": as_iso(ds.last_check_at),
        "last_check_msg": ds.last_check_msg,
        "server_version": ds.server_version,
        "pg_dialect": ds.pg_dialect,
        "description": ds.description,
        "enabled": bool(ds.enabled),
        "readonly": True if ds.readonly is None else bool(ds.readonly),
        "resource_count": int(resource_count or 0),
        "created_at": as_iso(ds.created_at),
        "updated_at": as_iso(ds.updated_at),
    }


def _resource_counts(db: Session, ds_ids: list[int]) -> dict[int, int]:
    """关联资源数（resource 模块可选导入，未就绪返回空）。"""
    if not ds_ids:
        return {}
    try:
        from app.modules.resource.models import Resource
    except ImportError:  # pragma: no cover
        return {}
    rows = db.execute(
        select(Resource.ds_id, func.count()).where(Resource.ds_id.in_(ds_ids)).group_by(Resource.ds_id)
    ).all()
    return {int(r[0]): int(r[1]) for r in rows}


# ====================================================================== 密码
def _resolve_password(ds: Datasource) -> str:
    try:
        return decrypt_secret(ds.password_enc)
    except ValueError as exc:
        raise validation_error("数据源密码解密失败：MASTER_KEY 可能已变更，请重新填写密码") from exc


# ====================================================================== CRUD
def get_ds(db: Session, ds_id: int) -> Datasource:
    ds = db.get(Datasource, ds_id)
    if ds is None:
        raise not_found("数据源")
    return ds


def list_ds(
    db: Session,
    *,
    keyword: str | None = None,
    type: str | None = None,
    status: str | None = None,
    enabled: bool | None = None,
) -> list[dict[str, Any]]:
    stmt = select(Datasource)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(Datasource.name.like(like) | Datasource.host.like(like))
    if type:
        stmt = stmt.where(Datasource.type == type)
    if status:
        stmt = stmt.where(Datasource.status == status)
    if enabled is not None:
        stmt = stmt.where(Datasource.enabled.is_(enabled))
    stmt = stmt.order_by(Datasource.id.asc())
    rows = db.execute(stmt).scalars().all()
    counts = _resource_counts(db, [r.id for r in rows])
    return [serialize_ds(r, counts.get(r.id)) for r in rows]


def create_ds(db: Session, data: dict[str, Any], *, created_by: int | None = None) -> Datasource:
    name = (data.get("name") or "").strip()
    dup = db.execute(select(Datasource.id).where(Datasource.name == name)).scalars().first()
    if dup:
        raise conflict("DATASOURCE_NAME_TAKEN", f"数据源名称「{name}」已存在")
    ds_type = data["type"]
    port = data.get("port") or DEFAULT_PORTS.get(ds_type) or 0
    if not port:
        raise validation_error("端口必填")
    password = data.pop("password", None)
    payload = {k: v for k, v in data.items() if k not in ("password", "port")}
    ds = Datasource(
        **payload,
        port=port,
        password_enc=encrypt_secret(password) if password else None,
        status=STATUS_UNKNOWN,
        created_by=created_by,
    )
    db.add(ds)
    db.flush()
    return ds


def update_ds(db: Session, ds_id: int, data: dict[str, Any]) -> Datasource:
    ds = get_ds(db, ds_id)
    password = data.pop("password", None)
    if "name" in data and data["name"]:
        dup = db.execute(
            select(Datasource.id).where(Datasource.name == data["name"], Datasource.id != ds_id)
        ).scalars().first()
        if dup:
            raise conflict("DATASOURCE_NAME_TAKEN", f"数据源名称「{data['name']}」已存在")
    for k, v in data.items():
        if k == "port" and v is None:
            continue
        setattr(ds, k, v)
    if password:  # 留空 = 不修改
        ds.password_enc = encrypt_secret(password)
    db.flush()
    return ds


def delete_ds(db: Session, ds_id: int) -> None:
    ds = get_ds(db, ds_id)
    try:
        from app.modules.resource.models import Resource
    except ImportError:  # pragma: no cover
        Resource = None  # type: ignore[assignment]
    if Resource is not None:
        used = db.execute(select(func.count()).select_from(Resource).where(Resource.ds_id == ds_id)).scalar() or 0
        if used:
            raise conflict(
                "RESOURCE_IN_USE",
                f"该数据源下还有 {used} 个资源，请先迁移或删除相关资源",
                {"resource_count": int(used)},
            )
    # 动态台账（docs/31 §5.1 / R5）：被引用时**拦住删除**，不留给"Tab 静默消失"。
    # 无物理外键 → 只能服务层查；台账定义本身保留 sql_text，删了数据源就再也跑不通了。
    try:
        from app.modules.ledger_dynamic.models import LedgerDynamicDef
    except ImportError:  # pragma: no cover - 未装动态台账模块时不影响数据源删除
        LedgerDynamicDef = None  # type: ignore[assignment]
    if LedgerDynamicDef is not None:
        refs = (
            db.execute(
                select(LedgerDynamicDef.name, LedgerDynamicDef.code).where(LedgerDynamicDef.ds_id == ds_id)
            )
            .all()
        )
        if refs:
            names = [str(r[0]) for r in refs]
            raise conflict(
                "DATASOURCE_IN_USE_BY_LEDGER",
                f"该数据源还被 {len(refs)} 个动态台账使用（{'、'.join(names)}），请先改绑或删除这些台账",
                {"ledger_count": len(refs), "ledger_names": names, "ledger_codes": [str(r[1]) for r in refs]},
            )
    db.delete(ds)
    db.flush()


# ====================================================================== 连接
def _conn_params(
    ds_type: str,
    host: str,
    port: int,
    database: str | None,
    username: str | None,
    password: str,
    conn_options: dict | None,
    readonly: bool = True,
) -> dict[str, Any]:
    """统一连接参数（不含敏感信息日志）。"""
    opts = conn_options or {}
    timeout = int(opts.get("timeout_sec") or CONNECT_TIMEOUT_SEC)
    timeout = max(1, min(timeout, 30))
    return {
        "type": ds_type,
        "host": host,
        "port": int(port),
        "database": database or None,
        "user": username or "",
        "password": password or "",
        "timeout": timeout,
        "ssl": bool(opts.get("ssl")),
        # 只读账号开关（数据源 `readonly`）：默认 True → 会话强制只读
        "readonly": bool(readonly),
    }


def _mysql_connect(p: dict[str, Any]):
    import pymysql

    kwargs: dict[str, Any] = {
        "host": p["host"],
        "port": p["port"],
        "user": p["user"],
        "password": p["password"],
        "connect_timeout": p["timeout"],
        "read_timeout": p["timeout"],
        "write_timeout": p["timeout"],
        "charset": "utf8mb4",
        "autocommit": True,
    }
    if p["database"]:
        kwargs["database"] = p["database"]
    conn = pymysql.connect(**kwargs)
    # 连接测试/方言探测同样受「只读账号」开关控制：默认只读（Doris 老版本不支持该语句时忽略，SQL 仍逐条校验）
    if p.get("readonly", True):
        try:
            with conn.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
        except Exception:  # noqa: BLE001 - Doris/MySQL 5.6 等不识别该语句，不影响只读承诺（SQL 仍经校验）
            pass
    return conn


def _pg_connect(p: dict[str, Any]):
    import psycopg2

    kwargs: dict[str, Any] = {
        "host": p["host"],
        "port": p["port"],
        "user": p["user"],
        "password": p["password"],
        "connect_timeout": p["timeout"],
        # 会话只读（与 adapters/pg.py 同口径）：默认强制只读，写操作在源库侧直接被拒绝；关闭开关则用读写会话
        "options": f"-c statement_timeout={p['timeout'] * 1000}"
        + (" -c default_transaction_read_only=on" if p.get("readonly", True) else ""),
    }
    if p["database"]:
        kwargs["dbname"] = p["database"]
    if p["ssl"]:
        kwargs["sslmode"] = "require"
    conn = psycopg2.connect(**kwargs)
    try:
        conn.set_session(readonly=bool(p.get("readonly", True)), autocommit=True)
    except Exception:  # noqa: BLE001
        pass
    return conn


def _connect(p: dict[str, Any]):
    if p["type"] in ("mysql", "doris"):
        return _mysql_connect(p), "mysql"
    if p["type"] in ("pgsql", "libra"):
        return _pg_connect(p), "pgsql"
    raise validation_error(f"不支持的数据源类型：{p['type']}")


def _readonly_execute(cur, sql: str, params: Any = None, *, kind: str = ""):
    """执行一条只读语句：先过统一只读闸门（与巡检适配器同一把尺子），再执行。"""
    assert_readonly_sql(sql)
    if params is None:
        cur.execute(sql)
    else:
        cur.execute(sql, params)
    return cur.fetchall() if cur.description else []


def _classify_error(exc: Exception) -> str:
    name = exc.__class__.__name__.lower()
    msg = str(exc).lower()
    if "timeout" in name or "timed out" in msg:
        return "timeout"
    if "auth" in msg or "access denied" in msg or "password" in msg or "1045" in msg or "password authentication" in msg:
        return "auth"
    if "unknown database" in msg or "does not exist" in msg or "1049" in msg:
        return "database"
    if "permission" in msg or "denied" in msg:
        return "permission"
    if "refused" in msg or "getaddrinfo" in msg or "name or service not known" in msg or "could not translate" in msg:
        return "conn"
    return "unknown"


def test_connection(
    *,
    ds_type: str,
    host: str,
    port: int | None = None,
    database: str | None = None,
    username: str | None = None,
    password: str | None = None,
    conn_options: dict | None = None,
    readonly: bool = True,
) -> dict[str, Any]:
    """连接测试（可传未保存配置）。返回 {ok, latency_ms, server_version, message, error_type}。"""
    if ds_type not in DS_TYPES:
        raise validation_error(f"不支持的数据源类型：{ds_type}")
    port = port or DEFAULT_PORTS.get(ds_type)
    if not port:
        return {"ok": False, "latency_ms": None, "server_version": None, "message": "端口必填", "error_type": "params"}
    params = _conn_params(ds_type, host, port, database, username, password or "", conn_options, readonly=readonly)
    started = time.perf_counter()
    conn = None
    try:
        conn, kind = _connect(params)
        cur = conn.cursor()
        if kind == "mysql":
            rows = _readonly_execute(cur, "SELECT VERSION()", kind=kind)
            version = str(rows[0][0]) if rows else ""
        else:
            rows = _readonly_execute(cur, "SELECT version()", kind=kind)
            version = str(rows[0][0]) if rows else ""
            try:
                _readonly_execute(cur, "SHOW server_version_num", kind=kind)
            except Exception:  # noqa: BLE001 - PG9.2 无该配置项，忽略
                conn.rollback()
        cur.close()
        latency = int((time.perf_counter() - started) * 1000)
        return {"ok": True, "latency_ms": latency, "server_version": version, "message": "连接成功", "error_type": None}
    except Exception as exc:  # noqa: BLE001 - 连接失败是正常业务路径
        latency = int((time.perf_counter() - started) * 1000)
        err_type = _classify_error(exc)
        msg = str(exc).strip().replace("\n", " ")[:500]
        logger.info("数据源连接测试失败 type=%s host=%s port=%s err_type=%s", ds_type, host, port, err_type)
        return {"ok": False, "latency_ms": latency, "server_version": None, "message": msg, "error_type": err_type}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass


def _apply_test_result(db: Session, ds: Datasource, result: dict[str, Any]) -> None:
    ds.last_check_at = now_utc()
    ds.status = STATUS_OK if result.get("ok") else STATUS_FAIL
    ds.last_check_msg = (result.get("message") or "")[:1024] or None
    if result.get("server_version"):
        ds.server_version = str(result["server_version"])[:128]
    db.flush()


def test_saved(db: Session, ds_id: int) -> dict[str, Any]:
    ds = get_ds(db, ds_id)
    result = test_connection(
        ds_type=ds.type,
        host=ds.host,
        port=ds.port,
        database=ds.database_name,
        username=ds.username,
        password=_resolve_password(ds),
        conn_options=ds.conn_options,
        readonly=getattr(ds, "readonly", True),
    )
    _apply_test_result(db, ds, result)
    db.commit()
    return result


def test_unsaved(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """可传已存 id（不传密码则复用已存密码），也可完全未保存的配置。"""
    ds_id = payload.get("id")
    stored: Datasource | None = db.get(Datasource, ds_id) if ds_id else None
    if ds_id and stored is None:
        raise not_found("数据源")
    ds_type = payload.get("type") or (stored.type if stored else None)
    if not ds_type:
        raise validation_error("type 必填")
    host = payload.get("host") or (stored.host if stored else None)
    if not host:
        raise validation_error("host 必填")
    password = payload.get("password")
    if password is None and stored is not None:
        password = _resolve_password(stored)
    result = test_connection(
        ds_type=ds_type,
        host=host,
        port=payload.get("port") or (stored.port if stored else DEFAULT_PORTS.get(ds_type)),
        database=payload.get("database_name") if payload.get("database_name") is not None else (stored.database_name if stored else None),
        username=payload.get("username") if payload.get("username") is not None else (stored.username if stored else None),
        password=password,
        conn_options=payload.get("conn_options") or (stored.conn_options if stored else None),
        readonly=payload.get("readonly") if payload.get("readonly") is not None else (getattr(stored, "readonly", True) if stored else True),
    )
    if stored is not None:
        _apply_test_result(db, stored, result)
        db.commit()
    return result


def _detect_pg_dialect(version_num: int | None, version_text: str | None = None) -> str:
    """PG9.2/Libra → pg_legacy（<100000）；PG10+ → pg10。"""
    if version_num:
        return "pg_legacy" if int(version_num) < 100000 else "pg10"
    # 兜底：从版本号文本解析主版本
    text = (version_text or "").strip()
    try:
        major = int(text.split(".")[0].split()[0])
        return "pg_legacy" if major < 10 else "pg10"
    except (ValueError, IndexError):
        return "pg10"


def probe(db: Session, ds_id: int) -> dict[str, Any]:
    """方言/版本探测：pgsql/libra 返回 server_version_num 并判断 pg_legacy(<10)/pg10。"""
    ds = get_ds(db, ds_id)
    params = _conn_params(
        ds.type, ds.host, ds.port, ds.database_name, ds.username, _resolve_password(ds), ds.conn_options,
        readonly=getattr(ds, "readonly", True),
    )
    started = time.perf_counter()
    conn = None
    try:
        conn, kind = _connect(params)
        cur = conn.cursor()
        caps: dict[str, Any] = {}
        version_num: int | None = None
        if kind == "mysql":
            rows = _readonly_execute(cur, "SELECT VERSION()", kind=kind)
            version = str(rows[0][0]) if rows else ""
            rows = _readonly_execute(cur, "SELECT @@version_comment", kind=kind)
            caps["version_comment"] = rows[0][0] if rows else None
            caps["is_doris"] = bool(caps.get("version_comment") and "doris" in str(caps["version_comment"]).lower())
            dialect = "doris" if (ds.type == "doris" or caps["is_doris"]) else "mysql"
            caps["database_count"] = len(_readonly_execute(cur, "SHOW DATABASES", kind=kind))
        else:
            try:
                rows = _readonly_execute(cur, "SHOW server_version_num", kind=kind)
                version_num = int(rows[0][0]) if rows else None
            except Exception:  # noqa: BLE001 - PG 9.2 无该 GUC，回退解析 version()
                conn.rollback()
            if version_num is None:
                rows = _readonly_execute(cur, "SELECT current_setting('server_version')", kind=kind)
                version = str(rows[0][0]) if rows else "0"
                version_num = _version_text_to_num(version)
            else:
                rows = _readonly_execute(cur, "SELECT version()", kind=kind)
                version = str(rows[0][0]) if rows else ""
            dialect = _detect_pg_dialect(version_num, version)
            caps["is_libra"] = ds.type == "libra" or "libra" in version.lower() or version_num < 100000
            try:
                rows = _readonly_execute(cur, "SELECT current_schema()", kind=kind)
                caps["current_schema"] = rows[0][0] if rows else None
            except Exception:  # noqa: BLE001
                conn.rollback()
        cur.close()
        latency = int((time.perf_counter() - started) * 1000)
        ds.server_version = str(version)[:128]
        ds.pg_dialect = dialect if kind == "pgsql" else None
        ds.last_check_at = now_utc()
        ds.status = STATUS_OK
        ds.last_check_msg = "探测成功"
        db.commit()
        return {
            "ok": True,
            "server_version": version,
            "server_version_num": version_num,
            "dialect": dialect,
            "latency_ms": latency,
            "message": "探测成功",
            "capabilities": caps,
        }
    except Exception as exc:  # noqa: BLE001
        latency = int((time.perf_counter() - started) * 1000)
        msg = str(exc).strip().replace("\n", " ")[:500]
        ds.last_check_at = now_utc()
        ds.status = STATUS_FAIL
        ds.last_check_msg = msg
        db.commit()
        return {
            "ok": False,
            "server_version": None,
            "server_version_num": None,
            "dialect": None,
            "latency_ms": latency,
            "message": msg,
            "capabilities": {},
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass


def _version_text_to_num(text: str) -> int | None:
    """'9.2.4' → 90204；'14.2' → 140002。"""
    parts = (text or "").strip().split(".")[:3]
    try:
        nums = [int("".join(ch for ch in p if ch.isdigit()) or 0) for p in parts]
    except ValueError:
        return None
    while len(nums) < 3:
        nums.append(0)
    return nums[0] * 10000 + nums[1] * 100 + nums[2]


def list_objects(db: Session, ds_id: int, schema: str | None = None) -> list[dict[str, Any]]:
    """列出数据源下的表/视图（V1：批量纳管用）。"""
    ds = get_ds(db, ds_id)
    params = _conn_params(
        ds.type, ds.host, ds.port, ds.database_name, ds.username, _resolve_password(ds), ds.conn_options,
        readonly=getattr(ds, "readonly", True),
    )
    conn = None
    try:
        conn, kind = _connect(params)
        cur = conn.cursor()
        out: list[dict[str, Any]] = []
        if kind == "mysql":
            db_name = schema or ds.database_name
            if not db_name:
                names = [r[0] for r in _readonly_execute(cur, "SHOW DATABASES", kind=kind) if r[0] not in ("information_schema", "mysql", "performance_schema", "sys")]
                for n in names[:100]:
                    out.extend(_mysql_tables(cur, n))
            else:
                out.extend(_mysql_tables(cur, db_name))
        else:
            pg_rows = _readonly_execute(
                cur,
                """
                SELECT table_schema, table_name, table_type
                FROM information_schema.tables
                WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
                  AND (%s IS NULL OR table_schema = %s)
                ORDER BY table_schema, table_name
                LIMIT %s
                """,
                (schema, schema, MAX_COUNT),
                kind=kind,
            )
            for sch, name, ttype in pg_rows:
                out.append(
                    {
                        "schema_name": sch,
                        "object_name": name,
                        "object_type": "VIEW" if str(ttype).upper() == "VIEW" else "TABLE",
                        "comment": None,
                    }
                )
        cur.close()
        return out[:MAX_COUNT]
    except Exception as exc:  # noqa: BLE001
        raise AppError("DS_CONNECT_FAILED", f"列举对象失败：{str(exc)[:300]}", 502) from exc
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass


def _mysql_tables(cur, db_name: str) -> list[dict[str, Any]]:
    rows = _readonly_execute(
        cur,
        "SELECT table_name, table_type, table_comment FROM information_schema.tables "
        "WHERE table_schema = %s ORDER BY table_name LIMIT %s",
        (db_name, MAX_COUNT),
        kind="mysql",
    )
    return [
        {
            "schema_name": db_name,
            "object_name": name,
            "object_type": "VIEW" if str(ttype).upper() == "VIEW" else "TABLE",
            "comment": (comment or None),
        }
        for name, ttype, comment in rows
    ]
