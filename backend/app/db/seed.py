"""初始化种子数据（幂等，可重复执行）。

> owner: backend-1（管理员指定范围：**3 角色 + 权限点 + 管理员账号**）。任务模板/规则模板/看板模板由
> backend-3 提供，root 合并时在 `seed_all()` 之后追加自己的 seed 函数。

用法：
    from app.db.session import session_scope
    from app.db.seed import seed_all
    with session_scope() as db:
        result = seed_all(db)

返回结构（便于 CLI / 测试断言）：
    {
      "permissions": {"created": n, "updated": n, "total": n},
      "roles":       {"created": n, "updated": n},
      "admin":       {"created": bool, "username": "admin", "initial_password": "..." | None},
    }

幂等策略：
- 权限点按 `code` upsert（名称/模块/说明随代码更新）；
- 内置角色按 `code` upsert（不覆盖管理员手工调整过的 `data_scope`？—— 内置角色的 data_scope 以代码为准，
  `is_builtin` 角色的 data_scope 固定；权限点集合**首次创建时**按矩阵写入，之后不覆盖，避免冲掉管理员在页面上的调整；
  传 `reset_role_perms=True` 可强制重置为矩阵默认值）。
- 管理员账号不存在才创建（密码来自 `INIT_ADMIN_PASSWORD`，为空则随机生成并**只在返回值/日志中出现一次**）。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import gen_random_password, hash_password
from app.core.timeutil import now_utc
from app.db.session import session_scope

logger = get_logger(__name__)


def seed_permissions(db: Session) -> dict[str, int]:
    """权限点落库（upsert by code）。"""
    from app.modules.user.models import SysPermission
    from app.modules.user.permissions_def import PERMISSIONS

    existing = {p.code: p for p in db.execute(select(SysPermission)).scalars().all()}
    created = updated = 0
    for item in PERMISSIONS:
        row = existing.get(item.code)
        if row is None:
            db.add(
                SysPermission(code=item.code, name=item.name, module=item.module, description=item.description or None)
            )
            created += 1
        else:
            changed = False
            if row.name != item.name:
                row.name = item.name
                changed = True
            if row.module != item.module:
                row.module = item.module
                changed = True
            desc = item.description or None
            if row.description != desc:
                row.description = desc
                changed = True
            if changed:
                updated += 1
    db.flush()
    return {"created": created, "updated": updated, "total": len(PERMISSIONS)}


def seed_roles(db: Session, *, reset_role_perms: bool = False) -> dict[str, int]:
    """内置角色 + 角色权限矩阵。"""
    from app.modules.user.models import SysPermission, SysRole, SysRolePermission
    from app.modules.user.permissions_def import BUILTIN_ROLES, ROLE_MATRIX

    perm_id_by_code = {
        code: pid for pid, code in db.execute(select(SysPermission.id, SysPermission.code)).all()
    }
    existing = {r.code: r for r in db.execute(select(SysRole)).scalars().all()}
    created = updated = 0
    for item in BUILTIN_ROLES:
        row = existing.get(item["code"])
        if row is None:
            row = SysRole(
                code=item["code"],
                name=item["name"],
                data_scope=item["data_scope"],
                is_builtin=True,
                description=item["description"],
                sort=item["sort"],
            )
            db.add(row)
            existing[item["code"]] = row
            created += 1
        else:
            changed = False
            if row.data_scope != item["data_scope"]:
                row.data_scope = item["data_scope"]
                changed = True
            if not row.is_builtin:
                row.is_builtin = True
                changed = True
            # 内置角色的文案以代码常量为准（避免历史数据里旧的名称/描述残留）
            for field in ("name", "description", "sort"):
                if getattr(row, field) != item.get(field):
                    setattr(row, field, item.get(field))
                    changed = True
            if changed:
                updated += 1
    db.flush()

    granted = 0
    for code, perm_codes in ROLE_MATRIX.items():
        role = existing.get(code)
        if role is None:  # pragma: no cover - 上面的循环已建
            continue
        current = set(
            db.execute(select(SysRolePermission.permission_id).where(SysRolePermission.role_id == role.id)).scalars().all()
        )
        want = {perm_id_by_code[c] for c in perm_codes if c in perm_id_by_code}
        if reset_role_perms:
            # 显式重置：以 ROLE_MATRIX 为准，多退少补
            drop = current - want
            if drop:
                db.execute(
                    delete(SysRolePermission).where(
                        SysRolePermission.role_id == role.id, SysRolePermission.permission_id.in_(list(drop))
                    )
                )
        # 增量补齐（含 reset 场景）：新增权限点必须能自动下发，否则「新增页面/权限」后
        # 非管理员角色永远拿不到，管理员要到权限矩阵里逐个手勾（AGENTS.md §4.0 F3）。
        # 注意：默认模式**只增不删**，保留管理员在页面上的调整。
        add = want - current
        for pid in add:
            db.add(SysRolePermission(role_id=role.id, permission_id=pid))
        granted += len(add)
    db.flush()
    return {"created": created, "updated": updated, "granted": granted}


def seed_admin(db: Session) -> dict[str, Any]:
    """确保至少存在一个可用管理员（默认 `settings.INIT_ADMIN_USERNAME`）。"""
    from app.modules.user.models import SysUser

    username = (settings.INIT_ADMIN_USERNAME or "admin").strip() or "admin"
    # 已存在任意管理员（is_admin=1）则不重复创建
    existing_admin = db.execute(select(SysUser).where(SysUser.is_admin.is_(True)).limit(1)).scalars().first()
    if existing_admin is not None:
        # 但仍要保证 admin 账号关联管理员角色
        _ensure_admin_role(db, existing_admin)
        return {"created": False, "username": existing_admin.username, "initial_password": None}

    user = db.execute(select(SysUser).where(SysUser.username == username)).scalars().first()
    initial_password: str | None = None
    if user is None:
        initial_password = settings.INIT_ADMIN_PASSWORD or gen_random_password()
        user = SysUser(
            username=username,
            display_name="系统管理员",
            password_hash=hash_password(initial_password),
            is_admin=True,
            status=1,
            must_change_password=True,
            password_changed_at=now_utc(),
        )
        db.add(user)
        db.flush()
        logger.warning(
            "已创建初始管理员账号 %s，初始密码：%s （首次登录必须修改密码）", username, initial_password
        )
    else:
        user.is_admin = True
        user.status = 1
        if not user.password_hash:
            initial_password = settings.INIT_ADMIN_PASSWORD or gen_random_password()
            user.password_hash = hash_password(initial_password)
    _ensure_admin_role(db, user)
    db.flush()
    return {"created": True, "username": user.username, "initial_password": initial_password}


def _ensure_admin_role(db: Session, user) -> None:
    from app.modules.user.models import SysRole, SysUserRole

    role = db.execute(select(SysRole).where(SysRole.code == "admin")).scalars().first()
    if role is None:
        return
    exists = db.execute(
        select(SysUserRole.user_id).where(SysUserRole.user_id == user.id, SysUserRole.role_id == role.id)
    ).scalars().first()
    if exists is None:
        db.add(SysUserRole(user_id=user.id, role_id=role.id))


def seed_templates_bridge(db: Session) -> None:
    """调用任务/规则/看板模板种子（由 backend-3 提供的 seed_templates 模块）。"""
    try:
        from app.db import seed_templates
    except ImportError:  # pragma: no cover
        return
    fn = getattr(seed_templates, "seed_all_templates", None)
    if fn is None:
        return
    try:
        fn(db)
        db.flush()
    except Exception:  # pragma: no cover - 模板种子失败不影响主流程
        get_logger(__name__).exception("模板种子失败")


def seed_calendar_bridge(db: Session) -> None:
    """调用运维日历种子（docs/17 §3.4：预置 2026–2027 法定节假日与调休，来源=国务院通知）。

    幂等且**不覆盖**管理员手工改过的条目；模块未就绪时静默跳过。
    """
    try:
        from app.modules.ops.seed_holidays import seed_calendar
    except ImportError:  # pragma: no cover - 模块未就绪
        return
    try:
        seed_calendar(db)
        db.flush()
    except Exception:  # pragma: no cover - 日历种子失败不影响主流程
        get_logger(__name__).exception("运维日历种子失败")


def seed_all(db: Session, *, reset_role_perms: bool = False, with_admin: bool = True) -> dict[str, Any]:
    """执行全部内置种子（幂等）。root 可在此基础上追加任务/规则/看板模板。"""
    result: dict[str, Any] = {}
    result["permissions"] = seed_permissions(db)
    result["roles"] = seed_roles(db, reset_role_perms=reset_role_perms)
    if with_admin:
        result["admin"] = seed_admin(db)
    db.flush()
    seed_templates_bridge(db)
    seed_calendar_bridge(db)
    db.commit()
    return result


def run_seed(db: Session) -> dict[str, Any]:
    """CLI 入口：执行全部种子（含模板）。"""
    return seed_all(db, with_admin=True)


def create_admin(db: Session, username: str, password: str) -> bool:
    """创建管理员账号；已存在返回 False。"""
    from app.modules.user.models import SysRole, SysUser, SysUserRole

    exists = db.execute(select(SysUser.id).where(SysUser.username == username)).scalars().first()
    if exists:
        return False
    role_id = db.execute(select(SysRole.id).where(SysRole.code == "admin")).scalars().first()
    user = SysUser(
        username=username,
        display_name=username,
        password_hash=hash_password(password),
        is_admin=True,
        status=1,
    )
    db.add(user)
    db.flush()
    if role_id:
        db.add(SysUserRole(user_id=user.id, role_id=role_id))
    db.commit()
    return True


def seed_all_standalone(**kwargs: Any) -> dict[str, Any]:
    """独立进程入口（`python -m app.db.seed` 或 CLI）。"""
    with session_scope() as db:
        return seed_all(db, **kwargs)


if __name__ == "__main__":  # pragma: no cover
    import json

    print(json.dumps(seed_all_standalone(), ensure_ascii=False, indent=2))
