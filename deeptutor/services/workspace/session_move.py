# Modified by the Gradus project, 2026.
"""Move conversations with the same verified, recoverable data migration path."""

from __future__ import annotations

import json

from deeptutor.services.path_service import get_path_service
from deeptutor.services.workspace.context import current_workspace_id, workspace_context
from deeptutor.services.workspace.data_migration import (
    _journal_root,
    _sessions,
    migrate_data,
    preview,
)
from deeptutor.services.workspace.models import WorkspaceError


def move_chat(session_id: str, target_id: str) -> dict:
    source_id = current_workspace_id()
    rows = _sessions(get_path_service())
    if session_id not in {row["id"] for row in rows}:
        raise WorkspaceError("Conversation not found.")
    if source_id != target_id:
        plan = preview(source_id, target_id, ["chat"], session_ids={session_id})
        learning = set(plan["features"]) - {"chat", "outputs", "presentations", "attachments"}
        if learning:
            raise WorkspaceError(
                "This conversation is linked to learning data. Move its complete bundle from Settings → Data migration."
            )
        migrate_data(source_id, target_id, ["chat"], session_ids={session_id})
    from deeptutor.services.session.ports import session_reader_factory

    row = session_reader_factory().sync_reader(target_id).get_session(session_id)
    return {**row, "preferences": dict(row["preferences"].values)} if row else None


def migrate_legacy_bindings() -> int:
    """Adopt pre-isolation history in the default workspace, without moving files.

    The old binding selected a tool folder, not a data partition. Splitting it
    would sever learning references. Preserve the original binding for audit
    and normalize once; users can move complete bundles with migration preview.
    """
    from deeptutor.services.file_io import atomic_write_json, read_text
    from deeptutor.services.workspace.activity import data_activity

    marker = _journal_root() / "default-adoption-v1.json"
    if marker.exists():
        return 0
    with data_activity(exclusive=True), workspace_context():
        from deeptutor.services.workspace.data_migration import assert_no_pending_recovery

        assert_no_pending_recovery(reject_unreadable=True)
        if marker.exists():
            return 0
        paths = get_path_service()
        original = []
        backup = marker.with_name("default-adoption-backup.json")

        def save_original(rows):
            previous = json.loads(read_text(backup)) if backup.exists() else []
            merged = {row["id"]: row for row in rows}
            merged.update({row["id"]: row for row in previous})
            atomic_write_json(backup, list(merged.values()))

        from deeptutor.services.session.ports import session_workspace_operations

        count = session_workspace_operations().adopt_legacy_bindings(
            paths.get_chat_history_db(),
            save_original=save_original,
        )
        atomic_write_json(marker, {"version": 1, "sessions": count})
        return count
