# AGENTS.md — 运维支撑平台（dsj-helper）

> **本文件是项目的唯一权威说明。任何人（含 AI 智能体）对项目做出任何结构、接口、配置、部署方式的变更，都必须在同一次变更中同步更新本文件。**
> 规则详见文末「§9 更新规则（强制）」。

---

## 1. 项目是什么

大数据平台运维团队的**运维支撑平台**（核心能力：数据资源巡检与预警处置）：

```
多数据源定时巡检 → 未更新 / 数据同比波动预警 → 通知负责人
      → 预警一键转 AI 运维任务 / 聊天记录截图 AI 识别建任务（Markdown 定式 + 编辑锁 + 编辑记录 + 免登录分享）
      → 个人 / 专项 / 全体可定制看板 → **任务导图（任务全景）** → 周报月报 → 统一跳转已有运维系统
```

- 角色：管理员（系统管理、基础配置）/ 组长（可看可编辑本组成员任务）/ 运维人员（管自己负责的资源）
- 数据源：MySQL、PostgreSQL（含 **PG 9.2** 老内核）、Doris、**Libra（PostgreSQL 9.2.4 内核）**；Kafka 为 V2 规划
- 技术栈：**Python 3.10+ / FastAPI / SQLAlchemy 2 / Alembic / APScheduler** + **Vue 3.5 / TypeScript / Vite / Element Plus / ECharts / md-editor-v3** + **MySQL 8.4（复用现有）** + Redis（可选）+ MinIO（附件）
- 部署：Docker Compose，内网 **HTTP（不使用 HTTPS）**，只交付系统自身 4 个容器（web / api / worker / minio）
- 配置约定：`database_url` 对用户名/密码做 URL 编码（密码含 `@ : # /` 时必须）；worker 不监听端口，健康检查用进程探活（`pgrep app.worker`）
- 路由约定：**静态子路径必须定义在 `{id}` 动态路由之前**（如 `/resources/export` 必须早于 `/resources/{resource_id}`，否则被当成 id 解析 → 422）
  - **跨 router 挂载同样适用**：同一前缀下"谁先注册谁赢"，不因为分属两个文件而失效。动态台账的 `GET /ledger/{base}/tabs` 由独立 host router 生成，
    `ledger/router._mount_all()` 必须**先挂 host router、再 `build_router(spec)`**，否则 `/tabs` 被框架的 `/{row_id}` 抢去按 int 解析 → 422（`test_dynamic_ledger_routes.py` 守）
  - **内置台账配置路由（docs/33 P1）**：`ledger_config.router` 前缀 `/ledger/builtin`，在 `app/modules/registry.py` 里必须排在 `ledger.router` **之前**（`/ledger/builtin/settings*` 与 `/ledger/{base}` 同前缀；`tests/test_ledger_builtin_config.py::TestHttpFlow::test_route_order`、`test_ledger_builtin_settings_view.py::test_route_order_against_dynamic_router` 守）
- 登录有效期：**access_token 7 天**（`ACCESS_TOKEN_EXPIRE_MINUTES=10080`，refresh 同 7 天）。**前端只保存 access_token、没有静默续期**，原有 120 分钟会让用户每 2 小时被迫重登；调整有效期=只改 `core/config.py` 默认值，不要在前端另写过期逻辑
- 强制下线 / 版本更新重登：令牌携带 `ver`（`settings.APP_VERSION`）与 `tv`（`sys_user.token_version`）。`get_current_user` 校验二者：版本不一致 → 401「系统已更新，请重新登录」；`tv` 不一致 → 401「您已被强制下线，请重新登录」。管理端 `POST /users/{id}/force-logout`（操作码 `sys.user.manage`，「用户列表 → 更多 → 强制下线」）把该用户 `token_version+1` 并吊销 refresh；重置密码 / 禁用账号也递增。**生产 `APP_VERSION` 由 compose 注入 `${VERSION}`，因此每次 `upgrade.sh <新版本>` 后全部旧令牌自动失效**；本地/测试默认 `1.0.0`。
- 登录安全：新建用户 / 管理员重置密码后 `must_change_password=true`，前端登录后强制跳 `/profile?tab=pwd&redirect=<原目标>` 改密，**改密成功后自动跳回原目标**；**同一用户名在 `CAPTCHA_WINDOW_SECONDS`（默认 10 分钟）内登录失败累计 ≥ `CAPTCHA_TRIGGER_FAILS`（默认 3）次后登录必须带图形验证码**（`GET /auth/captcha` 发 SVG data URI，一次性消费、180s 过期、只存 sha256），失败 ≥ `LOGIN_MAX_FAIL`（5）次锁定 15 分钟。**验证码门禁窗口与锁定窗口解耦**（`login:gate:*`，短窗口），避免"输错一次就要验证码 15 分钟"
  - **验证码失败必须区分原因**：`core/captcha.consume_reason()` 返回 `MISSING/EXPIRED/MISMATCH`，登录接口据此返回**不同错误码**——`CAPTCHA_MISMATCH`（"验证码填写错误"，400）与 `CAPTCHA_EXPIRED`（"已过期或已使用"，400），`detail` 带 `captcha_reason`，前端**不再按单一 `CAPTCHA_INVALID` 判断**（旧码已废弃）。两者最初统一报"错误或已过期"，用户填错时误以为图片过期，反复刷新永远过不去；`tests/test_auth_captcha.py` 守回归
  - **一次性消费 + 数量对不上 = 假性过期**：登录成功后每次都换了新图、但前端拿到的 `captcha_id` 与图不同步时也会报过期。前端约定：① 回车只绑在用户名/密码/验证码**输入框**上（`el-form` 不绑表单级 `keyup.enter`）；② 用户点图换图必须 toast「已更换验证码」；③ 验证码被拒（`detail.need_captcha`）后自动换图；④ 密码错但已填了验证码时也要换图（那张图已被消费）；⑤ **锁定（423）在消费验证码之前返回**，不消费图片
- 前端 401 约定：`http.ts` 只在**请求带了 token** 且非 `/auth/login|refresh|logout` 时按"会话过期"处理（清 token + 跳 `#/login`）；登录接口的 401 正常弹 toast，否则用户看不到"用户名或密码错误"
- 侧边栏约定：分组**手风琴**（任意时刻最多展开一个，`el-menu` 的 `unique-opened`），登录后默认全收起，路由变化时展开项跟随当前页面所在分组；`el-menu-item` **不支持 `#title` 插槽**（仅 `el-sub-menu` 支持），顶层菜单标题必须内联，否则只渲染图标没有文字
- 平台标识（Logo，2026-12-25 定稿）：主标识 **守护盾 + 巡检脉冲 + 琥珀预警点**（96px 基准网格、圆角 24、主色 `#2F6BFF` 渐变 `#5B93FF→#2F6BFF→#1B3FBF`、预警点 `#FFB020`）。素材：`web/public/favicon.svg`（站点图标 / 侧边栏 26px / 登录页 60px 共用）、`web/public/logo.svg`（主标识副本）、`web/public/logo-lockup.svg`（横版组合，文字为活字）；品牌规范页 `docs/brand/logo-showcase.html`（释义 / 尺寸 / 深浅底 / 单色 / 色彩 / 应用示意）。**不要**把旧版蓝色 "D" 图标改回来
- **权限模型三层化（第 6 轮，权威口径取代旧的"按动作码"口径）**：权限分 **菜单码 `menu:<menu_key>`** / **页面码 `menu:<page_key>`** / **操作码 `<module>:<verb>`** 三层。
  - 唯一事实来源：`backend/app/modules/user/permission_def.py`（`PAGES` / `ACTIONS` / `DEFAULT_NAV` / `ALIASES` / `ROLE_DEFAULT_CODES`）；`permissions_def.py` 只做兼容重导出。
  - 接口鉴权统一用 **`require_page("task.list")`**（页面级 GET）与 **`require_action("task.detail.confirm")`**（按钮/写操作），**禁止再新增 `require_perm("某个读码")`**——老调用点已全部替换，`require_perm` 仅作兼容保留。
  - **双闸门（不可放宽）**：操作权限只决定"这个角色能不能做这个动作"，"这个人能不能对这张单做"仍由业务层（`task/flow.py` 的 `_may_confirm/_may_submit` 等）判定；把 `task:confirm` 授给某角色**不会**让他能确认别人的单。
  - 菜单树在数据库 `sys_menu`（`GET /nav/menu` 下发），**不再有前端 `menuTree` 常量**；`seed` 首次写入出厂默认树（`DEFAULT_NAV`），之后只补新增 key，**不覆盖管理员改过的菜单**（`is_dirty`）。
  - **别名只在"未迁移角色"上生效（v1.12 踩坑修复）**：`CurrentUser.has()` 与 `build_nav().allowed()` 都先看
    角色是否持有**任意 `menu:*` 新码**——有则**严格按新码判定、不做别名回退**；一个都没有才走别名（真正的老库）。
    否则会出现「取消菜单权限不生效」：`menu:task.template` 的别名是 `task:edit`、`menu:ops.duty` 的别名是
    `calendar:view`，角色只要还留着老码，取消后菜单照样显示，点进去却 403（菜单与接口口径打架）。
    **两处判定必须同步改**，`tests/test_access_alias_scope.py` 守回归。
  - 老码保留为**双向别名**（`ALIASES` + `_REVERSE_ALIASES`）：老库里只授了 `task:create` 的角色升级后仍能进任务列表；`resource:owner`（变更负责人）**故意不给别名**，避免运维人员升级后自动获得。
  - 契约测试 `tests/test_access_catalog.py`：`require_action/require_page` 引用的 key 必须存在、页面路由必须存在于前端、内置角色默认授权不能漏页面、级联/防锁死/别名/双闸门/R4 均有断言。
  - 过渡开关 `ACCESS_STRICT`（`.env`，默认 `strict`）：设为 `off` 时 `require_page/require_action` 只保留登录校验，用于"先上线再逐个角色确认授权"；`python -m app.cli access-sync --report` 可列出各角色待补授权。
  - **授权入口只有一个**：「权限配置」`/system/access`。「用户与角色 → 角色管理」tab **只做角色 CRUD**，不含权限矩阵——历史上两处都能改授权、且走两套后端逻辑（老的直写 `sys_role_permission` **不带级联**），互相覆盖导致"勾了操作却看不到菜单"。
  - **「权限配置」菜单在「系统管理」分组内（第 17 轮调整）**：`menu.sys.perm` 的 `group_key="menu.system"`、**sort=101**（排最后；`sys.log` 98 → `sys.ledger_setting` 99 → `sys.report_template` 100 → `sys.perm` 101）。
    ⚠️ **新增系统菜单前先看这串号**：文档里曾写"`sys.perm` sort=99"，照抄会与 `sys.ledger_setting` 撞号（docs/31 P5 已修正本节）。
    理由：它与「用户与角色」「组织架构」同属**系统管理员职责**，归在一个分组下符合操作习惯。
    ⚠️ **移动的只是菜单位置，不是授权口径**：可见性仍由**叶子自己的** `menu:sys.perm` 决定
    （`build_nav` 对叶子要求"自己有权限 **且** 页面有码"），因此
    ① 只授 `menu:sys.perm`、不授 `menu:system` → **仍能单独看到这一项**（分组按"自己有权限或任一子菜单可见"显示）；
    ② 有 `menu:system` 但没有 `menu:sys.perm` → **看不到**。
    历史上它是顶层单项（注释写"故意不放进系统管理分组"），改为分组内子项后**不影响**单独授权能力。
    老库的 `sys_menu.parent_menu_key` 由 `access_service.sync_catalog()` 按 `DEFAULT_NAV` 修正（`is_dirty=1` 不覆盖）。
  - **编辑类 schema 必须 `extra="forbid"`（v1.12 强制）**：`UserUpdateIn/UserCreateIn/RoleUpdateIn/ProjectUpdateIn/DatasourceUpdateIn/DatasourceCreateIn/CategoryUpdateIn` 全部开启。
    Pydantic 默认 `extra="ignore"` 会把**后端不认识的字段静默丢弃**，接口照样 200、界面提示"保存成功"，但实际没改 ——
    本项目因此连踩三次：`role_ids`(应 role_codes)、`enabled`(应 status)、用户上的 `data_scope`(属于角色)。
    **新增可编辑字段必须同步改 schema**，否则请求直接 422（宁可报错也不要静默不生效）。
    `tests/test_edit_contract.py` 会校验所有编辑 schema 都开了 forbid，并比对前端源码的提交字段。
  - **数据范围属于角色**（`sys_role.data_scope`），用户的 `data_scope` 是各角色取最宽的**只读聚合值**，
    前端用户弹窗只能展示、不能编辑（要改去「角色管理」）。
  - **组织表没有 `code` 列**（`sys_organization`），前端不应有"编码"输入框；需要编码用「资源分类」。
  - **写授权必须收敛到 `access_service.set_role_permissions`**：`PUT /access/roles/{id}/permissions`、`PUT /roles/{id}/permissions`、`PUT /roles/{id}`（带 `permission_codes`）、`POST /roles`（带 `permission_codes`）全部转调它，保证级联与防锁死一致；`tests/test_access_catalog.py::TestLegacyGrantEndpointsUseCascade` 锁死该契约。
  - **管理员显式撤销的默认授权不能被 `seed` 补回（迁移 `0023`，墓碑表 `sys_role_permission_revoked`）**：api 每次启动都会跑 `python -m app.cli seed`，而 `seed_roles()` 按 `ROLE_DEFAULT_CODES` 给内置角色补齐缺失的默认码（`want - current`）。为避免"管理员在「权限配置」取消的默认菜单/操作下次部署又被加回来"：
    - `set_role_permissions()`（含空授权/清空分支）把 `previous - pruned` 写入 `sys_role_permission_revoked(role_id, permission_code)`；重新勾选的码删除墓碑；
    - `seed_roles()` 补齐时 `add = want - current - 墓碑里的码`；**新版本新增的默认码不在墓碑里 → 仍自动下发**（F3 不破）；`reset_role_perms=True` 清空墓碑并恢复出厂默认；删除自定义角色时同步清墓碑；
    - `tests/test_access_catalog.py::TestRevocationTombstone` 守回归（取消默认动作/整组菜单后重跑 `seed_roles` 不被补回、重勾清墓碑、新默认码仍自动补、清空授权与 reset 语义）。**历史撤销无法追溯，从 0023 起生效**。
  - **动态台账的权限口径（docs/31，D3）= 查看端零新增**：动态台账**没有**自己的页面码/菜单/白名单，能被谁看见完全取决于它挂到哪个台账页面（`ledger_dynamic_def.host_ledger_code` → 宿主 `LedgerSpec.page_key`），导出沿用宿主的 `<spec>:export`。配置端只有 **1 个系统页面** `sys.ledger_setting`（`/system/ledger-settings`，「系统管理」分组、`sort=99`）+ **4 个操作码** `ledger_dynamic:read/write/delete/verify`，**全部进 `SYS_ONLY_CODES`（默认只给 admin）**；`ledger_dynamic:write` 等于"能不能从源库搬数"，不要默认授给任何内置角色。
  - **内置台账配置的权限口径（docs/33 P1）**：同一系统页 `sys.ledger_setting` 下新增 **1 个写操作码** `sys.ledger_setting.builtin_write` → `ledger_builtin:write`（默认仅 admin、`no_default=True`、进 `SYS_ONLY_CODES`；语义是"改内置台账显示/字段开关"，**不复用** `ledger_dynamic:write`）。读接口仅 `require_page("sys.ledger_setting")`（不新增 read 操作码）；页面/菜单无新增。
    - 配置只覆盖**已登记的内置台账**（`SPECS`）：显示名 / 显隐 / 顺序 / 可排序·可筛选·可进搜索开关（`ledger_field_cfg`）、Tab 文案 / 默认排序覆盖（`ledger_view_cfg`）；**不改** `spec.fields` 契约（key/kind/required/长度/正则/枚举）、**不改菜单/页面标题/导出文件名**；**隐藏字段只是界面/筛选/导入/导出不展示，不是权限/脱敏**（`GET` 列表/详情仍返回已存值，写入提交隐藏字段 → 422 `extra_forbidden`）。
    - 零配置 `ResolvedLedger` 必须与 spec 完全一致（`ResolvedLedger.meta() == spec.meta()`）；默认排序只能引用**可见且可排序**字段或 `BUILTIN_SORT_COLUMNS`；隐藏必填内置字段 422 `LEDGER_FIELD_REQUIRED_HIDE_FORBIDDEN`；text 不可筛选；派生列不可排序/筛选/搜索；隐藏字段三开关强制 False；可见字段显示名唯一。配置写接口入参全部 `extra="forbid"`。
    - 配置**即改即生效**（每请求 `resolve_spec(db, spec)`，不缓存启动快照）：列表筛选参数不再由启动时 `Query` 声明，改为 `collect_filters()` 从 `request.query_params` 按生效字段白名单提取；写接口体为 `dict` + 手动 Pydantic 校验（`build_in_schema` 缓存 key 加 `config_fingerprint`）；导入 worker 由 `importer._run_claimed()` 调用适配器可选 `bind_db(db)` 钩子按执行时配置解析（路由提交前 lint 用请求时已解析的 `ResolvedLedger`）。
    - 空值与 `text` 口径：`ledger_delivery` / `ledger_tiansuan` 的 `text` 字段显式 `filterable=False`（与既有"text 不可筛选/走 keyword"一致，保证零配置 meta 一致）。
    - **自定义字段（docs/33 P2，2026-12-17 已实施）**：定义存 `ledger_custom_field`（`cf_*` key 自动生成、**kind/field_key 不可改**、单台账上限 30），值存 `ledger_custom_value`（**带类型键值表**：`val_str`=str/text/choice 码值、`val_int`=int/bool(0|1)、`val_dt`=date/datetime UTC；**空值不建行**；只存非空、删行服务层显式清）。`resolver` 把自定义字段与内置字段合并进 `ResolvedLedger`（`custom_defs`，统一 sort；内置先于自定义；fingerprint 含自定义定义列）。
      - 约束：7 种可编辑 kind（`str/int/date/datetime/choice/bool/text`，不含派生）；`choice` 必填 choices + hint（选项码值唯一）；`str` 可配 `max_len(≤1024)`/`pattern`；`text` `max_len(≤2000)` 且不可筛选；`int` 可配 min/max；`searchable` 仅 `str/text`；隐藏字段三开关强制 False。
      - **必填（V8）**：`required=true`（含新建必填字段）前必须历史空值行数为 0（`total_rows - distinct_value_rows == 0`），否则 422 `LEDGER_CUSTOM_FIELD_REQUIRED_NOT_EMPTY`；隐藏的自定义必填字段不参与可见必填校验（自定义可隐藏，内置必填不可隐藏）。
      - **修改冲突校验**：移除被使用的 choice 选项 `LEDGER_CUSTOM_FIELD_CHOICES_IN_USE`；缩短长度/收紧正则/缩小数值范围与存量值冲突 `LEDGER_CUSTOM_FIELD_VALUE_CONFLICT`（长度校验 MySQL 用 `CHAR_LENGTH`，其它用 `length`）。
      - **删除保护**：有值 409 `LEDGER_CUSTOM_FIELD_HAS_DATA`（提示改用隐藏）；无值物理删除定义。
      - **查询/写入**：自定义筛选 `EXISTS (SELECT 1 FROM ledger_custom_value ...)`（值参数化；date/datetime 走业务日半开区间）；排序相关标量子查询 + **NULL 恒排最后**（默认排序可指向自定义可排序字段）；keyword 对自定义 searchable 列 `val_str LIKE`；序列化批量一次加载自定义值（缺值 `None`/choice `_label=None`，沿用 `_on/_label` 约定）；PUT 未提交的自定义字段保持原值（传 null 清空值行）；隐藏字段 GET 仍返回已存值、写入提交 422；导入/导出/模板自动含可见自定义列，导入 `dedup_keys` **只取内置字段**、`parse_row` 拆内置/自定义写入、`bind_db` 按执行时配置解析。
      - **禁止运行时 `ALTER TABLE`/DDL**；加字段一律走自定义字段机制；需要物理索引/去重键/归一/脱敏/派生列/任务挂接的字段必须写回 spec 骨架（docs/23a §16.3）。
    - **`PageDef("sys.ledger_setting", ..., module="system")` 的 `module` 必须是 `system`**（不能写成 `ledger_dynamic`）：`_is_sys_menu_code()` 与 `test_default_grants_cover_expected_pages` 都按 `module == "system"` 判"系统页"——填错会让菜单码 `menu:sys.ledger_setting` 被当业务码**默认授给 leader/operator**，同时契约测试红。
    - **反向金丝雀** `test_access_catalog.py::TestLedgerDynamicCatalog::test_dynamic_ledger_has_no_page_or_menu`：`PAGES` / `DEFAULT_NAV` 里出现任何 `dl_` 前缀的页面或菜单 → 必须红（守 D3）。
  - **动态台账的查询引擎（docs/31 P2，`ledger_dynamic/query_service.py`）= 唯一执行用户 SQL 的地方**，四条铁律：
    - **值一律参数化**（`cur.execute(sql, params)`，`%s` 占位，PyMySQL / psycopg2 都认）；列名**只从 `ledger_dynamic_col.alias` 白名单取**（`ALIAS_RE`）再 `quote_ident()` 包裹——前端传什么都不会变成 SQL 结构。
    - **`LIMIT` / `OFFSET` 只允许在 `_build_final_sql()` 里拼一次**（也参数化），列表 / `COUNT(*)` / 导出 / 试跑四条路径共用它；`tests/test_dynamic_ledger_export.py` 用**源码扫描**守（另写一条导出 SQL 会让页大小与导出行数上限形同虚设）。
    - **只读闸门不新写一份**：执行走 `datasource.service._readonly_execute()` → `assert_readonly_sql()`（与巡检适配器同一把尺子）。"有人直接改库里的 `sql_text` 成 UPDATE"就靠这道**执行路径二次校验**拦（422 `DYNAMIC_LEDGER_SQL_NOT_READONLY`，且危险 SQL 不到达源库）。
    - **日期区间是半开区间**：`to` 取**次日 00:00:00 + `<`**（`int/decimal` 仍闭区间）；`LIKE` 的 `ESCAPE` 字面量**方言不同**——MySQL `'\\'`、PG `'\'`（写反了 PG 报 "invalid escape string"），见 `_like_escape_clause()`。
  - **动态台账的配置页（docs/31 P3，`web/src/views/system/LedgerSettingView.vue`）四条约定**：
    ① **未试跑成功前不能保存**：`canSave` 依赖「`verifiedKey` 等于当前的 `数据源 id::SQL 文本`」，改数据源或 SQL 立刻作废；
    后端 `update_def()` 在 `sql_text`/`ds_id` 变化时同样清空 `last_verified_*` —— **两边同口径**，
    不能只靠前端拦（接口可被直接调用）；
    ② **试跑只走 `POST /ledger/dynamic/settings/verify`**（入参 `ds_id + sql_text`，前端不持有任何连接信息）；
    ③ **提交体只能是 `DynamicDefUpdateIn` 的字段**（`extra="forbid"`），`code` 只在创建时单独传；
    `tests/test_dynamic_ledger_settings_view.py` 直接解析 `buildPayload()` / `colPayload()` 的键与 schema 比对
    （历史坑：`def_payload()` 的返回体含 `id`/`code`/`filterable`，直接回灌 PUT 就 422）；
    ④ **改「挂到哪个台账页面」= 改可见性**，保存前必须二次确认。
  - **动态台账的路由顺序（两处，都有专项断言 `tests/test_dynamic_ledger_routes.py`）**：
    ① `GET {base}/tabs` 必须在 `ledger/router.py::_mount_all()` 里 `include_router(build_host_router(spec))` **早于** `build_router(spec)` 的 `GET {base}/{row_id}`——`"tabs"` 转 int 失败会**直接 422**、不会继续匹配；
    ② `POST /ledger/dynamic/settings/verify` 必须早于 `/settings/{def_id}`，且 `router_settings` 在 `app/modules/registry.py` 里排在 `ledger.router` **之前**。
  - **`truncated` / `total` 的成本口径**：分页靠"多取 1 行"判 `has_more`（`truncated=true`）；`COUNT(*)` **只在 `with_total=true` 时执行**，失败/超时降级为 `count_skipped=true`（不 500，前端显示"总数未知"）。试跑接口**永不 500**：SQL 被闸门拒或源库报错都返回 `200 + ok:false + error_code`。
- 农历显示（docs/17 §3.3）：月历格子**每天都显示完整农历（含月份）**，取后端 `days[].lunar`（如"冬月十三"/"腊月初一"，已处理闰月与正月/冬月/腊月月名），前端**不自行拼月份**；命中节日时格子农历位留空，节日名由 🎉 角标展示。
- 日历请假/值班展示（docs/17 §3.1.1）：**不使用斜纹底纹**，改为 Apple 日历风格**事件条**——`张三 休假一天` / `李四 上午病假` / `王五 值班一天`；待审核加「（待审）」+ 虚线边框；超过 3 条折叠为 `+N`。假别命名：**年假/调休**用"休假"统称，**病假/事假/出差/培训/其他**保留具体假别。实现见 `CalendarView.vue` 的 `cellEvents()`。
- **系统名称统一为「运维支撑平台」**（旧称"数据资源巡检运维平台"已废弃）：页面标题取 `system_config.pref.brand_name`（默认值见 `settings.APP_NAME`、`audit/schemas.PreferencesOut.brand_name`），登录页/分享页/侧栏兜底文案均为「运维支撑平台」
- **任务看板与人员归属口径（C 口径，第 16 轮，docs/24）**：
  - **「谁在做这个任务」只有一个口径**，实现在 `task/service.py`：`PERSON_ROLE_HOST` / `PERSON_ROLE_DECIDER`、
    `task_host_clause()` / `task_decider_clause()` / `task_person_clause()`（SQL 形态）、
    `host_user_ids_of()`（批量内存形态）。**禁止在别的模块另写一份"谁在做"** —— 历史上三处各自实现，
    导致同一份数据在不同页面数字不同（`_team_load` 超期 > 未闭环、`rank.tasks` 只统计建单人、
    个人周报里没有组员干的活）。
  - **承办人（host）**＝未取消步骤的实施人（`task_subtask.assignee_ids`，权威字段）；
    **该任务没有任何有效步骤时**退化为 `task.assignee_id`。**已取消步骤不算**（全取消 = 视同无步骤）；
    **已完成步骤仍算**（人还挂在单上推进，另用 `step_done` 标记）。
  - **决策人（decider）**＝`received_by`，为空时退 `created_by`（与 `flow._may_confirm` 的兜底一致，
    否则代录待认领的单会整批消失）。
  - **⚠️ 只按 `assignee_id` 统计会漏人（实测）**：一条单拆 3 步派给张三/王五/李四时 `assignee_id` 只有一个值
    （首个实施人），王五这类**只做中间步骤**的人会整个消失（实测王五 4 张只算成 2 张）。
    `tests/test_task_board.py::TestHostClause` 锁死该回归。
  - **SQL 与内存两形态必须一致**：`task_host_clause` ↔ `host_user_ids_of` 分叉 = 看板与列表各说各话，
    `test_host_clause_matches_host_map` 守。
  - **无主清单不可省**：待接收 / 已接收但没拆步骤的单，两个口径都算不出人（原开发库 73 张未闭环里占 55 张）。
    只给承办人矩阵会让组长以为"组里没人干活"，任务看板必须并列 `orphans.unclaimed` / `received_no_steps`。
  - **`_team_load` 的三列**：`open`（承办中）/ `deciding`（决策中）/ `unclosed`（并集），
    `overdue` 与 `open` **同口径**（硬约束 `overdue ≤ open`）；前端「人员负载」看 `unclosed` 才是"这个人身上有多少事"。
  - **报告口径**：`report/service._scope_clause_for_tasks` 的个人/团队范围按「承办 ∪ 决策」取并集，
    不再用 `Task.owner_id`（它建单后基本不变，等于统计"谁建的单"）。
  - **任务看板页面** `board.task`（`/board/task`，`GET /boards/task-board`）：**默认只授 admin + leader**，
    operator 不授（管理视角）；`scope=team` 再叠 `can_see_all_tasks()`，**不静默降级**。
    路由 `/boards/task-board` **必须排在 `/boards/{board_id}` 之前**。
  - **实施踩坑（必读）**：① `OVERDUE_BUCKETS` 的字段名不能用连字符（`f"overdue_4-7"` 与初始化的 `overdue_4_7`
    对不上 → KeyError → 整块矩阵**静默降级成空表**），现用四元组把展示标签与字段名分开；
    ② **`has_table()` 会清空 SQLite 内存库**（`StaticPool` 下 `inspect()` 另开/回收连接，
    让同 session 后续查询全部返回空），任务看板因此不使用它，测试里必须用时 `monkeypatch` 掉（生产 MySQL 不受影响）。
