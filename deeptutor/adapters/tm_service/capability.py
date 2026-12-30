"""DeepTutor ``tm_mastery`` capability backed by the standalone tm-service."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import json
import logging
import re
import time
from typing import Any

from pydantic import ValidationError

from deeptutor.core.capability_protocol import (
    CapabilityManifest,
    StreamBusProtocol,
    TurnCapability,
)
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.services.public_errors import LESSON_NOTICE_CODES
from deeptutor.services.session.ports import TURN_POINTS_METADATA_KEY

from . import citation_sources as tm_citation_sources
from . import turn_points as tm_turn_points
from .academic_handoff import EVENT_TYPE as HANDOFF_EVENT_TYPE
from .academic_handoff import AcademicHandoff
from .client import TmServiceClient
from .config import TmServiceSettings, accepts_handoff
from .contracts import TmChatAttachment, TmStyleCard, TmTurnRequest, TmTurnUser
from .drain import PostDoneDrain
from .errors import TmServiceError, sanitize_text
from .redaction import StreamingTokenRedactor
from .retrieval_grant import RetrievalGrantSigner, RetrievalGrantVerifier
from .retrieval_purpose import KbPurposeResolver
from .retrieval_settings import TmRetrievalSettings
from .snapshot import MasterySnapshotBuilder
from .turn_attachments import collect_turn_attachments, name_cited_attachments

logger = logging.getLogger(__name__)
_SERVER_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_STATUS_DETAIL_LIMIT = 300
_STATUS_STAGES = frozenset(
    {"progress_review", "planning", "retrieval", "writing", "review", "output"}
)
_ERROR_DETAIL_LIMIT = 300


def _input_error(detail: str) -> TmServiceError:
    # The detail names contract fields: it is for the log, the learner sees the general sentence.
    return TmServiceError("tm_service_input", detail, retryable=False, foreign_detail=True)


def _protocol_error(detail: str, *, partial_response: bool) -> TmServiceError:
    return TmServiceError(
        "tm_service_protocol",
        detail,
        retryable=False,
        partial_response=partial_response,
    )


def _normalized_id(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _turn_identity(context: UnifiedContext) -> tuple[str, str]:
    session_id = _normalized_id(context.session_id)
    if not session_id:
        raise _input_error("session_id is required")

    runtime_turn_id = _normalized_id(getattr(context.runtime, "turn_id", ""))
    metadata = context.metadata if isinstance(context.metadata, Mapping) else {}
    turn_id = runtime_turn_id or _normalized_id(metadata.get("turn_id"))
    if not turn_id:
        raise _input_error("turn_id is required")
    return session_id, turn_id


def _message_copies(context: UnifiedContext) -> list[dict[str, Any]]:
    history = context.conversation_history
    if history is None:
        history = []
    if not isinstance(history, (list, tuple)):
        raise _input_error("conversation_history must be a list")

    messages: list[dict[str, Any]] = []
    for index, item in enumerate(history):
        if not isinstance(item, Mapping):
            raise _input_error(f"conversation_history item {index} must be an object")
        if "role" not in item or "content" not in item:
            raise _input_error(f"conversation_history item {index} requires role and content")
        role = item["role"]
        if not isinstance(role, str):
            raise _input_error(f"conversation_history item {index} role must be a string")
        # Deliberately drop every internal/provider-only field.
        messages.append({"role": role, "content": item["content"]})

    messages.append({"role": "user", "content": context.user_message})
    return messages


def _course_block(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """The ``deeptutor.course.v1`` block of the turn, bounded to the wire limits."""
    from deeptutor.learning.course_models import CourseWireBlock

    return CourseWireBlock.bounded(metadata.get("course"))


def _workspace_id() -> str:
    from deeptutor.services.workspace.context import current_workspace_id

    return current_workspace_id()


def _serializable_tm_params(context: UnifiedContext) -> dict[str, Any]:
    overrides = context.config_overrides
    if not isinstance(overrides, Mapping):
        raise _input_error("config_overrides must be a JSON object")
    try:
        params = dict(overrides)
    except (TypeError, ValueError):
        raise _input_error("config_overrides must be a JSON object") from None
    return params


class TurnGrantIssuer:
    """Create the per-turn retrieval grant and workspace wire fields."""

    def __init__(
        self,
        retrieval_settings: TmRetrievalSettings,
        service_settings: TmServiceSettings,
        *,
        clock=time.time,
    ) -> None:
        self._retrieval_settings = retrieval_settings
        self._service_settings = service_settings
        self._signer = RetrievalGrantSigner(retrieval_settings.secret, clock=clock)

    def issue(
        self,
        *,
        user_id: str,
        workspace: str,
        kb_names: list[str],
        turn_id: str,
        session_id: str,
    ) -> dict[str, Any]:
        granted_names = self._expanded_kb_names(kb_names)
        lifetime = (
            self._service_settings.turn_timeout_seconds
            + self._retrieval_settings.grant_grace_seconds
        )
        return {
            "retrieval_grant": self._signer.issue(
                user_id,
                workspace,
                granted_names,
                turn_id,
                lifetime,
                session_id=session_id,
            ),
            "workspace": workspace,
        }

    @classmethod
    def _expanded_kb_names(cls, explicit: list[str]) -> list[str]:
        """Union explicit selections with visible, purpose-tagged KBs."""
        from deeptutor.access import knowledge as knowledge_access
        from deeptutor.core.errors import AccessError

        from .own_materials import resolve_shared

        names = [str(name) for name in explicit if str(name)]
        try:
            visible = knowledge_access.list_visible_knowledge_bases()
        except Exception:
            return list(dict.fromkeys(names))
        for item in visible:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or "").strip()
            if not name or name in names:
                continue
            try:
                _ref, resource = resolve_shared(name, knowledge_access.resolve_for_rag)
            except AccessError:
                continue
            if resource is None:
                continue
            purpose, _invalid = KbPurposeResolver.read(resource)
            if purpose is not None:
                names.append(name)
        return list(dict.fromkeys(names))


def issue_academic_retrieval_grant(turn_id: str, session_id: str) -> dict[str, Any]:
    """Sign for the current student and workspace, using the tutor's shared-library scope.

    Raises:
        RetrievalSearchError: Retrieval credentials or the turn identity are unavailable.
    """
    from deeptutor.access.account import get_current_user
    from deeptutor.adapters.tm_service.retrieval_endpoint import RetrievalSearchError

    try:
        settings = TmRetrievalSettings.from_env()
        service = TmServiceSettings.from_env()
    except TmServiceError:
        raise RetrievalSearchError(
            404, "retrieval_not_configured", "Retrieval is not configured"
        ) from None
    if not settings.configured:
        raise RetrievalSearchError(404, "retrieval_not_configured", "Retrieval is not configured")
    user_id = str(getattr(get_current_user(), "id", "") or "")
    if not user_id or not turn_id or not session_id:
        raise RetrievalSearchError(
            400, "bad_request", "Student, conversation and turn identity are required"
        )
    fields = TurnGrantIssuer(settings, service, clock=time.time).issue(
        user_id=user_id,
        workspace=_workspace_id(),
        kb_names=[],
        turn_id=turn_id,
        session_id=session_id,
    )
    return {
        "user_id": user_id,
        "grant": fields["retrieval_grant"],
        "workspace": fields["workspace"],
    }


def build_turn_request(
    context: UnifiedContext, attachments: Sequence[TmChatAttachment]
) -> dict[str, Any]:
    """Map one host turn and the branch's files to the tm-service wire schema."""

    session_id, turn_id = _turn_identity(context)
    metadata = context.metadata if isinstance(context.metadata, Mapping) else {}

    from deeptutor.access.account import get_current_user

    current_user = get_current_user()
    user_id = str(getattr(current_user, "id", "") or "")
    user_role = str(getattr(current_user, "role", "") or "")
    if not user_id:
        raise _input_error("current user id is required")

    from deeptutor.learning.learning_ingest import LearningIngestBuffer

    tm_params = _serializable_tm_params(context)
    mastery_mode = metadata.get("mastery_mode") is True
    course = _course_block(metadata)
    bound = course["status"] == "bound"
    deeptutor_metadata = {
        "capability": "tm_mastery",
        "workspace_mode": "mastery_path" if mastery_mode else "",
        # An unbound teaching turn runs on no path; a bound one on its course's path.
        "mastery_path_id": (course["path_id"] if bound else "")
        if "course" in metadata
        else metadata.get("mastery_path_id", ""),
        "mastery_session_mode": metadata.get("mastery_session_mode", ""),
        "mastery_card_grade": metadata.get("mastery_card_grade", {}),
        "mastery_card_skip": metadata.get("mastery_card_skip", {}),
        "mastery_card_answered": metadata.get("mastery_card_answered", False),
        "language": context.language or "",
        "turn_id": turn_id,
        # Course identity v1: consumed by tm-service.
        "course": course,
        "course_id": course["course_id"] if bound else "",
        "workspace_id": _workspace_id(),
        "superseded_turn_id": str(metadata.get("superseded_turn_id") or ""),
        # DeepTutor can receive in-stream learning_event lines of this schema.
        "learning_ingest": LearningIngestBuffer.declaration(),
        # Tm-service may send one ``sources`` event (the rows behind the answer's ``[n]``).
        tm_citation_sources.DECLARATION_KEY: True,
    }

    knowledge_bases = context.knowledge_bases
    if knowledge_bases is None:
        knowledge_bases = []
    elif not isinstance(knowledge_bases, list):
        knowledge_bases = list(knowledge_bases)
    # Learning retrieval is evidence-scoped: the tutor may search every
    # textbook the learner can access. A client-supplied list is therefore
    # never a source restriction for a mastery turn. Keep this normalization
    # before both the wire body and the retrieval grant so they cannot drift.
    if context.active_capability == "tm_mastery" and mastery_mode:
        knowledge_bases = []

    fields: dict[str, Any] = {
        "session_id": session_id,
        "turn_id": turn_id,
        "handoff_allowed": accepts_handoff(),
        "user": TmTurnUser(id=user_id, role=user_role),
        "messages": _message_copies(context),
        # The role-card setting comes after launch, so every turn sends an empty style card.
        "style_card": TmStyleCard(description="", example=""),
        # Always set: ``to_wire`` leaves out fields nobody set, and this one is required.
        "attachments": list(attachments),
        "earlier_turns": list(context.runtime.earlier_turns),
        "metadata": {
            "tm_params": tm_params,
            "deeptutor": deeptutor_metadata,
        },
        "knowledge_bases": knowledge_bases,
    }
    retrieval_settings = TmRetrievalSettings.from_env()
    if retrieval_settings.configured:
        from deeptutor.services.workspace.context import current_workspace_id

        workspace = current_workspace_id()
        issuer = TurnGrantIssuer(
            retrieval_settings,
            TmServiceSettings.from_env(),
        )
        fields.update(
            issuer.issue(
                user_id=user_id,
                workspace=workspace,
                kb_names=knowledge_bases,
                turn_id=turn_id,
                session_id=session_id,
            )
        )
    try:
        # The body is a validated tm.turn_request.v10 (schema_version is always sent).
        payload = TmTurnRequest(**fields).to_wire()
    except ValidationError:
        raise _input_error("turn request does not satisfy tm.turn_request.v10") from None
    try:
        json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, OverflowError):
        raise _input_error("turn request is not JSON serializable") from None
    return payload


