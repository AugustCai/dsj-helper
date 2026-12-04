# 模块 → 文件 → 表 映射（所有子智能体必须按此命名，避免冲突）

## 后端模块目录（`backend/app/modules/<name>/`）

每个模块内统一文件：`models.py`（ORM）、`schemas.py`（Pydantic 入参/出参）、`service.py`（业务）、`router.py`（HTTP）。

| 模块 dir | 拥有的表（`models.py` 里定义） | 拥有接口前缀 | owner |
|----------|------------------------------|--------------|-------|
| `user` | `sys_organization`, `sys_user`, `sys_role`, `sys_permission`, `sys_role_permission`, `sys_user_role`, `sys_refresh_token` | `/api/v1/auth/*`, `/api/v1/users*`, `/api/v1/roles*`, `/api/v1/orgs*` | backend-1 |
| `datasource` | `ds_datasource` | `/api/v1/datasources*` | backend-1 |
| `resource` | `resource_category`, `tag`, `resource`, `resource_owner`, `resource_tag` | `/api/v1/resources*`, `/api/v1/categories*`, `/api/v1/tags*` | backend-1 |
| `project` | `project`, `project_member`, `project_resource` | `/api/v1/projects*` | backend-1 |
| `inspect` | `inspect_plan`, `inspect_job`, `inspect_snapshot`, `resource_daily_metric`, `resource_state_event` | `/api/v1/inspect/*`, `/api/v1/resources/{id}/timeline`, `/api/v1/resources/{id}/series`, `/api/v1/resources/{id}/check-now` | backend-2 |
| `alert` | `alert_rule_template`, `alert_rule`, `alert`, `alert_event`, `notify_log`, `sys_heartbeat` | `/api/v1/alerts*`, `/api/v1/alert-rules/*` | backend-2 |
| `task` | `task`, `task_alert`, `task_version`, `task_member`, `task_edit_lock`, `task_edit_log`, `task_comment`, `task_activity`, `task_share`, `task_template` | `/api/v1/tasks*`, `/api/v1/shares/{id}`, `/api/v1/files/{id}`, `/api/v1/task-templates` | backend-3 |
| `ai` | `ai_call_log` | `/api/v1/system/ai-config`, `/api/v1/system/ai-logs` | backend-3 |
| `report` | `report` | `/api/v1/reports*` | backend-3 |
| `dashboard` | `board`, `board_widget` | `/api/v1/boards*`, `/api/v1/home/overview` | backend-3 |
| `notify` | （复用 `notify_log`，在 alert 模块） | `/api/v1/notifications*`(站内信), `/api/v1/system/notify-config` | backend-2 |
| `applink` | `app_link` | `/api/v1/app-links*` | backend-1 |
| `audit` | `audit_log` | `/api/v1/audit-logs`, `/api/v1/system/preferences` | backend-1 |
| `file` | `file_object` | `/api/v1/files*`（上传）；读取 `/api/v1/files/{id}` 也在 task 模块（backend-3 协调，见各 unit 文档） | backend-3 |

> 跨模块引用**只允许** `from app.modules.X.models import Y`（读模型），**不允许**直接写别的模块的表；需要写 → 调用对方 `service` 函数（在 unit 文档里声明依赖）。

## 公共能力（root 提供，可直接 import）

```python
from app.core.config import settings
from app.core.errors import AppError, not_found, forbidden, validation_error, conflict, unauthorized, not_implemented
from app.core.pagination import PageParams, parse_page, apply_sort, make_page
from app.core.timeutil import now_utc, as_iso, today_local, local_date_of, local_day_start_utc
from app.core.security import hash_password, verify_password, encrypt_secret, decrypt_secret, mask_secret, new_share_token, sha256_text, create_access_token, create_refresh_token, decode_token
from app.core.permissions import CurrentUser, get_current_user, require_perm, require_admin, apply_resource_scope, visible_resource_ids_subquery, team_user_ids, SCOPE_SELF, SCOPE_TEAM, SCOPE_ALL
from app.core.storage import get_store, validate_upload
from app.core.cache import get_json, set_json, delete, incr_window
from app.core.logging import get_logger, trace_id_var
from app.db.base import Base, PkMixin, TimestampMixin
from app.db.session import get_db, SessionLocal, session_scope, engine
```

## 统一响应格式

- 列表：`{items, total, page, page_size, pages}`（`make_page`）
- 详情/单对象：直接返回 schema dict；时间字段用 `as_iso()` 转 ISO8601 `Z` 字符串输出（**所有出参时间都用 str**，不要返回裸 datetime）
- 错误：`AppError`，全局 handler 已注册（`app/main.py`）

## 系统库表前缀与命名

- `sys_*`：组织/用户/角色/权限/刷新令牌/心跳
- `ds_datasource`：数据源
- 其余按上表。**不要改表名**。

## 种子数据

`app/db/seed.py`（root 维护）：3 个角色（admin/leader/operator）、权限点、管理员账号、任务模板、规则模板、看板模板。
若你需要在种子中增加数据，**不要直接改 seed.py**，在 `docs/dev/UNIT-<unit>.md` 的"种子需求"一节列出。
