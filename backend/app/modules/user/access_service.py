"""权限目录（菜单 / 页面 / 操作）的读写与授权管理。

职责：
- **组装当前用户可见菜单树**（`build_nav`）：前端侧栏的唯一数据源（`GET /nav/menu`）；
- **目录维护**（`list_menus/pages/actions`、`upsert_*`、`delete_*`）：管理员在「权限配置」里改，
  改完**立即生效**（权限每次都从库里实时算，不做缓存）；
- **授权保存**（`set_role_permissions`）：含 Q2 的级联规则（勾操作自动带页面+菜单；取消页面/菜单级联取消其下）；
- **防锁死守卫**（`assert_keeps_access_admin`）：最后一个 `access:menu_manage` 持有者不可被剥夺（Q4）；
- **代码 ↔ 库 同步**（`sync_from_code`）：把 `permission_def` 里新增的 key 补进库、下线标 deprecated，
  seed 与 `python -m app.cli access-sync` 都走这里（幂等）。

约定：菜单/页面/操作凡是被"管理员改过"（命令里显式传了 title/sort/parent 等）→ `is_dirty=1`，
`sync_from_code` 不再覆盖它的展示字段（只补缺失的）。
"""
from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.errors import conflict, not_found, validation_error
from app.core.logging import get_logger
from app.modules.user import permission_def as pd
from app.modules.user.models import (
    SysAction,
    SysMenu,
    SysPage,
    SysPermission,
    SysRole,
    SysRolePermission,
    SysRolePermissionRevoked,
    SysUser,
    SysUserRole,
)

logger = get_logger(__name__)

GUARD_LAST_ACCESS_ADMIN = "GUARD_LAST_ACCESS_ADMIN"
AUTO_CHECKED_HINT = "勾选操作会自动带上其所属页面与菜单（取消页面/菜单会级联取消其下操作）"


# ====================================================================== 权限码同步
def sync_permission_codes(db: Session) -> dict[str, int]:
    """把 `permission_def` 里的权限码补进 `sys_permission`（只增不删，下线标 deprecated）。

    返回 {"created": n, "updated": n, "deprecated": n, "total": n}。
    """
    existing = {p.code: p for p in db.execute(select(SysPermission)).scalars().all()}
    created = updated = deprecated = 0
    for item in pd.PERMISSION_CODES_DEF:
        row = existing.get(item.code)
        if row is None:
            db.add(
                SysPermission(
                    code=item.code,
                    name=item.name,
                    module=item.module,
                    description=(item.description or None),
                    perm_type=item.perm_type,
                    sort=item.sort,
                    deprecated=False,
                )
            )
            created += 1
            continue
        changed = False
        if row.name != item.name:
            row.name = item.name
            changed = True
        if row.module != item.module:
            row.module = item.module
            changed = True
        if (row.description or "") != (item.description or ""):
            row.description = item.description or None
            changed = True
        if getattr(row, "perm_type", None) != item.perm_type:
            row.perm_type = item.perm_type
            changed = True
        if getattr(row, "sort", 0) != item.sort:
            row.sort = item.sort
            changed = True
        if getattr(row, "deprecated", False):
            row.deprecated = False
            changed = True
        if changed:
            updated += 1
    db.flush()

    # 下线：代码里已经没有、但库里还有的码 → 标 deprecated（保留老授权，界面隐藏）
    known = pd.PERMISSION_CODE_SET
    for code, row in existing.items():
        if code not in known and not getattr(row, "deprecated", False):
            row.deprecated = True
            deprecated += 1
    db.flush()
    return {"created": created, "updated": updated, "deprecated": deprecated, "total": len(pd.PERMISSION_CODES_DEF)}


# ====================================================================== 改名/下线的老 key
# 背景（docs/22 §5.1 / §5.5）：`permission_def` 里「任务模板」整体改名为「任务分类」——
# 页面 `task.template` → `task.category`、动作 `task.template.write` → 4 个 `task_category:*`。
# 老库里的行**迁移 0013 负责改名**（保证 `sys_role_permission` 的授权关系跟着走）；但：
# - 只跑 seed / `POST /access/sync` 而没跑迁移的环境（如开发机先更新代码），
#   `sync_catalog` 会发现代码里已经没有这些 key → 只把 status 置 0，**留着一堆同名同义的僵尸行**；
# - 权限配置页因此出现「任务模板」和「任务分类」两套目录，管理员会误勾老行。
# 所以这里补代码侧改名表，让 `sync_catalog`（= seed / access-sync 的唯一入口）也能自愈，且**幂等**：
#   · 菜单/页面：老行被管理员改过（is_dirty=1 / source=ui）且新 key 还没进库 → **就地改名**（保留他的配置）；
#     老行没被改过、新行已在库 → 老行是纯重复目录 → **物理删除**。
#   · 动作：老 key 已被拆成多个新 key（没有 1:1 对应）→ 老行**一律删除**
#     （`task_template:write` 的权限码本身保留在 `ALIASES` 里，老授权不受影响）。
# 不在这里改名 `sys_permission` 行：权限码的改名/deprecated 标记见 `sync_permission_codes`，
# 授权关系（`sys_role_permission`）的迁移归迁移 0013。
_LEGACY_MENU_KEYS: dict[str, str] = {"menu.task.template": "menu.task.category"}
_LEGACY_PAGE_KEYS: dict[str, str] = {"task.template": "task.category"}
_LEGACY_ACTION_NEW_KEYS: dict[str, tuple[str, ...]] = {
    "task.template.write": (
        "task.category.read",
        "task.category.write",
        "task.category.delete",
        "task.category.ai_draft",
    ),
}


