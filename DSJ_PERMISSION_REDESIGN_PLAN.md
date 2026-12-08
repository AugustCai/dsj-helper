# 权限功能重构方案：页面权限 / 菜单权限 / 操作权限三层分离

> 状态：**方案稿（未改任何代码）**。Q1–Q4 已确认（见 §0.1），剩余待确认项见 §11；确认后备按 §10 分阶段落地。
> 配套文件：
> - 操作目录全量清单（29 个页面、89 个操作、接口映射）：[`DSJ_PERMISSION_ACTIONS.md`](./DSJ_PERMISSION_ACTIONS.md)
> - 可复制代码骨架（模型 / 定义 / 依赖 / seed 默认授权 / 前端 store / 迁移）：[`DSJ_PERMISSION_SKELETON.md`](./DSJ_PERMISSION_SKELETON.md)
> - 现有项目说明（含权限相关约定）：[`AGENTS.md`](./AGENTS.md) §4.0 F3
> - 现有设计文档：[`docs/09-权限与角色设计.md`](./docs/09-权限与角色设计.md)

---

## 0.1 已确认的决策（2026-12-08）

| # | 决策 | 落地影响 |
|---|---|---|
| Q1 | **代码声明默认树 + 界面可增删改**（"默认树"= 代码里的一份声明，首次建库时自动落成数据，之后完全由管理员在界面上维护；它不是前端常量，也不是"每次启动覆盖数据"） | 见 §2.1 详解 |
| Q2 | **变更负责人可配置**（`resource:owner` 从 `resource:write` 拆出，任意角色可勾选） | 拆分后默认给 leader/admin，界面可改；见 §4.2 |
| Q3 | **新增 `proj_list:view`（专项只读）** | 专项页从"没写权限就看不到"变成"看/写分离" |
| Q4 | **权限配置页可授给"权限管理员"角色**（`access:*` 三项可配），并加"最后一个不可剥夺"保护 | 见新增的 §5.1「权限管理员」角色 |

---

## 0. 一句话结论

> **把"菜单"从 `web/src/router/index.ts` 的常量搬进数据库（`sys_menu` / `sys_page` / `sys_action` 三张表 + 前端服务端菜单），权限码分三类（菜单 / 页面 / 操作），后端所有接口改成引用"操作 key"、页面一律先查"页面权限"，并加一个「权限配置」页面让管理员可视化维护菜单树 + 角色授权。**

---

## 1. 现状体检（已逐文件核对，共 6 个根因）

| # | 现状 | 具体位置 | 后果 |
|---|---|---|---|
| R1 | 菜单树写死在前端常量，侧栏由它渲染 | `web/src/router/index.ts:16-88`（`menuTree`）、`web/src/layouts/DefaultLayout.vue:289-299`（`filterMenu`） | 菜单与权限码是两份东西，只能靠"开发者记得同步"，**新增菜单必然漏配** |
| R2 | 一个页面的"能看"和"能改"共用一个码 | 页面级只用 `perm` 一个字段，例如任务列表用 `task:create`、任务模板用 `task:edit`（`index.ts:26-27`） | 想让人"只读任务列表"做不到；菜单隐藏逻辑全被 `'=='` 写死，**改权限就动到菜单可见性** |
| R3 | 部分菜单**没有权限码** | `/workbench`、`/applink` 无 `perm` | **任何登录用户都能看**，无法按角色关闭 |
| R4 | 一批接口只校验"登录"，不校验功能权限 | `/projects`（GET）、`/boards/{id}`、`/boards/widget-types`、`POST /boards/widgets/query`、`/app-links`、`/orgs`、`/home/*`；后端 31 处 `Depends(get_current_user)` | 有页面的人之外，**直接调接口也能读数据**；前端隐藏按钮 ≠ 后端有权限 |
| R5 | 后端 184 处 `require_perm("码")` 里混着一堆语义不清的"读码" | 例如预警列表接口用 `resource:read`（`alert/router.py:54`）、看板组 `BOARD_PERMS` 里含**根本不存在**的 `board:read`（`dashboard/router.py:17`，代码里没有任何地方定义它） | 配权限时"这个码管什么"说不清；死码制造假权限 |
| R6 | 授权只按"权限码"粒度，没有页面/菜单概念 | `sys_permission` 只存 code/name/module；`sys_role_permission` 是 role×permission | 管理员在权限矩阵里**看不到"页面"这个概念**，只能看到一个码一个码地猜 |

> 外层表现（你说的"每次加菜单权限都对不上"）= R1 + R2 + R3 的叠加；即使把每个菜单的码配对了，R4/R5 仍会让权限"看起来对了、实际能越权"。
> 所以这次不只是"把菜单动态化"，还得把 **页面 → 操作 的授权对象、和后端校验口径** 一起统一。

---

## 2. 目标模型（三层，与你的思路一致，细化到 key）

```
                   ┌──────────── 侧栏渲染（服务端下发）
 菜单(Menu) ───────┤  menu:menu.task / menu:menu.resource / ...      ← 分组导航，只管"有没有这一栏"
    │
    ├── 页面(Page) ── menu:task.list / menu:res.plan / menu:sys.user  ← 决定"能不能进这个页面/调它的数据接口"
    │        │
    │        └── 操作(Action) ── task:create / alert:ack / task:confirm / system:config
    │                              ← 决定"页面里哪个按钮/哪个动作能做"
    │
    └── 路由守卫 + 后端 require_page() / require_action() 双重校验
```

