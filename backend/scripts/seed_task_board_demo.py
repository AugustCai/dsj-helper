"""造「任务看板」演示/验证数据（一次性的开发脚本，不进生产）。

目的：验证「承办人口径（C）」能否把多人并行任务里的**非首个实施人**（王五）算进来，
以及「无主清单」（待接收 / 已接收未拆步骤）在实际数据里有多大。

**全部走服务层真实函数**（create_user / create_task / flow_* / subtasks.*），
不直接往表里插 —— 否则协作者、通知、_sync_main_assignees 这些副作用不会发生，
统计出来的数字就不是真实系统会有的数字。

用法（在 backend/ 下）：

    .venv\\Scripts\\python.exe scripts\\seed_task_board_demo.py          # 造数 + 打印统计
    .venv\\Scripts\\python.exe scripts\\seed_task_board_demo.py --clean  # 只清理本脚本造的数据

幂等：账号按 username 复用；任务按标题前缀「[看板演示]」识别，重复跑先清再建。
"""
from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, select  # noqa: E402

from app.core.permissions import CurrentUser  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.core.timeutil import now_utc  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.modules.task import flow, service as task_service, subtasks as sub_service  # noqa: E402
from app.modules.task.models import (  # noqa: E402
    TASK_STATUS_ACTIVE,
    Task,
    TaskMember,
    TaskProgress,
    TaskSubtask,
)
from app.modules.user.models import SysOrganization, SysRole, SysUser, SysUserRole  # noqa: E402
from app.modules.user.service import create_user  # noqa: E402
from app.modules.user.schemas import UserCreateIn  # noqa: E402

PREFIX = "[看板演示]"
PASSWORD = "Demo@12345"  # 仅开发环境账号

# 账号规划：一个组长 + 四个运维（覆盖「多人并行 / 只做中间步骤 / 独立整单」三种形态）
USERS: list[dict] = [
    {"username": "tb_leader", "display_name": "张组长", "role": "leader", "org": True},
    {"username": "tb_zhangsan", "display_name": "张三", "role": "operator", "org": True},  # 接单/拆步骤/确认
    {"username": "tb_lisi", "display_name": "李四", "role": "operator", "org": True},      # 只做整单派发给自己的单
    {"username": "tb_wangwu", "display_name": "王五", "role": "operator", "org": True},    # 只做「中间步骤」，最容易漏
    {"username": "tb_zhaoliu", "display_name": "赵六", "role": "operator", "org": True},   # 独立整单 + 超期
]
ORG_NAME = "数据运维组（演示）"


def as_user(user: SysUser) -> CurrentUser:
    """把 ORM 用户包成 CurrentUser（与接口登录后拿到的对象同口径）。

    组长必须带 TEAM 数据范围，否则 scope_clause 会把他当 SELF，看不到组员的单。
    """
    is_admin = bool(user.is_admin)
    scope = "ALL" if is_admin else ("TEAM" if False else "SELF")
    return CurrentUser(
        id=int(user.id),
        username=user.username,
        display_name=user.display_name,
        org_id=user.org_id,
        is_admin=is_admin,
        roles=[],
        permissions=set(),
        data_scope=scope,
    )


def _as_leader(user: SysUser, db) -> CurrentUser:
    cu = as_user(user)
    cu.data_scope = "TEAM"
    cu.permissions = {"task:edit", "task:create"}
    return cu


def _as_staff(user: SysUser) -> CurrentUser:
    cu = as_user(user)
    cu.permissions = {"task:create", "task:edit", "task:receive", "task:assign"}
    return cu


# ---------------------------------------------------------------- 清理
def clean(db) -> dict:
    """删掉本脚本造的任务与账号（账号保留可复用，任务全删）。"""
    ids = db.execute(select(Task.id).where(Task.title.like(f"{PREFIX}%"))).scalars().all()
    if ids:
        db.execute(delete(TaskProgress).where(TaskProgress.task_id.in_(ids)))
        db.execute(delete(TaskSubtask).where(TaskSubtask.task_id.in_(ids)))
        db.execute(delete(TaskMember).where(TaskMember.task_id.in_(ids)))
        db.execute(delete(Task).where(Task.id.in_(ids)))
    db.commit()
    return {"removed_tasks": len(ids)}


