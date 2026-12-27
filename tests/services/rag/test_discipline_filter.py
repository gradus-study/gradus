"""Discipline scope: the query writer picks each round's scope; the scope is a preference.

Judges here give different scores to the two layers (in-scope 1.2, back-fill 2.9) so that a
ranking that ignores the layer is caught; equal scores would hide it.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time

import pytest

from deeptutor.services.rag.pipelines.library_search.config import (
    DEFAULT_SECONDARY_LABEL_WEIGHT,
    DISCIPLINE_FILTER_ENV,
    SECONDARY_LABEL_WEIGHT_ENV,
    LibrarySearchConfig,
)
from deeptutor.services.rag.pipelines.library_search.discipline_filter import (
    GLOSSES,
    DisciplineFtsExecutor,
    build_classifier_prompt,
    classify_question,
    kb_purpose,
    load_discipline_index,
    normalize_disciplines,
    parse_classifier_reply,
)
from deeptutor.services.rag.pipelines.library_search.discipline_scope import (
    BookLabels,
    LaneScope,
    ScopeCatalog,
)
from deeptutor.services.rag.pipelines.library_search.final_sources import (
    order_with_windows,
    select_layered,
)
from deeptutor.services.rag.pipelines.library_search.gate import (
    rank_scored_candidates,
)
from deeptutor.services.rag.pipelines.library_search.lanes import LaneProposal, LaneQueryWriter
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.type_index import select_type_fit_pool
from deeptutor.services.rag.pipelines.library_search.unified_pool import (
    phase_normalized,
)
from tests.services.rag.test_library_search_pipeline import FakeJudge, _build, _config

# New-style labels: ``discipline`` is the main discipline, ``fine_discipline`` the free-text label.
META = {
    "complex.pdf": {"discipline": "math", "fine_discipline": "complex_analysis"},
    "linear.pdf": {"discipline": "physics"},
    "guide.md": {"discipline": "engineering", "fine_discipline": "fpga"},
}
KNOWN = {"math": ["complex.pdf"], "physics": ["linear.pdf"], "engineering": ["guide.md"]}
COMPLEX = "共形映射保持角度不变。conformal mapping preserves angles."
LINEAR = "The eigenvalue is a scalar associated with a linear operator."
GUIDE = "Gamma values and eigenvalue examples live in this section."


def _layer_judge(inside: float = 1.2, outside: float = 2.9) -> FakeJudge:
    """The row of complex.pdf (math) scores ``inside``, every other book ``outside``."""

    def score(_query, texts):
        return [inside if COMPLEX in text else outside for text in texts]

    return FakeJudge(score)


class ScopeWriter(LaneQueryWriter):
    """A lane writer with a script: queries and a raw ``scope`` object per round."""

    accepts_scope = True

    def __init__(self, language, queries, scopes):
        self.language = language
        self.queries = queries
        self.scopes = scopes
        self.prompts: list[list[str]] = []

    async def propose(
        self, question, *, round_no, used, feedback, limit, intent=None, scope_board=None
    ):
        del question, used, feedback, limit, intent
        index = min(round_no, len(self.queries)) - 1
        if scope_board is None:  # scope off or a book scope: the lane still writes its queries
            return LaneProposal(self.queries[index] if index < len(self.queries) else (), "llm")
        self.prompts.append(scope_board.prompt_lines(round_no))
        scope = scope_board.catalog.parse(self.scopes[min(round_no, len(self.scopes)) - 1])
        warnings = ("scope_parse_failed",) if scope.parse_failed else ()
        return LaneProposal(
            self.queries[index] if index < len(self.queries) else (), "llm", warnings, scope
        )


def _pipeline(
    tmp_path: Path, scopes, *, judge=None, queries=None, zh_scopes=None, meta=None, **config
):
    """A pipeline whose en writer returns ``scopes`` per round (zh: ``zh_scopes`` or none)."""
    pipeline, kb_dir, _raw = _build(tmp_path, ["complex.pdf", "linear.pdf", "guide.md"])
    (kb_dir / "doc_meta.json").write_text(json.dumps(meta or META), encoding="utf-8")
    values = {"final_jev_floor": 0.0, "discipline_filter": "on", "max_rounds": 3, **config}
    pipeline._config = _config(**values)
    pipeline._expander = None
    en = ScopeWriter(
        "en",
        queries or [["conformal eigenvalue"], ["eigenvalue scalar"], ["conformal angles"]],
        scopes,
    )
    zh = ScopeWriter("zh", [["共形映射"]], zh_scopes or [None])
    pipeline._lane_writers = {"en": en, "zh": zh}
    pipeline._judge = judge or _layer_judge()
    return pipeline


def _search(pipeline, **kwargs):
    return asyncio.run(pipeline.search("conformal eigenvalue", "books", **kwargs))


def _row(key, doc, score, stage="AND", backfill=False, **extra):
    row = {
        "_key": key,
        "document_key": doc,
        "bm25_score": score,
        "match_stage": stage,
        "chunk_id": key,
        "page_index": 0,
        "content": key,
    }
    if backfill:
        row["backfill"] = True
    return {**row, **extra}


def _scope(*main, fine=(), reason="r"):
    return {"main": list(main), "fine": list(fine), "reason": reason}


# ------------------------------------------------------------------ pure parts


def test_index_normalize_and_parse(tmp_path):
    (tmp_path / "doc_meta.json").write_text(
        json.dumps({**META, "x.pdf": {"discipline": ""}, "y.pdf": {}})
    )
    assert load_discipline_index(tmp_path)["math"] == ["complex.pdf"]
    assert load_discipline_index(tmp_path / "missing") == {}
    assert normalize_disciplines(["math", "bogus", "math", 3, "physics"], KNOWN) == [
        "math",
        "physics",
    ]
    assert (
        normalize_disciplines("math", KNOWN) == ["math"]
        and normalize_disciplines(None, KNOWN) == []
    )
    assert parse_classifier_reply('{"disciplines": ["signal", "math"]}', KNOWN) == ["math"]


def test_index_includes_additional_pairs_once_and_preserves_legacy_primary(tmp_path, caplog):
    meta = {
        "intro.pdf": {
            "discipline": "signal",
            "also_labels": [
                {"main": "math", "fine": "概率论"},
                {"main": "math", "fine": "概率论"},
                {"main": "math", "fine": "math"},
                {"main": "unknown", "fine": "ignored"},
            ],
        },
        "math.pdf": {"discipline": "math"},
        "plain.pdf": {"discipline": "signal"},
    }
    (tmp_path / "doc_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    assert load_discipline_index(tmp_path) == {
        "math": ["intro.pdf", "math.pdf"],
        "signal": ["intro.pdf", "plain.pdf"],
    }
    assert "unknown main" in caplog.text
    assert load_discipline_index(tmp_path, include_also_labels=False) == {
        "math": ["math.pdf"],
        "signal": ["intro.pdf", "plain.pdf"],
    }


def test_pipeline_scope_and_legacy_classifier_receive_additional_membership(tmp_path):
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import (
        GivenDiscipline,
        ScopeBoard,
    )

    kb = tmp_path / "books"
    kb.mkdir()
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "intro.pdf": {
                    "discipline": "signal",
                    "also_labels": [
                        {"main": "math", "fine": "概率论"},
                    ],
                },
                "signal.pdf": {"discipline": "signal"},
            }
        ),
        encoding="utf-8",
    )
    seen = []

    async def classify(_question, index):
        seen.append(index)
        return ["概率论", "math"]

    pipeline = LibrarySearchPipeline(str(tmp_path), discipline_classifier=classify)
    config = _config(discipline_filter="on")
    given = GivenDiscipline(main="math", source="course")
    catalog, status = pipeline._scope_setup(config, "books", None, given)
    assert status == "on"
    executor = DisciplineFtsExecutor(
        lambda *_args, **_kwargs: [],
        storage_dir=kb,
        document_keys=None,
        catalog=catalog,
        per_query_limit=10,
        backfill_min=0,
    )
    board = ScopeBoard(catalog, given=given, on_scope=executor.apply_scope)
    board.begin_round(1, ["en"])
    board.post(1, "en", catalog.parse({"fine": ["概率论"]}))
    assert executor.scope_keys == ["intro.pdf"]
    assert executor.scope_books == ["intro.pdf"]
    assert executor.backfill_min == 0
    assert asyncio.run(pipeline._step_discipline(config, "books", "probability")) == ["math"]
    assert seen[0]["math"] == ["intro.pdf"]
    assert seen[0]["signal"] == ["intro.pdf", "signal.pdf"]
    assert "概率论" not in seen[0]


def test_fenced_json_reply_is_parsed_for_the_figure_route():
    assert parse_classifier_reply('```json\n{"disciplines": ["math"]}\n```', KNOWN) == ["math"]
    assert parse_classifier_reply('```\n{"disciplines": ["physics"]}\n```', KNOWN) == ["physics"]


def test_figure_route_classifier_glosses_are_unchanged():
    medicine = GLOSSES["medicine"]
    assert "医用高等数学" in medicine and "医学物理学" in medicine and "medical context" in medicine
    prompt = build_classifier_prompt("q", {"medicine": [], "math": []})
    assert "up to 3" in prompt and "- medicine:" in prompt and "- math:" in prompt


def test_classifier_failure_means_no_labels():
    class Boom:
        async def complete(self, prompt, **kw):
            raise RuntimeError("down")

    class Good:
        async def complete(self, prompt, **kw):
            return '{"disciplines": ["math"]}'

    for client in (Boom(), None):
        assert asyncio.run(classify_question(client, "q", KNOWN, timeout=1.0))[0] is None
    assert asyncio.run(classify_question(Good(), "q", KNOWN, timeout=1.0))[0] == ["math"]


def test_config_modes_and_three_default_rounds(monkeypatch):
    monkeypatch.delenv(DISCIPLINE_FILTER_ENV, raising=False)
    assert LibrarySearchConfig.from_env().discipline_filter == "auto"
    assert LibrarySearchConfig.from_env().max_rounds == 3
    monkeypatch.setenv(DISCIPLINE_FILTER_ENV, "0")
    assert LibrarySearchConfig.from_env().discipline_filter == "off"
    monkeypatch.setenv(DISCIPLINE_FILTER_ENV, "1")
    assert LibrarySearchConfig.from_env().discipline_filter == "on"
    with pytest.raises(ValueError):
        LibrarySearchConfig(discipline_filter="maybe")


def test_secondary_label_weight_config(monkeypatch):
    assert LibrarySearchConfig.from_env({}).secondary_label_weight == DEFAULT_SECONDARY_LABEL_WEIGHT
    assert (
        LibrarySearchConfig.from_env({SECONDARY_LABEL_WEIGHT_ENV: "0.35"}).secondary_label_weight
        == 0.35
    )
    for raw in ("-0.1", "1.1", "nan"):
        assert (
            LibrarySearchConfig.from_env({SECONDARY_LABEL_WEIGHT_ENV: raw}).secondary_label_weight
            == DEFAULT_SECONDARY_LABEL_WEIGHT
        )


# ------------------------------------------------- executor: in-scope layer and one back-fill


def _executor(runner, minimum=72, clock=None):
    labels = load_labels(
        {
            "a1": {"discipline": "math"},
            "a2": {"discipline": "math"},
            "z9": {"discipline": "physics"},
        }
    )
    kwargs = {} if clock is None else {"clock": clock}
    ex = DisciplineFtsExecutor(
        runner,
        storage_dir=".",
        per_query_limit=24,
        document_keys=None,
        catalog=ScopeCatalog(labels),
        backfill_min=minimum,
        **kwargs,
    )
    ex.apply_scope(LaneScope(("math",), ()))
    return ex


def load_labels(meta):
    return {key: BookLabels.of(key, entry) for key, entry in meta.items()}


def _runner(calls):
    def runner(storage_dir, *, queries, per_query_limit, document_keys):
        calls.append((queries[0], per_query_limit, document_keys))
        rows = [_row(f"{queries[0]}-in{i}", "a1", 10.0 - i) for i in range(3)]
        rows += [
            _row(f"{queries[0]}-out{i}", "z9", 50.0 - i, stage="OR" if i else "AND")
            for i in range(30)
        ]
        return [r for r in rows if document_keys is None or r["document_key"] in document_keys][
            :per_query_limit
        ]

    return runner


def test_execute_is_restricted_to_the_scope_and_never_back_fills():
    async def go():
        calls = []
        ex = _executor(_runner(calls))
        rows = await ex.execute("q1")
        return calls, rows

    calls, rows = asyncio.run(go())
    assert calls == [("q1", 24, ["a1", "a2"])]  # the per-query 24 applies to the scoped search
    assert all(r["document_key"] == "a1" and not r.get("backfill") for r in rows)


def test_an_empty_or_all_books_scope_states_no_preference():
    async def go(scope):
        calls = []
        ex = _executor(_runner(calls))
        ex.apply_scope(scope)
        await ex.execute("q1")
        return calls, await ex.backfill(["q1"], 0)

    for scope in (LaneScope(), LaneScope(("math", "physics"), ())):
        calls, backfilled = asyncio.run(go(scope))
        assert calls == [("q1", 24, None)] and backfilled == []


def test_scope_labels_are_empty_when_the_scope_states_no_preference():
    ex = _executor(_runner([]))
    assert ex.scope_labels() == ["math"]
    ex.apply_scope(LaneScope())
    assert ex.scope_labels() == []
    ex.apply_scope(LaneScope(("math", "physics"), ()))  # every book: no preference, no figure route
    assert ex.scope_labels() == []


def test_backfill_depends_only_on_the_in_scope_count_not_on_query_order():
    async def go(texts, n_in):
        ex = _executor(_runner([]), minimum=72)
        return await ex.backfill(texts, n_in)

    assert asyncio.run(go(["q1", "q2", "q3", "q4"], 96)) == []  # already above N
    short_a = asyncio.run(go(["q1", "q2", "q3"], 70))
    short_b = asyncio.run(go(["q3", "q2", "q1"], 70))
    flat = lambda groups: sorted(r["_key"] for _q, rows in groups for r in rows)  # noqa: E731
    assert len(flat(short_a)) == 2 and flat(short_a) == flat(short_b)
    assert all(r["backfill"] for _q, rows in short_a for r in rows)


def test_backfill_rows_keep_their_and_or_stage():
    async def go():
        ex = _executor(_runner([]), minimum=5)
        return await ex.backfill(["q1"], 2)

    rows = [r for _q, rs in asyncio.run(go()) for r in rs]
    assert len(rows) == 3 and [r["match_stage"] for r in rows][0] == "AND"
    assert all(r["match_stage"] in ("AND", "OR") and r["backfill"] for r in rows)


def test_backfill_is_dropped_with_a_status_when_the_search_budget_is_gone():
    class Clock:
        """A manual clock: the runner's own work advances it, so no real sleep is needed."""

        def __init__(self):
            self.now = 0.0

        def __call__(self):
            return self.now

        def advance(self, seconds):
            self.now += seconds

    def make(clock, work_seconds):
        def runner(storage_dir, *, queries, per_query_limit, document_keys):
            clock.advance(work_seconds)
            return [_row(f"{queries[0]}-out", "z9", 5.0)]

        return _executor(runner, minimum=72, clock=clock)

    async def go(deadline, work_seconds):
        clock = Clock()
        ex = make(clock, work_seconds)
        rows = await ex.backfill(["q1", "q2"], 10, deadline)
        return rows, ex.backfill_status

    rows, status = asyncio.run(go(-1.0, 0.0))
    assert rows == [] and status == "timeout"
    rows, status = asyncio.run(go(0.1, 0.4))  # the first query's work uses up the budget
    assert rows == [] and status == "timeout"
    rows, status = asyncio.run(go(5.0, 0.0))
    assert status == "done" and [r["_key"] for _q, rs in rows for r in rs] == ["q1-out", "q2-out"]


