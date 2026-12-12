"""AI 提示词可配置（docs/26）：注册表完整性 / 渲染 / 覆盖与恢复 / 接口权限。

守的边界：
1. **`${var}` 语法不与提示词里的 JSON 大括号冲突**（实测 `str.format()` 在 10 段里有 7 段 KeyError；
   如果这条退化成 `{}` 语法，管理员改一次提示词就会把 AI 输出格式改坏）；
2. **未知变量不抛异常**（管理员打错字不能变成 500）；
3. **清空 = 恢复默认**（不需要额外状态，也不会留下空提示词让 AI 收到空 system）；
4. **权限**：只读接口要 `sys.ai.read`，写接口要管理员。
"""
from __future__ import annotations

import pytest

from tests.test_b3_sample import api_ok, b3  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("b3")


# ====================================================================== 注册表
class TestRegistry:
    def test_every_spec_has_default(self):
        from app.modules.ai import prompt_registry as pr

        assert len(pr.PROMPT_SPECS) >= 10
        for spec in pr.PROMPT_SPECS:
            assert spec.default.strip(), f"{spec.key} 的出厂默认为空"
            assert spec.title and spec.description, f"{spec.key} 缺少给人看的标题/说明"
            assert spec.risk in ("low", "high")

    def test_keys_match_scene_labels(self):
        """每段提示词的 key 必须能在场景字典里查到中文名（否则调用日志的「场景」列是裸代码）。

        ⚠️ 这条守的是"加了新提示词却忘了登记场景名"——用户只会看到 `task_xxx` 这种代号（违反 F1 约定）。
        """
        from app.modules.ai import prompt_registry as pr
        from app.modules.ai.service import SCENE_LABELS

        missing = [s.key for s in pr.PROMPT_SPECS if s.key not in SCENE_LABELS]
        assert not missing, f"这些提示词的场景码没有中文名：{missing}"

    def test_no_duplicate_keys(self):
        from app.modules.ai import prompt_registry as pr

        keys = [s.key for s in pr.PROMPT_SPECS]
        assert len(keys) == len(set(keys)), "提示词 key 重复"

    def test_variables_declared_in_default_text(self):
        """声明了 `variables` 的提示词，其默认文本里必须真的出现 `${var}`（否则界面提示是误导）。"""
        from app.modules.ai import prompt_registry as pr

        for spec in pr.PROMPT_SPECS:
            for var in spec.variables:
                assert f"${{{var}}}" in spec.default, f"{spec.key} 声明了变量 {var} 但默认文本里没有占位符"


class TestRender:
    def test_json_braces_preserved(self):
        """**核心回归**：提示词里的 JSON 输出示例必须原样保留。"""
        from app.modules.ai import prompt_registry as pr

        out = pr.render_prompt(pr.PROMPT_SUBTASK_SPLIT, {})
        assert '{"steps":' in out
        out2 = pr.render_prompt(pr.PROMPT_PROBLEM_REVIEW, {})
        assert '{"status":' in out2

    def test_format_would_have_broken(self):
        """用反例证明"为什么不能用 str.format"：它在这些提示词上会抛 KeyError。"""
        from app.modules.ai import prompt_registry as pr

        with pytest.raises((KeyError, IndexError, ValueError)):
            pr.PROMPT_SUBTASK_SPLIT.format()  # noqa: P101

    def test_variables_substituted(self):
        from app.modules.ai import prompt_registry as pr

        out = pr.render_prompt(pr.PROMPT_IMAGE_TASK_GENERATE, {"facts": '{"a": 1}', "info": "补充"})
        assert '{"a": 1}' in out
        assert "补充" in out
        assert "${facts}" not in out
        assert "${info}" not in out

    def test_unknown_variable_kept_as_is(self):
        """管理员把 `${facts}` 打成 `${fats}` 时：**原样保留**，不抛异常。

        保留（而不是抛错）是刻意的：AI 会看到字面量 `${fats}`，日志里一眼能看出模板写错了；
        抛异常会让整个功能 500，排查成本更高。
        """
        from app.modules.ai import prompt_registry as pr

        assert pr.render_prompt("你好 ${fats}", {"facts": "X"}) == "你好 ${fats}"

    def test_non_string_variable_json_dumped(self):
        from app.modules.ai import prompt_registry as pr

        out = pr.render_prompt("事实：${facts}", {"facts": {"a": 1}})
        assert '{"a": 1}' in out

    def test_malformed_template_survives(self):
        from app.modules.ai import prompt_registry as pr

        # 结尾单个 `$` 是 Template 的非法语法，必须退回原文本而不是抛
        assert pr.render_prompt("结尾有个 $", {}) == "结尾有个 $"
        assert pr.render_prompt("", {}) == ""

    def test_all_defaults_render_without_error(self):
        """10 段默认提示词用空变量渲染都不能炸（新增提示词时的兜底检查）。"""
        from app.modules.ai import prompt_registry as pr

        for spec in pr.PROMPT_SPECS:
            out = pr.render_prompt(spec.default, {})
            assert out.strip(), f"{spec.key} 渲染后为空"