- **任务停止 / 挂起 / 附件化 / 协作人与优先级**（第 13 轮，迁移 `0016_task_stop_suspend`）：
  - **处理记录的「截图」改为「附件」**，**上限统一 = 10**（第 14 轮定案，第 13 轮一度到 20）。
    上限只有一处口径：`service.MAX_PROGRESS_ATTACHMENTS` = `MAX_TASK_ATTACHMENTS` = `subtasks.MAX_FILES` = **10**，
    全部 `schemas.*.file_ids` 的 `max_length` 也是 10，前端 `constants.ts` 的 `ATTACHMENT_LIMIT.task` 与之一致。
    **禁止再在业务代码里写 `[:5]` / `max_length=20` 之类的裸数字**（图片识别建单的 5 张是另一回事，那是 Vision 输入限制）。
    - **⚠️ 附件上传只有一个组件：`components/task/AttachmentUploader.vue`**（第 14 轮）。
      此前 7 处各写一套「点选 + 拖拽 + 上传 + 上限 + 预览 + 删除」，拖拽被漏在处理记录与派发弹窗上
      （用户实测反馈"处理记录不能拖拽上传了"）—— **漏掉是必然的，因为拖拽不属于上传能力、而是被复制粘贴的代码**。
      现在**内建**拖拽（深度计数防闪烁 + `dragover` 必须 `preventDefault` + `dataTransfer.items` 优先）、
      并发上传排队计数、上限校验、折叠；已选附件**复用 `AttachmentList` 渲染**（不另造一套）。
      **调用方只传 `v-model` + `:limit` + `:files`**，禁止再写 `<el-upload>` 自建拖拽。
      覆盖的 7 个调用点：新建任务弹窗、任务列表建单、问题描述附件、实施步骤附件（新增/备注两处）、
      处理记录/全部流转动作弹窗、派发弹窗、图片识别建单（`:limit="5" accept="image/*"`）。
    - **任务详情输入框粘贴截图（第 17 轮）**：新建运维任务 / 新建专项任务 / 任务详情「问题描述」编辑态的 textarea，
      以及任务详情内的流程动作弹窗（`AddProgressDialog`：添加处理记录 / 提交完成 / 确认 / 打回 / 撤销等）、
      子任务「备注 / 附件」与「添加 / 编辑步骤」弹窗（`TaskSubtaskPanel`）、派发任务弹窗（`TaskOpsDetail`）
      均支持 `Ctrl+V` 粘贴图片，**自动上传进对应附件区**（复用 `AttachmentUploader.uploadFiles(files)`，
      与点选/拖拽同一套上限校验、排队计数、未保存保护与 `bizType`）。剪贴板解析统一走 `web/src/utils/pasteImage.ts`
      的 `extractClipboardImages(evt)`：**只认 `image/*`**（纯文本粘贴不拦截），剪贴板截图无有意义文件名，
      统一重命名为 `粘贴图片-YYYYMMDD-HHmmss-N.<ext>`。新增"文本输入框 + 附件区"时照此接 `@paste` +
      uploader 的 `ref`，不要另写一套剪贴板解析。
    - **`bizType` / `bizId` 是权限刚需**：`POST /files` 不挂任务时 `file.can_read` 只认上传者本人与管理员，
      别人打开会 403。凡是"给这张任务的人看的附件"都必须传 `biz-type="task" :biz-id="taskId"`（实施步骤即如此）。
    - **所有流程动作都能带附件**：后端 `flow_*` 一直都收 `file_ids` 并写进 `task_progress.file_ids`。
    - `flow_cancel` 原本**不收 `file_ids`**（本轮补上）：撤销同样要能自证为什么撤（重复单截图等）。
  - **协作者 = 当前干活的人，由子任务指派权威决定（第 16 轮，双向同步）**：
    `subtasks._sync_main_assignees` 从「只增不减」改为**增 + 撤**，改任何步骤（改派 / 删除 / 清空实施人）后：
    - 新实施人 → 加入 `task_member`；
    - **不再是任何步骤实施人的人 → 移出协作者**（旧实现只增不减，改派后旧人仍能看单、仍收全部通知，
      且界面无处可移除，协作者退化成垃圾堆）。移除时写 `task_activity(action='member', detail.action='unassign_sync')`。
    - **流程身份永不移除**（`_hard_identity_ids`）：主责人 / 创建人 / 责任人（接收人）/ 反馈人 /
      **人工派发的处理人**。⚠️ 其中 `assignee_id` **只有在"人工派发过"时才算身份** ——
      它本身是跟随子任务计算的字段，无条件当身份会让每个曾当过处理人的人永远删不掉（实测踩到）。
    - **人工派发优先**：`_has_manual_assign()` 读 `task_activity` 判断是否出现过 `flow_assign`，
      是则 `assignee_id` **不被子任务覆盖**（旧代码注释写了"人工派发优先"但没做到，会把人工派发静默冲掉）。
      ⚠️ 必须排除 `detail.auto == True`：`_auto_advance_main` 在子任务指派时也写 `action='assign'` 的活动，
      不排除会让"只要建过子任务就永远判为人工派发过"（实测踩到）。
    - `members_detail.collaborators[].from_subtask` 标出来源；前端「编辑协作人」把两组分开：
      **步骤派生的只读**（要移出请改派步骤，否则会被自动加回来）、**手动添加的可移除**；主责人只读展示（自动保留）。
      ⚠️ `PUT /tasks/{id}/members`（整体设置）**必须保留步骤派生成员**（`keep = want | owners | 子任务实施人`）：
      旧实现只保留主责人，前端保存时又只回传"手动列表 + 新增"，导致**只加一个协作人就把原有步骤派生协作者全删掉**
      （2026-12-24 修复；前端保存时也一并回传派生成员作为双保险；`tests/test_task_collaborator_sync.py` §8 守回归）。
    - 口径取舍：**手动加的旁观者也会被同步移除**（只要他不再担任任何步骤）。要长期旁观请重新加，
      或给 TA 派一个步骤。若将来要支持"手动旁观者独立存在"，正确做法是给 `task_member` 加
      `source='manual'|'subtask'` 来源字段并在移除条件里判它，**不要**放宽整体条件。
    - 测试：`tests/test_task_collaborator_sync.py`（21 例，含"被移出者真的 404 / 不再收通知"、"编辑协作人不得误删步骤派生协作者"）。
  - **协作者必须显示在详情**：详情返回 `members_detail = {collaborators[], responsible[], can_edit, max}`。
    ⚠️ `task_member` 里**只有协作者**，责任人/处理人/创建人/主责人**不在其中** —— 这就是历史上"协作者看起来没显示"
    的真实原因（前端一直在列表页读 `members`，详情页根本没渲染）。现在两块分开：`responsible` 是**流程身份**（只读）、
    `collaborators` 可编辑。`PUT /tasks/{id}/members` 是**整体设置**（一次算差集，只写一条活动/审计/通知），
    **主责人自动保留**、被移除的人也会收到「已移出任务」通知；`POST`（增量）/`DELETE`（单删）保留兼容。
  - **标题可改**：`PATCH /tasks/{id}` 的 `title`（非空、≤255），写活动 + 审计 + **通知相关人**（"任务已改名"）。
    已关闭任务前端置灰（后端不拦，因为重开后即可改）。
  - **优先级只能升级不能降级**（需求原文：「P2 升级到 P1，只能越来越紧急」）：`rank(P1)=0 < P2 < P3`，
    新值 rank 必须 **≤** 旧值 rank，否则 422 `PRIORITY_DOWNGRADE`（`detail.allowed` 给出可选值）。
    理由：优先级决定 SLA 与排期，事后悄悄降级 = 撤回已承诺的紧急度；不紧急了应该「停止」或「挂起」。
    前端 `upgradeablePriorities()` **只渲染同级或更高**的选项，降级选项根本不出现（后端仍是最终裁决）。
  - **界面展示为「高 / 中 / 低」，内部码仍是 `P1 / P2 / P3`**：DB 列、排序、`PRIORITY_RANK`、预警级别→任务优先级映射、报表 `URGENT_PRIORITIES` 全部继续用内部码；**任何面向用户的输出都必须经过映射**，不得直接展示 `row.priority`。后端统一入口 `task/models.py` 的 `parse_priority()` / `priority_label()` / `priority_filter_codes()`（入参与筛选兼容 `高/中/低` 与 `P1/P2/P3`）；前端统一入口 `web/src/utils/constants.ts` 的 `TASK_PRIORITY_OPTIONS` / `TASK_PRIORITY_HELP` / `TASK_PRIORITY_META` / `taskPriorityLabel()`，标签组件用 `<SeverityTag kind="task">`。**注意** `SEVERITY_*` 那套仅供预警级别使用，不可与任务优先级混用（任务侧曾因共用 `SEVERITY_OPTIONS` 把 P1/P2/P3 露给用户）
  - **停止任务**（`POST /tasks/{id}/stop`，动作 `stop`，权限码 `task:stop`）：**责任人（接收人）或创建人**
    可从任意未闭环状态直接关闭，组长/管理员兜底；**理由必填**。与「确认完成」都落 `closed`，但
    `task.stop_reason` 区分来源：`confirm` 确认通过 / `stop` 直接停止 / `cancel` 撤销（**空=历史数据**）。
    停止**不写 `confirmed_by`**（没人"确认"过），报告业不会把停止算成"做完的事"。
  - **挂起**（`POST /tasks/{id}/suspend|resume`，新状态 **`suspended`**，权限码 `task:suspend`）：
    - 起状态 = `pending_receive/received/assigned/processing`；**`resolved` 不能挂起**（活已干完只剩确认，
      挂起会让确认人无法闭环）；理由是必填的。
    - 挂起记 `suspended_at/suspended_by` + **`resume_status`（挂起前的状态）**；恢复**回到 `resume_status`**
      （不是固定回 `processing`——从 `pending_receive` 挂起的恢复后仍是待接收），`assignee_id` 全程保留。
    - **挂起在列表里恒排最后**：`_order_clauses()` 的**第 0 个**排序键是
      `CASE WHEN status='suspended' THEN 1 ELSE 0 END ASC`，**优先于置顶与优先级**
      （否则一个 P1 的挂起单会霸占列表头）。挂起内部再按 `suspended_at DESC`，便于确认"我刚挂的那张在哪"。
    - **挂起仍是未闭环**：`TASK_STATUS_ACTIVE` 含 `suspended`，所以待办/KPI/漏斗/进度分桶都还得算上它
      （否则挂起 = 变相消失）。工作台漏斗在「处理中」与「待确认」之间新增「已挂起」阶段；
      看板「任务待办」组件的默认勾选**不含** suspended（挂起是用户主动"先不看了"）。
    - **挂起期间不能补记**（`flow_add_progress` 409 并提示先恢复）：挂起 = 静止，能写记录会让它看起来还在推进。
    - 进度**不倒退**：`compute_progress()` 对 `suspended` 用 `resume_status` 重算百分比，`stage` 仍标「已挂起」。
  - **资格判定只有一处实现**：`service.can_stop_task / can_suspend_task / can_resume_task`，详情页 `actions`
    （前端按钮显隐）与 `flow.flow_stop/suspend/resume`（真正执行）**调用同一函数**，
    `tests/test_task_stop_suspend.py` 守"按钮可用 ⇔ 接口放行"。批量表**不含** stop/suspend/resume
    （批量要求单一前置状态，而这三个跨多个起状态，且它们是"整张单定性"的操作）。
  - 测试：`tests/test_task_stop_suspend.py`（45 例）。
- **任务列表置顶与排序、批量处理**（第 7 轮）：
  - **排序默认「优先级 → 截止日期」**（`DEFAULT_TASK_SORT = "priority,due_at"`）。排序是**业务语义**，
    不能交给 `apply_sort` 按字符串排：`priority` 用 `CASE` 映射 P1<P2<P3；`due_at` **为空恒排最后**
    （MySQL 默认 NULL 排最前，会让「没设截止」的顶到列表头）。可选字段 `priority / due_at / updated_at / created_at`，
    非法字段静默忽略并退回默认（`?sort=` 不能注入）。
  - **置顶是用户维度**：`task.pinned_by` 记录置顶人，排序用
    `CASE WHEN pinned_at IS NOT NULL AND pinned_by = 当前用户 THEN 0 ELSE 1`。
    **第二排序键也必须带这个条件**（`CASE WHEN 我置顶 THEN pinned_at END DESC`），否则别人置顶的任务
    会因 `pinned_at` 非空而在「未置顶」分组里也被提前 —— 实现时踩到并修掉的 bug（`test_pin_is_per_user` 守回归）。
  - **批量处理**（`POST /tasks/batch`，前端勾选后出操作栏）：接收 / 派发 / 确认 / 打回，单次上限 100 条。
    **逐单独立处理**：每条一个 savepoint，单条失败不影响其它条，响应回传 `succeeded` / `failed_items{code,message}`。
    整批一个事务是错的——一批里必然混着没资格的单，整批回滚会让用户一条都办不成。
  - **双闸门在批量里同样生效**：`task:confirm` 给了角色级权限，处理人批量确认**自己提交的单**仍然失败
    （进 `failed_items`），`_may_confirm` 不会因为「批量」而放宽。
  - 行点击进详情要排除勾选列（`onRowClick` 判 `column.type === 'selection'`），
    否则点勾选框会跳详情，批量选择没法用。
  - **批量状态闸门（v2.2）**：批量操作要求「勾选的任务**同一状态**、且该状态能执行这个动作」——
    待接收→批量接收 / 已接收→批量派发 / 待确认→批量确认·打回（`BATCH_ACTION_FROM_STATUS`，
    必须与 `flow.py` 各动作的 `if row.status != X` 一致，有测试守）。混合状态或状态不符在**提交前就 422**，
    不存在的 id 例外（交给逐单 `NOT_FOUND`，避免一条脏 id 废掉整批）。
    `GET /tasks/batch/precheck` 返回同一状态判定与可用动作，前端据此启用/禁用按钮。
  - **批量栏常驻 + 防闪烁**：批量栏**一直显示**（未勾选时按钮禁用），不要用 `v-if` 在勾选变化时显示/隐藏。
    勾选变化会触发 precheck 请求，**只有首次**进 loading（之后静默刷新），否则每勾一次按钮都会先变灰再恢复；
    状态 tag 也只在拿到新结果后更新，loading 期间保持旧值 —— 这些都会表现为"一闪一闪"。
  - **置顶交互（v2.2）**：列头图钉是说明，**行内图钉才是开关**（点正常，再点取消），不要放回"更多"下拉。
    置顶用乐观更新，失败必须回滚 `row.pinned`，否则界面会显示成置顶成功。
  - **子任务批量指派（v2.3）**：`POST /tasks/{id}/subtasks/batch-assign`，把勾选的多个步骤一次性指派给同一批实施人。
    逐条独立（单条失败进 `failed_items`），**整批只发一条通知**（不是每步骤一条，否则刷满消息中心），
    已取消的步骤跳过。注意 `_assign_side_effects` 之外，`_auto_advance_main` 还会另发一条「任务状态自动更新」，
    统计"通知合并"时只数标题含「步骤指派」的那些。
  - **步骤排序必须过「调整顺序」开关（第 15 轮，误操作护栏）**：
    实施步骤列表**默认不可拖动**。`TaskSubtaskPanel` 头部的 `el-switch`（"调整顺序"，`reorderMode`）
    默认 **关闭**；只有 `reorderMode && reorderAvailable`（= `canReorder`）成立时，才渲染拖拽手柄、
    ↑↓ 上移下移按钮，`<li>` 才带 `draggable`。
    **为什么必须这样**：步骤顺序**有业务含义** —— `flow._may_submit` 用「首个 / 最后一个步骤的实施人」
    判断谁能提交完成；列表默认可拖时，用户本想滚动或勾选「完成」，手一抖就把步骤拖走，
    会**静默改变谁能点完成**。开关打开时顶部亮 warning 横幅提示"拖完请关闭"。
    `reorderAvailable` = 有管理权 + 已接收 + 步骤数 > 1；`watch` 在前提不再成立时**自动关掉开关**，
    避免留下"看起来开着但拖不动"的假状态。后端 `reorder_subtasks` 不感知该开关（纯前端护栏，
    接口仍按原契约校验 `ordered_ids` 全量一致）。
  - **整单派发 vs 步骤指派（v2.4）**：**有实施步骤时禁止整单派发**
    （`flow_assign` → `_assert_no_subtasks_for_assign`，422 `HAS_SUBTASKS`），
    因为两处都写 `task.assignee_id`（只有一个值）会互相覆盖，形成"双重派发"。
    **没有步骤时保留整单派发**（兜底"一个人干完"的简单单子）；**步骤全取消 = 视同没有步骤**。
    列表/详情返回 `has_subtasks`，前端据此隐藏「派发」并提示"去步骤里指派"。
    批量派发同样生效（`batch_precheck` 里全部有子任务时剔除 assign；执行时逐条拒绝但单条失败）。
  - **子任务状态按钮化 + 状态机（任务详情优化）**：`TaskSubtaskPanel` **不再提供状态下拉框 / 完成勾选框**，
    改为按当前状态只显示推进按钮：`todo` → 「开始」(doing)、`doing` → 「完成」(done)、
    `done`/`canceled` → 「重新开始」(doing)；任何未取消状态可「取消」(canceled，二次确认)。
    后端 `subtasks.SUBTASK_STATUS_TRANSITIONS` 校验跳转（`todo→{doing,done,canceled}`、`doing→{done,canceled}`、
    `done→{doing,canceled}`、`canceled→{doing}`；`todo→done` 保留兼容老接口），非法跳转 **409 `INVALID_TRANSITION`**；
    `done→doing` 会清空 `finished_at` 并触发 `_auto_advance_main`（主任务回到处理中）。
  - **处理记录简化版（任务详情优化）**：`TaskProgressList` 默认只展示**重要记录**——带附件（上传文档）、
    手工「添加处理记录」、含备注的步骤记录、问题描述修改、主任务流转动作；过滤 `【自动流转】`（子任务状态变化）、
    `【实施步骤】` 的状态变更 / AI 拆解 / 指派、`action='assign'`（派发/指派）。顶部显示隐藏条数并可一键「查看全部」。
  - **内置角色可编辑（v2.5）**：`admin/leader/operator` 的**名称/说明/数据范围可以改**，
    只有 `code` 不可改。前端 `roleRules.code` 的"内置标识"校验**必须只在新建时生效**
    （`if (roleEditing.value) return cb()`）——无条件拦会让用户根本改不了内置角色（真实踩到）。
  - **报告区间测试必须用业务口径日期**：算报告 `period_start/period_end` 要用 `today_local()`（北京时间自然日），
    不能用 `datetime.now(timezone.utc).date()` —— 在北京时间 00:00–08:00 之间 UTC 还停在前一天，
    区间会漏掉刚创建的任务（跨零点跑测试必挂，真实踩到过）。
- **报告中心改版：个人周报**（第 16 轮，docs/27，迁移 `0017_weekly_report`）——**月报已下线**：
  - **一份周报 = 一个人 × 一个自然周**。唯一键 `uk_report_user_week(report_type, period_start, user_id)`，
    从 DB 层保证"重新生成是覆盖同一行"，不会产生重复报告。
  - **目标周次 = 触发时刻所在周（本周）**：默认**每周日 15:00** 生成 `12-13` 所在周，即 `12-07 ~ 12-13`
    （用户确认的口径）。**`config_service.trigger_point()` 是唯一时间口径**，前端/CLI/设置页一律调它，禁止自己算星期几。
    ⚠️ 补跑时必须按**触发时刻**算周次（周日停机、周一恢复 → 目标周仍是 `12-07`），用"当前时间所在周"会整整错开 7 天。
  - **生成时间可配**（与模板同页维护）：`report.schedule.dow/time/catchup_days` 存 `system_config`，
    保存后**下一次 30s tick 即生效**，不用重启 worker。`dow` 建议周五~周日（周报统计「本周」，
    在周一~周四生成会缺当周剩余天数 —— 设置页有橙色告警 `week_completeness_warn`，只提示不硬拦）。
  - **生成一律异步排队**：`POST /reports` 只入队返回 **202**；worker 新增 `report_jobs` 线程（全局并发 1、
    FIFO、`claim_one()` 单条原子提交、崩溃 30min 回收、退出时 running 回队列）。进度由 `report_job` 批次给出，
    **`succeeded/failed` 每次都从 `report` 实算**（不内存累加，崩溃重启后自动正确）。
  - **重新生成不会再入队一次**：已 `queued` → 复用；`running` → 置 `rerun_requested`，本轮结束后立刻再排一次
    （既不浪费运行、也不静默吞掉用户的点击）；`success/failed` → 重新置 queued。
  - **正文由模板渲染，AI 只写「本周工作总结」一段**：`工作周报日期`（`period_label()` 中文周次）/
    `本周完成工作`（`render_done_table()`）系统给；`下周工作计划` 留空待填；
    `难题与痛点` **系统自动生成**（`narrative.build_pain_points()`：取"做了很久的任务"——历时 ≥ 3 天或处理记录 ≥ 5 条——
    的**最后一条处理记录内容**，最多 3 条；没有符合条件的任务退回「无」，**不强校验**、本人可改）。
    AI 失败时其余四节仍完整（只该节是占位句）——**不能让 AI 挂掉导致整份周报失败**。
  - **中文周次**：`period_label.py` 按**周内周四**判月（`11-30~12-06` = 十二月第一周），
    按周一/周日判会出现"同月两个第一周"。前端、AI 提示词、导出文件名**全部用它**。
  - **「本周完成工作」只列有结果的**（已完成/已停止/已撤销/已提交待确认），进行中的不进表；
    `stop_reason`（属于未合并的 `0016`）用 `getattr` 软取，**没有该列的老库一律算「已完成」**。
  - **编辑**：只属于本人（管理员有 `report:view:all` 能看、**不能改**）；乐观锁 `base_edited_at` 冲突返回 409；
    人工版存 `content_edited_md`，**重新生成不覆盖**（系统版留在 `content_md`）。
  - **整篇复制 = 纯文本**：服务端 `render_text.markdown_to_plain()` 单点实现（前端那份 `simpleMarkdown` 是渲染 HTML 用的，不能复用）；
    前端只做 `navigator.clipboard` → `execCommand` → 手动复制框三级降级（**内网 HTTP 下 clipboard API 不可用**，
    全站统一 `web/src/utils/clipboard.ts` 的 `copyText()`）。
  - **周报二维码（按模块生成，扫码看纯文本，不是网页）**：整篇内容太长会超出二维码容量 → 改为**每个模块（`## 章节`）各生成一个二维码**。
    `GET /reports/{id}/qrcode`（登录 + 可见性）返回 `{report_id, title, capacity, sections[]}`，每项 = `{title, text, bytes, capacity, svg, over_capacity}`，
    `text` = 模块标题 + `markdown_to_plain(该节正文)`，二维码编码的正是 `text`（**不是链接/网页**；旧的 `/api/v1/public/reports/{token}` 免登录只读页已移除）；
    单模块超容量不整体报错：该节 `over_capacity=true, svg=""`，其余模块照常出码。
    `POST /reports/{id}/qrcode`（body `{text, title?}`，`extra="forbid"`）支持**改内容后再生成**：对编辑后的文本编码并返回 `{report_id, title, text, bytes, capacity, svg}`；
    空文本 / 超容量返回 422 明确提示、绝不截断；不落库（只影响二维码，不改周报正文）。生成中 GET/POST 均返回 409 `REPORT_NOT_READY`。
    纠错等级 **L**（版本 40 上限 2953 字节 UTF-8，`capacity_bytes("L")`，约 900+ 汉字）。
    逻辑在 `report/share.py`（`split_sections` / `qrcode_payload` / `qrcode_for_text`）；QR 编码器 `report/qrcode_svg.py` 是**纯 Python 实现**
    （离线环境没有 `qrcode`/`segno`/Pillow 依赖），byte 模式 + 自动版本 1~40 + 8 掩码罚分选优 + SVG 输出，
    `svg_for_text` 默认 L；改它必须保持能被手机扫码识别（`tests/test_report_share_qrcode.py` 守）。
    前端「二维码」弹窗按模块 tab 切换，每个模块展示二维码 + 可编辑文本框，点「重新生成二维码」调 POST（`web/src/views/report/ReportView.vue`）。
  - **⚠️ ORM 陷阱（本轮真实踩到）**：`generate_one()` 内部多次 `db.commit()`，`claim_one()` 提交后若继续持有旧 `row` 快照，
    会被后续 flush 把 `period_label/title/done_count` 刷回 NULL/0，**表现为"正文齐全但完成数为 0"**。
    处置：① `claim_one()` 提交后重新取行；② `mark_success()` 把这三个字段**与正文同一事务**写入；
    ③ 末尾再用一条显式 `update()` 保底回写。改这块时**不要删这三道保险**。
  - **明细写入必须走 savepoint**：`report_item` 的"删+插"若直接 `db.flush()`，之后任何一步失败进入
    "待回滚"状态都会把它一起丢掉（表现为"生成成功但明细表空"）。用 `db.begin_nested()` 包住。
  - 权限码（`permission_def.py`）：`report:view:team`（既有，看/组长看本组）、`report:view:all`、`report:regenerate`、
    `report:edit`（后两个**默认授予 leader+operator**，需求明确"每个人都可以再生成或编辑"）、`report:manage`（**仅管理员**，
    对他人重新生成/补跑）、`report_template:read/write`（**只声明不默认授权**，页面在「系统管理」下）。
    新页面 `sys.report_template`（`/system/report-template`），菜单 **sort=100**（后续 `sys.ledger_setting` 取 99、`sys.perm` 取 101）。
  - **页面可见性唯一判定**：`report/access.py`（本人 / 管理员 / `view:all` / 组长看本组）；
    越权一律 **404**，不暴露存在性。
- **单部门单租户**：只服务一个运维部门，**只有一张部门级运维日历**（管理员与组长维护同一张表，不存在多组口径冲突）
- **运维日历与排班**（第 2 轮）：农历重大节日展示 + 法定节假日/调休维护 + 请假审核 + 值班排班 + 资源分类 A/B 角与通讯录，见 `docs/17`
- **运维任务实施步骤**（第 4 轮）：接收人可把「问题描述」交给 **AI 拆解**成可指派的实施步骤（AI 不可用时规则降级）；指派后处理人**自动加入主任务协作者**并收通知；接收人可增删改指派。见 `docs/19`
- **AI 评审问题描述**（第 5 轮）：在「问题描述」卡片右上角提供**可选**的「AI 评审」——AI 逐条反问、用户逐条作答，直到 AI 判定清晰（或 6 轮上限），用户点「一键并入问题描述」才写回；**不推进状态机、不改流程**。见 `docs/19 §3.7.1`
- **运维任务流程改造**（第 3 轮）：任务分 `ops`（7 态工单闭环）/`project`（旧 6 态）两类；**反馈人结构化**（支持三方人员自由输入）；**流程图**（后端算好、前端只渲染，含「提出·接收」合并帧）；**节点处理记录** `task_progress` 取代运维任务的 Markdown 正文；D6 超期 7 天兜底提醒组长；报告统计口径修正（新建 ∪ 关闭 ∪ 有处理动作）。见 `docs/18`
- **任务分类改造**（第 10 轮，docs/22，迁移 `0013_task_category`）：原「任务模板」升级为**所有任务必选的二级分类**（一级 = `task_type`，二级 = `task_category.code`），新表 `task_category` 取代已删除的 `task_template`；**建单第 1 步选分类**，系统把该分类的正文模板用 `GET /task-categories/{id}/render` 渲染后铺进「问题描述」（`ops`）或 `content_md`（`project`），用户只填空位；分类页支持**一句话 AI 一键生成正文模板与变量**（正文 ≤60 行 / ≤3000 字、变量 ≤5 个）；内置 12 条（运维 8 + 专项 4，各有「其他工作」兜底），存量任务回填「其他工作」。**选分类即决定 `task_type`**（不再有「任务类型」radio）；分类变更**双向都可**（v1.17：流程统一后不再有单向约束，且**不改状态**）；旧 `task.category`（4 值）列删除；分类维护权限走「权限配置」授权、**代码不预设**（`_CATEGORY_NO_DEFAULT_ACTION_CODES`）。见 §3.1 的 `task` 模块行、§5 第 21 条
- **菜单重组**（第 17 轮，迁移 `0017_menu_reorg_settings`，`tests/test_menu_reorg.py` 守）：系统管理子菜单从 **8 项收敛到 5 项**——
  `数据源` / `分类与标签` 移到**数据资源**分组；`通知配置` + `AI 配置` + `系统偏好` 合并成**一个新菜单「系统设置」**（页面 `/system/settings`，页面码 `menu:sys.settings`，前端 `views/system/SystemSettingsView.vue` 用**多个 Tag** 承载三个子页面，`?tab=notify|ai|pref`）；`权限配置` 从**顶层单项**移入系统管理。
  **只动"菜单怎么摆"，权限码一律不变**（数据源/分类仍 `menu:sys.datasource`/`menu:sys.category`，权限配置仍 `menu:sys.perm`），历史授权无需重配。三个 Tab 页在后端是 `TabHiddenPageDef`（无页面码、跟随宿主），旧路由 `/system/notify|ai|preferences` **保留重定向**到 `/system/settings?tab=…`。详见 §1「权限三层模型」的"Tab 页"与"多宿主码级联"两条。
- **权限三层模型**（第 6 轮，**P1 后端 + P2 前端已全部落地**）：菜单 / 页面 / 操作 三层分离，菜单树进库、不再硬编码在前端。权威定义 `app/modules/user/permission_def.py`（`PAGES` / `ACTIONS` / `DEFAULT_NAV` / `ALIASES` / `ROLE_DEFAULT_CODES`），接口 `require_page()` / `require_action()`；**新增菜单不再需要改代码或迁移**，管理员在「权限配置」里维护。前端 `stores/menu.ts` 拉 `GET /nav/menu` 渲染侧栏、`router` 用 `meta.page_key` + `auth.hasPage()` 守卫、`views/system/AccessView.vue` 为权限配置页（菜单树 + 页面/操作×角色 + 角色预览 + 代码同步），**`menuTree` 常量已删除**（接口失败时用 `FALLBACK_NAV` 兜底并亮红色横幅，不静默降级）。方案见 `DSJ_PERMISSION_REDESIGN_PLAN.md`，清单见 `DSJ_PERMISSION_ACTIONS.md`
  - **无码页面（人人可进）＝ `group=""`，页面码为空串**：`PageDef.page_code` 为 `menu_code(key) if self.group else ""`。当前只有**工作台 `wb.home`** 与**个人中心 `me.profile`**（`hidden_in_menu=True` 表示"不在侧栏显示"，**不等于**无码，详情页 `task.detail`/`res.detail`/`proj.detail` 都是有码页面）。前端 `stores/auth.ts` 的 `NO_CODE_PAGES` 必须与后端 `group=""` 集合**完全一致**（`test_access_catalog.py::TestNoCodePages::test_frontend_no_code_pages_match_backend` 守）。
    - ⚠️ **第 17 轮的例外：`TabHiddenPageDef`（Tab 页）也是 `page_code=""`，但它不是"人人可进"**。系统设置下的三个 Tab 页（`sys.notify` / `sys.ai` / `sys.pref`）用 `TabHiddenPageDef(..., tab_of="sys.settings")` 声明：页面已并入宿主，`group=""` 只是"不再单独发页面码"，**进入门槛是宿主页面码 `menu:sys.settings`**。区分判据是 `PageDef.is_tab`（基类恒 False，Tab 类 True），**凡"无码页面"相关的集合/断言一律写成 `not p.page_code and not p.is_tab`**（`NO_CODE_PAGES`、`test_no_code_pages_have_empty_page_code`、`list_catalog` 已按此改；漏写就会把系统配置页对所有人放开）。`CurrentUser.has_page()` 对 Tab 页**递归跟随** `PAGE_TAB_OF` 到宿主，不直接返回 True。
    - 级联（`_expand_with_parents`）：勾 Tab 内的操作（`notify:config` / `ai:view` / `system:config`）→ 沿 `PAGE_TAB_OF` 自动带出 `menu:sys.settings` + `menu:menu.sys.settings` + `menu:menu.system`；`list_catalog` 里三个 Tab 页**不单独成行**，其操作挂在「系统设置」那一行下面（`_host_page_of`）。
    - **同一个权限码可挂在多个页面上**（`system:config` 同时属于 分类与标签 / AI 配置 / 系统偏好）：级联必须遍历**该码下全部动作的宿主页面**，不能只取第一个 —— 历史上只取 `[0]`，导致勾「AI 配置」里的 `system:config` 只补了分类与标签的链路、进不去系统设置（第 17 轮踩到并修）。权限码的**分组展示**仍按"第一个定义它的操作"取（多宿主码只展示一处）。
  - **事故记录（2026-12-10，chenht 账号登录不了）**：早期 `page_code` **无条件**返回 `menu:<key>`，`me.profile` 也生成了 `menu:me.profile`，但 `DEFAULT_NAV` 里没有个人中心菜单、**leader/operator 都不持有该码**（admin 有，且 `is_admin` 短路）。于是十几分钟后端 `has_page()` 里的 `if not page.page_code: return True` 成了**死代码**，前端 `hasPage('me.profile')` 判 false → 跳 `/403`；而"强制改密"守卫 `mustChangePassword && !to.path.startsWith('/profile')` 又把 `/403` 弹回 `/profile` → **403 ↔ /profile 无限往返**，每轮把上一跳完整 URL 塞进 `redirect` query 再 URL 编码一次，字符串**指数膨胀**（实测 `/profile?tab=pwd&redirect=%2F403%3Ffrom%3D...` 逐层套娃），最终 vue-router 的 `encodeQueryValue` 占满主线程 —— **浏览器页面彻底卡死**，表现为"登录后卡在 nav/menu 转圈"。**任何 `must_change_password=true` 的非管理员账号首次登录必现**；管理员不受影响，所以只在普通账号上暴露。
  - **守卫重定向必须收敛（硬约束）**：强制改密跳转的终止页是 `/profile` **与 `/403`**（`isProfileOrForbidden()`）；`redirect` 必须经 `originalTarget()` 剥出**最原始目标**，**禁止**直接塞 `to.fullPath`（目标自身带 `redirect` 时会套娃）。新增任何"守卫重定向"功能时都要检查是否可能形成 A→B→A 的闭环。

---

## 2. 快速开始

### 2.1 依赖服务（开发）

| 服务 | 说明 |
|------|------|
| MySQL 8.4 | 复用开发机 Docker 容器 `dsj-test-mysql`：`127.0.0.1:3306`，`root / dsj_root_pwd`；系统库 `dsj_helper`；测试库 `dsj_t_b1/b2/b3/it` |
| Redis 7 | 复用容器 `dsj-test-redis`：`127.0.0.1:6379`（无密码，可选，不可用时自动降级） |
| MinIO | **开发机网络拉不到镜像** → 开发/测试使用 `STORAGE_BACKEND=local`（`app/core/storage.py` 的 `LocalFileStore`，接口与 MinIO 一致）；生产用 `S3FileStore` |

> **开发库必须先迁移到 head**：`cd backend && python3 -m alembic -c migrations/alembic.ini upgrade head`。
> 只更新代码不跑迁移，列表/详情会因为缺列（`task.task_type` 等）直接 500 —— 这是真实踩过的坑。
> 新环境请用 `python3 -m app.cli init-db`（迁移 + 种子）。

#### 2.1.1 数据库归属约定（**强制，违反会污染他人数据**）

> **事故记录（2026-12-05）**：曾把 `dsj_ops`（另一个系统的库，仅因名字含 ops）误判为空库并执行
> `alembic upgrade head`，本系统 52 张表建进他人库。已清理并加入守卫，**绝不允许重演**。

| 库名 | 归属 | 用途 | 允许 DDL/迁移 |
|------|------|------|--------------|
| **`dsj_helper`** | 本系统 | **生产 / 开发系统库（唯一）** | ✅ |
| `dsj_t_it` / `dsj_t_b1..b3` / `dsj_t_*` | 本系统 | 测试库 | ✅ |
| `dsj_ops` | **另一个系统（AI 助手平台）** | **与本系统无关，禁止任何操作** | ❌ |
| `restaurantdb` / `mysql` / `sys` / `information_schema` / `performance_schema` | 他人 / 系统 | — | ❌ |

**规则**：
1. 本系统**只有一个生产/开发库：`dsj_helper`**。`backend/.env` 的 `DB_NAME` 默认就是它。
2. **执行任何 DDL / 迁移 / DROP 前，先确认目标库**。不知道是不是本系统的库 → **默认不是**，先查清再动。
3. 守卫已内置：`app/core/dbguard.py`（`assert_owned_database`），并在 `migrations/env.py` **迁移前强制校验**、
   `python -m app.cli check` 启动自检时提示。连错库时 `alembic` 直接 `[ABORT]`。
4. 确需临时验证库：名字必须带 `dsj_t_` 前缀，或用 `DSJ_ALLOW_TEMP_DB=1` 显式放行（会打印 WARN），**用完立即删除**。
5. **不要用库名推测用途**（`dsj_ops` 不是"运维支撑平台"）。认库只认上表。
6. 新增已知他系统库时，加入 `dbguard.FORBIDDEN_DBS` 并更新本表。