# ====================================================================== 目录同步（菜单/页面/操作）
def sync_catalog(db: Session) -> dict[str, int]:
    """把 `permission_def` 的 `DEFAULT_NAV` / `PAGES` / `ACTIONS` 补进库（只增不删）。

    - 库里没有的 key → 新增（source=code）；
    - 已存在且 `is_dirty=0` → 跟随代码更新展示字段（标题/图标/排序/归属）；
    - 已存在且 `is_dirty=1`（管理员改过）或 source=ui → **不覆盖**；
    - 代码里消失的 → 只把 status 置 0（不物理删除，避免老授权悬空）；
    - `_LEGACY_*_KEYS` / `_LEGACY_ACTION_NEW_KEYS` 里的改名老 key → 新 key 已就绪时物理删除（纯重复目录，
      判定规则见上方常量注释；幂等，跑几次结果一致）。
    """
    stats = {"menus_created": 0, "menus_updated": 0, "menus_retired": 0,
             "pages_created": 0, "pages_updated": 0, "pages_retired": 0,
             "actions_created": 0, "actions_updated": 0, "actions_retired": 0}

    # ---- 菜单 ----
    menus = {m.menu_key: m for m in db.execute(select(SysMenu)).scalars().all()}
    for item in pd.DEFAULT_NAV:
        row = menus.get(item.key)
        if row is None:
            db.add(
                SysMenu(
                    menu_key=item.key,
                    parent_menu_key=item.group_key,
                    title=item.title,
                    icon=item.icon or None,
                    sort=item.sort,
                    is_group=item.is_group,
                    page_key=item.page_key,
                    perm_code=pd.menu_code(item.key),
                    status=1,
                    source="code",
                    is_builtin=True,
                    is_dirty=False,
                )
            )
            stats["menus_created"] += 1
            continue
        if row.is_dirty or row.source == "ui":
            if row.status == 0:  # 被下线过但代码里还有 → 恢复
                row.status = 1
            continue
        changed = False
        for field, value in (
            ("parent_menu_key", item.group_key),
            ("title", item.title),
            ("icon", item.icon or None),
            ("sort", item.sort),
            ("is_group", item.is_group),
            ("page_key", item.page_key),
            ("perm_code", pd.menu_code(item.key)),
        ):
            if getattr(row, field) != value:
                setattr(row, field, value)
                changed = True
        if row.status != 1:
            row.status = 1
            changed = True
        if changed:
            stats["menus_updated"] += 1
    db.flush()
    for key, row in menus.items():
        new_key = _LEGACY_MENU_KEYS.get(key)
        handled = False
        if new_key is not None and pd.MENU_BY_KEY.get(new_key) is not None:
            new_in_db = new_key in menus or bool(
                db.execute(select(SysMenu.id).where(SysMenu.menu_key == new_key)).scalar()
            )
            # 管理员改过的老行也可能被就地"接管"成新 key（保留他的标题/排序，等价于迁移 0013 的改名）
            handled = _retire_renamed_row(db, row, new_key, keep_dirty=bool(row.is_dirty) or row.source == "ui", new_in_db=new_in_db)
        if handled:
            stats["menus_retired"] += 1
        elif key not in pd.MENU_BY_KEY and row.status != 0:
            row.status = 0
            stats["menus_retired"] += 1
    db.flush()

    # ---- 页面 ----
    pages = {p.page_key: p for p in db.execute(select(SysPage)).scalars().all()}
    for item in pd.PAGES:
        menu_key = None
        if not item.hidden_in_menu and f"menu.{item.key}" in pd.MENU_BY_KEY:
            menu_key = f"menu.{item.key}"
        row = pages.get(item.key)
        if row is None:
            db.add(
                SysPage(
                    page_key=item.key,
                    menu_key=menu_key,
                    path=item.route_path,
                    route_name=item.route_name,
                    module_key=item.module,
                    name=item.name,
                    icon=item.icon or None,
                    description=item.description or None,
                    status=1,
                    source="code",
                    is_dirty=False,
                )
            )
            stats["pages_created"] += 1
            continue
        if row.is_dirty or row.source == "ui":
            continue
        changed = False
        for field, value in (
            ("menu_key", menu_key),
            ("path", item.route_path),
            ("route_name", item.route_name),
            ("module_key", item.module),
            ("name", item.name),
            ("icon", item.icon or None),
        ):
            if getattr(row, field) != value:
                setattr(row, field, value)
                changed = True
        if row.status != 1:
            row.status = 1
            changed = True
        if changed:
            stats["pages_updated"] += 1
    db.flush()
    for key, row in pages.items():
        new_key = _LEGACY_PAGE_KEYS.get(key)
        handled = False
        if new_key is not None and pd.PAGE_BY_KEY.get(new_key) is not None:
            new_in_db = new_key in pages or bool(
                db.execute(select(SysPage.id).where(SysPage.page_key == new_key)).scalar()
            )
            handled = _retire_renamed_row(
                db, row, new_key, keep_dirty=bool(row.is_dirty) or row.source == "ui", new_in_db=new_in_db
            )
        if handled:
            stats["pages_retired"] += 1
        elif key not in pd.PAGE_BY_KEY and row.status != 0:
            row.status = 0
            stats["pages_retired"] += 1

    # ---- 操作 ----
    actions = {a.action_key: a for a in db.execute(select(SysAction)).scalars().all()}
    for idx, item in enumerate(pd.ACTIONS):
        row = actions.get(item.key)
        if row is None:
            db.add(
                SysAction(
                    action_key=item.key,
                    page_key=item.page_key,
                    code=item.code,
                    name=item.name,
                    description=item.description or None,
                    sort=idx,
                    source="code",
                )
            )
            stats["actions_created"] += 1
            continue
        if row.source == "ui":
            continue
        changed = False
        for field, value in (
            ("page_key", item.page_key),
            ("code", item.code),
            ("name", item.name),
            ("description", item.description or None),
            ("sort", idx),
        ):
            if getattr(row, field) != value:
                setattr(row, field, value)
                changed = True
        if changed:
            stats["actions_updated"] += 1
    db.flush()
    for key, row in actions.items():
        if key in _LEGACY_ACTION_NEW_KEYS:
            if _retire_legacy_action(db, key, row, actions):
                stats["actions_retired"] += 1
            continue
        if key not in pd.ACTION_BY_KEY and getattr(row, "source", "code") != "ui":
            db.delete(row)
            stats["actions_retired"] += 1
    db.flush()
    return stats