# --------------------------------------------- layers in every ordering point (unchanged rules)


def test_final_ranking_orders_by_layer_before_jev():
    rows = [
        {"_key": "bf", "jev_score": 2.9, "backfill": True, "bm25_score": 5.0},
        {"_key": "in", "jev_score": 1.2, "bm25_score": 1.0},
        {"_key": "in2", "jev_score": None, "bm25_score": 1.0},
    ]
    assert [r["_key"] for r in rank_scored_candidates(rows, required_types=())] == [
        "in",
        "in2",
        "bf",
    ]


def test_a_window_from_a_backfill_seed_leads_only_the_backfill_layer():
    rows = [
        {"_key": "bf-w", "window_of": ["x"], "backfill": True, "chunk_id": "w1", "content": "w"},
        {"_key": "in-1", "content": "i1"},
        {"_key": "in-w", "window_of": ["y"], "content": "iw"},
        {"_key": "bf-2", "backfill": True, "content": "b2"},
    ]
    assert [r["_key"] for r in order_with_windows(rows, {"x", "y"})] == [
        "in-w",
        "in-1",
        "bf-w",
        "bf-2",
    ]


def test_selection_fills_from_backfill_only_after_the_quota_pick():
    rows = [
        {"_key": "i1"},
        {"_key": "i2"},
        {"_key": "b1", "backfill": True},
        {"_key": "b2", "backfill": True},
    ]
    assert [r["_key"] for r in select_layered(rows, 3, lambda rs: rs[:2])] == ["i1", "i2", "b1"]
    assert [r["_key"] for r in select_layered(rows[:2], 3, lambda rs: rs[:1])] == ["i1"]
    assert [r["_key"] for r in select_layered(rows, 1, lambda rs: rs[:1])] == ["i1"]