* **一个页面可以挂多个操作**，每个操作有自己的权限码、自己的名称说明、自己的适用页面（同一操作可跨页面复用，如"立即巡检"在资源列表和资源详情都能用）。
* **一个菜单 ≠ 一个页面**：一个分组下可以有多个页面（"数据资源"下有资源台账/巡检计划/采集记录）；分组本身也有权限码（`menu:menu.resource`），没权限整个分组不出现。
* **权限码只有三种后缀写法**：`menu:<menu_key>`（菜单）、`menu:<page_key>`（页面）、`<module>:<verb>`（操作），都在同一张 `sys_permission` 里，`type` 字段区分。
* **角色的授权对象**= 上面三类码的任意子集；`sys_role_permission` 结构不变（只是里面出现了 `type=menu/page` 的码），不破坏现有数据。

### 2.1 Q1：什么叫"代码声明默认树"？

先说清**不是什么**（这两个反而是要避免的）：

| 反模式 | 问题 |
|---|---|
| ❌ 前端常量（现状） | 加菜单必须改前端代码重新打包；菜单与权限码两份数据靠人肉同步 |
| ❌ 代码里的树在**每次启动或每次 seed 都全量覆盖**数据库 | 管理员在界面上改的标题/排序/新增菜单会被下一版覆盖掉，等于白改 |

**是什么**：代码里维护一份 **`DEFAULT_NAV` 声明**（"出厂设置"），它在**首次建库时**落成 `sys_menu` 数据，之后：

```
              ┌──────────── 首次部署 / 新增页面
代码 DEFAULT_NAV ──► seed（只增不删）──► DB sys_menu ──► GET /nav/menu ──► 侧栏
                                            ▲
                                            └── 管理员在「权限配置」界面增删改（source='ui'，或置 is_dirty=1）
```

三条合并规则（保证"界面改过的不会被代码冲掉"）：

1. **代码里新的菜单 key 且库里没有** → 落库（`source='code'`）；
2. **库里已有且 `is_dirty=0`** → 允许随代码更新标题/图标/排序（跟随发版优化）；
3. **库里已有且 `is_dirty=1`**（管理员在界面改过）或 `source='ui'`（管理员自建）→ **永不覆盖**；
4. 代码里删掉的 key → 标 `deprecated`，不物理删除（老授权不炸），界面隐藏。

于是每次的场景分工清清楚楚：

| 场景 | 谁做 | 是否改代码/迁移/发版 |
|---|---|---|
| 现有页面换个位置、改菜单名、加一个新分组 | 管理员在「权限配置」里拖/改 | ❌ 不需要 |
| 把已有页面再挂一个菜单入口（比如"我的任务"再做快捷入口） | 管理员 | ❌ |
| 隐藏某个菜单给某角色 | 管理员在权限矩阵里取消勾选 | ❌ |
| **全新页面**（前端还没有这个页面） | 开发：后端 `PAGES` 加一行 + 前端 `AppNav` 注册组件 | ✅ 发版（但**菜单本身**仍可由管理员在界面上加，不必等发版时写死菜单名） |

**收益**：新增页面时菜单/权限**天然成套**（`seed` 自动带默认菜单 + 默认授权），不再出现"加了页面忘了加菜单/忘了配码"——这正是你说的"每次加菜单权限都对不上"的根因。

---

## 3. 数据模型（库 = 骨架 / 代码 = 描述 / 种子 = 合并）

这是本方案的核心取舍：**既要"菜单能动态加"，又要"代码里引用的 key 不悬空"**。

| 层 | 负责什么 | 谁改 | 何时生效 |
|---|---|---|---|
| **DB 表** | 菜单/页面/操作的**集合与层级**（key、parent、sort、enable），以及角色授权 | 管理员在界面上加/改 | 立即（下次请求即生效） |
| **代码 `permission_def.py`** | key 的**中文名、说明、分组、图标、路由、独占菜单码、动作的适用页面候选** | 开发者随版本 | 发版 |
| **`db/seed.py`** | 把代码里的**新 key 补进库**（只增不删）、给内置角色**补默认授权**（只加不减）、写入默认菜单树 | 每次启动 `seed` | 幂等 |

于是：

* **管理员加菜单 / 加页面 / 调顺序** → 纯界面操作，**不改代码、不做迁移**；新菜单马上能在权限矩阵里被勾选。
* **开发者加页面** → 后端 `PERMISSION_PAGES` 加一行 + 前端 `AppNav` 加一行（让它在"可添加到菜单"的候选里出现并有中文名）→ 菜单照样可以由管理员在界面加。**页面 key 是代码里的常量，菜单是数据**，两者用 `page_key` 关联。
* **key 永不删除**：下线只标 `deprecated=true`，老授权不炸，只是从「可勾选列表」里隐藏。

### 3.1 新表

