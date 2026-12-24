# Modified by the Gradus project, 2026.
"""Feature-level dependency closure over durable learning references."""

from __future__ import annotations

from contextlib import closing
import json
import logging
import sqlite3

from deeptutor.services.file_io import read_text

_LOGGER = logging.getLogger(__name__)

MODES = {
    "mastery_path": "learning",
}


def _warn(warnings: list[str] | None, message: str) -> None:
    """Unreadable sources stay skipped, but each skip is surfaced exactly once."""
    if warnings is not None and message in warnings:
        return
    _LOGGER.warning("%s", message)
    if warnings is not None:
        warnings.append(message)


def _preferences(row):
    prefs = json.loads(row.get("preferences_json") or "{}")
    for key, values in prefs.get("workspace_dependencies", {}).items():
        merged = list(prefs.get(key) or [])
        for value in values:
            if value not in merged:
                merged.append(value)
        prefs[key] = merged
    return prefs


def dependency_closure(
    paths,
    sessions: list[dict],
    features: list[str],
    *,
    session_ids: set[str] | None = None,
    warnings: list[str] | None = None,
) -> tuple[set[str], set[str]]:
    """Move connected stores together so sources left behind keep valid links."""
    sessions = _with_historical_references(paths, sessions, warnings)
    selected, ids = _forward_closure(
        paths, sessions, features, session_ids=session_ids, warnings=warnings
    )
    groups = [
        _forward_closure(paths, sessions, [feature], warnings=warnings)
        for feature in (
            "learning",
            "co-writer",
            "courses",
        )
    ]
    # Individual ordinary chats may cite a selected learning store or chat.
    prefs = {row["id"]: _preferences(row) for row in sessions}
    while True:
        previous = (selected.copy(), ids.copy())
        for related, related_ids in groups:
            shared_stores = (related & selected) - {
                "chat",
                "outputs",
                "presentations",
                "attachments",
                "parse_cache",
            }
            if shared_stores or related_ids & ids:
                selected |= related
                ids |= related_ids
        reverse_ids = set()
        for sid, value in prefs.items():
            refs = {ref for ref in value.get("history_references", []) if isinstance(ref, str)}
            refs.add(value.get("parent_session_id", ""))
            stores = {
                feature
                for key, feature in (
                    ("knowledge_bases", "knowledge_bases"),
                    ("course_id", "courses"),
                    ("mastery_path_id", "learning"),
                )
                if value.get(key)
            }
            if refs & ids or stores & selected:
                reverse_ids.add(sid)
        if reverse_ids - ids:
            related, related_ids = _forward_closure(
                paths,
                sessions,
                list(selected - {"chat"}),
                session_ids=ids | reverse_ids,
                warnings=warnings,
            )
            selected |= related
            ids |= related_ids
        if previous == (selected, ids):
            return selected, ids


def _forward_closure(
    paths,
    sessions: list[dict],
    features: list[str],
    *,
    session_ids: set[str] | None = None,
    warnings: list[str] | None = None,
) -> tuple[set[str], set[str]]:
    selected = set(features)
    all_chats = "chat" in selected and session_ids is None
    ids: set[str] = set(session_ids or ())
    prefs = {row["id"]: _preferences(row) for row in sessions}
    if set(features) & {"outputs", "presentations", "attachments"} and session_ids is None:
        ids.update(prefs)
    modes = {sid: MODES.get(value.get("workspace_mode"), "chat") for sid, value in prefs.items()}
    scanned = set()
    while True:
        previous = (frozenset(selected), frozenset(ids))
        # A feature store is copied as an aggregate; include all conversations
        # that belong to it, plus tutor descendants and explicitly cited chats.
        ids.update(
            sid for sid, mode in modes.items() if mode in selected and (mode != "chat" or all_chats)
        )
        ids.update(sid for sid, value in prefs.items() if value.get("parent_session_id") in ids)
        for sid in list(ids):
            value = prefs.get(sid, {})
            selected.add(modes.get(sid, "chat"))
            ids.update(
                ref
                for ref in value.get("history_references", [])
                if isinstance(ref, str) and ref in prefs
            )
            if value.get("course_id"):
                selected.add("courses")
            if value.get("mastery_path_id"):
                selected.add("learning")
            if value.get("knowledge_bases") or value.get("kb_name"):
                selected |= {"knowledge_bases", "parse_cache"}
            if value.get("question_notebook_references"):
                ids.update(_question_sessions(paths, value["question_notebook_references"]))
        if "learning" in selected and "learning" not in scanned:
            scanned.add("learning")
            db = paths.get_workspace_dir() / "learning" / "mastery" / "mastery.sqlite3"
            if db.exists():
                from deeptutor.learning.service import LearningService

                session_ids, sources = LearningService.for_database(db).dependency_references()
                ids.update(session_id for session_id in session_ids if session_id in prefs)
                for kind, external_id in sources:
                    if kind == "chat" and external_id in prefs:
                        ids.add(external_id)
                    elif kind == "question_bank":
                        ids.update(_question_sessions(paths))
                    elif kind in {"file", "knowledge_base"}:
                        selected |= {"files", "knowledge_bases", "parse_cache"}
        for feature in ("co-writer", "courses"):
            if feature not in selected or feature in scanned:
                continue
            scanned.add(feature)
            for path in (paths.get_workspace_dir() / feature).rglob("*.json"):
                if feature == "co-writer" and path.name in {
                    "threads.json",
                    "suggestions.json",
                    "review.json",
                }:
                    continue
                try:
                    document = json.loads(read_text(path))
                except (OSError, ValueError) as exc:
                    _warn(warnings, f"Skipping unreadable {feature} document {path}: {exc}")
                    continue
                _collect_references(document, prefs, ids, selected)
        if previous == (frozenset(selected), frozenset(ids)):
            break
    return selected, ids