def test_type_fit_selection_is_layered_and_truncates_by_layer():
    rows = [
        {"chunk_id": "b1", "backfill": True},
        {"chunk_id": "i1"},
        {"chunk_id": "i2"},
        {"chunk_id": "b2", "backfill": True},
    ]
    labels = {"b1": ["定理陈述"], "b2": ["定理陈述"], "i1": [], "i2": []}
    picked = select_type_fit_pool(rows, labels_of=labels, required_types=["定理陈述"], limit=3)
    assert [r["chunk_id"] for r in picked] == ["i1", "i2", "b1"]
    assert [
        r["chunk_id"] for r in select_type_fit_pool(rows, labels_of={}, required_types=[], limit=2)
    ] == ["i1", "i2"]


def test_content_for_the_answer_writer_marks_backfill_sources():
    sources = [
        {"title": "A", "locator_kind": "page", "page": 1, "text": "in"},
        {"title": "B", "locator_kind": "page", "page": 2, "text": "out", "backfill": True},
    ]
    content = LibrarySearchPipeline._content_from_sources(sources)
    assert content.count("[补位:非本学科]") == 1 and "[补位:非本学科] [B · page 2]" in content


def test_content_for_the_answer_writer_marks_a_discipline_fallback_source():
    """Review: a kept fallback source must be hinted at in the writer's text context too."""
    sources = [
        {
            "title": "C",
            "locator_kind": "page",
            "page": 3,
            "text": "kept",
            "discipline_fallback": True,
        },
    ]
    content = LibrarySearchPipeline._content_from_sources(sources)
    assert "[补位:学科不适配] [C · page 3]" in content


