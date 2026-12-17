"""台账路由聚合入口（`app/modules/registry.py` 注册的 `router`）。

两件事：

1. **`GET /ledger/meta/{code}`** —— 渲染元数据（docs/23a §5.2）。前端 `LedgerPage.vue`
   完全由它驱动：字段、类型、校验、选项、hint、默认排序、任务挂接上限。**新增台账不改前端代码**。
2. **按 `SPECS` 循环 `include_router(build_router(spec))`** —— 每张台账的 12 个接口。
   注册顺序 = `SPECS` 顺序（= 菜单排序参考），与 `{id}` 抢占无关（每个 spec 的 base 路径独立）。

> `GET /ledger/meta/{code}` 的路径必须注册在**所有** `{base}` 之下没有冲突的层级上：
> 台账 base 是 `/ledger/<name>`，meta 是 `/ledger/meta/{code}`，两者第一段相同，
> 若某张台账的 name 恰好是 `meta` 才会冲突 —— `spec.validate()` 拒绝 `code == ledger_meta` 之外的
> 情况时不会影响（`meta` 是路径段而非 spec code），但**约定台账 route_path 不得为 `/ledger/meta`**
> （`test_ledger_spec.py` 有断言）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.permissions import CurrentUser, get_current_user, require_page
from app.db.session import get_db
from app.modules.ledger.router_base import build_router
from app.modules.ledger.spec import REGISTRY, SPECS, get_spec
from app.modules.ledger_config.resolver import resolve_spec

logger = get_logger(__name__)

router = APIRouter()


# ====================================================================== /ledger/meta
def _category_name_of(db: Session, code: str | None) -> str | None:
    """任务分类中文名（给前端展示「只允许挂接『数据下发』类任务」）。"""
    if not code:
        return None
    try:
        from app.modules.task.models import TaskCategory

        name = db.execute(select(TaskCategory.name).where(TaskCategory.code == code).limit(1)).scalar()
        return name
    except Exception as exc:  # noqa: BLE001 - 分类表缺失不应让 meta 500（前端只需一个提示文案）
        logger.debug("读取任务分类名称失败：%s", exc)
        return None


@router.get("/ledger/meta/{code}", response_model=None, tags=["ledger"])
def ledger_meta(
    code: str,
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """渲染元数据（**字段命名与 docs/23a §5.2 一致**，前端 S1-d 直接消费）。

    鉴权：登录即可（`get_current_user`），但会按页面码裁剪 —— 看不到该台账页面的人
    拿不到字段定义（避免"能读元数据就能猜出字段"的越权信息泄露），统一返回 403。
    """
    spec = get_spec(code)
    if not user.has_page(spec.page_key):
        from app.core.permissions import _strict  # 单下划线函数是同仓复用

        if _strict():
            page = _page_of(spec.page_key)
            raise AppError(
                "FORBIDDEN",
                f"无页面访问权限：{page.name if page else spec.title}",
                403,
                {"page_key": spec.page_key, "code": spec.code},
            )
    resolved = resolve_spec(db, spec)
    meta = resolved.meta()
    if spec.task_link is not None:
        meta["taskLink"]["categoryName"] = _category_name_of(db, spec.task_link.task_category_code)
    return meta


def _page_of(page_key: str):
    try:
        from app.modules.user.permission_def import PAGE_BY_KEY

        return PAGE_BY_KEY.get(page_key)
    except Exception:  # noqa: BLE001
        return None


@router.get("/ledger/specs", response_model=None, tags=["ledger"])
def list_ledgers(
    user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """台账目录（前端菜单兜底 / 调试用）：只返回当前用户有权限的台账。"""
    items = []
    # 用 REGISTRY（而不是 SPECS 列表）：两者在正常流程下一致，但 REGISTRY 是权威索引，
    # 动态登记的 spec 也能立刻出现在目录里（测试/脚本场景）。
    for s in REGISTRY.values():
        allowed = user.is_admin or user.has_page(s.page_key)
        if not allowed:
            continue
        items.append(
            {
                "code": s.code,
                "title": s.title,
                "base_path": s.base_path,
                "page_key": s.page_key,
                "icon": s.icon,
                "menu_group": s.menu_group,
                "sort": s.sort,
                "has_task_link": s.task_link is not None,
            }
        )
    items.sort(key=lambda x: (x["sort"], x["code"]))
    return {"items": items, "total": len(items)}


# ====================================================================== 各台账路由
def _mount_all(target: APIRouter) -> list[str]:
    """把 SPECS 里每张台账的路由挂到 target 上，返回挂载的 code 列表。

    ⚠️ **顺序铁律（动态台账引入，docs/31 §7.1 第 3 处坑）**：
    `build_host_router(spec)` 的 `GET {base}/tabs` 必须先于 `build_router(spec)` 的
    `GET {base}/{row_id}` 注册。FastAPI 按注册顺序匹配，且 `"tabs"` 转 int 失败时
    **直接 422、不会继续往后找**——顺序反了，`/ledger/delivery/tabs` 就永远 422。
    `tests/test_dynamic_ledger_routes.py` 断言全局路由表里的下标关系。
    """
    mounted: list[str] = []
    for spec in SPECS:
        try:
            from app.modules.ledger_dynamic.router_host import build_host_router

            target.include_router(build_host_router(spec))
        except Exception as exc:  # noqa: BLE001 - 动态台账坏掉不应拖垮台账本身
            logger.exception("台账 %s 的动态 Tab 路由挂载失败（已跳过）：%s", spec.code, exc)
        try:
            target.include_router(build_router(spec))
            mounted.append(spec.code)
        except Exception as exc:  # noqa: BLE001 - 单张台账坏掉不应拖垮整个应用启动
            logger.exception("台账 %s 路由挂载失败（已跳过）：%s", spec.code, exc)
    return mounted


MOUNTED: list[str] = _mount_all(router)


# ====================================================================== 导入适配器注册（docs/23a §4.4）
def _register_adapters() -> list[str]:
    """把 `SPECS` 里的每张台账注册进 `importer.adapters.ADAPTERS`（`biz_type` = spec.code）。

    **为什么注册点在这里而不是 `import_adapter.py` 顶部**：
    `importer.service` 在模块加载时就 import `importer.adapters`，若 `import_adapter` 反向
    import `importer.adapters` 会形成循环 import（`importer.adapters → ... → importer.service`）。
    而 `ledger.router` 是 `app/modules/registry.py` 里必被加载的模块，且在 `importer` 之后，
    所以把"消费 ADAPTERS 表"的动作放在这里安全；`import_adapter` 只提供表，不反向依赖。

    单张台账注册失败只记日志跳过（与 `_mount_all` 同口径），不能让一张台账拖垮应用启动。
    """
    from app.modules.importer.adapters import ADAPTERS
    from app.modules.ledger.constants import biz_type_of

    registered: list[str] = []
    try:
        from app.modules.ledger.import_adapter import register_ledger_adapters

        for adapter in register_ledger_adapters():
            registered.append(adapter.biz_type)
    except Exception as exc:  # noqa: BLE001
        logger.exception("台账导入适配器批量注册失败（已跳过）：%s", exc)
        return registered
    for spec in SPECS:
        if biz_type_of(spec.code) not in ADAPTERS:
            logger.warning("台账 %s 的导入适配器未注册成功（biz_type=%s）", spec.code, biz_type_of(spec.code))
    return registered


REGISTERED_BIZ_TYPES: list[str] = _register_adapters()


__all__ = ["MOUNTED", "REGISTERED_BIZ_TYPES", "REGISTRY", "router"]
