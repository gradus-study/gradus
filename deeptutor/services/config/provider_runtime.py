# Modified by the Gradus project, 2026.
"""Nanobot-style normalized runtime configuration for DeepTutor."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from typing import Any

from deeptutor.services.model_selection import LLMSelection, apply_llm_selection_to_catalog
from deeptutor.services.provider_registry import (
    NANOBOT_LLM_PROVIDERS,
    PROVIDERS,
    ProviderSpec,
    api_format_for_provider,
    api_format_from_legacy,
    wire_api_for_provider,
    wire_api_from_api_format,
)
from deeptutor.services.voice.config import (
    AUTH_API_KEY_HEADER,
    AUTH_BEARER,
    STT_BASE64_JSON,
    STT_MULTIPART,
    STTConfig,
    TTSConfig,
    resolve_tts_request_timeout,
)

from .embedding_endpoint import (
    embedding_endpoint_validation_error,
    normalize_embedding_endpoint_for_display,
)
from .loader import load_config_with_main
from .model_catalog import (
    LLM_SHAPED_SERVICES,
    MODEL_CAPABILITY_KEYS,
    ModelCatalogService,
    get_model_catalog_service,
)
from .provider_links import resolve_profile_provider


@dataclass(frozen=True)
class SearchProviderSpec:
    """Single web-search-provider metadata entry.

    This table is the ONE place that decides what a search provider is: which
    connection fields it consumes (``requires_api_key`` / ``requires_base_url``),
    and whether it writes
    its own answer or needs :mod:`deeptutor.services.search.consolidation` to
    synthesize one (``supports_answer``).

    Missing credentials are always reported as a configuration error. No
    provider is silently selected when credentials are missing.

    The provider registry (``deeptutor/services/search/providers``), the
    Settings dropdown (``deeptutor/api/routers/settings.py``) and the web
    connection-field form all derive from this table — keep new providers here
    and they show up everywhere at once.
    """

    label: str
    requires_api_key: bool = False
    requires_base_url: bool = False
    supports_answer: bool = False


# Insertion order is the Settings dropdown order.
SEARCH_PROVIDERS: dict[str, SearchProviderSpec] = {
    "none": SearchProviderSpec(label="None"),
    # What runs when nothing is chosen; see ``default_search_chain``.
    "auto": SearchProviderSpec(label="Exa → Tavily"),
    "brave": SearchProviderSpec(label="Brave", requires_api_key=True),
    "tavily": SearchProviderSpec(label="Tavily", requires_api_key=True, supports_answer=True),
    "jina": SearchProviderSpec(label="Jina", requires_api_key=True),
    "searxng": SearchProviderSpec(label="SearXNG", requires_base_url=True),
    "google_browser_scraper": SearchProviderSpec(
        label="Google Browser Scraper", requires_base_url=True
    ),
    "you": SearchProviderSpec(label="You.com", requires_api_key=True),
    "perplexity": SearchProviderSpec(
        label="Perplexity",
        requires_api_key=True,
        supports_answer=True,
    ),
    "serper": SearchProviderSpec(label="Serper", requires_api_key=True),
    "serply": SearchProviderSpec(label="Serply", requires_api_key=True),
    "firecrawl": SearchProviderSpec(label="Firecrawl", requires_api_key=True),
    # China-hosted engines. Doubao is the one that writes its own answer: Ark
    # exposes web search only as a tool on a Doubao model, never standalone.
    "doubao": SearchProviderSpec(
        label="Doubao",
        requires_api_key=True,
        supports_answer=True,
    ),
    "bocha": SearchProviderSpec(label="Bocha", requires_api_key=True),
    "zhipu": SearchProviderSpec(label="Zhipu", requires_api_key=True),
    "qianfan": SearchProviderSpec(label="Baidu Qianfan", requires_api_key=True),
    "aliyun_iqs": SearchProviderSpec(label="Aliyun IQS", requires_api_key=True),
}

SUPPORTED_SEARCH_PROVIDERS = frozenset(SEARCH_PROVIDERS)
NONE_SEARCH_PROVIDER = "none"
# Exa runs only inside ``auto``, which watches its free quota; it has no entry of its own.
DEFAULT_SEARCH_PROVIDER = "auto"


def search_provider_spec(provider: str | None) -> SearchProviderSpec | None:
    """Look up a provider's spec, or ``None`` for an unknown name."""
    return SEARCH_PROVIDERS.get((provider or "").strip().lower())


def supported_search_providers_hint() -> str:
    """Human-readable provider list for error messages and CLI output."""
    return ", ".join(name for name in SEARCH_PROVIDERS if name != "none")


LLM_LOCALHOST_PROVIDERS: tuple[str, ...] = ()


@dataclass(frozen=True)
class EmbeddingProviderSpec:
    """Single embedding-provider metadata entry.

    Note on `default_api_base`: as of v1.3.0 this is the **fully-qualified
    embedding endpoint URL** (e.g. ``https://api.openai.com/v1/embeddings``),
    not a base. Adapters use the configured URL verbatim — no path appending.
    """

    label: str
    default_api_base: str
    keywords: tuple[str, ...]
    is_local: bool
    adapter: str = "openai_compat"
    mode: str = "standard"
    default_model: str = ""
    default_dim: int = 0
    # Per-provider cap on items per embedding request batch. Adapters/clients
    # clamp `batch_size` against this. SiliconFlow Qwen3 family caps at 32;
    # DashScope caps at 20; most others have generous limits.
    max_batch_items: int = 256
    # Whether the active default model supports multimodal `contents` input.
    multimodal: bool = False


