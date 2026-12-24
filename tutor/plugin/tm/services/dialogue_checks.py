"""Dialogue transport checks and count-only evaluation metrics.

Runtime checks cover internal words, math markup, citations and empty replies.
Teaching choices never trigger rewriting: length, numbers, new symbols (the existing
proxy for new terminology), off-table symbols and pleasantries are evaluation counts.
Closing-question enforcement and repeated-question judgement have been retired.
``write_turn`` owns the empty-reply retry. All functions here are pure.
"""

from __future__ import annotations

import dataclasses
import html
import re
from typing import Any, Dict, FrozenSet, Iterable, List, Literal, Mapping, Sequence, Tuple

from tm.services.citation_marks import citation_marks
from tm.services.dialogue_planner import TurnPlan
from tm.services.dialogue_writer import math_segments, message_text, plan_text

Severity = Literal["info", "warning", "error"]
#: What the caller does with a finding: ``log`` only; ``repair`` with
#: :func:`restore_entities`; or ``retry`` the call once.
Action = Literal["log", "repair", "retry"]


@dataclasses.dataclass(frozen=True)
class Finding:
    """One failed check.

    Attributes:
        check: ``C1`` … ``C10`` or ``CIT``.
        code: a stable code within the check.
        severity: ``info`` for numbers recorded to watch, ``warning`` for a broken writer
            rule, ``error`` for a reply that cannot be delivered.
        action: see :data:`Action`.
        detail: counts, limits or matched internal words; never student text.
    """

    check: str
    code: str
    severity: Severity
    action: Action
    detail: str = ""

    @property
    def blocking(self) -> bool:
        """Whether the reply should not be delivered as it is."""
        return self.action == "retry"


# ── shared text helpers ────────────────────────────────────────────────────────────

_DISPLAY = re.compile(r"\$\$.*?\$\$|\\\[.*?\\\]", re.S)
_INLINE = re.compile(r"(?<!\\)\$[^$]*\$|\\\(.*?\\\)", re.S)
_TRAILING_MARKS = re.compile(r"[\s\)）」』”\"'*_~]+$")
#: An open invitation ("还有哪里想再看看？") does not count as a question.
#: The invitation offers the student more ("还有什么想问的？"); a subject question that
#: starts with 其他 ("其他频率分量要怎么处理？") is a real question.
_OPEN_INVITE = re.compile(
    r"(还有|别的|其他)(哪里|哪儿|地方|问题|疑问)?.{0,6}(想|要|需要)(再)?"
    r"(看看|问|聊|了解|讲|说)[^。！]*[？?]$|想再看看[^。！]*[？?]$")


def prose(text: str) -> str:
    """``text`` without display and inline math."""
    return _INLINE.sub("", _DISPLAY.sub("", text or ""))


def prose_len(text: str) -> int:
    """Non-space characters outside math, recorded without a cap."""
    return len(re.sub(r"\s", "", prose(text)))


def ends_with_question(text: str) -> bool:
    """The reply ends on a question mark and the last sentence is not an open invitation."""
    tail = _TRAILING_MARKS.sub("", text or "")
    if not tail.endswith(("？", "?")):
        return False
    return not _OPEN_INVITE.search(re.split(r"[。！!\n]", tail)[-1])


def _last_paragraph_question_marks(text: str) -> int:
    paragraphs = [p for p in prose(text).strip().split("\n") if p.strip()]
    return len(re.findall(r"[？?]", paragraphs[-1])) if paragraphs else 0


# ── C1 internal words ──────────────────────────────────────────────────────────────

#: Words of the pipeline, not of the student.
#: 笔记 and 计划里 are left out: students use both about their own notes
#: and study plans. The extraction words (扫描文本, 识别文本) describe our copy of a source,
#: which the student never sees; a replay found one in a reply. Bare 扫描, OCR
#: and 检索结果 are left out: all are subject terms (CT scans, OCR, information retrieval).
INTERNAL_WORDS = re.compile(r"底稿|参考资料|课程脚本|turn_plan|规划器|要点里|扫描文本|识别文本")


def check_internal_words(reply: str) -> List[Finding]:
    """C1: the reply names the pipeline's own material (drafts, plan, planner)."""
    words = sorted(set(INTERNAL_WORDS.findall(reply or "")))
    if not words:
        return []
    return [Finding("C1", "internal_word", "warning", "log", ",".join(words))]