def test_phase_normalization_keeps_and_rows_ahead_of_or_rows():
    assert phase_normalized([5.0, 4.0], ["AND", "AND"]) == [1.0, 0.8]
    or_row, and_row = phase_normalized([9.0, 1.0], ["OR", "AND"])
    assert and_row > or_row


def test_writer_payload_strips_the_filter_diagnostics_but_keeps_the_rounds():
    from deeptutor.adapters.tm_service.retrieval_search_v5_runtime import classify_kb_search

    response = {
        "retrieval": {"discipline_filter": {"status": "on"}, "discipline_rounds": [{"round": 1}]}
    }
    projected = classify_kb_search(result=response, sources=[], threshold=0.5).model_dump()
    assert "retrieval" not in projected
    assert "discipline_filter" in response["retrieval"]


# ----------------------------------------------------------- pipeline: scope as a preference


def test_scope_is_a_preference_and_the_in_scope_layer_leads_without_jev(tmp_path):
    judge = _layer_judge(1.2, 2.9)
    pipeline = _pipeline(
        tmp_path, [_scope("math")], judge=judge, discipline_backfill_min=100, qgate_threshold=1.0
    )
    result = _search(pipeline)
    docs = [s["document_key"] for s in result["sources"]]
    assert docs[0] == "complex.pdf" and not result["sources"][0].get("backfill")
    assert {"linear.pdf", "guide.md"} <= set(docs)  # whole-KB back-fill joined and was judged
    assert all(s.get("backfill") for s in result["sources"][1:])
    assert all(s["score"] is None and "jev_score" not in s for s in result["sources"])
    assert "discipline_match" not in result["sources"][0]
    info = result["retrieval"]["discipline_filter"]
    assert info["status"] == "on" and info["backfill"] == "done"
    rounds = result["retrieval"]["discipline_rounds"]
    assert len(rounds) == 1 and rounds[0]["scope"] == {"main": ["math"], "fine": []}
    assert (
        rounds[0]["sufficient"] is None
        and rounds[0]["n_backfill"] >= 2
        and rounds[0]["n_in_scope"] >= 1
    )
    assert rounds[0]["queries_n"] >= 1 and rounds[0]["reason"] == {"en": "r"}
    assert judge.calls == []