EMBEDDING_PROVIDERS: dict[str, EmbeddingProviderSpec] = {
    "custom": EmbeddingProviderSpec(
        label="Custom",
        default_api_base="",
        keywords=(),
        is_local=False,
    )
}


@dataclass(frozen=True)
class VoiceProviderSpec:
    """Metadata for one TTS or STT provider entry.

    ``default_api_base`` is the provider's **API base** (e.g.
    ``https://api.openai.com/v1``); the voice adapter appends ``/audio/speech``
    or ``/audio/transcriptions``. ``adapter`` selects the HTTP adapter; the
    OpenAI-compatible cluster all share ``openai_compat`` and differ only by
    ``auth_style`` (Azure uses ``api-key``) and STT ``request_style``
    (OpenRouter uses base64-JSON).
    """

    label: str
    default_api_base: str
    adapter: str = "openai_compat"
    auth_style: str = AUTH_BEARER
    default_model: str = ""
    default_voice: str = ""  # TTS only
    request_style: str = STT_MULTIPART  # STT only
    is_local: bool = False


# Voice providers either use the shared OpenAI-compatible adapter or a native
# protocol adapter registered by name (DashScope and Volcengine Speech TTS/STT).
TTS_PROVIDERS: dict[str, VoiceProviderSpec] = {
    "xiaomi_mimo": VoiceProviderSpec(
        label="Xiaomi MiMo",
        default_api_base="https://api.xiaomimimo.com/v1",
        adapter="mimo_tts",
        default_model="mimo-v2.5-tts",
    ),
    "minimax": VoiceProviderSpec(
        label="MiniMax",
        default_api_base="https://api.minimax.io/v1",
        adapter="minimax",
        default_model="speech-2.8-hd",
    ),
    "volcengine_speech": VoiceProviderSpec(
        label="Volcengine Speech (Doubao)",
        default_api_base="https://openspeech.bytedance.com/api/v3",
        adapter="volcengine",
        default_model="seed-tts-2.0",
    ),
    "dashscope": VoiceProviderSpec(
        label="Aliyun DashScope",
        default_api_base="https://dashscope.aliyuncs.com/api/v1",
        adapter="dashscope",
        default_model="qwen3-tts-flash",
    ),
    "openai": VoiceProviderSpec(
        label="OpenAI",
        default_api_base="https://api.openai.com/v1",
        default_model="gpt-4o-mini-tts",
    ),
    "mistral": VoiceProviderSpec(
        label="Mistral (Voxtral TTS)",
        default_api_base="https://api.mistral.ai/v1",
        adapter="mistral_tts",
        default_model="voxtral-mini-tts-2603",
    ),
    "xai": VoiceProviderSpec(
        label="xAI (Grok Voice)",
        default_api_base="https://api.x.ai/v1",
        adapter="xai_tts",
        default_model="grok-tts",
        default_voice="eve",
    ),
    # Gemini TTS only speaks the native generateContent audio API, never the
    # OpenAI-compatible /audio/speech endpoint, so it gets its own adapter.
    "gemini": VoiceProviderSpec(
        label="Google Gemini",
        default_api_base="https://generativelanguage.googleapis.com/v1beta",
        adapter="gemini",
        default_model="gemini-2.5-flash-preview-tts",
    ),
    "openrouter": VoiceProviderSpec(
        label="OpenRouter",
        default_api_base="https://openrouter.ai/api/v1",
        adapter="openrouter_tts",
        default_model="openai/gpt-4o-mini-tts",
    ),
    "groq": VoiceProviderSpec(
        label="Groq",
        default_api_base="https://api.groq.com/openai/v1",
        default_model="canopylabs/orpheus-v1-english",
    ),
    "siliconflow": VoiceProviderSpec(
        label="SiliconFlow",
        default_api_base="https://api.siliconflow.cn/v1",
        default_model="FunAudioLLM/CosyVoice2-0.5B",
    ),
    "azure_openai": VoiceProviderSpec(
        label="Azure OpenAI",
        default_api_base="",
        auth_style=AUTH_API_KEY_HEADER,
        default_model="tts-1",
    ),
    "vllm": VoiceProviderSpec(
        label="vLLM / Local",
        default_api_base="http://localhost:8000/v1",
        default_model="",
        is_local=True,
    ),
    "custom": VoiceProviderSpec(
        label="OpenAI Compatible",
        default_api_base="",
        default_model="",
    ),
    # Edge's free read-aloud voices via the edge-tts package; no key, no endpoint.
    "edge": VoiceProviderSpec(
        label="Microsoft Edge (free)",
        default_api_base="",
        adapter="edge",
        default_model="edge-tts",
        default_voice="zh-CN-XiaoxiaoNeural",
        is_local=True,
    ),
}

