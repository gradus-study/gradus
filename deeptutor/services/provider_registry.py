# Modified by the Gradus project, 2026.
"""The generic model endpoint and its selectable wire formats."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    keywords: tuple[str, ...]
    env_key: str
    display_name: str = "Custom"
    backend: str = "openai_compat"
    env_extras: tuple[tuple[str, str], ...] = ()
    is_gateway: bool = False
    is_local: bool = False
    detect_by_key_prefix: str = ""
    detect_by_base_keyword: str = ""
    default_api_base: str = ""
    strip_model_prefix: bool = False
    supports_max_completion_tokens: bool = False
    supports_prompt_caching: bool = False
    supports_stream_options: bool = True
    model_overrides: tuple[tuple[str, dict[str, Any]], ...] = ()
    model_id_families: tuple[str, ...] = ()
    is_direct: bool = True
    thinking_style: str = ""
    reasoning_model_patterns: tuple[str, ...] = ()
    native_web_search_models: tuple[str, ...] = ()
    api_base_by_format: tuple[tuple[str, str], ...] = ()

    @property
    def mode(self) -> str:
        return "direct"

    @property
    def supports_wire_api_selection(self) -> bool:
        return True

    @property
    def api_formats(self) -> tuple[str, ...]:
        return ("auto", "openai_chat", "openai_responses", "anthropic")

    @property
    def default_api_format(self) -> str:
        return "auto"

    def default_api_base_for(self, api_format: str | None) -> str:
        return ""

    @property
    def label(self) -> str:
        return "Custom"


PROVIDERS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        "custom",
        (),
        "",
        model_overrides=tuple(
            (family, {"temperature": None}) for family in ("gpt-5", "o1", "o3", "o4")
        ),
        native_web_search_models=("deepseek-v4-flash", "deepseek-v4-pro"),
    ),
)
NANOBOT_LLM_PROVIDERS: tuple[str, ...] = ("custom",)
ANTHROPIC_EFFORT_BASED_FAMILIES: tuple[str, ...] = (
    "claude-opus-4-7",
    "claude-opus-4-8",
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-haiku-5",
    "claude-fable-5",
    "claude-mythos-5",
)

WireAPI = Literal["auto", "responses", "chat_completions"]
WIRE_API_VALUES: frozenset[str] = frozenset({"auto", "responses", "chat_completions"})
ApiFormat = Literal["auto", "openai_chat", "openai_responses", "anthropic"]
API_FORMAT_VALUES: frozenset[str] = frozenset(
    {"auto", "openai_chat", "openai_responses", "anthropic"}
)
OPENAI_API_FORMATS: tuple[str, ...] = ("auto", "openai_chat", "openai_responses")
_WIRE_API_BY_FORMAT: dict[str, WireAPI] = {
    "openai_responses": "responses",
    "openai_chat": "chat_completions",
}
_FORMAT_BY_WIRE_API: dict[str, ApiFormat] = {
    "responses": "openai_responses",
    "chat_completions": "openai_chat",
}


def find_by_name(name: str | None) -> ProviderSpec | None:
    return PROVIDERS[0] if name == "custom" else None


def normalize_wire_api(value: Any) -> WireAPI:
    normalized = str(value or "auto").strip().lower()
    return normalized if normalized in WIRE_API_VALUES else "auto"  # type: ignore[return-value]


def wire_api_for_provider(
    value: Any, provider: ProviderSpec | str | None
) -> WireAPI:
    spec = find_by_name(provider) if isinstance(provider, str) else provider
    return normalize_wire_api(value) if spec is not None else "auto"


def normalize_api_format(value: Any) -> ApiFormat:
    normalized = str(value or "auto").strip().lower()
    return normalized if normalized in API_FORMAT_VALUES else "auto"  # type: ignore[return-value]


def api_format_for_provider(
    value: Any, provider: ProviderSpec | str | None
) -> ApiFormat:
    spec = find_by_name(provider) if isinstance(provider, str) else provider
    requested = normalize_api_format(value)
    return requested if spec is not None else requested


def api_format_from_legacy(
    provider: ProviderSpec | str | None, wire_api: Any
) -> ApiFormat:
    return _FORMAT_BY_WIRE_API.get(normalize_wire_api(wire_api), "auto")


def wire_api_from_api_format(api_format: Any) -> WireAPI:
    return _WIRE_API_BY_FORMAT.get(normalize_api_format(api_format), "auto")


def effective_backend(spec: ProviderSpec | None, api_format: Any = "auto") -> str:
    if spec is not None and api_format_for_provider(api_format, spec) == "anthropic":
        return "anthropic"
    return "openai_compat"


def model_overrides_for(model: str | None, spec: ProviderSpec | None) -> dict[str, Any]:
    if spec is None:
        return {}
    normalized = (model or "").lower()
    for family, overrides in spec.model_overrides:
        if normalized == family or normalized.startswith(f"{family}-"):
            return dict(overrides)
    return {}


def strip_provider_prefix(model: str, spec: ProviderSpec | None) -> str:
    return model


__all__ = [
    "API_FORMAT_VALUES",
    "ANTHROPIC_EFFORT_BASED_FAMILIES",
    "ApiFormat",
    "OPENAI_API_FORMATS",
    "ProviderSpec",
    "PROVIDERS",
    "NANOBOT_LLM_PROVIDERS",
    "WIRE_API_VALUES",
    "WireAPI",
    "api_format_for_provider",
    "api_format_from_legacy",
    "effective_backend",
    "find_by_name",
    "model_overrides_for",
    "normalize_api_format",
    "normalize_wire_api",
    "strip_provider_prefix",
    "wire_api_for_provider",
    "wire_api_from_api_format",
]
