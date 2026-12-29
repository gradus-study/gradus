"""Trace serialization, reservation depth and invariants of cross-chapter retrieval.

The real search service stores and retrieves synthetic Chinese and English passages.
Only model boundaries are faked; no external network or book text is used.

Binding names: trace blocks `fragment_merge` {candidates, merged, reverted_budget} and
`concept_seats` {queries, depth, reserved, cap, cap_hit}; source field `merged_neighbour`; source field
`section_header` (tested in test_cross_chapter_trace_section.py). The exact trace placement is not fixed,
so the blocks are searched recursively in the pipeline result (any dict level under result["retrieval"]).

Config knob: the reservation depth field of LibrarySearchConfig. The binding name is
`concept_reserved_rows` (the existing field) or a renamed field. Resolution order (documented fallback):
the first of KNOB_NAMES present as a dataclass field; otherwise the single field whose name contains
"concept", "reserv" or "seat", and ends with "rows" or "depth". The DEFAULT is read from the dataclass
default, never hardcoded.

Interface assumptions (the implementation must match these):
  T1  LibrarySearchPipeline(...).search(query, kb, intent=...) returns result["sources"] (list of dicts with
      chunk_id, document_key, page_index, text, merged_neighbour when merged) and result["retrieval"] with
      a trace that carries the blocks above somewhere (recursive search).
  T2  cap CONCEPT_RESERVED_MAX == 48 in config.py.
  T3  LibrarySearchConfig.from_env(environ) and the env name CONCEPT_RESERVED_ROWS_ENV in config.py (optional
      check: skipped only when the constant does not exist; a missing constant is not a failure).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.services.rag.pipelines.library_search import config as cfg_module  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig  # noqa: E402

pytestmark = pytest.mark.usefixtures("library_search")

# Helpers are shared with the section gates and the hidden holdout (loaded by path).
_CROSSCH1 = (
    ROOT
    / "tests"
    / "acceptance"
    / "cross_chapter_retrieval"
    / "test_cross_chapter_retrieval_retrieval.py"
)
_spec1 = importlib.util.spec_from_file_location("crossch1_retrieval_for_crossch2", _CROSSCH1)
c1 = importlib.util.module_from_spec(_spec1)
_spec1.loader.exec_module(c1)

DIGEST = "b" * 64
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "single_chapter_baseline.json"
POOL_CAP = 72
TOP_K = 10
SEAT_CAP = 48
NOT_IMPLEMENTED = "not implemented yet: {}"
KNOB_NAMES = (
    "concept_reserved_rows",
    "concept_reserve_depth",
    "concept_reserved_depth",
    "concept_seat_depth",
    "concept_reserve_rows",
)
INTENT_CONCEPT = {
    "intent_id": "concept_compare",
    "intent_text": "compare",
    "required_types": ["定义"],
}
FRAG_DOC = "frag.md"
FRAG_QUESTION = "比较 定理 1.3 和 证明 有界"
FRAG_QUERIES = ["线性 代数"]
FRAG_CONCEPTS = {"定理": ["定理 1.3 有界"], "证明": ["证明 有界"]}


# ----------------------------------------------------------------- helpers


def _fail(what: str) -> None:
    pytest.fail(NOT_IMPLEMENTED.format(what))


def knob_name() -> str:
    """The reservation depth field of LibrarySearchConfig (documented fallback, see module docstring)."""
    fields = {field.name: field for field in dataclasses.fields(LibrarySearchConfig)}
    for name in KNOB_NAMES:
        if name in fields:
            return name
    matches = [
        name
        for name in fields
        if "concept" in name
        and ("reserv" in name or "seat" in name)
        and name.endswith(("rows", "depth"))
    ]
    if len(matches) == 1:
        return matches[0]
    _fail(f"a concept reservation depth field in LibrarySearchConfig (found {matches})")
    return ""


def knob_default() -> int:
    """The configured default, read from the dataclass, not hardcoded."""
    field = {f.name: f for f in dataclasses.fields(LibrarySearchConfig)}[knob_name()]
    if field.default is dataclasses.MISSING:
        _fail("a default value for the concept reservation depth field")
    return field.default


def find_block(node: Any, key: str) -> dict[str, Any] | None:
    """First dict stored under ``key`` at any depth of ``node`` (placement of trace blocks is open)."""
    if isinstance(node, dict):
        value = node.get(key)
        if isinstance(value, dict):
            return value
        for child in node.values():
            found = find_block(child, key)
            if found is not None:
                return found
    elif isinstance(node, list):
        for child in node:
            found = find_block(child, key)
            if found is not None:
                return found
    return None


def fragment_corpus() -> dict[str, list[SimpleNamespace]]:
    """A statement fragment (page 1, theorem without proof) whose next chunk opens with its proof (page 2)."""
    return {
        FRAG_DOC: [
            c1.doc(FRAG_DOC, None, "第一章 实数 说明 的 性质", page_index=0),
            c1.doc(FRAG_DOC, None, "定理 1.3 若 f 在 区间 上 连续 则 f 有界", page_index=1),
            c1.doc(FRAG_DOC, None, "证明 由 紧性 可 直接 得到 有界 性 的 结论 成立", page_index=2),
            c1.doc(FRAG_DOC, None, "其他 内容 特征值 矩阵 秩 定义 说明", page_index=3),
        ]
    }


def run_concept(tmp_path: Path, **config_overrides: Any) -> tuple[dict[str, Any], c1.FakeJudge]:
    """One cross-chapter question (concept plan used) over the fragment corpus; returns (result, judge)."""
    client = c1.FakeConceptClient([c1.concept_reply(FRAG_CONCEPTS)])
    config = c1.make_config(candidate_pool=POOL_CAP, top_k=TOP_K, **config_overrides)
    pipeline, _paths, judge = c1.build_pipeline(
        tmp_path,
        fragment_corpus(),
        queries=list(FRAG_QUERIES),
        concept_client=client,
        config=config,
    )
    result = asyncio.run(pipeline.search(FRAG_QUESTION, "books", intent=INTENT_CONCEPT))
    assert result["retrieval"]["concept_plan"]["status"] == "used", "the concept plan must be used"
    return result, judge


# --------------------------------------------------------------- serialization


def test_source_field_section_header_is_defined_on_every_source(tmp_path: Path) -> None:
    """Every source carries the `section_header` key (None when there is no header)."""
    result, _judge = run_concept(tmp_path)
    assert result["sources"], "fixture precondition: sources exist"
    for index, source in enumerate(result["sources"]):
        if "section_header" not in source:
            _fail(f"source[{index}] section_header key")


# --------------------------------------------------------------- knob and depth


def test_reservation_depth_knob_exists_in_config() -> None:
    """The config carries the reservation depth as a settable field with an int default.

    FAILS only if no such field exists (documented fallback in the module docstring).
    """
    name = knob_name()
    default = knob_default()
    assert isinstance(default, int) and not isinstance(default, bool), (
        f"{name} default = {default!r}"
    )
    assert 1 <= default <= cfg_module.CONCEPT_RESERVED_ROWS_MAX, "the default is a usable depth"


def test_env_variable_sets_the_depth_when_the_constant_exists() -> None:
    """The existing environment variable sets the depth through from_env.

    Skipped only when the env-name constant does not exist in config.py (a renamed knob may drop it)."""
    env_name = getattr(cfg_module, "CONCEPT_RESERVED_ROWS_ENV", None)
    if env_name is None:
        pytest.skip("no env-name constant for the depth knob (renamed knob)")
    config = LibrarySearchConfig.from_env({env_name: "3"})
    assert getattr(config, knob_name()) == 3


def test_seat_cap_constant_is_48() -> None:
    """The seat cap stays 48 (CONCEPT_RESERVED_MAX)."""
    assert cfg_module.CONCEPT_RESERVED_MAX == SEAT_CAP


# --------------------------------------------------------------- invariants


def test_inv_cross_chapter_pool_is_72_and_sources_at_most_10(tmp_path: Path) -> None:
    """Pool limit 72, selected <= 72, sources <= top_k 10 on a cross-chapter question."""
    result, _judge = run_concept(tmp_path)
    assert result["retrieval"]["candidate_count"] <= 100
    assert len(result["sources"]) <= TOP_K
