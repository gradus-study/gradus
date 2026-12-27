"""Concept rounds (unit level, offline): variants, rewriter, seats, answer key, config."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json

from deeptutor.services.rag.pipelines.library_search.concept_rounds import (
    ConceptPoolBuilder,
    ConceptRewriter,
    ConceptRoundLimits,
    ConceptSeatSelector,
    ConceptState,
    ConceptVariants,
    SubQuestion,
)
from deeptutor.services.rag.pipelines.library_search.config import (
    DEFAULT_CONCEPT_COVER_MIN_JEV,
    JEV_REQUEST_HARD_CAP,
    LibrarySearchConfig,
)
from deeptutor.services.rag.pipelines.library_search.intent import ChunkType
from deeptutor.services.rag.pipelines.library_search.position import ExerciseSectionScanner


def test_request_cap_and_threshold_defaults() -> None:
    assert JEV_REQUEST_HARD_CAP == 48
    assert LibrarySearchConfig().concept_cover_min_jev == DEFAULT_CONCEPT_COVER_MIN_JEV
    config = LibrarySearchConfig.from_env({"DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_COVER_MIN_JEV": "1.0"})
    assert config.concept_cover_min_jev == 1.0


def test_definition_variants_need_no_model() -> None:
    variants = ConceptVariants.of("初值问题", [ChunkType.DEFINITION])
    assert variants == ["初值问题 称为", "所谓初值问题"]  # CJK head term: no English form
    latin = ConceptVariants.of("bounded sequence", [ChunkType.DEFINITION])
    assert latin == ["bounded sequence is called", "bounded sequence is defined as"]
    # mixed concepts follow the first ASCII letter or CJK character; other symbols are skipped
    assert ConceptVariants.of("ε-邻域", [ChunkType.DEFINITION]) == ["ε-邻域 称为", "所谓ε-邻域"]
    assert ConceptVariants.of("f(x) 连续", [ChunkType.DEFINITION])[0] == "f(x) 连续 is called"
    assert ConceptVariants.of("123", [ChunkType.DEFINITION])[0] == "123 is called"
    proof = ConceptVariants.of("compact", [ChunkType.PROOF, ChunkType.EXERCISE])
    assert "compact 证明" in proof and "compact exercise" in proof
    assert ConceptVariants.of("  ", []) == []


def test_need_more_variants_start_with_the_planner_query() -> None:
    variants = ConceptVariants.need_more("Heine-Borel theorem", [ChunkType.THEOREM_STATEMENT])
    assert variants[0] == "Heine-Borel theorem"
    assert "Heine-Borel theorem 定理" in variants
    assert len(variants) == len(set(variants))


def test_sub_question_names_only_its_concept_and_targeted_adds_missing_types() -> None:
    from deeptutor.services.rag.pipelines.library_search.query_expander import ConceptPlan

    plan = ConceptPlan("used", ("a", "b"), {})
    text = SubQuestion.of("compact", plan, "compare compact and connected", None)
    assert "compact" in text and "connected" not in text
    targeted = SubQuestion.targeted(text, [ChunkType.PROOF], "compare compact and connected")
    assert targeted.startswith(text) and "proof" in targeted


def test_round_robin_pool_is_capped_and_distinct() -> None:
    lists = [
        [{"_key": f"x{i}"} for i in range(30)],
        [{"_key": f"x{i}"} for i in range(5)] + [{"_key": f"y{i}"} for i in range(30)],
    ]
    pool = ConceptPoolBuilder.round_robin(lists, ConceptRoundLimits.POOL_ROWS)
    keys = [row["_key"] for row in pool]
    assert len(keys) == ConceptRoundLimits.POOL_ROWS == len(set(keys))
    assert keys[:2] == ["x0", "y0"] or keys[0] == "x0"


def test_coverage_is_inclusive_at_the_threshold() -> None:
    state = ConceptState("c", "q")
    assert not state.covered(1.6)
    state.caches[1] = {"k1": 1.6, "k2": None}
    assert state.covered(1.6) and not state.covered(1.61)
    assert state.best() == 1.6


def test_rewriter_prompt_and_parse() -> None:
    state = ConceptState("compact", "what is compact?")
    state.missing = [ChunkType.PROOF]
    state.queries[1] = ["compact set"]
    prompt = ConceptRewriter.prompt(
        "compare compact and open",
        [(state, [{"title": "Book", "page": 3, "types": ["definition"], "score": 1.5}])],
    )
    assert "Concept: compact" in prompt and "Found: Book p.3 definition score 1.5" in prompt
    assert "Missing types" in prompt and "compact set" in prompt
    raw = "```json\n" + json.dumps({"concepts": [
        {"concept": "compact", "queries": ["a", "b", "c"]}, {"concept": "other", "queries": ["z"]}]}) + "\n```"
    assert ConceptRewriter.parse(raw, ["compact"]) == {"compact": ["a", "b"]}
    assert ConceptRewriter.parse("not json", ["compact"]) == {}


def test_seat_selector_guarantees_covered_concepts_and_caps_three() -> None:
    ranked = [{"_key": f"a{i}", "concept": "A"} for i in range(6)] + [{"_key": "b0", "concept": "B"}]
    selector = ConceptSeatSelector(
        top_k=5, covered=["A", "B"], sub_scores={"A": {"a0": 2.5}, "B": {"b0": 2.0}}
    )
    keys = [row["_key"] for row in selector.select(ranked)]
    assert "b0" in keys and "a0" in keys
    # the cap of three is a preference: with no other rows left the fill ignores it
    assert len(keys) == 5 and keys.count("b0") == 1
    capped = ConceptSeatSelector(top_k=4, covered=["A"], sub_scores={"A": {"a0": 2.5}})
    ranked2 = [{"_key": f"a{i}", "concept": "A"} for i in range(5)] + [{"_key": "x", "concept": None}]
    assert [row["_key"] for row in capped.select(ranked2)] == ["a0", "a1", "a2", "x"]
    assert ConceptRoundLimits.MAX_SEATS == 3


def test_soft_seat_for_a_concept_that_is_not_covered() -> None:
    ranked = [{"_key": f"a{i}", "concept": "A"} for i in range(4)] + [{"_key": "b0", "concept": "B"}]
    selector = ConceptSeatSelector(
        top_k=2, covered=["A"], sub_scores={"A": {"a0": 2.0}, "B": {"b0": 1.3}}, soft_min=1.2
    )
    assert [row["_key"] for row in selector.select(ranked)] == ["a0", "b0"]
    strict = ConceptSeatSelector(top_k=2, covered=["A"], sub_scores={"A": {"a0": 2.0}, "B": {"b0": 1.1}}, soft_min=1.2)
    assert [row["_key"] for row in strict.select(ranked)] == ["a0", "a1"]


def test_answer_key_back_reference_is_not_an_exercise_heading() -> None:
    scanner = ExerciseSectionScanner(None)
    key = {"content": "Exercises 3.2 (p. 41)\nanswer 1: x = 2", "chunk_id": 9}
    assert scanner.heading(key) is None
    real = {"content": "Exercises 3.2\n1. Prove that x = 2.", "chunk_id": 10}
    assert scanner.heading(real) is not None