STT_PROVIDERS: dict[str, VoiceProviderSpec] = {
    "volcengine_speech": VoiceProviderSpec(
        label="Volcengine Speech (Doubao)",
        default_api_base="https://openspeech.bytedance.com/api/v3",
        adapter="volcengine",
        default_model="bigmodel",
    ),
    # DashScope's native adapter speaks the Paraformer real-time WebSocket API,
    # which only accepts `paraformer-realtime-*` ids. `paraformer-v2` is a batch
    # transcription id and the handshake fails with "Model not found".
    "dashscope": VoiceProviderSpec(
        label="Aliyun DashScope",
        default_api_base="https://dashscope.aliyuncs.com/api/v1",
        adapter="dashscope",
        default_model="paraformer-realtime-v2",
    ),
    "openai": VoiceProviderSpec(
        label="OpenAI",
        default_api_base="https://api.openai.com/v1",
        default_model="gpt-4o-mini-transcribe",
    ),
    "mistral": VoiceProviderSpec(
        label="Mistral (Voxtral)",
        default_api_base="https://api.mistral.ai/v1",
        adapter="mistral_stt",
        default_model="voxtral-mini-latest",
    ),
    "xai": VoiceProviderSpec(
        label="xAI (Grok Voice)",
        default_api_base="https://api.x.ai/v1",
        adapter="xai_stt",
        default_model="grok-voice-transcribe-2.0",
    ),
    "openrouter": VoiceProviderSpec(
        label="OpenRouter",
        default_api_base="https://openrouter.ai/api/v1",
        default_model="openai/whisper-large-v3",
        request_style=STT_BASE64_JSON,
    ),
    "groq": VoiceProviderSpec(
        label="Groq",
        default_api_base="https://api.groq.com/openai/v1",
        default_model="whisper-large-v3-turbo",
    ),
    "siliconflow": VoiceProviderSpec(
        label="SiliconFlow",
        default_api_base="https://api.siliconflow.cn/v1",
        default_model="FunAudioLLM/SenseVoiceSmall",
    ),
    "azure_openai": VoiceProviderSpec(
        label="Azure OpenAI",
        default_api_base="",
        auth_style=AUTH_API_KEY_HEADER,
        default_model="whisper-1",
    ),
    "vllm": VoiceProviderSpec(
        label="vLLM / Local",
        default_api_base="http://localhost:8000/v1",
        default_model="",
        is_local=True,
    ),
    "custom": VoiceProviderSpec(
        label="OpenAI Compatible",
        default_api_base="",
        default_model="",
    ),
}

def _canonical_voice_provider(
    name: str | None, table: dict[str, VoiceProviderSpec], *, service: str
) -> str:
    key = (name or "").strip().lower().replace("-", "_")
    if not key:
        return "custom"
    if key not in table:
        raise ValueError(f"Unknown {service} voice provider {name!r}.")
    return key


@dataclass(slots=True)
class NormalizedProviderConfig:
    """Normalized provider configuration input."""

    name: str
    api_key: str | list[str] = ""
    api_base: str | None = None
    api_version: str | None = None
    extra_headers: dict[str, str] | None = None


@dataclass(slots=True)
class ResolvedLLMConfig:
    """Resolved runtime LLM config used by get_llm_config/factory."""

    model: str
    provider_name: str
    provider_mode: str
    binding_hint: str | None = None
    binding: str = "openai"
    api_key: str | list[str] = ""
    base_url: str | None = None
    effective_url: str | None = None
    api_version: str | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)
    wire_api: str = "auto"
    api_format: str = "auto"
    reasoning_effort: str | None = None
    context_window: int | None = None
    # The active model's explicit capability overrides (see MODEL_CAPABILITY_KEYS).
    capabilities: dict[str, bool] = field(default_factory=dict)


@dataclass(slots=True)
class ResolvedEmbeddingConfig:
    """Resolved runtime embedding config."""

    model: str
    provider_name: str
    provider_mode: str
    binding_hint: str | None = None
    binding: str = "openai"
    api_key: str | list[str] = ""
    base_url: str | None = None
    effective_url: str | None = None
    api_version: str | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)
    dimension: int = 0
    send_dimensions: bool | None = None
    request_timeout: int = 60
    batch_size: int = 10
    batch_delay: float = 0.0


@dataclass(slots=True)
class ResolvedSearchConfig:
    """Resolved runtime web-search config."""

    provider: str
    requested_provider: str
    api_key: str = ""
    base_url: str = ""
    max_results: int = 5
    proxy: str | None = None
    unsupported_provider: bool = False
    missing_credentials: bool = False

    @property
    def status(self) -> str:
        if self.unsupported_provider:
            return "unsupported"
        if self.missing_credentials:
            return "missing_credentials"
        return "ok"


def _as_str(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _model_provider_name(profile: dict[str, Any]) -> str:
    return _as_str(profile.get("binding")) or _as_str(profile.get("provider")) or "custom"


def _as_api_key(value: Any) -> str | list[str]:
    if isinstance(value, list):
        return [key for item in value if (key := _as_str(item))]
    return _as_str(value)


def _to_headers(value: Any) -> dict[str, str]:
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items() if str(k).strip() and v is not None}
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        if isinstance(parsed, dict):
            return {str(k): str(v) for k, v in parsed.items() if str(k).strip() and v is not None}
    return {}


def _load_catalog(catalog: dict[str, Any] | None) -> dict[str, Any]:
    if catalog is not None:
        return catalog
    return get_model_catalog_service().load()


