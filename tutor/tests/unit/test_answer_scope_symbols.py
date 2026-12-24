"""Symbols explained in an earlier turn or session are listed as known and
not explained again unless the student asks.

Synthetic fixtures only. The global symbol table is shipped data, not learner data.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "plugin"), str(_ROOT / "tests" / "stubs")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

RUNTIME = _ROOT / "plugin" / "runtime"
PROMPTS = RUNTIME / "prompts"


def _nf():
    return importlib.import_module("tm.services.notation_first_use")


def _write_symbol_table(runtime: Path, latex: str, entry_id: str) -> Path:
    path = runtime / "notation" / "global_symbols.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema_version": 1,
        "entries": [{
            "id": entry_id,
            "area": "operations",
            "concept": "合成标准符号",
            "latex_global": latex,
            "standard_ref": "ISO 80000-2",
        }],
    }, ensure_ascii=False), encoding="utf-8")
    return path


def _symbol(name: str, meaning: str, *, introduced: bool) -> dict:
    return {
        "kind": "symbol",
        "norm_key": f"sym:{name.strip('$')}",
        "symbol": name,
        "meaning": meaning,
        "term_zh": "",
        "term_en": "",
        "introduced_in_session": introduced,
        "last_used_at": 1.0,
    }


class TestAnswerScopeRule:
    def test_standard_symbol_cache_reloads_when_the_table_file_changes(self, tmp_path):
        nf = _nf()
        runtime = tmp_path / "runtime"
        path = _write_symbol_table(runtime, r"\alpha", "test.alpha")
        first = nf.StandardSymbols.from_runtime(str(runtime))
        assert nf.NormKey.symbol_text(r"\alpha") in first

        _write_symbol_table(runtime, r"\beta", "test.beta")
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        second = nf.StandardSymbols.from_runtime(str(runtime))
        assert nf.NormKey.symbol_text(r"\beta") in second
        assert nf.NormKey.symbol_text(r"\alpha") not in second

    def test_a_symbol_introduced_last_turn_is_not_explained_again(self):
        item = _symbol(r"$A$", "系数矩阵", introduced=True)
        text = r"设 $A$ 为系数矩阵。"
        segment = _nf().NotationPromptSections.sections(
            [item], text, runtime_dir=str(RUNTIME))
        assert "A" in segment
        assert "Explained earlier in this conversation" in segment
        assert "without explaining them again, unless the student asks" in segment
        assert "系数矩阵" in segment

    def test_a_symbol_from_an_earlier_session_is_not_explained_again(self):
        item = _symbol(r"$\omega_c$", "截止角频率", introduced=False)
        segment = _nf().NotationPromptSections.sections(
            [item], r"截止角频率记作 $\omega_c$。", runtime_dir=str(RUNTIME))
        assert r"\omega_c" in segment
        assert "Explained in earlier sessions of this course" in segment
        assert "without explaining them again, unless the student asks" in segment

    def test_standard_symbols_need_no_explanation(self):
        pi = _symbol(r"$\pi$", "圆周率", introduced=False)
        e = _symbol("$e$", "自然常数", introduced=True)
        text = r"圆周率是 $\pi$，自然常数是 $e$。"
        assert _nf().NotationPromptSections.sections(
            [pi, e], text, runtime_dir=str(RUNTIME)) == ""

    def test_every_iso_numbered_table_symbol_is_standard(self):
        """The exception follows ``standard_ref``: prefix families must not decide it."""
        cases = (
            (r"$\varnothing$", r"空集记作 $\varnothing$。"),
            (r"$\det A$", r"行列式记作 $\det A$。"),
            (r"$\lim_{x \to a} f(x)$", r"极限写作 $\lim_{x \to a} f(x)$。"),
            ("$O$", "复杂度记作 $O$。"),
            ("$O(n)$", "复杂度记作 $O(n)$。"),
        )
        for symbol, text in cases:
            item = _symbol(symbol, "标准记号", introduced=False)
            assert _nf().NotationPromptSections.sections(
                [item], text, runtime_dir=str(RUNTIME)) == "", symbol

    def test_a_table_row_without_a_standard_reference_is_not_standard(self):
        """``op.asympeq`` is a course convention (``standard_ref: 无``), so it still gets a gloss."""
        item = _symbol(r"$f(x) \asymp g(x)$", "同阶", introduced=False)
        segment = _nf().NotationPromptSections.sections(
            [item], r"两个函数同阶：$f(x) \asymp g(x)$。", runtime_dir=str(RUNTIME))
        assert "同阶" in segment

    def test_unicode_pi_is_recognised_as_the_standard_symbol(self):
        pi = _symbol("π", "圆周率", introduced=False)
        assert _nf().NotationPromptSections.sections(
            [pi], "圆周率 π 是常数。", runtime_dir=str(RUNTIME)) == ""

    def test_a_symbol_absent_from_this_answer_is_not_listed(self):
        item = _symbol(r"$B$", "另一矩阵", introduced=True)
        assert _nf().NotationPromptSections.sections(
            [item], r"本轮只谈 $A$。", runtime_dir=str(RUNTIME)) == ""