def _retire_legacy_action(db: Session, key: str, row: SysAction, actions: dict[str, SysAction]) -> bool:
    """改名/拆分的动作老行处置（返回 True 表示物理删除）。

    老 key 已被拆成多个新 key（没有 1:1 对应），目录里不需要它：**直接删行**。
    历史授权不受影响 —— `task_template:write` 的权限码本身保留在 `ALIASES`（升级兼容），
    `sys_role_permission` 的迁移由 0013 负责；跑过迁移的环境里这一行本来就不存在。
    """
    if getattr(row, "page_key", None) is not None:
        row.page_key = _LEGACY_PAGE_KEYS.get(row.page_key, row.page_key)
    db.delete(row)
    return True


def _retire_renamed_row(db: Session, row: Any, new_key: str, *, keep_dirty: bool, new_in_db: bool) -> bool:
    """改名老行的处置，返回 True 表示"已处理"（计数进 retired）。规则（全部幂等）：

    1. 老行被管理员改过（`is_dirty=1` / `source=ui`）且新 key **还没进库** → **就地改名为新 key**
       （等价于迁移 0013 的改名，保留管理员配过的标题/排序/图标）；
    2. 新行已存在（本次新增或迁移已改名）→ 老行是纯重复目录 → **物理删除**；
    3. 老行被管理员改过、新 key 已在库 → 只把老行 `status=0`（保留他的配置，但不出现在启用目录里）；
    4. 其它（新 key 还没进库、老行也没被改过）→ 留待下一次同步处理，返回 False。
    """
    if keep_dirty and not new_in_db:
        if hasattr(row, "menu_key"):
            row.menu_key = new_key
            row.perm_code = pd.menu_code(new_key)
            # 老菜单可能是分组（管理员自建），统一按代码定义纠正，避免叶子/分组错位
            menu = pd.MENU_BY_KEY.get(new_key)
            if menu is not None:
                row.page_key = menu.page_key
                row.is_group = menu.is_group
                row.parent_menu_key = menu.group_key
        elif hasattr(row, "page_key"):
            row.page_key = new_key
        row.is_dirty = True
        db.flush()
        return True
    if new_in_db:
        db.delete(row)
        db.flush()
        return True
    if keep_dirty and getattr(row, "status", 0) != 0:
        row.status = 0
        return True
    return False


# ====================================================================== 菜单树
def _visible_menus(db: Session, user) -> list[SysMenu]:
    rows = db.execute(select(SysMenu).order_by(SysMenu.sort.asc(), SysMenu.id.asc())).scalars().all()
    return [r for r in rows if r.status == 1 and user.has(r.perm_code)]


def build_nav(db: Session, user, *, preview_role_id: int | None = None) -> list[dict[str, Any]]:
    """当前用户（或预览角色）可见的菜单树。

    规则（三层）：
    - 叶子菜单要"自己有权限"**且**"指向的页面有页面码权限"才显示；
    - 分组只要"自己有权限**或者**任何一个子菜单可见"就显示（分组码是"导航入口"，不强制）；
    - 没有页面码的页面（工作台）直接可见。
    """
    if preview_role_id is not None:
        codes = _role_codes(db, preview_role_id)
        is_admin = False
    else:
        codes = set(user.permissions)
        is_admin = bool(user.is_admin)

    rows = db.execute(select(SysMenu).order_by(SysMenu.sort.asc(), SysMenu.id.asc())).scalars().all()
    rows = [r for r in rows if r.status == 1]
    pages = {p.page_key: p for p in db.execute(select(SysPage)).scalars().all()}

    def allowed(code: str) -> bool:
        """菜单判定，与 `CurrentUser.has()` 同一口径。

        ⚠️ 别名只在"该角色一个 `menu:*` 新码都没有"（真正未迁移的老库）时参与，
        否则**严格按新码**。否则取消菜单权限后，老码会通过别名把它又放回来，
        出现「侧栏还显示这个菜单，点进去 403」的矛盾（v1.12 踩坑：任务模板 / 值班排班）。
        """
        if is_admin:
            return True
        if code in codes:
            return True
        if any(str(c).startswith("menu:") for c in codes):
            return False  # 已迁移角色：不再回退老码
        for alias in pd.aliases_of(code):
            if alias in codes:
                return True
        return False

    def leaf_visible(row: SysMenu) -> bool:
        # 叶子可见 = 页面码（进入页面的门槛）通过。
        # 注意：**叶子菜单自己的码与页面码通常不是同一个字面量**
        # （叶子菜单码是 `menu:menu.task.list`，页面码是 `menu:task.list`），
        # 早先版本先判断菜单码会把叶子全部过滤掉（踩过），这里以页面码为准。
        if row.page_key is None:
            return allowed(row.perm_code)
        defn = pd.PAGE_BY_KEY.get(row.page_key)
        page_code = defn.page_code if defn else None
        if page_code:
            return allowed(page_code)
        # 无码页面（工作台/个人中心等）：菜单码有权限即可
        return not row.perm_code or allowed(row.perm_code)

    leaves_by_parent: dict[str | None, list[dict[str, Any]]] = {}
    for row in rows:
        if row.is_group:
            continue
        if not leaf_visible(row):
            continue
        page = page_key_of(row, pages)
        node = {
            "menu_key": row.menu_key,
            "title": row.title,          # 叶子自己的标题（不能沿用分组的！）
            "icon": row.icon,
            "is_group": False,
            "page_key": row.page_key,
            "path": page.path if page else (pd.PAGE_BY_KEY[row.page_key].route_path if row.page_key in pd.PAGE_BY_KEY else None),
            "route_name": page.route_name if page else (pd.PAGE_BY_KEY[row.page_key].route_name if row.page_key in pd.PAGE_BY_KEY else None),
            "perm_code": row.perm_code,
            "sort": row.sort,
            "children": [],
        }
        leaves_by_parent.setdefault(row.parent_menu_key, []).append(node)

    groups = {r.menu_key: r for r in rows if r.is_group}
    out: list[dict[str, Any]] = []
    for key, items in leaves_by_parent.items():
        items.sort(key=lambda n: (n.get("sort") or 0, n["menu_key"]))
        group = groups.get(key) if key else None
        if group is not None:
            out.append({**group_to_node(group), "children": items})
        else:
            out.extend(items)
    # 分组自身有权限但子项全被过滤 → 不显示空分组；有权限且无子菜单的分组也不显示
    out.sort(key=lambda n: _node_sort(n, rows))
    return out


