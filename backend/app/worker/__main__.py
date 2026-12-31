"""worker 进程入口：python -m app.worker

启动 10 个循环线程：
- scheduler：到期巡检计划 → 生成检查任务；**+ 到点把当周周报放进队列**（docs/27 §5.1）
- runner   ：领取检查任务 → 采集 → 落库
- evaluator：日指标 → 预警规则评估 → 通知
- retention：数据清理（每小时）
- importer ：消费 `import_job` 队列（异步大文件导入，**全局并发 1**，docs/10 §14）
- task_reminder：`resolved` 超 7 天未确认 → 通知组长兜底（只发一次，docs/18 §4.8 D6）
- task_urge   ：超期任务每天 08:00 自动催办处理人/协作人/步骤实施人（每任务每日 1 次）
- project_jobs：专项到期/回收站清理/版本瘦身/期进度兜底重算（docs/20 §8、§11.4）
- report_jobs：消费 `report` 队列 → 逐份生成个人周报（**全局并发 1**，docs/27 §5.2）
收到 SIGTERN/SIGINT 后停止领新任务并退出。
"""
from __future__ import annotations

import signal
import sys

from app.core.logging import get_logger, setup_logging
from app.worker import (
    backup_jobs,
    evaluator,
    importer,
    project_jobs,
    report_jobs,
    retention,
    run_threads,
    runner,
    runtime,
    scheduler,
    task_reminder,
    task_urge,
    tms_sync,
)

logger = get_logger("worker")


def _register_import_adapters() -> None:
    """把「按台账动态生成」的导入适配器注册进 `importer.adapters.ADAPTERS`。

    ⚠️ **worker 必须自己注册一次**（踩过的坑）：台账适配器是在 `app.modules.ledger.router`
    的**模块级** `_register_adapters()` 里注册的，而那个模块只有 **api 进程**（`registry.py`）
    会加载。worker 不导入 router，于是 worker 进程里 `ADAPTERS` 只有 `resource`，
    所有台账导入任务都被判成「暂不支持的导入类型：ledger_delivery」→ 作业全部 failed。
    表现为：api 里提交导入返回 202 正常，查进度却一直是 failed。

    注册失败不阻断 worker 启动（其它导入业务还能跑），只记日志。
    """
    from app.modules.importer.adapters import ADAPTERS

    try:
        import app.modules.ledger.router  # noqa: F401 - 导入即完成注册（模块级副作用）
        logger.info("导入适配器已注册：%s", sorted(ADAPTERS))
    except Exception as exc:  # noqa: BLE001 - 台账模块缺失/未迁移时不影响其它导入
        logger.warning("台账导入适配器注册失败（已跳过）：%s", exc)


def main() -> int:
    setup_logging()
    logger.info("DSJ worker 启动（实例 %s）", runtime.instance_id if hasattr(runtime, "instance_id") else "-")
    _register_import_adapters()

    run_threads(
        runtime,
        [
            ("scheduler", scheduler.run_forever),
            ("runner", runner.run_forever),
            ("evaluator", evaluator.run_forever),
            ("retention", retention.run_forever),
            ("importer", importer.run_forever),
            ("task_reminder", task_reminder.run_forever),
            ("task_urge", task_urge.run_forever),
            ("project_jobs", project_jobs.run_forever),
            # 周报：scheduler 负责"到点入队"，这里负责"逐份生成"（docs/27 §5.2）
            ("report_jobs", report_jobs.run_forever),
            # 数据库备份：scheduler 负责"到点入队"，这里负责"执行 mysqldump"（docs/29 §5.4）
            ("backup_jobs", backup_jobs.run_forever),
            # 工作任务对接三方 TMS（docs/34）：自动同步（interval/daily）+ outbox 重试
            ("tms_sync", tms_sync.run_forever),
        ],
    )

    def _on_signal(signum, frame):  # noqa: ARG001
        logger.info("收到信号 %s，准备退出…", signum)
        runtime.stop()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    runtime.stopping.wait()
    logger.info("worker 已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())