# ====================================================================== 读写
class TestOverride:
    def test_default_when_no_override(self, b3):
        from app.modules.ai import prompt_registry as pr

        assert pr.get_prompt(b3.db, "task_summary") == pr.PROMPT_TASK_SUMMARY

    def test_override_takes_effect(self, b3):
        from app.modules.ai import prompt_registry as pr

        pr.set_prompt(b3.db, "task_summary", "自定义的总结提示词")
        b3.db.commit()
        assert pr.get_prompt(b3.db, "task_summary") == "自定义的总结提示词"

    def test_empty_text_restores_default(self, b3):
        """**清空 = 恢复默认**（否则会存一个空 system，AI 直接收不到指令）。"""
        from app.modules.ai import prompt_registry as pr

        pr.set_prompt(b3.db, "task_summary", "自定义")
        b3.db.commit()
        assert pr.get_prompt(b3.db, "task_summary") == "自定义"

        pr.set_prompt(b3.db, "task_summary", "   ")
        b3.db.commit()
        assert pr.get_prompt(b3.db, "task_summary") == pr.PROMPT_TASK_SUMMARY

    def test_same_as_default_does_not_store(self, b3):
        """填回与出厂默认完全相同的内容 → 不写覆盖行（避免"看起来改过其实没改"）。"""
        from app.modules.ai import prompt_registry as pr

        stored = pr.set_prompt(b3.db, "task_summary", pr.PROMPT_TASK_SUMMARY)
        b3.db.commit()
        assert stored is False
        detail = pr.get_prompt_detail(b3.db, "task_summary")
        assert detail["customized"] is False

    def test_reset_prompt(self, b3):
        from app.modules.ai import prompt_registry as pr

        pr.set_prompt(b3.db, "report", "改过的")
        b3.db.commit()
        assert pr.get_prompt_detail(b3.db, "report")["customized"] is True

        pr.reset_prompt(b3.db, "report")
        b3.db.commit()
        assert pr.get_prompt_detail(b3.db, "report")["customized"] is False

    def test_reset_all(self, b3):
        from app.modules.ai import prompt_registry as pr

        pr.set_prompt(b3.db, "report", "A")
        pr.set_prompt(b3.db, "task_polish", "B")
        b3.db.commit()
        n = pr.reset_all_prompts(b3.db)
        b3.db.commit()
        assert n == 2
        assert all(not i["customized"] for i in pr.list_prompts(b3.db))

    def test_too_long_rejected(self, b3):
        from app.core.errors import AppError
        from app.modules.ai import prompt_registry as pr

        with pytest.raises(AppError):
            pr.set_prompt(b3.db, "report", "x" * (pr.MAX_PROMPT_LEN + 1))

    def test_unknown_key_rejected(self, b3):
        from app.core.errors import AppError
        from app.modules.ai import prompt_registry as pr

        with pytest.raises(AppError):
            pr.set_prompt(b3.db, "no_such_prompt", "x")

    def test_get_prompt_none_db_uses_default(self):
        """没有 session 时（worker/单测）也要能拿到出厂默认，不能崩。"""
        from app.modules.ai import prompt_registry as pr

        assert pr.get_prompt(None, "task_summary") == pr.PROMPT_TASK_SUMMARY

    def test_list_marks_customized(self, b3):
        from app.modules.ai import prompt_registry as pr

        pr.set_prompt(b3.db, "task_polish", "自定义润色")
        b3.db.commit()
        items = {i["key"]: i for i in pr.list_prompts(b3.db)}
        assert items["task_polish"]["customized"] is True
        assert items["task_polish"]["current"] == "自定义润色"
        assert items["task_polish"]["default"] == pr.PROMPT_TASK_POLISH
        only = pr.list_prompts(b3.db, only_customized=True)
        assert [i["key"] for i in only] == ["task_polish"]


