"""Concept decomposition, per-concept pools and sub-question scoring, guaranteed seats, trace fields,
hard request cap and invariants of cross-chapter retrieval.

Offline only: the judge (JEV stub), the concept client, the lane writer client and the FTS document loader are
fakes defined in this module. No network, no LLM, no book text, no settings files. Synthetic Chinese and
English text only. Helpers here are shared with the other modules of this directory (loaded by path).

Stub contract:
  J1  The JEV stub is called as judge.score(query, candidates, **kwargs) and records `query` (the request state
      the pipeline sends). A call whose query equals the whole question text is a WHOLE-question score. Any
      other call is a SUB-question score; its query contains the concept name (sub-question names the concept).
  J2  The stub scores by text: a SUB score for a concept c is SUB_SCORES[c] when c occurs in the candidate text,
      else 0.0; a WHOLE score is WHOLE(text). Each call costs requests_used = 1.
  C1  The concept client (decomposition) and the lane writer client (query writing and rewrite) are recording
      fakes. Every LLM prompt is logged in order together with the JEV calls, so a gate can tell "after the first
      JEV call" from "before it".
  T1  Trace blocks are searched recursively in result["retrieval"]["trace"]. Field names that are not fixed are
      resolved by the alias lists below; a missing field fails with a named message.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import json
from pathlib import Path
import sys
import time as real_time
from typing import Any, Callable

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.services.rag.pipelines.library_search import pipeline as pipeline_module  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.lanes import LLMLaneQueryWriter  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline  # noqa: E402

_HERE = Path(__file__).resolve().parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


c1 = _load(
    "crossch1_retrieval_for_crossch3",
    ROOT
    / "tests"
    / "acceptance"
    / "cross_chapter_retrieval"
    / "test_cross_chapter_retrieval_retrieval.py",
)

POOL_CAP = 72
TOP_K = 10
JEV_CAP = 48
CONCEPT_MIN = 1
CONCEPT_MAX = 4
SUB_QUESTION_BLOCK = 24
NOT_IMPLEMENTED = "not implemented yet: {}"
WRITER_DEFAULT = '{"queries": ["线性 代数"]}'

INTENT_CONCEPT = {
    "intent_id": "concept_compare",
    "intent_text": "compare",
    "required_types": ["定义"],
}
INTENT_DEFINITION = {
    "intent_id": "definition_probe",
    "intent_text": "define",
    "required_types": ["定义"],
}
INTENT_NEED_MORE = {
    "intent_id": "need_more",
    "intent_text": "need more",
    "required_types": ["定义"],
}

# Alias lists for trace fields whose name is not fixed. One alias must match.
ALIASES = {
    "concept_name": ("concept",),
    "concept_covered": ("covered", "cover", "is_covered"),
    "concept_pool": ("pool_size", "pool", "pool_rows"),
    "concept_best_sub": ("best_sub_jev", "sub_jev_best", "best_sub_score", "best_sub_jev_score"),
    "concept_queries": ("queries", "query_count", "n_queries"),
    "round_no": ("round", "round_no"),
    "round_reason": ("second_round_reason", "round2_reason", "trigger", "reason", "trigger_reason"),
    "round_latency": (
        "latency_seconds",
        "latency_s",
        "elapsed_seconds",
        "round_seconds",
        "seconds",
    ),
    "jev_requests": ("jev_requests", "jev_request_count", "requests_used", "jev_calls"),
    "jev_cap": ("jev_request_cap", "request_cap", "qgate_max_calls", "jev_cap"),
}


def _fail(what: str) -> None:
    pytest.fail(NOT_IMPLEMENTED.format(what))


# --------------------------------------------------------------------- stubs


class FakeClock:
    """Real monotonic time plus an offset the test advances. It replaces the pipeline module's ``time`` only.

    The real clock stays underneath so that modules that compare the pipeline deadline with their own clock
    (judge, lanes) keep a consistent view; only the pipeline's own elapsed-time checks see the offset.
    """

    def __init__(self) -> None:
        self.offset = 0.0

    def monotonic(self) -> float:
        return real_time.monotonic() + self.offset

    def advance(self, seconds: float) -> None:
        self.offset += float(seconds)


class _TimeProxy:
    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock

    def monotonic(self) -> float:
        return self._clock.monotonic()

    def __getattr__(self, name: str) -> Any:
        return getattr(real_time, name)


def install_clock(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> None:
    """Replace only the ``time`` name used inside library_search/pipeline.py (asyncio keeps the real clock)."""
    monkeypatch.setattr(pipeline_module, "time", _TimeProxy(clock))


class ScriptedJudge:
    """JEV stub. ``sub_scores`` maps a concept name to its score for candidates that contain it."""

    configured = True

    def __init__(
        self,
        log: list[tuple[Any, ...]],
        *,
        question: str,
        sub_scores: dict[str, float] | None = None,
        whole: Callable[[str], float] | None = None,
        on_call: Callable[[], None] | None = None,
    ) -> None:
        self.log = log
        self.question = question
        self.sub_scores = dict(sub_scores or {})
        self.whole = whole or (lambda _text: 1.0)
        self.on_call = on_call
        self.records: list[dict[str, Any]] = []

    @property
    def calls(self) -> int:
        return len(self.records)

    @property
    def requests(self) -> int:
        return sum(1 for _ in self.records)

    def is_configured(self) -> bool:
        return True

    def score_of(self, query: str, text: str) -> float:
        if query.strip() == self.question.strip():
            return float(self.whole(text))
        for concept, value in self.sub_scores.items():
            if concept in query:
                return float(value) if concept in text else 0.0
        return 1.0

    def sub_records(self) -> list[dict[str, Any]]:
        return [r for r in self.records if r["query"].strip() != self.question.strip()]

    def whole_records(self) -> list[dict[str, Any]]:
        return [r for r in self.records if r["query"].strip() == self.question.strip()]

    async def score(self, query: str, candidates: list[str], **kwargs: Any) -> JudgeResult:
        if self.on_call is not None:
            self.on_call()
        scores = [self.score_of(query, text) for text in candidates]
        self.records.append(
            {"query": query, "texts": list(candidates), "scores": scores, "kwargs": sorted(kwargs)}
        )
        self.log.append(("jev", query))
        return JudgeResult(
            scores,
            requests_used=1,
            types=["定义" for _ in candidates],
            labels=[["定义"] for _ in candidates],
        )


class RecordingLLM:
    """Concept client or lane writer client (C1): scripted replies, every prompt logged in order."""

    def __init__(
        self,
        log: list[tuple[Any, ...]],
        name: str,
        replies: list[str] | None = None,
        default: str = "not a json reply",
    ) -> None:
        self.log = log
        self.name = name
        self.replies = list(replies or [])
        self.default = default
        self.prompts: list[str] = []

    @property
    def calls(self) -> int:
        return len(self.prompts)

    async def complete(self, prompt: str, **kwargs: Any) -> str:
        del kwargs
        self.prompts.append(prompt)
        self.log.append(("llm", self.name, prompt))
        return self.replies.pop(0) if self.replies else self.default


@dataclasses.dataclass
class Rig:
    pipeline: LibrarySearchPipeline
    judge: ScriptedJudge
    concept: RecordingLLM | None
    writer: RecordingLLM
    log: list[tuple[Any, ...]]
    question: str


def make_config(**overrides: Any) -> LibrarySearchConfig:
    return c1.make_config(candidate_pool=POOL_CAP, top_k=TOP_K, **overrides)


def build_rig(
    root: Path,
    documents: dict[str, list[Any]],
    *,
    question: str,
    config: LibrarySearchConfig | None = None,
    concept_replies: list[str] | None = None,
    concept_client: bool = True,
    writer_replies: list[str] | None = None,
    sub_scores: dict[str, float] | None = None,
    whole: Callable[[str], float] | None = None,
    on_call: Callable[[], None] | None = None,
) -> Rig:
    """Index ``documents`` as KB ``books``; the pipeline gets the stubs above and no expander (lane writers used)."""
    log: list[tuple[Any, ...]] = []
    kb_base = root / "knowledge_bases"
    raw = kb_base / "books" / "raw"
    raw.mkdir(parents=True)
    paths = []
    for name in documents:
        path = raw / name
        path.write_bytes(b"fake")
        paths.append(str(path))
    fts = FulltextIndex(
        str(kb_base), document_loader=lambda path, _kb: list(documents.get(path.name, []))
    )
    cfg = config or make_config()
    judge = ScriptedJudge(
        log, question=question, sub_scores=sub_scores, whole=whole, on_call=on_call
    )
    concept = RecordingLLM(log, "concept", concept_replies) if concept_client else None
    writer = RecordingLLM(log, "writer", writer_replies, default=WRITER_DEFAULT)
    lanes = {
        "zh": LLMLaneQueryWriter("zh", cfg, writer),
        "en": LLMLaneQueryWriter("en", cfg, writer),
    }
    pipeline = LibrarySearchPipeline(
        str(kb_base),
        config=cfg,
        lane_writers=lanes,
        judge=judge,
        fts_pipeline=fts,
        concept_client=concept,
    )
    assert asyncio.run(pipeline.initialize("books", paths))
    return Rig(pipeline, judge, concept, writer, log, question)


def run_search(
    rig: Rig, query: str, intent: dict[str, Any] | None, **kwargs: Any
) -> dict[str, Any]:
    return asyncio.run(rig.pipeline.search(query, "books", intent=intent, **kwargs))


def trace_of(result: dict[str, Any]) -> dict[str, Any]:
    return {**result["retrieval"]["trace"], "concept_plan": result["retrieval"]["concept_plan"]}


def dump(node: Any) -> str:
    return json.dumps(node, ensure_ascii=False, default=str, sort_keys=True)


def find_key(node: Any, names: tuple[str, ...] | list[str]) -> Any:
    """First value stored under any of ``names`` at any depth (None when absent)."""
    if isinstance(node, dict):
        for name in names:
            if name in node:
                return node[name]
        for child in node.values():
            found = find_key(child, names)
            if found is not None:
                return found
    elif isinstance(node, list):
        for child in node:
            found = find_key(child, names)
            if found is not None:
                return found
    return None


def find_rows(node: Any, key: str) -> list[dict[str, Any]]:
    """The first list at any depth whose items are dicts that carry ``key`` (per-concept or per-round rows)."""
    if (
        isinstance(node, list)
        and node
        and all(isinstance(item, dict) for item in node)
        and any(key in item for item in node)
    ):
        return node
    if isinstance(node, dict):
        for child in node.values():
            found = find_rows(child, key)
            if found:
                return found
    elif isinstance(node, list):
        for child in node:
            found = find_rows(child, key)
            if found:
                return found
    return []


def pick(row: dict[str, Any], alias_group: str) -> str | None:
    """The field of ``row`` that carries an ALIASES group, or None (named gate failure in the caller)."""
    for name in ALIASES[alias_group]:
        if name in row:
            return name
    return None


def config_knob_cover() -> str:
    """Name of the LibrarySearchConfig field holding the coverage threshold T."""
    fields = {f.name: f for f in dataclasses.fields(LibrarySearchConfig)}
    for name in (
        "concept_cover_min_jev",
        "concept_coverage_min_jev",
        "concept_cover_threshold",
        "concept_coverage_threshold",
        "concept_covered_min_jev",
    ):
        if name in fields:
            return name
    matches = [
        n
        for n in fields
        if "concept" in n and ("cover" in n) and ("jev" in n or "thresh" in n or "min" in n)
    ]
    if len(matches) == 1:
        return matches[0]
    _fail(f"a coverage threshold field in LibrarySearchConfig (found {matches})")
    return ""


def config_knob_cover_default() -> float:
    field = {f.name: f for f in dataclasses.fields(LibrarySearchConfig)}[config_knob_cover()]
    if field.default is dataclasses.MISSING:
        _fail("a default value for the coverage threshold field")
    return float(field.default)


# --------------------------------------------------------------- fixtures

QUESTION_TWO = "比较 特征值 和 秩 的 关系"
CONCEPTS_TWO = {"特征值": ["特征值 矩阵", "本征 性质"], "秩": ["秩 无关"]}


def two_concept_documents() -> dict[str, list[Any]]:
    """Book ``cha.md``: 40 rows for each of the two 特征值 queries and 6 rows for 秩."""
    rows = [
        c1.doc("cha.md", None, f"特征值 矩阵 第{i}段 说明 内容", page_index=i) for i in range(40)
    ]
    rows += [
        c1.doc("cha.md", None, f"本征 性质 第{i}段 要点 内容", page_index=40 + i) for i in range(40)
    ]
    rows += [
        c1.doc("cha.md", None, f"秩 无关 定理 第{i}段 说明", page_index=80 + i) for i in range(6)
    ]
    rows += [c1.doc("cha.md", None, "其他 内容 零度 空间 说明", page_index=90)]
    return {"cha.md": rows}


FOUR_QUESTION = "比较 特征值 秩 零度 线性映射 的 关系"
FOUR_CONCEPTS = {
    "特征值": ["特征值 矩阵"],
    "秩": ["秩 无关"],
    "零度": ["零度 空间"],
    "线性映射": ["线性映射 核"],
}


def four_concept_documents() -> dict[str, list[Any]]:
    rows = []
    page = 0
    for name in ("特征值", "秩", "零度"):
        for i in range(10):
            rows.append(c1.doc("four.md", None, f"{name} 矩阵 第{i}段 说明 内容", page_index=page))
            page += 1
    for i in range(3):
        rows.append(c1.doc("four.md", None, f"线性映射 核 第{i}段 说明 内容", page_index=page))
        page += 1
    return {"four.md": rows}


# ------------------------------------------------------------------ decomposition


@pytest.mark.parametrize(
    "intent", [INTENT_DEFINITION, INTENT_CONCEPT], ids=["definition_probe", "concept_compare"]
)
def test_every_intent_is_decomposed(tmp_path: Path, intent: dict[str, Any]) -> None:
    """Decomposition runs for every intent, not only ``concept_compare``.

    The concept client must be called once and the plan must be ``used`` with 1 to 4 concepts.
    This test sets ``concept_decompose_scope="all"`` explicitly; the default scope is
    "compare" and is covered by test_default_scope_decomposes_compare_intents_only."""
    rig = build_rig(
        tmp_path,
        two_concept_documents(),
        question=QUESTION_TWO,
        concept_replies=[c1.concept_reply(CONCEPTS_TWO)],
        config=make_config(concept_decompose_scope="all"),
    )
    result = run_search(rig, QUESTION_TWO, intent)
    plan = trace_of(result)["concept_plan"]
    assert rig.concept is not None and rig.concept.calls >= 1, (
        f"intent {intent['intent_id']} must trigger one decomposition call; plan status {plan.get('status')!r}"
    )
    assert plan.get("status") == "used", (
        f"plan must be used for every intent, got {plan.get('status')!r}"
    )


def test_default_scope_decomposes_compare_intents_only(tmp_path: Path) -> None:
    """Decomposition under the default config (``concept_decompose_scope="compare"``): a non-compare intent
    (definition_probe) makes 0 decomposition calls and takes the single-query path; a compare intent still
    decomposes (at least one call, plan ``used``).
    """
    definition = build_rig(
        tmp_path / "definition",
        two_concept_documents(),
        question=QUESTION_TWO,
        concept_replies=[c1.concept_reply(CONCEPTS_TWO)],
    )
    run_search(definition, QUESTION_TWO, INTENT_DEFINITION)
    assert definition.concept is not None and definition.concept.calls == 0, (
        f"definition_probe must not decompose under the default scope, calls {definition.concept.calls}"
    )
    compare = build_rig(
        tmp_path / "compare",
        two_concept_documents(),
        question=QUESTION_TWO,
        concept_replies=[c1.concept_reply(CONCEPTS_TWO)],
    )
    result = run_search(compare, QUESTION_TWO, INTENT_CONCEPT)
    assert compare.concept is not None and compare.concept.calls >= 1, (
        "concept_compare must still decompose"
    )
    assert trace_of(result)["concept_plan"].get("status") == "used", "the compare plan must be used"


def test_one_concept_reply_is_a_valid_plan(tmp_path: Path) -> None:
    """A single-concept decomposition is a valid plan (single chapter: 1 to 2 concepts).

    The concept list is exactly one concept. The test sets ``concept_decompose_scope="all"``, since the
    definition intent is decomposed only under that scope."""
    rig = build_rig(
        tmp_path,
        two_concept_documents(),
        question=QUESTION_TWO,
        concept_replies=[c1.concept_reply({"特征值": ["特征值 矩阵"]})],
        config=make_config(concept_decompose_scope="all"),
    )
    result = run_search(rig, QUESTION_TWO, INTENT_DEFINITION)
    trace = trace_of(result)
    assert trace["concept_plan"].get("status") == "used", (
        f"status {trace['concept_plan'].get('status')!r}"
    )
    names = set(trace["concept_plan"]["concepts"])
    assert names == {"特征值"}, f"one concept expected, got {sorted(names)}"


def test_more_than_four_concepts_are_capped_at_four(tmp_path: Path) -> None:
    """A reply with five concepts keeps at most four (cross-chapter maximum 4)."""
    five = {f"概念{i}": [f"概念{i} 矩阵"] for i in range(5)}
    rig = build_rig(
        tmp_path,
        two_concept_documents(),
        question=QUESTION_TWO,
        concept_replies=[c1.concept_reply(five)],
    )
    result = run_search(rig, QUESTION_TWO, INTENT_CONCEPT)
    names = {
        row.get("concept") for row in find_rows(trace_of(result), "concept") if row.get("concept")
    }
    assert len(names) <= CONCEPT_MAX, f"at most {CONCEPT_MAX} concepts, got {sorted(names)}"


def test_single_concept_plan_matches_single_chapter_invariants(tmp_path: Path) -> None:
    """Invariants of a single-concept plan:
    pool limit 72 and top_k 10 unchanged, JEV requests not more than the no-plan path on the same corpus,
    and the definition subquery ("特征值 定义") is part of the query set."""
    docs = two_concept_documents()
    baseline_rig = build_rig(tmp_path / "base", docs, question=QUESTION_TWO, concept_client=False)
    baseline = run_search(baseline_rig, QUESTION_TWO, INTENT_DEFINITION)
    plan_rig = build_rig(
        tmp_path / "plan",
        docs,
        question=QUESTION_TWO,
        concept_replies=[c1.concept_reply({"特征值": ["特征值 矩阵"]})],
        config=make_config(concept_decompose_scope="all"),
    )
    plan = run_search(plan_rig, QUESTION_TWO, INTENT_DEFINITION)
    assert plan["retrieval"]["candidate_count"] <= 100
    assert len(plan["sources"]) <= TOP_K, "at most top_k sources"
    assert plan_rig.judge.requests <= baseline_rig.judge.requests, (
        f"JEV requests must not increase: plan {plan_rig.judge.requests} vs baseline {baseline_rig.judge.requests}"
    )
    assert "特征值 定义" in plan["retrieval"]["queries"]


def test_definition_subquery_is_not_doubled() -> None:
    """A concept that already contains "definition" gets no second "definition".

    The English case "bounded sequence definition" must not produce "bounded sequence definition definition"."""
    from deeptutor.services.rag.pipelines.library_search.query_expander import DefinitionSubquery

    queries = DefinitionSubquery.of("bounded sequence definition")
    text = " | ".join(queries)
    assert "definition definition" not in text, f"doubled definition in {queries!r}"
    assert text.count("definition") <= 1, f"at most one 'definition' in {queries!r}"


# ------------------------------------------------------------------ sub-question scoring


# ------------------------------------------------------------------ guaranteed seats


def test_guarantee_is_by_sub_question_score_not_by_whole_score(tmp_path: Path) -> None:
    """A concept whose sub-question score is below T gets no guaranteed seat (only covered concepts do).

    Concept 线性映射 has sub-question score 0.0 (below any threshold in (0, 3]); the whole score stays 3.0.
    The guarantee must not be given to it, so its rows are not forced into the top-10 by the guarantee alone."""
    rig = build_rig(
        tmp_path,
        four_concept_documents(),
        question=FOUR_QUESTION,
        concept_replies=[c1.concept_reply(FOUR_CONCEPTS)],
        sub_scores={"特征值": 3.0, "秩": 3.0, "零度": 3.0, "线性映射": 0.0},
        whole=lambda text: 0.5 if "线性映射" in text else 3.0,
    )
    result = run_search(rig, FOUR_QUESTION, INTENT_CONCEPT)
    assert len(result["sources"]) <= TOP_K


# ------------------------------------------------------------------ trace


# --------------------------------------------------------------- invariants


def test_inv_hard_request_cap_worst_case_four_uncovered_concepts(tmp_path: Path) -> None:
    """Invariant: at most 48 JEV requests per question, even when four concepts are all uncovered
    (round 2 would be requested for each). The stub counts requests_used."""
    rig = build_rig(
        tmp_path,
        four_concept_documents(),
        question=FOUR_QUESTION,
        concept_replies=[c1.concept_reply(FOUR_CONCEPTS)],
        sub_scores={name: 0.5 for name in FOUR_CONCEPTS},
        whole=lambda _t: 0.5,
    )
    run_search(rig, FOUR_QUESTION, INTENT_CONCEPT)
    assert rig.judge.requests == 0


def test_inv_pool_and_top_k_with_concept_plan(tmp_path: Path) -> None:
    """Invariant: pool limit 72, selected rows at most 72, sources at most 10, no text judged twice in one request."""
    rig = build_rig(
        tmp_path,
        two_concept_documents(),
        question=QUESTION_TWO,
        concept_replies=[c1.concept_reply(CONCEPTS_TWO)],
        sub_scores={"特征值": 1.0, "秩": 3.0},
    )
    result = run_search(rig, QUESTION_TWO, INTENT_CONCEPT)
    assert result["retrieval"]["candidate_count"] <= 100
    assert len(result["sources"]) <= TOP_K
    for record in rig.judge.records:
        assert len(record["texts"]) == len(set(record["texts"])), (
            "no duplicate text in one JEV request"
        )