# ---------------------------------------------------------------- 账号
def ensure_org(db) -> SysOrganization:
    row = db.execute(select(SysOrganization).where(SysOrganization.name == ORG_NAME)).scalars().first()
    if row is None:
        row = SysOrganization(name=ORG_NAME, parent_id=None, leader_id=None, sort=999, description="任务看板演示数据")
        db.add(row)
        db.flush()
    return row


def ensure_users(db, org: SysOrganization) -> dict[str, SysUser]:
    role_by_code = {r.code: r for r in db.execute(select(SysRole)).scalars().all()}
    out: dict[str, SysUser] = {}
    for spec in USERS:
        user = db.execute(select(SysUser).where(SysUser.username == spec["username"])).scalars().first()
        if user is None:
            user, _pwd = create_user(
                db,
                UserCreateIn(
                    username=spec["username"],
                    display_name=spec["display_name"],
                    org_id=org.id,
                    role_codes=[spec["role"]],
                    password=PASSWORD,
                    # 测试账号不要强制改密，否则每次登录都被弹去改密码
                    must_change_password=False,
                    remark="任务看板演示账号",
                ),
            )
        else:
            user.org_id = org.id
            user.must_change_password = False
            user.password_hash = hash_password(PASSWORD)  # 统一口令，方便反复登录验证
        out[spec["username"]] = user
    # 组长挂到组织上（org.leader_id），通讯录/请假审核用得到
    org.leader_id = out["tb_leader"].id
    db.flush()
    return out


# ---------------------------------------------------------------- 任务
def _new_task(db, actor: CurrentUser, title: str, *, priority="P2", category_id=None, due_days=1, **kw):
    from app.modules.task.models import TaskCategory

    cat = db.get(TaskCategory, category_id) if category_id else db.execute(
        select(TaskCategory).where(TaskCategory.code == "ops_inspection")
    ).scalars().first()
    return task_service.create_task(
        db,
        actor,
        title=f"{PREFIX}{title}",
        priority=priority,
        category_id=cat.id if cat else None,
        due_at=now_utc() + timedelta(days=due_days),
        # 反馈人必填（docs/18 §4.6.1），演示数据用组员名字
        reporter_name=actor.display_name or "演示反馈人",
        reporter_org=ORG_NAME,
        description=kw.pop("description", "演示数据：用于验证任务看板的承办人口径"),
        receive_by_self=kw.pop("receive_by_self", True),
        **kw,
    )


def _set_due(db, task: Task, days: float) -> None:
    """直接改截止时间（造超期/临期样本，服务层没有"改到过去"的入口）。"""
    task.due_at = now_utc() + timedelta(days=days)
    db.flush()