# ── C2 HTML entities and $ pairs ───────────────────────────────────────────────────

_ENTITY = re.compile(r"&(?:lt|gt|amp|quot|#39|#x27);")


def restore_entities(reply: str) -> str:
    """C2 repair: turn escaped ``&lt;`` ``&gt;`` ``&amp;`` ``&quot;`` ``&#39;`` back into characters.

    The writer sees its inputs XML-escaped and sometimes copies the escapes into formulas;
    the student would see them literally. Only these entities are restored, in one pass: a
    double-escaped ``&amp;lt;`` becomes ``&lt;``, and a second call would turn that into ``<``.
    """
    return _ENTITY.sub(lambda match: html.unescape(match.group(0)), reply or "")


def check_math_markup(reply: str) -> List[Finding]:
    """C2: escaped HTML entities (repairable) and an odd number of inline ``$``."""
    findings = []
    entities = len(_ENTITY.findall(reply or ""))
    if entities:
        findings.append(Finding("C2", "html_entity", "warning", "repair", f"count={entities}"))
    dollars = len(re.findall(r"(?<!\\)\$", re.sub(r"\$\$.*?\$\$", "", reply or "", flags=re.S)))
    if dollars % 2:
        findings.append(Finding("C2", "unpaired_dollar", "warning", "log", f"count={dollars}"))
    return findings


# ── C4 numbers ─────────────────────────────────────────────────────────────────────

#: A worked case (示范) lists at most four numbers; the same line marks a crowded turn.
MAX_NUMBERS = 4
_NUMBER = re.compile(r"(?<![a-zA-Z_\\\d.])\d+(?:\.\d+)?")
_SUB_SUPERSCRIPT = re.compile(r"[_^](?:\{[^{}]*\}|\d+)")


def count_numbers(reply: str) -> int:
    """Numbers in the reply, math included.

    Subscripts and superscripts (``x_1``, ``x_{12}``, ``2^{10}``'s exponent), digits glued to
    a letter or command (``x2``, ``\\frac12``) and citation marks ``[N]`` are not counted.
    """
    text = _SUB_SUPERSCRIPT.sub(" ", _CITATION.sub(" ", reply or ""))
    return len(_NUMBER.findall(text))


def check_numbers(reply: str) -> List[Finding]:
    """C4: more than :data:`MAX_NUMBERS` numbers in one turn (recorded only)."""
    count = count_numbers(reply)
    if count <= MAX_NUMBERS:
        return []
    return [Finding("C4", "many_numbers", "info", "log", f"count={count},max={MAX_NUMBERS}")]


# ── C6 / C7 symbols ────────────────────────────────────────────────────────────────

#: Layout, common operators and function names: not notation a student has to learn.
_LAYOUT_COMMANDS = frozenset({
    "\\frac", "\\dfrac", "\\tfrac", "\\left", "\\right", "\\big", "\\Big", "\\cdot",
    "\\cdots", "\\dots", "\\ldots", "\\quad", "\\qquad", "\\text", "\\mathrm",
    "\\operatorname", "\\mathbf", "\\mathit", "\\boldsymbol", "\\ne", "\\neq", "\\le",
    "\\leq", "\\ge", "\\geq", "\\approx", "\\sim", "\\equiv", "\\times", "\\div", "\\pm",
    "\\mp", "\\in", "\\to", "\\rightarrow", "\\Rightarrow", "\\Leftrightarrow", "\\iff",
    "\\pmod", "\\bmod", "\\infty", "\\sqrt", "\\sum", "\\prod", "\\int", "\\lim",
    "\\max", "\\min", "\\sup", "\\inf", "\\log", "\\ln", "\\exp", "\\sin", "\\cos",
    "\\tan", "\\pi", "\\mu", "\\hat", "\\bar", "\\tilde", "\\overline", "\\underline",
})
#: Commands whose braced argument is words or a name, not symbols.
_TEXT_ARGUMENT = re.compile(r"\\(?:text|mathrm|operatorname|textrm|textit|mbox)\s*\{[^{}]*\}")
_SYMBOL = re.compile(r"(?:\\[A-Za-z]+|[A-Za-z])(?:_(?:\{[A-Za-z0-9]+\}|[A-Za-z0-9]))?")
_ONE_CHAR_BRACES = re.compile(r"_\{([A-Za-z0-9])\}$")
#: New terms are counted per turn, without a limit. Simulated students
#: lost the thread when one turn brought in more than two new terms or formulas; tokens here
#: are single letters (``x[n]`` counts ``x`` and ``n``), so the recorded line sits one higher.
MAX_NEW_SYMBOLS = 3