```bash
# 首次：建库（只建本系统的库）
docker exec dsj-test-mysql mysql -uroot -pdsj_root_pwd -e "CREATE DATABASE IF NOT EXISTS dsj_helper DEFAULT CHARSET utf8mb4; CREATE DATABASE IF NOT EXISTS dsj_t_it DEFAULT CHARSET utf8mb4"
```

### 2.2 后端

```bash
cd backend
python3 -m app.cli init-db        # Alembic 迁移 + 种子（角色/权限/管理员/任务分类/规则模板/看板模板）
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
python3 -m app.worker            # 另开终端：巡检调度 + 采集 + 预警评估 + 清理 + 异步导入 + 任务超期提醒
```

- 初始管理员：`admin`，密码见首次种子日志（或 `python3 -m app.cli create-admin --username admin --password 'Dev@12345'`）
- 接口文档：`http://127.0.0.1:8000/api/docs`；健康检查：`/api/v1/healthz`
- 配置文件：`backend/.env`（模板见 `backend/.env.example`）

### 2.3 前端

```bash
cd web
npm run dev                        # http://127.0.0.1:5173（Vite 代理 /api → 127.0.0.1:8000）
npm run restart                    # **改完源码看不到效果时先跑这个**：杀掉占用 5173 的旧进程 → 清 .vite 缓存 → 同端口重启
npm run dev:clean                  # 只清 Vite 缓存再启动（不杀进程，用于依赖变更后）
npm run build                      # 生产构建（产物 dist/）
npm run type-check                 # tsc --noEmit
npm run check:views                # 全量 .vue 单文件编译检查（懒加载页面也覆盖）
node devcheck.mjs /src/views/x.vue # 单个页面编译检查
```

> **前端工具链锁定 Vite 6 / @vitejs/plugin-vue 5 / vue-tsc 2**（Node 20.9 可用；Vite 8 需要 Node ≥20.19）。
> 开发机 npm 默认源 `r.cnpmjs.org` 证书过期，安装依赖时加 `--registry=https://registry.npmjs.org/`。

> ⚠️ **「改了源码但页面还是旧的」——先怀疑 dev server，不是再怀疑代码**（2026-12-11 真实踩坑）：
> dev server 从 12-10 起一直没重启，`AddProgressDialog.vue` 源码里的 `accept="image/*"` 早已删除，
> 但 `GET /src/components/task/AddProgressDialog.vue` 返回的编译结果里**还带着它**，页面一直显示旧的「截图」上传。
> Vite 的 HMR 在下列情况会失效而**不报错**：长期不重启（模块图缓存旧内容）、
> 改的是 `unplugin-vue-components` / `unplugin-auto-import` 自动注册的东西、新增/删除文件、
> 改 `<script setup>` 的 props 签名。**自检方法**（不改代码、不改页面）：
> ```bash
> # PowerShell 取 dev server 实际返回的模块（务必按字节读 UTF-8，直接 .Content 会因编码变成乱码而漏判）
> $r = Invoke-WebRequest "http://127.0.0.1:5173/src/components/task/X.vue" -UseBasicParsing
> $t = [System.Text.Encoding]::UTF8.GetString($r.RawContentStream.ToArray())
> $t -match '你以为已经删掉的字符串'
> ```
> 命中 = dev server 在发旧代码 → `npm run restart`。
> **同理，`dist/` 也是独立的旧产物**：改完源码不 `npm run build`，生产/预览环境永远看不到改动；
> 判断产物新旧看 `dist/assets/<组件>-<hash>.js` 里是否还含旧文案，不要只看文件名。

> **Windows 上跑 vite/build 的两个环境坑**：
> 1. `npm run xxx` 可能因 PowerShell 执行策略被拦（`npm.ps1 cannot be loaded`）→ 直接调 `node node_modules/vite/bin/vite.js build`；
> 2. esbuild 默认往系统 `%TEMP%` 写临时文件，被沙箱拒绝时报 `Access is denied`
>    → `$env:TEMP="D:\...\web\.tmp-build"; $env:TMP=$env:TEMP` 后重跑。
> 另：`spawn EPERM` 是**沙箱禁止子进程**的表现，需要更宽的权限才能构建，不是代码问题。

### 2.4 测试

```bash
cd backend
python3 -m pytest tests -q -m "not mysql"                    # 全量（SQLite 内存库）；既有 2 例 Windows 环境失败：`test_file_download` 两个 chmod 用例（Windows 不实现 POSIX 权限，与业务无关，需在 Linux 容器复核，见下方「Linux 一致性验证」）。⚠️ `test_api_sweep::test_07_reports_flow` 曾因仍传旧报告入参失败，已于 2026-12-17 按 docs/27 新契约修复（`POST /reports` 202 → `drain_worker` → 读详情/导出）
TEST_DB_NAME=dsj_t_it python3 -m pytest tests -q -m mysql    # 真实 MySQL 用例，当前 27 passed / 1 skipped（条件跳过）
LEDGER_PERF=1 python3 -m pytest tests/test_ledger_builtin_perf.py -s -q   # docs/33 P3 5 万行性能基准（默认 skip；可选 LEDGER_PERF_ROWS / LEDGER_PERF_TARGET_MS）
```

> **本轮（第 10 轮 / docs/22 任务分类改造）测试变化**：**新增 8 个测试文件共 202 例**——
> `test_task_category_crud.py`、`test_task_category_render.py`、`test_task_create_category.py`、
> `test_task_category_ai.py`、`test_task_category_stats.py`、`test_task_category_convert.py`、
> `test_task_create_from_alert.py`、`test_task_migration_category.py`；
> **`test_task_template_crud.py` 已随 `task_template` 表一并删除**（其语义由 `test_task_category_crud.py` 覆盖）。
> `tests/conftest.py` 新增 `_drop_all_mysql()`（`SET FOREIGN_KEY_CHECKS=0` 后再 `drop_all`）——
> 迁移 0013 在 `task.category_id` 上显式建了外键，而模型层不声明 `ForeignKey`，MySQL 下 `drop_all` 的删表顺序会撞外键。

> **Windows 沙箱注意**：`.pytest-files` / `.pytest_cache` 可能被写权限拦截，跑测试前设
> `STORAGE_LOCAL_DIR=$env:TEMP\dsj-pytest-files`、`PYTHONDONTWRITEBYTECODE=1`、`-p no:cacheprovider`。
> **Python 用 `backend\.venv\Scripts\python.exe`**（系统 `python` 没装依赖）。

**Linux 一致性验证（推荐在交付前跑一次）**：本机已构建 `dsj-helper/pydeps-amd64:3.10`（linux/amd64 Python 3.10 + 全部依赖 + pytest），可在容器里跑同一套测试，消除 macOS 与 Linux 差异：

```bash
docker exec dsj-test-mysql mysql -uroot -pdsj_root_pwd -e "CREATE DATABASE IF NOT EXISTS dsj_t_docker DEFAULT CHARSET utf8mb4"
cd backend && docker run --rm --platform linux/amd64 -v "$PWD":/app -w /app \
  -e DB_HOST=dsj-test-mysql -e DB_NAME=dsj_t_docker -e REDIS_URL= -e STORAGE_BACKEND=local \
  --network dsj-ops-test_default dsj-helper/pydeps-amd64:3.10 \
  sh -c "python -m pytest tests -q; TEST_DB_NAME=dsj_t_docker python -m pytest tests -q -m mysql"
```

> 容器验证库必须用 `dsj_t_` 前缀（如 `dsj_t_docker`），否则 `dbguard` 会拦截迁移（§2.1.1）。

> `tests/conftest.py` 的 MySQL 连接默认取 `DB_HOST`/`DB_PORT` 环境变量（默认 `127.0.0.1:3306`），方便在容器内指向 MySQL 容器名。

测试文件：`test_b3_task_flow.py`（任务/编辑锁/编辑记录）、`test_b3_share.py`（分享/口令/撤销/脱敏）、`test_b3_sample.py`（AI 降级/看板空结构）、`test_b3_image_task.py`（图片识别降级/JSON 解析/建任务挂图）、`test_b2_worker_evaluator.py`（同比波动/学习期/调度 tick）、`test_integration_smoke.py`（简单端到端）、**`test_api_sweep.py`（全接口巡检：33 个只读接口 + 15 类看板组件 + 各模块 CRUD 生命周期，含静态路由不被 `{id}` 抢占等回归用例）**。

**第二轮新增测试（运维日历 / 告警合并 / 异步导入）**：
- `test_ops_calendar.py`（72）农历往返、2026/2027 节日、`effective_hours`、条目优先级、静态路由
- `test_ops_leave_duty.py`（52）跨天时长、半天精度重叠、`is_on_leave`、排班冲突、A/B 角校验、通讯录
- `test_alert_batch.py`（23）批次合并只通知一次、P1 单独升级、四层通知链下探、试运行静默
- `test_importer_async.py`（32）异步导入生命周期、413/429、逐行解析回归
- **`test_ops_api_sweep.py`（8）新模块接口巡检**：日历/请假/值班/通讯录/导入/告警事件/试运行，含静态路由不被 `{id}` 抢占、**管理员请假免审生效 + 已通过单再审核返回 409**、排班生效
- **`test_ai_config_logs.py`（14）AI 配置与调用日志**：温度 0 值落库、旧 provider 值归一、请求体里的温度/max_tokens、Azure/Ollama 的 URL 与鉴权、256M 上限、`call_ai` 写入 prompt/response/token/温度/用户名、失败时记录链路错误、列表与场景字典

**第三轮新增测试（运维任务流程改造 docs/18，共 105 例）**：
- `test_task_flow_ops.py`（23）7 态合法/非法转移、G5 关键约束（待接收/已接收不能直跳 resolved/closed）、权限矩阵（处理人不能确认自己提交的）、打回计数与重开保留
- `test_task_flow_permissions.py`（6）三方反馈人（无账号）全流程可用、反馈人筛选、无账号不推送
- `test_task_flow_create.py`（11）D5 四条建单路径、预警转任务/图片识别入口、D10 截止时间默认当日 23:59
- `test_task_notify.py`（6）**通知确实写入 `notify_log`**（回归 `notify_inapp` 静默失效）、试运行静默
- `test_task_reminder.py`（8）D6：满 7 天提醒 / 未满不发 / 只发一次 / 试运行 / 阈值可配 / 组长解析
- `test_task_urge.py`（6）任务催办（第 18 轮）：仅负责人可催办 / 多角色去重 / 每日一次（手动与自动共用额度）/ 超期自动催办 / 08:00 调度与心跳
- `test_task_migration.py`（6）旧状态映射、`received_by` 回填、`reminder_sent_at` 不回填、幂等
- `test_task_progress.py`（15）每条流转自动写记录、补记不改状态、截图校验、记录不可篡改、flow 合并帧
- `test_report_task_scope.py`（7）**口径修正**：跨期关闭计入本期完成；运维任务专项章节
- ~~`test_task_template_crud.py`（16）~~ **已删除**（第 10 轮 docs/22：`task_template` 表与其接口一并下线，语义改由 `test_task_category_crud.py` 覆盖）
- `test_task_due_at.py`（7）默认当日 23:59、历史空值不报错、禁止清空

**第四轮新增测试（实施步骤 / 问题描述 / 进度，docs/19）**：
- `test_task_subtask.py`（30）AI 拆解落库/顺序/**默认继承主任务实施人（含协作者/通知/显式覆盖/未派发不指派/replace 仍继承 5 例）**/replace 只清未开工/统一指派；手工增改删、标题校验、20 条上限；**指派自动加入协作者 + 通知 + 写处理记录**；权限（非接收人 403/404、步骤处理人可改自己状态）；完成度统计、取消不计入总数；待接收 422、专项 409、跨任务 404、`ai-split` 不被 `{sid}` 抢占；**子任务变更 touch 主任务 `updated_at`** 与「刷新详情可见新增步骤」
- `test_task_problem_progress.py`（24）问题描述可改/附件增删/权限；子任务备注与附件；**进度阶梯 0→10→20→40→80→90→100 单调不减**、拆分不倒退、列表带进度；**步骤处理人可改自己备注/附件但不能改标题/改派**
- `test_task_subtask.py` 追加：多实施人、主任务实施人自动汇总（改人/删步骤）、AI 拆分不改问题描述
- `test_task_taskflow_perms.py`（15）**细粒度权限**：首/末子任务实施人可完成、中间步骤不可、负责人/被指派人可完成、无关组员不可；只有负责人可确认/打回、被指派人即便有 task:edit 也不可、打回理由必填；实施人只能改自己的子任务、可加备注附件、不能改标题/改派、多实施人任一人可改
- `test_task_problem_review.py`（27）**AI 评审问题描述**：权限（非接收人 403 / 管理员可评审未接收任务 / 专项 409）、每轮 ≤3 问、回答进下一轮、**AI 判定 done 但任务内容不变**、**第 6 轮后端强制 done**、会话不可跨任务、AI 关闭/调用失败/返回不可解析 → **503 且不建会话**、`review.can_review` 判定、`start` 幂等与 `force` 重建、**apply 写 content_md + 处理记录且不推进状态**、重复 apply 409、取消后不能并入、`/review/start` 不被 `/{sid}` 抢占、历史空值兼容；**回归**：`apply` 必须先 done（未结束 409 `REVIEW_NOT_DONE`）、**`answer` 时 AI 失败仍保留用户回答**、`start(force)` 结束旧 active、非选项 choices 被丢弃、超 2 万字**不静默截断**而是拒绝并入
- `test_workbench_todo.py`（4）**工作台待办口径**：未闭环覆盖 7 态、旧口径查不到（bug 成因）、KPI 条数==列表条数、resolved 计入默认列表
- `test_home_board.py`（15）**工作台重设计聚合接口 `/home/board`**：结构与阶段顺序契约、非法 scope 422、`task_kpi.todo` == `/tasks?mine=true` 条数、关闭后待办减 1、P1/超期分别计数、**漏斗各阶段之和 == 任务总数且进度分桶之和 == 未闭环数**、无样本时 `avg_handle_hours` 为 `None`（不是 0）、专项只统计 `project_id` 挂靠的任务、**`expired` 走 `derive_status` 派生**、归档专项不进看板、他人专项不出现、**`alert_brief` 只有摘要无明细列表**且 `open` 与 `/home/overview.open_alert` 同口径、**单块抛异常时接口仍 200 只降级该块**、管理员 team 口径 ⊇ mine
- `test_task_taskflow_auto.py`（9）**子任务自动推进主任务**：派发→assigned、doing→processing、不倒退/不越级/不动 closed、写自动流转记录、通知相关人

**第五轮新增测试（任务导图 docs/21）**：
- `test_task_map.py`（20）**`GET /tasks/map`**：路由不被 `{task_id}` 抢占、401/403、`scope=mine` 与 `/tasks?mine=true` 条数一致、`scope=all` 越权 403（**不静默降级**）、**D3 可见性口径**（`can_see_all_tasks` 按 `data_scope`，`task:edit` 不算）、五层结构、**L2 标签来自 `task_category.name`**、节点统计自洽（`open+resolved+done==total`、子节点之和==父节点）、**进度取算术平均不是求和**、叶子进度==详情 `progress_info.percent`、**专项任务 6 态映射**（draft0/open10/in_progress50/pending40/resolved90/closed100）、逾期判定（已关闭不算）、**跨期关闭计入本期**、**时间窗与报告同源**（`task_in_period_clause`）、置顶按用户、**两种截断分离**（`leaf_truncated` vs 顶层 `truncated`）、专项分支、空数据、非法参数

**第 16 轮新增测试（任务看板 / C 口径，docs/24）**：
- `test_task_board.py`（21）**人员归属口径 + 任务看板**：只做中间步骤的人**必须**算承办人（并用同一用例证明「只按 `assignee_id`」会漏）、多实施人每人各计、已取消步骤不算 / 已完成步骤仍算、无步骤回落 `assignee_id`、步骤全取消等同无步骤、**SQL 口径 == 内存口径**、决策人接收人/创建人兜底、待接收与已接未派活进无主清单、路由不被 `{board_id}` 抢占、运维人员 403、组长能看到组员的承办任务、`scope=team` 无团队范围时拒绝不降级、`overdue ≤ todo` 且分桶之和 == 超期数、无样本时 `ontime_rate is None`、`_team_load` 超期不超未闭环、`rank.tasks` 中间步骤选手上榜且建单人不顶替
- 同步更新：`test_access_catalog.py`（operator 页面豁免加 `board.task`）、`test_workbench_todo.py`（人员负载断言改为 `unclosed`/`deciding` 并校验新增列）

**第 16 轮新增测试（报告中心改版 · 个人周报 docs/27，共 156 例）**：
- `test_report_period_label.py`（12）**中文周次**：用户确认的例子（`12-07~12-13`=十二月第二周）、跨月周按周四判
  （`11-30~12-06`=十二月第一周，附"按周一/周日判会重号"的反证）、跨年周带年份、连续 4 年每周不重号不跳号
- `test_report_schedule.py`（37）**唯一时间口径**：7 种 dow × 边界小时、`12-13 15:00 → week_start=12-07`、
  **补跑到周一仍取 12-07**（反证"用当前时间算会错开 7 天"）、补跑窗口 0/2 天边界、脏配置回落默认、期望值校验
- `test_report_template.py`（27）模板解析（5 章节 + `*` 必填识别）、校验（空/超长/未知变量/脚本/提示词）、
  `{{}}` 渲染无残留、`find_missing_sections`、版本递增、恢复默认
- `test_report_done_tasks.py`（13）**「这周做的任务」口径**：本人动过手才算、别人闭环的不算、上周无动作不算、
  协作者有记录才算、完成工作表只列有结果的、`stop_reason` 无该列时降级为「已完成」、排序与转义
- `test_report_plain_text.py`（10）Markdown→纯文本：标题去 `#`、粗体去 `**`、表格去分隔行、**`*` 必填标记删除**、
  `（待填写）`/`无` 如实保留、空行压缩
- `test_report_weekly.py`（26）**队列与生成**：一人一周唯一、重复入队复用、`rerun_requested`、FIFO/并发 1、
  崩溃回收、批次进度实算、`partial`、重试失败项、**AI 成功/降级仍 success**、明细落库、失败原因落库、
  重生成覆盖同行、**人工编辑不被重生成覆盖**、乐观锁 409、版本恢复、调度到点派发/未到点/catchup
- `test_report_api.py`（21）**接口**：静态路径不被 `{report_id}` 抢占（含路由定义顺序断言）、`POST /reports` 202、
  `monthly`/`team` 422、**本周可生成而未来周 422**、全链路、编辑/版本、复制（**不落库不改 edit_count**）、
  越权 404、管理员能看不能改、模板 CRUD/试渲染/恢复/历史、生成设置 GET/PUT/预览（**preview 不落库**）
- `test_report_task_scope.py`（**重写**，7→9）口径主体改为个人周报：跨期关闭计入、只评论不算、时间边界同源，端到端断言明细与纯文本
- **改造的既有用例**（不是放松断言，是被测对象随 docs/27 变化）：`test_task_map.py` 的"时间窗同源"改为校验
  `collect_my_week_tasks` 走 `period_bounds_utc()`；`test_task_category_stats.py` / `test_task_category_integration.py`
  的 `by_category` 断言改为直接校验同源函数 `task_in_period_clause()` 与 `/task-categories/stats`

**docs/25 运行日志（P1~P4 已实施，第 17 轮）**：
- `test_trace_id.py`（7）**P1**：500 是 JSON 且含 `trace_id`、四个 handler 都写 `X-Trace-Id`、**日志里用同一 ID 能查到堆栈**（回归"中间件 finally 先 reset、handler 在外层执行 → 日志丢 trace_id"）、401/403/404/422 零变化
- `test_logging_file.py`（4）**P2**：`WatchedFileHandler` 写 `LOG_DIR/app.log`、JSON 可解析且含 trace_id、默认关闭、目录不可写时降级不阻启动
- `test_sys_log.py`（22）**P3 地基**：`redact()` 九类敏感信息（`password=`/JSON 双引号/`Authorization: Bearer`/裸 Bearer/连接串/手机/邮箱/身份证/普通文案不误伤）、`DBLogHandler` 只写 WARNING+ 且**落库内容已脱敏**、`exc_text` 与 `extra` 字段（trace/path/method/status/duration/user）落列、非请求日志 `trace_id IS NULL`、超长截断、**表不存在一次即熔断且不再刷 stderr**、`emit()` 不外抛异常、worker 默认不挂 DB handler
- `test_sys_log_api.py`（17）**P3 接口**：`extract_trace_id`（裸 ID/大写归一下/整段 P4 提示文案/日志行/无 ID）、管理员可查、**粘贴整段提示能查到**、**抽不出 ID → 422 而非空列表**、级别/关键字（含堆栈）筛选、**operator 403**、授权后可查（页面码+操作码双闸门）、查询写审计、链路按时间正序、`meta` 路由不被抢占、按保留天数只删旧记录

> ⚠️ **迁移编号踩坑（2026-12-12，必读）**：`report-center-weekly-redesign` 分支的 `0017_weekly_report` 与本分支原本的
> `0017_sys_log` **都挂在 `0016_task_stop_suspend` 下**。两边各自应用到开发库 `dsj_helper` 后
> `alembic_version=0017_weekly_report`，而本分支没有那个 revision 文件 → `alembic current` 直接报
> `Can't locate revision identified by '0017_weekly_report'`，**整条迁移链不可用**。
> 已把 sys_log 改为 **`0018_sys_log`（down_revision=`0017_weekly_report`）**。
> **合并时以报告中心分支的 `0017_weekly_report.py` 为准**（本分支曾放副本仅为链路可解析，合并后副本已丢弃）。
> **新增迁移前必须先 `alembic heads` / `alembic branch` 确认当前 head，不要按"下一个数字"硬猜。**

**docs/26 AI 提示词可配置（第 19 轮）**：
- `test_ai_prompts.py`（28）**注册表 + 渲染 + 覆盖 + 接口**：每段有出厂默认与给人看的标题说明、**key 必须能在 `SCENE_LABELS` 查到中文名**（守"加了提示词忘登记场景"）、声明了 `variables` 就必须在默认文本里真的出现 `${var}`、**JSON 输出示例的大括号原样保留**（并用反例证明 `str.format()` 会 KeyError）、未知变量**原样保留不抛**、畸形模板（结尾 `$`）不炸、`get_prompt(None, ...)` 回落默认、**清空文本 = 恢复默认**、填回与默认相同不产生覆盖行、超长/未知 key 拒绝、`reset`/`reset-all`、只读接口 403（operator）、**写接口只认管理员**（授了读权限也不能改）、静态路径不被 `{key}` 抢占

> **Windows 沙箱下跑测试**：`$env:TEMP` 目录可能不可写（`PermissionError: WinError 5`），把
> `STORAGE_LOCAL_DIR` 指到工作区内临时目录（如 `D:\...\dsj-helper\.tmp-pytest-files`），跑完删除。

> ⚠️ **不要并发跑两套全量测试**：`mysql_engine` fixture 会对 `dsj_t_it` 执行 `drop_all` + `create_all`，
> 两个 pytest 进程同时跑会互相把表删掉，表现为 `OperationalError` / `ProgrammingError` 的假失败。
> 看到莫名其妙的 SQL 错误时，先确认没有别的 pytest 在后台跑。
> 前后端联调前先跑 `TEST_DB_NAME=dsj_t_it python3 -m pytest tests/test_api_sweep.py tests/test_ops_api_sweep.py -q`，能覆盖"前端调用了但后端没有 / 后端 500 / 表漏建"这类问题。

**docs/31 动态台账（P0–P4 已实施，2026-12-14 收尾）**——**新增 6 个文件共 156 例 + 1 个攻击用例库扩充**：
- `test_dynamic_ledger_settings.py`（40）**定义层**：CRUD / 列映射整体替换 / 同宿主内 `code` 唯一 / 静态校验（`visible=0` 必须 `none`、`like` 仅限 `str`、kind 封闭集）/ 上限夹取（`min(max_rows,5000)`）/ 审计 `target_type="ledger_dynamic"` / `mark_verified` / **改 `sql_text` 或 `ds_id` 即清空 `last_verified_*`**
- `test_dynamic_ledger_query.py`（39）**查询引擎**：筛选值一律参数化（值不进 SQL 文本）/ 列名只从 `alias` 白名单取 / 日期**半开区间** `[from, to+1d)` / `LIKE` 转义字面量按方言 / `_build_final_sql` 是全模块唯一拼 `LIMIT` 处 / `COUNT(*)` 仅在 `with_total` 时执行且失败降级 `count_skipped` / **试跑永不 500**（`200 + ok:false + error_code`）/ 排序与分页边界
- `test_dynamic_ledger_routes.py`（21）**路由**：`/settings/verify` 先于 `/settings/{def_id}`、宿主 base 下 `/tabs` 先于 `build_router(spec)` 的 `/{row_id}`、跨宿主 `code` 一律 404（不暴露存在性）、`/tabs` 鉴权继承宿主页面码
- `test_dynamic_ledger_export.py`（23）**导出**：6 种 kind 写格、`str`/`bool` 强制 `number_format='@'`、`datetime` 不换算时区、超 `min(max_rows,10000)` 直接 422（不静默截断）、**导出选中 `picked`**（按当前筛选+排序的 0 起全局行号挑行、`LIMIT=max+1`、越界/失效 422 `DYNAMIC_LEDGER_SELECTION_STALE`、非整数 422）、源码扫描守"不许另写导出 SQL"
- `test_dynamic_ledger_settings_view.py`（15）**配置页契约**：解析 `buildPayload()` / `colPayload()` 的键与 schema 逐项比对、**未试跑时保存禁用**、端到端 `verify → create → tabs → rows`
- `test_dynamic_ledger_tabs_view.py`（23）**查看端契约 + 端到端**：Tab 顺序（`items[0]` 恒为宿主）、`?tab=` 同步、空态不渲染 `el-tabs`、`/tabs` 失败只降级附加功能、动态 Tab 无任何写入口、**面板 `:ref` 不许写内联箭头**（每次 patch 新引用 → 死循环）、筛选 JSON 三种形状、数据源停用只坏自己那张 Tab（409）其余照常
- `test_adapter_readonly.py`（161）**攻击用例库**：31 条必须放行 / 64 条必须拦截，含 docs/31 §4.2 全部实测绕过样本（CTE 套写、`nextval`、引号包裹函数、`/*!` 可执行注释）
- `test_access_catalog.py::TestLedgerDynamicCatalog` **反向金丝雀**：`PAGES` / `DEFAULT_NAV` 出现任何 `dl_` 前缀即红（守"动态台账没有页面码也没有菜单"）

**docs/33 内置台账配置化（P1 + P2 + P3 已实施并收口，2026-12-17）**——新增 5 个测试文件（60 例：59 passed + 1 默认 skip 的 5 万行基准，另扩 2 个既有文件）：
- `test_ledger_builtin_config.py`（24）**P1 解析 + 配置服务 + HTTP 全链路 + 导入 worker + 迁移 0026**：零配置 `ResolvedLedger.meta()==spec.meta()`；`tab_name` 只改 `/tabs` 宿主项（meta.title / specs / 菜单不变）；显示名/显隐/顺序/排序筛选搜索开关生效；不变量 V1~V6（必填不可隐藏、重名、text 不可筛选、派生列不可排序筛选、非文本不可搜索、字段集合必须完整、默认排序引用隐藏/不可排序 422）；隐藏字段：meta/模板/导出/关键词/筛选/排序排除、写入 422、GET 仍返回值、局部更新保留原值；旧显示名仍作导入别名；导入 worker `bind_db` 按执行时配置隐藏列；`ledger_builtin:write` 权限（非 admin 无码 403）；迁移 0026 幂等/降级与权限快照对齐
- `test_ledger_builtin_settings_view.py`（11）**前端契约**：6 个 schema `extra="forbid"`、`buildViewPayload` / `toFieldPayload` / `buildFieldsPayload` / `buildCustomCreatePayload` / `buildCustomUpdatePayload` 键与后端逐一比对（编辑体不得含 kind）、`api/ledgerBuiltin.ts` 6 条路径、无 `v-has-perm` / 裸 axios、`LedgerSettingView.vue` 模式切换与动态台账既有锚点仍在、自定义字段弹窗/删除保护、路由顺序
- `test_ledger_custom_fields.py`（11）**P2 自定义字段**：7 kind 定义与 meta/resolve；定义校验（非法 kind/重名/choice 选项与 hint/正则/长度/范围/默认值/非文本搜索/隐藏归一）；更新不可改 kind/key（extra=forbid）+ 跨台账 404；上限 30；V8 必填历史空值检查；数据冲突（选项/长度/正则/范围）；删除有值 409 与空字段可删；HTTP CRUD 值读写（日期 UTC + `_on`、choice 中文/码值 + `_label`、bool、清空值、局部更新保持、隐藏 GET 仍返回值/写入 422、删行级联清值、审计含自定义 key）；筛选/排序/关键词/默认排序指向自定义字段（NULL 恒最后）；导出/模板/导入（新行 + 按内置去重键更新、缺必填自定义列 422、worker `bind_db`）；迁移 0027 幂等/降级
- `test_ledger_builtin_perf.py`（3：2 常跑 + 1 默认 skip）**P3 5 万行基准**：导出上限 `EXPORT_MAX_ROWS=50000` 契约；`LEDGER_PERF=1`（`@pytest.mark.perf`）造 5 万行 + 6 自定义字段（str/int/date/choice/bool/text，80% 有值），验证 5 类筛选命中数、关键词命中、排序首项最值、NULL 恒排最后（末非空页/首空页）、末页无重复、多列首页无重复；每项断言 ≤ 2000ms（`LEDGER_PERF_TARGET_MS` 可调）；docs/33 §11.3 记录 SQLite/MySQL 实测与 EXPLAIN（排序走 `uk_ledger_custom_value_row` `eq_ref`，筛选走 `idx_ledger_custom_value_{int,dt}`，无需新迁移/索引）
- `test_ledger_builtin_acceptance.py`（11）**P3 A1–A10 自动化验收**：A1 Tab 文案仅 `/tabs`（meta.title/specs/导出文件名不变）；A2 改名 + 旧模板旧表头 worker 导入成功；A3 隐藏（meta/模板/导出/关键词排除、GET 返回值、隐藏必填 422、恢复默认原值出现）；A4 自定义 str 全链路（即时 meta、筛选、升降序 NULL 最后、导出/模板含列）；A5 自定义五类（`_on`/`_label`、date/int/choice 中文/bool 筛选、text 传参忽略、导出 choice 中文与日期单元格）；A6 关闭内置排序筛选（meta、非法 sort 回落默认、筛选参数忽略）；A7 删除有值 409、隐藏仍 409 且数据保留、恢复显示原值、空字段可删；A8 只读角色读 200、6 个写接口 403、配置未变；A9 导出上限 + 基准契约；A10 动态台账（`dyn` 夹具）增量配置前后 Tab 定义/行/导出/权限继承不变、恢复默认原样
- `test_ledger_erratum.py`（23）**勘误台账（`ledger_erratum`）+ 任务分类「数据勘误」+ 迁移 0028/0029/0030**：字段清单/顺序（Id、地市名称、数据来源、勘误证件号码、JS/JZ/DZ 各列、创建时间、更新时间、关联任务名称）；只读列（`id`/`created_at`/`updated_at`）进 meta/导出/排序筛选但不进写 schema/表单/导入模板，写接口传只读字段 422、`build_payload` 丢弃；datetime `_on` 业务时区完整时间；业务字段全可选且可筛选排序搜索；挂接只允许 `ops_errata` 分类（同类型其他分类 422 `TASK_NOT_DELIVERY_CATEGORY`、专项任务 404）、上限 10、删行清关联；分类「数据勘误」内置定义与 sort=8/`ops_other` 顺延 9、seed 幂等不重复；迁移 0028 建表幂等/列与 ORM 一致/索引/分类快照与运行期常量一致/已存在同名分类不新增/downgrade 清理 + 分类数量测试同步为 13（9 运维 + 4 专项）；5 列长文本（JS/JZ/DZ 人员编号 + JZ/DZ 案件编号：列/上限 16000、1800 字导入解析与 HTTP 新建/编辑/导出、16001 字 422、迁移 0029/0030 链路与 SQLite 跳过）
- `test_edit_contract.py` 的 forbid 扫描清单已加入 `BuiltinViewUpdateIn` / `BuiltinFieldItemIn` / `BuiltinFieldsUpdateIn` / `CustomChoiceIn` / `CustomFieldCreateIn` / `CustomFieldUpdateIn`
- `test_api_sweep.py::test_07_reports_flow` 已按 docs/27 改造（202 → worker drain → 详情/导出）

新增测试请按模块前缀命名，禁止改他人已有断言。

---

## 3. 项目结构

