# Modified by the Gradus project, 2026.
"""Sign-in to a Codex subscription, and the catalog entry it manages."""

from __future__ import annotations

import contextlib
from copy import deepcopy
import json
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.api.routers import settings as settings_router
from deeptutor.services.codex_auth.contracts import CodexAuthError
from deeptutor.services.embedding import client as embedding_client_module
from deeptutor.services.llm import client as llm_client_module
from deeptutor.services.llm import config as llm_config_module


class _FakeCatalogService:
    def __init__(self, catalog: dict[str, Any]):
        self._catalog = deepcopy(catalog)

    def save(self, catalog: dict[str, Any]) -> dict[str, Any]:
        self._catalog = deepcopy(catalog)
        return deepcopy(self._catalog)

    def load(self) -> dict[str, Any]:
        return deepcopy(self._catalog)

    def apply(self, catalog: dict[str, Any]) -> dict[str, Any]:
        current = self.save(catalog)
        return {
            "catalog_path": "memory://model_catalog.json",
            "services": list(current["services"]),
        }


class _FakeCodexOAuthService:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def start_login(self) -> dict[str, Any]:
        self.calls.append("start")
        return {
            "operation_id": "operation-1",
            "authorize_url": "https://auth.openai.com/oauth/authorize?state=opaque",
            "expires_in": 300,
        }

    def public_status(self) -> dict[str, Any]:
        self.calls.append("status")
        return {
            "connection": "connected",
            "operation_id": None,
            "operation_state": None,
            "model_count": 1,
            "catalog_source": "live",
            "catalog_fetched_at": 1_000,
            "active_model": "gpt-5.6-sol",
            "activated": False,
            "error_code": None,
        }

    async def cancel_login(self) -> dict[str, Any]:
        self.calls.append("cancel")
        return self.public_status()

    async def logout(self) -> dict[str, Any]:
        self.calls.append("logout")
        return self.public_status()

    async def refresh_models(self) -> dict[str, Any]:
        self.calls.append("refresh")
        return self.public_status()


def _build_catalog(
    *,
    llm_model: str,
    llm_base_url: str,
    llm_api_key: str,
    embedding_model: str,
    embedding_base_url: str,
    embedding_api_key: str,
) -> dict[str, Any]:
    return {
        "version": 1,
        "services": {
            "llm": {
                "active_profile_id": "llm-profile-default",
                "active_model_id": "llm-model-default",
                "profiles": [
                    {
                        "id": "llm-profile-default",
                        "name": "Default LLM Endpoint",
                        "binding": "openai",
                        "base_url": llm_base_url,
                        "api_key": llm_api_key,
                        "api_version": "",
                        "extra_headers": {},
                        "models": [
                            {
                                "id": "llm-model-default",
                                "name": llm_model,
                                "model": llm_model,
                            }
                        ],
                    }
                ],
            },
            "embedding": {
                "active_profile_id": "embedding-profile-default",
                "active_model_id": "embedding-model-default",
                "profiles": [
                    {
                        "id": "embedding-profile-default",
                        "name": "Default Embedding Endpoint",
                        "binding": "openai",
                        "base_url": embedding_base_url,
                        "api_key": embedding_api_key,
                        "api_version": "",
                        "extra_headers": {},
                        "models": [
                            {
                                "id": "embedding-model-default",
                                "name": embedding_model,
                                "model": embedding_model,
                                "dimension": "1536",
                            }
                        ],
                    }
                ],
            },
            "search": {
                "active_profile_id": None,
                "profiles": [],
            },
        },
    }


def _managed_codex_profile(
    supported: list[str],
    reasoning_effort: str | None = None,
    *,
    account_binding: str | None = "account-binding",
) -> dict[str, Any]:
    model = {
        "id": "llm-model-openai-codex-sol",
        "name": "GPT 5.6 Sol",
        "model": "gpt-5.6-sol",
        "context_window": "128000",
        "context_window_source": "metadata",
        "codex_supported_reasoning_levels": supported,
    }
    if reasoning_effort is not None:
        model["reasoning_effort"] = reasoning_effort
    profile = {
        "id": "llm-profile-openai-codex-managed",
        "name": "OpenAI Codex",
        "binding": "openai_codex",
        "base_url": "https://chatgpt.com/backend-api",
        "api_key": "",
        "managed_by": "openai_codex_oauth",
        "read_only": True,
        "models": [model],
    }
    if account_binding is not None:
        profile["codex_account_binding"] = account_binding
    return profile


