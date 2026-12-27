# Modified by the Gradus project, 2026.
# ruff: noqa: E402
"""
Settings API Router
===================

UI preferences, configuration catalog management, and detailed streamed tests.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import contextlib
from copy import deepcopy
import json
import logging
import time
from typing import Any, List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)

from deeptutor.access.account import get_current_user
from deeptutor.access.models import aallowed_llm_options
from deeptutor.api import voice_usage
from deeptutor.api.routers.auth import optional_auth
from deeptutor.services.codebuddy_auth import get_codebuddy_auth_service
from deeptutor.services.codex_auth import (
    CodexAuthError,
    get_codex_oauth_service,
    reconcile_codex_catalog_update,
)
from deeptutor.services.config import (
    CATALOG_SECRET_MASK,
    get_config_test_runner,
    get_model_catalog_service,
    get_runtime_settings_service,
    redact_catalog_secrets,
    restore_catalog_secrets,
)
from deeptutor.services.config.image_description import ImageDescriptionModelSelection
from deeptutor.services.config.origins import normalize_origins
from deeptutor.services.config.runtime_settings import (
    CHAT_ATTACHMENT_CHARS_RANGE,
    CHAT_ATTACHMENT_MAX_FILE_MB_RANGE,
    CHAT_ATTACHMENT_MAX_TOTAL_MB_RANGE,
)
from deeptutor.services.config.settings_presets import (
    SETTINGS_PRESETS_SCHEMA_VERSION,
    list_settings_presets,
)
from deeptutor.services.config.settings_profile import (
    SettingsProfileError,
    export_settings_profile,
    review_settings_profile_import,
)
from deeptutor.services.llm.config import clear_llm_config_cache
from deeptutor.services.model_selection import list_llm_options
from deeptutor.services.path_service import get_path_service
from deeptutor.services.session.usage_statistics import UsageStatistics
from deeptutor.services.settings.interface_settings import (
    DEFAULT_UI_SETTINGS as INTERFACE_DEFAULTS,
)
from deeptutor.services.settings.interface_settings import (
    UiLanguage,
    atomic_update,
    has_explicit_language_preference,
    language_defaults_from_request,
    resolve_display_settings,
    resolve_languages,
    sanitize_enabled_tools,
)
from deeptutor.services.settings.interface_settings import (
    get_enabled_optional_tools as _get_enabled_optional_tools,
)
from deeptutor.services.settings.page_customization import (
    ChatPageCustomization,
    LearningPageCustomization,
    PageCustomization,
)
from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES

router = APIRouter()
# Public UI-settings router. The app shell bootstraps the interface language
# from GET /api/settings/ui, and auth pages (/register, /login) must be
# able to do the same *before* a session exists — so this one read endpoint
# is intentionally mounted outside the ``_auth`` dependency (see main.py).
# It only exposes non-sensitive UI preferences (theme/language), never the
# model catalog, provider credentials, or runtime configuration.
public_router = APIRouter()

TOUR_CACHE = None

# Reader-facing model output supports more languages than the interface.
ResponseLanguage = Literal[
    "en",
    "zh",
    "zh-tw",
    "ja",
    "ko",
    "es",
    "fr",
    "de",
    "ru",
    "pt",
    "it",
    "ar",
    "pl",
    "uk",
    "ms",
    "vi",
    "tr",
]


def get_enabled_optional_tools() -> list[str]:
    """Compatibility export; the source of truth lives in the service layer."""

    return _get_enabled_optional_tools()


def _settings_file():
    return get_path_service().get_settings_file("interface")


def _tour_cache_file():
    if TOUR_CACHE is not None:
        return TOUR_CACHE
    return get_path_service().get_settings_dir() / ".tour_cache.json"


DEFAULT_SIDEBAR_NAV_ORDER = {
    "start": ["/", "/history", "/knowledge-bases"],
    "learnResearch": ["/research"],
}

DEFAULT_UI_SETTINGS = {
    # theme / language / response_language come from the module that owns
    # interface.json, so the two readers of that file can't drift on what a
    # fresh install defaults to.
    **INTERFACE_DEFAULTS,
    "sidebar_description": "✨ Data Intelligence Lab @ HKU",
    "sidebar_nav_order": DEFAULT_SIDEBAR_NAV_ORDER,
    # User-toggleable chat tools. Default = all on; the /settings/tools page
    # is the single switchboard. Removed names (e.g. tools that ship later
    # and the user hasn't seen yet) are ignored on read; missing names from a
    # legacy file fall back to the default (all on).
    "enabled_optional_tools": list(USER_TOGGLEABLE_TOOL_NAMES),
    # When true, chat auto-plays each assistant reply via TTS. Per-user UI
    # preference (not catalog); the chat surface also keeps a per-session
    # override on top of this global default.
    "voice_autoplay": False,
    # When true, TTS verbalizes LaTeX into spoken math. When false, formulas
    # are unwrapped from $ / $$ only. Default true (matches INTERFACE_DEFAULTS).
    "voice_math_speak": True,
    # Seconds the chat UI waits for any turn event before declaring the
    # connection timed out. Bumped from 60 → 180 so slow tools (image/video
    # generation) don't trip it; user-adjustable in Settings > Network.
    "chat_response_timeout": 180,
}

# Bounds for the chat idle timeout (seconds): long enough for video renders,
# capped so a typo can't wedge a turn open forever.
CHAT_RESPONSE_TIMEOUT_MIN = 30
CHAT_RESPONSE_TIMEOUT_MAX = 1800


class SidebarNavOrder(BaseModel):
    start: List[str]
    learnResearch: List[str]


class DisplaySettings(BaseModel):
    """Account-scoped learning text preferences; no interface chrome settings."""

    content_font_scale: Literal[90, 100, 110, 125, 150] = 100
    content_line_spacing: Literal["compact", "normal", "relaxed"] = "normal"

    @field_validator("content_font_scale", mode="before")
    @classmethod
    def validate_font_scale(cls, value: Any) -> Any:
        """Reject coerced strings, floats and booleans as preference values."""
        if type(value) is not int:
            raise ValueError("content_font_scale must be an integer percentage")
        return value


class UISettings(DisplaySettings):
    theme: Literal["system", "light", "dark", "glass", "snow"] = "system"
    language: UiLanguage = "en"
    response_language: ResponseLanguage = "en"
    sidebar_description: Optional[str] = None
    sidebar_nav_order: Optional[SidebarNavOrder] = None
    code_block_theme: Optional[str] = None
    code_block_show_line_numbers: Optional[bool] = None
    code_block_wrap_long_lines: Optional[bool] = None


class UISettingsUpdate(DisplaySettings):
    """Partial UI settings for user-initiated PATCH/PUT updates via /api/settings/ui.

    `model_dump(exclude_unset=True)` excludes fields not provided in the
    frontend payload, while explicitly provided
    defaults (e.g., `theme: "snow"`) still update the backend. This separates
    the semantic contract: `/ui` endpoint only merges whatever explicitly arrives
    from the frontend.
    """

    # Same Literal domains as UISettings — a None default keeps them optional
    # for exclude_unset partial merges, but an explicit value is still validated
    # so PUT /ui cannot persist a theme/language the app can't render.
    theme: Literal["system", "light", "dark", "glass", "snow"] | None = None
    language: UiLanguage | None = None
    response_language: ResponseLanguage | None = None
    sidebar_description: str | None = None
    sidebar_nav_order: SidebarNavOrder | None = None
    code_block_theme: str | None = None
    code_block_show_line_numbers: bool | None = None
    code_block_wrap_long_lines: bool | None = None
    # Optional by omission, never nullable: null is not a saved preference.
    content_font_scale: Literal[90, 100, 110, 125, 150] = 100
    content_line_spacing: Literal["compact", "normal", "relaxed"] = "normal"


class VoiceAutoplayUpdate(BaseModel):
    voice_autoplay: bool


class VoiceMathSpeakUpdate(BaseModel):
    voice_math_speak: bool


class ChatResponseTimeoutUpdate(BaseModel):
    chat_response_timeout: int = Field(ge=CHAT_RESPONSE_TIMEOUT_MIN, le=CHAT_RESPONSE_TIMEOUT_MAX)


class ThemeUpdate(BaseModel):
    theme: Literal["system", "light", "dark", "glass", "snow"]


class LanguageUpdate(BaseModel):
    language: UiLanguage


class SidebarDescriptionUpdate(BaseModel):
    description: str


class SidebarNavOrderUpdate(BaseModel):
    nav_order: SidebarNavOrder


class EnabledToolsUpdate(BaseModel):
    enabled_tools: List[str]


class VoicePreviewPayload(BaseModel):
    catalog: dict[str, Any]
    profile_id: str
    model_id: str
    text: str = Field(min_length=1, max_length=500)


class VoiceDiscoveryPayload(BaseModel):
    catalog: dict[str, Any]
    profile_id: str
    model_id: str


class ServicePreviewPayload(BaseModel):
    catalog: dict[str, Any]
    profile_id: str
    model_id: str | None = None
    text: str = Field(default="", max_length=2000)
    audio: str = Field(default="", max_length=11184812)
    content_type: str = ""


class CatalogPayload(BaseModel):
    catalog: dict[str, Any]


class ProviderEditPayload(BaseModel):
    service: Literal["llm", "task", "embedding", "search", "tts", "stt"]
    profile: dict[str, Any]
    connection: dict[str, Any] | None = None
    active_model_id: str | None = None
    activate: bool = False


class RegistryEditPayload(BaseModel):
    kind: Literal["provider", "model", "default", "task_choice"]
    task: dict[str, Any] | None = None
    ref: dict[str, Any] | None = None
    fields: dict[str, Any] | None = None
    service: (
        Literal["llm", "task", "embedding", "search", "tts", "stt"] | None
    ) = None
    profile_id: str | None = None
    model_id: str | None = None
    model: dict[str, Any] | None = None
    config: dict[str, Any] | None = None
    delete: bool = False


class CatalogServicePayload(BaseModel):
    """One model-catalog service to promote without touching other drafts."""

    service: Literal[
        "llm",
        "task",
        "embedding",
        "search",
        "tts",
        "stt",
    ]
    config: dict[str, Any]


class SettingsProfileImportPayload(BaseModel):
    """An exported value-free settings profile submitted for review only."""

    schema_version: str
    profile: dict[str, Any]


class CodexReasoningEffortUpdate(BaseModel):
    model: str = Field(min_length=1)
    reasoning_effort: str | None = None


class FetchModelsPayload(BaseModel):
    binding: str = ""
    base_url: str = ""
    api_key: Optional[str] = None
    profile_id: Optional[str] = None
    # Which LLM-shaped service the profile lives in (for resolving a masked key).
    service: Literal["llm", "task"] = "llm"
    # The profile's API format; decides whether /models takes Anthropic headers.
    api_format: Optional[str] = None


class ModelCapabilitiesQuery(BaseModel):
    binding: str = ""
    model: str = ""


class ProviderProbePayload(BaseModel):
    binding: str = "openai"
    base_url: str = ""
    api_key: str | list[str] | None = None
    api_format: str = "auto"
    api_version: str = ""
    extra_headers: dict[str, str] | str | None = None
    proxy: str = ""
    service: Literal["llm", "task", "embedding", "search", "tts", "stt"] = "llm"
    profile_id: str | None = None
    connection_id: str | None = None


class NetworkSettingsUpdate(BaseModel):
    backend_port: int = Field(ge=1, le=65535)
    frontend_port: int = Field(ge=1, le=65535)
    public_api_base: str = ""
    cors_origins: list[str] = Field(default_factory=list)


class ChatAttachmentSettingsUpdate(BaseModel):
    """Chat attachment policy (size caps + extraction budgets).

    Bounds mirror the normalization clamps in
    ``runtime_settings.CHAT_ATTACHMENT_*_RANGE`` so the API rejects loudly
    what the file layer would silently clamp.
    """

    max_file_mb: int = Field(
        ge=CHAT_ATTACHMENT_MAX_FILE_MB_RANGE[0], le=CHAT_ATTACHMENT_MAX_FILE_MB_RANGE[1]
    )
    max_total_mb: int = Field(
        ge=CHAT_ATTACHMENT_MAX_TOTAL_MB_RANGE[0], le=CHAT_ATTACHMENT_MAX_TOTAL_MB_RANGE[1]
    )
    max_chars_per_doc: int = Field(
        ge=CHAT_ATTACHMENT_CHARS_RANGE[0], le=CHAT_ATTACHMENT_CHARS_RANGE[1]
    )
    max_chars_total: int = Field(
        ge=CHAT_ATTACHMENT_CHARS_RANGE[0], le=CHAT_ATTACHMENT_CHARS_RANGE[1]
    )


class PersonaDefaultUpdate(BaseModel):
    """The persona a turn uses when the caller names none.

    ``""`` clears it (the stored default is a slug; the persona page sends the
    slug it already holds). Length mirrors
    ``persona_default.MAX_DEFAULT_PERSONA_LENGTH`` so the API rejects what the
    file layer would silently truncate.
    """

    default_persona: str = Field(default="", max_length=64)


class DocumentParsingUpdate(BaseModel):
    """Update the active parser and image-description preferences."""

    engine: Optional[str] = None
    engines: Optional[dict[str, dict]] = None
    # Toggle for vision-model captions of embedded images (None = keep stored).
    image_caption: Optional[bool] = None
    # Omit to keep the selection; null restores the main LLM.
    image_description_model: Optional[ImageDescriptionModelSelection] = None


class DocumentParsingTest(BaseModel):
    """Readiness test for one engine (defaults to the active engine)."""

    engine: Optional[str] = None


@contextlib.contextmanager
def _runtime_catalog_write() -> Iterator[None]:
    """Bracket a write to the model catalog, resetting clients if it landed.

    The LLM and embedding clients are process-wide singletons that resolve
    from this one file, so resetting them affects any user turn mid-flight on
    another worker; admins issuing Apply during active sessions accept that,
    and the WARNING keeps the cause in the audit trail.

    An apply that saved the catalog already on disk changes nothing those
    clients would read. That is the shape a settings visit re-applying the
    same configuration takes, and each redundant reset flipped the backend
    client out from under an in-flight turn and dropped it into the provider
    retry ladder — the cold start whose first message sat in a loop until a
    restart (#1421).

    Whether the catalog changed is a property of the file, not of the caller,
    so both sides are read here. Five endpoints each assembling their own
    before/after pair is five chances to pair the wrong two and a sixth
    endpoint's chance to forget; wrapping the write is the whole contract.

    A write that raises leaves the block without resetting, which is what a
    failed write should do: there is nothing new for the clients to read.
    """
    service = get_model_catalog_service()
    before = service.load()
    try:
        yield
    except PermissionError as exc:
        # #1984: filesystem denial is not an authentication failure. Preserve
        # the atomic writer's failure boundary and the unapplied draft; do not
        # blindly retry a stale catalog over another writer's newer settings.
        logger.exception("Filesystem access denied while saving the model catalog")
        raise HTTPException(
            status_code=503,
            detail=(
                "The server could not save model settings because filesystem access was denied. "
                "Check the server service account's permissions on the settings folder and "
                "whether another process or security software is holding model_catalog.json, "
                "then retry."
            ),
        ) from exc
    if service.load() == before:
        return
    logger.warning(
        "Admin applied catalog; resetting global LLM/embedding clients. "
        "In-flight user turns may flip backend client mid-call."
    )
    from deeptutor.services.embedding.client import reset_embedding_client
    from deeptutor.services.llm.client import reset_llm_client

    clear_llm_config_cache()
    reset_llm_client()
    reset_embedding_client()


def _stored_ui_settings() -> dict[str, Any]:
    """Read the raw account document, preserving whether language was chosen."""
    settings_file = _settings_file()
    if not settings_file.exists():
        return {}
    try:
        with open(settings_file, encoding="utf-8") as handle:
            saved = json.load(handle)
        return saved if isinstance(saved, dict) else {}
    except Exception:
        return {}


def language_preference_configured() -> bool:
    return has_explicit_language_preference(_stored_ui_settings())


def load_ui_settings(accept_language: str | None = None) -> dict[str, Any]:
    settings_file = _settings_file()
    locale_defaults = language_defaults_from_request(accept_language)
    if settings_file.exists():
        try:
            with open(settings_file, encoding="utf-8") as handle:
                saved = json.load(handle)
                # resolve_languages owns the legacy migration (a file predating
                # the UI/response split inherits its one language into both).
                # Only a file without any language field follows the request
                # locale; an explicit account choice is never replaced.
                merged = {
                    **DEFAULT_UI_SETTINGS,
                    **saved,
                    **(
                        resolve_languages(saved)
                        if has_explicit_language_preference(saved)
                        else locale_defaults
                    ),
                    **resolve_display_settings(saved),
                }
                # Filter persisted enabled_optional_tools to current
                # toggleable set so retired tool names can't leak into
                # the per-turn payload.
                merged["enabled_optional_tools"] = sanitize_enabled_tools(
                    merged.get("enabled_optional_tools")
                )
                return merged
        except Exception:
            pass
    return {**DEFAULT_UI_SETTINGS, **locale_defaults}


def save_ui_settings(settings: dict[str, Any]) -> None:
    """Replace the whole stored UI settings document.

    Writes through ``atomic_update`` rather than opening the file here, so this
    module and the setup capability — which both write ``interface.json`` —
    share one lock and one atomic replace. A lock held by only one of two
    writers protects nothing: measured with the old direct write, six concurrent
    router saves alongside six capability writes lost every one of the router's.

    Prefer :func:`patch_ui_settings` for changing individual fields. This
    replaces the whole document, so a caller that builds it from
    ``load_ui_settings`` writes the merged defaults back as stored values and
    stops following later changes to any of them.
    """
    payload = dict(settings)
    atomic_update(_settings_file(), lambda _stored: payload)


def patch_ui_settings(**fields: Any) -> None:
    """Change individual UI fields without rewriting the rest of the document."""
    atomic_update(_settings_file(), lambda stored: {**stored, **fields})


def _require_settings_admin() -> None:
    if not get_current_user().is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Model configuration is managed by an administrator.",
        )


def _require_codex_oauth_actor() -> None:
    """Gate the Codex OAuth lifecycle: personal, not administrative.

    Every one of these endpoints acts on the *caller's own* credentials —
    ``get_codex_oauth_service()`` resolves the store, the model catalog, and
    the callback route from owner scope — so requiring an administrator was
    what left ordinary users unable to use Codex at all: an owner-bound
    profile is (correctly) never grantable, and they could not sign in for
    themselves either (#781).

    """
    return None


def _codex_http_exception(error: CodexAuthError) -> HTTPException:
    return HTTPException(
        status_code=error.http_status,
        detail={
            "code": error.code,
            "message": error.public_message,
        },
    )


def _provider_choices() -> dict[str, list[dict[str, Any]]]:
    """Build dropdown options for provider selection, keyed by service type."""
    from deeptutor.services.config.provider_runtime import (
        DEPRECATED_SEARCH_PROVIDERS,
        EMBEDDING_PROVIDERS,
        SEARCH_PROVIDERS,
        STT_PROVIDERS,
        TTS_PROVIDERS,
    )
    from deeptutor.services.provider_registry import PROVIDERS

    llm = sorted(
        [
            {
                "value": s.name,
                "label": (
                    "Custom (OpenAI API)"
                    if s.name == "custom"
                    else "Custom (Anthropic API)"
                    if s.name == "custom_anthropic"
                    else s.label
                ),
                "base_url": s.default_api_base,
                "auth_mode": s.auth_mode,
                "supports_wire_api_selection": s.supports_wire_api_selection,
                # Which protocols a profile on this vendor may pick, and the
                # vendor endpoint each one lives at when that differs.
                "api_formats": list(s.api_formats),
                "default_api_format": s.default_api_format,
                "base_urls": {
                    api_format: s.default_api_base_for(api_format)
                    for api_format in s.api_formats
                    if s.default_api_base_for(api_format)
                },
                # Legacy entries stay resolvable for stored catalogs but are
                # not offered for new profiles; the same thing is expressed
                # today as a provider plus an API format.
                "status": "legacy" if s.is_legacy else "supported",
            }
            for s in PROVIDERS
        ],
        key=lambda p: p["label"].lower(),
    )
    embedding = sorted(
        [
            {
                "value": name,
                "label": spec.label,
                "base_url": spec.default_api_base,
                "default_dim": str(spec.default_dim) if spec.default_dim else "",
            }
            for name, spec in EMBEDDING_PROVIDERS.items()
            if name != "custom_openai_sdk"
        ],
        key=lambda p: p["label"].lower(),
    )
    # Derived from SEARCH_PROVIDERS so the dropdown, the connection-field form
    # and the provider warnings the web app renders all follow the backend spec
    # table. No search provider ships a default base_url — only SearXNG takes
    # one, and it is the user's own instance.
    search = [
        {
            "value": name,
            "label": spec.label,
            "base_url": "",
            "requires_api_key": spec.requires_api_key,
            "requires_base_url": spec.requires_base_url,
            "status": "supported",
        }
        for name, spec in SEARCH_PROVIDERS.items()
    ]
    # Retired providers ride along marked rather than offered, so a stale
    # catalog can be told apart from a typo without a second name table in the
    # web app. The dropdown filters them out; only the warning text uses them.
    search += [
        {
            "value": name,
            "label": name,
            "base_url": "",
            "requires_api_key": False,
            "requires_base_url": False,
            "status": "deprecated",
        }
        for name in sorted(DEPRECATED_SEARCH_PROVIDERS)
    ]
    from deeptutor.services.voice.options import voice_options

    tts = sorted(
        [
            {
                "value": name,
                "label": spec.label,
                "base_url": spec.default_api_base,
                "default_model": spec.default_model,
                "default_voice": spec.default_voice,
                "voice_options": voice_options(name, "tts"),
            }
            for name, spec in TTS_PROVIDERS.items()
        ],
        key=lambda p: p["label"].lower(),
    )
    stt = sorted(
        [
            {
                "value": name,
                "label": spec.label,
                "base_url": spec.default_api_base,
                "default_model": spec.default_model,
                "voice_options": voice_options(name, "stt"),
            }
            for name, spec in STT_PROVIDERS.items()
        ],
        key=lambda p: p["label"].lower(),
    )
    return {
        "llm": llm,
        # Same shape, same vendors: the task service stands in for the LLM.
        "task": llm,
        "embedding": embedding,
        "search": search,
        "tts": tts,
        "stt": stt,
    }


def _match_service_provider(
    provider: str,
    table: dict[str, Any],
) -> tuple[str, Any] | None:
    """Find *provider*'s entry in one service's provider table.

    Vendors are not named identically across tables — the LLM registry calls
    Alibaba's endpoint ``dashscope`` while the embedding table calls it
    ``aliyun`` — so an exact key miss falls back to the spec's own keywords
    rather than to a second hand-maintained name map.
    """
    if provider in table:
        return provider, table[provider]
    for name, spec in table.items():
        if provider in getattr(spec, "keywords", ()):
            return name, spec
    return None


def _connection_targets() -> list[dict[str, Any]]:
    """Which services one vendor credential can configure, and with what.

    The connection UI needs to answer "if I paste an OpenRouter key here, what
    does it get me?" — so this joins the six per-service provider tables on the
    vendor and reports, per service, the provider value and the prefills a
    profile created from that connection should start with. Derived rather than
    duplicated: adding a vendor to a service table is enough to make it
    connectable, and the web app never keeps a second copy of the tables.
    """
    from deeptutor.services.config.provider_runtime import (
        EMBEDDING_PROVIDERS,
        STT_PROVIDERS,
        TTS_PROVIDERS,
    )
    from deeptutor.services.provider_registry import PROVIDERS

    service_tables: dict[str, dict[str, Any]] = {
        "embedding": {k: v for k, v in EMBEDDING_PROVIDERS.items() if k != "custom_openai_sdk"},
        "tts": TTS_PROVIDERS,
        "stt": STT_PROVIDERS,
    }

    targets: list[dict[str, Any]] = []
    for spec in PROVIDERS:
        # OAuth vendors sign in through their own flow; there is no key to
        # share, so offering them here would promise something untrue.
        if spec.is_oauth:
            continue
        services: dict[str, dict[str, Any]] = {
            "llm": {
                "provider": spec.name,
                "base_url": spec.default_api_base,
                "default_model": "",
            }
        }
        for service_name, table in service_tables.items():
            match = _match_service_provider(spec.name, table)
            if match is None:
                continue
            name, service_spec = match
            entry: dict[str, Any] = {
                "provider": name,
                "base_url": service_spec.default_api_base,
                "default_model": service_spec.default_model,
            }
            if service_name == "embedding":
                entry["default_dim"] = (
                    str(service_spec.default_dim) if service_spec.default_dim else ""
                )
            if service_name == "tts":
                entry["default_voice"] = service_spec.default_voice
            services[service_name] = entry
        targets.append(
            {
                "provider": spec.name,
                "label": (
                    "Custom (OpenAI API)"
                    if spec.name == "custom"
                    else "Custom (Anthropic API)"
                    if spec.name == "custom_anthropic"
                    else spec.label
                ),
                "default_base_url": spec.default_api_base,
                "services": services,
            }
        )
    return sorted(targets, key=lambda item: str(item["label"]).lower())


def _api_base_source(system: dict[str, Any]) -> str:
    if system.get("next_public_api_base_external"):
        return "next_public_api_base_external"
    if system.get("next_public_api_base"):
        return "next_public_api_base"
    return "default_backend_url"


def _network_settings_payload() -> dict[str, Any]:
    service = get_runtime_settings_service()
    file_system = service.load_system(include_process_overrides=False)
    effective_system = service.load_system(include_process_overrides=True)
    auth = service.load_auth(include_process_overrides=True)
    backend_url = f"http://localhost:{effective_system['backend_port']}"
    browser_api_base = (
        effective_system["next_public_api_base_external"]
        or effective_system["next_public_api_base"]
        or backend_url
    )
    cors_origins = normalize_origins(
        [effective_system["cors_origin"], effective_system["cors_origins"]]
    )
    cookie_secure = bool(auth["cookie_secure"])
    return {
        "settings": {
            "backend_port": file_system["backend_port"],
            "frontend_port": file_system["frontend_port"],
            "public_api_base": file_system["next_public_api_base_external"],
            "cors_origins": normalize_origins(
                [file_system["cors_origin"], file_system["cors_origins"]]
            ),
        },
        "effective": {
            "backend_url": backend_url,
            "frontend_url": f"http://localhost:{effective_system['frontend_port']}",
            "browser_api_base": browser_api_base,
            "api_base_source": _api_base_source(effective_system),
            "cors_mode": "explicit",
            "cors_origins": cors_origins,
            "allow_remote_http_origins": False,
        },
        "auth": {
            "enabled": True,
            "cookie_secure": cookie_secure,
            "cookie_samesite": "none" if cookie_secure else "lax",
            "cross_site_cookie_ready": cookie_secure,
        },
        "restart_required": True,
    }


@router.get("")
async def get_settings():
    user = get_current_user()
    if not user.is_admin:
        # Non-admins never see the catalog (provider URLs/keys); their model
        # choices come from /settings/llm-options (grant-filtered).
        return {"ui": load_ui_settings()}
    from deeptutor.services.model_selection.tasks import task_kind_payload

    return {
        "ui": load_ui_settings(),
        "catalog": redact_catalog_secrets(get_model_catalog_service().load()),
        "providers": _provider_choices(),
        "connection_targets": _connection_targets(),
        # What actually runs on the background task model. The list comes from
        # the call sites themselves (one TaskKind each), so the task models page
        # cannot list a task DeepTutor no longer makes — or miss a new one.
        "task_kinds": task_kind_payload(),
    }


@router.post("/providers/openai-codex/oauth/start")
async def start_openai_codex_oauth() -> dict[str, Any]:
    _require_codex_oauth_actor()
    try:
        return await get_codex_oauth_service().start_login()
    except CodexAuthError as exc:
        raise _codex_http_exception(exc) from None


@router.get("/providers/openai-codex/oauth/status")
async def get_openai_codex_oauth_status() -> dict[str, Any]:
    _require_codex_oauth_actor()
    try:
        return get_codex_oauth_service().public_status()
    except CodexAuthError as exc:
        raise _codex_http_exception(exc) from None


class CodexOAuthCallbackPayload(BaseModel):
    callback_url: str


@router.post("/providers/openai-codex/oauth/complete")
async def complete_openai_codex_oauth(payload: CodexOAuthCallbackPayload) -> dict[str, Any]:
    """Finish a waiting Codex login from a callback address the user pasted.

    The provider redirects the browser to a loopback listener. In Docker that
    listener lives in the container and the published ports do not include it,
    so the browser shows a failed page while the sign-in waits forever
    (#1252). This is the way back in without a tunnel: the address is parsed
    for its OAuth result and discarded, and the exchange is the same one the
    listener would have driven.
    """
    _require_codex_oauth_actor()
    try:
        return await get_codex_oauth_service().complete_login_with_callback_url(
            payload.callback_url
        )
    except CodexAuthError as exc:
        raise _codex_http_exception(exc) from None


@router.post("/providers/openai-codex/oauth/cancel")
async def cancel_openai_codex_oauth() -> dict[str, Any]:
    _require_codex_oauth_actor()
    try:
        return await get_codex_oauth_service().cancel_login()
    except CodexAuthError as exc:
        raise _codex_http_exception(exc) from None


@router.post("/providers/openai-codex/oauth/logout")
async def logout_openai_codex_oauth() -> dict[str, Any]:
    _require_codex_oauth_actor()
    try:
        return await get_codex_oauth_service().logout()
    except CodexAuthError as exc:
        raise _codex_http_exception(exc) from None


@router.post("/providers/openai-codex/models/refresh")
async def refresh_openai_codex_models() -> dict[str, Any]:
    _require_codex_oauth_actor()
    try:
        return await get_codex_oauth_service().refresh_models()
    except CodexAuthError as exc:
        raise _codex_http_exception(exc) from None


@router.get("/providers/codebuddy/auth/status")
async def get_codebuddy_auth_status() -> dict[str, Any]:
    _require_settings_admin()
    return await get_codebuddy_auth_service().status()


@router.post("/providers/codebuddy/auth/start")
async def start_codebuddy_auth() -> dict[str, Any]:
    _require_settings_admin()
    return await get_codebuddy_auth_service().start_login()


@router.post("/providers/codebuddy/auth/cancel")
async def cancel_codebuddy_auth() -> dict[str, Any]:
    _require_settings_admin()
    return await get_codebuddy_auth_service().cancel_login()


@router.post("/providers/codebuddy/auth/logout")
async def logout_codebuddy_auth() -> dict[str, Any]:
    _require_settings_admin()
    return await get_codebuddy_auth_service().logout()


@router.post("/providers/openai-codex/models/reasoning-effort")
async def update_openai_codex_reasoning_effort(
    payload: CodexReasoningEffortUpdate,
) -> dict[str, Any]:
    _require_codex_oauth_actor()
    # The codex service writes the catalog the runtime resolves against, like
    # every other catalog write here — unbracketed, the next turn would keep
    # the old effort until something else happened to reset the clients.
    with _runtime_catalog_write():
        try:
            status_payload = await get_codex_oauth_service().set_reasoning_effort(
                payload.model,
                payload.reasoning_effort,
            )
        except CodexAuthError as exc:
            raise _codex_http_exception(exc) from None
    return status_payload


@router.get("/catalog")
async def get_catalog():
    _require_settings_admin()
    return {"catalog": redact_catalog_secrets(get_model_catalog_service().load())}


@router.get("/network")
async def get_network_settings():
    _require_settings_admin()
    return _network_settings_payload()


@router.put("/network")
async def update_network_settings(payload: NetworkSettingsUpdate):
    _require_settings_admin()
    service = get_runtime_settings_service()
    current = service.load_system(include_process_overrides=False)
    service.save_system(
        {
            **current,
            "backend_port": payload.backend_port,
            "frontend_port": payload.frontend_port,
            "next_public_api_base_external": payload.public_api_base.strip(),
            "cors_origin": "",
            "cors_origins": normalize_origins(payload.cors_origins),
        }
    )
    return _network_settings_payload()


def _chat_attachments_payload() -> dict[str, Any]:
    service = get_runtime_settings_service()
    stored = service.load_system(include_process_overrides=False)
    effective = service.load_system(include_process_overrides=True)
    max_total_bytes = int(effective["chat_attachment_max_total_mb"]) * 1024 * 1024
    return {
        "settings": {
            "max_file_mb": stored["chat_attachment_max_file_mb"],
            "max_total_mb": stored["chat_attachment_max_total_mb"],
            "max_chars_per_doc": stored["chat_attachment_max_chars_per_doc"],
            "max_chars_total": stored["chat_attachment_max_chars_total"],
        },
        "effective": {
            "max_file_bytes": int(effective["chat_attachment_max_file_mb"]) * 1024 * 1024,
            "max_total_bytes": max_total_bytes,
            "max_chars_per_doc": effective["chat_attachment_max_chars_per_doc"],
            "max_chars_total": effective["chat_attachment_max_chars_total"],
        },
        "bounds": {
            "max_file_mb": list(CHAT_ATTACHMENT_MAX_FILE_MB_RANGE),
            "max_total_mb": list(CHAT_ATTACHMENT_MAX_TOTAL_MB_RANGE),
            "chars": list(CHAT_ATTACHMENT_CHARS_RANGE),
        },
    }


@router.get("/chat-attachments")
async def get_chat_attachment_settings():
    """Chat attachment policy. Readable by any user — the composer needs the
    caps to gate file picks client-side; only the PUT is admin-gated."""
    return _chat_attachments_payload()


@router.get("/persona-default")
async def get_persona_default() -> dict[str, Any]:
    """The persona a turn falls back to when the caller names none.

    Per user and not admin-gated: it changes the voice of this learner's own
    replies and nothing anyone else shares.
    """
    from deeptutor.services.settings.persona_default import (
        persona_default_settings,
    )

    return {"settings": persona_default_settings.get()}


@router.put("/persona-default")
async def update_persona_default(payload: PersonaDefaultUpdate) -> dict[str, Any]:
    from deeptutor.services.settings.persona_default import (
        persona_default_settings,
    )

    return {"settings": persona_default_settings.save(payload.default_persona)}


@router.put("/chat-attachments")
async def update_chat_attachment_settings(payload: ChatAttachmentSettingsUpdate):
    _require_settings_admin()
    service = get_runtime_settings_service()
    current = service.load_system(include_process_overrides=False)
    service.save_system(
        {
            **current,
            "chat_attachment_max_file_mb": payload.max_file_mb,
            "chat_attachment_max_total_mb": payload.max_total_mb,
            "chat_attachment_max_chars_per_doc": payload.max_chars_per_doc,
            "chat_attachment_max_chars_total": payload.max_chars_total,
        }
    )
    return _chat_attachments_payload()


def _document_parsing_payload() -> dict[str, Any]:
    """Return selectable parsers, their readiness and image preferences."""
    from deeptutor.services.parsing.engines.factory import (
        get_parser,
        list_engines,
    )

    service = get_runtime_settings_service()
    full = service.load_document_parsing(include_process_overrides=True)
    engines = full.get("engines", {})

    redacted: dict[str, Any] = {}
    for name, slice_ in engines.items():
        clean = dict(slice_)
        clean.pop("api_token", None)
        redacted[name] = clean

    readiness: dict[str, Any] = {}
    available = list_engines()
    for entry in available:
        try:
            parser = get_parser(entry["id"])
            report = parser.is_ready(parser.resolve_config())
            readiness[entry["id"]] = {
                "ready": report.ready,
                "reason": report.reason,
                "message": report.message,
            }
        except Exception:  # pragma: no cover - defensive
            continue

    return {
        "engine": full.get("engine"),
        "image_caption": bool(full.get("image_caption", False)),
        "image_description_model": full.get("image_description_model"),
        "engines": redacted,
        "available_engines": available,
        "readiness": readiness,
    }


@router.get("/document-parsing")
async def get_document_parsing_settings():
    _require_settings_admin()
    return _document_parsing_payload()


@router.get("/readiness")
async def get_settings_readiness():
    """Return the value-free cross-setting capability readiness matrix."""

    _require_settings_admin()
    from deeptutor.services.config.readiness import build_settings_readiness

    return await build_settings_readiness()


@router.get("/profile")
async def get_settings_profile():
    """Export effective settings with credentials and deployment values removed."""

    _require_settings_admin()
    return export_settings_profile()


@router.post("/profile/diff")
async def diff_settings_profile(payload: SettingsProfileImportPayload):
    """Review an imported profile without changing effective settings."""

    _require_settings_admin()
    try:
        return review_settings_profile_import(payload.model_dump())
    except SettingsProfileError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None


@router.get("/presets")
async def get_settings_presets():
    """List value-free starting points for settings configuration."""

    _require_settings_admin()
    return {
        "schema_version": SETTINGS_PRESETS_SCHEMA_VERSION,
        "presets": list_settings_presets(),
    }


@router.put("/document-parsing")
async def update_document_parsing_settings(payload: DocumentParsingUpdate):
    _require_settings_admin()
    service = get_runtime_settings_service()
    full = service.load_document_parsing(include_process_overrides=False)
    engines = {name: dict(slice_) for name, slice_ in full.get("engines", {}).items()}

    for name, update in (payload.engines or {}).items():
        if name not in engines:
            continue
        merged = dict(update or {})
        engines[name].update(merged)

    new_engine = payload.engine or full.get("engine")
    image_model = full.get("image_description_model")
    if "image_description_model" in payload.model_fields_set:
        image_model = (
            payload.image_description_model.model_dump()
            if payload.image_description_model is not None
            else None
        )
        if image_model is not None:
            from deeptutor.services.llm.image_description import resolve_image_description_config

            try:
                resolve_image_description_config(image_model)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    image_caption = (
        payload.image_caption
        if payload.image_caption is not None
        else bool(full.get("image_caption", False))
    )
    service.save_document_parsing(
        {
            "engine": new_engine,
            "image_caption": image_caption,
            "image_description_model": image_model,
            "engines": engines,
        }
    )
    return _document_parsing_payload()


@router.post("/document-parsing/test")
async def test_document_parsing(payload: DocumentParsingTest):
    """Check availability and readiness of a selectable parser."""
    _require_settings_admin()
    from deeptutor.services.parsing.engines.factory import (
        KNOWN_ENGINES,
        get_parser,
        is_engine_available,
    )

    service = get_runtime_settings_service()
    engine = payload.engine or service.load_document_parsing().get("engine") or ""
    # Cache-only engines (mineru, ovisocr, paddlevl) are not selectable parsers.
    if engine not in KNOWN_ENGINES or not is_engine_available(engine):
        return {"ok": False, "message": f"The '{engine}' parsing engine isn't installed."}
    try:
        parser = get_parser(engine)
        config = parser.resolve_config()
        report = parser.is_ready(config)
    except Exception as exc:  # noqa: BLE001 - surface as a test result
        return {"ok": False, "message": str(exc)}
    return {
        "ok": report.ready,
        "message": report.message or ("Ready to parse." if report.ready else "Not ready."),
    }


@router.get("/llm-options")
async def get_llm_options():
    if not get_current_user().is_admin:
        return await aallowed_llm_options()
    return list_llm_options(get_model_catalog_service().load())


@router.put("/catalog")
async def update_catalog(payload: CatalogPayload):
    _require_settings_admin()
    service = get_model_catalog_service()
    current = service.load()
    restored = restore_catalog_secrets(payload.catalog, current)
    proposed = reconcile_codex_catalog_update(current, restored)
    with _runtime_catalog_write():
        catalog = service.save(proposed)
    return {"catalog": redact_catalog_secrets(catalog)}


@router.post("/apply/registry")
async def apply_registry_edit(payload: RegistryEditPayload):
    """Apply one provider, model, or default edit to the live catalog."""
    _require_settings_admin()
    from deeptutor.services.settings.registry_edit import merge_registry_edit

    service = get_model_catalog_service()
    current = service.load()
    edit = payload.model_dump(exclude_none=True)
    try:
        proposed = merge_registry_edit(current, edit)
        proposed = reconcile_codex_catalog_update(current, proposed)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    with _runtime_catalog_write():
        service.apply(proposed)
    catalog = service.load()
    return {"catalog": redact_catalog_secrets(catalog)}


@router.post("/apply/provider")
async def apply_provider_edit(payload: ProviderEditPayload):
    """Save the provider on screen, preserving every unrelated live entry."""
    _require_settings_admin()
    from deeptutor.services.settings.provider_edit import merge_provider_edit

    service = get_model_catalog_service()
    current = service.load()
    try:
        proposed = merge_provider_edit(
            current,
            payload.service,
            payload.profile,
            connection=payload.connection,
            active_model_id=payload.active_model_id,
            activate=payload.activate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    reconciled = reconcile_codex_catalog_update(current, proposed)
    with _runtime_catalog_write():
        service.apply(reconciled)
    catalog = service.load()
    return {"catalog": redact_catalog_secrets(catalog)}


@router.post("/apply/service")
async def apply_catalog_service(payload: CatalogServicePayload):
    """Apply one model service while leaving other live services untouched."""

    _require_settings_admin()
    service = get_model_catalog_service()
    current = service.load()
    proposed = deepcopy(current)
    proposed.setdefault("services", {})[payload.service] = deepcopy(payload.config)
    restored = restore_catalog_secrets(proposed, current)
    if payload.service == "task" and payload.config.get("mode") == "reference":
        from deeptutor.services.model_selection import apply_llm_selection_to_catalog

        try:
            selection = payload.config.get("selection")
            if not selection or not selection.get("profile_id") or not selection.get("model_id"):
                raise ValueError("Choose a configured task model first.")
            apply_llm_selection_to_catalog(restored, selection)
        except (ValueError, AttributeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    reconciled = reconcile_codex_catalog_update(current, restored)
    with _runtime_catalog_write():
        runtime = service.apply(reconciled)
    catalog = service.load()

    return {
        "message": f"{payload.service} settings applied to runtime.",
        "catalog": redact_catalog_secrets(catalog),
        "runtime": runtime,
    }


@router.get("/search-usage")
async def get_search_usage() -> dict[str, Any]:
    """The default search chain: what is set up, and this month's use of the free quotas."""
    _require_settings_admin()
    from deeptutor.services.search.providers.auto import chain_status

    return await asyncio.to_thread(chain_status)


@router.post("/test-provider")
async def test_provider_connection(payload: ProviderProbePayload):
    """Test current form credentials, resolving masks from live settings by ID."""
    _require_settings_admin()
    from deeptutor.services.settings.provider_probe import probe_provider, probe_search_provider

    source = get_model_catalog_service().load()
    fields = payload.model_dump()
    if payload.connection_id:
        fields["id"] = payload.connection_id
        proposed = {"connections": [fields]}
        resolved = restore_catalog_secrets(proposed, source)["connections"][0]
    else:
        fields["id"] = payload.profile_id
        proposed = {"services": {payload.service: {"profiles": [fields]}}}
        resolved = restore_catalog_secrets(proposed, source)["services"][payload.service][
            "profiles"
        ][0]
    from deeptutor.services.keypool import primary_api_key

    key = primary_api_key(resolved.get("api_key"))
    headers = resolved.get("extra_headers") or {}
    if isinstance(headers, str):
        try:
            headers = json.loads(headers)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid extra headers JSON.") from exc
    if not isinstance(headers, dict) or any(not isinstance(v, str) for v in headers.values()):
        raise HTTPException(status_code=400, detail="Extra headers must contain text values.")
    if (
        (payload.api_key == CATALOG_SECRET_MASK and not key)
        or key == CATALOG_SECRET_MASK
        or any(v == CATALOG_SECRET_MASK for v in headers.values())
    ):
        raise HTTPException(
            status_code=400, detail="Saved credentials were not found. Enter the key again."
        )
    if payload.service == "search":
        return await probe_search_provider(
            payload.binding, payload.base_url, key, proxy=payload.proxy
        )
    return await probe_provider(
        payload.binding, payload.base_url, key, payload.api_format, headers, payload.api_version
    )


@router.post("/fetch-models")
async def fetch_models_from_provider(payload: FetchModelsPayload):
    """List selectable model IDs using the provider's own authentication.

    Thin HTTP surface over ``factory.fetch_models`` so the settings UI can
    populate a model picker. Copilot uses the caller's owner-private CLI login,
    not the profile's API key or base URL.
    """
    _require_settings_admin()
    from deeptutor.services.llm.factory import fetch_models as fetch_llm_models
    from deeptutor.services.provider_registry import canonical_provider_name

    base_url = (payload.base_url or "").strip()
    binding = (payload.binding or "").strip().lower() or "openai"
    canonical = canonical_provider_name(binding)
    is_copilot = canonical == "github_copilot"
    if not base_url and canonical not in {"codebuddy", "claude_code"} and not is_copilot:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="base_url is required for this provider.",
        )

    api_key = payload.api_key
    api_format = (payload.api_format or "").strip().lower()
    if is_copilot:
        base_url, api_key, api_format = "", None, "auto"
    elif payload.profile_id and (api_key == CATALOG_SECRET_MASK or not api_format):
        service = get_model_catalog_service().load().get("services", {}).get(payload.service, {})
        profile = next(
            (item for item in service.get("profiles", []) if item.get("id") == payload.profile_id),
            None,
        )
        if api_key == CATALOG_SECRET_MASK:
            api_key = profile.get("api_key") if profile else None
        if not api_format and profile:
            api_format = str(profile.get("api_format") or "")

    if canonical == "claude_code":
        from deeptutor.services.llm.provider_core.claude_code_provider import (
            fetch_claude_code_catalog,
        )

        return {"models": await fetch_claude_code_catalog()}

    try:
        model_ids = await fetch_llm_models(binding, base_url, api_key, api_format or "auto")
    except Exception as exc:  # noqa: BLE001 — surface any provider error as 502
        if is_copilot:
            # OAuth exceptions can contain credential-bearing URLs or responses.
            # Never echo or log their raw text at this public HTTP boundary.
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "Could not list GitHub Copilot models. "
                    "Ask your Gradus administrator to configure GitHub Copilot access "
                    "for this account, "
                    "then retry. If already logged in, check Copilot access and connectivity."
                ),
            ) from None
        logger.exception("Failed to fetch models from %s", base_url)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Provider request failed: {exc}",
        ) from exc

    return {"models": [{"id": model_id, "name": model_id} for model_id in model_ids]}