def symbols(latex: str) -> List[str]:
    """Symbol tokens of one LaTeX body, first use first.

    A token is a command (``\\omega``) or a letter, with an optional subscript (``f_s``,
    ``x_{12}``; ``f_{s}`` reads as ``f_s``). Text arguments (``\\text{…}``,
    ``\\mathrm{…}``, ``\\operatorname{…}``) and layout or operator commands are dropped.
    """
    found: List[str] = []
    for token in _SYMBOL.findall(_TEXT_ARGUMENT.sub(" ", latex or "")):
        token = _ONE_CHAR_BRACES.sub(r"_\1", token)  # f_{s} and f_s are one symbol
        # A layout command keeps its subscript out of the symbol: \sum_n is \sum.
        if token.split("_", 1)[0] not in _LAYOUT_COMMANDS and token not in found:
            found.append(token)
    return found


def _symbols_in_math(texts: Iterable[str]) -> FrozenSet[str]:
    return frozenset(token for text in texts for segment in math_segments(text)
                     for token in symbols(segment))


def new_symbols(reply: str, history: Sequence[Mapping[str, Any]] = (),
                user_text: str = "") -> List[str]:
    """Symbols in the reply's math that no earlier math used, first use first.

    Earlier math is every ``history`` message plus ``user_text`` (the student's latest
    message); tokens are compared as a set, never as substrings.
    """
    prior = _symbols_in_math([message_text(m.get("content")) for m in history or ()]
                             + [str(user_text or "")])
    return [token for token in _symbols_in_math_list(reply) if token not in prior]


def _symbols_in_math_list(text: str) -> List[str]:
    found: List[str] = []
    for segment in math_segments(text):
        for token in symbols(segment):
            if token not in found:
                found.append(token)
    return found


def table_symbols(table_writings: Iterable[str]) -> FrozenSet[str]:
    """The symbol tokens of the course notation writings (bare LaTeX, no ``$``)."""
    return frozenset(token for writing in table_writings or () for token in symbols(writing))


def check_new_symbols(reply: str, history: Sequence[Mapping[str, Any]] = (),
                      user_text: str = "") -> List[Finding]:
    """C6: more than :data:`MAX_NEW_SYMBOLS` new symbols in one turn (recorded only)."""
    count = len(new_symbols(reply, history, user_text))
    if count <= MAX_NEW_SYMBOLS:
        return []
    return [Finding("C6", "many_new_symbols", "info", "log",
                    f"count={count},max={MAX_NEW_SYMBOLS}")]


def check_off_table(reply: str, history: Sequence[Mapping[str, Any]] = (),
                    table_writings: Iterable[str] = (), user_text: str = "") -> List[Finding]:
    """C7: new symbols whose token is in no course notation writing (recorded only).

    Skipped when no table writings are given (table off or missing), so a missing table
    does not turn every symbol into a finding.
    """
    table = table_symbols(table_writings)
    if not table:
        return []
    off = [token for token in new_symbols(reply, history, user_text) if token not in table]
    if not off:
        return []
    return [Finding("C7", "off_table_symbol", "info", "log", f"count={len(off)}")]


# ── C8 pleasantries ────────────────────────────────────────────────────────────────

#: Stock phrases from the writer model evaluation (``CANNED``).
PLEASANTRIES: Tuple[str, ...] = ("好问题", "别担心", "让我们一起", "非常好", "太棒了", "希望这",
                                 "总而言之", "综上所述", "值得注意的是", "不难发现")


def check_pleasantries(reply: str) -> List[Finding]:
    """C8: stock praise, reassurance or filler phrases (recorded only)."""
    hits = [phrase for phrase in PLEASANTRIES if phrase in (reply or "")]
    if not hits:
        return []
    return [Finding("C8", "pleasantry", "info", "log", ",".join(hits))]


