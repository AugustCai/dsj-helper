"""图片识别建任务：识别 → 可人工修正 → 建任务（AI 不可用时的降级路径也必须完整可用）。"""
from __future__ import annotations

import base64
import io

import pytest

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _png_upload(db, user_id: int = 1):
    from app.modules.file import service as file_service

    return file_service.upload(
        db,
        data=PNG_1PX,
        filename="chat.png",
        mime="image/png",
        is_image=True,
        user_id=user_id,
        biz_type=None,
        biz_id=None,
    )


def test_recognize_degrades_without_ai(db):
    """AI 未启用：返回 needs_manual，不伪造任何聊天内容。"""
    from app.modules.ai import image_recognize

    f = _png_upload(db)
    db.commit()
    import asyncio

    out = asyncio.run(image_recognize.recognize(db, file_ids=[f["id"]], user_id=1))
    assert out["needs_manual"] is True
    assert out["degraded"] is True
    assert out["info"]["reporter"] == ""
    assert out["info"]["reported_at"] == ""
    assert "手工补充" in out["notice"]


def test_recognize_rejects_non_image(db):
    from app.core.errors import AppError
    from app.modules.file import service as file_service
    from app.modules.ai import image_recognize

    f = file_service.upload(db, data=b"hello", filename="a.txt", mime="text/plain", is_image=False, user_id=1, biz_type=None, biz_id=None)
    db.commit()
    import asyncio

    with pytest.raises(AppError):
        asyncio.run(image_recognize.recognize(db, file_ids=[f["id"]], user_id=1))


def test_recognize_parses_ai_json(db, monkeypatch):
    """模拟 AI 视觉返回：解析成 reporter/reported_at/problem/category/priority/tables。"""
    from app.modules.ai import image_recognize, provider

    f = _png_upload(db)
    db.commit()

    fake = {
        "kind": "chat",
        "reporter": "张三",
        "reported_at": "2026-12-04 09:30",
        "problem": "dws_order_daily 今天没有数据",
        "detail": "张三：订单表今天没数据\n李四：我看下上游",
        "category": "data_missing",
        "priority": "P2",
        "related_tables": ["dws.dws_order_daily"],
        "expected": "10 点前恢复",
        "confidence": 0.86,
    }

    async def fake_call_ai(db_, **kw):
        from app.modules.ai.provider import AiResult

        return AiResult(content=__import__("json").dumps(fake, ensure_ascii=False), model="vision-test", degraded=False, duration_ms=10)

    monkeypatch.setattr(provider, "call_ai", fake_call_ai)
    import asyncio

    out = asyncio.run(image_recognize.recognize(db, file_ids=[f["id"]], user_id=1))
    assert out["needs_manual"] is False
    assert out["info"]["reporter"] == "张三"
    assert out["info"]["reported_at"] == "2026-12-04 09:30"
    assert out["info"]["priority"] == "P2"
    assert out["info"]["related_tables"] == ["dws.dws_order_daily"]
    assert "dws_order_daily" in out["title"]


def test_create_task_from_recognized(db):
    from app.core.permissions import CurrentUser
    from app.modules.task.models import Task, TaskMember
    from app.modules.task import service as task_service

    f = _png_upload(db)
    db.commit()
    user = CurrentUser(id=1, username="admin", display_name="管理员", org_id=None, is_admin=True, roles=["admin"])
    info = {
        "reporter": "张三",
        "reported_at": "2026-12-04 09:30",
        "problem": "订单表没数据",
        "detail": "张三：订单表今天没数据",
        "priority": "P2",
        "related_tables": ["dws.dws_order_daily"],
        "expected": "10 点前恢复",
    }
    # docs/18 D13：运维任务不再生成 Markdown 正文，编辑器/正文链路属于专项任务
    # docs/22：建单必填分类，且分类一级必须与 task_type 一致（project → 专项分类）。
    # 本用例用 `db` 夹具（不像 b3 系列会种分类），所以这里显式种一次内置分类
    from app.db.seed_templates import seed_task_categories
    from app.modules.task.categories import get_default_category

    seed_task_categories(db)
    db.flush()
    project_cat = get_default_category(db, "project")
    assert project_cat is not None, "内置任务分类种子缺失"
    row = task_service.create_task_from_recognized(
        db, user, title="【图片反馈】订单表没数据", info=info, file_ids=[f["id"]],
        task_type="project", category_id=int(project_cat.id),
    )
    db.commit()

    task = db.get(Task, row.id)
    assert task.task_no.startswith("TSK-")
    assert "张三" in task.content_md and "订单表没数据" in task.content_md
    assert "## 四、结果" in task.content_md
    assert f"/api/v1/files/{f['id']}" in task.content_md  # 原图挂到正文
    assert db.query(TaskMember).filter(TaskMember.task_id == task.id, TaskMember.user_id == 1).count() >= 1

    from app.modules.file.models import FileObject

    obj = db.get(FileObject, f["id"])
    assert obj.biz_type == "task" and obj.biz_id == task.id
