"""The learner-record bridge consumes the published contract without backend imports."""

import asyncio
from copy import deepcopy
import json

from contracts_helpers import CONTRACTS, errors
import httpx
import pytest

from service.tm_service import bridge
from service.tm_service.schemas import TurnRequest
from tm.host.ports import BridgeError

VERSION = "dt.learner_record_detail.v1"
SCHEMA = CONTRACTS / f"{VERSION}.json"
EXAMPLES = CONTRACTS / "examples" / VERSION


def example(name):
    return json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture
def endpoint(monkeypatch):
    """Replace only HTTP transport; request construction and all validation remain real."""
    requests = []
    state = {"payload": example("response.mastery"), "status": 200}

    def respond(request):
        requests.append(request)
        if "error" in state:
            raise state["error"]
        if "raw" in state:
            return httpx.Response(state["status"], content=state["raw"])
        return httpx.Response(state["status"], json=state["payload"])

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        bridge.httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw),
    )
    return state, requests


def client(grant="synthetic-turn-grant"):
    return bridge.DeepTutorBridgeClient(
        bridge.BridgeSettings("http://dt.test", "synthetic-bearer-token"),
        grant, "workspace", "student", "turn", [], session_id="session",
    )


def read(reader=None, **kwargs):
    return asyncio.run((reader or client()).learner_record_detail(**kwargs))


@pytest.mark.parametrize("kind", ["mastery", "trait", "conversation", "not_found"])
def test_published_request_and_response_round_trip(endpoint, kind):
    state, requests = endpoint
    request = example(f"request.{kind}")
    response = example(f"response.{kind}")
    state["payload"] = response
    kwargs = {key: request[key] for key in ("ref", "page") if key in request}
    assert read(**kwargs) == response
    (sent,) = requests
    body = json.loads(sent.content)
    assert sent.method == "POST"
    assert str(sent.url) == "http://dt.test/internal/tm/learning/record"
    assert sent.headers["Authorization"] == "Bearer synthetic-bearer-token"
    assert body == {"schema_version": VERSION, "grant": "synthetic-turn-grant", **kwargs}
    assert errors(SCHEMA, "request", body) == []
    assert errors(SCHEMA, "response", response) == []


def test_factory_binds_each_request_to_its_own_turn_grant(endpoint):
    state, requests = endpoint
    state["payload"] = example("response.not_found")
    factory = bridge.DeepTutorBridgeFactory(client().settings)
    body = json.loads(
        (CONTRACTS / "examples/tm.turn_request.v10/request.minimal.json").read_text("utf-8")
    )
    for number in (1, 2):
        turn = TurnRequest.model_validate({
            **body, "turn_id": f"turn-{number}", "session_id": f"session-{number}",
            "retrieval_grant": f"synthetic-grant-{number}",
        })
        assert read(factory.for_turn(turn), ref="m1") == state["payload"]
    assert [json.loads(request.content)["grant"] for request in requests] == [
        "synthetic-grant-1", "synthetic-grant-2",
    ]


@pytest.mark.parametrize("grant", [None, ""])
def test_missing_grant_never_dispatches(endpoint, grant):
    with pytest.raises(BridgeError) as caught:
        read(client(grant), ref="m1")
    assert caught.value.code == "grant_missing"
    assert endpoint[1] == []


@pytest.mark.parametrize("kwargs", [
    {"ref": ""}, {"ref": "m1000"}, {"ref": "other-student-record"},
    {"ref": 1}, {"ref": "c1", "page": 0}, {"ref": "c1", "page": True},
    {"ref": "c1", "page": "2"}, {"ref": "m1", "page": 1},
    {"ref": "t1", "page": 1},
])
def test_invalid_request_never_dispatches(endpoint, kwargs):
    with pytest.raises(BridgeError) as caught:
        read(**kwargs)
    assert caught.value.code == "bridge_protocol"
    assert endpoint[1] == []


@pytest.mark.parametrize("change", [
    {"schema_version": "dt.learner_record_detail.v2"},
    {"schema_version": None}, {"outcome": "unavailable"}, {"detail": None},
    {"private": "unexpected"}, {"outcome": "not_found"},
])
def test_invalid_envelope_is_not_returned_as_material(endpoint, change):
    endpoint[0]["payload"].update(change)
    with pytest.raises(BridgeError) as caught:
        read(ref="m1")
    assert caught.value.code == "bridge_protocol"