# ── C9 empty reply ─────────────────────────────────────────────────────────────────


def check_empty(reply: str) -> List[Finding]:
    """An empty reply is retried once (``write_turn`` does the retry)."""
    if (reply or "").strip():
        return []
    return [Finding("C9", "empty_reply", "error", "retry")]


# ── citations ──────────────────────────────────────────────────────────────────────

#: ``[N]`` / ``[1, 2]`` not glued to a name or another bracket, so ``x[0]`` and ``X[1]`` are
#: indexing, not citations.
_CITATION = re.compile(r"(?<![A-Za-z0-9_\]])\[(\d+(?:\s*[,，]\s*\d+)*)\]")


def check_citations(reply: str, source_ids: Iterable[int], *, plan: str = "",
                    student: str = "") -> List[Finding]:
    """CIT: ``[N]`` marks whose id is not among ``source_ids``.

    ``source_ids`` are the ids whose text reached the writer (``WriterMessages.source_ids``):
    an id the evidence budget omitted cites nothing the writer saw. No ids means any mark
    is unknown. ``plan`` and ``student`` help to tell a mark from an interval or a list
    (:func:`citation_marks`).
    """
    allowed = frozenset(int(number) for number in source_ids or ())
    bad = sum(number not in allowed
              for mark in citation_marks(reply or "", allowed, plan=plan, student=student)
              for number in mark.ids)
    if not bad:
        return []
    return [Finding("CIT", "unknown_citation", "warning", "log",
                    f"count={bad},sources={len(allowed)}")]


# ── all checks ─────────────────────────────────────────────────────────────────────


def run_checks(plan: TurnPlan, reply: str, *, history: Sequence[Mapping[str, Any]] = (),
               user_text: str = "", source_ids: Iterable[int] = (),
               table_writings: Iterable[str] = ()) -> List[Finding]:
    """Every check on one reply, in check order.

    Args:
        plan: the turn's validated plan.
        reply: the writer reply as delivered (before or after :func:`restore_entities`).
        history: the messages before the student's latest one, oldest first, as
            ``{"role", "content"}`` mappings: the same ``history`` given to
            ``build_writer_messages`` (C6/C7).
        user_text: the student's latest message, the same one given to the writer; its
            math counts as already used (C6/C7).
        source_ids: ``WriterMessages.source_ids``, the source ids the writer saw (CIT).
        table_writings: ``CourseNotation.writings`` (C7); empty skips C7.

    Returns:
        The findings; empty when the reply passes. An empty reply returns only C9.
    """
    empty = check_empty(reply)
    if empty:
        return empty
    findings: List[Finding] = []
    findings += check_internal_words(reply)
    findings += check_math_markup(reply)
    findings += check_citations(reply, source_ids, plan=plan_text(plan), student=user_text)
    return findings


def metrics(plan: TurnPlan, reply: str, *, history: Sequence[Mapping[str, Any]] = (),
            user_text: str = "", table_writings: Iterable[str] = ()) -> Dict[str, Any]:
    """Evaluation counts for the turn log; no threshold-based action decisions.

    Arguments as for :func:`run_checks`.
    """
    table = table_symbols(table_writings)
    fresh = new_symbols(reply, history, user_text)
    return {
        "prose_len": prose_len(reply),
        "ends_with_question": ends_with_question(reply),
        "last_paragraph_question_marks": _last_paragraph_question_marks(reply),
        "numbers": count_numbers(reply),
        "new_symbols": len(fresh),
        "off_table_symbols": (sum(1 for token in fresh if token not in table)
                              if table else None),
        "pleasantries": sum(1 for phrase in PLEASANTRIES if phrase in (reply or "")),
    }


__all__ = [
    "Action",
    "Finding",
    "INTERNAL_WORDS",
    "MAX_NEW_SYMBOLS",
    "MAX_NUMBERS",
    "PLEASANTRIES",
    "Severity",
    "check_citations",
    "check_empty",
    "check_internal_words",
    "check_math_markup",
    "check_new_symbols",
    "check_numbers",
    "check_off_table",
    "count_numbers",
    "check_pleasantries",
    "ends_with_question",
    "metrics",
    "new_symbols",
    "prose",
    "prose_len",
    "restore_entities",
    "run_checks",
    "symbols",
    "table_symbols",
]