def _with_personal_llm_profiles(catalog: dict[str, Any]) -> dict[str, Any]:
    """Add the current owner's own owner-bound LLM profiles to *catalog*.

    An ordinary user's owner-bound profile lives in their own catalog rather than
    the shared one (see :mod:`deeptutor.multi_user.personal_models`), so
    resolving a personal selection against the shared catalog alone would
    fail to find the profile it names. Imported lazily and guarded: the LLM
    layer must keep resolving in contexts where multi-user state is absent
    (CLI, tests, background jobs).
    """
    try:
        from deeptutor.multi_user.personal_models import merge_personal_llm_profiles

        return merge_personal_llm_profiles(catalog)
    except Exception:
        return catalog


def _model_capabilities(model: dict[str, Any] | None) -> dict[str, bool]:
    raw = (model or {}).get("capabilities")
    if not isinstance(raw, dict):
        return {}
    return {key: bool(raw[key]) for key in MODEL_CAPABILITY_KEYS if isinstance(raw.get(key), bool)}


def _register_catalog_capabilities(catalog: dict[str, Any]) -> None:
    """Publish every model's explicit capability overrides to the LLM tables.

    Runs on each resolution so an override removed in Settings stops applying
    without a restart. Imported lazily: ``deeptutor.services.llm`` imports this
    module for its config, so a module-level import would close a cycle.
    """
    from deeptutor.services.llm.capabilities import set_catalog_capability_overrides

    entries: list[tuple[str, str, dict[str, bool]]] = []
    for service_name in LLM_SHAPED_SERVICES:
        service = catalog.get("services", {}).get(service_name, {})
        for profile in service.get("profiles", []) or []:
            if not isinstance(profile, dict):
                continue
            binding = _as_str(profile.get("binding"))
            for model in profile.get("models", []) or []:
                if not isinstance(model, dict):
                    continue
                effective = resolve_profile_provider(catalog, service_name, profile, model)
                binding = _as_str(effective.get("binding"))
                overrides = _model_capabilities(model)
                if overrides:
                    entries.append((binding, _as_str(model.get("model")), overrides))
    set_catalog_capability_overrides(entries)


