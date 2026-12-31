# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from collections import Counter
from functools import cache
import random
import sqlite3
from sqlite3 import Connection

import pytest

from deeptutor.services.rag.pipelines.library_search.lanes import (
    LaneFeedback,
    LaneProposal,
    LaneQuery,
    LaneQueryWriter,
    LanguageLane,
)
from deeptutor.services.rag.pipelines.library_search.language import (
    LaneIsolationGuard,
    LanguageQueryValidator,
    QueryText,
    Span,
    SpanKind,
    SpanSplitter,
    normalize_key,
)
from deeptutor.services.rag.pipelines.library_search.query_expander import (
    DeterministicQueryExpander,
    deterministic_variants,
)


def _assert_lane_isolated(query: str, language: str) -> None:
    spans = SpanSplitter().split(query)
    if language == "zh":
        assert not any(span.kind is SpanKind.EN for span in spans), query
    else:
        assert not any(span.kind is SpanKind.HAN for span in spans), query


class _RecordingExecutor:
    def __init__(self, database: Connection) -> None:
        self.database = database
        self.queries: list[str] = []

    async def execute(self, query: str) -> list[dict]:
        self.queries.append(query)
        return self.search(query)

    @cache
    def search(self, query: str) -> list[dict]:
        # The corpus is unchanged; repeated writer output can reuse real FTS results.
        phrase = '"' + query.replace('"', '""') + '"'
        return [
            {"content": row[0]}
            for row in self.database.execute(
                "SELECT search_text FROM chunks_fts WHERE chunks_fts MATCH ?", (phrase,)
            )
        ]


@pytest.fixture
def query_database():
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE VIRTUAL TABLE chunks_fts USING fts5("
        "search_text, document_key UNINDEXED, tokenize='unicode61')"
    )
    try:
        yield connection
    finally:
        connection.close()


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
    assert QueryText("$eigenvalue$").spans == (Span(SpanKind.EN, "eigenvalue"),)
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


def test_randomized_lane_writers_never_execute_mixed_language_queries(query_database) -> None:
    generator = random.Random(20261103)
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
    executor = _RecordingExecutor(query_database)

    async def run():
        for _ in range(2000):
            executor.queries.clear()
            original = " ".join(generator.choice(fragments) for _ in range(4))
            question = QueryText(original)
            writers = {
                language: _CrossLanguageWriter(
                    language,
                    candidates,
                )
                for language in ("zh", "en")
            }
            lanes = [
                LanguageLane(language, writers[language], question, per_round_limit=2)
                for language in ("zh", "en")
            ]
            await asyncio.gather(*(lane.generate_round(1, executor, None) for lane in lanes))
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

    asyncio.run(run())