@router.post("/model-capabilities")
async def resolve_model_capabilities(payload: ModelCapabilitiesQuery):
    """What the built-in capability tables assume for one provider/model pair.

    The settings UI shows these as the value "Auto" resolves to next to each
    per-model override, so a user can see what they are overriding.
    """
    _require_settings_admin()
    from deeptutor.services.llm.capabilities import effective_capabilities

    binding = (payload.binding or "").strip().lower() or "openai"
    model = (payload.model or "").strip()
    return {
        "binding": binding,
        "model": model,
        "defaults": effective_capabilities(binding, model),
    }


@router.put("/theme")
async def update_theme(update: ThemeUpdate):
    patch_ui_settings(theme=update.theme)
    return {"theme": update.theme}


@router.put("/language")
async def update_language(update: LanguageUpdate):
    patch_ui_settings(language=update.language)
    return {"language": update.language}


@router.put("/voice-autoplay")
async def update_voice_autoplay(update: VoiceAutoplayUpdate):
    """Persist the global default for auto-playing chat replies via TTS.

    A personal UI preference (any authenticated user); the chat surface layers
    a per-session override on top of this value.
    """
    patch_ui_settings(voice_autoplay=update.voice_autoplay)
    return {"voice_autoplay": update.voice_autoplay}


@router.put("/voice-math-speak")
async def update_voice_math_speak(update: VoiceMathSpeakUpdate):
    """Persist whether TTS verbalizes LaTeX as spoken math.

    A personal UI preference (any authenticated user). The voice router reads
    this on each synthesis call; chat does not send a per-request override.
    Dollar-sign delimiters are stripped even when this is off.
    """
    patch_ui_settings(voice_math_speak=update.voice_math_speak)
    return {"voice_math_speak": update.voice_math_speak}


