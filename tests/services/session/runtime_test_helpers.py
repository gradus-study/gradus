# Modified by the Gradus project, 2026.
"""Shared helpers for tests that execute a real turn runtime."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import closing
from functools import cache
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.core.capability_protocol import CapabilityManifest, TurnCapability
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.app.service import TurnApplicationService
from deeptutor.runtime.registry.capability_registry import CapabilityRegistry
from deeptutor.runtime.coordination import MemoryCoordinator
from deeptutor.runtime.turn_engine import TurnEngine
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from deeptutor.services.skill.service import SkillService

#: What a scripted tutor does with the turn's context and its output stream.
Script = Callable[[UnifiedContext, Any], Awaitable[None]]


async def _noop_async(*_args, **_kwargs):
    return None


def turn_application_service(runtime: TurnRuntimeManager) -> TurnApplicationService:
    """Use the product subscription API around a test's already configured runtime."""
    coordinator = runtime.coordinator or MemoryCoordinator()
    return TurnApplicationService(
        SimpleNamespace(get=lambda: runtime.store),
        SimpleNamespace(get=lambda _store: runtime),
        coordinator,
    )


def _fake_persona_service() -> SimpleNamespace:
    return SimpleNamespace(load_for_context=lambda _name: "")


def _configure_runtime(monkeypatch: pytest.MonkeyPatch, captured: dict, tmp_path: Path) -> None:
    class FakeContextBuilder:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def build(self, **_kwargs):
            return SimpleNamespace(
                conversation_history=[],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    class FakeOrchestrator:
        async def handle(self, context):
            captured["active_capability"] = context.active_capability
            captured["metadata"] = context.metadata
            yield StreamEvent(
                type=StreamEventType.CONTENT,
                content="ok",
                metadata={"call_kind": "llm_final_response"},
            )
            yield StreamEvent(
                type=StreamEventType.DONE,
                source=context.active_capability,
                metadata={},
            )

    monkeypatch.setattr("deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace())
    monkeypatch.setattr(
        "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
    )
    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
    monkeypatch.setattr(
        "deeptutor.services.skill.get_skill_service",
        lambda: SkillService(root=tmp_path / "skills", builtin_root=None),
    )
    monkeypatch.setattr("deeptutor.services.persona.get_persona_service", _fake_persona_service)


async def _run_turn(runtime: TurnRuntimeManager, payload: dict) -> tuple[dict, dict]:
    session, turn = await runtime.start_turn(
        {
            "type": "start_turn",
            "tools": [],
            "knowledge_bases": [],
            "attachments": [],
            "language": "en",
            "capability": "chat",
            "content": "hello",
            **payload,
        }
    )
    async for _event in turn_application_service(runtime).subscribe_turn(
        turn["id"], after_seq=0
    ):
        pass
    detail = await runtime.store.get_session(session["id"])
    assert detail is not None
    return turn, detail


@cache
def _empty_database() -> bytes:
    with TemporaryDirectory() as folder:
        path = Path(folder) / "empty.db"
        SQLiteSessionStore(path)
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return path.read_bytes()


def new_store(
    path: Path, store_type: type[SQLiteSessionStore] = SQLiteSessionStore
) -> SQLiteSessionStore:
    """A real store on a new file. The tables are created once per run, since that is slow."""
    path.write_bytes(_empty_database())
    return store_type(path)


def scripted_runtime(
    store: SQLiteSessionStore, script: Script, *, capability: str = "chat", **options: Any
) -> TurnRuntimeManager:
    """A real runtime whose tutor is ``script(context, stream)`` instead of a model.

    Admission, storage, the orchestrator and the event stream are the product's own.
    """

    class ScriptedTutor(TurnCapability):
        manifest = CapabilityManifest(name=capability, description="scripted tutor")

        async def run(self, context: UnifiedContext, stream: Any) -> None:
            await script(context, stream)

    registry = CapabilityRegistry()
    registry.register(ScriptedTutor)
    return TurnRuntimeManager(store, turn_engine=TurnEngine(registry), **options)


class HeldTutor:
    """A tutor that says only what the test tells it to, and answers until ``finish``."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False
        self.context: UnifiedContext | None = None
        self._lines: asyncio.Queue[str | None] = asyncio.Queue()

    async def __call__(self, context: UnifiedContext, stream: Any) -> None:
        self.context = context
        self.started.set()
        try:
            while (line := await self._lines.get()) is not None:
                await stream.content(line, source="chat")
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    def say(self, line: str) -> None:
        self._lines.put_nowait(line)

    def finish(self) -> None:
        self._lines.put_nowait(None)


class LiveReader:
    """One page subscribed to a turn, reading in the background."""

    def __init__(self, runtime: TurnRuntimeManager, turn_id: str) -> None:
        self.events: list[dict[str, Any]] = []
        self._changed = asyncio.Event()
        self.task = asyncio.create_task(
            self._read(turn_application_service(runtime), turn_id)
        )

    async def _read(self, service: TurnApplicationService, turn_id: str) -> None:
        async for event in service.subscribe_turn(turn_id, after_seq=0):
            self.events.append(event)
            self._changed.set()

    @property
    def types(self) -> list[str]:
        return [event["type"] for event in self.events]

    async def until(self, event_type: str) -> None:
        async with asyncio.timeout(10):
            while event_type not in self.types:
                self._changed.clear()
                await self._changed.wait()

    async def finished(self) -> list[dict[str, Any]]:
        await asyncio.wait_for(self.task, timeout=10)
        return self.events


async def read_turn(runtime: TurnRuntimeManager, turn_id: str) -> list[dict[str, Any]]:
    """Everything a page subscribed to the turn receives until the turn ends."""
    return await LiveReader(runtime, turn_id).finished()


async def say_ok(_context: UnifiedContext, stream: Any) -> None:
    """The script of a tutor that answers "ok" to everything."""
    await stream.content("ok", source="chat")


async def first_turn(runtime: TurnRuntimeManager) -> tuple[dict[str, Any], dict[str, Any]]:
    """The conversation and the finished turn of a first message."""
    session, turn = await runtime.start_turn({"content": "hello", "capability": "chat"})
    await read_turn(runtime, turn["id"])
    return session, turn
