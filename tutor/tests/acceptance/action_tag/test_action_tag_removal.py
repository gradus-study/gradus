"""Action-tag line removal (`> [动作: …]`): prompts and citation rendering. Synthetic texts and fakes only."""

from __future__ import annotations

import logging
from pathlib import Path
import re
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugin"
STUBS = ROOT / "tests" / "stubs"
for _p in (ROOT, PLUGIN, STUBS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from prompt_layout import PromptLayout  # noqa: E402

from tm.services.citation_sources import render_citations  # noqa: E402

PROMPTS = PLUGIN / "runtime" / "prompts"

# Lines that only forbid the tag are not instructions to write it.
_NEG = re.compile(r"不|勿|禁|无需|删除|已移除|removed")
_TAG_LINE_RE = re.compile(r"^\s*>\s*\[动作\s*[:：][^\]]*\]\s*$")


def _tag_instructions(text: str) -> list[str]:
    out = []
    for ln in text.splitlines():
        if (re.search(r">\s*\[动作", ln) or "动作标签行" in ln) and not _NEG.search(ln):
            out.append(ln)
    return out


# ── synthetic texts (no book text) ────────────────────────────────────────

BODY_A = "函数在一点的导数，是该点附近平均变化率的极限。"
BODY_B = "这个极限刻画的是曲线在该点的切线斜率。"
Q_END = "你能用自己的话说明导数的几何意义吗？"


# ── prompts ────────────────────────────────────────────────────────────

def test_no_prompt_file_instructs_action_tag():
    names = PromptLayout.names(PROMPTS)
    assert names, "prompt directory is empty"
    offenders = {name: _tag_instructions(PromptLayout.read(PROMPTS, name)) for name in names}
    assert {k: v for k, v in offenders.items() if v} == {}


# ── render_citations ───────────────────────────────────────────────────

def _render(text: str) -> str:
    owner = SimpleNamespace(
        _loc_cleanup=lambda loc: re.sub(r"c:\s*\d+", "", loc or "").strip(),
        CIT_MARK_RE=re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]"),
        _bundle_meta={1: {"src": "path/to/数学分析.pdf"},
                      2: {"src": "web|https://docs.example.edu/a"}},
    )
    return render_citations(owner, text, "math")


def test_render_citations_without_anchor_appends_table_at_end():
    text = f"{BODY_A}[c:1]\n\n{BODY_B}[c:2]\n\n{Q_END}"
    out = _render(text)
    assert ":::references[参考与引用]" in out
    assert out.index(":::references[参考与引用]") > out.index(Q_END)
    assert out.rstrip().endswith('::ref[docs.example.edu（网络）]{n="2"}\n:::')
    assert '::ref[数学分析]{n="1"}' in out


def test_render_citations_without_anchor_emits_no_warning(caplog):
    text = f"{BODY_A}[c:1]\n\n{BODY_B}[c:2]\n\n{Q_END}"
    with caplog.at_level(logging.DEBUG):
        _render(text)
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings == []
