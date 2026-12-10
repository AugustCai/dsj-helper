"""台账 spec 注册中心（docs/23a §13.1 第 4 步：**新增台账只加一行**）。

```python
# 本期（S1 框架阶段）为空：还没有装任何具体台账。
# 装台账时只在这里追加一行（+ 一行改 docs），框架代码一行都不用动：
from app.modules.ledger.specs.delivery import DELIVERY_SPEC

SPECS: list[LedgerSpec] = [DELIVERY_SPEC]
```

`SPECS` 的顺序 = 菜单排序参考 = `/ledger/specs` 返回顺序。
导入本模块即完成 `spec.REGISTRY` 登记（`register_all` 幂等保护见下）。
"""
from __future__ import annotations

from app.modules.ledger.spec import SPECS as _REGISTERED
from app.modules.ledger.spec import LedgerSpec, register

# ⚠️ 每张台账在这里登记一次。**框架阶段为空列表**（连一个"示例台账"都不装：
# 装示例台账会让生产库多一张空表，且 `test_ledger_framework.py` 用测试内构造的 demo spec 覆盖，
# 不污染真实 SPECS）。
_SPEC_LIST: list[LedgerSpec] = []


def _sync() -> list[LedgerSpec]:
    """把 `_SPEC_LIST` 登记进 `spec.REGISTRY`（重复调用安全）。"""
    from app.modules.ledger.spec import REGISTRY

    for s in _SPEC_LIST:
        if s.code not in REGISTRY:
            register(s)
    return list(_SPEC_LIST)


SPECS: list[LedgerSpec] = _sync()


__all__ = ["SPECS"]
