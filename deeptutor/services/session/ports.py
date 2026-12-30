"""Session-owned read, command and replay declarations; no storage is opened."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Literal, Protocol, Required, TypeAlias, TypedDict

if TYPE_CHECKING:
    from .deletion_outbox import SQLiteSessionDeletionOutbox
    from .port_adapters import SessionPorts
    from .protocol import SessionStoreProtocol
    from .summary_client import SessionSummaryClient

#: Session ids under this prefix are reserved for records that belong to no conversation
#: (cursor facts an earlier one-off migration wrote). The session store refuses to create them, so
#: no conversation deletion or turn void can ever name one.
RESERVED_SESSION_ID_PREFIX = "migration:"

#: Starts the ``document_key`` retrieval gives a file the student sent, before its attachment ID.
ATTACHMENT_KEY_PREFIX = "attachment:"

#: Metadata key of a teaching answer's points (要点): what the tutor planned to explain. Only the
#: planner of later turns reads them; every way out to a student removes them.
TURN_POINTS_METADATA_KEY = "tm_turn_points"


def is_reserved_session_id(session_id: str) -> bool:
    return str(session_id or "").startswith(RESERVED_SESSION_ID_PREFIX)


JsonValue: TypeAlias = (
    None | bool | int | float | str | Sequence["JsonValue"] | Mapping[str, "JsonValue"]
)
MessageId: TypeAlias = int | str


@dataclass(frozen=True, slots=True)
class SessionPreferences:
    """Detached extensible owner preference bag; unknown existing keys round-trip."""

    values: Mapping[str, JsonValue]


class SessionSummary(TypedDict, total=False):
    """Existing summary projection; missing watermark is normalized to None."""

    id: Required[str]
    title: str
    status: str
    active_turn_id: str
    capability: str
    message_count: int
    last_message: str
    created_at: float
    updated_at: float
    deleted_at: float | None
    preferences: SessionPreferences
    compressed_summary: str
    summary_up_to_msg_id: MessageId | None
    metadata: Mapping[str, JsonValue]


class SessionMessage(TypedDict, total=False):
    """Detached transcript row, retaining branch IDs and opaque owner metadata."""

    id: Required[MessageId]
    session_id: Required[str]
    role: Required[str]
    content: Required[str]
    created_at: float
    parent_message_id: MessageId | None
    capability: str
    metadata: Mapping[str, JsonValue]


class SessionTurn(TypedDict, total=False):
    """Persisted turn ownership/status, distinct from process task liveness."""

    id: Required[str]
    session_id: Required[str]
    status: Required[str]
    created_at: float
    owner_id: str
    fencing_token: int
    capability: str


class TurnAttachment(TypedDict):
    """One file the student sent; quoted passages are not attachments."""

    session_id: str
    attachment_id: str
    filename: str
    mime_type: str


class ListedTurnAttachment(TurnAttachment):
    """``turns_ago`` counts student messages back from the turn's own, picture-only ones included."""

    turns_ago: int


class PersistedTurnEvent(TypedDict):
    """Ordered stored stream event used for legacy card-choice recovery."""

    seq: int
    type: str
    source: str
    stage: str
    content: str
    metadata: Mapping[str, JsonValue]
    session_id: str
    turn_id: str
    timestamp: float


class ModelRoute(TypedDict):
    """Credential-free resolved replay route, compared by provider and model."""

    provider: str
    model: str


class ReplayMessage(TypedDict, total=False):
    """Provider replay message; structured content/state remains opaque JSON."""

    role: Required[str]
    content: str | Sequence[JsonValue] | None
    name: str
    tool_calls: Sequence[Mapping[str, JsonValue]]
    tool_call_id: str
    reasoning_content: str
    thinking_blocks: Sequence[JsonValue]
    _provider_response_state: Mapping[str, JsonValue]
    _context_snapshot: str
    _lesson_packet: JsonValue


