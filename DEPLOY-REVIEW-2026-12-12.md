# 上生产前风险审查报告

- 审查对象：`main` @ `17a0a88`（菜单重组 / 任务看板 / 日志改造 / AI 提示词可配置 / 报告中心改版）
- 审查日期：2026-12-12
- 审查范围：迁移链、权限模型、前后端兼容、部署脚本、测试基线

---

## 一、结论

**可以迁移到正式环境，但必须先做 3 件事**（否则要么取不到新镜像，要么升级后部分角色看不到菜单）。

| 等级 | 数量 | 说明 |
|------|------|------|
| 🔴 阻断 | 1 | 版本号未升，`upgrade.sh` 会找不到/复用旧镜像 |
| 🟠 上线前必须核对 | 2 | 角色授权继承、旧菜单残留 |
| 🟢 信息性 | 3 | 测试基线与文档不符等，不阻塞 |

---

## 二、验证结果（已实测）

| 项目 | 结果 | 说明 |
|------|------|------|
| 后端测试（SQLite 全量） | **2005 例，0 失败** | 5 例 error 均为沙箱临时目录权限，非业务问题 |
| 迁移 `0019` upgrade | ✅ | 真库结构上实测：菜单搬运、停用、页面改指、补权限码全部正确 |
| `0019` 幂等重跑 | ✅ | 重复执行不产生重复菜单 |
| `0019` downgrade | ✅ | 恢复原父级/启用状态、删除新页面与权限码 |
| 迁移链完整性 | ✅ | 单一 head `0019`，21 个 revision，无分叉 |
| `0019` 是否含 DDL | ✅ **纯数据迁移** | 不含 add_column/create_table，升级期不锁表 |
| 真实 MySQL 跑完 0019 | ✅ | 开发库 `dsj_helper` 已升级到 `0019`，菜单树结构正确 |
| 导航树完整性 | ✅ | 无悬空父级、无悬空页面、无重复 key |
| 前端生产构建 | ✅ | `SystemSettingsView` 等新页面 chunk 均生成 |
| 后端接口路径 | ✅ **未变** | `/system/notify-config`、`/system/ai-config`、`/system/preferences` 全部保留 |
| 内置角色默认授权 | ✅ | 只有 admin 持有系统设置；leader/operator 不受影响 |

---

## 三、🔴 阻断项（必须处理）

### 1. 版本号仍是 `1.0.15`，未随本轮升级

`deploy/.env.example` 的 `VERSION=1.0.15`，而本轮新增了 4 个迁移（`0016`~`0019`）与大量功能。

**后果**：`upgrade.sh` 用版本号定位镜像 `dsj-helper/api:<VERSION>`。若不打新版本号：

- 镜像仓库里已有 `1.0.15` → `upgrade.sh 1.0.15` 会**静默复用旧镜像**（compose 用 `pull_policy: never`），现场以为升级了，实际代码没换；
- 新打的包仍叫 `1.0.15` → 与线上旧包同名，回滚时无法区分。

**处理**：打包前升到 `1.0.16`（或与团队约定的版本），`deploy/.env.example` 与 `web/package.json` 同步。

---

## 四、🟠 上线前必须核对的两项

### 2. 升级后，非管理员角色可能看不到「系统设置」

迁移 `0019` 会给**持有老菜单码**（`menu:menu.sys.notify/ai/pref`）的角色补授 `menu:sys.settings`。但：

- 旧库中若某角色持有老菜单码 **且** 也持有任意 `menu:*` 新码（已是"已迁移角色"），
  迁移补授的 `menu:sys.settings` 会正常生效 —— **这条没问题**；
- 但若该角色**从来没有**这三个老菜单码（例如按旧口径只授了 `system:config` 动作码），
  迁移**不会**给它补授，而新前端进「系统设置」只认 `menu:sys.settings`。