def _collect_references(value, prefs, ids, selected):
    if isinstance(value, list):
        for child in value:
            _collect_references(child, prefs, ids, selected)
    elif isinstance(value, dict):
        if value.get("ref_id") and value.get("kind"):
            kind = value["kind"]
            if kind == "chat" and value["ref_id"] in prefs:
                ids.add(value["ref_id"])
            related = {
                "mastery_path": "learning",
                "knowledge_base": "knowledge_bases",
            }.get(kind)
            if related:
                selected.add(related)
        for key, child in value.items():
            if (
                key in {"session_id", "source_session_id", "chat_session_id", "followup_session_id"}
                and isinstance(child, str)
                and child in prefs
            ):
                ids.add(child)
            _collect_references(child, prefs, ids, selected)


def _question_sessions(paths, entry_ids=None) -> set[str]:
    db = paths.get_chat_history_db()
    if not db.exists():
        return set()
    with closing(sqlite3.connect(db)) as conn, conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='notebook_entries'").fetchone():
            return set()
        if entry_ids:
            placeholders = ",".join("?" for _ in entry_ids)
            return {
                row[0]
                for row in conn.execute(
                    f"SELECT session_id FROM notebook_entries WHERE id IN ({placeholders})",  # nosec B608 - placeholders only
                    list(entry_ids),
                )
                if row[0]
            }
        return {
            row[0]
            for row in conn.execute("SELECT DISTINCT session_id FROM notebook_entries")
            if row[0]
        }


def _with_historical_references(
    paths, sessions: list[dict], warnings: list[str] | None = None
) -> list[dict]:
    """Old request snapshots retain references no longer selected by the last turn."""
    prefs = {row["id"]: _preferences(row) for row in sessions}
    aliases = {
        "historyReferences": "history_references",
        "questionNotebookReferences": "question_notebook_references",
        "knowledgeBases": "knowledge_bases",
        "masteryPathId": "mastery_path_id",
        "courseId": "course_id",
    }
    references = set(aliases.values())

    def collect(value, into):
        if isinstance(value, list):
            for child in value:
                collect(child, into)
        elif isinstance(value, dict):
            for key, child in value.items():
                key = aliases.get(key, key)
                if key in references and child:
                    if isinstance(child, list):
                        current = into.setdefault(key, [])
                        for item in child:
                            if item not in current:
                                current.append(item)
                    else:
                        into.setdefault(key, child)
                collect(child, into)

    from deeptutor.services.session.ports import session_reader_factory

    workspace_id = getattr(getattr(paths, "scope", None), "workspace_id", "")
    reader = session_reader_factory().sync_reader(workspace_id)
    for sid in prefs:
        for message in reader.get_messages(sid):
            metadata = message.get("metadata")
            if message.get("_metadata_error"):
                _warn(warnings, f"Skipping unreadable message metadata for session {sid}")
                continue
            if metadata:
                collect(metadata, prefs[sid])

    db = paths.get_chat_history_db()
    if db.exists():
        with closing(sqlite3.connect(db)) as conn, conn:
            for sid, followup in conn.execute(
                "SELECT session_id,followup_session_id FROM notebook_entries"
            ):
                if sid in prefs and followup in prefs:
                    refs = prefs[sid].setdefault("history_references", [])
                    if followup not in refs:
                        refs.append(followup)
    return [{**row, "preferences_json": json.dumps(prefs[row["id"]])} for row in sessions]
