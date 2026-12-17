"""通用导入适配器（importer 的 `ImportAdapter` 协议，docs/23a §4.4）：**一份代码覆盖全部台账**。

本文件提供三件事：

1. `LedgerImportAdapter` —— 把某张台账的 spec 包装成 importer 可调度的适配器；
2. `build_ledger_adapter(spec)` 工厂 + `build_adapters()` 批量映射表（新增台账**一行注册**）；
3. `build_import_template(spec)` 导入模板 xlsx（表头取自 `spec.fields[].label`，与导出同源）。

## importer 侧的接口约定（`importer/service.py:_run_claimed` 是唯一消费者）

| 成员 | 约定 |
|---|---|
| `biz_type` | `spec.code`（`ledger_delivery`），= `import_job.biz_type` = `ADAPTERS` key |
| `action_code` | `spec.action_code("import")`（`ledger_delivery:import`） |
| `open(stream)` | `(worksheet, col_index, workbook)`；**`read_only=True` 逐行**（docs/23 §7.1） |
| `iter_rows(ws, col)` | `(Excel 行号, 行元组)`，**跳过全空行**（用户常在表尾留空行） |
| `parse_row(db,row,col,user)` | `{"ok": bool, "error": str | None}`，**单行失败绝不抛异常**（抛了整份导入判失败）；** 绝不改关联任务**（docs/23 §7.12） |
| `reset()` | 每个任务开始时清上下文（本实现几乎无状态，只为对齐协议） |

## 三条"绝不"（每条都有测试守）

1. **表头缺任一必填列 → 整份 422**（在 `open()` 抛出，进不了队列，docs/23 §5.3）；
2. **`importable=False` 的列（如「下发任务名称」超链接列）显式忽略、不校验、不报错**
   （`data_only=True` 读出来是公式字符串，docs/23 §7.2）——这是 spec 配置项，不是特判；
3. **逐行独立**：每行一个 savepoint，单行失败只进失败明细（`importer.build_error_workbook`），
   不影响其它行；值归一一律走 `import_service.parse_cell()` → `service_base.coerce_value()`
   （时区换算只有一处，docs/23 §3.4）。
"""
from __future__ import annotations

import re
from typing import Any, Iterator

from app.core.errors import AppError, validation_error
from app.core.logging import get_logger
from app.modules.ledger.constants import IMPORT_MAX_BYTES, biz_type_of
from app.modules.ledger.spec import KIND_CHOICE, KIND_INT, LedgerSpec
from app.modules.ledger import import_service

logger = get_logger(__name__)

EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

#: 表头去 `*` / 空白 / 全角括号，统一小写后比较（`主题*` / `主题 ` / `SUBJECT` 都能认）
_HEADER_STRIP_RE = re.compile(r"[\s*＊:：]")
#: 导入模板表尾的「示例行」标记值（写进示例行第 2 列的备注里，解析时整行跳过）
SAMPLE_MARK = "__SAMPLE__"


def _norm_header(text: Any) -> str:
    """表头归一：去空白/星号/冒号、全角转半角括号、小写。"""
    if text is None:
        return ""
    return _HEADER_STRIP_RE.sub("", str(text)).replace("（", "(").replace("）", ")").lower()


def _display(raw: Any) -> str:
    text = "" if raw is None else str(raw).replace("\n", " ").strip()
    return (text[:40] + "…") if len(text) > 40 else text


