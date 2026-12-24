"""FROZEN gate, consumer side: the contracts of source retrieval (I2) and figure retrieval (I3).

Only public behaviour is asserted: the published contract files, the bridge client, the retrieval
flow, and the NDJSON stream of the real tm-service. Names are imported inside the tests, so a
missing one fails only the tests that need it. See README.md.
"""

from __future__ import annotations

import importlib
import json

import pytest

from gate_support import (
    ERROR_SCHEMA,
    FIGURES_SCHEMA,
    SEARCH_SCHEMA,
    UNSUPPORTED_EXAMPLE,
    _bridge_factory,
    _events,
    _LoopbackRetrieval,
    _turn_body,
    client,
    definition,
    errors,
    example,
    run,
    scripted,
)


# ---- helpers ---------------------------------------------------------------------------------------------


def _fatal(code: str = "unsupported_schema_version", message: str = "schema_version is not supported"):
    ports = importlib.import_module("tm.host.ports")
    return ports.BridgeFatalError, ports.BridgeFatalError(code, message, 400)


def _flow(port):
    from tm.services.bridge import BridgeRetrievalFlow, TopKPolicy

    async def emit(_text: str) -> None:
        return None

    return BridgeRetrievalFlow(port, TopKPolicy, emit, lambda *a, **k: None)


def _requests(query):
    from tm.services.turn_model import RequestCriteria, RetrievalRequest

    return [RetrievalRequest(query, RequestCriteria(("例题",), (), None))]


def _versioned_search_response() -> dict:
    return example("dt.retrieval_search.v5", "response.results.json")


def _versioned_figures_response() -> dict:
    return example("dt.retrieval_figures.v4", "response.basic.json")


# ---- the published contracts -------------------------------------------------------+


def test_vendored_i3_response_requires_and_declares_the_version() -> None:
    response = definition(FIGURES_SCHEMA, "response")
    version = response["properties"]["schema_version"]
    assert version.get("const") == "dt.retrieval_figures.v4"
    assert "schema_version" in response["required"], (
        "the re-vendored I3 response schema must require schema_version"
    )


def test_vendored_i2_intent_is_the_named_wire_object() -> None:
    document = json.loads(SEARCH_SCHEMA.read_text(encoding="utf-8"))
    intent = definition(SEARCH_SCHEMA, "request")["properties"]["intent"]
    candidates = [intent] + list(intent.get("anyOf") or [])
    refs = [candidate["$ref"] for candidate in candidates if "$ref" in candidate]
    assert refs == ["#/$defs/RetrievalIntentWire"]
    wire = document["$defs"]["RetrievalIntentWire"]
    assert set(wire["properties"]) == {"intent_id", "intent_text", "required_types"}
    assert wire.get("additionalProperties") is True
    assert wire["required"] == ["intent_id"]
    assert "pattern" not in wire["properties"]["intent_id"]


def test_vendored_unsupported_version_error_example_is_valid() -> None:
    assert UNSUPPORTED_EXAMPLE.is_file(), (
        "examples/dt.error.v1/envelope.400_unsupported_schema_version.json is missing from the vendored copy"
    )
    payload = json.loads(UNSUPPORTED_EXAMPLE.read_text(encoding="utf-8"))
    assert payload["error"]["code"] == "unsupported_schema_version"
    assert "is not supported" in payload["error"]["message"]
    assert errors(ERROR_SCHEMA, "envelope", payload) == []


def test_vendored_i3_example_carries_the_bridge_constant() -> None:
    bridge = importlib.import_module("service.tm_service.bridge")
    assert bridge.FIGURES_SCHEMA_VERSION == "dt.retrieval_figures.v4"
    assert _versioned_figures_response()["schema_version"] == bridge.FIGURES_SCHEMA_VERSION


# ---- what tm really sends and really reads -----------------------------------------------------------------


def test_the_real_search_body_matches_the_vendored_request_schema() -> None:
    port = client()
    flow = _flow(port)
    with scripted(200, _versioned_search_response()) as endpoint:
        outcome = run(flow.retrieve_requests(_requests("mean value theorem")))
        assert outcome.error_code is None

    [body] = [body for _, body in endpoint.requests]
    assert errors(SEARCH_SCHEMA, "request", body) == []
    assert set(body["intent"]) == {"intent_id", "intent_text", "required_types"}


# ---- a contract-version mismatch is fatal, never a degradation --------------------------------------------


