# Modified by the Gradus project, 2026.
from __future__ import annotations

import contextlib
from copy import deepcopy
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from deeptutor.api.routers import settings as settings_router
from deeptutor.services.codex_auth.contracts import CodexAuthError
from deeptutor.services.config.provider_runtime import (
    ResolvedEmbeddingConfig,
    ResolvedLLMConfig,
)
from deeptutor.services.config.runtime_settings import RuntimeSettingsService
from deeptutor.services.embedding import client as embedding_client_module
from deeptutor.services.embedding import config as embedding_config_module
from deeptutor.services.llm import client as llm_client_module
from deeptutor.services.llm import config as llm_config_module
from deeptutor.services.settings import interface_settings


def test_load_ui_settings_migrates_legacy_language_to_response_language(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    settings_file = tmp_path / "interface.json"
    settings_file.write_text('{"theme": "snow", "language": "zh"}', encoding="utf-8")
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    settings = settings_router.load_ui_settings()

    assert settings["language"] == "zh"
    assert settings["response_language"] == "zh"


def test_load_ui_settings_uses_accept_language_only_when_account_is_unset(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    settings_file = tmp_path / "interface.json"
    settings_file.write_text('{"theme": "dark"}', encoding="utf-8")
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    locale_defaults = settings_router.load_ui_settings(accept_language="zh-TW")

    assert locale_defaults["theme"] == "dark"
    assert locale_defaults["language"] == "zh"
    assert locale_defaults["response_language"] == "zh"
    assert settings_router.language_preference_configured() is False

    settings_file.write_text(
        '{"language": "en", "response_language": "ja"}',
        encoding="utf-8",
    )
    saved = settings_router.load_ui_settings(accept_language="zh-TW")

    assert saved["language"] == "en"
    assert saved["response_language"] == "ja"
    assert settings_router.language_preference_configured() is True


def test_both_readers_of_interface_json_agree_on_a_legacy_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """The router and the service must read the same file the same way.

    ``interface.json`` has two readers: ``interface_settings.get_ui_settings``
    (used by the turn path) and the router's ``load_ui_settings`` (which layers
    the API's superset of defaults on top). They resolve the language pair
    through one shared helper precisely so a legacy file can't mean different
    things depending on which one asked.
    """
    from deeptutor.services.settings import interface_settings

    settings_file = tmp_path / "interface.json"
    settings_file.write_text('{"theme": "dark", "language": "zh"}', encoding="utf-8")
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    monkeypatch.setattr(interface_settings, "_interface_settings_file", lambda: settings_file)

    from_router = settings_router.load_ui_settings()
    from_service = interface_settings.get_ui_settings()

    for field in ("language", "response_language"):
        assert from_router[field] == from_service[field] == "zh"


@pytest.mark.asyncio
async def test_ui_languages_are_persisted_independently(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    response = await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(theme="snow", language="en", response_language="zh")
    )

    assert response["language"] == "en"
    assert response["response_language"] == "zh"


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "zh", "ja"])
async def test_ui_settings_persist_supported_languages_independently(
    monkeypatch: pytest.MonkeyPatch, tmp_path, language: str
) -> None:
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    response = await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(theme="snow", language=language, response_language="en")
    )

    assert response["language"] == language
    assert response["response_language"] == "en"
    persisted = settings_router.load_ui_settings()
    assert persisted["language"] == language
    assert persisted["response_language"] == "en"
    assert (await settings_router.get_ui_settings())["language"] == language
    assert settings_router.LanguageUpdate(language=language).language == language


def test_ui_settings_update_rejects_unsupported_language() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        settings_router.UISettingsUpdate(language="xx")
    with pytest.raises(ValidationError):
        settings_router.UISettingsUpdate(response_language="xx")


@pytest.mark.asyncio
async def test_ui_accepts_extended_response_languages(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    response = await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(language="en", response_language="ja")
    )
    assert response["response_language"] == "ja"

    response = await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(response_language="pt")
    )
    assert response["response_language"] == "pt"

    response = await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(response_language="ms")
    )
    assert response["response_language"] == "ms"
    assert settings_router.load_ui_settings()["response_language"] == "ms"

    response = await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(response_language="vi")
    )
    assert response["response_language"] == "vi"
    assert settings_router.load_ui_settings()["response_language"] == "vi"


@pytest.mark.asyncio
async def test_changing_ui_language_to_chinese_keeps_an_existing_response_preference(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(language="en", response_language="ja")
    )
    response = await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(language="zh")
    )

    assert response["language"] == "zh"
    assert response["response_language"] == "ja"

    response = await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(response_language="zh")
    )
    assert response["language"] == "zh"
    assert response["response_language"] == "zh"

    response = await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(language="en")
    )
    assert response["language"] == "en"
    assert response["response_language"] == "zh"


class _FakeEmbeddingAdapter:
    def __init__(self, config: dict[str, Any]):
        self.config = config

    async def embed(self, request):
        return type("EmbeddingResponse", (), {"embeddings": [[] for _ in request.texts]})()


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


def _patch_runtime(
    monkeypatch: pytest.MonkeyPatch,
    service: _FakeCatalogService,
) -> None:
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)
    monkeypatch.setattr(
        embedding_client_module,
        "_resolve_adapter_class",
        lambda _binding: _FakeEmbeddingAdapter,
    )

    def _resolve_llm_runtime_config() -> ResolvedLLMConfig:
        catalog = service.load()
        profile = catalog["services"]["llm"]["profiles"][0]
        model = profile["models"][0]
        return ResolvedLLMConfig(
            model=model["model"],
            provider_name=profile["binding"],
            provider_mode="standard",
            binding_hint=profile["binding"],
            binding=profile["binding"],
            api_key=profile["api_key"],
            base_url=profile["base_url"],
            effective_url=profile["base_url"],
            api_version=None,
            extra_headers={},
            reasoning_effort=None,
        )

    def _resolve_embedding_runtime_config() -> ResolvedEmbeddingConfig:
        catalog = service.load()
        profile = catalog["services"]["embedding"]["profiles"][0]
        model = profile["models"][0]
        return ResolvedEmbeddingConfig(
            model=model["model"],
            provider_name=profile["binding"],
            provider_mode="standard",
            binding_hint=profile["binding"],
            binding=profile["binding"],
            api_key=profile["api_key"],
            base_url=profile["base_url"],
            effective_url=profile["base_url"],
            api_version=None,
            extra_headers={},
            dimension=int(model["dimension"]),
            request_timeout=60,
            batch_size=10,
        )

    monkeypatch.setattr(
        llm_config_module,
        "resolve_llm_runtime_config",
        _resolve_llm_runtime_config,
    )
    monkeypatch.setattr(
        embedding_config_module,
        "resolve_embedding_runtime_config",
        _resolve_embedding_runtime_config,
    )


