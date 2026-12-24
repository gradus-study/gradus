# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from collections import Counter
import random
import time

from deeptutor.services.rag.hybrid.search import _lanes, _query_languages, _run_queries
from deeptutor.services.rag.pipelines.cheap_first.config import CheapFirstConfig
from deeptutor.services.rag.pipelines.cheap_first.lanes import (
    LaneFeedback,
    LaneProposal,
    LaneQuery,
    LaneQueryWriter,
)
from deeptutor.services.rag.pipelines.cheap_first.language import (
    LaneIsolationGuard,
    LanguageQueryValidator,
    QueryText,
    Span,
    SpanKind,
    SpanSplitter,
    normalize_key,
)
from deeptutor.services.rag.pipelines.cheap_first.query_expander import (
    DeterministicQueryExpander,
    deterministic_variants,
)


def _config(**overrides: object) -> CheapFirstConfig:
    values = {
        "jev_url": "http://127.0.0.1:1/decisions",
        "jev_api_key_env": "TEST_JEV_KEY",
        "top_k": 5,
        "candidate_pool": 24,
        "max_queries": 4,
        "max_rounds": 2,
        "qgate_threshold": 1.0,
        "qgate_max_calls": 48,
        "judge_max_items": 24,
        "judge_timeout_seconds": 1.0,
        "query_timeout_seconds": 1.0,
        "search_timeout_seconds": 10.0,
    }
    values.update(overrides)
    return CheapFirstConfig(**values)  # type: ignore[arg-type]


def _assert_lane_isolated(query: str, language: str) -> None:
    spans = SpanSplitter().split(query)
    if language == "zh":
        assert not any(span.kind is SpanKind.EN for span in spans), query
    else:
        assert not any(span.kind is SpanKind.HAN for span in spans), query


class _RecordingExecutor:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def execute(self, query: str) -> list[dict]:
        self.queries.append(query)
        content = f"{query} evidence"
        return [
            {
                "_key": ("doc.md", "section", None, "section", query),
                "file_name": "doc.md",
                "document_key": "doc.md",
                "source_digest": "a" * 64,
                "page": None,
                "page_index": None,
                "page_label": None,
                "section": "section",
                "locator_kind": "section",
                "content": content,
                "snippet": content,
                "score": 1.0,
                "bm25_score": 1.0,
                "query_variant": query,
                "_query_variants": [query],
                "_query_languages": [],
                "_query_language_sources": {},
                "_first_index": 0,
            }
        ]


class _CrossLanguageWriter(LaneQueryWriter):
    def __init__(self, language: str, candidates: list[str]) -> None:
        self.language = language
        self.candidates = candidates

    async def propose(
        self,
        question: QueryText,
        *,
        round_no: int,
        used: list[LaneQuery],
        feedback: LaneFeedback | None,
        limit: int,
    ) -> LaneProposal:
        del question, used, feedback
        if round_no > 2:
            return LaneProposal()
        return LaneProposal(self.candidates[:limit], "llm")


def test_span_splitter_counterexamples_and_symbol_inventory() -> None:
    splitter = SpanSplitter()
    assert splitter.split(r"设$\lambda$为特征值") == (
        Span(SpanKind.HAN, "设"),
        Span(SpanKind.SYM, r"\lambda"),
        Span(SpanKind.HAN, "为特征值"),
    )
    equation = QueryText("$eigenvalue=2$")
    assert equation.spans == (Span(SpanKind.EN, "eigenvalue=2"),)
    assert equation.symbols == frozenset()
    assert QueryText("$eigenvalue$").spans == (
        Span(SpanKind.EN, "eigenvalue"),
    )
    mixed = QueryText("$特征值 A$ eigenvalue")
    assert mixed.render("zh") == "特征值 A"
    assert mixed.render("en") == "A eigenvalue"
    latex = QueryText(r"$\text{eigenvalue}$ 特征值")
    assert latex.render("zh") == r"\text 特征值"
    assert latex.render("en") == r"\text {eigenvalue}"

    for text in ("求解方程x^2=4", "$x^2=4$", r"\(x^2=4\)"):
        assert QueryText(text).symbols == frozenset({"x^2=4"})
    assert QueryText("ATP A α 12").symbols >= {"ATP", "A", "α", "12"}
    assert QueryText("ATP synthase").symbols == frozenset({"ATP"})