def build(db, users: dict[str, SysUser]) -> dict:
    zs = _as_staff(users["tb_zhangsan"])   # 张三：接收人
    ls = _as_staff(users["tb_lisi"])
    ww = _as_staff(users["tb_wangwu"])
    zl = _as_staff(users["tb_zhaoliu"])

    created: list[int] = []

    # ① 多人并行：张三接收 + 拆 3 步，李四做步骤1、王五做步骤2（**中间步骤**）、李四做步骤3
    t1 = _new_task(db, zs, "订单表 ODS 分区缺数排查", priority="P1", due_days=2)
    db.flush()
    sub_service.create_subtask(db, zs, t1.id, title="定位缺失分区的上下游依赖", assignee_ids=[ls.id])
    s2 = sub_service.create_subtask(db, zs, t1.id, title="补跑缺失分区并校验行数", assignee_ids=[ww.id])
    sub_service.create_subtask(db, zs, t1.id, title="回写结论到巡检记录", assignee_ids=[ls.id])
    # 王五把中间步骤干完（主任务仍在处理中）→ 验证「步骤已全部完成但单没关」
    # 注意：只把王五负责的那一条步骤推到 done，其它两条保持 todo，
    # 这样 #118 就是「王五步骤已完成、整单未关」的典型样本。
    sub_service.update_subtask(db, ww, t1.id, s2["id"], status="doing")
    sub_service.update_subtask(db, ww, t1.id, s2["id"], status="done")
    db.commit()  # 每张单独立提交，避免后一张失败把前面的也回滚掉
    created.append(t1.id)

    # ② 王五只做中间步骤、且该单超期 → 验证「按 assignee_id 统计会漏掉王五」
    t2 = _new_task(db, ls, "用户标签画像维表重跑", priority="P1", due_days=1)
    db.flush()
    sub_service.create_subtask(db, ls, t2.id, title="确认上游画像任务水位", assignee_ids=[zs.id])
    s2b = sub_service.create_subtask(db, ls, t2.id, title="重跑标签维表", assignee_ids=[ww.id])
    sub_service.create_subtask(db, ls, t2.id, title="抽样对比新旧标签分布", assignee_ids=[ls.id])
    sub_service.update_subtask(db, ww, t2.id, s2b["id"], status="doing")
    _set_due(db, t2, -3)  # 已超期 3 天
    db.commit()
    created.append(t2.id)

    # ③ 独立整单：赵六自己接单自己做（无步骤，走 assignee_id 兜底口径）+ 超期 9 天
    t3 = _new_task(db, zl, "Doris 分区 compaction 告警处置", priority="P1", due_days=1, assignee_id=zl.id)
    db.flush()
    _set_due(db, t3, -9)
    db.commit()
    created.append(t3.id)

    # ④ 已接收但**还没拆步骤**（无主清单里的一类）
    t4 = _new_task(db, zs, "冷数据归档策略评审", priority="P3", due_days=5)
    db.flush()
    db.commit()
    created.append(t4.id)

    # ⑤ 代录待认领：没人接（无主清单的大头）
    t5 = _new_task(db, zs, "三方反馈：报表导出超时", priority="P2", due_days=1, receive_by_self=False)
    db.flush()
    db.commit()
    created.append(t5.id)

    # ⑥ 已提交待确认（组长的「待确认滞留」视角）
    t6 = _new_task(db, ls, "血缘解析任务失败重试", priority="P2", due_days=2)
    db.flush()
    sub_service.create_subtask(db, ls, t6.id, title="排查失败根因", assignee_ids=[ls.id])
    # 有步骤时直接开始：先让步骤 doing，主任务自动到 processing
    sub_service.update_subtask(db, ls, t6.id, sub_service.list_subtasks(db, t6.id)[0]["id"], status="doing")
    flow.flow_submit(db, ls, t6.id, summary="已修复解析脚本并重跑成功")
    db.commit()
    created.append(t6.id)

    # ⑦ 已关闭：张三干活、李四确认 → 验证「王五」不在，但张三/李四各有一笔
    t7 = _new_task(db, ls, "指标口径变更同步", priority="P3", due_days=3)
    db.flush()
    sub_service.create_subtask(db, ls, t7.id, title="更新指标字典", assignee_ids=[zs.id])
    sub_service.update_subtask(db, zs, t7.id, sub_service.list_subtasks(db, t7.id)[0]["id"], status="doing")
    # 步骤进入 doing 会自动把主任务推到 processing（_auto_advance_main），无需再 flow_start
    flow.flow_submit(db, zs, t7.id, summary="指标字典已更新")
    flow.flow_confirm(db, ls, t7.id, comment="核对无误")
    db.commit()
    created.append(t7.id)

    # ⑧ 挂起：验证挂起仍在未闭环、但承办人看得见
    t8 = _new_task(db, ww, "上游 SDK 升级联调", priority="P2", due_days=4)
    db.flush()
    sub_service.create_subtask(db, ww, t8.id, title="等厂商提供新版本包", assignee_ids=[ww.id])
    flow.flow_suspend(db, ww, t8.id, reason="等厂商回复，暂缓")
    db.commit()
    created.append(t8.id)

    # ⑨ 王五一个人的多步骤单，全部步骤干完但**单没关**（等他/别人提交）
    #    → 验证承办人表的「步骤已完成但单未关」列：他账上还挂着，但实际已经不欠活了
    t9 = _new_task(db, ww, "慢查询日志采集脚本优化", priority="P2", due_days=2)
    db.flush()
    s9a = sub_service.create_subtask(db, ww, t9.id, title="梳理慢查询日志采集频率", assignee_ids=[ww.id])
    s9b = sub_service.create_subtask(db, ww, t9.id, title="调整采集参数并观察一天", assignee_ids=[ww.id])
    for sid in (s9a["id"], s9b["id"]):
        sub_service.update_subtask(db, ww, t9.id, sid, status="doing")
        sub_service.update_subtask(db, ww, t9.id, sid, status="done")
    db.commit()
    created.append(t9.id)

    db.commit()
    return {"task_ids": created}