```
dsj-helper/
├── AGENTS.md                     # 本文件（项目说明 + 更新规则）
├── README.md                     # 对外简介与快速开始
├── DEVDOC.md                     # 开发约定（技术栈、模块边界、公共能力清单）
├── docs/                         # 方案设计文档（01~16 + README 索引）
│   └── dev/                      # 开发期协作文档：UNIT-README、DOMAIN-MAP、各单元交付说明
├── backend/                      # Python 后端（api + worker 同一代码库）
│   ├── app/
│   │   ├── main.py               # FastAPI 入口：全局错误/trace/CORS/健康检查 + 挂载各模块路由
│   │   ├── core/                 # 公共能力（见 §4.1）
│   │   ├── db/                   # Base/Session/模型集中导入/base_import/seed/seed_templates
│   │   ├── adapters/             # 数据源适配器 SPI：base/registry/mysql/pg/doris/libra
│   │   ├── modules/              # 业务模块（每个含 models/schemas/service/router），路由注册表 registry.py
│   │   ├── worker/               # 后台进程：scheduler/runner/evaluator/retention/importer/task_reminder/task_urge
│   │   └── cli/                  # 命令行：init-db / seed / create-admin / check
│   ├── migrations/               # Alembic（env.py；0001 全量建表 + 0002~0009 增量迁移）
│   ├── scripts/                  # 构建机辅助脚本：download-wheels.sh（离线 wheel）、build-frontend-dist.sh
│   ├── tests/                    # pytest（conftest 提供 sqlite_engine/db/mysql_engine/mysql_db/client）
│   ├── requirements.txt          # 运行依赖（版本锁定）
│   └── requirements-dev.txt      # 测试依赖
├── web/                          # Vue 3 前端
│   └── src/
│       ├── api/                  # http.ts（axios 封装）+ 各模块 api 文件
│       ├── router/               # 路由表（meta.page_key + auth.hasPage 守卫；菜单不在这里，见 stores/menu.ts）
│       ├── stores/               # Pinia（auth 权限判定 / menu 服务端菜单树）
│       ├── layouts/              # DefaultLayout（侧边栏+顶栏）
│       ├── directives/           # v-has-perm
│       ├── utils/                # format/constants
│       ├── styles/               # tokens.scss（设计令牌）+ index.scss
│       ├── components/           # common / charts / markdown / board / task（TaskFlowChart、TaskOpsDetail、TaskProgressList、AddProgressDialog）
│       └── views/                # 页面：workbench/resource/alert/task/board/report/project/applink/system/share/login
│                                 #   （system/AccessView.vue = 权限配置：菜单树 + 页面/操作授权 + 角色预览；
│                                 #     system/SystemSettingsView.vue = 系统设置：多个 Tag 承载 通知配置/AI 配置/系统偏好）
├── deploy/                       # Docker 部署
│   ├── Dockerfile.api / Dockerfile.web / nginx.conf
│   ├── compose.yaml              # 生产编排（4 容器，复用宿主机 MySQL/Redis）
│   ├── .env.example              # 部署配置模板
│   ├── docker-compose.dev.yaml   # 开发用 MinIO（有镜像时可选用）
│   └── install.sh / upgrade.sh / backup.sh / restore.sh / build-offline.sh
└── web/devcheck.mjs              # 在 web/ 下运行的 SFC 编译检查脚本（npm run check:views）
```

### 3.1 后端模块与表（详见 `docs/dev/DOMAIN-MAP.md`）

| 模块 | 拥有的表 | 接口前缀 |
|------|----------|----------|
| `user` | `sys_organization/sys_user/sys_role/sys_permission/sys_role_permission/sys_user_role/sys_refresh_token` | `/auth/*`, `/users*`（含 `POST /users/{id}/reset-password`）, `/roles*`（`POST /roles` 新建自定义角色、`DELETE /roles/{id}` 删自定义角色（内置/在用 → 409）、`GET/PUT /roles/{id}/permissions`）, `/orgs*` |
| `datasource` | `ds_datasource` | `/datasources*` |
| `resource` | `resource_category/tag/resource/resource_owner/resource_tag` | `/resources*`, `/categories*`, `/tags*` |
| `project` | `project/project_member/project_resource` + **专项文档库**：`project_folder/project_document/project_document_version/project_folder_rule/project_doc_lock` + **分期里程碑**：`project_phase` | `/projects*`<br>**专项中心（docs/20，第 8 轮）**：<br>**本体**：`POST/PUT /projects`、`GET /projects/{id}`、`POST /projects/{id}/archive|restore|renew`、`DELETE` → **410 `PROJECT_ARCHIVE_ONLY`（专项只能归档不能删除）**；`GET /projects/{id}/member-capabilities`<br>**成员**（`router_member.py`）：`GET/POST /projects/{id}/members`、`POST .../members/{uid}/confirm`、`PUT/DELETE .../members/{uid}`、`POST /projects/{id}/leave`<br>**文档库**（`router_doc.py`，**必须注册在 `project.router` 之前**，否则 `GET /projects/doc-kinds` 被 `{project_id}` 抢占 → 422）：`GET /projects/doc-kinds`（文件类型三档唯一事实来源）、`GET /projects/{id}/folders/tree`、`POST /projects/{id}/folders`、`GET/POST /projects/{id}/documents`（**流式上传**）、`GET /projects/{id}/trash`、`PUT/DELETE /folders/{fid}`、`GET/PUT /folders/{fid}/rule`、`GET/PUT /documents/{did}`、`PUT /documents/{did}/move`、`POST /documents/{did}/replace`、`DELETE /documents/{did}`、`POST /documents/{did}/restore`、`DELETE /documents/{did}/purge?confirm_name=`、`GET /documents/{did}/download|raw|render/html`、`GET/PUT /documents/{did}/content`、`GET /documents/{did}/versions`、`GET /documents/{did}/versions/{v}`、`GET /documents/{did}/versions/{v}/diff`、`POST /documents/{did}/versions/{v}/restore`、`GET/POST/PATCH/DELETE /documents/{did}/lock`（编辑锁 TTL 90s）<br>**分期里程碑**（`router_phase.py`）：`GET/POST /projects/{id}/phases`、`GET/PUT /phases/{pid}`、`POST /phases/{pid}/start|achieve|close|next`、`POST /phases/{pid}/tasks`、`GET /phases/{pid}/tasks`、`DELETE /phases/{pid}/tasks/{task_id}`、`GET /projects/{id}/tasks`、`POST /projects/{id}/tasks/link`<br>**模块文件**：`service.py`（`_capability()` 12 个能力名：`view/upload/download/edit/delete_doc/purge_doc/manage_member/invite/archive/settings/manage_phase/link_task`；`visible_filter()`）、`document_service.py`（`doc_kinds_payload/purge_trash/trim_all_versions`）、`phase_service.py`（`on_task_closed/on_task_phase_changed` 钩子、`recalc_all_phases`） |
| `applink` | `app_link` | `/app-links*` |
| `audit` | `audit_log`, `system_config`（含 `/system/preferences`）, **`sys_log`（运行日志，docs/25）** | `/audit-logs`, `/system/preferences`；写审计统一调用 `audit.service.record()`<br>**系统日志（docs/25 P3）**：`GET /system/logs?trace_id=&level=&keyword=&path=&from=&to=&page=`、`GET /system/logs/trace/{trace_id}`、`GET /system/logs/meta`（**静态子路径必须排在 `/audit-logs/{log_id}` 之外，本组用 `/system/logs` 前缀天然不冲突，但同组内 `meta`/`trace/*` 必须先于任何 `{id}`**）。页面 `sys.log`（`/system/logs`）**默认只授 admin**，操作码 `sys.log.read`（老码别名 `log:view`，**故意不挂别名映射**）。`trace_id` 支持**粘贴整段错误提示**（`service.extract_trace_id()` 抽 16 位 hex，抽不到 → 422 而非空列表）。每次查询写 `audit_log`（`action=system.log.query`） |
| `inspect` | `inspect_plan/inspect_job/inspect_snapshot/resource_daily_metric/resource_state_event` | `/inspect/*`, `/resources/{id}/timeline|series|partitions|check-now` |
| `alert` | `alert_rule_template/alert_rule/alert/alert_event/alert_event_batch/notify_log/sys_heartbeat` | `/alerts*`, `/alert-events/*`, `/alert-rules/*` |
| `notify` | `sys_notify_config`（渠道配置，模型在 `notify/channels.py`，已登记到 `base_import`）+ 复用 `notify_log` | `/notifications*`, `/system/notify-config` |
| `ops` | `ops_calendar/ops_holiday_import/ops_leave_request/ops_duty_shift/category_owner` | `/calendar*`, `/leaves*`, `/duty-shifts*`, `/directory*`, `/categories/{id}/owners`（值班**整天无班次**，无 `/duty-config`）<br>**公共函数**（供 alert 通知链）：`leave_service.is_on_leave(uid, at=None, db=None)`、`duty_service.on_duty_user_ids(day=None, db=None)`、`directory_service.owner_chain(resource_id, *, db=None, day=None)` |
| `importer` | `import_job` | `/imports*`（异步导入：台账 500MB / 节假日）<br>**按 `biz_type` 分派（`adapters.py`）**：`ImportAdapter` 协议（`biz_type` / `action_code` / `open` / `iter_rows` / `parse_row`）+ `ResourceAdapter`（仅转发 `resource_service`，行为零变化）+ `ADAPTERS` 注册表 + `register_adapter()` / `get_adapter()`。<br>`_run_claimed()` 只做调度（进度/取消/失败明细），解析交给适配器；`create_job` 白名单与鉴权码均由 `ADAPTERS` 驱动。**新增导入业务 = 注册一个适配器，禁止再在 `_run_claimed` 里写 `if biz_type == ...` 分支**；`worker/importer.py` 与 `importer/router.py` 不需要改。 |
| `ledger` | `ledger_delivery`（下发台账主表）+ `ledger_delivery_task`（1:N 关联表）、`ledger_tiansuan`（天算台账主表）+ `ledger_tiansuan_task`（1:N 关联表，仅挂「数据授权」`ops_auth` 任务）、`ledger_erratum`（勘误台账主表）+ `ledger_erratum_task`（1:N 关联表，仅挂「数据勘误」`ops_errata` 任务）——**由 `specs/` 各台账自带**，框架本身无表 | `/ledger/meta/{code}`（渲染元数据）、`/ledger/specs`（台账目录），以及**按 `SPECS` 逐台账自动生成**的 `/ledger/<code>` 全套接口（12 个：列表/详情/增改删/template/import/export/task-options/{id}/tasks/bulk-link）。<br>**台账平台化框架（docs/23a，S1+S2 已实施）**：`spec.py`（`FieldDef`/`LedgerSpec`/`TaskLinkSpec`，7 种可编辑 `kind` 封闭集，`link/multilink` 仅作派生列；**`FieldDef.readonly=True` 只读列**：如 `id`/`created_at`/`updated_at`，可展示/导出/排序/筛选但不进写 schema/表单/导入模板，`is_writable` 统一判断）、`schemas_base.py`（按 spec 动态生成入参模型，**强制 `extra="forbid"`**；`kind=date` 挂 `_date_truncator` **把带时分的入参截断为当日**，不报错；只读/派生列不进 schema）、`service_base.py`（通用 CRUD/筛选/排序/分页/序列化/审计，`coerce_value()` 是建改导入筛选**四入口唯一归一**，时间列一律 `local_day_start_utc()`；`serialize_many()` **自动补** `tasks/task_count/task_dead_count` 与 `{field}_on`：`date` 为业务自然日、`datetime` 为业务时区完整时间 `YYYY-MM-DD HH:mm:ss`）、`router_base.py`（`build_router()` 工厂，**静态路径恒定先于 `{id}`** + `verify_route_order()` 自检）、`excel.py`（spec 驱动导出；datetime 单元格转业务时区后去 tzinfo，Excel 不支持时区）、`import_adapter.py` / `import_service.py`（表头乱序匹配、缺必填列整份 422、逐行 savepoint、`parse_row` **只返回 `{ok,error}` 绝不抛异常**）、`task_link.py`（挂接上限取 `spec.task_link.limit`，**不做全局常量**）。`specs/__init__.py` 的 `SPECS` 登记台账；`ledger/router.py` 的 `_register_adapters()` 自动把 `SPECS` 批量注册进 `importer.ADAPTERS`（注册点必须在 router，放 `import_adapter.py` 顶部会循环导入）**⚠️ worker 进程不加载 router，必须自己补注册**：`app/worker/__main__.py` 的 `_register_import_adapters()` 会 `import app.modules.ledger.router` 触发模块级注册；漏了这一步时 api 提交导入返回 202、worker 却报「暂不支持的导入类型：ledger_delivery」，作业全部 failed（v1.0.14 踩过）。**新增任何"注册点在 router 模块级"的适配器都要同样检查 worker 侧。**。<br>**已装台账**：`ledger_delivery`（下发台账，docs/23，迁移 `0015`）；`ledger_tiansuan`（天算台账，迁移 `0022`，迁移 `0031` 将 涉及资源/备注 两列放宽为 LONGTEXT（spec `max_len=1_000_000`，MySQL LONGTEXT / SQLite TEXT）：字段 涉及单位/工作内容/涉及资源/资源数量/退回数量/申请时间/授权时间/状态(未开始/进行中/已完成)/申请人/审核人/备注，挂接上限 10、仅「数据授权」`ops_auth` 分类任务）；`ledger_erratum`（勘误台账，迁移 `0028`，迁移 `0029`/`0030` 将 JS/JZ/DZ 人员编号 + JZ/DZ 案件编号 5 列放宽为 TEXT（支持 1800+ 字符拼接数据，spec `max_len=16000`）：`id`/`city_name` 地市名称/`data_source` 数据来源/`erratum_cert_no` 勘误证件号码/JS·JZ·DZ 各 3~4 列（人员编号/案件编号/系统内姓名/证件号码）/`created_at` 创建时间/`updated_at` 更新时间，`id`/`created_at`/`updated_at` 为只读列；业务字段全可选、均 str 可筛选排序搜索；默认排序 `-created_at`；挂接上限 10、仅「数据勘误」`ops_errata` 分类任务）。<br>**前端**：唯一通用页 `web/src/views/ledger/LedgerPage.vue`（`props: { code }`，列/表单/筛选全部由 `GET /ledger/meta/{code}` 驱动）+ `LedgerFilterBar` / `LedgerFormDrawer`（`editableFields` 过滤派生列与**只读列**）/ `LedgerTaskPicker` / `LedgerImportDialog` + `api/ledger.ts`。**后续新增台账只需一行路由复用 `LedgerPage`，不要写包装组件**。 |
| `ledger_config` | `ledger_view_cfg`（台账级显示：`tab_name` 仅 Tab / `default_sort` 覆盖）+ `ledger_field_cfg`（内置字段覆盖：`label/visible/sort/sortable/filterable/searchable`）——迁移 `0026`（P1）；`ledger_custom_field`（自定义字段定义：`cf_*` key/label/kind/required/visible/sort/sortable/filterable/searchable/约束/choices_json/hint/default_value）+ `ledger_custom_value`（带类型值表：`ledger_code,row_id,field_key,val_str,val_int,val_dt`，唯一键 `ledger_code+row_id+field_key`，lookup/int/dt 索引）——迁移 `0027`（P2） | `/ledger/builtin/settings`（列表）、`/ledger/builtin/settings/{code}`（详情/保存显示配置）、`/ledger/builtin/settings/{code}/fields`（整体保存内置字段覆盖）、`.../fields/reset`（恢复内置默认）、`POST/`/`PUT/DELETE .../custom-fields[/{field_id}]`（自定义字段 CRUD，POST 201 / DELETE 有值 409 `LEDGER_CUSTOM_FIELD_HAS_DATA`）；读 `require_page("sys.ledger_setting")`、写 `require_action("sys.ledger_setting.builtin_write")`（`ledger_builtin:write`，默认仅 admin）；`audit target_type="ledger_builtin_cfg"`（action：view/fields/reset + `custom_field.create/update/delete`）。<br>**内置台账配置层（docs/33 P1 + P2）**：`ledger_config/resolver.py` 的 `ResolvedLedger` 是 spec + 配置的**生效视图**（鸭子类型兼容 `LedgerSpec`，`fields`=可见生效字段（内置+自定义）、`all_fields`=全部含隐藏、`custom_defs`=自定义定义映射、`config_fingerprint` 供 schema 缓存）；`build_resolved()` 纯函数、`resolve_spec(db, spec)` 每请求按 `ledger_code` 实时读配置表（无配置=spec 默认，`meta()==spec.meta()`）；`service.py` 校验不变量（V1 可见显示名唯一（含自定义）/ V2 隐藏字段三开关归零 / V3 text 不可筛选、派生列不可排序筛选 / V5 必填内置不可隐藏 / V6 默认排序只能引用可见可排序字段（含自定义）或 `BUILTIN_SORT_COLUMNS` / V7 自定义 kind 封闭集与约束、上限 30 / V8 必填启用前历史空值行数=0 / V9 有值不可删）并整体替换内置字段覆盖（与默认一致时不落行）；`service.py` 自定义字段 CRUD 还校验修改与存量数据冲突（choice 移除使用中选项、max_len 缩短、pattern 收紧、int 范围缩小）；`router.py` 8 个接口（写接口 `dict` Body + 手动 schema 校验，错误结构同 FastAPI 422）。<br>⚠️ **框架接入点**：`ledger/router.py::ledger_meta` 用 `resolved.meta()`；`router_base.py` 每请求 `resolve_spec` + `collect_filters(request, resolved)`（筛选参数不再启动固化）+ 写接口按当前 resolved 动态建 schema 后手动校验 + 导入/导出/模板传 resolved；`ledger_dynamic/query_service.py::tabs()` 宿主 Tab 标题取 `resolved.tab_name`；`import_adapter.py` 新增 `bind_db(db)`（`importer/service._run_claimed` 认领任务后调用可选钩子），`column_aliases()` 追加热改前的 spec label 作为导入兼容别名；`parse_row` 拆内置/自定义写入，`dedup_keys` 只取内置字段；`service_base.py` 提供 `split_custom_payload` / `write_custom_values` / `load_custom_values` / `delete_custom_values`（序列化批量一次加载、审计快照含自定义值、删行级联清值）；筛选 `EXISTS` 子查询（值参数化、时间业务日半开区间）、排序相关标量子查询 + NULL 恒排最后、keyword 自定义 searchable 列 `val_str LIKE`。<br>**前端**：`LedgerSettingView.vue` 顶部模式切换（动态台账默认 / 内置台账）+ `views/system/components/BuiltinLedgerSetting.vue`（左树内置台账、显示设置、字段设置表（内置行内编辑 / 自定义只读摘要 + 编辑删除）、自定义字段新增/编辑弹窗；`canBuiltinWrite = auth.has('ledger_builtin:write') || isAdmin`）+ `api/ledgerBuiltin.ts`（与 `api/ledgerDynamic.ts` 分文件）。<br>**不做**：运行时 DDL、把动态台账（docs/31）并入、给动态台账补写能力；需物理索引/去重键/归一/脱敏/派生列/任务挂接的字段必须写回 spec 骨架（docs/23a §16.3）。 |
| `ledger_dynamic` | `ledger_dynamic_def`（台账定义，含 `host_ledger_code`）+ `ledger_dynamic_col`（列映射）——迁移 `0021` | `/ledger/dynamic/settings*`（配置端：列表 / 详情 / 新建 / 更新 / 删除 / `verify` 试跑 / `hosts`）+ **每个宿主 base 下** `/ledger/{base}/tabs`、`/ledger/{base}/dynamic/{code}/rows`、`/ledger/{base}/dynamic/{code}/export`<br>**动态台账（docs/31：管理员配一条只读 SQL → 变成某个已有台账页面里的一个 Tab）**：<br>🔴 **它不是"又一张台账"，绝不进 `ledger.spec.SPECS`**：无物理表、无导入/编辑/删除、无菜单、无页面码；塞进 SPECS 会凭空多出一整套 CRUD 接口与菜单项（D1/D3）。<br>⚠️ **可见性完全继承宿主台账页面**：`host_ledger_code` 的值域是 `REGISTRY` 里的 `LedgerSpec.code`（**不是一张表、不能做外键**），查看端鉴权用 `require_page(host.page_key)`、导出用宿主的 `<spec>:export`；路径里的 `{base}` 决定鉴权常量，`code` 再校验 `def.host_ledger_code == 当前宿主`，不匹配一律 404（不暴露存在性）。<br>⚠️ **只读硬承诺**：保存与执行都过 `adapters.base.assert_readonly_sql()`（P0 已补 CTE 放行 / 函数黑名单 / `/*!` / 引号包裹），只允许 `SELECT` / `WITH` 开头（**不认 SHOW/DESC**）；值一律驱动参数化，列名只从白名单 `alias` 取并 `quote_ident`。<br>⚠️ **两处口径钉死**：`visible=0` 的列 `filter_mode` 必须 `none`（否则出现"看不见的筛选条件"，422 `DYNAMIC_LEDGER_HIDDEN_FILTER`）；`like` 只能配在 `str` 列。行数上限：列表生效 `min(max_rows, 5000)`、导出 `min(max_rows, 10000)`（**不复用** `ledger.EXPORT_MAX_ROWS=50000`）。<br>⚠️ 数据源被引用时**删除拦截** 409 `DATASOURCE_IN_USE_BY_LEDGER`（无物理外键，服务层查）。<br>⚠️ 路由顺序：`/settings/verify` 必须早于 `/settings/{def_id}`；宿主 base 下的 `/tabs` 必须**先于** `build_router(spec)` 的 `/{row_id}` 注册，否则 `GET /ledger/delivery/tabs` 被当 int 解析 → 422。<br>**前端**：配置页 `views/system/LedgerSettingView.vue`（`/system/ledger-settings`：左树按宿主分组 + 基本信息 / 查询语句与试跑 / 列映射三卡片，**未试跑不许保存**）；查看端**不新增路由**，动态台账是既有台账页里的 Tab：`views/ledger/LedgerPage.vue` 只做 Tab 容器（`?tab=` 同步、`/tabs` 失败只降级附加功能），内置台账原内容原样在 `components/LedgerBuiltinPane.vue`，动态 Tab 是 `components/DynamicLedgerTable.vue`（只读：查询/重置/刷新/导出，列与筛选全由 `/tabs` 下发）；查看端接口在 `api/ledgerTabs.ts`（**与配置端 `api/ledgerDynamic.ts` 分文件**，防业务页 import 到写方法）。<br>**模块文件**：`models.py` / `schemas.py`（全部 `extra="forbid"`）/ `constants.py`（kind 6 种封闭集、上限、编码规则）/ `config_service.py`（定义 CRUD + 列整体替换 + 校验 + 审计 `target_type="ledger_dynamic"`）；`query_service.py`（`_build_final_sql` 唯一拼 LIMIT / 参数化筛选 / 半开日期区间 / LIKE 转义 / 错误分类 / 试跑永不 500）/ `export_service.py`（6 kind 写格，`str`·`bool` 强制 `number_format='@'`，`datetime` **不换算时区**）/ `router_settings.py`（7 接口）/ `router_host.py`（`build_host_router(spec)`）。<br>**查询硬约束**：`COUNT(*)` 只在 `with_total=true` 时执行、失败降级 `count_skipped`；`LIMIT` 参数一律 `min(page_size, effective_max_rows)`，导出一律 `min(max_rows, 10000)` 且超限 422 **不静默截断**。**导出选中（与下发台账 `ids` 对齐）**：动态台账无主键，前端用当前筛选+排序结果里的 **0 起全局行号** `(page-1)*page_size + 行下标` 定位（`rowOrdinal` WeakMap，翻页/排序/筛选/切 Tab 清空已选），`GET .../export?picked=0,3,7` → `query_service.parse_picked()`（非负整数逗号列表，非法 422 `VALIDATION_ERROR`）→ `export_data(picked=...)` 仍只走 `_build_final_sql`（`LIMIT=max(picked)+1`，源码扫描调用点数量不变），按序号取行；`picked` 最大行号 ≥ 导出生效上限 → 422 `DYNAMIC_LEDGER_EXPORT_TOO_LARGE`，结果集不足（数据已变）→ 422 `DYNAMIC_LEDGER_SELECTION_STALE`（`detail.missing`），前端提示刷新重选。 |
| `task` | `task/task_alert/task_version/task_member/task_edit_lock/task_edit_log/task_comment/task_activity/task_share/task_progress/**task_subtask**/**task_problem_review**/**task_category**`（旧 `task_template` 已删除）；**三方对接（docs/34，迁移 `0032_task_tms`）**：`task` 新增 `tms_task_id/tms_seq_no/tms_origin/tms_sync_state/tms_status/tms_progress_percent/tms_synced_at/tms_sync_hash/tms_snapshot/tms_sync_error/tms_received_date`、`task_progress` 新增 `source/tms_ref/tms_author/tms_percent`，新表 `task_tms_sync_log`（业务同步日志兼 outbox）/`task_tms_user_map`（本地用户↔TMS 显示名）/`task_tms_api_log`（接口调用日志，90 天清理） | `/tasks*`（含 `/tasks/recognize-image`、`/tasks/from-image`、`/tasks/flow-meta`、`/tasks/ai-draft`）, `/shares/{id}`, `/public/shares/*`；**TMS 对接（`tms_router.py`，必须注册在 `task.router` 之前：`/tasks/tms/meta`、`/tasks/tms/sync` 为静态路径）**：`GET/PUT /system/tms-config`、`POST /system/tms-config/test|sync-now`、`GET/PUT /system/tms-config/user-maps`、`POST .../user-maps/verify`、`GET /system/tms-config/logs`、`GET /tasks/tms/meta`、`POST /tasks/tms/sync`、`POST /tasks/{id}/tms/sync`、`GET /system/tms-api-logs[/meta|/{id}]`；系统设置新增「工作任务」Tab（`sys.tms` / `tms:config` 仅 admin）；`task:tms_sync` 默认授 admin+leader+operator；`POST /tasks` 支持 `sync_to_tms` 勾选；本地处理记录/开始/提交/确认/打回/挂起/恢复/重开/停止/撤销经 outbox 自动汇报到 TMS `/openapi/progress`（确认完成只发 98% 不传 statusAfter）<br>**任务分类（docs/22，第 10 轮）**：`GET/POST /task-categories`、`GET/PUT/PATCH/DELETE /task-categories/{id}`、`GET /task-categories/{id}/render`、`POST /task-categories/{id}/reset`、`GET /task-categories/stats`、`POST /task-categories/ai-draft`（**静态子路径 `stats`/`ai-draft` 必须排在 `/{id}` 之前**）；`POST /tasks/ai-draft`（建单弹窗一句话起稿，**必须排在 `/tasks/{id}` 之前**）；`POST /tasks/{id}/category`（变更分类，权限 `task.meta_edit`）；列表支持 `?category_id=`、`?category_type=ops|project`（**旧参数 `?category=` 已不再受理，传了也忽略，见 §5.21**）<br>**运维流程 8 个动作**：`POST /tasks/{id}/receive|assign|start|submit|confirm|reject|reopen|cancel`，另加 `POST /tasks/{id}/progress`（补记）、`PATCH /tasks/{id}/problem`（改问题描述+附件）、`GET /tasks/{id}/flow`、`GET /tasks/{id}/progress`；**实施步骤（docs/19）**：`GET/POST /tasks/{id}/subtasks`、`POST /tasks/{id}/subtasks/ai-split`、`PATCH/DELETE /tasks/{id}/subtasks/{sid}`；**AI 评审问题描述（docs/19 §3.7.1）**：`POST /tasks/{id}/problem-ai/review/start|answer|apply`、`DELETE /tasks/{id}/problem-ai/review/{sid}`<br>**模块文件**：`service.py`（`OPS_TRANSITIONS` 7 态 / `LEGACY_TRANSITIONS` 旧 6 态 / `_ACTION_BY_PAIR` / `build_flow()` / `list_progress()`）、`flow.py`（`flow_receive/assign/start/submit/confirm/reject/reopen/cancel/add_progress`）、`problem_review.py`（AI 评审：`start/answer/apply/cancel`）、**`map_service.py`（任务导图：`build_map()` / `can_see_all_tasks()`，只读聚合不写库）**<br>**任务导图（docs/21）**：`GET /tasks/map?scope=mine|all&range=active|month|quarter|custom&start=&end=&task_type=all|ops|project&leaf_limit=30&max_tasks=500`（**必须排在 `/tasks/{task_id}` 之前**）；返回五层树（`type:→cat:→prio:→status:→task:`）+ `kpi` + 两种截断标记 |
| `ai` | `ai_call_log` | `/system/ai-config`（GET/PUT/`POST test`）、`/system/ai-logs`（含 `/stats`、`/scenes`、`/{id}` 详情）、**`/system/ai-prompts`（docs/26：GET 列表/`{key}` 详情、PUT 保存、`POST {key}/reset`、`POST /reset-all`）**、`/tasks/{id}/ai/*`；提示词见 `prompt_registry.py`（**占位符是 `${var}`**，值存 `system_config` 的 `prompt.<key>`，**空文本=恢复默认**；界面在「AI 配置 → 提示词」tab） |
| `file` | `file_object` | `/files*` |
| `report` | `report` + **`report_item`**（明细）+ **`report_job`**（批次/进度）+ **`report_template`**（正文模板 & 提示词）+ **`report_version`**（编辑版本） | `/reports*`（**docs/27 报告中心改版：只有「个人周报」，月报已下线**）<br>**生成（异步）**：`POST /reports` → **202 只入队**（20x 语义变了，前端必须处理 202）、`POST /reports/{id}/regenerate`（再次入队，queued 复用 / running 记 `rerun_requested`）<br>**列表/详情**：`GET /reports?scope=mine|all&week=&status=&sort=`、`GET /reports/{id}`（含 `items`/`sections`/`permissions`）、`DELETE /reports/{id}`<br>**编辑**：`PUT /reports/{id}/content`（乐观锁 `base_edited_at`）、`POST /reports/{id}/reset-content`、`GET /reports/{id}/versions`、`GET/POST /reports/{id}/versions/{v}[/restore]`<br>**复制/导出**：`GET /reports/{id}/plain`（**纯文本**，不含页脚）、`POST /reports/plain`（编辑态用，**不落库**）、`GET /reports/{id}/export?format=md|html|txt`<br>**进度**：`GET /reports/jobs?status=active`、`GET /reports/jobs/{id}`、`POST /reports/jobs/{id}/retry-failed`、`POST /reports/jobs`（管理员补派）、`GET /reports/schedule`（人人可读的"下次何时生成/生成哪一周"）、`GET /reports/preview/stats`<br>**系统管理·周报模板**：`GET/PUT /system/report-template`、`POST .../preview`、`POST .../reset`、`GET .../history`、`GET/PUT /system/report-template/config`、`POST .../config/preview`（**只算不存**）<br>**⚠️ 全部静态子路径必须定义在 `/reports/{report_id}` 之前**（`schedule`/`jobs`/`plain`/`preview`）<br>**模块文件**：`service.py`（生成编排 `generate_one()` / 序列化 / 权限 / 编辑 / 导出）、`item_service.py`（**个人周报口径** `collect_my_week_tasks()` + 完成工作表）、`queue_service.py`（批次/认领/进度/重试）、`config_service.py`（**唯一时间口径**）、`dispatch.py`（scheduler 到点派发）、`period_label.py`（中文周次）、`template_service.py`（模板解析/校验/渲染）、`ai_summary.py`（**只写「本周工作总结」一段**）、`render_text.py`（Markdown→纯文本）、`access.py`（可见性）、`schedule_view.py`（设置序列化）、`placeholders.py`（占位常量） |
| `dashboard` | `board/board_widget` | `/boards*`, `/home/*`（**`GET /home/board`** 为工作台重设计聚合：任务 KPI + 状态漏斗 + 专项进展 + 预警摘要 + 辅助区 + 团队负载，实现在 `dashboard/home_view.py`，**分块失败只降级该块**）<br>**任务看板（docs/24，第 16 轮）**：`GET /boards/task-board?scope=team|mine&range=week|month|quarter|custom&start=&end=&category_id=&project_id=&priority=&member_id=` —— 管理视角「谁在干什么/谁超期/完成多少」，实现在 `dashboard/task_board.py`（KPI + 承办人矩阵 + 决策人矩阵 + 无主清单 + 明细，四块各自降级）；**页面 `board.task`（`/board/task`）默认只授 admin + leader**；人员归属口径见 §1「任务看板与人员归属口径（C 口径）」 |
| `backup` | `sys_backup_job`（队列 + 结果一张表，迁移 `0020`） | `/system/backups*`：`POST`（**202 只入队**）、`GET` 列表、`GET/{id}`、`GET/{id}/download`、`DELETE/{id}`、`GET /meta`、`GET/PUT /schedule`（**`meta`/`schedule` 必须排在 `/{id}` 之前**）<br>**数据安全备份（docs/29）**：`worker/backup_jobs.py` 线程 + `scheduler` 到点入队，`cli backup --wait` 供升级脚本调用。<br>⚠️ **为什么必须做**：`deploy/backup.sh` 历史注释写明"数据库由 DBA 备份体系负责"，`upgrade.sh` 调它做"升级前备份"**从未备份过数据库**。<br>⚠️ **密码红线**：`mysqldump` 密码**只能走 `MYSQL_PWD` 环境变量**，`--password=` 会被 `ps aux` 读到（`test_backup_dumper.py` 有断言）。<br>⚠️ **一致性**：`--single-transaction`（全 InnoDB 实测，不锁表）+ `--no-tablespaces`（非 root 无 PROCESS 权限）。<br>🔴 **`--set-gtid-purged=OFF` 必须按客户端类型条件追加（v1.0.16 线上故障）**：该参数只有 **MySQL 官方客户端**认，而镜像装的 `default-mysql-client` 在 Debian 上是 **MariaDB 客户端**，固定传入会报 `mysqldump: unknown variable 'set-gtid-purged=OFF'` 导致**备份 100% 失败**。现由 `dumper.detect_client_flavor()` 跑 `mysqldump --version` 探测（含 `MariaDB` 即 mariadb），**仅官方客户端时追加**；探测失败一律按 mariadb 降级（少个参数可以，备份挂掉不行）。Dockerfile 注释里"Mariadb 也支持"的旧说法是错的，已更正。`test_backup_dumper.py::TestClientFlavor` 守回归。<br>🔴 **`resolve_path` 必须显式拒绝反斜杠**：Linux 上 `Path("..\\x.sql.gz").name` 原样返回，比较校验会"通过"，但到 Windows 就是路径穿越。现改为白名单校验（禁 `\\ / :` 与 `..`）。<br>⚠️ **先写 `.part` 再改名**：worker 中途被杀不能留下可下载的半截 dump。<br>⚠️ **保留策略两条硬保护**：最新一份成功备份、最新的升级前备份（`trigger_source='upgrade'`）**永不删**；只留 1 份会被每次新备份覆盖掉唯一那次底。<br>⚠️ **定时默认关闭**（升级后不凭空占磁盘）；`dom` 上限 **28**（29/30/31 在 2 月永不触发）；**首次开启不补跑历史空窗**；时间口径唯一在 `config_service.next_run_at()` / `due_window()`。<br>⚠️ **api 镜像必须装 `default-mysql-client`**（原本只有 curl/tzdata），否则备份报「找不到 mysqldump」。 |

