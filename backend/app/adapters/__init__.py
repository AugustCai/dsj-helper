"""数据源适配器 SPI（backend-2）。

对外只需 import 本包：
    from app.adapters import get_adapter, ProbeRequest, AdapterResult

模块划分：
- `base.py`   SPI、结果模型、标识符白名单、错误分类、脱敏、增量计算
- `mysql.py`  MySQL 5.7/8.x（PyMySQL）
- `pg.py`     PostgreSQL 9.2+（psycopg2，pg_legacy/pg10 方言）
- `doris.py`  Doris（MySQL 协议 + SHOW PARTITIONS）
- `libra.py`  Libra（PG 9.2.4 内核，继承 PGAdapter）
- `registry.py` 按数据源类型查找
"""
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
    infer_max_kind,
    inferred_expected_partitions,
    quote_ident,
    quote_qualified,
    sanitize_error_message,
    stringify_value,
    to_epoch_seconds,
    validate_ident,
    values_equal,
)
from app.adapters.registry import (
    SUPPORTED_TYPES,
    adapter_types,
    get_adapter,
    normalize_type,
    register,
)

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
    "infer_max_kind",
    "inferred_expected_partitions",
    "normalize_type",
    "quote_ident",
    "quote_qualified",
    "register",
    "sanitize_error_message",
    "stringify_value",
    "to_epoch_seconds",
    "validate_ident",
    "values_equal",
]