# ---------------------------------------------------------------- 统计（C 口径）
HOST_STATUSES = list(TASK_STATUS_ACTIVE)


def host_map(db, tasks: list[Task]) -> dict[int, list[int]]:
    """**承办人**：未取消、未完成步骤的实施人；没步骤时退化为 task.assignee_id。

    - 已取消步骤不算（这活不干了）；
    - 已完成步骤**仍算**（人还挂在推进中），但单独标出「步骤已全部完成」；
    - 无步骤 → assignee_id（如整单派发的单）。
    """
    out: dict[int, list[int]] = {}
    rows = db.execute(select(TaskSubtask).where(TaskSubtask.task_id.in_([t.id for t in tasks]))).scalars().all()
    by_task: dict[int, list[TaskSubtask]] = {}
    for r in rows:
        by_task.setdefault(r.task_id, []).append(r)
    for t in tasks:
        steps = [s for s in by_task.get(t.id, []) if s.status != "canceled"]
        ids: list[int] = []
        for s in steps:
            for u in (s.assignee_ids or ([s.assignee_id] if s.assignee_id else [])):
                if u and int(u) not in ids:
                    ids.append(int(u))
        if not ids and t.assignee_id:
            ids = [int(t.assignee_id)]
        out[t.id] = ids
    return out


def step_done_map(db, tasks: list[Task]) -> dict[int, bool]:
    """该任务的实施步骤是否**全部**完成（用于「干完了但单没关」判断）。"""
    rows = db.execute(select(TaskSubtask).where(TaskSubtask.task_id.in_([t.id for t in tasks]))).scalars().all()
    by_task: dict[int, list[TaskSubtask]] = {}
    for r in rows:
        if r.status != "canceled":
            by_task.setdefault(r.task_id, []).append(r)
    return {t.id: bool(by_task.get(t.id)) and all(s.status == "done" for s in by_task.get(t.id, [])) for t in tasks}


def report(db) -> dict:
    now = now_utc()
    tasks = db.execute(select(Task).where(Task.title.like(f"{PREFIX}%"))).scalars().all()
    names = {u.id: u.display_name for u in db.execute(select(SysUser)).scalars().all()}
    hm = host_map(db, tasks)
    dm = step_done_map(db, tasks)
    has_steps = {r.task_id for r in db.execute(select(TaskSubtask)).scalars().all()}

    active = [t for t in tasks if t.status in HOST_STATUSES]
    overdue = lambda t: t.due_at is not None and t.due_at < now  # noqa: E731

    # ---- ① 承办人矩阵
    host_rows: dict[int, dict] = {}
    for t in active:
        for u in hm.get(t.id, []):
            r = host_rows.setdefault(u, {"doing": 0, "overdue": 0, "step_done": 0})
            r["doing"] += 1
            if overdue(t):
                r["overdue"] += 1
            if dm.get(t.id):
                r["step_done"] += 1
    # ---- ② 决策人矩阵（received_by，空则 created_by）
    dec_rows: dict[int, dict] = {}
    for t in active:
        u = t.received_by or t.created_by
        if not u:
            continue
        r = dec_rows.setdefault(u, {"doing": 0, "overdue": 0, "resolved": 0})
        r["doing"] += 1
        if overdue(t):
            r["overdue"] += 1
        if t.status == "resolved":
            r["resolved"] += 1
    # ---- ③ 无主清单
    orphan = {
        "pending_receive": [t for t in active if t.status == "pending_receive"],
        "received_no_steps": [t for t in active if t.status != "pending_receive" and t.id not in has_steps],
        "no_host": [t for t in active if not hm.get(t.id)],
    }
    return {
        "names": names,
        "tasks": tasks,
        "active": active,
        "host_rows": host_rows,
        "dec_rows": dec_rows,
        "orphan": orphan,
        "host_map": hm,
        "step_done": dm,
        "overdue": overdue,
    }


