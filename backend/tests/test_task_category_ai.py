"""分类模板 AI 草稿（docs/22 §4.7 / §8.1 风险表，测试计划 §9）。

覆盖（**AI 必须可降级**，AGENTS.md §5.7）：

- AI 正常返回 JSON → 结果结构化，`degraded=false`；
- AI 输出 **6 个变量** → 后端二次规整**截断到 5 个**、正文里多余占位删掉、`warnings` 非空；
- AI 关闭（`AI_ENABLED=false`，测试夹具默认）→ `degraded=true` + 规则骨架，**绝不报错**；
- AI 返回非 JSON → 降级不报错（内容退回骨架）；
- AI 输出 `{% %}` 控制语句 → 剔除（不 422 丢用户草稿）；
- AI 输出非法变量名 → 自动改名 + warnings；
- 调用日志写 `biz_type=task_category_draft`（进 AI 调用详情与场景字典）；
- 结果**不落库**（草稿页由用户确认后才保存）；
- 建单弹窗的 `POST /tasks/ai-draft` 同样可降级。
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.modules.task import categories as cat
from tests.test_b3_sample import api_ok, b3, category_id_of  # noqa: F401 - fixture

BASE = "/api/v1"


# ====================================================================== AI 桩
class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeAsyncClient:
    """替换 httpx.AsyncClient：记录请求体，返回固定响应（参考 test_ai_config_logs.py）。"""

    calls: list[dict] = []
    content: str = ""

    def __init__(self, *a, **kw) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        _FakeAsyncClient.calls.append({"url": url, "headers": headers, "json": json})
        return _FakeResponse(
            {
                "choices": [{"message": {"content": _FakeAsyncClient.content}}],
                "usage": {"prompt_tokens": 21, "completion_tokens": 34},
            }
        )


@pytest.fixture()
def ai_on(b3, monkeypatch):
    """打开 AI（写库配置 + 假 HTTP），返回假客户端；用例结束后清熔断。"""
    import httpx

    from app.modules.ai import provider as ai_provider

    _FakeAsyncClient.calls = []
    _FakeAsyncClient.content = json.dumps({"name_suggestion": "x", "content_template": "y"}, ensure_ascii=False)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    ai_provider.save_config(
        b3.db,
        {
            "enabled": True,
            "provider": "deepseek",
            "base_url": "http://127.0.0.1:9/v1",
            "api_key": "sk-test",
            "model": "deepseek-chat",
            "temperature": 0.4,
        },
        user_id=None,
    )
    b3.db.commit()
    ai_provider.clear_caches()
    yield _FakeAsyncClient
    ai_provider.clear_caches()


def _draft(b3, who: str = "admin", **payload) -> dict:
    body = {"brief": "数据授权类任务，需要填写申请人、权限范围、生效时间，处理结论写后面"}
    body.update(payload)
    resp = b3.client().post(f"{BASE}/task-categories/ai-draft", json=body, headers=b3.headers(who))
    return api_ok(resp)


def _ai_logs(b3, biz_type: str = "task_category_draft") -> list:
    from app.modules.ai.models import AiCallLog

    db = b3.fresh()
    try:
        return list(db.execute(select(AiCallLog).where(AiCallLog.biz_type == biz_type)).scalars().all())
    finally:
        db.close()


# ====================================================================== AI 正常返回
def test_ai_returns_structured_draft(b3, ai_on):
    ai_on.content = json.dumps(
        {
            "name_suggestion": "数据授权",
            "description": "授权申请、权限变更、回收",
            "content_template": "申请人：{{applicant}}\n所需权限：{{scope}}\n生效时间：{{effective_date}}",
            "variables": [
                {"name": "applicant", "label": "申请人", "type": "text", "required": True},
                {"name": "scope", "label": "所需权限", "type": "textarea", "required": True},
                {"name": "effective_date", "label": "生效时间", "type": "date", "required": False},
            ],
        },
        ensure_ascii=False,
    )
    data = _draft(b3, task_type="ops", category_name="数据授权")
    assert data["degraded"] is False
    assert data["model"] == "deepseek-chat"
    assert data["name_suggestion"] == "数据授权"
    assert data["description"] == "授权申请、权限变更、回收"
    assert data["content_template"].startswith("申请人：{{ applicant }}") or data[
        "content_template"
    ].startswith("申请人：{{applicant}}")
    assert [v["name"] for v in data["variables"]] == ["applicant", "scope", "effective_date"]
    assert data["task_type"] == "ops"
    assert data["warnings"] == [], f"合规输出不应有告警：{data['warnings']}"


def test_ai_request_uses_configured_temperature(b3, ai_on):
    """温度不写死（AGENTS.md §5.7）：请求体沿用「AI 配置」保存的值。"""
    _draft(b3)
    assert ai_on.calls, "应当真的发起了一次 AI 请求"
    body = ai_on.calls[-1]["json"]
    assert body is not None
    payload = json.dumps(body, ensure_ascii=False)
    assert "0.4" in payload, f"用配置温度 0.4，请求体：{payload[:400]}"
    # 场景提示词里要带上用户的一句话描述（AI 据此生成）
    assert "数据授权" in payload


def test_ai_truncates_six_variables_to_five(b3, ai_on):
    """§8.1：变量 >5 时**取前 5 个并重写正文**（而不是 422 把草稿甩给用户）。"""
    names = [f"v{i}" for i in range(1, 7)]
    template = "\n".join(f"字段{i}：{{{{ {n} }}}}" for i, n in enumerate(names, start=1))
    ai_on.content = json.dumps(
        {
            "name_suggestion": "六变量",
            "description": "变量过多",
            "content_template": template,
            "variables": [{"name": n, "label": f"字段{i}", "type": "text"} for i, n in enumerate(names, start=1)],
        },
        ensure_ascii=False,
    )
    data = _draft(b3)
    assert len(data["variables"]) == cat.MAX_VARIABLES == 5
    assert [v["name"] for v in data["variables"]] == names[:5]
    assert "v6" not in data["content_template"], "被丢弃变量的占位必须从正文删掉（否则保存时会 422 UNDECLARED）"
    assert data["warnings"], "截断必须告知用户（前端提示）"
    assert any("变量" in w for w in data["warnings"])


def test_ai_result_is_saveable_after_truncation(b3, ai_on):
    """规整后的草稿必须能**直接保存**（否则「AI 生成 → 保存」这条路走不通）。"""
    names = [f"f{i}" for i in range(8)]
    ai_on.content = json.dumps(
        {
            "name_suggestion": "多变量",
            "content_template": "\n".join("{{ %s }}" % n for n in names),
            "variables": [{"name": n, "label": n} for n in names],
        },
        ensure_ascii=False,
    )
    data = _draft(b3)
    saved = api_ok(
        b3.client().post(
            f"{BASE}/task-categories",
            json={
                "task_type": "ops",
                "name": data["name_suggestion"],
                "description": data["description"],
                "content_template": data["content_template"],
                "variables": data["variables"],
            },
            headers=b3.headers("admin"),
        ),
        201,
    )
    assert saved["variable_count"] == 5


def test_ai_strips_jinja_control_statements(b3, ai_on):
    """`{% %}` 剔除而不是 422（草稿页允许用户手工修正后再保存）。"""
    ai_on.content = json.dumps(
        {
            "name_suggestion": "带控制语句",
            "content_template": "现象：{{issue}}\n{% if x %}建议：补数{% endif %}",
            "variables": [{"name": "issue", "label": "现象"}],
        },
        ensure_ascii=False,
    )
    data = _draft(b3)
    assert "{%" not in data["content_template"]
    assert "%}" not in data["content_template"]
    assert "现象：{{ issue }}" in data["content_template"] or "现象：{{issue}}" in data["content_template"]
    assert "建议：补数" in data["content_template"], "只删语句本身，保留其余文字"


def test_ai_renames_illegal_variable_names(b3, ai_on):
    ai_on.content = json.dumps(
        {
            "name_suggestion": "非法变量名",
            "content_template": "申请人：{{ 申请人 }}\n标题：{{title}}",
            "variables": [{"name": "申请人", "label": "申请人", "type": "text"}],
        },
        ensure_ascii=False,
    )
    data = _draft(b3)
    names = [v["name"] for v in data["variables"]]
    assert names and cat.VARIABLE_NAME_RE.match(names[0]), f"非法变量名必须自动改名：{names}"
    assert "{{ 申请人 }}" not in data["content_template"]
    assert any("改名" in w for w in data["warnings"])


# ====================================================================== 降级路径
def test_ai_disabled_returns_degraded_skeleton(b3):
    """夹具默认 `AI_ENABLED=false` → 规则骨架，**绝不报错阻塞**。"""
    data = _draft(b3, task_type="ops", brief="数据治理类，需要填写问题现象、影响范围")
    assert data["degraded"] is True
    assert data["content_template"], "降级也必须有可用骨架"
    assert "问题现象：" in data["content_template"], "运维骨架：问题现象/影响范围/处理方式/验证结果"
    assert "影响范围：" in data["content_template"]
    assert data["warnings"], "降级必须给前端提示"
    assert data["name_suggestion"], "降级也要有名称建议"


def test_ai_disabled_project_skeleton(b3):
    data = _draft(b3, task_type="project", brief="专项推进类模板")
    assert data["degraded"] is True
    assert "# {{title}}" in data["content_template"], "专项骨架是 Markdown（标题 + 背景/计划）"
    assert "{{reporter}}" in data["content_template"]


def test_ai_returns_non_json_degrades_without_error(b3, ai_on):
    """AI 返回非 JSON → 降级，不报错（不能 500）。"""
    ai_on.content = "抱歉，我只能用自然语言描述：请写问题现象和影响范围。"
    data = _draft(b3)
    assert data["degraded"] is True
    assert data["content_template"], "必须回落到骨架，不能返回空正文"
    assert data["warnings"]


def test_ai_returns_empty_content_degrades(b3, ai_on):
    ai_on.content = json.dumps({"name_suggestion": "空", "content_template": "", "variables": []})
    data = _draft(b3)
    assert data["degraded"] is True, "没拿到正文 → 用骨架并标降级"
    assert data["content_template"]


def test_ai_transport_failure_degrades(b3, ai_on, monkeypatch):
    """AI 接口抛异常 → 规则骨架 + 不 500。"""
    from app.modules.ai import provider as ai_provider

    async def _boom(*a, **kw):
        raise RuntimeError("network down")

    monkeypatch.setattr(ai_provider, "call_ai", _boom)
    data = _draft(b3)
    assert data["degraded"] is True
    assert data["content_template"]
    assert any("AI" in w for w in data["warnings"])


# ====================================================================== 调用日志 / 不落库
def test_ai_call_log_written_with_scene(b3, ai_on):
    ai_on.content = json.dumps(
        {"name_suggestion": "日志检查", "content_template": "现象：", "variables": []}, ensure_ascii=False
    )
    _draft(b3)
    logs = _ai_logs(b3)
    assert len(logs) == 1, f"应写且只写一条 task_category_draft 日志，实际 {len(logs)}"
    log = logs[0]
    assert log.status == "success"
    assert "数据授权" in (log.prompt or ""), "提示词要落库供「AI 调用详情」排查"
    assert log.prompt_tokens == 21 and log.completion_tokens == 34
    assert log.temperature == 0.4, "温度沿用配置值（不写死）"
    assert log.user_id == b3.users["admin"]["id"]

    # 场景字典能识别该 biz_type（docs/22 §4.7）
    from app.modules.ai import service as ai_service

    scenes = ai_service.scene_dict() if hasattr(ai_service, "scene_dict") else None
    if scenes is not None:
        codes = {s.get("code") or s.get("value") for s in scenes}
        assert "task_category_draft" in codes


def test_ai_draft_does_not_persist(b3, ai_on):
    """结果**不自动保存**：前端填进编辑器、用户确认后才落库（§4.7）。"""
    from app.modules.task.models import TaskCategory

    ai_on.content = json.dumps(
        {"name_suggestion": "不该落库", "content_template": "X：", "variables": []}, ensure_ascii=False
    )
    before = b3.client().get(f"{BASE}/task-categories", headers=b3.headers("admin")).json()["total"]
    _draft(b3)
    after = b3.client().get(f"{BASE}/task-categories", headers=b3.headers("admin")).json()["total"]
    assert after == before
    db = b3.fresh()
    try:
        assert (
            db.execute(select(TaskCategory).where(TaskCategory.name == "不该落库")).scalars().first() is None
        )
    finally:
        db.close()


def test_ai_degraded_still_writes_call_log(b3):
    """AI 关闭也必须留痕（status=skipped），否则「为什么没生成」无从排查。"""
    _draft(b3)
    logs = _ai_logs(b3)
    assert logs, "降级也要写 ai_call_log"
    assert logs[-1].status in ("skipped", "degraded")


# ====================================================================== 入参校验
def test_ai_draft_brief_min_length(b3):
    resp = b3.client().post(
        f"{BASE}/task-categories/ai-draft", json={"brief": "短"}, headers=b3.headers("admin")
    )
    assert resp.status_code == 422, resp.text


def test_ai_draft_invalid_task_type(b3):
    resp = b3.client().post(
        f"{BASE}/task-categories/ai-draft", json={"brief": "数据授权模板", "task_type": "other"}, headers=b3.headers("admin")
    )
    assert resp.status_code == 422, resp.text


def test_ai_draft_max_variables_clamped(b3):
    """`max_variables` 只能钳制到 ≤5（schema 已 `le=5`）。"""
    resp = b3.client().post(
        f"{BASE}/task-categories/ai-draft",
        json={"brief": "数据授权模板", "max_variables": 9},
        headers=b3.headers("admin"),
    )
    assert resp.status_code == 422, resp.text


# ====================================================================== 建单弹窗 ai-draft（§4.7 第二个接口）
def test_task_ai_draft_with_category_template(b3):
    data = api_ok(
        b3.client().post(
            f"{BASE}/tasks/ai-draft",
            json={"brief": "交易库订单表要接入数仓", "category_id": category_id_of(b3, "ops_ingest")},
            headers=b3.headers("alice"),
        )
    )
    assert data["title"], "标题取一句话的前半段"
    assert data["content"], "正文按分类模板铺开（系统变量已填、业务变量留空）"
    assert "接入对象：" in data["content"]
    assert data["category_id"] == category_id_of(b3, "ops_ingest")
    assert data["degraded"] is True, "AI 未启用 → 降级"
    assert data["task_type"] == "ops"


def test_task_ai_draft_without_category_uses_generic_skeleton(b3):
    data = api_ok(
        b3.client().post(
            f"{BASE}/tasks/ai-draft", json={"brief": "帮我看下订单表为什么没数据"}, headers=b3.headers("alice")
        )
    )
    assert data["category_id"] is None
    assert data["content"].startswith("问题描述："), "无分类用通用骨架（ops）"
    assert "订单表" in data["content"]


def test_task_ai_draft_unknown_category_422(b3):
    resp = b3.client().post(
        f"{BASE}/tasks/ai-draft", json={"brief": "随便写点东西", "category_id": 7654321}, headers=b3.headers("alice")
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "CATEGORY_NOT_FOUND"


def test_task_ai_draft_project_type(b3):
    data = api_ok(
        b3.client().post(
            f"{BASE}/tasks/ai-draft",
            json={"brief": "口径治理专项", "category_id": category_id_of(b3, "project_governance")},
            headers=b3.headers("alice"),
        )
    )
    assert data["task_type"] == "project"
    assert data["content"].startswith("# "), "专项骨架是 Markdown 标题"


def test_task_ai_draft_does_not_create_task(b3):
    before = b3.client().get(f"{BASE}/tasks", headers=b3.headers("alice")).json()["total"]
    api_ok(
        b3.client().post(f"{BASE}/tasks/ai-draft", json={"brief": "随便一句话"}, headers=b3.headers("alice"))
    )
    after = b3.client().get(f"{BASE}/tasks", headers=b3.headers("alice")).json()["total"]
    assert after == before, "ai-draft 只出草稿，不落库"
