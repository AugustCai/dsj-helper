"""内置台账配置层常量（docs/33）。"""
from __future__ import annotations

from app.modules.ledger.spec import KIND_BOOL, KIND_CHOICE, KIND_DATE, KIND_DATETIME, KIND_INT, KIND_STR, KIND_TEXT

#: 每张内置台账最多自定义字段数（防 UI / 查询失控，docs/33 §3.3）
CUSTOM_FIELD_LIMIT = 30

#: 自定义字段 key 前缀（自动生成，创建后不可改）
CUSTOM_KEY_PREFIX = "cf_"

#: 自定义字段类型（7 种可编辑 kind；不含派生列 link/multilink）
CUSTOM_KINDS: tuple[str, ...] = (
    KIND_STR,
    KIND_INT,
    KIND_DATE,
    KIND_DATETIME,
    KIND_CHOICE,
    KIND_BOOL,
    KIND_TEXT,
)

#: 文本长度限制（docs/33 §6.1）
STR_MAX_LEN_DEFAULT = 255
STR_MAX_LEN_LIMIT = 1024
TEXT_MAX_LEN_DEFAULT = 2000
TEXT_MAX_LEN_LIMIT = 2000

#: 自定义字段审计 target_type（与内置配置共用）
AUDIT_TARGET_TYPE = "ledger_builtin_cfg"
AUDIT_ACTION_CREATE = "ledger_builtin.custom_field.create"
AUDIT_ACTION_UPDATE = "ledger_builtin.custom_field.update"
AUDIT_ACTION_DELETE = "ledger_builtin.custom_field.delete"

__all__ = [
    "AUDIT_ACTION_CREATE",
    "AUDIT_ACTION_DELETE",
    "AUDIT_ACTION_UPDATE",
    "AUDIT_TARGET_TYPE",
    "CUSTOM_FIELD_LIMIT",
    "CUSTOM_KEY_PREFIX",
    "CUSTOM_KINDS",
    "STR_MAX_LEN_DEFAULT",
    "STR_MAX_LEN_LIMIT",
    "TEXT_MAX_LEN_DEFAULT",
    "TEXT_MAX_LEN_LIMIT",
]
