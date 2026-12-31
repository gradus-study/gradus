# Modified by the Gradus project, 2026.
"""Canonical workspace ownership stored on chat sessions.

Workspace ownership is durable session metadata; ``capability`` is only the
action selected for one turn.  Older records predate that split and therefore
need a one-time upgrade before clients can safely rely on ``workspace_mode``.
"""

from __future__ import annotations

from typing import Any

WORKSPACE_MODE_MASTERY = "mastery_path"
WORKSPACE_MODES = frozenset({WORKSPACE_MODE_MASTERY})


def validate_session_preferences(preferences: dict[str, Any]) -> None:
    """Check saved turn choices and session-owned organization fields before replay."""
    from deeptutor.runtime.unsupported_options import validate_supported_options

    validate_supported_options(
        preferences,
        allowed={
            "capability",
            "tools",
            "knowledge_bases",
            "language",
            "persona",
            "skills",
            "mcp",
            "llm_selection",
            "history_references",
            "question_notebook_references",
            "memory_references",
            "create_target",
            "mastery_path_id",
            "mastery_session_mode",
            "workspace_mode",
            "workspace_id",
            "workspace_dependencies",
            "selected_branches",
            "legacy_chat_settings",
            "legacy_migrated",
            "import",
            "parent_session_id",
            "session_kind",
            "pinned",
            "archived",
            "tutor_scope",
            "tutor_selected_text",
            "tutor_source_message_id",
            "tutor_source_backfill_attempted",
        },
    )


def upgrade_workspace_preferences(value: Any) -> dict[str, Any]:
    """Return preferences with an unambiguous legacy workspace made explicit.

    Only records that do not yet contain ``workspace_mode`` are candidates.
    An explicit empty value means the user left the workspace and must not be
    reconstructed from stale ids.  Association ids alone are also insufficient:
    a normal chat can retain one for references without belonging to that
    product surface.
    """

    preferences = dict(value) if isinstance(value, dict) else {}
    if "workspace_mode" in preferences:
        return preferences

    capability = str(preferences.get("capability") or "").strip()
    mastery_path_id = str(preferences.get("mastery_path_id") or "").strip()
    if capability == WORKSPACE_MODE_MASTERY and mastery_path_id:
        preferences["workspace_mode"] = WORKSPACE_MODE_MASTERY
    return preferences


__all__ = [
    "WORKSPACE_MODE_MASTERY",
    "WORKSPACE_MODES",
    "upgrade_workspace_preferences",
    "validate_session_preferences",
]
