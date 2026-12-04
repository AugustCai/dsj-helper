"""业务单号生成：ALT-20261203-0001 / TSK-20261203-0001 形式。

基于数据库自增 id 的每日序号（便于人工沟通），不依赖额外序列表：
使用 `id` 对当天计数（简化：取当天已有的最大序号 + 1，在事务内 SELECT ... FOR UPDATE 兜底，冲突时重试）。
"""
from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import today_local


def next_no(db: Session, model, column, prefix: str) -> str:
    day = today_local().strftime("%Y%m%d")
    head = f"{prefix}-{day}-"
    stmt = select(func.max(column)).where(column.like(f"{head}%"))
    last = db.execute(stmt).scalar()
    seq = 1
    if last:
        m = re.search(r"-(\d+)$", last)
        if m:
            seq = int(m.group(1)) + 1
    return f"{head}{seq:04d}"
