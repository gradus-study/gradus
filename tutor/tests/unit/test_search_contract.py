"""Search outcome policy through the consumer boundary."""

import asyncio
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import time
from unittest.mock import patch

import httpx
import pytest

from service.tm_service import bridge as http_bridge
from tm.host.ports import BridgeError
from tm.services.bridge import (
    BridgeRetrievalFlow,
    TopKPolicy,
)
from tm.services.search_contract import validate_search
from tm.services.turn_model import RequestCriteria, RetrievalRequest

EXAMPLES = Path(__file__).resolve().parents[3] / "contracts/examples/dt.retrieval_search.v5"


def example(name):
    return json.loads((EXAMPLES / f"response.{name}.json").read_text())


def client():
    return http_bridge.DeepTutorBridgeClient(
        http_bridge.BridgeSettings("http://evidence.test", "synthetic-token"),
        "grant", "workspace", "user", "turn", ["kb"],
    )


@contextmanager
def endpoint(payload):
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=payload)

    real = httpx.AsyncClient
    with patch.object(http_bridge.httpx, "AsyncClient",
                      lambda **kw: real(transport=httpx.MockTransport(handle), **kw)):
        yield requests


class Port:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def search(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        validate_search(response, "response")
        return deepcopy(response)


def flow_for(responses, **kwargs):
    emitted, logs = [], []

    async def emit(text):
        emitted.append(text)

    port = Port(responses)
    flow = BridgeRetrievalFlow(port, TopKPolicy, emit, lambda *a, **kw: logs.append((a, kw)), **kwargs)
    return flow, port, emitted, logs


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("*.json")), ids=lambda p: p.name)
def test_every_provider_example_validates_and_response_parses(path):
    payload = json.loads(path.read_text())
    role = path.name.split(".")[0]
    validate_search(payload, role)
    if role == "response":
        flow, _, emitted, _ = flow_for([payload])
        outcome = asyncio.run(flow.retrieve(query="q"))
        assert outcome.outcome == payload["outcome"]
        assert outcome.reason_code == payload["reason_code"]
        assert outcome.notes == payload["notes"]
        assert len(outcome.items) == len(payload["sources"])
        assert emitted == []


@pytest.mark.parametrize("reason", ["low_match", "no_sources", "match_unmeasured"])
def test_weak_keeps_reason_and_material_without_an_extra_call(reason):
    payload = example("weak_" + reason)
    flow, port, emitted, logs = flow_for([payload])
    outcome = asyncio.run(flow.retrieve(query="q"))
    assert len(port.calls) == 1
    assert len(outcome.items) == len(payload["sources"])
    assert logs[-1][1] == {"outcome": "weak", "reason_code": reason, "retried": False}
    assert emitted == []


@pytest.mark.parametrize("reason", ["search_timeout", "search_failed", "dependency_unavailable"])
@pytest.mark.parametrize("recovers", [True, False])
def test_transient_retries_exact_request_once(reason, recovers):
    first = example("unavailable_" + reason)
    flow, port, emitted, logs = flow_for([first, example("results") if recovers else first])
    outcome = asyncio.run(flow.retrieve(query="q"))
    assert port.calls[0] == port.calls[1]
    assert len(port.calls) == 2
    assert bool(outcome.items) is recovers
    assert len(logs) == 1 and logs[0][1]["retried"] is True
    assert emitted == []


@pytest.mark.parametrize("reason", [
    "index_unavailable", "configuration_unavailable",
])
def test_non_transient_never_retries(reason):
    flow, port, _, logs = flow_for([example("unavailable_" + reason)])
    outcome = asyncio.run(flow.retrieve(query="q"))
    assert len(port.calls) == 1
    assert outcome.unavailable and not outcome.sources
    assert logs[0][1]["retried"] is False


def test_deadline_expired_after_first_response_prevents_retry():
    flow, port, _, logs = flow_for([example("unavailable_search_timeout")])
    original = port.search

    async def expired(**kwargs):
        response = await original(**kwargs)
        flow.deadline = time.monotonic() - 1
        return response

    port.search = expired
    outcome = asyncio.run(flow.retrieve(query="q"))
    assert len(port.calls) == 1 and outcome.unavailable
    assert logs[0][1]["retried"] is False


def test_retry_transport_failure_preserves_the_observed_unavailability():
    from tm.host.ports import BridgeError

    flow, port, emitted, logs = flow_for([example("unavailable_search_timeout")])
    original = port.search

    async def fails_on_retry(**kwargs):
        if port.calls:
            port.calls.append(kwargs)
            raise BridgeError("bridge_timeout")
        return await original(**kwargs)

    port.search = fails_on_retry
    outcome = asyncio.run(flow.retrieve(query="q"))
    assert outcome.unavailable and len(port.calls) == 2
    assert logs[0][1]["retried"] is True and emitted == []


def test_transport_failure_is_an_unavailable_search():
    from tm.host.ports import BridgeError

    class Port:
        async def search(self, **kwargs):
            raise BridgeError("bridge_unreachable")

    flow = BridgeRetrievalFlow(Port(), TopKPolicy, lambda text: asyncio.sleep(0), lambda *a, **k: None)
    outcome = asyncio.run(flow.retrieve(query="q"))
    assert outcome.unavailable is True and outcome.sources == []