class ModelTurn(TypedDict, total=False):
    """Validated complete model exchange; incomplete/unknown versions are rejected."""

    version: Required[int]
    messages: Required[Sequence[ReplayMessage]]
    system: str
    tools: Sequence[Mapping[str, JsonValue]] | None
    route: ModelRoute
    request_fingerprint: str


@dataclass(frozen=True, slots=True)
class HistoryBudget:
    """Resolved active model limits; never the request's llm_selection record.

    context_window is the effective window and max_tokens the reply reserve,
    both positive. Mastery applies its own history/summary/rebuild caps. The
    composition layer supplies the existing scoped summarizer client; routing
    here only controls replay and carries no provider secrets or configuration.
    """

    context_window: int
    max_tokens: int
    route: ModelRoute | None


@dataclass(frozen=True, slots=True)
class SessionActivity:
    """One user-message timestamp and session identity, before timezone grouping."""

    session_id: str
    title: str
    created_at: float


@dataclass(frozen=True, slots=True)
class SessionSource:
    """Authorized transcript and title of a referenced session."""

    transcript: str
    title: str


class SessionReadPort(Protocol):
    """Async reads bound to one authorized user/workspace at construction.

    Unknown/foreign IDs are indistinguishable. Calls return detached snapshots,
    never paths/cursors/connections, and never create/migrate/touch storage.
    No cross-call or cross-DB snapshot is promised. Selected-backend adapters
    use native reads; async SQLite delegates sync work with to_thread. Page and
    batch sizes are 1..1000; invalid bounds raise ValueError. All branches and
    existing metadata remain available; imported visibility is explicit.
    """

    async def get_session(self, session_id: str) -> SessionSummary | None:
        """Return owner summary/preferences including recycled rows, else None."""
        ...

    async def list_sessions(
        self,
        *,
        limit: int = 200,
        offset: int = 0,
        include_deleted: bool = False,
        include_imported: bool = False,
    ) -> tuple[SessionSummary, ...]:
        """Page by updated_at descending then ID; imported_% requires opt-in."""
        ...

    async def get_session_summaries(self, session_ids: Sequence[str]) -> tuple[SessionSummary, ...]:
        """Return authorized summaries for requested IDs, omitting absent sessions."""
        ...

    async def get_turn(self, turn_id: str) -> SessionTurn | None:
        """Return persisted ownership/status in this scope, else None."""
        ...

    async def get_turn_attachment(self, turn_id: str, attachment_id: str) -> TurnAttachment | None:
        """Return a student attachment on the turn's own branch, up to the turn's message.

        Later messages, sibling branches, deleted sessions, other sessions and generated files
        all answer None, like unknown IDs.
        """
        ...

    async def list_turn_attachments(self, turn_id: str) -> tuple[ListedTurnAttachment, ...] | None:
        """Return the files the student sent on the branch ``get_turn_attachment`` reads.

        Newest message first, in sent order within a message; a file sent again is listed once,
        at its latest place. Pictures taken out of a sent document are left out. None means the
        turn or its message cannot be found, which is not the same as having no files.
        """
        ...

    async def name_cited_attachments(
        self, turn_id: str, rows: Sequence[Mapping[str, JsonValue]]
    ) -> list[dict[str, JsonValue]]:
        """Return ``sources`` rows with citations of the conversation's own files marked.

        A marked row has ``attachment`` and no library name; ``{"missing": True}`` means that no
        message of the conversation, on any branch, has the file. Stored events are marked the
        same way when read. An unknown turn raises LookupError.
        """
        ...

    async def list_active_turns(self, session_id: str) -> tuple[SessionTurn, ...]:
        """Return queued/running/waiting-input turns in creation/ID order."""
        ...

    async def get_turn_events(self, turn_id: str) -> tuple[PersistedTurnEvent, ...]:
        """Return persisted events in sequence order for legacy choice recovery."""
        ...

    async def get_messages(self, session_id: str) -> tuple[SessionMessage, ...]:
        """Return all branches in created_at/ID order, with the metadata a student may see."""
        ...

    async def get_messages_for_context(
        self, session_id: str, *, leaf_message_id: MessageId | None = None
    ) -> tuple[SessionMessage, ...]:
        """Return the selected leaf's ancestor chain, never sibling branches."""
        ...

    async def get_last_message(
        self, session_id: str, *, role: str | None = None
    ) -> SessionMessage | None:
        """Return last by created_at/ID, optionally restricted by role; else None."""
        ...

    async def activity(self, *, start: float, end: float) -> tuple[SessionActivity, ...]:
        """Return live-session user messages in [start, end), in timestamp/ID order.

        Calendar groups by timezone and applies its 20-session display limit;
        no academic-table join is allowed.
        """
        ...

    async def read_source(self, source_id: str) -> SessionSource | None:
        """Serialize the selected ancestor chain using existing reference rules.

        No question-notebook reads.
        Empty/unknown sources return None, preserving existing fallback.
        """
        ...