> 新增模块：在 `app/modules/<name>/` 实现 4 件套 → 在 `app/modules/registry.py` 注册 → 在 `app/db/base_import.py` 的 `_MODELS` 登记 → 写 Alembic 迁移 → **更新本文件**。

---

## 4. 公共能力（不要重复实现）

### 4.0 三条前端强制约定（2026-12-06 新增，违反会导致功能残缺）

> 背景：本轮发现三类系统性问题——① 图片识别建任务多图布局拥挤；② ABC 更新模式、P1P2P3 优先级等术语在界面上没有任何解释，新用户看不懂；③ 工作台 KPI 卡片因内容行数不同而高低不齐；④ **新增权限点没有进入角色权限配置**（前端另写了一份权限目录，与后端大面积不一致）。

| # | 约定 | 做法 |
|---|------|------|
| **F1 术语必须自解释** | 界面上出现**字母/代码/缩写**（`A/B/C` 更新模式、`auto/exact/estimate` 计数策略、`SELF/TEAM/ALL`、`NO_UPDATE` 等）时，**必须同时给出中文名称 + 一句话说明**，不得只显示代号（任务优先级已统一展示为「高/中/低」+ 说明，见 `TASK_PRIORITY_*`；预警级别仍保留 `P1/P2/P3`） | 术语元数据统一放 `web/src/utils/constants.ts`（如 `UPDATE_MODES[].detail`、`TASK_PRIORITY_OPTIONS[].help`、`SEVERITY_OPTIONS[].help`、`COUNT_STRATEGIES[].help`）；下拉用 `.opt-row/.opt-help` 双列，表单项用 `.term-hint`；**新增任何代号枚举必须在这里同时补中文与说明** |
| **F2 卡片必须对齐** | 同一排的卡片（KPI 卡、指标卡、统计卡）**内容行数不同也必须等高、文字基线对齐** | 复用 `.kpi-card` / `StatCard.vue` 的等高样式（已内置 `height:100% + space-between + 最小行高`）；容器加 `align-items: stretch`；**不要自己另写一套卡片**。<br>⚠️ **`.card + .card { margin-top:16px }` 会命中网格里的同类兄弟**——同在 `.grid` 里的第 2 张卡被多推 16px，表现为「高度一样但顶边错开」（工作台实拍：「最新预警」top=338 / 「我的待办任务」top=354）。已用 `.grid > .card + .card { margin-top: 0 }` 清零，**网格间距一律靠 `.grid{gap}`**，不要再在网格卡片上加外边距 |
| **F3 新增页面/权限必须进权限体系** | **任何新增页面、菜单、按钮级功能，都必须同时定义权限点并接入角色权限矩阵**，否则"配不了权限" | ① 后端 `app/modules/user/permissions_def.py` 的 `PERMISSIONS` 加权限点（**必须带 `group`**）；② 加入 `ROLE_MATRIX` 对应角色；③ 路由 `meta.perm` / 菜单 `perm` 用同一 code；④ 前端**不得硬编码权限目录**——权限矩阵从 `GET /roles/permissions` 拉取（`groupPermissions()` 分组渲染）。⑤ `tests/test_permission_catalog.py` 会校验"每个权限点都有分组且接口能返回"，新增权限点漏了会红 |
| **F4 工作台权重：任务主、预警辅** | 工作台（`views/workbench/WorkbenchView.vue`）是**运维任务的主战场**：任务订单永远第一屏、第一权重，**预警只做摘要** | 版面自上而下固定为 ① 任务 KPI 六宫格 → ② 左 2/3 待办任务大表 + 右 1/3 **预警摘要窄栏**（只给 3 个数字 + 7 天趋势小图，**不得拉预警明细列表**）→ ③ 新看板（任务状态漏斗 / 专项进展）→ ④ 资源·巡检·值班小卡 → ⑤ 人员负载（仅团队口径）。<br>**数据一律来自 `GET /home/board` 一次请求**（任务表另走 `/tasks` 取其列表字段），**禁止在前端拼口径**；新增块必须先在 `dashboard/home_view.py` 里做，并保证**单块失败只降级该块、接口仍 200**（工作台白屏=用户第一印象崩）。口径复用 `my_tasks_clause/scope_clause/progress_of_task/derive_status`，不要另写一套。 |
| **F5 子组件渲染的卡片必须自己声明等高** | 父组件 `.grid > .card { height:100% }` **管不到子组件根节点**（scoped 样式+组件边界） | 凡是"组件根节点就是 `.card`"的看板（`TaskFunnelBoard.vue` / `ProjectProgressBoard.vue` 等），**必须在子组件自己的 `<style scoped>` 里写 `display:flex; flex-direction:column; height:100%`**，否则同排两卡一高一矮（本轮实测 316 vs 429）。<br>同理：**骨架屏不能直接作为 `.grid` 的子元素**与真实卡片并列（会多占一格把真卡片挤到下一行），必须包在卡片槽位里（`<div v-else class="card"><el-skeleton/></div>`）。验证方法：`getBoundingClientRect().height` 两卡差值必须为 0。 |
| **F6 前端权限引用一律写「权限码」，禁止写 action key** | `v-has-perm` / `auth.has()` **只做权限码字符串比对**（没有 action key → code 的映射），写错就恒为 false，表现为「配了权限但不显示按钮」 | 后端三层模型里 **action key**（`require_action("proj.create")` 用）与**权限码**（`ActionDef.code = "project:create"`，角色授权与 `/auth/me` 下发的就是它）是**两套字符串**。前端只能写**权限码**：`v-has-perm="'project:create'"`、`auth.has('task:meta_edit')`。<br>**事故（2026-12-10，运维人员看不到「新增专项」按钮）**：`ProjectListView.vue` 三处按钮写成 `v-has-perm="'proj.create'"`（action key），而管理员在「权限配置」勾「新建专项」存的是 `project:create` → 前端查不到、按钮被移除；**后端 `require_action("proj.create")` 反而放行**，于是「接口能建、界面没入口」。同批还查出 `GlobalBoardView` 写 `board:global:edit`（应为 `board:global_edit`）、`BoardView` 写已废弃的 `board:personal`（应为 `board:create|layout|delete`）、`TaskDetailView` 写 `task.meta_edit`（应为 `task:meta_edit`，即「变更分类→转为专项」入口）。<br>守回归：`tests/test_access_catalog.py::TestFrontendButtonPermCodes` 扫描**整个 `web/src`** 的 `v-has-perm` 与 `auth.has()`，写出任何非权限码字符串（含 action key）直接红。新增按钮时先查 `permission_def.ACTIONS` 里该操作的 `code`。 |

### 4.1 后端 `app/core/`

| 文件 | 能力 |
|------|------|
| `config.py` | `settings`（全部配置项集中定义；`database_url` 属性） |
| `dbguard.py` | **库名白名单守卫**：`assert_owned_database(name, operation=)` / `is_owned_database(name)` / `FORBIDDEN_DBS`。**执行任何 DDL/迁移前必须校验目标库**（§2.1.1 事故后强制） |
| `errors.py` | `AppError / not_found / forbidden / unauthorized / validation_error / conflict / not_implemented`；全局 handler 输出 `{code,message,detail,trace_id}` |
| `security.py` | bcrypt 密码、JWT（access/refresh）、Fernet 凭据加解密、分享 token、`mask_secret/sha256_text` |
| `permissions.py` | `CurrentUser`、`get_current_user`、`require_perm`、`require_admin`、数据范围 `apply_resource_scope / visible_resource_ids_subquery / team_user_ids`（SELF/TEAM/ALL） |
| `pagination.py` | `parse_page / apply_sort / make_page`；列表统一返回 `{items,total,page,page_size,pages}` |
| `timeutil.py` | 全系统 UTC 存储、`as_iso()` 输出 ISO8601 Z、`today_local()` 按北京时间算自然日 |
| `storage.py` | `get_store()`（Local / S3-MinIO 同接口：put/get/exists/delete/presigned_url）、`validate_upload`、**`put_stream(fp,...)` / `open_stream(key)`（流式，禁止整体读入内存）** |
| `cache.py` | Redis 优先、自动降级进程内 TTL；`get_json/set_json/delete/incr_window` |
| `captcha.py` | 图形验证码：`issue()`（零依赖 SVG 点阵渲染，**不引 Pillow/字体**）、`to_data_uri()`、`consume()`（一次性、常量时间比较）、**`consume_reason()`（区分 `MISSING/EXPIRED/MISMATCH`，供登录接口给出准确提示）**；答案只存 sha256 |
| `textdiff.py` | 编辑记录用：`diff_stats/unified_diff/make_summary` |
| `ids.py` | 业务单号 `ALT-20261204-0001 / TSK-...` |
| `logging.py` | JSON/明文日志 + `trace_id_var`；**`_file_handler()`（P2：`WatchedFileHandler` 写 `LOG_DIR/app.log`，路径由 compose 按容器注入，禁写死）**；**`_db_handler()`（P3：`DBLogHandler` 挂 root logger，只收 WARNING+；**worker 进程默认不挂**，用 `_is_worker_process()`（按 `sys.argv` 判 `app.worker`）区分）；`db_handler_status()` 供 `/system/logs/meta` 回显"为什么没写进表"** |
| `log_db.py` | **运行日志落库（docs/25 P3）**：`redact()`（密码/token/Bearer/连接串/手机/邮箱/身份证，**Handler 里统一做，不靠调用方自觉**）、`DBLogHandler`（独立 session、异常全吞、`_disable()` 熔断）。**表不存在/库连不上属结构性错误 → 一次即永久禁用**（否则 pytest 每个用例刷一大段 SQL）；`emit()` 的 **`_record_to_row` 也必须在 try 内**（`getMessage()` 格式化失败会变成"打日志导致业务失败"） |
| `modules/ai/prompt_registry.py` | **AI 提示词注册表（docs/26）**：`PROMPT_SPECS`（10 段，唯一登记处）+ `get_prompt(db, key, vars)` + `set_prompt/reset_prompt/reset_all_prompts` + `render_prompt`。**占位符语法是 `${var}` 不是 `{}`**——提示词里有大量 JSON 输出示例（`{"steps": ...}`），`str.format()` 在 10 段里 7 段 KeyError；渲染用 `Template.safe_substitute`，**未知变量原样保留不抛异常**。值存 `system_config` 的 `prompt.<key>`，**空文本 = 删除覆盖 = 回到出厂默认** |
| `modules/ai/image_recognize.py` | 图片识别建任务：`recognize()`（Vision 调用 + 容错归一 + 降级 `needs_manual`）、`generate_content()`、`build_task_content()`（定式正文渲染） |
| `dbtypes.py` | `PK_TYPE`：主键类型（MySQL `BIGINT` / SQLite `INTEGER`），**所有模型主键统一用 `PkMixin`，不要直接写 `BigInteger` 主键**（否则 SQLite 单测不自增） |

### 4.2 前端骨架

- `api/http.ts`：`get/post/put/del`，自动带 token、401 跳登录、统一错误 toast；`PageResult<T>`
- `stores/auth.ts`：token / me / permissions / isAdmin / dataScope
- `router/index.ts`：**只有路由**（每个业务路由带 `meta.page_key`，守卫用 `auth.hasPage()`；**不再有 `menuTree` 常量、不再用 `meta.perm`**）；菜单来自 `stores/menu.ts` 的 `GET /nav/menu`；**使用 hash 路由（`createWebHashHistory`，URL 形如 `/#/workbench`）**——菜单跳转只切 hash 不整页刷新，内网 Nginx 无需 history fallback；分享链接为 `{APP_BASE_URL}/#/s/{token}`
- `utils/format.ts`（fmtTime/fromNow/fmtNumber/fmtCompact/pct）、`utils/constants.ts`（资源状态/预警类型/任务状态等枚举与 `labelOf/typeOf`）
- 组件：`PageContainer/StateTag/EmptyState/DeltaNumber/RelativeTime/EChart/MarkdownView/DiffView/BoardShell/GridBoard/WidgetCard/WidgetRenderer/AddWidgetDialog/ConfigFieldForm`
  + **任务流程图相关**（docs/18）：`components/task/TaskFlowChart.vue`（**纯展示**，不内置业务判定）、`TaskOpsDetail.vue`（运维任务详情）、`TaskProgressList.vue`（处理记录时间线）、`AddProgressDialog.vue`（补记/提交/打回共用）
  + **实施步骤**（docs/19）：`components/task/TaskSubtaskPanel.vue`（AI 拆解 / 增删改 / 指派 / 状态·备注·附件）、`components/task/TaskProblemCard.vue`（问题描述可编辑 + 附件 + **AI 评审入口/已澄清徽标**）、`components/task/TaskProblemReview.vue`（**AI 评审澄清问答弹窗**）、`components/common/AuthImage.vue`（**带鉴权的图片预览**，禁止直接用 `<img src=/api/v1/files/N>`）
- `api/http.ts` 提供 `get/post/put/patch/del`（`patch` 用于元信息与实施步骤的局部更新）
- `api/board.ts` / `api/applink.ts`：看板（board/widget/types/query/home）与外部系统跳转的类型化封装；看板查询返回结构：`kpi{items}` / `line{x_axis,series}` / `bar{categories,series}` / `pie{data}` / `table{columns,rows}` / `grid{cells}` / `heatmap{heatmap,calendar,max}`
- 设计令牌 `styles/tokens.scss`：主色 `#2F6BFF`、背景 `#F5F7FA`、卡片圆角 8、正文 13px；状态语义色（正常绿/预警橙/严重红/未知灰）

---

## 5. 关键业务规则（改代码前必读）

- **工作任务对接三方 TMS（docs/34，迁移 `0032_task_tms`）**：系统设置「工作任务」Tab 第一个控件是 **「开启三方」总开关 `enabled`**（默认关）——关闭时任务列表/详情/新建弹窗的三方同步入口**一律不渲染**（`/tasks/tms/meta` 的 `enabled=false` 门控 + 详情 `tms.enabled/can_push=false`），`/tasks/tms/sync` 与 `/tasks/{id}/tms/sync` 返回 422 `TMS_DISABLED`，worker 不拉取不投递（pending 保留）；配置编辑与测试连接不受限，关闭时建单仍成功但不入队。本地动作只写 `task_tms_sync_log(pending)` outbox（同事务），提交后异步投递（`kick_deliver_async`）+ worker `tms_sync` 兜底重试；TMS 硬限制：`save` 不能改 `status/progressPercent`、`progress` 不能置完成/取消（确认完成只发 98% 不传 statusAfter，TMS 内人工确认）、`reporterName` 必须存在否则省略、`blockReason` ≥5 字、同日同内容 40902 视为幂等成功。用户名称映射 `task_tms_user_map`（映射优先 → 本地 `display_name` 唯一回退；`strict_user_check` 用最近采样名单校验，缺失点名字报错）；大类默认「本地分类名 == TMS 大类名」**精确同名**匹配（`category_map` 仅覆盖项），紧急程度默认 `高→紧急优先 / 中→每日盯办 / 低→重要任务`（`常规排期` 入站也落 P3）。拉取按 receivedDate 回溯窗口 + `tms_snapshot` 三向合并（`conflict_policy: local_first/remote_first/skip`）；`tms_origin='pull'` 仅本地字段变化后才回推（防循环）。秘钥 `encrypt_secret` 存 `system_config.task.tms.config.secret_enc`，GET 只回 `mask_secret`，PUT 掩码（含 `***`/`••`）或空值不改写；接口调用日志 `task_tms_api_log` 脱敏（secret→`***`、请求头不入库），`/system/tms-api-logs*` 权限 `sys.log.read` 或 `tms.config` 二选一（前端 `log:view || tms:config`），关闭总开关仍可查历史

1. **数据范围强制在服务端**：资源/预警/任务/看板统计一律经 `apply_resource_scope` 等过滤，禁止信任前端传参。
2. **巡检只读且限量**：适配器使用只读会话 + `statement_timeout` + 每数据源并发信号量；大表默认估算计数（`count_strategy=auto`）。
   - **绝不写数据源（硬承诺）**：所有发往源库的 SQL 必须过 `app/adapters/base.py:assert_readonly_sql()`（首关键字 SELECT/SHOW/DESC **或只读 CTE（`WITH`）**、禁 `;`、禁写/DDL/`INTO OUTFILE|DUMPFILE`/`FOR UPDATE`/`SET SESSION` 等关键字、**禁写副作用函数**、**禁 MySQL 可执行注释 `/*!`**；先剔除字面量与注释再判定），`probe()` 组装出的业务 SQL 在执行前会再校验一遍（只读会话设置语句在 `_execute` 内部、不经该闸门）；`dialect_json.templates` 模板覆盖同样受限（占位符白名单 `{table}{table_full}{schema}{col}{raw_col}{count_expr}`）；数据源配置项 `readonly`（默认 1）决定会话是否强制只读，**但只影响会话、绝不影响闸门**：关闭只读账号也照样过 `assert_readonly_sql()`。**任何新增方言或执行入口都必须调用该闸门**，回归用例 `tests/test_adapter_readonly.py`。
     - **v1.13（docs/31 P0，动态台账的前置硬依赖）补齐 4 类"闸门本身的结构性缺口"**，改的是**全局语义**（巡检适配器、`datasource.test_connection`、动态台账共用），不是某个调用方的私有策略：
       - **T1 CTE 放行**：`WITH t AS (SELECT 1) SELECT * FROM t` 曾被首关键字规则**误杀**（用户已拍板动态台账必须支持 CTE）。现按**括号深度**判"顶层查询主干"（`_top_level_tokens()`——不能用正则数 SELECT，CTE 体内部的 SELECT 也是 SELECT），顶层出现第二个 SELECT 只允许跟在 `UNION/INTERSECT/EXCEPT [ALL|DISTINCT]` 之后；`WITH ... DELETE/INSERT/UPDATE` 仍拦（关键字黑名单 + 结构校验双保险）。
       - **T2 写副作用函数黑名单**（`_UNSAFE_SQL_FUNCS`）：`nextval/setval/pg_terminate_backend/pg_cancel_backend/pg_reload_conf/pg_rotate_logfile/pg_read_file/pg_read_binary_file/pg_ls_dir/pg_sleep/lo_import/lo_export/lo_unlink/dblink*/load_file/benchmark/sleep` 是**函数名**，原关键字清单覆盖不到，曾整类漏网。
       - **T2' 引号包裹函数名**：`SELECT "nextval"('s')`（PG，`_sql_for_check` 把 `"nextval"` 当字符串剔除）、`` SELECT `nextval`('s') ``（反引号隔断 `nextval\s*\(`）曾绕过 → 改**两阶段扫描**（`_assert_no_unsafe_function()` 先只剔注释与**单引号**字面量，保留 `"`/反引号跑函数黑名单，再按原逻辑剔双引号跑关键字黑名单）。**反向约束**：`SELECT "delete" FROM t`（列名）必须放行。
       - **T5 MySQL 可执行注释**：`/*!50000 UPDATE t SET a=1*/` 整条时剔完注释 `body` 为空、旧实现 `if not body: return` **直接放行**，源库却会执行注释内的 UPDATE/OUTFILE → 现在 `_sql_for_check()` **剔注释之前**就抛 `AdapterError`；"空 body 静默放行"收紧为**仅当原文全为空白**（`-- 只有注释` 现在也拒绝）。
       - 回归：`tests/test_adapter_readonly.py` 已是"攻击用例库"（31 条必须放行 / 64 条必须拦截，含 docs/31 §4.2 全部实测绕过样本 + `search_path`/`sleep_seconds`/`'nextval('` 等反向金丝雀）。**改这里必须跑该文件全量 + 巡检相关用例**；`tests/test_importer_adapters.py` 不受影响（导入走 openpyxl 不走 SQL 闸门）。
3. **更新模式 A/B/C**：A 只记最近更新时间；B 记每日增量；C 记每次增量 + 全表量 + 轨迹 + 分区差异。
4. **预警口径 = 同比**：`ratio = 本期/上期`，`<=deviation_factor_low` 骤降 / `>=deviation_factor_high` 激增，且绝对变化 `>= min_abs_rows`；上期缺失/为 0 回退滚动基线；学习期不告警；同源同类同日只保留一条 open（`dedup_key`）。
5. **任务分两类**（docs/18 §3）：`task.task_type` = `ops`（运维任务）/ `project`（专项任务）。
   **⚠️ v1.17 起两类任务流程完全统一**（迁移 `0014_unify_task_flow`）：
   - **共用同一张 `task` 表**、**同一套 7 态闭环**（见 §5.18），详情页都用 `TaskOpsDetail`（问题描述 + 实施步骤 + 处理记录）；
   - `task_type` 只保留**语义归属**含义（算不算专项、走哪个分类模板），**不再影响流程**；
   - 专项任务额外显示「所属专项」（`project_id`），其余与运维任务一致；
   - 实施步骤 / AI 评审 / 问题描述编辑**两类任务都支持**（旧 `NOT_OPS_TASK` 闸门已全部移除）；
   - **`project_id` 与 `task_type` 正交**：两类任务都可挂专项（旧 `PROJECT_TASK_TYPE` 422 已放开）；
   - 旧状态常量 `open/in_progress/pending/draft` **已废弃**：历史数据由迁移映射为
     `open/draft → pending_receive`、`in_progress/pending → processing`；建单/流转若传旧值会**自动映射**，不要新增对旧状态的判断。
6. **分享免登录但受限**：token 只存 sha256；默认 7 天、脱敏、水印、禁下载；可口令、可撤销；`/api/v1/public/shares/*` 不返回任何内部数据源地址。
7. **AI 必须可降级**：`AI_ENABLED=false` 或接口失败时，用 Jinja2 模板 + 事实字段生成初稿（`degraded=true`），不得阻塞业务。
   - **Provider 字段口径**：`ai.config.provider` 取值 `openai / deepseek / azure / ollama`，只影响 URL 与鉴权头，协议一律 OpenAI 兼容；旧值 `openai_compat` / `custom_http` 由 `provider.normalize_provider()` 自动归一为 `openai`（前端下拉以后端 `provider_options` 为准，不要另写一套码值）。
   - **温度只有一处口径**：`ai.config.temperature`（0~2）。业务调用 `call_ai(..., temperature=None)` 一律沿用配置值，**禁止在 service/识别代码里写死 0.1/0.3**；只有确实需要固定低温度的场景才显式传值。
   - **最大输出长度**：`ai.config.max_tokens`，上限 **256M tokens**（`provider.MAX_MAX_TOKENS`），AI 配置页支持 `32K` / `1M` 输入（1024 进制，`AiView.vue` 的 `parseTokensInput`）。
   - **保存后必须清熔断**：`PUT /system/ai-config` 改动 enabled/base_url/api_key 后调用 `clear_caches()`，否则改了配置仍按旧的熔断状态降级。
   - **调用审计**：`ai_call_log` 记 prompt（剥内联图片 base64、截断 2 万字符）/response（截断 1.2 万）/duration_ms/temperature/max_tokens/user_name；token 优先取响应 `usage`，缺失时按字符估算并置 `tokens_estimated`。列表接口只返回 `*_preview`，全文走 `GET /system/ai-logs/{id}`。
8. **外部系统只做跳转**：`app_link.url` 是管理员配置的固定地址，仅允许 http/https，**不做任何参数替换、不内嵌 iframe**。
9. **不使用 HTTPS**：Nginx 只监听 80；页面资源全部本地化（禁止引外部 CDN）。
10. **图片识别建任务**：`POST /tasks/recognize-image`（图片→结构化信息，不落库）→ 前端表单可人工修正 → `POST /tasks/from-image` 落库。识别走 OpenAI 兼容 Vision（`profiles.image_recognize` 可单独指定模型）；**AI 不可用时返回空表单并提示手工填写，绝不编造聊天内容**；`ai_polish` 失败降级为 `build_task_content` 模板渲染；原图挂到任务并在正文追加「问题反馈截图」。
11. **告警合并（防刷屏）**：`alert_event_batch`（数据源 + 类别 + 时间窗）→ `alert`（单资源）。**同一批次窗口内只通知一次**，后到的预警只挂批次不再通知；`CHECK_FAILED` 默认不合并。列表默认按事件折叠（docs/06 §4.0）。
12. **通知接收人 = 动态四层链**：资源级负责人(primary→secondary) → 分类 A 角 → 分类 B 角 → 当天值班人 → 组长/管理员；每层跳过**休假中**与**禁用**账号；解析结果快照到 `alert.notify_targets`，详情页必须显示"通知谁 + 命中哪层 + 为什么"（docs/06 §5.2）。
13. **日历是判定输入，不只是展示**：节假日按条目 `effect`（skip/degrade/none）处理；**未更新判定用"有效时长"**（扣除假期与维护窗口，`effective_hours()`）；月结日按 `threshold_factor` 放宽波动阈值；假期后生成「假期异常汇总」（docs/06 §6 / docs/17）。
14. **采集频率分档，且与期望更新间隔分离**：档位 `high/standard/normal/daily` 映射 cron（`system_config: collect.tiers`），三层优先级 = 资源级 cron > 资源档位 > 分类默认档；**采集频率 ≠ 期望更新间隔**，两者独立配置（docs/05 §5.1/§5.2）。
15. **大文件上传必须流式**：图片/截图 ≤20MB、台账导入 ≤500MB；**禁止整体读进内存**（`put(data: bytes)` 与 `list(ws.iter_rows())` 都要改），导入走**异步任务**（`import_job` + 轮询进度），**全局并发 1**；Nginx `client_max_body_size` 必须 ≥510m（docs/10 §14、docs/13 §4.1）。
16. **试运行模式**：全局"只记录不通知"开关，开启期间预警照常记录但**全渠道静默**，顶栏常驻黄色横幅；只能手动关闭，关闭不补发（docs/06 §9）。
17. **请假审批口径**（docs/17 §4.3）：**不能代他人请假**（`user_id` 必须等于本人，否则 403）。
    - **免审直接生效**：**组长**与**系统管理员**提交即 `approved`、`approver_id` 记本人、不进任何人的「待我审核」——否则会出现无人可审的挂起单。
    - **普通组员**提交 → `pending` → 本组组长（或管理员）审批。
    - **自审**：管理员 / 本组组长**可以**审自己的单（`_may_self_review()`，防挂起）；**普通组员不能自审**（403，防越权）。
    - 组长身份用 `leave_service.user_is_leader_of(db, user_id, org_id)`（org.leader_id 判定），**不要用角色码判断**（角色可改、组织归属才是审批链依据）。
    - 非 `pending` 状态再审核 → **409**，不会静默成功。
    - 审批通知链接必须是 `/ops/leaves?leave_id={id}`（列表页 + 自动定位）；**写成 `/ops/leaves/{id}` 会 404**（前端无该详情路由）。
    - **附件上传必须带 `biz_type`/`biz_id`**（`file.can_read` 的唯一依据）：文件不挂任务时，
      非上传者一律 403「无权访问该文件」。子任务附件曾漏传 → **被指派人打不开附件**（v1.18 修复，
      `TaskSubtaskPanel.vue` 两处上传都补了 `{ biz_type: 'task', biz_id: taskId }`）。
      新增任何附件上传入口都要照此办理。
    - **存量数据修复脚本**（v1.18）：`python -m app.cli fix-subtask-files [--dry-run] [--file-ids=1,2]`
      或 `python3 scripts/fix_subtask_file_scope.py`；生产环境用 `deploy/fix-subtask-files.sh [--apply]`。
      按 `task_subtask.file_ids` 回填 `biz_type='task'` + `biz_id=task_id`，**只改为 NULL 的行**、幂等、
      `--dry-run` 不写库。回归 `tests/test_fix_subtask_files.py`（16 例）。
    - **`file.can_read` 不再盲信 `biz_id`（v1.19，事故：负责人下载子任务附件 403）**：
      早期只 `db.get(Task, biz_id)` 查一条任务，于是 `biz_id` 只要是 NULL 或**子任务 id**，
      负责人就永远读不到，而**上传者本人走 `uploaded_by` 短路一切正常** → 只有"别人下载"才暴露。
      现在统一经 `file/service._owning_task_ids()` 解析真实归属：① `biz_id` 是真实任务 → 用它；
      ② `biz_id` 是子任务 id → 换算成子任务的 `task_id`；③ 仍解析不出来 → **反查 `task_subtask.file_ids`
      与 `task_progress.file_ids` 里谁引用了这个文件**（存量 NULL 数据的唯一补救）。解析不出归属的仍 **403**，不许静默放开。
      反查在 **Python 侧**做（`JSON_CONTAINS` 在 SQLite 测试库不存在，`file_ids` 是 `SQLAlchemy JSON` 列；
      `task_progress` 先用 `CAST(... AS VARCHAR) LIKE` 粗筛再精确比对）。
      ⚠️ 因此"同一个 id 既可当任务又可当子任务"时按真实归属判定，不要退回到 `db.get(Task, biz_id)` 的写法。
    - **处理记录 / 流转动作附件必须在写入时认领归属（v1.20，事故：子任务被指派人预览任务附件 403）**：
      `AddProgressDialog`（添加处理记录/提交完成/停止任务/打回/重开/撤销/挂起/恢复等）与「派发任务」弹窗
      上传时不带 `biz_type/biz_id`，后端若只把 `file_id` 写进 `task_progress.file_ids`，除上传者与管理员外
      所有任务可见人（含子任务被指派实施人）预览/下载 `/files/{id}/raw|render/html` 一律 403。
      **规则**：所有写 `TaskProgress(file_ids=...)` 的入口必须调用 `_attach_file_to_task(db, fid, task_id, user_id)`
      把文件挂成 `biz_type='task', biz_id=task_id`（当前：`flow._write_progress`、
      `subtasks._write_subtask_change`、`subtasks.create_subtask`；`create_task` / `update_problem` 本已如此）。
      历史数据无需迁移：`_owning_task_ids` 反查 `task_progress.file_ids` 兜底放行。
      回归 `tests/test_file_subtask_access.py`（处理记录/派发/新建步骤/建单问题描述四类附件的被指派人 200、无关用户 403、存量 NULL 归属兼容）；
      **新增任何写入 `TaskProgress.file_ids` / `TaskSubtask.file_ids` 的代码都要照此认领归属。**

