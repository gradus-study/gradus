"""Copilot subscription settings accept owner-private OAuth credentials."""

from deeptutor.api.routers import settings


def test_copilot_registry_and_probe_accept_empty_api_key():
    from deeptutor.services.llm.config import LLMConfig
    from deeptutor.services.provider_registry import find_by_name

    spec = find_by_name("github_copilot")
    assert spec.is_oauth
    assert spec.auth_mode == "oauth"
    choices = settings._provider_choices()["llm"]
    assert next(row for row in choices if row["value"] == spec.name)["auth_mode"] == "oauth"
    config = LLMConfig(
        model="github-copilot/gpt-live",
        binding=spec.name,
        provider_name=spec.name,
        provider_mode=spec.mode,
        api_key="",
        base_url="",
    )
    assert config.get_api_key() == ""
