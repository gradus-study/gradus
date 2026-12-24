"""The default startup sweep wiring in ``main.lifespan``.

The sweep must start in the background after its delay, and shutdown must
cancel it so no further prebuilds are scheduled.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI

from deeptutor.api import main as api_main
from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds
from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild


@pytest.fixture(autouse=True)
def _reset_prebuild() -> Any:
    previous = BookCatalogBuilds._process_default
    BookCatalogPrebuild.reset()
    BookCatalogBuilds._process_default = None
    yield
    BookCatalogPrebuild.reset()
    BookCatalogBuilds._process_default = previous


class FakeCoordinator:
    """Just enough coordinator for ``BackgroundLeaderSupervisor``."""

    async def submit_background_command(self, _command: Any) -> None:
        return None


class FakeSettings:
    renew_interval_seconds = 30.0
    recovery_interval_seconds = 30.0


class FakeContainer:
    """The process container, reduced to the lifespan's touch points."""

    def __init__(self) -> None:
        self.worker_id = "test-worker"
        self.coordinator = FakeCoordinator()
        self.settings = FakeSettings()

    async def start(self) -> None:
        return None

    async def run_startup_data_migrations(self) -> dict[str, list[Any]]:
        return {"legacy_chat": [], "workspace_preferences": []}

    async def recover_once(self) -> None:
        return None

    async def close(self) -> None:
        return None


class FakeSupervisor:
    def __init__(
        self,
        _coordinator: Any = None,
        _worker_id: Any = None,
        *,
        start_callbacks: Any = (),
        stop_callbacks: Any = (),
        **_kwargs: Any,
    ) -> None:
        self.start_callbacks = tuple(start_callbacks)
        self.stop_callbacks = tuple(stop_callbacks)

    async def start(self) -> None:
        for callback in self.start_callbacks:
            await callback()

    async def close(self) -> None:
        for callback in reversed(self.stop_callbacks):
            await callback()


class FakeEventBus:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class FakeMcpManager:
    async def shutdown(self) -> None:
        return None


def _patch_lifespan_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the unrelated startup services so the wiring is observable."""
    monkeypatch.setattr(api_main, "validate_tool_consistency", lambda: None)
    monkeypatch.setattr(
        api_main,
        "module_enabled",
        lambda name: name == "knowledge",
    )
    monkeypatch.setattr(
        "deeptutor.runtime.background_leader.BackgroundLeaderSupervisor",
        FakeSupervisor,
    )
    monkeypatch.setattr(
        "deeptutor.modules.services.module_service_callbacks",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(
        "deeptutor.events.event_bus.get_event_bus",
        lambda: FakeEventBus(),
    )
    monkeypatch.setattr(
        "deeptutor.services.llm.get_llm_client",
        lambda: SimpleNamespace(config=SimpleNamespace(model="synthetic")),
    )
    monkeypatch.setattr(
        "deeptutor.services.mcp.get_mcp_manager",
        lambda: FakeMcpManager(),
    )
    monkeypatch.setattr(
        "deeptutor.services.llm.provider_factory.close_runtime_provider_pool",
        _async_noop,
    )
    monkeypatch.setattr(
        "deeptutor.runtime.agentic.client.close_agentic_client_pool",
        _async_noop,
    )
    monkeypatch.setattr(
        "deeptutor.knowledge.progress_events.install_progress_ports",
        lambda **_kwargs: None,
    )
    from deeptutor.services.ocr_incremental import service as ocr_service

    for name in (
        "install_default_runner",
        "ensure_ticker",
        "ensure_credentials_timer",
        "stop_ticker",
        "stop_credentials_timer",
    ):
        monkeypatch.setattr(ocr_service, name, _async_or_sync_noop(name))


def _async_noop(*_args: Any, **_kwargs: Any) -> Any:
    async def noop() -> None:
        return None

    return noop()


def _async_or_sync_noop(name: str):
    def noop(*_args: Any, **_kwargs: Any) -> Any:
        if name.startswith("stop_"):
            async def wait() -> None:
                return None

            return wait()
        return None

    return noop


def test_the_lifespan_starts_the_sweep_in_the_background_and_stops_it(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_lifespan_dependencies(monkeypatch)
    started = asyncio.Event()
    forever = asyncio.Event()

    async def slow_sweep(self, resources=None) -> None:
        started.set()
        await forever.wait()

    monkeypatch.setattr(BookCatalogPrebuild, "sweep", slow_sweep)
    monkeypatch.setattr(BookCatalogPrebuild, "SWEEP_DELAY_SECONDS", 0.05)

    async def run() -> None:
        app = FastAPI()
        app.state.application_container = FakeContainer()
        async with api_main.lifespan(app):
            assert app.state.ready is True
            scheduler = BookCatalogPrebuild.get()
            assert scheduler.builds is app.state.book_catalog_builds
            # Scheduled, not run inline: the delay has not elapsed yet.
            assert scheduler._sweep_task is not None
            assert not started.is_set()
            await asyncio.wait_for(started.wait(), 1.0)

        # Shutdown cancelled the sweep and closed the scheduler.
        assert scheduler._stopped is True
        assert scheduler._sweep_task is None
        assert scheduler._worker_task is None

        # After stop() nothing new may be scheduled.
        scheduler.schedule(
            SimpleNamespace(name="kb", base_dir=tmp_path / "knowledge_bases"),
            "book.pdf",
        )
        await asyncio.sleep(0.02)
        assert scheduler._pending == set()
        assert scheduler._worker_task is None
        assert scheduler._queue is None or scheduler._queue.empty()

    asyncio.run(run())
