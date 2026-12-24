"""The process lifespan starts before an HTTP request binds an account."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi import FastAPI
import pytest

from deeptutor.access.account import get_current_user_or_none, registered_users
from deeptutor.api import main as api_main
from tests.api.test_main_catalog_prebuild_lifespan import (
    FakeContainer,
    FakeEventBus,
    FakeMcpManager,
    FakeSupervisor,
    _async_noop,
    _async_or_sync_noop,
)


@pytest.mark.no_account
def test_app_lifespan_without_account(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    assert get_current_user_or_none() is None
    assert registered_users() == []

    # Keep actual config validation and plugin registry construction; replace
    # unrelated services so the test is deterministic and entirely offline.
    from deeptutor.runtime.registry import capability_registry, tool_registry

    monkeypatch.setattr(capability_registry, "_default_registry", None)
    monkeypatch.setattr(tool_registry, "_default_registry", None)
    monkeypatch.setattr(tool_registry, "_default_plugin_scope", None)
    monkeypatch.setattr(api_main, "module_enabled", lambda _name: False)
    monkeypatch.setattr(
        "deeptutor.runtime.background_leader.BackgroundLeaderSupervisor", FakeSupervisor
    )
    monkeypatch.setattr(
        "deeptutor.modules.services.module_service_callbacks",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr("deeptutor.events.event_bus.get_event_bus", lambda: FakeEventBus())
    monkeypatch.setattr(
        "deeptutor.services.llm.get_llm_client",
        lambda config: SimpleNamespace(config=config),
    )
    monkeypatch.setattr("deeptutor.services.mcp.get_mcp_manager", lambda: FakeMcpManager())
    monkeypatch.setattr(
        "deeptutor.services.llm.provider_factory.close_runtime_provider_pool", _async_noop
    )
    monkeypatch.setattr(
        "deeptutor.runtime.agentic.client.close_agentic_client_pool", _async_noop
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

    async def run() -> None:
        app = FastAPI()
        app.state.application_container = FakeContainer()
        async def healthy() -> bool:
            return True

        app.state.application_container.coordinator.health = healthy
        async with api_main.lifespan(app):
            assert app.state.ready is True

            request = SimpleNamespace(state=app.state, app=app)
            response = await api_main.health_ready(request)  # type: ignore[arg-type]
            assert response == {"status": "ready"}
            assert get_current_user_or_none() is None
        assert app.state.ready is False
        assert get_current_user_or_none() is None

    asyncio.run(run())
