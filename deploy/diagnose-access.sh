#!/usr/bin/env bash
# ============================================================
# 权限/菜单 现场诊断（生产环境"权限配置没数据 / 账号没菜单"时用）
#
#   ./diagnose-access.sh              在部署目录（有 compose.yaml 的目录）执行
#   ./diagnose-access.sh --all-users  同时列出所有用户与角色
#
# 逐层检查：迁移版本 → 目录数据 → 角色授权 → 用户角色 → 实际菜单
# ============================================================
set -uo pipefail
cd "$(dirname "$0")"
LIST_USERS=0
[ "${1:-}" = "--all-users" ] && LIST_USERS=1

step() { echo -e "\n\033[1;34m==> $*\033[0m"; }
ok()   { echo -e "  \033[0;32m[OK]\033[0m $*"; }
bad()  { echo -e "  \033[0;31m[!!]\033[0m $*"; }
info() { echo "  $*"; }

command -v docker >/dev/null 2>&1 || { echo "未安装 docker"; exit 1; }
docker ps --format '{{.Names}}' | grep -qx dsj-api || { echo "dsj-api 容器未运行，先 ./install.sh 或 docker compose up -d"; exit 1; }

# 容器内跑 python，输出结构化结果
run() { docker exec -i dsj-api python - "$@" 2>/dev/null; }

step "1/5 数据库迁移版本"
run <<'PY'
from sqlalchemy import text
from app.db.session import SessionLocal
db = SessionLocal()
try:
    v = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
    print(f"  alembic_version = {v}")
    ok = str(v or "") >= "0010"
    print("  [OK] 已包含权限三层迁移(0010)" if ok else
          "  [!!] 未到 0010_access_control —— 权限目录表可能不存在，请跑 alembic upgrade head")
finally:
    db.close()
PY

step "2/5 权限目录数据（菜单 / 页面 / 操作 / 权限码）"
run <<'PY'
from sqlalchemy import func, select
from app.db.session import SessionLocal
from app.modules.user.models import SysAction, SysMenu, SysPage, SysPermission
db = SessionLocal()
try:
    for name, model in (("菜单 sys_menu", SysMenu), ("页面 sys_page", SysPage),
                        ("操作 sys_action", SysAction), ("权限码 sys_permission", SysPermission)):
        n = db.execute(select(func.count()).select_from(model)).scalar() or 0
        flag = "[OK]" if n > 0 else "[!!] 空 —— 执行 python -m app.cli seed"
        print(f"  {name:22} = {n:4}  {flag}")
    # 菜单树是否真的下发给侧栏
    tops = db.execute(select(SysMenu.title).where(SysMenu.parent_menu_key.is_(None), SysMenu.status == 1)
                      .order_by(SysMenu.sort)).scalars().all()
    print(f"  顶级菜单: {list(tops) or '（无）'}")
finally:
    db.close()
PY

step "3/5 角色与已授权数量"
run <<'PY'
from sqlalchemy import func, select
from app.db.session import SessionLocal
from app.modules.user.models import SysRole, SysRolePermission
db = SessionLocal()
try:
    roles = db.execute(select(SysRole).order_by(SysRole.sort)).scalars().all()
    if not roles:
        print("  [!!] 没有任何角色 —— 执行 python -m app.cli seed")
    for r in roles:
        n = db.execute(select(func.count()).select_from(SysRolePermission)
                       .where(SysRolePermission.role_id == r.id)).scalar() or 0
        flag = "[OK]" if n > 0 else "[!!] 未授权 —— 到「权限配置」页勾选，或 python -m app.cli access-sync"
        print(f"  {r.code:12} {r.name:10} 授权 {n:4} 项  {flag}")
finally:
    db.close()
PY

step "4/5 用户与角色绑定"
run <<'PY' "$LIST_USERS"
import sys
from sqlalchemy import select
from app.db.session import SessionLocal
from app.modules.user.models import SysRole, SysUser, SysUserRole
list_all = (len(sys.argv) > 1 and sys.argv[1] == "1")
db = SessionLocal()
try:
    rows = db.execute(
        select(SysUser.username, SysUser.is_admin, SysUser.status,
               SysRole.code)
        .outerjoin(SysUserRole, SysUserRole.user_id == SysUser.id)
        .outerjoin(SysRole, SysRole.id == SysUserRole.role_id)
        .order_by(SysUser.id)
    ).all()
    no_role = [r for r in rows if not r.is_admin and not r.code]
    shown = rows if list_all else rows[:12]
    for username, is_admin, status, role_code in shown:
        tag = "管理员(绕过权限)" if is_admin else (role_code or "[!!] 无角色 —— 看不到任何菜单")
        print(f"  {username:18} status={status}  {tag}")
    if not list_all and len(rows) > 12:
        print(f"  ...（共 {len(rows)} 个用户，加 --all-users 查看全部）")
    if no_role:
        print(f"  [!!] 有 {len(no_role)} 个非管理员用户没绑角色，登录后侧栏为空")
finally:
    db.close()
PY

step "5/5 说明"
cat <<'TXT'
  常见原因与处理：
  A. sys_menu 等为 0     → 迁移/种子没跑：alembic upgrade head && python -m app.cli seed
  B. 角色「未授权」      → 用 admin 登录，到「权限配置」勾选；或 python -m app.cli access-sync
  C. 用户「无角色」      → 「用户与角色」里给他分配角色
  D. admin 也看不到菜单  → 检查 ACCESS_STRICT 是否被设成 off，以及浏览器是否缓存旧前端（强刷）

  当前 .env 的 ACCESS_STRICT：
TXT
grep -s '^ACCESS_STRICT=' .env || echo "  （未设置，默认 strict）"
echo