class LedgerImportAdapter:
    """把某张台账的 spec 包装成 importer 可调度的适配器（实现 `ImportAdapter` 协议）。

    importer 的 worker **只负责调度**（认领/进度/取消/失败明细/文件清理），
    解析细节全部委托给本类 —— 这样新增台账不用复制 100 行 `_run_claimed` 代码。
    """

    def __init__(self, spec: LedgerSpec) -> None:
        #: 注册时的 spec（可能被 `bind_db()` 换成按当次配置解析的 `ResolvedLedger`）
        self.base_spec = spec
        self.spec = spec
        self.biz_type = biz_type_of(spec.code)
        self.action_code = spec.action_code("import")
        #: 任务级统计（`parse_row` 累积，**不落库字段**）：新增/更新/失败 → 供导入汇总审计
        self.stats: dict[str, int] = {"created": 0, "updated": 0, "failed": 0}
        #: 上一次导入使用的 `biz_type`（保持 spec.code，测试可断言）
        self._last_col_index: dict[str, int] | None = None

    # ------------------------------------------------------------ 内置台账配置（docs/33 P1）
    def bind_db(self, db: Any) -> None:
        """把当次任务会话绑定到适配器，并按**当前**内置台账配置解析生效字段。

        导入 worker 是长驻进程、适配器在启动时注册一次；而台账设置里的显隐/改名/顺序
        可以随时改（配置即生效）。`importer._run_claimed` 认领任务后会调用本钩子（若存在），
        因此每次导入都按执行时的生效字段解析（隐藏列不进匹配表 → 被忽略）。
        """
        from app.modules.ledger_config.resolver import ResolvedLedger, resolve_spec

        base = self.base_spec.spec if isinstance(self.base_spec, ResolvedLedger) else self.base_spec
        self.spec = resolve_spec(db, base)

    # ------------------------------------------------------------ 生命周期
    def reset(self) -> None:
        """每个任务开始时清上下文（importer 在 `_run_claimed` 开头调用一次）。

        ⚠️ 不清 `self.spec`：`bind_db()` 在 `reset()` 之后调用，会按当次配置重新解析；
        直接驱动适配器的单测（不调 `bind_db`）继续用构造时的 spec。
        """
        self.stats = {"created": 0, "updated": 0, "failed": 0}
        self._last_col_index = None

    # ------------------------------------------------------------ importer 协议
    def open(self, stream: Any) -> tuple[Any, dict[str, int], Any]:
        """打开 Excel，返回 `(worksheet, col_index, workbook)`。**read_only 逐行**。

        表头解析在这里做：**缺任一必填列 → 422**（`VALIDATION_ERROR`），
        文件损坏/不是 xlsx 也在这里给出明确的 422，不进队列。
        """
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException

        try:
            wb = load_workbook(stream, read_only=True, data_only=True)
        except InvalidFileException as exc:
            raise validation_error("无法读取导入文件：请使用本页下载的 xlsx 模板填写后上传") from exc
        except Exception as exc:  # noqa: BLE001 - 坏文件/加密文件统一给可读提示
            raise validation_error(f"无法读取导入文件（{type(exc).__name__}）：请确认是 xlsx 格式") from exc

        try:
            ws = wb.worksheets[0]
            header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
            col_index = self.match_headers(header_row)
        except Exception:
            try:
                wb.close()
            except Exception:  # noqa: BLE001
                pass
            raise
        self._last_col_index = dict(col_index)
        return ws, col_index, wb

    def iter_rows(self, ws: Any, col_index: dict[str, int]) -> Iterator[tuple[int, tuple]]:
        """逐行产出 `(Excel 行号, 行元组)`，**跳过全空行与模板示例行**。

        ⚠️ 必须懒迭代：`importer` 每 500 行 flush 一次进度、检查取消；
        这里 `list(...)` 一次会把 500MB 台账读进内存（docs/23 §7.1）。
        """
        for idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if not row or all(_blank(v) for v in row):
                continue
            if _is_sample_row(row, col_index):
                continue
            yield idx, tuple(row)

    def parse_row(self, db: Any, row: tuple, col_index: dict[str, int], user: Any) -> dict[str, Any]:
        """解析并落库一行，返回 `{"ok": bool, "error": str | None}`。**绝不抛异常**。

        - 每行一个 savepoint：失败只回滚这一行，其它行照常提交（docs/23 §5.3）；
        - **绝不改关联任务**（不调 `task_link.*`，docs/23 §7.12）；
        - 去重键 `(subject, receiver, ..., 时间列)` — 由 spec 里 `required` 的文本列 + 第一个
          时间列组成（docs/23 §5.3「已存在 → 更新」），每张台账自动适用。
        """
        try:
            with db.begin_nested() if db.in_transaction() else _null_ctx():
                payload = import_service.parse_row_values(self.spec, row, col_index)
                # 必填按"本行 + 默认值"判定（空白单元格不覆盖默认值）
                merged = self._merge_defaults(payload)
                from app.modules.ledger import service_base as svc

                svc.validate_required(self.spec, merged)
                model = self.spec.resolve_model()
                builtin_payload, custom_payload = svc.split_custom_payload(self.spec, merged)
                existing = self._find_existing(db, model, merged)
                if existing is not None:
                    for key, value in builtin_payload.items():
                        setattr(existing, key, value)
                    existing.updated_by = getattr(user, "id", None)
                    from app.core.timeutil import now_utc

                    existing.updated_at = now_utc()
                    db.flush()
                    if custom_payload:
                        svc.write_custom_values(db, self.spec, int(existing.id), custom_payload)
                    self.stats["updated"] += 1
                else:
                    from app.core.timeutil import now_utc

                    created = model(
                        **builtin_payload,
                        created_by=getattr(user, "id", None),
                        created_at=now_utc(),
                        updated_at=now_utc(),
                    )
                    db.add(created)
                    db.flush()
                    if custom_payload:
                        svc.write_custom_values(db, self.spec, int(created.id), custom_payload)
                    self.stats["created"] += 1
                db.flush()
            return {"ok": True, "error": None}
        except AppError as exc:
            self.stats["failed"] += 1
            return {"ok": False, "error": (exc.message or str(exc))[:300]}
        except Exception as exc:  # noqa: BLE001 - 单行失败绝不能抛出（否则整份导入判失败）
            self.stats["failed"] += 1
            logger.warning("%s导入单行失败：%s", self.spec.title, exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}

    # ------------------------------------------------------------ 表头匹配
    def header_titles(self) -> list[str]:
        """导入模板表头（**与导出同源**：`spec.fields[].label`，可导入列 + 必填加 `*`）。"""
        return [f"{f.label}*" if f.required else f.label for f in self.spec.importable_fields]

    def column_aliases(self) -> dict[str, str]:
        """表头 → 字段 key 的匹配表（中文显示名 / 英文 key / 旧表头别名）。

        - 内置字段改显示名后，**原 spec label 继续作为别名**（旧模板仍可导入，docs/33 §5.2）；
        - `spec.import_header_aliases` 保持不变（如台账业务别名）。
        """
        out: dict[str, str] = {}
        current = self.spec.importable_fields
        for f in current:
            out[f.label] = f.key
            out[f.key] = f.key
        orig = getattr(self.spec, "orig_spec", None)
        if orig is not None and orig is not self.spec:
            current_keys = {f.key for f in current}
            for f in orig.fields:
                if f.key in current_keys:
                    out.setdefault(f.label, f.key)
        for alias, target in (self.spec.import_header_aliases or {}).items():
            out[alias] = target
        return out

    def match_headers(self, header_row: Any) -> dict[str, int]:
        """表头行 → `{字段 key: 列下标}`。**顺序无关**，认：`标签*` / `标签` / 英文 key / 别名。

        - 缺任一**必填可导入列** → 422 `VALIDATION_ERROR`（`missing` 给出中文列名）；
        - 一个可导入列都没匹配上 → 422（名字/列全错，别让用户等到 worker 里才发现）；
        - `importable=False` 的列（如超链接列）**不在匹配表里** → 天然被忽略、不报错。
        """
        lookup: dict[str, str] = {_norm_header(k): v for k, v in self.column_aliases().items()}
        field_by_key = {f.key: f for f in self.spec.importable_fields}
        col_index: dict[str, int] = {}
        unknown: list[str] = []
        for idx, raw in enumerate(header_row or ()):
            if _blank(raw):
                continue
            key = lookup.get(_norm_header(raw))
            if key is None or key not in field_by_key:
                if not _blank(raw):
                    unknown.append(str(raw).strip())
                continue
            if key not in col_index:  # 重复列：取第一列（Excel 用户常复制出重复列）
                col_index[key] = idx

        missing = [f for f in self.spec.importable_fields if f.required and f.key not in col_index]
        if missing:
            raise AppError(
                "VALIDATION_ERROR",
                "导入文件缺少必填列："
                + "、".join(f.label for f in missing)
                + "。请下载导入模板后按模板表头填写（表头可调换顺序）",
                422,
                {
                    "code": self.spec.code,
                    "missing": [f.label for f in missing],
                    "missing_keys": [f.key for f in missing],
                    "found": list(col_index),
                    "expected": self.header_titles(),
                },
            )
        if not col_index:
            raise AppError(
                "VALIDATION_ERROR",
                f"导入文件的表头无法识别（没有匹配到{self.spec.title}的任何一列）",
                422,
                {"code": self.spec.code, "found": unknown[:20], "expected": self.header_titles()},
            )
        if unknown:
            logger.info("%s导入：忽略未识别列 %s", self.spec.title, unknown[:10])
        return col_index

    # ------------------------------------------------------------ 内部
    def _merge_defaults(self, payload: dict[str, Any]) -> dict[str, Any]:
        """本行值 + spec 默认值 → 完整 payload（**不做二次归一**，默认值在 spec 里已校验过）。"""
        from app.modules.ledger import service_base as svc

        merged = dict(payload)
        for f in self.spec.fields:
            if f.key in merged:
                continue
            if f.default is not None:
                merged[f.key] = svc.coerce_value(f, f.default)
        return merged

    def _find_existing(self, db: Any, model: Any, payload: dict[str, Any]) -> Any:
        """按 `(必填文本列..., 第一个时间列)` 查已存在行 → 有则更新（docs/23 §5.3 去重/更新）。"""
        from sqlalchemy import and_, select

        keys = self.dedup_keys()
        clauses = []
        for key in keys:
            if key not in payload:
                clauses = []
                break
            value = payload[key]
            if value is None:
                clauses = []
                break
            clauses.append(getattr(model, key) == value)
        if not clauses:
            return None
        return db.execute(select(model).where(and_(*clauses)).limit(1)).scalars().first()

    def dedup_keys(self) -> tuple[str, ...]:
        """去重键：必填的**内置**「文本/choice/int」列 + 第一个**内置**时间列（自定义字段不参与去重）。"""
        from app.modules.ledger.spec import KIND_DATE, KIND_DATETIME, KIND_STR, KIND_TEXT

        custom_keys = set(getattr(self.spec, "custom_defs", None) or {})
        keys = [
            f.key
            for f in self.spec.fields
            if f.key not in custom_keys
            and f.required
            and f.importable
            and f.kind in (KIND_STR, KIND_TEXT, KIND_CHOICE, KIND_INT)
        ]
        for f in self.spec.fields:
            if f.key in custom_keys:
                continue
            if f.importable and f.kind in (KIND_DATE, KIND_DATETIME):
                keys.append(f.key)
                break
        return tuple(keys)

    @property
    def max_bytes(self) -> int:
        return IMPORT_MAX_BYTES


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def _is_sample_row(row: tuple, col_index: dict[str, int]) -> bool:
    """导入模板自带的示例行（`_append_sample_row` 写入）→ 跳过，不能当成真实数据落库。"""
    for idx in col_index.values():
        if idx < len(row) and isinstance(row[idx], str) and row[idx].strip().startswith(SAMPLE_MARK):
            return True
    return False


