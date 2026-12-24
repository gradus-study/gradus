# MIT-licensed project file (not derived from DeepTutor sources).
"""A retrieval never puts process log lines into the turn's own events."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from deeptutor.runtime.agentic.tool_dispatch import execute_tool_call
from deeptutor.runtime.registry.tool_registry import ToolRegistry
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.rag.service import RAGService
from deeptutor.tools.builtin import RAGTool

PROVIDER_LOG = "deeptutor.services.embedding.client"


class _LoggingPipeline:
    """Logs what a real provider client logs, while both searches are in flight."""

    def __init__(self, owner: str, barrier: asyncio.Barrier) -> None:
        self.owner = owner
        self.barrier = barrier

    async def search(self, query: str, kb_name: str, **_kwargs: Any) -> dict[str, Any]:
        await self.barrier.wait()
        for name in (PROVIDER_LOG, "lightrag", "graphrag"):
            logging.getLogger(name).warning(
                "POST http://10.20.30.40:8080/v1 for %s: %s", self.owner, query
            )
        await asyncio.to_thread(
            logging.getLogger(PROVIDER_LOG).error, "worker line for %s", self.owner
        )
        await self.barrier.wait()
        return {"answer": f"passage for {self.owner}", "sources": []}


async def _search(owner: str, base_dir: str) -> list[dict[str, Any]]:
    registry = ToolRegistry()
    registry.register(RAGTool())
    stream = StreamBus()
    events: list[dict[str, Any]] = []

    async def collect() -> None:
        async for event in stream.subscribe():
            events.append(event.to_dict())

    collector = asyncio.create_task(collect())
    await asyncio.sleep(0)
    meta = {"call_id": f"call-{owner}", "trace_role": "retrieve"}
    outcome = await execute_tool_call(
        registry=registry,
        tool_name="rag",
        tool_args={"query": f"question of {owner}", "kb_name": owner, "kb_base_dir": base_dir},
        stream=stream,
        source="chat",
        stage="exploring",
        retrieve_meta=meta,
        trace_meta=meta,
    )
    # Forwarded records were scheduled on this loop; let them land.
    await asyncio.sleep(0.05)
    await stream.close()
    await collector
    assert outcome["success"], outcome
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("propagate", [True, False])
async def test_concurrent_accounts_never_see_log_lines(as_user, monkeypatch, tmp_path, propagate):
    barrier = asyncio.Barrier(2)
    for name in ("lightrag", "graphrag"):
        # Both libraries switch propagation off when they configure themselves.
        monkeypatch.setattr(logging.getLogger(name), "propagate", propagate)
    monkeypatch.setattr(
        RAGService,
        "_get_pipeline",
        lambda self, _provider: _LoggingPipeline(str(self.kb_base_dir).rsplit("/", 1)[-1], barrier),
    )

    async def run(owner: str) -> list[dict[str, Any]]:
        base_dir = tmp_path / owner
        base_dir.mkdir()
        with as_user(owner):
            return await _search(owner, str(base_dir))

    alice, bob = await asyncio.gather(run("u_alice"), run("u_bob"))

    for owner, other, events in (("u_alice", "u_bob", alice), ("u_bob", "u_alice", bob)):
        text = repr(events)
        assert other not in text
        assert "10.20.30.40" not in text
        assert "worker line" not in text
        assert not [e for e in events if e["metadata"].get("trace_kind") == "raw_log"]
        # The program's own progress lines are deliberate and stay.
        shown = [e["content"] for e in events if e["metadata"].get("trace_kind") == "status"]
        assert shown == [
            f"Query: question of {owner}",
            f"Retrieving from knowledge base '{owner}'...",
            f"Retrieved {len(f'passage for {owner}')} characters of grounded context.",
        ]
