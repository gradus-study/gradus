# Modified by the Gradus project, 2026.
"""Stable identity rules for Mastery Path aggregates.

The path id used by the runtime, capability, tools, and persistence layer must
be resolved exactly once. Keeping that rule here prevents a turn from leasing
one path while the capability mutates another.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

_UNSAFE_ID_CHARS = re.compile(r"[^A-Za-z0-9_-]")


def sanitize_mastery_path_id(raw: str) -> str:
    """Return a storage-safe path id, falling back to ``default``."""
    cleaned = _UNSAFE_ID_CHARS.sub("_", str(raw or "")).strip("_")
    return cleaned or "default"


@dataclass(frozen=True, slots=True)
class MasteryPathBinding:
    """Resolved path identity and its lifecycle relationship to a session."""

    path_id: str
    owned_by_session: bool


def resolve_mastery_path_binding(
    *,
    configured_path_id: str = "",
    session_id: str = "",
) -> MasteryPathBinding:
    """Resolve explicit path -> session-owned fallback."""
    configured = str(configured_path_id or "").strip()
    if configured:
        return MasteryPathBinding(sanitize_mastery_path_id(configured), False)

    return MasteryPathBinding(
        sanitize_mastery_path_id(str(session_id or "default")),
        True,
    )


__all__ = [
    "MasteryPathBinding",
    "resolve_mastery_path_binding",
    "sanitize_mastery_path_id",
]