@pytest.mark.parametrize("mutation", [
    "wrong_ref", "unknown_kind", "unknown_field", "missing_evidence",
    "boolean_turn", "string_turn", "bad_attainment", "oversize_quote",
])
def test_nested_mastery_response_is_strictly_checked(endpoint, mutation):
    detail = endpoint[0]["payload"]["detail"]
    condition = detail["conditions"][0]
    evidence = condition["evidence"][0]
    if mutation == "wrong_ref":
        detail["ref"] = "m2"
    elif mutation == "unknown_kind":
        detail["kind"] = "self_report"
    elif mutation == "unknown_field":
        evidence["private"] = "unexpected"
    elif mutation == "missing_evidence":
        del condition["evidence"]
    elif mutation == "boolean_turn":
        evidence["turn"] = True
    elif mutation == "string_turn":
        evidence["turn"] = "2"
    elif mutation == "bad_attainment":
        condition["attainment"] = "learning"
    else:
        evidence["learner_quote"] = "x" * 4001
    with pytest.raises(BridgeError) as caught:
        read(ref="m1")
    assert caught.value.code == "bridge_protocol"


@pytest.mark.parametrize("detail", [None, example("response.mastery")["detail"]])
def test_not_found_must_not_carry_even_null_detail(endpoint, detail):
    endpoint[0]["payload"] = {**example("response.not_found"), "detail": deepcopy(detail)}
    with pytest.raises(BridgeError) as caught:
        read(ref="m1")
    assert caught.value.code == "bridge_protocol"


def test_conversation_pagination_sends_requested_page_and_checks_echo(endpoint):
    state, requests = endpoint
    state["payload"] = example("response.conversation")
    state["payload"]["detail"].update(page=2, has_more=False)
    assert read(ref="c1", page=2) == state["payload"]
    assert json.loads(requests[0].content)["page"] == 2
    for kwargs in ({"ref": "c1"}, {"ref": "c1", "page": 3}):
        with pytest.raises(BridgeError) as caught:
            read(**kwargs)
        assert caught.value.code == "bridge_protocol"


@pytest.mark.parametrize(("ref", "kind"), [
    ("t1", "conversation"), ("m1", "trait"), ("c1", "mastery"),
    ("t1", "mastery"), ("m1", "conversation"), ("c1", "trait"),
    ("s1", "mastery"), ("s1", "trait"), ("s1", "conversation"),
])
def test_success_kind_must_match_the_requested_ref_prefix(endpoint, ref, kind):
    endpoint[0]["payload"] = example(f"response.{kind}")
    endpoint[0]["payload"]["detail"]["ref"] = ref
    with pytest.raises(BridgeError) as caught:
        read(ref=ref)
    assert caught.value.code == "bridge_protocol"


@pytest.mark.parametrize("payload", [[], None, {}, {"schema_version": VERSION}])
def test_non_record_json_is_rejected(endpoint, payload):
    endpoint[0]["payload"] = payload
    with pytest.raises(BridgeError) as caught:
        read(ref="m1")
    assert caught.value.code == "bridge_protocol"


def test_invalid_json_is_rejected(endpoint):
    endpoint[0]["raw"] = b"not json"
    with pytest.raises(BridgeError) as caught:
        read(ref="m1")
    assert caught.value.code == "bridge_protocol"


@pytest.mark.parametrize(("status", "code", "expected"), [
    (401, "not_found", "unauthorized"), (403, "grant_expired", "grant_expired"),
    (404, "not_found", "not_found"), (503, "unavailable", "unavailable"),
])
def test_http_failure_is_not_confused_with_a_not_found_envelope(endpoint, status, code, expected):
    endpoint[0].update(status=status, payload={
        "error": {"code": code, "message": "synthetic-turn-grant Bearer synthetic-bearer-token"},
    })
    with pytest.raises(BridgeError) as caught:
        read(ref="m1")
    assert (caught.value.code, caught.value.status) == (expected, status)
    assert "synthetic-turn-grant" not in str(caught.value)
    assert "synthetic-bearer-token" not in str(caught.value)
    assert "Bearer" not in str(caught.value)


@pytest.mark.parametrize(("error", "code"), [
    (httpx.ReadTimeout("synthetic"), "bridge_timeout"),
    (httpx.ConnectError("synthetic"), "bridge_unreachable"),
])
def test_transport_failure_remains_a_bridge_error(endpoint, error, code):
    endpoint[0]["error"] = error
    with pytest.raises(BridgeError) as caught:
        read(ref="m1")
    assert caught.value.code == code
