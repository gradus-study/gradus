"""Tm-service's ``sources`` event becomes one host ``sources`` event the citation reader resolves."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from deeptutor.access.account import reset_current_user, set_current_user
from deeptutor.adapters.tm_service import citation_sources
from deeptutor.adapters.tm_service.capability import TmMasteryCapability, build_turn_request
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.multi_user.models import CurrentUser, UserScope
from tests.adapters.tm_service_stub import SYNTHETIC_TOKEN, TmServiceStub

pytestmark = pytest.mark.usefixtures("no_turn_attachments")

PUBLISHED_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "contracts/examples/tm.stream_event.v6/event.sources.json"
)


class _RecordingStream:
    """The bus surface the adapter uses: ``emit`` and ``sources`` (same event shape as ``StreamBus.sources``)."""

    def __init__(self) -> None:
        self.events: list[StreamEvent] = []

    async def emit(self, event: StreamEvent) -> None:
        self.events.append(event)

    async def sources(
        self,
        sources: list[dict[str, Any]],
        source: str = "",
        stage: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.events.append(
            StreamEvent(
                type=StreamEventType.SOURCES,
                source=source,
                stage=stage,
                metadata={"sources": sources, **(metadata or {})},
            )
        )


def _user() -> CurrentUser:
    from tests.account_fixtures import persist_account

    return persist_account(
        CurrentUser(
            id="citation-user",
            username="citation-user",
            role="student",
            scope=UserScope(
                kind="user", user_id="citation-user", root=Path("/tmp/deeptutor-tm-citations")
            ),
        )
    )


def _context(mode: str) -> UnifiedContext:
    return UnifiedContext(
        session_id="citation-session",
        user_message="cite something",
        conversation_history=[],
        active_capability="tm_mastery",
        knowledge_bases=[],
        config_overrides={"stub_mode": mode},
        language="en",
        runtime=TurnRuntimeContext(turn_id="citation-turn"),
        metadata={"turn_id": "citation-turn", "mastery_mode": True},
    )


async def _run(monkeypatch: pytest.MonkeyPatch, mode: str) -> tuple[_RecordingStream, list[Any]]:
    stream = _RecordingStream()
    with TmServiceStub() as stub:
        monkeypatch.setenv("TM_SERVICE_URL", stub.url)
        monkeypatch.setenv("TM_SERVICE_TOKEN", SYNTHETIC_TOKEN)
        monkeypatch.setenv("TM_SERVICE_READ_TIMEOUT_SECONDS", "2")
        monkeypatch.setenv("TM_SERVICE_TURN_TIMEOUT_SECONDS", "10")
        token = set_current_user(_user())
        try:
            await TmMasteryCapability().run(_context(mode), stream)
        finally:
            reset_current_user(token)
        requests = stub.snapshot()
    return stream, requests


def _sources(stream: _RecordingStream) -> list[StreamEvent]:
    return [e for e in stream.events if e.type == StreamEventType.SOURCES]


def test_every_request_declares_the_receiver() -> None:
    token = set_current_user(_user())
    try:
        payload = build_turn_request(_context("normal"), [])
    finally:
        reset_current_user(token)
    assert payload["metadata"]["deeptutor"]["citation_sources"] is True


@pytest.mark.asyncio
async def test_sources_event_becomes_one_host_sources_event_with_the_same_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream, _ = await _run(monkeypatch, "sources")
    (event,) = _sources(stream)
    assert (event.source, event.stage) == ("tm_mastery", "responding")
    assert event.metadata["sources"] == [
        {
            "n": 1,
            "type": "rag",
            "title": "Synthetic Calculus",
            "kb_name": "kb-a",
            "document_key": "doc-synthetic-a",
            "chunk_id": "chunk-0001",
            "page": 12,
            "chunk_ids": ["chunk-0001", "chunk-0002"],
        },
        {"n": 2, "type": "web", "title": "", "url": "https://example.com/a"},
    ]
    kinds = [e.type for e in stream.events]
    assert kinds.index(StreamEventType.CONTENT) < kinds.index(StreamEventType.SOURCES)


@pytest.mark.asyncio
async def test_a_turn_without_sources_still_completes(monkeypatch: pytest.MonkeyPatch) -> None:
    stream, _ = await _run(monkeypatch, "normal")
    assert _sources(stream) == []
    assert (
        "".join(e.content for e in stream.events if e.type == StreamEventType.CONTENT)
        == "alpha beta"
    )


@pytest.mark.asyncio
async def test_bad_rows_are_dropped_and_never_fail_the_turn(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    stream, _ = await _run(monkeypatch, "sources_bad")
    (event,) = _sources(stream)
    assert [row["n"] for row in event.metadata["sources"]] == [
        1
    ]  # the repeat of n=1 is dropped too
    assert "4 row(s) dropped" in caplog.text


@pytest.mark.asyncio
async def test_only_the_first_sources_event_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    stream, _ = await _run(monkeypatch, "sources_twice")
    (event,) = _sources(stream)
    assert event.metadata["sources"][0]["page"] == 12


def test_published_example_maps_to_resolvable_rows() -> None:
    example = json.loads(PUBLISHED_EXAMPLE.read_text(encoding="utf-8"))
    rows = citation_sources.host_rows(example["data"])
    assert [row["n"] for row in rows] == [row["n"] for row in example["data"]["sources"]]
    for row in rows:
        assert row["type"] == "rag" and row["kb_name"] and row["document_key"] and row["page"] >= 1


@pytest.mark.parametrize(
    "data", [None, {}, {"sources": "x"}, {"sources": [{"n": 0, "type": "rag"}]}]
)
def test_unusable_events_map_to_nothing(data: Any) -> None:
    assert citation_sources.host_rows(data) == []


def test_a_rag_row_without_document_key_gets_no_file_name_and_stays_unopenable() -> None:
    """The resolver and the trace preview read ``file_name`` as a document key; it must not appear."""
    from deeptutor.services.session.event_preview import compact_trace_preview

    rows = citation_sources.host_rows(
        {
            "sources": [
                {
                    "n": 1,
                    "type": "rag",
                    "title": "Synthetic Calculus",
                    "kb_name": "kb-a",
                    "page": 12,
                }
            ]
        }
    )
    assert rows == [
        {"n": 1, "type": "rag", "title": "Synthetic Calculus", "kb_name": "kb-a", "page": 12}
    ]
    preview, _ = compact_trace_preview(
        [{"type": "sources", "turn_id": "t", "seq": 1, "metadata": {"sources": rows}}]
    )
    for event in preview:
        for row in (event.get("metadata") or {}).get("sources") or []:
            assert "file_name" not in row and "document_key" not in row
            assert row.get("n") == 1
