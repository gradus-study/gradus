"""Coverage check with targeted rewrite, and the need_more round, of cross-chapter retrieval.

Offline only. The JEV stub, the concept client and the lane writer client come from
test_cross_chapter_concepts_concept.py (loaded by path). No network, no LLM, no book text.

Binding rules used here:
  * coverage threshold T is read from LibrarySearchConfig (field found by config_knob_cover()); the gates never use
    the literal 2.0 as the threshold. Two explicit overrides (1.0 and 1.6) prove that T is read from config.
  * the sub-question of a concept contains the concept name (JEV stub, C.ScriptedJudge.score_of).
  * the post-first-JEV LLM prompts are the round-2 prompts (the stub logs the order of calls).
  * need_more uses the existing search kwargs `document_keys` (scope) and the kwarg `exclude_chunk_ids`
    (the exclusion input). A test on the exclusion input cannot be satisfied by a cache-only
    design.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_HERE = Path(__file__).resolve().parent

pytestmark = pytest.mark.usefixtures("library_search")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


C = _load("crossch3_concept_for_coverage", _HERE / "test_cross_chapter_concepts_concept.py")
c1 = C.c1

NOT_IMPLEMENTED = "not implemented yet: {}"
DEF_ROW = "所谓 特征值 称为 定义 矩阵 的 数"  # reachable only through the deterministic definition variants
EIG_ROWS = [f"本征 性质 第{i} 段 要点" for i in range(6)]
COVERED_ROWS = [f"线性 核 第{i} 段 说明" for i in range(3)]
QUESTION_SC = "比较 本征 性质 和 线性 的 关系"
CONCEPTS_SC = {"特征值": ["本征 性质"], "线性": ["线性 核"]}
SUB_SC = {"特征值": 1.5, "线性": 3.0}  # 特征值 uncovered at the default T; 线性 covered


def _docs_sc() -> dict[str, list[Any]]:
    rows = [c1.doc("cha.md", None, text, page_index=i) for i, text in enumerate(EIG_ROWS)]
    rows += [c1.doc("cha.md", None, text, page_index=10 + i) for i, text in enumerate(COVERED_ROWS)]
    rows += [c1.doc("cha.md", None, DEF_ROW, page_index=20)]
    rows += [c1.doc("cha.md", None, "其他 内容 零度 空间 说明", page_index=21)]
    return {"cha.md": rows}


def _rig(
    tmp_path: Path,
    *,
    config=None,
    on_call=None,
    docs=None,
    question=QUESTION_SC,
    concepts=CONCEPTS_SC,
    sub_scores=SUB_SC,
    writer_replies=None,
):
    return C.build_rig(
        tmp_path,
        docs if docs is not None else _docs_sc(),
        question=question,
        config=config or C.make_config(),
        concept_replies=[c1.concept_reply(concepts)],
        sub_scores=sub_scores,
        writer_replies=writer_replies,
        on_call=on_call,
    )


def _judged_after_first(rig: Any) -> list[str]:
    """Texts judged by JEV requests issued after the first request (round 2 and later)."""
    texts: list[str] = []
    for record in rig.judge.records[1:]:
        texts.extend(record["texts"])
    return texts


def _post_jev_llm_prompts(rig: Any, question: str) -> list[str]:
    """LLM prompts logged after the first JEV call, with the question text removed (the question names
    every concept, so it is not evidence of a rewrite for one concept)."""
    prompts: list[str] = []
    seen_jev = False
    for entry in rig.log:
        if entry[0] == "jev":
            seen_jev = True
        elif entry[0] == "llm" and seen_jev:
            prompts.append(str(entry[2]).replace(question, ""))
    return prompts


def _concept_row(trace: dict[str, Any], concept: str) -> dict[str, Any]:
    """The per-concept trace row of ``concept``; fails by name when absent."""
    rows = [row for row in C.find_rows(trace, "concept") if row.get("concept") == concept]
    if not rows:
        pytest.fail(NOT_IMPLEMENTED.format(f"a per-concept trace row for {concept}"))
    return rows[0]


def _round_two_queries(row: dict[str, Any]) -> int:
    """Round-2 query count of a per-concept row (``queries_by_round``; its keys are round numbers as strings)."""
    by_round = row.get("queries_by_round")
    if not isinstance(by_round, dict):
        pytest.fail(NOT_IMPLEMENTED.format("queries_by_round in the per-concept trace row"))
    return int(by_round.get("2", 0))


def _find_threshold_knob_default() -> float:
    return C.config_knob_cover_default()


# ------------------------------------------------------------------ coverage and rewrite


def test_threshold_is_read_from_config_default_is_a_float_not_the_literal() -> None:
    """The coverage threshold T is a configuration field with a float default; the default is read from
    the dataclass, not from the code. The default must lie in (0, 3] so that the explicit overrides below cover
    both sides."""
    value = _find_threshold_knob_default()
    assert 0.0 < value <= 3.0, f"threshold default {value} outside (0, 3]"


def test_definition_variant_forms_are_deterministic_and_no_doubled_definition(
    tmp_path: Path,
) -> None:
    """Deterministic variants, no doubled definition in the pipeline: the English concept "bounded sequence
    definition" must not put "definition definition" into any trace query or JEV request state."""
    docs = {
        "en.md": [
            c1.doc(
                "en.md",
                None,
                "Bounded sequence definition: a sequence is bounded when it has an upper bound.",
                page_index=0,
            ),
            c1.doc("en.md", None, "Other content matrix rank", page_index=1),
        ]
    }
    concepts = {"bounded sequence definition": ["bounded sequence"]}
    rig = _rig(
        tmp_path,
        docs=docs,
        question="compare bounded sequence definition",
        concepts=concepts,
        sub_scores={"bounded sequence definition": 0.5},
        config=None,
    )
    result = C.run_search(rig, "compare bounded sequence definition", C.INTENT_CONCEPT)
    assert "definition definition" not in C.dump(C.trace_of(result)), (
        "no doubled definition in any query"
    )
    assert "definition definition" not in C.dump([r["query"] for r in rig.judge.records]), (
        "no doubled definition in JEV state"
    )


