"""One bridge search per retrieval request, and how its criteria reach the wire."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, ClassVar

import teaching_pipe
from tm.services.bridge import BridgeRetrievalFlow, TopKPolicy
from tm.services.discipline import DisciplineVerdict
from tm.services.turn_model import RequestCriteria, RetrievalRequest


def _row(i):
    return {"chunk_id": f"c{i}", "text": f"T{i}", "title": "b", "page": i, "chunk_type": "定义",
            "document_key": "b.pdf"}


def _flow(rows_by_query, fail=()):
    class Port:
        kb_names = ["kb"]
        calls: ClassVar[list[dict[str, Any]]] = []

        async def search(self, *, query, material_kind, intent, top_k, scope=None, discipline=None,
                         exclude_chunk_ids=()):
            kwargs = {"query": query, "material_kind": material_kind,
                      "exclude": exclude_chunk_ids, "intent": intent, "top_k": top_k, "scope": scope,
                      "discipline": discipline}
            self.calls.append(kwargs)
            if kwargs["query"] in fail:
                raise RuntimeError("down")
            rows = rows_by_query[kwargs["query"]]
            return {"query": kwargs["query"], "requested_top_k": 10, "returned_count": len(rows),
                    "sources": rows, "outcome": "results", "reason_code": "retrieved", "notes": []}

    port = Port()

    async def emit(_):
        return None

    return port, BridgeRetrievalFlow(port, TopKPolicy, emit, lambda *a, **k: None)


def _req(content, types=("定义",), *, preferred=(), restricted=(), discipline=None):
    return RetrievalRequest(content, RequestCriteria(
        tuple(types), tuple(preferred), discipline, tuple(restricted)))


def test_each_request_is_searched_once_with_its_content_and_types_and_results_merge():
    port, flow = _flow({"A": [_row(1), _row(2)], "B": [_row(2), _row(3)]})
    outcome = asyncio.run(flow.retrieve_requests([_req("A"), _req("B", ("例题", "证明"))]))
    assert [c["query"] for c in port.calls] == ["A", "B"]
    assert [c["intent"]["required_types"] for c in port.calls] == [["定义"], ["例题", "证明"]]
    assert {c["intent"]["intent_id"] for c in port.calls} == {"request_forming"}
    assert [i.chunk_id for i in outcome.items] == ["c1", "c2", "c3"] and outcome.error_code is None


def test_one_failed_search_does_not_lose_the_others_and_all_failed_is_a_failure():
    port, flow = _flow({"A": [_row(1)], "B": []}, fail=("B",))
    outcome = asyncio.run(flow.retrieve_requests([_req("A"), _req("B")]))
    assert [i.chunk_id for i in outcome.items] == ["c1"] and "部分检索失败" in outcome.note
    port, flow = _flow({}, fail=("A", "B"))
    failed = asyncio.run(flow.retrieve_requests([_req("A"), _req("B")]))
    assert failed.error_code and failed.items == []


def test_no_request_means_no_search():
    port, flow = _flow({})
    outcome = asyncio.run(flow.retrieve_requests([]))
    assert port.calls == [] and outcome.items == []


def test_criteria_map_onto_the_existing_wire_fields_without_a_contract_change():
    course = DisciplineVerdict("medical", "course")
    port, flow = _flow({"A": [_row(1)], "B": [_row(2)], "C": [_row(3)]})
    asyncio.run(flow.retrieve_requests([
        _req("A", preferred=("book-1", "book-2"), discipline=course),
        _req("B", preferred=("book-1",), restricted=("book-2",)),
        _req("C"),
    ]))
    a, b, c = port.calls
    assert a["scope"] == {"prefer_document_keys": ["book-1", "book-2"]} and a["discipline"] == course
    assert b["scope"] == {"prefer_document_keys": ["book-2", "book-1"]}      # weighting only, never a hard scope
    assert c["scope"] is None and c["discipline"] is None
    assert all("material_role" not in call for call in port.calls)


def test_fields_a_port_does_not_accept_are_not_sent():
    class Narrow:
        kb_names = ["kb"]
        calls: ClassVar[list[dict[str, Any]]] = []

        async def search(self, *, query, material_kind, intent, top_k):
            self.calls.append({"query": query, "material_kind": material_kind})
            return {"requested_top_k": 10, "returned_count": 0, "sources": [],
                    "outcome": "weak", "reason_code": "no_sources", "notes": []}

    async def emit(_):
        return None

    port = Narrow()
    flow = BridgeRetrievalFlow(port, TopKPolicy, emit, lambda *a, **k: None)
    asyncio.run(flow.retrieve_requests([_req("A", preferred=("b",), restricted=("b",),
                                               discipline=DisciplineVerdict("math", "course"))]))
    assert port.calls == [{"query": "A", "material_kind": "reference"}]


def test_real_client_sends_the_mapped_fields_in_the_body():
    from service.tm_service.bridge import BridgeSettings, DeepTutorBridgeClient

    sent = []

    class Client(DeepTutorBridgeClient):
        async def _post(self, path, body, **kwargs):
            sent.append(dict(body))
            return {"sources": [], "outcome": "weak", "reason_code": "no_sources", "notes": []}

    client = Client(BridgeSettings("http://dt.test", "synthetic-token-0123456789"),
                    "grant-1", "ws", "u1", "turn-1", ["kb-a"])
    flow = BridgeRetrievalFlow(client, TopKPolicy, lambda _t: asyncio.sleep(0),
                               lambda *a, **k: None)
    asyncio.run(flow.retrieve_requests(
        [_req("A", preferred=("book-1",), restricted=("book-2",),
              discipline=DisciplineVerdict("medical", "course"))]))
    body, = sent
    assert body["query"] == "A" and body["intent"]["intent_id"] == "request_forming"
    assert "scope" not in body and body["prefer_document_keys"] == ["book-2", "book-1"]
    assert body["discipline"]["main"] == "medical" and "material_role" not in body


def test_zero_requests_search_nothing():
    port, flow = _flow({})
    outcome = asyncio.run(flow.retrieve_requests([]))
    assert port.calls == [] and outcome.items == []


def test_pipe_zero_requests_skip_the_bridge_and_clear_the_failure_code():
    class NoFlow:
        _bridge_flow = staticmethod(lambda emitter: (_ for _ in ()).throw(AssertionError("flow used")))

    contract = {"_retrieval_error": "e"}
    owner = SimpleNamespace(_bridge_flow=lambda emitter: (_ for _ in ()).throw(AssertionError("flow used")))
    sources, note = asyncio.run(teaching_pipe.Pipe._bridge_retrieve(owner, "a", None, contract, requests=[]))
    assert sources == [] and contract == {}


def test_figures_of_several_searches_are_merged_and_given_ones_left_out():
    def figure(name, **row):
        return {"asset_id": name, "library_ref": "kb", "figure_label": "图 1", "source_document_key": "b.pdf", **row}

    answers = {"A": [figure("x"), figure("y", library_ref="")], "B": [figure("x"), figure("z")]}
    calls = []

    class Port:
        async def search(self, **kwargs):
            calls.append(kwargs)
            return {"sources": [_row(1)], "outcome": "results", "reason_code": "retrieved", "notes": [],
                    "figures": answers.get(kwargs["query"])}

    async def emit(_):
        return None

    flow = BridgeRetrievalFlow(Port(), TopKPolicy, emit, lambda *a, **k: None)
    own = RetrievalRequest("C", RequestCriteria((), (), None), material_kind="from_student")
    outcome = asyncio.run(flow.retrieve_requests([_req("A"), _req("B"), own], given_assets=("w",)))
    assert [(f.asset_id, f.label, f.document_key) for f in outcome.figures] == [
        ("x", "图 1", "b.pdf"), ("z", "图 1", "b.pdf")]
    assert [call.get("exclude_asset_ids") for call in calls] == [("w",), ("w",), None]

    flow.discipline_scope = (DisciplineVerdict("medical", "course"), DisciplineVerdict("physics", "course"))
    answers["D"] = [figure("p")]
    assert [f.asset_id for f in asyncio.run(flow.retrieve_requests([_req("D")])).figures] == ["p"]
