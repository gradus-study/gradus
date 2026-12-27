"""Math delimiters: open formulas, history, display numbering and idempotence."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tm.services.conversation_context import (
    attach_session_context,
    history_math,
    recent_pairs,
)
from tm.services.math_delimiters import (
    normalize_double_delimiters,
    open_math_delimiters,
)
from tm.services.presentation import normalize


class _ContextOwner:
    def __init__(self):
        self.valves = SimpleNamespace(runtime_dir=str(Path(__file__).resolve().parents[2] / "plugin" / "runtime"))

    def _log(self, *args, **kwargs):
        pass


# ── formulas left open at the end of a draft ─────────────────────────────

@pytest.mark.parametrize("text", [
    "这里用“$\\ge$”，不能用“$>”，请注意方向。",
    "显示公式为 $$\\Gamma =",
    "记状态集合为 $\\Gamma =，然后讨论边界。",
    "由 $r^2+ 可继续推导。",
])
def test_open_dollar_math_is_found(text):
    assert open_math_delimiters(text)


@pytest.mark.parametrize("text", [
    r"Literal $orphan; compute \(z+2\).",
    r"Literal $a\$ then \(z\)",
    r"Literal $orphan `code $foo$` then \\(z\\)",
    r"价格 \$7，预算 $20 和 $30。",
    r"`$z+` 与 <!-- $z+ --> 均为示例。",
    "```latex\n$z+\n```\n\n    $z+",
])
def test_literal_dollars_are_not_unclosed_math(text):
    assert open_math_delimiters(text) == []


def test_normalization_leaves_an_unpaired_delimiter_as_written():
    text = "取 \\\\(x\\\\) 与 \\alpha\\\\) 即为"
    assert normalize_double_delimiters(text) == ("取 \\(x\\) 与 \\alpha\\\\) 即为", 3)
    assert normalize_double_delimiters(text, dollars=True)[0] == "取 $x$ 与 \\alpha\\\\) 即为"


# ── history re-enters the prompts with dollar math ───────────────────────

def test_history_math_writes_pairs_as_dollars_and_keeps_orphans():
    assert history_math("由 \\\\(x\\\\) 与 \\(y\\) 得") == "由 $x$ 与 $y$ 得"
    assert history_math("取 \\alpha\\\\) 即为") == "取 \\alpha\\\\) 即为"
    assert history_math("代码 `\\(x\\)`") == "代码 `\\(x\\)`"
    assert history_math("无公式") == "无公式"
    once = history_math("见\n\n\\\\[\nA=B\n\\\\]\n\n完")
    assert "$$\nA=B\n$$" in once and history_math(once) == once


def test_recent_turns_are_carried_with_dollar_math():
    contract = {"user_text": "now"}
    attach_session_context(_ContextOwner(), contract, [
        {"role": "user", "content": "什么是 \\(\\lambda\\)？"},
        {"role": "assistant", "content": "特征值 \\\\(\\lambda\\\\) 满足 \\\\(A\\mathbf{u}=\\lambda\\mathbf{u}\\\\)。"},
        {"role": "user", "content": "now"},
    ], [])
    assert recent_pairs(contract) == [("什么是 $\\lambda$？", "特征值 $\\lambda$ 满足 $A\\mathbf{u}=\\lambda\\mathbf{u}$。")]


# ── code fences and nested structures ───────────────────────────────────────────────

LIST_FENCE = "- ```latex\n\n  \\(x\\)\n  ```"


# ── both passes are stable ─────────────────────────────────────────────

def _both_passes_stable(text):
    once = normalize_double_delimiters(text, dollars=True)[0]
    assert normalize_double_delimiters(once, dollars=True)[0] == once
    shown = normalize(text)
    assert normalize(shown) == shown
    return once


def test_currency_stays_literal_beside_math():
    assert normalize_double_delimiters("costs $20 and $30 \\\\(x\\\\)", dollars=True)[0] == \
        "costs $20 and $30 $x$"


@pytest.mark.parametrize("text", [
    "Price $20; calculate $2+\\substack{a\\\\[2pt]b}$",  # a dollar that cannot close does not end the math
    "$20\\[x\\]$30\\[y\\]$z$",                           # the dollars hold both brackets
    "- item\n    ~~~latex\n\n  \\(x\\)\n    ~~~",        # fence indent counts from the list item
    "  ~~~\n     ~~~\n\\(x\\) z\\)\n  ~~~",              # a deeply indented fence line is content
])
def test_text_that_only_looks_like_math_is_left_alone(text):
    assert _both_passes_stable(text) == text


def test_fenced_code_inside_a_list_item_stays_opaque():
    assert history_math(LIST_FENCE) == LIST_FENCE
    assert history_math(LIST_FENCE + "\n\n后面 \\\\(y\\\\)") == LIST_FENCE + "\n\n后面 $y$"


def test_an_unclosed_list_fence_ends_with_its_list_item():
    text = "- ```\n  code\n\nOutside \\\\(y\\\\), z\\)"
    assert _both_passes_stable(text) == "- ```\n  code\n\nOutside $y$, z\\)"
