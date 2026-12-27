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


@pytest.mark.parametrize(
    ("provider", "label", "base_url"),
    [
        ("atlascloud", "Atlas Cloud", "https://api.atlascloud.ai/v1"),
        ("unifically", "Unifically", "https://api.unifically.com/v1"),
        ("cheaperinference", "Cheaper Inference", "https://api.cheaperinference.com/v1"),
        ("api_route", "API Route", "https://global.api-route.com/v1"),
        ("requesty", "Requesty", "https://router.requesty.ai/v1"),
        ("futureinfra", "FutureInfra", "https://futureinfra.ai/v1/ai"),
        ("y_api", "Y-API", "https://api.y-api.bestvirtualgoods.com/v1"),
        ("onomeo", "onomeo", "https://onomeo.com/v1"),
        ("runcrate", "Runcrate", "https://api.runcrate.ai/v1"),
        ("llmtr", "LLMTR", "https://llmtr.com/v1"),
        ("novita", "Novita AI", "https://api.novita.ai/openai"),
        ("edenai", "Eden AI", "https://api.edenai.run/v3"),
        ("opper", "Opper", "https://api.opper.ai/v3/compat"),
        ("cloudgpu", "CloudGPU", "https://cloudgpu.app/v1"),
    ],
)
def test_language_model_provider_fills_in_its_address(providers, provider, label, base_url):
    choice = providers["llm"][provider]

    assert (choice["label"], choice["base_url"]) == (label, base_url)


@pytest.mark.parametrize(
    ("provider", "base_url"),
    [
        ("openrouter", "https://openrouter.ai/api/v1/embeddings"),
        ("ollama", "http://localhost:11434/api/embed"),
        ("openai", "https://api.openai.com/v1/embeddings"),
    ],
)
def test_embedding_provider_fills_in_the_complete_request_address(providers, provider, base_url):
    assert providers["embedding"][provider]["base_url"] == base_url


def test_retired_embedding_provider_cannot_be_picked(providers):
    assert "openai" in providers["embedding"]
    assert "custom_openai_sdk" not in providers["embedding"]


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
    [("custom", True), ("openai", True), ("azure_openai", False), ("custom_anthropic", False)],
)
def test_only_some_providers_offer_a_choice_of_protocol(providers, provider, selectable):
    assert providers["llm"][provider]["supports_wire_api_selection"] is selectable


def test_provider_with_an_api_key_says_so(providers):
    assert providers["llm"]["openai"]["auth_mode"] == "api_key"
