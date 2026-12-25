"""周报二维码（纯文本全文）/ 「难题与痛点」自动生成（2026-12-25 用户需求）。

覆盖：
- 纯 Python QR 生成器：中文纯文本编码、SVG 输出、L 级容量上限、超长拒绝、确定性；
- `GET /reports/{id}/qrcode`：登录 + 可见性校验，二维码内容 = 周报**纯文本全文**（不是链接/网页）；
- 超长内容明确报 422（不悄悄截断）；删除后 404；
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


# ====================================================================== 接口
def test_qrcode_endpoint_encodes_plain_text(rp):
    from app.modules.report import qrcode_svg
    from app.modules.report.render_text import markdown_to_plain

    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="本周干完的活", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)

    # 未登录不能生成二维码
    assert c.get(f"{BASE}/reports/{rid}/qrcode").status_code == 401

    detail = c.get(f"{BASE}/reports/{rid}", headers=rp.headers("alice")).json()
    expected_text = markdown_to_plain(detail["content_md"] or "").strip()
    assert expected_text and "本周完成工作" in expected_text

    resp = c.get(f"{BASE}/reports/{rid}/qrcode", headers=rp.headers("alice"))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # 二维码承载的是周报纯文本全文，不是 URL
    assert body["text"] == expected_text
    assert "http://" not in body["text"] and "https://" not in body["text"]
    assert "url" not in body
    assert body["bytes"] == len(expected_text.encode("utf-8"))
    assert body["capacity"] == qrcode_svg.capacity_bytes("L")
    assert body["bytes"] <= body["capacity"]
    assert body["svg"] == qrcode_svg.svg_for_text(expected_text, ecl="L")

    # 原来"扫码打开网页"的公开只读页已移除（404）
    assert c.get(f"{BASE}/public/reports/{rid}.xxxxxxxxxxxxxxxxxxxxxx").status_code == 404

    # 删除后不能再生成
    c.delete(f"{BASE}/reports/{rid}", headers=rp.headers("alice"))
    assert c.get(f"{BASE}/reports/{rid}/qrcode", headers=rp.headers("alice")).status_code == 404


def test_qrcode_endpoint_rejects_overlong_text(rp):
    """周报正文超出二维码 L 级容量（2953 字节）→ 422 明确提示，不悄悄截断。"""
    from app.modules.report.models import Report

    db = rp.db
    aid = rp.users["alice"]["id"]
    make_task(db, owner_id=aid, title="本周干完的活", closed=True)
    db.commit()
    c = rp.client()
    rid = c.post(f"{BASE}/reports", json={}, headers=rp.headers("alice")).json()["report_id"]
    drain_worker(db)

    row = db.get(Report, rid)
    row.content_md = "# 长周报\n\n" + "很长的内容。" * 700  # > 2953 字节
    db.commit()

    resp = c.get(f"{BASE}/reports/{rid}/qrcode", headers=rp.headers("alice"))
    assert resp.status_code == 422, resp.text
    assert "超过二维码容量上限" in resp.text


def test_qrcode_conflict_while_generating(rp):
    """周报还在生成中 → 409，不生成半成品二维码。"""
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
