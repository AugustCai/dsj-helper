"""请假审批 + 整天值班 + 分类 A/B 角 + 通讯录（task-4，docs/17 §4/§5/§7、docs/10 §13.2–§13.4）。

覆盖点（验收要求，逐条对应）：
1. 跨天请假"首日下午 + 末日早上"→ **中间日期一律整天**；
2. 同一天 `am` vs `pm` **不算重叠**；`full` vs `am` **算重叠**；
3. `is_on_leave` **半天精度**（11:00 / 13:00 两个时点）；
4. 排班同人同日重复 → 409 `DUTY_CONFLICT`；整天/下午休假的人被排班 → `warning`；
5. 分类 A/B 角缺 B 或同一人 → 422 `CATEGORY_OWNER_INVALID`；
6. 通讯录禁用账号不出现、手机号可见。

公共函数独立测试（`TestPublicHelpersNoSession`）：`leave_service.is_on_leave` /
`duty_service.on_duty_user_ids` / `directory_service.owner_chain` 的约定签名（不传 db、不依赖 CurrentUser），
用 monkeypatch 替换 `app.db.session.SessionLocal` 实现。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

import pytest

# 明确的测试日期（周几）：2026-03-02 周一 … 2026-03-15 周日
MON = date(2026, 3, 2)
TUE = date(2026, 3, 3)
WED = date(2026, 3, 4)
THU = date(2026, 3, 5)
FRI = date(2026, 3, 6)
SAT = date(2026, 3, 7)
SUN = date(2026, 3, 8)
NEXT_SAT = date(2026, 3, 14)

ADMIN = "hr_admin"
LEADER = "hr_leader"
WORKER = "hr_worker"
PEPE = "hr_pepe"
DISABLED = "hr_disabled"
SIBLING = "hr_sibling"

PASSWORD = "Hr@123456"


# ================================================================== fixtures
@pytest.fixture()
def hr(db):
    """一套最小可用的人事数据：管理员 / 组长 / 两名组员 / 禁用账号 / 另一名管理员。

    组织结构和权限点用 `seed_permissions` + `seed_roles` 种出来（含 `leave:approve`、
    `duty:manage`、`directory:view`、`category:owner` 等 ops 权限点与内置角色矩阵）。
    """
    from app.core.security import hash_password
    from app.db.seed import seed_permissions, seed_roles
    from app.modules.ops import calendar_service, directory_service, duty_service, leave_service
    from app.modules.user.models import SysOrganization, SysRole, SysUser, SysUserRole

    # 只种权限点与角色矩阵（不跑 seed_all：它会走模板种子 bridge，SQLite 下可能连带回滚）
    seed_permissions(db)
    seed_roles(db)
    db.commit()

    def _role(code: str):
        return db.query(SysRole).filter(SysRole.code == code).one()

    org = SysOrganization(name="运维一组", sort=1)
    sub = SysOrganization(name="运维一组-数据小组", parent_id=None, sort=2)
    db.add_all([org, sub])
    db.flush()

    def _user(username: str, name: str, *, org_id=None, is_admin=False, role: str | None = None, phone: str | None = None, status: int = 1):
        user = SysUser(
            username=username,
            display_name=name,
            phone=phone,
            org_id=org_id,
            is_admin=is_admin,
            status=status,
            password_hash=hash_password(PASSWORD),
        )
        db.add(user)
        db.flush()
        if role:
            db.add(SysUserRole(user_id=user.id, role_id=_role(role).id))
        return user

    admin = _user(ADMIN, "人事管理员", is_admin=True, role="admin", phone="13800000001")
    leader = _user(LEADER, "一组组长", org_id=org.id, role="leader", phone="13800000002")
    worker = _user(WORKER, "组员小王", org_id=org.id, role="operator", phone="13800000003")
    pepe = _user(PEPE, "组员小李", org_id=org.id, role="operator", phone="13800000004")
    sibling = _user(SIBLING, "子组小张", org_id=sub.id, role="operator", phone="13800000005")
    disabled = _user(DISABLED, "离职账号", org_id=org.id, role="operator", phone="13900000099", status=0)
    org.leader_id = leader.id
    db.flush()
    db.commit()  # 500s 级缓存按"库身份"隔离，先落库再清理，避免其他用例的缓存串进来

    leave_service.invalidate()
    duty_service.invalidate()
    directory_service.invalidate_all()
    calendar_service.invalidate_cache()

    return {
        "db": db,
        "org": org,
        "sub": sub,
        "admin": admin,
        "leader": leader,
        "worker": worker,
        "pepe": pepe,
        "sibling": sibling,
        "disabled": disabled,
    }


@pytest.fixture()
def api(client, hr):
    """按用户切换身份的 TestClient：`api.as_(user)` 直接注入 access token（绕开登录限流/验证码）。"""

    class _Api:
        def __init__(self, c):
            self.c = c
            self.tokens: dict[int, str] = {}

        def as_(self, user):
            from app.core.security import create_access_token

            uid = int(getattr(user, "id", user))
            if uid not in self.tokens:
                self.tokens[uid] = create_access_token(uid, username=getattr(user, "username", None))
            self.c.headers["Authorization"] = f"Bearer {self.tokens[uid]}"
            return self.c

    return _Api(client)


def _debug_token(user) -> dict:
    """直接发放 access token（测试里绕开登录限流/验证码）。"""
    from app.core.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(str(user.id), extra={'username': user.username})}"}


# ================================================================== 服务层小工具
def _leave(hr, applicant, start, end, sp="full", ep=None, **extra):
    from app.modules.ops import leave_service

    data = {
        "leave_type": extra.pop("leave_type", "annual"),
        "start_date": start.isoformat(),
        "start_period": sp,
        "end_date": end.isoformat(),
        "end_period": ep or sp,
    }
    data.update(extra)
    row = leave_service.create_leave(hr["db"], data, applicant)
    hr["db"].commit()
    return row


def _approve(hr, row):
    from app.modules.ops import leave_service

    leave_service.approve(hr["db"], row.id, hr["leader"])
    hr["db"].commit()
    return row


def _utc_at(day: date, hour: int, minute: int = 0) -> datetime:
    """北京时间的某个时刻 → naive UTC（全系统存库/入参口径）。"""
    local = datetime.combine(day, time(hour, minute))
    return local.replace(tzinfo=timezone(timedelta(hours=8))).astimezone(timezone.utc).replace(tzinfo=None)


# ================================================================== 1. 时长与日期组合
class TestLeavePeriodRules:
    def test_cross_day_first_pm_last_am_middle_full(self, hr):
        """跨天请假：首日下午 + 末日早上 → 中间日期整天（docs/17 §4.2.1 验收第 6 条）。"""
        from app.modules.ops import leave_service

        row = _leave(hr, hr["worker"], THU, date(2026, 3, 9), sp="pm", ep="am")
        assert (row.start_period, row.end_period) == ("pm", "am")
        daily = {item["date"]: item["period"] for item in leave_service.lay_out_periods(row)}
        assert daily[THU.isoformat()] == "pm"
        for day in (FRI, SAT, SUN):
            assert daily[day.isoformat()] == "full", f"区间内部日期 {day} 必须是整天"
        assert daily[date(2026, 3, 9).isoformat()] == "am"
        # 天数：首日 0.5 + 中间 3 天整数 + 末日 0.5 = 4.0
        assert leave_service.days_count(row) == 4.0

    def test_single_day_requires_same_period(self, hr):
        """单日请假：首末时长必须一致，只传 start_period 即可。"""
        from app.core.errors import AppError
        from app.modules.ops import leave_service

        row = _leave(hr, hr["worker"], WED, WED, sp="am", ep=None)
        assert (row.start_period, row.end_period) == ("am", "am")
        assert leave_service.days_count(row) == 0.5
        with pytest.raises(AppError) as exc:
            leave_service.create_leave(
                hr["db"],
                {"start_date": WED.isoformat(), "start_period": "am", "end_date": WED.isoformat(), "end_period": "pm"},
                hr["worker"],
            )
        assert exc.value.status_code == 422

    def test_end_before_start_rejected(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import leave_service

        with pytest.raises(AppError) as exc:
            leave_service.create_leave(
                hr["db"],
                {"start_date": FRI.isoformat(), "start_period": "full", "end_date": THU.isoformat(), "end_period": "full"},
                hr["worker"],
            )
        assert exc.value.status_code == 422

    def test_invalid_period_rejected(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import leave_service

        with pytest.raises(AppError) as exc:
            leave_service.create_leave(
                hr["db"],
                {"start_date": THU.isoformat(), "start_period": "morning", "end_date": THU.isoformat()},
                hr["worker"],
            )
        assert exc.value.status_code == 422


# ================================================================== 2. 重叠校验（半天精度）
class TestLeaveOverlap:
    def test_am_vs_pm_same_day_not_overlapping(self, hr):
        """同一天 am vs pm **不算重叠**（docs/17 §4.3）。"""
        from app.modules.ops import leave_service

        _leave(hr, hr["worker"], THU, THU, sp="am")
        row = _leave(hr, hr["worker"], THU, THU, sp="pm")
        assert row.id is not None
        assert leave_service.find_overlapping(
            hr["db"], user_id=hr["worker"].id, start_date=THU, start_period="am", end_date=THU, end_period="am"
        ) is not None

    def test_full_vs_am_same_day_overlapping(self, hr):
        """同一天 full vs am **算重叠** → 409 `LEAVE_OVERLAP`。"""
        from app.core.errors import AppError
        from app.modules.ops import leave_service

        _leave(hr, hr["worker"], THU, THU, sp="am")
        with pytest.raises(AppError) as exc:
            _leave(hr, hr["worker"], THU, THU, sp="full")
        assert exc.value.status_code == 409
        assert exc.value.code == "LEAVE_OVERLAP"

    def test_same_period_overlapping(self, hr):
        from app.core.errors import AppError

        _leave(hr, hr["worker"], THU, THU, sp="pm")
        with pytest.raises(AppError) as exc:
            _leave(hr, hr["worker"], THU, THU, sp="pm")
        assert exc.value.status_code == 409

    def test_cross_day_overlap_detected_on_inner_day(self, hr):
        """跨天区间内部日期是整天：3-05 上午的单子与 3-03~3-07 整天的区间在 3-05 上午重叠。"""
        from app.core.errors import AppError

        _leave(hr, hr["worker"], THU, THU, sp="am")
        with pytest.raises(AppError) as exc:
            _leave(hr, hr["worker"], TUE, FRI, sp="full", ep="full")
        assert exc.value.status_code == 409

    def test_other_user_not_conflicting(self, hr):
        _leave(hr, hr["worker"], THU, THU, sp="full")
        other = _leave(hr, hr["pepe"], THU, THU, sp="full")
        assert other.id != hr["worker"].id


# ================================================================== 3. is_on_leave 半天精度
class TestIsOnLeave:
    def test_am_only_leave_ends_at_noon(self, hr):
        """只请上午：11:00 → True，13:00 → False（下午恢复接收通知）。"""
        from app.modules.ops import leave_service

        _approve(hr, _leave(hr, hr["worker"], THU, THU, sp="am"))
        assert leave_service.is_on_leave(hr["worker"].id, _utc_at(THU, 11), db=hr["db"]) is True
        assert leave_service.is_on_leave(hr["worker"].id, _utc_at(THU, 13), db=hr["db"]) is False

    def test_pm_only_leave_starts_at_noon(self, hr):
        """只请下午：11:00 → False，13:00 → True。"""
        from app.modules.ops import leave_service

        _approve(hr, _leave(hr, hr["worker"], THU, THU, sp="pm"))
        assert leave_service.is_on_leave(hr["worker"].id, _utc_at(THU, 11), db=hr["db"]) is False
        assert leave_service.is_on_leave(hr["worker"].id, _utc_at(THU, 13), db=hr["db"]) is True

    def test_full_day_leave_all_day(self, hr):
        from app.modules.ops import leave_service

        _approve(hr, _leave(hr, hr["worker"], THU, THU, sp="full"))
        assert leave_service.is_on_leave(hr["worker"].id, _utc_at(THU, 9), db=hr["db"]) is True
        assert leave_service.is_on_leave(hr["worker"].id, _utc_at(THU, 18), db=hr["db"]) is True

    def test_pending_leave_does_not_count(self, hr):
        """只有 approved 才算休假中（pending 不能把通知转走）。"""
        from app.modules.ops import leave_service

        _leave(hr, hr["worker"], THU, THU, sp="full")  # 保持 pending
        assert leave_service.is_on_leave(hr["worker"].id, _utc_at(THU, 10), db=hr["db"]) is False

    def test_cross_day_inner_day_full_all_day(self, hr):
        """跨天请假内部日期整天：末日只请上午不影响前一天的判定。"""
        from app.modules.ops import leave_service

        _approve(hr, _leave(hr, hr["worker"], TUE, THU, sp="full", ep="am"))
        for hour in (9, 15):
            assert leave_service.is_on_leave(hr["worker"].id, _utc_at(WED, hour), db=hr["db"]) is True
        assert leave_service.is_on_leave(hr["worker"].id, _utc_at(THU, 15), db=hr["db"]) is False

    def test_cancelled_leave_not_counted(self, hr):
        from app.modules.ops import leave_service

        row = _leave(hr, hr["worker"], THU, THU, sp="full")
        leave_service.cancel(hr["db"], row.id, hr["worker"])
        hr["db"].commit()
        assert leave_service.is_on_leave(hr["worker"].id, _utc_at(THU, 10), db=hr["db"]) is False


# ================================================================== 4. 审批流
class TestLeaveApproval:
    def test_leader_approves_team_member_and_sends_inapp(self, hr):
        from app.modules.alert.models import NotifyLog
        from app.modules.notify import channels as ch
        from app.modules.ops import leave_service

        row = _leave(hr, hr["worker"], THU, THU, sp="full")
        assert leave_service.approver_of(hr["db"], row) == hr["leader"].id
        leave_service.approve(hr["db"], row.id, hr["leader"])
        hr["db"].commit()
        assert row.status == "approved"
        assert row.approver_id == hr["leader"].id
        inbox = (
            hr["db"].query(NotifyLog)
            .filter(NotifyLog.recipient_id == hr["worker"].id, NotifyLog.title.like("%通过%"))
            .all()
        )
        assert inbox, "审核结果应发站内信给申请人"
        assert all(n.channel == ch.CH_INAPP for n in inbox)

    def test_other_leader_cannot_approve(self, hr):
        from app.core.security import hash_password
        from app.modules.user.models import SysRole, SysUser, SysUserRole

        from app.modules.ops import leave_service

        stranger = SysUser(
            username="hr_other_leader",
            display_name="别的组长",
            password_hash=hash_password(PASSWORD),
            org_id=hr["sub"].id,
            status=1,
        )
        hr["db"].add(stranger)
        hr["db"].flush()
        role = hr["db"].query(SysRole).filter(SysRole.code == "leader").one()
        hr["db"].add(SysUserRole(user_id=stranger.id, role_id=role.id))
        hr["db"].commit()

        row = _leave(hr, hr["worker"], THU, THU, sp="full")
        with pytest.raises(Exception) as exc:
            leave_service.approve(hr["db"], row.id, stranger)
        assert getattr(exc.value, "status_code", None) == 403

    def test_leader_own_leave_auto_approved(self, hr):
        """组长请假**免审直接生效**（docs/17 §4.3，2026-12-06 起）。

        改口径原因：组长本身就是审批人，"不能审核自己"导致其请假单永远无人可审
        （管理员虽可审，但页面显示"等待组长处理"，实际会长期挂着）。

        新口径：组长提交即 `approved`，`approver_id` 记本人，可区分"免审生效"与"审批通过"；
        `approver_of` 恒返回 None（不属于任何人的待审）。
        """
        from app.modules.ops import leave_service

        row = _leave(hr, hr["leader"], THU, THU, sp="full")
        assert row.status == "approved"
        assert row.approver_id == int(hr["leader"].id)
        assert row.approved_at is not None
        assert leave_service.approver_of(hr["db"], row) is None

    def test_worker_own_leave_needs_leader(self, hr):
        """普通组员请假仍需组长审核（不可免审）。"""
        from app.modules.ops import leave_service

        row = _leave(hr, hr["worker"], THU, THU, sp="full")
        assert row.status == "pending"
        assert row.approver_id is None
        assert leave_service.approver_of(hr["db"], row) == int(hr["leader"].id)

    def test_reject_requires_reason(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import leave_service

        row = _leave(hr, hr["worker"], THU, THU, sp="full")
        with pytest.raises(AppError) as exc:
            leave_service.reject(hr["db"], row.id, hr["leader"], reason="   ")
        assert exc.value.status_code == 422
        leave_service.reject(hr["db"], row.id, hr["leader"], reason="当天有人值班冲突")
        hr["db"].commit()
        assert row.status == "rejected"
        assert row.reject_reason == "当天有人值班冲突"

    def test_only_pending_can_cancel_and_only_self(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import leave_service

        row = _leave(hr, hr["worker"], THU, THU, sp="full")
        with pytest.raises(AppError) as exc:
            leave_service.cancel(hr["db"], row.id, hr["pepe"])
        assert exc.value.status_code == 403
        leave_service.cancel(hr["db"], row.id, hr["worker"])
        with pytest.raises(AppError) as exc:
            leave_service.cancel(hr["db"], row.id, hr["worker"])
        assert exc.value.status_code == 409

    def test_approved_cannot_be_rejected(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import leave_service

        row = _approve(hr, _leave(hr, hr["worker"], THU, THU, sp="full"))
        with pytest.raises(AppError) as exc:
            leave_service.reject(hr["db"], row.id, hr["leader"], reason="反悔")
        assert exc.value.status_code == 409


# ================================================================== 5. 值班：重复 / 冲突提示
class TestDutyShifts:
    def test_duplicate_same_user_same_day_409(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import duty_service

        duty_service.create_shifts(hr["db"], dates=[SAT.isoformat()], user_ids=[hr["worker"].id], operator=hr["leader"])
        hr["db"].commit()
        with pytest.raises(AppError) as exc:
            duty_service.create_shifts(hr["db"], dates=[SAT.isoformat()], user_ids=[hr["worker"].id], operator=hr["leader"])
        assert exc.value.status_code == 409
        assert exc.value.code == "DUTY_CONFLICT"

    def test_same_day_multiple_people_allowed(self, hr):
        from app.modules.ops import duty_service

        result = duty_service.create_shifts(
            hr["db"], dates=[SAT.isoformat()], user_ids=[hr["worker"].id, hr["pepe"].id], operator=hr["leader"]
        )
        hr["db"].commit()
        assert result["created"] == 2
        assert sorted(duty_service.on_duty_user_ids(SAT, db=hr["db"])) == sorted([hr["worker"].id, hr["pepe"].id])

    def test_full_day_leave_returns_warning_but_saves(self, hr):
        """排班人当天整天休假 → 允许保存但返回 warning（docs/17 §5.1）。"""
        from app.modules.ops import duty_service

        _approve(hr, _leave(hr, hr["worker"], SAT, SAT, sp="full"))
        result = duty_service.create_shifts(hr["db"], dates=[SAT.isoformat()], user_ids=[hr["worker"].id], operator=hr["leader"])
        hr["db"].commit()
        assert result["created"] == 1
        assert result["has_warning"] is True
        assert any(w["level"] == "warning" and w["user_id"] == hr["worker"].id for w in result["warnings"])

    def test_afternoon_leave_returns_warning(self, hr):
        """下午休假 = 下午不在岗 → warning（标红）。"""
        from app.modules.ops import duty_service

        _approve(hr, _leave(hr, hr["worker"], SUN, SUN, sp="pm"))
        result = duty_service.create_shifts(hr["db"], dates=[SUN.isoformat()], user_ids=[hr["worker"].id], operator=hr["leader"])
        hr["db"].commit()
        assert result["has_warning"] is True

    def test_morning_only_leave_returns_hint_not_blocking(self, hr):
        """只请上午 → 只给低级别 hint（黄色小点），不阻断、不算 warning。"""
        from app.modules.ops import duty_service

        _approve(hr, _leave(hr, hr["worker"], SAT, SAT, sp="am"))
        result = duty_service.create_shifts(hr["db"], dates=[SAT.isoformat()], user_ids=[hr["worker"].id], operator=hr["leader"])
        hr["db"].commit()
        assert result["created"] == 1
        assert result["has_warning"] is False
        assert result["has_hint"] is True
        assert result["warnings"][0]["level"] == "hint"

    def test_batch_dates(self, hr):
        from app.modules.ops import duty_service

        result = duty_service.create_shifts(
            hr["db"],
            dates=[NEXT_SAT.isoformat(), SAT.isoformat()],
            user_ids=[hr["pepe"].id],
            operator=hr["leader"],
        )
        hr["db"].commit()
        assert result["created"] == 2
        listing = duty_service.list_shifts(hr["db"], start=SAT, end=NEXT_SAT)
        assert listing["total"] == 2
        assert listing["by_date"][SAT.isoformat()][0]["user_name"] == "组员小李"

    def test_fill_every_two_weeks_alternates(self, hr):
        """每 2 周交替：两人在相邻两周的周六轮换。"""
        from app.modules.ops import duty_service

        start, end = date(2026, 3, 2), date(2026, 3, 29)
        result = duty_service.fill_shifts(
            hr["db"],
            start=start.isoformat(),
            end=end.isoformat(),
            weekdays=[6],
            user_ids=[hr["worker"].id, hr["pepe"].id],
            interval=2,
            operator=hr["leader"],
        )
        hr["db"].commit()
        assert result["created"] >= 4
        plan = {item["duty_date"]: item["user_id"] for item in result["items"]}
        # `interval=2`：每 2 周换一个人 → 3-07 / 3-14 同一人（worker），3-21 / 3-28 换成 pepe
        assert plan[date(2026, 3, 7).isoformat()] == hr["worker"].id
        assert plan[date(2026, 3, 14).isoformat()] == hr["worker"].id
        assert plan[date(2026, 3, 21).isoformat()] == hr["pepe"].id
        assert plan[date(2026, 3, 28).isoformat()] == hr["pepe"].id

    def test_fill_skips_existing(self, hr):
        from app.modules.ops import duty_service

        duty_service.create_shifts(hr["db"], dates=[SAT.isoformat()], user_ids=[hr["worker"].id], operator=hr["leader"])
        hr["db"].commit()
        result = duty_service.fill_shifts(
            hr["db"],
            start=MON.isoformat(),
            end=SUN.isoformat(),
            weekdays=[6],
            user_ids=[hr["worker"].id],
            interval=1,
            operator=hr["leader"],
        )
        assert result["skipped"] == 1
        assert result["created"] == 0

    def test_update_shift_swap_person_and_delete(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import duty_service

        created = duty_service.create_shifts(hr["db"], dates=[SAT.isoformat()], user_ids=[hr["worker"].id], operator=hr["leader"])
        hr["db"].commit()
        shift_id = created["items"][0]["id"]
        updated = duty_service.update_shift(hr["db"], shift_id, {"user_id": hr["pepe"].id})
        hr["db"].commit()
        assert updated["item"]["user_id"] == hr["pepe"].id
        duty_service.create_shifts(hr["db"], dates=[SAT.isoformat()], user_ids=[hr["worker"].id], operator=hr["leader"])
        hr["db"].commit()
        with pytest.raises(AppError) as exc:
            duty_service.update_shift(hr["db"], shift_id, {"user_id": hr["worker"].id})
        assert exc.value.code == "DUTY_CONFLICT"
        duty_service.delete_shift(hr["db"], shift_id)
        hr["db"].commit()
        assert shift_id not in [x["id"] for x in duty_service.list_shifts(hr["db"], start=SAT, end=SAT)["items"]]

    def test_disabled_user_cannot_be_scheduled(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import duty_service

        with pytest.raises(AppError) as exc:
            duty_service.create_shifts(hr["db"], dates=[SAT.isoformat()], user_ids=[hr["disabled"].id], operator=hr["leader"])
        assert exc.value.status_code == 422


# ================================================================== 6. 分类 A/B 角
class TestCategoryOwners:
    def _category(self, hr, name="订单域"):
        from app.modules.resource.models import ResourceCategory

        cat = ResourceCategory(name=name)
        hr["db"].add(cat)
        hr["db"].flush()
        hr["db"].commit()
        return cat

    def test_set_owners_ok(self, hr):
        from app.modules.ops import directory_service

        cat = self._category(hr)
        snap = directory_service.set_owners(hr["db"], cat.id, a_user_id=hr["worker"].id, b_user_id=hr["pepe"].id, operator=hr["admin"])
        hr["db"].commit()
        assert snap["complete"] is True
        assert snap["a"]["name"] == "组员小王"
        assert snap["b"]["phone"] == "13800000004"

    def test_missing_b_rejected_422(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import directory_service

        cat = self._category(hr, "用户域")
        with pytest.raises(AppError) as exc:
            directory_service.set_owners(hr["db"], cat.id, a_user_id=hr["worker"].id, b_user_id=None, operator=hr["admin"])
        assert exc.value.status_code == 422
        assert exc.value.code == "CATEGORY_OWNER_INVALID"

    def test_same_person_rejected_422(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import directory_service

        cat = self._category(hr, "财务域")
        with pytest.raises(AppError) as exc:
            directory_service.set_owners(hr["db"], cat.id, a_user_id=hr["worker"].id, b_user_id=hr["worker"].id, operator=hr["admin"])
        assert exc.value.status_code == 422
        assert exc.value.code == "CATEGORY_OWNER_INVALID"

    def test_disabled_user_rejected_422(self, hr):
        from app.core.errors import AppError
        from app.modules.ops import directory_service

        cat = self._category(hr, "禁用域")
        with pytest.raises(AppError) as exc:
            directory_service.set_owners(hr["db"], cat.id, a_user_id=hr["worker"].id, b_user_id=hr["disabled"].id, operator=hr["admin"])
        assert exc.value.status_code == 422
        assert exc.value.code == "CATEGORY_OWNER_INVALID"


# ================================================================== 7. 通讯录
class TestDirectory:
    def test_disabled_account_hidden_and_phone_visible(self, hr):
        from app.core.pagination import parse_page
        from app.modules.ops import directory_service

        page = directory_service.directory(hr["db"], parse_page(1, 100, "display_name"))
        names = [item["display_name"] for item in page["items"]]
        assert "组员小王" in names
        assert "离职账号" not in names
        assert all(item["user_id"] != hr["disabled"].id for item in page["items"])
        worker = next(item for item in page["items"] if item["display_name"] == "组员小王")
        assert worker["phone"] == "13800000003"

    def test_keyword_search_by_phone_and_name(self, hr):
        from app.core.pagination import parse_page
        from app.modules.ops import directory_service

        by_phone = directory_service.directory(hr["db"], parse_page(1, 50, "display_name"), keyword="13800000004")
        assert [i["display_name"] for i in by_phone["items"]] == ["组员小李"]
        by_name = directory_service.directory(hr["db"], parse_page(1, 50, "display_name"), keyword="组长")
        assert [i["display_name"] for i in by_name["items"]] == ["一组组长"]
        # 禁用账号即使手机号命中也不返回
        assert directory_service.directory(hr["db"], parse_page(1, 50, "display_name"), keyword="13900000099")["total"] == 0

    def test_pagination(self, hr):
        from app.core.pagination import parse_page
        from app.modules.ops import directory_service

        first = directory_service.directory(hr["db"], parse_page(1, 2, "display_name"))
        second = directory_service.directory(hr["db"], parse_page(2, 2, "display_name"))
        assert first["page_size"] == 2 and len(first["items"]) == 2
        assert {i["user_id"] for i in first["items"]} & {i["user_id"] for i in second["items"]} == set()

    def test_on_duty_panel(self, hr):
        from app.modules.ops import directory_service, duty_service

        _approve(hr, _leave(hr, hr["worker"], SAT, SAT, sp="full"))
        duty_service.create_shifts(hr["db"], dates=[SAT.isoformat()], user_ids=[hr["worker"].id, hr["pepe"].id], operator=hr["leader"])
        hr["db"].commit()
        panel = directory_service.on_duty_panel(hr["db"], SAT)
        assert {item["name"] for item in panel["on_duty"]} == {"组员小王", "组员小李"}
        assert panel["on_leave"][0]["name"] == "组员小王"
        assert panel["conflicts"][0]["level"] == "warning"


# ================================================================== 8. 四层通知链
class TestOwnerChain:
    def _resource(self, hr, category_id=None, owners=()):
        from app.modules.resource.models import Resource, ResourceOwner

        res = Resource(ds_id=1, object_name="t_hr_chain", category_id=category_id, update_mode="A")
        hr["db"].add(res)
        hr["db"].flush()
        for i, uid in enumerate(owners):
            hr["db"].add(ResourceOwner(resource_id=res.id, user_id=uid, role="primary" if i == 0 else "secondary"))
        hr["db"].flush()
        hr["db"].commit()
        return res

    def test_chain_layers_and_skip_on_leave(self, hr):
        """四层链：resource_owner → A 角 → B 角 → 值班 → 组长；休假/禁用的人被跳过。"""
        from app.modules.ops import directory_service, duty_service
        from app.modules.resource.models import ResourceCategory

        cat = ResourceCategory(name="链路域")
        hr["db"].add(cat)
        hr["db"].flush()
        hr["db"].commit()
        directory_service.set_owners(hr["db"], cat.id, a_user_id=hr["worker"].id, b_user_id=hr["pepe"].id, operator=hr["admin"])
        hr["db"].commit()
        res = self._resource(hr, category_id=cat.id, owners=[hr["worker"].id])
        # A 角休假 → 跳过；B 角正常
        _approve(hr, _leave(hr, hr["worker"], SAT, SAT, sp="full"))
        duty_service.create_shifts(hr["db"], dates=[SAT.isoformat()], user_ids=[hr["sibling"].id], operator=hr["admin"])
        hr["db"].commit()

        chain = directory_service.owner_chain(res.id, db=hr["db"], day=SAT, use_cache=False)
        layers = [(item["layer"], item["user_id"]) for item in chain]
        assert ("resource_owner", hr["worker"].id) not in layers
        assert ("category_a", hr["worker"].id) not in layers
        assert ("category_b", hr["pepe"].id) in layers
        assert ("on_duty", hr["sibling"].id) in layers
        assert ("leader_admin", hr["leader"].id) in layers
        assert all(item["phone"] for item in chain)
        layer, ids = directory_service.first_layer_recipients(chain)
        assert layer == "category_b" and ids == [hr["pepe"].id]

    def test_chain_skips_disabled(self, hr):
        from app.modules.ops import directory_service
        from app.modules.resource.models import ResourceCategory

        cat = ResourceCategory(name="禁用链路域")
        hr["db"].add(cat)
        hr["db"].flush()
        hr["db"].commit()
        directory_service.set_owners(hr["db"], cat.id, a_user_id=hr["worker"].id, b_user_id=hr["pepe"].id, operator=hr["admin"])
        hr["db"].commit()
        res = self._resource(hr, category_id=cat.id, owners=[])
        hr["disabled"].status = 1  # 先允许排班
        hr["db"].flush()
        hr["db"].add(__import__("app.modules.resource.models", fromlist=["ResourceOwner"]).ResourceOwner(
            resource_id=res.id, user_id=hr["disabled"].id, role="primary"
        ))
        hr["db"].commit()
        hr["disabled"].status = 0  # 再禁用
        hr["db"].commit()
        chain = directory_service.owner_chain(res.id, db=hr["db"], day=SAT, use_cache=False)
        assert all(item["user_id"] != hr["disabled"].id for item in chain)


# ================================================================== 9. 公共函数（不传 db，按约定签名调用）
class TestPublicHelpersNoSession:
    """alert 模块对接的三个公共函数：**不依赖 CurrentUser、可不传 db 调用**。"""

    @pytest.fixture()
    def bound(self, hr, monkeypatch):
        """把 `SessionLocal` 指向测试会话（模拟 worker 进程里的独立会话）。"""
        from app.db import session as session_module

        class _Factory:
            def __call__(self):
                return _NoClose(hr["db"])

        monkeypatch.setattr(session_module, "SessionLocal", _Factory())
        return hr

    def test_is_on_leave_without_db(self, bound):
        from app.modules.ops import leave_service

        _approve(bound, _leave(bound, bound["worker"], THU, THU, sp="am"))
        assert leave_service.is_on_leave(bound["worker"].id, _utc_at(THU, 11)) is True
        assert leave_service.is_on_leave(bound["worker"].id, _utc_at(THU, 13)) is False

    def test_on_duty_user_ids_without_db(self, bound):
        from app.modules.ops import duty_service

        duty_service.create_shifts(bound["db"], dates=[SAT.isoformat()], user_ids=[bound["worker"].id], operator=bound["leader"])
        bound["db"].commit()
        result = duty_service.on_duty_user_ids(SAT)
        assert sorted(result) == [bound["worker"].id]
        assert duty_service.on_duty_user_ids(date(2026, 4, 1)) == []

    def test_owner_chain_without_db(self, bound):
        from app.modules.ops import directory_service
        from app.modules.resource.models import Resource, ResourceCategory

        cat = ResourceCategory(name="无会话域")
        bound["db"].add(cat)
        bound["db"].flush()
        res = Resource(ds_id=1, object_name="t_hr_nosession", category_id=cat.id)
        bound["db"].add(res)
        bound["db"].flush()
        bound["db"].commit()
        directory_service.set_owners(
            bound["db"], cat.id, a_user_id=bound["worker"].id, b_user_id=bound["pepe"].id, operator=bound["admin"]
        )
        bound["db"].commit()
        chain = directory_service.owner_chain(res.id, day=SAT)
        assert [item["user_id"] for item in chain if item["layer"] == "category_a"] == [bound["worker"].id]
        assert [item["layer"] for item in chain][0] == "category_a"


class _NoClose:
    """把测试会话包一层，`close()` 变 no-op（SessionLocal 的调用方通常会关连接）。"""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, item):
        return getattr(self._session, item)

    def close(self):  # noqa: D401 - 故意不关闭
        return None


# ================================================================== 10. HTTP 接口
class TestRoutes:
    def test_leaves_crud_via_api(self, api, hr):
        c = api.as_(hr["worker"])
        r = c.post(
            "/api/v1/leaves",
            json={
                "leave_type": "annual",
                "start_date": THU.isoformat(),
                "start_period": "pm",
                "end_date": FRI.isoformat(),
                "end_period": "full",
                "reason": "家里有事",
            },
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["status"] == "pending"
        assert body["daily"][0]["period"] == "pm"

        # 待审角标：组长 1 条，组员 0 条
        assert api.as_(hr["leader"]).get("/api/v1/leaves/pending-count").json()["to_approve"] == 1
        assert api.as_(hr["pepe"]).get("/api/v1/leaves/pending-count").json()["to_approve"] == 0

        # 列表：组长能看到组员的单子；无关组员看不到（数据范围 SELF）
        assert api.as_(hr["leader"]).get("/api/v1/leaves").json()["total"] == 1
        assert api.as_(hr["sibling"]).get("/api/v1/leaves").json()["total"] == 0

        # 驳回要求理由
        assert api.as_(hr["leader"]).post(f"/api/v1/leaves/{body['id']}/reject", json={}).status_code == 422
        ok = api.as_(hr["leader"]).post(f"/api/v1/leaves/{body['id']}/approve")
        assert ok.status_code == 200, ok.text
        assert ok.json()["status"] == "approved"

    def test_leave_overlap_conflict_via_api(self, api, hr):
        c = api.as_(hr["worker"])
        payload = {"start_date": THU.isoformat(), "start_period": "full", "end_date": THU.isoformat(), "end_period": "full"}
        assert c.post("/api/v1/leaves", json=payload).status_code == 201
        r = c.post("/api/v1/leaves", json={**payload, "start_period": "am", "end_period": "am"})
        assert r.status_code == 409
        assert r.json()["code"] == "LEAVE_OVERLAP"

    def test_cannot_apply_for_others(self, api, hr):
        c = api.as_(hr["worker"])
        r = c.post(
            "/api/v1/leaves",
            json={"user_id": hr["pepe"].id, "start_date": THU.isoformat(), "start_period": "full", "end_date": THU.isoformat()},
        )
        assert r.status_code == 403

    def test_static_pending_count_not_shadowed(self, api, hr):
        """回归：`/leaves/pending-count` 不能被 `/leaves/{id}` 抢走（AGENTS.md §1）。"""
        api.as_(hr["leader"])
        r = api.c.get("/api/v1/leaves/pending-count")
        assert r.status_code == 200 and "to_approve" in r.json()

    def test_duty_routes(self, api, hr):
        _approve(hr, _leave(hr, hr["worker"], SAT, SAT, sp="full"))
        c = api.as_(hr["leader"])
        r = c.post("/api/v1/duty-shifts", json={"dates": [SAT.isoformat()], "user_ids": [hr["worker"].id], "note": "周末巡检"})
        assert r.status_code == 201, r.text
        assert r.json()["created"] == 1
        assert r.json()["has_warning"] is True
        dup = c.post("/api/v1/duty-shifts", json={"dates": [SAT.isoformat()], "user_ids": [hr["worker"].id]})
        assert dup.status_code == 409 and dup.json()["code"] == "DUTY_CONFLICT"

        listing = c.get("/api/v1/duty-shifts", params={"from": SAT.isoformat(), "to": SAT.isoformat()}).json()
        assert listing["total"] == 1
        shift_id = listing["items"][0]["id"]

        fill = c.post(
            "/api/v1/duty-shifts/fill",
            json={"from": NEXT_SAT.isoformat(), "to": NEXT_SAT.isoformat(), "weekdays": [6], "user_ids": [hr["pepe"].id], "interval": 1},
        )
        assert fill.status_code == 201 and fill.json()["created"] == 1
        assert c.delete(f"/api/v1/duty-shifts/{shift_id}").status_code == 200

    def test_operator_cannot_manage_duty(self, api, hr):
        c = api.as_(hr["worker"])
        r = c.post("/api/v1/duty-shifts", json={"dates": [SAT.isoformat()], "user_ids": [hr["worker"].id]})
        assert r.status_code == 403

    def test_directory_routes(self, api, hr):
        c = api.as_(hr["worker"])
        body = c.get("/api/v1/directory", params={"keyword": "138"}).json()
        phones = {item["phone"] for item in body["items"]}
        assert "13800000003" in phones
        assert all(item.get("display_name") != "离职账号" for item in body["items"])
        panel = c.get("/api/v1/directory/on-duty", params={"date": SAT.isoformat()}).json()
        assert panel["date"] == SAT.isoformat()
        # 不提供导出：任何导出路径都不应存在
        assert c.get("/api/v1/directory/export").status_code in (404, 405)

    def test_category_owner_routes(self, api, hr):
        from app.modules.resource.models import ResourceCategory

        cat = ResourceCategory(name="接口域")
        hr["db"].add(cat)
        hr["db"].flush()
        hr["db"].commit()
        c = api.as_(hr["admin"])
        bad = c.put(f"/api/v1/categories/{cat.id}/owners", json={"a_user_id": hr["worker"].id, "b_user_id": hr["worker"].id})
        assert bad.status_code == 422 and bad.json()["code"] == "CATEGORY_OWNER_INVALID"
        good = c.put(f"/api/v1/categories/{cat.id}/owners", json={"a_user_id": hr["worker"].id, "b_user_id": hr["pepe"].id})
        assert good.status_code == 200, good.text
        assert good.json()["complete"] is True
        got = c.get(f"/api/v1/categories/{cat.id}/owners").json()
        assert got["a"]["user_id"] == hr["worker"].id and got["b"]["user_id"] == hr["pepe"].id