@router.put("/chat-response-timeout")
async def update_chat_response_timeout(update: ChatResponseTimeoutUpdate):
    """Persist how long the chat UI waits for a turn event before timing out.

    A personal UI preference (any authenticated user). The chat surface reads
    this user-adjustable timeout client-side.
    """
    patch_ui_settings(chat_response_timeout=update.chat_response_timeout)
    return {"chat_response_timeout": update.chat_response_timeout}


# The UI preferences a page can need before it knows who is asking. All three
# describe the person's own presentation and output choices; none of them say
# anything about how the deployment is configured.
PRESESSION_UI_FIELDS = ("theme", "language", "response_language")


@public_router.get("/ui")
async def get_ui_settings(
    accept_language: str | None = Header(default=None, alias="Accept-Language"),
    payload: Any = Depends(optional_auth),
):
    """Return UI preferences plus whether this account has chosen languages.

    Public by design, which is why it is a narrow projection rather than the
    saved ``ui`` blob. The app shell — and the statically prerendered auth
    pages, which have no session at all — read it during bootstrap. Anonymous
    visitors get Accept-Language defaults and never an account's saved value;
    authenticated callers also learn whether the account has an explicit
    language choice, so the browser only auto-selects and persists one when
    the account has never chosen. Theme rides along so pages can paint in the
    right palette instead of flashing.

    Everything else under ``ui`` (sidebar_nav_order, enabled_optional_tools,
    chat_response_timeout, …) describes what the deployment has turned on, so
    it stays behind auth: read it from the ``ui`` key of GET /settings.
    """
    authenticated = payload is not None
    if not authenticated:
        # A visitor without an account has no saved preference to read. Login
        # and registration pages follow the browser instead of whoever last
        # used this deployment's admin workspace.
        return {
            "theme": "system",
            **language_defaults_from_request(accept_language),
            "authenticated": False,
            "language_configured": False,
        }
    settings = load_ui_settings(accept_language=accept_language)
    return {
        **{field: settings.get(field) for field in PRESESSION_UI_FIELDS},
        "authenticated": authenticated,
        "language_configured": authenticated and language_preference_configured(),
    }