def group_to_node(row: SysMenu) -> dict[str, Any]:
    return {
        "menu_key": row.menu_key,
        "title": row.title,
        "icon": row.icon,
        "is_group": True,
        "page_key": None,
        "path": None,
        "route_name": None,
        "perm_code": row.perm_code,
        "children": [],
    }


def page_key_of(row: SysMenu, pages: dict[str, SysPage]) -> SysPage | None:
    return pages.get(row.page_key) if row.page_key else None


def _node_sort(node: dict[str, Any], rows: list[SysMenu]) -> int:
    for r in rows:
        if r.menu_key == node["menu_key"]:
            return r.sort
    return 9999


def _role_codes(db: Session, role_id: int) -> set[str]:
    return set(
        db.execute(
            select(SysPermission.code)
            .join(SysRolePermission, SysRolePermission.permission_id == SysPermission.id)
            .where(SysRolePermission.role_id == role_id)
        ).scalars().all()
    )


# ====================================================================== 目录读取（权限配置页）
def _host_page_of(page_key: str | None) -> str | None:
    """操作/页面在权限矩阵里**实际展示**的宿主页面。

    第 17 轮起，系统设置下的三个 Tab 页（通知配置 / AI 配置 / 系统偏好）已并入 `sys.settings`：
    它们的操作码仍各自保留（细粒度授权不变），但在矩阵里要**挂在「系统设置」这一行下面**，
    否则管理员会看到三个"没有页面码的页面行"，既勾不了页面、也找不到操作属于哪一页。
    """
    if not page_key:
        return page_key
    return pd.PAGE_TAB_OF.get(page_key, page_key)


def list_catalog(db: Session, *, include_deprecated: bool = False) -> dict[str, Any]:
    """页面/操作目录 + 每个码的中文名，供「权限配置」页渲染。

    以**代码定义**为准（库里可能还没跑 seed），并带上库里的 id/状态便于编辑。
    """
    menus = db.execute(select(SysMenu).order_by(SysMenu.sort.asc(), SysMenu.id.asc())).scalars().all()
    pages = db.execute(select(SysPage).order_by(SysPage.id.asc())).scalars().all()
    actions = db.execute(select(SysAction).order_by(SysAction.sort.asc(), SysAction.id.asc())).scalars().all()
    perm_rows = db.execute(select(SysPermission)).scalars().all()
    perm_by_code = {p.code: p for p in perm_rows if include_deprecated or not getattr(p, "deprecated", False)}

    def _perm(code: str) -> dict[str, Any] | None:
        row = perm_by_code.get(code)
        if row is None:
            return None
        return {"id": row.id, "code": row.code, "name": row.name, "perm_type": getattr(row, "perm_type", "action")}

    page_nodes = []
    for p in pages:
        defn = pd.PAGE_BY_KEY.get(p.page_key)
        code = defn.page_code if defn else None
        # 第 17 轮：Tab 页（无页面码、已并入宿主页面）**不进权限矩阵**——它的操作已经在宿主页面
        # 「系统设置」下展示，再列一行没有页面码的页面等于凭空多出一个码。
        if defn is not None and defn.is_tab:
            continue
        items = [
            {
                "id": a.id,
                "action_key": a.action_key,
                "name": a.name,
                "code": a.code,
                "description": a.description,
                "perm": _perm(a.code),
            }
            for a in actions
            if _host_page_of(a.page_key) == p.page_key
        ]
        page_nodes.append(
            {
                "id": p.id,
                "page_key": p.page_key,
                "name": p.name,
                "menu_key": p.menu_key,
                "path": p.path,
                "route_name": p.route_name,
                "module_key": p.module_key,
                "icon": p.icon,
                "status": p.status,
                "hidden_in_menu": bool(defn.hidden_in_menu) if defn else False,
                "page_perm": _perm(code) if code else None,
                "actions": items,
            }
        )
    return {
        "menus": [
            {
                "id": m.id,
                "menu_key": m.menu_key,
                "parent_menu_key": m.parent_menu_key,
                "title": m.title,
                "icon": m.icon,
                "sort": m.sort,
                "is_group": m.is_group,
                "page_key": m.page_key,
                "perm_code": m.perm_code,
                "status": m.status,
                "source": m.source,
                "is_builtin": m.is_builtin,
                "is_dirty": m.is_dirty,
                "perm": _perm(m.perm_code),
            }
            for m in menus
        ],
        "pages": page_nodes,
        "groups": pd.PAGE_GROUP_ORDER,
        "hint": AUTO_CHECKED_HINT,
    }


