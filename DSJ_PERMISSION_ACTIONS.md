# 权限体系改造 · 操作目录（全量 88 个操作）

> 配套方案：[`DSJ_PERMISSION_REDESIGN_PLAN.md`](./DSJ_PERMISSION_REDESIGN_PLAN.md)（先读方案了解模型，本文件是操作清单明细）

## 一、核心设计：库 = 骨架，代码 = 描述与默认值，种子 = 合并

三层职责，**不要混**：

| 层 | 内容 | 是否可变 |
|---|---|---|
| **DB**（`sys_menu` / `sys_page` / `sys_action` / `sys_role_permission`） | 页面与操作的**集合本身**（key）、层级（parent_key / sort）、调用方确认过的默认授权 | 可变：加菜单**不改代码、不迁移**，管理员在界面上加/改 |
| **代码 `permission_def.py`** | key 的**中文名、说明、分组、图标、独占的菜单权限码、各动作的「适用页面」候选** | 随版本更新，**不删 key** |
| **`db/seed.py`** | 把代码里的**新 key 补进库**（只增不删），给内置角色 **grant 默认授权**（只加不减） | 每次启动执行（`python -m app.cli seed`），幂等 |

由此得到：
- **用户加菜单**：只在界面加 → 马上能给角色配权限 → 不用改代码、不用迁移、无需登录即可生效（权限改了**立即生效**，见 §五）。
- **开发者加页面**：后端 `PERMISSION_PAGES` 声明一行 + 前端 `AppNav` 一行（名字/图标/在权限配置里能选中），→ 菜单仍可在界面上加，或者给当前管理员角色补一条默认授权（只影响调过 `restore_default` 的角色，见 §五.3 默认授权）。
- **key 永不删除，只标记 `deprecated`**：老数据里的授权不会炸，只是从「可勾选列表」里隐藏。

## 二、数据结构

```text
sys_menu(id, menu_key UNIQUE, parent_menu_key NULL, title, icon, sort, is_group, page_key NULL, perm_code, status, source, is_builtin)
    ├── 分组（is_group=1）：parent_menu_key 为空的分组，如 menu.task / menu.resource
    └── 菜单（is_group=0）：sch.plan、sch.alert.rule、sys.datasource ... 指向一个页面

sys_page(id, page_key UNIQUE, menu_key UNIQUE, path, route_name, module_key, name, icon, description, status, source)
        ↑ 页面：被菜单指向，同时被「操作」引用（页面上有哪些操作可以配置）

sys_action(id, action_key UNIQUE, page_key, code, name, description, source)
        ↑ 操作：挂在页面上，是「可让有权限的用户操作」的最小单位；权限码 = 操作的管理权限码

sys_permission(id, code UNIQUE, ...群, type=menu|page|action, scope=menu|page|action|')  ← 每个菜单/页面/操作一个权限码
sys_role_permission(role_id, permission_id)  ← 现有表，不做结构改造
```

**权限码命名（最终统一，前端/后端只能引用这一种写法）**

| 类型 | 形式 | 例子 |
|---|---|---|
| 菜单（分组导航） | `menu:<menu_key>` | `menu:menu.task`、`menu:menu.sys` |
| 页面 | `menu:<page_key>` | `menu:task.list`、`menu:res.plan`、`menu:alert.rule` |
| 操作 | `<module>:<verb>`（沿用现有动作风格） | `inspect:run_now`、`alert:ack`、`task:confirm`、`system:config` |

> 页面强制勾选菜单：保存授权时如果勾了页面未勾菜单，后端自动补菜单（返回 `auto_checked: ['menu:menu.task', ...]` 让界面提示）。
> **旧码全部作为「菜单权限码」保留**（`task:create` 同时是任务列表的菜单码 + 创建任务的操作码，别名表反查），下次保存时自动归一成 `menu:task.list`；行为与旧版一致。

## 三、全量操作目录（共 89 个操作键）

### A. 工作台（页面 `wb.home` → 路由 `/workbench` · 菜单无分组，顶层菜单 `menu:menu.wb.home`）

