"""报告可见性（docs/27 §6.1 / §6.8）——**唯一判定处**。

| 角色 | 能看到 | 依据 |
|------|--------|------|
| 本人 | 自己的周报 | `report.user_id == me` |
| 管理员 | 全部 | `is_admin` |
| 授了 `report:view:all` | 全部 | 权限码 |
| 组长（`data_scope=TEAM` 且授了 `report:view:team`） | **本组成员**的周报 | `team_user_ids` |
| 其它 | 只看自己 | — |

**编辑**不在本模块：编辑只属于本人（Q3 定案），见 `service.can_edit`。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.modules.report.models import STATUS_ARCHIVED, Report


def _team_ids(db: Session, user: Any) -> list[int]:
    try:
        from app.core.permissions import SCOPE_TEAM as USER_SCOPE_TEAM
        from app.core.permissions import team_user_ids

        if getattr(user, "data_scope", None) != USER_SCOPE_TEAM:
            return []
        return list(team_user_ids(db, user) or [])
    except Exception:  # noqa: BLE001 - 权限工具不可用时不放大范围
        return []


def visible(db: Session, user: Any, row: Report) -> bool:
    """单条报告的可见性。"""
    if getattr(user, "is_admin", False):
        return True
    uid = getattr(user, "id", None)
    if row.user_id is not None and uid is not None and int(row.user_id) == int(uid):
        return True
    if user.has("report:view:all"):
        return True
    if row.status == STATUS_ARCHIVED:
        # 历史归档（月报 / 团队/专项/全体）：只有"看全部"的人能看，不按人归属
        return False
    if uid is not None and user.has("report:view:team"):
        ids = _team_ids(db, user)
        if ids and row.user_id is not None and int(row.user_id) in {int(i) for i in ids}:
            return True
    return False


def visible_filter(db: Session, user: Any):
    """列表用的 WHERE 条件；返回 `None` 表示"不加限制"（管理员 / view:all）。"""
    if getattr(user, "is_admin", False) or user.has("report:view:all"):
        return None
    uid = getattr(user, "id", None)
    clauses = []
    if uid is not None:
        clauses.append(Report.user_id == int(uid))
    if uid is not None and user.has("report:view:team"):
        ids = _team_ids(db, user)
        if ids:
            clauses.append(Report.user_id.in_([int(i) for i in ids]))
        else:
            # 授了 team 权限但没有组（单部门单租户下"组"可能为空）：退化为只看自己
            pass
    if not clauses:
        # 没有任何可见依据 → 恒假
        return Report.id < 0
    return or_(*clauses) if len(clauses) > 1 else clauses[0]


__all__ = ["visible", "visible_filter"]
