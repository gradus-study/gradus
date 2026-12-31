# Modified by the Gradus project, 2026.
"""Stable knowledge-base identifiers used by evidence storage and references."""

from __future__ import annotations

from deeptutor.core.errors import AccessError


def qualified_kb_id(name: str, workspace_id: str = "") -> str:
    """Return the established ID, preserving account:kb:<name> for default scope."""
    return f"workspace:{workspace_id}:kb:{name}" if workspace_id else f"account:kb:{name}"


def parse_kb_id(value: str) -> tuple[str, str] | None:
    if value.startswith("account:kb:"):
        return "", value[len("account:kb:") :]
    if value.startswith("workspace:"):
        prefix, separator, name = value.partition(":kb:")
        if separator and prefix[len("workspace:") :]:
            return prefix[len("workspace:") :], name
        raise AccessError(status_code=404, detail="Invalid knowledge resource reference")
    return None


def canonical_kb_id(value: str) -> str:
    """Preserve stored knowledge references without migration aliases."""
    return value