@pytest.fixture(autouse=True)
def _reset_runtime_state() -> None:
    llm_config_module.clear_llm_config_cache()
    llm_client_module.reset_llm_client()
    embedding_client_module.reset_embedding_client()
    yield
    llm_config_module.clear_llm_config_cache()
    llm_client_module.reset_llm_client()
    embedding_client_module.reset_embedding_client()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("supported", "requested", "expected"),
    [
        (["medium"], "high", None),
        (["medium", "high"], "high", "high"),
        (["medium", "high"], None, None),
    ],
)
async def test_catalog_writes_preserve_current_managed_codex_metadata(
    monkeypatch: pytest.MonkeyPatch,
    supported: list[str],
    requested: str | None,
    expected: str | None,
) -> None:
    current = _build_catalog(
        llm_model="gpt-standard",
        llm_base_url="https://llm.example/v1",
        llm_api_key="llm-key",
        embedding_model="text-embedding-current",
        embedding_base_url="https://embedding.example/v1/embeddings",
        embedding_api_key="",
    )
    managed_profile = _managed_codex_profile(
        supported,
        reasoning_effort="medium" if requested is None else None,
    )
    managed_model = managed_profile["models"][0]
    current["services"]["llm"]["profiles"].append(managed_profile)
    current["services"]["llm"]["active_profile_id"] = managed_profile["id"]
    current["services"]["llm"]["active_model_id"] = managed_model["id"]
    service = _FakeCatalogService(current)
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)
    monkeypatch.setattr(settings_router, "_runtime_catalog_write", contextlib.nullcontext)

    stale_draft = deepcopy(current)
    stale_draft["services"]["embedding"]["profiles"][0]["name"] = "Unsaved edit"
    stale_model = stale_draft["services"]["llm"]["profiles"][1]["models"][0]
    stale_model["context_window"] = "272000"
    stale_model["codex_supported_reasoning_levels"] = ["medium", "high", "xhigh"]
    if requested is not None:
        stale_model["reasoning_effort"] = requested
    else:
        stale_model.pop("reasoning_effort", None)
    payload = settings_router.CatalogPayload(catalog=stale_draft)

    await settings_router.update_catalog(payload)

    stored = service.load()
    stored_model = stored["services"]["llm"]["profiles"][1]["models"][0]
    assert stored_model["context_window"] == "128000"
    assert stored_model["codex_supported_reasoning_levels"] == supported
    assert stored_model.get("reasoning_effort") == expected
    assert stored["services"]["embedding"]["profiles"][0]["name"] == "Unsaved edit"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("current_binding", "proposed_binding"),
    [
        ("account-b-binding", "account-a-binding"),
        (None, None),
    ],
)
async def test_catalog_write_rejects_unbound_or_cross_account_codex_reasoning_changes(
    monkeypatch: pytest.MonkeyPatch,
    current_binding: str | None,
    proposed_binding: str | None,
) -> None:
    current = _build_catalog(
        llm_model="gpt-standard",
        llm_base_url="https://llm.example/v1",
        llm_api_key="llm-key",
        embedding_model="text-embedding-current",
        embedding_base_url="https://embedding.example/v1/embeddings",
        embedding_api_key="",
    )
    current_profile = _managed_codex_profile(
        ["medium", "high"],
        reasoning_effort="medium",
        account_binding=current_binding,
    )
    current["services"]["llm"]["profiles"].append(current_profile)
    service = _FakeCatalogService(current)
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)
    monkeypatch.setattr(settings_router, "_runtime_catalog_write", contextlib.nullcontext)

    stale_draft = deepcopy(current)
    stale_profile = stale_draft["services"]["llm"]["profiles"][1]
    if proposed_binding is None:
        stale_profile.pop("codex_account_binding", None)
    else:
        stale_profile["codex_account_binding"] = proposed_binding
    stale_profile["models"][0]["reasoning_effort"] = "high"
    payload = settings_router.CatalogPayload(catalog=stale_draft)

    await settings_router.update_catalog(payload)

    stored_profile = service.load()["services"]["llm"]["profiles"][1]
    assert stored_profile.get("codex_account_binding") == current_binding
    assert stored_profile["models"][0]["reasoning_effort"] == "medium"


@pytest.mark.asyncio
@pytest.mark.parametrize("current_has_managed", [True, False])
async def test_catalog_write_uses_current_managed_codex_profile_presence(
    monkeypatch: pytest.MonkeyPatch,
    current_has_managed: bool,
) -> None:
    base = _build_catalog(
        llm_model="gpt-standard",
        llm_base_url="https://llm.example/v1",
        llm_api_key="llm-key",
        embedding_model="text-embedding-current",
        embedding_base_url="https://embedding.example/v1/embeddings",
        embedding_api_key="",
    )
    current = deepcopy(base)
    stale_draft = deepcopy(base)
    managed_profile = _managed_codex_profile(["medium", "high"])
    if current_has_managed:
        current["services"]["llm"]["profiles"].append(managed_profile)
    else:
        stale_draft["services"]["llm"]["profiles"].append(managed_profile)
    service = _FakeCatalogService(current)
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)
    monkeypatch.setattr(settings_router, "_runtime_catalog_write", contextlib.nullcontext)

    await settings_router.update_catalog(settings_router.CatalogPayload(catalog=stale_draft))

    managed = [
        profile
        for profile in service.load()["services"]["llm"]["profiles"]
        if profile.get("managed_by") == "openai_codex_oauth"
    ]
    assert bool(managed) is current_has_managed