18. **运维任务 7 态状态机**（docs/18 §4；权威定义 `task/service.py` 的 `OPS_ACTIONS` / `OPS_TRANSITIONS` / `_ACTION_BY_PAIR`，实现 `task/flow.py`）：
    `pending_receive → received → assigned → processing → resolved → closed`；打回 `resolved → processing`（`rejected_count+1`）；重开 `closed → processing`（保留计数）；撤销 `pending_receive → closed`（**仅创建人**）。
    - **关键约束（差距 G5）**：`pending_receive` / `received` **不允许**直接跳 `resolved`/`closed`（除创建人撤销）。`pending_receive → closed` 的动作只能是 `cancel`，**不是** `confirm`——动作推断只认 `_ACTION_BY_PAIR`，不要按目标状态猜。
    - **确认人 = 接收人（D1）**：`confirm`/`reject` 只允许**接收人本人 / 组长 / 管理员**；**处理人不能确认自己提交的结果**（403）。这是闭环底线，不要放宽。
    - **谁创建谁负责（D5）**：建单默认 `receive_by_self=true` → `received` 且 `received_by=created_by`；不勾选 → `pending_receive`（代录待认领）；同时 `assignee_id` 指向自己 → 直接 `processing`，指向他人 → `assigned`（处理人自动加协作者并收派发通知）。**ops 与 project（专项任务）两类建单统一按此口径**；新建专项任务弹窗同样展示「由我负责处理 / 指派处理人」（仅显式传 `status` 的老调用方保留状态映射结果）。
    - **运维任务必填**：`reporter_name`（反馈人，可三方人员自由输入，无账号也能走完全流程）、`due_at`（默认当日 23:59）；更新任务**禁止把 `due_at` 置空**（历史空值保持为空，界面显示「未设置」）。
    - **建单表单字段口径（v1.5 / docs/22 §5.2）**：建单**第 1 步是「任务分类」（必填，两级级联）**，**不再有「任务类型」radio**——所选分类的一级就是 `task_type`。
      **只采集** 任务分类 / 标题 / 优先级 / 提出人 / 截止日期 / 问题描述 / 问题描述附件 / 由我负责 / 指派处理人 / 关联资源 / 协作者。
      **不再采集 `reporter_org`（提出人所属）与 `reporter_contact`（联系方式）**——字段保留（预警转任务会填 `reporter_org`、历史数据有值），前端不展示不提交。
    - **截止日期是日期粒度**：界面 `el-date-picker type="date"`（`YYYY-MM-DD`，默认今天），提交时前端把日期补成**当日 23:59:59（本地时区）**的 ISO 传给后端；列表/详情统一按 `YYYY-MM-DD` 显示（`fmtDate`）。不要在界面上再露出时分。
    - **表单字段顺序按填资料逻辑**：任务分类 → 标题 → 优先级 →（提出人 → 截止日期）→ 问题描述 → 问题描述附件 →（由我负责 → 指派处理人）→ 关联资源 → 协作者。改表单时不要打乱这个"哪类事 → 什么事/多急 → 谁报的/什么时候要 → 具体什么问题 → 我怎么跟进"的顺序。
    - **每个动作的固定副作用**（少一个都算 bug）：校验状态（非法 → 409 `INVALID_TRANSITION` + `{action,from,to,allowed}`）→ 校验权限（403）→ 写 `task_progress` → 写 `task_activity` → 发通知 → 写审计。
    - **`_notify` 必须用 `send_inapp`**：历史上写错过（导入 `notify_inapp` 不存在、`ImportError` 被静默吞掉 → 全部任务通知从未发出），失败一律 `logger.warning`；`tests/test_task_notify.py` 守回归。
    - **兜底提醒（D6）**：`resolved` 且 `submitted_at < now-N天` 且 `reminder_sent_at IS NULL` → worker `task_reminder` 通知组长+管理员，只发一次，**不改变状态、不自动关闭**；阈值 `system_config: task.confirm_reminder_days`（默认 7）；试运行下静默但仍写 `reminder_sent_at`（防结束后集中轰炸）。
    - **报告口径（§16.3，docs/27 起改为个人周报）**：`report.item_service.collect_my_week_tasks()` 取**本人本周真的动过手**的任务
      （本周闭环/提交 ∪ 本人有 `task_progress` ∪ 本人动过实施步骤，**且** 与他相关）；「本周完成工作」只列**有结果**的（已完成/已停止/已撤销/已提交待确认）。
      旧的团队口径 `_stats_tasks()` 已随 v1 service 下线；**时间边界统一由 `period_bounds_utc()`（北京时间自然日）给出**，不能自己 UTC 加减。
      「跨期关闭要算本期完成」这条业务回归由 `tests/test_report_task_scope.py` 守住（主体换成个人周报，断言不放宽）。
    - **流程图判定全在后端**（`build_flow()`）：超时/跳过/当前步/合并帧都由后端算，前端 `TaskFlowChart.vue` 只渲染，禁止前端自行推断业务规则。
    - **流程图布局铁律（最终方案）**：每个步骤是 **flex 竖排两段**——① `.node-row`（固定 14px 高）只放圆点和向右的连线；② `.body`（`padding-top: 6px`）放**全部文字**，即"**节点在上、文字在节点正下方**"。
      **连线必须绝对定位在 `.node-row` 内部**（`top:50%; left:12px; right:0`），**绝不能做成横跨整个 `.step` 的绝对定位**——那样线会压到 `.label`/`.actor` 上（踩过两次：先是 `top:9px` 穿字，后是 grid 两列让节点与文字同排）。
      改动前先确认：连线所在的容器高度 ≤14px，且文字容器是它的**兄弟节点**。
19. **运维任务实施步骤（子任务，docs/19，迁移 `0006_task_subtask`）**：
    - 表 `task_subtask`（`task_id/title/detail/assignee_id/status/sort/source/created_by/finished_at`）；状态 `todo/doing/done/canceled`。
    - **子任务「全部做完」不会自动关闭主任务**——仍必须走 `提交完成 → 确认完成`（D1 闭环底线不能被绕过）。**只允许「派发 / 开始处理」两类前向推进**（见下方 v1.2 的 `_auto_advance_main`），**不允许**子任务 done → 主任务 resolved/closed。
    - **指派必须联动**（`subtasks._assign_side_effects`）：把处理人**加入主任务 `task_member`**（否则他看不到主任务）+ 写 `task_progress` + 发通知。批量指派只发**一条**通知。
    - **AI 拆解必须可降级**：`POST /tasks/{id}/subtasks/ai-split` 调 AI（`biz_type=task_subtask_split`，场景「步骤拆解」）；AI 不可用/解析失败时走 `_rule_split()`（识别显式动作 + 合并确认 + 标准闭环，3~8 步），返回 `degraded=true`，**绝不报错阻塞**。
    - **AI 拆解默认继承主任务实施人（v1.12）**：未显式传 `assignee_id/assignee_ids` 时，若主任务已派发（`task.assignee_id` 有值），拆出的步骤**默认指派给该实施人**（`assignee_inherited=true`），走与手工指派相同的副作用（加协作者 + 处理记录「按任务实施人指派给 X」+ 通知）。主任务未派发则保持不指派。显式传指派优先。`replace` 重拆同样继承。
    - `replace=true` 只清理「未开工且未指派」的 todo，已开工的保留。
    - 权限：**增删改指派 = 接收人/组长/管理员**；**只改状态**额外允许该步骤处理人本人。未接收（`pending_receive`）不允许拆步骤（422）；`project` 任务没有步骤（409）。
    - 上限 20 步；路由 `/subtasks/ai-split` 必须排在 `/subtasks/{sid}` 之前。
    - **详情「刷新」必须有反馈（本轮踩坑）**：用户**主动**点刷新时——① 按钮进入 loading；② 成功 toast「已刷新（时间）」；③ **失败必须报错，不能静默吞掉**。`loadTask(silent=true)` 只用于**后台轮询/操作后自动刷新**，不能用于用户主动刷新（否则点了毫无反应，看起来像"按钮不生效"）。
    - **子组件的本地状态必须 watch props 同步**：`TaskSubtaskPanel` 用本地 `ref` 缓存 `initialItems/initialStats`，父组件刷新后必须靠 `watch` 回灌；**否则点刷新看不到别人新增/修改的步骤**。
    - **子任务变更要 touch 主任务 `updated_at`**：`subtasks._touch_task()` 保证增删改指派后主任务更新时间变化，否则详情页「已刷新（时间）」时间不变，用户以为没刷新到。
    - **总体进度（v1.1，字段 `progress_info`）**：`compute_progress()` 统一口径——提出 0 / 接收 10 / 派发 20 / 处理中 `40 + 子任务完成率×40`（无子任务固定 40，封顶 80）/ 待确认 90 / 关闭 100。**必须单调不减**（拆分不倒退，有测试守）。**字段名不能叫 `progress`**——那是「处理记录时间线」的既有字段，混用会把时间线覆盖成进度对象。
    - **列表进度要批量算**：`_subtask_stats_map()` 一次查完所有任务的子任务状态，禁止在 `serialize_brief` 里逐行查（N+1）。
    - **问题描述可编辑 + 附件（v1.1）**：`PATCH /tasks/{id}/problem`，权限=接收人/组长/管理员；附件复用 `file_object(biz_type=task)`，`remove_file_ids` **只解绑不删文件**；每次修改写一条 `task_progress` 留痕。
    - **子任务备注与附件（v1.1）**：`task_subtask.note` / `file_ids`（≤10）；`file_ids` 是**整体覆盖**语义（传 `[]` 清空）。
    - **子任务自动推进主任务（v1.2 / 需求 3）**：`_auto_advance_main()` —— 子任务**被指派** → 主任务 `received→assigned`（并设 `assignee_id`）；子任务进入 `doing` → `received/assigned→processing`。`pending_receive` 不接管；`processing/resolved/closed` 不倒退。副作用与手工动作一致（progress 标【自动流转】+ activity + 审计 + 通知）。
    - **附件必须前端鉴权下载（v1.2 踩坑）**：`/api/v1/files/{id}` 需要 Bearer token，**禁止**把该 URL 直接写进 `<a href>` / `<img :src>` / `preview-src-list`（浏览器不带 token → 401 → 拦截器跳登录，用户看到"登录已过期"）。统一用 `api/http.ts:downloadFile()`（blob 下载）与 `components/common/AuthImage.vue`（blob 预览）。
    - **子任务权限三档（v1.2）**：**该步骤处理人本人**可改**状态/备注/附件**；接收人/组长/管理员可改全部；结构性字段（标题/说明/改派/排序）**始终只给管理者**。`_can_manage_subtasks` 里判定组长时**不能用 `assignee_id` 命中**（那会把处理人误判成组长）。
    - **详情页排版为单列纵向流（v1.2）**：`.stack` 而非左右双列——双列时"问题描述长/子任务多"会造成一侧长、另一侧大片空白。新增区块直接往后插，不要再拆回左右列。
    - **状态徽标 7 态配色（v1.2）**：`TaskStatusTag` 必须覆盖 `pending_receive/received/assigned/processing/resolved/closed`（橙红→琥珀→天蓝→主蓝→紫→绿），漏了会落到灰色兜底、列表看不出阶段。
    - **名字映射要包含接收人/处理人**：`serialize_brief` 的 `user_name_map` 必须带上 `received_by`/`assignee_id`，否则详情页「实施人」显示为空。
    - **任务列表合并（v1.3）**：菜单只有「任务列表」（`/task/list`），**默认 `mine=true`**（我创建/接收/处理/负责/参与并集）；组长/管理员可切 `scope=all`。`/task/mine`、`/task/all` 保留**重定向**（旧链接不能失效）。
    - **任务列表默认范围按入口区分（v1.12）**：**管理员从菜单裸进 `/task/list` 默认「全部任务」**（系统维护者要看全量），**组长仍默认「与我有关」**（日常跟进自己组里的单）。`/task/mine` 重定向必须带上 `scope=mine`——否则管理员从工作台点「我的待办」会看到全量任务，入口语义被吃掉。URL 显式带 `scope` 时以 URL 为准（刷新/分享链接一致）。
    - **列表默认状态 = 未闭环 + `resolved`**：`resolved`（待确认）也是待办，默认必须显示。
    - **工作台待办口径（v1.3 踩坑）**：工作台 `/tasks` 请求的状态**必须用前端 `TASK_ACTIVE_STATUSES`**，与后端 `TASK_STATUS_ACTIVE` 同口径。曾写成 `open,in_progress,pending`（专项旧 6 态）→ 运维任务恒为 0 条 → 「我的待办任务」永远空。`tests/test_workbench_todo.py` 守回归（含「KPI 条数 == 列表条数」）。
    - **操作确认框（v1.3）**：会改状态/发通知的动作（接收、接收并处理、开始处理、派发、确认完成）**必须先 `ElMessageBox.confirm`**。走弹窗填说明的动作（提交完成/打回/撤销/重开）不重复确认。
    - **列表不显示「关联资源」列**（v1.3），信息在详情页看。
    - **多实施人（v1.4 / 迁移 `0008`）**：`task_subtask.assignee_ids` 是**权威字段**，`assignee_id` 只存第一个（兼容旧口径），**必须双写**（`_set_assignees`）。名字映射要按 `_assignee_ids_of()` 收集全部实施人，只收 `assignee_id` 会显示 `#1`。
    - **主任务实施人自动汇总（v1.4）**：`_sync_main_assignees()` 取所有子任务实施人的第一个写进 `task.assignee_id`；已有人工派发值且仍在名单里则保留。**子任务增/改人/删后都要调用**。
    - **打回退回处理人（v2.6，取代 v1.4 的"退回接收人"）**：`flow_reject` 后 `assignee_id = _reject_target_id()`——
      **优先取最近一条 `ACT_SUBMIT` 处理记录的 `actor_id`（实际提交人）**；无 submit 记录时降级为原 `assignee_id` + `logger.warning`；
      再兜底为操作人本人。**绝不用 `received_by`**（那是接收人/负责人），`received_by` 全程不被改动。
      理由：v1.4 曾写成 `assignee_id = int(row.received_by)`，导致「负责人确认时打回 → 任务回到负责人 → 又要重新分派」的绕圈，
      而"打回"的语义是"我不认可你交上来的结果"，责任应回到**交结果的人**。
      **已完成子任务同步退回**：`done → doing` 并清 `finished_at`（`todo`/`doing`/`canceled` 不动，
      `canceled` 不复活；标题/备注/附件/实施人保留）。不同步会出现「主任务被打回 accepted 但步骤全打勾、进度仍 80%」的矛盾。
      通知发给**打回后的处理人** + 接收人 + 打回前处理人，理由必填。`tests/test_task_reject_target.py`（13 例）守回归。
    - **AI 拆分绝不改问题描述（v1.4）**：`split_into_subtasks` 只读 `content_md`，**不写回**；有回归用例守。**注意区分"真改"和"显示串了"**（v1.6 踩坑）：详情页 `problemText` 一度写成"先取首条 `process` 处理记录、没有再回退 `content_md`"，而 AI 拆分/编辑描述都会写入 process 记录 → 问题描述**显示成那条记录的内容**（DB 没变），用户看到的就是"AI 拆分把描述改了"。**铁律：问题描述只认 `task.content_md`**，只有它为空时才回退处理记录。
    - **列表「最近进展」要批量查询（v1.4）**：`_last_progress_map()` 一次查完（`ORDER BY id DESC` 后按任务分组），禁止逐行查。图片附件**在线查看**、其他格式**下载**，都走鉴权方案。
    - **细粒度权限（v1.5）**：① **点完成（提交）**只允许「首/末子任务实施人 + 负责人 + 被指派人 + 组长/管理员」（`flow._may_submit`）；② **确认/打回只有负责人**（+组长/管理员兜底），**处理人/实施人永远不可**——`_may_confirm` 必须**显式排除 `assignee_id`**，**不能用 `_can_manage` 兜底**（那会因"是任务处理人"命中组长口径，是历史漏洞）；③ 子任务实施人**只能改自己被指派的那条**（`_assignee_ids_of(row)` 判定），但可自由加**备注/附件**。`tests/test_task_taskflow_perms.py`（15 例）守回归。
    - **AI 评审问题描述（v1.7 / 迁移 `0009`，docs/19 §3.7.1）**：入口在「问题描述」卡片右上角，**可选**。
      ① **不改变流程**——不推进 7 态、不发通知、不动子任务，唯一副作用是并入时写一条 `task_progress`；
      ② **AI 判定清晰即完成**，不做「未评审禁止 AI 拆解/提交」的联动，`problem_review_status=completed` 只是徽标；
      ③ **仅 `POST .../review/apply` 写 `content_md`**，问答只落 `task_problem_review.turns`，原文存 `original_text`；
      ④ **没有 AI 就不提供功能**：`AI_ENABLED=false`/调用失败/返回不可解析 → `503 AI_UNAVAILABLE`（`start` 失败**不建会话**；`answer` 先落库用户回答再调 AI，失败不丢答案），`call_ai(fallback=None)`，**绝不用规则编造问题**；
      ⑤ 每轮 ≤3 问、最多 **6 轮**（首轮由 `start` 发起、之后最多 5 次 `answer`；`turn>=6` 由后端强制 done，不采信模型自述）；`start` **幂等**（已有 active 会话直接恢复，不重复调 AI）；
      ⑥ 权限与 `update_problem` 同口径；`project` → 409；路由 `/review/start|answer|apply` 必须排在 `/review/{session_id}` 之前；
      ⑦ 详情返回 `review{status,applied_at,can_review,can_review_reason,session}`，**入口可用性由后端判定**。
      ⑧ **事务口径（踩坑）**：`answer` **先 `db.commit()` 落用户回答再调 AI**——AI 失败若整轮回滚会丢掉用户刚填的答案；`apply` 必须 `status=done` 且有 summary，否则把原文原样写回还标「已完成」（`REVIEW_NOT_DONE` 409）。
      ⑨ **不得阻塞事件循环**：这两个接口用同步 Session + 最长约 3 分钟的 AI 调用，路由必须经 `run_in_threadpool`（`_review_start_sync` / `_review_answer_sync`），否则全站请求会被一起卡住。
      ⑩ `start(force=True)` 必须把旧 active 会话置 `canceled`，保证每任务最多 1 条 active。
    - **建单附件（v1.8）**：建单表单的「问题截图」已改为「**问题描述附件**」——不限图片（截图/日志/明细都可），**上限 10 个**（`MAX_TASK_ATTACHMENTS`，与详情页附件同口径）；处理记录里的截图仍是 5 张（`_assert_files_attachable(limit=...)` 按场景区分）。**详情接口的附件必须返回 `is_image`**，前端靠它决定「在线预览」还是「下载」。
    - **下载文件名优先级（v1.10）**：`downloadFile()` 解析 `Content-Disposition` 必须 **`filename*=` 优先、`filename=` 兜底**（与浏览器一致）。历史正则 `/filename\*?=/` 里的 `\*?` 可省，会先命中 ASCII 兜底名 → 下载到 `__.txt`、与界面显示的中文名对不上。**且界面已知文件名时要直接用它**（`filename || filenameFrom(...)`）——用户要求"不要改变附件下载时的文件名称"，显示什么就下载成什么。
    - **下载响应头必须支持中文名（v1.9 踩坑）**：`Content-Disposition` 只能是 latin-1，直接写 `filename="测试.txt"` 会让 Starlette 抛 `UnicodeEncodeError` → **500**，表现为"下载附件报错"，**文件名带中文就必挂**。必须用 `file/router._content_disposition()`（RFC 6266/5987：`filename=` ASCII 兜底 + `filename*=UTF-8''<urlencoded>`）。`tests/test_file_download.py` 守回归。
    - **附件目录属主（v1.11 生产踩坑）**：容器以 **uid 10001 非 root** 运行（`Dockerfile.api`），附件目录是**宿主卷** `./data/files:/app/data/files`。install 若以 root 执行，目录属 root:root → 容器内写入被拒 → **上传附件 500**。`install.sh` / `upgrade.sh` 必须 `chown -R 10001:10001 data/files logs`；`LocalFileStore` 的 `put/put_stream` 把 `PermissionError` 转成 `STORAGE_PERMISSION_DENIED`（带修复命令），**不要裸抛 OSError**——裸抛只会在日志里留一行 traceback，现场看不出是权限问题。
    - **上传后缩略图不能直连（v1.8 踩坑）**：建单页曾经用 `<el-image :src="/api/v1/files/N">` 显示刚上传的截图 → 该接口要 Bearer token、`<img>` 不带 → **401**，用户看到的就是「上传图片失败」（其实已经上传成功）。一律用 `AuthImage`（blob 预览）与 `downloadFile()`（下载）。
    - **详情基本信息字段（v1.5）**：提出人 / 提出时间 / **责任人**（=接收人，负责最终确认）/ **接收时间** / **实施人**（=被派发的 `assignee_id`，未派发显示「未派发」）/ **实际完成时间**（已闭环取 `confirmed_at`；待确认显示 `submitted_at` 并标「待确认」）/ 截止日期 / 打回次数 / 来源 / 关联资源 / 关联预警。**不展示联系方式**（`reporter_contact`）。

20. **专项中心（docs/20，第 8 轮，迁移 `0012_project_center` → `0012a_project_docs` → `0012b_project_phase`）**：
    - **专项只能归档、不能删除（硬约束）**：`DELETE /projects/{id}` 保留路由但返回 **410 `PROJECT_ARCHIVE_ONLY`**，
      归档/恢复走 `POST /projects/{id}/archive|restore`（留痕 `archived_at/by/note`）。**前端不得出现任何"删除专项"入口**。
      文档层才有"删除"概念，且是**回收站**（软删 30 天，`DOC_TRASH_DAYS`），彻底删除需 `confirm_name` 与文件名完全一致。
    - **期限两态**：`duration_type = ongoing`（长期，`end_at` 必须为空）/ `fixed`（有期限，`end_at` 必填，否则 422 `DURATION_MISMATCH`）。
      到期后 `status=expired`（**读取时惰性派生 + worker 每日固化**，两处口径都以 `local_date_of/today_local` 为准），
      到期/归档后**写能力全部收回**（只读可下载），负责人仍可续期/归档。
    - **两条可见性线，绝不能混**（用户决策 D2）：① **文档/资料 = 全体 active 成员可见可下载**；
      ② **任务 = 只看自己参与的**（创建/接收/处理/负责人/协作者）。**因此 `task/service.scope_clause()` 与 `can_view()` 一行不改**——
      专项归属**不**带来任务可见性；专项详情「任务」tab 对非参与成员**必须显示"任务只对参与人可见"+ 跳文档库**，不能显示成"还没有任务"。
      里程碑进度/达成通知**只给聚合数字**（`task_total/task_done/progress`），**绝不带任务标题/处理人**（否则等于绕过可见性）。
    - **授权由管理员在「权限配置」授予，代码不改 `ROLE_DEFAULT_CODES`**（用户决策 D1）：新增的 10 个 `proj.*` 操作码
      **默认没有任何内置角色持有**——上线后必须由管理员勾选，否则**所有成员上传文档都会 403**。
      代码的责任只有：① 把新权限点声明进 `PAGES/ACTIONS`（漏了管理员就勾不到，F3）；② 按钮绑到正确的码；③ 业务层 `_capability` 双闸门照常。
    - **双闸门在专项里是三层**：`require_action("proj.doc.upload")`（角色能不能上传）+ `_capability()`（这个人对这个专项能不能上传）
      + `_capability` 还会按 `status` 砍掉写能力。**前端一律用后端返回的 `capabilities[]`（12 个能力名）显隐按钮，不要自己判断 status**。
    - **文件类型三档唯一事实来源是后端** `GET /projects/doc-kinds`：前端**禁止硬编码扩展名**，按
      `binary_only → kind_order(editable/preview/legacy) → 兜底 binary` 判定；`kinds.binary` 恒为空数组（它是兜底档不是枚举）。
      **含宏容器（`docm/xlsm/pptm/dotm/xltm/potm`）硬性归 `binary`，只下载绝不在线渲染**；`pptx/odt/ods/odp` 目前也只下载。
    - **docx 走服务端渲染（第 9 轮修正）**：`RENDER["docx"] = "server_html"`（原来写 `client_mammoth`，
      但**前端从未接入 mammoth**→ 等于没人处理，用户实测"Word 不能预览"）。
      实现 `document_service.render_docx()`：**零依赖**，只用标准库 `zipfile` + `xml.etree.ElementTree`
      解析 `word/document.xml`（**不引 `python-docx`/`lxml`**——会多两个 wheel 含 C 扩展，破坏离线交付面）。
      支持：h1~h6 标题（宽松匹配 `Heading1`/`标题 2`/纯数字）、粗/斜/下划线、表格（首行 thead、`gridSpan`→colspan）、
      内联图片 base64（单图 ≤5MB / 总量 ≤20MB，**svg/emf/wmf 跳过**）、有序/无序列表、3000 块截断。
      **安全**：所有文本与属性值 `html.escape(quote=True)`，标签全部自拼，**绝不透传原始 XML**；
      **不输出 `href`/`on*`/`<script>`**。损坏/超 20MB → `supported=false`（**绝不 500**），前端降级下载。
      `xlsx/csv` 的 openpyxl 分支保持不变，`render_html()` 按 ext 分派。
      **⚠️ 能力边界（v2，2026-12-10 用户实测反馈，见 docs/20a §3.2）**：这套渲染器是"**内容级**"的，
      **`styles.xml` 整张忽略** → 没有字体字号颜色、没有分页/页眉页脚、没有 `numbering.xml` 编号规则。
      **目标方向（P2，尚未实施）**：前端 `docx-preview@0.4.x` 做"样式/分页模式"，**服务端渲染器保留为降级路径**（"内容模式"），
      `RENDER["docx"]` 届时改为 `client_docx` 并升 `stores/docKind.ts` 缓存键。**mammoth 方案已作废**（丢样式、保语义，与诉求相反）。
    - **PDF 预览已修（2026-12-10，docs/20a §3.3.2 P0-1 已实施）**：`/documents/{did}/raw` 现在只发
      `inline; filename*=UTF-8''真实名`（**无 ascii 兜底名**）+ 不劫持源的 CSP（**不再是 `sandbox`**），
      与任务附件的 `/files/{id}/raw` 完全同口径。两个头**缺一不可**——兜底名会让浏览器把 PDF 当"有名字的附件"
      直接下载，`CSP: sandbox` 会让内置阅读器在不透明源里渲染失败。回归：`tests/test_project_doc_preview_pdf.py`。
      **下载方向（`/download`）必须保留 ascii 兜底名**（"另存为"默认名 + 老客户端），`content_disposition(inline=)` 用它区分。
      P1（`pdfjs-dist@5.4.x`，给没有内置阅读器的老浏览器兜底）**仍未做**。
    - **`/raw` 的 CSP 与附件名不是可选装饰**：任何"给预览用的字节端点"都要保证 ① 文件名可被阅读器识别；② CSP 不把文档丢进不透明源。
    - **`xlsx` 预览的样式同样全丢**（`read_only=True` 不提供 `merged_cells`，`values_only` 丢掉字体/填充/对齐/列宽）：
      P0 = 后端补"合并/列宽/行高/粗体/字号/颜色/对齐/数字格式"，**样式属性只出白名单值，绝不把 `number_format` 等字符串拼进 `style`**（XSS）；
      P2 可选才引 `exceljs`。`pptx` 目前归 `binary` 只下载，P2 评估 `pptx-preview`（**`pptxjs` 是空壳包，不可用**）。
    - **任务附件（4 处）的预览与图标必须与专项文档库同一套（v1.10，docs/19 §3.23）**：问题描述 / 子任务 / 处理记录 / 建单弹窗
      四处附件，**图标统一用专项的彩色扩展名徽标**（`docIcon()` 抽到 `web/src/utils/docIcon.ts`，`.doc-icon` 全局样式必须放
      `styles/index.scss`——放 `ProjectDetailView.vue` 里靠"路由碰巧加载过"才生效，任务详情不加载专项页）；
      **能预览的格式必须能点开**（PDF/docx/xlsx/txt 等），不允许"专项能看、任务只能下载"。
      任务附件**不能复用** `/documents/{id}/raw|content` 的鉴权（`_capability` 是专项成员口径，附件走 `file_service.can_read`），
      要新增 `GET /files/{id}/raw`；其中 `Content-Disposition` 的 **inline 分支只发 `filename*=UTF-8''`、不带 ascii 兜底名**
      （否则中文名 PDF 被当附件下载），且 `_content_disposition()` 的默认行为必须是 `attachment`（下载接口不受影响）。
    - **任务附件的 Word / Excel 预览（v1.12，2026-12-10）**：新增 `GET /files/{file_id}/render/html`，
      **渲染代码只有一份**——直接复用 `document_service.render_docx/render_xlsx/render_csv`，
      鉴权走 `file.can_read`（与 `/files/{id}` 同口径），响应结构与 `/documents/{did}/render/html` **同构**，
      前端 `DocPreviewDialog` 的 `source='file'` 分支共用渲染代码。
      **这条路线不引任何前端依赖**：Word/Excel 走服务端渲染（内容级），所以 `docx-preview` / `exceljs` 等
      **只在要做"样式/分页保真"时才需要**（docs/20a P2）。
      `pptx` 仍只能下载（服务端无 PPT 渲染器）。失败一律 `supported=false`，**绝不 500**。
    - **"能预览"≠"能编辑"（第 9 轮踩坑）**：`DocPreviewDialog` 的编辑按钮必须 `canEdit && docEditable`——
      `canEdit` 只是"这个人在本专项有 edit 权限位"，不代表"这个**文件类型**可编辑"。
      只用前者会让 xlsx/csv（可预览档）在预览窗出现「编辑」按钮，点进去编辑器又打不开（用户实测反馈）。
    - **文档字节与 `file_object` 完全分离**：文档独立建表（`project_document`），字节存 `core/storage`。
      **不要复用 `/api/v1/files/{id}`**（它硬编码 `biz_type=='task'` 的鉴权）。下载走 `/documents/{did}/download`，
      **必须流式 + RFC 5987 中文名双写**（照抄 `file/router._content_disposition`，否则中文名下载直接 500）。
    - **预览一律走鉴权 blob**：`fetchDocumentBlob()` → `URL.createObjectURL` → `<img>/<iframe>`，**卸载必须 `revokeObjectURL`**；
      **禁止**把 `/api/v1/...` 写进 `<iframe src>`/`<img src>`（无 token → 401 → 跳登录）。
      xlsx/csv 的 `render/html` 返回的 HTML **已在服务端逐格 `html.escape`**，是**唯一允许 `v-html`** 的地方（需写注释）。
    - **文本在线编辑的口径**：编码按 `utf-8 → utf-8-sig → gb18030` 探测并**按原编码回写**（gbk 的 `.sql` 存完仍是 gbk，否则下游脚本乱码）；
      **保持原换行符**（CRLF 不能变 LF）；含 NUL → 422 `BINARY_CONTENT`；可编辑上限 2MB（`MAX_DOC_EDIT_BYTES`），更大只给下载。
      并发靠**编辑锁（TTL 90s / 心跳 30s）+ `base_version` 乐观校验**，不一致 **409 `VERSION_CONFLICT`**，
      前端必须给「载入最新 / 另存副本」两个选择，**绝不静默覆盖**。
    - **里程碑 = 期（`project_phase`）**：同期只能一个 `active` 且 `kind=phase`（否则 409 `PHASE_ACTIVE_EXISTS`）；
      期内任务**全部 `closed`**（含创建人撤销）→ 自动 `achieved`；`task_total=0` **不自动达成**（人工 422 `PHASE_NOT_ACHIEVABLE`）；
      `maintenance`（维护期）**不自动达成**。自动达成的触发点：① 任务 `flow_confirm/flow_cancel/flow_reopen` 事务内**同步**调
      `phase_service.on_task_closed`（钩子**内部吞异常且绝不 rollback**，避免反噬任务事务）；② worker `recalc_all_phases` 每日兜底。
    - **v1.17：`project_id` 与 `task_type` 正交**，`ops` 与 `project` 两类任务都可挂专项（旧 422 `PROJECT_TASK_TYPE` 已放开）；
      `task.project_id` 只做归属，`task.task_phase_id` 表示归属期（NULL = 未分期池）。
      期的计数 `phase_stats` 只读 `task_phase_id + status`，两类任务终态都是 `closed`，口径不受影响。
    - **ARC：`router_doc` 必须在 `registry.ROUTERS` 里排在 `project.router` 之前**，因为 `GET /projects/doc-kinds` 是静态子路径，
      否则会被 `/projects/{project_id}` 当成 id 解析 → 422（与 §1 路由约定同源，`test_project_doc` 有断言）。
    - **worker**：`app/worker/project_jobs.py` 四个每日 job（到期固化+提醒 / 回收站清理 / 版本瘦身到 50 版 / 期进度兜底），
      单个 job 失败不影响其它；`purge_trash` 与 `trim_all_versions` 由 `document_service` 提供。

