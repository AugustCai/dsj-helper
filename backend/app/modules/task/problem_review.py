"""AI 评审「问题描述」：澄清式反问（docs/19 §3.7.1）。

设计要点（方案定稿的三条硬约束）：
1. **可选、不改变流程**：评审只是「改问题描述」的一种编辑方式，**不推进 7 态状态机、不发通知、不动子任务**；
   唯一副作用是 `apply` 时写一条 `task_progress`（与手工编辑问题描述一致）。
2. **AI 判定清晰即完成**：不做「未评审禁止 AI 拆解/提交」这类联动；`problem_review_status=completed` 只是徽标。
3. **仅「一键并入」写 `content_md`**：问答过程只落 `task_problem_review.turns`，**绝不改任务**。

降级口径：**没有 AI 就不提供功能**——`call_ai(..., fallback=None)`，`degraded=True` → 503 `AI_UNAVAILABLE`，
`start` 时不建会话（不留半截数据）。绝不编造问题。
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError, conflict, forbidden, not_found, validation_error
from app.core.logging import get_logger
from app.core.timeutil import as_iso, now_utc
from app.core.permissions import CurrentUser
from app.modules.task.models import (
    ACT_PROCESS,
    PROBLEM_REVIEW_STATUS_COMPLETED,
    REVIEW_SESSION_ACTIVE,
    REVIEW_SESSION_APPLIED,
    REVIEW_SESSION_CANCELED,
    REVIEW_SESSION_DONE,
    TASK_TYPE_OPS,
    Task,
    TaskProblemReview,
    TaskProgress,
)

logger = get_logger(__name__)

BIZ_PROBLEM_REVIEW = "task_problem_review"

MAX_TURNS = 6            # 最多 6 轮问答（后端强制，不信任模型自述）
MAX_QUESTIONS = 3        # 每轮最多 3 问
MAX_QUESTION_LEN = 200   # 单个问题长度上限
MAX_OPTIONS = 6          # 每个问题的可选项上限
MAX_ANSWER_LEN = 2000    # 单题作答长度上限
MAX_PROBLEM_CONTEXT = 4000  # 送给 AI 的问题描述截断长度
MAX_PROBLEM_LEN = 20000  # 并入后的问题描述上限（与 service.MAX_PROBLEM_LEN 同口径）


# ====================================================================== 提示词
SYSTEM_PROMPT_REVIEW = """你是资深运维工单接收人。用户会给你一个运维任务的标题、问题描述、附件清单，以及到目前为止的问答记录。
你的任务是判断：**一个完全不了解背景的运维同事，能否只凭现在的问题描述直接开始处理？**

请按下面 6 个检查项找缺口，只问仍然缺失的：
1. 现象与报错原文（具体表现是什么，有无报错信息）
2. 影响范围与业务影响（哪些系统/报表/用户受影响，严重程度）
3. 首次发现时间与频次（什么时候开始，是否周期性出现）
4. 已做过的排查与重试（有没有试过重跑/重启，结果如何）
5. 期望结果与验收标准（要恢复成什么样算解决）
6. 涉及对象（库/表/系统/环境，具体名称）

严格输出 JSON（不要任何解释、不要代码块）：
{"status": "asking" | "done",
 "questions": [{"id": "q1", "text": "问题内容，一句话", "why": "为什么问这个（简短）",
                "options": ["可选答案1", "可选答案2"], "allow_text": true}],
 "summary": "问题描述已清楚时的澄清摘要（status=done 时必填，否则留空字符串）"}

