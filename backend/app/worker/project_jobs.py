"""专项中心的后台任务（docs/20 §8、§11.4）。

包含四个互相独立的每日 job，**任何一个失败都不影响其它 job**（与 `retention` 同样的异常边界）：

| job | 频率 | 做什么 |
|-----|------|--------|
| `expire_projects` | 每日 00:10 | `duration_type='fixed' AND end_at < today AND status='active'` → `expired`，并提醒负责人续期/归档（只提醒一次） |
| `purge_project_trash` | 每日 03:10 | 回收站超期文档：删行 + 删全部版本字节 + 删编辑锁 |
| `trim_doc_versions` | 每日 03:20 | 每文档只保留最近 `DOC_VERSION_KEEP`(50) 版，删更老的**非当前**版本字节 |
| `recalc_phases` | 每日 02:10 | 重算所有进行中期的任务计数与进度，并兜底尝试自动达成里程碑 |

为什么这些必须由 worker 做而不是只靠请求时惰性计算：
- 到期提醒是**需要推送**的动作，没有请求会触发它；
- 回收站/版本清理涉及**删对象存储字节**，放在请求里做会让接口变慢且可能半途失败；
- 里程碑自动达成在任务确认的事务里同步做了一次，worker 是**兜底**（事务内异常、手工改库、历史数据）。

`expire_projects` 同时会在**读取时惰性派生**（`project.service` 里按日期实时算 status），
worker 的作用是「把状态固化 + 发提醒」，两者口径必须一致（都以北京时间自然日为准，用 `today_local()`）。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import as_iso, local_date_of, now_utc, today_local

logger = get_logger(__name__)

# 到期提醒只能发一次：用 project 上的 archived_* 之外的轻量标记不方便，
# 这里记在 notify_log 的去重键里（同专项同到期日只发一次）。
EXPIRE_NOTIFY_KEY = "project.expire_remind"


def expire_projects(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """把到期未归档的「有期限专项」置为 expired，并提醒负责人。

    只处理 `status='active'`：已是 `archived` 的不动（归档是人的决定，不该被到期覆盖）。
    """
    now = now or now_utc()
    # `today_local()` 不接受参数（按当前时刻算）；这里要按传入的 now 算业务日，用 local_date_of
    today = local_date_of(now) or today_local()
    stats: dict[str, Any] = {"scanned": 0, "expired": 0, "notified": 0, "errors": 0}
    try:
        from app.modules.project.models import Project
    except Exception:  # noqa: BLE001 - 模型未就绪
        return stats

    try:
        rows = (
            db.execute(
                select(Project).where(
                    Project.duration_type == "fixed",
                    Project.status == "active",
                    Project.end_at.is_not(None),
                    Project.end_at < today,
                )
            )
            .scalars()
            .all()
        )
    except Exception as exc:  # noqa: BLE001 - 老库还没迁移到新列
        db.rollback()
        logger.warning("专项到期扫描跳过（可能未迁移 duration_type）：%s", exc)
        return stats

    stats["scanned"] = len(rows)
    for p in rows:
        try:
            p.status = "expired"
            db.flush()
            stats["expired"] += 1
            if _remind_owner_once(db, p, today):
                stats["notified"] += 1
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响其它
            db.rollback()
            stats["errors"] += 1
            logger.warning("专项 %s 置到期失败：%s", getattr(p, "id", "?"), exc)
    return stats


def _remind_owner_once(db: Session, project: Any, today) -> bool:
    """给负责人发一条「已到期，可续期或归档」。同一专项只提醒一次（标题含到期日，续期后再次到期会再提醒）。

    去重直接查 `notify_log`（`biz_type=notice + biz_id=专项id + title` 精确匹配），
    不为此新增表/迁移——历史上的提醒已经落库，查得到就不重发。
    """
    try:
        title = f"专项「{project.name}」已于 {project.end_at} 到期"
    except Exception:  # noqa: BLE001 - 连标题都拼不出时给个兜底
        title = f"专项 #{getattr(project, 'id', '')} 已到期"
    try:
        from app.modules.alert.models import NotifyLog
        from app.modules.notify.service import send_inapp

        dup = db.execute(
            select(NotifyLog.id).where(
                NotifyLog.biz_type == "notice",
                NotifyLog.biz_id == int(project.id),
                NotifyLog.title == title,
            )
        ).scalars().first()
        if dup:
            return False
        send_inapp(
            db,
            [int(project.owner_id)],
            title=title,
            content=f"专项「{project.name}」已于 {project.end_at} 到期，当前为只读。可续期或归档。",
            link=f"/project/{project.id}?tab=settings",
            biz_type="notice",
            biz_id=int(project.id),
        )
        logger.info("专项到期提醒 %s → 负责人 %s", project.id, project.owner_id)
        return True
    except Exception as exc:  # noqa: BLE001 - 通知失败不影响状态流转
        logger.warning("专项 %s 到期提醒失败：%s", getattr(project, "id", "?"), exc)
        return False


def purge_project_trash(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """彻底删除回收站里超过保留期的文档（含全部版本字节）。"""
    now = now or now_utc()
    stats: dict[str, Any] = {"scanned": 0, "purged": 0, "bytes_freed": 0, "errors": 0}
    try:
        from app.modules.project import document_service as docs
    except Exception:  # noqa: BLE001 - 文档模块未就绪
        return stats
    # 实际函数名是 `purge_trash`（文档模块提供，只清 `only_expired=True`，即超过保留期的）
    fn = getattr(docs, "purge_trash", None)
    if fn is None:
        return stats
    try:
        # 文档模块的 `purge_trash(db, *, limit, only_expired)` 不接受 now（内部用 now_utc()）；
        # 为了既能按传入时间测试又兼容实现，这里按参数名探测。
        import inspect

        if "now" in inspect.signature(fn).parameters:
            return fn(db, now=now) or stats
        return fn(db) or stats
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        stats["errors"] += 1
        logger.warning("回收站清理失败：%s", exc)
        return stats


def trim_doc_versions(db: Session, *, keep: int = 50) -> dict[str, Any]:
    """每个文档只保留最近 N 个版本（删更老的、且不是当前的版本字节）。"""
    stats: dict[str, Any] = {"documents": 0, "trimmed": 0, "errors": 0}
    try:
        from app.modules.project import document_service as docs
    except Exception:  # noqa: BLE001
        return stats
    # 批量版：`trim_all_versions`（`trim_versions` 是单文档版，不接受 keep= 前缀参数）
    fn = getattr(docs, "trim_all_versions", None)
    if fn is None:
        return stats
    try:
        # `trim_all_versions` 返回 int（清理的版本条数）；包成 dict 便于统一上报
        trimmed = fn(db, keep=keep)
        return {"trimmed": int(trimmed or 0), "errors": 0}
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        stats["errors"] += 1
        logger.warning("版本清理失败：%s", exc)
        return stats


def recalc_phases(db: Session) -> dict[str, Any]:
    """重算进行中期的进度并兜底自动达成（任务确认事务内失败时的补偿）。"""
    stats: dict[str, Any] = {"phases": 0, "achieved": 0, "errors": 0}
    try:
        from app.modules.project import phase_service
    except Exception:  # noqa: BLE001
        return stats
    fn = getattr(phase_service, "recalc_all_phases", None)
    if fn is None:
        return stats
    try:
        return fn(db) or stats
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        stats["errors"] += 1
        logger.warning("期进度重算失败：%s", exc)
        return stats


# ====================================================================== 循环
INTERVAL = 600.0  # 10 分钟 tick；各 job 内部按"今天是否已跑过"去重，见 `_should_run`


def _should_run(last: dict[str, datetime], key: str, now: datetime, at_hour: int) -> bool:
    today = local_date_of(now) or today_local()
    target = datetime(today.year, today.month, today.day, at_hour, 0)
    return now >= target and last.get(key, datetime.min).date() < today


def cycle(db: Session, *, now: datetime | None = None, state: dict[str, Any] | None = None) -> dict[str, Any]:
    """跑一次：按各自的目标时刻决定是否执行（进程重启后当天仍会补跑）。"""
    now = now or now_utc()
    state = state if state is not None else _STATE
    last: dict[str, datetime] = state.setdefault("last", {})
    out: dict[str, Any] = {}

    schedule = [
        ("expire_projects", 0, lambda: expire_projects(db, now=now)),
        ("recalc_phases", 2, lambda: recalc_phases(db)),
        ("purge_project_trash", 3, lambda: purge_project_trash(db, now=now)),
        ("trim_doc_versions", 3, lambda: trim_doc_versions(db)),
    ]
    for key, hour, fn in schedule:
        if not _should_run(last, key, now, hour):
            continue
        try:
            out[key] = fn()
            last[key] = now
            db.commit()
        except Exception as exc:  # noqa: BLE001 - 单个 job 失败不阻塞其它
            db.rollback()
            out[key] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
            logger.exception("专项后台任务 %s 失败", key)
    return out


_STATE: dict[str, Any] = {}


def run_forever(rt: Any = None, interval: float = INTERVAL) -> None:
    """线程目标：每 `interval` 秒 tick 一次。"""
    from app.db.session import SessionLocal
    from app.worker import runtime as _runtime

    rt = rt or _runtime
    logger.info("project_jobs 启动（interval=%ss）", interval)
    while not rt.stopping.is_set():
        db = SessionLocal()
        try:
            stats = cycle(db)
            if stats:
                try:
                    rt.stats["project_jobs"] = {**stats, "at": as_iso(now_utc())}
                except Exception:  # noqa: BLE001
                    pass
                logger.info("专项后台任务：%s", stats)
        except Exception:  # noqa: BLE001 - 循环体吞异常
            db.rollback()
            logger.exception("project_jobs 周期失败")
        finally:
            db.close()
        if rt.stopping.wait(interval):
            break
    logger.info("project_jobs 已停止")


__all__ = [
    "expire_projects",
    "purge_project_trash",
    "trim_doc_versions",
    "recalc_phases",
    "cycle",
    "run_forever",
]
