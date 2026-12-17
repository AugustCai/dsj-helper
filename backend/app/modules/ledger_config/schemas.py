"""内置台账配置入参（docs/33 §9.2）。

⚠️ 全部 `extra="forbid"`（AGENTS.md v1.12 强制）：多带字段直接 422，绝不静默忽略。
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class BuiltinViewUpdateIn(BaseModel):
    """保存台账级显示配置：`tab_name`（仅 Tab）/ `default_sort`（可空 = 恢复默认）。"""

    model_config = ConfigDict(extra="forbid")

    tab_name: str | None = Field(default=None, max_length=64, description="Tab 文案；空 = 用 spec.title")
    default_sort: str | None = Field(
        default=None, max_length=128, description="默认排序（如 -delivered_at）；空 = 用 spec.default_sort"
    )


class BuiltinFieldItemIn(BaseModel):
    """单个内置字段的显示/行为覆盖项。"""

    model_config = ConfigDict(extra="forbid")

    field_key: str = Field(min_length=1, max_length=64, description="spec 里的内置字段 key")
    label: str = Field(min_length=1, max_length=64, description="显示名（非空）")
    visible: bool = Field(default=True, description="显示开关")
    sort: int = Field(ge=0, le=9999, description="显示顺序（从 0 起）")
    sortable: bool = Field(default=False, description="是否可排序")
    filterable: bool = Field(default=False, description="是否可筛选")
    searchable: bool = Field(default=False, description="是否进关键词搜索")


class BuiltinFieldsUpdateIn(BaseModel):
    """整体保存内置字段覆盖（必须覆盖该台账全部内置字段，一个不多一个不少）。"""

    model_config = ConfigDict(extra="forbid")

    fields: list[BuiltinFieldItemIn] = Field(min_length=1, max_length=100, description="全部内置字段的覆盖设置")


# ====================================================================== P2 自定义字段
class CustomChoiceIn(BaseModel):
    """`choice` 自定义字段的一个选项。"""

    model_config = ConfigDict(extra="forbid")

    value: str = Field(min_length=1, max_length=32, description="码值（入库）")
    label: str = Field(min_length=1, max_length=64, description="中文显示")


class CustomFieldCreateIn(BaseModel):
    """新增自定义字段（docs/33 §6）。`field_key` 由后端自动生成 `cf_*`，不接受外部传入。"""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=64, description="显示名（同一台账可见字段内唯一）")
    kind: str = Field(min_length=1, max_length=16, description="str/int/date/datetime/choice/bool/text")
    required: bool = Field(default=False, description="是否必填")
    visible: bool = Field(default=True, description="是否显示")
    sort: int | None = Field(default=None, ge=0, le=9999, description="显示顺序（空=排最后）")
    sortable: bool = Field(default=True, description="是否可排序")
    filterable: bool = Field(default=True, description="是否可筛选（text 自动关闭）")
    searchable: bool = Field(default=False, description="是否进关键词搜索（仅 str/text）")
    max_len: int | None = Field(default=None, ge=1, le=2000, description="str/text 最大长度")
    min_value: int | None = Field(default=None, description="int 最小值")
    max_value: int | None = Field(default=None, description="int 最大值")
    pattern: str | None = Field(default=None, max_length=255, description="str 正则")
    choices: list[CustomChoiceIn] | None = Field(default=None, description="choice 选项")
    hint: str = Field(default="", max_length=200, description="提示文案（choice 必填）")
    default_value: str | None = Field(default=None, max_length=2000, description="默认值")


class CustomFieldUpdateIn(BaseModel):
    """编辑自定义字段（`kind` / `field_key` 不可改；未传的字段保持原值，nullable 字段传 null 表示清空）。"""

    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, min_length=1, max_length=64)
    required: bool | None = None
    visible: bool | None = None
    sort: int | None = Field(default=None, ge=0, le=9999)
    sortable: bool | None = None
    filterable: bool | None = None
    searchable: bool | None = None
    max_len: int | None = Field(default=None, ge=1, le=2000)
    min_value: int | None = None
    max_value: int | None = None
    pattern: str | None = Field(default=None, max_length=255)
    choices: list[CustomChoiceIn] | None = None
    hint: str | None = Field(default=None, max_length=200)
    default_value: str | None = Field(default=None, max_length=2000)
