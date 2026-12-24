"""预警引擎业务层（docs/06、docs/10 §7）。

分层（保持不变，便于 worker 与单测复用）：
- `engine.py`   纯判定函数（不碰 DB）
- `rulespec.py` 规则 JSON 规范（校验/合并/默认值）
- **本文件**    落库与编排：去重、静默、恢复、认领、转任务、规则模板、资源规则、模拟、统计

关键约定：
- 去重：`dedup_key = md5(resource_id + category + sub_type + 窗口)`；**同一 dedup_key 只有一条活跃预警**
  （再用一次同样的 dedup_key 视为"同一故障持续"，只累加 `fire_count`/`last_fired_at`，
  即 docs/06 §8 验收第 2 条：同一故障持续 1 天只产生 1 条预警）。
- 数据范围：所有列表/详情/动作入口都经 `apply_resource_scope(db, user, Alert.resource_id)`。
- 跨模块（task/notify/inspect/resource）一律**可选 import + try/except**，缺失时降级。
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import conflict, not_found, not_implemented, validation_error
from app.core.ids import next_no
from app.core.logging import get_logger
from app.core.pagination import PageParams, apply_sort, make_page
from app.core.permissions import CurrentUser, apply_resource_scope
from app.core.timeutil import as_iso, local_date_of, local_day_start_utc, now_utc, to_local, today_local
from app.modules.alert import engine, rulespec
from app.modules.alert.models import (
    ACTION_ACK,
    ACTION_ASSIGN,
    ACTION_COMMENT,
    ACTION_FIRE,
    ACTION_NOTIFY,
    ACTION_REOPEN,
    ACTION_RESOLVE,
    ACTION_SILENCE,
    ACTION_TASK,
    ACTIVE_STATUSES,
    ALERT_CATEGORIES,
    ALERT_STATUSES,
    CATEGORY_CHECK_FAILED,
    CATEGORY_NO_UPDATE,
    CATEGORY_RECOVERED,
    CATEGORY_VOLUME,
    CATEGORY_SUB_TYPES,
    SCOPE_GLOBAL,
    SCOPE_PROJECT,
    SCOPE_RESOURCE_DEFAULT,
    SEVERITIES,
    STATUS_ACKNOWLEDGED,
    STATUS_CLOSED,
    STATUS_OPEN,
    STATUS_RESOLVED,
    STATUS_SILENCED,
    STATUS_TASKED,
    SUB_LATE,
    SUB_PARTITION_MISSING,
    SUB_PARTITION_STALE,
    SUB_YOY_DEV,
    SUB_ZERO,
    TEMPLATE_SCOPES,
    Alert,
    AlertEvent,
    AlertEventBatch,
    AlertRule,
    AlertRuleTemplate,
    NotifyLog,
    SysHeartbeat,
)
from app.modules.alert.engine import Hit, VolumeObservation

logger = get_logger(__name__)

SORTABLE_ALERT_FIELDS = {
    "id",
    "alert_no",
    "severity",
    "status",
    "first_fired_at",
    "last_fired_at",
    "fire_count",
    "created_at",
    "updated_at",
}


# ====================================================================== 跨模块只读（可选）
def _model(module: str, name: str):
    try:
        mod = __import__(module, fromlist=["models"])
        return getattr(mod, name, None)
    except Exception:  # noqa: BLE001 - 对方模块未就绪
        return None


def resource_model():
    return _model("app.modules.resource.models", "Resource")


def resource_owner_model():
    return _model("app.modules.resource.models", "ResourceOwner")


def datasource_model():
    return _model("app.modules.datasource.models", "Datasource")


def user_model():
    return _model("app.modules.user.models", "SysUser")


def daily_metric_model():
    return _model("app.modules.inspect.models", "ResourceDailyMetric")


def project_resource_model():
    return _model("app.modules.project.models", "ProjectResource")


def resource_display_name(r) -> str | None:
    """`库.表`（前端预警列表的"资源"列）。"""
    if r is None:
        return None
    schema = getattr(r, "schema_name", None)
    obj = getattr(r, "object_name", None) or getattr(r, "display_name", None) or getattr(r, "name", None)
    if not obj:
        return None
    return f"{schema}.{obj}" if schema else str(obj)


def _name_map(db: Session, user_ids: Iterable[int | None]) -> dict[int, str]:
    wanted = {int(i) for i in user_ids if i}
    if not wanted:
        return {}
    model = user_model()
    if model is None:
        return {}
    try:
        rows = db.execute(select(model.id, model.display_name).where(model.id.in_(wanted))).all()
        return {int(uid): name for uid, name in rows}
    except Exception:  # noqa: BLE001
        return {}


def _resource_map(db: Session, ids: Iterable[int]) -> dict[int, Any]:
    wanted = {int(i) for i in ids if i}
    model = resource_model()
    if not wanted or model is None:
        return {}
    try:
        rows = db.execute(select(model).where(model.id.in_(wanted))).scalars().all()
        return {int(r.id): r for r in rows}
    except Exception:  # noqa: BLE001
        return {}


def _ds_name_map(db: Session, ds_ids: Iterable[int | None]) -> dict[int, str]:
    wanted = {int(i) for i in ds_ids if i}
    model = datasource_model()
    if not wanted or model is None:
        return {}
    try:
        rows = db.execute(select(model.id, model.name).where(model.id.in_(wanted))).all()
        return {int(i): n for i, n in rows}
    except Exception:  # noqa: BLE001
        return {}


def _resource_or_404(db: Session, resource_id: int):
    model = resource_model()
    if model is None:
        return None
    return db.get(model, int(resource_id))


def ensure_resource_visible(db: Session, user: CurrentUser | None, resource_id: int) -> None:
    """越权 → 404（不泄露存在性，docs/10 §12）。"""
    if user is None:
        return
    model = resource_model()
    if model is None:
        return
    try:
        from app.core.permissions import visible_resource_ids_subquery

        sub = visible_resource_ids_subquery(db, user)
        if sub is None:
            return
        if db.execute(select(model.id).where(model.id == int(resource_id), model.id.in_(sub))).scalar() is None:
            raise not_found("预警")
    except Exception as exc:  # noqa: BLE001
        from app.core.errors import AppError

        if isinstance(exc, AppError):
            raise
        logger.debug("资源范围校验跳过：%s", type(exc).__name__)


def _owners_of(db: Session, resource_id: int) -> list[dict[str, Any]]:
    """资源负责人（primary/secondary），用于通知接收人与"只看我负责的"。"""
    owner_model = resource_owner_model()
    if owner_model is None:
        return []
    try:
        rows = db.execute(
            select(owner_model.user_id, owner_model.role).where(owner_model.resource_id == int(resource_id))
        ).all()
    except Exception:  # noqa: BLE001
        return []
    names = _name_map(db, [uid for uid, _ in rows])
    out = [
        {"user_id": int(uid), "role": role or "primary", "name": names.get(int(uid))}
        for uid, role in rows
        if uid
    ]
    out.sort(key=lambda x: 0 if x["role"] == "primary" else 1)
    return out


LAYER_RESOURCE_OWNER = "resource_owner"
LAYER_CATEGORY_A = "category_a"
LAYER_CATEGORY_B = "category_b"
LAYER_ON_DUTY = "on_duty"
LAYER_LEADER_ADMIN = "leader_admin"


def _notify_recipients(
    db: Session,
    alert: Alert,
    spec: dict[str, Any] | None = None,
    *,
    at: datetime | None = None,
) -> list[int]:
    """**四层通知链**（docs/06 §5.2、docs/17 §5.2、AGENTS.md §5.12）→ 接收人 id 列表。

    1) 资源级负责人 `resource_owner` primary→secondary
    2) 资源所属分类 A 角 `category_owner.role='A'`
    3) 该分类 B 角 `category_owner.role='B'`
    4) 当天值班人 `ops_duty_shift`（整天值班，匹配当日）
    5) 组长/管理员（**必达，永远兜底**）

    - 每层跳过：休假中（`ops_leave_request.status='approved'` 且 `at` 在区间内，**半天精度**）+ 账号禁用；
    - 命中某层即**停止下钻**（资源级优先：资源单独指定负责人后不再下钻分类）；
    - 解析过程写快照到 `alert.notify_targets`：`[{user_id, name, layer, reason, phone}]`；
    - 规则 `notify.recepients` 可覆盖：含 `auto` 或为空时走动态链；只写了 `admin`/`team_leader`
      时按显式策略（但兜底层级永远追加，保证"必达"）。
    """
    at = at or now_utc()
    spec = spec or {}
    chain, targets = resolve_notify_targets(db, alert, spec=spec, at=at)
    return [t["user_id"] for t in targets]


def resolve_notify_targets(
    db: Session,
    alert: Alert,
    spec: dict[str, Any] | None = None,
    *,
    at: datetime | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """解析四层链，返回 `(逐人命中说明, 接收人快照)`；同时把快照写入 `alert.notify_targets`。

    快照元素：`{user_id, name, layer, reason, phone}`，
    `layer ∈ resource_owner / category_a / category_b / on_duty / leader_admin`。

    实现分工：
    - **`ops.directory_service.owner_chain(resource_id, db=..)`** 是四层链的权威实现
      （含 primary→secondary、分类 A/B、值班、组长/管理员，以及每层跳过"休假中/禁用"）；
      本函数在其结果上做三件事：① 按"命中哪一层就只发给哪一层"裁剪；② 兜底层**必达**补齐；
      ③ 生成可解释的 `reason` / `chain`，并把快照写回 `alert.notify_targets`；
    - `ops` 模块不可用时退化为本模块直查（`_layer_candidates` + `_fallback_ids`），保证预警链路不中断。
    """
    at = at or now_utc()
    spec = spec or {}
    ntf = spec.get("notify") or {}
    rec = [str(r) for r in (ntf.get("recepients") or ntf.get("recipients") or ["auto"])]
    explicit = [r for r in rec if r != "auto"]
    explicit_layers = {_LAYER_OF_RECIPIENT.get(r) for r in explicit if _LAYER_OF_RECIPIENT.get(r)}

    logical_layers = _layer_candidates(db, alert, _resource_or_404(db, alert.resource_id), at=at)
    layers = _group_layers(logical_layers)
    fallback = _fallback_ids(db, alert)

    # 一次性取齐名字/电话（避免 N 次查询）
    all_ids: list[int] = [i for _l, rows, _w in layers for i in [r.get("user_id") for r in rows] if i] + list(fallback)
    names = _name_map(db, all_ids)
    phones = _phone_map(db, all_ids)

    chain_log: list[str] = [f"解析来源：alert 四层链 + ops 候选（时刻口径：{_at_label(at)}）"]
    picked: list[dict[str, Any]] = []

    def _mskip(uid: int) -> str | None:
        """该时刻该用户为什么被跳过（`None` = 可通知）。"""
        return _skip_reason(db, uid, at=at)

    def _take(user_ids: Iterable[int], layer: str, why: str) -> bool:
        ok: list[int] = []
        for uid in user_ids:
            uid = int(uid)
            if uid in {p["user_id"] for p in picked}:
                continue
            reason = _mskip(uid)
            if reason is None:
                ok.append(uid)
            else:
                chain_log.append(f"{names.get(uid) or ('#' + str(uid))} → 跳过（{reason}）")
        if not ok:
            return False
        for uid in ok:
            chain_log.append(f"{names.get(uid) or ('#' + str(uid))} → 命中 {layer}")
            picked.append(
                {
                    "user_id": uid,
                    "name": names.get(uid) or f"#{uid}",
                    "layer": layer,
                    "reason": why,
                    "phone": phones.get(uid),
                }
            )
        return True

    # 1)~4) 逐层下探：**命中某层即停止**（资源级优先：规则显式指定层时只看那几层）
    for layer, ids, why in logical_layers:
        if explicit_layers and layer not in explicit_layers:
            continue
        if _take(ids, layer, why):
            break

    # 5) 兜底：组长/管理员 —— **必达**（只有账号禁用不通知；休假也照发，docs/06 §5.2 / docs/17 §5.2）
    want_fallback = not picked or not explicit_layers or bool(explicit_layers & {LAYER_LEADER_ADMIN})
    if want_fallback:
        leaders = [i for i in fallback if _user_status(db, i) != 0]
        chain_log.append(f"兜底层 leader_admin：候选 {len(fallback)} 人，可用 {len(leaders)} 人")
        for uid in leaders:
            if uid in {p["user_id"] for p in picked}:
                continue
            picked.append(
                {
                    "user_id": int(uid),
                    "name": names.get(uid) or f"#{uid}",
                    "layer": LAYER_LEADER_ADMIN,
                    "reason": "全链兜底：组长/管理员必达",
                    "phone": phones.get(uid),
                }
            )

    # 已认领的预警：处理人置顶（其余接收人保留，避免漏通知）
    if alert.assignee_id:
        aid = int(alert.assignee_id)
        picked = [p for p in picked if p["user_id"] != aid]
        picked.insert(
            0,
            {
                "user_id": aid,
                "name": names.get(aid) or f"#{aid}",
                "layer": LAYER_RESOURCE_OWNER,
                "reason": "预警处理人（认领人）优先",
                "phone": phones.get(aid),
            },
        )

    if not picked:
        chain_log.append("未解析到任何接收人（候选全部休假/禁用或未配置）")
    alert.notify_targets = picked
    return chain_log, picked


def _at_label(at: datetime) -> str:
    try:
        return to_local(at).strftime("%Y-%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return str(at)


def _ops_owner_chain(db: Session, alert: Alert, *, at: datetime | None = None) -> list[dict[str, Any]] | None:
    """调 ops 模块的四层链（权威实现）。**不可用或空结果返回 None**。

    ⚠️ 仅供"当前时刻"场景参考：`ops.owner_chain(resource_id, day=...)` 的休假判定只认
    "`day` 当天 09:00"或真实 now，**表达不了任意事件时刻**（docs/17 半天精度要求按事件发生时刻判）。
    因此本模块的通知接收人解析**不依赖它的结果**做裁剪，只用 `_ops_candidates()` 取候选集合。
    """
    try:
        from app.modules.ops.directory_service import owner_chain  # type: ignore

        rows = owner_chain(int(alert.resource_id), db=db, day=(local_date_of(at) if at else None), use_cache=False)
        return list(rows) if rows else None
    except Exception as exc:  # noqa: BLE001 - ops 未就绪 / 签名不符：降级
        logger.debug("ops.owner_chain 不可用，改用内置四层链：%s", type(exc).__name__)
        return None


def _ops_candidates(db: Session, alert: Alert, layer: str) -> list[int]:
    """从 ops 的四层链里取**某一层的候选 id**（不信任它的休假判定，只取"谁是这一层的人"）。"""
    chain = _ops_owner_chain(db, alert, at=None)
    if not chain:
        return []
    out: list[int] = []
    for item in chain:
        if _LAYER_ALIASES.get(str(item.get("layer") or ""), str(item.get("layer") or "")) != layer:
            continue
        uid = item.get("user_id")
        if uid and int(uid) not in out:
            out.append(int(uid))
    return out


_LAYER_ORDER = [
    "resource_owner",
    "category_a",
    "category_b",
    "on_duty",
    "leader_admin",
]

_LAYER_LABELS = {
    "resource_owner": "资源级负责人（primary→secondary）",
    "category_a": "资源所属分类 A 角",
    "category_b": "资源所属分类 B 角",
    "on_duty": "当天的值班人",
    "leader_admin": "组长/管理员（兜底）",
}

# ops 层名 → 本项目对外层名（两者一致，保留映射以防 ops 侧改名）
_LAYER_ALIASES = {
    "resource_owner": LAYER_RESOURCE_OWNER,
    "category_a": LAYER_CATEGORY_A,
    "category_b": LAYER_CATEGORY_B,
    "on_duty": LAYER_ON_DUTY,
    "leader_admin": LAYER_LEADER_ADMIN,
}


_LAYER_ORDER = [
    "resource_owner",
    "category_a",
    "category_b",
    "on_duty",
    "leader_admin",
]

_LAYER_LABELS = {
    "resource_owner": "资源级负责人（primary→secondary）",
    "category_a": "资源所属分类 A 角",
    "category_b": "资源所属分类 B 角",
    "on_duty": "当天的值班人",
    "leader_admin": "组长/管理员（兜底）",
}

# ops 层名 → 本项目对外层名（两者一致，保留映射以防 ops 侧改名）
_LAYER_ALIASES = {
    "resource_owner": LAYER_RESOURCE_OWNER,
    "category_a": LAYER_CATEGORY_A,
    "category_b": LAYER_CATEGORY_B,
    "on_duty": LAYER_ON_DUTY,
    "leader_admin": LAYER_LEADER_ADMIN,
}


def _layer_why(layer: str) -> str:
    return _LAYER_LABELS.get(layer, layer)


def _group_chain(chain: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]], str]]:
    """ops 返回的扁平 list → `[(layer, rows, why)]`（按四层固定顺序）。"""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for item in chain:
        raw = str(item.get("layer") or "")
        layer = _LAYER_ALIASES.get(raw, raw)
        buckets.setdefault(layer, []).append(item)
    return [(layer, buckets.get(layer, []), _layer_why(layer)) for layer in _LAYER_ORDER]


def _group_layers(layers: list[tuple[str, list[int], str]]) -> list[tuple[str, list[dict[str, Any]], str]]:
    """内置链 `[(layer, ids, why)]` → 与 ops 同构的 `[(layer, rows, why)]`。"""
    return [
        (layer, [{"user_id": int(uid), "reason": why} for uid in ids], why)
        for layer, ids, why in layers
    ]


_LAYER_OF_RECIPIENT = {
    "owner_primary": LAYER_RESOURCE_OWNER,
    "owner_secondary": LAYER_RESOURCE_OWNER,
    "category_a": LAYER_CATEGORY_A,
    "category_b": LAYER_CATEGORY_B,
    "on_duty": LAYER_ON_DUTY,
    "team_leader": LAYER_LEADER_ADMIN,
    "admin": LAYER_LEADER_ADMIN,
}


def _layer_candidates(
    db: Session,
    alert: Alert,
    resource: Any,
    *,
    at: datetime,
) -> list[tuple[str, list[int], str]]:
    """按四层顺序返回 `[(layer, 候选 user_ids, 命中原因)]`（不含第 5 层兜底）。

    候选来源：本模块直查（`resource_owner` / `category_owner` / `ops_duty_shift`）；
    若本模块查到某层为空，再向 ops 的四层链取该层候选（兼容 ops 侧可能更丰富的口径）。
    """
    owners = _owners_of(db, alert.resource_id)
    primary = [o["user_id"] for o in owners if o["role"] == "primary"]
    secondary = [o["user_id"] for o in owners if o["role"] != "primary"]
    category_a, category_b = _category_owner_ids(db, getattr(resource, "category_id", None))
    on_duty = _on_duty_ids(db, at)

    def _merge(own: list[int], layer: str) -> list[int]:
        out = [int(i) for i in own if i]
        if not out:
            out = _ops_candidates(db, alert, layer)
        return out

    return [
        (LAYER_RESOURCE_OWNER, _merge(primary + secondary, LAYER_RESOURCE_OWNER), "资源级负责人（primary→secondary）"),
        (LAYER_CATEGORY_A, _merge(category_a, LAYER_CATEGORY_A), "资源所属分类 A 角"),
        (LAYER_CATEGORY_B, _merge(category_b, LAYER_CATEGORY_B), "资源所属分类 B 角"),
        (LAYER_ON_DUTY, _merge(on_duty, LAYER_ON_DUTY), "当天的值班人"),
    ]


def _category_owner_ids(db: Session, category_id: int | None) -> tuple[list[int], list[int]]:
    """分类 A/B 角。优先用 ops 模块的 `directory_service.owner_chain`，不可用时直查 `category_owner`。

    **必须传 db**：不传时 ops 会另开默认会话，读到的是"已提交的库值"，本会话里刚写入/刚修改的
    A/B 角（以及休假判定所依赖的未提交数据）全部看不到（真实事故：通知链明明有预置的角却判空）。
    """
    if not category_id:
        return [], []
    try:
        from app.modules.ops.directory_service import owner_chain  # type: ignore

        rows = owner_chain(int(category_id), db=db, use_cache=False)
        a = [int(r["user_id"]) for r in rows if str(r.get("role") or "").upper() == "A" and r.get("user_id")]
        b = [int(r["user_id"]) for r in rows if str(r.get("role") or "").upper() == "B" and r.get("user_id")]
        if a or b:
            return a, b
    except Exception:  # noqa: BLE001 - ops 模块未就绪：走下面的直查
        pass
    try:
        from app.modules.ops.models import CategoryOwner  # type: ignore

        rows = db.execute(
            select(CategoryOwner.user_id, CategoryOwner.role).where(CategoryOwner.category_id == int(category_id))
        ).all()
    except Exception:  # noqa: BLE001
        return [], []
    a = [int(uid) for uid, role in rows if str(role or "").upper() == "A" and uid]
    b = [int(uid) for uid, role in rows if str(role or "").upper() == "B" and uid]
    return a, b


def _on_duty_ids(db: Session, at: datetime) -> list[int]:
    """当天值班人（整天值班，匹配当日）。优先 ops.duty_service，不可用时直查 `ops_duty_shift`。"""
    duty_date = local_date_of(at) or today_local()
    try:
        from app.modules.ops.duty_service import on_duty_user_ids  # type: ignore

        ids = [int(i) for i in (on_duty_user_ids(duty_date) or []) if i]
        if ids:
            return ids
    except Exception:  # noqa: BLE001 - ops 模块未就绪
        pass
    try:
        from app.modules.ops.models import OpsDutyShift  # type: ignore

        return [int(i) for i in db.execute(select(OpsDutyShift.user_id).where(OpsDutyShift.duty_date == duty_date)).scalars().all() if i]
    except Exception:  # noqa: BLE001
        return []


def _fallback_ids(db: Session, alert: Alert) -> list[int]:
    """第 5 层兜底：资源所属专项组长 → 资源所在组织的组长 → 管理员。"""
    ids: list[int] = []
    ids += _team_leader_ids(db, alert.resource_id)
    ids += _org_leader_ids(db, alert.resource_id)
    ids += _admin_ids(db)
    seen: set[int] = set()
    return [i for i in ids if i and not (i in seen or seen.add(int(i)))]


def _org_leader_ids(db: Session, resource_id: int) -> list[int]:
    """资源使用者/负责人的组织组长（`sys_organization.leader_id`）。"""
    model = user_model()
    org_model = _model("app.modules.user.models", "SysOrganization")
    if model is None or org_model is None:
        return []
    try:
        uids = [o["user_id"] for o in _owners_of(db, resource_id)]
        if not uids:
            return []
        org_ids = [int(i) for i in db.execute(select(model.org_id).where(model.id.in_(uids), model.org_id.is_not(None))).scalars().all() if i]
        if not org_ids:
            return []
        return [int(i) for i in db.execute(select(org_model.leader_id).where(org_model.id.in_(org_ids))).scalars().all() if i]
    except Exception:  # noqa: BLE001
        return []


def _skip_reason(db: Session, user_id: int, *, at: datetime, exclude_leave: bool = True) -> str | None:
    """该用户在当前时刻为什么被跳过：`None`=可用，`'休假中'`，`'禁用'`，`'不存在'`。"""
    status = _user_status(db, user_id)
    if status is None:
        return "不存在"
    if int(status) != 1:
        return "禁用"
    if exclude_leave and is_on_leave(db, user_id, at):
        return "休假中"
    return None


def _user_status(db: Session, user_id: int) -> int | None:
    model = user_model()
    if model is None:
        return 1  # user 模块未就绪：不阻断
    try:
        return db.execute(select(model.status).where(model.id == int(user_id))).scalar()
    except Exception:  # noqa: BLE001
        return 1


def _phone_map(db: Session, user_ids: Iterable[int | None]) -> dict[int, str | None]:
    wanted = {int(i) for i in user_ids if i}
    model = user_model()
    if not wanted or model is None:
        return {}
    try:
        rows = db.execute(select(model.id, model.phone).where(model.id.in_(wanted))).all()
        return {int(uid): phone for uid, phone in rows}
    except Exception:  # noqa: BLE001
        return {}


# ---------------------------------------------------------------- 休假（半天精度，docs/17 §4.4）
def leave_slice_on(leave: Any, at: datetime) -> bool:
    """判断 `at`（naive UTC）是否落在请假单 `leave` 的**在岗外**区间内（**半天精度**）。

    规则（docs/17 §4.2.1 / §4.4）：
    - 单日：`start_period=am` → 只有 12:00 前算休假；`pm` → 只有 12:00（含）后算休假；`full` → 整天；
    - 跨天：**中间日期一律按整天**，首日看 `start_period`、末日看 `end_period`。
    """
    local = to_local(at) if at is not None else None
    if local is None:
        return False
    day = local.date()
    start = getattr(leave, "start_date", None)
    end = getattr(leave, "end_date", None) or start
    if start is None:
        return False
    if day < start or day > end:
        return False
    noon = _noon_hour()
    if start == end:
        period = getattr(leave, "start_period", None) or getattr(leave, "end_period", None) or "full"
        if period == "am":
            return local.hour < noon
        if period == "pm":
            return local.hour >= noon
        return True
    if day == start:
        return (getattr(leave, "start_period", None) or "full") != "pm" or local.hour >= noon
    if day == end:
        return (getattr(leave, "end_period", None) or "full") != "am" or local.hour < noon
    return True


def _noon_hour() -> int:
    try:
        from app.modules.ops.models import NOON_HOUR  # type: ignore

        return int(NOON_HOUR)
    except Exception:  # noqa: BLE001
        return 12


def is_on_leave(db: Session, user_id: int, at: datetime | None = None) -> bool:
    """该用户 `at` 时刻是否**休假中**（含半天精度）。**永不抛异常**（ops 缺失 → 视为不休假）。

    优先用 ops 模块 `leave_service.is_on_leave(user_id, at, db=db)`（**必须显式传 db**：
    ops 侧的缓存按"分钟"粒度存，`at` 的历史/构造时刻必须用当次事务的数据来算）；
    不可用时直查 `ops_leave_request`（status=approved 且 at 落在区间内）+
    `leave_service.period_on` 的半天精度推导。
    """
    at = at or now_utc()
    uid = int(user_id)
    try:
        from app.modules.ops.leave_service import is_on_leave as ops_is_on_leave  # type: ignore

        return bool(ops_is_on_leave(uid, at, db=db))
    except TypeError:
        try:
            from app.modules.ops.leave_service import is_on_leave as ops_is_on_leave  # type: ignore

            return bool(ops_is_on_leave(uid, at))
        except Exception:  # noqa: BLE001 - ops 未就绪：走本模块直查
            pass
    except Exception:  # noqa: BLE001 - ops 未就绪：走本模块直查
        pass
    try:
        from app.modules.ops.models import LEAVE_APPROVED, OpsLeaveRequest  # type: ignore

        status_value = LEAVE_APPROVED
    except Exception:  # noqa: BLE001
        return False
    day = (local_date_of(at) or today_local())
    try:
        rows = db.execute(
            select(OpsLeaveRequest).where(
                OpsLeaveRequest.user_id == uid,
                OpsLeaveRequest.status == status_value,
                OpsLeaveRequest.start_date <= day,
                OpsLeaveRequest.end_date >= day,
            )
        ).scalars().all()
    except Exception:  # noqa: BLE001
        return False
    return any(leave_slice_on(row, at) for row in rows)


def _admin_ids(db: Session) -> list[int]:
    model = user_model()
    if model is None:
        return []
    try:
        return [int(i) for i in db.execute(select(model.id).where(model.is_admin.is_(True))).scalars().all()]
    except Exception:  # noqa: BLE001
        return []


def _team_leader_ids(db: Session, resource_id: int) -> list[int]:
    """资源所属专项的成员（简化：专项成员即"组"）。无专项时返回空。"""
    pr_model = project_resource_model()
    if pr_model is None:
        return []
    try:
        project_ids = [int(i) for i in db.execute(select(pr_model.project_id).where(pr_model.resource_id == resource_id)).scalars().all()]
    except Exception:  # noqa: BLE001
        return []
    if not project_ids:
        return []
    try:
        from app.modules.project.models import ProjectMember

        return [int(i) for i in db.execute(select(ProjectMember.user_id).where(ProjectMember.project_id.in_(project_ids))).scalars().all()]
    except Exception:  # noqa: BLE001
        return []


# ====================================================================== 序列化
def alert_resource_name_map(db: Session, alerts: Iterable[Alert]) -> dict[int, str]:
    rows = _resource_map(db, [a.resource_id for a in alerts])
    return {rid: resource_display_name(r) or f"资源#{rid}" for rid, r in rows.items()}


def alert_dict(
    alert: Alert,
    *,
    resource: Any = None,
    ds_names: dict[int, str] | None = None,
    names: dict[int, str] | None = None,
) -> dict[str, Any]:
    names = names or {}
    ds_id = getattr(resource, "ds_id", None) if resource is not None else None
    return {
        "id": alert.id,
        "alert_no": alert.alert_no,
        "resource_id": alert.resource_id,
        "resource_name": resource_display_name(resource),
        "ds_name": (ds_names or {}).get(int(ds_id)) if ds_id else None,
        "category": alert.category,
        "sub_type": alert.sub_type,
        "severity": alert.severity,
        "title": alert.title,
        "message": alert.message,
        "status": alert.status,
        "first_fired_at": as_iso(alert.first_fired_at),
        "last_fired_at": as_iso(alert.last_fired_at),
        "fire_count": int(alert.fire_count or 0),
        "assignee_id": alert.assignee_id,
        "assignee_name": names.get(int(alert.assignee_id)) if alert.assignee_id else None,
        "task_id": alert.task_id,
        "silenced_until": as_iso(alert.silenced_until),
        "plan_id": alert.plan_id,
        "rule_id": alert.rule_id,
        "dedup_key": alert.dedup_key,
        "metric": dict(alert.metric_json or {}),
        "acknowledged_at": as_iso(alert.acknowledged_at),
        "acknowledged_by": alert.acknowledged_by,
        "resolved_at": as_iso(alert.resolved_at),
        "resolution": alert.resolution,
        "escalated_at": as_iso(alert.escalated_at),
        "last_notified_at": as_iso(alert.last_notified_at),
        "created_at": as_iso(alert.created_at),
        "updated_at": as_iso(alert.updated_at),
    }


def event_dict(ev: AlertEvent, names: dict[int, str] | None = None) -> dict[str, Any]:
    names = names or {}
    return {
        "id": ev.id,
        "alert_id": ev.alert_id,
        "action": ev.action,
        "operator_id": ev.operator_id,
        "operator_name": names.get(int(ev.operator_id)) if ev.operator_id else "系统",
        "content": ev.content,
        "created_at": as_iso(ev.created_at),
    }


def _notify_log_dict(row: NotifyLog, names: dict[int, str] | None = None) -> dict[str, Any]:
    names = names or {}
    return {
        "id": row.id,
        "channel": row.channel,
        "recipient_id": row.recipient_id,
        "receiver_name": names.get(int(row.recipient_id)) if row.recipient_id else None,
        "target": row.target,
        "status": row.status,
        "error": row.error,
        "title": row.title,
        "created_at": as_iso(row.created_at),
    }


def add_event(db: Session, alert_id: int, action: str, *, operator_id: int | None = None, content: str | None = None) -> AlertEvent:
    ev = AlertEvent(
        alert_id=int(alert_id),
        action=action,
        operator_id=operator_id,
        content=(content or "")[:2000] or None,
        created_at=now_utc(),
    )
    db.add(ev)
    db.flush()
    return ev


# ====================================================================== 查询（列表/详情/统计）
def _split(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def build_alert_query(
    db: Session,
    user: CurrentUser | None,
    *,
    status: str | None = None,
    category: str | None = None,
    severity: str | None = None,
    resource_id: int | None = None,
    mine: bool = False,
    assignee_id: int | None = None,
    owner_id: int | None = None,
    ds_id: int | None = None,
    keyword: str | None = None,
    from_: datetime | None = None,
    to: datetime | None = None,
    days: int | None = None,
    active_only: bool = False,
):
    """构造预警查询（已注入数据范围）。worker/evaluator 传 `user=None` 拿全量。"""
    stmt = select(Alert)
    if user is not None:
        stmt = apply_resource_scope(stmt, db, user, Alert.resource_id)

    statuses = _split(status)
    if statuses:
        bad = [s for s in statuses if s not in ALERT_STATUSES]
        if bad:
            raise validation_error(f"非法状态：{','.join(bad)}")
        stmt = stmt.where(Alert.status.in_(statuses))
    elif active_only:
        stmt = stmt.where(Alert.status.in_(ACTIVE_STATUSES))

    categories = _split(category)
    if categories:
        stmt = stmt.where(Alert.category.in_(categories))
    severities = _split(severity)
    if severities:
        stmt = stmt.where(Alert.severity.in_(severities))
    if resource_id:
        stmt = stmt.where(Alert.resource_id == int(resource_id))
    if assignee_id:
        stmt = stmt.where(Alert.assignee_id == int(assignee_id))
    if from_ is not None:
        stmt = stmt.where(Alert.last_fired_at >= from_)
    if to is not None:
        stmt = stmt.where(Alert.first_fired_at <= to)
    if days:
        stmt = stmt.where(Alert.last_fired_at >= now_utc() - timedelta(days=int(days)))

    # "只看我负责的" / owner_id：资源主/备负责人中包含该用户 或 该用户是处理人
    owner_uid = None
    if mine and user is not None:
        owner_uid = user.id
    elif owner_id:
        owner_uid = int(owner_id)
    if owner_uid:
        owner_model = resource_owner_model()
        clauses = [Alert.assignee_id == owner_uid]
        if owner_model is not None:
            clauses.append(
                Alert.resource_id.in_(select(owner_model.resource_id).where(owner_model.user_id == owner_uid))
            )
        else:
            # 资源负责人表不可用时退化为"处理人"语义
            pass
        stmt = stmt.where(or_(*clauses))

    if ds_id:
        rmodel = resource_model()
        if rmodel is not None:
            stmt = stmt.where(
                Alert.resource_id.in_(select(rmodel.id).where(rmodel.ds_id == int(ds_id)))
            )
    if keyword:
        like = f"%{keyword.strip()}%"
        rmodel = resource_model()
        clauses = [Alert.title.like(like), Alert.message.like(like), Alert.alert_no.like(like)]
        if rmodel is not None:
            clauses.append(Alert.resource_id.in_(select(rmodel.id).where(rmodel.object_name.like(like))))
        stmt = stmt.where(or_(*clauses))
    return stmt


def list_alerts(
    db: Session,
    params: PageParams,
    *,
    user: CurrentUser | None,
    status: str | None = None,
    category: str | None = None,
    severity: str | None = None,
    resource_id: int | None = None,
    mine: bool = False,
    assignee_id: int | None = None,
    owner_id: int | None = None,
    ds_id: int | None = None,
    keyword: str | None = None,
    from_: datetime | None = None,
    to: datetime | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    stmt = build_alert_query(
        db,
        user,
        status=status,
        category=category,
        severity=severity,
        resource_id=resource_id,
        mine=mine,
        assignee_id=assignee_id,
        owner_id=owner_id,
        ds_id=ds_id,
        keyword=keyword,
        from_=from_,
        to=to,
        days=days,
    )
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
    sort = params.sort or "-last_fired_at"
    stmt = apply_sort(stmt, Alert, sort, allowed=SORTABLE_ALERT_FIELDS)
    if "order_by" not in str(stmt).lower():  # 兜底排序，保证分页稳定
        stmt = stmt.order_by(Alert.last_fired_at.desc(), Alert.id.desc())
    rows = list(db.execute(stmt.offset(params.offset).limit(params.limit)).scalars().all())
    resources = _resource_map(db, [a.resource_id for a in rows])
    ds_names = _ds_name_map(db, [getattr(r, "ds_id", None) for r in resources.values()])
    names = _name_map(db, [a.assignee_id for a in rows])
    items = [alert_dict(a, resource=resources.get(a.resource_id), ds_names=ds_names, names=names) for a in rows]
    return make_page(items, total, params)


def get_alert_or_404(db: Session, alert_id: int, user: CurrentUser | None = None) -> Alert:
    stmt = select(Alert).where(Alert.id == int(alert_id))
    if user is not None:
        stmt = apply_resource_scope(stmt, db, user, Alert.resource_id)
    row = db.execute(stmt).scalars().first()
    if row is None:
        raise not_found("预警")
    return row


def evidence_series(db: Session, alert: Alert, days: int = 14) -> list[dict[str, Any]]:
    """证据走势：从 `resource_daily_metric` 取近 N 天的当日增量（缺失日为 null）。"""
    model = daily_metric_model()
    if model is None:
        return []
    today = today_local()
    start = today - timedelta(days=max(1, int(days)) - 1)
    try:
        rows = db.execute(
            select(model.stat_date, model.delta_rows, model.row_count_end).where(
                model.resource_id == alert.resource_id,
                model.stat_date >= start,
                model.stat_date <= today,
            )
        ).all()
    except Exception:  # noqa: BLE001
        return []
    by_date = {d: (delta, rc) for d, delta, rc in rows}
    metric = alert.metric_json or {}
    metric_name = str(metric.get("metric") or "daily_delta")
    out: list[dict[str, Any]] = []
    for i in range(max(1, int(days))):
        d = start + timedelta(days=i)
        delta, row_count = by_date.get(d, (None, None))
        value = row_count if metric_name == "row_count" else delta
        out.append({"date": d.isoformat(), "label": d.strftime("%m-%d"), "value": value})
    return out


def evidence_threshold(alert: Alert) -> float | None:
    """证据阈值（前端在走势图上画虚线）。"""
    m = alert.metric_json or {}
    for key in ("threshold", "deviation_threshold", "threshold_minutes"):
        v = m.get(key)
        if isinstance(v, (int, float)):
            return float(v)
    base = m.get("baseline")
    low = m.get("deviation_factor_low")
    high = m.get("deviation_factor_high")
    direction = str(m.get("direction") or "")
    if isinstance(base, (int, float)):
        if "低" in direction or (isinstance(m.get("ratio"), (int, float)) and float(m["ratio"]) < 1):
            if isinstance(low, (int, float)):
                return float(base) * float(low)
        if isinstance(high, (int, float)) and high >= 1:
            return float(base) * float(high)
    if alert.category == CATEGORY_CHECK_FAILED and isinstance(m.get("threshold"), (int, float)):
        return float(m["threshold"])
    return None


def get_alert_detail(db: Session, alert_id: int, user: CurrentUser | None = None, *, with_config: bool = True) -> dict[str, Any]:
    alert = get_alert_or_404(db, alert_id, user)
    resource = _resource_or_404(db, alert.resource_id)
    ds_names = _ds_name_map(db, [getattr(resource, "ds_id", None)])
    names = _name_map(db, [alert.assignee_id])
    data = alert_dict(alert, resource=resource, ds_names=ds_names, names=names)

    event_rows = list(
        db.execute(select(AlertEvent).where(AlertEvent.alert_id == alert.id).order_by(AlertEvent.created_at.asc(), AlertEvent.id.asc()))
        .scalars()
        .all()
    )
    op_names = _name_map(db, [e.operator_id for e in event_rows])
    log_rows = list(
        db.execute(select(NotifyLog).where(NotifyLog.biz_type == "alert", NotifyLog.biz_id == alert.id).order_by(NotifyLog.created_at.desc(), NotifyLog.id.desc()).limit(50))
        .scalars()
        .all()
    )
    log_names = _name_map(db, [r.recipient_id for r in log_rows])
    notifications = [_notify_log_dict(r, log_names) for r in log_rows]

    data.update(
        {
            "events": [event_dict(e, op_names) for e in event_rows],
            "notifications": notifications,
            "notify_logs": notifications,
            "evidence_series": evidence_series(db, alert),
            "evidence_threshold": evidence_threshold(alert),
            "notify_config": _notify_config_snapshot(db) if with_config else {},
        }
    )
    return data


def _notify_config_snapshot(db: Session) -> dict[str, Any]:
    try:
        from app.modules.notify import service as notify_service

        return notify_service.config_snapshot(db)
    except Exception:  # noqa: BLE001 - notify 模块未就绪
        return {}


def stats(
    db: Session,
    user: CurrentUser | None = None,
    *,
    from_: datetime | None = None,
    to: datetime | None = None,
) -> dict[str, Any]:
    """顶部统计条：`{open, p1, today, mtta_min, mttr_min, ...}`（受数据范围限制）。"""
    now = now_utc()
    day_start = local_day_start_utc(today_local())
    base = build_alert_query(db, user)

    def _count(stmt) -> int:
        return int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)

    open_count = _count(base.where(Alert.status.in_(ACTIVE_STATUSES)))
    p1_count = _count(base.where(Alert.status.in_(ACTIVE_STATUSES), Alert.severity == "P1"))
    if from_ is not None or to is not None:
        today_q = base
        if from_ is not None:
            today_q = today_q.where(Alert.first_fired_at >= from_)
        if to is not None:
            today_q = today_q.where(Alert.first_fired_at <= to)
    else:
        today_q = base.where(Alert.first_fired_at >= day_start)
    today_count = _count(today_q)

    # MTTA：首次发生 → 认领 的平均分钟数（最近 7 天 / 指定区间）
    start = from_ or (now - timedelta(days=7))
    ack_rows = db.execute(
        build_alert_query(db, user)
        .where(Alert.first_fired_at >= start, Alert.acknowledged_at.is_not(None))
        .with_only_columns(Alert.first_fired_at, Alert.acknowledged_at)
        .limit(5000)
    ).all()
    mtta_values = [
        (ack - first).total_seconds() / 60.0
        for first, ack in ack_rows
        if first is not None and ack is not None and ack >= first
    ]
    res_rows = db.execute(
        build_alert_query(db, user)
        .where(Alert.first_fired_at >= start, Alert.resolved_at.is_not(None), Alert.resolution != "auto")
        .with_only_columns(Alert.first_fired_at, Alert.resolved_at)
        .limit(5000)
    ).all()
    mttr_values = [
        (res - first).total_seconds() / 60.0
        for first, res in res_rows
        if first is not None and res is not None and res >= first
    ]
    cat_rows = db.execute(
        build_alert_query(db, user).with_only_columns(Alert.category, func.count()).group_by(Alert.category)
    ).all()
    sev_rows = db.execute(
        build_alert_query(db, user)
        .where(Alert.status.in_(ACTIVE_STATUSES))
        .with_only_columns(Alert.severity, func.count())
        .group_by(Alert.severity)
    ).all()
    dated = build_alert_query(db, user)
    if from_ is not None:
        dated = dated.where(Alert.first_fired_at >= from_)
    if to is not None:
        dated = dated.where(Alert.first_fired_at <= to)
    return {
        "open": open_count,
        "p1": p1_count,
        "today": today_count,
        "acknowledged": _count(base.where(Alert.status == STATUS_ACKNOWLEDGED)),
        "total": _count(dated),
        "mtta_min": round(sum(mtta_values) / len(mtta_values), 1) if mtta_values else None,
        "mttr_min": round(sum(mttr_values) / len(mttr_values), 1) if mttr_values else None,
        "by_category": [{"category": c, "count": int(n)} for c, n in cat_rows],
        "by_severity": [{"severity": s, "count": int(n)} for s, n in sev_rows],
    }


# ====================================================================== 动作（ack/resolve/silence/to-task）
def ack_alert(db: Session, alert_id: int, user: CurrentUser | None, note: str | None = None) -> dict[str, Any]:
    """认领：open/silenced → acknowledged（并发下后到者不覆盖已有处理人）。"""
    alert = get_alert_or_404(db, alert_id, user)
    if alert.status in (STATUS_RESOLVED, STATUS_CLOSED):
        raise conflict("ALERT_CLOSED", "预警已关闭，无法认领")
    if user is None:
        raise validation_error("认领需要登录用户")
    if alert.assignee_id and int(alert.assignee_id) != int(user.id):
        raise conflict(
            "ALERT_ASSIGNED",
            "预警已被他人认领",
            {"assignee_id": alert.assignee_id},
        )
    prev = alert.status
    if not alert.assignee_id:
        alert.assignee_id = user.id
        alert.acknowledged_at = alert.acknowledged_at or now_utc()
        alert.acknowledged_by = alert.acknowledged_by or user.id
    if prev == STATUS_OPEN:
        alert.status = STATUS_ACKNOWLEDGED
    db.flush()
    add_event(
        db,
        alert.id,
        ACTION_ACK if prev != STATUS_SILENCED else ACTION_REOPEN,
        operator_id=user.id,
        content=note or ("认领处理" if prev != STATUS_SILENCED else "静默中认领，恢复处理"),
    )
    if prev == STATUS_SILENCED:
        alert.status = STATUS_ACKNOWLEDGED
        alert.silenced_until = None
        db.flush()
    _refresh_batch_of(db, alert)
    return {"id": alert.id, "status": alert.status, "message": "已认领"}


def unack_alert(db: Session, alert_id: int, user: CurrentUser | None, note: str | None = None) -> dict[str, Any]:
    """撤销认领：acknowledged → open，清空处理人（误点「认领」的回退，docs/06）。"""
    alert = get_alert_or_404(db, alert_id, user)
    if alert.status in (STATUS_RESOLVED, STATUS_CLOSED):
        raise conflict("ALERT_CLOSED", "预警已关闭，无法撤销认领")
    if alert.status != STATUS_ACKNOWLEDGED:
        raise conflict("ALERT_NOT_ACKED", "该预警尚未认领，无需撤销")
    alert.status = STATUS_OPEN
    alert.assignee_id = None
    alert.acknowledged_at = None
    alert.acknowledged_by = None
    db.flush()
    add_event(db, alert.id, ACTION_REOPEN, operator_id=getattr(user, "id", None), content=note or "撤销认领，重新进入待处理")
    _refresh_batch_of(db, alert)
    return {"id": alert.id, "status": alert.status, "message": "已撤销认领"}


def _archive_resolved_dedup(db: Session, alert: Alert) -> None:
    """把同 dedup_key 的历史 resolved 行归档出唯一键（`dedup_key#<id>`），避免"reopen→再关闭"撞唯一键。"""
    try:
        rows = db.execute(
            select(Alert).where(
                Alert.dedup_key == alert.dedup_key,
                Alert.id != alert.id,
                Alert.status == STATUS_RESOLVED,
            )
        ).scalars().all()
    except Exception as exc:  # noqa: BLE001
        logger.debug("归档历史 resolved dedup_key 失败（忽略）：%s", type(exc).__name__)
        return
    for row in rows:
        row.dedup_key = f"{alert.dedup_key}#{row.id}"[:255]
    if rows:
        db.flush()


def resolve_alert(
    db: Session,
    alert_id: int,
    user: CurrentUser | None,
    resolution: str,
    *,
    auto: bool = False,
) -> dict[str, Any]:
    alert = get_alert_or_404(db, alert_id, user)
    if alert.status in (STATUS_RESOLVED, STATUS_CLOSED) and not auto:
        raise conflict("ALERT_CLOSED", "预警已关闭")
    if not auto and not (resolution or "").strip():
        raise validation_error("请填写关闭原因")
    # 唯一键 uk_alert_dedup_open(dedup_key, status)：同 dedup_key 可能已有一条 resolved
    # （同一资源/类别复发的历史预警），直接改状态会撞键 → 500。这里先把历史 resolved 行的
    # dedup_key 归档成 `原键#<id>`，保留审计可追溯（docs/06：同一 dedup_key 只有一条活跃预警）。
    _archive_resolved_dedup(db, alert)
    alert.status = STATUS_RESOLVED
    alert.resolved_at = now_utc()
    alert.resolution = (resolution or "auto")[:255]
    alert.silenced_until = None
    db.flush()
    add_event(
        db,
        alert.id,
        ACTION_RESOLVE,
        operator_id=None if auto else (user.id if user else None),
        content=alert.resolution,
    )
    _refresh_resource_state(db, alert.resource_id)
    _refresh_batch_of(db, alert)
    return {"id": alert.id, "status": alert.status, "resolution": alert.resolution, "message": "已关闭"}


def _refresh_batch_of(db: Session, alert: Alert) -> dict[str, Any] | None:
    """子预警状态变化后刷新所属批次；**批次内子预警全部关闭 → 批次 resolved + 恢复汇总通知一次**。"""
    if not getattr(alert, "batch_id", None):
        return None
    try:
        from app.modules.alert import batch as batch_mod

        out = batch_mod.refresh_batch(db, alert.batch_id)
        if out and out.get("resolved_now"):
            notify_recovery_summary(db, out["batch"], total=out.get("total") or 0)
        return out
    except Exception as exc:  # noqa: BLE001
        logger.debug("批次刷新失败：%s", type(exc).__name__)
        return None


def notify_recovery_summary(db: Session, batch: Any, *, total: int = 0) -> dict[str, Any]:
    """批次**恢复汇总通知**（docs/06 §4.0 第 5 条）：一个事件只推一条，标题前缀 `[已恢复]`。"""
    if batch is None:
        return {"skipped": "无批次"}
    return notify_batch(db, batch, force=True, title_prefix="[已恢复] ")


def silence_alert(db: Session, alert_id: int, user: CurrentUser | None, hours: float, reason: str | None = None) -> dict[str, Any]:
    if hours is None or float(hours) <= 0:
        raise validation_error("静默时长必须大于 0 小时")
    if float(hours) > 24 * 365:
        raise validation_error("静默时长过长（最多 365 天）")
    alert = get_alert_or_404(db, alert_id, user)
    if alert.status in (STATUS_RESOLVED, STATUS_CLOSED):
        raise conflict("ALERT_CLOSED", "预警已关闭，无需静默")
    until = now_utc() + timedelta(hours=float(hours))
    alert.status = STATUS_SILENCED
    alert.silenced_until = until
    db.flush()
    add_event(
        db,
        alert.id,
        ACTION_SILENCE,
        operator_id=user.id if user else None,
        content=f"静默 {hours} 小时（至 {as_iso(until)}）{('：' + reason) if reason else ''}",
    )
    return {
        "id": alert.id,
        "status": alert.status,
        "silenced_until": as_iso(until),
        "message": "已静默",
    }


def add_comment(db: Session, alert_id: int, user: CurrentUser | None, content: str) -> dict[str, Any]:
    alert = get_alert_or_404(db, alert_id, user)
    add_event(db, alert.id, ACTION_COMMENT, operator_id=user.id if user else None, content=content)
    return {"id": alert.id, "message": "已记录"}


def _mark_task(db: Session, alert: Alert, task_id: int, content: str | None = None) -> None:
    alert.status = STATUS_TASKED
    alert.task_id = int(task_id)
    add_event(db, alert.id, ACTION_TASK, operator_id=None, content=content or f"已转为运维任务 #{task_id}")


def to_task(
    db: Session,
    alert_id: int,
    user: CurrentUser,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """预警 → 运维任务（调用 task 模块 `service.create_task`，本模块不改 task 表）。"""
    alert = get_alert_or_404(db, alert_id, user)
    if alert.task_id:
        return {
            "task_id": int(alert.task_id),
            "alert_id": alert.id,
            "message": "预警已关联任务",
            "status": alert.status,
        }
    try:
        from app.modules.task import service as task_service
    except ImportError as exc:
        raise not_implemented("任务模块（task）尚未就绪，无法转为运维任务") from exc
    fn = getattr(task_service, "create_task", None)
    if fn is None:
        raise not_implemented("任务模块未提供 create_task 接口")

    due_at = _parse_dt(payload.get("due_at"))
    # 任务优先级入参兼容「高/中/低」与内部码 P1/P2/P3（落库统一内部码）
    from app.modules.task.models import parse_priority

    priority = parse_priority(payload.get("priority")) or parse_priority(alert.severity) or "P2"
    # 任务分类（docs/22 §4.4）：显式 `category_id` 优先；不传则**按预警类别映射**默认分类
    # （`CATEGORY_FOR_ALERT_CATEGORY`：VOLUME_ABNORMAL → 运维/数据治理 等）。
    # 映射放在这里而不是 task 模块内部，是因为本入口用的是通用 `create_task`（不知道预警类别）。
    category_id = payload.get("category_id")
    task_type_hint: str | None = None
    if not category_id:
        try:
            from app.modules.task import categories as task_categories

            mapped = task_categories.get_category_by_code_any(
                db, task_categories.alert_default_category_code(alert.category)
            )
            if mapped is not None:
                category_id = int(mapped.id)
                # 映射到专项分类（SPECIAL → 专项/其他工作）时任务也必须是 project，否则 422 类型不一致
                task_type_hint = mapped.task_type
        except Exception as exc:  # noqa: BLE001 - 分类表缺失/迁移未跑时退回兜底分类由 task 模块处理
            logger.debug("预警类别 → 任务分类映射失败（alert=%s）：%s", alert.id, exc)
    description = f"来源预警 {alert.alert_no}：{alert.message or alert.title}"
    try:
        task = fn(
            db,
            user,
            title=alert.title,
            priority=priority,
            category_id=category_id,
            resource_id=alert.resource_id,
            collaborator_ids=[int(i) for i in (payload.get("collaborator_ids") or []) if i],
            due_at=due_at,
            source="alert",
            from_alert_id=alert.id,
            description=description,
            ai_generate=bool(payload.get("ai_generate")),
            task_type=task_type_hint or "ops",
        )
    except TypeError as exc:
        # 签名不同（task 模块版本演进）→ 重试最小参数集
        logger.warning("create_task 签名不匹配，降级调用：%s", type(exc).__name__)
        try:
            task = fn(db, user, title=alert.title, from_alert_id=alert.id, resource_id=alert.resource_id)
        except Exception as exc2:  # noqa: BLE001
            raise not_implemented(f"任务模块接口不兼容：{exc2}") from exc2
    except Exception as exc:  # noqa: BLE001 - task 侧异常不应打断预警中心
        logger.warning("预警转任务失败（alert=%s）：%s", alert.id, type(exc).__name__)
        from app.core.errors import AppError

        if isinstance(exc, AppError):
            raise
        raise not_implemented(f"任务模块暂不可用：{type(exc).__name__}") from exc

    task_id = int(getattr(task, "id", 0) or 0)
    if alert.task_id != task_id:  # task 模块可能已通过 mark_task_created 回写
        _mark_task(db, alert, task_id)
    db.flush()
    lock = None
    try:
        lock = task_service.lock_state(db, task_id)
    except Exception:  # noqa: BLE001
        lock = None
    return {
        "task_id": task_id,
        "task_no": getattr(task, "task_no", None),
        "alert_id": alert.id,
        "status": getattr(task, "status", None),
        "content_md": getattr(task, "content_md", None),
        "ai_generated": False,
        "ai_status": "streaming" if payload.get("ai_generate") else None,
        "edit_lock": lock,
    }


def _parse_dt(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.tzinfo and value.astimezone(__import__("datetime").timezone.utc).replace(tzinfo=None) or value
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise validation_error(f"时间格式不合法：{value}") from exc
    if dt.tzinfo is not None:
        from datetime import timezone as _tz

        return dt.astimezone(_tz.utc).replace(tzinfo=None)
    return dt


# ---- 供 task 模块回调（backend-3 的 `_mark_alert_tasked` 会找这两个名字） ----
def mark_task_created(db: Session, *, alert_id: int, task_id: int) -> bool:
    alert = db.get(Alert, int(alert_id))
    if alert is None:
        return False
    alert.task_id = int(task_id)
    if alert.status not in (STATUS_RESOLVED, STATUS_CLOSED):
        alert.status = STATUS_TASKED
    db.flush()
    add_event(db, alert.id, ACTION_TASK, operator_id=None, content=f"已转为运维任务 #{task_id}")
    return True


link_task = mark_task_created  # 兼容 backend-3 的另一处命名


def auto_resolve_by_task(db: Session, *, task_id: int) -> int:
    """任务关闭 → 关联预警自动关闭（由 task 模块调用）。"""
    rows = list(db.execute(select(Alert).where(Alert.task_id == int(task_id), Alert.status.in_(ACTIVE_STATUSES))).scalars().all())
    for alert in rows:
        alert.status = STATUS_RESOLVED
        alert.resolved_at = now_utc()
        alert.resolution = "关联任务已完成"
        add_event(db, alert.id, ACTION_RESOLVE, operator_id=None, content="关联任务已完成，自动关闭")
        _refresh_resource_state(db, alert.resource_id)
    db.flush()
    return len(rows)


# ====================================================================== 规则模板
def _as_spec(value: Any, *, default_method: str | None = "yoy") -> dict[str, Any]:
    """统一规则结构：兼容 {no_update,volume,check_failed} 字典与 [{type,params}] 数组两种写法。

    - 字典：直接返回（缺省字段由 rulespec.validate_spec 补齐）
    - 数组：按 type 映射到 spec 分组
    """
    if isinstance(value, dict):
        return value
    if not isinstance(value, list):
        return {}
    spec = rulespec.default_spec("B") if hasattr(rulespec, "default_spec") else {}
    import copy

    spec = copy.deepcopy(spec)
    # 数组形态只包含"显式声明的规则"，未声明的分组要禁用，避免默认 spec 把未配置的规则也打开
    for group in ("no_update", "volume", "check_failed"):
        if isinstance(spec.get(group), dict):
            spec[group]["enabled"] = False
    for item in value:
        if not isinstance(item, dict):
            continue
        text = f"{item.get('type', '')} {item.get('sub_type', '')}".upper()
        params = item.get("params") or {}
        sev = item.get("severity")
        if "NO_UPDATE" in text:
            spec.setdefault("no_update", {})
            spec["no_update"]["enabled"] = bool(item.get("enabled", True))
            if params.get("expected_interval_minutes"):
                spec["no_update"]["expected_interval_minutes"] = params["expected_interval_minutes"]
            if params.get("grace_minutes"):
                spec["no_update"]["tolerance_factor"] = round(1 + params["grace_minutes"] / max(params["expected_interval_minutes"], 1), 2)
            if sev:
                spec["no_update"]["severity"] = sev
        elif "VOLUME" in text:
            spec.setdefault("volume", {})
            spec["volume"]["enabled"] = bool(item.get("enabled", True))
            if params.get("ratio_low") is not None:
                spec["volume"]["deviation_factor_low"] = params["ratio_low"]
            if params.get("ratio_high") is not None:
                spec["volume"]["deviation_factor_high"] = params["ratio_high"]
            if params.get("min_baseline_rows") is not None:
                spec["volume"]["min_abs_rows"] = params["min_baseline_rows"]
            if params.get("compare_unit"):
                spec["volume"].setdefault("baseline", {})["compare_unit"] = params["compare_unit"]
        elif "CHECK_FAILED" in text:
            spec.setdefault("check_failed", {})
            spec["check_failed"]["enabled"] = bool(item.get("enabled", True))
            if params.get("consecutive"):
                spec["check_failed"]["consecutive"] = params["consecutive"]
            if sev:
                spec["check_failed"]["severity"] = sev
    return spec


def template_dict(row: AlertRuleTemplate) -> dict[str, Any]:
    notify = row.notify_json or {}
    return {
        "id": row.id,
        "name": row.name,
        "scope": row.scope,
        "project_id": row.project_id,
        "description": row.description,
        "enabled": bool(row.enabled),
        "rules_json": row.rules_json or [],
        "rules_spec": _as_spec(row.rules_json),
        "notify_json": notify,
        "notify_spec": notify if isinstance(notify, dict) else {},
        "match_json": dict(row.match_json or {}),
        "is_default": bool(row.is_default),
        "created_at": as_iso(row.created_at),
        "updated_at": as_iso(row.updated_at),
    }


def list_templates(db: Session, *, scope: str | None = None, enabled: bool | None = None) -> list[dict[str, Any]]:
    stmt = select(AlertRuleTemplate)
    if scope:
        stmt = stmt.where(AlertRuleTemplate.scope == scope)
    if enabled is not None:
        stmt = stmt.where(AlertRuleTemplate.enabled.is_(bool(enabled)))
    rows = list(db.execute(stmt.order_by(AlertRuleTemplate.id.asc())).scalars().all())
    return [template_dict(r) for r in rows]


def _check_scope(scope: str, project_id: int | None) -> None:
    if scope not in TEMPLATE_SCOPES:
        raise validation_error(f"非法作用域：{scope}（可选 {TEMPLATE_SCOPES}）")
    if scope == SCOPE_PROJECT and not project_id:
        raise validation_error("scope=project 时必须指定 project_id")


def create_template(db: Session, data: dict[str, Any], user: CurrentUser | None = None) -> AlertRuleTemplate:
    name = (data.get("name") or "").strip()
    if not name:
        raise validation_error("模板名称不能为空")
    scope = data.get("scope") or SCOPE_GLOBAL
    _check_scope(scope, data.get("project_id"))
    spec, _warnings = rulespec.validate_spec(data.get("rules_spec") or {})
    row = AlertRuleTemplate(
        name=name[:128],
        scope=scope,
        project_id=data.get("project_id") if scope == SCOPE_PROJECT else None,
        description=(data.get("description") or None),
        enabled=bool(data.get("enabled", True)),
        rules_json=spec,
        notify_json=data.get("notify_spec") or None,
        match_json=data.get("match_json") or None,
        is_default=bool(data.get("is_default", False)),
        created_by=user.id if user else None,
    )
    db.add(row)
    db.flush()
    return row


def update_template(db: Session, template_id: int, data: dict[str, Any], user: CurrentUser | None = None) -> AlertRuleTemplate:
    row = db.get(AlertRuleTemplate, int(template_id))
    if row is None:
        raise not_found("规则模板")
    if data.get("name") is not None:
        name = (data["name"] or "").strip()
        if not name:
            raise validation_error("模板名称不能为空")
        row.name = name[:128]
    scope = data.get("scope") or row.scope
    project_id = data.get("project_id", row.project_id)
    _check_scope(scope, project_id)
    row.scope = scope
    row.project_id = project_id if scope == SCOPE_PROJECT else None
    if data.get("description") is not None:
        row.description = data["description"] or None
    if data.get("enabled") is not None:
        row.enabled = bool(data["enabled"])
    if data.get("rules_spec") is not None:
        spec, _warnings = rulespec.validate_spec(data["rules_spec"] or {})
        row.rules_json = spec
    if data.get("notify_spec") is not None:
        row.notify_json = data["notify_spec"] or None
    if data.get("match_json") is not None:
        row.match_json = data["match_json"] or None
    db.flush()
    return row


def delete_template(db: Session, template_id: int) -> None:
    row = db.get(AlertRuleTemplate, int(template_id))
    if row is None:
        raise not_found("规则模板")
    in_use = db.execute(select(func.count()).select_from(AlertRule).where(AlertRule.template_id == row.id)).scalar()
    if in_use:
        raise conflict("TEMPLATE_IN_USE", f"模板仍被 {int(in_use)} 条资源规则引用，请先解绑")
    db.delete(row)
    db.flush()


# ====================================================================== 资源规则
def resolve_spec(
    db: Session,
    resource_id: int,
    *,
    rule: AlertRule | None = None,
) -> tuple[dict[str, Any], AlertRule | None, AlertRuleTemplate | None]:
    """合并规则：默认值 ← 模板 ← 资源覆盖（docs/06 §2.1）。"""
    if rule is None:
        rule = get_rule(db, resource_id)
    resource = _resource_or_404(db, resource_id)
    template: AlertRuleTemplate | None = None
    update_mode = getattr(resource, "update_mode", None) or "B"

    # 资源显式绑定的模板 > 按更新模式匹配的默认模板
    template_id = getattr(resource, "alert_rule_template_id", None) or (rule.template_id if rule else None)
    if template_id:
        template = db.get(AlertRuleTemplate, int(template_id))
    if template is None:
        template = _match_template(db, update_mode)
    spec = rulespec.default_spec(update_mode)
    if template is not None and template.rules_json:
        spec = rulespec.merge_spec(spec, _as_spec(template.rules_json, default_method=None))
    if rule is not None and rule.rules_json:
        spec = rulespec.merge_spec(spec, _as_spec(rule.rules_json))
    return spec, rule, template


def _match_template(db: Session, update_mode: str) -> AlertRuleTemplate | None:
    """按 `match_json.update_mode` 匹配启用中的全局模板（无匹配则取第一个启用的全局模板）。"""
    try:
        rows = list(
            db.execute(
                select(AlertRuleTemplate).where(
                    AlertRuleTemplate.enabled.is_(True), AlertRuleTemplate.scope == SCOPE_GLOBAL
                ).order_by(AlertRuleTemplate.id.asc())
            ).scalars().all()
        )
    except Exception:  # noqa: BLE001
        return None
    if update_mode and str(update_mode).upper() not in ("A", "B", "C"):
        update_mode = ""
    for row in rows:
        match = row.match_json or {}
        modes = match.get("update_mode")
        if isinstance(modes, list) and update_mode and update_mode in [str(m).upper() for m in modes]:
            return row
    # 没有按模式限定的模板：所有资源共享"全局默认规则"
    for row in rows:
        if not (row.match_json or {}).get("update_mode"):
            return row
    return None


def get_rule(db: Session, resource_id: int) -> AlertRule | None:
    try:
        return db.execute(select(AlertRule).where(AlertRule.resource_id == int(resource_id))).scalars().first()
    except Exception:  # noqa: BLE001
        return None


def ensure_rule(db: Session, resource_id: int, template: AlertRuleTemplate | None = None) -> AlertRule:
    rule = get_rule(db, resource_id)
    if rule is not None:
        return rule
    resource = _resource_or_404(db, resource_id)
    update_mode = getattr(resource, "update_mode", None) or "B"
    spec = rulespec.default_spec(update_mode)
    learn_days = int(spec["volume"]["baseline"].get("learn_days") or 7)
    rule = AlertRule(
        resource_id=int(resource_id),
        template_id=template.id if template else None,
        rules_json=spec,
        state="learning",
        learn_start_at=now_utc(),
        enabled=True,
        baseline_json={"learning_days": learn_days, "state": "learning"},
    )
    db.add(rule)
    try:
        db.flush()
    except Exception:  # noqa: BLE001 - 并发创建时唯一键冲突：回查
        db.rollback()
        rule = get_rule(db, resource_id)
        if rule is None:
            raise
    return rule


def get_resource_rule(db: Session, resource_id: int, user: CurrentUser | None = None) -> dict[str, Any]:
    ensure_resource_visible(db, user, resource_id)
    resource = _resource_or_404(db, resource_id)
    if resource is None:
        raise not_found("资源")
    rule = ensure_rule(db, resource_id)
    spec, rule, template = resolve_spec(db, resource_id, rule=rule)
    baseline = dict(rule.baseline_json or {})
    learn_start = rule.learn_start_at
    return {
        "id": rule.id,
        "resource_id": int(resource_id),
        "resource_name": resource_display_name(resource),
        "enabled": bool(rule.enabled),
        "rules_spec": spec,
        "baseline": baseline,
        "template_id": template.id if template else rule.template_id,
        "template_name": template.name if template else None,
        "learn_start_at": as_iso(learn_start),
        "state": rule.state or baseline.get("state") or "active",
        "last_eval_at": as_iso(rule.last_eval_at),
        "updated_at": as_iso(rule.updated_at),
        "updated_by_name": None,
        "warnings": [],
        # 资源详情页（ResourceDetailView.vue）用到的兼容字段
        "override": bool(rule.rules_json),
        "summary": rulespec.spec_summary(spec),
    }


def save_resource_rule(
    db: Session,
    resource_id: int,
    rules_spec: dict[str, Any],
    user: CurrentUser | None = None,
    *,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """保存资源规则：校验 → 写入 → **重置学习期**（docs/06 §3.2 基线状态机）。"""
    ensure_resource_visible(db, user, resource_id)
    resource = _resource_or_404(db, resource_id)
    if resource is None:
        raise not_found("资源")
    try:
        spec, warnings = rulespec.validate_spec(rules_spec)
    except ValueError as exc:
        raise validation_error(str(exc)) from exc
    rule = ensure_rule(db, resource_id)
    rule.rules_json = spec
    if enabled is not None:
        rule.enabled = bool(enabled)
    # 重置学习期：阈值变化后旧基线不可信
    rule.state = "learning"
    rule.learn_start_at = now_utc()
    left = int(spec["volume"]["baseline"].get("learn_days") or 7)
    baseline = dict(rule.baseline_json or {})
    baseline.update({"state": "learning", "learn_days": left, "reset_at": as_iso(now_utc()), "note": "阈值修改，基线重置"})
    rule.baseline_json = baseline
    db.flush()
    data = get_resource_rule(db, resource_id)
    data["warnings"] = warnings
    return data


def simulate(
    db: Session,
    resource_id: int,
    *,
    rules_spec: dict[str, Any] | None = None,
    days: int = 30,
    user: CurrentUser | None = None,
) -> dict[str, Any]:
    """用历史日指标跑一遍引擎，返回命中次数与命中原因（验证阈值是否合理）。

    不做学习期/去重/静默等状态判断，只看"给定 spec 时历史每天是否会命中"。
    """
    ensure_resource_visible(db, user, resource_id)
    resource = _resource_or_404(db, resource_id)
    if resource is None:
        raise not_found("资源")
    if rules_spec:
        try:
            spec, warnings = rulespec.validate_spec(rules_spec)
        except ValueError as exc:
            raise validation_error(str(exc)) from exc
    else:
        spec, _rule, _tpl = resolve_spec(db, resource_id)
        warnings = []
    days = max(3, min(int(days or 30), 365))
    model = daily_metric_model()
    today = today_local()
    start = today - timedelta(days=days - 1)
    observations: list[VolumeObservation] = []
    if model is not None:
        try:
            rows = db.execute(
                select(model.stat_date, model.delta_rows, model.row_count_end).where(
                    model.resource_id == int(resource_id),
                    model.stat_date >= start,
                    model.stat_date <= today,
                ).order_by(model.stat_date.asc())
            ).all()
        except Exception:  # noqa: BLE001
            rows = []
        observations = [VolumeObservation(stat_date=d, delta=int(delta or 0), row_count=rc) for d, delta, rc in rows]
    first_date = observations[0].stat_date if observations else None
    name = resource_display_name(resource) or f"资源#{resource_id}"

    samples: list[str] = []
    hits = 0
    # 未更新：用当日最后更新时刻（无则为日末）模拟
    for obs in observations:
        hits_day = 0
        reasons: list[str] = []
        idx = observations.index(obs)
        window = observations[max(0, idx - 60) : idx + 1]
        vol_hits = engine.evaluate_volume(
            spec,
            window,
            obs.stat_date,
            first_metric_date=first_date,
            consecutive_zero_days=_zero_streak(window),
            resource_name=name,
        )
        for h in vol_hits:
            hits_day += 1
            reasons.append(f"{obs.stat_date.isoformat()} VOLUME_ABNORMAL/{h.sub_type}：{h.message[:160]}")
        hits += hits_day
        if hits_day and len(samples) < 50:
            samples.extend(reasons)
    # 未更新与采集失败各给一条"当前时刻"的判定说明（历史时刻无法还原）
    nu_hits = engine.evaluate_no_update(
        spec,
        now_utc(),
        getattr(resource, "last_update_time", None),
        row_count=getattr(resource, "row_count", None),
        resource_name=name,
    )
    for h in nu_hits:
        hits += 1
        if len(samples) < 50:
            samples.append(f"当前 NO_UPDATE/{h.sub_type}：{h.message[:160]}")
    note = None
    if not observations:
        note = "该资源暂无日指标历史，无法模拟（等待采集数据积累）"
    elif hits == 0:
        note = "近 %d 天无命中，阈值偏宽松或数据平稳" % days
    elif hits > max(3, days // 10):
        note = "命中较多（%d 次 / %d 天），建议适当放宽阈值" % (hits, len(observations))
    else:
        note = "命中 %d 次 / %d 天" % (hits, len(observations))
    return {
        "resource_id": int(resource_id),
        "days": days,
        "hits": hits,
        "samples": samples[:50],
        "checked_days": len(observations),
        "note": note,
        "warnings": warnings,
    }


def _zero_streak(window: list[VolumeObservation]) -> int:
    """窗口末尾连续"增量 == 0"的天数（不含最后一天，engine 会自行 +1）。"""
    streak = 0
    for obs in reversed(window[:-1]):
        if int(obs.delta) == 0:
            streak += 1
        else:
            break
    return streak


# ====================================================================== 评估（worker evaluator 调用）
def compute_dedup_key(resource_id: int, category: str, sub_type: str | None, window: str | None = None) -> str:
    """`md5(resource_id + category + sub_type + 窗口)`；窗口默认"自然日"（docs/06 §4）。"""
    day = window or today_local().isoformat()
    raw = f"{int(resource_id)}|{category}|{sub_type or ''}|{day}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _find_active(db: Session, dedup_key: str) -> Alert | None:
    try:
        return db.execute(
            select(Alert).where(Alert.dedup_key == dedup_key, Alert.status.in_(ACTIVE_STATUSES)).order_by(Alert.id.desc())
        ).scalars().first()
    except Exception:  # noqa: BLE001
        return None


def _open_conflict(db: Session, alert: Alert) -> Alert | None:
    """同 dedup_key 的另一条未闭环记录（唯一键冲突时兜底查找）。"""
    return db.execute(
        select(Alert)
        .where(Alert.dedup_key == alert.dedup_key, Alert.id != alert.id, Alert.status.in_(ACTIVE_STATUSES))
        .order_by(Alert.id.desc())
    ).scalars().first()


def _cooldown_active(alert: Alert, cooldown_minutes: int, now: datetime) -> bool:
    if not cooldown_minutes or alert.last_notified_at is None:
        return False
    return (now - alert.last_notified_at).total_seconds() < cooldown_minutes * 60


def notify_alert(
    db: Session,
    alert: Alert,
    spec: dict[str, Any] | None = None,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """发送预警通知（含冷却判断）。**永不抛异常**。

    批次（docs/06 §4.0）：若 `alert.batch_id` 指向的批次在窗口内**已经通知过**，则不再发送；
    需要"绕过窗口抑制"的一次性通知（P1 额外通知 / 恢复汇总）请直接用
    `notify_batch()` + `batch.mark_notified()`。
    """
    try:
        from app.modules.notify import service as notify_service
    except Exception:  # noqa: BLE001
        return {"skipped": "notify 模块未就绪"}
    spec = spec or {}
    ntf = spec.get("notify") or {}
    cooldown = int(ntf.get("cooldown_minutes") or 60)
    now = now_utc()
    if not force and _cooldown_active(alert, cooldown, now):
        return {"skipped": "冷却中"}
    if alert.status == STATUS_SILENCED and not force:
        return {"skipped": "已静默"}
    if not force and alert.batch_id:
        batch_row = db.get(AlertEventBatch, int(alert.batch_id))
        if batch_row is not None and batch_row.notified_at is not None:
            return {"skipped": "批次窗口内已通知"}
    channels = [c for c in (ntf.get("channels") or ["inapp"]) if c in ("inapp", "wecom", "dingtalk", "email")]
    recipients = _notify_recipients(db, alert, spec)
    resource = _resource_or_404(db, alert.resource_id)
    link = _alert_link(alert)
    result = notify_service.send_alert_notify(
        db,
        alert,
        channels=channels,
        recipient_ids=recipients,
        resource_name=resource_display_name(resource),
        link=link,
    )
    if any(str(v.get("status")) == "sent" for v in result.values()):
        alert.last_notified_at = now
        state = dict(alert.notify_state or {})
        state["last_channels"] = [k for k, v in result.items() if str(v.get("status")) == "sent"]
        alert.notify_state = state
    db.flush()
    return result


def notify_batch(
    db: Session,
    batch: Any,
    *,
    channels: list[str] | None = None,
    title_prefix: str = "",
    force: bool = False,
    p1: bool = False,
    at: datetime | None = None,
) -> dict[str, Any]:
    """**批次级通知**（一个批次窗口内只发一次；P1 / 恢复汇总可绕过窗口）。

    - 接收人按批次内**代表预警**解析四层链（取最近一条子预警；无子预警时取最严重的一条）；
    - 接收人快照回写到该批次的**全部子预警**（详情页"通知谁 + 命中哪层 + 为什么"）；
    - 发送成功后写 `batch.notified_at`（`p1=True` 时写 `p1_notified_at`）；
    - 试运行模式由 `notify.channels.send()` 统一静默（只留痕 `notify_log`），这里照常记账。
    **永不抛异常**。
    """
    at = at or now_utc()
    try:
        from app.modules.notify import service as notify_service
    except Exception:  # noqa: BLE001
        return {"skipped": "notify 模块未就绪"}
    try:
        if batch is None:
            return {"skipped": "无批次"}
        if batch.status == STATUS_SILENCED and not force:
            return {"skipped": "事件已静默"}
        if not force and not p1 and batch.notified_at is not None:
            return {"skipped": "批次窗口内已通知"}
        if p1 and batch.p1_notified_at is not None:
            return {"skipped": "P1 已额外通知"}

        children = list(db.execute(select(Alert).where(Alert.batch_id == int(batch.id))).scalars().all())
        if not children:
            return {"skipped": "批次无子预警"}
        children.sort(key=lambda a: (0 if (a.severity or "") == "P1" else 1, -(a.id or 0)))
        rep = children[0]
        chain, targets = resolve_notify_targets(db, rep, {}, at=at)
        for child in children:  # 快照回写全部子预警（详情页展示"通知谁 + 命中哪层 + 为什么"）
            child.notify_targets = targets
        ntf = (_rule_notify_spec(db, rep) or {}).get("notify") or {}
        selected = [c for c in (channels or ntf.get("channels") or ["inapp"]) if c in ("inapp", "wecom", "dingtalk", "email")]
        if "inapp" not in selected:
            selected.insert(0, "inapp")
        title = f"{title_prefix}[{batch.severity}] {batch.title}"
        msg = _build_batch_message(db, batch, rep, title, _batch_message(batch, children), targets)
        from app.modules.notify import channels as notify_channels

        results = notify_channels.send(db, selected, msg)
        sent_any = any(str(v.get("status")) == "sent" for v in results.values())
        if sent_any or _all_skipped_trial(results):
            from app.modules.alert import batch as batch_mod

            batch_mod.mark_notified(db, batch, p1=p1, at=at)
        summary = "；".join(f"{k}:{v.get('status')}" for k, v in results.items())[:2000]
        for child in children[:50]:
            try:
                add_event(db, child.id, ACTION_NOTIFY, operator_id=None, content=(("P1 额外通知：" if p1 else "批次通知：") + summary))
            except Exception:  # noqa: BLE001
                pass
        db.flush()
        return {"results": results, "recipients": targets, "batch_id": batch.id, "chain": chain}
    except Exception as exc:  # noqa: BLE001 - 通知失败绝不影响预警落库
        logger.warning("批次通知失败（batch=%s）：%s", getattr(batch, "id", None), type(exc).__name__)
        return {"skipped": f"批次通知异常：{type(exc).__name__}"}


def _all_skipped_trial(results: dict[str, Any]) -> bool:
    """试运行静默时仍要记"已通知"（否则关闭试运行后会把旧窗口全部补发，docs/06 §9）。"""
    return bool(results) and all(str(v.get("status")) == "skipped" and v.get("error") == "trial_mode" for v in results.values())


def _rule_notify_spec(db: Session, alert: Alert) -> dict[str, Any]:
    try:
        spec, _rule, _tpl = resolve_spec(db, alert.resource_id)
        return spec
    except Exception:  # noqa: BLE001
        return {}


def _batch_message(batch: Any, children: list[Alert]) -> str:
    """批次消息正文（docs/06 §4.0 形态：规模 / 首次与最近 / 单号 / 涉及资源）。"""
    lines = [
        f"{batch.title}",
        f"子预警 {int(batch.alert_count or 0)} 条（未处理 {int(batch.open_count or 0)} 条）",
        f"首次 {as_iso(batch.first_fired_at)}，最近 {as_iso(batch.last_fired_at)}",
        f"事件单号：{batch.batch_no}",
    ]
    sample = children[:8]
    if sample:
        shown = "、".join(f"#{a.resource_id}" for a in sample)
        lines.append("涉及资源：" + shown + ("…" if len(children) > 8 else ""))
    return "\n".join(lines)


def _build_batch_message(db: Session, batch: Any, rep: Alert, title: str, content: str, targets: list[dict[str, Any]]):
    from app.modules.notify import channels as notify_channels

    return notify_channels.NotifyMessage(
        title=title[:250],
        content=content,
        level="danger" if (batch.severity or "") == "P1" else ("warning" if (batch.severity or "") == "P2" else "info"),
        link=_batch_link(batch),
        biz_type="alert",
        biz_id=int(rep.id or 0),
        recipients=notify_channels.recipients_of(db, [int(t["user_id"]) for t in targets]),
        extra={
            "batch_id": batch.id,
            "batch_no": batch.batch_no,
            "event_title": batch.title,
            "count": int(batch.alert_count or 0),
        },
    )


def _batch_link(batch: Any) -> str | None:
    try:
        from app.core.config import settings

        return f"{settings.APP_BASE_URL.rstrip('/')}/alert/events/{batch.id}"
    except Exception:  # noqa: BLE001
        return None



def _alert_link(alert: Alert) -> str | None:
    try:
        from app.core.config import settings

        return f"{settings.APP_BASE_URL.rstrip('/')}/alert/{alert.id}"
    except Exception:  # noqa: BLE001
        return None


def upsert_alert(
    db: Session,
    hit: Hit,
    *,
    resource_id: int,
    spec: dict[str, Any] | None = None,
    plan_id: int | None = None,
    rule_id: int | None = None,
    notify: bool = True,
    resource_name: str | None = None,
) -> tuple[Alert, bool]:
    """写预警（dedup + **批次合并**）：返回 `(alert, created)`。

    - 已有同 dedup_key 的**活跃**预警 → 只累加 `fire_count`/`last_fired_at`，记 `fire` 事件（不新建、**不通知**）；
    - 静默期内 → 只累加，不通知；
    - 新建时才分配 `alert_no` 并写首条 `fire` 事件；
    - 新建后挂到批次（`batch_id`）：**窗口内只通知一次**；批次内首次出现 P1 → 额外再通知一次
      （`p1_notified_at`，不受窗口抑制）；`CHECK_FAILED` 不合并（`batch_id = NULL`，按独立预警通知）。
    """
    now = now_utc()
    dedup_key = compute_dedup_key(resource_id, hit.category, hit.sub_type, hit.window)
    existing = _find_active(db, dedup_key)
    resource = _resource_or_404(db, resource_id)
    name = resource_name or resource_display_name(resource) or f"资源#{resource_id}"

    if existing is not None:
        existing.fire_count = int(existing.fire_count or 0) + 1
        existing.last_fired_at = now
        existing.metric_json = dict(hit.metric or {})
        if hit.severity and hit.severity != existing.severity:
            existing.severity = hit.severity
        if existing.status == STATUS_SILENCED and existing.silenced_until and existing.silenced_until <= now:
            # 静默到期：恢复为 open 并重新通知
            existing.status = STATUS_OPEN
            existing.silenced_until = None
            add_event(db, existing.id, ACTION_REOPEN, operator_id=None, content="静默到期，自动恢复")
            existing.last_notified_at = None
        elif existing.status == STATUS_SILENCED:
            db.flush()
            return existing, False
        db.flush()
        add_event(db, existing.id, ACTION_FIRE, operator_id=None, content=f"再次触发（累计 {existing.fire_count} 次）")
        if notify:
            # 同一故障持续：批次由 §4.0 窗口控制（`notify_alert` 会在窗口内已通知时跳过）
            notify_alert(db, existing, spec)
        if existing.batch_id:
            from app.modules.alert import batch as batch_mod

            batch_mod.refresh_batch(db, existing.batch_id, now=now)
        return existing, False

    alert = Alert(
        alert_no=next_no(db, Alert, Alert.alert_no, "ALT"),
        resource_id=int(resource_id),
        plan_id=plan_id,
        rule_id=rule_id,
        category=hit.category,
        sub_type=hit.sub_type,
        severity=hit.severity or "P2",
        title=(hit.title or f"{name} 预警")[:255],
        message=hit.message or hit.title or "",
        metric_json=dict(hit.metric or {}),
        dedup_key=dedup_key,
        status=STATUS_OPEN,
        first_fired_at=now,
        last_fired_at=now,
        fire_count=1,
    )
    db.add(alert)
    try:
        db.flush()
    except Exception:  # noqa: BLE001 - 并发插入撞唯一键：回查并累加
        db.rollback()
        dup = _find_active(db, dedup_key)
        if dup is None:
            raise
        dup.fire_count = int(dup.fire_count or 0) + 1
        dup.last_fired_at = now
        db.flush()
        return dup, False
    add_event(db, alert.id, ACTION_FIRE, operator_id=None, content=(hit.message or hit.title)[:2000])

    from app.modules.alert import batch as batch_mod

    decision = batch_mod.attach_to_batch(db, alert, resource=resource, now=now)
    batch_row = decision.get("batch")
    if notify:
        if batch_row is not None:
            # 批次通知：窗口内只发一次；首次出现 P1 → 额外再通知一次（P1 不能被合并掩盖）
            notify_batch(db, batch_row, at=now)
            if decision.get("notify_p1"):
                notify_batch(db, batch_row, at=now, p1=True, title_prefix="[P1] ")
        else:
            notify_alert(db, alert, spec)
    _refresh_resource_state(db, resource_id, severity=alert.severity)
    return alert, True


def _refresh_resource_state(db: Session, resource_id: int, *, severity: str | None = None) -> None:
    """预警联动资源状态（`alert`/`warn`/`ok`）——只改 `state` 状态字段，且集中在此函数。"""
    try:
        active = list(
            db.execute(
                select(Alert.severity).where(Alert.resource_id == int(resource_id), Alert.status.in_(ACTIVE_STATUSES))
            ).scalars().all()
        )
    except Exception:  # noqa: BLE001
        return
    state = "ok" if not active else ("alert" if "P1" in active else "warn")
    try:
        from app.modules.inspect import service as inspect_service

        fn = getattr(inspect_service, "update_resource_state", None)
        if fn is not None:
            fn(db, int(resource_id), state=state)
            return
    except Exception:  # noqa: BLE001
        pass
    resource = _resource_or_404(db, resource_id)
    if resource is not None and hasattr(resource, "state") and resource.state != state:
        resource.state = state
        db.flush()


def resolve_expired_silence(db: Session) -> int:
    """静默到期的预警恢复为 open（由 evaluator 周期调用）。"""
    now = now_utc()
    rows = list(
        db.execute(
            select(Alert).where(Alert.status == STATUS_SILENCED, Alert.silenced_until.is_not(None), Alert.silenced_until <= now)
        ).scalars().all()
    )
    for alert in rows:
        alert.status = STATUS_OPEN
        alert.silenced_until = None
        alert.last_notified_at = None
        add_event(db, alert.id, ACTION_REOPEN, operator_id=None, content="静默到期，自动恢复")
    db.flush()
    return len(rows)


def recover_alert(db: Session, alert: Alert, *, reason: str, spec: dict[str, Any] | None = None) -> None:
    """自动恢复：关闭预警 + 推送恢复通知（docs/06 §4）。

    - **合并类预警**（`batch_id` 非空）：恢复通知按**批次汇总**推送，且只有"批次内全部子预警恢复"
      时才推一次（`notify_recovery_summary`），避免恢复时又刷屏；
    - 独立预警（如 `CHECK_FAILED`）按原逻辑逐条推恢复通知。
    """
    alert.status = STATUS_RESOLVED
    alert.resolved_at = now_utc()
    alert.resolution = reason[:255]
    alert.silenced_until = None
    db.flush()
    add_event(db, alert.id, ACTION_RESOLVE, operator_id=None, content=f"自动恢复：{reason}")
    ntf = (spec or {}).get("notify") or {}
    if ntf.get("notify_on_recover", True):
        try:
            if getattr(alert, "batch_id", None):
                _refresh_batch_of(db, alert)  # 批次内全部恢复 → 推一次汇总
            else:
                from app.modules.notify import service as notify_service

                resource = _resource_or_404(db, alert.resource_id)
                notify_service.send_alert_notify(
                    db,
                    alert,
                    channels=["inapp"],
                    recipient_ids=_notify_recipients(db, alert, spec),
                    resource_name=resource_display_name(resource),
                    link=_alert_link(alert),
                    title_prefix="[已恢复]",
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("恢复通知失败：%s", type(exc).__name__)
    if not getattr(alert, "batch_id", None):
        _refresh_resource_state(db, alert.resource_id)


def escalate(db: Session, user: CurrentUser | None = None) -> int:
    """P1 长时间未认领 → 升级给管理员（写事件 + 站内信）。"""
    spec_rows = db.execute(
        select(Alert).where(Alert.status == STATUS_OPEN, Alert.severity == "P1", Alert.escalated_at.is_(None))
    ).scalars().all()
    escalated = 0
    now = now_utc()
    for alert in spec_rows:
        minutes = (now - alert.first_fired_at).total_seconds() / 60.0
        if minutes < 60:
            continue
        alert.escalated_at = now
        add_event(db, alert.id, "escalate", operator_id=None, content=f"P1 未认领 {int(minutes)} 分钟，已升级")
        try:
            from app.modules.notify import service as notify_service

            notify_service.send_inapp(
                db,
                _admin_ids(db),
                title=f"[升级] {alert.title}",
                content=f"预警 {alert.alert_no} 已 {int(minutes)} 分钟未认领，请尽快处理。",
                link=_alert_link(alert),
                level="danger",
                biz_type="alert",
                biz_id=alert.id,
            )
        except Exception:  # noqa: BLE001
            pass
        escalated += 1
    db.flush()
    return escalated


# ====================================================================== 心跳
def beat(db: Session, name: str, *, status: str = "ok", detail: dict[str, Any] | None = None, error: str | None = None, instance: str | None = None) -> None:
    """写/更新组件心跳（`sys_heartbeat`）；失败不影响主流程。"""
    try:
        row = db.execute(select(SysHeartbeat).where(SysHeartbeat.name == name)).scalars().first()
        now = now_utc()
        if row is None:
            row = SysHeartbeat(name=name, instance=instance, beat_at=now, last_success_at=now, detail_json=detail, status=status, error=error)
            db.add(row)
        else:
            row.beat_at = now
            row.instance = instance or row.instance
            row.status = status
            row.detail_json = detail
            row.error = (error or "")[:1000] or None
            if status == "ok":
                row.last_success_at = now
        db.flush()
    except Exception as exc:  # noqa: BLE001
        logger.debug("心跳写入失败：%s", type(exc).__name__)


def heartbeat_health(db: Session, stale_minutes: int = 10) -> dict[str, Any]:
    """心跳健康检查（docs/06 §3.1）：调度/评估超过 N 分钟无心跳 → 返回 degraded。"""
    now = now_utc()
    out: dict[str, Any] = {"components": [], "healthy": True, "stale": []}
    try:
        rows = list(db.execute(select(SysHeartbeat)).scalars().all())
    except Exception:  # noqa: BLE001
        return out
    for row in rows:
        gap = (now - row.beat_at).total_seconds() / 60.0 if row.beat_at else None
        item = {
            "name": row.name,
            "status": row.status,
            "beat_at": as_iso(row.beat_at),
            "last_success_at": as_iso(row.last_success_at),
            "gap_minutes": round(gap, 1) if gap is not None else None,
            "detail": row.detail_json,
            "error": row.error,
        }
        out["components"].append(item)
        if gap is not None and gap > stale_minutes:
            out["healthy"] = False
            out["stale"].append(row.name)
    return out
