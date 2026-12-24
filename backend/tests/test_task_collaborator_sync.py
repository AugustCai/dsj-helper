"""子任务实施人 ↔ 主任务协作者的**双向同步**（第 16 轮）。

背景（用户原话）：「既然目前协作者就是子任务的被指派这【干活的人】，那是不是不需要
"编辑协作人"功能了？我修改子任务就能直接修改协作人？」

结论是**不能直接删**，但必须把"只增不减"改成双向同步。本文件守这些契约：

1. **指派 → 自动成为协作者**（原有行为，保留）
2. **改派 → 旧实施人自动移出协作者**（本轮新增；旧实现只增不减，改派后旧人仍能看到任务、
   仍收全部通知，且界面无处可移除）
3. **删步骤 → 该步骤的实施人自动释放**（不再担任任何步骤时移出）
4. **流程身份永不被同步移除**：主责人 / 创建人 / 责任人（接收人）/ 反馈人 / **人工派发的处理人**
5. **人工派发优先**：`flow_assign` 派的处理人不会被子任务改写成别人
   （旧实现注释写"人工派发优先"但代码没做到，实测会把人工派发静默冲掉）
6. **系统自动流转不算人工派发**：`_auto_advance_main` 会写 `action='assign'` 的活动但带 `auto=True`，
   不排除它会导致"只要建过子任务就永远被判为人工派发过"（实测踩到）
"""
from __future__ import annotations

from tests.test_b3_sample import api_ok, b3  # noqa: F401  - fixture

BASE = "/api/v1"


# ====================================================================== 工具
def _create(ctx, title="同步测试", who="alice"):
    body = {
        "task_type": "ops",
        "title": title,
        "reporter_name": "张伟",
        "description": "x",
        "category_id": ctx.categories["ops_other"],
    }
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers(who)), 201)


def _sub(ctx, tid, assignee_ids, title="步骤一", who="alice"):
    return api_ok(
        ctx.client().post(
            f"{BASE}/tasks/{tid}/subtasks", json={"title": title, "assignee_ids": assignee_ids}, headers=ctx.headers(who)
        ),
        201,
    )


def _collab_ids(ctx, tid, who="alice") -> set[int]:
    """当前协作者 id 集合（`members_detail.collaborators`）。"""
    d = api_ok(ctx.client().get(f"{BASE}/tasks/{tid}", headers=ctx.headers(who)))
    return {int(m["user_id"]) for m in d["members_detail"]["collaborators"]}


def _detail(ctx, tid, who="alice"):
    return api_ok(ctx.client().get(f"{BASE}/tasks/{tid}", headers=ctx.headers(who)))


def _patch_sub(ctx, tid, sid, payload, who="alice"):
    return api_ok(ctx.client().patch(f"{BASE}/tasks/{tid}/subtasks/{sid}", json=payload, headers=ctx.headers(who)))


# ====================================================================== 1. 基础：指派加人
def test_assign_adds_assignee_as_collaborator(b3):
    """指派实施人 → 自动进协作者（这是原有的、要保留的行为）。"""
    tid = _create(b3)["id"]
    bob = b3.users["bob"]["id"]
    _sub(b3, tid, [bob])
    assert bob in _collab_ids(b3, tid)


def test_multi_assignee_all_become_collaborators(b3):
    """多实施人时每个人都要成为协作者。"""
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    _sub(b3, tid, [bob, admin])
    ids = _collab_ids(b3, tid)
    assert {bob, admin} <= ids


# ====================================================================== 2. 改派 → 移除旧人（本轮核心）
def test_reassign_removes_old_assignee_from_collaborators(b3):
    """**改派后，不再担任任何步骤的旧实施人必须移出协作者**（旧实现只增不减）。"""
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    sub = _sub(b3, tid, [bob])
    assert bob in _collab_ids(b3, tid)

    _patch_sub(b3, tid, sub["id"], {"assignee_ids": [admin]})

    ids = _collab_ids(b3, tid)
    assert admin in ids, "新实施人应成为协作者"
    assert bob not in ids, "被改派掉的旧实施人必须移出协作者（否则仍能看单、仍收通知）"


