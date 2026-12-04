# UNIT-backend-1 · 身份权限 + 数据源 + 资源台账 + 专项 + 应用导航 + 审计 + 种子

> 状态：**进行中**（开工时间 2026-12-03）
> 拥有路径：`app/modules/{user,datasource,resource,project,applink,audit}/`、`app/db/seed.py`、
> `tests/test_b1_*.py`、`migrations/versions/0001_b1_*.py`、本文档。
> 不修改：`app/main.py`、`app/core/*`、`app/db/base_import.py`、`app/modules/registry.py`、其他模块目录。

（交付说明在完成时补齐）

---

## 交付说明（2026-12-04 收尾）

> 前任 agent 中断后由 root 补齐 `resource/router.py`、`resource.service.get_detail`、`project/schemas.py`、`project/router.py`、`applink/`（models/schemas/service/router）。

### 接口清单
- 认证：`POST /auth/login|refresh|logout`、`GET /auth/me`、`POST /auth/password`
- 用户：`GET/POST/PUT/DELETE /users`、`GET /users/options`、`POST /users/{id}/handover`
- 角色/组织：`GET /roles`、`PUT /roles/{id}`、`GET/POST/PUT/DELETE /orgs`
- 数据源：`GET/POST/PUT/DELETE /datasources`、`POST /datasources/test`、`POST /datasources/{id}/test|probe`、`GET /datasources/{id}/objects`
- 资源：`GET/POST /resources`、`GET/PUT/DELETE /resources/{id}`（详情含 plans/rule 摘要）、`POST /resources/batch`、`POST /resources/import`、`GET /resources/import-template`、`GET /resources/export`
- 分类/标签：`GET/POST/PUT/DELETE /categories`、`/tags`
- 专项：`GET/POST/PUT/DELETE /projects`、`/projects/{id}/members`、`/projects/{id}/resources`
- 应用导航：`GET/POST/PUT/DELETE /app-links`（URL 仅 http/https，不做参数替换）
- 审计/偏好：`GET /audit-logs`、`GET/PUT /system/preferences`

### 表
`sys_organization/sys_user/sys_role/sys_permission/sys_role_permission/sys_user_role/sys_refresh_token`、`ds_datasource`、`resource_category/tag/resource/resource_owner/resource_tag`、`project/project_member/project_resource`、`app_link`、`audit_log`、`system_config`

### 种子（`app/db/seed.py`）
`run_seed` / `create_admin` / `seed_all`（幂等）；3 角色（admin/leader/operator）+ 权限点 + 初始管理员（随机密码打印日志）；调用 `seed_templates_bridge` 写入任务/规则/看板模板。

### 测试
`backend/tests/test_integration_smoke.py`（真实 MySQL）覆盖登录、数据源密码不回显、资源 CRUD、app-link 协议校验；`pytest tests -q` 全绿。