| 操作 key | code | 名称 | 位置 | 适用页面 | 对应后端接口（现码） |
|---|---|---|---|---|---|
| `wb.kpi.quick` | `quick:link` | 工作台快捷入口 | 工作台 | wb.home | 无接口（纯前端显示 KPI 卡 / 快捷跳转，跳转目标页面由目标页权限再校验） |

> 工作台 KPI/待办数据由 `/home/overview`（现仅需登录）提供，**不需要操作权限**。

### B. 工作任务（分组 `menu.task`）

**页面 `task.list` `/task/list`（菜单码 `menu:task.list`，旧码别名 `task:create`/`task:edit`）**

| 操作 key | code | 名称 | 位置 | 适用页面 | 后端接口（现码） |
|---|---|---|---|---|---|
| `task.list.create` | `task:create` | 新建任务 | 列表页头 | task.list | `POST /tasks`（`task:create`）|
| `task.list.recognize` | `task:recognize` | 从图片识别建单 | 列表页头 | task.list | `POST /tasks/recognize-image`、`POST /tasks/from-image` |
| `task.list.toggle` | `task:toggle_status` | 切换状态（属性兼容） | 列表行 | task.list | `PATCH /tasks/{id}`（legacy） |
| `task.list.batch` | `task:batch` | 批量指派 | 列表页头 | task.list | `PUT /tasks/{id}`（现仅有 `task:edit`） |

**页面 `task.detail` `/task/:id`（菜单码 `menu:task.detail`，菜单树里按 `task.list` 的权限走，即不在侧栏出现）**

| key | code | 名称 | 位置 | 适用页面 | 接口 |
|---|---|---|---|---|---|
| `task.detail.receive` | `task:receive` | 接收 | 详情·操作区 | task.detail | `POST /tasks/{id}/receive` |
| `task.detail.assign` | `task:assign` | 派发 | 详情·操作区 | task.detail | `POST /tasks/{id}/assign` |
| `task.detail.start` | `task:start` | 开始处理 | 详情·操作区 | task.detail | `POST /tasks/{id}/start` |
| `task.detail.progress` | `task:progress` | 补记进度 | 详情·处理记录 | task.detail | `POST /tasks/{id}/progress` |
| `task.detail.submit` | `task:submit` | 提交完成 | 详情·操作区 | task.detail | `POST /tasks/{id}/submit` |
| `task.detail.confirm` | `task:confirm` | 确认完成 | 详情·操作区 | task.detail | `POST /tasks/{id}/confirm` |
| `task.detail.reject` | `task:reject` | 打回 | 详情·操作区 | task.detail | `POST /tasks/{id}/reject` |
| `task.detail.reopen` | `task:reopen` | 重开 | 详情·操作区 | task.detail | `POST /tasks/{id}/reopen` |
| `task.detail.cancel` | `task:cancel` | 撤销 | 详情·操作区 | task.detail | `POST /tasks/{id}/cancel` |
| `task.detail.problem` | `task:problem_edit` | 修改问题描述与附件 | 详情·问题描述卡片 | task.detail | `PATCH /tasks/{id}/problem` |
| `task.detail.subtask_manage` | `task:subtask_manage` | 增删改/指派实施步骤 | 详情·实施步骤 | task.detail | `GET/POST/PUT/DELETE /tasks/{id}/subtasks*` |
| `task.detail.subtask_status` | `task:subtask_status` | 更新步骤状态/备注/附件 | 详情·实施步骤 | task.detail | `PATCH /tasks/{id}/subtasks/{sid}`（步骤处理人本人） |
| `task.detail.ai_split` | `task:ai_split` | AI 拆解实施步骤 | 详情·实施步骤 | task.detail | `POST .../subtasks/ai-split` |
| `task.detail.ai_review` | `task:ai_review` | AI 评审问题描述 | 详情·问题描述卡片 | task.detail | `POST .../problem-ai/review/*` |
| `task.detail.comment` | `task:comment` | 评论 | 详情·评论 | task.detail | `POST /tasks/{id}/comments` |
| `task.detail.follow` | `task:follow` | 关注/取消关注 | 详情 | task.detail | `POST/DELETE /tasks/{id}/members` |
| `task.detail.edit` | `task:edit` | 编辑任务正文（project 类，需编辑锁） | 详情·正文 | task.detail | `PUT /tasks/{id}`、`/lock*` |
| `task.detail.share` | `task:share` | 分享 | 详情·页头 | task.detail | `POST /tasks/{id}/shares`、`DELETE /shares/{id}` |
| `task.detail.cleanup` | `task_close` | 关闭/删除任务 | 详情·更多 | task.detail | `POST /tasks/{id}/close`、`DELETE /tasks/{id}` |

