"""巡检模块业务层（docs/05 §4~§7、docs/10 §6）。

对外提供（worker 复用，router 只做参数校验与鉴权）：
- 计划 CRUD：`list_plans / create_plan / update_plan / delete_plan / run_plan_now`
- 队列：`claim_jobs`（`FOR UPDATE SKIP LOCKED`；SQLite 降级普通 select）、`enqueue_job / finish_job / requeue_normalize`
- 执行：`run_job`（取配置 → 调用适配器 → 落库）；`run_once`（本进程内同步执行，供 worker）
- 落库：`save_probe_result`（snapshot + daily_metric + state_event + resource 状态字段）
- **资源状态字段唯一写入口**：`update_resource_state(db, resource_id, **fields)`
  （`resource` 表 owner 为 backend-1；本模块只写 `last_update_time/last_check_time/last_check_duration_ms/
  today_delta/row_count/state` 等"状态字段"，所有写入集中在本函数，便于审计与回滚）
- 查询：`timeline / series / partitions / overview / list_jobs`
- 调度：`schedule_due_plans`（scheduler 每 tick 调用）、`next_run_time`
"""
from __future__ import annotations

import hashlib
import math
import random
from datetime import date, datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import delete, desc, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.adapters import (
    Budget,
    DataSourceConf,
    Mode,
    ProbeRequest,
    ProbeResult,
    ResourceConf,
    get_adapter,
    inferred_expected_partitions,
    sanitize_error_message,
    stringify_value,
    to_epoch_seconds,
)
from app.core.errors import AppError, conflict, not_found, validation_error
from app.core.logging import get_logger
from app.core.pagination import PageParams
from app.core.permissions import CurrentUser, visible_resource_ids_subquery
from app.core.timeutil import as_iso, local_date_of, now_utc, today_local
from app.db.session import SessionLocal
from app.modules.inspect.models import (
    EVENT_CHECK_FAILED,
    EVENT_RECOVERED,
    EVENT_STATE_CHANGE,
    EVENT_UPDATE_DETECTED,
    JOB_FAILED,
    JOB_FINISHED_STATUSES,
    JOB_QUEUED,
    JOB_RUNNING,
    JOB_SKIPPED,
    JOB_SUCCESS,
    JOB_TIMEOUT,
    InspectJob,
    InspectPlan,
    InspectSnapshot,
    ResourceDailyMetric,
    ResourceStateEvent,
    TRIGGER_MANUAL_PLAN,
    TRIGGER_MANUAL_RESOURCE,
    TRIGGER_SCHEDULE,
)

logger = get_logger(__name__)

# 资源状态字段（唯一写入口允许的字段白名单）
RESOURCE_STATE_FIELDS = {
    "last_update_time",
    "last_check_time",
    "last_check_duration_ms",
    "today_delta",
    "row_count",
    "state",
    "update_mode",
    "inspect_interval_sec",
    "timeout_sec",
    "count_strategy",
    "time_column",
}

# ------------------------------------------------------------------ 模型发现（跨模块只读）
_MODEL_NAME_HINTS: dict[str, tuple[str, ...]] = {
    "resource": ("Resource",),
    "datasource": ("DataSource", "Datasource", "DsDatasource"),
    "user": ("SysUser",),
}
_model_cache: dict[str, Any] = {}


def _resolve_model(module_path: str, key: str):
    """延迟 import 其他模块的 ORM 模型（对方未实现时返回 None，保证本模块可独立运行/测试）。"""
    cache_key = f"{module_path}:{key}"
    if cache_key in _model_cache:
        return _model_cache[cache_key]
    model = None
    try:
        mod = __import__(module_path, fromlist=["models"])
        for hint in _MODEL_NAME_HINTS.get(key, (key,)):
            cand = getattr(mod, hint, None)
            if cand is not None and hasattr(cand, "__tablename__"):
                model = cand
                break
        if model is None:  # 兜底：按 table 名匹配
            wanted = {"resource": "resource", "datasource": "ds_datasource", "user": "sys_user"}[key]
            for attr in dir(mod):
                cand = getattr(mod, attr, None)
                if hasattr(cand, "__tablename__") and getattr(cand, "__tablename__", "") == wanted:
                    model = cand
                    break
    except Exception:  # noqa: BLE001 - 对方模块可能尚未就绪
        model = None
    _model_cache[cache_key] = model
    return model


def get_resource_model():
    return _resolve_model("app.modules.resource.models", "resource")


def get_datasource_model():
    return _resolve_model("app.modules.datasource.models", "datasource")


def get_user_model():
    return _resolve_model("app.modules.user.models", "user")


def reset_model_cache() -> None:
    """测试用：其它模块模型就绪后清除缓存。"""
    _model_cache.clear()


def _col(model, *names: str):
    for n in names:
        c = getattr(model, n, None)
        if c is not None:
            return c
    return None


