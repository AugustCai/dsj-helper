"""本地用户 ↔ TMS 显示名映射（docs/34 §6）。

TMS 用「显示名」区分责任人 / 实施人 / 提出人；本地用 user_id。
解析顺序：显式映射（task_tms_user_map）优先 → 本地 display_name 唯一命中兜底。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.timeutil import now_utc
from app.modules.task.tms_models import TaskTmsUserMap
from app.modules.user.models import SysUser


def _enabled_user(db: Session, user_id: int | None) -> SysUser | None:
    if not user_id:
        return None
    u = db.get(SysUser, int(user_id))
    if u is None or int(getattr(u, "status", 1) or 0) != 1:
        return None
    return u


def explicit_map(db: Session, user_id: int) -> TaskTmsUserMap | None:
    return db.execute(select(TaskTmsUserMap).where(TaskTmsUserMap.user_id == user_id)).scalar_one_or_none()


def resolve_tms_name(db: Session, user_id: int | None, *, display_name: str | None = None) -> str | None:
    """本地 user_id → TMS 显示名（映射优先，其次本地 display_name）。"""
    if not user_id:
        return (display_name or "").strip() or None
    row = explicit_map(db, int(user_id))
    if row is not None and (row.tms_name or "").strip():
        return row.tms_name.strip()
    if display_name:
        return display_name.strip() or None
    u = _enabled_user(db, int(user_id))
    if u is None:
        return None
    return (u.display_name or "").strip() or None


def resolve_local_user(db: Session, tms_name: str | None) -> int | None:
    """TMS 显示名 → 本地 user_id：显式映射精确命中 → 否则 display_name 唯一命中。"""
    name = (tms_name or "").strip()
    if not name:
        return None
    row = db.execute(select(TaskTmsUserMap).where(TaskTmsUserMap.tms_name == name)).scalar_one_or_none()
    if row is not None:
        return int(row.user_id) if _enabled_user(db, int(row.user_id)) is not None else None
    # 兜底：本地显示名唯一命中
    users = db.execute(select(SysUser).where(SysUser.display_name == name, SysUser.status == 1)).scalars().all()
    if len(users) == 1:
        return int(users[0].id)
    return None


def list_user_maps(db: Session, *, keyword: str | None = None) -> list[dict[str, Any]]:
    """本地全部用户 + 现有映射（分页交给调用方；这里一次性返回启用用户）。"""
    users = db.execute(select(SysUser).order_by(SysUser.id.asc())).scalars().all()
    maps = {m.user_id: m for m in db.execute(select(TaskTmsUserMap)).scalars().all()}
    kw = (keyword or "").strip().lower()
    out: list[dict[str, Any]] = []
    for u in users:
        if kw and kw not in (u.display_name or "").lower() and kw not in (u.username or "").lower():
            continue
        m = maps.get(u.id)
        out.append(
            {
                "user_id": u.id,
                "username": u.username,
                "display_name": u.display_name,
                "user_status": int(u.status or 0),
                "tms_name": m.tms_name if m is not None else (u.display_name or ""),
                "mapped": m is not None,
                "verified": bool(m.verified) if m is not None else False,
                "verified_at": m.verified_at.isoformat() if (m is not None and m.verified_at) else None,
            }
        )
    return out


def save_user_maps(db: Session, items: list[dict[str, Any]], *, operator_id: int | None = None) -> dict[str, Any]:
    """批量保存映射（upsert）；tms_name 全表唯一、user_id 必须存在。"""
    existing = {m.user_id: m for m in db.execute(select(TaskTmsUserMap)).scalars().all()}
    seen_names: dict[str, int] = {}
    # 先做全量校验（避免半保存）
    for item in items:
        uid = item.get("user_id")
        name = str(item.get("tms_name") or "").strip()
        if uid in (None, "") or not name:
            raise validation_error("每条映射需同时填 user_id 与 tms_name")
        uid = int(uid)
        if db.get(SysUser, uid) is None:
            raise validation_error(f"用户不存在：{uid}")
        if len(name) > 64:
            raise validation_error("三方显示名不能超过 64 个字符")
        if name in seen_names and seen_names[name] != uid:
            raise validation_error(f"同一三方显示名只能映射一个本地用户：{name}")
        seen_names[name] = uid
    # 与库中其它用户的映射比唯一性
    other_names = {m.tms_name: m.user_id for m in existing.values() if m.user_id not in {int(i["user_id"]) for i in items}}
    for name, uid in seen_names.items():
        if name in other_names and other_names[name] != uid:
            raise validation_error(f"同一三方显示名只能映射一个本地用户：{name}")

    now = now_utc()
    changed = 0
    for item in items:
        uid = int(item["user_id"])
        name = str(item["tms_name"]).strip()
        row = existing.get(uid)
        if row is None:
            db.add(TaskTmsUserMap(user_id=uid, tms_name=name, verified=False, updated_by=operator_id, updated_at=now))
            changed += 1
        elif row.tms_name != name:
            row.tms_name = name
            row.verified = False
            row.verified_at = None
            row.updated_by = operator_id
            row.updated_at = now
            changed += 1
    db.flush()
    return {"ok": True, "saved": len(items), "changed": changed}


def verify_user_maps(db: Session) -> dict[str, Any]:
    """用运行态缓存的 TMS 已知用户名单批量刷新 verified 状态。"""
    from app.modules.task import tms_config

    state = tms_config.get_state(db)
    known = {str(x).strip() for x in (state.get("known_users") or []) if str(x).strip()}
    rows = db.execute(select(TaskTmsUserMap)).scalars().all()
    now = now_utc()
    matched = 0
    unmatched: list[dict[str, Any]] = []
    for row in rows:
        hit = row.tms_name in known
        row.verified = hit
        row.verified_at = now
        if hit:
            matched += 1
        else:
            unmatched.append({"user_id": row.user_id, "tms_name": row.tms_name})
    db.flush()
    return {
        "ok": True,
        "known_count": len(known),
        "total": len(rows),
        "matched": matched,
        "unmatched": unmatched,
        "hint": "" if known else "尚未获取到三方用户名单，请先到设置页点「测试连接」或执行一次同步",
    }


def known_user_exists(db: Session, tms_name: str | None) -> bool:
    from app.modules.task import tms_config

    name = (tms_name or "").strip()
    if not name:
        return False
    state = tms_config.get_state(db)
    known = {str(x).strip() for x in (state.get("known_users") or []) if str(x).strip()}
    if not known:
        return True  # 名单为空（尚未采样）时不做硬拦截，交 TMS 判定
    return name in known


def update_known_users(db: Session, names: set[str] | list[str]) -> list[str]:
    """把新看到的人名并入运行态 known_users（并集，最多保留 2000 个）。"""
    from app.modules.task import tms_config

    state = tms_config.get_state(db)
    cur = [str(x) for x in (state.get("known_users") or []) if str(x).strip()]
    seen = set(cur)
    for n in names or []:
        s = str(n or "").strip()
        if s and s not in seen:
            cur.append(s)
            seen.add(s)
    cur = cur[-2000:]
    state["known_users"] = cur
    tms_config.set_state(db, state)
    return cur


def count_unmapped_users(db: Session) -> int:  # pragma: no cover - 诊断用
    total = db.execute(select(func.count()).select_from(SysUser).where(SysUser.status == 1)).scalar() or 0
    mapped = db.execute(select(func.count()).select_from(TaskTmsUserMap)).scalar() or 0
    return max(0, int(total) - int(mapped))