def _status_label(s: str) -> str:
    return {
        "pending_receive": "待接收", "received": "已接收", "assigned": "已派发",
        "processing": "处理中", "resolved": "待确认", "closed": "已关闭", "suspended": "已挂起",
    }.get(s, s)


def print_report(rep: dict) -> None:
    names, active, overdue = rep["names"], rep["active"], rep["overdue"]
    print()
    print("=" * 78)
    print(f"统计范围：本脚本造的 {len(rep['tasks'])} 张单（未闭环 {len(active)} 张）")
    print("=" * 78)

    print("\n【① 承办人矩阵】（步骤实施人；无步骤退化为 assignee_id）")
    print(f"{'成员':<10}{'在手':>4}{'超期':>6}{'其中步骤全完成但单未关':>14}")
    for uid, r in sorted(rep["host_rows"].items(), key=lambda x: -x[1]["doing"]):
        print(f"{names.get(uid, uid):<10}{r['doing']:>4}{r['overdue']:>6}{r['step_done']:>14}")

    print("\n【② 决策人矩阵】（责任人/接收人）")
    print(f"{'成员':<10}{'在手':>4}{'超期':>6}{'待确认':>6}")
    for uid, r in sorted(rep["dec_rows"].items(), key=lambda x: -x[1]["doing"]):
        print(f"{names.get(uid, uid):<10}{r['doing']:>4}{r['overdue']:>6}{r['resolved']:>6}")

    o = rep["orphan"]
    print("\n【③ 无主清单】")
    print(f"  待接收（没人认领）      : {len(o['pending_receive'])} 张")
    print(f"  已接收/派发但没拆步骤    : {len(o['received_no_steps'])} 张")
    print(f"  算不出承办人的          : {len(o['no_host'])} 张")

    print("\n【明细：每张未闭环单的承办人】")
    for t in active:
        hosts = ",".join(names.get(u, str(u)) for u in rep["host_map"].get(t.id, [])) or "—(无主)"
        flag = " ⏰超期" if overdue(t) else ""
        dd = " ✔步骤已完成" if rep["step_done"].get(t.id) else ""
        print(f"  #{t.id:<3} {_status_label(t.status):<6} 承办={hosts:<18} 决策={names.get(t.received_by or t.created_by, '-'):<6}{flag}{dd}  {t.title[len(PREFIX):]}")

    # ---- 关键对比：只看 assignee_id 会漏谁
    print("\n【关键对比：只按 task.assignee_id 统计 vs 承办人口径】")
    only_assignee: dict[int, int] = {}
    for t in active:
        if t.assignee_id:
            only_assignee[int(t.assignee_id)] = only_assignee.get(int(t.assignee_id), 0) + 1
    allu = set(only_assignee) | set(rep["host_rows"])
    for uid in sorted(allu, key=lambda u: names.get(u, "")):
        a = only_assignee.get(uid, 0)
        c = rep["host_rows"].get(uid, {}).get("doing", 0)
        mark = "   <-- 只看 assignee_id 会漏" if c > a else ""
        print(f"  {names.get(uid, uid):<8} 只看assignee_id={a:<3} 承办人口径={c:<3}{mark}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clean", action="store_true", help="只清理本脚本造的任务")
    args = ap.parse_args()

    db = SessionLocal()
    try:
        cleaned = clean(db)
        if cleaned["removed_tasks"]:
            print(f"已清理上次造的 {cleaned['removed_tasks']} 张演示任务")
        if args.clean:
            return 0

        org = ensure_org(db)
        users = ensure_users(db, org)
        db.commit()
        print(f"组织：{org.name}(id={org.id})；账号：")
        for spec in USERS:
            u = users[spec["username"]]
            print(f"  {u.username:<14} {u.display_name:<6} 角色={spec['role']:<9} id={u.id}  口令={PASSWORD}")

        out = build(db, users)
        print(f"\n已造 {len(out['task_ids'])} 张任务：{out['task_ids']}")
        print_report(report(db))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