def _active_profile_and_model(
    catalog: dict[str, Any],
    service: ModelCatalogService,
    service_name: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    profile = service.get_active_profile(catalog, service_name)
    model = service.get_active_model(catalog, service_name)
    return profile, model


def _collect_provider_pool(catalog: dict[str, Any]) -> dict[str, NormalizedProviderConfig]:
    providers: dict[str, NormalizedProviderConfig] = {}
    llm_profiles = catalog.get("services", {}).get("llm", {}).get("profiles", [])
    for raw in llm_profiles:
        profile = resolve_profile_provider(
            catalog, "llm", raw, next(iter(raw.get("models", [])), None)
        )
        name = _model_provider_name(profile)
        if name != "custom":
            raise ValueError(
                f"Unknown LLM model provider {name!r}; only 'custom' is supported."
            )
        providers[name] = NormalizedProviderConfig(
            name=name,
            api_key=_as_api_key(profile.get("api_key")),
            api_base=_as_str(profile.get("base_url")) or None,
            api_version=_as_str(profile.get("api_version")) or None,
            extra_headers=_to_headers(profile.get("extra_headers")) or None,
        )
    return providers


def _choose_resolved_provider(
    *,
    hint: str | None,
    model: str,
    api_key: str | list[str],
    api_base: str | None,
    provider_pool: dict[str, NormalizedProviderConfig],
) -> ProviderSpec:
    if hint != "custom":
        raise ValueError(f"Unknown LLM model provider {hint!r}; only 'custom' is supported.")
    return PROVIDERS[0]


def resolve_llm_runtime_config(
    catalog: dict[str, Any] | None = None,
    *,
    service: ModelCatalogService | None = None,
    llm_selection: dict[str, Any] | LLMSelection | None = None,
    service_name: str = "llm",
) -> ResolvedLLMConfig:
    """Resolve active LLM config with TutorBot-style provider matching.

    ``service_name`` selects which catalog service supplies the profile and
    model. It is ``llm`` for everything the user drives; the ``task`` service
    is the same shape and stands in for it on the calls DeepTutor makes on its
    own. The provider pool it falls back to stays the LLM one either way —
    a task profile that names a bare model still resolves against the
    credentials configured for chat.
    """
    catalog_service = service or get_model_catalog_service()
    loaded = _with_personal_llm_profiles(_load_catalog(catalog))
    # Parse the payload once: ``apply_llm_selection_to_catalog`` would otherwise
    # re-parse it, so a malformed selection would be validated (and rejected)
    # from two places. ``from_payload`` is idempotent on an already-parsed value.
    if service_name == "task" and llm_selection is None:
        task = loaded.get("services", {}).get("task", {})
        if task.get("mode") == "reference":
            llm_selection = task.get("selection")
            if not llm_selection:
                raise ValueError("Choose a task model from a configured provider.")
            service_name = "llm"
        elif task.get("mode") == "inherit":
            service_name = "llm"
    selection = LLMSelection.from_payload(llm_selection)
    loaded = apply_llm_selection_to_catalog(loaded, selection)

    profile, model = _active_profile_and_model(loaded, catalog_service, service_name)
    if profile is not None:
        profile = resolve_profile_provider(loaded, service_name, profile, model)
    resolved_model = _as_str((model or {}).get("model"))

    binding_hint_raw = _model_provider_name(profile) if profile is not None else "custom"
    if binding_hint_raw != "custom":
        service_label = "task" if service_name == "task" else "LLM"
        raise ValueError(
            f"Unknown {service_label} model provider {binding_hint_raw!r}; "
            "only 'custom' is supported."
        )
    binding_hint = binding_hint_raw

    active_api_key = _as_api_key((profile or {}).get("api_key"))
    active_api_base = _as_str((profile or {}).get("base_url"))
    active_api_version = _as_str((profile or {}).get("api_version"))
    configured_wire_api = _as_str((profile or {}).get("wire_api")) or "auto"
    configured_api_format = (profile or {}).get("api_format")
    reasoning_effort = _as_str((model or {}).get("reasoning_effort")) or None
    # Per-conversation override (#641): an explicit reasoning_effort on the
    # caller's LLMSelection takes precedence over the profile/model default
    # resolved above. The model/global config value stays the fallback when
    # no override is present, preserving today's behavior.
    if selection is not None and selection.reasoning_effort:
        reasoning_effort = selection.reasoning_effort
    active_extra_headers = _to_headers((profile or {}).get("extra_headers"))
    context_window = _coerce_optional_int((model or {}).get("context_window"))
    if context_window is None:
        context_window = _coerce_optional_int((model or {}).get("context_window_tokens"))

    # Old diagnostics allowed users to adopt a guessed budget as model capacity.
    # Preserve manual/provider values, but retire those explicitly marked fallback.
    if (model or {}).get("context_window_source") == "default":
        context_window = None

    provider_pool = _collect_provider_pool(loaded)
    spec = _choose_resolved_provider(
        hint=binding_hint,
        model=resolved_model,
        api_key=active_api_key,
        api_base=active_api_base or None,
        provider_pool=provider_pool,
    )

    # Profiles written before ``api_format`` existed carry only ``wire_api``.
    # Settle the protocol before choosing its vendor-specific default address.
    if configured_api_format is None:
        api_format = api_format_from_legacy(spec, configured_wire_api)
    else:
        api_format = api_format_for_provider(configured_api_format, spec)
    wire_api = wire_api_for_provider(wire_api_from_api_format(api_format), spec)

    mapped = (
        None
        if (profile or {}).get("provider_ref") or (model or {}).get("provider_ref")
        else provider_pool.get(spec.name)
    )
    api_key = active_api_key or (mapped.api_key if mapped else "")
    api_base = active_api_base or ((mapped.api_base or "") if mapped else "")
    api_version = active_api_version or ((mapped.api_version or "") if mapped else "")
    if not api_base:
        api_base = spec.default_api_base_for(api_format)
    if not api_key and spec.is_local:
        api_key = "sk-no-key-required"
    extra_headers = active_extra_headers or ((mapped.extra_headers or {}) if mapped else {})
    _register_catalog_capabilities(loaded)

    return ResolvedLLMConfig(
        model=resolved_model,
        provider_name=spec.name,
        provider_mode=spec.mode,
        binding_hint=binding_hint,
        binding=spec.name,
        api_key=api_key,
        base_url=api_base or None,
        effective_url=api_base or None,
        api_version=api_version or None,
        extra_headers=extra_headers,
        wire_api=wire_api,
        api_format=api_format,
        reasoning_effort=reasoning_effort,
        context_window=context_window,
        capabilities=_model_capabilities(model),
    )


def _collect_embedding_provider_pool(
    catalog: dict[str, Any],
) -> dict[str, NormalizedProviderConfig]:
    providers: dict[str, NormalizedProviderConfig] = {}
    embedding_profiles = catalog.get("services", {}).get("embedding", {}).get("profiles", [])
    for raw in embedding_profiles:
        profile = resolve_profile_provider(
            catalog, "embedding", raw, next(iter(raw.get("models", [])), None)
        )
        name = _model_provider_name(profile)
        if name != "custom":
            raise ValueError(
                f"Unknown embedding model provider {name!r}; only 'custom' is supported."
            )
        providers[name] = NormalizedProviderConfig(
            name=name,
            api_key=_as_api_key(profile.get("api_key")),
            api_base=_as_str(profile.get("base_url")) or None,
            api_version=_as_str(profile.get("api_version")) or None,
            extra_headers=_to_headers(profile.get("extra_headers")) or None,
        )
    return providers


def _resolve_embedding_dimension(value: Any, default: int = 0) -> int:
    """Parse the dimension value. Returns 0 when unknown/unparseable.

    A value of 0 means "use the provider's native default" downstream;
    test_runner auto-fills the catalog with the actual response dim on
    first successful connection test.
    """
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return default
    return parsed


def _coerce_optional_bool(value: Any) -> bool | None:
    """Parse a tri-state bool from catalog values.

    Returns ``True``/``False`` for explicit values and ``None`` for missing,
    empty, or unrecognised inputs (which means "use the default behaviour").
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if not text:
        return None
    if text in {"true", "1", "yes", "on"}:
        return True
    if text in {"false", "0", "no", "off"}:
        return False
    return None


def _coerce_optional_int(value: Any) -> int | None:
    """Parse a positive int from catalog values, returning ``None`` when unset."""
    if value is None:
        return None
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _resolve_embedding_provider(
    *,
    hint: str | None,
    model: str,
    api_base: str | None,
    provider_pool: dict[str, NormalizedProviderConfig],
) -> str:
    if hint and hint != "custom":
        raise ValueError(
            f"Unknown embedding model provider {hint!r}; only 'custom' is supported."
        )
    return "custom"


def resolve_embedding_runtime_config(
    catalog: dict[str, Any] | None = None,
    *,
    service: ModelCatalogService | None = None,
) -> ResolvedEmbeddingConfig:
    """Resolve active embedding config using provider-runtime normalization."""
    catalog_service = service or get_model_catalog_service()
    loaded = _load_catalog(catalog)
    profile, model = _active_profile_and_model(loaded, catalog_service, "embedding")
    if profile is not None:
        profile = resolve_profile_provider(loaded, "embedding", profile, model)
    resolved_model = _as_str((model or {}).get("model"))
    if not resolved_model:
        raise ValueError(
            "No active embedding model is configured. Set it in Settings > Embedding models."
        )

    binding_hint = _model_provider_name(profile) if profile is not None else "custom"
    if binding_hint != "custom":
        raise ValueError(
            f"Unknown embedding model provider {binding_hint!r}; only 'custom' is supported."
        )

    active_api_key = _as_api_key((profile or {}).get("api_key"))
    active_api_base = _as_str((profile or {}).get("base_url"))
    active_api_version = _as_str((profile or {}).get("api_version"))
    active_extra_headers = _to_headers((profile or {}).get("extra_headers"))
    # Default 0 means "not yet known" — the test_runner auto-fills on first
    # successful connection. Adapters/clients should treat 0 as "let the
    # provider use its native default". 3072 used to be hard-coded here, which
    # forced every non-OpenAI provider to fail dim validation on first use.
    dimension = _resolve_embedding_dimension((model or {}).get("dimension") or 0, default=0)
    # ``None`` means "fall back to adapter heuristic".
    send_dimensions = _coerce_optional_bool((model or {}).get("send_dimensions"))

    provider_pool = _collect_embedding_provider_pool(loaded)
    provider_name = _resolve_embedding_provider(
        hint=binding_hint,
        model=resolved_model,
        api_base=active_api_base or None,
        provider_pool=provider_pool,
    )
    spec = EMBEDDING_PROVIDERS[provider_name]
    mapped = (
        None
        if (profile or {}).get("provider_ref") or (model or {}).get("provider_ref")
        else provider_pool.get(provider_name)
    )

    api_key = active_api_key or (mapped.api_key if mapped else "")
    api_base = active_api_base or ((mapped.api_base or "") if mapped else "")
    if not api_base:
        api_base = spec.default_api_base
    api_version = active_api_version or ((mapped.api_version or "") if mapped else "")
    extra_headers = active_extra_headers or ((mapped.extra_headers or {}) if mapped else {})

    return ResolvedEmbeddingConfig(
        model=resolved_model,
        provider_name=provider_name,
        provider_mode=spec.mode,
        binding_hint=binding_hint,
        binding=provider_name,
        api_key=api_key,
        base_url=api_base or None,
        effective_url=api_base or None,
        api_version=api_version or None,
        extra_headers=extra_headers,
        dimension=dimension,
        send_dimensions=send_dimensions,
        request_timeout=60,
        # Some providers (e.g. Volcengine Ark plan tier) enforce very low RPM limits;
        # allow per-profile batch_size/batch_delay in the embedding profile, defaults unchanged
        batch_size=_clamp_batch_size(profile),
        batch_delay=_clamp_batch_delay(profile),
    )


def _coerce_optional_float(value: Any) -> float | None:
    """Parse a positive float from catalog values, returning ``None`` when unset."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def resolve_tts_runtime_config(
    catalog: dict[str, Any] | None = None,
    *,
    service: ModelCatalogService | None = None,
) -> TTSConfig:
    """Resolve the active text-to-speech config from the model catalog."""
    catalog_service = service or get_model_catalog_service()
    loaded = _load_catalog(catalog)
    profile, model = _active_profile_and_model(loaded, catalog_service, "tts")
    resolved_model = _as_str((model or {}).get("model"))
    if not resolved_model:
        raise ValueError("No active TTS model is configured. Set it in Settings > Voice.")

    provider = _canonical_voice_provider(
        _as_str((profile or {}).get("binding")), TTS_PROVIDERS, service="TTS"
    )
    spec = TTS_PROVIDERS[provider]
    api_base = _as_str((profile or {}).get("base_url")) or spec.default_api_base
    api_key = _as_str((profile or {}).get("api_key"))
    if not api_key and spec.is_local:
        api_key = "sk-no-key-required"
    from deeptutor.services.voice.options import voice_model_options

    options = voice_model_options(provider, "tts", resolved_model)
    voice = _as_str((model or {}).get("voice"))
    response_format = _as_str((model or {}).get("response_format")) or options["formats"][0]
    raw_speed = (model or {}).get("speed")
    speed = _coerce_optional_float(raw_speed)
    if raw_speed not in (None, "") and speed is None:
        raise ValueError("Speech speed must be a positive number.")
    limits = options.get("speed")
    if speed is not None and limits and not limits["min"] <= speed <= limits["max"]:
        raise ValueError(f"Speech speed must be between {limits['min']} and {limits['max']}.")

    return TTSConfig(
        model=resolved_model,
        provider_name=provider,
        adapter=spec.adapter,
        auth_style=spec.auth_style,
        api_key=api_key,
        app_id=_as_str((profile or {}).get("app_id")),
        resource_id=_as_str((model or {}).get("resource_id")),
        base_url=api_base,
        api_version=_as_str((profile or {}).get("api_version")) or None,
        extra_headers=_to_headers((profile or {}).get("extra_headers")),
        voice=voice,
        response_format=response_format,
        speed=speed,
        language=_as_str((model or {}).get("language")) or None,
        sample_rate=int((model or {}).get("sample_rate") or 24000),
        instructions=_as_str((model or {}).get("instructions")),
        max_input_chars=options.get("max_input_chars", 4096),
        request_timeout=resolve_tts_request_timeout((model or {}).get("request_timeout")),
    )