class SessionSyncReadPort(Protocol):
    """Blocking companion for calendar and material loading.

    Same scope, detached-copy, bounds, visibility and ordering rules as async
    reads. Implement owner-native sync reads, never asyncio.run/run_until_complete
    or a wait on the caller's event loop. Async entry points offload the entire
    synchronous caller with to_thread (including topic-material assembly), so
    _load_chat_material no longer skips reads merely because a loop is running.
    """

    def get_session(self, session_id: str) -> SessionSummary | None:
        """Read summary for synchronous workspace move, including recycled rows."""
        ...

    def list_sessions(
        self,
        *,
        limit: int = 200,
        offset: int = 0,
        include_deleted: bool = False,
        include_imported: bool = False,
    ) -> tuple[SessionSummary, ...]:
        """Read a detached page with the async method's exact visibility/order."""
        ...

    def get_messages(self, session_id: str) -> tuple[SessionMessage, ...]:
        """Read all branches in created_at/ID order; never expose a cursor."""
        ...

    def activity(self, *, start: float, end: float) -> tuple[SessionActivity, ...]:
        """Read the same live-session activity projection as the async method."""
        ...

    def read_source(self, source_id: str) -> SessionSource | None:
        """Read via owner-native sync providers; do not bridge into a running loop."""
        ...


class SessionReaderFactory(Protocol):
    """Account-bound authorized reader factory; never discovers DB paths in consumers."""

    def reader(self, workspace_id: str) -> SessionReadPort:
        """Resolve the account's authorized async backend reader; reject foreign scope."""
        ...

    def sync_reader(self, workspace_id: str) -> SessionSyncReadPort:
        """Resolve the account's authorized sync reader; reject foreign scope."""
        ...

    def reset_scope(self, workspace_id: str) -> None:
        """Invalidate owner caches idempotently after writers stop and transfer finishes.

        Reject active use; do not delete persisted state or expose private caches.
        """
        ...


@dataclass(frozen=True, slots=True)
class SystemNotice:
    """Sanitized quiet course-draft transcript notice, excluded from model replay."""

    notice: Literal["draft_edit_summary", "draft_abandoned", "draft_restored"]
    content: str
    path_id: str
    version: int = 0
    restored_from: int = 0


class SessionCommandPort(Protocol):
    """Narrow owner writes bound to an authorized user/workspace.

    Each command commits independently of academic writes; compensate failures.
    No request_id deduplication table. No command creates an academic transaction.
    """

    async def create_session(self, *, session_id: str | None = None) -> SessionSummary:
        """Create with optional caller ID; identical existing empty creation is a no-op.

        Foreign/conflicting reuse raises; None allocates a fresh ID on each call.
        Never resurrect a permanently deleted ID. No cross-command atomicity.
        """
        ...

    async def update_preferences(
        self, session_id: str, preferences: SessionPreferences, *, touch: bool = True
    ) -> bool:
        """Merge keys atomically; replay preserves values; False means unknown session.

        touch=False preserves updated_at, including the startup book-pin pass.
        """
        ...

    async def delete_session(self, session_id: str) -> bool:
        """Stop active turns before hard deletion through the owner lifecycle.

        Idempotent by session_id: absent returns False without a second event;
        repeated deletion cannot lose/recreate the original SQLite outbox item.
        True means this call removed it.
        """
        ...

    async def append_system_notice(self, session_id: str, notice: SystemNotice) -> MessageId | None:
        """Atomically append one quiet system row, or None if absent/foreign.

        Caller supplies CourseDraft.clean_summary output and catches failure
        after the draft commit (existing best effort). Exact repeated notice
        fields in one session return its existing message ID without retouching.
        No general add_message or arbitrary metadata write surface is exposed.
        """
        ...