def test_query_text_content_stopwords_and_source_rendering() -> None:
    question = QueryText("解释矩阵A的特征值 eigenvalue 的几何意义")
    assert question.primary_language == "zh"
    assert question.content_languages == ("zh", "en")
    assert question.render("zh") == "解释矩阵 A 的特征值 的几何意义"
    assert question.render("en") == "A eigenvalue"

    stopwords = QueryText("What is the")
    assert not stopwords.has_content("en")
    assert stopwords.primary_language == "neutral"
    symbol_only = QueryText("x^2+1=0")
    assert not symbol_only.content_languages
    assert symbol_only.render("neutral") == "x^2+1=0"
    assert QueryText("固有値とは").has_other


def test_validator_drops_cross_language_and_invented_symbols() -> None:
    question = QueryText("矩阵A的特征值")
    zh = LanguageQueryValidator("zh", question)
    accepted = zh.validate("矩阵 ATP 特征值 eigenvalue")
    assert accepted is not None
    assert accepted.text == "矩阵 特征值"
    assert "cross_language_dropped" in accepted.warnings
    assert "invented_symbol:ATP" in accepted.warnings

    en = LanguageQueryValidator("en", question)
    accepted_en = en.validate("matrix A eigenvalue x^3=4")
    assert accepted_en is not None
    assert accepted_en.text == "matrix A eigenvalue x^3=4"
    assert "cross_language_dropped" not in accepted_en.warnings
    delimited = en.validate("eigenvalue $中文 x$")
    assert delimited is not None
    assert delimited.text == "eigenvalue x"


def test_validator_no_content_for_only_stopwords_or_symbols() -> None:
    question = QueryText("解释矩阵A的特征值")
    en = LanguageQueryValidator("en", question)
    assert en.validate("What is A") is None
    assert "no_content" in en.warnings


def test_lane_isolation_guard_uses_only_splitter_kinds() -> None:
    guard = LaneIsolationGuard()
    assert guard.allows(r"\lambda x^2=4", "zh")
    assert guard.allows(r"\lambda x^2=4", "en")
    assert not guard.allows("特征值 eigenvalue", "zh")
    assert not guard.allows("特征值 eigenvalue", "en")
    assert not guard.allows("eigenvalue $中文 x$", "en")


def test_deterministic_compatibility_wrapper_has_no_mixed_or_duplicate_query() -> None:
    variants = deterministic_variants("eigenvalue, 共形映射!", max_queries=4)
    assert variants == ["共形映射", "eigenvalue"]
    assert len(variants) == len({normalize_key(value) for value in variants})

    expanded = asyncio.run(
        DeterministicQueryExpander().expand("eigenvalue, 共形映射!", max_queries=4)
    )
    assert expanded.generation == "fallback"
    assert expanded.queries == ["共形映射", "eigenvalue"]


def test_randomized_lane_writers_never_execute_mixed_language_queries() -> None:
    random.seed(20261103)
    fragments = [
        "特征值",
        "共形映射",
        "矩阵A",
        "解释",
        "eigenvalue",
        "conformal mapping",
        "What is",
        r"\lambda",
        "x^2=4",
        "$eigenvalue=2$",
        "$特征值 A$",
        "$中文 x$",
        r"$\text{eigenvalue}$",
        r"\(特征值 x\)",
        "ATP",
    ]
    candidates = [
        "特征值 eigenvalue",
        "矩阵 matrix",
        r"\lambda x^2=4",
        "eigenvalue $中文 x$",
        "特征值 $eigenvalue=2$",
        r"\(特征值 alpha\)",
    ]
    for _ in range(2000):
        original = " ".join(random.choice(fragments) for _ in range(4))
        question = QueryText(original)
        writers = {
            language: _CrossLanguageWriter(
                language,
                candidates,
            )
            for language in ("zh", "en")
        }
        executor = _RecordingExecutor()
        config = _config()
        languages = _query_languages(question, config, [])
        lanes = _lanes(languages, writers, question, config, intent=None)
        asyncio.run(_run_queries(lanes, executor, time.monotonic() + 10))
        assert len(executor.queries) <= 4
        executed = [
            (lane.language, entry["query"])
            for lane in lanes
            for entry in lane.state.trace
            if entry["status"] == "executed"
        ]
        assert Counter(executor.queries) == Counter(query for _language, query in executed)
        for language, query in executed:
            _assert_lane_isolated(query, language)