> **流程动作的双重闸门（必须实现，否则"操作权限"会绕过任务闭环红线）**：
> 每个流程动作 = 「角色级操作权限（可配置）」**且**「任务级资格判定（不可配置，现有 `flow._may_*`）」。
> 例：`task:confirm` 授权给某角色后，该角色仍**只能确认自己作为接收人的任务**；`task:submit` 同理；
> 接收人/组长/管理员这些资格判定**不随权限变化**。管理员仍 `is_admin` 全通。

**页面 `task.template` `/task/templates`（菜单码 `menu:task.template`，旧码别名 `task:edit`）**

| key | code | 名称 | 接口 |
|---|---|---|---|
| `task.template.write` | `task_template:write` | 维护任务模板 | `POST/PUT/DELETE /task-templates`、`POST /{code}/reset` |

### C. 数据资源（分组 `menu.resource`）

**页面 `res.list` `/resource/list`（`menu:res.list`，旧码 `resource:read`；详情 `/resource/:id` 沿用同菜单码）**

| key | code | 名称 | 接口（现码） | 备注 |
|---|---|---|---|---|
| —（页面码） | `menu:res.list` | 进入资源台账（含详情页） | `GET /resources`、`GET /resources/{id}`，及 timeline/series/partitions | 旧码 `resource:read` 走别名 |
| `res.create` | `resource:write` | 新建资源 | `POST /resources` | 现码不变 |
| `res.edit` | `resource:edit` | 编辑资源 / 启用停用 | `PUT /resources/{id}`（**不含 owners 字段**）、`POST /resources/batch`（enable/disable/set_category） | **新拆出** |
| `res.delete` | `resource:delete` | 删除资源 | `DELETE /resources/{id}` | 现码不变 |
| `res.owner` | `resource:owner` | **变更负责人（可配置）** | `POST /resources/batch`（`action=set_owner`）、`PUT /resources/{id}` 携带 `owners` | **Q2 确认：拆成独立权限，任意角色可勾选**；默认 leader/admin |
| `res.import` | `resource:import` | 导入（Excel/异步） | `POST /resources/import*`、`GET /imports*` | 现码不变 |
| `res.export` | `resource:export` | 导出 | `GET /resources/export`、`/imports/{id}/download` | **新码**（原导出借的是 import 权限） |
| `res.run_now` | `inspect:run_now` | 立即巡检 | `POST /resources/{id}/check-now` | 现码不变 |
| `res.plan.write` | `inspect:plan` | 建/改巡检计划 | `POST /resources/{id}/plans`、`PUT /inspect/plans/*` | 现码不变 |
| `res.plan_run` | `inspect:plan_run` | 立即执行计划 | `POST /inspect/plans/{id}/run` | **新码**（与"立即巡检"分开） |
| `res.to_task` | `resource:to_task` | 资源转运维任务 | `POST /tasks`（服务层复用） | 新码；也可复用 `task:create` |

**页面 `res.plan` `/resource/plans`（`menu:res.plan`，旧码 `inspect:plan`）**

| key | code | 名称 | 接口 |
|---|---|---|---|
| `res.plan.write` | `inspect:plan` | 新建/编辑/启停巡检计划 | `POST/PUT/DELETE /inspect/plans*` |
| `res.plan.run` | `inspect:run_now` | 立即执行 | `POST /inspect/plans/{id}/run` |