@pytest.mark.asyncio
async def test_network_settings_roundtrip_normalizes_cors_origins(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    service.save_system({"backend_port": 8001, "frontend_port": 3782})
    service.save_auth({"enabled": True, "cookie_secure": True})
    monkeypatch.setattr(settings_router, "get_runtime_settings_service", lambda: service)

    payload = settings_router.NetworkSettingsUpdate(
        backend_port=8101,
        frontend_port=3882,
        public_api_base="https://api.example.com/deeptutor",
        cors_origins=["app.example.com; https://learn.example.com/path"],
    )

    response = await settings_router.update_network_settings(payload)

    assert response["settings"]["backend_port"] == 8101
    assert response["settings"]["public_api_base"] == "https://api.example.com/deeptutor"
    assert response["settings"]["cors_origins"] == [
        "http://app.example.com",
        "https://learn.example.com",
    ]
    assert response["effective"]["cors_mode"] == "explicit"
    assert response["auth"]["cross_site_cookie_ready"] is True


@pytest.mark.asyncio
async def test_chat_attachment_settings_roundtrip(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    service.save_system({"backend_port": 8001, "frontend_port": 3782})
    monkeypatch.setattr(settings_router, "get_runtime_settings_service", lambda: service)

    initial = await settings_router.get_chat_attachment_settings()
    assert initial["settings"]["max_file_mb"] == 80
    assert initial["settings"]["max_total_mb"] == 100
    assert initial["effective"]["max_file_bytes"] == 80 * 1024 * 1024
    assert initial["effective"]["max_total_bytes"] == 100 * 1024 * 1024

    payload = settings_router.ChatAttachmentSettingsUpdate(
        max_file_mb=100,
        max_total_mb=200,
        max_chars_per_doc=400_000,
        max_chars_total=300_000,
    )
    response = await settings_router.update_chat_attachment_settings(payload)

    assert response["settings"]["max_file_mb"] == 100
    assert response["settings"]["max_total_mb"] == 200
    assert response["effective"]["max_total_bytes"] == 200 * 1024 * 1024
    # Other system.json keys survive the partial update.
    stored = service.load_system(include_process_overrides=False)
    assert stored["backend_port"] == 8001
    assert stored["chat_attachment_max_chars_per_doc"] == 400_000


def test_embedding_provider_choices_use_full_endpoint_urls() -> None:
    embedding = {item["value"]: item for item in settings_router._provider_choices()["embedding"]}

    assert embedding["openrouter"]["base_url"] == "https://openrouter.ai/api/v1/embeddings"
    assert embedding["ollama"]["base_url"] == "http://localhost:11434/api/embed"
    assert embedding["openai"]["base_url"] == "https://api.openai.com/v1/embeddings"
    assert "custom_openai_sdk" not in embedding


def test_voice_provider_choices_include_dashscope() -> None:
    choices = settings_router._provider_choices()
    services = ("tts", "stt")
    dashscope = {
        service: {item["value"]: item for item in choices[service]}["dashscope"]
        for service in services
    }

    assert set(dashscope) == set(services)
    assert all(item["label"] == "Aliyun DashScope" for item in dashscope.values())
    assert all(
        item["base_url"] == "https://dashscope.aliyuncs.com/api/v1" for item in dashscope.values()
    )
    assert dashscope["tts"]["default_model"] == "qwen3-tts-flash"
    # Voice IDs are selected explicitly from provider discovery or entered by the user.
    assert dashscope["tts"]["default_voice"] == ""
    assert dashscope["stt"]["default_model"] == "paraformer-realtime-v2"


def test_llm_provider_choices_include_atlascloud() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["atlascloud"]["label"] == "Atlas Cloud"
    assert llm["atlascloud"]["base_url"] == "https://api.atlascloud.ai/v1"


def test_llm_provider_choices_include_unifically() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["unifically"]["label"] == "Unifically"
    assert llm["unifically"]["base_url"] == "https://api.unifically.com/v1"


def test_llm_provider_choices_include_cheaperinference() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["cheaperinference"]["label"] == "Cheaper Inference"
    assert llm["cheaperinference"]["base_url"] == "https://api.cheaperinference.com/v1"


def test_llm_provider_choices_include_api_route() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["api_route"]["label"] == "API Route"
    assert llm["api_route"]["base_url"] == "https://global.api-route.com/v1"


def test_llm_provider_choices_include_requesty() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["requesty"]["label"] == "Requesty"
    assert llm["requesty"]["base_url"] == "https://router.requesty.ai/v1"


def test_llm_provider_choices_include_futureinfra() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["futureinfra"]["label"] == "FutureInfra"
    assert llm["futureinfra"]["base_url"] == "https://futureinfra.ai/v1/ai"


def test_llm_provider_choices_include_y_api() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["y_api"]["label"] == "Y-API"
    assert llm["y_api"]["base_url"] == "https://api.y-api.bestvirtualgoods.com/v1"


def test_llm_provider_choices_include_onomeo() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["onomeo"]["label"] == "onomeo"
    assert llm["onomeo"]["base_url"] == "https://onomeo.com/v1"


def test_llm_provider_choices_include_runcrate() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["runcrate"]["label"] == "Runcrate"
    assert llm["runcrate"]["base_url"] == "https://api.runcrate.ai/v1"


def test_llm_provider_choices_include_llmtr() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["llmtr"]["label"] == "LLMTR"
    assert llm["llmtr"]["base_url"] == "https://llmtr.com/v1"


def test_llm_provider_choices_include_novita() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["novita"]["label"] == "Novita AI"
    assert llm["novita"]["base_url"] == "https://api.novita.ai/openai"


def test_llm_provider_choices_include_edenai() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["edenai"]["label"] == "Eden AI"
    assert llm["edenai"]["base_url"] == "https://api.edenai.run/v3"


@pytest.mark.asyncio
async def test_get_llm_options_returns_redacted_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = _build_catalog(
        llm_model="gpt-4o-mini",
        llm_base_url="https://llm.example/v1",
        llm_api_key="secret-key",
        embedding_model="text-embedding-3-small",
        embedding_base_url="https://emb.example/v1/embeddings",
        embedding_api_key="emb-key",
    )
    # A catalog declaration must win over the provider table: gpt-4o-mini is
    # vision-capable by default, so only a declared False can reach the API.
    catalog["services"]["llm"]["profiles"][0]["models"][0]["capabilities"] = {"vision": False}
    service = _FakeCatalogService(catalog)
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)

    response = await settings_router.get_llm_options()

    assert response["active"] == {
        "profile_id": "llm-profile-default",
        "model_id": "llm-model-default",
    }
    assert response["options"][0]["model"] == "gpt-4o-mini"
    # The Document Parsing model dropdown filters on this field (#2037).
    assert response["options"][0]["supports_vision"] is False
    assert "api_key" not in response["options"][0]
    assert "base_url" not in response["options"][0]


@pytest.mark.asyncio
async def test_get_settings_never_returns_catalog_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = _build_catalog(
        llm_model="gpt-4o-mini",
        llm_base_url="https://llm.example/v1",
        llm_api_key="secret-key",
        embedding_model="text-embedding-3-small",
        embedding_base_url="https://emb.example/v1/embeddings",
        embedding_api_key="emb-key",
    )
    catalog["services"]["llm"]["profiles"][0]["extra_headers"] = {"Authorization": "Bearer secret"}
    service = _FakeCatalogService(catalog)
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)

    response = await settings_router.get_settings()

    llm_profile = response["catalog"]["services"]["llm"]["profiles"][0]
    embedding_profile = response["catalog"]["services"]["embedding"]["profiles"][0]
    assert llm_profile["api_key"] == settings_router.CATALOG_SECRET_MASK
    assert llm_profile["extra_headers"]["Authorization"] == settings_router.CATALOG_SECRET_MASK
    assert embedding_profile["api_key"] == settings_router.CATALOG_SECRET_MASK
    assert "secret-key" not in json.dumps(response)
    assert "emb-key" not in json.dumps(response)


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
async def test_update_catalog_invalidates_runtime_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    initial_catalog = _build_catalog(
        llm_model="gpt-old",
        llm_base_url="https://old-llm.example/v1",
        llm_api_key="old-llm-key",
        embedding_model="text-embedding-old",
        embedding_base_url="https://old-embedding.example/v1/embeddings",
        embedding_api_key="old-embedding-key",
    )
    updated_catalog = _build_catalog(
        llm_model="gpt-new",
        llm_base_url="https://new-llm.example/v1",
        llm_api_key="new-llm-key",
        embedding_model="text-embedding-new",
        embedding_base_url="https://new-embedding.example/v1/embeddings",
        embedding_api_key="new-embedding-key",
    )
    service = _FakeCatalogService(initial_catalog)
    _patch_runtime(monkeypatch, service)

    old_llm_config = llm_config_module.get_llm_config()
    old_llm_client = llm_client_module.get_llm_client()
    old_embedding_client = embedding_client_module.get_embedding_client()

    response = await settings_router.update_catalog(
        settings_router.CatalogPayload(catalog=updated_catalog)
    )

    new_llm_config = llm_config_module.get_llm_config()
    new_llm_client = llm_client_module.get_llm_client()
    new_embedding_client = embedding_client_module.get_embedding_client()

    assert response == {"catalog": settings_router.redact_catalog_secrets(updated_catalog)}
    assert service.load() == updated_catalog
    assert old_llm_config.model == "gpt-old"
    assert new_llm_config.model == "gpt-new"
    assert new_llm_config.base_url == "https://new-llm.example/v1"
    assert new_llm_config is not old_llm_config
    assert new_llm_client is not old_llm_client
    assert new_llm_client.config.model == "gpt-new"
    assert new_embedding_client is not old_embedding_client
    assert new_embedding_client.config.model == "text-embedding-new"
    assert new_embedding_client.config.base_url == "https://new-embedding.example/v1/embeddings"


