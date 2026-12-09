"""backend-3 · 分享（免登录）安全策略（docs/07 §6、docs/10 §8/§11.3）。

覆盖：
1. 生成 token（url 只在创建时返回一次，库里只存 sha256）
2. 口令：PASSCODE_REQUIRED(401) → 错误口令 PASSCODE_INVALID(403) → 正确口令 200；限速 429
3. 过期 410 SHARE_EXPIRED；撤销 410；访问次数上限 410
4. 免登录脱敏（IP:PORT / password= / jdbc: / 手机号 / 邮箱 / 身份Z）与 Markdown→HTML（无 <script>）
5. 分享列表不泄漏明文 token、状态机（active/expired/revoked）
"""
from __future__ import annotations

import re
from datetime import timedelta

from sqlalchemy import select

from app.core.timeutil import now_utc
from tests.test_b3_sample import api_ok, b3  # noqa: F401  (fixture 在模块命名空间可见)

BASE = "/api/v1"

SENSITIVE_MD = """# 处置单

## 一、概述

| 项 | 值 |
|----|----|
| 实例 | db-a |
| 指标 | 增量 |

数据库 10.20.30.40:3306 连接异常，接口 http://192.168.1.5:8080/api 不可用。
账号 admin，password=Sup3rSecret!，jdbc:mysql://root:root123@10.0.0.9:3306/ods
联系人 13812345678 / ops_team@example.com

## 二、验证

```sql
select count(1) from ods.order_detail where dt='2026-12-03';
```

<script>alert('xss')</script>

<img src=x onerror=alert(1)>
"""


def _create_task(ctx, md: str | None = None):
    # docs/18 D13：分享弹窗覆盖 Markdown 正文场景，显式建专项任务
    # docs/22：建单必填任务分类，用「专项任务 / 其他工作」兜底分类（夹具已种 12 条内置分类）
    body = {"title": "订单表延迟处置", "priority": "P1", "task_type": "project", "category_id": ctx.categories["project_other"]}
    if md is not None:
        body["content_md"] = md
    return api_ok(ctx.client().post(f"{BASE}/tasks", json=body, headers=ctx.headers("alice")), 201)


def _create_share(ctx, task_id: int, **payload):
    body = {"expire_hours": 24, "mask_sensitive": True, "watermark": True}
    body.update(payload)
    return api_ok(ctx.client().post(f"{BASE}/tasks/{task_id}/shares", json=body, headers=ctx.headers("alice")), 201)


# ====================================================================== 1. token 生成与存储
def test_share_token_returned_once_and_only_hash_stored(b3):
    from app.core.security import sha256_text
    from app.modules.task.models import TaskShare

    task = _create_task(b3)
    out = _create_share(b3, task["id"])
    token = out["token"]
    assert len(token) >= 32
    assert out["url"].endswith(f"/#/s/{token}")
    assert out["token_prefix"] == token[:8]

    db = b3.fresh()
    try:
        rows = db.execute(select(TaskShare).where(TaskShare.task_id == task["id"])).scalars().all()
        assert len(rows) == 1
        assert rows[0].token_hash == sha256_text(token)  # 只存 sha256
        assert token not in (rows[0].token_hash, rows[0].token_prefix)
        assert rows[0].passcode_hash is None
    finally:
        db.close()

    # 列表接口不再返回明文 token / url
    items = api_ok(b3.client().get(f"{BASE}/tasks/{task['id']}/shares", headers=b3.headers("alice")))
    assert len(items) == 1
    assert items[0]["url"] is None and "token" not in items[0]
    assert items[0]["status"] == "active"
    assert token not in str(items)


# ====================================================================== 2. 口令
def test_share_passcode_flow_and_rate_limit(b3):
    task = _create_task(b3)
    share = _create_share(b3, task["id"], passcode="open-sesame")
    token = share["token"]
    assert share["has_passcode"] is True
    client = b3.client()

    # 1) 未带口令 → 401 PASSCODE_REQUIRED
    resp = client.get(f"{BASE}/public/shares/{token}")
    assert resp.status_code == 401
    assert resp.json()["code"] == "PASSCODE_REQUIRED"
    assert resp.json()["detail"]["has_passcode"] is True

    # 2) 错误口令 → 403 PASSCODE_INVALID
    bad = client.post(f"{BASE}/public/shares/{token}/verify", json={"passcode": "wrong"})
    assert bad.status_code == 403 and bad.json()["code"] == "PASSCODE_INVALID"

    # 3) 正确口令 → 200（verify 不增加浏览数）
    ok = api_ok(client.post(f"{BASE}/public/shares/{token}/verify", json={"passcode": "open-sesame"}))
    assert ok["ok"] is True and ok["task_no"] == task["task_no"]
    assert "content_html" in ok

    # 4) 带口令直接访问 GET（口令可放在 body? 不支持——GET 无 passcode 参数，必须走 verify 拿到内容）
    still = client.get(f"{BASE}/public/shares/{token}")
    assert still.status_code == 401

    # 5) 限速：同一 IP 1 分钟内第 6 次 → 429 RATE_LIMITED
    for _ in range(10):
        r = client.post(f"{BASE}/public/shares/{token}/verify", json={"passcode": "wrong"})
        if r.status_code == 429:
            assert r.json()["code"] == "RATE_LIMITED"
            break
    else:  # pragma: no cover
        raise AssertionError("未触发口令尝试限流")

    from app.core.cache import delete

    delete(f"share:pass:{share['id']}:-")  # 清理限流计数（同一进程缓存）