def test_an_all_books_scope_leaves_the_figure_route_free(tmp_path):
    routes = []

    async def figures(**kwargs):
        routes.append(kwargs.get("discipline_route"))
        return {
            "figures": [],
            "figure_candidates_count": 0,
            "figure_selection": {"status": "skipped", "judge_requests": 0},
            "warnings": [],
        }

    partial = _pipeline(tmp_path, [_scope("math")], judge=_layer_judge(2.5, 2.5))
    partial._retrieve_figures = figures
    _search(partial)
    all_books = _pipeline(
        tmp_path / "all",
        [_scope("math", "physics")],
        meta={
            "complex.pdf": {"discipline": "math", "fine_discipline": "complex_analysis"},
            "linear.pdf": {"discipline": "physics"},
            "guide.md": {"discipline": "physics", "fine_discipline": "fpga"},
        },
        judge=_layer_judge(2.5, 2.5),
    )
    all_books._retrieve_figures = figures
    _search(all_books)
    assert routes == ["math", None]


def test_the_scope_is_the_union_of_the_zh_and_en_lanes(tmp_path):
    pipeline = _pipeline(
        tmp_path,
        [_scope("math", reason="en")],
        zh_scopes=[_scope(fine=["fpga"], reason="zh")],
        judge=_layer_judge(2.5, 2.5),
        discipline_backfill_min=1,
    )
    result = _search(pipeline)
    entry = result["retrieval"]["discipline_rounds"][0]
    assert entry["scope"] == {"main": ["math"], "fine": ["fpga"]}
    assert entry["reason"] == {"en": "en", "zh": "zh"}  # both reasons are kept
    assert {s["document_key"] for s in result["sources"]} == {"complex.pdf", "guide.md"}


