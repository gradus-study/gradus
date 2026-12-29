# Modified by the Gradus project, 2026.
"""Tests for custom embedding runtime resolution."""

from __future__ import annotations

import pytest

from deeptutor.services.config.provider_runtime import resolve_embedding_runtime_config
from deeptutor.services.embedding.config import get_embedding_config


def _catalog(*, binding: str = "custom", **fields) -> dict:
    profile = {
        "id": "embedding-profile",
        "name": "Custom embeddings",
        "binding": binding,
        "base_url": "http://127.0.0.1:8765/v1/embeddings",
        "api_key": "test-key",
        "extra_headers": {"X-Test": "configured"},
        "models": [{"id": "embedding-model", "model": "test-embedding", **fields}],
    }
    return {
        "services": {
            "embedding": {
                "active_profile_id": profile["id"],
                "active_model_id": "embedding-model",
                "profiles": [profile],
            },
            "llm": {"profiles": []},
            "search": {"profiles": []},
        }
    }


def test_custom_embedding_endpoint_credentials_headers_and_dimension_resolve() -> None:
    resolved = resolve_embedding_runtime_config(catalog=_catalog(dimension="768"))

    assert resolved.provider_name == "custom"
    assert resolved.binding == "custom"
    assert resolved.effective_url == "http://127.0.0.1:8765/v1/embeddings"
    assert resolved.api_key == "test-key"
    assert resolved.extra_headers == {"X-Test": "configured"}
    assert resolved.dimension == 768
    assert get_embedding_config(catalog=_catalog()).effective_url == (
        "http://127.0.0.1:8765/v1/embeddings"
    )


@pytest.mark.parametrize("provider_field", ["missing", "empty"])
def test_embedding_profile_without_provider_reads_as_custom(provider_field: str) -> None:
    catalog = _catalog()
    profile = catalog["services"]["embedding"]["profiles"][0]
    if provider_field == "missing":
        profile.pop("binding")
    else:
        profile["binding"] = ""

    resolved = resolve_embedding_runtime_config(catalog=catalog)

    assert resolved.provider_name == "custom"
    assert resolved.binding == "custom"


@pytest.mark.parametrize("binding", ["openai", "anthropic", "openrouter", "ollama", "made-up"])
def test_unknown_embedding_provider_names_the_rejected_value(binding: str) -> None:
    with pytest.raises(ValueError, match=rf"embedding model provider '{binding}'"):
        resolve_embedding_runtime_config(catalog=_catalog(binding=binding))
