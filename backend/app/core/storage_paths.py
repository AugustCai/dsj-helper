"""附件/文档在**存储层的真实目录结构**（用户需求："真实路径也要加上对应路径"）。

## 为什么需要

历史上所有上传（任务附件、专项文档、导入文件）都平铺在 `STORAGE_LOCAL_DIR` 根目录下，
文件名是 `{uuid}.ext`。打开数据卷只能看到几千个散文件，**无法按业务定位**，也无法按专项/任务
整体备份、迁移、清理。

## 结构约定

```
<STORAGE_LOCAL_DIR>/
├── projects/<project_id>/docs/<uuid>.ext          专项文档（文档库）
├── projects/<project_id>/task-<task_id>/<uuid>.ext 该专项下某任务的附件
├── tasks/<task_id>/<uuid>.ext                     不属于专项的运维任务附件
├── avatars/<user_id>/<uuid>.ext                   头像（预留）
└── imports/<job_id>/<uuid>.ext                    异步导入的临时文件
```

- **专项文档与任务附件分开**：专项文档归 `projects/<pid>/docs`，任务附件归 `tasks/<tid>` 或
  `projects/<pid>/task-<tid>`（任务归属某专项时），互不混杂——这正是用户提的"专项用专项专用文件夹、
  任务用任务文件夹"。
- 任务**归档/清理时按目录整体处理**成为可能（`projects/12/` 一删即整个专项的文件）。
- 对象存储（MinIO）下前缀即"目录"，结构完全一致。

## 兼容

- **新写入**走带前缀的 key；**历史对象**仍是根目录平铺的 `{uuid}.ext`，`get/open_stream` 按
  `object_key` 原样读取，**不受影响**（key 存在 DB 里，不做推测）。
- 需要把历史文件也搬进新结构时，运行 `backend/scripts/reorganize_storage.py`（见该脚本）。
"""
from __future__ import annotations

PREFIX_PROJECT_DOCS = "projects/{project_id}/docs"
PREFIX_PROJECT_TASK = "projects/{project_id}/task-{task_id}"
PREFIX_TASK = "tasks/{task_id}"
PREFIX_IMPORT = "imports/{job_id}"
PREFIX_AVATAR = "avatars/{user_id}"


def project_docs(project_id: int | None) -> str | None:
    """专项文档目录。`project_id` 为空（理论上不会）时回退根目录。"""
    if not project_id:
        return None
    return PREFIX_PROJECT_DOCS.format(project_id=int(project_id))


def project_task(project_id: int | None, task_id: int | None) -> str | None:
    """某专项下某任务的附件目录（`projects/<pid>/task-<tid>`）。"""
    if not project_id or not task_id:
        return task_attachments(task_id)
    return PREFIX_PROJECT_TASK.format(project_id=int(project_id), task_id=int(task_id))


def task_attachments(task_id: int | None) -> str | None:
    """不属于专项的任务附件目录（`tasks/<tid>`）。"""
    if not task_id:
        return None
    return PREFIX_TASK.format(task_id=int(task_id))


def import_job(job_id: int | None) -> str | None:
    if not job_id:
        return None
    return PREFIX_IMPORT.format(job_id=int(job_id))


def avatar(user_id: int | None) -> str | None:
    if not user_id:
        return None
    return PREFIX_AVATAR.format(user_id=int(user_id))


__all__ = [
    "PREFIX_PROJECT_DOCS",
    "PREFIX_PROJECT_TASK",
    "PREFIX_TASK",
    "PREFIX_IMPORT",
    "PREFIX_AVATAR",
    "project_docs",
    "project_task",
    "task_attachments",
    "import_job",
    "avatar",
]