# Private: page presentation choices must never enter the public /ui payload.
def _page_customization() -> PageCustomization:
    return PageCustomization.from_stored(load_ui_settings().get("page_customization"))


@router.get("/page-customization")
async def get_page_customization():
    return _page_customization().model_dump()


def _save_page_section(section: str, value: BaseModel) -> dict[str, Any]:
    def update(stored):
        current = PageCustomization.from_stored(stored.get("page_customization"))
        setattr(current, section, value)
        return {**stored, "page_customization": current.model_dump()}

    atomic_update(_settings_file(), update)
    return _page_customization().model_dump()


@router.put("/page-customization/chat")
async def update_chat_page_customization(update: ChatPageCustomization):
    return _save_page_section("chat", update)


@router.put("/page-customization/learning")
async def update_learning_page_customization(update: LearningPageCustomization):
    return _save_page_section("learning", update)


@router.get("/display", response_model=DisplaySettings)
async def get_display_settings() -> DisplaySettings:
    """Read learning typography through the authenticated, request-scoped router."""
    return DisplaySettings(**resolve_display_settings(load_ui_settings()))


@router.put("/ui")
async def update_ui_settings(update: UISettingsUpdate):
    """Merge frontend partial update into current UI settings.

    Uses exclude_unset=True semantics so that only fields explicitly provided
    by the frontend override saved values. Fields not in the frontend payload
    (even if they equal the model defaults) are omitted from the merge.
    """
    dump = update.model_dump(exclude_unset=True)  # Only merge explicitly provided fields
    # Merged into the stored document, not into the defaults-merged view: saving
    # that view back would freeze today's defaults as this user's explicit
    # choices. The response keeps returning the merged view clients expect.
    patch_ui_settings(**dump)
    return load_ui_settings()


