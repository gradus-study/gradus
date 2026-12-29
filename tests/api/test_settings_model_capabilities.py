# Modified by the Gradus project, 2026.
"""Provider choices carry API formats; the capability-defaults endpoint."""

from __future__ import annotations

import pytest

from deeptutor.api.routers import settings as settings_router


def test_settings_offer_only_custom_model_provider_with_all_formats() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert set(llm) == {"custom"}
    assert llm["custom"]["api_formats"] == [
        "auto",
        "openai_chat",
        "openai_responses",
        "anthropic",
    ]
    assert llm["custom"]["default_api_format"] == "auto"
    assert llm["custom"]["status"] == "supported"
    # The task service is the LLM's shape.
    assert settings_router._provider_choices()["task"] is settings_router._provider_choices()[
        "llm"
    ] or (settings_router._provider_choices()["task"] == settings_router._provider_choices()["llm"])


@pytest.mark.asyncio
async def test_model_capabilities_endpoint_reports_table_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_router, "_require_settings_admin", lambda: None)

    vision = await settings_router.resolve_model_capabilities(
        settings_router.ModelCapabilitiesQuery(binding="custom", model="gpt-4o")
    )
    assert vision["defaults"] == {"tools": True, "vision": True, "json_output": True}
