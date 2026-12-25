"""周报正文的占位常量（docs/27 §4.5.2）。

三处占位**必须同源**：生成时填默认值、必填章节校验、前端高亮判断都要用同一份字符串，
否则"后端认为是空的、前端认为是有的"这种不一致会直接变成用户投诉。

约定（用户 2026-12-12 定案，2026-12-25 调整痛点口径）：
- 「下周工作计划」：**留空待本人填写** → 默认 `（待填写）`；
- 「本周工作总结」：**AI 自动写**，可改 → AI 不可用/失败时填 `（AI 生成失败，请自行补充或点「重新生成」）`；
- 「本周工作中遇到的难题与痛点」：**系统自动生成**（`narrative.build_pain_points()`：取"做了很久的任务"的最后一条处理记录），
  没有符合条件的任务时退回默认值「无」；仍**不做强校验**，本人可改。
"""
from __future__ import annotations

# ---- 「下周工作计划」 ----
NEXT_PLAN = "（待填写）"

# ---- 「本周工作总结」（AI 段）失败/关闭时的占位 ----
AI_SUMMARY_FAILED = "（AI 生成失败，请自行补充或点「重新生成」）"
AI_SUMMARY_DISABLED = "（未启用 AI 撰写，请自行填写）"
AI_SUMMARY_PLACEHOLDER = "（AI 撰写中…）"  # 只在试渲染里用

# ---- 「本周工作中遇到的难题与痛点」默认值 ----
PAIN_POINTS_DEFAULT = "无"

# ---- 「本周完成工作」没有任何结果时的一句话 ----
NO_DONE_TASKS = "本周无已完成的工作"

# 全部占位集合：前端据此高亮 / 必填校验据此判定"还没填"
PLACEHOLDERS: frozenset[str] = frozenset(
    {NEXT_PLAN, AI_SUMMARY_FAILED, AI_SUMMARY_DISABLED, AI_SUMMARY_PLACEHOLDER}
)


def is_placeholder(text: str | None) -> bool:
    """是否为"系统占位"（尚未由人/成功的 AI 填写）。`PAIN_POINTS_DEFAULT='无'` **不算**占位。"""
    t = (text or "").strip()
    return t == "" or t in PLACEHOLDERS


__all__ = [
    "NEXT_PLAN",
    "AI_SUMMARY_FAILED",
    "AI_SUMMARY_DISABLED",
    "AI_SUMMARY_PLACEHOLDER",
    "PAIN_POINTS_DEFAULT",
    "NO_DONE_TASKS",
    "PLACEHOLDERS",
    "is_placeholder",
]
