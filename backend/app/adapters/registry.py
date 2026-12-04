"""适配器注册表：按 `ds_datasource.type` 查找适配器实例。

用法：
    from app.adapters.registry import get_adapter
    adapter = get_adapter("mysql")
    res = adapter.probe(ProbeRequest(ds=..., resource=...))

新增方言：实现 `BaseAdapter` 子类并 `register(AdapterClass)`；可选覆盖 `dialect_json` 模板（不改代码）。
"""
from __future__ import annotations

from app.adapters.base import (
    AdapterError,
    BaseAdapter,
    Budget,
    CountStrategy,
    DataSourceConf,
    ErrorType,
    Mode,
    ObjectRef,
    PartitionInfo,
    ProbeRequest,
    ProbeResult,
    ResourceConf,
    TestResult,
    UpdateMode,
    classify_error,
    compute_changed,
    compute_deltas,
    quote_ident,
    sanitize_error_message,
    stringify_value,
    to_epoch_seconds,
    validate_ident,
)
from app.adapters.doris import DorisAdapter
from app.adapters.libra import LibraAdapter
from app.adapters.mysql import MySQLAdapter
from app.adapters.pg import PGAdapter

_REGISTRY: dict[str, type[BaseAdapter]] = {}
_INSTANCES: dict[str, BaseAdapter] = {}

# 数据源类型别名（前端/旧数据可能用 postgres/pg/postgresql）
ALIASES: dict[str, str] = {
    "mysql": "mysql",
    "mariadb": "mysql",
    "rds_mysql": "mysql",
    "pgsql": "pgsql",
    "pg": "pgsql",
    "postgres": "pgsql",
    "postgresql": "pgsql",
    "doris": "doris",
    "libra": "libra",
}

SUPPORTED_TYPES = ["mysql", "pgsql", "doris", "libra"]


def register(adapter_cls: type[BaseAdapter]) -> type[BaseAdapter]:
    _REGISTRY[adapter_cls.type] = adapter_cls
    return adapter_cls


def normalize_type(ds_type: str | None) -> str:
    t = (ds_type or "").strip().lower()
    return ALIASES.get(t, t)


def get_adapter(ds_type: str | None) -> BaseAdapter:
    """返回适配器实例；不支持的类型抛 ValueError（带原文以便 422 提示）。"""
    key = normalize_type(ds_type)
    cls = _REGISTRY.get(key)
    if cls is None:
        raise ValueError(f"不支持的数据源类型：{ds_type!r}（可选：{', '.join(sorted(_REGISTRY))}）")
    inst = _INSTANCES.get(key)
    if inst is None:
        inst = cls()
        _INSTANCES[key] = inst
    return inst


def adapter_types() -> list[str]:
    return sorted(_REGISTRY)


register(MySQLAdapter)
register(PGAdapter)
register(DorisAdapter)
register(LibraAdapter)

__all__ = [
    "AdapterError",
    "BaseAdapter",
    "Budget",
    "CountStrategy",
    "DataSourceConf",
    "ErrorType",
    "Mode",
    "ObjectRef",
    "PartitionInfo",
    "ProbeRequest",
    "ProbeResult",
    "ResourceConf",
    "SUPPORTED_TYPES",
    "TestResult",
    "UpdateMode",
    "adapter_types",
    "classify_error",
    "compute_changed",
    "compute_deltas",
    "get_adapter",
    "normalize_type",
    "quote_ident",
    "register",
    "sanitize_error_message",
    "stringify_value",
    "to_epoch_seconds",
    "validate_ident",
]
