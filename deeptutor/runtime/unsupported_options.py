"""Validate untyped request options against the current request fields."""

from collections.abc import Collection, Mapping
from typing import Any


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
    references = options.get("history_references")
    if isinstance(references, (str, bytes)):
        raise RuntimeError("Unsupported option: history_references must be a list")
    if any(str(reference).startswith("partner:") for reference in references or []):
        raise RuntimeError("Unsupported option: partner history reference")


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