class SessionHistoryPort(Protocol):
    """Owner replay helpers and guarded summaries, bound to one SessionScope.

    Pure helpers preserve existing complete tool exchanges and provider-state
    rules, return detached values and have no storage effects. Mastery composes
    these in capabilities/mastery; history policy never moves into learning.
    """

    def groups(self, messages: Sequence[SessionMessage]) -> tuple[tuple[SessionMessage, ...], ...]:
        """Group complete exchanges without splitting tool calls from results."""
        ...

    def replay(
        self,
        messages: Sequence[SessionMessage],
        *,
        summary: str = "",
        route: ModelRoute | None = None,
    ) -> tuple[ReplayMessage, ...]:
        """Replay whole groups with route projection; summary is not injected here.

        Preserve replay_history's existing summary handling and provider-state
        stripping. The answer loop supplies the trailing summary snapshot.
        """
        ...

    def replay_group(
        self, messages: Sequence[SessionMessage], *, route: ModelRoute | None = None
    ) -> tuple[ReplayMessage, ...]:
        """Prefer one complete model exchange over display rows, route-safely."""
        ...

    def model_turn(self, message: SessionMessage) -> ModelTurn | None:
        """Validate stored model_turn for previous_model_turn; invalid returns None."""
        ...

    def expand_message_context(self, message: SessionMessage) -> tuple[ReplayMessage, ...]:
        """Expand display context using owner rules, excluding quiet draft notices."""
        ...

    def build_history_text(self, messages: Sequence[ReplayMessage]) -> str:
        """Render expanded conversation_history using existing history text rules."""
        ...

    def format_messages_as_transcript(self, messages: Sequence[SessionMessage]) -> str:
        """Render raw source rows for the ACL's summary/rebuild input."""
        ...

    def summary_snapshot(self, summary: str) -> ReplayMessage | None:
        """Return the existing summary snapshot, or None for empty text."""
        ...

    def count_tokens(self, value: str | ReplayMessage | Sequence[ReplayMessage]) -> int:
        """Count text, one snapshot or replay messages, including image estimates.

        Apply the existing image-deduplication accounting before estimating;
        the ACL supplies its mastery projection before calling this method.
        """
        ...

    async def save_summary(
        self,
        session_id: str,
        *,
        summary: str,
        up_to_message_id: MessageId,
        expected_watermark: MessageId | None,
        leaf_message_id: MessageId | None,
    ) -> bool:
        """Atomically CAS summary plus watermark against the selected ancestor chain.

        Normalize legacy 0/empty watermark to None at the owner boundary; None
        alone denotes no summary. IDs compare by canonical string equality.
        First validate session/selected leaf and target on its current chain
        (None leaf selects current leaf); branch invalidation always returns
        False. Then identical current watermark==up_to_message_id AND byte-exact
        current summary==summary returns True, even when expected_watermark is
        stale. Otherwise require current watermark==expected_watermark and a
        target no earlier on this chain than the current watermark; write both
        or return False without effects. If current watermark is off-chain,
        CAS still compares against that actual stored watermark; only a fresh
        rebuild from this selected chain may replace it, without an ordering
        comparison against the off-chain watermark. Never reuse its summary.
        All checks/write share one owner transaction; never touch updated_at.
        Failed/truncated condensation must never call this method.
        """
        ...


def session_reader() -> SessionReadPort:
    """Resolve the current authorized scope's selected-backend reader."""
    from . import get_session_store

    return adapt_session_store(get_session_store()).reader


