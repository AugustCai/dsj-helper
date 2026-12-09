"""工作台演示数据（**仅开发库 `dsj_helper`**）：让重设计后的工作台各块都能看到真实形态。

为什么直接用 ORM 写库，而不是调接口
------------------------------------
接口会拦住"非法状态流转"（比如把单子直接置 `resolved` 而不写提交记录）、
还会给每一步发通知 —— 造演示数据时这些都是噪音。本脚本只写**最终态**，
不发通知、不写处理记录，专供界面联调与截图。

数据范围与安全性
----------------
- **只写 `dsj_helper`**：入口先过 `dbguard.assert_owned_database()`，连错库直接退出（§2.1.1 事故后强制）；
- **全部带 `DEMO-` 前缀**：任务单号 `DEMO-...`、标题前缀 `[演示]`、专项 `DEMO-...`、
  预警 `DEMO-...`、资源 `demo_` —— 清理脚本靠它精确删除，不会误伤真实数据；
- **幂等**：先调 `scripts/demo_data_cleanup.py` 的逻辑清掉上一批再重建（`--reset` 默认开启）；
- 时间用相对现在的偏移，**每次重跑都会自动保持"今天有到期/超期"的效果**。

用法
----
    cd backend
    python -m scripts.seed_home_demo            # 建演示数据（先清旧的）
    python -m scripts.seed_home_demo --keep     # 不清理，只追加
    python -m scripts.home_demo_cleanup         # 只清理

⚠️ **生产环境禁止执行**：脚本对 `APP_ENV=prod` 直接拒绝。
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta

from sqlalchemy import select

from app.core.timeutil import now_utc

DEMO_TASK_PREFIX = "DEMO-TSK-"
DEMO_TITLE_PREFIX = "[演示]"
DEMO_PROJECT_CODE_PREFIX = "DEMO-SP-"
DEMO_ALERT_PREFIX = "DEMO-ALT-"
DEMO_DS_NAME = "演示数据源"
DEMO_RESOURCE_PREFIX = "demo_"


def _guard() -> None:
    """生产环境拒绝执行 + 库名守卫。"""
    from app.core.config import settings
    from app.core.dbguard import assert_owned_database

    if str(getattr(settings, "APP_ENV", "")).lower() in ("prod", "production"):
        raise SystemExit("[ABORT] 生产环境禁止写入演示数据")
    assert_owned_database(settings.DB_NAME or "", operation="演示数据写入")


def _ensure_datasource(db) -> int:
    """演示资源需要一个「数据源」父行（`resource.ds_id` NOT NULL）。"""
    from app.modules.datasource.models import Datasource

    row = db.execute(select(Datasource).where(Datasource.name == DEMO_DS_NAME)).scalars().first()
    if row is not None:
        return int(row.id)
    row = Datasource(
        name=DEMO_DS_NAME,
        # 字段名以 models.Datasource 为准：`type`（不是 db_type）/ `database_name`（不是 database）
        type="mysql",
        host="127.0.0.1",
        port=3306,
        username="demo",
        password_enc=None,
        database_name="demo_db",
        description="工作台演示数据专用，未启用巡检",
        enabled=False,  # 不参与巡检：演示资源只用来撑起看板，不去连真库
    )
    db.add(row)
    db.flush()
    return int(row.id)


def _ensure_category(db) -> int:
    """取一条「数据资源」分类（资源的 `category_id` 可空，但挂上更真实）。"""
    from app.modules.resource.models import ResourceCategory

    row = db.execute(select(ResourceCategory).order_by(ResourceCategory.id.asc())).scalars().first()
    if row is not None:
        return int(row.id)
    row = ResourceCategory(code="demo_cat", name="演示分类")
    db.add(row)
    db.flush()
    return int(row.id)


def _ensure_users(db) -> list[int]:
    from app.modules.user.models import SysUser

    ids = [int(i) for i in db.execute(select(SysUser.id).order_by(SysUser.id.asc())).scalars().all()]
    if not ids:
        raise SystemExit("[ABORT] 库里没有用户，请先 init-db")
    return ids


def _ensure_projects(db, admin_id: int, user_ids: list[int]) -> list[int]:
    """3 个演示专项：1 个长期进行中、1 个有期限（7 天内到期）、1 个已过期。"""
    from app.modules.project.models import Project, ProjectMember

    today = date.today()
    specs = [
        ("数据中台迁移", "ongoing", None, 1),
        ("监管报送改造", "fixed", today + timedelta(days=5), 1),
        ("老库下线专项", "fixed", today - timedelta(days=3), 2),
    ]
    out: list[int] = []
    for idx, (name, dur, end_at, phase_count) in enumerate(specs, start=1):
        code = f"{DEMO_PROJECT_CODE_PREFIX}{today.strftime('%Y%m%d')}-{idx:03d}"
        row = db.execute(select(Project).where(Project.code == code)).scalars().first()
        if row is None:
            row = Project(
                code=code,
                name=f"{DEMO_TITLE_PREFIX}{name}",
                description="工作台专项进展看板的演示专项",
                owner_id=admin_id,
                status="active",
                duration_type=dur,
                start_at=today - timedelta(days=30),
                end_at=end_at,
                created_by=admin_id,
            )
            db.add(row)
            db.flush()
        out.append(int(row.id))
        for uid in user_ids[:3]:
            exists = db.execute(
                select(ProjectMember).where(ProjectMember.project_id == row.id, ProjectMember.user_id == uid)
            ).scalars().first()
            if exists is None:
                db.add(ProjectMember(project_id=row.id, user_id=uid, role="member", status="active"))
    db.flush()
    return out


def _ensure_phases(db, project_ids: list[int], admin_id: int) -> dict[int, list[int]]:
    """给前两个专项建 2 期：一期已达成，二期进行中（工作台只展示未完成的期）。"""
    from app.modules.project.phase_models import ProjectPhase

    out: dict[int, list[int]] = {}
    today = date.today()
    for pid in project_ids[:2]:
        out[pid] = []
        for no, (name, status) in enumerate((("一期·摸底", "achieved"), ("二期·实施", "active")), start=1):
            row = db.execute(
                select(ProjectPhase).where(ProjectPhase.project_id == pid, ProjectPhase.phase_no == no)
            ).scalars().first()
            if row is None:
                row = ProjectPhase(
                    project_id=pid,
                    phase_no=no,
                    name=f"{DEMO_TITLE_PREFIX}{name}",
                    status=status,
                    kind="phase",
                    start_at=today - timedelta(days=30 * (3 - no)),
                    end_at=today + timedelta(days=30 * no),
                    created_by=admin_id,
                )
                db.add(row)
                db.flush()
            out[pid].append(int(row.id))
    return out


def _ensure_resources(db, ds_id: int, cat_id: int) -> list[int]:
    """6 个演示资源：5 个正常、1 个 unknown（撑起辅助卡与预警的挂载点）。"""
    from app.modules.resource.models import Resource

    states = ["normal"] * 5 + ["unknown"]
    out: list[int] = []
    for i, state in enumerate(states, start=1):
        name = f"{DEMO_RESOURCE_PREFIX}table_{i:02d}"
        row = db.execute(select(Resource).where(Resource.object_name == name)).scalars().first()
        if row is None:
            row = Resource(
                ds_id=ds_id,
                object_name=name,
                display_name=f"{DEMO_TITLE_PREFIX}演示表 {i:02d}",
                category_id=cat_id,
                object_type="TABLE",
                update_mode="A" if i % 2 else "B",
                resource_level="important" if i <= 2 else "normal",
                state=state,
            )
            db.add(row)
            db.flush()
        out.append(int(row.id))
    return out


def _ensure_alerts(db, resource_ids: list[int]) -> int:
    """预警：3 条 P1 未闭环 + 2 条 P2 + 近 7 天若干历史单（撑起趋势小图）。"""
    from app.modules.alert.models import Alert

    now = now_utc()
    plan = [
        # (severity, category, status, 发生在几小时前)
        ("P1", "NO_UPDATE", "open", 2),
        ("P1", "VOLUME_ABNORMAL", "open", 5),
        ("P1", "CHECK_FAILED", "acknowledged", 9),
        ("P2", "NO_UPDATE", "open", 26),
        ("P2", "VOLUME_ABNORMAL", "tasked", 30),
        ("P2", "NO_UPDATE", "closed", 20),
        ("P3", "NO_UPDATE", "closed", 44),
        ("P3", "VOLUME_ABNORMAL", "closed", 52),
        ("P2", "NO_UPDATE", "closed", 68),
        ("P3", "CHECK_FAILED", "closed", 90),
        ("P2", "NO_UPDATE", "closed", 110),
        ("P3", "VOLUME_ABNORMAL", "closed", 130),
    ]
    created = 0
    for i, (sev, cat, status, hours_ago) in enumerate(plan, start=1):
        no = f"{DEMO_ALERT_PREFIX}{i:04d}"
        if db.execute(select(Alert.id).where(Alert.alert_no == no)).scalars().first():
            continue
        fired = now - timedelta(hours=hours_ago)
        db.add(
            Alert(
                alert_no=no,
                resource_id=resource_ids[(i - 1) % len(resource_ids)],
                category=cat,
                severity=sev,
                title=f"{DEMO_TITLE_PREFIX}{cat} 预警 {i}",
                message="演示数据：用于工作台预警摘要与趋势图",
                dedup_key=f"demo:{no}",
                status=status,
                first_fired_at=fired,
                last_fired_at=fired,
                fire_count=1,
            )
        )
        created += 1
    db.flush()
    return created


def _ensure_tasks(db, admin_id: int, user_ids: list[int], project_ids: list[int],
                  phases: dict[int, list[int]]) -> int:
    """批量任务：覆盖 7 态 × P1/P2/P3，含超期、今日到期、被打回、挂专项/期。"""
    from app.modules.task.models import (
        TASK_STATUS_ASSIGNED,
        TASK_STATUS_CLOSED,
        TASK_STATUS_PENDING_RECEIVE,
        TASK_STATUS_PROCESSING,
        TASK_STATUS_RECEIVED,
        TASK_STATUS_RESOLVED,
        Task,
        TaskCategory,
        TaskSubtask,
    )

    cats = db.execute(select(TaskCategory.id, TaskCategory.code)).all()
    ops_cats = [int(cid) for cid, code in cats if not code.startswith("project_")]
    if not ops_cats:
        raise SystemExit("[ABORT] 没有任何运维分类，请先 init-db")

    now = now_utc()
    today = date.today()
    owner = admin_id
    other = user_ids[1] if len(user_ids) > 1 else admin_id

    # (status, priority, 截止偏移天数, 标题, 是否打回, 挂专项序号 or None)
    plan: list[tuple[str, str, int | None, str, int, int | None]] = [
        ("pending_receive", "P2", 2, "待接收：业务方反馈报表缺数", 0, None),
        ("pending_receive", "P1", 0, "待接收：核心交易表数据中断", 0, None),
        ("received", "P2", 3, "已接收：ods_order 同步延迟", 0, None),
        ("received", "P3", 5, "已接收：日志表分区待清理", 0, None),
        ("assigned", "P1", -2, "已派发：用户画像表超期未更新", 0, None),
        ("assigned", "P2", -1, "已派发：维度表字段缺失（已超期）", 1, None),
        ("assigned", "P2", 0, "已派发：今日到期，数仓汇总任务", 0, None),
        ("assigned", "P3", 4, "已派发：数据字典更新", 0, None),
        ("processing", "P1", -3, "处理中：实时链路堆积（已超期）", 2, None),
        ("processing", "P2", 0, "处理中：今日到期的权限申请", 0, None),
        ("processing", "P3", 6, "处理中：慢查询治理", 0, None),
        ("resolved", "P2", 1, "待确认：已修复，等接收人确认", 0, None),
        ("resolved", "P1", 0, "待确认：紧急修复待复核", 0, None),
        ("closed", "P2", -5, "已关闭：上周数据口径不一致", 0, None),
        ("closed", "P3", -10, "已关闭：月度巡检报告归档", 0, None),
        ("closed", "P2", -12, "已关闭：临时取数需求", 0, None),
    ]
    # 专项任务：挂到前两个专项（含期）
    project_plans = [
        ("processing", "P2", 10, "专项：迁移方案评审", 0, 0, 0),
        ("assigned", "P2", 7, "专项：存量表盘点", 0, 0, 1),
        ("closed", "P2", -3, "专项：一期验收材料", 0, 0, 0),
        ("processing", "P1", -1, "专项：报送口径确认（已超期）", 0, 1, 0),
        ("open", "P2", 14, "专项：改造排期", 0, 1, 1),
    ]

    created = 0
    seq = 0

    def add_task(**kw):
        nonlocal seq, created
        seq += 1
        no = f"{DEMO_TASK_PREFIX}{today.strftime('%Y%m%d')}-{seq:04d}"
        if db.execute(select(Task.id).where(Task.task_no == no)).scalars().first():
            return None
        row = Task(**kw)
        db.add(row)
        db.flush()
        created += 1
        return row

    for i, (status, prio, due_off, title, rejected, _p) in enumerate(plan):
        due = None if due_off is None else datetime.combine(today + timedelta(days=due_off), datetime.max.time()).replace(microsecond=0)
        add_task(
            task_no=f"{DEMO_TASK_PREFIX}{today.strftime('%Y%m%d')}-{seq + 1:04d}",
            title=f"{DEMO_TITLE_PREFIX}{title}",
            status=status,
            priority=prio,
            category_id=ops_cats[i % len(ops_cats)],
            task_type="ops",
            source="manual",
            content_md="演示数据：工作台任务大卡与状态漏斗",
            owner_id=owner,
            received_by=owner if status != TASK_STATUS_PENDING_RECEIVE else None,
            assignee_id=other if status in (TASK_STATUS_ASSIGNED, TASK_STATUS_PROCESSING) else None,
            reporter_name="业务方·演示",
            due_at=due,
            rejected_count=rejected,
            created_by=owner,
            closed_at=now - timedelta(days=2) if status == TASK_STATUS_CLOSED else None,
            confirmed_at=now - timedelta(days=2) if status == TASK_STATUS_CLOSED else None,
            submitted_at=now - timedelta(days=1) if status == TASK_STATUS_RESOLVED else None,
            created_at=now - timedelta(days=6),
            updated_at=now - timedelta(hours=i),
        )

    # 专项任务
    for status, prio, due_off, title, rejected, pidx, phidx in project_plans:
        pid = project_ids[pidx]
        phase_ids = phases.get(pid) or []
        due = datetime.combine(today + timedelta(days=due_off), datetime.max.time()).replace(microsecond=0)
        add_task(
            task_no=f"{DEMO_TASK_PREFIX}{today.strftime('%Y%m%d')}-{seq + 1:04d}",
            title=f"{DEMO_TITLE_PREFIX}{title}",
            status=status,
            priority=prio,
            category_id=int(cats[-1][0]) if cats else ops_cats[0],
            task_type="project",
            source="manual",
            content_md="演示数据：专项任务",
            owner_id=owner,
            received_by=owner,
            reporter_name="专项负责人·演示",
            due_at=due,
            project_id=pid,
            task_phase_id=phase_ids[phidx] if phidx < len(phase_ids) else None,
            rejected_count=rejected,
            created_by=owner,
            closed_at=now - timedelta(days=3) if status == TASK_STATUS_CLOSED else None,
            created_at=now - timedelta(days=8),
            updated_at=now - timedelta(hours=2),
        )

    # 给几条处理中的单挂实施步骤（让进度条不是清一色 40%）
    demo_tasks = db.execute(
        select(Task).where(Task.task_no.like(f"{DEMO_TASK_PREFIX}%"), Task.status == TASK_STATUS_PROCESSING)
    ).scalars().all()
    for t in demo_tasks[:4]:
        if db.execute(select(TaskSubtask.id).where(TaskSubtask.task_id == t.id)).scalars().first():
            continue
        for k, st in enumerate(("done", "done", "doing", "todo"), start=1):
            db.add(
                TaskSubtask(
                    task_id=t.id,
                    title=f"{DEMO_TITLE_PREFIX}步骤 {k}",
                    status=st,
                    sort=k * 10,
                    source="manual",
                    created_by=owner,
                    finished_at=now if st == "done" else None,
                )
            )
    db.flush()
    return created


def _recalc_phases(db) -> None:
    """期（里程碑）的冗余计数由 phase_service 统一重算，避免脚本自己算一套。"""
    from app.modules.project import phase_service

    try:
        phase_service.recalc_all_phases(db)
        db.flush()
    except Exception as exc:  # noqa: BLE001 - 周版本差异时不影响主数据
        print(f"[WARN] 期计数重算失败（不影响看板主数据）：{exc}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="工作台演示数据（仅开发库）")
    parser.add_argument("--keep", action="store_true", help="不清理旧演示数据，只追加")
    args = parser.parse_args(argv)

    _guard()
    if not args.keep:
        from scripts.home_demo_cleanup import cleanup

        cleanup(verbose=True)

    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        user_ids = _ensure_users(db)
        admin_id = user_ids[0]
        ds_id = _ensure_datasource(db)
        cat_id = _ensure_category(db)
        resources = _ensure_resources(db, ds_id, cat_id)
        projects = _ensure_projects(db, admin_id, user_ids)
        phases = _ensure_phases(db, projects, admin_id)
        alerts = _ensure_alerts(db, resources)
        tasks = _ensure_tasks(db, admin_id, user_ids, projects, phases)
        _recalc_phases(db)
        db.commit()
        print(f"[OK] 演示数据已写入：任务 {tasks} 条 / 预警 {alerts} 条 / 资源 {len(resources)} 个 / 专项 {len(projects)} 个")
        print("     刷新工作台即可看到效果；清理请执行：python -m scripts.home_demo_cleanup")
        return 0
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        print(f"[ERROR] 写入失败，已回滚：{exc}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
