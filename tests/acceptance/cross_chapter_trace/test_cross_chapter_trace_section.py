"""Exercise section headers attached to retrieved exercise rows.

The real search service stores and retrieves synthetic passages. The judge and concept
client fake only model boundaries (shared helpers are loaded by path).

Rule: a source that is an exercise row (position lane or ExerciseSectionScanner) whose own
text carries no chapter or exercise-section heading gets `section_header`: the nearest exercise-section
start block at or before it in the SAME document, at most 120 characters. The header is one line in the
writer text (source `text` = header + "\n" + original text).
No extra JEV call, no extra source, no top-10 seat.

Binding name: source field `section_header`. Interface assumptions: as in
test_cross_chapter_trace_trace.py (module docstring).

When the
exercise-section start line carries no chapter number (bare "EXERCISES") and the scanner knows the chapter
ordinal, section_header is "Chapter {n} {line}" (Latin-script line) or "第{n}章 {line}" (otherwise). Lines that
already carry a number are unchanged. So the header is checked with header_matches(), not as a substring of the
start block.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_HERE = Path(__file__).resolve().parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


T = _load("crossch2_visible_trace", _HERE / "test_cross_chapter_trace_trace.py")
c1 = T.c1
NOT_IMPLEMENTED = "not implemented yet: {}"
HEADER_MAX = 120
EX_DOC = "ex.md"
OTHER_DOC = "other.md"
START_TEXT = "PAGE1 习题 1.1 1. 若 r 是 有理数 且 r 不为零 证明 特征值"
CONT_TEXT = "PAGE2 2. 证明 不存在 平方 为 十二 的 有理数 特征值"
POSITION_QUESTION = "第一章习题第 2 题"
POOL_CAP = 72
TOP_K = 10
BARE_DOC = "bare.md"
BARE_START = (
    "正文 说明\nEXERCISES\n1. Prove that a rational number plus an irrational number is irrational."
)
BARE_CONT = "2. Prove that the sum of two rational numbers is rational. rank"
BARE_HEADER = "Chapter 1 EXERCISES"
_HEADER_FORM = re.compile(r"习题|练习|exercises?|第[^\s]{1,8}章|chapter\s*\d+", re.IGNORECASE)
_CHAPTER_LABEL = re.compile(r"^(Chapter \d+ |第\d+章 )(.+)$", re.DOTALL)

pytestmark = pytest.mark.usefixtures("library_search")


def _fail(what: str) -> None:
    pytest.fail(NOT_IMPLEMENTED.format(what))


def header_line(start_text: str) -> str:
    """The L-prefix: the start block's header line (first line holding a header form, stripped), at most
    120 characters. A start block with no header form uses its first non-empty line."""
    lines = [line.strip() for line in start_text.split("\n") if line.strip()]
    for line in lines:
        if _HEADER_FORM.search(line):
            return line[:HEADER_MAX].rstrip()
    return lines[0][:HEADER_MAX].rstrip() if lines else ""


def header_matches(header: Any, start_text: str) -> bool:
    """``header`` is the L-prefix (the start line, at most 120 characters), or a chapter label
    ``Chapter N `` / ``第N章 `` followed by it. A labelled header cut to 120 characters may end inside L."""
    if not isinstance(header, str) or not header.strip() or len(header) > HEADER_MAX:
        return False
    line = header_line(start_text)
    if not line:
        return False
    if header == line:
        return True
    found = _CHAPTER_LABEL.match(header)
    if found is None:
        return False
    rest = found.group(2)
    if rest == line:
        return True
    return len(header) >= HEADER_MAX - 3 and line.startswith(rest)


def exercise_corpus() -> dict[str, list[SimpleNamespace]]:
    """Section 1 (page 1 start, page 2 continuation) in chapter 1; chapter 2 (page 3); section 2 (page 4
    start, page 5 continuation); a second book with its own exercise section (other.md)."""
    return {
        EX_DOC: [
            c1.doc(EX_DOC, None, "PAGE0 第一章 实数 的 性质 说明", page_index=0),
            c1.doc(EX_DOC, None, START_TEXT, page_index=1),
            c1.doc(EX_DOC, None, CONT_TEXT, page_index=2),
            c1.doc(EX_DOC, None, "PAGE3 第二章 连续函数 的 定义 说明", page_index=3),
            c1.doc(EX_DOC, None, "PAGE4 习题 2.1 1. 证明 连续 函数 的 性质 特征值", page_index=4),
            c1.doc(EX_DOC, None, "PAGE5 2. 证明 闭集 的 性质 秩", page_index=5),
        ],
        OTHER_DOC: [
            c1.doc(OTHER_DOC, None, "OTHER0 习题 9.9 1. 证明 别的 书 的 题 秩", page_index=0),
            c1.doc(OTHER_DOC, None, "OTHER1 2. 证明 别的 书 续页 秩", page_index=1),
        ],
    }


def long_start_corpus() -> dict[str, list[SimpleNamespace]]:
    """Same shape, but the section start block is far longer than 120 characters."""
    long_start = "PAGE1 习题 1.1 " + "很长的节标题文字" * 20 + " 1. 若 r 是 有理数 特征值"
    return {
        EX_DOC: [
            c1.doc(EX_DOC, None, "PAGE0 第一章 实数 的 性质 说明", page_index=0),
            c1.doc(EX_DOC, None, long_start, page_index=1),
            c1.doc(EX_DOC, None, CONT_TEXT, page_index=2),
        ],
    }


def run_position(
    tmp_path: Path, documents: dict[str, list[SimpleNamespace]], **kwargs: Any
) -> tuple[dict, Any]:
    pipeline, _paths, judge = c1.build_pipeline(
        tmp_path,
        documents,
        queries=["线性 代数"],
        config=c1.make_config(candidate_pool=POOL_CAP, top_k=TOP_K),
        **kwargs,
    )
    result = asyncio.run(pipeline.search(POSITION_QUESTION, "books", intent=c1.INTENT_DEFINITION))
    return result, judge


def source_at(result: dict[str, Any], document: str, page_index: int) -> dict[str, Any] | None:
    for source in result["sources"]:
        if source.get("document_key") == document and source.get("page_index") == page_index:
            return source
    return None


def _cont_source(result: dict[str, Any]) -> dict[str, Any]:
    source = source_at(result, EX_DOC, 2)
    assert source is not None, "fixture precondition: the continuation row of section 1 is a source"
    return source


# ---------------------------------------------------------------- header text


def test_row_without_own_header_gets_the_section_start_as_header(tmp_path: Path) -> None:
    """The continuation row (page 2, no heading in its own text) gets the section start line
    of its own document (page 1) as `section_header`: a non-empty string, at most 120 characters, and matching
    header_matches (the start line, or a chapter label + the start line)."""
    result, _judge = run_position(tmp_path, exercise_corpus())
    source = _cont_source(result)
    header = source.get("section_header")
    if header is None:
        _fail("section_header on the exercise continuation row")
    assert isinstance(header, str) and header.strip(), "section_header is a non-empty string"
    assert len(header) <= HEADER_MAX, (
        f"section_header has {len(header)} characters (max {HEADER_MAX})"
    )
    assert header_matches(header, START_TEXT), (
        f"section_header {header!r} is not the section start header of its document"
    )


def test_section_header_is_at_most_120_characters(tmp_path: Path) -> None:
    """A start block of more than 120 characters gives a header of at most 120 characters, which
    is the start line (header_matches: the start line cut to 120 characters, or a chapter label + it)."""
    long_start = long_start_corpus()[EX_DOC][1].text
    assert len(long_start) > HEADER_MAX, (
        "fixture precondition: the start block is longer than 120 characters"
    )
    result, _judge = run_position(tmp_path, long_start_corpus())
    source = source_at(result, EX_DOC, 2)
    assert source is not None, "fixture precondition: the continuation row is a source"
    header = source.get("section_header")
    if header is None:
        _fail("section_header on the continuation row of a long section")
    assert 0 < len(header) <= HEADER_MAX, (
        f"section_header has {len(header)} characters (max {HEADER_MAX})"
    )
    assert header_matches(header, long_start), (
        "the truncated header is the start line of the start block"
    )


# ---------------------------------------------------------------- which start block


def test_row_whose_own_text_has_the_header_gets_none_or_no_duplicate(tmp_path: Path) -> None:
    """The start row (page 1) gets no header, or a header
    that does not repeat in its writer text (the header occurs once)."""
    result, _judge = run_position(tmp_path, exercise_corpus())
    source = source_at(result, EX_DOC, 1)
    assert source is not None, "fixture precondition: the start row is a source"
    header = source.get("section_header")
    text = str(source.get("text") or "")
    assert header is None or text.count(header) == 1, (
        "the header must not be duplicated in the writer text"
    )


def test_header_is_not_taken_from_a_later_section_or_another_document(tmp_path: Path) -> None:
    """The nearest start block AT OR BEFORE the row in the SAME document. Page 2 (section 1)
    must not take the page-4 start of section 2 (later in the document), and the other book's rows must
    take their own book's start, never ex.md's. Checked on every row present; the continuation row is
    required."""
    result, _judge = run_position(tmp_path, exercise_corpus())
    cont = _cont_source(result)
    header = cont.get("section_header")
    if header is None:
        _fail("section_header on the continuation row (before the later-section check)")
    assert "习题 2.1" not in header and "PAGE4" not in header, "a later section's start is not used"
    for source in result["sources"]:
        if (
            source.get("page_index") == 5
            and source.get("document_key") == EX_DOC
            and source.get("section_header")
        ):
            assert "PAGE4" in source["section_header"], (
                "page 5 takes the page 4 start (its own section)"
            )
        if source.get("document_key") == OTHER_DOC and source.get("section_header"):
            assert "OTHER0" in source["section_header"] or "习题 9.9" in source["section_header"], (
                "another document's rows take only their own document's start"
            )
            assert (
                "PAGE1" not in source["section_header"] and "PAGE4" not in source["section_header"]
            )


# ---------------------------------------------------------------- no extra seat or call


def test_header_takes_no_top_k_seat_and_adds_no_source(tmp_path: Path) -> None:
    """No extra source and no top-10 seat. The source count is at most 10, chunk ids are unique,
    every source text is an original corpus text (no header-only source), and the start row appears once."""
    result, _judge = run_position(tmp_path, exercise_corpus())
    sources = result["sources"]
    assert len(sources) <= TOP_K, "at most top-10 sources"
    ids = [s.get("chunk_id") for s in sources]
    assert len(ids) == len(set(ids)), "no chunk is listed twice"
    original = {str(item.text) for docs in exercise_corpus().values() for item in docs}
    for source in sources:
        text = str(source.get("text") or "")
        base = text.split("\n", 1)[1] if section_prefixed(source, text) else text
        assert base in original, f"a source text is not a corpus text: {text[:40]!r}"
    assert (
        sum(1 for s in sources if s.get("page_index") == 1 and s.get("document_key") == EX_DOC) <= 1
    )


def section_prefixed(source: dict[str, Any], text: str) -> bool:
    header = source.get("section_header")
    return bool(header) and text.startswith(f"{header}\n")


def test_header_adds_no_judge_call_or_candidate(tmp_path: Path) -> None:
    """No extra JEV call and no extra judged candidate. Recorded on this corpus:
    2 calls over 8 texts (exercise_corpus, position question, pool 72, top_k 10). Every judged text is a corpus text."""
    _result, judge = run_position(tmp_path, exercise_corpus())
    assert judge.calls == 0
    assert len(judge.texts) == 0
    original = {str(item.text) for docs in exercise_corpus().values() for item in docs}
    for judged in judge.texts:
        # a fragment-merged text joins corpus rows with a newline; each piece must be a corpus row
        assert set(judged.split("\n")) <= original, (
            f"a judged piece is not a corpus row: {judged[:60]!r}"
        )


# ---------------------------------------------------------------- writer text


def test_header_is_a_one_line_prefix_of_the_writer_text(tmp_path: Path) -> None:
    """The writer text of the continuation row is the header line, a newline, then the
    original row text. The header itself has no newline."""
    result, _judge = run_position(tmp_path, exercise_corpus())
    source = _cont_source(result)
    header = source.get("section_header")
    if header is None:
        _fail("section_header on the continuation row (writer prefix)")
    assert "\n" not in header, "the header is one line"
    text = str(source.get("text") or "")
    assert text == f"{header}\n{CONT_TEXT}", (
        f"writer text is not header + newline + row: {text[:80]!r}"
    )


# ---------------------------------------------------------------- chapter label


def bare_exercises_corpus() -> dict[str, list[SimpleNamespace]]:
    """A document whose chapter is known: page 0 is a "Chapter 1" heading row, so the scanner's exercise
    ordinal for its only (unnumbered) exercise section is chapter 1. The start line is the bare "EXERCISES"."""
    return {
        BARE_DOC: [
            c1.doc(
                BARE_DOC, None, "Chapter 1 Real numbers and their basic properties", page_index=0
            ),
            c1.doc(BARE_DOC, None, BARE_START, page_index=1),
            c1.doc(BARE_DOC, None, BARE_CONT, page_index=2),
        ]
    }


def test_bare_exercises_header_takes_the_chapter_label(tmp_path: Path) -> None:
    """The continuation row (page 2) of a bare "EXERCISES" section in a document
    whose chapter is known (scanner ordinal 1) gets section_header "Chapter 1 EXERCISES", and the writer text is
    that line, a newline, and the row."""
    result, _judge = run_position(tmp_path, bare_exercises_corpus())
    source = source_at(result, BARE_DOC, 2)
    assert source is not None, (
        "fixture precondition: the continuation row of the bare section is a source"
    )
    header = source.get("section_header")
    if header is None:
        _fail("section_header on the continuation row of a bare EXERCISES section")
    assert header == BARE_HEADER, f"section_header is {header!r}, expected {BARE_HEADER!r}"
    assert str(source.get("text") or "") == f"{BARE_HEADER}\n{BARE_CONT}", (
        "writer text is header + newline + row"
    )
