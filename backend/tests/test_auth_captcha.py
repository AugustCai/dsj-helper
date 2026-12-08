"""登录图形验证码回归用例（docs/09 §登录安全、AGENTS.md §1 登录安全）。

覆盖三件事：
1. `core/captcha.py` 的发放 / 一次性消费 / 过期 / 填错的**原因区分**
   （曾经统一报"验证码错误或已过期"，用户填错时误以为图片过期，反复刷新也过不去）；
2. 登录接口在门禁触发后，**过期**与**填错**返回不同错误码（CAPTCHA_EXPIRED / CAPTCHA_MISMATCH）；
3. 失败计数达到 LOGIN_MAX_FAIL 后锁定，锁定期间**不消费验证码**（不会顺带把图作废）。
"""
from __future__ import annotations

import time

import pytest

from app.core.cache import _mem, _mem_lock, delete, get_json, set_json
from app.modules.user import service as user_service


# ====================================================================== 工具
@pytest.fixture()
def clean_cache():
    """每个用例前清空进程内缓存与登录计数，避免用例间串味（conftest 固定 REDIS_URL=''）。"""
    with _mem_lock:
        _mem.clear()
    yield
    with _mem_lock:
        _mem.clear()


@pytest.fixture()
def test_user(db):
    from app.core.security import hash_password
    from app.modules.user.models import SysUser

    user = SysUser(
        username="captcha_user",
        display_name="验证码用例",
        password_hash=hash_password("Captcha@12345"),
        is_admin=False,
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _captcha_key(captcha_id: str) -> str:
    from app.core.captcha import CAPTCHA_KEY

    return CAPTCHA_KEY.format(captcha_id=captcha_id)


def _expire_captcha(captcha_id: str) -> None:
    """把缓存里的验证码 TTL 改到过去，模拟"图停了 3 分钟没提交"。"""
    key = _captcha_key(captcha_id)
    stored = get_json(key)
    assert stored is not None, "验证码应已写入缓存"
    with _mem_lock:
        _mem[key] = (time.time() - 1, stored)


def _trigger_gate(db, username: str = "captcha_user", times: int = 3) -> None:
    """连续输错密码，直到达到 CAPTCHA_TRIGGER_FAILS 触发验证码门禁。"""
    from app.core.config import settings
    from app.core.errors import AppError

    for _ in range(times):
        try:
            user_service.login(db, username, "wrong-password")
        except AppError as exc:  # 每次都是凭据错误，不应提前锁定
            assert exc.code in {"USERNAME_OR_PASSWORD_INCORRECT", "ACCOUNT_LOCKED"}
            assert exc.code != "ACCOUNT_LOCKED", "触发门禁前不应锁定，请检查 LOGIN_MAX_FAIL / 失败次数"
    assert user_service._login_fail_count(username) >= settings.CAPTCHA_TRIGGER_FAILS


# ====================================================================== core/captcha
def test_issue_stores_digest_only(clean_cache):
    """只存 sha256：缓存里不能出现明文答案，且 TTL 取 CAPTCHA_TTL_SECONDS。"""
    from app.core import captcha as captcha_core
    from app.core.config import settings

    issued = captcha_core.issue()
    stored = get_json(_captcha_key(issued.captcha_id))
    assert stored == {"digest": captcha_core._digest(issued.answer)}
    assert issued.answer not in str(stored)
    assert "data:image/svg+xml" in captcha_core.to_data_uri(issued.svg)
    assert settings.CAPTCHA_TTL_SECONDS == 180


def test_consume_reason_ok_then_reused(clean_cache):
    from app.core import captcha as captcha_core

    issued = captcha_core.issue()
    assert captcha_core.consume_reason(issued.captcha_id, issued.answer) is None
    # 一次性：同一张图再提交一次必须判为过期（而不是"填错"）
    assert captcha_core.consume_reason(issued.captcha_id, issued.answer) == "EXPIRED"
    assert captcha_core.consume(issued.captcha_id, issued.answer) is False


def test_consume_reason_case_insensitive(clean_cache):
    from app.core import captcha as captcha_core

    issued = captcha_core.issue()
    assert captcha_core.consume_reason(issued.captcha_id, f"  {issued.answer.lower()} ") is None


def test_consume_reason_mismatch_vs_expired_vs_missing(clean_cache):
    from app.core import captcha as captcha_core

    issued = captcha_core.issue()
    wrong = "ZZZZ" if issued.answer != "ZZZZ" else "YYYY"
    assert captcha_core.consume_reason(issued.captcha_id, wrong) == "MISMATCH"
    # 填错也会消费掉这张图 → 再拿正确答案去试是 EXPIRED，不能继续刷
    assert captcha_core.consume_reason(issued.captcha_id, issued.answer) == "EXPIRED"

    expired = captcha_core.issue()
    _expire_captcha(expired.captcha_id)
    assert captcha_core.consume_reason(expired.captcha_id, expired.answer) == "EXPIRED"

    assert captcha_core.consume_reason(None, "ABCD") == "MISSING"
    assert captcha_core.consume_reason(captcha_core.issue().captcha_id, None) == "MISMATCH"


def test_consume_reason_blank_answer_is_mismatch(clean_cache):
    from app.core import captcha as captcha_core

    issued = captcha_core.issue()
    assert captcha_core.consume_reason(issued.captcha_id, "   ") == "MISMATCH"


# ====================================================================== 登录接口
def test_login_without_needed_captcha(db, test_user, clean_cache):
    """未达门禁时不需要验证码，正常密码直接登录成功。"""
    result = user_service.login(db, test_user.username, "Captcha@12345")
    assert result["access_token"]
    assert user_service._login_fail_count(test_user.username) == 0


def test_login_captcha_mismatch_code(db, test_user, clean_cache):
    """门禁触发后填错验证码 → CAPTCHA_MISMATCH（提示"填写错误"，不是"过期"）。"""
    from app.core import captcha as captcha_core
    from app.core.errors import AppError

    _trigger_gate(db, test_user.username)
    issued = captcha_core.issue()
    with pytest.raises(AppError) as ei:
        user_service.login(
            db, test_user.username, "Captcha@12345",
            captcha_id=issued.captcha_id, captcha="ZZZZ" if issued.answer != "ZZZZ" else "YYYY",
        )
    assert ei.value.code == "CAPTCHA_MISMATCH"
    assert ei.value.status_code == 400
    assert ei.value.detail["need_captcha"] is True
    assert ei.value.detail["captcha_reason"] == "MISMATCH"
    assert "过期" not in ei.value.message


def test_login_captcha_expired_code(db, test_user, clean_cache):
    """图停超过 180s 才提交 → CAPTCHA_EXPIRED（提示"已过期，请重新获取"）。"""
    from app.core import captcha as captcha_core
    from app.core.errors import AppError

    _trigger_gate(db, test_user.username)
    issued = captcha_core.issue()
    _expire_captcha(issued.captcha_id)
    with pytest.raises(AppError) as ei:
        user_service.login(
            db, test_user.username, "Captcha@12345",
            captcha_id=issued.captcha_id, captcha=issued.answer,
        )
    assert ei.value.code == "CAPTCHA_EXPIRED"
    assert ei.value.detail["captcha_reason"] == "EXPIRED"
    assert "过期" in ei.value.message


def test_login_captcha_expired_does_not_count_as_password_fail(db, test_user, clean_cache):
    """验证码过期/填错属于"没通过前置校验"，不应累加密码失败次数，否则几次手滑就被锁号。"""
    from app.core import captcha as captcha_core
    from app.core.errors import AppError

    _trigger_gate(db, test_user.username)
    before = user_service._login_fail_count(test_user.username)
    issued = captcha_core.issue()
    with pytest.raises(AppError):
        user_service.login(
            db, test_user.username, "wrong-password",
            captcha_id=issued.captcha_id, captcha="ZZZZ" if issued.answer != "ZZZZ" else "YYYY",
        )
    assert user_service._login_fail_count(test_user.username) == before


def test_login_with_correct_captcha_clears_fail_count(db, test_user, clean_cache):
    """验证码正确 + 密码正确 → 登录成功并清空失败计数（下次不再要验证码）。"""
    from app.core import captcha as captcha_core

    _trigger_gate(db, test_user.username)
    issued = captcha_core.issue()
    result = user_service.login(
        db, test_user.username, "Captcha@12345",
        captcha_id=issued.captcha_id, captcha=issued.answer,
    )
    assert result["access_token"]
    assert user_service._login_fail_count(test_user.username) == 0


def test_locked_account_does_not_consume_captcha(db, test_user, clean_cache):
    """锁定期间请求在消费验证码之前就被拦下：图片保持有效，解锁后可直接用。"""
    from app.core import captcha as captcha_core
    from app.core.config import settings
    from app.core.errors import AppError

    set_json(
        user_service.LOGIN_LOCK_KEY.format(username=test_user.username),
        {"remain_sec": settings.LOGIN_LOCK_MINUTES * 60},
        settings.LOGIN_LOCK_MINUTES * 60,
    )
    issued = captcha_core.issue()
    with pytest.raises(AppError) as ei:
        user_service.login(
            db, test_user.username, "Captcha@12345",
            captcha_id=issued.captcha_id, captcha=issued.answer,
        )
    assert ei.value.code == "ACCOUNT_LOCKED"
    assert get_json(_captcha_key(issued.captcha_id)) is not None, "锁定校验不应消费验证码"


def test_captcha_endpoint_returns_data_uri(client, clean_cache):
    """前端登录页直接拿 `image` 当 <img src>：必须是 data URI，且带 captcha_id/expires_in。"""
    r = client.get("/api/v1/auth/captcha")
    assert r.status_code == 200
    body = r.json()
    assert body["captcha_id"]
    assert body["image"].startswith("data:image/svg+xml")
    assert body["expires_in"] == 180
    assert get_json(_captcha_key(body["captcha_id"])) is not None
    delete(_captcha_key(body["captcha_id"]))