# ====================================================================== 授权保存（含级联 Q2）
def _ancestor_menu_codes(menu_key: str) -> list[str]:
    codes: list[str] = []
    menu = pd.MENU_BY_KEY.get(menu_key)
    while menu is not None and menu.group_key:
        codes.append(pd.menu_code(menu.group_key))
        menu = pd.MENU_BY_KEY.get(menu.group_key)
    return codes


def _expand_with_parents(codes: set[str]) -> tuple[set[str], list[str]]:
    """勾选级联：勾了页面/操作 → 自动带上其所属页面与菜单。返回 (codes, auto_checked)。

    级联链：操作 → 宿主页面 → 该页面的菜单 → 菜单所属分组（逐级向上）。
    这样"只勾了任务详情里的某个动作"也会带上「任务列表」页面与「工作任务」分组，
    否则会出现"配了按钮但进不去任何页面"的悬空配置（Q2）。
    """
    out = set(codes)
    auto: list[str] = []

    def _add(code: str | None) -> None:
        if code and code not in out:
            out.add(code)
            auto.append(code)

    def _menu_chain(page_key: str) -> None:
        menu = pd.MENU_BY_KEY.get(f"menu.{page_key}")
        if menu is None:
            return
        _add(pd.menu_code(menu.key))
        if menu.group_key:
            _add(pd.menu_code(menu.group_key))

    def _page_chain(page_key: str) -> None:
        page = pd.PAGE_BY_KEY.get(page_key)
        if page is None:
            return
        # 第 17 轮：Tab 页（系统设置下的通知配置 / AI 配置 / 系统偏好）**没有自己的页面码**
        # （进入页面的闸门是宿主页面的 `menu:sys.settings`）。所以勾 Tab 内的操作时要
        # 沿 `PAGE_TAB_OF` 直接爬到宿主页面，把「系统设置」的页面码与菜单码一起带上；
        # 否则会出现"勾了 AI 配置却进不去系统设置"的悬空授权。
        if page.is_tab:
            host = pd.PAGE_TAB_OF.get(page_key)
            if host:
                _page_chain(host)
            return
        if page.page_code:
            _add(page.page_code)
        _menu_chain(page_key)
        # 详情页没有自己的菜单 → 挂到"父页面"的菜单链上（如 task.detail → 任务列表），
        # **父页面的页面码也要一起给**（否则详情页动作授权后仍进不去列表页）
        parent = _PARENT_PAGE.get(page_key)
        if parent:
            parent_page = pd.PAGE_BY_KEY.get(parent)
            if parent_page is not None and parent_page.page_code:
                _add(parent_page.page_code)
            _menu_chain(parent)

    for code in list(codes):
        # 1) 操作码 → **它所有宿主页面**的菜单链。
        #    第 17 轮踩坑：这里原来只取 `ACTION_KEYS_BY_CODE[code][0]`（第一个动作）的宿主页面。
        #    `system:config` 同时挂在「分类与标签」「AI 配置」「系统偏好」三个页面上，
        #    只取第一个 → 勾「AI 配置」里的 `system:config` 只补了分类与标签的链路，
        #    **没补系统设置的页面码**，表现为"勾了却进不去系统设置"。
        #    改为遍历该码下所有动作的宿主页面（含 Tab → 宿主的跳转，见 _page_chain）。
        host_pages: set[str] = set()
        for key in pd.ACTION_KEYS_BY_CODE.get(code, []):
            action = pd.ACTION_BY_KEY.get(key)
            if action is not None:
                host_pages.add(action.page_key)
        for page_key in host_pages:
            _page_chain(page_key)
        # 2) 页面码 → 所属菜单链
        for page in pd.PAGES:
            if page.page_code == code:
                _page_chain(page.key)
    return out, sorted(set(auto))


# 详情页 → 列表中它"属于"的父页面（用于级联上级菜单；详情页自身不出现在侧栏）
_PARENT_PAGE: dict[str, str] = {
    "task.detail": "task.list",
    "res.detail": "res.list",
}

# 详情页 → 它挂靠的"列表页菜单"（详情页本身不进侧栏，但对应列表页在侧栏里有菜单）
# 例：取消 menu:task.list 时，挂靠它的 task.detail（动作都在详情页上）也要一并清掉。
_DETAIL_MENU_ANCHOR: dict[str, str] = {
    "task.detail": "menu.task.list",
    "res.detail": "menu.res.list",
}