**页面 `res.job` `/resource/jobs`（`menu:res.job`，旧码 `inspect:plan`）**

| key | code | 名称 | 接口 |
|---|---|---|---|
| `res.job.bulk` | `inspect:bulk_run` | 批量执行采集 | `POST /inspect/jobs/bulk-run` |
| `res.job.retry` | `inspect:retry` | 重试失败任务 | `POST /inspect/jobs/{id}/retry` |

> 采集记录是**审计属性**：只读、不允许删改（不改现状）。

### D. 预警中心（分组 `menu.alert`）

**页面 `alert.list` `/alert/list`（`menu:alert.list`，旧码别名 `alert:ack`/`alert:resolve`）**

| key | code | 名称 | 接口 |
|---|---|---|---|
| `alert.list.ack` | `alert:ack` | 认领 | `POST /alerts/{id}/ack` |
| `alert.list.resolve` | `alert:resolve` | 关闭 | `POST /alerts/{id}/resolve` |
| `alert.list.silence` | `alert:silence` | 静默 | `POST /alerts/{id}/silence` |
| `alert.list.batch_ack` | `alert:batch_ack` | 批量认领/关闭（批次层） | `POST /alert-events/batch/{id}/ack` |
| `alert.list.to_task` | `task:create` | 预警转任务 | `POST /tasks/from-alert` |
| `alert.list.trial` | `alert:trial` | 试运行开关（顶栏横幅） | `GET/PUT /system/trial-mode` |

**页面 `alert.rule` `/alert/rules`（`menu:alert.rule`，旧码 `alert_rule:write`）**

| key | code | 名称 | 接口 |
|---|---|---|---|
| `alert.rule.template` | `alert_rule:template_write` | 维护规则模板 | `POST/PUT/DELETE /alert-rules/templates*` |
| `alert.rule.write` | `alert_rule:write` | 分配/修改规则 | `POST/PUT/DELETE /alert-rules*` |

### E. 数据看板（分组 `menu.board`）

**页面 `board.mine` `/board/mine`（`menu:board.mine`）、`board.project` `/board/projects`（`menu:board.project`）**

| key | code | 名称 | 适用页面 | 接口 |
|---|---|---|---|---|
| `board.create` | `board:create` | 新建看板 | mine, project | `POST /boards` |
| `board.layout` | `board:layout` | 编辑布局/增删组件 | mine, project | `PUT /boards/{id}/layout`、`POST/PUT/DELETE /boards/{id}/widgets*` |
| `board.delete` | `board:delete` | 删除看板 | mine, project | `DELETE /boards/{id}` |

**页面 `board.global` `/board/global`（`menu:board.global`，旧码 `board:global:edit`）**

| key | code | 名称 | 接口 |
|---|---|---|---|
| `board.global.edit` | `board:global_edit` | 编辑全体大板 / 模板 | `POST/PUT/DELETE /boards*`（`board_type=global/template`） |

### F. 运维日历（分组 `menu.ops`）

**页面 `ops.calendar` `/ops/calendar`（`menu:ops.calendar`，旧码 `calendar:view`）**

| key | code | 名称 | 接口 |
|---|---|---|---|
| `ops.calendar.holiday` | `calendar:manage` | 维护节假日/调休 | `POST/PUT/DELETE /calendar/entries*` |
| `ops.calendar.import` | `calendar:import` | 导入节假日 | `POST /calendar/import` |
| `ops.calendar.leave_quick` | `leave:apply` | 日历上快速请假 | `POST /leaves` |

**页面 `ops.leave` `/ops/leaves`（`menu:ops.leave`，旧码别名 `leave:apply`/`leave:approve`）**

| key | code | 名称 | 接口 |
|---|---|---|---|
| `ops.leave.apply` | `leave:apply` | 申请/撤回休假 | `POST /leaves`、`POST /leaves/{id}/cancel` |
| `ops.leave.approve` | `leave:approve` | 审核休假 | `POST /leaves/{id}/approve`、`POST /leaves/{id}/reject` |

