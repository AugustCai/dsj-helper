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
    "app.modules.backup.models",     # sys_backup_job（数据库备份队列，docs/29）
    "app.modules.dashboard.models",
    "app.modules.applink.models",
    "app.modules.audit.models",
    "app.modules.file.models",
    "app.modules.notify.channels",   # sys_notify_config（通知渠道配置）
    "app.modules.ops.models",        # ops_calendar/ops_holiday_import/ops_leave_request/ops_duty_shift/category_owner
    "app.modules.importer.models",   # import_job（异步导入）
    # 台账平台（docs/23a）：框架基类在本文件（抽象，无表）；**具体台账表在各 specs/<code>.py**，
    # 装台账时在 `app/modules/ledger/specs/__init__.py` 的 `_SPEC_LIST` 登记后，
    # 需要把对应模块路径追加到此列表（或直接在此补一行 `app.modules.ledger.specs.<code>`）。
    # 本期（S1 框架阶段）`SPECS` 为空 → 无台账表，`create_all` / Alembic 看不到任何 ledger_* 表，符合预期。
    "app.modules.ledger.models_base",  # LedgerBase（abstract，登记它只为集中导入顺序可读）
    "app.modules.ledger.specs",        # 目前为空；装台账后其 models 随之被导入
    # 动态台账（docs/31）：ledger_dynamic_def / ledger_dynamic_col。
    # ⚠️ 它**不在** `ledger.specs` 里：动态台账不是"又一张台账"（无物理表、无 CRUD、无菜单），
    #    只是宿主台账页面内的只读视图（docs/31 §3 / D1/D3）。
    "app.modules.ledger_dynamic.models",
    # 内置台账配置层（docs/33）：ledger_view_cfg / ledger_field_cfg（P1；P2 追加自定义字段表）。
    "app.modules.ledger_config.models",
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
