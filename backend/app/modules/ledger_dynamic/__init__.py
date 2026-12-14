"""动态台账（docs/31）：管理员配一条**只读** SQL → 变成某个已有台账页面里的一个 Tab。

与「台账平台框架」的关系（docs/31 §3）：
- **不新增页面、不新增菜单、不新增页面码**。动态台账没有自己的可见性，
  它的可见性完全继承它被挂到的宿主台账页面（`host_ledger_code` → `LedgerSpec.page_key`）。
- 它**不进入** `ledger.spec.SPECS`：那不是"又一张台账"，而是宿主页面内的只读视图，
  既没有物理表、也没有导入/编辑/删除，塞进 SPECS 会凭空多出一套 CRUD 接口与菜单。

模块文件（docs/31 附录 A）：

    models.py         2 张表：ledger_dynamic_def / ledger_dynamic_col
    schemas.py        配置端入参（**全部 extra="forbid"**）/ 出参
    config_service.py 定义 CRUD（列映射整体替换）+ 校验 + 审计
    query_service.py  P2：_wrap / quote_ident / 参数化 / 分页 / 排序白名单
    export_service.py P2：xlsx（复用台账 excel 的文本化规则）
    router_settings.py P2：配置端 7 个接口
    router_host.py    P2：每个宿主 base 下 3 个接口（tabs / rows / export）
"""
