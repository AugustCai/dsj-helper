"""周报二维码（按模块）/「改内容后再生成」/「难题与痛点」自动生成。

覆盖：
- 纯 Python QR 生成器：中文纯文本编码、SVG 输出、L 级容量上限、超长拒绝、确定性；
- `GET /reports/{id}/qrcode`：登录 + 可见性校验，按**模块（`## 章节`）**返回各模块纯文本 + SVG；
- 单模块超容量不整体报错（标 `over_capacity`），其它模块照常生成；
- `POST /reports/{id}/qrcode`：对编辑后的文本重新生成二维码（不落库不改正文），空/超长 422；
- 生成中 409 `REPORT_NOT_READY`；删除后 404；
- 周报生成时「难题与痛点」自动取"做了很久的任务"的最后一条处理记录。
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.report_fixtures import drain_worker, make_task

BASE = "/api/v1"


# ====================================================================== QR 生成器
def test_qrcode_svg_encodes_chinese_plain_text():
    from app.modules.report import qrcode_svg

    text = "周报\n本周完成工作：巡检 3 次，处理 2 个告警。"
    qr = qrcode_svg.encode(text, ecl="L")
    assert qr.size == qr.version * 4 + 17
    assert qr.version >= 1
    svg = qrcode_svg.to_svg(qr)
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert '<path d="M' in svg
    assert 'fill="#111827"' in svg
    # 同一内容生成结果稳定（同版本 + 同掩码）
    assert qrcode_svg.svg_for_text(text) == qrcode_svg.svg_for_text(text)


def test_qrcode_capacity_and_overlong():
    from app.modules.report import qrcode_svg

    assert qrcode_svg.capacity_bytes("L") == 2953
    # 刚好到 L 级上限可以编码；多 1 字节拒绝（不截断）
    assert qrcode_svg.encode("x" * 2953, ecl="L").version == 40
    with pytest.raises(ValueError):
        qrcode_svg.encode("x" * 2954, ecl="L")
    with pytest.raises(ValueError):
        qrcode_svg.encode("")
    with pytest.raises(ValueError):
        qrcode_svg.encode("abc", ecl="Z")
    with pytest.raises(ValueError):
        qrcode_svg.capacity_bytes("Z")


# ====================================================================== 模块拆分
def test_split_sections_builds_plain_text_per_module():
    """按 `## 标题` 拆模块：title + 纯文本正文；`## *标题` 的 `*` 不算标题内容。"""
    from app.modules.report.share import split_sections

    md = (
        "# 周报\n\n**工作周报日期：** 十二月第四周\n\n"
        "## 本周完成工作\n\n完成 **3** 项任务：\n\n- A 任务\n- B 任务\n\n"
        "## *本周工作中遇到的难题与痛点\n\n无\n"
    )
    secs = split_sections(md)
    assert [s["title"] for s in secs] == ["本周完成工作", "本周工作中遇到的难题与痛点"]
    assert secs[0]["text"] == "本周完成工作\n完成 3 项任务：\n\n· A 任务\n· B 任务"
    assert secs[1]["text"] == "本周工作中遇到的难题与痛点\n无"
    # 没有 ## 章节 → 整体作为单个模块「全文」
    fallback = split_sections("# 周报\n\n只有正文")
    assert fallback == [{"title": "全文", "text": "周报\n\n只有正文"}]
    assert split_sections("") == []


# ====================================================================== 接口
def test_qrcode_endpoint_returns_sections_with_plain_text(rp):
    from app.modules.report import qrcode_svg

    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="本周干完的活", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)

    # 未登录不能生成二维码
    assert c.get(f"{BASE}/reports/{rid}/qrcode").status_code == 401
    assert c.post(f"{BASE}/reports/{rid}/qrcode", json={"text": "x"}).status_code == 401

    detail = c.get(f"{BASE}/reports/{rid}", headers=rp.headers("alice")).json()
    assert detail["content_md"]
    cap = qrcode_svg.capacity_bytes("L")

    resp = c.get(f"{BASE}/reports/{rid}/qrcode", headers=rp.headers("alice"))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["report_id"] == rid
    assert body["capacity"] == cap
    sections = body["sections"]
    titles = [s["title"] for s in sections]
    # 按周报的每个模块（## 章节）生成
    assert titles == ["本周完成工作", "下周工作计划", "本周工作总结", "本周工作中遇到的难题与痛点"]
    for sec in sections:
        assert sec["text"].startswith(sec["title"] + "\n")
        assert "http://" not in sec["text"] and "https://" not in sec["text"]
        assert sec["bytes"] == len(sec["text"].encode("utf-8"))
        assert sec["bytes"] <= sec["capacity"] == cap
        assert sec["over_capacity"] is False
        # 每个模块二维码编码的是该模块自己的纯文本（不是整篇、不是链接）
        assert sec["svg"] == qrcode_svg.svg_for_text(sec["text"], ecl="L")

    # 他人不可见（无 view:all/view:team 的受限用户）→ 404，不暴露存在性
    from app.core.security import create_access_token, hash_password
    from app.modules.user.models import SysPermission, SysRole, SysRolePermission, SysUser, SysUserRole
    from sqlalchemy import select

    role = SysRole(code="report_qr_limited", name="受限", data_scope="SELF", is_builtin=False, sort=9)
    db.add(role)
    db.flush()
    perm = db.execute(select(SysPermission).where(SysPermission.code == "menu:report")).scalars().first()
    if perm is None:
        perm = SysPermission(code="menu:report", name="report", module="report")
        db.add(perm)
        db.flush()
    db.add(SysRolePermission(role_id=int(role.id), permission_id=int(perm.id)))
    other = SysUser(username="report_qr_other", display_name="其他人", password_hash=hash_password("x"), is_admin=False, status=1)
    db.add(other)
    db.flush()
    db.add(SysUserRole(user_id=int(other.id), role_id=int(role.id)))
    db.commit()
    other_headers = {"Authorization": f"Bearer {create_access_token(str(other.id))}"}
    assert c.get(f"{BASE}/reports/{rid}/qrcode", headers=other_headers).status_code == 404
    assert c.post(f"{BASE}/reports/{rid}/qrcode", json={"text": "x"}, headers=other_headers).status_code == 404

    # 原来"扫码打开网页"的公开只读页已移除（404）
    assert c.get(f"{BASE}/public/reports/{rid}.xxxxxxxxxxxxxxxxxxxxxx").status_code == 404

    # 删除后不能再生成
    c.delete(f"{BASE}/reports/{rid}", headers=rp.headers("alice"))
    assert c.get(f"{BASE}/reports/{rid}/qrcode", headers=rp.headers("alice")).status_code == 404
    assert c.post(f"{BASE}/reports/{rid}/qrcode", json={"text": "x"}, headers=rp.headers("alice")).status_code == 404


def test_qrcode_regenerate_after_editing_text(rp):
    """「改内容后再生成」：POST 传编辑后的文本，二维码编码的正是改后的文本。"""
    from app.modules.report import qrcode_svg

    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="本周干完的活", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)

    custom = "本周工作总结\n临时改过的总结内容：完成巡检 3 次，一切正常。"
    resp = c.post(
        f"{BASE}/reports/{rid}/qrcode",
        json={"text": custom, "title": "本周工作总结"},
        headers=rp.headers("alice"),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["report_id"] == rid
    assert body["title"] == "本周工作总结"
    assert body["text"] == custom
    assert body["bytes"] == len(custom.encode("utf-8"))
    assert body["capacity"] == qrcode_svg.capacity_bytes("L")
    assert body["svg"] == qrcode_svg.svg_for_text(custom, ecl="L")
    # 改内容只影响二维码，不落库：周报正文保持原样
    detail = c.get(f"{BASE}/reports/{rid}", headers=rp.headers("alice")).json()
    assert "临时改过的总结内容" not in detail["content_md"]

    # 空内容 → 422
    assert c.post(f"{BASE}/reports/{rid}/qrcode", json={"text": "   "}, headers=rp.headers("alice")).status_code == 422
    # 未知字段 → 422（extra="forbid"）
    assert (
        c.post(f"{BASE}/reports/{rid}/qrcode", json={"text": "x", "foo": 1}, headers=rp.headers("alice")).status_code
        == 422
    )


def test_qrcode_section_over_capacity_flagged_not_fatal(rp):
    """单个模块超出 L 级容量（2953 字节）：接口不整体报错，该模块标 over_capacity；改短后 POST 可成功。"""
    from app.modules.report import qrcode_svg
    from app.modules.report.models import Report

    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="本周干完的活", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)

    row = db.get(Report, rid)
    row.content_md = "# 长周报\n\n## 本周完成工作\n\n" + "很长的内容。" * 700 + "\n\n## 下周工作计划\n\n正常计划"
    db.commit()

    resp = c.get(f"{BASE}/reports/{rid}/qrcode", headers=rp.headers("alice"))
    assert resp.status_code == 200, resp.text
    secs = resp.json()["sections"]
    assert [s["title"] for s in secs] == ["本周完成工作", "下周工作计划"]
    long_sec, ok_sec = secs
    assert long_sec["over_capacity"] is True
    assert long_sec["svg"] == ""
    assert long_sec["bytes"] > long_sec["capacity"] == qrcode_svg.capacity_bytes("L")
    assert ok_sec["over_capacity"] is False
    assert ok_sec["bytes"] <= ok_sec["capacity"]
    assert ok_sec["svg"] == qrcode_svg.svg_for_text(ok_sec["text"], ecl="L")

    # 直接拿超长文本去生成 → 422 明确提示，不悄悄截断
    overlong = "很长的内容。" * 700
    bad = c.post(f"{BASE}/reports/{rid}/qrcode", json={"text": overlong}, headers=rp.headers("alice"))
    assert bad.status_code == 422, bad.text
    assert "超过二维码容量上限" in bad.text
    # 删减后能生成
    short = "很长的内容。" * 10
    ok = c.post(f"{BASE}/reports/{rid}/qrcode", json={"text": short}, headers=rp.headers("alice"))
    assert ok.status_code == 200, ok.text
    assert ok.json()["svg"] == qrcode_svg.svg_for_text(short, ecl="L")


def test_qrcode_conflict_while_generating(rp):
    """周报还在生成中 → 409，不生成半成品二维码（GET / POST 一致）。"""
    from app.modules.report.models import Report

    db = rp.db
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    row = db.get(Report, rid)
    row.queue_status = "running"
    db.commit()
    resp = c.get(f"{BASE}/reports/{rid}/qrcode", headers=rp.headers("alice"))
    assert resp.status_code == 409, resp.text
    assert "REPORT_NOT_READY" in resp.text
    resp = c.post(f"{BASE}/reports/{rid}/qrcode", json={"text": "x"}, headers=rp.headers("alice"))
    assert resp.status_code == 409, resp.text
    assert "REPORT_NOT_READY" in resp.text


# ====================================================================== 难题与痛点自动生成
def test_weekly_report_pain_points_from_long_task(rp):
    from app.core.timeutil import now_utc
    from app.modules.task.models import TaskProgress

    db = rp.db
    aid = rp.users["alice"]["id"]
    task = make_task(db, owner_id=aid, title="交易库巡检表未更新排查", closed=True, created_offset_days=5)
    # 最后一条处理记录（最新）应被填进「难题与痛点」
    db.add(
        TaskProgress(
            task_id=int(task.id),
            actor_id=aid,
            action="process",
            content="最终确认：切换备用链路后恢复同步",
            created_at=now_utc() - timedelta(minutes=5),
        )
    )
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)

    detail = c.get(f"{BASE}/reports/{rid}", headers=rp.headers("alice")).json()
    assert "交易库巡检表未更新排查" in detail["content_md"]
    assert "最后处理记录：最终确认：切换备用链路后恢复同步" in detail["content_md"]
    assert "历时" in (detail["pain_points"] or "")


def test_weekly_report_pain_points_default_when_no_long_task(rp):
    """短任务（当天创建当天关闭）不会进「难题与痛点」，保持默认「无」。"""
    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="当天搞定的小事", closed=True, created_offset_days=0)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)
    detail = c.get(f"{BASE}/reports/{rid}", headers=rp.headers("alice")).json()
    assert (detail["pain_points"] or "").strip() == "无"


def test_last_progress_skips_system_records():
    """「最后处理记录」跳过【自动流转】和【实施步骤】这类系统噪音，取最近一条人工内容。"""
    from types import SimpleNamespace

    from app.modules.report.item_service import _last_progress_text

    logs = [
        SimpleNamespace(content="人工排查：定位为源库长事务", note=None, summary=None),
        SimpleNamespace(content="【实施步骤】「排查链路」指派给 cai", note=None, summary=None),
        SimpleNamespace(content="【自动流转】子任务开始处理，主任务自动流转", note=None, summary=None),
        SimpleNamespace(content="   ", note=None, summary=None),
    ]
    assert _last_progress_text(logs) == "人工排查：定位为源库长事务"
    assert _last_progress_text([SimpleNamespace(content="【实施步骤】「x」完成", note=None, summary=None)]) is None