class _null_ctx:
    """`begin_nested()` 的哑替身（无活动事务时使用）。"""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: Any) -> bool:
        return False


def build_ledger_adapter(spec: LedgerSpec) -> LedgerImportAdapter:
    return LedgerImportAdapter(spec)


def build_adapters(specs: list[LedgerSpec] | None = None) -> dict[str, LedgerImportAdapter]:
    """`biz_type → adapter` 表；接入 importer 时直接消费它（新增台账自动进来）。

    ⚠️ 本文件**不 import `importer.adapters`**：那会造成
    `importer.service → importer.adapters → ledger.import_adapter → importer.adapters` 的循环 import。
    注册动作放在 `ledger.router`（代码路径触达的地方）→ 见 `register_ledger_adapters()`。
    """
    if specs is None:
        from app.modules.ledger.spec import SPECS

        specs = list(SPECS)
    return {biz_type_of(s.code): build_ledger_adapter(s) for s in specs}


#: 已注册的台账 adapter（code → adapter），供测试/审计读取"注册是否真的发生过"
REGISTERED: dict[str, LedgerImportAdapter] = {}


def register_ledger_adapters(specs: list[LedgerSpec] | None = None) -> list[LedgerImportAdapter]:
    """把全部台账 spec 注册进 `importer.adapters.ADAPTERS`（**幂等**，重复调用返回已注册的）。

    幂等判定按 `biz_type + spec.code`：同一 code 重新 import 出来的 spec 对象虽然 `is not`，
    但它们是**同一个声明**，换一个空 adapter 不会丢状态（adapter 只在单任务内累积 `stats`），
    因此直接替换而不是抛「已被注册」（`register_adapter` 的重复保护是防两个**不同**业务模块抢 key）。
    """
    from app.modules.importer import adapters as imp_adapters
    from app.modules.importer.adapters import register_adapter

    registered: list[LedgerImportAdapter] = []
    for biz_type, adapter in build_adapters(specs).items():
        existing = imp_adapters.ADAPTERS.get(biz_type)
        if isinstance(existing, LedgerImportAdapter):
            if existing.spec.code == adapter.spec.code:
                # 同一份声明已注册 → 复用（不重复注册、不丢任务内 stats）
                REGISTERED[adapter.spec.code] = existing
                registered.append(existing)
                continue
            # 同一 biz_type 换了 spec（测试/热加载场景）→ 先摘掉旧的再注册
            imp_adapters.ADAPTERS.pop(biz_type, None)
            imp_adapters.BIZ_ACTION.pop(biz_type, None)
        register_adapter(adapter)
        REGISTERED[adapter.spec.code] = adapter
        registered.append(adapter)
    return registered


