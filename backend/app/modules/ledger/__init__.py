"""台账平台框架（docs/23a）：**Spec 声明一切，框架提供一切**。

## 三层分离（docs/23a §2）

```
① Spec 层（纯声明）   LedgerSpec = 字段 + 校验 + 列 + 权限 key + 菜单 + 可选任务挂接
                      ↓ 被 ② 消费
② 公式层（一次写，N 复用）  service_base / router_base / excel / import_adapter
                      ↓
③ 数据层（每台账一张表）     ledger_delivery / ledger_fault / ...
```

## 模块清单

| 文件 | 职责 | 谁维护 |
|---|---|---|
| `spec.py` | `FieldDef` / `LedgerSpec` / `TaskLinkSpec` / `REGISTRY` / `get_spec` | 框架（S1-b） |
| `specs/` | 各台账的 spec + model（本期为空） | 每张台账（S2…） |
| `constants.py` | `EXPORT_MAX_ROWS` / `IMPORT_MAX_BYTES` / `BULK_MAX_IDS` | 框架（S1-b） |
| `models_base.py` | `LedgerBase`（`PkMixin` + 4 审计列） | 框架（S1-b） |
| `schemas_base.py` | `build_in_schema(spec)`（**`extra="forbid"`**） | 框架（S1-b） |
| `service_base.py` | 通用 CRUD / 筛选 / 排序 / 分页 / 序列化 / 审计 | 框架（S1-b） |
| `task_link.py` | 台账↔任务 N:M 挂接（由 `TaskLinkSpec` 驱动，上限取 spec） | 框架（S1-b） |
| `router_base.py` | `build_router(spec)`：**静态路径恒定先于 `{id}`** | 框架（S1-b） |
| `router.py` | `GET /ledger/meta/{code}` + 按 `SPECS` 循环挂载 | 框架（S1-b） |
| `import_adapter.py` | 导入解析器（importer 协议） | **S1-c** |
| `import_service.py` | `POST {base}/import` 提交入口 | **S1-c** |
| `excel.py` | 导出/模板/失败明细引擎 | **S1-c** |

## 新增一张台账（docs/23a §13 七步，无需改框架）

1. `specs/<code>.py` 写 `LedgerSpec` + `LedgerBase` 子类 +（可选）关联表；
2. 迁移建表；
3. `specs/__init__.py` 的 `_SPEC_LIST` 加一行；
4. `importer` 的 `ADAPTERS` 加一行（`build_ledger_adapter(spec)`）；
5. `permission_def.py` 用 `spec.page_key` / `spec.action_key(verb)` 生成页面与 5 个操作码；
6. 前端路由加一行（复用 `LedgerPage.vue`，`props: { code }`）；
7. `tests/test_ledger_<code>.py` 只写业务特有断言（通用能力自动被参数化套件覆盖）。
"""
from __future__ import annotations

from app.modules.ledger.spec import (
    ALLOWED_KINDS,
    REGISTRY,
    SPECS,
    FieldDef,
    LedgerSpec,
    TaskLinkSpec,
    get_spec,
    register,
)

# 导入 specs 包即完成登记（新增台账只需改 specs/__init__.py）
from app.modules.ledger import specs as _specs  # noqa: E402,F401 - 导入即完成登记
from app.modules.ledger.specs import SPECS as _SPECS_FROM_PACKAGE  # noqa: E402

#: 权威的已登记台账列表（空 = 框架阶段还没装台账）
LEDGER_SPECS = _SPECS_FROM_PACKAGE

__all__ = [
    "ALLOWED_KINDS",
    "LEDGER_SPECS",
    "REGISTRY",
    "SPECS",
    "FieldDef",
    "LedgerSpec",
    "TaskLinkSpec",
    "get_spec",
    "register",
]