```sql
-- 菜单（分组 / 叶子）
sys_menu(
  id, menu_key VARCHAR(64) UNIQUE,           -- menu.task / menu.task.list（叶子）
  parent_menu_key VARCHAR(64) NULL,          -- 分组父级；空=顶层
  title VARCHAR(64), icon VARCHAR(32),
  sort INT, is_group TINYINT,                -- 1=分组（可点开展开），0=叶子
  page_key VARCHAR(64) NULL,                 -- 叶子指向的页面
  perm_code VARCHAR(64),                     -- menu:<menu_key>（冗余，便于查询/防手误）
  status TINYINT,                            -- 1 启用 / 0 停用（停用=仍保留授权，仅不显示）
  source VARCHAR(16),                        -- 'code' | 'ui'
  is_builtin TINYINT, created_at, updated_at
)

-- 页面（挂在菜单上，也是操作的宿主）
sys_page(
  id, page_key VARCHAR(64) UNIQUE,           -- task.list / res.plan / sys.user
  menu_key VARCHAR(64) UNIQUE,               -- 指向菜单（1 页面:1 菜单；详情页可 menu_key=NULL 表示"不在侧栏"）
  path VARCHAR(128), route_name VARCHAR(64), -- 前端路由（校验：path 必须已经存在于路由表）
  module_key VARCHAR(32), name, icon, description,
  status TINYINT, source VARCHAR(16), created_at, updated_at
)

-- 操作（页面上可配置的功能）
sys_action(
  id, action_key VARCHAR(64) UNIQUE,         -- task.create / alert.ack
  page_key VARCHAR(64),                      -- 宿主页面
  code VARCHAR(64),                          -- 权限码（= 动作码，如 task:create）
  name, description, sort,
  source VARCHAR(16), created_at, updated_at
)
```

> 不建物理外键（与项目现有约定一致，`app/db/base.py` 注释明确"不使用物理外键"），靠 service 层校验。
> 现有 `sys_permission` 加两列：`perm_type VARCHAR(16) DEFAULT 'action'`（menu/page/action）、`deprecated TINYINT DEFAULT 0`、`sort INT`。

### 3.2 代码侧（唯一事实来源 = key 的"定义"，不是"菜单的存在"）

```python
# backend/app/modules/user/permission_def.py（由 permissions_def.py 演进，保留旧名 re-export）
@dataclass(frozen=True)
class PageDef:
    key: str              # 'task.list'
    name: str             # '任务列表'
    module: str
    route_path: str       # '/task/list'   ← 只做校验与默认树，不渲染前端路由
    route_name: str
    menu_perm: str        # 'menu:task.list'（独占菜单码；详情页为 None）
    group: str            # '工作任务'
    icon: str = ''
    hidden_in_menu: bool = False

@dataclass(frozen=True)
class ActionDef:
    key: str              # 'task.create'
    name: str             # '新建任务'
    code: str             # 'task:create'
    pages: tuple[str, ...] = ('task.list',)   # 适用页面（可在这些页面的授权矩阵里出现）
    group: str = '工作任务'
    description: str = ''
    readonly: bool = False  # True=仅展示型操作（如"查看/跳转"），默认给内置角色
```

前端只要知道 **路由组件 ↔ `page_key`** 的绑定（`meta.page_key`），菜单的标题/图标/分组/排序/树形**全部来自服务端**。

### 3.3 seed 合并规则（幂等，可反复跑）

* 代码里新增的 page/action/menu → 落库（`source=code`）；
* 代码里消失的 key → 标 `deprecated`，**不物理删除**；
* 管理员改过的标题/排序/分组 → **保留**（只有 `source=code` 且值未改动的才随代码更新，用 `is_dirty` 标记区分）；
* 内置角色默认授权：`ROLE_DEFAULTS`（见 §5）只对新 key **补齐**，不回收；
* 提供 `python -m app.cli access-sync --dry-run` 输出 diff，升级时先看再跑。

---

## 4. 全量操作目录（节选，完整见 `DSJ_PERMISSION_ACTIONS.md`）

> 全量 22 个页面 + 89 个操作键；下方只列以"操作权限"为边界最需要你确认的几组。

### 4.1 运维任务（7 态流程）

任务详情页的每个流程动作**拆成独立操作码**，不再共用一个 `task:edit`：

| 操作 key | 权限码 | 说明 |
|---|---|---|
| `task.receive` | `task:receive` | 接收 / 接收并处理 |
| `task.assign` | `task:assign` | 派发 |
| `task.start` | `task:start` | 开始处理 |
| `task.submit` | `task:submit` | 提交完成 |
| `task.confirm` | `task:confirm` | 确认完成 |
| `task.reject` | `task:reject` | 打回 |
| `task.reopen` | `task:reopen` | 重开 |
| `task.cancel` | `task:cancel` | 撤销 |
| `task.problem_edit` | `task:problem_edit` | 改问题描述/附件 |
| `task.subtask_manage` / `task.subtask_status` | `task:subtask_*` | 实施步骤增删改 / 只改状态 |
| `task.ai_split` / `task.ai_review` | `task:ai_*` | AI 拆解 / AI 评审 |
| `task.share` / `task.edit` / `task.comment` / `task.follow` | 沿用旧码 | |

> **关键：流程动作 = 双重闸门（角色级操作权限 ∩ 任务级资格判定）**
> 举例：把 `task:confirm` 授给"组长"角色后，组长仍**只能确认自己是接收人的任务**（现有 `flow._may_confirm` 不放松），
> 管理员（`is_admin`）全通。这是本次方案**唯一不允许"可配置"覆盖**的地方——否则一个勾选就能让人自己关自己的单（违反 D1 闭环底线，现有测试 `test_task_flow_ops.py` 有守）。
> 反过来看：**"谁能确认"由数据资格决定，"这个角色能不能做确认这个动作"由操作权限决定**，两者正交、都在后端。

