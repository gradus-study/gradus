"""Reject retired options at untyped config, regenerate and engine entry points."""

from collections.abc import Mapping
from typing import Any


def validate_supported_options(options: Mapping[str, Any]) -> None:
    if not isinstance(options, Mapping):
        raise RuntimeError("Unsupported option: options must be a mapping")
    for name in (
        "consult_partner_id",
        "partner_discussion_group_id",
        "partner_group_references",
        "answer_by",
        "subagent_consult_budget",
        "mastery_answer",
        "mastery_skip",
        "masteryAnswer",
        "masterySkip",
    ):
        if name in options:
            raise RuntimeError(f"Unsupported option: {name}")
    references = options.get("history_references")
    if isinstance(references, (str, bytes)):
        raise RuntimeError("Unsupported option: history_references must be a list")
    if any(str(reference).startswith("partner:") for reference in references or []):
        raise RuntimeError("Unsupported option: partner history reference")
