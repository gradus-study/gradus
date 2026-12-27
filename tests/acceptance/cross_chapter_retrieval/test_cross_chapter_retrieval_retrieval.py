"""Cross-chapter retrieval: soft quota, concept plan retry and the book-language lane.

Offline only: every judge, concept LLM client, expander and FTS document loader is a fake defined here.
No network, no LLM, no book text, no settings files. Synthetic Chinese and English text only.

Interface assumptions (the implementation must match these):
  A2  gate.select_top_with_concept_quota(ranked, *, top_k, concepts, minimum=3) keeps its signature.
      Soft quota (default CONCEPT_SOFT_MIN_JEV = 1.2, inclusive) is applied inside it: a concept with no row
      in the top-k gets its best row with jev_score >= 1.2, replacing the lowest-ranked row that is not
      protected by the existing qualified quota. Items carry _key, concept, qualified, jev_score.
  A3  query_expander.decompose_concepts(question, *, intent, llm_client, multi_concept, timeout_seconds,
      complete_kwargs) keeps its signature. A reply that fails parsing is retried exactly once (2 calls in
      total); if still fallback_split the pipeline merges lane queries into the concept queries, visible
      in result["retrieval"]["trace"]["concept_plan"]["queries"].
  A4  position.load_exercise_rows(db_path, *, document_keys=None) keeps its signature; the book-language
      lane is observed in result["retrieval"]["lanes"] (one lane with language "en" that ran queries).
      The book-language lane runs only when the question has a parsed
      exercise position or an active concept plan, and then emits only the position query; without either,
      a book-scoped search adds no lane query.
  Pipeline entry: LibrarySearchPipeline(...).search(query, kb, intent=..., document_keys=...), as in
  tests/services/rag/test_library_search_unified_pool.py.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.query_expander import (  # noqa: E402
    ExpandedQueries,
    decompose_concepts,
)

DIGEST = "b" * 64
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "single_chapter_baseline.json"
POOL_CAP = 72
TOP_K = 10
NOT_IMPLEMENTED = "not implemented yet: {}"

INTENT_DEFINITION = {
    "intent_id": "definition_probe",
    "intent_text": "define",
    "required_types": ["定义"],
}
INTENT_CONCEPT = {
    "intent_id": "concept_compare",
    "intent_text": "compare",
    "required_types": ["定义"],
}


# ----------------------------------------------------------------- fakes


class FakeJudge:
    """Scores every candidate 1.0 (or ``score_of``), counts texts, never calls a network."""

    configured = True

    def __init__(self, score_of=None) -> None:
        self.score_of = score_of or (lambda _text: 1.0)
        self.texts: list[str] = []
        self.calls = 0
        # Each request's (query, candidates), so a gate can tell the whole-question
        # basis from the sub-question basis.
        self.by_query: list[tuple[str, list[str]]] = []

    def is_configured(self) -> bool:
        return True

    async def score(self, query: str, candidates: list[str], **kwargs: Any) -> JudgeResult:
        del kwargs
        self.calls += 1
        self.by_query.append((query, list(candidates)))
        self.texts.extend(candidates)
        return JudgeResult(
            [float(self.score_of(text)) for text in candidates],
            requests_used=1,
            types=["定义" for _ in candidates],
            labels=[["定义"] for _ in candidates],
        )


class FakeExpander:
    def __init__(self, queries: list[str]) -> None:
        self.queries = list(queries)

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        del original, max_queries
        return ExpandedQueries(list(self.queries), "llm")


class FakeConceptClient:
    """Replies from a script; once the script is used up every further call gets ``bad_reply``."""

    def __init__(self, replies: list[str], bad_reply: str = "not a json reply") -> None:
        self.replies = list(replies)
        self.bad_reply = bad_reply
        self.prompts: list[str] = []

    @property
    def calls(self) -> int:
        return len(self.prompts)

    async def complete(self, prompt: str, **kwargs: Any) -> str:
        del kwargs
        self.prompts.append(prompt)
        return self.replies.pop(0) if self.replies else self.bad_reply


def concept_reply(concepts: dict[str, list[str]]) -> str:
    return json.dumps(
        {"concepts": [{"concept": name, "queries": queries} for name, queries in concepts.items()]},
        ensure_ascii=False,
    )


def doc(key: str, section: str | None, text: str, page_index: int | None = None) -> SimpleNamespace:
    metadata: dict[str, Any] = {
        "file_name": key,
        "document_key": key,
        "source_digest": DIGEST,
        "source_schema_version": 1,
        "section": section,
    }
    if page_index is not None:
        # a PDF-style page locator: fulltext_index needs page, page_status and a section of None
        metadata["page_index"] = page_index
        metadata["page"] = page_index + 1
        metadata["page_status"] = "searchable"
        metadata["section"] = None
    return SimpleNamespace(text=text, metadata=metadata)


def make_config(**overrides: Any) -> LibrarySearchConfig:
    values: dict[str, Any] = {
        "jev_url": "http://127.0.0.1:1/decisions",
        "jev_api_key_env": "CROSSCH1_UNUSED_KEY",
        "per_query_limit": 60,
        "max_queries": 4,
        "max_rounds": 2,
        "qgate_max_calls": 200,
        "judge_max_items": 36,
        "search_timeout_seconds": 30.0,
        "trace_enabled": True,
        "final_jev_floor": 0.0,
    }
    values.update(overrides)
    return LibrarySearchConfig(**values)


def build_pipeline(
    root: Path,
    documents: dict[str, list[SimpleNamespace]],
    *,
    queries: list[str],
    judge: FakeJudge | None = None,
    concept_client: Any = None,
    config: LibrarySearchConfig | None = None,
) -> tuple[LibrarySearchPipeline, list[str], FakeJudge]:
    """Index ``documents`` as the KB ``books`` under ``root`` and return the pipeline."""
    raw = root / "knowledge_bases" / "books" / "raw"
    raw.mkdir(parents=True)
    paths = []
    for name in documents:
        path = raw / name
        path.write_bytes(b"fake")
        paths.append(str(path))
    fts = FulltextIndex(
        str(root / "knowledge_bases"),
        document_loader=lambda path, _kb: list(documents.get(path.name, [])),
    )
    judge = judge or FakeJudge()
    pipeline = LibrarySearchPipeline(
        str(root / "knowledge_bases"),
        config=config or make_config(),
        expander=FakeExpander(queries),
        judge=judge,
        fts_pipeline=fts,
        concept_client=concept_client,
    )
    assert asyncio.run(pipeline.initialize("books", paths))
    return pipeline, paths, judge


def storage_db(root: Path) -> Path:
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    return storage.database_path(next(root.rglob("fulltext_index.sqlite3")).parent)


def not_implemented(what: str) -> None:
    pytest.fail(NOT_IMPLEMENTED.format(what))


# ------------------------------------------------- single-chapter baseline


WORDS = [
    "特征值",
    "矩阵",
    "秩",
    "零度",
    "向量",
    "线性",
    "代数",
    "定义",
    "定理",
    "证明",
    "空间",
    "基",
]


def baseline_corpus() -> dict[str, list[SimpleNamespace]]:
    """24 synthetic books, 4 sections each; word mix is a fixed function of the indices (no RNG)."""
    documents: dict[str, list[SimpleNamespace]] = {}
    for book in range(24):
        key = f"base{book:02d}.md"
        blocks = []
        for part in range(4):
            words = []
            for step in range(9):
                words.append(WORDS[(book * 7 + part * 5 + step * 3) % len(WORDS)])
            text = (
                " ".join(words)
                + f" 页{book}-{part} "
                + " ".join(WORDS[(book + part) % len(WORDS)] for _ in range(book % 4 + 1))
            )
            blocks.append(doc(key, f"第{part + 1}节", text, page_index=part))
        documents[key] = blocks
    return documents


BASELINE_QUESTION = "特征值 与 秩 的 定义 是 什么"
BASELINE_QUERIES = ["特征值 矩阵", "秩 定义", "零度 空间"]


def collect_single_chapter_outcome(root: Path, scenario: str) -> dict[str, Any]:
    """Run one single-chapter question (no concept plan) and return its judged-pool outcome.

    scenario "definition_probe": ordinary single-chapter intent.
    scenario "concept_compare_no_plan": concept_compare intent but no concept client, so the concept
    plan is "skipped" and the question is still single-path.
    Only deterministic fields are returned (no timings, no usage).
    """
    intent = INTENT_DEFINITION if scenario == "definition_probe" else INTENT_CONCEPT
    pipeline, _paths, judge = build_pipeline(
        root,
        baseline_corpus(),
        queries=list(BASELINE_QUERIES),
        config=make_config(candidate_pool=POOL_CAP),
    )
    result = asyncio.run(pipeline.search(BASELINE_QUESTION, "books", intent=intent))
    trace = result["retrieval"]["trace"]
    return {
        "scenario": scenario,
        "judge_texts": list(judge.texts),
        "pool": {
            key: trace["pool"][key]
            for key in ("limit", "dedup_count", "selected", "neighbours", "chunk_ids")
        },
        "concept_plan_status": trace["concept_plan"]["status"],
        "sources": [
            {
                "chunk_id": s.get("chunk_id"),
                "document_key": s.get("document_key"),
                "page_index": s.get("page_index"),
                "text": s.get("text"),
                "jev_score": s.get("jev_score"),
            }
            for s in result["sources"]
        ],
    }


# ------------------------------------------------------------------ A2


def _ranked(items: list[tuple[str, str | None, bool, float]]) -> list[dict[str, Any]]:
    """(key, concept, qualified, jev) in rank order; index is the rank."""
    return [
        {
            "_key": key,
            "concept": concept,
            "qualified": qualified,
            "jev_score": jev,
            "bm25_score": 1.0,
            "_first_index": i,
        }
        for i, (key, concept, qualified, jev) in enumerate(items)
    ]


def _quota(ranked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from deeptutor.services.rag.pipelines.library_search import gate

    return gate.select_top_with_concept_quota(ranked, top_k=TOP_K, concepts=["甲", "乙"], minimum=3)


def _scenario_absent_concept(jev_best: float, jev_other: float) -> list[dict[str, Any]]:
    """Ten concept-甲 rows at ranks 0..9 (qualified, JEV 3.0); concept 乙 only below the top-k."""
    items = [(f"j{i}", "甲", True, 3.0) for i in range(10)]
    items.append(("y-low", "乙", False, jev_other))
    items.append(("y-best", "乙", False, jev_best))
    items.append(("tail", "甲", False, 0.2))
    return _ranked(items)


def test_absent_concept_gets_best_row_above_soft_threshold() -> None:
    """乙 is absent from the top-10; its best row with JEV >= 1.2 (rank 11) replaces the lowest
    unprotected row (rank 9). The three qualified 甲 rows stay. top_k stays 10."""
    ranked = _scenario_absent_concept(jev_best=1.8, jev_other=1.1)
    keys = [item["_key"] for item in _quota(ranked)]
    assert len(keys) == TOP_K
    assert "y-best" in keys, "best concept-乙 row above 1.2 enters the top-k"
    assert "j9" not in keys, "lowest unprotected row is the one replaced"
    assert {"j0", "j1", "j2"} <= set(keys), "qualified quota rows stay protected"
    assert "y-low" not in keys, "a 乙 row below 1.2 is not inserted"


def test_threshold_is_inclusive_at_1_2() -> None:
    """A best row with JEV exactly 1.2 qualifies (JEV >= 1.2)."""
    keys = [item["_key"] for item in _quota(_scenario_absent_concept(jev_best=1.2, jev_other=0.9))]
    assert "y-best" in keys and "j9" not in keys and len(keys) == TOP_K


def test_no_row_at_threshold_keeps_top_k_unchanged() -> None:
    """When no 乙 row reaches 1.2 the top-10 is exactly the existing top-10."""
    ranked = _scenario_absent_concept(jev_best=1.19, jev_other=0.5)
    assert [item["_key"] for item in _quota(ranked)] == [item["_key"] for item in ranked[:TOP_K]]


def test_present_concept_is_left_alone() -> None:
    """A concept already in the top-10 needs no soft seat; the result equals the existing one."""
    items = [(f"j{i}", "甲", True, 3.0) for i in range(5)]
    items.append(("x5", None, False, 0.5))
    items.append(("y5", "乙", False, 1.5))
    items.extend((f"k{i}", "甲", False, 0.4) for i in range(4))
    items.append(("y-late", "乙", False, 2.5))
    ranked = _ranked(items)
    assert [item["_key"] for item in _quota(ranked)] == [item["_key"] for item in ranked[:TOP_K]]


def test_top_k_length_is_always_ten() -> None:
    """The output length is top_k (10) and has no duplicate row when a soft seat is added."""
    keys = [item["_key"] for item in _quota(_scenario_absent_concept(jev_best=1.8, jev_other=1.1))]
    assert len(keys) == TOP_K and len(set(keys)) == TOP_K


# ------------------------------------------------------------------ A3


QUESTION_SPLIT = "比较 秩 和 零度"
VALID_TWO = concept_reply(
    {"秩": ["秩 定义", "rank definition"], "零度": ["零度 定义", "nullity definition"]}
)


def _decompose(replies: list[str]) -> tuple[Any, FakeConceptClient]:
    client = FakeConceptClient(replies)
    plan = asyncio.run(
        decompose_concepts(
            QUESTION_SPLIT,
            intent=SimpleNamespace(
                intent_id="concept_compare", intent_text="compare", required_types=()
            ),
            llm_client=client,
            multi_concept=False,
            timeout_seconds=5.0,
            complete_kwargs={},
        )
    )
    return plan, client


def test_unparseable_first_reply_is_retried_once() -> None:
    """A failed parse is retried once; the second reply is valid, so the plan is used with 2 calls."""
    plan, client = _decompose(["this is not json", VALID_TWO])
    assert client.calls == 2
    assert plan.status == "used"
    assert tuple(plan.concepts) == ("秩", "零度")


def test_retry_is_exactly_one_extra_call() -> None:
    """Two failed replies lead to fallback_split after exactly 2 calls; no third call."""
    plan, client = _decompose(["bad one", "bad two", VALID_TWO])
    assert client.calls == 2, "exactly one retry"
    assert plan.status == "fallback_split"
    assert tuple(plan.concepts) == ("秩", "零度")


def test_valid_first_reply_is_not_retried() -> None:
    """A valid first reply is used with one call."""
    plan, client = _decompose([VALID_TWO])
    assert client.calls == 1 and plan.status == "used"


def test_lane_queries_merged_into_concept_queries_when_still_fallback(tmp_path: Path) -> None:
    """fallback_split after the retry merges the lane query into the concept queries."""
    lane_query = "线性 代数 特征值 向量"
    client = FakeConceptClient([], bad_reply="not json at all")
    pipeline, _paths, _judge = build_pipeline(
        tmp_path,
        baseline_corpus(),
        queries=[lane_query],
        concept_client=client,
    )
    result = asyncio.run(pipeline.search("比较 特征值 和 秩", "books", intent=INTENT_CONCEPT))
    plan = result["retrieval"]["concept_plan"]
    assert plan["status"] == "fallback_split"
    assert client.calls == 2, "the concept call is retried once and not more"
    assert lane_query in result["retrieval"]["queries"]


# ------------------------------------------------------------------ A4


def _exercise_corpus() -> dict[str, list[SimpleNamespace]]:
    """PDF-style pages. Page 1 opens with 习题 (an existing candidate); page 2 is its continuation (no marker);
    chapter 2 starts on page 3.
    A second book has numbered lines but no exercise heading anywhere."""
    return {
        "rudinlike.md": [
            doc("rudinlike.md", None, "PAGE0-PLAIN 第一章 实数 的 性质 说明", page_index=0),
            doc(
                "rudinlike.md",
                None,
                "PAGE1-EXERCISE-MARK 习题 1.1 1. If r is rational and r is not zero",
                page_index=1,
            ),
            doc(
                "rudinlike.md",
                None,
                "PAGE2-CONTINUATION 2. Prove that there is no rational number whose square is twelve",
                page_index=2,
            ),
            doc(
                "rudinlike.md", None, "PAGE3-CH2-HEADER 第二章 连续函数 的 定义 说明", page_index=3
            ),
            doc(
                "rudinlike.md",
                None,
                "PAGE4-CH2-BODY 1. Chapter two body text with a plain definition",
                page_index=4,
            ),
        ],
        "plainbook.md": [
            doc(
                "plainbook.md",
                None,
                "OTHER-BOOK 2. Prove something in a book with no heading marker",
                page_index=0,
            ),
        ],
    }


def test_continuation_page_of_exercise_section_is_a_candidate(tmp_path: Path) -> None:
    """A page with no section label whose previous page is the chapter's 习题 section is an
    exercise candidate; the chapter-2 pages and the other book are not."""
    from deeptutor.services.rag.pipelines.library_search.position import load_exercise_rows

    build_pipeline(tmp_path, _exercise_corpus(), queries=["有理数"])
    texts = [str(item.get("content") or "") for item in load_exercise_rows(storage_db(tmp_path))]
    joined = "\n".join(texts)
    assert any("PAGE1-EXERCISE-MARK" in text for text in texts), (
        "section-marked page stays a candidate"
    )
    assert "PAGE2-CONTINUATION" in joined, "continuation page of the 习题 section is a candidate"
    assert "PAGE3-CH2-HEADER" not in joined, (
        "chapter 2 header is outside the chapter-1 exercise section"
    )
    assert "PAGE4-CH2-BODY" not in joined, "pages after the next chapter are not candidates"
    assert "OTHER-BOOK" not in joined, (
        "a book without an exercise heading gets no continuation candidates"
    )


def test_continuation_rows_respect_document_scope(tmp_path: Path) -> None:
    """Document_keys still restricts exercise rows to the named book."""
    from deeptutor.services.rag.pipelines.library_search.position import load_exercise_rows

    build_pipeline(tmp_path, _exercise_corpus(), queries=["有理数"])
    rows = load_exercise_rows(storage_db(tmp_path), document_keys=["plainbook.md"])
    assert rows == []


ENGLISH_BOOK = {
    "english_book.md": [
        doc(
            "english_book.md",
            "Chapter 3",
            "Eigenvalues and rank of linear maps are defined here.",
            page_index=0,
        ),
        doc(
            "english_book.md",
            "Chapter 3",
            "The nullity of a matrix equals its dimension minus rank.",
            page_index=1,
        ),
    ],
}
GENERIC_EN_TYPE_WORDS = ("definition", "theorem", "proof", "example", "application", "figure")


def _round_one_queries(result: dict[str, Any], language: str) -> list[str]:
    """Round-one query texts executed in the lane of ``language`` (empty when the lane is absent)."""
    return [
        str(query.get("query"))
        for lane in result["retrieval"]["lanes"]
        if lane.get("language") == language
        for query in lane.get("queries") or []
        if query.get("round") == 1
    ]


def test_book_language_lane_runs_when_book_language_differs(tmp_path: Path) -> None:
    """A book-scoped search over an English book with a
    Chinese question that names an exercise position ("第一章习题第 2 题") runs the English lane with the
    position query "chapter 1 exercise 2". The book-language lane emits ONLY the position query: no
    generic type word (bare "exercise", or "definition", "theorem", "proof", ...) is sent in English.

    Behavioural check: the English round-one queries of the book-scoped search equal the unscoped
    search's English round-one queries plus exactly the position query. The unscoped search has no
    book scope, so the book-language feature is inactive there.

    Before implementation this may pass (the per-round limit can cut the type word); the no-position
    guard below is the test that fails before item 3.
    """
    pipeline, _paths, _judge = build_pipeline(
        tmp_path / "scoped", ENGLISH_BOOK, queries=["特征值 定义"]
    )
    scoped = asyncio.run(
        pipeline.search(
            "第一章习题第 2 题",
            "books",
            intent=INTENT_DEFINITION,
            document_keys=["english_book.md"],
        )
    )
    unscoped_pipeline, _paths, _judge = build_pipeline(
        tmp_path / "unscoped", ENGLISH_BOOK, queries=["特征值 定义"]
    )
    unscoped = asyncio.run(
        unscoped_pipeline.search("第一章习题第 2 题", "books", intent=INTENT_DEFINITION)
    )

    en_queries = _round_one_queries(scoped, "en")
    assert "chapter 1 exercise 2" in en_queries, "the English lane carries the position query"
    assert "chapter 1 exercise 2" not in _round_one_queries(unscoped, "en")
    extra = [query for query in en_queries if query not in _round_one_queries(unscoped, "en")]
    assert extra == ["chapter 1 exercise 2"], (
        f"only the position query is added to the English lane: {extra}"
    )
    assert not any(query.strip().lower() == "exercise" for query in en_queries), "no bare type word"
    for query in en_queries:
        assert not any(word in query.lower() for word in GENERIC_EN_TYPE_WORDS), (
            f"no generic type-word query in the English lane: {query!r}"
        )


def test_no_position_no_plan_adds_no_book_language_queries(tmp_path: Path) -> None:
    """The original no-position question on an English
    book, "特征值 的 定义 是 什么", with no concept plan, adds no book-language lane queries.

    Behavioural check: the book-scoped search runs the same round-one queries in every language lane as
    the unscoped search (which has no book scope and therefore no book-language feature). In particular
    the English lane must not gain the type word "definition". This is the single-chapter book-scoped
    guard: no extra lane or query without a position or an active concept plan.

    FAILS before item 3 (the English lane gets the type word "definition" from the book-language source).
    """
    question = "特征值 的 定义 是 什么"
    pipeline, _paths, _judge = build_pipeline(
        tmp_path / "scoped", ENGLISH_BOOK, queries=["特征值 定义"]
    )
    scoped = asyncio.run(
        pipeline.search(
            question, "books", intent=INTENT_DEFINITION, document_keys=["english_book.md"]
        )
    )
    unscoped_pipeline, _paths, _judge = build_pipeline(
        tmp_path / "unscoped", ENGLISH_BOOK, queries=["特征值 定义"]
    )
    unscoped = asyncio.run(unscoped_pipeline.search(question, "books", intent=INTENT_DEFINITION))

    for language in ("zh", "en"):
        assert _round_one_queries(scoped, language) == _round_one_queries(unscoped, language), (
            f"no book-language query is added to the {language} lane without a position or a concept plan"
        )
    assert "definition" not in _round_one_queries(scoped, "en"), (
        "the English lane gets no type word"
    )


def test_book_language_lane_not_needed_when_languages_match(tmp_path: Path) -> None:
    """No English-book lane is required for a Chinese book (existing behaviour)."""
    documents = baseline_corpus()
    pipeline, _paths, _judge = build_pipeline(tmp_path, documents, queries=["特征值 矩阵"])
    result = asyncio.run(
        pipeline.search(
            BASELINE_QUESTION, "books", intent=INTENT_DEFINITION, document_keys=["base00.md"]
        )
    )
    assert isinstance(result["retrieval"]["lanes"], list)