### 4.2 资源 / 巡检（Q2 已确认：变更负责人可配置）

`resource:write` 目前同时管"新建、编辑、改负责人、启停、批量"，**拆成独立权限码**：

| 新码 | 名称 | 管理的接口 / 前端位置 | 默认 |
|---|---|---|---|
| `resource:write` | 新建资源 | `POST /resources` | leader ✅ / operator ✅ |
| `resource:edit` | 编辑资源 / 启用停用 | `PUT /resources/{id}`、`POST /resources/batch`（`enable`/`disable`/`set_category`） | leader ✅ / operator ✅ |
| **`resource:owner`** | **变更负责人（可配置）** | `POST /resources/batch`（`action=set_owner`）；**详情页负责人编辑块也归它** | leader ✅ / operator ❌（可勾选升级） |
| `resource:delete` | 删除资源 | `DELETE /resources/{id}` | leader ✅ / operator ❌ |
| `resource:import` | 导入资源 | `POST /resources/import*` | leader ✅ / operator ✅ |
| `resource:export`（新） | 导出资源 | `GET /resources/export`（**原来借的是 import 权限，属 R5 同类问题**） | leader ✅ / operator ✅ |
| `inspect:plan` / `inspect:plan_run` / `inspect:run_now` | 巡检计划 / 执行计划 / 立即巡检 | `/inspect/*` | leader ✅ / operator ✅ |

**后端落地要点（`resource/service.py` + `router.py`）**：

```python
# router.py：批量接口按 action 拆权限（现在是整块 require_perm("resource:write")）
@router.post("/resources/batch")
def batch_resources(data: BatchResourceIn, ..., user: CurrentUser = Depends(get_current_user)):
    dep_code = {"set_owner": "resource:owner",
                "enable": "resource:edit", "disable": "resource:edit", "set_category": "resource:edit"}.get(data.action)
    if dep_code is None or not user.has(dep_code):        # ← 用 action_key 映射到操作 def 更好维护
        raise forbidden(...)
```

更推荐的做法：给 `require_action` 增加**动态 key** 版本 `require_action_of(model)`，或在 `resource/service.batch()` 内用
`access.assert_action(user, "res.owner" if action == "set_owner" else "res.edit")`
——**权限判断跟着"业务动作"走，而不是跟着 HTTP 方法走**，这样将来再加批量动作也不会有漏。

另外 `PUT /resources/{id}`（编辑资源）目前也接受 `owners` 字段（`service.update_resource` 里调 `_set_owners`），
改造时 **`owners` 变更必须额外要求 `resource:owner`**，否则"只给编辑权"的人仍能改负责人绕过。

> 数据可见性提醒：变更负责人 = 转移资源可见范围。拆码后仍受 `data_scope` 与"本人负责才能改"的既有校验约束，不会因为授权而越组改他人资源。

### 4.3 缺失的"只读"权限（R4 的修复；Q3 已确认：专项只读）

| 页面 | 现在的"能看" | 目标 |
|---|---|---|
| 专项管理 | `project:write`（**没写权限就完全看不到**，但接口是登录可读） | 页面 `proj.list`（`menu:proj.list`）+ 操作 `proj_list:view`（只读）/`project:create`/`project:write`/`project:delete` |
| 应用导航 | 无码（全开放） | 页面 `app.home`（`menu:app.home`）+ 操作 `applink:manage` |
| 数据看板 | `board:personal` 硬挂在所有 board 接口 | 三个页面各自菜单码 + `board:create` / `board:layout` / `board:delete` / `board:global_edit` |
| 工作台 | 无码（全开放） | 页面 `wb.home` 无码（**人人可见**），但顶栏「应用」入口按 `app.home` 显隐 |

**专项页改造后的权限矩阵**（读写分离）：

| 动作 | 页面 `menu:proj.list` | 只读 `proj_list:view` | 新建 `project:create` | 编辑 `project:write` | 删除 `project:delete` |
|---|:--:|---|---|---|---|
| 进入页面 / 侧栏出现专项菜单 | ✅ | ❌（没有页面码就进不来） | ❌ | ❌ | ❌ |
| 查看专项列表/详情/成员/资源 | ✅（页面码是进入门槛） | ✅（`GET /projects*` 要求它） | ❌ | ❌ | ❌ |
| 新建专项 | ✅ | ❌ | ✅ | ❌ | ❌ |
| 编辑名称/成员/纳管资源 | ✅ | ❌ | ❌ | ✅ | ❌ |
| 删除专项 | ✅ | ❌ | ❌ | ❌ | ✅ |

> **运行期判定顺序**：页面码（能不能进来）→ 读码 `proj_list:view`（能不能看数据）→ 写码（能不能改）。
> 三级独立可勾；若出现"勾了写码但没勾读码"的歧义配置，界面给黄色提示但不阻止保存（后端仍各管各的）。
> 默认授权：leader = 页面 + 读 + 新建 + 编辑；operator = 页面 + 读（看和改分离，不再"没写权限就看不到专项"）。
> 只给页面码、不给读码时，页面能进但列表 403 → 前端显示"你只能看到专项入口但没有查看权限，请联系管理员"。

### 4.4 新增「权限配置」页面（`/system/access`）