@pytest.mark.asyncio
async def test_incomplete_catalog_write_preserves_the_current_managed_codex_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = _build_catalog(
        llm_model="gpt-standard",
        llm_base_url="https://llm.example/v1",
        llm_api_key="llm-key",
        embedding_model="text-embedding-current",
        embedding_base_url="https://embedding.example/v1/embeddings",
        embedding_api_key="",
    )
    managed_profile = _managed_codex_profile(
        ["medium", "high"],
        reasoning_effort="medium",
        account_binding="current-account-binding",
    )
    current["services"]["llm"]["profiles"].append(managed_profile)
    service = _FakeCatalogService(current)
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)
    monkeypatch.setattr(settings_router, "_runtime_catalog_write", contextlib.nullcontext)
    payload = settings_router.CatalogPayload(catalog={"version": 1})

    await settings_router.update_catalog(payload)

    stored_profiles = service.load()["services"]["llm"]["profiles"]
    assert stored_profiles == [managed_profile]


def test_codex_provider_choice_is_advertised_as_oauth() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["openai_codex"] == {
        "value": "openai_codex",
        "label": "OpenAI Codex",
        "base_url": "https://chatgpt.com/backend-api",
        "auth_mode": "oauth",
        "supports_wire_api_selection": False,
        # OAuth fixes the protocol: nothing for a profile to choose.
        "api_formats": [],
        "default_api_format": "auto",
        "base_urls": {},
        "status": "supported",
    }
    # API-key providers keep the same shape, so the frontend never special-cases
    # a missing field.
    assert llm["openai"]["auth_mode"] == "api_key"


@pytest.mark.asyncio
async def test_codex_oauth_status_is_reachable_by_an_ordinary_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codex OAuth is personal, not administrative (#781).

    This route used to be administrator-gated, which left ordinary users with
    no path to Codex at all: an owner-bound profile is never grantable, so
    they could neither be given one nor sign in for themselves. Everything it
    touches — credential store, model catalog, callback route — resolves from
    owner scope, so it is the caller's own login either way. The full
    authorization contract, including the partner refusal that replaced the
    admin gate, lives in ``tests/api/test_codex_oauth_scope.py``.
    """
    fake = _FakeCodexOAuthService()
    monkeypatch.setattr(
        settings_router,
        "get_current_user",
        lambda: SimpleNamespace(id="u_alice", is_admin=False),
    )
    monkeypatch.setattr(
        settings_router,
        "get_codex_oauth_service",
        lambda: fake,
        raising=False,
    )

    assert await settings_router.get_openai_codex_oauth_status() == fake.public_status()


@pytest.mark.asyncio
async def test_codex_oauth_routes_return_only_public_service_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeCodexOAuthService()
    monkeypatch.setattr(
        settings_router,
        "get_current_user",
        lambda: SimpleNamespace(id="root", is_admin=True),
    )
    monkeypatch.setattr(
        settings_router,
        "get_codex_oauth_service",
        lambda: fake,
        raising=False,
    )

    started = await settings_router.start_openai_codex_oauth()
    status_payload = await settings_router.get_openai_codex_oauth_status()
    cancelled = await settings_router.cancel_openai_codex_oauth()
    refreshed = await settings_router.refresh_openai_codex_models()
    logged_out = await settings_router.logout_openai_codex_oauth()

    assert set(started) == {"operation_id", "authorize_url", "expires_in"}
    assert (
        "token"
        not in json.dumps([started, status_payload, cancelled, refreshed, logged_out]).lower()
    )
    assert fake.calls == [
        "start",
        "status",
        "cancel",
        "status",
        "refresh",
        "status",
        "logout",
        "status",
    ]


@pytest.mark.asyncio
async def test_codex_oauth_error_maps_to_sanitized_http_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException

    class FailingService:
        async def start_login(self) -> dict[str, Any]:
            raise CodexAuthError(
                "token_exchange_failed",
                "Codex sign-in could not be completed.",
                502,
            )

    monkeypatch.setattr(
        settings_router,
        "get_current_user",
        lambda: SimpleNamespace(id="root", is_admin=True),
    )
    monkeypatch.setattr(
        settings_router,
        "get_codex_oauth_service",
        lambda: FailingService(),
        raising=False,
    )

    with pytest.raises(HTTPException) as exc_info:
        await settings_router.start_openai_codex_oauth()

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == {
        "code": "token_exchange_failed",
        "message": "Codex sign-in could not be completed.",
    }
