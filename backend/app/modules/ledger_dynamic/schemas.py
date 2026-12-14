"""动态台账入参 / 出参（docs/31 §7.2）。

⚠️ **所有编辑类 schema 必须 `extra="forbid"`**（AGENTS.md §1 v1.12 强制项）：
Pydantic 默认 `extra="ignore"` 会把后端不认识的字段**静默丢弃** —— 接口 200、界面提示"保存成功"、
实际什么都没改。本项目已因此连踩三次。`tests/test_edit_contract.py` 会扫描本文件。

⚠️ `code` **只在创建时出现**：它是 API 路径与前端 Tab key（§5.1），改它等于换一张台账。
更新 schema 里没有这个字段 + `extra="forbid"` → 传了就 422，不可能"静默改名"。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.ledger_dynamic.constants import (
    ALIAS_RE,
    CODE_RE,
    DEFAULT_MAX_ROWS,
    FILTER_MODE_SET,
    FILTER_NONE,
    KIND_SET,
    MAX_MAX_ROWS,
    MIN_MAX_ROWS,
    SQL_MAX_LEN,
)


class DynamicColIn(BaseModel):
    """一列的映射。"""

    model_config = ConfigDict(extra="forbid")

    alias: str = Field(min_length=1, max_length=64, description="SQL 结果里的列名")
    label: str = Field(min_length=1, max_length=64, description="中文标题")
    kind: str = Field(description="str/int/decimal/date/datetime/bool")
    visible: bool = True
    exportable: bool = True
    sortable: bool = False
    filter_mode: str = Field(default=FILTER_NONE, description="none/exact/like")
    sort: int = 0
    hint: str = Field(default="", max_length=200)

    @field_validator("alias")
    @classmethod
    def _check_alias(cls, v: str) -> str:
        v = (v or "").strip()
        if not ALIAS_RE.match(v):
            raise ValueError(f"列名 {v!r} 不合法：只允许字母/数字/下划线，且不能以数字开头（≤64 字符）")
        return v

    @field_validator("label")
    @classmethod
    def _check_label(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("中文标题不能为空")
        return v

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if v not in KIND_SET:
            raise ValueError(f"列类型 {v!r} 不合法，只允许：{', '.join(sorted(KIND_SET))}")
        return v

    @field_validator("filter_mode")
    @classmethod
    def _check_filter_mode(cls, v: str) -> str:
        v = (v or FILTER_NONE).strip().lower()
        if v not in FILTER_MODE_SET:
            raise ValueError(f"筛选方式 {v!r} 不合法，只允许：{', '.join(sorted(FILTER_MODE_SET))}")
        return v

    @field_validator("hint")
    @classmethod
    def _strip_hint(cls, v: str | None) -> str:
        return (v or "").strip()


class DynamicDefBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64, description="中文 Tab 名（同一宿主页面内唯一）")
    host_ledger_code: str = Field(min_length=1, max_length=48, description="挂到哪个台账页面（LedgerSpec.code）")
    ds_id: int = Field(gt=0, description="绑定的数据源 id")
    sql_text: str = Field(min_length=1, max_length=SQL_MAX_LEN, description="只读查询语句")
    description: str | None = Field(default=None, max_length=255)
    default_sort: str | None = Field(default=None, max_length=64, description="默认排序列别名，可带 - 前缀")
    max_rows: int = Field(default=DEFAULT_MAX_ROWS, ge=MIN_MAX_ROWS, le=MAX_MAX_ROWS)
    enabled: bool = True
    sort: int = 0
    columns: list[DynamicColIn] = Field(default_factory=list)

    @field_validator("name", "host_ledger_code")
    @classmethod
    def _strip_required(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("不能为空白")
        return v

    @field_validator("description")
    @classmethod
    def _strip_desc(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None

    @field_validator("default_sort")
    @classmethod
    def _strip_sort(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        return v or None


class DynamicDefCreateIn(DynamicDefBase):
    code: str = Field(min_length=1, max_length=48, description="台账编码 dl_xxx（创建后不可改）")

    @field_validator("code")
    @classmethod
    def _check_code(cls, v: str) -> str:
        v = (v or "").strip()
        if not CODE_RE.match(v):
            raise ValueError(f"台账编码 {v!r} 不合法：需形如 dl_order_stats（dl_ + 小写字母开头，≤48 字符）")
        return v


class DynamicDefUpdateIn(DynamicDefBase):
    """整体替换（PUT）：列映射也整体替换，不传 code。"""


class DynamicVerifyIn(BaseModel):
    """试跑（P2 的 `POST /ledger/dynamic/settings/verify` 用它）。

    只接受 `ds_id` + `sql_text`：**前端绝不直连数据源**，一切执行都在服务端闸门下（§8.4）。

    `def_id` 可选：改一张已有台账时传，服务端把结论写回 `last_verified_*`（配置页显示
    "这张台账还能跑通吗"）；新建时还没有 id，前端不传。
    """

    model_config = ConfigDict(extra="forbid")

    ds_id: int = Field(gt=0)
    sql_text: str = Field(min_length=1, max_length=SQL_MAX_LEN)
    limit: int = Field(default=20, ge=1, le=100)
    def_id: int | None = Field(default=None, ge=1, description="已有台账 id（传了就回写试跑结论）")


class DynamicColOut(BaseModel):
    id: int | None = None
    alias: str
    label: str
    kind: str
    visible: bool = True
    exportable: bool = True
    sortable: bool = False
    filter_mode: str = FILTER_NONE
    #: 派生：`filter_mode != none`（前端据此渲染筛选控件，与 `visible` 无关，见 §5.4）
    filterable: bool = False
    sort: int = 0
    hint: str = ""


class DynamicDefOut(BaseModel):
    id: int
    code: str
    name: str
    host_ledger_code: str
    ds_id: int
    sql_text: str
    description: str | None = None
    default_sort: str | None = None
    max_rows: int = DEFAULT_MAX_ROWS
    #: 实际生效的单页行数（`min(max_rows, 全局硬顶)`），前端提示用
    effective_max_rows: int | None = None
    enabled: bool = True
    sort: int = 0
    last_verified_at: datetime | None = None
    last_verified_ok: bool | None = None
    last_verified_msg: str | None = None
    created_by: int | None = None
    created_at: datetime | None = None
    updated_by: int | None = None
    updated_at: datetime | None = None
    columns: list[DynamicColOut] = Field(default_factory=list)


class DynamicVerifyOut(BaseModel):
    ok: bool
    elapsed_ms: int = 0
    columns: list[str] = Field(default_factory=list)
    sample: list[dict[str, Any]] = Field(default_factory=list)
    truncated: bool = False
    error_code: str | None = None
    message: str = ""