这是"以后再也不用改代码"的落地点：

* **左**：菜单树（可拖拽排序、改名、加菜单、加分组、给叶子绑定页面）；
* **中**：选中页面 → 列出该页面的操作，逐个勾角色；
* **右上**：「以此角色预览」——按所选角色的菜单树渲染侧栏，保存前就能看到效果；
* **右下**：「恢复默认授权」（把内置角色重置为 `ROLE_DEFAULTS`，二次确认 + 写审计）；
* **顶部**：`access-sync` 的未同步提示（代码里新增但库里没有的 key，一键"同步到库"）。

---

## 5. 默认授权矩阵（seed 内置，可被界面覆盖）

| 能力 | admin | leader | operator | 自定义角色 |
|---|:--:|:--:|:--:|:--:|
| 工作台 / 所有页面菜单 | ✅（is_admin 短路） | ✅ | ✅ | 需勾选 |
| 任务列表 + 全部 7 态动作 | ✅ | ✅ | ✅（**受数据资格约束**） | 需勾选 |
| 任务模板维护 | ✅ | ✅ | ❌ | ❌ |
| 资源新建/编辑/导入/导出 | ✅ | ✅ | ✅ | ❌ |
| 资源删除 / 变更负责人 | ✅ | ✅ | ❌ | ❌ |
| 巡检计划维护 / 立即巡检 | ✅ | ✅ | ✅ | ❌ |
| 预警认领/关闭/静默/转任务 | ✅ | ✅ | ✅ | ❌ |
| 预警规则维护 | ✅ | ✅ | ❌ | ❌ |
| 看板：个人/专项 新建编辑 | ✅ | ✅ | ✅ | ❌ |
| 看板：全体大板编辑 | ✅ | ❌ | ❌ | ❌ |
| 运维日历 查看 / 请假 / 通讯录 | ✅ | ✅ | ✅ | ❌ |
| 节假日维护 / 排班 / 分类负责人 / 请假审核 | ✅ | ✅ | ❌ | ❌ |
| 专项 查看（只读） | ✅ | ✅ | ✅ | ❌ |
| 专项 新建/编辑/删除 | ✅ | ✅ | ❌ | ❌ |
| 应用导航 查看 | ✅ | ✅ | ✅ | ❌ |
| 应用导航 维护 | ✅ | ❌ | ❌ | ❌ |
| 用户/角色/组织/数据源/分类/通知/AI/审计/系统偏好 | ✅ | ❌ | ❌ | ❌ |
| **权限配置（菜单维护/授权/预览）** | ✅ | ❌ | ❌ | 仅"权限管理员"角色 ✅ |

> **兜底规则（防"把自己锁死"）**：非 `is_admin` 角色不能取消"最后一个拥有 `access:menu_manage` 的角色"的该权限；`admin` 角色恒有全部权限码（`is_admin=1` 短路，与现状一致）。

### 5.1 「权限管理员」角色（Q4 已确认）

不新增系统角色（避免与"单部门三角色"模型冲突），而是**让 `access:*` 可配到任意角色**。落地细节：

**可配置项**（全部在「权限配置 → 角色授权」里勾选）

| 码 | 权限 | 说明 |
|---|---|---|
| `role:manage` | **保存角色授权** | 没有它只能看、不能保存（按钮禁用并提示） |
| `access:menu_manage` | 维护菜单树（增删菜单/分组/改名/排序/装页面） | **受"最后一个不可剥夺"保护** |
| `access:catalog_manage` | 维护页面/操作目录（页面挂哪个菜单、操作归属） | 建议与 menu_manage 一起给 |
| `access:preview` | 以某角色预览菜单 | 只读 |

**"最后一个不可剥夺"的实现（三个地方都要拦）**

1. `PUT /roles/{id}/permissions`（保存授权）：
   ```python
   _assert_keeps_nav_admin(db, role_id, new_codes)
   # 若本次保存去掉了 access:menu_manage，且库中「拥有该码的启用用户」将变为 0 → 409 GUARD_LAST_ACCESS_ADMIN
   ```
2. `PUT /users/{id}`（改角色）/ `DELETE /users/{id}`（删用户）：同上，按"该用户是否为最后持有者"判定；
3. **删除角色**（`DELETE /roles/{id}`）：若该角色是最后的 `access:menu_manage` 持有者 → 409。

> 判定口径 = "**拥有 `access:menu_manage` 的启用用户数 ≥ 1**"（不是"角色数"——一个角色没人绑等于没有）。
> `is_admin=1` 的用户天然满足，所以只要有管理员就永远不会被卡死；保护只在"全员管理员都被降级"时才起作用，属于防呆。
> 审计：`role.permissions` 的 after 里记录 `removed_codes`，权限被收回的人在审计里可查。

**推荐用法**：系统管理员账号只做初始化；日常由"权限管理员"角色维护菜单与授权，该角色**不给** `sys.user`/`datasource`/`ai` 等业务页面，避免"顺带看到一堆不该看的"。

---

## 6. 后端改造清单（文件级）

### 6.1 新增