@pytest.mark.parametrize(
    ("kind", "payload", "call"),
    [
        (
            "search",
            {**_versioned_search_response(), "schema_version": "dt.retrieval_search.v9"},
            lambda bridge: bridge.search(query="q", material_kind="reference",
                                         intent={"intent_id": "worked_example"}, top_k=5),
        ),
        (
            "figures",
            {**_versioned_figures_response(), "schema_version": "dt.retrieval_figures.v9"},
            lambda bridge: bridge.figures(query="q", step_text="s", ref_chunk_ids=["c1"]),
        ),
    ],
)
def test_a_mismatched_response_version_is_a_fatal_bridge_error(kind, payload, call) -> None:
    fatal_cls, _ = _fatal()
    with scripted(200, payload), pytest.raises(fatal_cls) as caught:
        run(call(client()))
    assert caught.value.code == "unsupported_schema_version"


@pytest.mark.parametrize(
    "call",
    [
        lambda bridge: bridge.search(query="q", material_kind="reference",
                                     intent={"intent_id": "worked_example"}, top_k=5),
        lambda bridge: bridge.figures(query="q", step_text="s", ref_chunk_ids=["c1"]),
    ],
    ids=["search", "figures"],
)
def test_a_400_unsupported_schema_version_is_a_fatal_bridge_error(call) -> None:
    fatal_cls, _ = _fatal()
    payload = {
        "error": {
            "code": "unsupported_schema_version",
            "message": "schema_version 'dt.retrieval_search.v9' is not supported",
        }
    }
    with scripted(400, payload), pytest.raises(fatal_cls) as caught:
        run(call(client()))
    assert caught.value.code == "unsupported_schema_version"
    assert caught.value.status == 400


# ---- the broad-except paths must let the fatal error through ------------------------------------------


class _RaisingPort:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    async def search(self, **kwargs):
        raise self.error


def test_retrieve_does_not_degrade_on_a_fatal_bridge_error() -> None:
    fatal_cls, error = _fatal()
    with pytest.raises(fatal_cls):
        run(_flow(_RaisingPort(error)).retrieve_requests(_requests("q")))


# ---- the tm-service NDJSON stream ---------------------------------------------------------------------------


def _turn_events(service_files, *, status: int, payload: dict) -> list[dict]:
    from fastapi.testclient import TestClient

    from fake_retrieval import FakeRetrieval
    from service.tm_service.app import create_app
    from test_tm_service import TOKEN

    body = _turn_body_with_ingest()
    with _LoopbackRetrieval(payload, status=status) as endpoint:
        app = create_app(
            service_files.config,
            retrieval=FakeRetrieval(),
            bridge=_bridge_factory(endpoint.url),
        )
        with TestClient(app) as http:
            response = http.post(
                "/v1/turns",
                json=body,
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
    assert response.status_code == 200
    return _events(response.text)


def _turn_body_with_ingest() -> dict:
    body = _turn_body()
    # Declare learning ingest so the "no learning_event" assertion is not vacuous.
    body["metadata"]["deeptutor"] = {"learning_ingest": {"schema": "tm.learning_event.v3"}}
    return body


@pytest.mark.parametrize(
    ("status", "payload"),
    [
        (
            400,
            {
                "error": {
                    "code": "unsupported_schema_version",
                    "message": "schema_version 'dt.retrieval_search.v9' is not supported",
                }
            },
        ),
        (200, {**_versioned_search_response(), "schema_version": "dt.retrieval_search.v9"}),
    ],
    ids=["http_400", "wrong_response_version"],
)
def test_a_fatal_version_error_ends_the_turn_with_error_then_done(service_files, status, payload) -> None:
    events = _turn_events(service_files, status=status, payload=payload)
    assert events, "the turn must stream events"
    assert events[-1]["type"] == "done"

    failures = [event for event in events if event["type"] == "error"]
    assert len(failures) == 1, [event for event in events if event["type"] == "error"]
    assert failures[0]["data"]["code"] == "unsupported_schema_version"
    assert events.index(failures[0]) == len(events) - 2, "error comes right before done"

    content = "".join(
        event["data"]["content"] for event in events if event["type"] == "content"
    )
    assert "[管道异常]" not in content
    assert not [event for event in events if event["type"] == "learning_event"]


def test_an_ordinary_bridge_error_still_degrades_the_turn(service_files) -> None:
    events = _turn_events(
        service_files,
        status=400,
        payload={"error": {"code": "no_kb", "message": "safe failure"}},
    )
    assert events[-1]["type"] == "done"
    assert not [event for event in events if event["type"] == "error"]
    descriptions = [
        event["data"]["description"] for event in events if event["type"] == "status"
    ]
    assert any(description == "retrieval_error:no_kb" for description in descriptions)