def resolve_stt_runtime_config(
    catalog: dict[str, Any] | None = None,
    *,
    service: ModelCatalogService | None = None,
) -> STTConfig:
    """Resolve the active speech-to-text config from the model catalog."""
    catalog_service = service or get_model_catalog_service()
    loaded = _load_catalog(catalog)
    profile, model = _active_profile_and_model(loaded, catalog_service, "stt")
    resolved_model = _as_str((model or {}).get("model"))
    if not resolved_model:
        raise ValueError("No active STT model is configured. Set it in Settings > Voice.")

    provider = _canonical_voice_provider(
        _as_str((profile or {}).get("binding")), STT_PROVIDERS, service="STT"
    )
    spec = STT_PROVIDERS[provider]
    api_base = _as_str((profile or {}).get("base_url")) or spec.default_api_base
    api_key = _as_str((profile or {}).get("api_key"))
    if not api_key and spec.is_local:
        api_key = "sk-no-key-required"

    return STTConfig(
        model=resolved_model,
        provider_name=provider,
        adapter=spec.adapter,
        request_style=spec.request_style,
        auth_style=spec.auth_style,
        api_key=api_key,
        app_id=_as_str((profile or {}).get("app_id")),
        resource_id=_as_str((model or {}).get("resource_id")),
        base_url=api_base,
        api_version=_as_str((profile or {}).get("api_version")) or None,
        extra_headers=_to_headers((profile or {}).get("extra_headers")),
        language=_as_str((model or {}).get("language")) or None,
    )