def test_a_zero_candidate_result_keeps_the_discipline_rounds_trace(tmp_path):
    pipeline = _pipeline(
        tmp_path,
        [_scope("math")],
        judge=_layer_judge(2.5, 2.5),
        discipline_backfill_min=1,
    )
    pipeline._fts_queries = lambda *_args, **_kwargs: []
    result = _search(pipeline)
    assert result["sources"] == [] and result["retrieval"]["candidate_count"] == 0
    rounds = result["retrieval"]["discipline_rounds"]
    assert rounds and rounds[0]["scope"] == {"main": ["math"], "fine": []}


def test_a_malformed_scope_is_empty_and_the_search_goes_on(tmp_path):
    judge = _layer_judge(2.5, 2.5)
    pipeline = _pipeline(tmp_path, [None], judge=judge, discipline_backfill_min=1)
    result = _search(pipeline)
    assert {s["document_key"] for s in result["sources"]} == {
        "complex.pdf",
        "linear.pdf",
        "guide.md",
    }
    entry = result["retrieval"]["discipline_rounds"][0]
    assert entry["scope"] == {"main": [], "fine": []} and entry["scope_parse_failed"] == [
        "en",
        "zh",
    ]
    assert result["retrieval"]["discipline_filter"]["status"] == "on"
    assert "scope_parse_failed" in result["retrieval"]["query_warnings"]


def test_book_scope_overrides_the_scope(tmp_path):
    pipeline = _pipeline(tmp_path, [_scope("math")])
    result = _search(pipeline, document_keys=["linear.pdf"])
    assert {s["document_key"] for s in result["sources"]} == {"linear.pdf"}
    assert result["retrieval"]["discipline_filter"]["status"] == "book_scope"
    assert "discipline_rounds" not in result["retrieval"]


