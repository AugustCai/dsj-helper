"""AI 调用审计 ORM（docs/04 §7、docs/07 §1.3）。

表：
- ai_call_log  AI 调用审计与成本（场景 scene/biz_type、耗时、prompt/response 快照、token 用量、状态）

AI Provider 的配置存 `system_config`（`ai.config`，api_key 用 `encrypt_secret` 加密），
不单独建表——这样与 backend-1 的 `/system/preferences` 存储保持一致。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import now_utc
from app.db.base import Base
from app.modules.user.pk import PkMixin  # SQLite 兼容自增主键

BIZ_TASK_GENERATE = "task_generate"
BIZ_TASK_POLISH = "task_polish"
BIZ_TASK_SUMMARY = "task_summary"
BIZ_SUBTASK_SPLIT = "task_subtask_split"
BIZ_REPORT = "report"
BIZ_CHAT = "chat"

STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_DEGRADED = "degraded"  # 走了模板降级
STATUS_SKIPPED = "skipped"  # AI 未启用/熔断中

# prompt / response 快照上限（字符）：足够定位问题，又不会把日志表写爆
PROMPT_MAX_CHARS = 20000
RESPONSE_MAX_CHARS = 12000


class AiCallLog(PkMixin, Base):
    __tablename__ = "ai_call_log"
    __table_args__ = (
        Index("idx_ai_call_log_created", "created_at"),
        Index("idx_ai_call_log_biz", "biz_type", "biz_id"),
    )

    biz_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="场景：task_generate/task_polish/task_summary/image_recognize/report/ai_test")
    biz_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="业务对象 id（任务/报告）")
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="openai_compat", comment="provider 类型")
    model: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="模型名")
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True, comment="本次调用温度")
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="本次调用最大输出 tokens")
    prompt: Mapped[str | None] = mapped_column(Text, nullable=True, comment="提示词快照（截断）")
    response: Mapped[str | None] = mapped_column(Text, nullable=True, comment="响应快照（截断）")
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="输入 token")
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="输出 token")
    tokens_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="token 是否为估算值（网关未返回 usage）")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=STATUS_SUCCESS, comment="success/failed/degraded/skipped")
    error: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="错误摘要")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="耗时(ms)")
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="发起人")
    user_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="发起人名称（冗余，删人不影响审计）")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_utc, comment="创建时间(UTC)")
