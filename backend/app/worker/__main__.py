"""worker 进程入口：python -m app.worker

启动 7 个循环线程：
- scheduler：到期巡检计划 → 生成检查任务
- runner   ：领取检查任务 → 采集 → 落库
- evaluator：日指标 → 预警规则评估 → 通知
- retention：数据清理（每小时）
- importer ：消费 `import_job` 队列（异步大文件导入，**全局并发 1**，docs/10 §14）
- task_reminder：`resolved` 超 7 天未确认 → 通知组长兜底（只发一次，docs/18 §4.8 D6）
- project_jobs：专项到期/回收站清理/版本瘦身/期进度兜底重算（docs/20 §8、§11.4）
收到 SIGTERN/SIGINT 后停止领新任务并退出。
"""
from __future__ import annotations

import signal
import sys

from app.core.logging import get_logger, setup_logging
from app.worker import (
    evaluator,
    importer,
    project_jobs,
    retention,
    run_threads,
    runner,
    runtime,
    scheduler,
    task_reminder,
)

logger = get_logger("worker")


def main() -> int:
    setup_logging()
    logger.info("DSJ worker 启动（实例 %s）", runtime.instance_id if hasattr(runtime, "instance_id") else "-")

    run_threads(
        runtime,
        [
            ("scheduler", scheduler.run_forever),
            ("runner", runner.run_forever),
            ("evaluator", evaluator.run_forever),
            ("retention", retention.run_forever),
            ("importer", importer.run_forever),
            ("task_reminder", task_reminder.run_forever),
            ("project_jobs", project_jobs.run_forever),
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