def test_denied_catalog_replace_retains_runtime(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1984: a denied atomic save returns useful HTTP feedback without losing edits."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.services.config import model_catalog

    service = model_catalog.ModelCatalogService(tmp_path / "model_catalog.json")
    current = service.save(
        _build_catalog(
            llm_model="gpt-test",
            llm_base_url="https://llm.example/v1",
            llm_api_key="test-key",
            embedding_model="embedding-test",
            embedding_base_url="https://embedding.example/v1",
            embedding_api_key="test-key",
        )
    )
    proposed = deepcopy(current)
    proposed["services"]["llm"]["profiles"][0]["name"] = "Unapplied change"
    saved_bytes = service.path.read_bytes()
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)
    monkeypatch.setattr(settings_router, "_require_settings_admin", lambda: None)
    resets = []
    monkeypatch.setattr(llm_client_module, "reset_llm_client", lambda: resets.append("llm"))
    monkeypatch.setattr(
        embedding_client_module, "reset_embedding_client", lambda: resets.append("embedding")
    )
    original_replace = model_catalog.os.replace

    def denied_replace(source, target):
        if target == service.path:
            raise PermissionError(13, "Access denied: private diagnostic", str(target))
        return original_replace(source, target)

    monkeypatch.setattr(model_catalog.os, "replace", denied_replace)
    app = FastAPI()
    app.include_router(settings_router.router, prefix="/api/settings")
    client = TestClient(app, raise_server_exceptions=False)
    response = client.put("/api/settings/catalog", json={"catalog": proposed})

    assert response.status_code == 503
    assert "service account" in response.json()["detail"]
    assert "private diagnostic" not in response.text
    assert str(tmp_path) not in response.text
    assert service.path.read_bytes() == saved_bytes
    assert resets == []
    assert not list(tmp_path.glob(".model_catalog.json.*.tmp"))

    # Retrying after the external denial is removed succeeds.
    monkeypatch.setattr(model_catalog.os, "replace", original_replace)
    assert client.put("/api/settings/catalog", json={"catalog": proposed}).status_code == 200
    assert service.load()["services"]["llm"]["profiles"][0]["name"] == "Unapplied change"
    assert resets == ["llm", "embedding"]