def test_reassign_keeps_person_still_on_other_step(b3):
    """旧人若仍担任**其他步骤**的实施人，则**不能**被移除。"""
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    s1 = _sub(b3, tid, [bob], title="步骤一")
    _sub(b3, tid, [bob], title="步骤二")  # bob 还在这一步上

    _patch_sub(b3, tid, s1["id"], {"assignee_ids": [admin]})

    ids = _collab_ids(b3, tid)
    assert bob in ids, "bob 仍是步骤二的实施人，不能被移除"
    assert admin in ids


def test_reassign_records_activity(b3):
    """自动移出协作者要留活动记录（可追溯"谁什么时候被移出的"）。"""
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    sub = _sub(b3, tid, [bob])
    _patch_sub(b3, tid, sub["id"], {"assignee_ids": [admin]})

    acts = [a for a in _detail(b3, tid)["activity"] if a.get("action") == "member"]
    assert any((a.get("detail") or {}).get("action") == "unassign_sync" for a in acts), acts


# ====================================================================== 3. 删步骤 → 释放
def test_delete_subtask_releases_assignee(b3):
    """删掉步骤后，该步骤的实施人不再担任任何步骤 → 移出协作者。"""
    tid = _create(b3)["id"]
    bob = b3.users["bob"]["id"]
    sub = _sub(b3, tid, [bob])
    assert bob in _collab_ids(b3, tid)

    api_ok(b3.client().delete(f"{BASE}/tasks/{tid}/subtasks/{sub['id']}", headers=b3.headers("alice")))
    assert bob not in _collab_ids(b3, tid)


def test_clear_all_assignees_releases_all(b3):
    """把所有人从步骤上撤下（assignee_ids=[]）→ 全部释放。"""
    tid = _create(b3)["id"]
    bob = b3.users["bob"]["id"]
    sub = _sub(b3, tid, [bob])
    _patch_sub(b3, tid, sub["id"], {"assignee_ids": []})
    assert bob not in _collab_ids(b3, tid)


# ====================================================================== 4. 流程身份永不移除
def test_hard_identities_never_removed(b3):
    """创建人 / 责任人 / 主责人 即使不是任何步骤的实施人，也**永不**被同步移除。"""
    tid = _create(b3)["id"]  # alice 建单 → created_by + owner + received_by 都是 alice
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    sub = _sub(b3, tid, [bob])
    _patch_sub(b3, tid, sub["id"], {"assignee_ids": [admin]})

    ids = _collab_ids(b3, tid)
    assert b3.users["alice"]["id"] in ids, "创建人/责任人不能被同步逻辑移除"


def test_owner_role_member_never_removed(b3):
    """`task_member.role='owner'` 的成员永不被移除（同步只处理 collaborator 角色）。"""
    tid = _create(b3)["id"]
    d = _detail(b3, tid)
    owner_id = d["owner_id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    sub = _sub(b3, tid, [bob])
    _patch_sub(b3, tid, sub["id"], {"assignee_ids": [admin]})
    assert owner_id in _collab_ids(b3, tid)


# ====================================================================== 5. 人工派发优先
def test_manual_assign_not_overridden_by_subtask(b3):
    """`flow_assign` 派的处理人，不能被子任务的实施人覆盖（旧实现会让它静默变成别人）。"""
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]

    # received → assigned，人工派给 admin
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/assign", json={"assignee_id": admin}, headers=b3.headers("alice")))
    assert _detail(b3, tid)["assignee_id"] == admin

    # 再给 bob 派一个步骤：主任务处理人必须仍是 admin
    _sub(b3, tid, [bob])
    d = _detail(b3, tid)
    assert d["assignee_id"] == admin, f"人工派发的处理人被覆盖成了 {d['assignee_id']}"


def test_manual_assignee_stays_collaborator(b3):
    """人工派的处理人即使不是任何步骤的实施人，也保留协作者身份。"""
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    api_ok(b3.client().post(f"{BASE}/tasks/{tid}/assign", json={"assignee_id": admin}, headers=b3.headers("alice")))
    _sub(b3, tid, [bob])
    assert admin in _collab_ids(b3, tid)


