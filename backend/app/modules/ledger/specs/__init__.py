"""台账 spec 注册中心（docs/23a §13.1 第 4 步：**新增台账只加一行**）。

装台账时只在这里往 `_SPEC_LIST` 追加一行，框架代码一行都不用动：

```python
from app.modules.ledger.specs.delivery import DELIVERY_SPEC   # ← 新增台账：加一行 import
_SPEC_LIST: list[LedgerSpec] = [DELIVERY_SPEC]                # ← 再加一行登记
```

`SPECS` 的顺序 = 菜单排序参考 = `/ledger/specs` 返回顺序。
导入本模块即完成 `spec.REGISTRY` 登记（`_sync` 幂等保护见下）。
"""
from __future__ import annotations

from app.modules.ledger.spec import SPECS as _REGISTERED  # noqa: F401  (兼容旧导入路径)
from app.modules.ledger.spec import LedgerSpec, register
from app.modules.ledger.specs.delivery import DELIVERY_SPEC
from app.modules.ledger.specs.erratum import ERRATUM_SPEC
from app.modules.ledger.specs.tiansuan import TIANSUAN_SPEC

# ⚠️ 每张台账在这里登记一次。顺序 = 菜单顺序。
_SPEC_LIST: list[LedgerSpec] = [
    DELIVERY_SPEC,  # 下发台账（docs/23）—— S2 首张台账
    TIANSUAN_SPEC,  # 天算台账
    ERRATUM_SPEC,  # 勘误台账（2026-12-17 新增）
]


def _sync() -> list[LedgerSpec]:
    """把 `_SPEC_LIST` 登记进 `spec.REGISTRY`（重复调用安全）。"""
    from app.modules.ledger.spec import REGISTRY

    for s in _SPEC_LIST:
        if s.code not in REGISTRY:
            register(s)
    return list(_SPEC_LIST)


SPECS: list[LedgerSpec] = _sync()


__all__ = ["SPECS"]