@pytest.mark.asyncio
async def test_re_saving_an_unchanged_catalog_keeps_the_runtime_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``PUT /catalog`` with the stored catalog skips the reset too."""
    catalog = _build_catalog(
        llm_model="gpt-put",
        llm_base_url="https://put-llm.example/v1",
        llm_api_key="put-llm-key",
        embedding_model="text-embedding-put",
        embedding_base_url="https://put-embedding.example/v1/embeddings",
        embedding_api_key="put-embedding-key",
    )
    service = _FakeCatalogService(catalog)
    _patch_runtime(monkeypatch, service)

    old_llm_client = llm_client_module.get_llm_client()
    old_embedding_client = embedding_client_module.get_embedding_client()

    response = await settings_router.update_catalog(settings_router.CatalogPayload(catalog=catalog))

    assert response == {"catalog": settings_router.redact_catalog_secrets(catalog)}
    assert llm_client_module.get_llm_client() is old_llm_client
    assert embedding_client_module.get_embedding_client() is old_embedding_client


@pytest.mark.asyncio
async def test_finishing_the_tour_without_edits_keeps_the_runtime_clients(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """The tour is the cold start #1421 described, and it applies on exit.

    Completing it with nothing changed used to reset the shared clients while
    the learner's first message was already in flight.
    """
    catalog = _build_catalog(
        llm_model="gpt-tour",
        llm_base_url="https://tour-llm.example/v1",
        llm_api_key="tour-llm-key",
        embedding_model="text-embedding-tour",
        embedding_base_url="https://tour-embedding.example/v1/embeddings",
        embedding_api_key="tour-embedding-key",
    )
    service = _FakeCatalogService(catalog)
    _patch_runtime(monkeypatch, service)
    monkeypatch.setattr(settings_router, "_tour_cache_file", lambda: tmp_path / "tour.json")

    old_llm_client = llm_client_module.get_llm_client()
    old_embedding_client = embedding_client_module.get_embedding_client()

    await settings_router.complete_tour(None)

    assert llm_client_module.get_llm_client() is old_llm_client
    assert embedding_client_module.get_embedding_client() is old_embedding_client


@pytest.mark.asyncio
async def test_reapplying_one_unchanged_service_keeps_the_runtime_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Applying a single service that already holds that value resets nothing."""
    catalog = _build_catalog(
        llm_model="gpt-service",
        llm_base_url="https://service-llm.example/v1",
        llm_api_key="service-llm-key",
        embedding_model="text-embedding-service",
        embedding_base_url="https://service-embedding.example/v1/embeddings",
        embedding_api_key="service-embedding-key",
    )
    service = _FakeCatalogService(catalog)
    _patch_runtime(monkeypatch, service)

    old_llm_client = llm_client_module.get_llm_client()
    old_embedding_client = embedding_client_module.get_embedding_client()

    await settings_router.apply_catalog_service(
        settings_router.CatalogServicePayload(service="llm", config=catalog["services"]["llm"])
    )

    assert llm_client_module.get_llm_client() is old_llm_client
    assert embedding_client_module.get_embedding_client() is old_embedding_client


@pytest.mark.asyncio
async def test_apply_catalog_service_only_updates_the_selected_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = _build_catalog(
        llm_model="gpt-live",
        llm_base_url="https://llm.example/v1",
        llm_api_key="llm-key",
        embedding_model="text-embedding-live",
        embedding_base_url="https://embedding.example/v1/embeddings",
        embedding_api_key="embedding-key",
    )
    live["services"]["stt"] = {
        "active_profile_id": "stt-profile",
        "active_model_id": "stt-model",
        "profiles": [
            {
                "id": "stt-profile",
                "name": "Live STT",
                "binding": "openai",
                "base_url": "https://old-stt.example/v1",
                "api_key": "old-stt-key",
                "api_version": "",
                "extra_headers": {},
                "models": [{"id": "stt-model", "name": "Whisper", "model": "whisper-1"}],
            }
        ],
    }
    updated_stt = deepcopy(live["services"]["stt"])
    updated_stt["profiles"][0]["base_url"] = "https://new-stt.example/v1"
    updated_stt["profiles"][0]["api_key"] = "new-stt-key"

    catalog_service = _FakeCatalogService(live)
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: catalog_service)
    monkeypatch.setattr(settings_router, "_runtime_catalog_write", contextlib.nullcontext)

    response = await settings_router.apply_catalog_service(
        settings_router.CatalogServicePayload(service="stt", config=updated_stt)
    )

    applied = catalog_service.load()
    assert applied["services"]["stt"]["profiles"][0]["base_url"] == ("https://new-stt.example/v1")
    assert applied["services"]["stt"]["profiles"][0]["api_key"] == "new-stt-key"
    assert applied["services"]["llm"]["profiles"][0]["name"] == ("Default LLM Endpoint")
    assert response["catalog"]["services"]["stt"]["profiles"][0]["api_key"] == (
        settings_router.CATALOG_SECRET_MASK
    )