**页面 `ops.duty` `/ops/duty`（`menu:ops.duty`，旧码 `duty:manage`）**

| key | code | 名称 | 接口 |
|---|---|---|---|
| `ops.duty.manage` | `duty:manage` | 排班 | `POST/DELETE /duty-shifts*` |

**页面 `ops.directory` `/ops/directory`（`menu:ops.directory`，旧码 `directory:view`）**

| key | code | 名称 | 接口 |
|---|---|---|---|
| `ops.directory.owner` | `category:owner` | 维护分类 A/B 角 | `PUT /categories/{id}/owners` |

### G. 专项管理（分组 `menu.project` → 页面 `proj.list` `/project`）

| key | code | 名称 | 接口 |
|---|---|---|---|
| `proj.create` | `project:create` | 新建专项 | `POST /projects` |
| `proj.edit` | `project:write` | 编辑专项（名称/成员/纳管） | `PUT /projects/{id}`、`POST/DELETE /projects/{id}/members`、`POST/DELETE /projects/{id}/resources` |
| `proj.delete` | `project:delete` | 删除专项 | `DELETE /projects/{id}` |

### H. 应用导航（分组 `menu.applink` → 页面 `app.home` `/applink`）

| key | code | 名称 | 接口 |
|---|---|---|---|
| `app.view` | `applink:view` | 查看应用导航（无此权限则菜单隐藏） | `GET /app-links` |
| `app.manage` | `applink:manage` | 维护系统入口/排序 | `POST/PUT/DELETE /app-links*` |

> `GET /app-links` 被顶栏「应用」下拉复用 → 顶栏请求要 `silent`，无权限时只显示"暂无外部系统"。

### I. 系统管理（分组 `menu.system`）

| 页面 | 菜单码 / 路由 | 操作 key | code | 名称 | 接口 |
|---|---|---|---|---|---|
| `sys.user` | `menu:sys.user` `/system/users` | `sys.user.manage` | `user:manage` | 用户增删改/重置密码/交接 | `/users*`（含 `reset-password`、`handover`） |
| | | `sys.role.manage` | `role:manage` | 角色与权限矩阵 | `/roles*`、`/roles/permissions`、`/roles/{id}/permissions` |
| `sys.org` | `menu:sys.org` `/system/orgs` | `sys.org.manage` | `org:manage` | 组织架构维护 | `POST/PUT/DELETE /orgs*` |
| `sys.datasource` | `menu:sys.datasource` `/system/datasources` | `sys.ds.read` | `datasource:read` | 查看数据源（含连接测试/探测） | `GET /datasources*`、`POST /datasources/test`、`/probe` |
| | | `sys.ds.write` | `datasource:write` | 新增/编辑/删除数据源 | `POST/PUT/DELETE /datasources*` |
| `sys.category` | `menu:sys.category` `/system/categories` | `sys.infra.write` | `system:config` | 分类与标签维护 | `/categories*`、`/tags*` |
| `sys.notify` | `menu:sys.notify` `/system/notify` | `sys.notify.write` | `notify:config` | 通知渠道配置/测试 | `GET/PUT /system/notify-config`、`POST .../test` |
| `sys.ai` | `menu:sys.ai` `/system/ai` | `sys.ai.read` | `ai:view` | 查看 AI 配置与调用日志 | `GET /system/ai-config`、`/system/ai-logs*` |
| | | `sys.ai.write` | `system:config` | 修改 AI 配置/测试调用 | `PUT /system/ai-config`、`POST /system/ai-config/test` |
| `sys.audit` | `menu:sys.audit` `/system/audit` | `sys.audit.export` | `audit:export` | 导出审计日志 | 前端导出（仅前端门禁，因接口是分页读） |
| `sys.pref` | `menu:sys.pref` `/system/preferences` | `sys.pref.write` | `system:config` | 系统名称/保留策略 | `PUT /system/preferences` |