# ====================================================================== 3. 过期 / 撤销 / 次数
def test_share_expired_revoked_and_max_views(b3):
    from app.modules.task.models import TaskShare

    client = b3.client()

    # --- 人工把 expire_at 改成过去 → 410
    task = _create_task(b3)
    share = _create_share(b3, task["id"])
    db = b3.fresh()
    try:
        row = db.get(TaskShare, share["id"])
        row.expire_at = now_utc() - timedelta(minutes=1)
        db.commit()
    finally:
        db.close()
    resp = client.get(f"{BASE}/public/shares/{share['token']}")
    assert resp.status_code == 410
    assert resp.json()["code"] == "SHARE_EXPIRED"
    assert resp.json()["detail"]["reason"] == "expired"

    # 不存在 token → 404
    assert client.get(f"{BASE}/public/shares/not-a-real-token").status_code == 404

    # --- 撤销 → 410 revoked
    task2 = _create_task(b3)
    share2 = _create_share(b3, task2["id"])
    assert api_ok(client.get(f"{BASE}/public/shares/{share2['token']}"))["task_no"] == task2["task_no"]
    revoked = api_ok(client.delete(f"{BASE}/shares/{share2['id']}", headers=b3.headers("alice")))
    assert revoked["ok"] is True and revoked["revoked_at"]
    resp = client.get(f"{BASE}/public/shares/{share2['token']}")
    assert resp.status_code == 410 and resp.json()["detail"]["reason"] == "revoked"
    items = api_ok(client.get(f"{BASE}/tasks/{task2['id']}/shares", headers=b3.headers("alice")))
    assert items[0]["status"] == "revoked"

    # --- 访问次数上限
    task3 = _create_task(b3)
    share3 = _create_share(b3, task3["id"], max_views=2)
    assert client.get(f"{BASE}/public/shares/{share3['token']}").status_code == 200
    assert client.get(f"{BASE}/public/shares/{share3['token']}").status_code == 200
    over = client.get(f"{BASE}/public/shares/{share3['token']}")
    assert over.status_code == 410 and over.json()["detail"]["reason"] == "max_views"

    # --- 非创建人不能撤销别人的分享
    assert client.delete(f"{BASE}/shares/{share['id']}", headers=b3.headers("bob")).status_code in (403, 404)


# ====================================================================== 4. 脱敏 + 渲染
def test_public_share_masking_and_safe_html(b3):
    task = _create_task(b3, md=SENSITIVE_MD)
    share = _create_share(b3, task["id"], mask_sensitive=True, watermark=True)
    client = b3.client()

    data = api_ok(client.get(f"{BASE}/public/shares/{share['token']}"))
    html = data["content_html"]

    # 1) 敏感信息全部脱敏
    for secret in ("10.20.30.40", "192.168.1.5", "Sup3rSecret", "root123", "13812345678", "ops_team@example.com", "10.0.0.9"):
        assert secret not in html, f"泄漏敏感信息：{secret}"
    assert "***" in html
    assert "jdbc:" not in html

    # 2) 无脚本注入：原始 HTML 被转义为文本
    assert "<script" not in html.lower()
    assert "alert(1)" in html  # 文本保留但被转义为实体
    assert "<img src=x" not in html  # 原始 HTML 标签不会原样输出
    assert html.count("<script") == 0
    assert "&lt;script&gt;" in html

    # 3) Markdown 正常渲染（标题带锚点 id）
    assert re.search(r"<h1[ >]", html) and "处置单" in html
    assert re.search(r"<h2[ >]", html)  # 章节标题

    assert "<pre" in html or "<code>" in html

    # 4) 元信息
    assert data["watermark"] is True and data["notice"]
    assert data["mask_sensitive"] is True
    assert data["view_count"] == 1
    assert data["allow_download"] is False and "download_md" not in data

    # 5) 响应头安全策略
    resp = client.get(f"{BASE}/public/shares/{share['token']}")
    assert resp.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert resp.headers["Cache-Control"] == "no-store"
    assert "noindex" in resp.headers["X-Robots-Tag"]

    # 6) mask_sensitive=False 时不脱敏（管理员显式关闭）
    task2 = _create_task(b3, md=SENSITIVE_MD)
    share2 = _create_share(b3, task2["id"], mask_sensitive=False, allow_download=True)
    data2 = api_ok(client.get(f"{BASE}/public/shares/{share2['token']}"))
    assert "10.20.30.40" in data2["content_html"]
    assert "<script" not in data2["content_html"].lower()  # 即使关闭脱敏也禁止脚本
    assert data2["download_md"] and "10.20.30.40" in data2["download_md"]


def test_render_markdown_unit():
    """markdown_render 单元：脱敏规则与 XSS 防护（不走 HTTP）。"""
    from app.modules.task.markdown_render import detect_sensitive, mask_sensitive_text, render_markdown, safe_url

    text = "host 10.1.2.3:3306 password=abc123 jdbc:postgresql://u:p@h:5432/db 13900001111 a.b@c.com"
    masked = mask_sensitive_text(text)
    for leak in ("10.1.2.3", "abc123", "jdbc:", "13900001111", "a.b@c.com"):
        assert leak not in masked
    assert len(detect_sensitive(text)) >= 4

    html = render_markdown("# 标题\n\n<script>evil()</script>\n\n[跳转](javascript:alert(1))\n\n![x](http://ok/a.png)", mask=False)
    assert "<script" not in html.lower()
    assert "javascript:" not in html.lower()
    assert 'src="http://ok/a.png"' in html
    assert safe_url("javascript:alert(1)") is None
    assert safe_url("https://ok/a") == "https://ok/a"
    assert safe_url("/api/v1/files/1") == "/api/v1/files/1"