```
backend/migrations/versions/0010_access_control.py     # 三张新表 + sys_permission 加 3 列 + 内置角色默认授权
backend/app/modules/user/permission_def.py             # 由 permissions_def.py 演进：PageDef/ActionDef + 别名表
backend/app/modules/user/access_service.py             # 菜单树组装 / 页面操作目录 / 授权校验与级联 / 授权保存（含 auto_checked）
backend/app/modules/user/access_router.py               # /access/menus /access/pages /access/actions /access/roles/{id}/permissions /access/preview
backend/app/modules/user/nav_service.py                 # GET /nav/menu：当前用户可见菜单树（普通用户用，登录即可）
backend/app/core/access.py                              # require_page / require_action / require_any_page 依赖
backend/app/cli/access_sync.py                          # 代码→库同步（dry-run / apply）
backend/tests/test_access_*.py                          # 见 §9
```

### 6.2 改动

| 文件 | 改什么 |
|---|---|
| `core/permissions.py` | `CurrentUser` 增加 `page_codes` / `action_codes`；`_load_user` 一次性装载三类码（保持每请求查库，**不上缓存**，改权限立即生效）；`has()` 增加别名回查 |
| 各模块 `router.py` | 184 处 `require_perm("旧码")` → `require_action("操作 key")` 或 `require_page("页面 key")`；R4 那 6 组"仅登录"接口补权限 |
| `db/seed.py` | 增加 `seed_access()`：写默认菜单树 + 页面 + 操作（只增不删），给内置角色补默认授权 |
| `db/base_import.py` | 注册 `SysMenu/SysPage/SysAction` |
| `modules/registry.py` | 注册 `access_router` / `nav_router` |
| `tests/test_permission_catalog.py` | 改成"**库里每个页面/操作都有定义、每个 `require_action` 引用的 key 都存在**"的双向一致性契约 |

### 6.3 后端校验示例（改造前后对比）

```python
# 现在（预警列表）—— 用一个不相关资源的"读码"
@router.get("/alerts") ... user: CurrentUser = Depends(require_perm("resource:read"))

# 改造后
@router.get("/alerts") ... user: CurrentUser = Depends(require_page("alert.list"))
# 作废"死码"：BOARD_PERMS 里的 board:read 删掉，board 页按 require_page("board.mine"/"board.project"/"board.global")

# 改造后（任务确认，双重闸门：路由级 = 操作权限，service 内 = 资格判定，两者都不放松）
@router.post("/tasks/{task_id}/confirm")
def flow_confirm(..., current: CurrentUser = Depends(require_action("task.detail.confirm"))): ...
```

---

## 7. 前端改造清单（文件级）

| 文件 | 改什么 |
|---|---|
| `stores/menu.ts`（新） | `loadNav()`：拉 `GET /nav/menu`（按当前用户权限过滤后的树）；`preview(roleId)` 走 `GET /nav/menu?preview_role_id=` |
| `layouts/DefaultLayout.vue` | **删掉 `menuTree`** 与 `filterMenu`，改渲染 `menuStore.nav`；`iconOf` 改为后端下发 icon 名；手风琴逻辑不变 |
| `router/index.ts` | 删除 `menuTree` 常量；路由 `meta.perm` → `meta.page_key`；守卫改为 `auth.hasPage(page_key)` |
| `stores/auth.ts` | 增加 `pageCodes`、`hasPage()`、`refreshPermission()`（改完权限不用重登，切页即刷） |
| `components/common/AppNav.ts`（新） | 页面 key ↔ 路由组件映射（前端只登记"组件在哪"，不登记"菜单长什么样"） |
| `views/system/AccessView.vue`（新） | 权限配置页（菜单树 + 页面/操作 × 角色 + 角色预览 + 恢复默认 + 同步） |
| `views/system/UserView.vue` | 「角色与权限」tab 里的矩阵改为**按页面分组**渲染（`page → actions`），旧的"码列表"降级为「高级视图」 |
| `directives/permission.ts` | 支持 `v-has-perm="'task:confirm'"`（操作码不变）+ 新增 `v-has-page`；缺权限时可选择给出灰显提示（见 §11 问题 4） |
| `api/http.ts` | `CODE_TEXT` 增加 `PAGE_FORBIDDEN`（页面无权限，跳 403）/ `ACTION_FORBIDDEN` 文案区分 |
| 顶栏「应用」下拉 | `/app-links` 请求改 `silent`（无权限时不弹错，显示"暂无外部系统"） |

---

## 8. 兼容与迁移（老库 + 老前端 + 老链接）

1. **老权限码全部保留为「菜单码别名」**：`ALIASES` 表把旧码映射到新菜单码（如 `task:create` → `menu:task.list`、`alert:ack` → `menu:alert.list`、`resource:read` → `menu:res.list`）。
   - 老库里只授了 `task:create` 的角色，**升级后依然能进任务列表**（`has('menu:task.list')` 命中别名）；
   - 界面上**显示为新码**；管理员一保存（或跑一次 `access-sync --apply`），老码被实体化替换为新码，别名自动收敛；
   - 迁移脚本可给出"受影响的角色 × 码"报表（dry-run），避免静默变更。
2. **`/task/mine`、`/task/all` 重定向**、`v-has-perm` 用法、接口路径：**全部不变**。
3. **前端路由仍在前端**（`AppNav` 里按组件懒加载），只是不再写死 `perm`；服务端菜单里如果出现前端不认识的 `page_key` → 跳过并上报控制台（说明前后端版本不一致），不会白屏。
4. **回滚**：新增 3 张表 + `sys_permission` 3 列可空，旧代码不读它们即正常运行；`v-has-perm`/旧码别名保证旧前端可用。**回滚=回退镜像版本 + 不动新表**即可。
5. **升级必核项**（写进 `AGENTS.md` §6.2）：`alembic upgrade head` 自动带 `0010` 的默认菜单树与授权；`python -m app.cli seed` 幂等补齐；`access-sync --dry-run` 应输出"0 待同步"。

