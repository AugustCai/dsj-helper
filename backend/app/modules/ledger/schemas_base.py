"""由 `LedgerSpec` 动态生成 Pydantic 入参模型（docs/23a §4.2「POST/PUT 由 spec 生成」）。

## 为什么必须 `extra="forbid"`（AGENTS.md v1.12 强制）

Pydantic 默认 `extra="ignore"` 会把**后端不认识的字段静默丢弃**：接口照样 200、界面提示
"保存成功"，但实际没改。本项目因此连踩三次（`role_ids`/`enabled`/`data_scope`）。
台账是配置驱动的，**字段名写错的风险比手写模块更高**（前端从 `/ledger/meta` 拿 key，
后端从 spec 拿 key，两边不同源就会静默丢数据），所以必须 forbid —— 宁可 422 也不要静默不生效。

`tests/test_edit_contract.py` 会扫描本模块保证所有生成的模型都开了 forbid。

## 生成规则（全部由 FieldDef 驱动，spec 里不写一行校验代码）

| FieldDef | 生成的 Pydantic 约束 |
|---|---|
| `kind=str/text` | `str` + `max_length=max_len` + `pattern` |
| `kind=int` | `int` + `ge=min_value` + `le=max_value` |
| `kind=bool` | `bool` |
| `kind=choice` | `str` + `in` 校验（**码值或中文都接受**，落库统一码值） |
| `kind=date/datetime` | `date` / `datetime`（接受 `YYYY-MM-DD` 与带时分的 ISO） |
| `required=True` | 必填；否则默认 `None` |
| 非必填 `str` | 允许 `""` → 由 service 归一为 `None` |

时间列的**零时点归一**不在这里做（schema 只负责"能解析成时间"），
统一在 `service_base.coerce_value()` 里走 `core/timeutil.local_day_start_utc()`，
保证**建/改/导入/筛选**四个入口同一口径（docs/23 §3.4）。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, create_model

from app.modules.ledger.spec import (
    FIELD_KIND_DERIVED,
    KIND_BOOL,
    KIND_CHOICE,
    KIND_DATE,
    KIND_DATETIME,
    KIND_INT,
    KIND_STR,
    KIND_TEXT,
    FieldDef,
    LedgerSpec,
)

_SCHEMA_CACHE: dict[str, type[BaseModel]] = {}


def _python_type(f: FieldDef) -> Any:
    if f.kind == KIND_INT:
        return int
    if f.kind == KIND_BOOL:
        return bool
    if f.kind == KIND_DATE:
        return date
    if f.kind == KIND_DATETIME:
        return datetime
    # str / text / choice
    return str


def _field_kwargs(f: FieldDef) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"description": f.hint or f.label}
    if f.kind in (KIND_STR, KIND_TEXT):
        if f.max_len is not None:
            kwargs["max_length"] = int(f.max_len)
        if f.pattern:
            kwargs["pattern"] = f.pattern
    elif f.kind == KIND_INT:
        if f.min_value is not None:
            kwargs["ge"] = int(f.min_value)
        if f.max_value is not None:
            kwargs["le"] = int(f.max_value)
    return kwargs


def _choice_validator(f: FieldDef):
    """choice 列：接受码值或中文，输出**码值**（用 `BeforeValidator` 生成，见 `_annotated`）。"""
    allowed = tuple(str(v) for v, _ in f.choices)

    def _go(value: Any) -> Any:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        hit = f.choice_value(text)
        if hit is None:
            raise ValueError(f"{f.label}只能是 {'/'.join(allowed)} 之一（或对应中文）")
        return hit

    return _go


def _str_normalizer(f: FieldDef):
    """非必填 str/text：空串归一为 None（`receiver_contact` 这类"可选自由文本"约定，docs/23 §5.2）。

    必填 str 的空串 → 报错（"填了空白"不该通过必填校验）。
    """

    def _go(value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        text = value.strip()
        if text == "":
            if f.required:
                raise ValueError(f"{f.label}不能为空")
            return None
        return text

    return _go


def _date_truncator(f: FieldDef):
    """`kind=date` 的归一器：**带时分一律截断为当天**，不报错（docs/23 §3.4「日精度」）。

    为什么必须显式做：pydantic 把 `date` 字段收到 `datetime`（含时分）时会直接抛
    `date_from_datetime_inexact`（422）。而业务口径是"前端/导入可能带时分，**归约到日**、
    不拒绝"——`2026-12-10T15:30` 应落成 `2026-12-10`，而不是让用户看到参数校验失败。

    时区口径：入参视为**业务自然日**（前端已按北京时间选日期），这里只取日期部分，
    不做任何时区换算（换算统一在 `service_base.coerce_value()` → `local_day_start_utc()`）。
    """
    from datetime import date as _date, datetime as _datetime

    def _go(v: Any) -> Any:
        if v is None or v == "":
            return None
        if isinstance(v, _datetime):
            return v.date()
        if isinstance(v, _date):
            return v
        if isinstance(v, str):
            s = v.strip()
            if not s:
                return None
            # "2026-12-10 15:30" / "2026-12-10T15:30:00" → 取日期段
            for sep in ("T", " "):
                if sep in s:
                    s = s.split(sep, 1)[0]
                    break
            try:
                return _date.fromisoformat(s)
            except ValueError:
                raise ValueError(f"{f.label}日期格式无法识别：{v}")
        return v

    return _go


def _annotated(py: Any, f: FieldDef) -> Any:
    """给字段类型挂 `BeforeValidator`。

    ⚠️ 必须用 `Annotated[...]` 而不是"类上挂 `@field_validator`"：`create_model` 动态建类时
    类体装饰器无处可挂，历史上这里一度**静默失效**（choice 中文没转码值、空串没归 None），
    所以测试里对这两条都有断言（`test_choice_accepts_cn_label_and_outputs_code` 等）。
    """
    if f.kind == KIND_CHOICE:
        return Annotated[py, BeforeValidator(_choice_validator(f))]
    if f.kind in (KIND_STR, KIND_TEXT):
        return Annotated[py, BeforeValidator(_str_normalizer(f))]
    if f.kind == KIND_DATE:
        return Annotated[py, BeforeValidator(_date_truncator(f))]
    return py


def build_in_schema(spec: LedgerSpec, *, name: str | None = None, partial: bool = False) -> type[BaseModel]:
    """按 spec 生成入参模型（**`extra="forbid"`**）。

    - `partial=True` 生成 `XxxPatchIn`（全部字段可选，用于 PUT 局部更新 / 导入）；
    - 生成结果按 `(code, 配置指纹, partial)` 缓存，重复调用返回同一个类（`isinstance` 判定稳定）。
      **配置指纹**来自 `ResolvedLedger.config_fingerprint`（docs/33 P1）：字段显示/隐藏/新增变化后
      缓存 key 自动变化，不会拿旧 schema 校验新配置（不能只按 code 缓存）。
    """
    cfg_fp = getattr(spec, "config_fingerprint", None) or "default"
    cache_key = f"{spec.code}:{cfg_fp}:{'patch' if partial else 'full'}"
    cached = _SCHEMA_CACHE.get(cache_key)
    if cached is not None:
        return cached

    model_name = name or (_pascal(spec.code) + ("PatchIn" if partial else "In"))
    fields: dict[str, Any] = {}
    for f in spec.fields:
        # 派生列（link/multilink）与只读列（审计列 id/created_at/updated_at）都不进写接口：
        # 前者库里没有这一列，后者由框架自动维护（提交了应显式 422，而不是静默丢弃）。
        if not f.is_writable:
            continue
        py = _python_type(f)
        kwargs = _field_kwargs(f)
        if partial or not f.required:
            # 归一器必须挂在**整个**字段类型上（含 `| None`）：pydantic 会先按联合分支
            # 选择兜底类型，挂在内层 `Annotated` 上的 BeforeValidator 会被跳过。
            # 两个归一函数自身对 `None` 是安全的（先判 None 直接返回）。
            t = _annotated(py | None, f)
            fields[f.key] = (t, Field(default=f.default, **kwargs))
        else:
            fields[f.key] = (_annotated(py, f), Field(..., **kwargs))

    # ⚠️ 核心：extra="forbid"。字段名写错 → 422，绝不静默丢弃（AGENTS.md v1.12）
    model_config = ConfigDict(extra="forbid")
    model = create_model(  # type: ignore[call-overload]
        model_name,
        __config__=model_config,
        __module__=__name__,
        **fields,
    )
    _SCHEMA_CACHE[cache_key] = model
    return model


def clear_schema_cache() -> None:
    """测试用：清缓存（spec 单元测试构造同名 demo spec 时避免串味）。"""
    _SCHEMA_CACHE.clear()


def _pascal(code: str) -> str:
    return "".join(part.capitalize() for part in str(code).replace("-", "_").split("_") if part) or "Ledger"


# ====================================================================== 请求体基类
class LedgerTaskIdsMixin(BaseModel):
    """需要挂任务的台账，写接口的 `task_ids` 约定（docs/23 §5.2/§5.4）。

    - `POST /{base}`：`task_ids` 传了 → 建关联；
    - `PUT /{base}/{id}`：**传了就整体替换**，不传（None）则保持原关联不动；
    - `POST /{id}/tasks`：**追加**。
    上限取 `spec.task_link.limit`（每张台账自己的配置，不是全局常量）。
    """

    model_config = ConfigDict(extra="forbid")

    task_ids: list[int] | None = Field(default=None, description="关联任务 id（去重后校验上限）")


__all__ = [
    "build_in_schema",
    "clear_schema_cache",
    "LedgerTaskIdsMixin",
]
