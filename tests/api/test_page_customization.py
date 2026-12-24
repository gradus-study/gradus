# Modified by the Gradus project, 2026.
import json

from pydantic import ValidationError
import pytest

from deeptutor.api.routers import settings
from deeptutor.services.settings.page_customization import (
    ChatPageCustomization,
    LearningPageCustomization,
    PageCustomization,
)


def test_saved_retired_control_preserves_other_page_choices():
    saved = {
        "chat": {
            "hidden_modes": ["deep_research"],
            "controls": {"partners": False, "skills": False},
        },
        "learning": {"hidden_features": ["practice"]},
    }
    customization = PageCustomization.from_stored(saved)
    assert customization.chat.hidden_modes == ["deep_research"]
    assert customization.chat.controls.skills is False
    assert customization.learning.hidden_features == ["practice"]
    assert "partners" not in customization.chat.controls.model_dump()
    assert saved["chat"]["controls"]["partners"] is False
@pytest.mark.asyncio
async def test_customization_sections_preserve_other_settings_and_are_private(
    monkeypatch, tmp_path
):
    path = tmp_path / "interface.json"
    path.write_text(json.dumps({"theme": "dark", "language": "zh"}))
    monkeypatch.setattr(settings, "_settings_file", lambda: path)
    await settings.update_learning_page_customization(
        LearningPageCustomization(hidden_features=["mastery"])
    )
    response = await settings.update_chat_page_customization(
        ChatPageCustomization(
            hidden_modes=["deep_research"],
            controls={"voice": False},
        )
    )
    assert response["learning"]["hidden_features"] == ["mastery"]
    assert response["chat"]["controls"]["voice"] is False
    assert response["chat"]["controls"]["skills"] is True
    assert json.loads(path.read_text())["theme"] == "dark"
    assert "page_customization" not in await settings.get_ui_settings()
    # Changing the account-resolved file cannot expose the previous account's choices.
    monkeypatch.setattr(settings, "_settings_file", lambda: tmp_path / "another-user.json")
    assert (await settings.get_page_customization())["chat"]["hidden_modes"] == []


@pytest.mark.parametrize(
    "payload",
    [
        {"starters": {"explain": []}},
        {"controls": {"install_module": True}},
    ],
)
def test_customization_rejects_invalid_or_unbounded_input(payload):
    with pytest.raises(ValidationError):
        ChatPageCustomization.model_validate(payload)



@pytest.mark.asyncio
async def test_legacy_health_url_uses_readiness_handler():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from deeptutor.api.main import app, health_ready

    routes = {
        route.path: route
        for route in app.routes
        if getattr(route, "path", "") in {"/health", "/health/ready"}
    }
    assert routes["/health"].endpoint is routes["/health/ready"].endpoint
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(ready=False)))
    assert (await health_ready(request)).status_code == 503
    request.app.state.ready = True
    request.app.state.application_container = SimpleNamespace(
        coordinator=SimpleNamespace(health=AsyncMock(return_value=True))
    )
    assert await health_ready(request) == {"status": "ready"}