---

## 9. 测试与验收

### 9.1 契约测试（防"以后再加菜单又对不上"）

* `test_access_catalog.py`
  - 每个 `require_action(key)` / `require_page(key)` 引用的 key **必须存在且 non-deprecated**（AST 扫描后端源码，这是真正的"编译期"保护）；
  - 每个 `PageDef.route_path` 必须在前端路由表里（读 `web/src/router/index.ts` 做正则比对，或前端导出 json）；
  - 每个 `menu_perm` 唯一、每个 action `code` 唯一；
  - 默认菜单树里每个分组至少 1 个子菜单（防止空分组）、每个分类有 `group`（沿用现有断言风格）。
* `test_access_permissions.py`
  - 勾操作自动带页面/菜单（`auto_checked`）；取消页面级联取消其操作；取消菜单级联取消其页面/操作；
  - 最后一个 `access:menu_manage` 不可取消（409）；`is_admin` 用户不受限；
  - 老码别名生效（只授 `task:create` 仍能看到任务列表）；
  - 授权变更后**下一次请求立即生效**（同 token 不重登）。
* `test_access_nav.py`
  - 三种角色分别请求 `/nav/menu`，断言菜单树条目与 `ROLE_DEFAULTS` 一致；
  - 无 `app.home` 的用户**不能**调 `GET /app-links`（R4 回归）；
  - 无 `menu:proj.list` 的用户**不能**调 `GET /projects`（R4 回归）。
* `test_access_task_actions.py`（重点）
  - 7 态动作：**操作权限 + 资格判定都满足**才 200；任一不满足 403；
  - 给"运维人员"授予 `task:confirm` 后，他仍**不能确认自己提交的单**（D1 底线回归）；
  - 收回 `task:submit` 后，即使他是首/末子任务实施人也 403。
* `test_access_regression.py`（回归现有关键测试）
  - 现有 `test_permission_catalog.py`、`test_task_flow_ops.py`、`test_task_taskflow_perms.py`（15 例）、`test_task_progress.py`、`test_api_sweep.py`、`test_ops_api_sweep.py` 全绿；
  - 老测试里断言用的旧码（如断言"结构权限由 task:edit 控制"）改为断言新操作码。

### 9.2 用户验收清单

1. 管理员在「权限配置」里**新建一个分组"报表中心" + 两个菜单**（指向已有页面），只勾"组长"，保存 → 组长**刷新即看到**，运维人员看不到。
2. 取消"组长"的 `task:confirm` → 组长任务详情页的"确认完成"按钮消失 → **直接调接口 403**（后端也要拦）。
3. 只给某人「任务列表」页面权限、不给任何操作 → 他能进列表和详情、**看不到任何操作按钮**。
4. 给「应用导航」页面权限 → 能看到并保存入口；不给 → 菜单消失、接口 403、顶栏"应用"下拉为空且**不报错**。
5. 用角色预览功能，管理员改之前先看到效果。

---

## 10. 实施计划（建议分 4 个 PR，每步可独立发版）

| 阶段 | 内容 | 产出/风险 |
|---|---|---|
| **P0（1 天）** | 权限 catalog 与调用点盘点脚本 + 本方案评审定稿 + 补齐"仅登录"接口清单 | 0 代码风险；产出改造清单（§4、§6.2） |
| **P1（3~4 天）** | 后端：新表 + 迁移 + `permission_def` + `access_service` + `require_page/require_action` + `GET /nav/menu`；**184 处调用点机械替换**（用 AST/正则脚本批量改，人工复核）；seed 默认树与授权 | 后端先行，前端继续用旧 `menuTree` 也能跑（新码对旧码有别名） |
| **P2（3~4 天）** | 前端：`stores/menu` + `DefaultLayout` 服务端菜单 + 路由 `page_key` + 权限配置页 + 角色预览 | 一次性切换侧栏数据源；E2E 用例覆盖 §9.2 |
| **P3（1 天）** | 测试补齐、`AGENTS.md`/`docs/09`/`docs/10` 同步、离线包升级核对（seed 计数从 34/3/76 变为新的 N/3/M） | 交付 |

> 工作量按"已有代码风格、单人"估算：**合计 8~10 人日**，不含联调等待。若只做 P1+P2 的"菜单动态化"而不做 R4/R5，约 5 天，但**不建议**——那样权限对不上的问题只解决一半。

---

## 11. 需要你拍板的问题（10 条，建议按推荐选项）