@pytest.mark.asyncio
async def test_update_catalog_restores_masked_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    current = _build_catalog(
        llm_model="gpt-4o-mini",
        llm_base_url="https://llm.example/v1",
        llm_api_key="stored-llm-key",
        embedding_model="text-embedding-3-small",
        embedding_base_url="https://emb.example/v1/embeddings",
        embedding_api_key="stored-embedding-key",
    )
    service = _FakeCatalogService(current)
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)
    monkeypatch.setattr(settings_router, "_runtime_catalog_write", contextlib.nullcontext)
    draft = settings_router.redact_catalog_secrets(current)
    draft["services"]["llm"]["profiles"][0]["name"] = "Renamed"

    response = await settings_router.update_catalog(settings_router.CatalogPayload(catalog=draft))

    saved = service.load()
    assert saved["services"]["llm"]["profiles"][0]["api_key"] == "stored-llm-key"
    assert saved["services"]["embedding"]["profiles"][0]["api_key"] == ("stored-embedding-key")
    assert response["catalog"]["services"]["llm"]["profiles"][0]["api_key"] == (
        settings_router.CATALOG_SECRET_MASK
    )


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


@pytest.mark.asyncio
async def test_enabled_tools_roundtrip(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    monkeypatch.setattr(interface_settings, "_interface_settings_file", lambda: settings_file)

    # Default state — no file yet, so the loader emits the full toggleable set.
    assert set(settings_router.get_enabled_optional_tools()) == set(
        settings_router.USER_TOGGLEABLE_TOOL_NAMES
    )

    # PUT a partial set; unknown tool names get filtered out.
    update = settings_router.EnabledToolsUpdate(
        enabled_tools=["web_search", "reason", "not_a_real_tool"]
    )
    response = await settings_router.update_enabled_tools(update)
    assert response == {"enabled_optional_tools": ["web_search", "reason"]}
    assert settings_router.get_enabled_optional_tools() == ["web_search", "reason"]

    # Empty selection is a valid "all off" state.
    response = await settings_router.update_enabled_tools(
        settings_router.EnabledToolsUpdate(enabled_tools=[])
    )
    assert response == {"enabled_optional_tools": []}
    assert settings_router.get_enabled_optional_tools() == []


def test_load_ui_settings_ignores_retired_generation_tool_flags(monkeypatch, tmp_path):
    settings_file = tmp_path / "interface.json"
    settings_file.write_text(
        '{"enabled_optional_tools":["web_search","imagegen","videogen"]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    assert settings_router.load_ui_settings()["enabled_optional_tools"] == ["web_search"]


def test_load_ui_settings_ignores_legacy_memory_tool_flags(monkeypatch, tmp_path):
    settings_file = tmp_path / "interface.json"
    settings_file.write_text(
        '{"enabled_optional_tools":["web_search","read_memory","write_memory"]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    settings = settings_router.load_ui_settings()

    assert settings["enabled_optional_tools"] == ["web_search"]


@pytest.mark.asyncio
async def test_complete_tour_invalidates_runtime_caches(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    initial_catalog = _build_catalog(
        llm_model="gpt-before-tour",
        llm_base_url="https://before-tour-llm.example/v1",
        llm_api_key="before-tour-llm-key",
        embedding_model="text-embedding-before-tour",
        embedding_base_url="https://before-tour-embedding.example/v1/embeddings",
        embedding_api_key="before-tour-embedding-key",
    )
    completed_catalog = _build_catalog(
        llm_model="gpt-after-tour",
        llm_base_url="https://after-tour-llm.example/v1",
        llm_api_key="after-tour-llm-key",
        embedding_model="text-embedding-after-tour",
        embedding_base_url="https://after-tour-embedding.example/v1/embeddings",
        embedding_api_key="after-tour-embedding-key",
    )
    service = _FakeCatalogService(initial_catalog)
    _patch_runtime(monkeypatch, service)

    tour_cache = tmp_path / ".tour_cache.json"
    tour_cache.write_text('{"status": "running"}', encoding="utf-8")
    monkeypatch.setattr(settings_router, "TOUR_CACHE", tour_cache)

    llm_config_module.get_llm_config()
    old_llm_client = llm_client_module.get_llm_client()
    old_embedding_client = embedding_client_module.get_embedding_client()

    response = await settings_router.complete_tour(
        settings_router.TourCompletePayload(catalog=completed_catalog)
    )

    new_llm_config = llm_config_module.get_llm_config()
    new_llm_client = llm_client_module.get_llm_client()
    new_embedding_client = embedding_client_module.get_embedding_client()
    cache = tour_cache.read_text(encoding="utf-8")

    assert response["runtime"]["catalog_path"]
    assert response["status"] == "completed"
    assert new_llm_config.model == "gpt-after-tour"
    assert new_llm_client is not old_llm_client
    assert new_embedding_client is not old_embedding_client
    assert '"status": "completed"' in cache


@pytest.mark.asyncio
async def test_fetch_models_returns_picker_options(monkeypatch: pytest.MonkeyPatch) -> None:
    import deeptutor.services.llm.factory as factory_module

    async def _fake_fetch(
        binding: str, base_url: str, api_key: str | None = None, api_format: str = "auto"
    ):
        assert binding == "openai"  # "OpenAI" is normalized to lowercase
        assert base_url == "https://api.example.com/v1"
        assert api_key == "sk-x"
        return ["gpt-4o", "gpt-4o-mini"]

    monkeypatch.setattr(factory_module, "fetch_models", _fake_fetch)

    response = await settings_router.fetch_models_from_provider(
        settings_router.FetchModelsPayload(
            binding="OpenAI", base_url="https://api.example.com/v1", api_key="sk-x"
        )
    )

    assert response == {
        "models": [
            {"id": "gpt-4o", "name": "gpt-4o"},
            {"id": "gpt-4o-mini", "name": "gpt-4o-mini"},
        ]
    }


@pytest.mark.asyncio
async def test_fetch_models_resolves_masked_key_server_side(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import deeptutor.services.llm.factory as factory_module

    catalog = _build_catalog(
        llm_model="gpt-4o-mini",
        llm_base_url="https://llm.example/v1",
        llm_api_key="stored-secret",
        embedding_model="text-embedding-3-small",
        embedding_base_url="https://emb.example/v1/embeddings",
        embedding_api_key="emb-key",
    )
    service = _FakeCatalogService(catalog)
    monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)

    async def _fake_fetch(
        binding: str, base_url: str, api_key: str | None = None, api_format: str = "auto"
    ):
        assert (binding, base_url, api_key) == (
            "openai",
            "https://llm.example/v1",
            "stored-secret",
        )
        return ["gpt-4o-mini"]

    monkeypatch.setattr(factory_module, "fetch_models", _fake_fetch)

    response = await settings_router.fetch_models_from_provider(
        settings_router.FetchModelsPayload(
            binding="openai",
            base_url="https://llm.example/v1",
            api_key=settings_router.CATALOG_SECRET_MASK,
            profile_id="llm-profile-default",
        )
    )

    assert response == {"models": [{"id": "gpt-4o-mini", "name": "gpt-4o-mini"}]}


@pytest.mark.asyncio
async def test_fetch_models_requires_base_url() -> None:
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        await settings_router.fetch_models_from_provider(
            settings_router.FetchModelsPayload(base_url="   ")
        )
    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_fetch_models_allows_codebuddy_without_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import deeptutor.services.llm.factory as factory_module

    async def _fake_fetch(
        binding: str, base_url: str, api_key: str | None = None, api_format: str = "auto"
    ):
        assert (binding, base_url, api_key) == ("codebuddy", "", None)
        return ["hy3", "glm-5.2"]

    monkeypatch.setattr(factory_module, "fetch_models", _fake_fetch)

    response = await settings_router.fetch_models_from_provider(
        settings_router.FetchModelsPayload(binding="codebuddy")
    )

    assert response == {
        "models": [
            {"id": "hy3", "name": "hy3"},
            {"id": "glm-5.2", "name": "glm-5.2"},
        ]
    }


@pytest.mark.asyncio
async def test_codebuddy_auth_routes_use_admin_scoped_service(monkeypatch) -> None:
    class FakeService:
        async def status(self):
            return {"connection": "connected"}

        async def start_login(self):
            return {"connection": "authorizing"}

        async def cancel_login(self):
            return {"connection": "disconnected"}

        async def logout(self):
            return {"connection": "disconnected", "user_label": None}

    monkeypatch.setattr(settings_router, "_require_settings_admin", lambda: None)
    monkeypatch.setattr(settings_router, "get_codebuddy_auth_service", lambda: FakeService())

    assert await settings_router.get_codebuddy_auth_status() == {"connection": "connected"}
    assert await settings_router.start_codebuddy_auth() == {"connection": "authorizing"}
    assert await settings_router.cancel_codebuddy_auth() == {"connection": "disconnected"}
    assert await settings_router.logout_codebuddy_auth() == {
        "connection": "disconnected",
        "user_label": None,
    }


@pytest.mark.asyncio
async def test_fetch_models_maps_provider_error_to_502(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    import deeptutor.services.llm.factory as factory_module

    async def _boom(binding: str, base_url: str, api_key: str | None = None):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(factory_module, "fetch_models", _boom)

    with pytest.raises(HTTPException) as exc_info:
        await settings_router.fetch_models_from_provider(
            settings_router.FetchModelsPayload(binding="custom", base_url="https://x/v1")
        )
    assert exc_info.value.status_code == 502


@pytest.mark.asyncio
async def test_update_ui_settings_preserves_theme_and_language_when_code_block_update_omits_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    # Given: stored appearance settings differ from the UI defaults.
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    settings_router.save_ui_settings(
        {
            **settings_router.DEFAULT_UI_SETTINGS,
            "theme": "dark",
            "language": "zh",
        }
    )

    # When: a code-block-only partial update arrives.
    response = await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(code_block_theme="dracula")
    )

    # Then: omitted appearance settings remain unchanged while the patch persists.
    persisted = settings_router.load_ui_settings()
    assert response["theme"] == "dark"
    assert response["language"] == "zh"
    assert persisted["code_block_theme"] == "dracula"


@pytest.mark.asyncio
async def test_get_ui_settings_returns_persisted_interface_preferences(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    settings_router.save_ui_settings(
        {
            **settings_router.DEFAULT_UI_SETTINGS,
            "theme": "dark",
            "language": "zh",
        }
    )

    response = await settings_router.get_ui_settings()

    assert response["theme"] == "dark"
    assert response["language"] == "zh"


@pytest.mark.asyncio
async def test_public_ui_response_marks_whether_the_account_chose_a_language(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    settings_file = tmp_path / "interface.json"
    settings_file.write_text('{"theme": "dark"}', encoding="utf-8")
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    unconfigured = await settings_router.get_ui_settings(
        accept_language="zh-TW",
        payload=object(),
    )

    assert unconfigured["authenticated"] is True
    assert unconfigured["language_configured"] is False
    assert unconfigured["language"] == "zh"
    assert unconfigured["response_language"] == "zh"

    settings_file.write_text('{"language": "en"}', encoding="utf-8")
    configured = await settings_router.get_ui_settings(
        accept_language="zh-TW",
        payload=object(),
    )

    assert configured["language_configured"] is True
    assert configured["language"] == "en"
    assert configured["response_language"] == "en"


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


def test_provider_choices_advertise_wire_api_support_from_backend_metadata() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["custom"]["supports_wire_api_selection"] is True
    assert llm["openai"]["supports_wire_api_selection"] is True
    assert llm["azure_openai"]["supports_wire_api_selection"] is False
    assert llm["custom_anthropic"]["supports_wire_api_selection"] is False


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


@pytest.mark.asyncio
async def test_update_ui_settings_persists_explicit_theme_and_language_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    # Given: stored appearance settings differ from the values being reset.
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    settings_router.save_ui_settings(
        {
            **settings_router.DEFAULT_UI_SETTINGS,
            "theme": "dark",
            "language": "zh",
        }
    )

    # When: the frontend explicitly provides a palette and language.
    await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(theme="snow", language="en")
    )

    # Then: explicit values persist instead of being mistaken for omitted fields.
    persisted = settings_router.load_ui_settings()
    assert persisted["theme"] == "snow"
    assert persisted["language"] == "en"


@pytest.mark.asyncio
async def test_ui_updates_accept_system_theme(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """System is a stored preference, not only a client-side fallback."""
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    settings_router.save_ui_settings({**settings_router.DEFAULT_UI_SETTINGS, "theme": "dark"})

    await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(theme="system", language="en")
    )
    assert settings_router.load_ui_settings()["theme"] == "system"

    await settings_router.update_theme(settings_router.ThemeUpdate(theme="glass"))
    await settings_router.update_theme(settings_router.ThemeUpdate(theme="system"))

    stored = json.loads(settings_file.read_text(encoding="utf-8"))
    assert stored["theme"] == "system"


@pytest.mark.asyncio
async def test_get_ui_settings_is_public_without_auth(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Auth pages bootstrap the interface language *before* a session exists.

    Regression for #760: the app shell fetches GET /api/settings/ui on the
    /register and /login pages, which have no session. When the endpoint sat
    behind the ``_auth`` dependency it returned 401, the bootstrap silently
    bailed out, and the auth pages stayed English even with the persisted
    language set to zh. The read lives on ``public_router`` so it is reachable
    anonymously (it only exposes non-sensitive UI preferences). Without a
    session there is no account preference to apply, so the page follows the
    request's Accept-Language instead of the admin workspace's saved value.
    """
    from fastapi import FastAPI

    from deeptutor.api.routers import auth as auth_router

    # Single-user mode has no anonymous caller; force the multi-user branch the
    # login/registration pages actually take.
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    settings_router.save_ui_settings(
        {
            **settings_router.DEFAULT_UI_SETTINGS,
            "theme": "dark",
            "language": "zh",
        }
    )

    app = FastAPI()
    app.include_router(settings_router.public_router, prefix="/api/settings")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/settings/ui", headers={"Accept-Language": "zh-CN"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["language"] == "zh"
    assert payload["response_language"] == "zh"
    assert payload["authenticated"] is False
    assert payload["language_configured"] is False
    assert payload["theme"] == "dark"


def test_authenticated_settings_endpoint_does_not_expose_provider_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Authenticated settings responses redact provider secrets."""
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import auth as auth_router

    catalog = _build_catalog(
        llm_model="gpt-4o-mini",
        llm_base_url="https://llm.example/v1",
        llm_api_key="secret-key",
        embedding_model="text-embedding-3-small",
        embedding_base_url="https://emb.example/v1/embeddings",
        embedding_api_key="emb-key",
    )
    monkeypatch.setattr(
        settings_router,
        "get_model_catalog_service",
        lambda: _FakeCatalogService(catalog),
    )

    app = FastAPI()
    app.include_router(
        settings_router.router,
        prefix="/api/settings",
        dependencies=[Depends(auth_router.require_auth)],
    )

    from tests.account_fixtures import auth_headers
    response = TestClient(app, headers=auth_headers()).get("/api/settings")

    assert response.status_code == 200
    serialized = response.text
    assert "secret-key" not in serialized
    assert "emb-key" not in serialized
    assert settings_router.CATALOG_SECRET_MASK in serialized


@pytest.mark.asyncio
async def test_public_ui_read_omits_deployment_configuration(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """The anonymous read must not enumerate what the deployment turned on.

    ``ui`` also carries sidebar_nav_order, enabled_optional_tools and
    chat_response_timeout. Those describe the deployment rather than the
    visitor, so the pre-session projection stops at theme + language and the
    rest stays behind auth on GET /settings.
    """
    from fastapi import FastAPI

    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    settings_router.save_ui_settings(
        {
            **settings_router.DEFAULT_UI_SETTINGS,
            "language": "zh",
            "enabled_optional_tools": ["rag", "web_search"],
            "chat_response_timeout": 900,
        }
    )

    app = FastAPI()
    app.include_router(settings_router.public_router, prefix="/api/settings")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        payload = (await client.get("/api/settings/ui")).json()

    assert set(payload) == {
        *settings_router.PRESESSION_UI_FIELDS,
        "authenticated",
        "language_configured",
    }
    assert "enabled_optional_tools" not in payload
    assert "chat_response_timeout" not in payload
    assert "sidebar_nav_order" not in payload


def test_get_ui_settings_not_registered_on_gated_router() -> None:
    """The public read is not duplicated on the auth-gated settings router.

    The write (PUT /ui) stays auth-gated; only the anonymous read moved to
    ``public_router``.
    """
    gated_methods = {
        method
        for route in settings_router.router.routes
        for method in (getattr(route, "methods", None) or ())
        if getattr(route, "path", "") == "/ui"
    }
    assert "GET" not in gated_methods, f"GET /ui must not be on the gated router: {gated_methods}"
    assert "PUT" in gated_methods


def test_ui_writes_are_atomic_and_serialised(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Both writers of interface.json must share one lock and one atomic replace.

    The router and the setup capability write the same file. While each opened
    it directly, twelve concurrent writes left two fields on disk — a lock only
    one side takes is not a lock, and a plain ``open(..., "w")`` can also leave
    a truncated file behind a crash.
    """
    import threading

    from deeptutor.services.settings import interface_settings

    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    monkeypatch.setattr(interface_settings, "_interface_settings_file", lambda: settings_file)

    def via_router(index: int) -> None:
        for _ in range(20):
            settings_router.patch_ui_settings(**{f"router_{index}": index})

    def via_capability(index: int) -> None:
        for _ in range(20):
            interface_settings.set_ui_setting(f"cap_{index}", index)

    threads = [threading.Thread(target=via_router, args=(i,)) for i in range(6)]
    threads += [threading.Thread(target=via_capability, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    stored = json.loads(settings_file.read_text(encoding="utf-8"))
    assert {f"router_{i}" for i in range(6)} <= set(stored)
    assert {f"cap_{i}" for i in range(6)} <= set(stored)


@pytest.mark.asyncio
async def test_ui_endpoints_do_not_freeze_defaults_into_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Changing one preference must not persist every current default alongside it.

    ``load_ui_settings`` returns a defaults-merged view; the endpoints used to
    save that view straight back, so the first time anyone changed their theme
    the file gained an explicit copy of every default as it stood that day —
    and that user silently stopped following later changes to any of them.
    """
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    await settings_router.update_theme(settings_router.ThemeUpdate(theme="dark"))

    stored = json.loads(settings_file.read_text(encoding="utf-8"))
    assert stored == {"theme": "dark"}, f"only the changed field belongs on disk: {stored}"
    # The read path still reports the full picture.
    assert settings_router.load_ui_settings()["language"] == "en"


@pytest.mark.asyncio
async def test_voice_math_speak_persists_without_freezing_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)

    response = await settings_router.update_voice_math_speak(
        settings_router.VoiceMathSpeakUpdate(voice_math_speak=False)
    )

    assert response == {"voice_math_speak": False}
    stored = json.loads(settings_file.read_text(encoding="utf-8"))
    assert stored == {"voice_math_speak": False}
    loaded = settings_router.load_ui_settings()
    assert loaded["voice_math_speak"] is False
    assert loaded["voice_autoplay"] is False


def test_llm_provider_choices_include_opper() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["opper"]["label"] == "Opper"
    assert llm["opper"]["base_url"] == "https://api.opper.ai/v3/compat"


@pytest.mark.parametrize("value", [None, True, 100.0, "150", 80, 200, {}, []])
def test_learning_font_scale_rejects_invalid_values(value):
    """Only integer percentages from the supported set may be written."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        settings_router.UISettingsUpdate(content_font_scale=value)


@pytest.mark.parametrize("value", [None, 1.5, "wide", True, {}])
def test_learning_line_spacing_rejects_invalid_values(value):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        settings_router.UISettingsUpdate(content_line_spacing=value)


@pytest.mark.asyncio
async def test_learning_display_partial_updates_preserve_legacy_and_unrelated_fields(
    monkeypatch, tmp_path
):
    """Old clients and parked drafts must not reset newer display preferences."""
    settings_file = tmp_path / "interface.json"
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    monkeypatch.setattr(interface_settings, "_interface_settings_file", lambda: settings_file)
    settings_file.write_text(json.dumps({"language": "zh", "unrelated": {"keep": True}}))
    assert (await settings_router.get_display_settings()).model_dump() == {
        "content_font_scale": 100,
        "content_line_spacing": "normal",
    }
    await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(
            content_font_scale=150,
            content_line_spacing="relaxed",
        )
    )
    await settings_router.update_ui_settings(settings_router.UISettingsUpdate(theme="system"))
    await settings_router.update_ui_settings(
        settings_router.UISettingsUpdate(content_line_spacing="compact")
    )
    saved = json.loads(settings_file.read_text())
    assert saved["unrelated"] == {"keep": True}
    assert saved["content_font_scale"] == 150
    assert saved["content_line_spacing"] == "compact"
    assert saved["language"] == "zh"
    assert interface_settings.get_ui_settings()["content_font_scale"] == 150
    public = await settings_router.get_ui_settings()
    assert set(public) == {
        *settings_router.PRESESSION_UI_FIELDS,
        "authenticated",
        "language_configured",
    }


@pytest.mark.parametrize(
    "saved",
    [
        {},
        {"content_font_scale": "150", "content_line_spacing": "bad"},
        {"content_font_scale": True, "content_line_spacing": None},
        {"content_font_scale": 999, "content_line_spacing": []},
    ],
)
def test_both_display_readers_default_malformed_or_legacy_settings(monkeypatch, tmp_path, saved):
    settings_file = tmp_path / "interface.json"
    settings_file.write_text(json.dumps(saved))
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    monkeypatch.setattr(interface_settings, "_interface_settings_file", lambda: settings_file)
    for settings in (settings_router.load_ui_settings(), interface_settings.get_ui_settings()):
        assert settings["content_font_scale"] == 100
        assert settings["content_line_spacing"] == "normal"


def test_display_read_is_not_on_public_settings_router():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(settings_router.public_router, prefix="/api/settings")
    assert TestClient(app).get("/api/settings/display").status_code == 404


def test_display_read_requires_auth_and_returns_only_display_fields(monkeypatch, tmp_path):
    """Mount through the real authentication and learner-surface dependency."""
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import auth as auth_router

    settings_file = tmp_path / "interface.json"
    settings_file.write_text(
        json.dumps({"content_font_scale": 125, "sidebar_description": "private"})
    )
    monkeypatch.setattr(settings_router, "_settings_file", lambda: settings_file)
    app = FastAPI()
    app.include_router(
        settings_router.router,
        prefix="/api/settings",
        dependencies=[Depends(auth_router.require_auth)],
    )
    client = TestClient(app)
    assert client.get("/api/settings/display").status_code == 401
    assert (
        client.get(
            "/api/settings/display", headers={"Authorization": "Bearer invalid-display-token"}
        ).status_code
        == 401
    )
    from tests.account_fixtures import auth_headers
    response = client.get("/api/settings/display", headers=auth_headers())
    assert response.status_code == 200
    assert response.json() == {"content_font_scale": 125, "content_line_spacing": "normal"}


def test_llm_provider_choices_include_cloudgpu() -> None:
    llm = {item["value"]: item for item in settings_router._provider_choices()["llm"]}

    assert llm["cloudgpu"]["label"] == "CloudGPU"
    assert llm["cloudgpu"]["base_url"] == "https://cloudgpu.app/v1"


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
