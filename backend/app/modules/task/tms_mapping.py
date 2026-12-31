"""本地任务 ↔ TMS 的字段 / 状态 / 动作映射（纯函数，docs/34 §5）。

不碰 DB、不碰 HTTP；所有输入显式传入，便于单测。
"""
from __future__ import annotations

import re
from typing import Any

from app.modules.task.models import (
    PRIORITIES,
    PRIORITY_LABELS,
    TASK_STATUS_ASSIGNED,
    TASK_STATUS_CLOSED,
    TASK_STATUS_PENDING_RECEIVE,
    TASK_STATUS_PROCESSING,
    TASK_STATUS_RECEIVED,
    TASK_STATUS_RESOLVED,
    TASK_STATUS_SUSPENDED,
)
from app.modules.task.tms_config import DEFAULT_URGENCY_MAP, URGENCY_REVERSE

# ---------------------------------------------------------------- TMS 状态
TMS_STATUS_LABELS: dict[str, str] = {
    "NOT_STARTED": "未启动",
    "DOING": "开展中",
    "BLOCKED": "受阻",
    "PENDING_CONFIRM": "待确认",
    "DONE": "已完成",
    "CANCELED": "已取消",
}

# 入站：TMS 状态 → 本地状态（仅首次导入建单时用；已关联任务不改本地状态）
TMS_TO_LOCAL_STATUS: dict[str, str] = {
    "NOT_STARTED": TASK_STATUS_PENDING_RECEIVE,
    "DOING": TASK_STATUS_PROCESSING,
    "BLOCKED": TASK_STATUS_SUSPENDED,
    "PENDING_CONFIRM": TASK_STATUS_RESOLVED,
    "DONE": TASK_STATUS_CLOSED,
    "CANCELED": TASK_STATUS_CLOSED,
}

# 出站：本地状态 → TMS 可表达的状态（None = 不主动汇报状态）
LOCAL_TO_TMS_STATUS: dict[str, str | None] = {
    TASK_STATUS_PENDING_RECEIVE: None,
    TASK_STATUS_RECEIVED: None,
    TASK_STATUS_ASSIGNED: None,
    TASK_STATUS_PROCESSING: "DOING",
    TASK_STATUS_SUSPENDED: "BLOCKED",
    TASK_STATUS_RESOLVED: "PENDING_CONFIRM",
    TASK_STATUS_CLOSED: None,  # TMS 不接受通过接口置完成/取消（L1/L2）
}

TMS_STATUS_LABEL_CN = TMS_STATUS_LABELS


def tms_status_label(code: str | None) -> str:
    return TMS_STATUS_LABELS.get(str(code or ""), str(code or ""))


def map_tms_status_to_local(status: str | None) -> str:
    return TMS_TO_LOCAL_STATUS.get(str(status or "").upper(), TASK_STATUS_PENDING_RECEIVE)


# ---------------------------------------------------------------- 优先级 / 紧急程度
def urgency_of(priority: str | None, urgency_map: dict[str, str] | None = None) -> str:
    mp = {**DEFAULT_URGENCY_MAP, **(urgency_map or {})}
    code = str(priority or "P2").upper()
    return mp.get(code) or mp["P2"]


def priority_of_urgency(name: str | None) -> str:
    return URGENCY_REVERSE.get(str(name or "").strip(), "P2")


def priority_label_cn(priority: str | None) -> str:
    return PRIORITY_LABELS.get(str(priority or "").upper(), str(priority or ""))


# ---------------------------------------------------------------- 人员名
_NAME_SPLIT_RE = re.compile(r"[、,，;；]+")


def split_names(value: Any) -> list[str]:
    """把 '王五、赵六' / '王五,赵六' / '王五;赵六' 拆成去重保序列表。"""
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        parts = [str(x) for x in value]
    else:
        parts = _NAME_SPLIT_RE.split(str(value))
    out: list[str] = []
    for p in parts:
        n = p.strip()
        if n and n not in out:
            out.append(n)
    return out


def join_names(names: list[str] | None) -> str:
    return "、".join([n.strip() for n in (names or []) if n and n.strip()])