def session_source_reader() -> SessionReadPort:
    """Verify source summaries, branch messages and turns without hiding storage failures."""
    from deeptutor.services.workspace.context import current_workspace_id

    from .reader_factory import AccountSessionReaderFactory

    return AccountSessionReaderFactory(source_verification=True).reader(current_workspace_id())


def session_is_open(session_id: str) -> bool:
    """Return whether the current account may still open this conversation."""
    if session_id.startswith("question-notebook-"):
        return True
    from .sqlite_store import get_sqlite_session_store

    return get_sqlite_session_store().has_open_session(session_id)


def session_commands() -> SessionCommandPort:
    """Resolve owner commands in the current authorized scope."""
    from .port_adapters import current_ports

    return current_ports().commands


def session_history() -> SessionHistoryPort:
    """Resolve guarded history operations in the current authorized scope."""
    from .port_adapters import current_ports

    return current_ports().history


def adapt_session_store(store: SessionStoreProtocol) -> SessionPorts:
    """Adapt an explicitly injected owner repository for embedders and composition."""
    from .port_adapters import ports_for_store

    return ports_for_store(store)


def session_summary_client() -> SessionSummaryClient:
    """Construct the active scoped summarizer transport for an explanation builder."""
    from .summary_client import SessionSummaryClient

    return SessionSummaryClient()


def history_helpers() -> SessionHistoryPort:
    """Return storage-free replay helpers; summary writes require scoped history."""
    from .port_adapters import SessionHistory

    return SessionHistory()


def session_reader_factory(account=None) -> SessionReaderFactory:
    """Capture the authorized account for synchronous and workspace readers."""
    from .reader_factory import AccountSessionReaderFactory

    return AccountSessionReaderFactory(account)


async def shared_admin_migration_readers() -> dict[str, SessionReadPort]:
    """Offline SQLite readers for the shared admin workspace and its registered storage."""
    from deeptutor.multi_user.paths import get_admin_path_service
    from deeptutor.services.workspace.context import (
        WorkspacePathService,
        shared_admin_workspace_scopes,
    )

    from .port_adapters import AsyncSessionReader
    from .sqlite_reader import SQLiteSessionReader

    account = get_admin_path_service()
    readers = {}
    for scope in shared_admin_workspace_scopes():
        try:
            paths = WorkspacePathService(account, scope) if scope.workspace_id else account
            reader = AsyncSessionReader(SQLiteSessionReader(paths.get_chat_history_db()))
            await reader.list_sessions(limit=1, include_deleted=True, include_imported=True)
        except Exception as exc:
            raise ValueError(f"Workspace {scope.workspace_id!r} cannot produce a usable reader: "
                             f"{exc}") from exc
        readers[scope.workspace_id] = reader
    return readers


def transfer_sessions(
    source: Path,
    destination: Path,
    session_ids: Iterable[str],
    workspace_id: str,
    *,
    deletions: SQLiteSessionDeletionOutbox | None = None,
) -> int:
    """Copy and verify transcript IDs before owner deletion; preserve legacy notebook behavior."""
    from .transfer import transfer_sessions as transfer

    return transfer(source, destination, session_ids, workspace_id, deletions=deletions)


def session_workspace_operations() -> ModuleType:
    """Resolve owner operations for quiesced transfer/export; never for academic reads."""
    from . import workspace_io

    return workspace_io


async def session_snapshots(reader: SessionReadPort | None = None) -> tuple[SessionSummary, ...]:
    """Read detached live native pages before a consumer starts mutating preferences."""
    reader = reader or session_reader()
    rows = []
    offset = 0
    while page := await reader.list_sessions(limit=200, offset=offset):
        rows.extend(page)
        if len(page) < 200:
            break
        offset += len(page)
    return tuple(rows)


def conversation_last_active_at(session_id: str) -> float | None:
    """Read sessions.updated_at in the authorized scope without touching activity."""
    from .sqlite_store import get_sqlite_session_store

    return get_sqlite_session_store().conversation_last_active_at(session_id)