def test_off_mode_has_no_key_in_retrieval_or_trace(tmp_path):
    pipeline = _pipeline(tmp_path, [_scope("math")], discipline_filter="off", trace_enabled=True)
    result = _search(pipeline)
    assert len(result["sources"]) == 3
    assert result["retrieval"]["discipline_filter"]["status"] == "off"
    assert "discipline_rounds" not in result["retrieval"]
    assert "discipline_filter" not in result["retrieval"]["trace"]


def test_trace_carries_the_discipline_filter_when_on(tmp_path):
    pipeline = _pipeline(
        tmp_path,
        [_scope("math")],
        judge=_layer_judge(2.5, 2.5),
        trace_enabled=True,
        discipline_backfill_min=1,
    )
    retrieval = _search(pipeline)["retrieval"]
    assert retrieval["discipline_filter"]["status"] == "on"
    assert retrieval["discipline_rounds"][0]["scope"]["main"] == ["math"]


def test_auto_mode_follows_the_textbook_purpose_and_caches_kb_config(tmp_path, monkeypatch):
    pipeline = _pipeline(tmp_path, [_scope("math")], judge=_layer_judge(2.5, 2.5))
    pipeline._config = _config(
        final_jev_floor=0.0, discipline_filter="auto", discipline_backfill_min=1
    )
    result = _search(pipeline)  # no kb_config purpose: auto means off
    assert (
        len(result["sources"]) == 3 and result["retrieval"]["discipline_filter"]["status"] == "off"
    )
    base = Path(pipeline.kb_base_dir)
    config_path = base / "kb_config.json"
    config_path.write_text(json.dumps({"knowledge_bases": {"books": {"purpose": "textbook"}}}))
    assert kb_purpose(base, "books") == "textbook"
    # end to end: the same switch that was off above now runs the round's scope
    assert _search(pipeline)["retrieval"]["discipline_filter"]["status"] == "on"
    reads = []
    original = Path.read_text

    def counting(self, *args, **kwargs):
        if self.name == "kb_config.json":
            reads.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)
    for _ in range(3):
        assert kb_purpose(base, "books") == "textbook"
    assert reads == []
    time.sleep(0.01)
    config_path.write_text(json.dumps({"knowledge_bases": {"books": {"purpose": "manual"}}}))
    assert kb_purpose(base, "books") == "manual" and len(reads) == 1


def test_old_request_without_a_learner_hint_gets_no_learner_line(tmp_path):
    judge = _layer_judge(2.5, 2.5)
    pipeline = _pipeline(tmp_path, [_scope("math")], judge=judge, discipline_backfill_min=1)
    _search(pipeline)
    assert not any(line.startswith("Learner") for line in pipeline._lane_writers["en"].prompts[0])
    hinted = _pipeline(
        tmp_path / "h",
        [_scope("math")],
        judge=_layer_judge(2.5, 2.5),
        discipline_backfill_min=1,
    )
    _search(hinted, learner_hint={"learned_disciplines": ["physics"]})
    line = next(
        line for line in hinted._lane_writers["en"].prompts[0] if line.startswith("Learner")
    )
    assert '"learned_disciplines": ["physics"]' in line and "preference only" in line


def test_position_and_figure_pools_keep_the_book_scope_keys(tmp_path, monkeypatch):
    seen = {}

    def figures(database, labels, *, document_keys):
        seen["figure"] = document_keys
        return []

    pipeline = _pipeline(
        tmp_path,
        [_scope("math")],
        judge=_layer_judge(2.5, 2.5),
        discipline_backfill_min=1,
    )
    from deeptutor.services.rag.hybrid import recall

    monkeypatch.setattr(recall, "figure_locator_rows", figures)
    asyncio.run(pipeline.search("图1-1 conformal eigenvalue", "books"))
    assert seen["figure"] == ["complex.pdf"]
    asyncio.run(pipeline.search("图1-1 conformal eigenvalue", "books", document_keys=["guide.md"]))
    assert seen["figure"] == ["guide.md"]


# ----------------------------------------------------------------------- the real writer