### J. 权限配置（分组 `menu.sysperm`，**新增**）

| 页面 | 菜单码 / 路由 | 操作 key | code | 名称 | 接口 |
|---|---|---|---|---|---|
| `sys.perm` | `menu:sys.perm` `/system/access` | `sys.perm.manage` | `role:manage` | 页面/菜单/操作授权编辑 | `PUT /access/roles/{id}/permissions` |
| | | `sys.perm.menu_edit` | `access:menu_manage` | 维护菜单树（新增/改名/排序/归组） | `POST/PUT/DELETE /access/menus*` |
| | | `sys.perm.page_edit` | `access:page_manage` | 维护页面/操作目录 | `POST/PUT/DELETE /access/pages*`、`/access/actions*` |
| | | `sys.perm.preview` | `access:preview` | 「以此角色预览菜单」 | `GET /access/menus?preview_role_id=` |

## 四、后端校验统一入口与「无码即拒绝」清单

**代码里禁止再出现 `require_perm("旧动作码")` 的硬编码**，统一改为：

```python
DEP = require_action("task.detail.confirm")       # 也可 require_action(["alert.ack", "alert.resolve"]) 任一
DEP_PAGE = require_page("task.list")               # 页面访问（路由级别；用于列表/详情 GET）
DEP_ANY = require_any_page("alert.list", "alert.rule")   # 多页面共用的字典接口
```

实现：
- `CurrentUser.action_codes: set[str]`（现 `permissions` 字段**保留为兼容别名**，其值 = 全部权限码的并集）；
- 菜单/页面/操作三类权限码在解析当前用户时统一装载进 `permissions`；`has(code)` 不变；
- 别名归一：`ALIASES = {"alert.list": ["alert:ack", "alert:resolve"], "task.list": ["task:create", "task:edit"], ...}`。
  检查 `menu:x` 时先查别名（旧库里只备了 `task:create` 也能看到任务列表）；
  **保存授权时由后端把新码写进 `sys_role_permission`**，老码自然失效。

**无码即拒绝清单（上线前必须逐一补权限，防止"任何登录用户都能调用"）**

| 接口 | 现状 | 目标 |
|---|---|---|
| `GET /projects`、`GET /projects/{id}`、`GET /projects/{id}/members`、`GET /projects/{id}/resources` | 仅登录 | `require_page("proj.list")` |
| `GET /boards/widget-types`、`GET /boards/{id}` | 仅登录 | `require_any_page("board.mine","board.project","board.global")` + board 级 `can_view` |
| `GET /app-links` | 仅登录 | `require_action("app.view")` |
| `GET /orgs` | 仅登录 | `require_page("sys.org")` 或 `user:manage`（编辑画面用它拉树）；其它页面用的是 `/users/options` |
| 详情/附件 `GET /files/{id}` | 仅登录 + 归属校验 | 保持（附件归属是数据权限，不进操作权限） |
| `/home/*` | 仅登录 | 保持（工作台数据页，KPI 由工作台菜单权限控制） |

> `project` 的读权限放开到"登录即可"是历史遗留（旧码 `project:write` 只拦写），新增 `proj.list` 页面码后**默认给全部内置角色**，行为不变；但从此可以"看不到专项"。

## 五、行为约定

1. **菜单/页面/操作三层判断**：
   - 侧栏去重渲染：`visible = 有任一子菜单可显示` → 分组；`有 menu:<page_key>` → 菜单；
   - 路由守卫：`meta.page_key` 无权限 → `/403`；
   - 按钮：`v-has-perm="'<action code>'"`（沿用现有指令，增加「缺权限时给"无可操作"提示」的 `v-has-perm.hide-tips`）。
