"""Markdown 变更摘要：unified diff + 行级统计（用于编辑记录）。"""
from __future__ import annotations

import difflib


def diff_stats(old: str, new: str) -> tuple[int, int]:
    """返回 (added_lines, removed_lines)。"""
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    sm = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    added = removed = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return added, removed


def unified_diff(old: str, new: str, context: int = 3) -> str:
    return "\n".join(
        difflib.unified_diff(
            old.splitlines(),
            new.splitlines(),
            fromfile="before",
            tofile="after",
            lineterm="",
            n=context,
        )
    )


def make_summary(old: str, new: str, max_len: int = 200) -> str:
    """生成一句话摘要：'新增 12 行，删除 3 行；涉及章节：起因、经过'。"""
    added, removed = diff_stats(old, new)
    if added == 0 and removed == 0:
        return "无内容变化"
    sections = _changed_sections(old, new)
    text = f"新增 {added} 行，删除 {removed} 行"
    if sections:
        text += f"；涉及章节：{'、'.join(sections[:4])}"
    return text[:max_len]


def _sections(text: str) -> list[str]:
    return [ln.lstrip("#").strip() for ln in text.splitlines() if ln.startswith("#")]


def _changed_sections(old: str, new: str) -> list[str]:
    old_s, new_s = _sections(old), _sections(new)
    return [s for s in new_s if s not in old_s] or [s for s in new_s if s in old_s][:3]
