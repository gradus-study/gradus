"""Concept seats, soft quota, concept retry, exercise sections, book lanes.

Offline: every judge, expander, concept client and document loader is a fake defined here.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.gate import ConceptQuota
from deeptutor.services.rag.pipelines.library_search.intent import RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.lanes import (
    BookLanguageQueries,
    BookLanguageQueryWriter,
    LaneProposal,
    SourceLaneQueryWriter,
)
from deeptutor.services.rag.pipelines.library_search.language import QueryText
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.position import (
    EXERCISE_ROWS_CACHE,
    ExerciseRowsCache,
    ExerciseSectionScanner,
    PositionRef,
    chunk_row_from_db,
    load_exercise_rows,
    position_matches,
)
from deeptutor.services.rag.pipelines.library_search.query_expander import (
    ConceptPlan,
    ExpandedQueries,
    decompose_concepts,
)

DIGEST = "c" * 64
INTENT_DEFINITION = {
    "intent_id": "definition_probe",
    "intent_text": "define",
    "required_types": ["定义"],
}
INTENT_EXERCISE = {
    "intent_id": "exercise_catalog",
    "intent_text": "exercise",
    "required_types": ["习题"],
}
INTENT_CONCEPT = {
    "intent_id": "concept_compare",
    "intent_text": "compare",
    "required_types": ["定义"],
}


# ----------------------------------------------------------------- fakes


class _Judge:
    configured = True

    def __init__(self) -> None:
        self.texts: list[str] = []

    def is_configured(self) -> bool:
        return True

    async def score(self, query: str, candidates: list[str], **kwargs: Any) -> JudgeResult:
        del query, kwargs
        self.texts.extend(candidates)
        return JudgeResult(
            [1.0 for _ in candidates],
            requests_used=1,
            types=["定义" for _ in candidates],
            labels=[["定义"] for _ in candidates],
        )


class _Expander:
    def __init__(self, queries: list[str]) -> None:
        self.queries = list(queries)

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        del original, max_queries
        return ExpandedQueries(list(self.queries), "llm")


class _ConceptClient:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = list(replies)
        self.calls = 0

    async def complete(self, prompt: str, **kwargs: Any) -> str:
        del prompt, kwargs
        self.calls += 1
        reply = self.replies.pop(0) if self.replies else "not json"
        if isinstance(reply, BaseException):
            raise reply
        return reply


class _UsageClient:
    def __init__(self, replies: list[tuple[str, dict[str, Any]]]) -> None:
        self.replies = list(replies)
        self.calls = 0

    async def complete_with_usage(self, prompt: str, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        del prompt, kwargs
        self.calls += 1
        return self.replies.pop(0)


def _page(key: str, text: str, page_index: int) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": key,
            "document_key": key,
            "source_digest": DIGEST,
            "source_schema_version": 1,
            "section": None,
            "page_index": page_index,
            "page": page_index + 1,
            "page_status": "searchable",
        },
    )


def _config(**overrides: Any) -> LibrarySearchConfig:
    values: dict[str, Any] = {
        "jev_url": "http://127.0.0.1:1/decisions",
        "jev_api_key_env": "CROSSCH1_CODER_UNUSED_KEY",
        "per_query_limit": 60,
        "max_queries": 4,
        "max_rounds": 2,
        "qgate_max_calls": 200,
        "judge_max_items": 36,
        "search_timeout_seconds": 30.0,
        "trace_enabled": True,
    }
    values.update(overrides)
    return LibrarySearchConfig(**values)


def _pipeline(
    root: Path,
    documents: dict[str, list[SimpleNamespace]],
    *,
    queries: list[str],
    concept_client: Any = None,
    config: LibrarySearchConfig | None = None,
) -> LibrarySearchPipeline:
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
    pipeline = LibrarySearchPipeline(
        str(root / "knowledge_bases"),
        config=config or _config(),
        expander=_Expander(queries),
        judge=_Judge(),
        fts_pipeline=fts,
        concept_client=concept_client,
    )
    assert asyncio.run(pipeline.initialize("books", paths))
    return pipeline


def _db(root: Path) -> Path:
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    return storage.database_path(next(root.rglob("fulltext_index.sqlite3")).parent)


def _row(key: str, bm25: float, **extra: Any) -> dict[str, Any]:
    return {"_key": key, "bm25_score": bm25, **extra}


# ------------------------------------------------------------------ config


def test_config_defaults_and_env_overrides_for_concept_seats() -> None:
    config = LibrarySearchConfig()
    assert config.concept_reserved_rows == 4 and config.concept_soft_min_jev == 1.2
    env = LibrarySearchConfig.from_env(
        {
            "DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_RESERVED_ROWS": "5",
            "DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_SOFT_MIN_JEV": "1.5",
        }
    )
    assert env.concept_reserved_rows == 5 and env.concept_soft_min_jev == 1.5
    bad = LibrarySearchConfig.from_env(
        {
            "DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_RESERVED_ROWS": "99",
            "DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_SOFT_MIN_JEV": "x",
        }
    )
    assert bad.concept_reserved_rows == 4 and bad.concept_soft_min_jev == 1.2
    with pytest.raises(ValueError):
        LibrarySearchConfig(concept_reserved_rows=-1)
    with pytest.raises(ValueError):
        LibrarySearchConfig(concept_soft_min_jev=4.0)


# ------------------------------------------------------------------ soft quota


def _ranked(
    items: list[tuple[str, str | None, bool, float | None]], **extra: Any
) -> list[dict[str, Any]]:
    return [
        {"_key": key, "concept": concept, "qualified": qualified, "jev_score": jev, **extra}
        for key, concept, qualified, jev in items
    ]


def test_soft_quota_never_takes_the_only_row_of_another_concept() -> None:
    items = [(f"a{i}", "甲", True, 3.0) for i in range(9)]
    items.append(("b-only", "乙", False, 0.4))
    items.append(("c-best", "丙", False, 1.5))
    picked = [
        item["_key"]
        for item in ConceptQuota(top_k=10, concepts=["甲", "乙", "丙"]).select(_ranked(items))
    ]
    assert "b-only" in picked and "c-best" in picked and "a8" not in picked and len(picked) == 10


def test_soft_quota_two_absent_concepts_fill_in_concept_order() -> None:
    items = [(f"a{i}", "甲", i < 3, 3.0) for i in range(10)]
    items += [("c1", "丙", False, 1.3), ("b1", "乙", False, 1.25)]
    picked = [
        item["_key"]
        for item in ConceptQuota(top_k=10, concepts=["甲", "乙", "丙"]).select(_ranked(items))
    ]
    assert {"b1", "c1"} <= set(picked) and "a9" not in picked and "a8" not in picked


def test_soft_quota_all_protected_keeps_top_k_and_skips_unscored_and_backfill() -> None:
    items = [(f"a{i}", "甲", True, 3.0) for i in range(10)] + [("b1", "乙", False, 2.5)]
    ranked = _ranked(items)
    quota = ConceptQuota(top_k=10, concepts=["甲", "乙"], minimum=10)
    assert [item["_key"] for item in quota.select(ranked)] == [f"a{i}" for i in range(10)]
    unscored = _ranked(
        [(f"a{i}", "甲", True, 3.0) for i in range(10)] + [("b1", "乙", False, None)]
    )
    assert "b1" not in [
        i["_key"] for i in ConceptQuota(top_k=10, concepts=["甲", "乙"]).select(unscored)
    ]
    backfill = _ranked([(f"a{i}", "甲", True, 3.0) for i in range(10)])
    backfill.append(
        {"_key": "b1", "concept": "乙", "qualified": False, "jev_score": 2.0, "backfill": True}
    )
    assert "b1" not in [
        i["_key"] for i in ConceptQuota(top_k=10, concepts=["甲", "乙"]).select(backfill)
    ]


def test_soft_quota_threshold_is_configurable() -> None:
    items = [(f"a{i}", "甲", True, 3.0) for i in range(10)] + [("b1", "乙", False, 1.3)]
    ranked = _ranked(items)
    high = ConceptQuota(top_k=10, concepts=["甲", "乙"], soft_min_jev=1.4).select(ranked)
    low = ConceptQuota(top_k=10, concepts=["甲", "乙"], soft_min_jev=1.3).select(ranked)
    assert "b1" not in [i["_key"] for i in high] and "b1" in [i["_key"] for i in low]


# ------------------------------------------------------------------ decomposition retry


def _decompose(client: Any) -> ConceptPlan:
    return asyncio.run(
        decompose_concepts(
            "比较 秩 和 零度",
            intent=RetrievalIntent("concept_compare", "compare", ()),
            llm_client=client,
            timeout_seconds=5.0,
            complete_kwargs={},
        )
    )


def test_exception_is_not_retried() -> None:
    client = _ConceptClient([RuntimeError("down")])
    plan = _decompose(client)
    assert client.calls == 1 and plan.status == "fallback_split" and plan.llm_calls == 1


def test_retry_sums_usage_of_both_calls() -> None:
    good = json.dumps(
        {
            "concepts": [
                {"concept": "秩", "queries": ["秩"]},
                {"concept": "零度", "queries": ["零度"]},
            ]
        }
    )
    client = _UsageClient(
        [
            ("bad", {"input_tokens": 10, "output_tokens": 2, "cost": 0.001}),
            (good, {"input_tokens": 12, "output_tokens": 30, "cost": 0.002}),
        ]
    )
    plan = _decompose(client)
    assert plan.status == "used" and plan.llm_calls == 2
    assert (
        plan.input_tokens == 22 and plan.output_tokens == 32 and plan.cost == pytest.approx(0.003)
    )


def test_lane_queries_join_named_concepts_or_every_concept() -> None:
    plan = ConceptPlan(
        "fallback_split", ("秩", "零度"), {"秩": ("秩", "秩 定义"), "零度": ("零度",)}, 2
    )
    merged = plan.with_lane_queries(["秩 的 性质", "rank nullity", "秩 的 性质", ""])
    assert merged.queries["秩"] == ("秩", "秩 定义", "秩 的 性质", "rank nullity")
    assert merged.queries["零度"] == ("零度", "rank nullity")
    assert merged.status == "fallback_split" and merged.llm_calls == 2


# ------------------------------------------------------------------ exercise sections


def _english_book() -> dict[str, list[SimpleNamespace]]:
    return {
        "analysis.pdf": [
            _page(
                "analysis.pdf",
                "Contents\nIntro 1\nExercises 21\nBasic Topology 24\nExercises 43",
                0,
            ),
            _page("analysis.pdf", "1 THE REAL NUMBERS\nBody text about cuts.", 1),
            _page(
                "analysis.pdf",
                "End of the chapter body.\n\nEXERCISES\n\n1. If r is rational, prove it.",
                2,
            ),
            _page(
                "analysis.pdf", "2. Prove that there is no rational number whose square is 12.", 3
            ),
            _page(
                "analysis.pdf", "2 BASIC TOPOLOGY\nFinite sets. Compare Exercises 11(b) here.", 4
            ),
            _page(
                "analysis.pdf",
                "More topology.\n\nEXERCISES\n\n1. Prove that the empty set is closed.",
                5,
            ),
            _page("analysis.pdf", "2. Is every point of every open set a limit point?", 6),
        ],
    }


def test_heading_line_sections_map_to_chapters_by_order(tmp_path: Path) -> None:
    _pipeline(tmp_path, _english_book(), queries=["rational"])
    rows = load_exercise_rows(_db(tmp_path))
    by_text = {row["content"].split("\n")[0][:20]: row.get("exercise_chapter") for row in rows}
    assert by_text["End of the chapter b"] == 1 and by_text["2. Prove that there "] == 1
    assert by_text["More topology."] == 2 and by_text["2. Is every point of"] == 2
    heading = [row for row in rows if row["content"].startswith("2 BASIC")]
    # an existing candidate (exercise word in its opening) but outside every section
    assert heading and "exercise_chapter" not in heading[0], "the chapter heading ends section 1"
    first = position_matches(rows, PositionRef(1, 2, None))
    assert [row["content"][:9] for row, _m in first][0] == "2. Prove "
    assert {method for _row, method in first} == {"exercise_section"}
    second = position_matches(rows, PositionRef(2, 2, None))
    assert second and all(row.get("exercise_chapter") == 2 for row, _m in second)


def test_toc_and_citations_do_not_start_sections(tmp_path: Path) -> None:
    _pipeline(tmp_path, _english_book(), queries=["rational"])
    connection = sqlite3.connect(_db(tmp_path))
    try:
        rows = [
            chunk_row_from_db(row)
            for row in connection.execute(
                "SELECT id, file_name, document_key, source_digest, page, page_label, page_index, "
                "section, locator_kind, content, block_ids, page_source, alignment_score, "
                "alignment_method, reference_text FROM chunks ORDER BY id"
            )
        ]
        scanner = ExerciseSectionScanner(connection)
        starts = [row["content"][:8] for row in rows if scanner.is_start(row)]
    finally:
        connection.close()
    assert starts == ["End of t", "More top"]


def test_numbered_headings_label_and_page_cap(tmp_path: Path) -> None:
    pages = [_page("ladr.pdf", "Body.\n\nExercises 3B\n\n1 Suppose T is linear.", 0)]
    pages += [_page("ladr.pdf", f"{n} Prove the claim number {n}.", n) for n in range(1, 14)]
    _pipeline(tmp_path, {"ladr.pdf": pages}, queries=["linear"])
    rows = load_exercise_rows(_db(tmp_path))
    assert all(
        row.get("exercise_chapter") == 3 and row.get("exercise_label") == "B" for row in rows
    )
    assert max(row["page_index"] for row in rows) == ExerciseSectionScanner.MAX_PAGES
    matched = position_matches(rows, PositionRef(3, 5, "B"))
    assert matched and matched[0][1] == "exercise_section"
    assert position_matches(rows, PositionRef(3, 5, "C")) == []


def test_english_chapter_in_opening_text_ends_a_numbered_section(tmp_path: Path) -> None:
    pages = [
        _page("book.pdf", "TAG-1 Exercises 1.1 1. Show the first claim.", 0),
        _page("book.pdf", "TAG-2 2. Show the second claim.", 1),
        _page("book.pdf", "TAG-3 Chapter 2 Limits begin here.", 2),
    ]
    _pipeline(tmp_path, {"book.pdf": pages}, queries=["claim"])
    texts = [row["content"] for row in load_exercise_rows(_db(tmp_path))]
    assert any(text.startswith("TAG-2") for text in texts)
    assert not any(text.startswith("TAG-3") for text in texts)


def test_book_scoped_position_question_uses_the_exercise_section(tmp_path: Path) -> None:
    pipeline = _pipeline(tmp_path, _english_book(), queries=["第一章 习题"])
    result = asyncio.run(
        pipeline.search(
            "第一章习题第 2 题要求证明什么",
            "books",
            intent=INTENT_EXERCISE,
            document_keys=["analysis.pdf"],
        )
    )
    position = result["retrieval"]["trace"]["position"]
    assert position["chunk_ids"] and set(position["method"].values()) == {"exercise_section"}


# ------------------------------------------------------------------ book-language lane


def test_book_language_query_is_the_position_query_only() -> None:
    zh_question = QueryText("第一章习题第 2 题要求证明什么")
    exercise = RetrievalIntent("exercise_catalog", "", ("习题",))
    assert BookLanguageQueries.build(zh_question, "en", exercise) == ("chapter 1 exercise 2",)
    assert BookLanguageQueries.build(QueryText("Chapter 2 exercise 5"), "zh", exercise) == (
        "第2章 习题 5",
    )
    definition = RetrievalIntent("definition_probe", "", ("定义",))
    assert (
        BookLanguageQueries.build(QueryText("What is the definition of $f$?"), "zh", definition)
        == ()
    )


def test_book_language_writer_appends_only_in_round_one() -> None:
    writer = BookLanguageQueryWriter(SourceLaneQueryWriter("en"), ("definition",))
    question = QueryText("特征值 的 定义")
    first = asyncio.run(writer.propose(question, round_no=1, used=(), feedback=None, limit=2))
    later = asyncio.run(writer.propose(question, round_no=2, used=(), feedback=None, limit=2))
    assert (
        isinstance(first, LaneProposal) and first.queries == ["definition"] and later.queries == []
    )


def _round_one(result: dict[str, Any], language: str) -> list[str]:
    return [
        str(entry.get("query"))
        for lane in result["retrieval"]["lanes"]
        if lane.get("language") == language
        for entry in lane.get("queries") or []
        if entry.get("round") == 1
    ]


ZH_BOOK = {
    "zh_book.md": [
        _page("zh_book.md", "特征值 的 定义 在 这里 给出。", 0),
        _page("zh_book.md", "矩阵 的 秩 与 零度 的 关系。", 1),
    ]
}


def test_english_position_question_over_chinese_book_runs_the_chinese_position_query(
    tmp_path: Path,
) -> None:
    pipeline = _pipeline(tmp_path, ZH_BOOK, queries=["eigenvalue exercise"])
    result = asyncio.run(
        pipeline.search(
            "Chapter 2 exercise 5", "books", intent=INTENT_EXERCISE, document_keys=["zh_book.md"]
        )
    )
    assert _round_one(result, "zh") == ["第 2 章 习题 5"], (
        "the lane validator renders the symbols apart"
    )


def test_book_scoped_question_without_position_or_plan_runs_the_unscoped_queries(
    tmp_path: Path,
) -> None:
    """No position and no concept plan, so the book scope adds no query."""
    question = "What is the definition of an eigenvalue?"
    scoped_pipeline = _pipeline(tmp_path / "scoped", ZH_BOOK, queries=["eigenvalue definition"])
    scoped = asyncio.run(
        scoped_pipeline.search(
            question, "books", intent=INTENT_DEFINITION, document_keys=["zh_book.md"]
        )
    )
    unscoped_pipeline = _pipeline(tmp_path / "unscoped", ZH_BOOK, queries=["eigenvalue definition"])
    unscoped = asyncio.run(unscoped_pipeline.search(question, "books", intent=INTENT_DEFINITION))
    for language in ("zh", "en"):
        assert _round_one(scoped, language) == _round_one(unscoped, language)
    assert scoped["retrieval"]["omitted_languages"] == unscoped["retrieval"]["omitted_languages"]


def test_concept_question_without_position_adds_no_type_word_query(tmp_path: Path) -> None:
    reply = json.dumps(
        {
            "concepts": [
                {"concept": "特征值", "queries": ["特征值"]},
                {"concept": "秩", "queries": ["秩"]},
            ]
        },
        ensure_ascii=False,
    )
    documents = {"en_book.md": [_page("en_book.md", "Eigenvalues and rank are defined here.", 0)]}
    pipeline = _pipeline(
        tmp_path, documents, queries=["特征值 秩"], concept_client=_ConceptClient([reply])
    )
    result = asyncio.run(
        pipeline.search(
            "比较 特征值 和 秩", "books", intent=INTENT_CONCEPT, document_keys=["en_book.md"]
        )
    )
    assert _round_one(result, "en") == []


def test_whole_kb_search_adds_no_book_language_lane_queries(tmp_path: Path) -> None:
    documents = {"en_book.md": [_page("en_book.md", "Eigenvalues are defined here.", 0)]}
    pipeline = _pipeline(tmp_path, documents, queries=["特征值 定义"])
    result = asyncio.run(
        pipeline.search("特征值 的 定义 是 什么", "books", intent=INTENT_DEFINITION)
    )
    en = [lane for lane in result["retrieval"]["lanes"] if lane.get("language") == "en"]
    assert not en or not en[0]["queries"]


# ------------------------------------------------------------------ Exercise sections


def _scan_texts(tmp_path: Path, pages: list[str], key: str = "book.pdf") -> list[dict[str, Any]]:
    _pipeline(
        tmp_path,
        {key: [_page(key, text, index) for index, text in enumerate(pages)]},
        queries=["x"],
    )
    return [row for row in load_exercise_rows(_db(tmp_path)) if "exercise_chapter" in row]


def test_section_stops_at_an_untitled_chapter_page_and_a_numbered_theorem(tmp_path: Path) -> None:
    """Rudin-like: chapter 2 exercises, then a chapter page whose number line was lost, then 3.1 Theorem."""
    rows = _scan_texts(
        tmp_path,
        [
            "Body.\n\nEXERCISES\n\n1. Prove that the empty set is closed.",
            "29. Prove that every open set is a union of segments.\n\n30. Imitate the proof.",
            "NUMERICAL SEQUENCES AND SERIES\n\nAs the title indicates, this chapter deals with sequences.",
            "3.1 Theorem Let p be a point.\n\nProof (a) Suppose.",
        ],
    )
    assert [row["page_index"] for row in rows] == [0, 1]


def test_section_stops_at_body_text_page_without_items(tmp_path: Path) -> None:
    rows = _scan_texts(
        tmp_path,
        [
            "Body.\n\nEXERCISES\n\n1. Prove the first claim.",
            "The function concept and some of the related terminology were introduced earlier.",
        ],
    )
    assert [row["page_index"] for row in rows] == [0]


def test_zh_section_stops_at_the_next_section_and_at_chapter_summary(tmp_path: Path) -> None:
    """ODE-like: 习题2.1 then §2.2 body; 习题2.4 then 本章学习要点."""
    rows = _scan_texts(
        tmp_path,
        [
            "习题2.1\n\n1. 求下列方程的解：\n\n(1) 方程甲",
            "5. 求具有性质的函数.\n\n§2.2 线性微分方程与常数变易法\n\n一阶线性微分方程",
            "现在讨论非齐次线性微分方程通解的求法.",
            "习题2.4\n\n1. 求解下列方程：\n\n(1) 方程乙",
            "本章学习要点\n\n在这一章里，我们讨论了一阶方程.",
        ],
    )
    assert [(row["page_index"], row["exercise_chapter"]) for row in rows] == [(0, 2), (3, 2)]


def test_toc_prose_and_unshaped_headings_do_not_start_sections(tmp_path: Path) -> None:
    rows = _scan_texts(
        tmp_path,
        [
            "Exercises 43\nSome other entry",
            "9. 证明满足习题 1.2 第 8 题所给条件的曲线是抛物线族.",
            "Summary of the chapter.\n\nEXERCISES\n\nThe exercises below are optional reading only.",
        ],
    )
    assert rows == []


def test_only_heading_line_sections_count_for_the_chapter_order(tmp_path: Path) -> None:
    """An unnumbered opening-text start does not shift the k-th-section chapter of later sections."""
    rows = _scan_texts(
        tmp_path,
        [
            "Body.\n\nEXERCISES\n\n1. First chapter exercise.",
            "2 BASIC TOPOLOGY\nBody of chapter two.",
            "TAG 习题 1. Prove a side remark in the opening text.",
            "3 CONTINUITY\nBody of chapter three.",
            "Body.\n\nEXERCISES\n\n1. Second heading-line section.",
        ],
    )
    by_page = {row["page_index"]: row["exercise_chapter"] for row in rows}
    assert by_page[0] == 1 and by_page[4] == 2 and by_page.get(2) is None


# ------------------------------------------------------------------ Position cap order


def test_exercise_section_rows_never_displace_legacy_rows_inside_the_cap() -> None:
    legacy = [
        {
            "chunk_id": 900 + i,
            "document_key": "a.pdf",
            "section": "第二章 习题",
            "content": f"{i}. 题目",
        }
        for i in range(1, 4)
    ]
    sections = [
        {
            "chunk_id": 100 + i,
            "document_key": "a.pdf",
            "section": None,
            "content": "1. 题目",
            "exercise_chapter": 2,
            "exercise_label": None,
        }
        for i in range(8)
    ]
    picked = position_matches([*sections, *legacy], PositionRef(2, 1, None))
    methods = [method for _row, method in picked]
    assert len(picked) == 8 and methods[:3] == ["heading"] * 3
    assert all(method == "exercise_section" for method in methods[3:])


# ------------------------------------------------------------------ Cache


def test_exercise_rows_are_cached_until_the_database_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pipeline(tmp_path, _english_book(), queries=["rational"])
    db = _db(tmp_path)
    calls = []
    original = ExerciseSectionScanner.sections

    def counting(self: ExerciseSectionScanner, candidates: Any) -> Any:
        calls.append(1)
        return original(self, candidates)

    monkeypatch.setattr(ExerciseSectionScanner, "sections", counting)
    first = load_exercise_rows(db)
    first[0]["content"] = "mutated by a caller"
    second = load_exercise_rows(db)
    assert len(calls) == 1 and second[0]["content"] != "mutated by a caller"
    scoped = load_exercise_rows(db, document_keys=["analysis.pdf"])
    assert len(calls) == 2 and len(scoped) == len(second)
    key = EXERCISE_ROWS_CACHE.key(db, None)
    assert EXERCISE_ROWS_CACHE.get(key) is not None
    stamp = EXERCISE_ROWS_CACHE.stamp(db)
    assert stamp == ExerciseRowsCache.stamp(db)


# ------------------------------------------------------------------ Retry deadline


class _SlowClient:
    def __init__(self, delays: list[float]) -> None:
        self.delays = list(delays)
        self.calls = 0

    async def complete_with_usage(self, prompt: str, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        del prompt, kwargs
        self.calls += 1
        await asyncio.sleep(self.delays.pop(0))
        return "bad", {"input_tokens": 7, "output_tokens": 1, "cost": 0.001}


def test_retry_shares_the_concept_deadline_and_keeps_the_first_usage() -> None:
    client = _SlowClient([0.3, 0.3])
    plan = asyncio.run(
        decompose_concepts(
            "比较 秩 和 零度",
            intent=RetrievalIntent("concept_compare", "compare", ()),
            llm_client=client,
            timeout_seconds=0.4,
            complete_kwargs={},
        )
    )
    assert client.calls == 2 and plan.status == "fallback_split" and plan.llm_calls == 2
    assert plan.input_tokens == 7 and plan.output_tokens == 1, "the timed-out call adds no usage"


def test_single_chapter_question_never_merges_fragments(tmp_path: Path) -> None:
    documents = {
        "analysis.pdf": [
            _page("analysis.pdf", "3.6 Theorem\n\n(a) Bounded sequences converge.", 0),
            _page("analysis.pdf", "Proof\n\n(a) Let E be the range.", 1),
        ]
    }
    judge = _Judge()
    pipeline = _pipeline(tmp_path, documents, queries=["bounded sequences"])
    pipeline._judge = judge
    result = asyncio.run(pipeline.search("bounded sequences", "books", intent=INTENT_DEFINITION))
    merged_form = (
        "3.6 Theorem\n\n(a) Bounded sequences converge.\n\nProof\n\n(a) Let E be the range."
    )
    assert merged_form not in judge.texts, (
        "no fragment merge (window rescoring may still join texts)"
    )
    assert not any("merged_neighbour" in source for source in result["sources"])
