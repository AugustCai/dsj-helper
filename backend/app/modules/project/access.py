"""专项详情页的页面闸门（替代裸 `require_page("proj.detail")`）。

## 为什么需要这个模块

`proj.detail` 是**角色级页面码**：管理员在「权限配置」里给某个角色勾上，该角色所有人才有权访问
`/projects/{id}` 及其下的文档、成员、期等接口。

但专项的本质是**成员协作**：用户 `cai` 被拉进专项后，按设计就应该能看文档、能上传，**不该再要求
管理员额外给他的角色勾一次 `proj.detail`**。实测反馈就是这种情况——「专项添加了成员 cai，
但 cai 的账号 403 无访问权限」。

## 口径（与 AGENTS.md 双闸门不冲突）

- **页面闸门放宽**：以下任一条件成立即放行页面级校验
  1. 用户持有 `proj.detail`（或 `proj.list`）页面码 —— 管理员/组长/被授权角色，照旧；
  2. 用户是**某个专项的 active 成员/负责人** —— 成员身份本身就是"能进专项"的凭据。
- **对象级闸门不动**：真正的"能不能看**这个**专项"仍由各 service 的 `get_project(db, id, user)`
  （`visible_filter`）与 `_capability()` 判定，**非成员照样 404**。
- 也就是说：`proj.detail` 从"进专项的必要条件"降级为"**全局浏览所有专项**的权限"。
  没有任何专项成员身份的普通账号，依然只能在「专项管理」列表里看自己能看到的那些。

这样既修掉了"成员 403"，又没有把"任意登录用户可遍历所有专项文档"的漏洞放出来。
"""
from __future__ import annotations

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import CurrentUser, _strict, forbidden, get_current_user
from app.db.session import get_db

#: 允许"全局访问专项详情"的页面码（任一即可）
_GLOBAL_PAGE_KEYS = ("proj.detail", "proj.list")


def _is_project_member(db: Session, user: CurrentUser) -> bool:
    """该用户是否是**任意专项**的 active 成员或负责人（含未归档/已归档，进入后由对象级再判）。"""
    if user.id is None:
        return False
    try:
        from app.modules.project.models import MEMBER_STATUS_ACTIVE, Project, ProjectMember
    except Exception:  # noqa: BLE001 - 模型未就绪
        return False
    try:
        owned = db.execute(select(Project.id).where(Project.owner_id == user.id).limit(1)).scalars().first()
        if owned:
            return True
        member = db.execute(
            select(ProjectMember.project_id)
            .where(ProjectMember.user_id == user.id, ProjectMember.status == MEMBER_STATUS_ACTIVE)
            .limit(1)
        ).scalars().first()
        return bool(member)
    except Exception:  # noqa: BLE001 - 老库/表缺失时保守：不因枚举失败而放行
        return False


def require_project_access():
    """依赖：进专项详情页（含其下文档/成员/期接口）。

    - `ACCESS_STRICT=off`（过渡模式）→ 只校验登录；
    - 管理员 → 放行（`is_admin` 已在 `has_page` 短路）；
    - 持有 `proj.detail` / `proj.list` 页面码 → 放行（全局浏览）；
    - 是任一专项的 active 成员/负责人 → 放行（成员协作，本轮修复的 403）；
    - 其余 → 403，并提示"请联系管理员授予「专项管理」或让你加入某个专项"。
    """

    def _dep(
        user: CurrentUser = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> CurrentUser:
        if not _strict():
            return user
        if user.is_admin:
            return user
        if any(user.has_page(k) for k in _GLOBAL_PAGE_KEYS):
            return user
        if _is_project_member(db, user):
            return user
        raise forbidden(
            "无专项访问权限：请让专项负责人把你加入该专项，或联系管理员授予「专项管理」权限",
            {"required_page": "proj.detail", "hint": "member_or_page_code"},
        )

    return _dep


__all__ = ["require_project_access", "_is_project_member", "_GLOBAL_PAGE_KEYS"]


# ====================================================================== 操作闸门（成员可通行）
#: 专项内的**写操作**。这些动作的"能不能做"**已经由业务层 `_capability()` 按成员角色精确判定**
#: （owner/manager/member/viewer/组长 × 12 个能力名），角色级操作码在这里是**重复闸门**：
#: 成员被拉进专项后，业务层说"可以上传"，但角色级 `proj.doc.upload` 没勾 → 403。
#: 这正是用户实测"成员 cai 403"的第二处成因（第一处是页面闸门，已修）。
PROJECT_WRITE_ACTIONS = (
    "proj.doc.upload",
    "proj.doc.download",
    "proj.doc.edit",
    "proj.doc.delete",
    "proj.member.invite",
    "proj.member.manage",
    "proj.phase.manage",
    "proj.task.link",
    "proj.archive",
)


def require_project_action(*action_keys: str):
    """专项操作闸门：**角色持有该码 或 是某个专项的 active 成员** 即放行。

    与 `require_project_access()` 同口径，区别只在"这是写操作"，提示文案不同。

    **为什么可以这样放**（不会越权）：
    1. 角色级码：能"跨所有专项"做这个动作（管理员/被授权的角色）；
    2. 成员身份：只让他**进入闸门**，真正"对这个专项能不能做"仍由各 service 的
       `_capability()` 判定——viewer 照样不能上传，普通成员照样不能改设置、不能归档
       （`assert_can_manage` / `_need(caps, ...)` 会抛 403）。
    3. 非成员 → 页面闸门已 403/对象级 404，走不到这里。

    即：把"角色级操作码"从**必要条件**降级为**充分条件之一**，能力判定仍是唯一真正的闸门。
    """

    def _dep(
        user: CurrentUser = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> CurrentUser:
        if not _strict():
            return user
        if user.is_admin:
            return user
        # ① 角色级：持有任一指定码 → 放行（管理员/被授权角色可跨专项操作）
        from app.modules.user.permission_def import ACTION_BY_KEY

        for key in action_keys:
            if key in ACTION_BY_KEY:
                if user.has_action(key):
                    return user
            elif user.has(key):
                return user
        # ② 成员身份：进闸门；**具体能不能做由业务层 _capability 再判**
        if _is_project_member(db, user):
            return user
        names = "/".join(action_keys)
        raise forbidden(
            f"缺少权限：{names}",
            {"required_actions": list(action_keys), "hint": "需管理员授权，或成为该专项成员"},
        )

    return _dep


__all__ = [
    "require_project_access",
    "require_project_action",
    "PROJECT_WRITE_ACTIONS",
    "_is_project_member",
    "_GLOBAL_PAGE_KEYS",
]