21. **任务分类（docs/22，第 10 轮，迁移 `0013_task_category`）**：
    - **表与字段**：新表 `task_category`（`task_type/code/name/description/content_template/variables_json/is_system/enabled/sort`，
      唯一键 `(task_type, code)`）；`task` 新增 **`category_id BIGINT NOT NULL`** + 外键 `fk_task_category` + 索引 `idx_task_category(category_id,status)`；
      **`task.category`（旧 4 值）已删除**；`task.template_code` 保留但降级为**分类 code 的审计快照**（`server_default=''`），
      不再作为「模板选择」暴露；**`task_template` 表与 `TaskTemplate` / `templates.py` / `/task-templates*` 接口已删除**（`0001_initial` 历史迁移不动，由 0013 drop）。
      **`task.category_id → task_category.id` 是本项目唯一显式建的外键**（其余表一律不建 FK），因此 `conftest._drop_all_mysql()` 要先 `SET FOREIGN_KEY_CHECKS=0`。
    - **内置 12 条分类**：运维 8 条（`ops_ingest/ops_governance/ops_service/ops_inspection/ops_platform/ops_delivery/ops_auth/ops_other`）
      + 专项 4 条（`project_governance/project_advance/project_data_access/project_other`），seed 幂等只补不覆盖；
      **`ops_other`（运维任务 / 其他工作）是存量回填默认值**，两个「其他工作」的正文模板留空（兜底分类硬套模板反而要用户删字）。
      **迁移的「有意补充」**：DROP `task_template` 之前，把「仍被历史任务 `template_code` 引用」或「管理员改过」的旧模板
      **转成已停用的自定义分类**（`code=custom_<旧code>`、`is_system=0`、`enabled=0`），未被使用的出厂模板直接丢弃——
      否则专项任务用过的模板正文会随 DROP 永久丢失。管理员在分类页确认后可自行启用。
    - **分类必填（R5）三处校验缺一不可**：① `TaskCreateIn.category_id` 无默认值 → 缺字段直接 422；② `create_task()` 校验存在/启用/一级一致；
      ③ `task.category_id` 列 `NOT NULL`（迁移先回填再改）。内部调用方（预警转任务 / 图片识别 / 脚本）可走 `allow_default_category=True` 落到兜底分类。
      错误码是**顶层 `code`**（不是埋进 `detail.error`）：`CATEGORY_NOT_FOUND`（422）、`CATEGORY_DISABLED`（422）、`CATEGORY_TYPE_MISMATCH`（422）、
      `CATEGORY_IN_USE`（409）、`CATEGORY_TYPE_LOCKED`（409）、`SYSTEM_CATEGORY`（409，内置分类不可删）、
      `TOO_MANY_VARIABLES` / `TOO_MANY_TEMPLATE_LINES` / `TEMPLATE_TOO_LONG` / `TEMPLATE_SYNTAX` / `UNDECLARED_VARIABLE`（422，模板校验）、
      `CATEGORY_TYPE_DOWNGRADE` / `HAS_SUBTASKS_CANNOT_CONVERT` / `TASK_CLOSED_IMMUTABLE`（409，变更分类）、
      `PROJECT_TASK_TYPE`（422，`task_type=project` 却传了 `project_id` / `task_phase_id`）。
    - **建单口径**：**选分类即决定 `task_type`**（分类的一级就是任务类型），**表单不再有「任务类型」radio**；
      `ops` 分类的模板正文**合并进「问题描述」**，`project` 分类的正文进 `content_md`（Markdown 编辑器打开即是模板）；
      前端先调 `GET /task-categories/{id}/render?title=&reporter_name=&due_at=` 拿「系统变量已填、业务变量留空」的正文铺入，用户再填空/改写。
      模板规范：**≤60 行 / ≤3000 字 / 变量 ≤5 个**（类型只有 `text/date/textarea`），**禁止 `{% %}` 控制语句**；
      系统变量 `{{title}} {{today}} {{reporter}} {{due_date}}` 不需要声明，渲染时自动带入。
      `task_type=project` 的任务**不能挂 `project_id` / `task_phase_id`**（422 `PROJECT_TASK_TYPE`，专项里的任务一律 `ops`）。
    - **变更权限口径（v1.18）**：管理员 / 主责人 `owner_id` / 创建人 / **接收人 `received_by`** / **处理人 `assignee_id`** / 协作者
      都能变更分类（`_assert_can_edit`）——接收人与处理人是 7 态闭环里对这张单负责的人，
      与"能改问题描述 / 能确认打回"同口径；此前漏了他们，表现为「负责人/接收人改不了分类」。
    - **变更分类双向都可，且不改状态**（`POST /tasks/{id}/category`，权限 `task.meta_edit`）：
      同 `task_type` 内换二级分类随便换；**`ops → project` 与 `project → ops` 都允许**（v1.17 流程统一后无方向限制）。
      ⚠️ **不做状态映射**（`OPS_TO_PROJECT_STATUS` / `PROJECT_TO_OPS_STATUS` 已清空）——旧实现会映射到
      `open/in_progress` 等**已废弃状态**，转换后任务卡在非法状态、后续流转全 `INVALID_TRANSITION`（真实 bug）。
      旧限制 `HAS_SUBTASKS_CANNOT_CONVERT` / `TASK_IN_PROJECT` / `CATEGORY_TYPE_DOWNGRADE` **全部取消**；
      仅保留 `TASK_CLOSED_IMMUTABLE`（已关闭任务不能变更分类）。
      **不重排正文**（评审 Q6：`content_md` / 问题描述一字不动），副作用 = `task_activity(action=change_category)` + 审计 `task.category.change` + 通知相关人；已关闭任务 → 409。
       **`ops → project` 必须映射状态**（`category_service.OPS_TO_PROJECT_STATUS`）：`pending_receive→draft` / `received→open` / `assigned→open` /
       `processing→in_progress` / `resolved→resolved` / `closed→closed`（`closed` 在入口就被 `TASK_CLOSED_IMMUTABLE` 拦住）。
       `task_type` 与 `status` 在**同一次请求**里改成 project 值，否则详情页 `isOpsTask` 不翻转、状态也会落在 project 分支不认识的值上。
      **详情页入口**：`TaskOpsDetail.vue` 头部「更多」下拉 →「转为专项任务」（两步确认：选目标 `project` 分类 → `DangerConfirm`），
      显隐 = 详情接口的 `can_change_category.allowed`（后端算）× `task.meta_edit`；转换成功后 `TaskDetailView.vue` 的
      `onConvertedToProject()` 必须**重跑 Markdown 分支的初始化**（正文基线/活动流/编辑记录/编辑锁），否则会显示成"空正文"像丢了数据。
      **基本信息区快捷修改**（v1.18）：`TaskOpsDetail.vue` 的「截止日期」「任务分类」旁各有一个「修改」链接（`canEditMeta && task.status !== 'closed'`）——
      截止日期弹日期框（`type="date"`，提交时补当日 23:59:59 本地时间的 ISO 调 `PATCH /tasks/{id}`，`due_at` 不可清空），
      分类复用 `TaskDetailView.vue` 的 `openCategoryDialog`（先看 `can_change_category.allowed`，不允许则直接 toast 原因）；两处都只触发既有接口，不新增后端契约。
    - **统计口径统一由后端算**：`GET /task-categories/stats`（`active`/`closed`/`overdue`/平均处理时长，走 `scope_clause` 数据范围，
      **12 条分类含 0 任务的也返回**，停用分类照常统计并带 `enabled=false`）；报告 `stats_json.tasks.by_category`
      （字段 `category_path/category_name/task_type/total/active/closed/overdue/ratio/avg_hours`，**口径与 `_stats_tasks()` 的三点并集一致**，不能只按 `created_at`）；
      看板新增组件 `task.category_stats` + 数据集 `dist.task_category`，`dist.task` 的「分类」维度改为 join `task_category`（旧接 `task.category` 的桶永远只有"故障处置"一个值）。
    - **AI 草稿必须可降级**：`POST /task-categories/ai-draft`（`biz_type=task_category_draft`，场景「任务分类模板生成」）——
      AI 不可用/未配置/熔断时用 `task_type` 对应的**规则骨架**兜底并回 `degraded=true`，**绝不报错阻塞**；结果**不落库**，由用户确认后保存；
      变量 >5 时取前 5 并重写。`POST /tasks/ai-draft` 用于建单弹窗「一句话 → 标题 + 问题描述」。
    - **权限码与默认授权（「权限配置」授权，代码不预设）**：页面码 `task.category`（路由 `/task/categories`，`/task/templates` 保留重定向）、
      菜单码 `menu.task.category`；操作码 `task_category:read`（只读）/ `task_category:write`（新建/编辑/停用/恢复默认）/
      `task_category:delete`（删除自定义分类）/ `task_category:ai_draft`（AI 生成，可单独授给会写模板的人而不给 CRUD）。
      **`permission_def._CATEGORY_NO_DEFAULT_ACTION_CODES` = {write, delete, ai_draft}**，在 `_action_codes_for()` 里被划掉：
      因为宿主页面 `task.category` 在 leader 的默认页面集里，**不显式排除就会被「页面派生」顺带授给 leader**，管理员取消授权后下次 seed 又补回来（与别名踩坑同源）。
      结果：admin 全有；leader 只有页面码 + `task_category:read`；operator 无。**加任何新的分类操作码都必须同步加进这个集合**。
      `ALIASES` 里 `menu:menu.task.template` 与老码 `task_template:write` 是**故意保留的升级兼容别名**（不是遗留），
      迁移 0013 只改名 `sys_menu`/`sys_page` 两行，`sys_action` 的改名与授权继承由 `access_service.sync_catalog` 自愈（持有老码的角色一次性补授 3 个新动作码）。
    - **旧参数 `?category=`（旧 4 值）已下线**：列表只认 `?category_id=`（二级分类）与 `?category_type=ops|project`（按**分类的一级**过滤，join `task_category`，不是 `task.task_type`）。
      传 `?category=` **不报错、直接忽略（200）**——口径已写死，前端/脚本不要再依赖它，也不要把"忽略"改回 422（老链接不能 500）。
      `web/src/utils/constants.ts` 的 `TASK_CATEGORIES` / `TASK_TYPES` 已删除，改为 `TASK_CATEGORY_TYPE_OPTIONS` 等；分类数据**一律从接口拉**，前端不硬编码。
22. **任务导图（docs/21，第 11 轮，无迁移）**：`GET /tasks/map` 是**任务全景只读投影**，不新增表、不改状态机、不改子任务逻辑。
    - **层级固定 5 层**（决策 D1-A 保留 L1 分组层）：`一级分类(task_type) → 二级分类(task_category.name) → 优先级 → 状态 → 任务`。
      **L2 必须 join `task_category`**（`task.category` 旧枚举列已由迁移 0013 删除，写 `t.category` 直接报错）；`task_type` 参数是**裁剪 L1 分支**，不是跳层。
    - **scope 复用不新造**：`mine` 走 `service.my_tasks_clause`、`all` 走 `service.scope_clause`，**禁止在 `map_service` 里另写 OR 条件**（历史上工作台另写 `owner_id=我` 导致待办恒为 0）。
    - **`scope=all` 可见性只有一条口径**（决策 D3）：`map_service.can_see_all_tasks(user)` = 管理员 或 `data_scope ∈ (TEAM, ALL)`。
      **不用 `has("task:edit")`**——「能编辑任务」≠「能看全部任务」。前端 `TaskListView.canSeeAll` 已同步改为 `auth.isAdmin || auth.dataScope !== 'SELF'`，**两处必须一致**，否则同一角色在"列表能切全部、导图 403"。
    - **进度只有一个入口 `service.progress_of_task(row, stats)`**（决策 D2）：`ops` 委托 `compute_progress()`（7 态 + 子任务加权，行为不变）；
      `project` 按 `PROJECT_PROGRESS_BASE` 映射 **draft 0 / open 10 / in_progress 50 / pending 40 / resolved 90 / closed 100**。
      **禁止**再用 `compute_progress()` 直接算 project（`draft/open/in_progress/pending` 会全落进 `else` 被算成 0），
      **也禁止**退回旧 `_progress_of()` 的"project 恒 0"。列表 / 详情 / 导图**三处同源**，`progress` 恒为 0~100 整数、**不存在 `null`**。
    - **父节点进度 = 算术平均，不是求和**：已关闭任务按 100% 参与（否则 9 单干完剩 1 单会显示 0%，汇报失真）。
    - **时间窗三路并集必须复用 `service.task_in_period_clause()`**（新建 ∪ 本期关闭【跨期也算】 ∪ 本期有 `task_progress`），
      与 `report._stats_tasks()` **同一函数**，两处各写一份会导致汇报数字对不上。
    - **两种截断必须分开**：顶层 `truncated` = `max_tasks`(500) 整体截断（KPI 也不全，页面顶部黄条）；
      节点级 `leaf_truncated` + `leaf_total` = 单状态分支超 `leaf_limit`(30)，**只影响渲染条数、不影响 `total`**（否则"子节点之和==父节点"与"open+resolved+done==total"会打架）。
    - **逾期判定与 `build_flow()` 一致**：`due_at 非空 and status != closed and due_at < now`；**已关闭不算逾期**。
    - **叶序与列表严格同源**：直接用 `_order_clauses(DEFAULT_TASK_SORT, me_id)` 的结果按序 append，**不另写排序**；
      逾期只做视觉强调（⚠ + 红框），**不改顺序**（否则"列表第一个"与"导图第一个"不是同一张）。
    - **`/tasks/map` 必须排在 `/tasks/{task_id}` 之前**（静态子路径优先，AGENTS.md 路由约定）。
    - **前端三层职责**（`TaskMapView` 容器 / `TaskMindMap` 纯渲染 / `TaskMapKpiBar` 纯展示）：渲染组件**不发请求、
      不算进度、不判逾期、不碰 router**（点击只 `emit`）；进度/逾期/颜色全部由后端字段驱动。
    - **`EChart.vue` 的实例通过 `@ready` 暴露**（导出 PNG 需 `getDataURL()`）；点击走 `@click` 转发。
      导出 PNG 用 **`utils/common.ts:downloadDataUrl()`**——**不能**用 `downloadFile(fileId)`（那是按文件 id 请求的），
      也**不能**用 `downloadText()`（只收文本，dataURL 会下成乱码）。
    - **窄屏降级阈值 1100px**（1366 笔记本图表区仅约 1100px）：低于阈值切 `el-tree` 列表式并**禁用「导出 PNG」**
      （导出一张列表截图没有意义），阈值不要按移动端的 768px 设。
    - **菜单与权限**：页面 `task.map`（图标 `Connection`，**不要用 `Share`**——那是任务分享语义），菜单 sort 23，
      `report` 23→24、`proj.list` 24→25；操作码 `task_map:view` / `task_map:export` 均只读、**默认授予 leader + operator**；
      别名 `task_map:view/export → menu:task.map` **只对未迁移老角色生效**。

23. **台账一律走平台化框架（docs/23 / docs/23a，约定，强制）**：后续**任何**新台账（报障 / 勘误 / 接入 / …）
    **禁止复制粘贴**现有台账的 CRUD/导入/导出代码，必须按 `docs/23a` §13 的 **7 步 SOP** 填空实现：
    `LedgerSpec`（字段/校验/列/hint 一份声明）+ 只声明业务列的 model + 一次建表迁移 + **`SPECS` 注册一行**
    + `permission_def.py` 生成式登记 + **一行前端路由** + 一份业务断言测试。
    > **S1 框架已实施**（2026-12-11，`feat(ledger): 台账平台化框架 S1`，29 文件 / +9569 行 / +254 测试）。
    > 闸门 G1/G3/G5/G6/G7 已通过，G2/G4 待 S2 装下发台账后验收（详见 docs/23a §14.1）。
    - **`LedgerSpec` 只做声明**：CRUD / 筛选 / 排序 / 分页 / 导入 / 导出 / 权限 / 审计 / 路由顺序全部由框架提供；
      在 spec 里写业务逻辑、或复制 `router_base`/`excel.py` 再改，**视为框架缺扩展点 → 先补框架 + 补通用测试，再装台账**。
    - **字段类型只允许 7 种 `kind`**（`str/int/date/datetime/choice/bool/text`，见 23a §13.4）；要新类型先扩框架、扩表格、扩测试。
      `choice` 字段**必须有中文适配 + `hint`**（§4.0 F1）；`date` 一律经 `core/timeutil.py` 的 `local_day_start_utc()` 归零时点，
      **禁止另写时区换算**（`test_ledger_framework.py` 会扫源码禁止 `ZoneInfo(`/`timezone(timedelta`）；
      `str`/`text` 导出**一律 `str()`**（防 `12-3`、`/2026/12` 被 Excel 转换）。
      **`link/multilink` 是派生列**：强制 `importable/filterable/sortable/required = False`，且**不进写 schema**（库里无此列）。
    - **`importer` 已解耦为 `ImportAdapter` 协议**：`_run_claimed` 只做调度（进度/取消/失败明细），解析交给按 `biz_type` 注册的适配器。
      台账适配器**无需手动注册**——`ledger/router.py` 的 `_register_adapters()` 把 `SPECS` 批量注册进 `importer.ADAPTERS`；
      禁止再在 `importer` 里写 `if biz_type == ...` 分支；`worker/importer.py` **不改**。
    - **`parse_row` 只能返回 `{"ok", "error"}`，不得抛异常**：`_run_claimed` 靠返回值继续下一行，抛异常会整份导入判失败。
    - **路由顺序由 `router_base` 工厂保证**：`template / import / export / task-options / bulk-link` 恒定先于 `{id}` 注册，
      `verify_route_order()` 运行时自检（含反向金丝雀测试，防守门器本身坏掉）。
      新台账不会重演"静态路由被 `{id}` 抢占 → 422"。**禁止手工把这些接口写回业务 router**。
    - **挂接上限属于 spec 不属于全局常量**：取 `spec.task_link.limit`，**不设 `LEDGER_TASK_LIMIT` 全局常量**
      （`test_ledger_spec.py` 有 `not hasattr(constants, "LEDGER_TASK_LIMIT")` 断言）——否则"某台账想挂 3 个"就得改全局。
    - **权限一律生成式**：每台账 5 个操作码（`read/write/delete/import/export`）由 `actions_of(spec)` 推导，
      **禁止手写操作码或往 `ROLE_DEFAULT_CODES` 里加码**；`ledger:import` 不给任何内置角色、`operator` 不给 `ledger:delete`（口径见 docs/23 §4.2）。
      改动 `permission_def.py` 的生成式必须回归 `test_access_catalog.py` + `test_access_alias_scope.py`（AGENTS.md §1 权限模型是踩坑密集区）。
    - **前端只有一个通用页**：新增台账**一行路由复用 `web/src/views/ledger/LedgerPage.vue`**（`props: { code }`），
      **不要写 `XxxLedgerView.vue` 包装组件**。`meta.page_key` 必须与后端 `PageDef.key` 完全一致
      （`test_page_route_paths_exist_in_frontend_router` 守）。
      ⚠️ **`v-has-perm` 不能绑异步值**：该指令只在 `mounted` 跑一次、**没有 `updated`**，条件不满足会把元素**永久移除**——
      meta 异步到达时按钮会永久消失（无报错）。台账页一律用 **computed + `v-if`**（`LedgerPage.vue` 内有注释防止被"优化"回去）。
    - **动态 Pydantic 模型的两个坑**（S1 踩到并修，改框架时注意）：`create_model` 上挂 `@field_validator` **静默失效**
      （改用 `Annotated[..., BeforeValidator]`，且归一器要挂在整个 `X | None` 上，挂内层会被联合分支跳过）；
      模块级 `from __future__ import annotations` 会让引用动态模型类型的注解解析失败（`router_base.py` 刻意不带，文件头有说明）。
    - **新台账自动进入回归**：`tests/test_ledger_framework.py` 用 `pytest.mark.parametrize("spec", SPECS)` 覆盖全部台账（目前用 demo spec），
      **新台账漏了会红**。
    - **验收闸门 G1–G7**（docs/23a §14）：其中 **G1「一张台账不写任何业务代码也能跑通全流程」** 是约定成立的核心证明，
      G1 不过说明抽象不到位，不许合入。
    - **显式例外：动态台账（docs/31）不是"又一张台账"**（风险 R9 正式登记，2026-12-14 随 docs/31 v1.4 定稿）。
      它**不进 `ledger.spec.SPECS`**：没有物理表、没有导入/编辑/删除/审批、没有自己的页面码与菜单。
      `ledger_dynamic_def` 只存"一条只读 SQL + 列映射 + 挂到哪个宿主"；查看端鉴权完全由宿主派生
      （`require_page(host.page_key)` + 宿主的 `<spec>:export`），路由挂在宿主 base 下
      （`/ledger/{base}/tabs`、`/ledger/{base}/dynamic/{code}/rows`、`/ledger/{base}/dynamic/{code}/export`）。
      **理由是框架的前提不成立**：7 步 SOP 假设"一张台账 = 一张有 CRUD 能力的业务表"，而动态台账是**只读投影**，
      套进框架会凭空多出一整套写接口与菜单项（D1/D3 直接破功）。
      **边界（越界就转正）**：某张动态台账一旦需要新建/编辑/导入/挂接任务/审批，它就**不再是**动态台账，
      必须按上面 7 步装成真 `LedgerSpec`；**禁止**给动态台账补写能力、也**禁止**用"动态台账"承载需要写库的业务。
    - **内置台账配置层（docs/33 P1 + P2 + P3，2026-12-17 已实施并收口）**：下发/天算等**静态台账**保留 `LedgerSpec` 写库/导入/挂接能力，不合并进动态台账；
      在「台账设置 → 内置台账」里做**运行期显示/行为覆盖**（`ledger_view_cfg` Tab 文案与默认排序、`ledger_field_cfg` 显示名/显隐/顺序/排序筛选搜索开关）
      与**自定义字段**（`ledger_custom_field` 定义 + `ledger_custom_value` 带类型键值表），
      框架全链路（meta/列表/详情/增删改/筛选/排序/关键词/导入/导出/模板/审计）改走 `ResolvedLedger`。**约束**：
      ① 零配置 == spec 原行为（`ResolvedLedger.meta() == spec.meta()`）；内置字段只覆盖白名单，`kind/required/max_len/pattern/choices` 等契约不可配；自定义 `kind/field_key` 创建后不可改、上限 30；
      ② **隐藏 ≠ 脱敏/权限**：隐藏只是界面/筛选/排序/关键词/导入/导出不出现，`GET` 仍返回已存值；
      ③ 必填内置字段禁止隐藏（自定义字段可隐藏且不影响必填校验）；`text` 不可筛选；派生列不可排序/筛选/搜索；隐藏字段三开关强制 False；默认排序只能引用可见可排序字段（含自定义）或 `BUILTIN_SORT_COLUMNS`；
      ④ 配置即生效（每请求解析），**禁止**在启动阶段固化入参 schema/筛选 Query 参数；导入 worker 走 `bind_db(db)` 钩子，`dedup_keys` 只取内置字段；
      ⑤ **禁止运行时 DDL**：自定义字段值只落 `ledger_custom_value`（`val_str`/`val_int`/`val_dt`，空值不建行，删行服务层清值），需要物理索引/去重/归一/脱敏/派生/挂接的字段仍必须写回 spec 骨架（docs/23a §16.3）；
      ⑥ 自定义字段写校验：V8 `required=true`（含新建必填字段）要求历史空值行数为 0；移除使用中选项/收紧长度正则范围 → 422；有值删除 409（提示改用隐藏）；筛选走 `EXISTS` 参数化子查询、排序走相关标量子查询 + NULL 恒排最后。
      **细则与测试见 docs/33、`tests/test_ledger_builtin_config.py` / `test_ledger_builtin_settings_view.py` / `test_ledger_custom_fields.py` / `test_ledger_builtin_acceptance.py` / `test_ledger_builtin_perf.py`（5 万行基准 `LEDGER_PERF=1` 开启，默认 skip）。**
    
24. **浏览器桌面通知（第 12 轮，无迁移）**：站内信只有顶栏铃铛红点、且未读数轮询**在页面隐藏时暂停** →
    人不在这个标签页就完全收不到预警/派单。现补一层 **Web Notifications**，前端实现 `web/src/utils/browserNotify.ts` + `DefaultLayout.vue`。
    - **纯前端能力，后端零改动**：数据源就是已有的 `GET /notifications?unread_only=true`，**不新增表、不加推送通道**（内网 HTTP 无 Service Worker 推送条件）。
    - **权限只能由用户手势申请**：`Notification.requestPermission()` 在非点击调用里会被 Chrome 静默忽略（返回 `default` 且不弹框）。
      因此**只有**顶栏「桌面通知」按钮 / 抽屉里的开关能触发申请（`requestPermission()`），轮询里拿到 `default` **不申请**、只显示提示。
    - **内网 HTTP 不是安全上下文**：`'Notification' in window` 在 `http://10.x.x.x` 下可能为 false。
      这不是 bug，必须用 `explainUnavailable()` 明确告诉用户原因（改用 Chrome/Edge 或把地址加进「允许的不安全来源」），
      **禁止**只弹一句"请开启权限"。
    - **首次开启不刷屏**：`pollOnce({baseline:true})` 先把当前未读全部写进"已见"表（localStorage `dsj_browser_notify_seen`，只留最近 300 条），
      之后**新增**的才弹；否则一开开关就是几十张桌面卡片。
    - **去重是硬要求**：轮询 60s 一次，同一条通知只弹一次；点开卡片走 `router.push(link)`（`link` 是后端给的 `/task/12` 这类站内路径）。
    - **两种轮询行为不同，不要合并**：未读数仍是 **30s 且页面可见时才跑**；桌面通知 **60s 且页面隐藏时照跑**（这正是它的意义）。
      页面重新可见时补跑一次同步角标。
    - **免打扰**：本地时间窗口（默认 22:00–08:00，`QUIET_HOURS_KEY` 可改/关闭），夜间不弹桌面通知但站内信照常记录，避免半夜把人吵醒。
    - **页面在前台时不弹系统通知**（用户已能看到铃铛），只刷新角标。
    - ⚠️ **`ref` 赋值必须写 `.value`**：`deskNotifyOn.value = true` 漏掉 `.value` 会**直接覆盖整个 ref**，
      表现为"开关点了、localStorage 存了，但按钮不亮、再点也关不掉"（本轮真实踩到）。
    - 验证限制：开发机 Chromium 的通知权限被策略锁死（headless 下 `Browser.grantPermissions`/`setPermission` 均被忽略），
      因此端到端只能验证到「申请→开启→基线不刷屏→隐藏时新通知弹桌面→同一条不重弹」这条链路（用受控 `Notification` 替身），
      **系统横幅本身需在真实桌面环境复核**。

25. **建单「提出人」可选可填（第 12 轮，无迁移）**：用户反馈每次新建任务都要重新敲反馈人姓名。
    接口 **`GET /tasks/reporter-candidates?keyword=&limit=&scope=mine|all`**（实现在 `task/service.py: reporter_history()`，
    **必须排在 `/tasks/{task_id}` 之前**）。
    - **聚合键是 `reporter_name`**（三方人员没有 `reporter_user_id`，只能按姓名去重）；同一姓名取**最新一次**任务的
      `reporter_org` / `reporter_contact` / `reporter_user_id` 作为推荐值，所以「选中后所属/联系方式一起带出来」。
    - **`scope=mine` 是默认**：只统计"我建过的任务"的提出人。`scope=all` 需要 `map_service.can_see_all_tasks()`，
      不满足时 **403 且不静默降级**（与 `/tasks/map` 同一口径，**不要用 `task:edit` 判断**）。
    - **永不抛异常**：候选只是辅助，查询失败返回空列表，**不能阻止建单**（`try/except` 只用 warning 记日志）。
    - **前端不一定用 `el-select` 的 `allow-create`**：`filterable + allow-create` 在"手输了文字却没回车"时会**把输入框清空**
      （value 仍是旧字符串），用户以为填的字被吞了。现实现 `components/task/ReporterPicker.vue`：
      左侧普通 `el-input`（写什么就是什么、永不丢字）+ 右侧独立「历史」下拉按钮；选中后才出现「所属 / 联系方式」两个可改的补充框，
      **随建单一起提交** `reporter_org` / `reporter_contact` / `reporter_user_id`。
    - 两个建单入口**必须用同一控件**：`views/task/TaskListView.vue`（建单弹窗）与 `components/task/CreateTaskDialog.vue`（专项内建单）。
    - `ReporterPicker` 不是 `el-*` 表单控件，拿不到 Element 自动加的 `is-error` 类：红框由 `el-form` 的 `@validate` 事件回调
      `onFormValidate()` 翻成 `:invalid`（`prop` 可能是字符串或数组）。
    - 回归：`tests/test_task_reporter_candidates.py`（11 例：路由不被 `{task_id}` 抢占、按姓名聚合取最新联系方式、
      空提出人不入候选、`mine` 隔离、`all` 越权 403、关键字、limit、选中值落库后下次仍是候选）。

26. **处理记录的附件与子任务动作留痕（第 12 轮，无迁移）**：用户反馈「处理记录把子任务上传附件、修改操作记录下来，
    显示出来，附件要可以预览下载」。改成两件事：
    - **`progress[].files[]` 由后端一次给出**（`task/service.py: list_progress()` → `_progress_file_meta()`，
      复用 `subtasks.file_brief()` 的字段口径）：`id/name/size/is_image/mime/download_url`。
      历史实现只给 `file_ids`，前端要**逐个**请求 `GET /files/{id}/meta`（N 条记录 × M 个附件），
      拿不到文件名时界面只剩「附件 #123」。**新增任何"列表里带附件"的接口都照此办理，不要让前端 N+1 查元信息。**
      元信息查询失败**只降级为少附件、不抛异常**（时间线必须照常返回，`files=[]`、`file_ids` 保留）。
    - **子任务上的动作要进主任务处理记录**：`subtasks.update_subtask()` 收集本次"到底改了什么"
      （上传/移除附件、步骤状态变化、备注变化），最后调 `_write_subtask_change()` **写一条** `task_progress`：
      `action='process'`（= 补记语义，**不推进状态机**，`from_status == to_status`）、内容以「【实施步骤】「步骤名」…」开头、
      **新上传的附件进 `file_ids`**（所以记录里能直接预览图片、下载其它文件）。
      - **"没变化就不写"**：重复保存同一备注、空 `file_ids` 都不产生记录（否则时间线被刷屏）；
      - 状态用**中文名**（待处理/进行中/已完成/已取消），不把 `done/doing` 代号甩给用户（§4.0 F1）；
      - **通知口径**：上传附件/改状态 → 通知主任务相关人（`flow._flow_notify_targets`，**排除操作人自己**，
        标题「任务步骤有更新」）；**纯备注修改只留痕不通知**（与「补记」一致，避免打扰）。
      - ⚠️ **务必在 `_auto_advance_main()` 之前写**：那个函数可能把主任务从 received/assigned 推进到
        processing，先写能让记录的 `from_status/to_status` 与"操作发生时"一致；且**它之后**还可能有别的 flush，
        顺序写反会导致"步骤状态已变、记录里的状态却是新状态"的自相矛盾。
    - **前端 `TaskProgressList.vue`**：直接用 `rec.files[]` 渲染 —— 图片走 `AuthImage`（鉴权 blob → 缩略图 →
      点击 `el-image-viewer` 大图，左右可切同一条记录里的其它图）；非图片显示「文件名 + 大小 + 下载」，
      下载走 `downloadFile(id, name)`（**带 Bearer 的 blob**，`/api/v1/files/{id}?download=1` 返回 200）。
      `file_ids` 仍在，老数据（只有 id 没有元信息）按图片兜底渲染，不会显示成"加载失败"。
    - ⚠️ **改完后端必须重启 API 进程**：本轮验证时后端逻辑已改好，但 8000 端口上跑的还是旧进程，
      表现为"接口 200、记录就是不出现"——排查花了很久。**任何后端改动验证前先确认进程是新起的**。
    - 回归：`tests/test_task_progress_files.py`（9 例：`files[]` 元信息、无附件为空数组、元信息失败不拖垮时间线、
      子任务传附件写记录并挂附件、状态变化用中文名、备注变化留痕、**无变化不写记录**、移除附件留痕、变更通知相关人）。

24. **浏览器桌面通知（第 12 轮落地，第 15 轮已屏蔽）**：站内信只有顶栏铃铛红点、且未读数轮询**在页面隐藏时暂停** →
    人不在这个标签页就完全收不到预警/派单。现补一层 **Web Notifications**，前端实现 `web/src/utils/browserNotify.ts` + `DefaultLayout.vue`。
    - **纯前端能力，后端零改动**：数据源就是已有的 `GET /notifications?unread_only=true`，**不新增表、不加推送通道**（内网 HTTP 无 Service Worker 推送条件）。
    - **权限只能由用户手势申请**：`Notification.requestPermission()` 在非点击调用里会被 Chrome 静默忽略（返回 `default` 且不弹框）。
      因此**只有**顶栏「桌面通知」按钮 / 抽屉里的开关能触发申请（`requestPermission()`），轮询里拿到 `default` **不申请**、只显示提示。
    - **内网 HTTP 不是安全上下文**：`'Notification' in window` 在 `http://10.x.x.x` 下可能为 false。
      这不是 bug，必须用 `explainUnavailable()` 明确告诉用户原因（改用 Chrome/Edge 或把地址加进「允许的不安全来源」），
      **禁止**只弹一句"请开启权限"。
    - **首次开启不刷屏**：`pollOnce({baseline:true})` 先把当前未读全部写进"已见"表（localStorage `dsj_browser_notify_seen`，只留最近 300 条），
      之后**新增**的才弹；否则一开开关就是几十张桌面卡片。
    - **去重是硬要求**：轮询 60s 一次，同一条通知只弹一次；点开卡片走 `router.push(link)`（`link` 是后端给的 `/task/12` 这类站内路径）。
    - **两种轮询行为不同，不要合并**：未读数仍是 **30s 且页面可见时才跑**；桌面通知 **60s 且页面隐藏时照跑**（这正是它的意义）。
      页面重新可见时补跑一次同步角标。
    - **免打扰**：本地时间窗口（默认 22:00–08:00，`QUIET_HOURS_KEY` 可改/关闭），夜间不弹桌面通知但站内信照常记录，避免半夜把人吵醒。
    - **页面在前台时不弹系统通知**（用户已能看到铃铛），只刷新角标。
    - ⚠️ **`ref` 赋值必须写 `.value`**：`deskNotifyOn.value = true` 漏掉 `.value` 会**直接覆盖整个 ref**，
      表现为"开关点了、localStorage 存了，但按钮不亮、再点也关不掉"（本轮真实踩到）。
    - 验证限制：开发机 Chromium 的通知权限被策略锁死（headless 下 `Browser.grantPermissions`/`setPermission` 均被忽略），
      因此端到端只能验证到「申请→开启→基线不刷屏→隐藏时新通知弹桌面→同一条不重弹」这条链路（用受控 `Notification` 替身），
      **系统横幅本身需在真实桌面环境复核**。
    - ⚠️ **第 13 轮起 `pollOnce()` 已删除**，轮询/去重/基线全部收敛到 `utils/notifyCards.ts` 的 `pollNotifications()`
      （见 §5 第 27 条），桌面通知只剩纯展示的 `showDesktop(item, onClick)`。**不要再各自拉取 + 各自去重。**

