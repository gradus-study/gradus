# Modified by the Gradus project, 2026.
"""The model list that the server asks a provider for, with the provider answering over HTTP."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.no_account

ROUTE = "/api/settings/fetch-models"


def test_provider_models_become_menu_entries(admin, provider_network):
    provider_network.models = ["gpt-4o", "gpt-4o-mini"]

    response = admin.post(
        ROUTE,
        json={"binding": "OpenAI", "base_url": "http://api.example.com/v1", "api_key": "sk-x"},
    )

    assert response.json() == {
        "models": [
            {"id": "gpt-4o", "name": "gpt-4o"},
            {"id": "gpt-4o-mini", "name": "gpt-4o-mini"},
        ]
    }
    [request] = provider_network.requests
    assert request["url"] == "http://api.example.com/v1/models"
    assert request["authorization"] == "Bearer sk-x"


def test_provider_name_decides_how_the_key_is_sent(admin, provider_network):
    admin.post(
        ROUTE,
        json={"binding": "Anthropic", "base_url": "http://api.example.com/v1", "api_key": "sk-x"},
    )

    [request] = provider_network.requests
    assert request["x-api-key"] == "sk-x"
    assert request["authorization"] is None


@pytest.mark.parametrize(
    ("profile_id", "authorization"),
    [("llm-profile", "Bearer old-llm-key"), ("unknown-profile", None)],
)
def test_masked_key_is_replaced_by_the_stored_one(
    admin, catalog_file, provider_network, profile_id, authorization
):
    provider_network.models = ["gpt-4o-mini"]

    response = admin.post(
        ROUTE,
        json={
            "binding": "openai",
            "base_url": "http://old-llm.example/v1",
            "api_key": "***",
            "profile_id": profile_id,
        },
    )

    assert response.json() == {"models": [{"id": "gpt-4o-mini", "name": "gpt-4o-mini"}]}
    [request] = provider_network.requests
    assert request["url"] == "http://old-llm.example/v1/models"
    assert request["authorization"] == authorization


def test_blank_address_is_refused_before_any_request(admin, provider_network):
    response = admin.post(ROUTE, json={"base_url": "   "})

    assert response.status_code == 400
    assert response.json() == {"detail": "base_url is required for this provider."}
    assert provider_network.requests == []


def test_malformed_address_is_reported_as_a_provider_failure(admin, provider_network):
    response = admin.post(ROUTE, json={"binding": "custom", "base_url": "http://[broken/v1"})

    assert response.status_code == 502
    assert response.json() == {"detail": "Provider request failed: Invalid IPv6 URL"}


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Failures of the provider are dropped, so the page shows an empty list instead.",
)
@pytest.mark.parametrize("status", [401, 500])
def test_provider_that_refuses_is_reported_as_a_provider_failure(admin, provider_network, status):
    provider_network.status = status

    response = admin.post(ROUTE, json={"binding": "custom", "base_url": "http://x.example/v1"})

    assert response.status_code == 502