def _prune_children(codes: set[str], previous: set[str], *, requested: set[str] | None = None) -> tuple[set[str], list[str]]:
    """取消级联：被取消的页面 → 取消其下操作；被取消的菜单 → 取消其下页面与操作。

    "被取消"= 之前有、现在没有。注意：**自动补上的码（auto_checked）不能算"重新勾上"**，
    因此这里用调用方**显式传入**的 `requested` 判断"取消"，而不是用展开后的 `codes`。
    """
    out = set(codes)
    removed: list[str] = []
    requested = wanted_or_self(requested, previous)

    # 1) 取消的菜单（分组 / 菜单位 / 详情页挂靠的列表页菜单）
    # 菜单码格式为 `menu:<menu_key>`，如 `menu:menu.task.list`（menu_key = menu.task.list）
    requested_menu_keys = {c[len("menu:"):] for c in requested if c.startswith("menu:menu.")}
    removed_menu_keys: set[str] = set()
    for code in previous:
        if not code.startswith("menu:menu."):
            continue
        menu_key = code[len("menu:"):]
        if menu_key in requested_menu_keys:
            continue
        removed_menu_keys.add(menu_key)
    # 详情页挂靠的菜单："任务列表"菜单被取消 → 详情页动作也要清
    for detail_key, anchor in _DETAIL_MENU_ANCHOR.items():
        if anchor in removed_menu_keys:
            removed_menu_keys.add(anchor)
    if removed_menu_keys:
        drop_pages: set[str] = set()
        for page in pd.PAGES:
            if not page.page_code:
                continue
            chain = {"menu." + page.key, *_ancestor_menu_codes("menu." + page.key)}
            if chain & removed_menu_keys:
                drop_pages.add(page.page_code)
        for detail_key, anchor in _DETAIL_MENU_ANCHOR.items():
            if anchor in removed_menu_keys and detail_key in pd.PAGE_BY_KEY:
                drop_pages.add(pd.PAGE_BY_KEY[detail_key].page_code)
        for code in list(out):
            if code in drop_pages:
                out.discard(code)
                removed.append(code)

    # 2) 取消的页面码 → 取消宿主页面上的操作
    removed_pages = {c for c in previous if c not in requested and c in _PAGE_CODES}
    if removed_pages:
        dropped_page_keys = {p.key for p in pd.PAGES if p.page_code in removed_pages}
        # 详情页被取消时，挂靠它的列表页动作一起清；列表页被取消时，详情页动作一起清
        for detail_key, anchor in _DETAIL_MENU_ANCHOR.items():
            anchor_page = anchor[len("menu."):]
            if detail_key in dropped_page_keys or anchor_page in dropped_page_keys:
                dropped_page_keys.add(detail_key)
                dropped_page_keys.add(anchor_page)
        for action in pd.ACTIONS:
            if action.page_key in dropped_page_keys and action.code in out:
                out.discard(action.code)
                removed.append(action.code)
    return out, removed


_PAGE_CODES: set[str] = {p.page_code for p in pd.PAGES if p.page_code}
# 菜单权限码（menu:<menu_key>），用于判断"用户是否显式取消了某个菜单/分组"
_MENU_PERM_CODES: set[str] = {pd.menu_code(m.key) for m in pd.DEFAULT_NAV}


def _cascade_cancel(codes: set[str], cancelled: set[str]) -> None:
    """取消级联（就地修改 `codes`）：被取消的分组 → 组内页面 + 其操作；被取消的页面 → 其操作。"""
    cancelled_menu_keys = {c[len("menu:"):] for c in cancelled if c.startswith("menu:menu.")}
    drop_page_keys: set[str] = set()
    for page in pd.PAGES:
        chain = {"menu." + page.key, *_ancestor_menu_codes("menu." + page.key)}
        if chain & cancelled_menu_keys:
            drop_page_keys.add(page.key)
        if page.page_code and page.page_code in cancelled:
            drop_page_keys.add(page.key)
    # 详情页与其列表页互相挂靠：取消其一，动作一起清
    for detail_key, anchor in _DETAIL_MENU_ANCHOR.items():
        anchor_page = anchor[len("menu."):]
        if detail_key in drop_page_keys or anchor_page in drop_page_keys:
            drop_page_keys.update({detail_key, anchor_page})
    for page in pd.PAGES:
        if page.page_code:
            codes.discard(page.page_code)
    for action in pd.ACTIONS:
        if action.page_key in drop_page_keys:
            codes.discard(action.code)


def wanted_or_self(requested: set[str] | None, previous: set[str]) -> set[str]:
    return set(requested) if requested is not None else set(previous)


def set_role_permissions(
    db: Session,
    role_id: int,
    codes: Iterable[str],
    *,
    granted_by: int | None = None,
    keep_admin_guard: bool = True,
) -> dict[str, Any]:
    """整体覆盖角色授权（Q2 级联 + Q4 防锁死）。

    返回 {"role_id","permission_codes","auto_checked","removed","warning"}。
    """
    role = db.get(SysRole, role_id)
    if role is None:
        raise not_found("角色")
    wanted = {c for c in (codes or []) if c}
    unknown = [c for c in wanted if not pd.is_known_permission(c) and not _is_custom_code(db, c)]
    if unknown:
        raise validation_error(f"未知权限点：{', '.join(sorted(unknown))}")

    previous = _role_codes(db, role_id)
    if not wanted:
        # 空授权：直接清空，不做级联展开（否则展开逻辑会把旧码"重新补回来"）
        _grant_codes(db, role_id, set())
        # 管理员显式清空 = 这些码全部撤销 → 记墓碑，seed 不再把默认码补回来
        _record_revocations(db, role_id, removed=previous, granted=set())
        db.flush()
        return {
            "role_id": role_id,
            "permission_codes": [],
            "auto_checked": [],
            "removed": sorted(previous),
            "warning": None,
        }
    expanded, auto_checked = _expand_with_parents(wanted)
    # 最终授权集合 = 级联展开结果（显式提交 ∪ 自动补的上级）。
    # 展开前的码如果不在结果里，就是用户取消的 —— 直接按结果剔除，不做"连坐"：
    # 用户去掉某个分组菜单但组内页面仍勾着，说明意图是保留页面；连坐会违背逐项勾选的结果。
    # （踩过的坑：给"取消分组"做连坐，结果自动补回的页面又被一并清掉，与用户勾选不一致）
    pruned = set(expanded)
    warning = None
    if keep_admin_guard:
        _assert_keeps_access_admin(db, role_id, pruned)
    if "applink:view" not in pruned and "applink:manage" in pruned:
        warning = "配置了「维护应用导航」但没有勾「查看应用导航」：该角色能维护但看不到菜单"

    _grant_codes(db, role_id, pruned)
    # 显式撤销的默认码记墓碑（seed_roles 补齐时跳过）；重新勾选的码清墓碑。
    # 必须在 _grant_codes 之后：此时 previous - pruned 才是管理员真正取消的部分。
    _record_revocations(db, role_id, removed=previous - pruned, granted=pruned)
    db.flush()
    return {
        "role_id": role_id,
        "permission_codes": sorted(pruned),
        "auto_checked": auto_checked,
        "removed": sorted(previous - pruned),
        "warning": warning,
    }