class _Client:
    """A writer client: returns the next reply and keeps the prompt."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts: list[str] = []

    async def complete(self, prompt, **kwargs):
        self.prompts.append(prompt)
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


def test_the_real_writer_prompt_reply_and_parse_failure(tmp_path):
    from deeptutor.services.rag.pipelines.library_search.lanes import LLMLaneQueryWriter

    config = _config()
    good = _Client(
        json.dumps(
            {"queries": ["conformal eigenvalue"], "scope": _scope("math", fine=["fpga", "bogus"])}
        )
    )
    bad = _Client('{"queries": ["eigenvalue scalar"]}')  # valid queries, no scope object
    pipeline = _pipeline(
        tmp_path, [None], judge=_layer_judge(2.5, 2.5), discipline_backfill_min=1
    )
    pipeline._lane_writers = {
        "en": LLMLaneQueryWriter("en", config, good),
        "zh": LLMLaneQueryWriter("zh", config, bad),
    }
    result = _search(pipeline)
    entry = result["retrieval"]["discipline_rounds"][0]
    assert entry["scope"] == {
        "main": ["math"],
        "fine": ["fpga"],
    }  # the out-of-vocabulary label is dropped
    assert entry["scope_parse_failed"] == ["zh"]
    prompt = good.prompts[0]
    assert "Main disciplines you may name in scope.main" in prompt and "fpga (1)" in prompt
    assert '"scope": {"main"' in prompt and "preference" in prompt
    scoped_free = _Client('{"queries": ["conformal eigenvalue"]}')
    plain = LLMLaneQueryWriter("en", config, scoped_free)
    asyncio.run(
        plain.propose(
            __import__(
                "deeptutor.services.rag.pipelines.library_search.language", fromlist=["QueryText"]
            ).QueryText("q"),
            round_no=1,
            used=(),
            feedback=None,
            limit=2,
        )
    )
    assert (
        'Return JSON only: {"queries": ["..."]}.' in scoped_free.prompts[0]
    )  # no scope board: the old prompt


def test_non_json_writer_reply_gives_an_empty_failed_scope(tmp_path):
    from deeptutor.services.rag.pipelines.library_search.lanes import LLMLaneQueryWriter

    config = _config()
    labels = BookLabels.load(tmp_path)
    assert labels == {}
    pipeline = _pipeline(
        tmp_path, [None], judge=_layer_judge(2.5, 2.5), discipline_backfill_min=1
    )
    junk = _Client("not json at all")
    writer = LLMLaneQueryWriter("en", config, junk)
    board = __import__(
        "deeptutor.services.rag.pipelines.library_search.discipline_scope", fromlist=["ScopeBoard"]
    ).ScopeBoard(ScopeCatalog(load_labels(META)))
    from deeptutor.services.rag.pipelines.library_search.language import QueryText

    proposal = asyncio.run(
        writer.propose(
            QueryText("q"), round_no=1, used=(), feedback=None, limit=2, scope_board=board
        )
    )
    assert proposal.queries == [] and proposal.scope.parse_failed and proposal.scope.empty
    assert "scope_parse_failed" in proposal.warnings and any(
        w.startswith("writer_failed") for w in proposal.warnings
    )
    del pipeline


# ----------------------------------------------------------------------- books are never called unfit
# Test books: complex.pdf is math, linear.pdf physics, guide.md engineering/fpga.


def test_a_scope_without_a_main_discipline_still_returns_its_books(tmp_path):
    judge = _layer_judge(2.5, 2.5)
    result = _search(
        _pipeline(tmp_path, [_scope(fine=["fpga"])], judge=judge, discipline_backfill_min=100)
    )
    assert "book_fit" not in result["retrieval"]
    assert {"guide.md"} <= {s["document_key"] for s in result["sources"]}


def test_a_single_discipline_kb_marks_nothing(tmp_path):
    judge = _layer_judge(2.9, 2.9)
    pipeline = _pipeline(
        tmp_path,
        [_scope("engineering")],
        judge=judge,
        discipline_backfill_min=100,
        max_rounds=1,
        meta={"guide.md": {"discipline": "engineering"}},
    )
    result = _search(pipeline, discipline={"main": "engineering", "source": "course"})
    by_doc = {source["document_key"]: source for source in result["sources"]}
    assert "discipline_fallback" not in by_doc["guide.md"]
    assert "source_discipline" not in by_doc["guide.md"]
    assert result["retrieval"]["discipline_rounds"][-1]["fallback"] is False