# ====================================================================== 导入模板
def build_import_template(spec: LedgerSpec) -> bytes:
    """导入模板 xlsx（表头 + 1 条示例 + 「填写说明」sheet）。

    表头**取自已可导入字段**（与导出同源）；时间列设文本格式 `@`，
    避免用户填 `2026/12/10` 被 Excel 转成序列号（docs/23 §3.4 末段）。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = f"{spec.title}导入"
    headers: list[str] = []
    for f in spec.importable_fields:
        headers.append(f"{f.label}*" if f.required else f.label)
    ws.append(headers)
    fill = PatternFill("solid", fgColor="2F6BFF")
    for idx, cell in enumerate(ws[1], start=1):
        cell.fill = fill
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
        f = spec.importable_fields[idx - 1]
        if f.is_time:
            # 文本格式：保留用户输入的 `2026/12/10`，解析器两种都能接
            ws.column_dimensions[cell.column_letter].number_format = "@"
        ws.column_dimensions[cell.column_letter].width = min(40, max(12, len(f.label) * 2 + 6))
    ws.freeze_panes = "A2"
    _append_sample_row(ws, spec)

    guide = wb.create_sheet("填写说明")
    guide.append(["字段", "是否必填", "类型", "说明"])
    for c in guide[1]:
        c.font = Font(bold=True)
    kind_text = {
        "str": "文本",
        "int": "整数",
        "date": "日期（精确到日，按北京时间）",
        "datetime": "日期时间",
        "choice": "单选",
        "bool": "是/否",
        "text": "长文本",
    }
    for f in spec.importable_fields:
        note = f.hint or ""
        if f.kind == "choice":
            note = (note + " " if note else "") + "可选值：" + "、".join(f"{t}" for _, t in f.choices)
        if f.kind == "int":
            note = (note + " " if note else "") + "可填 1234567 / 1,234,567 / 12.3万 / 5亿 / 1.2GB"
        guide.append([f.label, "是" if f.required else "否", kind_text.get(f.kind, f.kind), note])
    guide.append([])
    guide.append(
        [
            "说明",
            "",
            "",
            "表头顺序可调换；表尾的空行会被忽略；带 * 的列为必填。"
            + ("非本模板的列（如超链接列）会被忽略，不影响导入。" if any(not f.importable for f in spec.fields) else ""),
        ]
    )
    guide.column_dimensions["A"].width = 22
    guide.column_dimensions["B"].width = 10
    guide.column_dimensions["C"].width = 26
    guide.column_dimensions["D"].width = 60

    import io

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _append_sample_row(ws: Any, spec: LedgerSpec) -> None:
    """示例行（提示格式；导入时用户会删掉或覆盖它）。

    第 1 列额外写入 `SAMPLE_MARK`（**必填列举例值**，如「示例：电商域订单明细月度下发」），
    保证"用户忘了删示例行"时不会被当成真实数据落库：`iter_rows` 见到标记即整行跳过。
    """
    from datetime import date

    sample: list[Any] = []
    for f in spec.importable_fields:
        if f.kind == "int":
            sample.append(f.default if f.default is not None else 0)
        elif f.kind in ("date", "datetime"):
            sample.append(date.today().isoformat())
        elif f.kind == "bool":
            sample.append("是")
        elif f.kind == "choice":
            sample.append(f.choices[0][1] if f.choices else "")
        else:
            sample.append(f.default if f.default is not None else "")
    ws.append(sample)
    for idx in range(1, len(sample) + 1):
        cell = ws.cell(row=2, column=idx)
        if cell.value is None:
            continue
        cell.value = f"{SAMPLE_MARK}示例：{cell.value}"
        break
    else:  # pragma: no cover - 可导入列不可能全空
        ws.cell(row=2, column=1).value = f"{SAMPLE_MARK}示例行：请删除本行后再导入"


__all__ = [
    "EXCEL_MIME",
    "REGISTERED",
    "SAMPLE_MARK",
    "LedgerImportAdapter",
    "build_adapters",
    "build_import_template",
    "build_ledger_adapter",
    "register_ledger_adapters",
]