def _record_revocations(db: Session, role_id: int, *, removed: set[str], granted: set[str]) -> None:
    """同步「管理员显式撤销」墓碑（`sys_role_permission_revoked`）。

    - `removed`（本次取消勾选的码）→ 写入墓碑；`seed_roles()` 下次补齐默认授权时跳过；
    - `granted`（本次最终持有的码）→ 删除墓碑（重新勾选即恢复"可被默认下发"）。
    幂等：已存在的墓碑不重复插入。
    """
    if granted:
        db.execute(
            delete(SysRolePermissionRevoked).where(
                SysRolePermissionRevoked.role_id == role_id,
                SysRolePermissionRevoked.permission_code.in_(list(granted)),
            )
        )
    if removed:
        existing = set(
            db.execute(
                select(SysRolePermissionRevoked.permission_code).where(
                    SysRolePermissionRevoked.role_id == role_id,
                    SysRolePermissionRevoked.permission_code.in_(list(removed)),
                )
            ).scalars().all()
        )
        for code in sorted(removed - existing):
            db.add(SysRolePermissionRevoked(role_id=role_id, permission_code=code))


def _is_custom_code(db: Session, code: str) -> bool:
    row = db.execute(select(SysPermission.id).where(SysPermission.code == code)).scalar()
    return row is not None


def _grant_codes(db: Session, role_id: int, codes: set[str]) -> None:
    perm_rows = db.execute(select(SysPermission).where(SysPermission.code.in_(list(codes) or [""]))).scalars().all()
    by_code = {p.code: p for p in perm_rows}
    missing = [c for c in codes if c not in by_code]
    if missing:
        # 补种：代码里有定义但库里没有（未跑 seed）→ 现场补，避免"配了存不上"
        sync_permission_codes(db)
        perm_rows = db.execute(select(SysPermission).where(SysPermission.code.in_(list(codes)))).scalars().all()
        by_code = {p.code: p for p in perm_rows}
    db.execute(delete(SysRolePermission).where(SysRolePermission.role_id == role_id))
    for code in codes:
        row = by_code.get(code)
        if row is not None:
            db.add(SysRolePermission(role_id=role_id, permission_id=row.id))
    db.flush()


# ====================================================================== 防锁死守卫（Q4）
def count_access_admins(db: Session, *, exclude_role_id: int | None = None, exclude_user_id: int | None = None) -> int:
    """拥有 `access:menu_manage` 的启用用户数（可排除某角色/某用户再算，用于"改完之后还剩几个"）。

    ⚠️ 必须 `flush()`：调用点往往在本次授权已改但尚未 commit 时问"还剩几个"，
    SQLAlchemy 默认 `autoflush=False`（见 `db/session.py`），不 flush 会读到旧数据。
    """
    from app.modules.user.permission_def import PROTECTED_ACCESS_CODES

    db.flush()
    perm_ids = db.execute(
        select(SysPermission.id).where(SysPermission.code.in_(list(PROTECTED_ACCESS_CODES)))
    ).scalars().all()
    if not perm_ids:
        return 0
    role_ids = [r for r in db.execute(
        select(SysRolePermission.role_id).where(SysRolePermission.permission_id.in_(perm_ids))
    ).scalars().all() if r != exclude_role_id]
    # 管理员账号（is_admin=1）天然拥有全部权限
    admin_users = set(
        db.execute(select(SysUser.id).where(SysUser.is_admin.is_(True), SysUser.status == 1)).scalars().all()
    )
    if exclude_user_id is not None:
        admin_users.discard(exclude_user_id)
    user_ids: set[int] = set(admin_users)
    if role_ids:
        user_ids |= set(
            db.execute(
                select(SysUserRole.user_id)
                .join(SysUser, SysUser.id == SysUserRole.user_id)
                .where(SysUserRole.role_id.in_(role_ids), SysUser.status == 1)
            ).scalars().all()
        )
    if exclude_user_id is not None:
        user_ids.discard(exclude_user_id)
    return len(user_ids)


def _assert_keeps_access_admin(db: Session, role_id: int, new_codes: set[str]) -> None:
    from app.modules.user.permission_def import PROTECTED_ACCESS_CODES

    kept = any(c in new_codes for c in PROTECTED_ACCESS_CODES)
    if kept:
        return
    if count_access_admins(db, exclude_role_id=role_id) == 0:
        raise conflict(
            GUARD_LAST_ACCESS_ADMIN,
            "不能剥夺最后一个「权限配置」管理员：「维护菜单树」权限至少要有一个人持有，否则将无人能再调整菜单与授权",
            {"protocol": "access:menu_manage"},
        )


def assert_role_deletable(db: Session, role_id: int) -> None:
    """删除角色前守卫：若是最后一个 access 管理员持有者 → 409。"""
    _assert_keeps_access_admin(db, role_id, set())


def assert_user_update_keeps_admin(db: Session, user_id: int, *, new_role_ids: list[int] | None = None) -> None:
    """改用户角色/禁用/删除用户前守卫（只在会影响持有者时检查）。"""
    from app.modules.user.permission_def import PROTECTED_ACCESS_CODES

    remaining_roles = new_role_ids
    if remaining_roles is None:
        return
    perm_ids = db.execute(
        select(SysPermission.id).where(SysPermission.code.in_(list(PROTECTED_ACCESS_CODES)))
    ).scalars().all()
    if not perm_ids:
        return
    role_ids = db.execute(
        select(SysRolePermission.role_id).where(SysRolePermission.permission_id.in_(perm_ids))
    ).scalars().all()
    if not (set(role_ids) & set(remaining_roles)):
        if count_access_admins(db, exclude_user_id=user_id) == 0:
            raise conflict(
                GUARD_LAST_ACCESS_ADMIN,
                "该用户是最后一个拥有「权限配置」管理权限的人，不能移除其角色或禁用/删除",
                {"protocol": "access:menu_manage"},
            )