def test_no_manual_assign_follows_subtask(b3):
    """没有人工派发时，主任务处理人正常跟随子任务（不能被"人工派发"逻辑锁死）。"""
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    sub = _sub(b3, tid, [bob, admin])
    assert _detail(b3, tid)["assignee_id"] == bob, "无人工派发 → 取第一个实施人"

    _patch_sub(b3, tid, sub["id"], {"assignee_ids": [admin]})
    assert _detail(b3, tid)["assignee_id"] == admin, "改派后主任务处理人应跟随"


def test_auto_advance_not_treated_as_manual_assign(b3):
    """**回归**：`_auto_advance_main` 写的 `action='assign'` 活动带 `auto=True`，
    不能被当成"人工派发过"，否则建过子任务后处理人就再也不跟随了（实测踩到）。"""
    from app.modules.task.subtasks import _has_manual_assign

    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    # 建子任务会触发 _auto_advance_main（received → assigned），activity 里出现 auto 的 assign
    sub = _sub(b3, tid, [bob])
    db = b3.fresh()
    try:
        assert _has_manual_assign(db, tid) is False, "系统自动流转不应被判为人工派发"
    finally:
        db.close()

    # 因此改派仍然生效
    _patch_sub(b3, tid, sub["id"], {"assignee_ids": [admin]})
    assert _detail(b3, tid)["assignee_id"] == admin


# ====================================================================== 7. 来源标注（前端据此区分）
def test_collaborator_marks_from_subtask(b3):
    """`members_detail.collaborators[].from_subtask`：步骤派生的为 True、手动加的为 False。

    前端据此标「来自步骤指派」并**禁用移除**（手动删掉也会在下次改步骤时被自动加回来）。
    """
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    _sub(b3, tid, [bob])  # bob 来自步骤指派
    api_ok(  # admin 手动加为协作者
        b3.client().put(f"{BASE}/tasks/{tid}/members", json={"user_ids": [bob, admin]}, headers=b3.headers("alice"))
    )

    d = _detail(b3, tid)
    by_id = {int(m["user_id"]): m for m in d["members_detail"]["collaborators"]}
    assert by_id[bob]["from_subtask"] is True, "被指派步骤的人应标记为来自步骤"
    assert by_id[admin]["from_subtask"] is False, "手动加的协作者不应标记为来自步骤"


def test_manual_add_then_subtask_assign_flips_flag(b3):
    """先手动加、后被派步骤 → `from_subtask` 变为 True。"""
    tid = _create(b3)["id"]
    bob = b3.users["bob"]["id"]
    api_ok(b3.client().put(f"{BASE}/tasks/{tid}/members", json={"user_ids": [bob]}, headers=b3.headers("alice")))
    d = _detail(b3, tid)
    flags = {int(m["user_id"]): m["from_subtask"] for m in d["members_detail"]["collaborators"]}
    assert flags.get(bob) is False

    _sub(b3, tid, [bob])
    d2 = _detail(b3, tid)
    flags2 = {int(m["user_id"]): m["from_subtask"] for m in d2["members_detail"]["collaborators"]}
    assert flags2.get(bob) is True
# ====================================================================== 6. 可见性：被移出者真的看不到了
def test_removed_collaborator_cannot_see_task(b3):
    """被移出协作者的人**真的**看不到这张单了（否则"移除"只是界面上的假象）。"""
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    sub = _sub(b3, tid, [bob])

    # bob 是协作者 → 能看
    assert b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("bob")).status_code == 200

    _patch_sub(b3, tid, sub["id"], {"assignee_ids": [admin]})

    # bob 已不是协作者、也不是流程身份 → 404（不可见）
    resp = b3.client().get(f"{BASE}/tasks/{tid}", headers=b3.headers("bob"))
    assert resp.status_code == 404, resp.text