2. **角色预览**：权限配置页选角色 → 「预览」按该角色的菜单树渲染侧栏（root 里 `menuStore.preview(roleId)`），下班前可回退。
3. **默认授权（seed 内置角色）**：
   - `admin`：全量（`is_admin` 短路，无需逐条授予）；
   - `leader`：A~H 全部页面 + 对应操作，除 `res.list.delete`、`res.list.owner`、`res.plan.write`、`alert.rule.write`、`board.global.edit`、`access:*`、`sys.*`；
   - `operator`：工作台、任务（含全部 7 态动作）、资源（读写、导入、巡检）、预警、看板（个人/专项，不能编辑专项成员）、日历（见/请假/通讯录）、专项（只读）、应用导航（只读）；
   - 自定义角色：仅在 `restore_default` 时给默认（默认 = 空）。
4. **级联（服务端）**：
   - 勾"操作"→ 自动勾其所在页面 + 上层菜单（返回 `auto_checked` 提示"已自动勾选所属页面"）；
   - 取消"页面"→ 其下所有操作自动取消；
   - 取消"菜单"→ 组内所有页面/操作自动取消；
   - **保存即生效**：权限装载不再缓存（现在是每请求查库，保持），前端 `loadMe(true)` 后立即刷新菜单。
5. **守护（`access:menu_manage` 不可剥夺）**：仅 `is_admin=1` 的用户不受此限；对非管理员角色：**禁止取消最后一个拥有 `access:menu_manage` 的角色**（否则无人能维护菜单）。`access:*` 三项默认只给 admin 角色。
6. **删除保护**：内置菜单（`source=code`）禁止删除、可改标题/排序/归组；页面若被操作引用，不能删操作前先删页面（409）；被 `role_permission` 引用的 `deprecated` 权限码保留但不显示。

## 六、前端约定

- 路由**不再写死 `perm`**，改为 `meta: { page_key: 'task.list' }`；守卫统一从 `auth.hasPage(page_key)` 判断。
- 侧栏**只渲染服务端菜单**（`stores/menu.ts`），`router/index.ts` 的 `menuTree` 常量**删除**（或只留 `DEV_FALLBACK`，仅在 `/access/menus` 请求失败时兜底并显示红色提示"菜单加载失败，使用内置菜单"）。
- 新增「权限配置」页：左树（分组 → 菜单）+ 中表（页面/操作 × 角色勾选）+ 右上「角色预览」+ 「恢复默认授权」。
- 顶栏「应用」下拉的 `/app-links` 请求改为 `silent`。
- 新增操作/页面 → 前端 `components/common/AppNav.ts` 只登记（名称/图标/在权限配置中可选的页面），无需改路由文件；页面组件仍由路由表 + `page_key` 绑定。

## 七、调用方需要确认的点（逐条打勾后会回到方案里）

1. **菜单是"界面自加"还是"代码声明 + 界面加"？** 建议：二者都支持（代码声明默认树，界面加菜单同样落库）——**推荐**，否则新增页面还要发版。
2. **页面被操作自动勾选**（勾操作 → 自动给页面+菜单）：同意？
3. **流程动作的双重闸门**：`task:confirm` 配置后仍受"只能是接收人"约束 —— 同意？（不同意的话任何配了权的人都能关单，D1 闭环失效）
4. **取消操作权限的人还能进详情页看到"未授权"按钮吗？** 建议：按钮**隐藏**（与现有一致），防止引导式误操作；页面上留一行"你无权执行 X，请联系管理员"。
5. **`res.list.owner`（变更负责人）** 从 `resource:write` 中拆出来，默认只给 leader/admin —— 同意？（现状 operator 能改自己资源负责人）
6. **`res.list.delete`** 默认只给 admin —— 与现状一致。
7. **`sys.org.manage` / `notify:config` / `ai:view` / `audit:export` / `access:*`** 为新拆码，默认只给 admin（leader 不获得）—— 同意？
8. **老码兼容**：老权限码全部保留为别名（列表菜单看 `task:create` 等），实际授权存 `menu:*` —— 同意？
9. **"业务红线"`task.detail.confirm` 等** 是否允许通过"操作权限"授给非管理员？（推荐允许，但流程资格不变）
10. **是否保留"数据范围 SELF/TEAM/ALL"在角色上**（本次不动）？