# ====================================================================== 目录维护（权限配置页的写操作）
MENU_DISPLAY_FIELDS = ("title", "icon", "sort", "parent_menu_key")


def upsert_menu(db: Session, payload: dict[str, Any], *, is_new: bool = False) -> SysMenu:
    """新增/修改菜单。管理员改动一律 `is_dirty=1`（seed 不覆盖）。"""
    key = (payload.get("menu_key") or "").strip()
    if is_new:
        if not key:
            raise validation_error("menu_key 不能为空")
        if not key.startswith("menu."):
            raise validation_error("menu_key 必须以 menu. 开头（如 menu.task、menu.task.list）")
        if db.execute(select(SysMenu.id).where(SysMenu.menu_key == key)).scalar():
            raise conflict("MENU_KEY_EXISTS", f"菜单标识 {key} 已存在")
        parent = (payload.get("parent_menu_key") or None)
        if parent and not db.execute(select(SysMenu.id).where(SysMenu.menu_key == parent)).scalar():
            raise validation_error(f"上级菜单不存在：{parent}")
        page_key = payload.get("page_key") or None
        if page_key and not db.execute(select(SysPage.id).where(SysPage.page_key == page_key)).scalar():
            raise validation_error(f"页面不存在：{page_key}")
        is_group = bool(payload.get("is_group")) or not page_key
        row = SysMenu(
            menu_key=key,
            parent_menu_key=parent,
            title=(payload.get("title") or "").strip() or key,
            icon=payload.get("icon") or None,
            sort=int(payload.get("sort") or 0),
            is_group=is_group,
            page_key=None if is_group else page_key,
            perm_code=pd.menu_code(key),
            status=1,
            source="ui",
            is_builtin=False,
            is_dirty=True,
        )
        db.add(row)
        db.flush()
        _ensure_menu_permission(db, row)
        return row

    row = db.execute(select(SysMenu).where(SysMenu.menu_key == key)).scalars().first()
    if row is None:
        raise not_found("菜单")
    if "parent_menu_key" in payload and payload["parent_menu_key"] and row.parent_menu_key != payload["parent_menu_key"]:
        if not db.execute(select(SysMenu.id).where(SysMenu.menu_key == payload["parent_menu_key"])).scalar():
            raise validation_error(f"上级菜单不存在：{payload['parent_menu_key']}")
    for field in ("title", "icon", "sort", "parent_menu_key", "status"):
        if field in payload and payload[field] is not None:
            setattr(row, field, payload[field])
    if "page_key" in payload and payload["page_key"]:
        if not db.execute(select(SysPage.id).where(SysPage.page_key == payload["page_key"])).scalar():
            raise validation_error(f"页面不存在：{payload['page_key']}")
        row.page_key = payload["page_key"]
        row.is_group = False
    row.is_dirty = True
    db.flush()
    _ensure_menu_permission(db, row)
    return row


def delete_menu(db: Session, menu_key: str) -> None:
    row = db.execute(select(SysMenu).where(SysMenu.menu_key == menu_key)).scalars().first()
    if row is None:
        raise not_found("菜单")
    if row.is_builtin:
        raise conflict("MENU_BUILTIN", f"内置菜单「{row.title}」不可删除（可停用或改名/移动）")
    children = db.execute(select(func.count()).select_from(SysMenu).where(SysMenu.parent_menu_key == menu_key)).scalar() or 0
    if children:
        raise conflict("MENU_HAS_CHILDREN", "存在子菜单，请先移动或删除")
    db.execute(delete(SysPermission).where(SysPermission.code == row.perm_code))
    db.delete(row)
    db.flush()


def _ensure_menu_permission(db: Session, row: SysMenu) -> None:
    """管理员自建菜单 → 同时建一条权限码，否则权限矩阵里勾不到它。"""
    if db.execute(select(SysPermission.id).where(SysPermission.code == row.perm_code)).scalar():
        return
    db.add(
        SysPermission(
            code=row.perm_code,
            name=f"菜单：{row.title}",
            module="system",
            description="管理员自建菜单",
            perm_type=pd.PERM_TYPE_MENU,
            sort=9000,
            deprecated=False,
        )
    )
    db.flush()


def assign_page_menu(db: Session, page_key: str, menu_key: str | None) -> None:
    page = db.execute(select(SysPage).where(SysPage.page_key == page_key)).scalars().first()
    if page is None:
        raise not_found("页面")
    if menu_key:
        menu = db.execute(select(SysMenu).where(SysMenu.menu_key == menu_key)).scalars().first()
        if menu is None:
            raise validation_error(f"菜单不存在：{menu_key}")
        if menu.is_group:
            raise validation_error("不能把页面挂到分组菜单上")
        menu.page_key = page_key
        menu.is_group = False
        menu.perm_code = pd.menu_code(menu.menu_key)
        menu.is_dirty = True
        _ensure_menu_permission(db, menu)
    page.menu_key = menu_key
    page.is_dirty = True
    db.flush()


# ====================================================================== 反馈/统计
def catalog_stats(db: Session) -> dict[str, int]:
    return {
        "menus": int(db.execute(select(func.count()).select_from(SysMenu)).scalar() or 0),
        "pages": int(db.execute(select(func.count()).select_from(SysPage)).scalar() or 0),
        "actions": int(db.execute(select(func.count()).select_from(SysAction)).scalar() or 0),
        "permissions": int(db.execute(select(func.count()).select_from(SysPermission)).scalar() or 0),
        "deprecated": int(
            db.execute(select(func.count()).select_from(SysPermission).where(SysPermission.deprecated.is_(True))).scalar()
            or 0
        ),
    }
