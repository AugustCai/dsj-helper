"""分页与排序约定。

请求: ?page=1&page_size=20&sort=-created_at  （- 表示倒序，多个用逗号分隔）
响应: {items, total, page, page_size}
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Generic, Sequence, TypeVar

from pydantic import BaseModel, Field
from sqlalchemy import asc, desc

T = TypeVar("T")

_SORT_RE = re.compile(r"^-?[A-Za-z_][A-Za-z0-9_]*$")
MAX_PAGE_SIZE = 200


@dataclass
class PageParams:
    page: int = 1
    page_size: int = 20
    sort: str = "-created_at"

    @property
    def offset(self) -> int:
        return (max(self.page, 1) - 1) * self.page_size

    @property
    def limit(self) -> int:
        return min(max(self.page_size, 1), MAX_PAGE_SIZE)


def parse_page(page: int = 1, page_size: int = 20, sort: str = "-created_at") -> PageParams:
    return PageParams(page=max(page, 1), page_size=min(max(page_size, 1), MAX_PAGE_SIZE), sort=sort or "-created_at")


def apply_sort(query, model, sort: str, allowed: Sequence[str] | None = None):
    """安全的排序应用：列名必须在模型上存在（可选 allowed 白名单）。"""
    for part in [p.strip() for p in (sort or "").split(",") if p.strip()]:
        if not _SORT_RE.match(part):
            continue
        desc_flag = part.startswith("-")
        col_name = part.lstrip("-")
        if allowed is not None and col_name not in allowed:
            continue
        column = getattr(model, col_name, None)
        if column is None:
            continue
        query = query.order_by(desc(column) if desc_flag else asc(column))
    return query


class Page(BaseModel, Generic[T]):
    items: list[T] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20


def make_page(items: list[Any], total: int, params: PageParams) -> dict[str, Any]:
    return {
        "items": items,
        "total": total,
        "page": params.page,
        "page_size": params.page_size,
        "pages": math.ceil(total / params.page_size) if params.page_size else 0,
    }