@pytest.mark.parametrize("responses", [
    ["weak_low_match", "results"],
    ["results", "weak_low_match"],
])
def test_merge_uses_one_authoritative_material_outcome_in_either_order(responses):
    flow, _, _, _ = flow_for([example(name) for name in responses])
    requests = [RetrievalRequest(q, RequestCriteria((), (), None)) for q in ("first", "second")]
    outcome = asyncio.run(flow.retrieve_requests(requests))
    assert outcome.outcome == "results"
    assert outcome.reason_code == "retrieved"
    assert outcome.fallback_final == "kb"
    assert outcome.unavailable is False


def test_merge_prefers_unavailable_when_no_request_returned_material():
    flow, _, _, _ = flow_for([
        example("unavailable_index_unavailable"),
        example("weak_no_sources"),
    ])
    requests = [RetrievalRequest(q, RequestCriteria((), (), None)) for q in ("first", "second")]
    outcome = asyncio.run(flow.retrieve_requests(requests))
    assert outcome.outcome == "unavailable"
    assert outcome.reason_code == "index_unavailable"
    assert outcome.fallback_final == "none"
    assert outcome.unavailable is True


def test_merge_keeps_completed_empty_search_and_web_failure_facts():
    empty_with_web_failure = example("weak_no_sources")
    empty_with_web_failure["notes"] = [
        "Web supplement failed: timeout; KB outcome and candidates retained."
    ]
    flow, _, _, _ = flow_for([
        empty_with_web_failure,
        example("weak_no_sources"),
    ])
    requests = [RetrievalRequest(q, RequestCriteria((), (), None)) for q in ("first", "second")]
    outcome = asyncio.run(flow.retrieve_requests(requests))
    assert outcome.outcome == "weak"
    assert outcome.reason_code == "no_sources"
    assert outcome.unavailable is False
    assert outcome.sources == []


def test_fatal_retry_is_logged_with_the_final_error():
    from tm.host.ports import BridgeFatalError

    class Port:
        def __init__(self):
            self.calls = 0

        async def search(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return example("unavailable_search_timeout")
            raise BridgeFatalError("unsupported_schema_version", "fatal")

    logs = []
    port = Port()
    flow = BridgeRetrievalFlow(port, TopKPolicy, lambda text: asyncio.sleep(0),
                               lambda *a, **kw: logs.append((a, kw)))
    with pytest.raises(BridgeFatalError):
        asyncio.run(flow.retrieve(query="q"))
    assert logs[-1][1] == {
        "outcome": "transport_error",
        "reason_code": "unsupported_schema_version",
        "retried": True,
    }


@pytest.mark.parametrize(
    "schema_version,error_code",
    [
        (None, "bridge_protocol"),
        (7, "bridge_protocol"),
        ("dt.retrieval_search.v1", "unsupported_schema_version"),
        ("dt.retrieval_search.v5", None),
        ("dt.retrieval_search.v4", "unsupported_schema_version"),
    ],
)
def test_search_http_response_version_is_required_and_exact(schema_version, error_code):
    from tm.host.ports import BridgeError, BridgeFatalError

    payload = example("results")
    if schema_version is None:
        payload.pop("schema_version")
    else:
        payload["schema_version"] = schema_version
    if error_code is None:
        with endpoint(payload):
            assert asyncio.run(
                client().search(query="q", material_kind="reference", intent={"intent_id": "test"}, top_k=10)
            ) == payload
        return
    error_type = BridgeFatalError if error_code == "unsupported_schema_version" else BridgeError
    with endpoint(payload), pytest.raises(error_type) as caught:
        asyncio.run(client().search(query="q", material_kind="reference", intent={"intent_id": "test"}, top_k=10))
    assert caught.value.code == error_code


def test_search_schema_validation_error_keeps_http_status():
    payload = example("results")
    payload["sources"][0]["score"] = 2
    with endpoint(payload), pytest.raises(BridgeError, match="Invalid retrieval search payload") as caught:
        asyncio.run(client().search(query="q", material_kind="reference", intent={"intent_id": "test"}, top_k=10))
    assert caught.value.status == 200


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("response.*.json")), ids=lambda p: p.name)
def test_each_response_crosses_the_http_validation_boundary(path):
    payload = json.loads(path.read_text())
    with endpoint(payload) as requests:
        actual = asyncio.run(client().search(query="q", material_kind="reference", intent={"intent_id": "test"}, top_k=10))
    assert actual == payload
    assert len(requests) == 1
    validate_search(requests[0], "request")


@pytest.mark.parametrize("mixed", [False, True])
def test_a_merged_turn_is_unavailable_only_without_any_material(mixed):
    unavailable = example("unavailable_index_unavailable")
    flow, _, _, _ = flow_for([unavailable, example("results") if mixed else unavailable])
    requests = [RetrievalRequest(q, RequestCriteria((), (), None)) for q in ("first", "second")]
    outcome = asyncio.run(flow.retrieve_requests(requests))
    assert outcome.unavailable is (not mixed)
    if mixed:
        assert outcome.sources and len(outcome.request_outcomes) == 2


@pytest.mark.parametrize("change", [
    {"schema_version": None}, {"notes": "bad"}, {"surprise": 1},
    {"outcome": "weak", "reason_code": "search_timeout"},
    {"outcome": "unavailable", "reason_code": "search_failed", "notes": ["failed"]},
])
def test_invalid_response_is_rejected(change):
    from tm.host.ports import BridgeError
    with pytest.raises(BridgeError):
        validate_search({**example("results"), **change}, "response")
