# Modified by the Gradus project, 2026.
"""Generated behavior slice of the unified turn runtime."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Coroutine
import contextlib
from contextvars import Token
import logging
from typing import TYPE_CHECKING, Any

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.services.public_errors import error_text
from deeptutor.services.session.artifact_attachments import (
    artifact_attachments,
    fill_preview_text,
)
from deeptutor.services.session.model_history import SOURCE_MESSAGE_METADATA_KEY
from deeptutor.services.session.ports import TURN_POINTS_METADATA_KEY
from deeptutor.services.session.provider_response_state import (
    normalize_provider_response_state,
)
from deeptutor.services.session.workspace_preferences import (
    WORKSPACE_MODE_MASTERY,
)
from deeptutor.services.workspace.activity import workspace_writer

from .._turn_runtime_shared import (
    _assemble_persisted_answer,
    _build_question_bank_context,
    _clip_text,
    _count_branch_user_turns,
    _extract_side_chat_context,
    _format_side_chat_context,
    _mastery_loop_managed,
    _mastery_path_id,
    _request_snapshot_metadata,
    _resolve_side_chat_context,
    _should_capture_assistant_content,
    _stamp_content_offset,
    _TurnExecution,
    _workspace_mode,
    extract_followup_question_context,
    format_followup_question_context,
    repair_chinese_emphasis_for_persistence,
    resolve_turn_failure_metadata,
    resolve_turn_outcome,
)
from ..quote_attachments import is_quote, quote_block, read_quotes, with_quotes
from .inbox import TurnInbox

if TYPE_CHECKING:
    from deeptutor.learning.turn_hooks import CardTurnOutcome
    from deeptutor.runtime.coordination import RuntimeCoordinator
    from deeptutor.services.llm.config import LLMConfig
    from deeptutor.services.session.protocol import SessionStoreProtocol

logger = logging.getLogger(__name__)

#: A teaching turn waits this long for the files it brings, never for those of earlier turns.
#: The tutor says which files are still being read.
TEACHING_PARSE_WAIT_S = 5.0


#: How long a cancelled turn may still take to store and announce its complete answer.
_FINISH_GRACE_SECONDS = 5.0
#: After that it is cancelled this often, for a step that lets a cancellation pass.
_FINISH_CANCEL_INTERVAL_SECONDS = 0.5


def _card_inputs(answer: Any, skip: Any):
    """Project untrusted card payloads onto the academic card value contract."""
    from deeptutor.learning.turn_hooks import CardAnswer, CardSkip

    answer_value = None
    skip_value = None
    if isinstance(answer, dict) and answer.get("question_id"):
        answer_value = CardAnswer(
            question_id=str(answer["question_id"]),
            text=str(answer.get("text") or ""),
            answers=answer.get("answers") if isinstance(answer.get("answers"), dict) else None,
        )
    if isinstance(skip, dict) and skip.get("question_id"):
        skip_value = CardSkip(question_id=str(skip["question_id"]))
    return answer_value, skip_value


def _mastery_mode_after_turn(context: Any) -> str:
    """The announced mode may be pending while an outline-only turn finishes."""
    metadata = context.metadata
    return str(
        metadata.get("pending_mastery_session_mode") or metadata.get("mastery_session_mode") or ""
    )


async def _finish_despite_cancellation(
    execution: _TurnExecution,
    work: Coroutine[Any, Any, None],
    *,
    clock: Callable[[], float] | None = None,
) -> None:
    """Await ``work``; a cancellation that arrives meanwhile is raised after it.

    Work that hangs is cancelled ``_FINISH_GRACE_SECONDS`` after that, so it
    cannot hold up a shutdown. A turn that lost its lease may not write any
    more: its work is cancelled at once.
    """
    clock = clock or asyncio.get_running_loop().time
    task = asyncio.create_task(work)
    deadline: float | None = None
    while not task.done():
        wait = None if deadline is None else deadline - clock()
        if wait is not None and wait <= 0:
            task.cancel()
            wait = _FINISH_CANCEL_INTERVAL_SECONDS
        try:
            await asyncio.wait({task}, timeout=wait)
        except asyncio.CancelledError:
            if execution.lease_lost:
                deadline = clock()
            elif deadline is None:
                deadline = clock() + _FINISH_GRACE_SECONDS
    task.result()
    if deadline is not None:
        raise asyncio.CancelledError


class TurnExecutor:
    #: The persisted assistant-metadata key carrying a learning turn's focus facts.
    FOCUS_METADATA_KEY = "tm_turn_focus"

    if TYPE_CHECKING:
        store: SessionStoreProtocol
        coordinator: RuntimeCoordinator | None
        turn_engine: Any
        _lock: asyncio.Lock
        _executions: dict[str, _TurnExecution]
        _reply_queues: dict[str, asyncio.Queue[dict[str, Any] | None]]
        _inboxes: dict[str, TurnInbox]

        def _create_context_builder(self, *, tutoring: bool = False) -> Any: ...

        async def _publish_live_event(
            self,
            execution: _TurnExecution,
            event: StreamEvent,
        ) -> dict[str, Any]: ...

        async def _grade_or_skip(
            self,
            execution: _TurnExecution,
            *,
            path_id: str,
            answer: dict[str, Any],
            skip: dict[str, Any],
        ) -> CardTurnOutcome: ...

        async def _publish_mastery_path_change(
            self,
            execution: _TurnExecution,
            *,
            capability_name: str,
            started_on: str,
            ended_on: str,
            mastery_mode: bool = False,
        ) -> None: ...

        async def _publish_mastery_mode_change(
            self,
            execution: _TurnExecution,
            *,
            started_in: str,
            ended_in: str,
        ) -> None: ...

        async def _flush_buffered_events(self, execution: _TurnExecution) -> None: ...

        async def _publish_course_closing(self, execution: _TurnExecution) -> None: ...

        @staticmethod
        async def _finish_course_turn(
            turn_id: str, *, status: str = "", message_id: Any = None
        ) -> None: ...

        async def _transition_execution(
            self,
            execution: _TurnExecution,
            status: str,
            error: str = "",
            *,
            failure_code: str = "",
            retryable: bool = False,
        ) -> bool: ...

        async def _release_turn_lease(self, execution: _TurnExecution) -> None: ...

        async def _open_turn_tail(self, execution: _TurnExecution) -> None: ...

        async def _close_turn_tail(self, execution: _TurnExecution) -> None: ...

        async def _maybe_generate_session_title(
            self,
            *,
            execution: _TurnExecution,
            session_id: str,
            ui_language: str,
        ) -> None: ...

    @workspace_writer
    async def _read_new_files(
        self, session_id: str, records: list[dict[str, Any]], new_ids: set[str]
    ) -> None:
        """Queue the parse of the new documents and name those the built-in extractor reads.

        A file whose turn stopped before this step counts as new.
        """
        from deeptutor.services.config.runtime_settings import get_chat_attachment_limits
        from deeptutor.services.rag import attachment_parse_status
        from deeptutor.services.session.attachments import (
            attachment_is_image,
            queue_attachment_parse,
            resolve_attachment_original,
        )

        limits = get_chat_attachment_limits()
        for record in records:
            filename, mime_type = record["filename"], record["mime_type"]
            if not record["id"] or is_quote(record) or record["type"] == "image":
                continue
            if record["id"] not in new_ids and await asyncio.to_thread(
                attachment_parse_status, session_id, record["id"]
            ):
                continue
            path = resolve_attachment_original(session_id, record["id"], filename)
            try:
                if path is None:
                    raise FileNotFoundError("the original is gone")
                size = (await asyncio.to_thread(path.stat)).st_size
            except OSError as exc:
                logger.warning("attachment %s could not be read: %s", record["id"], exc)
                continue
            if not attachment_is_image(filename, mime_type):
                await queue_attachment_parse(session_id, record["id"], filename, mime_type, path)
            if size <= limits.max_file_bytes:
                record["path"] = str(path)

    async def _run_turn(self, execution: _TurnExecution) -> None:
        payload = execution.payload
        tool_permission_notice = str(payload.pop("_tool_permission_notice", "") or "")
        session_id = execution.session_id
        capability_name = execution.capability
        workspace_mode = _workspace_mode(payload.get("workspace_mode"), capability=capability_name)
        mastery_loop_managed = _mastery_loop_managed(workspace_mode, capability_name)
        turn_id = execution.turn_id
        # A tm_mastery turn carries its course block and owns a course turn record.
        course_block = payload.get("_tm_course")
        course_turn_status = ""
        course_message_id: Any = None
        # What this turn saved, for the DONE of any ending. ``None`` is unsaved.
        new_user_message_id: int | str | None = None
        assistant_message_id: int | str | None = None
        branch_parent_explicit = False
        branch_parent_id: int | None = None

        def _persisted_ids() -> dict[str, Any]:
            """Saved row ids for DONE, so the page can swap its optimistic ones in place."""
            # An edit commits its question at admission, before this task runs.
            sent = new_user_message_id or execution.branch_user_message_id
            question = sent
            if question is None and payload.get("regenerate"):
                question = payload.get("regenerated_from_message_id")
            ids = {
                key: value
                for key, value in (
                    ("user_message_id", question),
                    ("assistant_message_id", assistant_message_id),
                )
                if value
            }
            if sent and branch_parent_explicit:
                # ``None`` is a real answer here: the message is a root. A page
                # that expected another parent reloads the turns it missed.
                ids["parent_message_id"] = branch_parent_id
            return ids

        attachments = []
        attachment_records = []
        assistant_events: list[dict[str, Any]] = []
        assistant_content = ""
        provider_response_state: dict[str, Any] | None = None
        context: UnifiedContext | None = None
        # Keep every published answer segment, including commentary before tools.
        content_segments: list[tuple[str | None, str]] = []

        def _persisted_answer() -> str:
            # clean_thinking_tags is a second line of defence: providers that
            # inline <think> in the content channel are split at streaming
            # time by the agent loop, but anything that slips through must
            # never be persisted as the user-facing answer.
            return _assemble_persisted_answer(content_segments)

        # Files the model generated this turn (exec artifacts),
        # persisted as assistant-message attachments so the UI shows openable
        # cards. Deduped by URL across the turn's SOURCES events.
        generated_attachments: list[dict[str, Any]] = []
        seen_artifact_urls: set[str] = set()
        stream_done_sent = False
        answer_save: asyncio.Task[int | str] | None = None
        late_answer_save_pending = False
        late_save_terminal = asyncio.Event()
        llm_scope_token: Token[LLMConfig | None] | None = None
        reset_active_llm_selection: Callable[[Token[LLMConfig | None] | None], None] | None = None
        # One queue per turn for ``ask_user`` style pause-resume.
        # Created here (BEFORE the orchestrator runs) so the pipeline can
        # await on the awaitable we publish into ``context.metadata``.
        # Cleaned up unconditionally in the outer ``finally``.
        reply_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._reply_queues[turn_id] = reply_queue
        inbox = TurnInbox()
        self._inboxes[turn_id] = inbox

        async def _wait_for_user_reply() -> dict[str, Any] | None:
            # Publish the pause so a turn that wants the same mastery path can
            # tell "busy generating" apart from "parked, learner walked away".
            entered_waiting = await self.store.transition_turn(
                execution.turn_id,
                "waiting_input",
                expected_status="running",
                fencing_token=(
                    execution.lease.fencing_token if execution.lease is not None else None
                ),
            )
            if not entered_waiting:
                execution.lease_lost = self.coordinator is not None
                raise asyncio.CancelledError
            try:
                return await reply_queue.get()
            finally:
                # Restore the active execution state before the loop resumes or
                # the outer cancellation handler performs its terminal CAS.
                # A stale fencing token is rejected by the repository.
                with contextlib.suppress(Exception):
                    await asyncio.shield(
                        self.store.transition_turn(
                            execution.turn_id,
                            "running",
                            expected_status="waiting_input",
                            fencing_token=(
                                execution.lease.fencing_token
                                if execution.lease is not None
                                else None
                            ),
                        )
                    )

        # What this conversation narrowed its reach to. Entered before the turn
        # body so prompt building, the deferred tool view and ``read_skill``
        # all resolve against the same selection; ContextVars are task-local,
        # so a concurrent turn in another conversation is unaffected.
        # #1920/#1926: context condensation and pre-capability grading are
        # part of this turn too; the orchestrator inherits this collector.
        from deeptutor.services.llm.metrics import TurnUsage, current_usage
        from deeptutor.services.workspace.resources import turn_resource_selection

        usage_token = current_usage.set(
            TurnUsage(session_id=session_id, turn_id=turn_id, source=capability_name)
        )
        resource_scope = contextlib.ExitStack()
        resource_scope.enter_context(
            turn_resource_selection(
                skills=list(payload.get("skills") or []),
                mcp=list(payload.get("mcp") or []),
            )
        )
        try:
            from deeptutor.agents.notebook import NotebookAnalysisAgent
            from deeptutor.core.context import Attachment, TurnRuntimeContext, UnifiedContext
            from deeptutor.services.model_selection.runtime import (
                activate_llm_selection,
            )
            from deeptutor.services.model_selection.runtime import (
                reset_llm_selection as reset_active_llm_selection,
            )
            from deeptutor.services.workspace import get_content_workspace_service

            request_config = dict(payload.get("config", {}) or {})
            followup_question_context = extract_followup_question_context(
                {"followup_question_context": payload.get("followup_question_context")}
            )
            side_chat_context = _extract_side_chat_context(
                {"selection_tutor_context": payload.get("selection_tutor_context")}
            )
            if side_chat_context:
                side_chat_context = await _resolve_side_chat_context(
                    self.store,
                    side_chat_context,
                )
            persist_user_message = bool(payload.get("persist_user_message", True))
            is_regenerate = bool(payload.get("regenerate", False))
            raw_user_content = str(payload.get("content", "") or "")
            # When the payload holds ``parent_message_id`` (even as ``null``),
            # the new user message attaches at that exact parent and the LLM
            # context comes from its ancestor chain only. Admission already
            # resolved it: an edit's own parent, or the newest message below
            # the one an ordinary send named. When the key is absent, the store
            # auto-appends to the latest message in the session.
            branch_parent_explicit = "parent_message_id" in payload
            branch_parent_raw = payload.get("parent_message_id")
            if branch_parent_explicit:
                try:
                    branch_parent_id = (
                        int(branch_parent_raw) if branch_parent_raw is not None else None
                    )
                except (TypeError, ValueError):
                    branch_parent_id = None
                    branch_parent_explicit = False
            else:
                branch_parent_id = None
            history_references = payload.get("history_references", []) or []
            question_notebook_references = payload.get("question_notebook_references", []) or []
            book_references = []
            history_context = ""
            question_bank_context = ""

            import uuid as _uuid

            from deeptutor.services.session.attachments import (
                attachment_is_image,
                resolve_attachment_original,
            )
            from deeptutor.services.storage import get_attachment_store

            # Admission has put every file into the conversation.
            attachment_records = [dict(item) for item in payload.get("attachments") or []]
            attachment_store = get_attachment_store()
            materialize_session = getattr(attachment_store, "materialize_session", None)
            if callable(materialize_session):
                try:
                    await materialize_session(session_id)
                except OSError as exc:
                    logger.warning("could not move previous attachments into workspace: %s", exc)
            await self._read_new_files(
                session_id, attachment_records, set(payload.get("_new_attachment_ids") or ())
            )

            from deeptutor.utils.document_extractor import extract_chat_documents

            # Keep the built-in extractor as a graceful fallback, then replace
            # each PDF's result with the configured parser output. OCR/layout
            # engines still see scanned pages and figures even with native text.
            # A quote is text the learner pointed at, not a document: read it
            # back as-is and keep it out of extraction.
            quotes = read_quotes(attachment_records)
            quote_records = [r for r in attachment_records if is_quote(r)]
            document_texts, attachment_records = await extract_chat_documents(
                [r for r in attachment_records if not is_quote(r)],
                # A tm_mastery turn skips the configured parser, which
                # is the only reader of the retained native Markdown.
                retain_native_pdf_markdown=False,
            )
            attachment_records = quote_records + attachment_records
            pdf_records = [
                record
                for record in attachment_records
                if record.get("type") != "image" and not is_quote(record)
            ]
            pdf_names = {
                str(record.get("id") or ""): str(record.get("filename") or "PDF attachment")
                for record in pdf_records
            }
            from deeptutor.services.rag import parse_attachment_records

            loop = asyncio.get_running_loop()

            def _attachment_progress(
                attachment_id: str, phase: str, message: str, metadata: dict | None = None
            ) -> None:
                loop.call_soon_threadsafe(
                    lambda: asyncio.create_task(
                        self._publish_live_event(
                            execution,
                            StreamEvent(
                                type=StreamEventType.PROGRESS,
                                source="attachment_parsing",
                                stage=phase,
                                content=message,
                                metadata={
                                    "attachment_id": attachment_id,
                                    "filename": pdf_names.get(attachment_id, "PDF attachment"),
                                    "phase": phase,
                                    **(metadata or {}),
                                },
                            ),
                        )
                    )
                )

            for record in pdf_records:
                _attachment_progress(
                    str(record.get("id") or ""),
                    "pending",
                    "",
                )

            teaching = capability_name == "tm_mastery"
            # The message whose branch this turn continues. 0 is a first question, which has nothing
            # before it; a caller that names no parent continues the newest message.
            earlier_leaf_id: int | str
            if is_regenerate and payload.get("regenerated_from_message_id") is not None:
                earlier_leaf_id = payload["regenerated_from_message_id"]
            elif branch_parent_explicit:
                earlier_leaf_id = branch_parent_id or 0
            else:
                last_message = await self.store.get_last_message(session_id)
                earlier_leaf_id = last_message["id"] if last_message else 0
            earlier_ids: set[str] | None = None
            if not teaching:
                from deeptutor.services.session.source_inventory import earlier_file_ids

                earlier_ids = await earlier_file_ids(self.store, session_id, earlier_leaf_id)
            attachment_records, document_texts = await parse_attachment_records(
                attachment_records,
                attachment_store=attachment_store,
                session_id=session_id,
                document_texts=document_texts,
                attachment_is_image=attachment_is_image,
                resolve_attachment_original=resolve_attachment_original,
                on_progress=_attachment_progress,
                wait_timeout_s=TEACHING_PARSE_WAIT_S if teaching else None,
                # Earlier files are still checked once: a handout turn's tutor only searches them.
                wait_for_earlier=not teaching,
                earlier_ids=earlier_ids,
            )

            # Embedded images harvested out of office documents during
            # extraction arrive with base64 and no URL — host them too so
            # message previews survive the base64 pruning below and the
            # reader pane can display them.
            for record in attachment_records:
                if record.get("url") or not record.get("base64"):
                    continue
                try:
                    raw_bytes = base64.b64decode(record["base64"], validate=False)
                except Exception as exc:
                    logger.warning(
                        "skipping embedded-image upload for %r: invalid base64 (%s)",
                        record.get("filename"),
                        exc,
                    )
                    continue
                try:
                    record["url"] = await attachment_store.put(
                        session_id=session_id,
                        attachment_id=record.get("id") or _uuid.uuid4().hex[:12],
                        filename=record.get("filename", "") or "image",
                        data=raw_bytes,
                        mime_type=record.get("mime_type", "") or "",
                    )
                except Exception as exc:
                    logger.warning(
                        "attachment store rejected embedded image %r: %s",
                        record.get("filename"),
                        exc,
                    )

            attachments = [
                Attachment(
                    type=r.get("type", "file"),
                    url=r.get("url", ""),
                    base64=r.get("base64", ""),
                    filename=r.get("filename", ""),
                    mime_type=r.get("mime_type", ""),
                    id=r.get("id", ""),
                    extracted_text=r.get("extracted_text", ""),
                )
                for r in attachment_records
            ]
            # DB persistence copy: drop base64 unconditionally now that the
            # original bytes live in the attachment store. Image attachments
            # used to keep base64 here (which bloated message rows); the URL
            # is now the stable source for previews.
            persisted_attachment_records = [
                {
                    **{k: v for k, v in r.items() if k != "base64"},
                    "base64": "",
                }
                for r in attachment_records
            ]

            # Images attached in earlier turns of this conversation stay
            # readable (#1438): re-attach them (URL-only; the multimodal layer
            # resolves the bytes from the attachment store at request time) so
            # a vision model keeps seeing an image the learner attached before.
            # Text attachments are not repeated here — the source inventory's
            # historical walk already serves them. A side chat is deliberately
            # isolated from its own conversation's context.
            # A tm_mastery turn opts out: it sends the branch's files by reference.
            if not side_chat_context and capability_name != "tm_mastery":
                from deeptutor.services.session.source_inventory import (
                    collect_prior_image_attachments,
                )

                prior_images = await collect_prior_image_attachments(
                    self.store,
                    session_id=session_id,
                    leaf_message_id=earlier_leaf_id,
                    exclude_urls={
                        str(r.get("url") or "") for r in attachment_records if r.get("url")
                    },
                )
                attachments.extend(
                    Attachment(
                        type="image",
                        url=rec["url"],
                        base64="",
                        filename=rec.get("filename", ""),
                        mime_type=rec.get("mime_type", ""),
                        id=rec.get("id", ""),
                    )
                    for rec in prior_images
                )

            sidebar_system_context = ""
            if side_chat_context:
                sidebar_system_context = _format_side_chat_context(
                    side_chat_context,
                    language=str(payload.get("language", "en") or "en"),
                )

            # Quiz follow-up context is part of the child session's durable
            # history and is inserted exactly once. Selection tutoring is
            # intentionally different: its source passage remains a per-turn
            # sidebar context and must not be copied into chat history.
            history_leaf_id = earlier_leaf_id
            if not earlier_leaf_id:
                # Every version of the first question follows the same saved context.
                history_leaf_id = next(
                    (
                        message["id"]
                        for message in await self.store.get_messages(session_id)
                        if message.get("role") == "system"
                        and message.get("parent_message_id") is None
                        and not (message.get("metadata") or {}).get("notice")
                    ),
                    0,
                )
                if followup_question_context and not history_leaf_id:
                    history_leaf_id = await self.store.add_message(
                        session_id=session_id,
                        role="system",
                        content=format_followup_question_context(
                            followup_question_context,
                            language=str(payload.get("language", "en") or "en"),
                        ),
                        capability=capability_name or "chat",
                        parent_message_id=None,
                    )

            llm_config, llm_scope_token = activate_llm_selection(payload.get("llm_selection"))
            builder = (
                self._create_context_builder(tutoring=True)
                if workspace_mode == WORKSPACE_MODE_MASTERY
                else self._create_context_builder()
            )

            async def _emit_context_event(event: StreamEvent) -> None:
                if event.source in {"context", "context_builder"}:
                    return
                await self._publish_live_event(execution, event)

            history_budget = {}
            if workspace_mode == WORKSPACE_MODE_MASTERY:
                from deeptutor.services.llm.context_window import resolve_effective_context_window
                from deeptutor.services.session.ports import HistoryBudget

                binding = getattr(llm_config, "binding", None)
                history_budget["budget"] = HistoryBudget(
                    resolve_effective_context_window(
                        context_window=getattr(llm_config, "context_window", None),
                        model=str(getattr(llm_config, "model", "") or ""),
                        max_tokens=getattr(llm_config, "max_tokens", None),
                    ),
                    getattr(llm_config, "max_tokens", 4096),
                    {"provider": binding, "model": llm_config.model}
                    if isinstance(binding, str)
                    else None,
                )
            else:
                history_budget["llm_config"] = llm_config
            if is_regenerate and payload.get("regenerated_from_message_id") is not None:
                # The saved question is this turn's message, so the history ends before it.
                branch = await self.store.get_messages_for_context(
                    session_id, leaf_message_id=int(payload["regenerated_from_message_id"])
                )
                history_leaf_id = branch[-2]["id"] if len(branch) > 1 else 0
            history_result = await builder.build(
                session_id=session_id,
                **history_budget,
                language=payload.get("language", "en"),
                on_event=_emit_context_event,
                leaf_message_id=history_leaf_id,
            )
            # Persona: at most one behaviour preset per turn, eagerly
            # injected (a persona must shape the voice from the first
            # token). Resolution: the user's own workspace first, then
            # admin-authored presets for every role (personas carry no
            # privileged workflow, so no grant gate applies).
            from deeptutor.access.account import get_current_user

            # Kept for its effect: a turn without a signed-in user stops here with Unauthenticated.
            get_current_user()
            # An empty request means "the user's default voice": the persona
            # page's 设为默认 stores one per user. A stale slug (deleted
            # persona) resolves to no context below and the turn proceeds.
            requested_persona = str(payload.get("persona") or "").strip()
            if not requested_persona:
                from deeptutor.services.settings.persona_default import (
                    persona_default_settings,
                )

                requested_persona = persona_default_settings.default_persona()
            persona_context = (
                self._composition_providers.persona_context(requested_persona)
                if requested_persona
                else ""
            )
            active_persona = requested_persona if persona_context else ""

            from deeptutor.services.skill.runtime import skill_manifest

            skills_manifest = await asyncio.to_thread(skill_manifest)

            # Chat capability uses the lightweight manifest + read_source
            # affordance (no upstream LLM call, no wholesale-dump into the
            # user message). All other capabilities keep the legacy concat
            # path because their internal pipelines consume the named blocks
            # (``[Notebook Context]`` etc.) directly.
            is_chat_capability = (capability_name or "") in {"", "chat"}

            source_manifest_text = ""
            source_index: dict[str, str] = {}

            if is_chat_capability:
                from deeptutor.services.session.source_inventory import (
                    build_inventory,
                    render_manifest,
                )

                # Current turn ordinal = (#user messages on this branch's
                # ancestor chain) + 1. ``_count_branch_user_turns`` walks
                # the same lineage the inventory builder uses, so we agree
                # on what "turn N" means for the historical labels.
                current_turn_ordinal = (
                    await _count_branch_user_turns(self.store, session_id, earlier_leaf_id) + 1
                )
                inventory = await build_inventory(
                    self.store,
                    session_id=session_id,
                    leaf_message_id=earlier_leaf_id,
                    current_turn_ordinal=current_turn_ordinal,
                    fresh_attachment_records=attachment_records,
                    fresh_book_context_text="",
                    fresh_book_references=book_references,
                    fresh_history_session_ids=history_references,
                    fresh_question_entry_ids=question_notebook_references,
                    language=str(payload.get("language", "en") or "en"),
                )
                source_manifest_text, source_index = render_manifest(inventory)
                effective_user_message = with_quotes(raw_user_content, quotes)
            else:
                if history_references:
                    from deeptutor.services.session.source_inventory import (
                        serialize_referenced_transcript,
                    )

                    history_records: list[dict[str, Any]] = []
                    for session_ref in history_references:
                        history_session_id = str(session_ref or "").strip()
                        if not history_session_id:
                            continue

                        history_session = await self.store.get_session(history_session_id)
                        if not history_session:
                            continue

                        history_messages = await self.store.get_messages_for_context(
                            history_session_id
                        )
                        transcript = serialize_referenced_transcript(
                            history_session,
                            history_messages,
                            language=str(payload.get("language", "en") or "en"),
                        )
                        if not transcript:
                            continue

                        history_summary = str(
                            history_session.get("compressed_summary", "") or ""
                        ).strip()
                        summarized_to = str(history_session.get("summary_up_to_msg_id") or "")
                        if summarized_to not in {str(row["id"]) for row in history_messages}:
                            # It may describe a version of the conversation that was replaced.
                            history_summary = ""
                        if not history_summary:
                            history_summary = _clip_text(
                                " ".join(
                                    str(message.get("content", "") or "").strip()
                                    for message in history_messages[-4:]
                                    if str(message.get("content", "") or "").strip()
                                ),
                                limit=400,
                            )
                        if not history_summary:
                            history_summary = f"{len(history_messages)} messages"

                        history_records.append(
                            {
                                "id": history_session_id,
                                "notebook_id": "__history__",
                                "notebook_name": "History",
                                "title": str(
                                    history_session.get("title", "") or "Untitled session"
                                ),
                                "summary": history_summary,
                                "output": transcript,
                                "metadata": {
                                    "session_id": history_session_id,
                                    "source": "history",
                                },
                            }
                        )

                    if history_records:
                        analysis_agent = NotebookAnalysisAgent(
                            language=str(payload.get("language", "en") or "en")
                        )
                        history_context = await analysis_agent.analyze(
                            user_question=raw_user_content,
                            records=history_records,
                            emit=_emit_context_event,
                        )
                        if not history_context.strip():
                            MAX_FALLBACK_CHARS = 8000
                            parts: list[str] = []
                            total = 0
                            for record in history_records:
                                output = record.get("output")
                                if not output:
                                    continue
                                part = f"## Session: {record.get('title', 'Untitled')}\n{output}"
                                if total + len(part) > MAX_FALLBACK_CHARS:
                                    remaining = MAX_FALLBACK_CHARS - total
                                    if remaining > 100:
                                        parts.append(part[:remaining] + "\n...(truncated)")
                                    break
                                parts.append(part)
                                total += len(part)
                            history_context = "\n\n".join(parts)

                if question_notebook_references:
                    question_bank_context = await _build_question_bank_context(
                        self.store, question_notebook_references
                    )

                effective_user_message = raw_user_content
                context_parts: list[str] = []
                if quotes:
                    context_parts.append(quote_block(quotes))
                # Extracted attachment text never enters the tm student message.
                if document_texts and capability_name != "tm_mastery":
                    context_parts.append("[Attached Documents]\n" + "\n\n".join(document_texts))
                if history_context:
                    context_parts.append(f"[History Context]\n{history_context}")
                if question_bank_context:
                    context_parts.append(f"[Question Bank Context]\n{question_bank_context}")
                if context_parts:
                    context_parts.append(f"[User Question]\n{raw_user_content}")
                    effective_user_message = "\n\n".join(context_parts)

            # A mastery topic carries materials the learner chose once, in the
            # create-topic wizard. They grounded the outline and were then never
            # seen again: the tutor taught the learner's own book from parametric
            # memory while its prompt claimed to teach *from* it.
            #
            # Deliberately NOT fed into ``source_index``: that key is what wakes
            # the explore_context pre-pass, which forces a bounded "read
            # everything relevant" investigation before the tutor's first LLM
            # call — the right posture for chat, wrong for tutoring, where the
            # model should decide for itself, turn by turn, whether a knowledge
            # point needs the source text at all. Mastery instead gets its own
            # index (``mastery_topic_source_index``) that only
            # ``MasteryLoopCapability`` wires to ``read_source``, so the manifest
            # (rendered into ``context.source_manifest`` below) is the only thing
            # every turn pays for; source lookup is the tutor's own call.
            #
            # Guarded on an empty chat-path index so materials the learner
            # attached to *this turn* (which took the chat path above) always win.
            mastery_topic_source_index: dict[str, str] = {}
            if workspace_mode == WORKSPACE_MODE_MASTERY and not source_index:
                topic_path_id = _mastery_path_id(payload.get("mastery_path_id"))
                if topic_path_id:
                    from deeptutor.services.session.turn_change_lifecycle import (
                        compose_turn_changes,
                    )

                    materials = await compose_turn_changes(self.store).hooks.topic_manifest(
                        topic_path_id
                    )
                    source_manifest_text = materials.manifest
                    mastery_topic_source_index = dict(materials.source_index)

            # A card answer rides in on this turn's message, because posing a
            # question ends its turn. Rule on it before the tutor starts: the
            # card is on screen showing only what the learner picked, and the
            # verdict it is waiting for is already server-side.
            mastery_card_grade: dict[str, Any] | None = None
            mastery_card_skip: dict[str, Any] | None = None
            if workspace_mode == WORKSPACE_MODE_MASTERY:
                from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes

                answer_value, skip_value = _card_inputs(
                    payload.get("mastery_answer"), payload.get("mastery_skip")
                )
                outcome = await compose_turn_changes(self.store).hooks.grade_or_skip(
                    session_id=session_id,
                    turn_id=turn_id,
                    path_id=_mastery_path_id(payload.get("mastery_path_id")),
                    answer=answer_value,
                    skip=skip_value,
                    course_block=course_block,
                    superseded_turn_id=execution.superseded_turn_id,
                    abandoned_refs=execution.abandoned_refs,
                )
                for event in outcome.events:
                    await self._publish_live_event(execution, event)
                mastery_card_grade, mastery_card_skip = outcome.grade, outcome.skip

            # Agentic actions receive workspace behavior through loop
            # capabilities and tools. Standalone pipelines (Quiz, Research)
            # cannot call those hooks, so give them a bounded,
            # explicit snapshot of the same workspace instead.
            if not is_chat_capability and capability_name not in {
                "mastery_path",
                "tm_mastery",
            }:
                workspace_context = ""
                if workspace_mode == WORKSPACE_MODE_MASTERY:
                    from deeptutor.learning.turn_hooks import TopicManifest

                    workspace_context = await compose_turn_changes(
                        self.store
                    ).hooks.topic_action_context(
                        _mastery_path_id(payload.get("mastery_path_id")),
                        materials=TopicManifest(source_manifest_text, mastery_topic_source_index),
                    )
                if workspace_context:
                    effective_user_message = (
                        f"[Workspace Context]\n{workspace_context}\n\n"
                        f"[User Question]\n{effective_user_message}"
                    )

            conversation_history = list(history_result.conversation_history)
            conversation_context_text = history_result.context_text

            if persist_user_message:
                message_metadata = {
                    **_request_snapshot_metadata(
                        payload=payload,
                        content=raw_user_content,
                        capability=capability_name,
                        config=request_config,
                        attachments=persisted_attachment_records,
                        history_references=history_references,
                        question_notebook_references=question_notebook_references,
                        book_references=book_references,
                        persona=active_persona,
                        llm_selection=payload.get("llm_selection"),
                    ),
                    "turn_id": turn_id,
                }
                # Pass parent explicitly only when the FE pinned it (covers
                # both branched edits with a positive id and root edits
                # with explicit null). Otherwise let the store auto-append.
                parent_kwargs: dict[str, Any] = (
                    {"parent_message_id": branch_parent_id} if branch_parent_explicit else {}
                )
                if execution.branch_user_message_id is not None:
                    new_user_message_id = execution.branch_user_message_id
                    await asyncio.to_thread(
                        self.store.complete_branch_message,
                        session_id,
                        new_user_message_id,
                        turn_id,
                        attachments=persisted_attachment_records,
                        metadata=message_metadata,
                    )
                else:
                    new_user_message_id = await self.store.add_message(
                        session_id=session_id,
                        role="user",
                        content=raw_user_content,
                        capability=capability_name,
                        attachments=persisted_attachment_records,
                        metadata=message_metadata,
                        **parent_kwargs,
                    )

            if not side_chat_context:
                from deeptutor.services.workspace.context import current_workspace_id

                task_context = await asyncio.to_thread(
                    self._composition_providers.task_context,
                    current_workspace_id(),
                    session_id,
                )
                source_manifest_text += task_context

            context = UnifiedContext(
                session_id=session_id,
                user_message=effective_user_message,
                conversation_history=conversation_history,
                enabled_tools=payload.get("tools"),
                # A side chat stays isolated from every other auto-mounted built-in.
                allowed_builtin_tools=[] if side_chat_context else None,
                active_capability=payload.get("capability"),
                knowledge_bases=payload.get("knowledge_bases", []),
                attachments=attachments,
                config_overrides=request_config,
                language=payload.get("language", "en"),
                persona_context=persona_context,
                sidebar_context=sidebar_system_context,
                skills_manifest=skills_manifest,
                source_manifest=source_manifest_text,
                runtime=TurnRuntimeContext(
                    model_history=getattr(history_result, "model_history", None),
                    previous_model_turn=getattr(history_result, "previous_model_turn", None),
                    earlier_turns=getattr(history_result, "earlier_turns", None) or [],
                    turn_id=turn_id,
                    wait_for_user_reply=_wait_for_user_reply,
                    drain_user_inputs=inbox.drain,
                    subagent_consult_budget=payload.get("subagent_consult_budget"),
                    answer_by=payload.get("answer_by"),
                    workspace=get_content_workspace_service().create_runtime_context(
                        capability=capability_name,
                        session_id=session_id,
                        turn_id=turn_id,
                        workspace_id=payload.get("_content_workspace_id"),
                        instructions=payload.get("_workspace_instructions"),
                    ),
                ),
                metadata={
                    "conversation_summary": history_result.conversation_summary,
                    "conversation_context_text": conversation_context_text,
                    "history_token_count": history_result.token_count,
                    "history_budget": history_result.budget,
                    "turn_id": turn_id,
                    "question_followup_context": followup_question_context or {},
                    "side_chat_context": side_chat_context or {},
                    "history_references": history_references,
                    "question_notebook_references": question_notebook_references,
                    "book_references": book_references,
                    "mastery_path_id": _mastery_path_id(payload.get("mastery_path_id")),
                    "mastery_mode": workspace_mode == WORKSPACE_MODE_MASTERY,
                    # What this conversation is doing. It picks the tutor's
                    # prompt block and decides which tools will run, so it has
                    # to reach the turn context, not just the payload. Raw:
                    # "never recorded" is a distinct state from any mode.
                    "mastery_session_mode": payload.get("mastery_session_mode"),
                    # The ruling this turn opened with, when it opened with one.
                    # The tutor reads it as a seed rather than grading again.
                    "mastery_card_grade": mastery_card_grade or {},
                    # The question this turn opened by dropping, if it did.
                    "mastery_card_skip": mastery_card_skip or {},
                    # Whether the message is a pick on the open card at all,
                    # graded or not: "A" is an answer, not something to search.
                    "mastery_card_answered": workspace_mode == WORKSPACE_MODE_MASTERY
                    and bool(payload.get("mastery_answer")),
                    # Course identity v1 and the regenerated turn.
                    **({"course": dict(course_block)} if isinstance(course_block, dict) else {}),
                    # The learner's own words, against which a learner_quote must be verbatim
                    # (the user_message above may carry book or quote context).
                    **(
                        {
                            "learner_message": raw_user_content,
                            # The abandoned edit branch, re-applied when the turn's events are written.
                            "tm_abandoned_refs": (
                                {
                                    "turn_ids": list(execution.abandoned_refs.turn_ids),
                                    "message_ids": list(execution.abandoned_refs.message_ids),
                                }
                                if execution.abandoned_refs
                                else {}
                            ),
                        }
                        if isinstance(course_block, dict)
                        else {}
                    ),
                    "superseded_turn_id": (execution.superseded_turn_id),
                    # What this conversation is authoring, for the creator
                    # loop extension (deeptutor.capabilities.creator). Empty
                    # string, like every other turn-kind flag here, means
                    # "not active" rather than absent.
                    "create_target": payload.get("create_target") or "",
                    "question_bank_context": question_bank_context,
                    "active_persona": active_persona,
                    "llm_selection": payload.get("llm_selection") or {},
                    "llm_model": str(getattr(llm_config, "model", "") or ""),
                    "llm_provider": str(getattr(llm_config, "provider_name", "") or ""),
                    "llm_reasoning_effort": str(getattr(llm_config, "reasoning_effort", "") or ""),
                    "capability_route": payload.get("capability_route"),
                    # Per-turn full-text payload for read_source. Empty when
                    # the manifest is empty (non-chat capabilities, or chat
                    # turns with no attached sources). Consumed by the chat
                    # pipeline's tool kwargs injector, and — a non-empty value
                    # here specifically — by the explore_context pre-pass.
                    "source_index": source_index,
                    # A mastery topic's materials, read on demand by the
                    # tutor's own read_source calls (see
                    # ``MasteryLoopCapability.augment_kwargs``). Kept separate
                    # from ``source_index`` so topic materials never trigger
                    # explore_context's forced pre-pass.
                    "mastery_topic_source_index": {
                        **mastery_topic_source_index,
                        **getattr(history_result, "history_sources", {}),
                    },
                },
            )
            pending_done_event: StreamEvent | None = None
            if tool_permission_notice:
                await self._publish_live_event(
                    execution,
                    StreamEvent(
                        type=StreamEventType.PROGRESS,
                        source="system",
                        content=tool_permission_notice,
                        metadata={"trace_kind": "warning"},
                    ),
                )
            async for event in self.turn_engine.execute(context):
                if event.type == StreamEventType.SESSION:
                    continue
                if event.type == StreamEventType.DONE:
                    pending_done_event = event
                    if event.metadata.get("usage_summary"):
                        assistant_events.append(event.to_dict())
                    capability_route = payload.get("capability_route")
                    if isinstance(capability_route, dict):
                        pending_done_event.metadata = {
                            **pending_done_event.metadata,
                            "capability_route": dict(capability_route),
                        }
                    continue
                # Stamp layout anchors before publishing: a live publish may
                # synchronously flush the pending event batch.
                payload_event = event.to_dict()
                _stamp_content_offset(payload_event, _persisted_answer)
                event.metadata = payload_event.get("metadata", event.metadata)
                payload_event = await self._publish_live_event(execution, event)
                if payload_event.get("type") not in {"done", "session"}:
                    # Cards and tool calls render between runs of answer
                    # text. Persist the exact boundary each one sat at so a
                    # reloaded turn lays the answer out the way it streamed,
                    # and so future context can replay assistant -> user ->
                    # assistant in order.
                    assistant_events.append(payload_event)
                if _should_capture_assistant_content(event):
                    call_id = (event.metadata or {}).get("call_id")
                    content_segments.append((str(call_id) if call_id else None, event.content))
                for attachment in artifact_attachments(event):
                    if attachment["url"] not in seen_artifact_urls:
                        seen_artifact_urls.add(attachment["url"])
                        generated_attachments.append(attachment)

            provider_response_state = normalize_provider_response_state(
                context.runtime.provider_response_state
            )
            assistant_provider_metadata = {
                # Which turn produced this answer, so a regenerate or delete finds its cards.
                "turn_id": turn_id,
                # The row still names tm_mastery, so a retry starts with teaching again.
                **({"answered_by": "academic"} if context.runtime.academic_request else {}),
                **(
                    {"provider_response_state": provider_response_state}
                    if provider_response_state
                    else {}
                ),
                **(
                    {"model_turn": context.runtime.model_turn} if context.runtime.model_turn else {}
                ),
                # The turn's focus facts (kp, relation, navigation) for the session summary.
                **(
                    {self.FOCUS_METADATA_KEY: context.metadata[self.FOCUS_METADATA_KEY]}
                    if capability_name == "tm_mastery"
                    and isinstance(context.metadata, dict)
                    and isinstance(context.metadata.get(self.FOCUS_METADATA_KEY), dict)
                    else {}
                ),
                # What teaching planned to explain, for the planner of later turns only.
                **(
                    {TURN_POINTS_METADATA_KEY: context.metadata[TURN_POINTS_METADATA_KEY]}
                    if capability_name == "tm_mastery"
                    and isinstance(context.metadata, dict)
                    and isinstance(context.metadata.get(TURN_POINTS_METADATA_KEY), dict)
                    else {}
                ),
            }
            if side_chat_context:
                # Persist the identity beside the prompt so a future backfill
                # does not have to parse localized instructions. The preference
                # on the thread remains the canonical anchor.
                source_message_id = side_chat_context.get("quoted_message_id")
                if source_message_id is None and side_chat_context.get("selected_text"):
                    source_message_id = side_chat_context.get("source_message_id")
                if source_message_id is not None:
                    assistant_provider_metadata = assistant_provider_metadata or {}
                    assistant_provider_metadata[SOURCE_MESSAGE_METADATA_KEY] = {
                        "message_id": source_message_id,
                        "role": str(side_chat_context.get("source_message_role") or ""),
                    }

            # A mastery turn may have changed which path it is on
            # (``mastery_switch`` / ``mastery_leave``). The conversation's
            # stored preference already followed it; tell the open client too,
            # so what it shows as "currently mastering" is not the path the
            # turn merely started on.
            await self._publish_mastery_path_change(
                execution,
                capability_name=capability_name,
                started_on=_mastery_path_id(payload.get("mastery_path_id")),
                ended_on=str(context.metadata.get("mastery_path_id") or ""),
                mastery_mode=mastery_loop_managed,
            )
            # …and it may have changed what the conversation is *doing*
            # (``mastery_mode``). Same reason as the path above: the stored
            # preference already followed it, the open client has not.
            await self._publish_mastery_mode_change(
                execution,
                started_in=str(payload.get("mastery_session_mode") or ""),
                ended_in=_mastery_mode_after_turn(context),
            )
            if isinstance(course_block, dict):
                # After the content, before done (shift proposal, late name suggestion).
                await self._publish_course_closing(execution)

            # Office binaries the browser cannot render need their text pulled
            # out now, while the files are still on disk, or their preview card
            # opens empty. Skipped on the cancelled path below: that one is
            # already unwinding and must not start new blocking work.
            await fill_preview_text(generated_attachments)

            # Persist every published content segment. Apply the CJK Markdown
            # repair only after every streamed segment has
            # arrived, so no incomplete response is ever rewritten.
            assistant_content = repair_chinese_emphasis_for_persistence(
                _persisted_answer(),
                str(payload.get("language", "en") or "en"),
            )

            turn_status = ""

            async def _finish_turn() -> None:
                """Save the complete answer, end the turn and send DONE."""
                nonlocal answer_save, assistant_message_id, course_message_id
                nonlocal course_turn_status, pending_done_event, stream_done_sent, turn_status

                # Assistant continues the same branch as the user message it
                # answers. If we just persisted a new user row we chain off
                # that; if we did not (regenerate path) and the caller pinned a
                # parent, we use it; otherwise we let the store auto-append
                # (legacy behavior).
                parent: dict[str, Any] = {}
                if new_user_message_id is not None:
                    parent = {"parent_message_id": new_user_message_id}
                elif branch_parent_explicit:
                    parent = {"parent_message_id": branch_parent_id}
                elif is_regenerate and payload.get("regenerated_from_message_id") is not None:
                    # Regenerate reuses the saved user row; keep its explicit
                    # link to hide an older failed attempt.
                    parent = {"parent_message_id": payload["regenerated_from_message_id"]}
                self._check_turn_ownership(execution)
                # Kept apart: the write goes on when the wait for it is
                # cancelled, and the branch below must learn what became of it.
                answer_save = asyncio.create_task(
                    self.store.add_message(
                        session_id=session_id,
                        role="assistant",
                        content=assistant_content,
                        capability=capability_name,
                        events=[],
                        attachments=generated_attachments or None,
                        metadata=assistant_provider_metadata,
                        **parent,
                    )
                )
                assistant_message_id = await asyncio.shield(answer_save)
                self._check_turn_ownership(execution)
                await self.store.link_turn_message(turn_id, assistant_message_id)
                course_message_id = assistant_message_id
                turn_status, turn_error = resolve_turn_outcome(
                    assistant_events,
                    pending_done_event,
                )
                failure_code, retryable = resolve_turn_failure_metadata(assistant_events)
                if pending_done_event is None:
                    pending_done_event = StreamEvent(
                        type=StreamEventType.DONE,
                        source=capability_name,
                        metadata={"status": turn_status},
                    )
                else:
                    pending_done_event.metadata = {
                        **pending_done_event.metadata,
                        "status": turn_status,
                    }
                if failure_code:
                    pending_done_event.metadata["error_code"] = failure_code
                if retryable:
                    pending_done_event.metadata["retryable"] = True
                pending_done_event.metadata = {**pending_done_event.metadata, **_persisted_ids()}
                # Commit all non-terminal events and the terminal row before DONE
                # becomes visible. The DONE envelope itself is then appended and
                # synchronously flushed, so a reconnect can never observe a
                # terminal row with a missing durable event prefix.
                await self._flush_buffered_events(execution)
                transitioned = await self._transition_execution(
                    execution,
                    turn_status,
                    turn_error,
                    failure_code=failure_code,
                    retryable=retryable,
                )
                if not transitioned:
                    execution.lease_lost = True
                    raise asyncio.CancelledError
                if turn_status in {"failed", "cancelled"}:
                    course_turn_status = turn_status
                # The terminal row is durable, so release admission before DONE
                # lets a client immediately submit its next turn. The open tail
                # keeps the shared event stream available for DONE and the title.
                await self._open_turn_tail(execution)
                await self._release_turn_lease(execution)
                await self._publish_live_event(execution, pending_done_event)
                stream_done_sent = True
                await self._flush_buffered_events(execution)

            # The answer is complete. A shutdown or a cancellation from here on
            # must not leave it saved without its turn being finished, nor have
            # the branch below save it again.
            await _finish_despite_cancellation(execution, _finish_turn(), clock=self._clock)
            if turn_status == "completed":
                # Title generation is post-turn metadata. Keep it after DONE
                # so the composer and duration clock stop as soon as the
                # assistant answer is saved; the frontend keeps this socket
                # open briefly so the later ``session_meta`` title update can
                # still arrive. The application service keeps the shared stream
                # open until the tail is closed in this task's ``finally``.
                try:
                    current_usage.reset(usage_token)
                    usage_token = None
                    await self._maybe_generate_session_title(
                        execution=execution,
                        session_id=session_id,
                        ui_language=str(payload.get("language", "en") or "en"),
                    )
                except Exception:
                    # Not debug: this step is the only thing that names a
                    # conversation, and it has no other error surface. Hiding
                    # its failures below the default log level is what let a
                    # broken title path go unnoticed.
                    logger.warning(
                        "Session title generation failed for turn %s", turn_id, exc_info=True
                    )
            # Flush once every terminal/post-turn event (DONE, and the title
            # ``session_meta`` above) has been published, not before: a
            # client that reconnects after this task's ``finally`` pops
            # ``execution`` from ``_executions`` falls back entirely to this
            # persisted backlog, and an id-less DONE may be emitted if a
            # terminal backlog has no event -- permanently orphaning
            # the just-persisted assistant reply from that client's
            # reconcile path (it can still see the message after a full
            # session reload, since the row itself is fine; only the
            # targeted in-place swap is unreachable).
            await self._flush_buffered_events(execution)
        except asyncio.CancelledError:
            if not stream_done_sent and not execution.terminal_persisted:
                # A turn that already ended keeps its terminal status.
                course_turn_status = "cancelled"
            if execution.lease_lost:
                # The owner can no longer prove it holds the fencing token.
                # Do not publish or persist anything else; leader recovery
                # preserves the shared stream and writes worker_lost.
                if answer_save is not None:
                    answer_save.cancel()
                raise
            if stream_done_sent or execution.terminal_persisted:
                # The turn is over and its answer saved: nothing is left to
                # store, and no other status or end may follow.
                with contextlib.suppress(Exception):
                    await self._flush_buffered_events(execution)
                raise
            terminal_status = "failed" if execution.shutdown_requested else "cancelled"
            terminal_error = (
                "Server shutdown interrupted this turn"
                if execution.shutdown_requested
                else "Turn cancelled"
            )
            failure_code = "server_shutdown" if execution.shutdown_requested else ""
            retryable = execution.shutdown_requested
            await self._publish_live_event(
                execution,
                StreamEvent(
                    type=StreamEventType.ERROR,
                    source=capability_name,
                    content=terminal_error,
                    metadata={
                        "turn_terminal": True,
                        "status": terminal_status,
                        "error_code": failure_code,
                        "retryable": retryable,
                    },
                ),
            )
            with contextlib.suppress(Exception):
                await self._flush_buffered_events(execution)
            # Best-effort: persist what the turn already produced (streamed
            # answer text, trace events, generated files) so cancelling a
            # turn does not erase visible work — files the model created are
            # on disk either way and must stay reachable. Shielded because
            # we are already unwinding a cancellation. Every step is
            # suppressed separately so the status update below always runs —
            # a turn left "running" gets mislabelled as a restart orphan.
            partial_content = _persisted_answer()
            answer_may_be_saved = False
            if answer_save is not None and assistant_message_id is None:
                if not answer_save.done():
                    await asyncio.wait({answer_save}, timeout=_FINISH_GRACE_SECONDS)
                if not answer_save.done():
                    late_answer_save_pending = True

                    async def publish_late_saved_message() -> None:
                        saved_id: int | str | None = None
                        try:
                            done, _pending = await asyncio.wait(
                                {answer_save}, timeout=_FINISH_GRACE_SECONDS
                            )
                            if not done:
                                logger.warning(
                                    "Late assistant save did not finish for turn %s; "
                                    "closing its event tail",
                                    turn_id,
                                )
                            elif (
                                not answer_save.cancelled()
                                and answer_save.exception() is None
                            ):
                                saved_id = answer_save.result()
                        except asyncio.CancelledError:
                            saved_id = None
                        except Exception:
                            logger.warning(
                                "Late assistant save failed for turn %s", turn_id, exc_info=True
                            )
                        try:
                            await late_save_terminal.wait()
                            if saved_id is not None and stream_done_sent:
                                with contextlib.suppress(Exception):
                                    await self.store.link_turn_message(turn_id, saved_id)
                                await self._publish_live_event(
                                    execution,
                                    StreamEvent(
                                        type=StreamEventType.SESSION_META,
                                        source=capability_name,
                                        metadata={"assistant_message_id": saved_id},
                                    ),
                                )
                                await self._flush_buffered_events(execution)
                        except Exception:
                            logger.warning(
                                "Could not announce late assistant save for turn %s",
                                turn_id,
                                exc_info=True,
                            )
                        finally:
                            if execution.tail_opened:
                                with contextlib.suppress(Exception):
                                    await self._close_turn_tail(execution)
                            async with self._lock:
                                if self._executions.get(turn_id) is execution:
                                    self._executions.pop(turn_id, None)

                    execution.late_save_task = asyncio.create_task(publish_late_saved_message())
                    answer_may_be_saved = True
                elif not answer_save.cancelled() and answer_save.exception() is None:
                    assistant_message_id = answer_save.result()
            if (
                assistant_message_id is None
                and not answer_may_be_saved
                and (partial_content or generated_attachments or assistant_events)
            ):
                with contextlib.suppress(Exception):
                    assistant_message_id = await asyncio.shield(
                        self.store.add_message(
                            session_id=session_id,
                            role="assistant",
                            content=partial_content,
                            capability=capability_name,
                            events=[],
                            attachments=generated_attachments or None,
                            **(
                                {"parent_message_id": question}
                                if (question := _persisted_ids().get("user_message_id"))
                                else {}
                            ),
                            metadata=(
                                {
                                    **(
                                        {"answered_by": "academic"}
                                        if context and context.runtime.academic_request
                                        else {}
                                    ),
                                    **(
                                        {"provider_response_state": provider_response_state}
                                        if provider_response_state
                                        else {}
                                    ),
                                    **(
                                        {"model_turn": context.runtime.model_turn}
                                        if context and context.runtime.model_turn
                                        else {}
                                    ),
                                }
                                or None
                            ),
                        )
                    )
            if assistant_message_id is not None:
                with contextlib.suppress(Exception):
                    await asyncio.shield(
                        self.store.link_turn_message(turn_id, assistant_message_id)
                    )
            transitioned = False
            with contextlib.suppress(Exception):
                transitioned = await self._transition_execution(
                    execution,
                    terminal_status,
                    terminal_error,
                    failure_code=failure_code,
                    retryable=retryable,
                )
            if transitioned:
                await self._open_turn_tail(execution)
                await self._release_turn_lease(execution)
                await self._publish_live_event(
                    execution,
                    StreamEvent(
                        type=StreamEventType.DONE,
                        source=capability_name,
                        metadata={
                            "status": terminal_status,
                            "error_code": failure_code,
                            "retryable": retryable,
                            **(
                                {"assistant_message_pending": True}
                                if late_answer_save_pending
                                else {}
                            ),
                            **_persisted_ids(),
                        },
                    ),
                )
                stream_done_sent = True
                late_save_terminal.set()
                with contextlib.suppress(Exception):
                    await self._flush_buffered_events(execution)
            elif late_answer_save_pending:
                late_save_terminal.set()
            raise
        except Exception as exc:
            if not course_turn_status and not execution.terminal_persisted:
                course_turn_status = "failed"
            failure_code = str(getattr(exc, "error_code", "") or "")
            retryable_attr = getattr(exc, "retryable", None)
            retryable = retryable_attr if isinstance(retryable_attr, bool) else False
            resolved_failure_code = failure_code or "internal_error"
            resolved_retryable = retryable if failure_code else True
            shown_error = error_text(exc, language=str(payload.get("language", "en") or "en"))
            if stream_done_sent or execution.terminal_persisted:
                # The turn has ended: no other status or end may follow.
                logger.error(
                    "Post-stream persistence for turn %s failed, shown as %r: %s",
                    turn_id,
                    shown_error,
                    exc,
                    exc_info=True,
                )
                with contextlib.suppress(Exception):
                    await self._flush_buffered_events(execution)
            else:
                logger.error(
                    "Turn %s failed, shown as %r: %s", turn_id, shown_error, exc, exc_info=True
                )
                await self._publish_live_event(
                    execution,
                    StreamEvent(
                        type=StreamEventType.ERROR,
                        source=capability_name,
                        content=shown_error,
                        metadata={
                            "turn_terminal": True,
                            "status": "failed",
                            "error_code": resolved_failure_code,
                            "retryable": resolved_retryable,
                        },
                    ),
                )
                await self._transition_execution(
                    execution,
                    "failed",
                    shown_error,
                    failure_code=resolved_failure_code,
                    retryable=resolved_retryable,
                )
                await self._open_turn_tail(execution)
                await self._release_turn_lease(execution)
                await self._publish_live_event(
                    execution,
                    StreamEvent(
                        type=StreamEventType.DONE,
                        source=capability_name,
                        metadata={
                            "status": "failed",
                            "error_code": resolved_failure_code,
                            "retryable": resolved_retryable,
                            **_persisted_ids(),
                        },
                    ),
                )
                with contextlib.suppress(Exception):
                    await self._flush_buffered_events(execution)
        finally:
            # Every path above has flushed what it published.
            late_save_terminal.set()
            if not late_answer_save_pending:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(self._close_turn_tail(execution))
            if usage_token is not None:
                current_usage.reset(usage_token)
            if execution.flush_task is not None:
                execution.flush_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await execution.flush_task
            resource_scope.close()
            if llm_scope_token is not None and reset_active_llm_selection is not None:
                reset_active_llm_selection(llm_scope_token)
            # Drop the reply queue first — any in-flight ``submit_user_reply``
            # that finds the queue gone will return ``False`` rather than
            # accumulating on a dead turn.
            self._reply_queues.pop(turn_id, None)
            self._inboxes.pop(turn_id, None)
            if isinstance(course_block, dict):
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(
                        self._finish_course_turn(
                            turn_id, status=course_turn_status, message_id=course_message_id
                        )
                    )
            async with self._lock:
                if execution.late_save_task is None or execution.late_save_task.done():
                    self._executions.pop(turn_id, None)
            await self._release_turn_lease(execution)
            # Release turn-owned references here and let Python's generational
            # GC manage ordinary chat allocations. A full gc.collect() in a
            # worker thread still holds the GIL and delays this turn's DONE
            # frame and unrelated streams. Allocation-heavy workers retain
            # their explicit memory-reclamation boundary.