27. **站内通知卡片（第 13 轮，无迁移）**：站内信原本只有「铃铛 + 抽屉」，用户挂在系统里看别的页面时
    依然察觉不到新派单/新评论。现补一层**右上角弹出卡片**（`web/src/components/common/NotifyCards.vue` +
    `web/src/utils/notifyCards.ts`）。
    - **与桌面通知的分工（必须同时存在，不要合并成一个开关）**：**站内卡片**管「页面在前台」——
      用户在系统里干什么都会浮出来；**桌面通知**管「页面在后台/切走」。两者互补。
    - **唯一轮询入口 `pollNotifications()`**：站内卡片与桌面通知**共用同一次拉取、同一条去重表**
      （`localStorage['dsj_browser_notify_seen']`），各订阅者自行决定怎么展示（`onNotifications()` 订阅）。
      历史实现两处各自 `GET /notifications` + 各自维护已见表，必然出现"桌面弹了页面没弹"/"两边各弹一次"。
    - **基线必须按「时刻」而不是按「id 集合」**（**本轮真实踩到的坑**）：`unread_only` 只返回最新 20 条，
      如果只把这 20 条 id 写进已见表，那么**基线轮询到达时已经躺在列表里的新通知会被永久吞掉、再也不弹**
      （验证脚本在登录后 20 秒内推了 3 条，全部被第一轮基线吃掉，页面 0 张卡）。
      现口径：基线记下 `baselineAt` = 该批里最大的 `created_at`；之后 **`fresh = 不在已见表 且 created_at >= baselineAt`**。
    - **必须手动关闭**（用户明确要求）：卡片**不设自动消失计时器**，只有点「知道了」/「×」/「查看详情」才走
      leave 动画。为防止糊屏另加两条约束：**同时最多 `MAX_CARDS=3` 张**，多出来的折叠成「还有 N 条新通知」一行。
    - **同一业务对象合并成一张卡**：按 `biz_type + biz_id` 合并（一条任务的「派发 + 状态更新 + 评论」只出一张卡，
      显示「共 N 条」），标题取最新、正文取最新的非空、级别取**最严重**的那条。
    - **点「知道了」= 关闭 + 标已读**（`POST /notifications/read {ids}`，`ids` 是这张卡代表的**全部**通知 id）；
      「查看详情」= 跳转 + 标已读；**打开抽屉只清屏、不标已读**（用户可能只是想先看清手头的事）。
    - **纯文本化不要伤到标识符**：卡片不渲染富文本，但**只能去掉行首的 Markdown 记号与成对的 `**粗体**`/反引号代码**，
      **绝不能一上来把 `* _ ` # >` 全删** —— 表名/字段名里全是下划线，会把 `ods_order_detail`
      变成 `odsorderdetail`（本轮真实踩到，用户会以为数据错了）。
    - **抽屉同步增强**：加「全部 / 未读」筛选 + 「加载更多」分页（`notifyHasMore` 由后端 `total` 推算），
      点条目即置读并跳转；打开抽屉时收起卡片（用户已经进来看完整列表了）。
    - 开关 `localStorage['dsj_inapp_card_enabled']`（**默认开**，页面上的可见提醒不该默认静默），入口在通知抽屉页脚。
    - 纯函数（`buildCards` / `plain` / `bizLabel`）用 `web/check-notifycards.mjs` 在 node 里直跑校验
      （前端无单测框架，不引新依赖）；端到端用 CDP 驱动真实页面验证（**不要手动 import 模块去催 poll**：
      Vite HMR 会让 `notifyCards.ts` 出现第二个模块实例，订阅挂在旧实例上，会得到"页面正常但脚本测不到"的假象——
      验证必须走页面自身的 60s 定时器）。

    - 🚫 **第 15 轮已整体屏蔽（用户要求）**：主流浏览器陆续收紧/禁用网页桌面通知，内网 HTTP 更不满足安全上下文，
      开关点了也发不出去，留着只会让用户以为"系统坏了"。屏蔽由 `DefaultLayout.vue` 的**一处常量**
      `DESKTOP_NOTIFY_ENABLED = false` 控制，三处生效：① 顶栏 `desk-notify-btn` 图标不渲染；
      ② 抽屉里的「新通知弹到桌面」开关与「免打扰时段」不渲染；③ `desktopNotify()` 直接 return，
      **绝不调用 `new Notification()`**。`utils/browserNotify.ts` 与相关变量**全部保留**，
      恢复时只需把常量改成 `true`，不要删代码、也不要改模板结构。
      - 屏蔽期间会把 `localStorage['dsj_browser_notify_enabled']` 归零：否则恢复功能时，
        以前开过的人会**在毫不知情的情况下**重新开始弹桌面通知。
      - **站内卡片不受影响**（第 27 条），仍是主要提醒方式；`useNotifyCards` 与 `pollNotifications` 的去重/基线口径
        与桌面通知无关，屏蔽后行为完全不变。
      - 任何"页面隐藏时"的能力都不要重新挂到桌面通知上：它现在是死开关，写了也不会生效。

25. **建单「提出人」可选可填（第 12 轮，无迁移）**：用户反馈每次新建任务都要重新敲反馈人姓名。
    接口 **`GET /tasks/reporter-candidates?keyword=&limit=&scope=mine|all`**（实现在 `task/service.py: reporter_history()`，
    **必须排在 `/tasks/{task_id}` 之前**）。
    - **聚合键是 `reporter_name`**（三方人员没有 `reporter_user_id`，只能按姓名去重）；同一姓名取**最新一次**任务的
      `reporter_org` / `reporter_contact` / `reporter_user_id` 作为推荐值，所以「选中后所属/联系方式一起带出来」。
    - **`scope=mine` 是默认**：只统计"我建过的任务"的提出人。`scope=all` 需要 `map_service.can_see_all_tasks()`，
      不满足时 **403 且不静默降级**（与 `/tasks/map` 同一口径，**不要用 `task:edit` 判断**）。
    - **永不抛异常**：候选只是辅助，查询失败返回空列表，**不能阻止建单**（`try/except` 只用 warning 记日志）。
    - **前端不一定用 `el-select` 的 `allow-create`**：`filterable + allow-create` 在"手输了文字却没回车"时会**把输入框清空**
      （value 仍是旧字符串），用户以为填的字被吞了。现实现 `components/task/ReporterPicker.vue`：
      左侧普通 `el-input`（写什么就是什么、永不丢字）+ 右侧独立「历史」下拉按钮；选中后才出现「所属 / 联系方式」两个可改的补充框，
      **随建单一起提交** `reporter_org` / `reporter_contact` / `reporter_user_id`。
    - 两个建单入口**必须用同一控件**：`views/task/TaskListView.vue`（建单弹窗）与 `components/task/CreateTaskDialog.vue`（专项内建单）。
    - `ReporterPicker` 不是 `el-*` 表单控件，拿不到 Element 自动加的 `is-error` 类：红框由 `el-form` 的 `@validate` 事件回调
      `onFormValidate()` 翻成 `:invalid`（`prop` 可能是字符串或数组）。
    - 回归：`tests/test_task_reporter_candidates.py`（11 例：路由不被 `{task_id}` 抢占、按姓名聚合取最新联系方式、
      空提出人不入候选、`mine` 隔离、`all` 越权 403、关键字、limit、选中值落库后下次仍是候选）。

26. **处理记录的附件与子任务动作留痕（第 12 轮，无迁移）**：用户反馈「处理记录把子任务上传附件、修改操作记录下来，
    显示出来，附件要可以预览下载」。改成两件事：
    - **`progress[].files[]` 由后端一次给出**（`task/service.py: list_progress()` → `_progress_file_meta()`，
      复用 `subtasks.file_brief()` 的字段口径）：`id/name/size/is_image/mime/download_url`。
      历史实现只给 `file_ids`，前端要**逐个**请求 `GET /files/{id}/meta`（N 条记录 × M 个附件），
      拿不到文件名时界面只剩「附件 #123」。**新增任何"列表里带附件"的接口都照此办理，不要让前端 N+1 查元信息。**
      元信息查询失败**只降级为少附件、不抛异常**（时间线必须照常返回，`files=[]`、`file_ids` 保留）。
    - **子任务上的动作要进主任务处理记录**：`subtasks.update_subtask()` 收集本次"到底改了什么"
      （上传/移除附件、步骤状态变化、备注变化），最后调 `_write_subtask_change()` **写一条** `task_progress`：
      `action='process'`（= 补记语义，**不推进状态机**，`from_status == to_status`）、内容以「【实施步骤】「步骤名」…」开头、
      **新上传的附件进 `file_ids`**（所以记录里能直接预览图片、下载其它文件）。
      - **"没变化就不写"**：重复保存同一备注、空 `file_ids` 都不产生记录（否则时间线被刷屏）；
      - 状态用**中文名**（待处理/进行中/已完成/已取消），不把 `done/doing` 代号甩给用户（§4.0 F1）；
      - **通知口径**：上传附件/改状态 → 通知主任务相关人（`flow._flow_notify_targets`，**排除操作人自己**，
        标题「任务步骤有更新」）；**纯备注修改只留痕不通知**（与「补记」一致，避免打扰）。
      - ⚠️ **务必在 `_auto_advance_main()` 之前写**：那个函数可能把主任务从 received/assigned 推进到
        processing，先写能让记录的 `from_status/to_status` 与"操作发生时"一致；且**它之后**还可能有别的 flush，
        顺序写反会导致"步骤状态已变、记录里的状态却是新状态"的自相矛盾。
    - **前端 `TaskProgressList.vue`**：直接用 `rec.files[]` 渲染 —— 图片走 `AuthImage`（鉴权 blob → 缩略图 →
      点击 `el-image-viewer` 大图，左右可切同一条记录里的其它图）；非图片显示「文件名 + 大小 + 下载」，
      下载走 `downloadFile(id, name)`（**带 Bearer 的 blob**，`/api/v1/files/{id}?download=1` 返回 200）。
      `file_ids` 仍在，老数据（只有 id 没有元信息）按图片兜底渲染，不会显示成"加载失败"。
    - ⚠️ **改完后端必须重启 API 进程**：本轮验证时后端逻辑已改好，但 8000 端口上跑的还是旧进程，
      表现为"接口 200、记录就是不出现"——排查花了很久。**任何后端改动验证前先确认进程是新起的**。
    - 回归：`tests/test_task_progress_files.py`（9 例：`files[]` 元信息、无附件为空数组、元信息失败不拖垮时间线、
      子任务传附件写记录并挂附件、状态变化用中文名、备注变化留痕、**无变化不写记录**、移除附件留痕、变更通知相关人）。
---

28. **任务催办（第 18 轮，迁移 `0025_task_urge_log`，设计/文案见 `docs/32-任务催办.md`）**：任务详情「催办」+ 超期每天 08:00 系统自动催办。
    - **权限（双闸门，不做管理员/组长兜底）**：接口 `POST /tasks/{id}/urge` 走 `require_action("task.detail.urge")`（操作码 `task:urge`，默认随 `task.detail` 页面派生给 leader/operator）；业务层**只允许任务负责人**（`task.received_by`，即详情页「责任人（接收人）」，不含 `owner_id` 主责人/创建人）。**管理员/组长非负责人也 403**——「只能任务负责人催办」是写死的口径，不要加 `_can_manage` 兜底。
    - **每任务每天 1 次（手动与系统共用额度）**：表 `task_urge_log(task_id, urge_date DATE, source manual|auto, operator_id NULL, recipient_ids JSON, recipient_count, created_at)`，唯一键 `(task_id, urge_date)`（`urge_date` 按北京时间自然日）；并发双击 / worker 多实例 / 重跑均靠唯一键幂等。详情 `GET /tasks/{id}` 的 `urge` 块（`is_responsible/allowed/reason/today/recipient_count`）由后端 `urge.urge_brief()` 算好，前端只渲染；当日已催办返回 409 `TASK_URGED_TODAY`，无对象 422 `NO_URGE_RECIPIENTS`（不占额度），状态不可催 409 `TASK_NOT_URGEABLE`（待确认 `resolved` / 已关闭 / 已挂起 / 待接收）。
    - **收件人（去重是硬要求）**：处理人 `assignee_id` ∪ 协作人（`task_member.role='collaborator'`）∪ **未完成（todo/doing）实施步骤**的 `assignee_ids`（空回退 `assignee_id`）；同一人兼多角色/多步骤**只发 1 条**，角色合并成「处理人、协作人、步骤实施人」；剔除催办人本人（手动）与停用/不存在账号。全部通过 `service._notify(..., level="warning")`（`biz_type=task`、`biz_id=任务id`、链接 `/task/{id}`）。
    - **文案（审核通过，勿随意改口径）**：标题 `任务催办：{task_no}`（手动）/ `任务超期催办：{task_no}`（自动）；正文单段、分号分隔（站内信抽屉不保留换行；桌面通知取前 160 字，任务标题须前置）：
      - 手动：`任务「{title}」已被 {operator} 催办，请尽快跟进处理。当前状态：{status}；截止时间：{due}（已超期 N 天）；你的角色：{roles}。`
      - 自动：`任务「{title}」已超期 {overdue_days} 天（截止时间 {due_at}），系统自动催办，请尽快推进处理。当前状态：{status}；你的角色：{roles}。`
      - `overdue_days` 按北京时间自然日差最小 1；`due` 未设置写「未设置」。
    - **系统自动催办**：worker `task_urge`（`app/worker/task_urge.py`，每 60s tick；本地时间 ≥08:00 且当天未跑过才执行；宕机后当天启动会补跑一次、不补历史；失败下个 tick 重试）。扫描 `due_at < now` 且状态 ∈ `received/assigned/processing`（含历史 `open/in_progress/pending`），**排除** `pending_receive/resolved/suspended/closed`；逐任务先写 `task_urge_log(source=auto)` 占位（唯一键冲突跳过=手动当天已催），写入成功后才发通知；试运行下 `send_inapp` 静默（status=skipped）但仍写催办记录。心跳名 `task_urge`。前端按钮仅 `is_responsible && auth.has('task:urge')` 显示；`today` 存在时文案「今日已催办」并置灰。
    - 回归：`tests/test_task_urge.py`（6 例：仅负责人+多角色去重+文案/链接/level、无对象 422 不占额度、resolved/closed/suspended 拒绝、自动催办每天一次与次日重置、手动已催后自动跳过与状态排除、08:00 调度规则与心跳）。

## 6. 部署（内网离线）

### 6.1 一键打包（在可联网的构建机执行）

```bash
./deploy/build-offline.sh 1.0.0     # → dist/dsj-helper-offline-1.0.0.tar.gz（约 110MB，含 api/web 两个镜像）
```

产物结构：

```
dsj-helper-offline-1.0.0/
├── images/dsj-helper-1.0.0.tar   # dsj-helper/api:1.0.0（355MB 解压）+ dsj-helper/web:1.0.0，仅 linux/amd64
├── compose.yaml                  # api / worker / web 三个容器
├── .env.example                  # 配置模板（VERSION 已自动写成本次版本）
├── install.sh upgrade.sh backup.sh restore.sh nginx.conf
├── BUILD-INFO.txt                # 版本 / 代码 commit / 构建时间 / 目标平台
└── README.md                     # 部署手册
```

- 构建走国内镜像加速（`PIP_INDEX_URL`、`NPM_REGISTRY` 可用 --build-arg 覆盖）；
- 若能联网，用 `bash deploy/build-offline.sh` 会自动下载 `backend/wheels/`（linux-amd64 + py3.11）实现**镜像内完全离线安装依赖**；下载失败可 `SKIP_WHEELS=1` 跳过（镜像内直接 pip 安装）；
- 导出镜像用 `docker save --platform linux/amd64`，避免 ARM 构建机产物在 x86 服务器 import 报错。**构建机是 ARM（如 Apple Silicon）时 Docker 不允许直接构建 amd64 进本地镜像库**（`docker build --platform` 会报 `USE_CONTAINER`），需改用 `docker buildx build --load` 或 x86 构建机；
- 打包脚本会自检：镜像依赖可导入、脚本语法合法、`.env.example` 版本号一致；**前端镜像构建期执行 `nginx -t`**，Nginx 配置错误在打包阶段就失败，不会带病出厂；
- 版本核对：`cat BUILD-INFO.txt` / `curl http://<IP>:<端口>/build-info.txt` / `docker compose exec api printenv APP_BUILD_INFO`。

### 6.2 内网部署

```bash
tar xzf dsj-helper-offline-1.0.0.tar.gz && cd dsj-helper-offline-1.0.0
docker load -i images/dsj-helper-1.0.0.tar
cp .env.example .env && vi .env      # 填 DB_* / APP_BASE_URL / HTTP_PORT；密码含 @ : # 等特殊字符时用引号包裹
./install.sh
```

- 容器：`dsj-api`（8000，启动时自动 `alembic upgrade head` → `python -m app.cli seed` → 起服务）/ `dsj-worker`（巡检调度、采集、预警评估、清理、异步导入、**任务超期提醒**）/ `dsj-web`（Nginx:80，前端 + `/api` 反代）
- **启动命令（必须保持）**：`compose.yaml` 里 api 的 command 是
  `alembic -c migrations/alembic.ini upgrade head && python -m app.cli seed && uvicorn app.main:app ...`。
  **少了 `seed` 这一步，`sys_permission` / `sys_role` / `sys_role_permission` 会全空**（只剩表结构）：
  权限矩阵里勾选保存报"未知权限点"422、所有非管理员没有任何权限、可能连管理员都进不去。
  **只执行 alembic 迁移 ≠ 数据就绪**——迁移只建表，内置数据（权限点/内置角色/角色权限矩阵/管理员/模板/节假日）全部来自 `seed`。
  `seed` 幂等且**只增不删**，重复启动 / 升级重跑都安全；管理员**显式取消**的内置默认授权记在 `sys_role_permission_revoked`（迁移 `0023`），`seed_roles()` 补齐时跳过墓碑，不会再被覆盖/加回——重新勾选即清墓碑，新版本新增的默认码仍自动下发。改启动命令时必须同步本条。
- **升级后必核**：`docker compose -f deploy/compose.yaml exec -T api python -c "...count sys_permission/sys_menu/sys_role..."` ——
  `sys_permission` 应为 **138**（三层权限码：菜单 33 + 页面码 + 操作码 78）、`sys_menu` **33**、`sys_page` **30**、`sys_action` **78**、`sys_role` **3**；
  若是低版本（无自动 seed）升级上来的空库，手工补一次 `docker compose exec -T api python -m app.cli seed`（可重跑）。
- **权限模型升级（第 6 轮）**：`alembic upgrade head` 自动建 `sys_menu/sys_page/sys_action` 三张表并给 `sys_permission` 加 `perm_type/deprecated/sort` 三列；
  **菜单树/页面/操作/内置角色默认授权由 `seed` 写入**（只增不删、不覆盖管理员改过的项；管理员显式取消的默认码由墓碑 `sys_role_permission_revoked` 记住，seed 不再补回，见 §1 权限模型）。
  升级后建议跑一次 `docker compose exec -T api python -m app.cli access-sync --report` 查看各角色授权差异；
  若希望"先上线再逐个角色确认授权"，可在 `.env` 设 `ACCESS_STRICT=off`（过渡期放行，仅保留登录校验），确认完成后改回 `strict`（默认）。
- 外部依赖：**已有 MySQL 8.0/8.4**（DBA 预建库 `dsj_helper` 与账号）；Redis 可选（不配置自动降级）
- 附件：默认本地卷 `./data/files`（`STORAGE_BACKEND=local`），如需对象存储改 `STORAGE_BACKEND=minio`
- 接口文档：`http://<IP>/api/docs`（ReDoc/OpenAPI：`/api/openapi.json`）
- 管理员：`install.sh` 结束时用 `INIT_ADMIN_PASSWORD` 创建，或随机密码打印在输出里
- 备份：`./backup.sh`（附件 + .env）；**MySQL 由 DBA 体系备份**；**`MASTER_KEY` 丢失=数据源密码全部失效，必须另存 .env**
- 升级：`./upgrade.sh 1.0.1`（自动备份 → load 新镜像 → 滚动重启 → 健康检查）；迁移只允许向后兼容变更

详见 [docs/13-部署与运维.md](docs/13-部署与运维.md) 与离线包内 `README.md`。

## 7. 环境变量（关键项）

| 变量 | 说明 |
|------|------|
| `APP_ENV` / `APP_BASE_URL` / `APP_TIMEZONE` | 运行环境、对外地址（分享链接拼接）、业务时区 |
| `DB_HOST/PORT/USER/PASSWORD/NAME` | 系统库（复用现有 MySQL 8.4） |
| `REDIS_URL` | 留空则降级 |
| `STORAGE_BACKEND` | `local`（默认，数据卷 `./data/files`）或 `minio`（已有 MinIO 时） |
| `SECRET_KEY` / `MASTER_KEY` | JWT 签名 / 凭据加密主密钥（生产必须替换并备份） |
| `ACCESS_TOKEN_EXPIRE_MINUTES` / `REFRESH_TOKEN_EXPIRE_DAYS` | 登录有效期（默认 10080 分钟 = 7 天 / 7 天）；前端不续期，到期即需重登 |
| `APP_VERSION` | 应用版本号（默认 `1.0.0`，compose 注入 `${VERSION}`）；同时是令牌会话版本，变化后所有旧令牌失效 |
| `AI_ENABLED/AI_PROVIDER/AI_BASE_URL/AI_API_KEY/AI_MODEL` | OpenAI 兼容接口；`AI_PROVIDER` 取 `openai/deepseek/azure/ollama`（只影响 URL 与鉴权头）；图片识别需 **支持 vision 的模型**，可在 AI 配置页 `profiles.image_recognize` 单独指定 |
| `AI_MAX_TOKENS` / `AI_TEMPERATURE` | 最大输出长度默认值（上限 256M）/ 温度默认值（0~2）；**页面保存的值优先**，env 只是兜底 |
| `COLLECTOR_*` / `RETENTION_*` / `SCHEDULER_TICK_SECONDS` | 采集并发与超时、数据保留、调度周期 |
| `MAX_IMAGE_BYTES` / `MAX_IMPORT_BYTES` / `IMPORT_CONCURRENCY` | 图片上限（默认 20MB）/ 导入上限（默认 500MB）/ 导入并发（必须为 1） |

完整清单见 `backend/app/core/config.py`（唯一事实来源）与 `deploy/.env.example`。

---

## 8. 常见开发任务速查

| 任务 | 步骤 |
|------|------|
| 新增一个业务模块 | 建 `app/modules/x/{models,schemas,service,router}.py` → `registry.py` 注册 → `base_import.py` 登记 → Alembic 迁移 → 前端 `views/x` + `router` → 更新本文件 |
| 新增一个数据源适配器 | `app/adapters/xxx.py` 继承 `BaseAdapter` → `adapters/registry.py` 注册 → 前端数据源类型下拉（`utils/constants.ts`）→ 更新本文件 §3.1 |
| 新增看板组件 | `dashboard/registry.py` 注册（type/label/dataset/config_schema）→ `datasets.py` 实现查询 → 前端 `WidgetRenderer.vue` 加分派 → 更新本文件 |
| 改预警口径 | `alert/rulespec.py`（默认值/合并）+ `alert/engine.py`（判定）+ `docs/06` 说明 + 本文件 §5.4 |
| 改菜单 | **不改代码**：管理员在「权限配置」页维护（`sys_menu` 表）；出厂默认树改 `backend/app/modules/user/permission_def.py` 的 `DEFAULT_NAV`（seed 只补新增、不覆盖管理员改动） |
| 新增页面/操作权限 | `permission_def.py` 的 `PAGES` / `ACTIONS`（key 必须与前端 `meta.page_key`、`v-has-perm` 一致）+ 前端路由 `meta.page_key` + `python -m app.cli access-sync` |
| 看板组件布局 | 模板定义在 `backend/app/db/seed_templates.py` 的 `BOARD_TEMPLATES`（行高 40px；**KPI 卡至少 `h:4`**，否则数字会被裁掉）；已有看板改布局需写一次性脚本同步；前端 `WidgetRenderer.vue` 的 `.kpi` 用容器查询自适应字号 |
| 扩展图片识别字段 | `app/modules/ai/image_recognize.py` 的 `SYSTEM_PROMPT_IMAGE` + `_normalize()` → 前端 `views/task/ImageTaskDialog.vue` 表单 → 更新 `docs/10 §8.1` 与本文件 |
| 改日历判定（节假日/月结/请假/值班） | `ops` 模块（`calendar/service.py` 的 `effective_hours` / `is_holiday`）+ `alert/engine.py` 调用点 + `docs/17` + 本文件 §5.13 |
| 改通知接收人 | `alert/service.py:_notify_recipients`（四层链）+ `ops` 的休假/值班缓存 + `docs/06 §5.2` + 本文件 §5.12 |
| 改 AI 评审问题描述 | `task/problem_review.py`（`SYSTEM_PROMPT_REVIEW` / 检查清单 / `MAX_TURNS`）+ 前端 `TaskProblemReview.vue` + `docs/19 §3.7.1` + 本文件 §5.19 |
| 改 Nginx 或上传上限 | `deploy/nginx.conf` 的 `client_max_body_size` + `core/config.py` 的 `MAX_IMAGE_BYTES/MAX_IMPORT_BYTES` + `docs/13 §4.1` |

---

## 9. 更新规则（强制）

1. **任何影响下列内容的变更，必须在同一次提交中更新本文件**：
   - 目录结构 / 新增或删除模块、适配器、看板组件、页面；
   - 接口前缀、表名、模块归属（§3.1）；
   - 公共能力入口（§4）、关键业务规则（§5）；
   - 启动方式、依赖服务、环境变量（§2、§7）；
   - 部署方式、容器、端口（§6）。
2. **同步更新对应的 `docs/` 设计文档**：接口变了→`docs/10`；表变了→`docs/04`；规则变了→`docs/06`/`docs/07`；界面结构变了→`docs/11`；部署变了→`docs/13`。
2.1. **新增 `docs/NN-*.md` 的编号必须先查后取（强制，2026-12-12 两次撞车后新增）**：
   - **取号前必须 `ls docs/` 确认**，**禁止按"上一份是 24，那我就是 25"硬猜**。多个 worktree 并行开工时，
     各自看到的"下一个数字"往往是**同一个** —— 本项目已真实撞车两次：
     报告中心方案与日志方案都叫 `25`、任务功能优化与任务看板都叫 `24`，
     合并到 main 后才被发现，只能事后批量改文件名 + 改 20+ 处引用。
   - **并行开发期优先用「大跨度取号」**：约定各 worktree 从不同区间取
     （如报告中心用 `25~29`、日志用 `30+`），或先在方案首行写
     `> 文档号：待定（合并时分配）`，**合并进 main 的那个人统一分配**。
   - **合并后必须做一次重号检查**（改完立刻跑，不要等下次）：
     ```bash
     # 列出重号
     Get-ChildItem docs -Filter *.md | ForEach-Object { if ($_.Name -match '^(\d+[a-z]?)-') { $matches[1] } } |
       Group-Object | Where-Object Count -gt 1
     ```
   - **让号原则**：优先让**零引用**的那份让号（搜 `docs/NN` 看谁被引用得多），
     被代码 / `AGENTS.md` 广泛引用的那份保留原号；改号用 `git mv` 保留历史，
     并同步改：文档首行标题 `# NN ·`、`docs/README.md` 索引行、`AGENTS.md` 引用、代码注释里的 `docs/NN`。
     ```powershell
     # 看某个编号被谁引用（PowerShell；排除 node_modules / .agents 等无关目录）
     Get-ChildItem -Recurse -Include *.py,*.ts,*.vue,*.md -File |
       Where-Object { $_.FullName -notmatch 'node_modules|\\\.git\\|\.venv|__pycache__|\.agents' } |
       Select-String -Pattern 'docs/24' | ForEach-Object { "$($_.Path):$($_.LineNumber)" }
     ```
   - ⚠️ **改引用时不能全局替换**：`AGENTS.md` 等文件里同一段可能同时存在两个 `docs/25`
     （一个指报告中心、一个指运行日志），必须按**行内上下文**判断归属，否则会改错别人的引用。
3. **`docs/dev/UNIT-*.md`** 记录各开发单元的详细交付与遗留项；单元完成后必须填完。
4. 本文件保持"**当前事实**"，不写历史过程；变更原因写进提交信息或 `docs/dev/`。
5. 若发现本文件与实际代码不一致，**以代码为准并立即修正本文件**（不要放着过期）。
6. **操作手册 `docs/24-操作手册.md`（强制，2026-12-14 立规）**：
   - **何时更新**：**每次功能更新（一个 docs/NN 方案落地）在同一次提交里同步更新手册对应章节**，
     不要攒到"发版前统一补"。手册与代码不同批提交，就必然过期。
     改动到"用户能看到 / 能点到"的能力时必须更新：新增或删除页面、菜单、按钮、流程动作、状态、
     校验规则、错误提示、字段约束；纯内部重构（性能、日志、SQL 调优）不需要。
   - **唯一入库的只有 md**：`docs/24-操作手册.md` 进 git；
     **`24-操作手册.docx`、`24-操作手册.pdf`、`docs/screenshots/` 一律不入库**（`.gitignore` 已忽略）。
     理由：三者合计约 29MB，且都是 md 的派生产物，每次改手册都重存一份会让仓库无限膨胀。
   - **需要 Word/PDF 时临时生成**（产物一律不入库）：
     ```bash
     python -m pip install python-docx     # 首次；只装一次，不写进 requirements.txt
     python scripts/md2docx.py             # → docs/24-操作手册.docx（TOC 域 / 中文字体 / 表格 / 图片）
     ```
     `python-docx` 是**文档工具链依赖**，不是后端运行时依赖，所以**不进** `backend/requirements.txt`；
     缺它时脚本会提示安装命令后退出，不会抛堆栈。
     再拿 docx 转 PDF（任选其一，**本机未预装**，按现场条件选）：
     - LibreOffice：`soffice --headless --convert-to pdf --outdir docs docs/24-操作手册.docx`
     - 有 Office 的环境：Word 打开 docx → 另存为 PDF
     - CI / 智能体环境：用 office 工具把 docx 转 pdf
     ⚠️ **PDF 版式取决于转 PDF 那台机器的字体**：`md2docx.py` 里 `CN_FONT` 默认 `Hiragino Sans GB`（macOS 自带）。
     在 Windows 上想要微软雅黑观感，把 `CN_FONT` 改成 `微软雅黑` 再生成；**字体缺失时 Word/PDF 会静默替换**，版面会变。
   - **截图按需重采**：md 里的 `![...](screenshots/xxx.png)` 是相对 `docs/` 的路径。
     改动过界面后，对应截图要在**运行中的系统**上重新采集，**文件名与 md 引用保持一致**，否则图会裂。
     **截图不入库**意味着克隆后 md 里图片不可见 —— 这是**预期行为**，不是坏了。
   - **写作口径**（沿用 §4.0 F1）：界面上的代号（A/B/C、P1~P3、7 态、`SELF/TEAM/ALL`）必须带
     中文名 + 一句话说明；**术语措辞以 `web/src/utils/constants.ts` 为准**，不要自创说法。
   - **手册写法约束**：按「用户旅程」组织，不按菜单罗列；每节三段式「入口 → 步骤 → ⚠️ 注意」；
     写规则时优先写**用户会遇到的结果**（如"处理人不能确认自己提交的单"），而不是规范条文。
   - **内容必须对着代码核实**，不能凭印象：状态流转看 `task/service.py` 的 `OPS_ACTIONS`、
     批量可用状态看 `BATCH_ACTION_FROM_STATUS`、角色默认能力看 `permission_def.ROLE_DEFAULT_CODES`、
     上限类数字看 `config.py` / `subtask.MAX_FILES`。**凭记忆写出的数字是本手册最易出错的地方**
     （曾误写"采集频率分档"——该功能在设计稿里有、代码里没有）。
