"""用户 / 角色 / 组织 / 认证 业务层。

约定：
- router 只做参数校验与鉴权；
- 跨模块（任务交接、资源归属）通过**可选导入**调用对方 service，对方未就绪时跳过并记录到返回值。
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Iterable

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.core.cache import delete as cache_delete
from app.core.cache import incr_window
from app.core.config import settings
from app.core.errors import AppError, conflict, forbidden, not_found, unauthorized, validation_error
from app.core.logging import get_logger
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    gen_random_password,
    hash_password,
    verify_password,
)
from app.core.timeutil import as_iso, now_utc
from app.modules.user.models import (
    SysOrganization,
    SysPermission,
    SysRefreshToken,
    SysRole,
    SysRolePermission,
    SysUser,
    SysUserRole,
)
from app.modules.user.schemas import (
    UserCreateIn,
    UserUpdateIn,
    validate_password_strength,
)

logger = get_logger(__name__)

LOGIN_FAIL_KEY = "login:fail:{username}"
# 失败计数（int，用于 incr_window 滑窗）；与 LOGIN_FAIL_KEY 分开存，避免 int/JSON 两种格式混用
LOGIN_FAIL_CNT_KEY = "login:cnt:{username}"
LOGIN_LOCK_KEY = "login:lock:{username}"
# 验证码门禁：记录"最近一次失败时间"，用短窗口（CAPTCHA_WINDOW_SECONDS）判定是否要验证码，
# 与 15 分钟锁定窗口解耦——否则输错几次后会被要求验证码长达 15 分钟。
LOGIN_CAPTCHA_GATE_KEY = "login:gate:{username}"

ERR_BAD_CREDENTIAL = "USERNAME_OR_PASSWORD_INCORRECT"
ERR_LOCKED = "ACCOUNT_LOCKED"


# ====================================================================== 认证
def _fail_ttl() -> int:
    return max(int(settings.LOGIN_LOCK_MINUTES), 1) * 60


def _check_locked(username: str) -> None:
    from app.core.cache import get_json

    lock = get_json(LOGIN_LOCK_KEY.format(username=username))
    if lock:
        remain = int(lock.get("remain_sec") or 0) or settings.LOGIN_LOCK_MINUTES * 60
        raise AppError(
            ERR_LOCKED,
            f"登录失败次数过多，账号已锁定，请 {max(remain // 60, 1)} 分钟后再试或联系管理员",
            423,
            {"locked_minutes": settings.LOGIN_LOCK_MINUTES},
        )


def _record_login_fail(username: str) -> int:
    from app.core.cache import set_json

    count = incr_window(LOGIN_FAIL_KEY.format(username=username), _fail_ttl())
    if count >= settings.LOGIN_MAX_FAIL:
        set_json(
            LOGIN_LOCK_KEY.format(username=username),
            {"remain_sec": settings.LOGIN_LOCK_MINUTES * 60, "locked_at": as_iso(now_utc())},
            settings.LOGIN_LOCK_MINUTES * 60,
        )
    # 另存计数：incr_window 只返回本次结果，读侧需要能拿到"当前失败次数"判断是否要验证码
    set_json(LOGIN_FAIL_CNT_KEY.format(username=username), {"count": count}, _fail_ttl())
    # 门禁用短窗口：每次失败刷新"最近失败时间"与累计次数，窗口内累计够才要验证码
    set_json(
        LOGIN_CAPTCHA_GATE_KEY.format(username=username),
        {"count": count, "at": as_iso(now_utc())},
        settings.CAPTCHA_WINDOW_SECONDS,
    )
    return count


def _clear_login_fail(username: str) -> None:
    cache_delete(LOGIN_FAIL_KEY.format(username=username))
    cache_delete(LOGIN_FAIL_CNT_KEY.format(username=username))
    cache_delete(LOGIN_LOCK_KEY.format(username=username))
    cache_delete(LOGIN_CAPTCHA_GATE_KEY.format(username=username))


def _load_roles(db: Session, user_id: int) -> list[SysRole]:
    rows = db.execute(select(SysRole).join(SysUserRole, SysUserRole.role_id == SysRole.id).where(SysUserRole.user_id == user_id)).scalars().all()
    return list(rows)


def _load_permission_codes(db: Session, user: SysUser, roles: list[SysRole]) -> list[str]:
    from app.modules.user.permissions_def import PERMISSION_CODES

    if user.is_admin:
        return sorted(PERMISSION_CODES)
    role_ids = [r.id for r in roles]
    if not role_ids:
        return []
    codes = db.execute(
        select(SysPermission.code)
        .join(SysRolePermission, SysRolePermission.permission_id == SysPermission.id)
        .where(SysRolePermission.role_id.in_(role_ids))
        .distinct()
    ).scalars().all()
    return sorted(set(codes))


def _data_scope(user: SysUser, roles: list[SysRole]) -> str:
    from app.core.permissions import SCOPE_ALL, SCOPE_TEAM

    if user.is_admin:
        return SCOPE_ALL
    scopes = {r.data_scope for r in roles}
    if SCOPE_TEAM in scopes:
        return SCOPE_TEAM
    return "SELF"


def org_name_map(db: Session) -> dict[int, str]:
    return dict(db.execute(select(SysOrganization.id, SysOrganization.name)).all())


def build_me(db: Session, user: SysUser) -> dict[str, Any]:
    roles = _load_roles(db, user.id)
    org_names = org_name_map(db)
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "email": user.email,
        "phone": user.phone,
        "org_id": user.org_id,
        "org_name": org_names.get(user.org_id) if user.org_id else None,
        "is_admin": bool(user.is_admin),
        "roles": [r.code for r in roles],
        "role_names": [r.name for r in roles],
        "permissions": _load_permission_codes(db, user, roles),
        "data_scope": _data_scope(user, roles),
        "must_change_password": bool(user.must_change_password),
        "last_login_at": as_iso(user.last_login_at),
        # 专项成员身份（供前端路由守卫放行 /project/:id）。查不到一律 False，不影响登录。
        "is_project_member": _is_project_member(db, user),
    }


def _is_project_member(db: Session, user: SysUser) -> bool:
    """该用户是否是任意专项的 active 成员或负责人（与 `project/access.py` 同口径，失败返回 False）。"""
    if bool(user.is_admin):
        return True
    try:
        from app.modules.project.access import _is_project_member as _chk
        from app.core.permissions import _load_user

        return bool(_chk(db, _load_user(db, user.id)))
    except Exception:  # noqa: BLE001 - 专项模块未就绪/未迁移时不影响登录
        return False


def _issue_tokens(
    db: Session,
    user: SysUser,
    *,
    user_agent: str | None = None,
    ip: str | None = None,
) -> tuple[str, str]:
    tv = int(user.token_version or 0)
    access = create_access_token(user.id, token_version=tv, username=user.username)
    token, jti = create_refresh_token(user.id, token_version=tv)
    now = now_utc()
    db.add(
        SysRefreshToken(
            user_id=user.id,
            jti=jti,
            issued_at=now,
            expire_at=now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
            user_agent=(user_agent or "")[:255] or None,
            ip=(ip or "")[:64] or None,
        )
    )
    db.flush()
    return access, token


def _login_fail_count(username: str) -> int:
    """当前用户名在**验证码门禁窗口**内的失败次数（只读，不累加）。

    窗口由 CAPTCHA_WINDOW_SECONDS 控制：距上次失败超过该时长即视为窗口过期，
    重新给满尝试次数，避免"一次输错就一直要验证码"。
    """
    from app.core.cache import get_json

    gate = get_json(LOGIN_CAPTCHA_GATE_KEY.format(username=username))
    if isinstance(gate, dict):
        return int(gate.get("count") or 0)
    return 0


def _captcha_error(reason: str) -> tuple[str, str, int, dict[str, Any]]:
    """验证码失败原因 → (code, message, status, detail)。

    口径：**过期**（缓存里没有记录）与**填错**必须分开提示，否则用户填错时会误以为图片过期，
    反复刷新图片却永远过不去；`MISSING`（请求没带 captcha_id）也归到过期一侧，提示重新获取。
    详见 `app/core/captcha.py:consume_reason()`。
    """
    detail = {"need_captcha": True, "captcha_reason": reason}
    if reason == "MISMATCH":
        return ("CAPTCHA_MISMATCH", f"验证码填写错误，请按图中字符重新输入（{settings.CAPTCHA_TTL_SECONDS // 60} 分钟内有效）", 400, detail)
    return ("CAPTCHA_EXPIRED", "验证码已过期或已使用，已为您更换新图，请重新输入", 400, detail)


def login(
    db: Session,
    username: str,
    password: str,
    *,
    user_agent: str | None = None,
    ip: str | None = None,
    captcha_id: str | None = None,
    captcha: str | None = None,
) -> dict[str, Any]:
    """用户名密码登录。失败计数 + 锁定（LOGIN_MAX_FAIL / LOGIN_LOCK_MINUTES）。

    同一用户名失败累计 >= CAPTCHA_TRIGGER_FAILS 次后，必须携带有效图形验证码。
    """
    from app.core import captcha as captcha_core

    username = (username or "").strip()
    _check_locked(username)
    if _login_fail_count(username) >= settings.CAPTCHA_TRIGGER_FAILS:
        # 需要验证码：先消费（无论成败都失效，防止同一张图重复试错）
        reason = captcha_core.consume_reason(captcha_id, captcha)
        if reason is not None:
            raise AppError(*_captcha_error(reason))
    user = db.execute(select(SysUser).where(SysUser.username == username)).scalars().first()
    if user is None or not verify_password(password, user.password_hash):
        count = _record_login_fail(username)
        remain = max(settings.LOGIN_MAX_FAIL - count, 0)
        need_captcha = count >= settings.CAPTCHA_TRIGGER_FAILS
        detail = {"remain_attempts": remain, "need_captcha": need_captcha}
        if count >= settings.LOGIN_MAX_FAIL:
            raise AppError(
                ERR_LOCKED,
                f"登录失败次数过多，账号已锁定 {settings.LOGIN_LOCK_MINUTES} 分钟",
                423,
                detail,
            )
        raise AppError(ERR_BAD_CREDENTIAL, "用户名或密码错误", 401, detail)
    if user.status != 1:
        raise AppError("ACCOUNT_DISABLED", "账号已被禁用，请联系管理员", 403)
    _clear_login_fail(username)
    user.last_login_at = now_utc()
    access, refresh = _issue_tokens(db, user, user_agent=user_agent, ip=ip)
    db.commit()
    db.refresh(user)
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        "must_change_password": bool(user.must_change_password),
        "user": build_me(db, user),
    }


def refresh(db: Session, refresh_token: str) -> dict[str, Any]:
    """刷新令牌（旋转）：旧 jti 立即吊销，返回新的一对令牌。"""
    payload = decode_token(refresh_token, expected_type="refresh")
    if str(payload.get("ver") or "") != settings.APP_VERSION:
        raise unauthorized("系统已更新，请重新登录")
    jti = payload.get("jti")
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise unauthorized("无效的刷新令牌") from exc
    row = db.execute(select(SysRefreshToken).where(SysRefreshToken.jti == jti)).scalars().first()
    if row is None or row.revoked_at is not None:
        raise unauthorized("刷新令牌已失效，请重新登录")
    if row.expire_at <= now_utc():
        raise unauthorized("刷新令牌已过期，请重新登录")
    user = db.get(SysUser, user_id)
    if user is None or user.status != 1:
        raise unauthorized("用户不存在或已禁用")
    if int(payload.get("tv") or 0) != int(user.token_version or 0):
        raise unauthorized("您已被强制下线，请重新登录")

    access, new_refresh = _issue_tokens(db, user)
    new_jti = decode_token(new_refresh, expected_type="refresh").get("jti")
    row.revoked_at = now_utc()
    row.replaced_by = new_jti
    db.commit()
    return {
        "access_token": access,
        "refresh_token": new_refresh,
        "token_type": "bearer",
        "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        "must_change_password": bool(user.must_change_password),
        "user": build_me(db, user),
    }


def revoke_refresh_token(db: Session, refresh_token: str | None) -> int:
    """吊销 refresh jti。返回吊销条数；令牌无效时静默忽略（登出幂等）。"""
    if not refresh_token:
        return 0
    try:
        payload = decode_token(refresh_token, expected_type="refresh")
    except AppError:
        return 0
    jti = payload.get("jti")
    row = db.execute(select(SysRefreshToken).where(SysRefreshToken.jti == jti)).scalars().first()
    if row is None or row.revoked_at is not None:
        return 0
    row.revoked_at = now_utc()
    db.commit()
    return 1


def revoke_all_for_user(db: Session, user_id: int) -> int:
    rows = db.execute(
        select(SysRefreshToken).where(SysRefreshToken.user_id == user_id, SysRefreshToken.revoked_at.is_(None))
    ).scalars().all()
    ts = now_utc()
    for r in rows:
        r.revoked_at = ts
    db.flush()
    return len(rows)


def bump_token_version(user: SysUser) -> int:
    """令牌版本 +1：使该用户已签发的 access/refresh 令牌全部失效。"""
    user.token_version = int(user.token_version or 0) + 1
    return user.token_version


def force_logout(db: Session, user_id: int) -> SysUser:
    """强制用户下线：令牌版本 +1 并吊销全部刷新令牌。"""
    user = get_user_or_404(db, user_id)
    bump_token_version(user)
    revoke_all_for_user(db, user.id)
    db.flush()
    return user


def change_password(db: Session, user: SysUser, old_password: str, new_password: str) -> None:
    if not verify_password(old_password, user.password_hash):
        raise AppError("OLD_PASSWORD_INCORRECT", "原密码不正确", 400)
    validate_password_strength(new_password)
    if old_password == new_password:
        raise validation_error("新密码不能与原密码相同")
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    user.password_changed_at = now_utc()
    revoke_all_for_user(db, user.id)
    _clear_login_fail(user.username)
    db.commit()


def get_user_or_404(db: Session, user_id: int) -> SysUser:
    user = db.get(SysUser, user_id)
    if user is None:
        raise not_found("用户")
    return user


# ====================================================================== 用户
def serialize_user(db: Session, user: SysUser, org_names: dict[int, str] | None = None) -> dict[str, Any]:
    roles = _load_roles(db, user.id)
    org_names = org_names if org_names is not None else org_name_map(db)
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "email": user.email,
        "phone": user.phone,
        "org_id": user.org_id,
        "org_name": org_names.get(user.org_id) if user.org_id else None,
        "is_admin": bool(user.is_admin),
        "status": user.status,
        "roles": [{"id": r.id, "code": r.code, "name": r.name} for r in roles],
        "last_login_at": as_iso(user.last_login_at),
        "must_change_password": bool(user.must_change_password),
        "remark": user.remark,
        "created_at": as_iso(user.created_at),
        "updated_at": as_iso(user.updated_at),
    }


def list_users(
    db: Session,
    *,
    keyword: str | None = None,
    org_id: int | None = None,
    role_code: str | None = None,
    status: int | None = None,
    include_descendants: bool = False,
    page: int = 1,
    page_size: int = 20,
    sort: str = "id",
) -> tuple[list[dict[str, Any]], int]:
    from app.core.pagination import apply_sort

    stmt = select(SysUser)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(SysUser.username.like(like), SysUser.display_name.like(like), SysUser.email.like(like)))
    if org_id is not None:
        if include_descendants:
            stmt = stmt.where(SysUser.org_id.in_(descendant_org_ids(db, org_id)))
        else:
            stmt = stmt.where(SysUser.org_id == org_id)
    if status is not None:
        stmt = stmt.where(SysUser.status == status)
    if role_code:
        stmt = stmt.where(
            SysUser.id.in_(
                select(SysUserRole.user_id)
                .join(SysRole, SysRole.id == SysUserRole.role_id)
                .where(SysRole.code == role_code)
            )
        )
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
    stmt = apply_sort(stmt, SysUser, sort, allowed={"id", "username", "display_name", "created_at", "last_login_at", "status", "org_id"})
    if not stmt._order_by_clauses:  # type: ignore[attr-defined]
        stmt = stmt.order_by(SysUser.id.asc())
    rows = db.execute(stmt.offset((max(page, 1) - 1) * page_size).limit(page_size)).scalars().all()
    names = org_name_map(db)
    return [serialize_user(db, u, names) for u in rows], total


def list_user_options(db: Session, *, keyword: str | None = None, org_id: int | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """下拉选项（无需 user:manage 权限，登录即可，便于负责人/成员选择）。"""
    stmt = select(SysUser.id, SysUser.display_name, SysUser.username, SysUser.org_id).where(SysUser.status == 1)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(SysUser.display_name.like(like), SysUser.username.like(like)))
    if org_id is not None:
        stmt = stmt.where(SysUser.org_id == org_id)
    rows = db.execute(stmt.order_by(SysUser.display_name.asc()).limit(min(max(limit, 1), 1000))).all()
    return [{"id": r[0], "display_name": r[1], "username": r[2], "org_id": r[3]} for r in rows]


def _resolve_role_ids(db: Session, codes: Iterable[str]) -> list[SysRole]:
    codes = [c for c in codes if c]
    if not codes:
        return []
    rows = db.execute(select(SysRole).where(SysRole.code.in_(codes))).scalars().all()
    found = {r.code for r in rows}
    missing = [c for c in codes if c not in found]
    if missing:
        raise validation_error(f"角色不存在：{', '.join(missing)}")
    return list(rows)


def _assert_admin_remains(db: Session, exclude_user_id: int | None = None) -> None:
    stmt = select(func.count()).select_from(SysUser).where(SysUser.is_admin.is_(True), SysUser.status == 1)
    if exclude_user_id is not None:
        stmt = stmt.where(SysUser.id != exclude_user_id)
    remaining = db.execute(stmt).scalar() or 0
    if remaining == 0:
        raise conflict("LAST_ADMIN", "系统至少需保留一个启用状态的管理员")


def create_user(db: Session, payload: UserCreateIn) -> tuple[SysUser, str | None]:
    exists = db.execute(select(SysUser.id).where(SysUser.username == payload.username)).scalars().first()
    if exists:
        raise conflict("USERNAME_TAKEN", f"用户名 {payload.username} 已存在")
    if payload.org_id is not None:
        _assert_org_exists(db, payload.org_id)
    roles = _resolve_role_ids(db, payload.role_codes)
    is_admin = bool(payload.is_admin) or any(r.code == "admin" for r in roles)
    initial_password: str | None = None
    if payload.password:
        raw = payload.password
    else:
        raw = gen_random_password()
        initial_password = raw
    user = SysUser(
        username=payload.username,
        display_name=payload.display_name,
        email=payload.email,
        phone=payload.phone,
        org_id=payload.org_id,
        is_admin=is_admin,
        status=payload.status,
        remark=payload.remark,
        password_hash=hash_password(raw),
        must_change_password=payload.must_change_password,
        password_changed_at=now_utc(),
    )
    db.add(user)
    db.flush()
    for r in roles:
        db.add(SysUserRole(user_id=user.id, role_id=r.id))
    db.flush()
    return user, initial_password


def _resolve_role_ids_by_id(db: Session, role_ids: list[int]) -> list:
    """按角色 id 查角色；不存在的 id 直接 422，避免"改角色保存成功却没生效"。"""
    if not role_ids:
        return []
    from app.modules.user.models import SysRole

    ids = [int(i) for i in role_ids]
    rows = db.execute(select(SysRole).where(SysRole.id.in_(ids))).scalars().all()
    found = {r.id for r in rows}
    missing = [i for i in ids if i not in found]
    if missing:
        raise validation_error(f"角色不存在：{missing}")
    return list(rows)


def update_user(db: Session, user_id: int, payload: UserUpdateIn, operator_id: int | None = None) -> SysUser:
    user = get_user_or_404(db, user_id)
    data = payload.model_dump(exclude_unset=True)
    if "org_id" in data and data["org_id"] is not None:
        _assert_org_exists(db, data["org_id"])
    role_codes = data.pop("role_codes", None)
    # 兼容前端历史字段 role_ids（角色 id 列表）→ 换成 code
    if role_codes is None and data.get("role_ids") is not None:
        role_ids = data.pop("role_ids") or []
        role_codes = [r.code for r in _resolve_role_ids_by_id(db, role_ids)]
    else:
        data.pop("role_ids", None)
    password = data.pop("password", None)

    new_status = data.pop("status", None)
    new_is_admin = data.pop("is_admin", None)
    if (new_status == 0 or new_is_admin is False) and user.is_admin:
        # 禁用或取消最后一个管理员时拦截
        if (new_status == 0 and user.status == 1) or (new_is_admin is False and user.is_admin):
            _assert_admin_remains(db, exclude_user_id=user.id)
    if new_status is not None:
        user.status = new_status
    if new_is_admin is not None:
        user.is_admin = new_is_admin
    for field in ("display_name", "email", "phone", "org_id", "remark"):
        if field in data:
            setattr(user, field, data[field])
    if role_codes is not None:
        roles = _resolve_role_ids(db, role_codes)
        db.execute(delete(SysUserRole).where(SysUserRole.user_id == user.id))
        for r in roles:
            db.add(SysUserRole(user_id=user.id, role_id=r.id))
        if any(r.code == "admin" for r in roles):
            user.is_admin = True
    if password:
        validate_password_strength(password)
        user.password_hash = hash_password(password)
        user.must_change_password = True
        user.password_changed_at = now_utc()
        bump_token_version(user)
        revoke_all_for_user(db, user.id)
    if user.status == 0:
        bump_token_version(user)
        revoke_all_for_user(db, user.id)
    db.flush()
    return user


def delete_user(db: Session, user_id: int, operator_id: int | None = None) -> None:
    user = get_user_or_404(db, user_id)
    if operator_id is not None and user.id == operator_id:
        raise validation_error("不能删除自己")
    if user.is_admin:
        _assert_admin_remains(db, exclude_user_id=user.id)
    db.execute(delete(SysUserRole).where(SysUserRole.user_id == user.id))
    db.execute(delete(SysRefreshToken).where(SysRefreshToken.user_id == user.id))
    db.delete(user)
    db.flush()


def handover(db: Session, from_user_id: int, to_user_id: int, *, resources: bool = True, tasks: bool = True, projects: bool = True) -> dict[str, Any]:
    """离职交接：资源负责人、专项负责人/成员转给他人；任务通过 task 模块钩子（可选导入）。"""
    src = get_user_or_404(db, from_user_id)
    dst = get_user_or_404(db, to_user_id)
    if src.id == dst.id:
        raise validation_error("交接目标不能是本人")
    if dst.status != 1:
        raise validation_error("交接目标账号已禁用")
    result: dict[str, Any] = {"resource_count": 0, "project_count": 0, "task_count": 0, "skipped": []}
    if resources:
        result["resource_count"] = _handover_resources(db, src.id, dst.id)
    if projects:
        result["project_count"] = _handover_projects(db, src.id, dst.id)
    if tasks:
        count, skipped = handover_tasks(db, src.id, dst.id)
        result["task_count"] = count
        if skipped:
            result["skipped"].append(skipped)
    db.flush()
    return result


def _handover_resources(db: Session, from_id: int, to_id: int) -> int:
    try:
        from app.modules.resource.models import ResourceOwner
    except ImportError:  # pragma: no cover
        return 0
    rows = db.execute(select(ResourceOwner).where(ResourceOwner.user_id == from_id)).scalars().all()
    moved = 0
    for row in rows:
        dup = db.execute(
            select(ResourceOwner.id).where(ResourceOwner.resource_id == row.resource_id, ResourceOwner.user_id == to_id)
        ).scalars().first()
        if dup is not None:
            db.delete(row)
            continue
        row.user_id = to_id
        moved += 1
    # 被交接人需要能看到资源 → 保留负责关系即可（数据范围按 resource_owner 判定）
    return moved


def _handover_projects(db: Session, from_id: int, to_id: int) -> int:
    try:
        from app.modules.project.models import Project, ProjectMember
    except ImportError:  # pragma: no cover
        return 0
    moved = 0
    projects = db.execute(select(Project).where(Project.owner_id == from_id)).scalars().all()
    for p in projects:
        p.owner_id = to_id
        _upsert_project_member(db, ProjectMember, p.id, from_id, to_id, "owner")
        moved += 1
    # 成员关系转移
    members = db.execute(select(ProjectMember).where(ProjectMember.user_id == from_id)).scalars().all()
    for m in members:
        dup = db.execute(
            select(ProjectMember).where(ProjectMember.project_id == m.project_id, ProjectMember.user_id == to_id)
        ).scalars().first()
        if dup is not None:
            db.delete(m)
        else:
            m.user_id = to_id
    return moved


def _upsert_project_member(db: Session, model, project_id: int, from_id: int, to_id: int, role: str) -> None:
    conn = db.get(model, {"project_id": project_id, "user_id": to_id})
    if conn is None:
        db.add(model(project_id=project_id, user_id=to_id, role=role))


def handover_tasks(db: Session, from_user_id: int, to_user_id: int) -> tuple[int, str | None]:
    """任务交接钩子：调用 `app.modules.task.service`（backend-3 拥有）。不存在时跳过。

    返回 (转移数量, 跳过原因)。
    """
    try:
        import importlib

        svc = importlib.import_module("app.modules.task.service")
    except ImportError:
        logger.info("task service 未就绪，跳过任务交接")
        return 0, "task 模块未就绪，任务未交接"
    fn = getattr(svc, "handover_tasks", None) or getattr(svc, "handover", None)
    if fn is None:
        return 0, "task.service 未提供 handover_tasks 钩子，任务未交接"
    try:
        count = fn(db, from_user_id, to_user_id)
        return int(count or 0), None
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - 对方实现异常不应中断交接
        logger.warning("任务交接失败：%s", exc)
        return 0, f"任务交接失败：{exc.__class__.__name__}"


# ====================================================================== 角色
def serialize_role(
    db: Session,
    role: SysRole,
    perm_codes: list[str] | None = None,
    user_count: int | None = None,
) -> dict[str, Any]:
    codes = (
        perm_codes
        if perm_codes is not None
        else sorted(
            db.execute(
                select(SysPermission.code)
                .join(SysRolePermission, SysRolePermission.permission_id == SysPermission.id)
                .where(SysRolePermission.role_id == role.id)
            ).scalars().all()
        )
    )
    return {
        "id": role.id,
        "code": role.code,
        "name": role.name,
        "data_scope": role.data_scope,
        "is_builtin": bool(role.is_builtin),
        "description": role.description,
        "sort": role.sort,
        "permission_codes": codes,
        "user_count": _role_user_count(db, role.id) if user_count is None else int(user_count),
    }


def _role_user_count(db: Session, role_id: int) -> int:
    """绑定该角色的用户数（角色列表「N 人」显示用）。"""
    return int(
        db.execute(select(func.count()).select_from(SysUserRole).where(SysUserRole.role_id == role_id)).scalar() or 0
    )


def role_user_counts(db: Session) -> dict[int, int]:
    """一次查出全部角色的用户数，避免列表逐行查询（N+1）。"""
    rows = db.execute(select(SysUserRole.role_id, func.count()).group_by(SysUserRole.role_id)).all()
    return {int(rid): int(cnt or 0) for rid, cnt in rows}


def list_roles(db: Session) -> list[dict[str, Any]]:
    roles = db.execute(select(SysRole).order_by(SysRole.sort.asc(), SysRole.id.asc())).scalars().all()
    pairs = db.execute(select(SysRolePermission.role_id, SysPermission.code).join(SysPermission, SysPermission.id == SysRolePermission.permission_id)).all()
    by_role: dict[int, list[str]] = {}
    for rid, code in pairs:
        by_role.setdefault(rid, []).append(code)
    counts = role_user_counts(db)
    return [serialize_role(db, r, sorted(by_role.get(r.id, [])), counts.get(r.id, 0)) for r in roles]


def create_role(
    db: Session,
    *,
    code: str,
    name: str,
    data_scope: str = "SELF",
    description: str | None = None,
    permission_codes: list[str] | None = None,
    sort: int | None = None,
) -> dict[str, Any]:
    """新建自定义角色（前端「角色与权限 → 新建」）。内置角色 code 已被 schema 拦截。"""
    if db.execute(select(SysRole.id).where(SysRole.code == code)).first() is not None:
        raise conflict("ROLE_CODE_EXISTS", f"角色标识 {code} 已存在")
    if db.execute(select(SysRole.id).where(SysRole.name == name)).first() is not None:
        raise conflict("ROLE_NAME_EXISTS", f"角色名 {name} 已存在")
    if data_scope not in ("SELF", "TEAM", "ALL"):
        raise validation_error("data_scope 仅支持 SELF/TEAM/ALL")
    max_sort = db.execute(select(func.max(SysRole.sort))).scalar() or 0
    role = SysRole(
        code=code,
        name=name,
        data_scope=data_scope,
        description=description,
        is_builtin=False,
        sort=int(sort) if sort is not None else int(max_sort) + 1,
    )
    db.add(role)
    db.flush()
    if permission_codes:
        # 与 update_role 同口径：授权统一走 access_service（级联补页面/菜单）
        from app.modules.user import access_service

        access_service.set_role_permissions(db, role.id, permission_codes)
        db.flush()
    return serialize_role(db, role)


def delete_role(db: Session, role_id: int) -> None:
    """删除自定义角色；内置角色或仍有用户绑定的角色一律 409。"""
    role = db.get(SysRole, role_id)
    if role is None:
        raise not_found("角色")
    if role.is_builtin:
        raise conflict("ROLE_BUILTIN", f"内置角色「{role.name}」不可删除")
    in_use = db.execute(select(func.count()).select_from(SysUserRole).where(SysUserRole.role_id == role_id)).scalar() or 0
    if in_use:
        raise conflict("ROLE_IN_USE", f"仍有 {int(in_use)} 个用户绑定该角色，请先在用户上解除后再删除")
    db.execute(delete(SysRolePermission).where(SysRolePermission.role_id == role_id))
    from app.modules.user.models import SysRolePermissionRevoked

    db.execute(delete(SysRolePermissionRevoked).where(SysRolePermissionRevoked.role_id == role_id))
    db.delete(role)
    db.flush()


def list_permissions(db: Session) -> list[dict[str, Any]]:
    """权限点清单（**唯一事实来源 = `permissions_def.PERMISSIONS`**）。

    为什么以代码常量为准而不是直接读 `sys_permission`：
    - 分组标题、描述、名称的权威定义都在代码里；数据库只是种子落库的结果；
    - 新增权限点后若忘记跑 seed，读库会漏掉新点 → 前端权限矩阵配不了（曾出过这个问题）；
    - 读库拿 id（用于展示/对齐），内容以代码为准；按 `PERMISSION_GROUP_ORDER` 排序。
    """
    from app.modules.user.permissions_def import PERMISSIONS, PERMISSION_GROUP_ORDER

    id_by_code: dict[str, int] = {}
    try:
        rows = db.execute(select(SysPermission.id, SysPermission.code)).all()
        id_by_code = {str(code): int(pid) for pid, code in rows}
    except Exception:  # noqa: BLE001 - 表未建时降级为不含 id
        db.rollback()

    order = {g: i for i, g in enumerate(PERMISSION_GROUP_ORDER)}
    items = [
        {
            "id": id_by_code.get(p.code),
            "code": p.code,
            "name": p.name,
            "module": p.module,
            "description": p.description or "",
            "group": p.group,
        }
        for p in PERMISSIONS
    ]
    items.sort(key=lambda x: (order.get(x["group"], len(order)), x["code"]))
    return items


def update_role(
    db: Session,
    role_id: int,
    *,
    name: str | None = None,
    description: str | None = None,
    data_scope: str | None = None,
    permission_codes: list[str] | None = None,
) -> dict[str, Any]:
    """更新角色信息，并可整体覆盖其权限点。

    ⚠️ **授权必须统一走 `access_service.set_role_permissions`**（三层权限的级联 + 防锁死）。
    历史实现直接写 `sys_role_permission`，不带级联 —— 结果是"勾了操作却没有对应页面码"，
    角色能调接口但侧栏看不到菜单（正是本轮要修的 bug）。凡是写授权的路径都必须收敛到一处，
    否则老接口/第三方脚本一调就会把级联结果冲掉。
    """
    role = db.get(SysRole, role_id)
    if role is None:
        raise not_found("角色")
    if name:
        role.name = name
    if description is not None:
        role.description = description
    if data_scope:
        if data_scope not in ("SELF", "TEAM", "ALL"):
            raise validation_error("data_scope 仅支持 SELF/TEAM/ALL")
        if role.code == "admin" and data_scope != "ALL":
            raise validation_error("管理员角色数据范围必须为 ALL")
        role.data_scope = data_scope
    if permission_codes is not None:
        from app.modules.user import access_service

        access_service.set_role_permissions(db, role.id, permission_codes)
    db.flush()
    return serialize_role(db, role)


# ====================================================================== 组织
def _assert_org_exists(db: Session, org_id: int) -> None:
    if db.get(SysOrganization, org_id) is None:
        raise validation_error(f"组织 {org_id} 不存在")


def descendant_org_ids(db: Session, org_id: int) -> list[int]:
    """自身 + 全部子孙组织 id。"""
    rows = db.execute(select(SysOrganization.id, SysOrganization.parent_id)).all()
    children: dict[int | None, list[int]] = {}
    for oid, pid in rows:
        children.setdefault(pid, []).append(oid)
    out: list[int] = []
    stack = [org_id]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        out.append(cur)
        stack.extend(children.get(cur, []))
    return out


def org_tree(db: Session) -> list[dict[str, Any]]:
    rows = db.execute(select(SysOrganization).order_by(SysOrganization.sort.asc(), SysOrganization.id.asc())).scalars().all()
    user_counts = dict(db.execute(select(SysUser.org_id, func.count()).group_by(SysUser.org_id)).all())
    leader_names = dict(db.execute(select(SysUser.id, SysUser.display_name)).all())
    nodes: dict[int, dict[str, Any]] = {}
    for r in rows:
        nodes[r.id] = {
            "id": r.id,
            "name": r.name,
            "parent_id": r.parent_id,
            "leader_id": r.leader_id,
            "leader_name": leader_names.get(r.leader_id) if r.leader_id else None,
            "sort": r.sort,
            "description": r.description,
            "user_count": int(user_counts.get(r.id) or 0),
            "children": [],
            "created_at": as_iso(r.created_at),
            "updated_at": as_iso(r.updated_at),
        }
    roots: list[dict[str, Any]] = []
    for node in nodes.values():
        parent = nodes.get(node["parent_id"]) if node["parent_id"] else None
        if parent is None:
            roots.append(node)
        else:
            parent["children"].append(node)
    return roots


def org_flat(db: Session) -> list[dict[str, Any]]:
    rows = db.execute(select(SysOrganization).order_by(SysOrganization.sort.asc(), SysOrganization.id.asc())).scalars().all()
    user_counts = dict(db.execute(select(SysUser.org_id, func.count()).group_by(SysUser.org_id)).all())
    return [
        {"id": r.id, "name": r.name, "parent_id": r.parent_id, "user_count": int(user_counts.get(r.id) or 0)}
        for r in rows
    ]


def create_org(db: Session, *, name: str, parent_id: int | None = None, leader_id: int | None = None, sort: int = 0, description: str | None = None) -> SysOrganization:
    if parent_id is not None:
        _assert_org_exists(db, parent_id)
    if leader_id is not None and db.get(SysUser, leader_id) is None:
        raise validation_error("组长用户不存在")
    dup = db.execute(
        select(SysOrganization.id).where(SysOrganization.name == name, SysOrganization.parent_id == parent_id)
    ).scalars().first()
    if dup:
        raise conflict("ORG_EXISTS", f"同级下已存在组织「{name}」")
    org = SysOrganization(name=name, parent_id=parent_id, leader_id=leader_id, sort=sort, description=description)
    db.add(org)
    db.flush()
    return org


def update_org(db: Session, org_id: int, *, name: str | None = None, parent_id: int | None = None, leader_id: int | None = None, sort: int | None = None, description: str | None = None) -> SysOrganization:
    org = db.get(SysOrganization, org_id)
    if org is None:
        raise not_found("组织")
    if name:
        org.name = name
    if parent_id is not None:
        if parent_id == org_id:
            raise validation_error("上级组织不能是自己")
        if parent_id in descendant_org_ids(db, org_id):
            raise validation_error("上级组织不能是自己的下级（会形成环）")
        _assert_org_exists(db, parent_id)
        org.parent_id = parent_id
    if leader_id is not None:
        if leader_id and db.get(SysUser, leader_id) is None:
            raise validation_error("组长用户不存在")
        org.leader_id = leader_id or None
    if sort is not None:
        org.sort = sort
    if description is not None:
        org.description = description
    db.flush()
    return org


def delete_org(db: Session, org_id: int) -> None:
    org = db.get(SysOrganization, org_id)
    if org is None:
        raise not_found("组织")
    children = db.execute(select(func.count()).select_from(SysOrganization).where(SysOrganization.parent_id == org_id)).scalar() or 0
    if children:
        raise conflict("ORG_HAS_CHILDREN", "存在下级组织，请先删除或移动下级组织")
    users = db.execute(select(func.count()).select_from(SysUser).where(SysUser.org_id == org_id)).scalar() or 0
    if users:
        raise conflict("ORG_HAS_USERS", f"该组织下还有 {users} 个用户，请先调整归属")
    db.delete(org)
    db.flush()


def check_permission_codes(codes: list[str]) -> None:
    from app.modules.user.permissions_def import PERMISSION_BY_CODE

    unknown = [c for c in codes if c not in PERMISSION_BY_CODE]
    if unknown:
        raise validation_error(f"未知权限点：{', '.join(unknown)}")


def user_is_leader_of(db: Session, leader_id: int, user_id: int) -> bool:
    """user 是否在 leader 的组织范围内（用于 TEAM 范围判定扩展）。"""
    leader = db.get(SysUser, leader_id)
    user = db.get(SysUser, user_id)
    if leader is None or user is None or leader.org_id is None or user.org_id is None:
        return False
    return user.org_id in descendant_org_ids(db, leader.org_id)


def ensure_not_forbidden_self_disable(user: SysUser) -> None:
    if user.status != 1:
        raise forbidden("账号已禁用")
