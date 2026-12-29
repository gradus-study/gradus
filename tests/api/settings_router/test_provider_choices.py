# Modified by the Gradus project, 2026.
"""The model providers an administrator can pick, with the values the form fills in."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.no_account


@pytest.fixture(scope="module")
def read_once() -> dict[str, dict[str, dict]]:
    return {}


@pytest.fixture
def providers(request, read_once) -> dict[str, dict[str, dict]]:
    """The choices of each service, by the value that is stored when one is picked."""
    if not read_once:
        admin = request.getfixturevalue("admin")
        for service, items in admin.get("/api/settings").json()["providers"].items():
            read_once[service] = {item["value"]: item for item in items}
    return read_once


def test_only_custom_is_offered_for_language_and_embedding_models(providers):
    assert set(providers["llm"]) == {"custom"}
    assert set(providers["embedding"]) == {"custom"}
    assert providers["llm"]["custom"]["api_formats"] == [
        "auto",
        "openai_chat",
        "openai_responses",
        "anthropic",
    ]


@pytest.mark.parametrize(
    ("service", "default_model"), [("tts", "qwen3-tts-flash"), ("stt", "paraformer-realtime-v2")]
)
def test_dashscope_voice_provider_fills_in_address_and_model(providers, service, default_model):
    choice = providers[service]["dashscope"]

    assert choice["label"] == "Aliyun DashScope"
    assert choice["base_url"] == "https://dashscope.aliyuncs.com/api/v1"
    assert choice["default_model"] == default_model


def test_dashscope_voice_is_left_for_the_administrator_to_pick(providers):
    assert providers["tts"]["dashscope"]["default_voice"] == ""


@pytest.mark.parametrize(
    ("provider", "selectable"),
    [("custom", True)],
)
def test_only_some_providers_offer_a_choice_of_protocol(providers, provider, selectable):
    assert providers["llm"][provider]["supports_wire_api_selection"] is selectable
