"""Markdown → 纯文本（docs/25 §6.4.1「整篇复制」）。

用户的三个场景（2026-12-12 确认）：
1. **纯文本**复制到剪贴板（钉钉/微信可直接粘）；
2. **只复制正文**，不含姓名/生成时间页脚；
3. 编辑态能复制当前编辑器内容（由接口 `POST /reports/plain` 保证不落库）。
"""
from __future__ import annotations

import pytest

from app.modules.report.render_text import markdown_to_plain

SAMPLE = """# 周报

**工作周报日期：** 十二月第二周（12-07 ~ 12-13）

## 本周完成工作

| 任务分类 | 任务 | 结果 | 完成时间 |
|----------|------|------|----------|
| 运维任务 / 数据巡检 | TSK-20261208-0003 交易库巡检表未更新排查 | 已完成 | 12-09 14:20 |
| 运维任务 / 配置变更 | TSK-20261210-0011 扩分区维护 | 已提交待确认 | 12-11 17:05 |

## 下周工作计划

（待填写）

## 本周工作总结

本周共完成 2 项任务。

## *本周工作中遇到的难题与痛点

无
"""


def test_basic_structure():
    out = markdown_to_plain(SAMPLE)
    assert out.startswith("周报")
    # 标题不带 #
    assert "# " not in out and "\n## " not in out
    # 粗体去掉，且中文冒号后不留空格
    assert "工作周报日期：十二月第二周（12-07 ~ 12-13）" in out
    # 表格：分隔行被丢弃
    assert "|----------|" not in out
    assert "运维任务 / 数据巡检 | TSK-20261208-0003 交易库巡检表未更新排查 | 已完成 | 12-09 14:20" in out
    # 占位如实保留
    assert "（待填写）" in out
    assert out.rstrip().endswith("无"), out[-40:]


def test_required_marker_star_removed_from_heading():
    """`## *本周工作中遇到的难题与痛点` 的 `*` 是"必填"标记，纯文本里不该出现。"""
    out = markdown_to_plain(SAMPLE)
    assert "本周工作中遇到的难题与痛点" in out
    assert "*本周工作中遇到的难题与痛点" not in out


def test_no_markdown_symbols_left():
    out = markdown_to_plain(SAMPLE)
    for ch in ("**", "##", "|---", "> "):
        assert ch not in out.replace(" > ", " "), f"残留 {ch!r}"


def test_lists_converted():
    assert markdown_to_plain("- 甲\n- 乙") == "· 甲\n· 乙"
    assert markdown_to_plain("1. 甲\n2. 乙") == "1. 甲\n2. 乙"
    assert markdown_to_plain("  - 缩进项") == "  · 缩进项"


def test_quote_and_hr_removed():
    out = markdown_to_plain("> 引用文字\n\n---\n\n正文")
    assert "引用文字" in out
    assert ">" not in out
    assert "---" not in out


def test_links_and_images():
    out = markdown_to_plain("见[文档](http://x/y)与![截图](http://a/b.png)")
    assert "文档（http://x/y）" in out
    assert "截图" in out


def test_blank_lines_collapsed():
    assert markdown_to_plain("a\n\n\n\nb") == "a\n\nb"
    assert markdown_to_plain("\n\n a \n\n") == "a"


def test_empty_input():
    assert markdown_to_plain("") == ""
    assert markdown_to_plain(None) == ""


def test_code_block_preserved():
    out = markdown_to_plain("```\nSELECT 1;\n```")
    assert "SELECT 1;" in out


# ====================================================================== 回归：标识符里的下划线
@pytest.mark.parametrize(
    "text",
    [
        "ods_order 同步延迟，dwd_order_daily 未更新",
        "见 ods_order_daily 表",
        "tasks: task_stop_suspend",
        "a_b_c",
        "report_item / report_job / report_template",
        "**进度：** 50%，涉及 dwd_order_daily",
    ],
)
def test_identifier_underscore_preserved(text: str):
    """**真实踩到的 bug**：`ods_order` 曾被斜体规则吃掉下划线变成 `odsorder`。

    下划线在技术文本里是**标识符的一部分**，不能当 Markdown 斜体标记。规则：
    只有"前后都是空白/边界"的 `_斜体_` 才去符号，其余一律保留。
    """
    out = markdown_to_plain(text)    # 关键断言：所有带下划线的标识符原样保留
    for token in [w for w in text.split() if "_" in w and "**" not in w]:
        core = token.strip("，。,.")
        if core.count("_") >= 1 and core.replace("_", "").isalnum():
            assert core in out, f"{core!r} 的下划线被吃掉了：{out!r}"


def test_real_italic_underscore_still_works():
    """真正的下划线斜体（两侧有空白/边界）仍然去符号。"""
    assert markdown_to_plain("*斜体* 与 _斜体2_ 与 **粗体**") == "斜体 与 斜体2 与 粗体"
    assert markdown_to_plain("__粗体__ 结束") == "粗体 结束"


def test_bold_not_confused_with_italic_underscore():
    """`_词_` 不能被 `__粗体__` 规则抢先匹配（曾是本 bug 的根因之一）。"""
    assert markdown_to_plain("见 _重要_ 提示") == "见 重要 提示"