def test_removed_collaborator_stops_receiving_notifications(b3):
    """被移出后不再收到这张单的通知（否则"移除"只挡了界面，没挡消息）。"""
    from sqlalchemy import select

    from app.modules.alert.models import NotifyLog

    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    sub = _sub(b3, tid, [bob])
    _patch_sub(b3, tid, sub["id"], {"assignee_ids": [admin]})

    # 之后再加一条处理记录 → 不应通知 bob
    api_ok(
        b3.client().post(f"{BASE}/tasks/{tid}/progress", json={"content": "进展"}, headers=b3.headers("alice"))
    )
    db = b3.fresh()
    try:
        logs = list(
            db.execute(
                select(NotifyLog).where(NotifyLog.biz_type == "task", NotifyLog.biz_id == tid)
            ).scalars().all()
        )
    finally:
        db.close()
    # 只检查"移除之后"的记录：取最后一条通知的时间点之后的，简化做法是断言
    # "新进展"这条通知没有发给 bob
    recent = [r for r in logs if "进展" in (r.title or "") or "新进展" in (r.title or "")]
    assert all(r.recipient_id != bob for r in recent), [r.recipient_id for r in recent]


# ====================================================================== 8. 编辑协作人不得误删步骤派生的协作者（回归）
def test_set_members_add_new_keeps_subtask_derived_collaborator(b3):
    """**回归**：在「编辑协作人」里只添加一个新人，不能把原有「来自步骤指派」的协作人删掉。

    旧实现：前端保存时只回传「手动列表 + 新增」，后端 `set_members` 按整表差集删除
    未出现的人（只保留主责人），于是 `from_subtask` 的协作者被一并清掉。
    """
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    _sub(b3, tid, [bob])  # bob 由步骤指派派生

    # 模拟旧前端只传「新增的 admin」，不带 bob
    api_ok(
        b3.client().put(f"{BASE}/tasks/{tid}/members", json={"user_ids": [admin]}, headers=b3.headers("alice"))
    )
    d = _detail(b3, tid)
    by_id = {int(m["user_id"]): m for m in d["members_detail"]["collaborators"]}
    assert bob in by_id and by_id[bob]["from_subtask"] is True, "步骤派生的原有协作者不能被误删"
    assert admin in by_id and by_id[admin]["from_subtask"] is False, "新增的手动协作人应加入"


def test_set_members_empty_keeps_subtask_derived_collaborator(b3):
    """传空列表 / 只传手动子集：步骤派生成员仍保留（主责人同理）。"""
    tid = _create(b3)["id"]
    bob = b3.users["bob"]["id"]
    _sub(b3, tid, [bob])

    api_ok(b3.client().put(f"{BASE}/tasks/{tid}/members", json={"user_ids": []}, headers=b3.headers("alice")))
    ids = _collab_ids(b3, tid)
    assert bob in ids, "步骤派生的协作者只能通过改派步骤移出，不能被编辑协作人清空"


def test_set_members_still_removes_manual_collaborator(b3):
    """回归同时守住原有语义：手动添加的协作人仍可被「编辑协作者」移除。"""
    tid = _create(b3)["id"]
    bob, admin = b3.users["bob"]["id"], b3.users["admin"]["id"]
    _sub(b3, tid, [bob])
    api_ok(
        b3.client().put(f"{BASE}/tasks/{tid}/members", json={"user_ids": [bob, admin]}, headers=b3.headers("alice"))
    )
    assert admin in _collab_ids(b3, tid)

    # 前端保存时回传「派生 bob + 手动集合（已移除 admin）」
    api_ok(
        b3.client().put(f"{BASE}/tasks/{tid}/members", json={"user_ids": [bob]}, headers=b3.headers("alice"))
    )
    ids = _collab_ids(b3, tid)
    assert bob in ids and admin not in ids, "手动协作人应能被正常移除"


def test_set_members_with_derived_ids_no_activity_when_unchanged(b3):
    """模拟新前端把派生成员一并回传：无变化时不产生重复活动记录（幂等）。"""
    tid = _create(b3)["id"]
    bob = b3.users["bob"]["id"]
    _sub(b3, tid, [bob])
    d0 = _detail(b3, tid)
    master_id = d0["owner_id"]
    before = len([a for a in d0["activity"] if a.get("action") == "member"])
    api_ok(
        b3.client().put(
            f"{BASE}/tasks/{tid}/members",
            json={"user_ids": [bob, master_id]},
            headers=b3.headers("alice"),
        )
    )
    after = len([a for a in _detail(b3, tid)["activity"] if a.get("action") == "member"])
    assert after == before
