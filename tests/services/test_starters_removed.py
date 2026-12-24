# MIT-licensed project file (not derived from DeepTutor sources).
"""The home starter suggestions are gone: no service, routes or task kind.
"""

from __future__ import annotations

import importlib.util
import json

import pytest


def test_starter_services_are_not_importable() -> None:
    for module in (
        "deeptutor.services.suggestions",
        "deeptutor.services.settings.starter_settings",
    ):
        assert importlib.util.find_spec(module) is None, module


def test_starter_task_kind_is_retired() -> None:
    from deeptutor.services.model_selection.tasks import TASK_KINDS, TaskKind

    assert not hasattr(TaskKind, "CHAT_STARTERS")
    assert not any(spec.kind == "chat_starters" for spec in TASK_KINDS)


def test_starter_routes_are_not_registered() -> None:
    from deeptutor.api.routers import dashboard, settings

    dashboard_paths = {getattr(route, "path", "") for route in dashboard.router.routes}
    settings_paths = {getattr(route, "path", "") for route in settings.router.routes}

    assert "/suggestions" not in dashboard_paths
    assert "/suggestions/refresh" not in dashboard_paths
    assert "/chat-starters" not in settings_paths


def test_page_customization_has_no_starter_prompts() -> None:
    from deeptutor.services.settings.page_customization import ChatPageCustomization

    assert "starters" not in ChatPageCustomization.model_fields


@pytest.mark.asyncio
async def test_legacy_starter_customization_is_dropped_on_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from deeptutor.api.routers import settings

    path = tmp_path / "interface.json"
    path.write_text(
        json.dumps(
            {
                "theme": "dark",
                "page_customization": {
                    "chat": {
                        "hidden_modes": ["deep_research"],
                        "controls": {"voice": False},
                        "starters": {
                            "explain": [{"label": "Old title", "prompt": "Old prompt"}]
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "_settings_file", lambda: path)

    value = await settings.get_page_customization()

    assert value["chat"]["hidden_modes"] == ["deep_research"]
    assert value["chat"]["controls"]["voice"] is False
    assert "starters" not in value["chat"]
