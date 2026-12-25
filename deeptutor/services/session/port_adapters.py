"""Scoped adapters for detached reads, owner commands and history persistence."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass
from functools import wraps
import inspect

from . import context_builder as context
from . import model_history
from .ports import SessionPreferences
from .provider_response_state import redact_private_message_metadata
from .sqlite_reader import SQLiteSessionReader
from .stored_failures import with_shown_failures


def captured_scope():
    from deeptutor.access.account import capture_user_context
    from deeptutor.services.workspace.context import get_workspace_scope, workspace_context

    user_context, workspace = capture_user_context(), get_workspace_scope()

    @contextmanager
    def scope():
        with user_context():
            if workspace is None:
                from deeptutor.services.workspace.context import _scope

                token = _scope.set(None)
                try:
                    yield
                finally:
                    _scope.reset(token)
            else:
                with workspace_context(workspace):
                    yield

    return scope


def scoped_command(method):
    @wraps(method)
    async def call(self, *args, **kwargs):
        with self._context():
            return await method(self, *args, **kwargs)
    return call


def watermark(value):
    return str(value) if value not in (None, "", 0, "0") else None


def selected_chain(rows, leaf):
    by_id = {str(row["id"]): row for row in rows}
    if leaf is None:
        leaf = rows[-1]["id"] if rows else None
    chain, seen = [], set()
    while leaf is not None:
        key = str(leaf)
        if key in seen or key not in by_id:
            return ()
        seen.add(key)
        row = by_id[key]
        chain.append(row)
        leaf = row.get("parent_message_id")
    return tuple(reversed(chain))


def summary_allowed(session, rows, summary, target, expected, leaf):
    chain = [str(row["id"]) for row in selected_chain(rows, leaf)]
    target, actual, expected = map(watermark, (target, session["summary_up_to_msg_id"], expected))
    if target not in chain:
        return False
    if actual == target and session["compressed_summary"] == summary:
        return True
    return actual == expected and (
        actual not in chain or chain.index(target) >= chain.index(actual)
    )


class AsyncSessionReader:
    """Offload native synchronous projections, never bridge event loops."""

    def __init__(self, reader, scope_context=None):
        self._reader = reader
        self._context = scope_context

    async def _call(self, method, *args, **kwargs):
        def read():
            if self._context is None:
                return getattr(self._reader, method)(*args, **kwargs)
            with self._context():
                return getattr(self._reader, method)(*args, **kwargs)

        return await asyncio.to_thread(read)

    async def get_session(self, session_id):
        return await self._call("get_session", session_id)

    async def list_sessions(self, **kwargs):
        return await self._call("list_sessions", **kwargs)

    async def get_session_summaries(self, session_ids):
        if not 1 <= len(session_ids) <= 1000:
            if not session_ids:
                return ()
            raise ValueError("Session batch requires 1..1000 IDs")
        batch_reader = getattr(self._reader, "get_session_summaries", None)
        if callable(batch_reader):
            return await self._call("get_session_summaries", session_ids)
        rows = []
        for sid in dict.fromkeys(session_ids):
            row = await self.get_session(sid)
            if row is not None:
                rows.append(row)
        return tuple(rows)

    async def get_preferences(self, session_id):
        session = await self.get_session(session_id)
        return session["preferences"] if session is not None else None

    async def get_turn(self, turn_id):
        return await self._call("get_turn", turn_id)

    async def get_turn_attachment(self, turn_id, attachment_id):
        return await self._call("get_turn_attachment", turn_id, attachment_id)

    async def list_turn_attachments(self, turn_id):
        return await self._call("list_turn_attachments", turn_id)

    async def name_cited_attachments(self, turn_id, rows):
        return await self._call("name_cited_attachments", turn_id, rows)

    async def list_active_turns(self, session_id):
        return await self._call("list_active_turns", session_id)

    async def get_turn_events(self, turn_id):
        return await self._call("get_turn_events", turn_id)

    async def get_messages(self, session_id):
        rows = await self._call("get_messages", session_id)
        redact_private_message_metadata(rows)
        return type(rows)(
            {**row, "events": with_shown_failures(row["events"])} if row.get("events") else row
            for row in rows
        )

    async def get_messages_for_context(self, session_id, *, leaf_message_id=None):
        return await self._call(
            "get_messages_for_context", session_id, leaf_message_id=leaf_message_id
        )

    async def get_last_message(self, session_id, *, role=None):
        rows = await self.get_messages(session_id)
        return next((row for row in reversed(rows) if role is None or row["role"] == role), None)

    async def activity(self, *, start, end):
        return await self._call("activity", start=start, end=end)

    async def read_source(self, source_id):
        return await self._call("read_source", source_id)


class SessionHistory:
    """Owner replay rules; SQLite summary checks and writes share one transaction."""

    def __init__(self, store=None, scope_context=None):
        self._store = store
        self._context = scope_context or captured_scope()

    def groups(self, messages):
        return tuple(tuple(g) for g in model_history.history_groups(list(messages)))

    def replay(self, messages, *, summary="", route=None):
        return tuple(deepcopy(model_history.replay_history(list(messages), summary, route)))

    def replay_group(self, messages, *, route=None):
        return tuple(deepcopy(model_history.replay_group(list(messages), route=route)))

    def model_turn(self, message):
        return deepcopy(model_history.model_turn(message))

    def expand_message_context(self, message):
        # The public expansion retains the provider replay state that the
        # owner's display-history builder attaches to the last assistant part.
        return tuple(deepcopy(context.ContextBuilder(None)._build_history("", [message])))

    def build_history_text(self, messages):
        return context.build_history_text(messages)

    def format_messages_as_transcript(self, messages):
        return context.format_messages_as_transcript(messages)

    def summary_snapshot(self, summary):
        return model_history.summary_snapshot(summary)

    def count_tokens(self, value):
        from deeptutor.services.llm.image_replay import deduplicate_user_images

        if isinstance(value, str):
            return context.count_tokens(value)
        rows = [value] if isinstance(value, dict) else list(value)
        projected = deduplicate_user_images(rows)
        return context._count_model_context_tokens(projected[0] if isinstance(value, dict) else projected)

    @scoped_command
    async def save_summary(
        self, session_id, *, summary, up_to_message_id, expected_watermark, leaf_message_id
    ):
        return await asyncio.to_thread(
            self._store.save_summary_guarded,
            session_id, summary, up_to_message_id, expected_watermark, leaf_message_id,
        )


class SessionCommands:
    """Owner writes; deletion uses the existing scoped lifecycle and runtime."""

    def __init__(self, store, scope_context=None):
        self._store = store
        self._context = scope_context or captured_scope()

    @scoped_command
    async def create_session(self, *, session_id=None):
        from .sqlite_reader import summary_value

        guarded = getattr(self._store, "create_empty_session_guarded", None)
        if callable(guarded) and type(self._store).__name__ == "SQLiteSessionStore":
            return summary_value(await asyncio.to_thread(guarded, session_id))
        if session_id:
            existing = await self._store.get_session(session_id)
            if existing is not None:
                if await self._store.get_messages(session_id) or await self._store.list_active_turns(session_id):
                    raise ValueError("Conflicting session ID reuse")
                return summary_value(existing)
        return summary_value(await self._store.create_session(session_id=session_id))

    @scoped_command
    async def update_preferences(self, session_id, preferences: SessionPreferences, *, touch=True):
        return await self._store.update_session_preferences(
            session_id, deepcopy(dict(preferences.values)), touch=touch
        )

    @scoped_command
    async def delete_session(self, session_id):
        from .turn_runtime import get_turn_runtime_manager

        turns = await self._store.list_active_turns(session_id)
        if turns:
            runtime = getattr(self._store, "turn_runtime_control", None) or get_turn_runtime_manager()
            for turn in turns:
                if not await runtime.cancel_turn_and_wait(turn["id"]):
                    raise RuntimeError("Active session writer could not be stopped")
        return await self._store.delete_session(session_id)

    @scoped_command
    async def append_system_notice(self, session_id, notice):
        fields = asdict(notice)
        content = fields.pop("content")
        if not fields["restored_from"]:
            fields.pop("restored_from")
        return await asyncio.to_thread(self._store.append_notice_guarded, session_id, content, fields)


@dataclass
class SessionPorts:
    reader: AsyncSessionReader
    commands: SessionCommands
    history: SessionHistory


def current_ports():
    from . import get_session_store

    store = get_session_store()
    return ports_for_store(store)


def ports_for_store(store):
    from .sqlite_store import SQLiteSessionStore

    scope_context = captured_scope()
    if isinstance(store, SQLiteSessionStore):
        reader = SQLiteSessionReader(store.db_path)
    else:
        # Embedders can inject an existing async repository without storage internals.
        class DetachedReader:
            def __getattr__(self, name):
                async def read(*args, **kwargs):
                    result = getattr(store, name)(*args, **kwargs)
                    if inspect.isawaitable(result):
                        result = await result
                    result = deepcopy(result)
                    if name == "get_session":
                        from .sqlite_reader import summary_value

                        return summary_value(result)
                    return result
                return read

        return SessionPorts(DetachedReader(), SessionCommands(store), SessionHistory(store))
    return SessionPorts(
        AsyncSessionReader(reader, scope_context),
        SessionCommands(store, scope_context), SessionHistory(store, scope_context),
    )
