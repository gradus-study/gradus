# Modified by the Gradus project, 2026.
"""Tests for model runtime resolution and separate search providers."""

from __future__ import annotations

import pytest

from deeptutor.services.config.provider_runtime import (
    SEARCH_PROVIDERS,
    resolve_embedding_runtime_config,
    resolve_llm_runtime_config,
    resolve_search_runtime_config,
    search_fallback_candidates,
    search_missing_credential,
    search_provider_credentials,
)


def _search_profile(provider: str, **overrides) -> dict:
    return {
        "id": f"search-{provider}",
        "name": provider,
        "provider": provider,
        "base_url": "",
        "api_key": "",
        "proxy": "",
        "models": [],
        **overrides,
    }


def _catalog(binding: str = "custom", **fields) -> dict:
    profile = {
        "id": "llm-profile",
        "name": "Custom",
        "binding": binding,
        "base_url": "http://127.0.0.1:8765/v1",
        "api_key": "test-key",
        "extra_headers": {"X-Test": "configured"},
        "models": [{"id": "llm-model", "model": "test-model", **fields}],
    }
    search = _search_profile("brave", api_key="search-key")
    return {
        "services": {
            "llm": {
                "active_profile_id": profile["id"],
                "active_model_id": "llm-model",
                "profiles": [profile],
            },
            "task": {"profiles": []},
            "embedding": {"profiles": []},
            "search": {"active_profile_id": search["id"], "profiles": [search]},
        }
    }


def test_custom_llm_runtime_preserves_endpoint_credentials_and_capabilities() -> None:
    resolved = resolve_llm_runtime_config(catalog=_catalog(context_window=8192))

    assert resolved.provider_name == "custom"
    assert resolved.binding == "custom"
    assert resolved.base_url == "http://127.0.0.1:8765/v1"
    assert resolved.api_key == "test-key"
    assert resolved.extra_headers == {"X-Test": "configured"}
    assert resolved.context_window == 8192
    assert resolved.api_format == "auto"


@pytest.mark.parametrize("provider_field", ["missing", "empty"])
def test_llm_profile_without_provider_reads_as_custom(provider_field: str) -> None:
    catalog = _catalog()
    profile = catalog["services"]["llm"]["profiles"][0]
    if provider_field == "missing":
        profile.pop("binding")
    else:
        profile["binding"] = ""

    resolved = resolve_llm_runtime_config(catalog=catalog)

    assert resolved.provider_name == "custom"
    assert resolved.binding == "custom"


@pytest.mark.parametrize("binding", ["openai", "anthropic", "openrouter", "ollama", "made-up"])
def test_unknown_llm_provider_names_the_rejected_value(binding: str) -> None:
    with pytest.raises(ValueError, match=rf"LLM model provider '{binding}'"):
        resolve_llm_runtime_config(catalog=_catalog(binding=binding))


def test_an_inactive_profile_with_a_retired_provider_is_refused_too() -> None:
    catalog = _catalog()
    catalog["services"]["llm"]["profiles"].append(
        {"id": "old", "binding": "openai", "models": [{"id": "old-model", "model": "gpt"}]}
    )

    with pytest.raises(ValueError, match="LLM model provider 'openai'"):
        resolve_llm_runtime_config(catalog=catalog)


def _embedding_profile(profile_id: str, binding: str) -> dict:
    return {
        "id": profile_id,
        "binding": binding,
        "base_url": "http://127.0.0.1:8765/v1/embeddings",
        "api_key": "test-key",
        "models": [{"id": f"{profile_id}-model", "model": "embed", "dimension": 8}],
    }


def test_an_inactive_embedding_profile_with_a_retired_provider_is_refused() -> None:
    catalog = _catalog()
    catalog["services"]["embedding"] = {
        "active_profile_id": "embed",
        "active_model_id": "embed-model",
        "profiles": [_embedding_profile("embed", "custom"), _embedding_profile("old", "jina")],
    }

    with pytest.raises(ValueError, match="embedding model provider 'jina'"):
        resolve_embedding_runtime_config(catalog=catalog)


def test_search_missing_key_is_not_configured() -> None:
    catalog = _catalog()
    catalog["services"]["search"]["profiles"] = [_search_profile("brave")]
    resolved = resolve_search_runtime_config(catalog=catalog)
    assert resolved.provider == "brave"
    assert resolved.status == "missing_credentials"
    assert resolved.missing_credentials is True


def test_search_none_disables_runtime_provider() -> None:
    catalog = _catalog()
    catalog["services"]["search"]["profiles"] = [_search_profile("none")]
    catalog["services"]["search"]["active_profile_id"] = "search-none"
    resolved = resolve_search_runtime_config(catalog=catalog)
    assert resolved.provider == "none"
    assert resolved.status == "ok"


def test_search_unknown_provider_is_unsupported() -> None:
    catalog = _catalog()
    catalog["services"]["search"]["profiles"] = [
        _search_profile("unknown-search-engine", api_key="k")
    ]
    catalog["services"]["search"]["active_profile_id"] = "search-unknown-search-engine"
    resolved = resolve_search_runtime_config(catalog=catalog)
    assert resolved.unsupported_provider is True
    assert resolved.status == "unsupported"
    assert resolved.provider == "unknown-search-engine"


@pytest.mark.parametrize(
    ("provider", "base_url", "expected"),
    [
        ("brave", "", "api_key"),
        ("searxng", "", "base_url"),
        ("searxng", "https://searx.test", None),
    ],
)
def test_search_missing_credential_names_required_field(provider, base_url, expected) -> None:
    assert search_missing_credential(provider, "", base_url) == expected


def test_search_credentials_and_fallback_candidates_use_matching_profiles() -> None:
    catalog = _catalog()
    catalog["services"]["search"]["profiles"] = [
        _search_profile("brave", api_key="brave-key"),
        _search_profile("tavily", api_key="tavily-key"),
        _search_profile("serper"),
        _search_profile("none"),
    ]
    assert search_provider_credentials("brave", catalog=catalog) == ("brave-key", "")
    assert search_provider_credentials("tavily", catalog=catalog) == ("tavily-key", "")
    assert search_provider_credentials("serper", catalog=catalog) == ("", "")
    assert search_fallback_candidates("brave", catalog=catalog) == ["tavily"]


def test_every_search_provider_has_a_registered_implementation() -> None:
    from deeptutor.services.search.providers import list_providers

    assert set(list_providers()) == {name for name in SEARCH_PROVIDERS if name != "none"}


def test_catalog_default_fallback_is_not_model_capacity() -> None:
    catalog = _catalog(context_window=16384, context_window_source="default")
    assert resolve_llm_runtime_config(catalog=catalog).context_window is None