代码侧还留了一条别名通道：**完全未迁移**（一个 `menu:*` 都没有）的角色，靠 `system:config → menu:sys.settings` 的别名仍能进；
但**曾经迁移过、却没被授予系统设置**的角色会进不去（侧栏无入口、直链 403）。

**处理（上线前）**：在正式库执行一次待补授权检查：

```bash
docker compose -f compose.yaml exec -T api python -m app.cli access-sync --report
```

重点看 `⚠️ 未授权但默认应授权` 中是否出现 `menu:sys.settings` / `menu:menu.sys.settings`，
有则在「权限配置」页给对应角色补勾。也可临时把 `ACCESS_STRICT=off` 过渡，逐角色确认后再切回 `strict`。

### 3. 三个旧菜单被"停用"而非删除（预期行为，需知会）

`0019` 把 `menu.sys.notify` / `menu.sys.ai` / `menu.sys.pref` 挂到「系统设置」下并置 `status=0`，**保留了行**：

- 好处：老授权不悬空、回滚安全；
- 影响：正式库里这三行会长期存在（停用态），「权限配置」页若勾选"显示停用项"会看到它们 —— **这是设计如此，不是脏数据**，不要手工删。

---

## 五、🟢 信息性发现（不阻塞上线）

### 4. AGENTS.md 的测试基线数字过时

文档写「当前 1145 例，其中 2 例失败」，实测是 **2005 例 / 0 失败 / 5 例沙箱权限 error**。
建议更新该行，避免下次有人误判。

### 5. MySQL 用例中 1 例已过期（非本轮引入）

`tests/test_api_sweep.py::test_07_reports_flow` 仍用旧参数 `{report_type, scope_type}` 调 `POST /reports`，
而报告中心已改版为个人周报（`ReportCreateIn` 只有 `period_start`，且 `extra=forbid`）→ 必然 422。

- 该用例在三个分支（`main` / `report-center-weekly-redesign` / `feat-task-board`）上写法完全相同，
  **说明它长期没被真正执行过**，不是本轮回归；
- 它只影响文档里"MySQL 27 passed"这个数字，不影响产品功能。

建议顺手改成 `{"period_start": "<本周内某天>"}`。

### 6. 升级期间 worker 会短暂重试（可接受）

`worker` 依赖 `api: service_healthy`，所以升级顺序是 api 先迁移完成、worker 再起。
若复用旧 worker 容器，迁移期间调度 tick 撞到锁表会抛异常 —— 调度循环已吞异常并在下个 tick 重试，
**不会丢计划、不会卡死**，表现为日志里几条 `调度 tick 失败`，属正常现象。

---

## 六、上线操作建议（顺序）

1. **升版本号**：`deploy/.env.example` → `1.0.16`，`web/package.json` 同步；
2. **打包**：`bash deploy/build-offline.sh 1.0.16`（脚本会自检：依赖可导入、脚本语法、前端 `nginx -t`、`.env.example` 版本一致）；
3. **数据库备份**：`backup.sh` **不备数据库**，只有 `data/files` + `.env`。升级前务必让 DBA 单独备份 `dsj_helper`（本轮有 4 个迁移）；
4. **升级**：`./upgrade.sh 1.0.16`；
5. **核对授权**：`python -m app.cli access-sync --report`，按第四节补授权；
6. **冒烟**：管理员登录 → 系统设置三个 Tab（通知/AI/偏好）能打开并保存 → 侧栏「数据资源」下有数据源与分类与标签 → 普通账号能看到自己的菜单。

---

## 七、回滚预案

- 镜像回滚：`.env` 改回旧 `VERSION` 后 `docker compose up -d`（需旧镜像还在本机）；
- **数据库不能直接降级**：`0019` 的 `downgrade()` 虽然实测可用，但会删除新授权行；
  且 `0016`~`0018` 是加表/加列，回滚到旧镜像后新表残留但无影响。
- 结论：**优先用备份恢复数据库**，不要依赖 `alembic downgrade`。
