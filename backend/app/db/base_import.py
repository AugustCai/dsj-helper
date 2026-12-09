"""集中导入全部 ORM model，供 `Base.metadata.create_all()` / Alembic 自动发现。

各模块 model 就绪后由 root 在此登记；子智能体**不要修改本文件**。
"""
from app.db.base import Base

_MODELS = [
    "app.modules.user.models",
    "app.modules.datasource.models",
    "app.modules.resource.models",
    "app.modules.project.models",
    # 专项中心（docs/20）：文档库 / 文件夹 / 版本 / 编辑锁 / 分期里程碑
    # 单独成文件，避免 models.py 过长；这里显式登记保证 create_all / Alembic 都能看到。
    "app.modules.project.document_models",
    "app.modules.project.phase_models",
    "app.modules.inspect.models",
    "app.modules.alert.models",
    "app.modules.task.models",
    "app.modules.ai.models",
    "app.modules.report.models",
    "app.modules.dashboard.models",
    "app.modules.applink.models",
    "app.modules.audit.models",
    "app.modules.file.models",
    "app.modules.notify.channels",   # sys_notify_config（通知渠道配置）
    "app.modules.ops.models",        # ops_calendar/ops_holiday_import/ops_leave_request/ops_duty_shift/category_owner
    "app.modules.importer.models",   # import_job（异步导入）
]


def import_all_models() -> None:
    import importlib

    for path in _MODELS:
        try:
            importlib.import_module(path)
        except ImportError:
            continue


def metadata():
    import_all_models()
    return Base.metadata