class TmMasteryCapability(TurnCapability):
    #: ``context.metadata`` key of this turn's focus facts (kp_id, kp_name, relation, navigation), saved the same way.
    FOCUS_METADATA_KEY = "tm_turn_focus"
    manifest = CapabilityManifest(
        name="tm_mastery",
        description="Teaching-Manifold mastery turn relayed to the standalone tm-service.",
        stages=["tm_service", "responding"],
        tools_used=[],
        cli_aliases=[],
    )

    async def run(self, context: UnifiedContext, stream: StreamBusProtocol) -> None:
        settings = TmServiceSettings.from_env()
        _session_id, turn_id = _turn_identity(context)
        attachments = await collect_turn_attachments(turn_id)
        # The retrieval grant lists visible KBs through access checks that may be
        # remote; build the request off the event loop.
        payload = await asyncio.to_thread(build_turn_request, context, attachments)
        request_turn_id = payload["turn_id"]
        metadata = context.metadata if isinstance(context.metadata, Mapping) else {}
        if await self._gate_snapshot(stream, context, payload, metadata):
            return
        await self._attach_learner_record(payload)
        from deeptutor.learning.learning_ingest import LearningIngestBuffer

        # learning_event lines are a known type only when this request declared them.
        ingest = LearningIngestBuffer.for_request(payload, metadata, context.user_message)
        if isinstance(context.metadata, dict):
            context.metadata.pop(self.FOCUS_METADATA_KEY, None)
            context.metadata.pop(TURN_POINTS_METADATA_KEY, None)
        client = TmServiceClient(settings, extra_event_types=ingest.event_types)
        redactor = StreamingTokenRedactor(settings.token)

        emitted_content = False
        terminal_done = False
        upstream_error: tuple[str, str] | None = None
        sources_seen = False
        points = tm_turn_points.TurnPoints()
        handoff = AcademicHandoff(enabled=settings.accept_handoff, token=settings.token)
        outcome = "failed"
        events = client.stream(payload)
        try:
            async for event in events:
                event_type = event["type"]
                data = event["data"]

                if upstream_error is not None and event_type != "done":
                    raise _protocol_error(
                        "tm-service sent an event after its error event without done",
                        partial_response=emitted_content,
                    )

                handoff.observe(event_type, data)
                if event_type == HANDOFF_EVENT_TYPE:
                    # Acted on only after a valid done: teaching may still fail or be stopped.
                    continue

                if event_type == "status":
                    stage = data.get("stage")
                    if not isinstance(stage, str) or stage not in _STATUS_STAGES:
                        raise _protocol_error(
                            "status event requires a valid tm.stream_event.v10 stage",
                            partial_response=emitted_content,
                        )
                    description = data.get("description")
                    if not isinstance(description, str):
                        raise _protocol_error(
                            "status event requires a string description",
                            partial_response=emitted_content,
                        )
                    status_done = data.get("done", False)
                    if not isinstance(status_done, bool):
                        raise _protocol_error(
                            "status event done flag must be a boolean",
                            partial_response=emitted_content,
                        )
                    await stream.emit(
                        StreamEvent(
                            type=StreamEventType.PROGRESS,
                            source="tm_mastery",
                            stage=stage,
                            content=sanitize_text(
                                description,
                                secrets=(settings.token,),
                                limit=_STATUS_DETAIL_LIMIT,
                            ),
                            metadata={"tm_event": "status", "tm_done": status_done},
                        )
                    )
                    continue

                if event_type == "content":
                    content = data.get("content")
                    if not isinstance(content, str) or content == "":
                        raise _protocol_error(
                            "content event requires non-empty string content",
                            partial_response=emitted_content,
                        )
                    emitted_content = True
                    redacted_content = redactor.feed(content)
                    if redacted_content:
                        await stream.emit(
                            StreamEvent(
                                type=StreamEventType.CONTENT,
                                source="tm_mastery",
                                stage="responding",
                                content=redacted_content,
                            )
                        )
                        ingest.delivered_at = time.time()
                        ingest.delivery_ref = {
                            "turn_id": request_turn_id,
                            "content_delivered_at": ingest.delivered_at,
                        }
                    continue

                if event_type == tm_citation_sources.EVENT_TYPE:
                    # optional; only the first event counts, and a bad one never fails the turn.
                    if not sources_seen:
                        sources_seen = True
                        rows = tm_citation_sources.host_rows(data)
                        if rows:
                            rows = await name_cited_attachments(turn_id, rows)
                            await stream.sources(rows, source="tm_mastery", stage="responding")
                    else:
                        logger.warning("tm-service sent more than one sources event; extra ignored")
                    continue

                if event_type == tm_turn_points.EVENT_TYPE:
                    points.accept(data)
                    continue

                if event_type == LearningIngestBuffer.EVENT_TYPE and ingest.declared:
                    # Buffered until the stream ends, then written once; never content.
                    ingest.accept(data)
                    continue

                if event_type == "error":
                    code = data.get("code")
                    message = data.get("message")
                    if not isinstance(code, str) or not isinstance(message, str):
                        raise _protocol_error(
                            "error event requires string code and message",
                            partial_response=emitted_content,
                        )
                    if upstream_error is None:
                        # The upstream code is server-controlled. Redact the
                        # token first, then validate the wire-code regex; a
                        # token that happened to look like a valid code can
                        # therefore only become the safe fallback.
                        safe_code = sanitize_text(
                            code,
                            secrets=(settings.token,),
                            limit=64,
                        )
                        if (
                            safe_code not in LESSON_NOTICE_CODES
                            and not _SERVER_ERROR_CODE.fullmatch(safe_code)
                        ):
                            safe_code = "tm_service_upstream"
                        safe_message = sanitize_text(
                            message,
                            secrets=(settings.token,),
                            limit=_ERROR_DETAIL_LIMIT,
                        )
                        upstream_error = (safe_code, safe_message)
                    continue

                if event_type == "done":
                    done_session_id = data.get("session_id")
                    done_turn_id = data.get("turn_id")
                    if not isinstance(done_session_id, str) or not isinstance(done_turn_id, str):
                        raise _protocol_error(
                            "done event requires string session_id and turn_id",
                            partial_response=emitted_content,
                        )
                    if done_session_id != payload["session_id"] or done_turn_id != request_turn_id:
                        raise _protocol_error(
                            "done event ids do not match the request",
                            partial_response=emitted_content,
                        )
                    flushed_content = redactor.flush()
                    if flushed_content:
                        await stream.emit(
                            StreamEvent(
                                type=StreamEventType.CONTENT,
                                source="tm_mastery",
                                stage="responding",
                                content=flushed_content,
                            )
                        )
                        ingest.delivered_at = time.time()
                        ingest.delivery_ref = {
                            "turn_id": request_turn_id,
                            "content_delivered_at": ingest.delivered_at,
                        }
                    terminal_done = True
                    drain = PostDoneDrain(rejected_types=frozenset({HANDOFF_EVENT_TYPE}))
                    # Late learning events are counted, never ingested.
                    post_done_events = await drain.drain(ingest.late_counter(events))
                    if post_done_events:
                        logger.warning(
                            "tm-service sent %d event(s) after done",
                            post_done_events,
                        )
                    if (handoff.request and post_done_events) or (
                        HANDOFF_EVENT_TYPE in drain.rejected_seen
                    ):
                        raise handoff.broken("done must be the last line of a turn with a handoff")
                    break

                raise _protocol_error(
                    "unknown tm-service event type",
                    partial_response=emitted_content,
                )

            if not terminal_done:
                if handoff.request:
                    raise handoff.broken("tm-service stream ended after a handoff without done")
                raise _protocol_error(
                    "tm-service stream ended without a done event",
                    partial_response=emitted_content,
                )
            if upstream_error is not None:
                code, message = upstream_error
                raise TmServiceError(
                    code,
                    message,
                    # The learner has to change an empty message before trying again.
                    retryable=code in LESSON_NOTICE_CODES - {"empty_message"},
                    partial_response=emitted_content,
                    secrets=(settings.token,),
                    # The other codes can repeat an exception.
                    foreign_detail=code not in LESSON_NOTICE_CODES,
                )
            if not emitted_content and not handoff.request:
                raise TmServiceError(
                    "tm_service_empty_response",
                    "tm-service completed without content",
                    retryable=True,
                    partial_response=False,
                )
            outcome = "done"
            # Also for a turn that is passed on: it may replace an explanation, whose records then go.
            await ingest.flush(outcome)
            context.runtime.academic_request = handoff.request
            if points.record is not None and isinstance(context.metadata, dict):
                context.metadata[TURN_POINTS_METADATA_KEY] = points.record
            focus = ingest.turn_focus_facts()
            if focus is not None and isinstance(context.metadata, dict):
                # The session log records the fact only; the course cursor stays with learning ingest.
                context.metadata[self.FOCUS_METADATA_KEY] = self._focus_record(focus, payload)
        except TmServiceError as exc:
            if emitted_content and not exc.partial_response:
                exc.partial_response = True
            raise
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            try:
                # A failed or cancelled turn records why it ingested nothing (no-op once flushed).
                # Runs before, and independently of, closing the stream.
                await ingest.flush(outcome)
            finally:
                # ``aclose`` closes the HTTP response/connection when mapping fails
                # early or the host cancels this turn. CancelledError is never
                # translated into a regular failure here.
                await events.aclose()

    @staticmethod
    def _focus_record(focus: Mapping[str, Any], payload: Mapping[str, Any]) -> dict[str, Any]:
        """The focus facts plus the knowledge point's name when this turn's snapshot lists it."""
        record = dict(focus)
        snapshot = ((payload.get("metadata") or {}).get("deeptutor") or {}).get("mastery_snapshot")
        names = MasterySnapshotBuilder.point_names(snapshot)
        if names.get(focus.get("kp_id")):
            record["kp_name"] = names[focus["kp_id"]]
        record["points"] = [
            dict(p, **({"kp_name": names[p["kp_id"]]} if names.get(p["kp_id"]) else {}))
            for p in focus.get("points", [])
        ]
        return record

    @staticmethod
    async def _attach_learner_record(payload: dict[str, Any]) -> None:
        """Optional summary failures never relax the independent snapshot gate."""
        from deeptutor.learning.objective_conditions import ObjectiveConditions
        from deeptutor.learning.service import LearningService

        from .learner_record import build_learner_record

        metadata = payload["metadata"]["deeptutor"]
        metadata.pop("learner_record", None)
        try:
            if not ObjectiveConditions.enabled():
                return
            settings = TmRetrievalSettings.from_env()
            grant = RetrievalGrantVerifier(settings.secret).verify(payload["retrieval_grant"])
            if (
                grant.user_id != payload["user"]["id"]
                or grant.session_id != payload["session_id"]
                or grant.turn_id != payload["turn_id"]
                or grant.workspace != payload["workspace"]
            ):
                raise ValueError("Learner record grant scope mismatch")
            service = await asyncio.to_thread(LearningService.for_point_learning_reads)
            record = await build_learner_record(
                service,
                snapshot=metadata.get("mastery_snapshot"),
                course_name=metadata["course"].get("canonical_name"),
                session_id=payload["session_id"],
            )
            # Validate the final wire block before issuing any readable pointers.
            from .learner_record_contract import LearnerRecordV1

            summary = LearnerRecordV1.model_validate(record.summary).model_dump(
                mode="json", by_alias=True
            )
            registered = await asyncio.to_thread(
                service.register_turn_record_refs,
                user_id=grant.user_id,
                session_id=grant.session_id,
                turn_id=grant.turn_id,
                entries=record.entries,
                expires_at=grant.exp,
                now=time.time(),
            )
            if registered and ObjectiveConditions.enabled():
                metadata["learner_record"] = summary
        except Exception as exc:
            # Neither source text, identifiers, tokens nor validation input belongs in logs.
            logger.warning("learner summary omitted: error_type=%s", type(exc).__name__)

    #: Shown instead of a teaching turn while the path's outline cannot be sent (re-plan needed or unreadable).
    REPLAN_NOTICE = {
        "zh": "这条学习路径的大纲还缺少新版结构信息，暂时不能开始教学。请在路径页点“编辑模块”并保存一次，"
        "系统会自动补全；也可以切换到“大纲”模式，让导师重新规划路径。",
        "en": "This learning path's outline lacks the new structure, so teaching cannot start yet. Open the "
        "path page, choose Edit modules and save once (the structure is filled in automatically), or switch "
        "to Outline mode and ask the tutor to re-plan the path.",
    }

    @classmethod
    async def _gate_snapshot(
        cls,
        stream: StreamBusProtocol,
        context: UnifiedContext,
        payload: dict[str, Any],
        metadata: Mapping[str, Any],
    ) -> bool:
        """Attach the mastery snapshot; ``True`` when the turn was answered with the re-plan notice instead.

        A ``replan_required`` path sends no snapshot, and neither does a path that cannot be read or whose
        snapshot fails the v4 shape: all three answer with the notice rather than teaching without a view.
        Any other answer of ``build_strict`` is attached as it is: a ready view, or the v4 ``unavailable``
        envelope (a path with no nodes), which the
        tutor reads as "no academic facts this turn" instead of teaching as if nothing were known.
        """
        path_id = MasterySnapshotBuilder.path_id_for(metadata)
        if not path_id:
            return False
        course = metadata.get("course")
        course_id = str(course.get("course_id") or "") if isinstance(course, Mapping) else ""
        # The same normalisation the write path uses (_turn_identity), so ``introduced_in_session`` compares
        # against the session id actually stored in ``tm_turn_records``.
        session_id = _normalized_id(getattr(context, "session_id", ""))
        builder = MasterySnapshotBuilder()
        try:
            needed, snapshot = await asyncio.to_thread(
                builder.build_for_turn,
                path_id,
                course_id=course_id,
                session_id=session_id,
            )
        except Exception:  # noqa: BLE001 - reported to the learner, never silently skipped
            logger.warning("mastery snapshot failed for this turn", exc_info=True)
            needed, snapshot = True, None
        if needed:
            language = "zh" if str(context.language or "").lower().startswith("zh") else "en"
            await stream.emit(
                StreamEvent(
                    type=StreamEventType.CONTENT,
                    source="tm_mastery",
                    stage="responding",
                    content=cls.REPLAN_NOTICE[language],
                    metadata={"replan_required": True},
                )
            )
            return True
        if snapshot is not None:
            payload["metadata"]["deeptutor"]["mastery_snapshot"] = snapshot
        return False


__all__ = ["TmMasteryCapability", "build_turn_request", "issue_academic_retrieval_grant"]