@router.post("/reset")
async def reset_settings():
    save_ui_settings(DEFAULT_UI_SETTINGS)
    return DEFAULT_UI_SETTINGS


@router.get("/themes")
async def get_themes():
    return {
        "themes": [
            {"id": "system", "name": "System"},
            {"id": "snow", "name": "Default"},
            {"id": "light", "name": "Cream"},
            {"id": "dark", "name": "Dark"},
            {"id": "glass", "name": "Glass"},
        ]
    }


@router.get("/sidebar")
async def get_sidebar_settings():
    current_ui = load_ui_settings()
    return {
        "description": current_ui.get(
            "sidebar_description", DEFAULT_UI_SETTINGS["sidebar_description"]
        ),
        "nav_order": current_ui.get("sidebar_nav_order", DEFAULT_UI_SETTINGS["sidebar_nav_order"]),
    }


@router.put("/sidebar/description")
async def update_sidebar_description(update: SidebarDescriptionUpdate):
    patch_ui_settings(sidebar_description=update.description)
    return {"description": update.description}


@router.put("/sidebar/nav-order")
async def update_sidebar_nav_order(update: SidebarNavOrderUpdate):
    patch_ui_settings(sidebar_nav_order=update.nav_order.model_dump())
    return {"nav_order": update.nav_order.model_dump()}