| # | 问题 | 推荐 | 影响 |
|---|---|---|---|
| ~~Q1~~ | ✅ **已确认**：代码声明默认树 + 界面可增删改 | — | 见 §2.1 |
| **Q2** | 勾某个**操作**时，是否**自动勾选其所在页面和菜单**？（取消页面则级联取消其下操作） | 是，且界面明确提示"已自动勾选所属页面" | 防止"配了按钮但进不去页面"的悬空配置 |
| **Q3** | **流程动作双重闸门**：`task:confirm`/`task:submit` 等配置后，仍受"必须是接收人/首末实施人"资格约束 | 是（不放松不变）。管理员保留全通 | 若你认为"配置了就该能操作"，则 D1 闭环底线会被打破，需同步改 `test_task_flow_ops.py` |
| **Q4** | 无权限的按钮：**隐藏** 还是 **灰显 + 提示**？ | 隐藏（现状），页面顶部保留"你无权执行 X"的说明 | 灰显有教学意义，但会让界面出现大量禁用按钮 |
| ~~Q5~~ | ✅ **已确认**：`resource:owner`（变更负责人）从 `resource:write` 拆出，做成独立权限码，任意角色可勾选 | 默认 leader/admin 有，界面可改 | 注意：operator 升上去等于可转移资源署名 → 需管理员明确授权 |
| ~~Q6~~ | ✅ **已确认**：新增专项只读权限 | 采用 `proj_list:view`（不用 `project:view`，见下方说明） | 专项页从"只读需写入权限"变成读写分离 |
| **Q7** | 拆出来的系统类新码（`org:manage`、`notify:config`、`ai:view`、`audit:export`、`access:*`）**默认只给 admin**，对吗？ | 是 | 若想在界面上把"审计查看"单独给某组长，拆码后可单独授 |
| **Q8** | 老权限码**保留为别名**（升级后不强制重配），确认吗？ | 保留，另提供 `access-sync --apply` 主动收敛 | 不保留 = 升级后需手工重配所有角色，风险高 |
| **Q9** | 是否**同时**把"业务红线"（如谁可确认）从代码里搬到配置？ | **否**（红线留在代码，见 Q3） | 搬了=任何配错都可能关错单，且现有回归测试全部失效 |
| ~~Q10~~ | ✅ **已确认**：允许授给"权限管理员"角色 + 最后一个不可剥夺保护 | 见新增 §5.1 | 需明确哪些角色默认带 `access:*`（建议仅 admin） |

### 11.1 `proj_list:view` 与 `project:view` 的命名取舍（Q3 的落地细节）

你在 Q3 里说的 `project:view` 完全对应这个需求，但**码字面要避开**：
现有专项相关码是 `project:write`，前端有一批历史页面把 `project:write` 当"专项模块的总开关"用（路由守卫、菜单 `perm`）。
若新增 `project:view`，会出现"**给了 view 反而看不到专项页**"或"给了 view 后能调 `GET /projects` 但页面没权限"的两套口径。
因此：

* 页面权限码统一走 `menu:<page_key>` 体系 → 专项页面 = `menu:proj.list`；
* 后端调 `GET /projects` 的"只读"依赖叫 `require_page("proj.list")`；
* 若某个"操作"需要单独一个只读码（比如"查看专项详情里的成员/资源"），用 `proj_list:view`；
* 若你坚持要 `project:view` 这个字面，也能做，只需在 `ALIASES` 里加 `project:view → menu:proj.list`，**不影响任何实现**——请回复一句即可。

### 11.2 Q4 的延伸影响

「权限管理员」需要同时拿到一组有用的**读权限**才能干活（否则进页面全是空的）：
`menu:sys.perm` + `access:*` + `sys.user` 页面（看角色列表的"N 人"）+ `role:manage`（保存授权）。
若只给 `access:*` 而没给 `role:manage`，能看菜单但不能保存——**界面会禁用保存并提示"缺少角色管理权限"**，不会静默失败。

---

## 12. 风险与对策

| 风险 | 对策 |
|---|---|
| 184 处调用点机械替换出错，导致既有功能 403 | 批量脚本改 + **`test_api_sweep.py`/`test_ops_api_sweep.py` 全量接口巡检**（33+ 只读接口）必须全绿；再加一份"旧码→新码"对照表人工复核 |
| 老权限数据被语义改写（同一码拆两半） | 迁移只**新增**码与授权，不删不改旧码；旧码作为别名保留（Q8） |
| seed 覆盖掉管理员手工调整 | `seed` 只增不删、只补默认授权；标题/排序以 `is_dirty` 判断，人工改过不覆盖 |
| 菜单/页面 key 拼错 → 该菜单对所有人消失 | 契约测试（AST 扫描 + seed 存在性）+ 前端对未知 `page_key` 打控制台警告 |
| 管理员误操作把自己锁在门外 | 最后 `access:menu_manage` 保护 + 审计记录 + 「恢复默认授权」 |
| 前端一次切换侧栏数据源导致白屏 | 前端保留内置菜单作为**降级兜底**（接口失败时用并显示"菜单加载失败"），不打断使用 |

---

## 13. 附：本次只审阅未修改的代码范围

`web/src/router/index.ts`、`web/src/layouts/DefaultLayout.vue`、`web/src/stores/auth.ts`、`web/src/directives/permission.ts`、`web/src/components/common/PermMatrix.vue`、`web/src/views/system/UserView.vue`、`web/src/api/http.ts`、`web/src/utils/constants.ts`、`backend/app/core/permissions.py`、`backend/app/modules/user/{models,service,router,schemas,permissions_def}.py`、`backend/app/db/seed.py`、`backend/app/main.py`、`backend/app/modules/registry.py`、各业务模块 router 与 `task/flow.py`、`task/subtasks.py`、`dashboard/service.py`、`project/router.py`、`report/router.py`、`audit/router.py`、`tests/test_permission_catalog.py`、`tests/conftest.py`。
