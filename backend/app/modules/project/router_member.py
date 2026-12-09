"""专项成员与能力快照路由（docs/20 §9.2）。

`app/modules/registry.py` 由根统一登记（`app.modules.project.router_member` → `router`）。
本文件只放**成员 + 能力**相关端点；专项 CRUD 在 `router.py`，文档在 `router_doc.py`，
期与里程碑在 `router_phase.py`。

权限设计（docs/20 §4.1 / §4.3 双闸门）：
- 路由层 `require_project_access()` / `require_project_action("proj.member.manage")`
  只管"这个**角色**能不能做"；
- "这个**人**能不能对**这个专项**做"由 `service._capability()` 在业务层判定（403）。
  **授了 proj.member.invite 的普通成员也只能邀请（进 pending）**，不能直接把人变 active。

⚠️ `POST /projects/{id}/members` **只挂 `proj.member.manage`**（管理码），邀请码 `proj.member.invite`
只作为**业务层**的额外放行条件（service 判断"能不能邀请"）。原因：
① 邀请码是"普通成员也能有"的低权限码，单挂它无法区分"邀请"与"直接管理"；
② 授权口径保持"一个端点一个动作码"，权限配置页的矩阵才不会两张码同时点亮同一个按钮；
③ 管理员在「权限配置」勾选时看到的是"管理成员"，语义清晰。
实际效果：只授 invite 的成员**也能进这个端点**，但 service 会把他拉到 `pending`（不能直接激活）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.errors import validation_error
from app.core.permissions import CurrentUser
from app.modules.project.access import require_project_access, require_project_action
from app.db.session import get_db
from app.modules.project import service
from app.modules.project.schemas import MemberAddIn, MemberUpdateIn

router = APIRouter()


# ------------------------------------------------------------------ 能力快照（前端渲染按钮的唯一依据）
@router.get("/projects/{project_id}/member-capabilities")
def get_member_capabilities(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    """返回当前用户在该专项的**角色能力快照**（docs/20 §3.10 / §4.3）。

    响应（前端契约，键名已与前端同伴对齐）::

        {
          "project_id": 1,
          "capabilities": ["view", "download", ...],   # 能力名数组（见 service.CAPABILITIES）
          "role": "owner|manager|member|viewer|null",  # 非成员（管理员/组长）为 null
          "member_status": "active|pending|left|null",
          "status": "active|expired|archived",         # 专项实际状态（派生口径）
          "is_admin": false, "is_leader": false, "leader_policy": "supervise"
        }

    **前端只能用它隐藏按钮，不能替代后端校验**——每个写接口都会再判一次能力。
    """
    p = service.get_project(db, project_id, user)
    data = service.member_capabilities(db, p, user)
    # 兼容前端约定：`status` 表示专项状态（member_status 另给成员状态），避免前端再发一次详情请求
    data["status"] = service.effective_status(p)
    return data


# ------------------------------------------------------------------ 成员列表
@router.get("/projects/{project_id}/members")
def list_members(
    project_id: int,
    status: str | None = Query(default=None, description="active/pending/left；空=不含已移出"),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    """成员列表。

    **返回 `{items: [...]}` 而不是裸数组**：前端 `ProjectListView` 两种都兼容
    （`ms?.items || (Array.isArray(ms) ? ms : [])`），但新页面（详情页成员 tab）需要
    `counts` 来显示"待确认 N 人"角标。裸数组无法承载它。
    """
    p = service.get_project(db, project_id, user)
    items = service.list_members(db, project_id, user, status=status)
    by_status: dict[str, int] = {}
    for m in items:
        by_status[m["status"]] = by_status.get(m["status"], 0) + 1
    return {
        "items": items,
        "counts": {
            "active": by_status.get("active", 0),
            "pending": by_status.get("pending", 0),
            "left": by_status.get("left", 0),
            "total": len(items),
        },
        "project_id": p.id,
        "demote_invite": not bool(p.member_invite),
    }


# ------------------------------------------------------------------ 拉人 / 确认 / 改角色 / 移出 / 退出
@router.post("/projects/{project_id}/members")
def add_members(
    project_id: int,
    data: MemberAddIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.member.manage")),
) -> dict[str, Any]:
    """拉人（docs/20 §4.4）。

    - 负责人/专项管理员拉人 → 直接 `active`；
    - 普通成员邀请 → `pending`，负责人确认后才进文档库；
    - `member_invite=0` 时普通成员邀请 → 403（前端应先读 `demote_invite` 隐藏入口）。
    """
    result = service.add_members(db, project_id, data.user_ids, user, role=data.role, note=data.note)
    db.commit()
    return result


@router.post("/projects/{project_id}/members/{user_id}/confirm")
def confirm_member(
    project_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.member.manage")),
) -> dict[str, Any]:
    """一键确认待加入成员（`pending → active`）。幂等：已是 active 直接成功。"""
    service.confirm_member(db, project_id, user_id, user)
    db.commit()
    return {"ok": True, "user_id": user_id, "status": "active"}


@router.put("/projects/{project_id}/members/{user_id}")
def update_member(
    project_id: int,
    user_id: int,
    data: MemberUpdateIn,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.member.manage")),
) -> dict[str, Any]:
    """改角色 / 确认（`status='active'`）/ 拒绝（`status='left'`）。负责人行不可改（409）。"""
    payload = data.model_dump(exclude_unset=True)
    if not payload:
        raise validation_error("没有需要更新的字段")
    row = service.update_member(db, project_id, user_id, payload, user)
    db.commit()
    return {
        "user_id": row.user_id,
        "role": row.role,
        "status": row.status,
        "note": row.note,
    }


@router.delete("/projects/{project_id}/members/{user_id}")
def remove_member(
    project_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_action("proj.member.manage")),
) -> dict[str, Any]:
    """软移出：`status='left'` + `left_at`，**不删行**；对方已上传的文档保留（属专项资产）。"""
    service.remove_member(db, project_id, user_id, user)
    db.commit()
    return {"ok": True, "user_id": user_id, "status": "left"}


@router.post("/projects/{project_id}/leave")
def leave_project(
    project_id: int,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_project_access()),
) -> dict[str, Any]:
    """主动退出专项。**负责人不可退出**（422 `OWNER_CANNOT_LEAVE`，须先转移负责人）。

    鉴权只要求"能进这个详情页"：退出是成员对自己成员关系的操作，不该再要求管理码。
    """
    service.leave_project(db, project_id, user)
    db.commit()
    return {"ok": True, "status": "left"}