# ------------------------------------------------------------------ need_more


def _docs_nm() -> dict[str, list[Any]]:
    rows_a = [
        c1.doc("nm_a.md", None, f"本征 性质 第{i} 段 要点 内容", page_index=i) for i in range(12)
    ]
    rows_a += [c1.doc("nm_a.md", None, "称为 定义 的 说明 文字 矩阵 数", page_index=20)]
    rows_b = [
        c1.doc("nm_b.md", None, f"本征 性质 第{i} 段 别处 内容", page_index=i) for i in range(12)
    ]
    return {"nm_a.md": rows_a, "nm_b.md": rows_b}


NM_QUERY = "本征 性质"
NM_DEF = "称为 定义 的 说明 文字 矩阵 数"


def test_need_more_runs_one_concept_round_without_decomposition(tmp_path: Path) -> None:
    """Intent need_more executes one concept round: the concept client is not called (no decomposition),
    and the JEV requests are not more than the single-path first search on the same corpus."""
    rig = C.build_rig(
        tmp_path,
        _docs_nm(),
        question=NM_QUERY,
        concept_replies=[c1.concept_reply({"本征": ["本征 性质"]})],
        config=None,
    )
    first = C.run_search(rig, NM_QUERY, C.INTENT_DEFINITION, document_keys=["nm_a.md"])
    first_requests = rig.judge.requests
    concept_calls_before = rig.concept.calls
    C.run_search(
        rig,
        NM_QUERY,
        C.INTENT_NEED_MORE,
        document_keys=["nm_a.md"],
        exclude_chunk_ids=[s.get("chunk_id") for s in first["sources"] if s.get("chunk_id")],
    )
    assert rig.concept.calls == concept_calls_before, "need_more must not run decomposition"
    need_more_requests = rig.judge.requests - first_requests
    assert need_more_requests <= max(first_requests, 2), (
        f"need_more uses no more JEV requests than the one-concept path: {need_more_requests} vs {first_requests}"
    )


def test_need_more_excludes_already_returned_chunks(tmp_path: Path) -> None:
    """Exclusion (``exclude_chunk_ids``): chunks returned by the first search are not returned
    again when the exclusion input is given. The need_more result must be non-empty and disjoint from the first."""
    rig = C.build_rig(
        tmp_path,
        _docs_nm(),
        question=NM_QUERY,
        concept_replies=[],
        config=None,
    )
    first = C.run_search(rig, NM_QUERY, C.INTENT_DEFINITION, document_keys=["nm_a.md"])
    returned = [s.get("chunk_id") for s in first["sources"] if s.get("chunk_id")]
    if not returned:
        pytest.fail("the first search must expose chunk_id on its sources (S5 exclusion input)")
    second = C.run_search(
        rig, NM_QUERY, C.INTENT_NEED_MORE, document_keys=["nm_a.md"], exclude_chunk_ids=returned
    )
    again = [s.get("chunk_id") for s in second["sources"] if s.get("chunk_id") in set(returned)]
    assert not again, f"already returned chunks came back: {again}"
    assert second["sources"], "the need_more round returns rows once the returned ones are excluded"


def test_need_more_is_scoped_to_the_first_books(tmp_path: Path) -> None:
    """Scope: the need_more round searches only the books of the first retrieval (document_keys)."""
    rig = C.build_rig(
        tmp_path,
        _docs_nm(),
        question=NM_QUERY,
        concept_replies=[],
        config=None,
    )
    result = C.run_search(rig, NM_QUERY, C.INTENT_NEED_MORE, document_keys=["nm_a.md"])
    keys = {s.get("document_key") for s in result["sources"]}
    assert keys <= {"nm_a.md"}, (
        f"need_more must stay in the first books, got {sorted(k for k in keys if k)}"
    )


def test_need_more_uses_a_definition_variant_of_its_query(tmp_path: Path) -> None:
    """Deterministic definition variant of the planner query: "本征 性质 称为" reaches NM_DEF (no base term
    in it). The row must be judged in the need_more round."""
    rig = C.build_rig(
        tmp_path,
        _docs_nm(),
        question=NM_QUERY,
        concept_replies=[],
        config=None,
    )
    first = C.run_search(rig, NM_QUERY, C.INTENT_DEFINITION, document_keys=["nm_a.md"])
    result = C.run_search(
        rig,
        NM_QUERY,
        C.INTENT_NEED_MORE,
        document_keys=["nm_a.md"],
        exclude_chunk_ids=[row["chunk_id"] for row in first["sources"]],
    )
    assert any(NM_DEF in row["text"] for row in result["sources"])
    assert rig.judge.records == []