@router.put("/enabled-tools")
async def update_enabled_tools(update: EnabledToolsUpdate):
    sanitized = sanitize_enabled_tools(update.enabled_tools)
    patch_ui_settings(enabled_optional_tools=sanitized)
    return {"enabled_optional_tools": sanitized}


@router.post("/voice/voices")
async def list_voice_choices(payload: VoiceDiscoveryPayload):
    """Read live account voices for a selection without applying it."""
    _require_settings_admin()
    from deeptutor.services.voice.discovery import discover_voices

    service = get_model_catalog_service()
    current = service.load()
    catalog = service.resolve_connections(restore_catalog_secrets(payload.catalog, current))
    try:
        result = await discover_voices(catalog, payload.profile_id, payload.model_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        json.dumps(result), media_type="application/json", headers={"Cache-Control": "no-store"}
    )


@router.post(
    "/voice/preview",
    response_class=Response,
    responses={200: {"content": {"audio/wav": {}, "audio/mpeg": {}}}},
)
async def preview_voice(payload: VoicePreviewPayload) -> Response:
    """Audition the model being edited without saving or activating its catalog."""
    _require_settings_admin()
    from deeptutor.services.voice.base import VoiceProviderError, VoiceProviderTimeout
    from deeptutor.services.voice.preview import preview_failure_message, synthesize_preview

    service = get_model_catalog_service()
    current = service.load()
    catalog = restore_catalog_secrets(payload.catalog, current)
    catalog = service.resolve_connections(catalog)
    try:
        audio, content_type = await synthesize_preview(
            catalog, payload.profile_id, payload.model_id, payload.text,
            on_usage=voice_usage.record_voice_usage,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except VoiceProviderTimeout as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except VoiceProviderError as exc:
        raise HTTPException(
            status_code=502,
            detail=preview_failure_message(exc),
        ) from exc
    return Response(audio, media_type=content_type, headers={"Cache-Control": "no-store"})


@router.post("/services/{service}/preview")
async def preview_service(service: str, payload: ServicePreviewPayload):
    """Stream a real result from the selected configuration without applying it."""
    _require_settings_admin()
    from deeptutor.services.settings.service_preview import preview_events, validate_input
    from deeptutor.services.voice.discovery import selected_catalog

    try:
        audio = validate_input(service, payload.text, payload.audio, payload.content_type)
        catalog_service = get_model_catalog_service()
        current = catalog_service.load()
        catalog = catalog_service.resolve_connections(
            restore_catalog_secrets(payload.catalog, current)
        )
        selected_catalog(catalog, service, payload.profile_id, payload.model_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def stream():
        async for event in preview_events(
            catalog,
            service,
            payload.profile_id,
            payload.model_id,
            payload.text,
            audio,
            payload.content_type,
        ):
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.post("/tests/{service}/start")
async def start_service_test(service: str, payload: CatalogPayload | None = None):
    _require_settings_admin()
    catalog = None
    if payload is not None:
        catalog_service = get_model_catalog_service()
        current = catalog_service.load()
        catalog = restore_catalog_secrets(payload.catalog, current)
        catalog = catalog_service.resolve_connections(catalog)
    run = get_config_test_runner().start(service, catalog)
    return {"run_id": run.id}


@router.get("/tests/{service}/{run_id}/events")
async def stream_service_test_events(service: str, run_id: str, request: Request):
    _require_settings_admin()
    runner = get_config_test_runner()
    run = runner.get(run_id)

    async def event_stream():
        sent = 0
        while True:
            if await request.is_disconnected():
                return
            events = run.snapshot(sent)
            if events:
                for event in events:
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                sent += len(events)
                if events[-1]["type"] in {"completed", "failed"}:
                    return
            else:
                yield "event: heartbeat\ndata: {}\n\n"
            await asyncio.sleep(0.35)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.post("/tests/{service}/{run_id}/cancel")
async def cancel_service_test(service: str, run_id: str):
    _require_settings_admin()
    get_config_test_runner().cancel(run_id)
    return {"message": "Cancelled"}


@router.get("/tour/status")
async def tour_status():
    tour_cache = _tour_cache_file()
    if tour_cache.exists():
        try:
            cache = json.loads(tour_cache.read_text(encoding="utf-8"))
            return {
                "active": True,
                "status": cache.get("status", "unknown"),
                "launch_at": cache.get("launch_at"),
                "redirect_at": cache.get("redirect_at"),
            }
        except Exception:
            pass
    return {"active": False, "status": "none", "launch_at": None, "redirect_at": None}


class TourCompletePayload(BaseModel):
    catalog: dict[str, Any] | None = None
    test_results: dict[str, str] | None = None


@router.post("/tour/complete")
async def complete_tour(payload: TourCompletePayload | None = None):
    _require_settings_admin()
    service = get_model_catalog_service()
    current = service.load()
    catalog = (
        restore_catalog_secrets(payload.catalog, current)
        if payload and payload.catalog
        else current
    )
    with _runtime_catalog_write():
        applied = service.apply(catalog)
    now = int(time.time())
    launch_at = now + 3
    redirect_at = now + 5

    tour_cache = _tour_cache_file()
    if tour_cache.exists():
        try:
            cache = json.loads(tour_cache.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
        cache["status"] = "completed"
        cache["launch_at"] = launch_at
        cache["redirect_at"] = redirect_at
        if payload and payload.test_results:
            cache["test_results"] = payload.test_results
        tour_cache.write_text(json.dumps(cache, indent=2), encoding="utf-8")

    return {
        "status": "completed",
        "message": "Configuration saved. DeepTutor will restart shortly.",
        "launch_at": launch_at,
        "redirect_at": redirect_at,
        "runtime": applied,
    }


@router.post("/tour/reopen")
async def reopen_tour():
    return {
        "message": "Configure Gradus in Settings → Providers and Language models.",
        "command": "",
    }


@router.get("/usage", response_model=UsageStatistics)
async def get_usage_statistics(
    year: int = Query(..., ge=1970, le=9998),
    timezone: str = Query("UTC", max_length=100),
) -> UsageStatistics:
    from datetime import datetime
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    from deeptutor.services.session import get_session_store
    from deeptutor.services.session.usage_statistics import aggregate_usage

    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid timezone") from exc
    start = datetime(year, 1, 1, tzinfo=zone).timestamp()
    end = datetime(year + 1, 1, 1, tzinfo=zone).timestamp()
    from deeptutor.services.workspace import get_content_workspace_service
    from deeptutor.services.workspace.activity import data_activity
    from deeptutor.services.workspace.context import workspace_context
    from deeptutor.services.workspace.models import WorkspaceError

    records = []
    with data_activity():
        workspace_ids = [""] + [
            row["workspace_id"]
            for row in get_content_workspace_service()._catalog()
            if row.get("kind") == "workspace"
        ]
        for workspace_id in workspace_ids:
            try:
                with workspace_context(workspace_id):
                    records.extend(await get_session_store().usage_records(start, end))
            except WorkspaceError:
                continue
    from deeptutor.services.llm.usage_ledger import combined_usage_records

    combined = await asyncio.to_thread(combined_usage_records, records, start, end)
    return await asyncio.to_thread(aggregate_usage, combined, year=year, timezone=timezone)
