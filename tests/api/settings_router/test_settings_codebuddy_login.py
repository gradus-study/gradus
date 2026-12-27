# Modified by the Gradus project, 2026.
"""Sign-in to a CodeBuddy subscription, and its models without a server address."""

from __future__ import annotations

import pytest

from deeptutor.api.routers import settings as settings_router


@pytest.mark.asyncio
async def test_fetch_models_allows_codebuddy_without_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import deeptutor.services.llm.factory as factory_module

    async def _fake_fetch(
        binding: str, base_url: str, api_key: str | None = None, api_format: str = "auto"
    ):
        assert (binding, base_url, api_key) == ("codebuddy", "", None)
        return ["hy3", "glm-5.2"]

    monkeypatch.setattr(factory_module, "fetch_models", _fake_fetch)

    response = await settings_router.fetch_models_from_provider(
        settings_router.FetchModelsPayload(binding="codebuddy")
    )

    assert response == {
        "models": [
            {"id": "hy3", "name": "hy3"},
            {"id": "glm-5.2", "name": "glm-5.2"},
        ]
    }


@pytest.mark.asyncio
async def test_codebuddy_auth_routes_use_admin_scoped_service(monkeypatch) -> None:
    class FakeService:
        async def status(self):
            return {"connection": "connected"}

        async def start_login(self):
            return {"connection": "authorizing"}

        async def cancel_login(self):
            return {"connection": "disconnected"}

        async def logout(self):
            return {"connection": "disconnected", "user_label": None}

    monkeypatch.setattr(settings_router, "_require_settings_admin", lambda: None)
    monkeypatch.setattr(settings_router, "get_codebuddy_auth_service", lambda: FakeService())

    assert await settings_router.get_codebuddy_auth_status() == {"connection": "connected"}
    assert await settings_router.start_codebuddy_auth() == {"connection": "authorizing"}
    assert await settings_router.cancel_codebuddy_auth() == {"connection": "disconnected"}
    assert await settings_router.logout_codebuddy_auth() == {
        "connection": "disconnected",
        "user_label": None,
    }
