"""Uncertain classification broadens retrieval without another model call."""

import asyncio
from types import SimpleNamespace

import pytest

import teaching_pipe
import tm
from tm.infra.prompt_registry import PromptRegistry
from tm.services.bridge import (
    BridgeOutcome,
    BridgeRetrievalFlow,
    BridgeSource,
    BridgeSourceFormatter,
)
from tm.services.discipline import (
    DisciplineResolver,
    DisciplineVerdict,
)
from tm.services.turn_model import RequestCriteria, RetrievalRequest


@pytest.mark.parametrize(("probabilities", "books", "expected"), [
    ({"math": .65, "engineering": .30}, (), ["math", "engineering"]),
    ({"math": .95, "engineering": .04}, (), ["math"]),
    ({"math": .65, "engineering": .30}, ("course-book",), ["math"]),
    ({"math": .51, "engineering": .49}, (), ["math", "engineering"]),
])
def test_classification_to_actual_search_scope(probabilities, books, expected, monkeypatch):
    async def inline(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", inline)
    pipe = teaching_pipe.Pipe.__new__(teaching_pipe.Pipe)
    pipe.valves = teaching_pipe.Pipe.Valves(debug=False, runtime_dir=PromptRegistry.DEFAULT_RUNTIME_DIR)
    pipe._tm = tm
    pipe._course_src = SimpleNamespace(current=SimpleNamespace(bound=bool(books), books=books))
    pipe._log = lambda *args, **kwargs: None
    model_calls = []

    def classify(*args):
        model_calls.append(args)
        return {"answers": {"discipline": {"probabilities": probabilities}}}

    pipe._sysone = classify
    pipe._disc = DisciplineResolver(pipe)
    calls = []

    class Port:
        kb_names = ["kb"]

        async def search(self, **kwargs):
            calls.append(kwargs)
            disc = kwargs["discipline"].main
            # Shared chunk, a colliding id in a different document, then enough
            # rows to prove that expanding the scope does not double the budget.
            rows = [
                {"chunk_id": "shared", "document_key": "shared-book", "text": "shared", "title": "b"},
                *[{"chunk_id": f"c{i}", "document_key": disc, "text": disc, "title": disc}
                  for i in range(10)],
            ]
            return {"sources": rows, "outcome": "results", "reason_code": "retrieved",
                    "notes": [], "requested_top_k": 10, "returned_count": len(rows)}

    pipe._host = SimpleNamespace(retrieval=SimpleNamespace(bridge=Port()))

    async def run():
        await pipe._disc.kev_discipline("傅里叶变换是什么")
        pipe._discipline_verdict = pipe._disc.last_verdict
        request = RetrievalRequest("傅里叶变换是什么", RequestCriteria(
            ("定义",), books, DisciplineVerdict("math", "none")))
        return await pipe._bridge_retrieve(request.content, None, {}, requests=[request])

    asyncio.run(run())
    assert len(model_calls) == 1
    assert [call["discipline"].main for call in calls] == expected
    expected_reason = (
        "course_books" if books else
        "low_confidence+small_margin"
        if probabilities["math"] == .51 else
        "low_confidence"
        if probabilities["math"] == .65 else
        "confident"
    )
    assert pipe._bridge_flow_obj.discipline_scope_reason == expected_reason
    assert pipe._bridge_flow_obj.used_disciplines == expected
    if len(expected) == 2:
        items = pipe._bridge_flow_obj.last_outcome.items
        assert len(items) == 10
        assert [(item.document_key, item.chunk_id) for item in items[:5]] == [
            ("shared-book", "shared"), ("math", "c0"), ("engineering", "c0"),
            ("math", "c1"), ("engineering", "c1"),
        ]


def test_cross_discipline_search_aggregates_partial_and_unavailable_results():
    from tm.services.discipline import DisciplineVerdict

    class Port:
        async def search(self, *, discipline, **kwargs):
            if discipline.main == "math":
                return {"sources": [
                    {"chunk_id": "same", "document_key": "book-a", "text": "a"},
                    {"chunk_id": "same", "document_key": "book-b", "text": "b"},
                ], "outcome": "results", "reason_code": "retrieved", "notes": []}
            return {"sources": [], "outcome": "unavailable",
                    "reason_code": "search_timeout", "notes": []}

    flow = BridgeRetrievalFlow(Port(), tm.services.TopKPolicy, lambda _: asyncio.sleep(0),
                               lambda *args, **kwargs: None)
    flow.discipline_scope = (
        DisciplineVerdict("math", "jev", confidence=.65),
        DisciplineVerdict("engineering", "jev", confidence=.30),
    )
    outcome = asyncio.run(flow._search(material_kind="reference", query="傅里叶", top_k=10))
    assert outcome["outcome"] == "results"
    assert [row["document_key"] for row in outcome["sources"]] == ["book-a", "book-b"]
    assert "部分检索不可用:search_timeout" in outcome["notes"]


@pytest.mark.parametrize("status", ["weak", "no_results"])
def test_cross_discipline_material_keeps_other_result_reason(status):
    class Port:
        async def search(self, *, discipline, **kwargs):
            if discipline.main == "math":
                return {"sources": [
                    {"chunk_id": "math-1", "document_key": "math-book", "text": "math"},
                ], "outcome": "results", "reason_code": "retrieved", "notes": []}
            rows = ([{"chunk_id": "signal-1", "document_key": "signal-book", "text": "signal"}]
                    if status == "weak" else [])
            return {"sources": rows, "outcome": status, "reason_code": "low_match", "notes": []}

    flow = BridgeRetrievalFlow(Port(), tm.services.TopKPolicy, lambda _: asyncio.sleep(0),
                               lambda *args, **kwargs: None)
    flow.discipline_scope = (
        DisciplineVerdict("math", "jev", confidence=.65),
        DisciplineVerdict("engineering", "jev", confidence=.30),
    )
    result = asyncio.run(flow._search(material_kind="reference", query="傅里叶", top_k=10))
    assert f"部分检索{status}:low_match" in result["notes"]


@pytest.mark.parametrize(
    ("responses", "expected_outcome", "expected_reason"),
    [
        ([("no_results", "no_match"), ("unavailable", "search_timeout")],
         "unavailable", "search_timeout"),
        ([("unavailable", "search_timeout"), ("no_results", "no_match")],
         "unavailable", "search_timeout"),
        ([("weak", "no_sources"), ("unavailable", "search_timeout")],
         "unavailable", "search_timeout"),
        ([("no_results", "no_match"), ("no_results", "no_match")],
         "no_results", "no_match"),
        ([("unavailable", "search_timeout"), ("unavailable", "search_failed")],
         "unavailable", "search_timeout"),
    ],
)
def test_cross_discipline_empty_outcome_aggregation(responses, expected_outcome, expected_reason):
    class Port:
        async def search(self, *, discipline, **kwargs):
            index = 0 if discipline.main == "math" else 1
            outcome, reason = responses[index]
            return {"sources": [], "outcome": outcome, "reason_code": reason, "notes": []}

    flow = BridgeRetrievalFlow(Port(), tm.services.TopKPolicy, lambda _: asyncio.sleep(0),
                               lambda *args, **kwargs: None)
    flow.discipline_scope = (
        DisciplineVerdict("math", "jev", confidence=.65),
        DisciplineVerdict("engineering", "jev", confidence=.30),
    )
    result = asyncio.run(flow._search(material_kind="reference", query="傅里叶", top_k=10))
    assert (result["outcome"], result["reason_code"]) == (expected_outcome, expected_reason)


def test_request_outcome_merge_deduplicates_by_document_and_chunk():
    flow = BridgeRetrievalFlow(object(), tm.services.TopKPolicy, lambda _: asyncio.sleep(0),
                               lambda *args, **kwargs: None)

    def outcome(document_key):
        item = BridgeSource.from_row({
            "chunk_id": "same", "document_key": document_key, "text": document_key,
        })
        assert item is not None
        return BridgeOutcome(items=[item], sources=[BridgeSourceFormatter.format(item)],
                             outcome="results", reason_code="retrieved")

    merged = flow._merge_outcomes([outcome("book-a"), outcome("book-b")], [])
    assert [(item.document_key, item.chunk_id) for item in merged.items] == [
        ("book-a", "same"), ("book-b", "same"),
    ]


def test_turn_start_clears_previous_retrieval_scope():
    pipe = teaching_pipe.Pipe.__new__(teaching_pipe.Pipe)
    pipe._bridge_flow_obj = SimpleNamespace(
        used_disciplines=["math", "engineering"],
        discipline_scope=(DisciplineVerdict("math", "jev"),),
        discipline_scope_reason="low_confidence",
    )

    async def run():
        return [
            chunk async for chunk in pipe._flow(
                {"messages": [{"role": "user", "content": "/tm-removed"}]},
                None, None, None,
            )
        ]

    asyncio.run(run())
    assert pipe._bridge_flow_obj.used_disciplines == []
    assert pipe._bridge_flow_obj.discipline_scope == ()
    assert pipe._bridge_flow_obj.discipline_scope_reason == "no_search"
