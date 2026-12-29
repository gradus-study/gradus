# Modified by the Gradus project, 2026.
"""The generic model endpoint's interface-format vocabulary."""

from deeptutor.services.provider_registry import (
    api_format_for_provider,
    api_format_from_legacy,
    effective_backend,
    find_by_name,
    wire_api_from_api_format,
)


def test_only_custom_is_a_model_provider_and_it_exposes_all_formats() -> None:
    custom = find_by_name("custom")
    assert custom is not None
    assert custom.api_formats == (
        "auto",
        "openai_chat",
        "openai_responses",
        "anthropic",
    )
    for removed in ("openai", "anthropic", "openrouter", "ollama"):
        assert find_by_name(removed) is None


def test_custom_formats_select_their_protocol_backend() -> None:
    assert effective_backend(find_by_name("custom"), "anthropic") == "anthropic"
    assert effective_backend(find_by_name("custom"), "openai_responses") == "openai_compat"
    assert effective_backend(None, "anthropic") == "openai_compat"


def test_legacy_wire_format_and_explicit_format_mapping() -> None:
    assert api_format_from_legacy("custom", "responses") == "openai_responses"
    assert api_format_from_legacy("custom", "chat_completions") == "openai_chat"
    assert api_format_from_legacy("custom", "auto") == "auto"
    assert wire_api_from_api_format("openai_responses") == "responses"
    assert wire_api_from_api_format("openai_chat") == "chat_completions"
    assert wire_api_from_api_format("anthropic") == "auto"


def test_custom_accepts_the_four_formats_and_invalid_values_default_to_auto() -> None:
    assert api_format_for_provider("anthropic", "custom") == "anthropic"
    assert api_format_for_provider("openai_responses", "custom") == "openai_responses"
    assert api_format_for_provider("bogus", "custom") == "auto"