# ---------------------------------------------------------------- 进度百分比 / 文本截断
def clamp_percent(value: Any, *, low: int = 0, high: int = 98) -> int:
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        n = 0
    return max(low, min(high, n))


def truncate_text(text: str | None, limit: int, *, suffix: str = "…（已截断）") -> str:
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    keep = max(0, limit - len(suffix))
    return s[:keep].rstrip() + suffix


def normalize_block_reason(reason: str | None) -> str:
    """BLOCKED 时 TMS 要求 blockReason ≥5 字；不足自动补成「挂起：…」。"""
    s = str(reason or "").strip() or "任务受阻"
    if len(s) >= 5:
        return s[:2000]
    s = f"挂起：{s}"
    while len(s) < 5:
        s += "。"
    return s


# ---------------------------------------------------------------- 本地动作 → progress payload
# 每个本地动作映射（docs/34 §5.4）
PROGRESS_ACTIONS = {
    "process", "start", "submit", "confirm", "reject", "suspend", "resume", "reopen", "stop", "cancel",
}


def build_progress_payload(
    local_action: str,
    *,
    percent: int | None = None,
    content: str | None = None,
    reason: str | None = None,
    actor_tms_name: str | None = None,
    comment: str | None = None,
) -> dict[str, Any] | None:
    """把本地动作翻译成 TMS `/openapi/progress` 请求体（不含 taskId；由调用方补）。

    返回 None 表示该动作不需要汇报进度。
    """
    action = str(local_action or "")
    if action not in PROGRESS_ACTIONS:
        return None
    text = (content or "").strip()
    rsn = (reason or "").strip() or text
    payload: dict[str, Any] = {}
    pct = clamp_percent(percent) if percent is not None else None

    if action == "process":
        payload["content"] = truncate_text(text or "更新处理记录", 2000)
        if pct is not None:
            payload["percentAfter"] = pct
    elif action == "start":
        payload["content"] = truncate_text(text or "开始处理任务", 2000)
        payload["statusAfter"] = "DOING"
        if pct is not None:
            payload["percentAfter"] = pct
    elif action == "submit":
        payload["content"] = truncate_text(text or "提交完成，等待确认", 2000)
        payload["statusAfter"] = "PENDING_CONFIRM"
        if pct is not None:
            payload["percentAfter"] = pct
    elif action == "confirm":
        body = f"本地已确认完成：{text}" if text else "本地已确认完成"
        body += "（三方系统内请确认完成）"
        payload["content"] = truncate_text(body, 2000)
        payload["percentAfter"] = 98
        # 不传 statusAfter：TMS 不接受接口置 DONE（L2）
    elif action == "reject":
        payload["content"] = truncate_text(f"打回原因：{rsn}" if rsn else "任务被打回，重新处理", 2000)
        payload["statusAfter"] = "DOING"
        if pct is not None:
            payload["percentAfter"] = pct
    elif action == "suspend":
        payload["content"] = truncate_text(f"挂起原因：{rsn}" if rsn else "任务挂起", 2000)
        payload["statusAfter"] = "BLOCKED"
        payload["blockReason"] = normalize_block_reason(rsn)
        if pct is not None:
            payload["percentAfter"] = pct
    elif action == "resume":
        payload["content"] = truncate_text(text or "恢复处理", 2000)
        payload["statusAfter"] = "DOING"
        if pct is not None:
            payload["percentAfter"] = pct
    elif action == "reopen":
        payload["content"] = truncate_text(f"重新打开任务：{rsn}" if rsn else "重新打开任务", 2000)
        payload["statusAfter"] = "DOING"
        if pct is not None:
            payload["percentAfter"] = pct
    elif action == "stop":
        payload["content"] = truncate_text(f"本地已停止：{rsn}" if rsn else "本地已停止任务", 2000)
    elif action == "cancel":
        payload["content"] = truncate_text(f"本地已撤销：{rsn}" if rsn else "本地已撤销任务", 2000)
    else:  # pragma: no cover - 上面已穷举
        return None

    if actor_tms_name:
        payload["reporterName"] = actor_tms_name
    return payload


def local_action_needs_progress(action: str) -> bool:
    return str(action or "") in PROGRESS_ACTIONS
