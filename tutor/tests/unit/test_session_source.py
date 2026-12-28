"""Archive reads are bounded, optional and authorized by this turn's summary."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import jsonschema
from pydantic import ValidationError
import pytest
from virtual_time import run_virtual

from service.tm_service.bridge import BridgeSettings, DeepTutorBridgeClient
from tm.host.ports import BridgeError
from tm.services.conversation_context import ContextBudget
from tm.services.session_source import SessionSourceReader
from tm.services.turn_model import SessionSourceArguments, SessionSourceRequest

ROOT = Path(__file__).resolve().parents[2]


def page(archive_id="hs-tutor-1", content="Earlier answer.", offset=0, next_offset=None, total_chars=None):
    return {"schema_version": "dt.session_source.v1", "archive_id": archive_id, "content": content,
            "offset": offset, "next_offset": next_offset,
            "total_chars": offset + len(content) if total_chars is None else total_chars}


class FakeApp:
    def __init__(self, pages=(), error=None):
        self.pages, self.error, self.calls = list(pages), error, []

    async def session_source(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.pages[len(self.calls) - 1]


def reader(app, **extra):
    logs = []
    data = {"_session_archive_ids": {"hs-tutor-1"}, **extra}
    owner = SimpleNamespace(_bridge_port=lambda: app, _log=lambda level, event, **kv: logs.append((event, kv)))
    return SessionSourceReader(owner, data), data, logs


def read(source, archive_id="hs-tutor-1", offset=0):
    async def reading():
        return await source.read(json.dumps({"archive_id": archive_id, "offset": offset}), 1005.0)

    return run_virtual(reading())


def test_normal_read_and_two_page_continuation_log_no_content():
    app = FakeApp([page(content="first", next_offset=5, total_chars=11),
                   page(content="second", offset=5, total_chars=11)])
    source, data, logs = reader(app)
    assert read(source) == {"ok": True, "archive_id": "hs-tutor-1", "content": "first", "next_offset": 5}
    assert read(source, offset=5)["content"] == "second"
    assert app.calls == [{"archive_id": "hs-tutor-1", "offset": 0}, {"archive_id": "hs-tutor-1", "offset": 5}]
    assert data["_session_source_reads"] == 2
    assert [entry["chars"] for _, entry in logs] == [5, 6]
    assert all(set(entry) == {"archive_id", "offset", "chars", "elapsed_ms", "error_code"} for _, entry in logs)
    assert "first" not in str(logs) and "second" not in str(logs)


def test_archive_id_not_in_summary_is_rejected_without_dispatch():
    app = FakeApp()
    source, _, logs = reader(app)
    assert read(source, "hs-tutor-other")["errors"][0]["code"] == "archive_id_not_in_summary"
    assert app.calls == []
    assert logs[-1][1]["error_code"] == "archive_id_not_in_summary"


def test_read_limit_includes_failures_and_survives_a_new_reader():
    app = FakeApp([page(), page(), page()])
    source, data, logs = reader(app)
    for _ in range(3):
        assert read(source)["ok"]
    again = SessionSourceReader(source.owner, data)
    assert read(again)["errors"][0]["code"] == "read_source_limit"
    assert len(app.calls) == 3
    assert len(logs) == 4


def test_rejected_and_failed_calls_also_consume_the_cap():
    app = FakeApp(error=BridgeError("bridge_http_500", "PRIVATE-CONTENT"))
    source, _, logs = reader(app)
    assert not read(source, "hs-tutor-other")["ok"]
    assert not read(source)["ok"]
    assert not read(source)["ok"]
    assert read(source)["errors"][0]["code"] == "read_source_limit"
    assert len(app.calls) == 2
    assert "PRIVATE-CONTENT" not in str(logs)


@pytest.mark.parametrize("offset", [-1, True, "1", 1.5])
def test_invalid_offsets_never_dispatch(offset):
    app = FakeApp()
    source, _, _ = reader(app)
    assert read(source, offset=offset)["errors"][0]["code"] == "invalid_arguments"
    assert not app.calls


def test_clipping_preserves_prefix_and_returns_the_exact_continuation_offset():
    text = "文字" * ContextBudget.CLIP_CAPS[0]
    source, _, _ = reader(FakeApp([page(content=text)]))
    result = read(source)
    cap = ContextBudget.CLIP_CAPS[0]
    assert result["content"] == text[:cap]
    assert result["next_offset"] == cap


@pytest.mark.parametrize("payload", [
    page(archive_id="wrong"), page(offset=1), page(next_offset=0),
    page(next_offset=100), page(total_chars=1),
    {**page(), "schema_version": "dt.session_source.v2"},
    {**page(), "content": 42},
])
def test_invalid_pages_return_a_tool_error(payload):
    source, _, _ = reader(FakeApp([payload]))
    assert read(source)["errors"][0]["code"] == "bridge_protocol"


def test_client_uses_the_retrieval_credentials_and_exact_wire_shape(monkeypatch):
    requests = []

    def transport(request):
        requests.append(request)
        return httpx.Response(200, json=page(offset=2))

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: original(**kw, transport=httpx.MockTransport(transport)))
    client = DeepTutorBridgeClient(BridgeSettings("http://app.invalid", "test-token"), "test-grant",
                                  "workspace", "user-1", "turn-1", [])
    result = asyncio.run(client.session_source(archive_id="hs-tutor-1", offset=2))
    assert result == page(offset=2)
    assert str(requests[0].url) == "http://app.invalid/internal/tm/session/source"
    assert requests[0].headers["Authorization"] == "Bearer test-token"
    body = json.loads(requests[0].content)
    assert body == {"schema_version": "dt.session_source.v1", "grant": "test-grant",
                    "user_id": "user-1", "turn_id": "turn-1", "archive_id": "hs-tutor-1", "offset": 2}
    schema = json.loads((ROOT.parent / "contracts/dt.session_source.v1.json").read_text())
    for role, payload in (("request", body), ("response", result)):
        jsonschema.Draft202012Validator({**schema, "$ref": "#/$defs/" + schema["x-roles"][role]}).validate(payload)
    assert "test-grant" not in repr(SessionSourceRequest.model_validate(body))


@pytest.mark.parametrize("status", [400, 403, 500])
def test_client_translates_dt_error_envelopes(monkeypatch, status):
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(
        status, json={"schema_version": "dt.error.v1", "error": {"code": "source_unavailable", "message": "no page"}}))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(**kw, transport=transport))
    client = DeepTutorBridgeClient(BridgeSettings("http://app.invalid", "test-token"), "test-grant",
                                  "workspace", "user-1", "turn-1", [])
    with pytest.raises(BridgeError) as failure:
        asyncio.run(client.session_source(archive_id="hs-tutor-1"))
    assert failure.value.code == "source_unavailable" and failure.value.status == status


def test_optional_offset_defaults_to_zero():
    assert SessionSourceArguments.model_validate({"archive_id": "hs-tutor-1"}).offset == 0
    with pytest.raises(ValidationError):
        SessionSourceArguments.model_validate({"archive_id": "hs-tutor-1", "op": "read"})