def _resolve_search_max_results(
    catalog: dict[str, Any], default: int = 5, *, service: ModelCatalogService | None = None
) -> int:
    profile = (service or get_model_catalog_service()).get_active_profile(catalog, "search") or {}
    raw = profile.get("max_results")
    if raw is not None:
        try:
            value = int(raw)
            return max(1, min(value, 10))
        except (TypeError, ValueError):
            pass
    try:
        settings = load_config_with_main("main.yaml")
    except Exception:
        return default
    tools = settings.get("tools", {}) if isinstance(settings, dict) else {}
    web_search = tools.get("web_search", {}) if isinstance(tools, dict) else {}
    if isinstance(web_search, dict):
        raw = web_search.get("max_results")
        if raw is not None:
            try:
                value = int(raw)
                return max(1, min(value, 10))
            except (TypeError, ValueError):
                pass
    web = tools.get("web", {}) if isinstance(tools, dict) else {}
    search = web.get("search", {}) if isinstance(web, dict) else {}
    raw = search.get("max_results") if isinstance(search, dict) else None
    if raw is None:
        return default
    try:
        value = int(raw)
        return max(1, min(value, 10))
    except (TypeError, ValueError):
        return default


def _search_profiles(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    profiles = catalog.get("services", {}).get("search", {}).get("profiles", [])
    return [
        resolve_profile_provider(catalog, "search", profile)
        for profile in profiles
        if isinstance(profile, dict) and not profile.get("provider_only")
    ]


def search_provider_credentials(
    provider: str,
    catalog: dict[str, Any] | None = None,
    *,
    service: ModelCatalogService | None = None,
) -> tuple[str, str]:
    """Return ``(api_key, base_url)`` from the search profile targeting *provider*.

    Search profiles are a list, so several providers can stay configured side by
    side with only one active. Looking credentials up by provider is what keeps a
    non-active provider from reaching for whatever key the active profile holds
    (which used to send e.g. a Brave key to Tavily). The active profile wins when
    it matches; otherwise the first profile naming the provider supplies them.
    """
    name = (provider or "").strip().lower()
    if not name:
        return "", ""
    catalog_service = service or get_model_catalog_service()
    loaded = _load_catalog(catalog)
    active = catalog_service.get_active_profile(loaded, "search") or {}
    for profile in (active, *_search_profiles(loaded)):
        if _as_str(profile.get("provider")).lower() == name:
            return _as_str(profile.get("api_key")), _as_str(profile.get("base_url"))
    return "", ""


def search_missing_credential(provider: str, api_key: str, base_url: str) -> str | None:
    """Name the connection field *provider* needs but does not have."""
    spec = search_provider_spec(provider)
    if spec is None:
        return None
    if spec.requires_api_key and not api_key:
        return "api_key"
    if spec.requires_base_url and not base_url:
        return "base_url"
    return None


def search_fallback_candidates(
    requested: str,
    catalog: dict[str, Any] | None = None,
) -> list[str]:
    """Ordered providers to try after *requested* fails at runtime.

    A rate-limited or unreachable search engine should cost the query its first
    choice, not the whole turn. Candidates are the user's other fully-configured
    search profiles (they opted into those providers by configuring them), then
    the credential-free fallback. Providers whose credentials are missing never
    enter the chain, and ``none`` — an explicit "search is off" — is excluded.
    """
    name = (requested or "").strip().lower()
    loaded = _load_catalog(catalog)
    candidates: list[str] = []
    for profile in _search_profiles(loaded):
        provider = _as_str(profile.get("provider")).lower()
        spec = search_provider_spec(provider)
        if spec is None or provider in {NONE_SEARCH_PROVIDER, name} or provider in candidates:
            continue
        if search_missing_credential(
            provider, _as_str(profile.get("api_key")), _as_str(profile.get("base_url"))
        ):
            continue
        candidates.append(provider)
    return candidates


@dataclass(frozen=True, slots=True)
class SearchChainStep:
    """One provider of the default chain, with what it needs to run."""

    provider: str
    api_key: str = field(repr=False)


def default_search_chain() -> list[SearchChainStep]:
    """Exa, then Tavily, each only if its key is set. The keys come from the environment only."""
    return [
        SearchChainStep(name, api_key=key)
        for name, variable in (("exa", "EXA_API_KEY"), ("tavily", "TAVILY_API_KEY"))
        if (key := os.environ.get(variable, "").strip())
    ]


def resolve_search_runtime_config(
    catalog: dict[str, Any] | None = None,
    *,
    service: ModelCatalogService | None = None,
) -> ResolvedSearchConfig:
    """Resolve the active web-search configuration.

    Without a saved search profile the default chain runs, if any part of it is set up. A profile
    that names ``none`` still switches web search off.
    """
    catalog_service = service or get_model_catalog_service()
    loaded = _load_catalog(catalog)
    profile = catalog_service.get_active_profile(loaded, "search") or {}

    requested_provider = _as_str(profile.get("provider")).lower()
    chain_ready = requested_provider in {"", DEFAULT_SEARCH_PROVIDER} and bool(
        default_search_chain()
    )
    if not requested_provider:
        requested_provider = DEFAULT_SEARCH_PROVIDER if chain_ready else NONE_SEARCH_PROVIDER
    provider = requested_provider
    api_key = _as_str(profile.get("api_key"))
    base_url = _as_str(profile.get("base_url"))
    proxy = _as_str(profile.get("proxy")) or None
    max_results = _resolve_search_max_results(loaded, service=catalog_service)

    spec = search_provider_spec(provider)
    if spec is None:
        return ResolvedSearchConfig(
            provider=provider,
            requested_provider=requested_provider,
            api_key=api_key,
            base_url=base_url,
            max_results=max_results,
            proxy=proxy,
            unsupported_provider=True,
        )

    if provider == NONE_SEARCH_PROVIDER:
        return ResolvedSearchConfig(
            provider=NONE_SEARCH_PROVIDER,
            requested_provider=NONE_SEARCH_PROVIDER,
            api_key="",
            base_url="",
            max_results=max_results,
            proxy=proxy,
        )

    if provider == DEFAULT_SEARCH_PROVIDER:
        missing = not chain_ready
    else:
        missing = bool(search_missing_credential(provider, api_key, base_url))
    return ResolvedSearchConfig(
        provider=provider,
        requested_provider=requested_provider,
        api_key=api_key,
        base_url=base_url,
        max_results=max_results,
        proxy=proxy,
        unsupported_provider=False,
        missing_credentials=missing,
    )


__all__ = [
    "SUPPORTED_SEARCH_PROVIDERS",
    "SEARCH_PROVIDERS",
    "SearchProviderSpec",
    "search_provider_spec",
    "search_provider_credentials",
    "search_missing_credential",
    "search_fallback_candidates",
    "DEFAULT_SEARCH_PROVIDER",
    "SearchChainStep",
    "default_search_chain",
    "supported_search_providers_hint",
    "NANOBOT_LLM_PROVIDERS",
    "EmbeddingProviderSpec",
    "EMBEDDING_PROVIDERS",
    "VoiceProviderSpec",
    "TTS_PROVIDERS",
    "STT_PROVIDERS",
    "resolve_tts_runtime_config",
    "resolve_stt_runtime_config",
    "embedding_endpoint_validation_error",
    "normalize_embedding_endpoint_for_display",
    "NormalizedProviderConfig",
    "ResolvedLLMConfig",
    "ResolvedEmbeddingConfig",
    "ResolvedSearchConfig",
    "LLM_LOCALHOST_PROVIDERS",
    "resolve_llm_runtime_config",
    "resolve_embedding_runtime_config",
    "resolve_search_runtime_config",
]


def _clamp_batch_size(profile: dict | None) -> int:
    try:
        return max(1, int((profile or {}).get("batch_size", 10)))
    except Exception:
        return 10


def _clamp_batch_delay(profile: dict | None) -> float:
    try:
        return max(0.0, float((profile or {}).get("batch_delay", 0.0)))
    except Exception:
        return 0.0
