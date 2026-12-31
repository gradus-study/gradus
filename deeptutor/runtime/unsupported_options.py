"""Validate untyped request options against the current request fields."""

from collections.abc import Collection, Mapping
from typing import Any


def _validate_history_references(options: Mapping[str, Any]) -> None:
    for name in ("history_references", "historyReferences"):
        references = options.get(name)
        if references is None:
            continue
        if not isinstance(references, list) or any(
            not isinstance(reference, str) for reference in references
        ):
            raise RuntimeError(f"Unsupported option: {name} must be a list of strings")
        if any(reference.strip().startswith("partner:") for reference in references):
            raise RuntimeError("Unsupported option: partner history reference")


def validate_supported_options(
    options: Mapping[str, Any], *, allowed: Collection[str] | None = None
) -> None:
    if not isinstance(options, Mapping):
        raise RuntimeError("Unsupported option: options must be a mapping")
    if allowed is None:
        from deeptutor.core.turn_request import TurnRequest

        allowed = TurnRequest.model_fields
    unknown = options.keys() - set(allowed)
    if unknown:
        raise RuntimeError(f"Unsupported option: {', '.join(sorted(unknown))}")
    _validate_history_references(options)


def validate_context_metadata(options: Mapping[str, Any]) -> None:
    """Validate the serializable fields produced and consumed by the turn runtime."""
    validate_supported_options(
        options,
        allowed={
            "conversation_summary",
            "conversation_context_text",
            "history_token_count",
            "history_budget",
            "turn_id",
            "question_followup_context",
            "side_chat_context",
            "history_references",
            "question_notebook_references",
            "mastery_path_id",
            "mastery_mode",
            "mastery_session_mode",
            "mastery_card_grade",
            "mastery_card_skip",
            "mastery_card_answered",
            "mastery_snapshot",
            "course",
            "learner_message",
            "tm_abandoned_refs",
            "superseded_turn_id",
            "create_target",
            "question_bank_context",
            "active_persona",
            "llm_selection",
            "llm_model",
            "llm_provider",
            "llm_reasoning_effort",
            "capability_route",
            "source_index",
            "mastery_topic_source_index",
            "mcp_tools_filter",
        },
    )


def validate_config_options(capability: str | None, options: Mapping[str, Any]) -> None:
    from deeptutor.runtime.request_contracts import (
        CAPABILITY_REQUEST_SCHEMAS,
        get_capability_request_schema,
    )

    schemas = (
        [get_capability_request_schema(capability)]
        if capability
        else CAPABILITY_REQUEST_SCHEMAS.values()
    )
    keys = {key for schema in schemas for key in schema.get("properties", {})}
    validate_supported_options(
        options,
        allowed={*keys, "_resource_reuse", "_persistent_knowledge_bases"},
    )
