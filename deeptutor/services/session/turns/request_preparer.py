# Modified by the Gradus project, 2026.
"""Generated behavior slice of the unified turn runtime."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import time
from typing import TYPE_CHECKING, Any
import uuid

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.core.turn_request import TurnRequest
from deeptutor.services.public_errors import error_text
from deeptutor.services.session.protocol import (
    SUBMISSION_ASSISTANT_FIELD,
    SUBMISSION_PREVIOUS_TURN_FIELD,
    SUBMISSION_REPLAY_FIELD,
    SUBMISSION_USER_FIELD,
    ActiveTurnConflict,
)
from deeptutor.services.session.thread_attribution import (
    BACKFILL_ATTEMPTED_KEY,
    parent_message_role,
)
from deeptutor.services.session.workspace_preferences import (
    WORKSPACE_MODE_MASTERY,
)
from deeptutor.services.workspace.activity import workspace_writer

from .._turn_runtime_shared import (
    _extract_side_chat_context,
    _llm_selection_dict,
    _mastery_path_id,
    _resolve_side_chat_context,
    _TurnExecution,
    _workspace_mode,
)
from ..message_files import MessageFiles, saved_records

if TYPE_CHECKING:
    from deeptutor.learning.turn_hooks import CourseContext
    from deeptutor.runtime.coordination import RuntimeCoordinator
    from deeptutor.services.session.protocol import SessionStoreProtocol

logger = logging.getLogger(__name__)


# Request snapshots use the browser's display keys. Only these saved turn
# inputs are restored by Resend; runtime bookkeeping and message identity are
# always assembled from the persisted message and current session instead.
_REPLAY_SNAPSHOT_FIELDS: dict[str, str] = {
    "capability": "capability",
    "tools": "enabledTools",
    "knowledge_bases": "knowledgeBases",
    "config": "config",
    "history_references": "historyReferences",
    "question_notebook_references": "questionNotebookReferences",
    "book_references": "bookReferences",
    "skills": "skills",
    "mcp": "mcp",
    "persona": "persona",
    "create_target": "createTarget",
    "llm_selection": "llmSelection",
    "workspace_mode": "workspaceMode",
    "workspace_id": "workspaceId",
    "mastery_path_id": "masteryPathId",
    "mastery_session_mode": "masterySessionMode",
    "mastery_answer": "masteryAnswer",
    "mastery_skip": "masterySkip",
    "answer_by": "answerBy",
    "auto_route": "autoRoute",
}


#: Capabilities whose answers mark a conversation as past its first learning-mode turn.
_LEARNING_CAPABILITIES = frozenset({"tm_mastery", "mastery_path"})


def _first_learning_turn(messages: list[dict[str, Any]]) -> bool:
    """True while no version of the conversation has a learning-mode answer.

    A voided first turn leaves no answer behind, so the next turn matches again.
    """
    return not any(
        message.get("role") == "assistant"
        and str(message.get("capability") or "") in _LEARNING_CAPABILITIES
        for message in messages
    )


def _tutor_thread_preferences(context: dict[str, Any]) -> dict[str, Any]:
    preferences: dict[str, Any] = {}
    if context.get("selected_text"):
        preferences.update(
            {
                "tutor_scope": "selection",
                "tutor_selected_text": str(context["selected_text"])[:2000],
            }
        )
    else:
        preferences["tutor_scope"] = "conversation"
    # Which message this thread is filed under, restated by the client on every
    # turn. The key's presence is authoritative, like ``create_target``: a
    # value moves the thread, an explicit null clears it, and omitting the key
    # (what older clients do) leaves the stored anchor untouched.
    if "quoted_message_id" in context:
        quoted_message_id = context.get("quoted_message_id")
        if quoted_message_id is None:
            preferences["tutor_source_message_id"] = ""
            # A deliberate detach must survive the legacy-thread backfill.
            preferences[BACKFILL_ATTEMPTED_KEY] = True
        else:
            preferences["tutor_source_message_id"] = quoted_message_id
    elif context.get("selected_text"):
        # ``source_message_id`` is the branch tip the transcript is read up to;
        # for a legacy selection thread it is also the selected message.
        source_message_id = context.get("source_message_id")
        if source_message_id is not None:
            preferences["tutor_source_message_id"] = source_message_id
    return preferences


class TurnRequestPreparer:
    if TYPE_CHECKING:
        store: SessionStoreProtocol
        coordinator: RuntimeCoordinator | None
        owner_id: str
        _coordination_scope: str
        _lock: asyncio.Lock
        _executions: dict[str, _TurnExecution]

        async def _publish_live_event(
            self,
            execution: _TurnExecution,
            event: StreamEvent,
        ) -> dict[str, Any]: ...

        async def _flush_buffered_events(self, execution: _TurnExecution) -> None: ...

        async def _run_turn(self, execution: _TurnExecution) -> None: ...

        async def _publish_course_opening(
            self, execution: _TurnExecution, context: Any
        ) -> None: ...

        @staticmethod
        async def _finish_course_turn(
            turn_id: str, *, status: str = "", message_id: Any = None
        ) -> None: ...

        async def _coordinate_execution(self, execution: _TurnExecution) -> None: ...

        def _start_turn_heartbeat(self, execution: _TurnExecution) -> None: ...

        async def _release_turn_lease(self, execution: _TurnExecution) -> None: ...

        async def _transition_execution(
            self,
            execution: _TurnExecution,
            status: str,
            error: str = "",
            *,
            failure_code: str = "",
            retryable: bool = False,
        ) -> bool: ...

        def _turn_task_done(self, execution: _TurnExecution, task: asyncio.Task[None]) -> None: ...

        @staticmethod
        def _check_turn_ownership(execution: _TurnExecution) -> None: ...

    @workspace_writer
    async def start_turn(
        self,
        payload: dict[str, Any],
        *,
        replace_assistant_message_id: int | str | None = None,
        persist_llm_selection_only: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes
        from deeptutor.services.workspace.context import get_workspace_scope

        active_scope = get_workspace_scope()
        if active_scope is not None and active_scope.archived:
            raise RuntimeError("Restore this workspace before starting a conversation.")
        payload = TurnRequest.model_validate(
            {key: value for key, value in payload.items() if key != "type"}
        ).to_payload()
        if (
            payload.get("session_id")
            and await self.store.get_session(payload["session_id"]) is None
        ):
            raise RuntimeError("Conversation not found in this workspace.")
        created_for_request = not bool(payload.get("session_id"))
        session = await self.store.ensure_session(payload.get("session_id"))
        payload["session_id"] = session["id"]
        lifecycle = compose_turn_changes(self.store)
        try:
            async with lifecycle.exclusion(session["id"]):
                return await self._start_turn(
                    payload,
                    replace_assistant_message_id=replace_assistant_message_id,
                    persist_llm_selection_only=persist_llm_selection_only,
                )
        except Exception:
            if created_for_request:
                try:
                    messages = await self.store.get_messages(session["id"])
                    if not messages and not await self.store.has_turns(session["id"]):
                        await self.store.delete_session(session["id"])
                except Exception:
                    logger.warning(
                        "could not remove the empty conversation created for a rejected send",
                        exc_info=True,
                    )
            raise

    async def _edited_message_parent(self, session_id: str, payload: dict[str, Any]) -> int | None:
        """Return the parent of the user message an edit replaces, or refuse the edit."""
        if not payload.get("persist_user_message", True) or payload.get("regenerate"):
            raise RuntimeError("An edit must send a new user message.")
        from deeptutor.services.session.turn_changes import edited_message_parent

        return await edited_message_parent(
            self.store,
            session_id,
            payload["edited_message_id"],
            payload.get("newest_seen_message_id"),
            payload.get("client_submission_id"),
        )

    async def _message_files(
        self,
        session_id: str,
        payload: dict[str, Any],
        saved: list[dict[str, Any]] | None,
    ) -> MessageFiles:
        """The files of the message, or a refusal before anything of the turn exists."""
        references = payload.get("attachments") or []
        if saved is not None or not references:
            return MessageFiles(saved or [])
        submission_id = payload.get("client_submission_id")
        submission_turn = getattr(self.store, "submission_turn", None)
        if submission_id and callable(submission_turn):
            prior = await submission_turn(submission_id)
            if prior is not None:
                if prior["status"] not in {"failed", "cancelled"}:
                    return MessageFiles([])  # Admission answers with that turn.
                for row in await self.store.get_messages(session_id):
                    metadata = row.get("metadata") or {}
                    if metadata.get("client_submission_id") == submission_id:
                        return MessageFiles(saved_records(row))
        return await MessageFiles.resolve(
            self.store,
            session_id,
            references,
            edited_message_id=payload.get("edited_message_id"),
        )

    async def _start_turn(
        self,
        payload: dict[str, Any],
        *,
        replace_assistant_message_id: int | str | None = None,
        persist_llm_selection_only: bool = False,
        saved_attachments: list[dict[str, Any]] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        from deeptutor.services.workspace.context import get_workspace_scope

        active_scope = get_workspace_scope()
        if active_scope is not None and active_scope.archived:
            raise RuntimeError("Restore this workspace before starting a conversation.")
        # ``TurnRuntimeManager`` remains a one-version compatibility facade;
        # transport adapters normally strip their envelope before reaching it.
        payload = TurnRequest.model_validate(
            {key: value for key, value in payload.items() if key != "type"}
        ).to_payload()
        # Runtime-owned course block: never accepted from a client.
        payload.pop("_tm_course", None)
        payload.pop("_tm_abandoned_refs", None)  # runtime-owned as well
        persona_explicit = "persona" in payload
        raw_config = dict(payload.get("config", {}) or {})
        linked_task_ids = raw_config.pop("linked_task_ids", None)
        resource_reuse = raw_config.pop("_resource_reuse", None)
        persistent_kbs = raw_config.pop("_persistent_knowledge_bases", None)
        if (
            payload.get("session_id")
            and await self.store.get_session(payload["session_id"]) is None
        ):
            raise RuntimeError("Conversation not found in this workspace.")
        session = await self.store.ensure_session(payload.get("session_id"))
        if payload.get("edited_message_id") is not None:
            payload["parent_message_id"] = await self._edited_message_parent(session["id"], payload)
        preferences = session.get("preferences") or {}
        from deeptutor.services.settings.interface_settings import get_turn_response_language

        # Freeze the account/request default while admission still owns the
        # authenticated user and Accept-Language contexts. Workers use this value.
        payload["language"] = get_turn_response_language()

        # Freeze the content binding at admission, before scheduling the turn.
        # Existing conversations are moved through the organization endpoint;
        # a stale tab must never move one by sending its cached preference.
        from deeptutor.services.workspace import get_content_workspace_service
        from deeptutor.services.workspace.context import get_workspace_scope

        scope = get_workspace_scope()
        if scope is not None:
            requested = str(payload.get("workspace_id") or "")
            if "workspace_id" in payload and requested != scope.workspace_id:
                raise RuntimeError("The request workspace does not match its connection.")
            stored = str(preferences.get("workspace_id") or "")
            if "workspace_id" in preferences and stored != scope.workspace_id:
                raise RuntimeError("The conversation belongs to another workspace.")
            payload["workspace_id"] = scope.workspace_id

        content_workspace_id = str(preferences.get("workspace_id") or "").strip()
        if "workspace_id" in payload:
            requested_workspace_id = str(payload.get("workspace_id") or "").strip()
            if "workspace_id" in preferences and requested_workspace_id != content_workspace_id:
                raise RuntimeError("The conversation workspace changed. Reload the conversation.")
            content_workspace_id = requested_workspace_id
        workspace_service = get_content_workspace_service()
        if content_workspace_id == workspace_service.general_binding().workspace_id:
            content_workspace_id = ""
        binding = (
            workspace_service.validate_chat_binding(
                content_workspace_id,
                existing=content_workspace_id == preferences.get("workspace_id"),
            )
            if content_workspace_id
            else workspace_service.session_binding(session["id"])
        )
        payload["_content_workspace_id"] = binding.workspace_id
        payload["_workspace_instructions"] = workspace_service.workspace_instructions(
            binding.workspace_id
        )

        requested_capability = str(payload.get("capability") or "chat")
        # Resolved before routing, and from the *requested* action: the
        # workspace is what decides whether this turn may be re-routed at all,
        # so it cannot be derived from the routing outcome.
        workspace_mode_explicit = "workspace_mode" in payload
        workspace_mode = _workspace_mode(
            payload.get("workspace_mode")
            if workspace_mode_explicit
            else preferences.get("workspace_mode"),
            capability=requested_capability,
        )
        capability = requested_capability
        payload = {**payload, "capability": capability}

        try:
            from deeptutor.runtime.request_contracts import validate_capability_config

            validated_public_config = validate_capability_config(
                capability,
                raw_config,
            )
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        payload = {
            **payload,
            "capability": capability,
            "workspace_mode": workspace_mode,
            "requested_capability": requested_capability,
            "capability_route": None,
            "config": validated_public_config,
        }
        # A mastery path has a longer lifetime than any one conversation.
        # Persist the explicit association on the session, and restore it on
        # later turns whose frontend payload omits the field.
        mastery_path_explicit = "mastery_path_id" in payload
        configured_mastery_path_id = _mastery_path_id(
            payload.get("mastery_path_id")
            if mastery_path_explicit
            else preferences.get("mastery_path_id")
        )
        course_context = None
        mastery_path_id = configured_mastery_path_id
        # What this conversation is for — designing the outline, learning, or
        # reviewing. Durable session state like the path id, but *mutable*:
        # the tutor may change it mid-turn with ``mastery_mode`` and the
        # learner may change it from the header, so the value a turn starts
        # with is only where it starts.

        # ``or``, not "is the key present": the client writes this key on every
        # turn and leaves it null whenever it does not happen to hold the mode
        # in memory (a reload, a session loaded from the server before its
        # preference came back). Reading a null as "the client said none" threw
        # away the mode the conversation was actually in — so the tutor was
        # told it was studying while the learner watched the outline mode
        # highlighted above the transcript, and never switched because it
        # believed it already had.
        raw_mastery_mode = payload.get("mastery_session_mode") or preferences.get(
            "mastery_session_mode"
        )
        # ``enforced_mode`` rather than ``normalize_mode``: a conversation that
        # never recorded a mode must stay unrecorded all the way down to the
        # tools, which read the absence as "enforce nothing".
        mastery_session_mode = None
        if raw_mastery_mode:
            from deeptutor.modules.catalog import require_module

            require_module("mastery")
            from deeptutor.capabilities.mastery.mode import enforced_mode

            mastery_session_mode = enforced_mode(raw_mastery_mode)
        payload = {
            **payload,
            "mastery_path_id": mastery_path_id,
            "mastery_session_mode": mastery_session_mode,
        }
        # Persona is a session-level preference (mirrors llm_selection): an
        # explicit ``persona`` key in the payload — including an empty string,
        # which means "Default" / no persona — wins and is persisted below.
        # A course default is filled above only when that key was absent; with
        # neither, the session's stored preference survives reloads.
        persona_pref = str(
            (payload.get("persona") if "persona" in payload else preferences.get("persona")) or ""
        ).strip()
        payload = {**payload, "persona": persona_pref}
        # Which skills and MCP servers this conversation narrowed itself to,
        # resolved the same way as persona and the KB scope: an explicit key in
        # the payload wins and is persisted below (an explicit empty list means
        # "back to everything the workspace allows"), an absent key keeps what
        # the conversation already chose so a reload does not widen its reach.
        skills_explicit = "skills" in payload
        mcp_explicit = "mcp" in payload
        selected_skills = list(
            (payload.get("skills") if skills_explicit else preferences.get("skills")) or []
        )
        selected_mcp = list((payload.get("mcp") if mcp_explicit else preferences.get("mcp")) or [])
        payload = {**payload, "skills": selected_skills, "mcp": selected_mcp}
        raw_llm_selection = payload.get("llm_selection")
        if raw_llm_selection is None:
            raw_llm_selection = preferences.get("llm_selection")
        try:
            llm_selection = _llm_selection_dict(raw_llm_selection)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        # Everyone but an administrator MUST end up with a concrete selection,
        # so that a turn never falls through to the site's default model.
        from deeptutor.access.entry import Busy
        from deeptutor.services.i18n import t
        from deeptutor.services.model_selection.granted import LLMNotGranted, agranted_llm_selection

        try:
            llm_selection = await agranted_llm_selection(llm_selection) or {}
        except Busy as exc:
            raise RuntimeError(t("api.access_busy")) from exc
        except LLMNotGranted as exc:
            raise RuntimeError(
                t("model.no_model", language=str(payload.get("language") or "en"))
            ) from exc
        except PermissionError as exc:
            raise RuntimeError(
                t("model.selection_denied", language=str(payload.get("language") or "en"))
            ) from exc
        if llm_selection:
            from deeptutor.multi_user.personal_models import merge_personal_llm_profiles
            from deeptutor.services.config import get_model_catalog_service
            from deeptutor.services.model_selection import (
                LLMSelection,
                apply_llm_selection_to_catalog,
            )

            try:
                # Personal (owner-bound) profiles live in the user's own
                # catalog, so validating against the shared one alone would
                # reject a Codex model the user signed in for themselves —
                # the same merge the resolution path performs (#781).
                apply_llm_selection_to_catalog(
                    merge_personal_llm_profiles(get_model_catalog_service().load()),
                    LLMSelection.from_payload(llm_selection),
                )
            except ValueError as exc:
                raise RuntimeError(str(exc)) from exc
        # If the caller didn't pin a per-turn tool list (e.g. non-web
        # channels or the new web UI which sources tools from
        # /settings/tools), back-fill from the user's saved toggleable-tool
        # preference so the chat pipeline sees the same set the user picked
        # in Settings. Callers that explicitly pass ``tools`` (including
        # an empty list) keep their value untouched.
        if payload.get("tools") is None:
            try:
                from deeptutor.services.settings.interface_settings import (
                    aget_enabled_optional_tools,
                )

                payload = {**payload, "tools": list(await aget_enabled_optional_tools())}
            except Exception:
                payload = {**payload, "tools": []}
        # Admin-imposed per-user tool whitelist (grant v2). Sits after the
        # back-fill so explicit caller lists and settings defaults pass the
        # same gate; this is the single enforcement point for every
        # capability's turn.
        from deeptutor.access.tools import aallowed_optional_tools

        try:
            allowed_tools = await aallowed_optional_tools()
        except Busy as exc:
            from deeptutor.services.i18n import t

            payload["_tool_permission_notice"] = t(
                "turn.tools_unavailable",
                language=str(payload.get("language") or "en"),
            )
            logger.warning("tool permissions unavailable for this turn: %s", exc)
            allowed_tools = set()  # Undecided: the turn runs without them.
        if allowed_tools is not None:
            payload = {
                **payload,
                "tools": [t for t in (payload.get("tools") or []) if t in allowed_tools],
            }
        payload = {**payload, "llm_selection": llm_selection}
        if linked_task_ids is not None:
            from deeptutor.services.workspace.context import current_workspace_id

            await asyncio.to_thread(
                self._composition_providers.link_tasks,
                current_workspace_id(),
                session["id"],
                linked_task_ids,
            )
        preference_update: dict[str, Any] = {
            # Auto-routing is a one-turn execution choice; keep the durable
            # preference on what the caller explicitly selected.
            "capability": requested_capability,
            "tools": list(payload.get("tools") or []),
            "knowledge_bases": list(payload.get("knowledge_bases") or []),
            "language": str(payload.get("language") or "en"),
            # Who this conversation is handed to; "" when DeepTutor answers.
            # The client restates it every turn, so the last one is current.
            "answer_by": str(payload.get("answer_by") or ""),
        }
        if payload.get("capability_once"):
            # One turn in another mode; the conversation keeps its own.
            preference_update.pop("capability")
        if "workspace_id" not in preferences:
            preference_update["workspace_id"] = content_workspace_id or None
        # Missing legacy chat fields should not manufacture an empty stored
        # preference. Explicit empties still clear a workspace, while a
        # non-empty legacy capability is persisted as part of migration.
        if workspace_mode_explicit or workspace_mode:
            preference_update["workspace_mode"] = workspace_mode

        raw_selection_context = payload.get("selection_tutor_context")
        if isinstance(raw_selection_context, dict):
            selection_tutor_context = _extract_side_chat_context(
                {"selection_tutor_context": dict(raw_selection_context)}
            )
            if selection_tutor_context is None:
                raise RuntimeError(
                    "A Little Tutor thread needs selected text or the conversation it is about"
                )
            try:
                resolved_selection_context = await _resolve_side_chat_context(
                    self.store,
                    selection_tutor_context,
                )
            except ValueError as exc:
                raise RuntimeError(str(exc)) from exc
            # The executor resolves again when the turn runs; a side chat's
            # transcript is that resolution's output, not part of the request.
            selection_tutor_context = {
                key: value
                for key, value in resolved_selection_context.items()
                if key != "conversation_messages"
            }
            payload["selection_tutor_context"] = selection_tutor_context
            parent_session_id = str(selection_tutor_context.get("parent_session_id") or "").strip()
            if parent_session_id == session["id"]:
                raise RuntimeError("A selection tutor session cannot parent itself")
            if parent_session_id:
                quoted_message_id = selection_tutor_context.get("quoted_message_id")
                if quoted_message_id is not None:
                    source_role = await parent_message_role(
                        self.store, parent_session_id, quoted_message_id
                    )
                    if source_role is None:
                        # A deleted or foreign message must not become an
                        # invisible anchor; treat it as an explicit detach.
                        logger.warning(
                            "side chat quoted message %s is not in parent %s",
                            quoted_message_id,
                            parent_session_id,
                        )
                        selection_tutor_context["quoted_message_id"] = None
                        selection_tutor_context.pop("source_message_role", None)
                    else:
                        selection_tutor_context["source_message_role"] = source_role
                elif (
                    "quoted_message_id" not in selection_tutor_context
                    and selection_tutor_context.get("selected_text")
                ):
                    # Legacy selection clients persisted the branch tip as an
                    # anchor; keep it only when it is really a parent message.
                    legacy_source = selection_tutor_context.get("source_message_id")
                    if (
                        legacy_source is not None
                        and await parent_message_role(self.store, parent_session_id, legacy_source)
                        is None
                    ):
                        selection_tutor_context.pop("source_message_id", None)
                from deeptutor.services.session.organization import (
                    validate_parent_assignment,
                )

                try:
                    parent_session = await validate_parent_assignment(
                        self.store,
                        session_id=session["id"],
                        parent_session_id=parent_session_id,
                    )
                except LookupError as exc:
                    raise RuntimeError(
                        t("turn.parent_missing", language=str(payload.get("language") or "en"))
                    ) from exc
                except ValueError as exc:
                    raise RuntimeError(str(exc)) from exc
                parent_preferences = parent_session.get("preferences") or {}
                if "workspace_id" in parent_preferences:
                    inherited_id = str(parent_preferences.get("workspace_id") or "")
                    preference_update["workspace_id"] = inherited_id or None
                    workspace_service = get_content_workspace_service()
                    inherited_binding = (
                        workspace_service.validate_chat_binding(inherited_id, existing=True)
                        if inherited_id
                        else workspace_service.session_binding(parent_session_id)
                    )
                    payload["_content_workspace_id"] = inherited_binding.workspace_id
                    payload["_workspace_instructions"] = workspace_service.workspace_instructions(
                        inherited_binding.workspace_id
                    )
                preference_update.update(
                    {
                        "parent_session_id": parent_session_id,
                        "session_kind": "selection_tutor",
                        **_tutor_thread_preferences(selection_tutor_context),
                    }
                )
        if llm_selection:
            preference_update["llm_selection"] = llm_selection
        if persona_explicit:
            # Persist explicit set AND explicit clear ("" = back to Default).
            preference_update["persona"] = persona_pref
        if "create_target" in payload:
            # Same explicit-set-and-explicit-clear shape as persona: the web
            # client sends create_target on every turn, so its presence alone
            # (including an empty/null clear) is what makes it durable.
            preference_update["create_target"] = payload.get("create_target") or ""
        if skills_explicit:
            preference_update["skills"] = selected_skills
        if mcp_explicit:
            preference_update["mcp"] = selected_mcp
        from .resource_reuse import apply_resource_reuse

        apply_resource_reuse(preference_update, resource_reuse, persistent_kbs)
        if mastery_path_explicit and workspace_mode != WORKSPACE_MODE_MASTERY:
            # Learning-mode turns persist their resolved path once the course
            # context returns (``_open_course``); an unbound one leaves it alone.
            preference_update["mastery_path_id"] = mastery_path_id
            # …and what the conversation is for, which is decided when it is
            # opened and must survive every later turn that does not restate it.
            if mastery_session_mode:
                preference_update["mastery_session_mode"] = mastery_session_mode
        files = await self._message_files(session["id"], payload, saved_attachments)
        payload = {
            **payload,
            "attachments": files.records,
            "_new_attachment_ids": files.new_ids,
        }
        lease = None
        if self.coordinator is not None:
            turn_id = f"turn_{int(time.time() * 1000)}_{uuid.uuid4().hex[:10]}"
            lease = await self.coordinator.acquire_turn(
                turn_id,
                f"{self._coordination_scope}:{session['id']}",
                self.owner_id,
            )
            if lease is None:
                raise ActiveTurnConflict("Session already has an active or recovering turn")
        execution = _TurnExecution(
            turn_id=lease.turn_id if lease is not None else "",
            session_id=session["id"],
            capability=capability,
            payload=dict(payload),
            lease=lease,
            preparation_task=asyncio.current_task(),
        )
        try:
            # Admission owns renewal before any storage or course preparation
            # can block. Its thread remains the same through runner handoff.
            self._start_turn_heartbeat(execution)
            if lease is not None:
                # Shutdown must also see admission storage, before begin_turn
                # has returned the durable row used by normal preparation.
                async with self._lock:
                    self._executions[execution.turn_id] = execution
            # Before the turn exists and anything is saved: when another message was first to
            # take a file, this one is refused.
            await files.take(session["id"])
            if not payload.get("preserve_session_preferences"):
                await self.store.update_session_preferences(session["id"], preference_update)
            elif persist_llm_selection_only and preference_update.get("llm_selection"):
                # A recovered turn keeps the failed turn's context, but the model
                # it ran with is the one the user selected now. Persist just
                # that, so the choice survives a reload, and leave the failed
                # turn's other preferences where they are (#2105).
                await self.store.update_session_preferences(
                    session["id"],
                    {"llm_selection": preference_update["llm_selection"]},
                )
            submission_kwargs = {}
            if (
                payload.get("client_submission_id")
                and payload.get("persist_user_message", True)
                and not payload.get("regenerate")
                and callable(getattr(self.store, "reserve_submission", None))
            ):
                submission_kwargs["submission_id"] = payload["client_submission_id"]
            if lease is None:
                turn = await self.store.create_turn(
                    session["id"], capability=capability, **submission_kwargs
                )
            else:
                admission = asyncio.create_task(
                    self.store.begin_turn(
                        session["id"],
                        capability=capability,
                        turn_id=lease.turn_id,
                        owner_id=lease.owner_id,
                        fencing_token=lease.fencing_token,
                        **submission_kwargs,
                    )
                )
                try:
                    turn = await asyncio.shield(admission)
                except asyncio.CancelledError:
                    # Cancelling the await cannot stop SQLite's worker. Keep
                    # renewal and the recovery index until its outcome is known.
                    while not admission.done():
                        try:
                            await asyncio.shield(admission)
                        except asyncio.CancelledError:
                            continue
                        except Exception:
                            break
                    # A committed (or uncertain) admission must expire into
                    # recovery, rather than lose its index entry on release.
                    execution.lease_lost |= (
                        admission.cancelled()
                        or admission.exception() is not None
                        or (
                            admission.result()["id"] == lease.turn_id
                            and not admission.result().get(SUBMISSION_REPLAY_FIELD, False)
                        )
                    )
                    raise
        except BaseException:
            try:
                with contextlib.suppress(asyncio.CancelledError):
                    await files.give_back(self.store, session["id"])
                await self._release_turn_lease(execution)
            finally:
                async with self._lock:
                    self._executions.pop(execution.turn_id, None)
            raise
        if turn.pop(SUBMISSION_REPLAY_FIELD, False):
            try:
                await files.give_back(self.store, session["id"])
                await self._release_turn_lease(execution)
            finally:
                async with self._lock:
                    self._executions.pop(execution.turn_id, None)
            return session, turn
        execution.turn_admitted = True
        user_message_id = turn.pop(SUBMISSION_USER_FIELD, None)
        prior_assistant_id = turn.pop(SUBMISSION_ASSISTANT_FIELD, None)
        prior_turn_id = turn.pop(SUBMISSION_PREVIOUS_TURN_FIELD, None)
        if user_message_id is not None:
            payload = {
                **payload,
                "persist_user_message": False,
                "regenerate": True,
                "regenerated_from_message_id": user_message_id,
                "parent_message_id": user_message_id,
                "superseded_turn_id": prior_turn_id,
            }
            if replace_assistant_message_id is None:
                replace_assistant_message_id = prior_assistant_id
        execution.turn_id = turn["id"]
        execution.payload = dict(payload)
        session_metadata: dict[str, Any] = {
            "session_id": session["id"],
            "turn_id": turn["id"],
        }
        regenerated_from = payload.get("regenerated_from_message_id")
        if regenerated_from is not None:
            session_metadata["regenerated_from_message_id"] = regenerated_from
        superseded_turn_id = payload.get("superseded_turn_id")
        if superseded_turn_id:
            session_metadata["superseded_turn_id"] = str(superseded_turn_id)
        if payload.get("regenerate"):
            session_metadata["regenerate"] = True
        void_delivery_failed = False
        try:
            # Preparation counts as a live owner for local orphan recovery and
            # shutdown, even before a runner task exists.
            async with self._lock:
                self._executions[turn["id"]] = execution
            if execution.lease is not None and self.coordinator is not None:
                execution.coordination_task = asyncio.create_task(
                    self._coordinate_execution(execution)
                )
            await self._publish_live_event(
                execution,
                StreamEvent(
                    type=StreamEventType.SESSION,
                    source="turn_runtime",
                    metadata=session_metadata,
                ),
            )
            if regenerated_from is not None:
                # No new user row names this turn, so attachment reads find its question through
                # this event, possibly before the periodic flush.
                await self._persist_session_event(execution)
            from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes
            from deeptutor.services.session.turn_changes import (
                TranscriptMutation,
                abandoned_refs,
                newest_descendant,
                voided_event,
            )

            lifecycle = compose_turn_changes(self.store)
            abandoned = None
            if payload.get("edited_message_id") is not None and not payload.get("regenerate"):
                abandoned = await abandoned_refs(
                    self.store, session["id"], payload.get("parent_message_id")
                )
            elif "parent_message_id" in payload and not payload.get("regenerate"):
                # An ordinary send. Its page may predate later turns, so this
                # runs after admission, when no other turn is still writing.
                payload["parent_message_id"] = await newest_descendant(
                    self.store, session["id"], payload["parent_message_id"]
                )
                execution.payload["parent_message_id"] = payload["parent_message_id"]
            change = None
            if payload.get("regenerate") or (
                abandoned and (abandoned.turn_ids or abandoned.message_ids)
            ):
                scope = lifecycle.scope
                removed = (
                    (str(replace_assistant_message_id),)
                    if replace_assistant_message_id is not None
                    else ()
                )
                change = voided_event(
                    scope,
                    session["id"],
                    replacement_turn_id=turn["id"],
                    turn_ids=tuple(
                        dict.fromkeys(
                            [
                                *([str(superseded_turn_id)] if superseded_turn_id else []),
                                *(abandoned.turn_ids if abandoned else ()),
                            ]
                        )
                    ),
                    message_ids=tuple(
                        dict.fromkeys(
                            [
                                *removed,
                                *(abandoned.message_ids if abandoned else ()),
                            ]
                        )
                    ),
                )
                parent = payload.get("parent_message_id")
                mutation = TranscriptMutation(
                    "replace_answer" if removed else "select_branch",
                    str(replace_assistant_message_id) if removed else None,
                    removed,
                    str(parent) if parent is not None else None,
                    branch_content=(
                        str(payload.get("content") or "") if not payload.get("regenerate") else None
                    ),
                    branch_capability=capability,
                    branch_turn_id=turn["id"],
                    branch_submission_id=str(payload.get("client_submission_id") or ""),
                    # The turn may end before it has read them.
                    branch_attachments=tuple(payload["attachments"]),
                )
                execution.branch_user_message_id = await lifecycle.worker(
                    self.store.apply_turn_void, change, mutation
                )
                try:
                    await lifecycle.worker(lifecycle.void, change)
                except Exception:
                    void_delivery_failed = True
                    raise
            execution.superseded_turn_id = str(superseded_turn_id or "")
            execution.abandoned_refs = abandoned
            if workspace_mode == WORKSPACE_MODE_MASTERY:
                course_context = await self._course_context(
                    lifecycle,
                    session_id=session["id"],
                    turn_id=turn["id"],
                    capability=capability,
                    payload=payload,
                    path_hint=configured_mastery_path_id,
                    path_explicit=mastery_path_explicit,
                    remembered_path_id=_mastery_path_id(preferences.get("mastery_path_id")),
                    mode=str(mastery_session_mode or ""),
                )
                self._check_turn_ownership(execution)
                await self._open_course(
                    execution,
                    lifecycle,
                    course_context,
                    session_id=session["id"],
                    turn_id=turn["id"],
                    capability=capability,
                    payload=payload,
                    mode=mastery_session_mode,
                )
            self._check_turn_ownership(execution)
            async with self._lock:
                from deeptutor.services.workspace.activity import acquire_activity

                activity = acquire_activity()
                try:
                    execution.task = asyncio.create_task(self._run_turn(execution))
                except BaseException:
                    activity.close()
                    raise
                execution.task.add_done_callback(lambda _done: activity.close())
                execution.task.add_done_callback(lambda done: self._turn_task_done(execution, done))
                execution.preparation_task = None
        except (Exception, asyncio.CancelledError) as exc:
            async with self._lock:
                self._executions.pop(turn["id"], None)
            try:
                with contextlib.suppress(asyncio.CancelledError):
                    await files.give_back(self.store, session["id"])
                if course_context is not None:
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await asyncio.shield(self._finish_course_turn(turn["id"], status="failed"))
                if not execution.lease_lost:
                    # The refusal reply shows these two as they are; the rest
                    # can carry text this program did not write.
                    shown_error = (
                        str(exc)
                        if isinstance(exc, (RuntimeError, asyncio.CancelledError))
                        else error_text(exc, language=str(payload.get("language") or "en"))
                    )
                    logger.warning(
                        "Turn %s was rejected, shown as %r", turn["id"], shown_error, exc_info=exc
                    )
                    with contextlib.suppress(Exception):
                        await self._transition_execution(
                            execution,
                            "failed",
                            error=shown_error,
                            failure_code="rejected",
                            retryable=void_delivery_failed,
                        )
            finally:
                execution.preparation_task = None
                await self._release_turn_lease(execution)
            raise
        return session, turn

    async def _persist_session_event(self, execution: _TurnExecution) -> None:
        """Survive one short write lock; the learner never sees the database's own words."""
        for last in (False, True):
            try:
                await self._flush_buffered_events(execution)
                return
            except sqlite3.OperationalError as exc:
                logger.warning(
                    "Could not persist the start of turn %s: %s",
                    execution.turn_id,
                    type(exc).__name__,
                )
                if last:
                    from deeptutor.services.i18n import t

                    raise RuntimeError(t("api.turn_not_started")) from None
                await asyncio.sleep(0.2)

    async def _course_context(
        self,
        lifecycle: Any,
        *,
        session_id: str,
        turn_id: str,
        capability: str,
        payload: dict[str, Any],
        path_hint: str,
        path_explicit: bool,
        remembered_path_id: str,
        mode: str,
    ) -> CourseContext | None:
        """Steps 1–2 of a learning-mode send.

        Deliver this session's pending turn voids, then call ``match_course`` on the
        conversation's first learning-mode turn and ``course_context`` otherwise —
        never both. Any academic failure returns None so the turn runs unbound;
        only a native path other than the conversation's own rejects the turn.
        """
        from deeptutor.learning.turn_hooks import CourseContextRequest, CourseMatchRequest

        hooks = lifecycle.hooks
        if hooks is None:
            return None
        # A card answer or skip is not a message to match or check for a course shift.
        card_turn = bool(payload.get("mastery_answer") or payload.get("mastery_skip"))
        content = "" if card_turn else str(payload.get("content") or "")
        try:
            if not await lifecycle.worker(lifecycle.deliver, session_id, immediate=True):
                logger.warning("Pending turn voids for %s; running unbound", session_id)
                return None
            if capability == "tm_mastery" and _first_learning_turn(
                await self.store.get_messages(session_id)
            ):
                return await hooks.match_course(
                    CourseMatchRequest(
                        session_id=session_id,
                        turn_id=turn_id,
                        content=content,
                        language=str(payload.get("language") or ""),
                        path_hint=path_hint,
                        explicit_path_id=path_hint if path_explicit else "",
                        requested_mode=mode,
                    )
                )
            return await hooks.course_context(
                CourseContextRequest(
                    session_id=session_id,
                    mode=mode,
                    path_hint=path_hint,
                    remembered_path_id=remembered_path_id,
                    content=content,
                )
            )
        except Exception as exc:
            if str(exc).startswith("mastery_session_topic_mismatch"):
                raise
            logger.warning("Course context failed for %s; running unbound", turn_id, exc_info=True)
            return None

    async def _open_course(
        self,
        execution: _TurnExecution,
        lifecycle: Any,
        context: CourseContext | None,
        *,
        session_id: str,
        turn_id: str,
        capability: str,
        payload: dict[str, Any],
        mode: str | None,
    ) -> None:
        """Steps 3–4: record a card answer, then publish the course before execution.

        A card answer sent while the academic side is unavailable fails the turn so
        the answer is not lost. An unbound teaching turn still
        publishes ``SESSION_META {tm_course: status=none}``. An outline turn that names
        a course is refused instead: it writes, and only to that course.
        """
        from deeptutor.learning.service import course_session_metadata, empty_course_block
        from deeptutor.learning.turn_hooks import CardAnswer

        named = str(payload.get("mastery_path_id") or "")
        # A conversation without a course remembers the path of its own, under its own id.
        if context is None and capability == "mastery_path" and named not in {"", session_id}:
            # Without its course an outline turn would write to a path of its own.
            from deeptutor.services.i18n import t

            raise RuntimeError(t("turn.course_unavailable", language=payload.get("language")))
        path_id = context.path_id if context is not None else ""
        if context is not None:
            mode = context.mode or None
        execution.payload.update(mastery_path_id=path_id, mastery_session_mode=mode)
        if capability == "tm_mastery":
            execution.payload["_tm_course"] = (
                context.course_block if context is not None else empty_course_block()
            )
        card_answer = payload.get("mastery_answer") or {}
        if isinstance(card_answer, dict) and card_answer.get("question_id"):
            if context is None:
                raise RuntimeError("Academic service unavailable; retry the answer")
            if path_id:
                # Before the first context build, so the tutor's first mastery
                # status already reports this answer.
                await lifecycle.hooks.record_answer(
                    path_id=path_id,
                    session_id=session_id,
                    turn_id=turn_id,
                    answer=CardAnswer(
                        question_id=str(card_answer["question_id"]),
                        text=str(card_answer.get("text") or ""),
                        answers=card_answer.get("answers"),
                    ),
                )
        if path_id and not payload.get("preserve_session_preferences"):
            update: dict[str, Any] = {"mastery_path_id": path_id}
            if mode:
                update["mastery_session_mode"] = mode
            await self.store.update_session_preferences(session_id, update)
        if context is not None:
            await self._publish_course_opening(execution, context)
        elif capability == "tm_mastery":
            await self._publish_live_event(
                execution,
                StreamEvent(
                    type=StreamEventType.SESSION_META,
                    source="turn_runtime",
                    metadata={"tm_course": course_session_metadata(empty_course_block())},
                ),
            )
        persisted_turn = await self.store.get_turn(turn_id)
        if persisted_turn is None or persisted_turn.get("status") != "running":
            # An administrative reset or delete can cancel the turn while the
            # academic calls run; never launch execution after that.
            raise RuntimeError("Turn was cancelled while starting")

    async def regenerate_last_turn(
        self,
        session_id: str,
        overrides: dict[str, Any] | None = None,
        *,
        message_id: int | None = None,
        newest_seen_message_id: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        session_id = str(session_id or "").strip()
        if not session_id:
            raise RuntimeError("nothing_to_regenerate")
        from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes

        lifecycle = compose_turn_changes(self.store)
        async with lifecycle.exclusion(session_id):
            return await self._regenerate_last_turn(
                session_id, overrides, message_id, newest_seen_message_id
            )

    async def _regenerate_last_turn(
        self,
        session_id: str,
        overrides: dict[str, Any] | None = None,
        message_id: int | None = None,
        newest_seen_message_id: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Re-run the prior user message in ``session_id``.

        ``message_id`` names the turn as the page shows it. The browser always
        sends it: a turn that is no longer the newest of its branch is refused,
        and nothing is voided. Without it, the last user message is re-run.

        Deletes the trailing assistant message (if any), then dispatches a new
        turn with ``persist_user_message=False`` and ``regenerate=True`` so
        the runtime knows not to duplicate the user row or refresh long-term
        memory a second time. The original user message stays in place.

        ``overrides.replay_snapshot`` opts into restoring the saved per-turn
        request for a persisted failed-turn Resend. Without it, Regenerate
        retains its session-preference behavior. Explicit overrides win over
        saved fields, including empty lists and strings.
        """
        session_id = str(session_id or "").strip()
        if not session_id:
            raise RuntimeError("nothing_to_regenerate")

        session = await self.store.get_session(session_id)
        if session is None:
            raise RuntimeError("nothing_to_regenerate")

        active = await self.store.get_active_turn(session_id)
        if active is not None:
            raise ActiveTurnConflict("regenerate_busy", turn_id=str(active.get("id") or ""))

        if message_id is not None:
            from deeptutor.services.session.turn_changes import regeneration_target

            last_user, last_message = await regeneration_target(
                self.store, session_id, message_id, newest_seen_message_id
            )
        else:
            last_user = await self.store.get_last_message(session_id, role="user")
            if last_user is None:
                raise RuntimeError("nothing_to_regenerate")
            last_message = await self.store.get_last_message(session_id)
        previous_turn_id: str | None = None
        if last_message is not None and last_message.get("role") == "assistant":
            message_metadata = last_message.get("metadata")
            if isinstance(message_metadata, dict):
                # The executor stamps the producing turn on the assistant row.
                previous_turn_id = str(message_metadata.get("turn_id") or "") or None
            for event in [] if previous_turn_id else last_message.get("events") or []:
                turn_id = str((event or {}).get("turn_id") or "")
                if turn_id:
                    previous_turn_id = turn_id
                    break

        preferences = session.get("preferences") or {}
        overrides = dict(overrides or {})
        replay_snapshot = overrides.pop("replay_snapshot", False) is True
        snapshot = {}
        metadata = last_user.get("metadata") or {}
        if isinstance(metadata, dict):
            candidate = metadata.get("request_snapshot") or metadata.get("requestSnapshot")
            if isinstance(candidate, dict):
                # Keep historical inputs readable without rewriting their
                # stored row, but do not replay retired partner options.
                snapshot = dict(candidate)
                raw_saved_config = snapshot.get("config")
                saved_config = dict(raw_saved_config) if isinstance(raw_saved_config, dict) else {}
                for key in (
                    "consult_partner_id",
                    "partner_discussion_group_id",
                    "partner_group_references",
                ):
                    saved_config.pop(key, None)
                if str(saved_config.get("answer_by") or "").strip().startswith("partner:"):
                    saved_config.pop("answer_by")
                snapshot["config"] = saved_config
                if str(snapshot.get("answerBy") or "").strip().startswith("partner:"):
                    snapshot.pop("answerBy")
                if isinstance(snapshot.get("historyReferences"), list):
                    snapshot["historyReferences"] = [
                        reference
                        for reference in snapshot["historyReferences"]
                        if not str(reference).startswith("partner:")
                    ]

        capability = str(
            overrides.get("capability")
            or last_user.get("capability")
            or preferences.get("capability")
            or "chat"
        )
        tools = list(
            overrides.get("tools")
            if overrides.get("tools") is not None
            else preferences.get("tools") or []
        )
        knowledge_bases = list(
            overrides.get("knowledge_bases")
            if overrides.get("knowledge_bases") is not None
            else preferences.get("knowledge_bases") or []
        )
        skills = list(
            overrides.get("skills")
            if overrides.get("skills") is not None
            else preferences.get("skills") or []
        )
        mcp = list(
            overrides.get("mcp")
            if overrides.get("mcp") is not None
            else preferences.get("mcp") or []
        )
        from deeptutor.services.settings.interface_settings import get_turn_response_language

        language = get_turn_response_language()

        config: dict[str, Any] = dict(overrides.get("config") or {})
        consultation_fields = {}
        snapshot_config = snapshot.get("config") or {}
        for field, snapshot_key in (("answer_by", "answerBy"),):
            consultation_fields[field] = (
                overrides[field]
                if field in overrides
                else config.get(field, snapshot.get(snapshot_key, snapshot_config.get(field)))
            )

        llm_selection = (
            overrides.get("llm_selection")
            if overrides.get("llm_selection") is not None
            else snapshot.get("llmSelection") or preferences.get("llm_selection")
        )
        mastery_path_id = _mastery_path_id(
            overrides.get("mastery_path_id")
            if "mastery_path_id" in overrides
            else snapshot.get("masteryPathId") or preferences.get("mastery_path_id")
        )
        workspace_mode = _workspace_mode(
            overrides.get("workspace_mode")
            if "workspace_mode" in overrides
            else snapshot.get("workspaceMode") or preferences.get("workspace_mode"),
            capability=capability,
        )

        payload: dict[str, Any] = {
            "session_id": session_id,
            "capability": capability,
            "capability_once": "capability" not in overrides
            and snapshot.get("capabilityOnce") is True,
            "workspace_mode": workspace_mode,
            "content": str(last_user.get("content", "") or ""),
            "tools": tools,
            "knowledge_bases": knowledge_bases,
            "skills": skills,
            "mcp": mcp,
            "language": language,
            "history_references": list(
                overrides.get("history_references")
                if overrides.get("history_references") is not None
                else [
                    reference
                    for reference in preferences.get("history_references") or []
                    if not str(reference).startswith("partner:")
                ]
            ),
            "book_references": list(
                overrides.get("book_references")
                if overrides.get("book_references") is not None
                else snapshot.get("bookReferences") or []
            ),
            "mastery_path_id": mastery_path_id,
            # A regenerate must run as the same kind of conversation the turn
            # originally ran as, or it would be handed a different tool surface
            # than the answer it is replacing.
            "mastery_session_mode": (
                overrides.get("mastery_session_mode")
                if "mastery_session_mode" in overrides
                else preferences.get("mastery_session_mode")
            ),
            # The create-mode chip is a durable session preference like
            # persona, but — unlike persona — ordinary chat turns always send
            # it explicitly, so an un-set key here would read as "leave it to
            # start_turn's own fallback" and silently drop it. Restore it
            # explicitly so a plain Regenerate keeps authoring the same draft.
            "create_target": (
                overrides.get("create_target")
                if "create_target" in overrides
                else snapshot.get("createTarget") or preferences.get("create_target")
            )
            or None,
            "config": config,
            **consultation_fields,
            "persist_user_message": False,
            "regenerate": True,
            "regenerated_from_message_id": last_user["id"],
        }
        if message_id is not None:
            # The answer and its context belong to the named turn's branch,
            # which need not be the one written last.
            payload["parent_message_id"] = last_user["id"]
        if (
            not previous_turn_id
            and capability == "tm_mastery"
            and last_message is not None
            and last_message.get("role") == "assistant"
        ):
            # Persisted assistant rows do not always carry their events; the course turn record keeps
            # the message id of the teaching turn it ended.
            from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes

            with contextlib.suppress(Exception):
                previous_turn_id = await compose_turn_changes(self.store).hooks.turn_for_message(
                    session_id, last_message["id"]
                )
        if previous_turn_id:
            payload["superseded_turn_id"] = previous_turn_id
        if llm_selection:
            payload["llm_selection"] = llm_selection

        if replay_snapshot:
            payload["preserve_session_preferences"] = True
            # The ordinary Regenerate path intentionally uses current session
            # preferences for many fields. Resend instead repeats the failed
            # message's saved request. Keys absent from an older snapshot keep
            # the legacy fallback, while explicit overrides always take
            # precedence, even when they clear a field.
            for field, snapshot_key in _REPLAY_SNAPSHOT_FIELDS.items():
                if field in overrides:
                    payload[field] = overrides[field]
                elif snapshot_key in snapshot:
                    payload[field] = snapshot[snapshot_key]

        # Validate the complete replay request before removing the answer it
        # supersedes. A malformed stored snapshot or override must leave the
        # visible conversation intact so the learner can retry safely.
        TurnRequest.model_validate(payload)
        replace_assistant_message_id = (
            last_message["id"]
            if last_message is not None and last_message.get("role") == "assistant"
            else None
        )
        # A Resend runs with the model the user has selected now, so that one
        # choice is written back to the conversation. The failed turn's other
        # preferences are not (#2105).
        attachments = saved_records(last_user)
        if replace_assistant_message_id is None:
            return await self._start_turn(
                payload,
                persist_llm_selection_only=replay_snapshot,
                saved_attachments=attachments,
            )
        return await self._start_turn(
            payload,
            replace_assistant_message_id=replace_assistant_message_id,
            persist_llm_selection_only=replay_snapshot,
            saved_attachments=attachments,
        )