# ====================================================================== 接口
class TestApi:
    def test_admin_lists_prompts(self, b3):
        body = api_ok(b3.client().get("/api/v1/system/ai-prompts", headers=b3.headers("admin")))
        assert body["total"] >= 10
        assert body["customized"] == 0

    def test_admin_updates_and_resets(self, b3):
        c = b3.client()
        h = b3.headers("admin")
        api_ok(c.put("/api/v1/system/ai-prompts/task_summary", json={"text": "新提示词"}, headers=h))
        body = api_ok(c.get("/api/v1/system/ai-prompts/task_summary", headers=h))
        assert body["customized"] is True
        assert body["current"] == "新提示词"

        api_ok(c.post("/api/v1/system/ai-prompts/task_summary/reset", headers=h))
        body = api_ok(c.get("/api/v1/system/ai-prompts/task_summary", headers=h))
        assert body["customized"] is False

    def test_reset_all_endpoint(self, b3):
        c = b3.client()
        h = b3.headers("admin")
        api_ok(c.put("/api/v1/system/ai-prompts/report", json={"text": "A"}, headers=h))
        api_ok(c.put("/api/v1/system/ai-prompts/task_polish", json={"text": "B"}, headers=h))
        body = api_ok(c.post("/api/v1/system/ai-prompts/reset-all", headers=h))
        assert body["removed"] == 2

    def test_unknown_key_404(self, b3):
        r = b3.client().get("/api/v1/system/ai-prompts/nope", headers=b3.headers("admin"))
        assert r.status_code == 404

    def test_static_routes_not_swallowed(self, b3):
        """`/system/ai-prompts/reset-all` 与 `/system/ai-logs/stats` 这类静态路径不能被 `{key}` 抢占。"""
        c = b3.client()
        h = b3.headers("admin")
        api_ok(c.get("/api/v1/system/ai-logs/stats", headers=h))
        body = api_ok(c.get("/api/v1/system/ai-prompts", headers=h))
        assert body["total"] >= 10

    def test_operator_forbidden(self, b3):
        """运维人员没有 sys.ai.read，读也不能读。"""
        r = b3.client().get("/api/v1/system/ai-prompts", headers=b3.headers("alice"))
        assert r.status_code == 403

    def test_write_requires_admin(self, b3):
        """授了读权限也不能改：写接口只认管理员。"""
        from tests.test_b3_sample import _assign_role, _make_role_with_perms

        _assign_role(
            b3.db,
            b3.users["alice"]["id"],
            _make_role_with_perms(b3.db, code="ai_reader", data_scope="SELF", perm_codes=["menu:sys.ai", "ai:view"]),
        )
        b3.db.commit()
        c = b3.client()
        h = b3.headers("alice")
        api_ok(c.get("/api/v1/system/ai-prompts", headers=h))  # 读可以
        r = c.put("/api/v1/system/ai-prompts/task_summary", json={"text": "x"}, headers=h)
        assert r.status_code == 403  # 写不行