要求：
1. 已经写清楚的检查项**绝对不要重复追问**；
2. 每轮最多 3 个问题，尽量合并同类问题；
3. 每个问题都要给 2~5 个**贴近运维场景**的可选项（options），并允许用户自由作答；
4. 不要臆造问题描述里没有的信息，不要编造人名、IP、表名；
5. 当 6 个检查项的关键信息都已具备，输出 status=done 并给出 summary；
6. 用户回答"不确定"或明确表示无法提供时，**不要再追问同一个问题**，接受现状。"""


# ====================================================================== 归一化
def _normalize_questions(raw: Any) -> list[dict[str, Any]]:
    """把 AI 返回的 questions 归一成 [{id,text,why,options,allow_text}]，容错各种形状。"""
    if isinstance(raw, dict):
        raw = raw.get("questions") or raw.get("items") or []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw, start=1):
        if isinstance(item, str):
            text, why, options = item, "", []
        elif isinstance(item, dict):
            text = item.get("text") or item.get("question") or item.get("title") or ""
            why = item.get("why") or item.get("reason") or ""
            options = item.get("options") or item.get("choices") or []
        else:
            continue
        text = str(text).strip()
        if len(text) < 4:
            continue
        opts: list[str] = []
        if isinstance(options, list):
            for o in options:
                if isinstance(o, dict):
                    o = o.get("label") or o.get("text") or o.get("value") or ""
                o = str(o).strip()
                if o and o not in opts:
                    opts.append(o[:120])
                if len(opts) >= MAX_OPTIONS:
                    break
        qid = item.get("id") if isinstance(item, dict) else None
        qid = str(qid).strip() if qid else f"q{idx}"
        if any(q["id"] == qid for q in out):
            qid = f"q{idx}"
        out.append(
            {
                "id": qid[:16],
                "text": text[:MAX_QUESTION_LEN],
                "why": str(why or "").strip()[:120],
                "options": opts,
                "allow_text": bool(item.get("allow_text", True)) if isinstance(item, dict) else True,
            }
        )
        if len(out) >= MAX_QUESTIONS:
            break
    return out


def _normalize_turn(payload: Any, *, turn: int) -> dict[str, Any]:
    """把一次 AI 调用结果归一成 {status, questions, summary}。

    - 解析失败 → 视为 asking 且无问题 → 调用方按「AI 不可用」处理（不编造问题）；
    - `turn >= MAX_TURNS` 强制 done（后端兜底）。
    """
    data: dict[str, Any] = {}
    if isinstance(payload, str):
        text = payload.strip()
        if text.startswith("```"):
            text = text.strip("`")
            text = text.split("\n", 1)[1] if "\n" in text else text
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            data = {}
    elif isinstance(payload, dict):
        data = payload
    if not isinstance(data, dict):
        data = {}

    status = str(data.get("status") or "").strip().lower()
    if status not in ("asking", "done"):
        status = ""
    questions = _normalize_questions(data.get("questions"))
    summary = str(data.get("summary") or "").strip()

    if turn >= MAX_TURNS:
        status = "done"
    if status == "done":
        return {"status": "done", "questions": [], "summary": summary, "ok": True}
    if status == "asking" and questions:
        return {"status": "asking", "questions": questions, "summary": "", "ok": True}
    # 既不是 done 也没拿到有效问题 → 不可用（绝不用规则编造问题）
    return {"status": "error", "questions": [], "summary": "", "ok": False}


def _answers_summary(answers: dict[str, Any]) -> str:
    """把一轮回答压成一行，用于给 AI 的上下文（避免重复追问）。"""
    parts: list[str] = []
    for qid, ans in (answers or {}).items():
        if not isinstance(ans, dict):
            parts.append(f"{qid}: {ans}")
            continue
        choices = ans.get("choices") or []
        text = (ans.get("text") or "").strip()
        val = "、".join(str(c) for c in choices if c)
        if text:
            val = f"{val}；补充：{text}" if val else text
        if val:
            parts.append(f"{qid}: {val[:300]}")
    return " / ".join(parts)


def _client_ip(request: Any | None) -> str | None:
    if request is None:
        return None
    client = getattr(request, "client", None)
    return getattr(client, "host", None)


# ====================================================================== 会话存取
def _get_task(db: Session, user: CurrentUser, task_id: int) -> Task:
    from app.modules.task import service as task_service

    return task_service.get_task_or_404(db, task_id, user)


def _assert_ops(row: Task) -> None:
    if (getattr(row, "task_type", None) or TASK_TYPE_OPS) != TASK_TYPE_OPS:
        raise conflict("NOT_OPS_TASK", "专项任务的问题描述请在正文编辑器中修改", {"task_type": row.task_type})


def can_edit_problem(db: Session, user: CurrentUser, row: Task) -> bool:
    """与 `service.update_problem` **完全同口径**：接收人 / 组长 / 管理员；未被接收时创建人可改。"""
    from app.modules.task import flow as flow_service

    if user.is_admin:
        return True
    if row.received_by is not None and int(row.received_by) == int(user.id):
        return True
    if row.received_by is None and row.created_by is not None and int(row.created_by) == int(user.id):
        return True
    return flow_service._can_manage(db, user, row)  # noqa: SLF001


def _assert_can_review(db: Session, user: CurrentUser, row: Task) -> None:
    if not can_edit_problem(db, user, row):
        raise forbidden("仅接收人、组长或管理员可评审问题描述")


def _active_rows(db: Session, task_id: int) -> list[TaskProblemReview]:
    """该任务所有 active 会话（正常情况下最多 1 条；force 重建/并发时可能残留，需统一收口）。"""
    return list(
        db.execute(
            select(TaskProblemReview).where(
                TaskProblemReview.task_id == int(task_id), TaskProblemReview.status == REVIEW_SESSION_ACTIVE
            )
        )
        .scalars()
        .all()
    )


def _question_options(turn: dict[str, Any], qid: str) -> list[str]:
    for q in turn.get("questions") or []:
        if q.get("id") == qid:
            return list(q.get("options") or [])
    return []


def active_session(db: Session, task_id: int) -> TaskProblemReview | None:
    return (
        db.execute(
            select(TaskProblemReview)
            .where(TaskProblemReview.task_id == int(task_id), TaskProblemReview.status == REVIEW_SESSION_ACTIVE)
            .order_by(TaskProblemReview.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )


def latest_session(db: Session, task_id: int) -> TaskProblemReview | None:
    return (
        db.execute(
            select(TaskProblemReview).where(TaskProblemReview.task_id == int(task_id)).order_by(TaskProblemReview.id.desc()).limit(1)
        )
        .scalars()
        .first()
    )


def _get_session(db: Session, task_id: int, session_id: int) -> TaskProblemReview:
    row = db.get(TaskProblemReview, int(session_id))
    if row is None or int(row.task_id) != int(task_id):
        raise not_found("评审会话")
    return row


# ====================================================================== 序列化
def serialize_session(db: Session, session: TaskProblemReview) -> dict[str, Any]:
    """给前端的会话视图（含问答记录，供面板回放）。"""
    return {
        "session_id": session.id,
        "task_id": session.task_id,
        "status": session.status,
        "turn": session.turn,
        "max_turns": MAX_TURNS,
        "questions": (session.turns or [])[-1].get("questions") if session.turns else [],
        "turns": session.turns or [],
        "summary": session.summary or "",
        "merged_text": session.merged_text or "",
        "degraded": bool(session.degraded),
        "ai_model": session.ai_model,
        "closed_at": as_iso(session.closed_at),
    }


def review_brief(db: Session, row: Task, user: CurrentUser | None = None) -> dict[str, Any]:
    """详情页 `review` 块：状态 + 入口是否可用（前端**不自行判断**）。"""
    from app.modules.ai import provider as ai_provider

    status = (getattr(row, "problem_review_status", None) or "none").strip() or "none"
    out: dict[str, Any] = {
        "status": status,
        "applied_at": as_iso(getattr(row, "problem_review_applied_at", None)),
        "can_review": False,
        "can_review_reason": None,
        "session": None,
        "max_turns": MAX_TURNS,
    }
    if (getattr(row, "task_type", None) or TASK_TYPE_OPS) != TASK_TYPE_OPS:
        out["can_review_reason"] = "专项任务不支持"
        return out

    if user is not None and not can_edit_problem(db, user, row):
        out["can_review_reason"] = "仅接收人、组长或管理员可评审"
        return out

    try:
        cfg = ai_provider.load_config(db)
        enabled = bool(cfg.enabled)
    except Exception as exc:  # noqa: BLE001 - 配置读失败不阻塞详情接口
        logger.debug("load ai config failed: %s", exc)
        enabled = False
    if not enabled:
        out["can_review_reason"] = "AI 未启用或暂不可用，可在「系统管理 → AI 配置」中开启"
        return out

    out["can_review"] = True
    sess = active_session(db, row.id) or latest_session(db, row.id)
    if sess is not None:
        out["session"] = {
            "session_id": sess.id,
            "status": sess.status,
            "turn": sess.turn,
            "updated_at": as_iso(sess.updated_at),
        }
    return out


# ====================================================================== 调 AI
def _build_user_prompt(row: Task, session: TaskProblemReview, problem: str, filenames: list[str]) -> str:
    lines = [f"任务标题：{row.title or '（未填写）'}", f"问题描述：{problem[:MAX_PROBLEM_CONTEXT] or '（未填写）'}"]
    if filenames:
        lines.append("附件清单（仅供了解，内容不可读）：" + "、".join(filenames[:10]))
    turns = session.turns or []
    if turns:
        lines.append("")
        lines.append("【已澄清要点】")
        for t in turns[:-1]:
            qmap = {q.get("id"): q.get("text") for q in (t.get("questions") or [])}
            for qid, text in qmap.items():
                ans = _answers_summary({qid: (t.get("answers") or {}).get(qid)})
                lines.append(f"- 问：{text} → 答：{ans or '未回答'}")
        last = turns[-1]
        lines.append("")
        lines.append("【上一轮】")
        for q in last.get("questions") or []:
            ans = _answers_summary({q.get("id"): (last.get("answers") or {}).get(q.get("id"))})
            lines.append(f"- 问：{q.get('text')} → 答：{ans or '未回答'}")
        lines.append("")
        lines.append(f"这已是第 {session.turn} 轮，请只问仍然缺失的关键信息；若已足够请输出 status=done。")
    return "\n".join(lines)


def _assert_ai_enabled(db: Session) -> None:
    """AI 未启用 → 直接 503，**不发起任何调用、不建会话**（没有 AI 就不提供该功能）。"""
    from app.modules.ai import provider as ai_provider

    try:
        enabled = bool(ai_provider.load_config(db).enabled)
    except Exception as exc:  # noqa: BLE001 - 配置读失败按不可用处理
        logger.debug("load ai config failed: %s", exc)
        enabled = False
    if not enabled:
        raise AppError("AI_UNAVAILABLE", "AI 未启用或暂不可用，无法进行问题描述评审", 503, {"ai_enabled": False})


async def _ask_ai(
    db: Session,
    row: Task,
    session: TaskProblemReview,
    *,
    problem: str,
    user_id: int | None,
) -> dict[str, Any]:
    """调用 AI 生成下一轮问题（不落库）。返回归一化结果；不可用时抛 503。"""
    from app.modules.ai import provider as ai_provider

    _assert_ai_enabled(db)

    filenames = [f.get("name") or "" for f in _attachment_names(db, row) if f.get("name")]
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT_REVIEW},
        {"role": "user", "content": _build_user_prompt(row, session, problem, filenames)},
    ]
    turn = session.turn
    result = await ai_provider.call_ai(
        db,
        biz_type=BIZ_PROBLEM_REVIEW,
        biz_id=row.id,
        user_id=user_id,
        messages=messages,
        temperature=None,
        max_tokens=1200,
        json_schema=None,
        fallback=None,  # 绝不用规则编造问题
    )
    if result.degraded:
        raise AppError(
            "AI_UNAVAILABLE",
            "AI 暂不可用，无法进行问题描述评审",
            503,
            {"ai_status": getattr(result, "status", None), "error": getattr(result, "error", None)},
        )
    parsed = _normalize_turn(result.content, turn=turn)
    if not parsed["ok"]:
        raise AppError(
            "AI_UNAVAILABLE",
            "AI 返回内容无法解析，请稍后重试（管理员可在「AI 调用日志」查看原文）",
            503,
            {"ai_status": getattr(result, "status", None)},
        )
    parsed["model"] = getattr(result, "model", None)
    return parsed


def _attachment_names(db: Session, row: Task) -> list[dict[str, Any]]:
    try:
        from app.modules.task import service as task_service

        return list(task_service._task_screenshots(db, row))  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001
        logger.debug("load task files failed: %s", exc)
        return []


# ====================================================================== 对外动作
async def start(db: Session, user: CurrentUser, task_id: int, *, force: bool = False) -> dict[str, Any]:
    """开始评审（幂等）：已有 active 会话直接返回，不重复调 AI。"""
    row = _get_task(db, user, task_id)
    _assert_ops(row)
    _assert_can_review(db, user, row)

    current = active_session(db, row.id)
    if current is not None and not force:
        return {"resumed": True, **serialize_session(db, current)}
    if force is False:
        pass  # 无进行中会话，正常新建

    # P2-3：force 重建时先把旧的 active 会话全部结束（否则同一任务会残留多条 active）
    now = now_utc()
    for old in _active_rows(db, row.id):
        old.status = REVIEW_SESSION_CANCELED
        old.closed_at = now
    if current is not None or force:
        db.flush()

    problem = (row.content_md or "").strip()
    session = TaskProblemReview(
        task_id=row.id,
        status=REVIEW_SESSION_ACTIVE,
        turn=0,
        original_text=row.content_md or "",
        turns=[],
        created_by=user.id,
    )
    parsed = await _ask_ai(db, row, session, problem=problem, user_id=user.id)

    session.turn = 1
    session.turns = [
        {"turn": 1, "questions": parsed["questions"], "answers": {}, "at": as_iso(now)}
    ]
    session.summary = parsed.get("summary") or None
    session.ai_model = parsed.get("model")
    if parsed["status"] == "done":
        session.status = REVIEW_SESSION_DONE
        session.closed_at = now
        session.merged_text = _compose_merged(row, problem, parsed.get("summary") or "")
    db.add(session)
    row.updated_at = now
    db.flush()
    return {"resumed": False, **serialize_session(db, session)}


async def answer(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    session_id: int,
    answers: list[dict[str, Any]],
) -> dict[str, Any]:
    """提交本轮回答 → 调 AI 生成下一轮或判定清晰。"""
    row = _get_task(db, user, task_id)
    _assert_ops(row)
    _assert_can_review(db, user, row)
    session = _get_session(db, task_id, session_id)
    if session.status != REVIEW_SESSION_ACTIVE:
        raise conflict("REVIEW_NOT_ACTIVE", "该评审已结束，请重新发起", {"status": session.status})

    turns = list(session.turns or [])
    if not turns:
        raise conflict("REVIEW_NOT_ACTIVE", "评审会话没有进行中的问题，请重新发起", {})
    last = dict(turns[-1])
    valid_ids = {q.get("id") for q in (last.get("questions") or [])}

    normalized: dict[str, dict[str, Any]] = {}
    for item in answers or []:
        qid = str((item or {}).get("question_id") or "").strip()
        if not qid or qid not in valid_ids:
            raise validation_error(f"未知的问题 id：{qid or '(空)'}")
        text = str((item or {}).get("text") or "").strip()
        if len(text) > MAX_ANSWER_LEN:
            raise validation_error(f"单项回答不能超过 {MAX_ANSWER_LEN} 字")
        # P3-1：只接受该题真实存在的选项（防止把不存在的选项带进下一轮 prompt）
        valid_options = set(_question_options(last, qid))
        choices = []
        for c in ((item or {}).get("choices") or []):
            c = str(c).strip()[:200]
            if c and c in valid_options and c not in choices:
                choices.append(c)
        normalized[qid] = {"choices": choices, "text": text}

    if not normalized:
        raise validation_error("请至少回答一个问题")
    if not any(v["choices"] or v["text"] for v in normalized.values()):
        raise validation_error("请至少填写一个回答")

    # ⚠️ P1-1：**先把用户的回答落库再调 AI**。AI 失败（503）时若整轮事务回滚，用户刚填的答案会全部丢失。
    now = now_utc()
    last["answers"] = normalized
    last["answered_at"] = as_iso(now)
    turns[-1] = last
    session.turns = turns
    problem = (row.content_md or "").strip()
    session.turn = int(session.turn or 0) + 1
    db.commit()

    try:
        parsed = await _ask_ai(db, row, session, problem=problem, user_id=user.id)
    except AppError:
        # 回答已提交；会话保持 active，用户可原样重试本轮
        db.commit()
        raise

    turns = list(session.turns or [])
    if parsed["status"] == "done":
        session.status = REVIEW_SESSION_DONE
        session.closed_at = now
        session.summary = parsed.get("summary") or ""
        session.merged_text = _compose_merged(row, problem, session.summary)
    else:
        session.turns = [*turns, {"turn": session.turn, "questions": parsed["questions"], "answers": {}, "at": as_iso(now)}]
    session.ai_model = parsed.get("model")
    row.updated_at = now
    db.flush()
    return serialize_session(db, session)


def _compose_merged(row: Task, problem: str, summary: str) -> str:
    """生成「建议的新问题描述」：原文 + AI 澄清摘要（**不丢用户原文**）。"""
    original = (problem or "").strip()
    extra = (summary or "").strip()
    if not extra:
        return original
    if extra in original:
        return original
    block = f"【AI 评审补充】{extra}"
    merged = f"{original}\n\n{block}" if original else block
    # P3-3：**不静默截断**（截断会丢掉用户原文尾部）——超长返回空串，由 apply 明确报 422
    if len(merged) > MAX_PROBLEM_LEN:
        return ""
    return merged


def apply(
    db: Session,
    user: CurrentUser,
    task_id: int,
    *,
    session_id: int,
    request: Any | None = None,
) -> dict[str, Any]:
    """把评审结果并入 `task.content_md`（**唯一写入路径**）+ 写处理记录。"""
    from app.modules.task import service as task_service

    row = _get_task(db, user, task_id)
    _assert_ops(row)
    _assert_can_review(db, user, row)
    session = _get_session(db, task_id, session_id)
    if session.status == REVIEW_SESSION_APPLIED:
        raise conflict("REVIEW_ALREADY_APPLIED", "该评审结果已并入问题描述", {"applied_at": as_iso(row.problem_review_applied_at)})
    if session.status == REVIEW_SESSION_CANCELED:
        raise conflict("REVIEW_CANCELED", "该评审已结束，不能并入", {"status": session.status})
    if session.status != REVIEW_SESSION_DONE:
        # P2-2：问答未结束就并入，会把原文原样写回却标成「已完成」，属于必须挡住的数据污染
        raise conflict("REVIEW_NOT_DONE", "评审尚未结束，不能并入", {"status": session.status})
    if not (session.summary or "").strip():
        raise validation_error("评审未产生澄清内容，无法并入")

    problem = (row.content_md or "").strip()
    merged = (session.merged_text or "").strip() or _compose_merged(row, problem, session.summary or "")
    if not merged:
        raise validation_error("评审结果为空，无法并入")
    if len(merged) > MAX_PROBLEM_LEN:
        raise validation_error(f"并入后的问题描述超过 {MAX_PROBLEM_LEN} 字，请精简后重试")

    now = now_utc()
    old_text = row.content_md or ""
    row.content_md = merged
    row.problem_review_status = PROBLEM_REVIEW_STATUS_COMPLETED
    row.problem_review_applied_at = now
    row.updated_at = now
    session.status = REVIEW_SESSION_APPLIED
    session.closed_at = now
    session.merged_text = merged

    db.add(
        TaskProgress(
            task_id=row.id,
            actor_id=user.id,
            action=ACT_PROCESS,
            from_status=row.status,
            to_status=row.status,
            content=f"【问题描述】{user.display_name} 通过 AI 评审补充澄清了问题描述",
            created_at=now,
        )
    )
    task_service.add_activity(db, row.id, user.id, "update", {"fields": ["problem"], "via": "ai_review"})
    task_service._audit(  # noqa: SLF001
        db,
        user,
        "task.problem_review_apply",
        "task",
        row.id,
        after={"session_id": session.id, "turns": session.turn, "old_len": len(old_text), "new_len": len(merged)},
        ip=_client_ip(request),
    )
    db.flush()
    return {
        **serialize_session(db, session),
        "content_md": row.content_md or "",
        "review_status": row.problem_review_status,
        "applied_at": as_iso(row.problem_review_applied_at),
        "screenshots": task_service._task_screenshots(db, row),  # noqa: SLF001
    }


def cancel(db: Session, user: CurrentUser, task_id: int, *, session_id: int) -> dict[str, Any]:
    """放弃评审：会话置 canceled，**不改任务**。"""
    row = _get_task(db, user, task_id)
    _assert_ops(row)
    _assert_can_review(db, user, row)
    session = _get_session(db, task_id, session_id)
    if session.status in (REVIEW_SESSION_APPLIED, REVIEW_SESSION_CANCELED):
        return serialize_session(db, session)
    session.status = REVIEW_SESSION_CANCELED
    session.closed_at = now_utc()
    db.flush()
    return serialize_session(db, session)
