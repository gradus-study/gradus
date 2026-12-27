# MIT-licensed project file (not derived from DeepTutor sources).
"""Keep the raw failure texts saved by older versions inside the session store.

Older turns saved an exception's own text, which can name internal
addresses, in the ``error`` of the turn and in its trace; older tools
returned it as their result. Every way out of the store replaces what is certain
to be such a text and keeps the rest; the events keep their number and order.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from deeptutor.services.i18n import messages, t
from deeptutor.services.public_errors import stored_error_text

#: Set on every failure and tool result published now, whose text was written for the reader.
READER_TEXT = "reader_text"

# How each tool began a result that quoted an exception. The same words in the
# result of another tool are what a program printed or a page says.
_RAW_TOOL_RESULTS = tuple(
    (re.compile(name), re.compile(start))
    for name, start in (
        (r"read_file", r"Error reading file: |Error: \[Errno \d+\] "),
        (r"write_file", r"Error writing file: |Error: \[Errno \d+\] "),
        (r"edit_file", r"Error editing file: |Error: \[Errno \d+\] "),
        (r"list_dir", r"Error listing directory: |Error: \[Errno \d+\] "),
        (
            r"mcp_.+",
            r"\(MCP tool call failed: \w+: "
            r"|\(MCP server '[^']*' connection failed during the call: ",
        ),
        (r"obsidian_\w+", r"obsidian_\w+ failed: \w+: "),
        (r"rag", r"Source visual inspection failed: "),
        (
            r"preprint|research_\w+",
            r"Research evidence unavailable \((?!ResearchError\))\w+\): ",
        ),
        (r"question_bank", r"Question bank error: "),
        (r"github", r"`gh` invocation failed: "),
        (r"consult_subagent", r"\[The agent returned no answer: failed to start "),
    )
)


def with_shown_failure(event: Any) -> Any:
    """``event`` with a text that may be shown; other events pass through."""
    metadata = event.get("metadata") if isinstance(event, dict) else None
    metadata = metadata if isinstance(metadata, dict) else {}
    code = str(metadata.get("error_code") or "")
    kind = event.get("type") if isinstance(event, dict) else None
    if metadata.get(READER_TEXT):
        return event
    if kind == "error":
        # A step can fail in a turn that still answers.
        unknown = "turn.failed" if metadata.get("turn_terminal") else "turn.step_failed"
        text = stored_error_text(str(event.get("content") or ""), code, unknown=unknown)
        if isinstance(metadata.get("error"), str) and metadata["error"]:
            return {**event, "content": text, "metadata": {**metadata, "error": text}}
        return {**event, "content": text}
    if kind == "tool_result" and isinstance(event.get("content"), str):
        return _with_shown_tool_failure(event, metadata)
    if kind == "progress" and _is_search_failure(metadata):
        return {**event, "content": _search_failure(metadata)}
    if kind == "progress" and metadata.get("call_state") == "error":
        name = str(metadata.get("tool_name") or "")
        if _quotes_exception(event.get("content"), name, metadata.get("error")):
            shown = t("turn.step_failed")
            return {**event, "content": shown, "metadata": {**metadata, "error": shown}}
    if kind == "done" and metadata.get("error"):
        text = stored_error_text(str(metadata["error"]), code)
        return {**event, "metadata": {**metadata, "error": text}}
    return event


def _with_shown_tool_failure(event: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    """``event`` without the exception that an older tool returned as its result."""
    name = str(metadata.get("tool_name") or metadata.get("tool") or "")
    details = metadata.get("tool_metadata")
    details = details if isinstance(details, dict) else {}
    text = event["content"]
    if _quotes_exception(text, name, details.get("error")):
        shown = t("turn.step_failed")
        metadata = {**metadata, "tool_metadata": {**details, "error": shown}}
        return {**event, "content": shown, "metadata": metadata}
    if name == "exec":
        cause = details.get("sandbox_error")
        if not cause or cause in _own_sandbox_texts():
            return event
        # The files of the call can follow the failure.
        _raw, separator, rest = text.partition("\n\n")
        shown = t("sandbox.unavailable")
        details = {**details, "sandbox_error": shown}
        metadata = {**metadata, "tool_metadata": details}
        return {**event, "content": shown + separator + rest, "metadata": metadata}
    if name == "rag" and (details.get("error_type") or details.get("needs_reindex")):
        kept = ("error_type", "evidence_kind", "needs_reindex")
        details = {key: details[key] for key in kept if details.get(key)}
        metadata = {**metadata, "tool_metadata": details}
        return {**event, "content": _search_failure(details), "metadata": metadata}
    if any(tool.fullmatch(name) and raw.match(text) for tool, raw in _RAW_TOOL_RESULTS):
        return {**event, "content": t("turn.step_failed")}
    return event


def _quotes_exception(text: Any, name: str, cause: Any) -> bool:
    """Whether ``text`` is what an older dispatcher made of a raised ``cause``.

    A later one saves the same sentence as the text and as the cause.
    """
    if not isinstance(cause, str) or not cause:
        return False
    return text in {
        f"{name} failed: {cause}",
        f"{name} 执行失败：{cause}",
        f"Error executing {name}: {cause}",
    }


def _is_search_failure(metadata: dict[str, Any]) -> bool:
    """Whether this is the status line in which a search repeated its error."""
    return (
        metadata.get("call_state") == "error"
        and "kb_name" in metadata
        and bool(metadata.get("error_type") or metadata.get("needs_reindex"))
    )


def _search_failure(details: dict[str, Any]) -> str:
    if details.get("error_type") == "retired_provider":
        return t("tool.library_engine_retired")
    return t("tool.library_needs_reindex" if details.get("needs_reindex") else "turn.step_failed")


def _own_sandbox_texts() -> set[str]:
    return {text for key, text in messages() if key.startswith("sandbox.")}


def with_shown_failures(events: Any) -> Any:
    """The same for a list of events; a value that is not a list passes through."""
    return [with_shown_failure(event) for event in events] if isinstance(events, list) else events


def replace_in_export(conn: sqlite3.Connection) -> None:
    """Rewrite the failures in a copy of the database made for download."""
    for turn_id, text, code in conn.execute(
        "SELECT id, error, failure_code FROM turns WHERE COALESCE(error, '') != ''"
    ).fetchall():
        conn.execute(
            "UPDATE turns SET error = ? WHERE id = ?",
            (stored_error_text(text, code or ""), turn_id),
        )
    for rowid, kind, content, metadata in conn.execute(
        "SELECT rowid, type, content, metadata_json FROM turn_events"
        " WHERE type IN ('error', 'done', 'tool_result')"
        " OR (type = 'progress' AND metadata_json LIKE '%error%')"
    ).fetchall():
        event = {"type": kind, "content": content, "metadata": _parsed(metadata)}
        shown = with_shown_failure(event)
        if shown != event:
            conn.execute(
                "UPDATE turn_events SET content = ?, metadata_json = ? WHERE rowid = ?",
                (shown["content"], json.dumps(shown["metadata"], ensure_ascii=False), rowid),
            )
    for message_id, raw in conn.execute(
        "SELECT id, events_json FROM messages WHERE events_json LIKE '%error%'"
        " OR events_json LIKE '%fail%' OR events_json LIKE '%needs_reindex%'"
    ).fetchall():
        events = _parsed(raw)
        shown_events = with_shown_failures(events)
        if shown_events != events:
            conn.execute(
                "UPDATE messages SET events_json = ? WHERE id = ?",
                (json.dumps(shown_events, ensure_ascii=False), message_id),
            )


def _parsed(raw: str | None) -> Any:
    try:
        return json.loads(raw or "null")
    except ValueError:
        return None