def _value(obj, *names: str, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        for n in names:
            if n in obj:
                return obj[n]
        return default
    for n in names:
        if hasattr(obj, n):
            v = getattr(obj, n)
            if v is not None:
                return v
    return default


def resource_display_name(r) -> str:
    if r is None:
        return "-"
    schema = _value(r, "schema_name")
    obj = _value(r, "object_name", "name", default="")
    display = _value(r, "display_name")
    base = f"{schema}.{obj}" if schema else str(obj)
    return f"{base} ({display})" if display and display != base else base


# ------------------------------------------------------------------ 资源状态字段唯一写入口
def update_resource_state(db: Session, resource_id: int, **fields: Any) -> bool:
    """**resource 表状态字段的唯一写入口**（见 UNIT-backend-2.md 声明）。

    只允许写 `RESOURCE_STATE_FIELDS` 中的字段；resource 模型由 backend-1 拥有，
    这里用 Core update（不依赖其 ORM 类是否存在）——模型不存在时（单测环境）静默跳过。
    """
    bad = set(fields) - RESOURCE_STATE_FIELDS
    if bad:
        raise ValueError(f"update_resource_state 拒绝写入非状态字段：{sorted(bad)}")
    if not fields:
        return False
    model = get_resource_model()
    if model is None:
        return False
    cols = {k: v for k, v in fields.items() if getattr(model, k, None) is not None}
    if not cols:
        return False
    db.execute(update(model).where(model.id == resource_id).values(**cols))
    return True


def resource_state_fields(resource) -> dict[str, Any]:
    """读取资源上"本模块关心的状态字段"（不存在时为 None）。"""
    if resource is None:
        return {}
    return {
        "id": _value(resource, "id"),
        "enabled": _value(resource, "enabled", default=True),
        "update_mode": _value(resource, "update_mode", default="B"),
        "time_column": _value(resource, "time_column"),
        "time_column_kind": _value(resource, "time_column_kind"),
        "count_strategy": _value(resource, "count_strategy", default="auto"),
        "inspect_interval_sec": _value(resource, "inspect_interval_sec", default=3600),
        "timeout_sec": _value(resource, "timeout_sec", default=10),
        "maintenance_window": _value(resource, "maintenance_window"),
        "state": _value(resource, "state"),
        "last_update_time": _value(resource, "last_update_time"),
    }


def load_resource(db: Session, resource_id: int):
    model = get_resource_model()
    if model is None:
        return None
    return db.get(model, resource_id)


def get_resource_or_404(db: Session, resource_id: int):
    resource = load_resource(db, resource_id)
    if resource is None:
        raise not_found("资源")
    return resource


def visible_resource_ids(db: Session, user: CurrentUser | None) -> set[int] | None:
    """当前用户可见资源 id 集合；None 表示可见全部。"""
    if user is None:
        return None
    model = get_resource_model()
    if model is None:
        return None
    sub = visible_resource_ids_subquery(db, user)
    if sub is None:
        return None
    return set(db.execute(sub).scalars().all())


def ensure_resource_visible(db: Session, user: CurrentUser | None, resource_id: int) -> None:
    ids = visible_resource_ids(db, user)
    if ids is not None and resource_id not in ids:
        raise not_found("资源")


# ------------------------------------------------------------------ 数据源配置
def load_datasource_conf(db: Session, ds_id: int) -> DataSourceConf:
    """从 ds_datasource 读取并解密连接配置；模型未就绪/不存在时抛 AppError。"""
    model = get_datasource_model()
    if model is None:
        raise AppError("DATASOURCE_UNAVAILABLE", "数据源模块未就绪", 503)
    ds = db.get(model, ds_id)
    if ds is None:
        raise not_found("数据源")
    from app.core.security import decrypt_secret

    password = ""
    enc = _value(ds, "password_enc")
    if enc:
        try:
            password = decrypt_secret(enc)
        except Exception:  # noqa: BLE001 - MASTER_KEY 变更等
            password = ""
    return DataSourceConf(
        id=_value(ds, "id"),
        name=_value(ds, "name", default=""),
        type=_value(ds, "type", default="mysql"),
        host=_value(ds, "host", default=""),
        port=int(_value(ds, "port", default=0) or 0),
        database_name=_value(ds, "database_name"),
        username=_value(ds, "username"),
        password=password,
        conn_options=dict(_value(ds, "conn_options", default=None) or {}),
        dialect_json=dict(_value(ds, "dialect_json", default=None) or {}),
        extra_json=dict(_value(ds, "extra_json", default=None) or {}),
        readonly=True if _value(ds, "readonly", default=True) is None else bool(_value(ds, "readonly", default=True)),
    )


def build_probe_request(
    ds: DataSourceConf,
    resource,
    prev: dict[str, Any] | None = None,
    mode: str = Mode.VALUE.value,
    timeout_sec: int | None = None,
) -> ProbeRequest:
    st = resource_state_fields(resource)
    timeout = int(timeout_sec or st.get("timeout_sec") or 10)
    return ProbeRequest(
        ds=ds,
        resource=ResourceConf(
            id=st.get("id"),
            schema_name=_value(resource, "schema_name"),
            object_name=_value(resource, "object_name", default=""),
            object_type=_value(resource, "object_type", default="TABLE"),
            update_mode=st.get("update_mode") or "B",
            time_column=st.get("time_column"),
            time_column_kind=st.get("time_column_kind"),
            count_strategy=st.get("count_strategy") or "auto",
            timeout_sec=timeout,
        ),
        budget=Budget(
            timeout_sec=timeout,
            allow_exact_count=bool((_value(resource, "conn_options") or {}).get("allow_exact_count", True))
            if isinstance(_value(resource, "conn_options"), dict)
            else True,
        ),
        mode=mode,
        prev=prev,
    )


# ------------------------------------------------------------------ cron 计算
def next_run_time(cron_expr: str, base: datetime | None = None) -> datetime:
    """返回下一次执行时间（UTC naive）。使用 croniter（支持 5/6 段）。"""
    from croniter import croniter

    base_local = base or now_utc()
    if not croniter.is_valid(cron_expr):
        raise validation_error(f"cron 表达式不合法：{cron_expr}")
    nxt = croniter(cron_expr, base_local).get_next(datetime)
    return nxt.replace(tzinfo=None) if nxt.tzinfo else nxt


def jitter_seconds(seed: int | str, ratio: float = 0.10, max_seconds: int = 30) -> int:
    """错峰：同一批内按资源/计划 id 打散到分钟内的秒级随机偏移（docs/05 §4）。"""
    rnd = random.Random(f"jitter:{seed}")
    return int(rnd.random() * max_seconds)

def backoff_multiplier(consecutive_fail: int, base: float = 2.0, cap_seconds: int = 1800) -> int:
    """连续失败退避：间隔 × 2^n，上限 cap（settings.COLLECTOR_MAX_BACKOFF_SEC）。"""
    if consecutive_fail <= 0:
        return 0
    return int(min(cap_seconds, 60 * (base ** min(consecutive_fail, 8))))


# ------------------------------------------------------------------ 计划 CRUD
def plan_time_iso(dt: datetime | None) -> str | None:
    """naive UTC → ISO8601 带 Z（与 as_iso 等价，供 router 预览使用）。"""
    return as_iso(dt)


def plan_dict(plan: InspectPlan, resource=None) -> dict[str, Any]:
    return {
        "id": plan.id,
        "resource_id": plan.resource_id,
        "resource_name": resource_display_name(resource) if resource is not None else None,
        "name": plan.name,
        "cron_expr": plan.cron_expr,
        "timezone": plan.timezone,
        "enabled": bool(plan.enabled),
        "next_run_at": as_iso(plan.next_run_at),
        "last_run_at": as_iso(plan.last_run_at),
        "consecutive_fail": plan.consecutive_fail,
        "last_error_type": plan.last_error_type,
        "params_json": plan.params_json or {},
        "created_by": plan.created_by,
        "created_at": as_iso(plan.created_at),
        "updated_at": as_iso(plan.updated_at),
    }


def list_plans(
    db: Session,
    *,
    user: CurrentUser | None = None,
    keyword: str | None = None,
    enabled: bool | None = None,
    resource_id: int | None = None,
    params: PageParams | None = None,
) -> tuple[list[dict[str, Any]], int]:
    params = params or PageParams()
    stmt = select(InspectPlan)
    ids = visible_resource_ids(db, user)
    if ids is not None:
        stmt = stmt.where(InspectPlan.resource_id.in_(list(ids) or {-1}))
    if resource_id:
        stmt = stmt.where(InspectPlan.resource_id == resource_id)
    if enabled is not None:
        stmt = stmt.where(InspectPlan.enabled == bool(enabled))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    stmt = stmt.order_by(desc(InspectPlan.id)).offset(params.offset).limit(params.limit)
    plans = list(db.execute(stmt).scalars().all())

    resource_map = _resource_map(db, [p.resource_id for p in plans])
    if keyword:
        kw = keyword.strip().lower()
        plans = [
            p
            for p in plans
            if kw in (p.name or "").lower() or kw in (resource_display_name(resource_map.get(p.resource_id)) or "").lower()
        ]
        total = len(plans)
    return [plan_dict(p, resource_map.get(p.resource_id)) for p in plans], total


def _resource_map(db: Session, ids: Iterable[int]) -> dict[int, Any]:
    model = get_resource_model()
    ids = list({i for i in ids if i})
    if model is None or not ids:
        return {}
    rows = db.execute(select(model).where(model.id.in_(ids))).scalars().all()
    return {r.id: r for r in rows}


def create_plan(db: Session, data: dict[str, Any], user: CurrentUser | None = None) -> InspectPlan:
    resource_id = int(data.get("resource_id") or 0)
    resource = get_resource_or_404(db, resource_id)
    ensure_resource_visible(db, user, resource_id)
    name = (data.get("name") or "默认计划").strip()
    cron = (data.get("cron_expr") or "").strip() or _cron_from_interval(_value(resource, "inspect_interval_sec") or 3600)
    if not cron:
        raise validation_error("cron_expr 不能为空")
    exists = db.execute(
        select(InspectPlan.id).where(InspectPlan.resource_id == resource_id, InspectPlan.name == name)
    ).scalar()
    if exists:
        raise conflict("PLAN_EXISTS", f"资源下已存在同名计划：{name}")
    plan = InspectPlan(
        resource_id=resource_id,
        name=name,
        cron_expr=cron,
        timezone=data.get("timezone") or "Asia/Shanghai",
        enabled=bool(data.get("enabled", True)),
        params_json=data.get("params_json") or {},
        created_by=user.id if user else None,
    )
    if plan.enabled:
        plan.next_run_at = next_run_time(cron) + timedelta(seconds=jitter_seconds(plan.resource_id))
    db.add(plan)
    try:
        db.flush()
    except IntegrityError as exc:  # 并发创建
        db.rollback()
        raise conflict("PLAN_EXISTS", f"资源下已存在同名计划：{name}") from exc
    return plan


def _cron_from_interval(interval_sec: int) -> str:
    interval = max(60, int(interval_sec or 3600))
    minutes = max(1, interval // 60)
    return "*/60 * * * *" if minutes >= 60 else f"*/{minutes} * * * *"


def update_plan(db: Session, plan_id: int, data: dict[str, Any], user: CurrentUser | None = None) -> InspectPlan:
    plan = db.get(InspectPlan, plan_id)
    if plan is None:
        raise not_found("巡检计划")
    ensure_resource_visible(db, user, plan.resource_id)
    if "name" in data and data["name"]:
        plan.name = str(data["name"]).strip()
    if "cron_expr" in data and data["cron_expr"]:
        plan.cron_expr = str(data["cron_expr"]).strip()
        plan.next_run_at = next_run_time(plan.cron_expr) if plan.enabled else None
    if "timezone" in data and data["timezone"]:
        plan.timezone = str(data["timezone"])
    if "params_json" in data:
        plan.params_json = data["params_json"] or {}
    if "enabled" in data and data["enabled"] is not None:
        enabled = bool(data["enabled"])
        if enabled and not plan.enabled:
            plan.next_run_at = next_run_time(plan.cron_expr) + timedelta(seconds=jitter_seconds(plan.resource_id))
        if not enabled:
            plan.next_run_at = None
        plan.enabled = enabled
    db.flush()
    return plan


def delete_plan(db: Session, plan_id: int, user: CurrentUser | None = None) -> None:
    plan = db.get(InspectPlan, plan_id)
    if plan is None:
        raise not_found("巡检计划")
    ensure_resource_visible(db, user, plan.resource_id)
    db.execute(delete(InspectJob).where(InspectJob.plan_id == plan_id, InspectJob.status == JOB_QUEUED))
    db.delete(plan)
    db.flush()


def ensure_default_plan(db: Session, resource, user_id: int | None = None) -> InspectPlan:
    """资源没有计划时按巡检周期建一个默认计划（资源创建/首次巡检时调用）。"""
    rid = _value(resource, "id")
    plan = db.execute(
        select(InspectPlan).where(InspectPlan.resource_id == rid).order_by(InspectPlan.id).limit(1)
    ).scalars().first()
    if plan is not None:
        return plan
    interval = int(_value(resource, "inspect_interval_sec", default=3600) or 3600)
    plan = InspectPlan(
        resource_id=rid,
        name="默认计划",
        cron_expr=_cron_from_interval(interval),
        enabled=bool(_value(resource, "enabled", default=True)),
        params_json={},
        created_by=user_id,
    )
    plan.next_run_at = next_run_time(plan.cron_expr) if plan.enabled else None
    db.add(plan)
    db.flush()
    return plan


# ------------------------------------------------------------------ 队列
def enqueue_job(
    db: Session,
    plan: InspectPlan | None,
    resource_id: int,
    *,
    trigger_type: str = TRIGGER_SCHEDULE,
    due_at: datetime | None = None,
    created_by: int | None = None,
    ds_id: int | None = None,
    dedup: bool = False,
) -> InspectJob:
    """入队一个检查任务；`dedup=True` 时若已有同资源的 queued 任务则复用（避免 check-now 刷屏）。"""
    if dedup:
        existing = db.execute(
            select(InspectJob)
            .where(InspectJob.resource_id == resource_id, InspectJob.status == JOB_QUEUED)
            .order_by(InspectJob.id.desc())
            .limit(1)
        ).scalars().first()
        if existing is not None:
            return existing
    job = InspectJob(
        plan_id=plan.id if plan is not None else None,
        resource_id=resource_id,
        ds_id=ds_id,
        trigger_type=trigger_type,
        due_at=due_at or now_utc(),
        status=JOB_QUEUED,
        created_by=created_by,
    )
    db.add(job)
    db.flush()
    return job


def run_plan_now(db: Session, plan_id: int, user: CurrentUser | None = None) -> InspectJob:
    plan = db.get(InspectPlan, plan_id)
    if plan is None:
        raise not_found("巡检计划")
    ensure_resource_visible(db, user, plan.resource_id)
    job = enqueue_job(db, plan, plan.resource_id, trigger_type=TRIGGER_MANUAL_PLAN, created_by=user.id if user else None)
    plan.last_run_at = now_utc()
    return job


def check_now(db: Session, resource_id: int, user: CurrentUser | None = None) -> InspectJob:
    """资源"立即巡检"：确保有启用的计划（没有则建默认计划），入队一个 queued 任务。"""
    resource = get_resource_or_404(db, resource_id)
    ensure_resource_visible(db, user, resource_id)
    if not _value(resource, "enabled", default=True):
        raise AppError("RESOURCE_DISABLED", "资源已停用，不能巡检", 409)
    plan = ensure_default_plan(db, resource, user.id if user else None)
    return enqueue_job(
        db,
        plan,
        resource_id,
        trigger_type=TRIGGER_MANUAL_RESOURCE,
        created_by=user.id if user else None,
        ds_id=_value(resource, "ds_id"),
        dedup=True,
    )


def per_datasource_limits(db: Session) -> dict[int, int]:
    """各数据源的最大并发（`conn_options.max_concurrency`，默认 settings.COLLECTOR_DATA_SOURCE_CONCURRENCY）。"""
    from app.core.config import settings

    model = get_datasource_model()
    default = int(getattr(settings, "COLLECTOR_DATA_SOURCE_CONCURRENCY", 4) or 4)
    if model is None:
        return {}
    out: dict[int, int] = {}
    for ds in db.execute(select(model)).scalars().all():
        opts = _value(ds, "conn_options") or {}
        try:
            out[ds.id] = max(1, int((opts or {}).get("max_concurrency") or default))
        except (TypeError, ValueError):
            out[ds.id] = default
    return out


def _supports_skip_locked(db: Session) -> bool:
    try:
        return db.get_bind().dialect.name != "sqlite"
    except Exception:  # noqa: BLE001
        return False


def claim_jobs(
    db: Session,
    worker_id: str,
    limit: int = 4,
    *,
    ds_concurrency: dict[int, int] | None = None,
    per_ds_limit: int | None = None,
    lease_seconds: int = 300,
) -> list[InspectJob]:
    """抢占待执行任务（`FOR UPDATE SKIP LOCKED`；SQLite 降级普通 select）。

    - 只抢 `status=queued` 且 `due_at<=now` 的任务；
    - 顺手回收"僵尸 running"（worker 崩溃，started_at 超过 lease_seconds）；
    - `per_ds_limit`：同一批内每个数据源最多 N 个（配合 runner 的 per-datasource 信号量）。
    """
    now = now_utc()
    reclaim_stale(db, lease_seconds=lease_seconds)
    stmt = (
        select(InspectJob)
        .where(InspectJob.status == JOB_QUEUED, InspectJob.due_at <= now)
        .order_by(InspectJob.due_at.asc(), InspectJob.id.asc())
        .limit(max(1, limit * 4))
    )
    if _supports_skip_locked(db):
        stmt = stmt.with_for_update(skip_locked=True)
    jobs = list(db.execute(stmt).scalars().all())
    if per_ds_limit:
        taken: dict[int | None, int] = {}
        selected: list[InspectJob] = []
        for job in jobs:
            used = taken.get(job.ds_id, 0)
            if ds_concurrency is not None and job.ds_id in ds_concurrency:
                used = max(used, ds_concurrency.get(job.ds_id, 0))
            if per_ds_limit and used >= per_ds_limit:
                continue
            taken[job.ds_id] = used + 1
            selected.append(job)
            if len(selected) >= limit:
                break
        jobs = selected
    else:
        jobs = jobs[:limit]
    for job in jobs:
        job.status = JOB_RUNNING
        job.worker_id = worker_id
        job.started_at = now
        job.attempt = (job.attempt or 0) + 1
        job.error_type = None
        job.error_msg = None
    db.flush()
    return jobs


def reclaim_stale(db: Session, lease_seconds: int = 300) -> int:
    """回收超时未结束的 running 任务（worker 崩溃场景），置回 queued 以便重试。"""
    deadline = now_utc() - timedelta(seconds=max(60, lease_seconds))
    stmt = select(InspectJob.id).where(InspectJob.status == JOB_RUNNING, InspectJob.started_at < deadline)
    ids = list(db.execute(stmt).scalars().all())
    if not ids:
        return 0
    db.execute(
        update(InspectJob)
        .where(InspectJob.id.in_(ids))
        .values(status=JOB_QUEUED, worker_id=None, error_type=None, error_msg="worker 中断，已重新入队")
    )
    return len(ids)


def finish_job(
    db: Session,
    job: InspectJob,
    status: str,
    *,
    error_type: str | None = None,
    error_msg: str | None = None,
    duration_ms: int | None = None,
    skip_reason: str | None = None,
    snapshot_id: int | None = None,
) -> None:
    job.status = status
    job.finished_at = now_utc()
    job.duration_ms = duration_ms if duration_ms is not None else job.duration_ms
    job.error_type = error_type
    job.error_msg = sanitize_error_message(error_msg, limit=2000) if error_msg else None
    job.skip_reason = skip_reason
    if snapshot_id is not None:
        job.snapshot_id = snapshot_id
    db.flush()


# ------------------------------------------------------------------ 上一次快照
def last_snapshot(db: Session, resource_id: int, before_id: int | None = None) -> InspectSnapshot | None:
    stmt = (
        select(InspectSnapshot)
        .where(InspectSnapshot.resource_id == resource_id, InspectSnapshot.error_type.is_(None))
        .order_by(InspectSnapshot.checked_at.desc(), InspectSnapshot.id.desc())
        .limit(1)
    )
    if before_id is not None:
        stmt = stmt.where(InspectSnapshot.id < before_id)
    return db.execute(stmt).scalars().first()


def snapshot_prev_dict(snap: InspectSnapshot | None) -> dict[str, Any] | None:
    if snap is None:
        return None
    return {
        "row_count": snap.row_count,
        "max_value": snap.max_value,
        "checked_at": snap.checked_at,
        "partition_count": snap.partition_count,
        "newest_partition": snap.newest_partition,
        "delta_rows": snap.delta_rows,
    }


# ------------------------------------------------------------------ 执行一次
def _in_maintenance_window(resource, now: datetime | None = None) -> tuple[bool, str | None]:
    """维护窗口 [{cron|from,to,reason}]：命中则本次只轻量化/跳过（docs/05 §4-4）。"""
    windows = _value(resource, "maintenance_window")
    if not windows:
        return False, None
    now = now or now_utc()
    if not isinstance(windows, list):
        return False, None
    from croniter import croniter

    for w in windows:
        if not isinstance(w, dict):
            continue
        reason = w.get("reason") or "维护窗口"
        try:
            start = w.get("from")
            end = w.get("to")
            if start and end:
                s, e = _parse_dt(start), _parse_dt(end)
                if s and e and s <= now <= e:
                    return True, reason
            cron = w.get("cron")
            if cron and croniter.is_valid(cron) and croniter.match(cron, now):
                return True, reason
        except Exception:  # noqa: BLE001
            continue
    return False, None


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            return None
    return None


def run_job(db: Session, job: InspectJob, worker_id: str | None = None) -> dict[str, Any]:
    """执行一个已 claim 的 job 并落库；返回结果摘要。不抛异常（错误写进 job）。"""
    resource = load_resource(db, job.resource_id)
    if resource is None:
        finish_job(db, job, JOB_FAILED, error_type="resource", error_msg="资源不存在或已删除")
        return {"job_id": job.id, "status": JOB_FAILED}
    if not _value(resource, "enabled", default=True):
        finish_job(db, job, JOB_SKIPPED, skip_reason="资源已停用")
        return {"job_id": job.id, "status": JOB_SKIPPED}
    in_window, reason = _in_maintenance_window(resource)
    if in_window:
        finish_job(db, job, JOB_SKIPPED, skip_reason=f"维护窗口：{reason}")
        return {"job_id": job.id, "status": JOB_SKIPPED}

    ds_id = job.ds_id or _value(resource, "ds_id")
    try:
        ds_conf = load_datasource_conf(db, ds_id)
        adapter = get_adapter(ds_conf.type)
    except ValueError as exc:
        finish_job(db, job, JOB_FAILED, error_type="unsupported", error_msg=str(exc))
        return {"job_id": job.id, "status": JOB_FAILED}
    except AppError as exc:
        finish_job(db, job, JOB_FAILED, error_type="conn", error_msg=exc.message)
        return {"job_id": job.id, "status": JOB_FAILED}

    prev_snap = last_snapshot(db, job.resource_id, before_id=job.id)
    update_mode = _value(resource, "update_mode", default="B")
    probe_mode = Mode.PARTITIONS.value if update_mode in ("B", "C") else Mode.VALUE.value
    req = build_probe_request(ds_conf, resource, prev=snapshot_prev_dict(prev_snap), mode=probe_mode)
    if req.mode != Mode.VALUE.value and not adapter.need_partitions(req):
        req.mode = Mode.VALUE.value
    timeout_sec = int(req.budget.timeout_sec or 10)
    started = now_utc()
    try:
        result = _probe_with_timeout(adapter, req, timeout_sec)
    except _ProbeTimeout:
        result = ProbeResult(
            ok=False, error_type="timeout", error_msg=f"采集超时（>{timeout_sec}s）", duration_ms=timeout_sec * 1000
        )
    except Exception as exc:  # noqa: BLE001
        result = ProbeResult(ok=False, error_type="unknown", error_msg=sanitize_error_message(str(exc)), duration_ms=0)
    job.worker_id = worker_id or job.worker_id
    return persist_probe_result(db, job, resource, result, started=started)


class _ProbeTimeout(Exception):
    pass


def _probe_with_timeout(adapter, req: ProbeRequest, timeout_sec: int) -> ProbeResult:
    """客户端超时（第三层保护）：适配器本身有 read_timeout/statement_timeout，这里再兜一层。

    在线程池里执行并在主线程 future.result(timeout) —— 超时后线程可能仍在跑，
    但驱动层 read_timeout 会在 timeout_sec+2 内断开（不会永久占用）。
    """
    from concurrent.futures import ThreadPoolExecutor
    from concurrent.futures import TimeoutError as FutureTimeout

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="probe") as pool:
        future = pool.submit(adapter.probe, req)
        try:
            return future.result(timeout=timeout_sec + 5)
        except FutureTimeout as exc:
            raise _ProbeTimeout() from exc


def persist_probe_result(
    db: Session,
    job: InspectJob,
    resource,
    result: ProbeResult,
    *,
    started: datetime | None = None,
) -> dict[str, Any]:
    """把探测结果落库：snapshot → daily_metric → state_event → resource 状态字段 → job 状态。"""
    now = now_utc()
    started = started or (job.started_at or now)
    checked_at = result.checked_at or now
    duration_ms = result.duration_ms
    if result.ok:
        snap = _write_snapshot(db, job, resource, result, checked_at, job.id)
        daily = update_daily_metric(db, job.resource_id, result, checked_at)
        _emit_state_events(db, resource, result, snap, daily)
        _apply_resource_state(db, resource, result, checked_at)
        new_state = _compute_state(db, job.resource_id, resource, result)
        update_resource_state(
            db,
            job.resource_id,
            state=new_state,
            last_check_time=checked_at,
            last_check_duration_ms=duration_ms,
        )
        finish_job(db, job, JOB_SUCCESS, duration_ms=duration_ms, snapshot_id=snap.id)
        if job.plan_id:
            db.execute(
                update(InspectPlan)
                .where(InspectPlan.id == job.plan_id)
                .values(consecutive_fail=0, last_error_type=None)
            )
        db.flush()
        return {
            "job_id": job.id,
            "status": JOB_SUCCESS,
            "snapshot_id": snap.id,
            "changed": result.changed,
            "row_count": result.row_count,
            "error_type": None,
        }

    # 失败：记失败快照（可追溯 + 供 evaluator 统计连续失败）
    snap = _write_failed_snapshot(db, job, result, checked_at)
    status = JOB_TIMEOUT if result.error_type == "timeout" else JOB_FAILED
    update_resource_state(db, job.resource_id, last_check_time=checked_at, last_check_duration_ms=duration_ms)
    _emit_check_failed_event(db, resource, result, checked_at)
    finish_job(db, job, status, error_type=result.error_type, error_msg=result.error_msg, duration_ms=duration_ms, snapshot_id=snap.id)
    if job.plan_id:
        plan = db.get(InspectPlan, job.plan_id)
        if plan is not None:
            plan.consecutive_fail = (plan.consecutive_fail or 0) + 1
            plan.last_error_type = result.error_type
    db.flush()
    return {
        "job_id": job.id,
        "status": status,
        "snapshot_id": snap.id,
        "changed": False,
        "error_type": result.error_type,
        "error_msg": result.error_msg,
    }


def _write_snapshot(
    db: Session, job: InspectJob, resource, result: ProbeResult, checked_at: datetime, job_id: int | None
) -> InspectSnapshot:
    snap = InspectSnapshot(
        job_id=job_id,
        resource_id=job.resource_id,
        check_date=local_date_of(checked_at) or today_local(),
        checked_at=checked_at,
        row_count=result.row_count,
        row_count_exact=result.row_count_exact,
        max_value=stringify_value(result.max_value),
        max_value_kind=result.max_value_kind,
        min_value=stringify_value(result.min_value),
        changed=bool(result.changed),
        delta_rows=result.delta_rows,
        delta_max=result.delta_max,
        signature=result.signature,
        partition_count=result.partition_count,
        newest_partition=result.newest_partition,
        partition_summary=[p.__dict__ for p in (result.partition_summary or [])] or None,
        duration_ms=result.duration_ms,
        sampling=False,
        extra_json=result.extra or None,
    )
    db.add(snap)
    db.flush()
    return snap


def _write_failed_snapshot(db: Session, job: InspectJob, result: ProbeResult, checked_at: datetime) -> InspectSnapshot:
    snap = InspectSnapshot(
        job_id=job.id,
        resource_id=job.resource_id,
        check_date=local_date_of(checked_at) or today_local(),
        checked_at=checked_at,
        changed=False,
        duration_ms=result.duration_ms,
        error_type=result.error_type,
        error_msg=sanitize_error_message(result.error_msg, limit=1000),
    )
    db.add(snap)
    db.flush()
    return snap


def _apply_resource_state(db: Session, resource, result: ProbeResult, checked_at: datetime) -> None:
    """更新资源状态字段：只有"检测到更新"才推进 last_update_time（docs/06 §3.1）。"""
    fields: dict[str, Any] = {}
    if result.changed:
        epoch = to_epoch_seconds(result.max_value) if result.max_value_kind in (
            "datetime",
            "date",
            "biz_time",
            "updated_at",
        ) else None
        fields["last_update_time"] = (
            datetime.utcfromtimestamp(epoch) if epoch is not None else checked_at
        )
    if result.row_count is not None:
        fields["row_count"] = int(result.row_count)
    stat_date = local_date_of(checked_at) or today_local()
    today_delta = get_today_delta(db, resource=resource, stat_date=stat_date)
    if today_delta is not None:
        fields["today_delta"] = today_delta
    if fields:
        update_resource_state(db, getattr(resource, "id", None) or 0, **fields)


def get_today_delta(db: Session, resource=None, resource_id: int | None = None, stat_date: date | None = None) -> int | None:
    """资源"当日增量"（自然日 Asia/Shanghai）：
    1. 优先取当日聚合 delta_rows（已 finalize 或模式 A 外）；
    2. 若当日尚未 finalize 且已有今日基准 → 用 row_count_end - row_count_start（实时增量）。
    """
    rid = resource_id or (_value(resource, "id") if resource is not None else None)
    if not rid:
        return None
    stat_date = stat_date or today_local()
    m = db.execute(
        select(ResourceDailyMetric).where(
            ResourceDailyMetric.resource_id == rid, ResourceDailyMetric.stat_date == stat_date
        )
    ).scalars().first()
    if m is None:
        return 0
    finalized = bool((m.extra_json or {}).get("finalized"))
    if finalized or m.row_count_start is None:
        return int(m.delta_rows or 0)
    if m.row_count_end is not None and m.row_count_start is not None:
        return max(0, int(m.row_count_end) - int(m.row_count_start))
    return int(m.delta_rows or 0)


def _emit_state_events(db: Session, resource, result: ProbeResult, snap: InspectSnapshot, daily: ResourceDailyMetric | None) -> None:
    rid = snap.resource_id
    if result.changed:
        db.add(
            ResourceStateEvent(
                resource_id=rid,
                event_type=EVENT_UPDATE_DETECTED,
                detail={
                    "max_value": snap.max_value,
                    "delta_rows": result.delta_rows,
                    "delta_max": result.delta_max,
                    "measured_at": as_iso(snap.checked_at),
                },
                occurred_at=snap.checked_at,
            )
        )
    # 从"失败/未知"恢复
    prev_state = _value(resource, "state")
    if prev_state in ("alert", "warn", "unknown"):
        db.add(
            ResourceStateEvent(
                resource_id=rid,
                event_type=EVENT_RECOVERED,
                from_state=prev_state,
                to_state="ok",
                detail={"reason": "采集成功"},
                occurred_at=snap.checked_at,
            )
        )


def _emit_check_failed_event(db: Session, resource, result: ProbeResult, checked_at: datetime) -> None:
    db.add(
        ResourceStateEvent(
            resource_id=getattr(resource, "id", 0),
            event_type=EVENT_CHECK_FAILED,
            from_state=_value(resource, "state"),
            detail={"error_type": result.error_type, "error_msg": sanitize_error_message(result.error_msg, limit=500)},
            occurred_at=checked_at,
        )
    )


def _compute_state(db: Session, resource_id: int, resource, result: ProbeResult) -> str:
    """资源状态：有未处理预警 → alert/warn；否则 ok。预警联动由 evaluator 在命中后回写。"""
    from app.modules.alert.models import ACTIVE_STATUSES, Alert, CATEGORY_CHECK_FAILED

    rows = db.execute(
        select(Alert.severity).where(Alert.resource_id == resource_id, Alert.status.in_(ACTIVE_STATUSES))
    ).scalars().all()
    if not rows:
        return "ok"
    return "alert" if "P1" in rows else "warn"


# ------------------------------------------------------------------ 日聚合
def update_daily_metric(
    db: Session,
    resource_id: int,
    result: ProbeResult | None,
    checked_at: datetime,
    *,
    finalize: bool = False,
    stat_date: date | None = None,
) -> ResourceDailyMetric:
    """按自然日（Asia/Shanghai）增量累加。

    增量口径（docs/05 §3.2）：
    - 当日首条检查写入 `row_count_start`；
    - 实时增量 = `row_count_end - row_count_start`（行数差）；
    - 若拿到 `delta_max`（单调 ID/时间列的差），累加为 `delta_max_sum` 并与行数差取较大值
      （有删除时行数差会低估）；
    - 跨日固化（`finalize=True`）后 `delta_rows` 不再变动。
    """
    stat_date = stat_date or local_date_of(checked_at) or today_local()
    metric = db.execute(
        select(ResourceDailyMetric).where(
            ResourceDailyMetric.resource_id == resource_id, ResourceDailyMetric.stat_date == stat_date
        )
    ).scalars().first()
    if metric is None:
        metric = ResourceDailyMetric(resource_id=resource_id, stat_date=stat_date, delta_rows=0)
        db.add(metric)
        db.flush()
    if result is None:
        db.flush()
        return metric
    extra = dict(metric.extra_json or {})
    finalized = bool(extra.get("finalized"))
    metric.check_count = int(metric.check_count or 0) + 1
    if result.changed:
        metric.changed_count = int(metric.changed_count or 0) + 1
        if metric.first_update_at is None:
            metric.first_update_at = checked_at
        metric.last_update_at = checked_at
    if not finalized:
        if result.row_count is not None:
            if metric.row_count_start is None:
                metric.row_count_start = int(result.row_count)
            metric.row_count_end = int(result.row_count)
        if result.delta_max is not None and result.changed and result.delta_max >= 0:
            extra["delta_max_sum"] = int(extra.get("delta_max_sum") or 0) + int(result.delta_max)
        by_rows = None
        if metric.row_count_start is not None and metric.row_count_end is not None:
            by_rows = int(metric.row_count_end) - int(metric.row_count_start)
        metric.delta_rows = max(by_rows or 0, int(extra.get("delta_max_sum") or 0), 0)
        if result.partition_count is not None:
            prev_pc = extra.get("partition_count_last")
            if prev_pc is not None and int(prev_pc) != int(result.partition_count):
                metric.partition_changed = int(result.partition_count) - int(prev_pc)
            extra["partition_count_last"] = int(result.partition_count)
    if result.max_value is not None:
        metric.max_value = stringify_value(result.max_value)
    metric.status = "ok" if result.ok else "missed"
    if finalize:
        extra["finalized"] = True
        extra["finalized_at"] = as_iso(now_utc())
    metric.extra_json = extra
    metric.updated_at = now_utc()
    db.flush()
    return metric


def finalize_day(db: Session, stat_date: date) -> dict[str, int]:
    """固化某日聚合（每日 00:05 补算昨日；epoch 当天也可手动触发）。"""
    rows = db.execute(select(ResourceDailyMetric).where(ResourceDailyMetric.stat_date == stat_date)).scalars().all()
    n = 0
    for m in rows:
        extra = dict(m.extra_json or {})
        if extra.get("finalized"):
            continue
        extra["finalized"] = True
        extra["finalized_at"] = as_iso(now_utc())
        if m.check_count and not m.changed_count and m.delta_rows == 0:
            m.status = "nodata"
        elif m.last_update_at is not None:
            m.status = m.status or "ok"
        m.extra_json = extra
        n += 1
    db.flush()
    return {"date": stat_date.isoformat(), "finalized": n}


# ------------------------------------------------------------------ 队列统计
def queue_stats(db: Session) -> dict[str, Any]:
    rows = db.execute(select(InspectJob.status, func.count()).group_by(InspectJob.status)).all()
    counts = {s: int(c) for s, c in rows}
    oldest = db.execute(
        select(func.min(InspectJob.due_at)).where(InspectJob.status == JOB_QUEUED)
    ).scalar()
    return {"by_status": counts, "queued": counts.get(JOB_QUEUED, 0), "oldest_queued_due_at": as_iso(oldest)}


def list_jobs(
    db: Session,
    *,
    user: CurrentUser | None = None,
    status: str | None = None,
    error_type: str | None = None,
    resource_id: int | None = None,
    ds_id: int | None = None,
    plan_id: int | None = None,
    from_dt: datetime | None = None,
    to_dt: datetime | None = None,
    params: PageParams | None = None,
) -> tuple[list[dict[str, Any]], int]:
    params = params or PageParams()
    stmt = select(InspectJob)
    ids = visible_resource_ids(db, user)
    if ids is not None:
        stmt = stmt.where(InspectJob.resource_id.in_(list(ids) or {-1}))
    if status:
        if status not in (JOB_QUEUED, JOB_RUNNING, JOB_SUCCESS, JOB_FAILED, JOB_TIMEOUT, JOB_SKIPPED):
            raise validation_error(f"非法状态：{status}")
        stmt = stmt.where(InspectJob.status == status)
    if error_type:
        stmt = stmt.where(InspectJob.error_type == error_type)
    if resource_id:
        stmt = stmt.where(InspectJob.resource_id == resource_id)
    if ds_id:
        stmt = stmt.where(InspectJob.ds_id == ds_id)
    if plan_id:
        stmt = stmt.where(InspectJob.plan_id == plan_id)
    if from_dt:
        stmt = stmt.where(InspectJob.due_at >= from_dt)
    if to_dt:
        stmt = stmt.where(InspectJob.due_at <= to_dt)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    stmt = stmt.order_by(desc(InspectJob.due_at), desc(InspectJob.id)).offset(params.offset).limit(params.limit)
    jobs = list(db.execute(stmt).scalars().all())
    rmap = _resource_map(db, [j.resource_id for j in jobs])
    items = [job_dict(j, rmap.get(j.resource_id)) for j in jobs]
    return items, int(total)


def job_dict(job: InspectJob, resource=None) -> dict[str, Any]:
    return {
        "id": job.id,
        "plan_id": job.plan_id,
        "resource_id": job.resource_id,
        "ds_id": job.ds_id,
        "resource_name": resource_display_name(resource) if resource is not None else None,
        "trigger_type": job.trigger_type,
        "due_at": as_iso(job.due_at),
        "status": job.status,
        "worker_id": job.worker_id,
        "started_at": as_iso(job.started_at),
        "finished_at": as_iso(job.finished_at),
        "duration_ms": job.duration_ms,
        "error_type": job.error_type,
        "error_msg": job.error_msg,
        "skip_reason": job.skip_reason,
        "attempt": job.attempt,
        "snapshot_id": job.snapshot_id,
        "created_at": as_iso(job.created_at),
    }


def snapshot_dict(snap: InspectSnapshot, resource=None) -> dict[str, Any]:
    return {
        "id": snap.id,
        "job_id": snap.job_id,
        "resource_id": snap.resource_id,
        "resource_name": resource_display_name(resource) if resource is not None else None,
        "checked_at": as_iso(snap.checked_at),
        "check_date": snap.check_date.isoformat() if snap.check_date else None,
        "row_count": snap.row_count,
        "row_count_exact": bool(snap.row_count_exact) if snap.row_count_exact is not None else None,
        "max_value": snap.max_value,
        "max_value_kind": snap.max_value_kind,
        "min_value": snap.min_value,
        "changed": bool(snap.changed),
        "delta_rows": snap.delta_rows,
        "delta_max": snap.delta_max,
        "partition_count": snap.partition_count,
        "newest_partition": snap.newest_partition,
        "duration_ms": snap.duration_ms,
        "error_type": snap.error_type,
        "error_msg": snap.error_msg,
    }


# ------------------------------------------------------------------ 轨迹 / 序列 / 分区
def get_timeline(
    db: Session,
    resource_id: int,
    *,
    user: CurrentUser | None = None,
    days: int | None = None,
    changed_only: bool = False,
    params: PageParams | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """更新轨迹：分页检查记录（倒序）。每条含 checked_at/row_count/delta_rows/max_value/changed/duration_ms/error_msg。"""
    params = params or PageParams()
    get_resource_or_404(db, resource_id)
    ensure_resource_visible(db, user, resource_id)
    stmt = select(InspectSnapshot).where(InspectSnapshot.resource_id == resource_id)
    if days:
        stmt = stmt.where(InspectSnapshot.checked_at >= now_utc() - timedelta(days=int(days)))
    if changed_only:
        stmt = stmt.where(InspectSnapshot.changed.is_(True))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    stmt = stmt.order_by(desc(InspectSnapshot.checked_at), desc(InspectSnapshot.id)).offset(params.offset).limit(params.limit)
    rows = list(db.execute(stmt).scalars().all())
    return [snapshot_dict(s) for s in rows], int(total)


def resource_events(db: Session, resource_id: int, limit: int = 50) -> list[dict[str, Any]]:
    rows = db.execute(
        select(ResourceStateEvent)
        .where(ResourceStateEvent.resource_id == resource_id)
        .order_by(desc(ResourceStateEvent.occurred_at))
        .limit(limit)
    ).scalars().all()
    return [
        {
            "id": e.id,
            "event_type": e.event_type,
            "from_state": e.from_state,
            "to_state": e.to_state,
            "detail": e.detail,
            "occurred_at": as_iso(e.occurred_at),
        }
        for e in rows
    ]


def get_series(db: Session, resource_id: int, days: int = 30, *, user: CurrentUser | None = None) -> dict[str, Any]:
    """量/增量序列：`{dates, row_count, delta}`（缺失日为 null，便于前端 chart 断点）。"""
    get_resource_or_404(db, resource_id)
    ensure_resource_visible(db, user, resource_id)
    days = max(1, min(int(days or 30), 365))
    today = today_local()
    start = today - timedelta(days=days - 1)
    dates = [start + timedelta(days=i) for i in range(days)]
    metrics = {
        m.stat_date: m
        for m in db.execute(
            select(ResourceDailyMetric).where(
                ResourceDailyMetric.resource_id == resource_id,
                ResourceDailyMetric.stat_date >= start,
                ResourceDailyMetric.stat_date <= today,
            )
        ).scalars().all()
    }
    # 当日行数若还没有聚合明细，从最新快照补
    latest = db.execute(
        select(InspectSnapshot)
        .where(InspectSnapshot.resource_id == resource_id, InspectSnapshot.error_type.is_(None))
        .order_by(InspectSnapshot.checked_at.desc())
        .limit(1)
    ).scalars().first()
    row_count: list[int | None] = []
    delta: list[int | None] = []
    for d in dates:
        m = metrics.get(d)
        if m is None:
            row_count.append(None)
            delta.append(None)
            continue
        rc = m.row_count_end
        if d == today and rc is None and latest is not None:
            rc = latest.row_count
        row_count.append(rc)
        dl = get_today_delta(db, resource_id=resource_id, stat_date=d) if d == today else int(m.delta_rows or 0)
        delta.append(dl)
    return {
        "dates": [d.isoformat() for d in dates],
        "row_count": row_count,
        "delta": delta,
        "resource_id": resource_id,
    }


def get_partitions(
    db: Session,
    resource_id: int,
    *,
    user: CurrentUser | None = None,
    day: date | None = None,
) -> dict[str, Any]:
    """分区明细与差异：优先取该日快照；否则实时探测一次（轻量，只读 SHOW/系统表）。

    返回 `{supported, partitions, newest, missing, stale, source, checked_at}`。
    """
    resource = get_resource_or_404(db, resource_id)
    ensure_resource_visible(db, user, resource_id)
    target_day = day or today_local()
    snap = db.execute(
        select(InspectSnapshot)
        .where(
            InspectSnapshot.resource_id == resource_id,
            InspectSnapshot.check_date <= target_day,
            InspectSnapshot.partition_summary.is_not(None),
        )
        .order_by(InspectSnapshot.checked_at.desc())
        .limit(1)
    ).scalars().first()
    partitions: list[dict[str, Any]] = []
    source = "snapshot"
    checked_at = None
    if snap is not None:
        partitions = list(snap.partition_summary or [])
        checked_at = as_iso(snap.checked_at)
    if not partitions:
        source = "live"
        try:
            ds_conf = load_datasource_conf(db, _value(resource, "ds_id"))
            adapter = get_adapter(ds_conf.type)
            req = build_probe_request(ds_conf, resource, mode=Mode.PARTITIONS.value)
            result = adapter.probe(req)
            checked_at = as_iso(result.checked_at)
            if not result.ok:
                return {
                    "supported": False,
                    "partitions": [],
                    "newest": None,
                    "missing": [],
                    "stale": False,
                    "source": source,
                    "error_type": result.error_type,
                    "error_msg": result.error_msg,
                    "checked_at": checked_at,
                }
            partitions = [
                {
                    "name": p.name,
                    "rows": p.rows,
                    "max_value": p.max_value,
                    "min_value": p.min_value,
                    "updated_at": p.updated_at,
                    "latest": p.latest,
                }
                for p in (result.partition_summary or [])
            ]
        except (AppError, ValueError) as exc:
            return {
                "supported": False,
                "partitions": [],
                "newest": None,
                "missing": [],
                "stale": False,
                "source": source,
                "error_type": getattr(exc, "code", "unsupported"),
                "error_msg": str(getattr(exc, "message", exc)),
                "checked_at": None,
            }
    newest = next((p["name"] for p in partitions if p.get("latest")), partitions[-1]["name"] if partitions else None)
    expected = inferred_expected_partitions(newest, required_days=2, today=target_day)
    have = {p["name"] for p in partitions}
    missing = [d for d in expected if d not in have] if newest else []
    stale = False
    if newest and expected:
        # 最新分区落后预期（今天/昨天）超过 1 天 → stale
        try:
            last_date = datetime.strptime(newest[-8:] if newest[-8:].isdigit() else newest, "%Y%m%d").date()
            stale = (target_day - last_date).days > 1
        except ValueError:
            stale = False
    return {
        "supported": bool(partitions),
        "partitions": partitions,
        "newest": newest,
        "missing": missing,
        "stale": stale,
        "source": source,
        "checked_at": checked_at,
    }


# ------------------------------------------------------------------ 概览
def overview(db: Session, *, user: CurrentUser | None = None, hours: int = 24, ds_id: int | None = None) -> dict[str, Any]:
    """执行质量概览：成功率、P95 耗时、失败分布、队列积压、资源状态分布（docs/05 §7）。"""
    hours = max(1, min(int(hours or 24), 24 * 30))
    since = now_utc() - timedelta(hours=hours)
    ids = visible_resource_ids(db, user)
    base = select(InspectJob).where(InspectJob.due_at >= since, InspectJob.status.in_(JOB_FINISHED_STATUSES))
    if ids is not None:
        base = base.where(InspectJob.resource_id.in_(list(ids) or {-1}))
    if ds_id:
        base = base.where(InspectJob.ds_id == ds_id)
    rows = db.execute(base).scalars().all()
    total = len(rows)
    success = sum(1 for r in rows if r.status == JOB_SUCCESS)
    timeouts = sum(1 for r in rows if r.status == JOB_TIMEOUT)
    failed = sum(1 for r in rows if r.status == JOB_FAILED)
    skipped = sum(1 for r in rows if r.status == JOB_SKIPPED)
    durations = sorted(int(r.duration_ms) for r in rows if r.duration_ms is not None)
    by_error: dict[str, int] = {}
    for r in rows:
        if r.status in (JOB_FAILED, JOB_TIMEOUT):
            key = r.error_type or "unknown"
            by_error[key] = by_error.get(key, 0) + 1
    exec_rows = [r for r in rows if r.status != JOB_SKIPPED]
    success_rate = round(success / len(exec_rows) * 100, 2) if exec_rows else 0.0

    # 每小时成功率序列
    buckets: dict[str, dict[str, int]] = {}
    for r in exec_rows:
        key = (r.due_at or r.created_at).strftime("%Y-%m-%d %H")
        b = buckets.setdefault(key, {"total": 0, "success": 0})
        b["total"] += 1
        if r.status == JOB_SUCCESS:
            b["success"] += 1
    trend = [
        {
            "hour": k,
            "total": v["total"],
            "success": v["success"],
            "rate": round(v["success"] / v["total"] * 100, 2) if v["total"] else 0.0,
        }
        for k, v in sorted(buckets.items())
    ]
    return {
        "window_hours": hours,
        "from": as_iso(since),
        "to": as_iso(now_utc()),
        "total": total,
        "success": success,
        "failed": failed,
        "timeout": timeouts,
        "skipped": skipped,
        "success_rate": success_rate,
        "p50_duration_ms": _percentile(durations, 50),
        "p95_duration_ms": _percentile(durations, 95),
        "avg_duration_ms": int(sum(durations) / len(durations)) if durations else None,
        "error_distribution": [
            {"error_type": k, "count": v} for k, v in sorted(by_error.items(), key=lambda x: -x[1])
        ],
        "status_distribution": [
            {"status": s, "count": c}
            for s, c in [
                (JOB_SUCCESS, success),
                (JOB_FAILED, failed),
                (JOB_TIMEOUT, timeouts),
                (JOB_SKIPPED, skipped),
            ]
        ],
        "hourly_trend": trend,
        "queue": queue_stats(db),
        "resource_state": _resource_state_dist(db, ids),
        "heartbeats": heartbeats(db),
    }


def _percentile(sorted_values: list[int], p: float) -> int | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_values[int(k)]
    return int(sorted_values[f] + (sorted_values[c] - sorted_values[f]) * (k - f))


def _resource_state_dist(db: Session, ids: set[int] | None) -> list[dict[str, Any]]:
    model = get_resource_model()
    if model is None or getattr(model, "state", None) is None:
        return []
    stmt = select(model.state, func.count()).group_by(model.state)
    if ids is not None:
        stmt = stmt.where(model.id.in_(list(ids) or {-1}))
    rows = db.execute(stmt).all()
    return [{"state": s or "unknown", "count": int(c)} for s, c in rows]


def heartbeats(db: Session) -> list[dict[str, Any]]:
    from app.modules.alert.models import SysHeartbeat

    rows = db.execute(select(SysHeartbeat).order_by(SysHeartbeat.name)).scalars().all()
    return [
        {
            "name": h.name,
            "instance": h.instance,
            "status": h.status,
            "beat_at": as_iso(h.beat_at),
            "last_success_at": as_iso(h.last_success_at),
            "detail": h.detail_json,
        }
        for h in rows
    ]


# ------------------------------------------------------------------ 调度 tick
def schedule_due_plans(
    db: Session,
    *,
    now: datetime | None = None,
    catchup: bool = True,
    max_backoff_sec: int = 1800,
) -> dict[str, Any]:
    """扫描到期计划 → 入队，并推进 `next_run_at`（docs/05 §5）。

    - `next_run_at <= now` 的计划生成任务；
    - 同一资源若仍有 queued 任务 → 跳过（避免堆积）；
    - `catchup=True`：停机后只补最近一次（不补全部错过窗口）；
    - 连续失败退避：`consecutive_fail>0` 时下一次间隔 × 2^n（上限 max_backoff_sec）。
    """
    now = now or now_utc()
    plans = list(
        db.execute(
            select(InspectPlan).where(InspectPlan.enabled.is_(True), InspectPlan.next_run_at <= now)
        ).scalars().all()
    )
    enqueued = 0
    skipped = 0
    advanced = 0
    for plan in plans:
        has_queued = db.execute(
            select(InspectJob.id).where(
                InspectJob.resource_id == plan.resource_id, InspectJob.status.in_([JOB_QUEUED, JOB_RUNNING])
            ).limit(1)
        ).scalar()
        next_at = next_run_time(plan.cron_expr, now + timedelta(seconds=1))
        if plan.consecutive_fail:
            delay = backoff_multiplier(plan.consecutive_fail, cap_seconds=max_backoff_sec)
            next_at = max(next_at, now + timedelta(seconds=max(delay, 60)))
        next_at = next_at + timedelta(seconds=jitter_seconds(f"{plan.id}:{next_at.isoformat()}"))
        plan.next_run_at = next_at
        plan.last_run_at = now
        advanced += 1
        if has_queued:
            skipped += 1
            continue
        resource = load_resource(db, plan.resource_id)
        if resource is None or not _value(resource, "enabled", default=True):
            skipped += 1
            continue
        enqueue_job(
            db,
            plan,
            plan.resource_id,
            trigger_type=TRIGGER_SCHEDULE,
            due_at=now + timedelta(seconds=0 if not catchup else 0),
            ds_id=_value(resource, "ds_id"),
        )
        enqueued += 1
    db.flush()
    return {"scanned": len(plans), "enqueued": enqueued, "skipped": skipped, "advanced": advanced}
