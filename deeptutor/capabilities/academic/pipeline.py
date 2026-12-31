# MIT-licensed project file (not derived from DeepTutor sources).
"""The agent loop of academic affairs: a fixed tool surface and a round limit."""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath
from typing import Any

from deeptutor.agents._shared.capability_result import emit_capability_result
from deeptutor.agents.loop.pipeline import AgenticLoopPipeline
from deeptutor.agents.loop.prompt_blocks import LoopPromptAssembler
from deeptutor.capabilities.academic.about_me_tools import (
    AboutMeTurnState,
    DraftAboutMeTool,
    OfferAboutMeDraftTool,
    ReadAboutMeTool,
)
from deeptutor.capabilities.academic.confirm import Replies, words
from deeptutor.capabilities.academic.course_tools import (
    CONFIRMED_TOOLS,
    CreateCourseTool,
    ReviseLearningObjectiveTool,
    ReviseOutlineTool,
    UndoOutlineTool,
    WriteOutlineTool,
)
from deeptutor.capabilities.academic.export.tool import NAME as EXPORT_TOOL
from deeptutor.capabilities.academic.export.tool import ExportDocumentTool
from deeptutor.capabilities.academic.history import (
    ReadEarlierTurnTool,
    ReadPointLearningRecordTool,
)
from deeptutor.capabilities.academic.practice_material import FindPracticeMaterialTool
from deeptutor.capabilities.academic.reading import AcademicToolRegistry
from deeptutor.capabilities.academic.sent_files import ReadSentFileTool, SentFiles
from deeptutor.capabilities.academic.stored_turn import condense
from deeptutor.capabilities.academic.student_records import (
    DeleteLearningTraitTool,
    DeleteRecordEvidenceTool,
    ReadStudentRecordsTool,
)
from deeptutor.capabilities.academic.tools import (
    ACADEMIC_TOOLS,
    AcademicBookTocTool,
    AcademicEditFileTool,
    AcademicStatusTool,
    AcademicWriteFileTool,
    ListCoursesTool,
)
from deeptutor.capabilities.protocol import PromptBlock
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.core.tool_protocol import BaseTool
from deeptutor.runtime.agentic.tool_dispatch import DispatchOutcome
from deeptutor.runtime.providers.view import ProviderToolView
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.i18n import t
from deeptutor.services.llm.multimodal import prepare_multimodal_messages
from deeptutor.services.session.workspace_runtime import get_content_workspace_service

logger = logging.getLogger(__name__)

MAX_ROUNDS = 12
_FILE_TOOLS = frozenset({"write_file", "edit_file"})
#: Blocks that name tools this agent does not have (read_skill, load_tools, read_source).
_FOREIGN_BLOCKS = frozenset({"skills", "extended_tools", "sources"})


#: A runtime section of the loop: sent beside the conversation, never as part of the system prompt,
#: and left out when a later turn replays this one.
_FILES_BLOCK = "sources"


_OUTCOME_UNKNOWN = (
    "The student confirmed, but it is unknown whether this was written. "
    "Check with list_courses or academic_status first."
)


class AcademicPromptAssembler(LoopPromptAssembler):
    #: The files of the conversation, set for each turn.
    files = ""

    def blocks(self, **kwargs: Any) -> list[PromptBlock]:
        own = [block for block in super().blocks(**kwargs) if block.name not in _FOREIGN_BLOCKS]
        return [*own, PromptBlock(_FILES_BLOCK, self.files)] if self.files else own

    def user_message(self, *, context: UnifiedContext, kb_seed: str = "") -> str:
        message = super().user_message(context=context, kb_seed=kb_seed)
        request = context.runtime.academic_request
        if not request:
            return message
        # Beside the message, not in the system prompt: it is a reading of it, not an instruction.
        return f"{message}\n\n{self._t('loop.handed_over')}\n{request}"


class AcademicLoopPipeline(AgenticLoopPipeline):
    """Unlike the course outline loop, it takes nothing from an ordinary conversation's surface."""

    prompt_module = "academic"
    prompt_agent = "academic_loop"
    # Engine copy (labels, retry notices) is shared by every loop.
    prompt_base_module = "chat"
    prompt_base_agent = "agentic_chat"
    prompt_assembler_class = AcademicPromptAssembler
    # The notice would end the turn as completed, and the student would take the work for done.
    notice_when_unanswered = False

    def __init__(self, language: str = "en", *, max_rounds: int = MAX_ROUNDS) -> None:
        super().__init__(
            language=language, max_rounds=max_rounds, event_source="academic", emit_result=False
        )
        self._mounted = AcademicToolRegistry()
        self._files = SentFiles((), self._count_text)
        self._web_search_allowed = False
        self._rounds_spent = False
        self._replies: Replies | None = None
        self._about_me_state = AboutMeTurnState()

    async def run(self, context: UnifiedContext, stream: StreamBus) -> dict[str, Any]:
        self._rounds_spent = False
        self._about_me_state = AboutMeTurnState()
        # Until the first event the page shows the last stage of teaching, and files can take a while.
        await stream.progress("", source=self.event_source, stage=self.event_stage)
        self._files = await SentFiles.load(context, self._count_text)
        self._prompt_assembler.files = self._files.render(self._t("loop.sent_files"))
        waiter = context.runtime.wait_for_user_reply
        self._replies = None if waiter is None else Replies(waiter)
        context.runtime.wait_for_user_reply = self._replies
        try:
            payload = await super().run(context, stream)
        finally:
            context.runtime.wait_for_user_reply = waiter
            # Also for a turn that was stopped: its exchange is stored as well.
            if context.runtime.model_turn is not None:
                condense(
                    context.runtime.model_turn,
                    self._count_text,
                    lambda path: self._can_read(context, path),
                )
        if self._rounds_spent and payload.get("completed"):
            # Said by the program: the model may forget to mention that it was cut short.
            notice = "\n\n" + t("turn.academic_rounds_spent", language=self.language)
            await self._emit_protocol_fallback_final_response(stream, notice)
            payload["response"] = f"{payload.get('response') or ''}{notice}"
        await emit_capability_result(stream, payload, source=self.event_source, usage=self.usage)
        return payload

    @staticmethod
    def _can_read(context: UnifiedContext, path: str) -> bool:
        """Whether workspace_read opens ``path``, asked the way that tool does."""
        workspace = context.runtime.workspace
        if workspace is None:
            return False
        try:
            service = get_content_workspace_service()
            service.read_text(service.binding_by_id(workspace.workspace_id), path, limit=1)
        except Exception:
            logger.warning("a written file cannot be read back; keeping its text", exc_info=True)
            return False
        return True

    # ---- files of the conversation ---------------------------------------

    @classmethod
    def _count_text(cls, text: str) -> int:
        return cls._request_message_tokens({"content": text})

    def _prepare_messages_with_attachments(
        self, messages: list[dict[str, Any]], context: UnifiedContext
    ) -> list[dict[str, Any]]:
        """Put the pictures beside the list that names them, not into the student's message.

        When no message carries the list, they go with the last message instead.
        """
        if not self._files.pictures:
            return messages
        at = next(
            (i for i, m in enumerate(messages) if m.get("_context_snapshot") == _FILES_BLOCK), -1
        )
        [shown] = prepare_multimodal_messages(
            [messages[at]], self._files.pictures, binding=self.binding, model=self.model
        ).messages
        result = list(messages)
        result[at] = shown
        return result

    # ---- limits ----------------------------------------------------------

    def effective_max_rounds(self, context: UnifiedContext) -> int:
        """The fixed limit; another capability's minimum must not lift it."""
        return self.max_rounds

    def _settle_exhausted_instruction(self) -> str:
        self._rounds_spent = True
        return super()._settle_exhausted_instruction()

    # ---- tool surface ----------------------------------------------------

    async def _prepare_deferred_tools(self, context: UnifiedContext) -> None:
        """No MCP or plugin tools; learn whether the account may search the web."""
        from deeptutor.access.tools import aallowed_optional_tools

        self._mount([])
        self._deferred_loader = None
        self._deferred_pool = []
        try:
            allowed = await aallowed_optional_tools()
        except Exception:
            logger.warning("web search permission unknown; leaving it out", exc_info=True)
            self._web_search_allowed = False
        else:
            self._web_search_allowed = allowed is None or "web_search" in allowed

    def _compose_enabled_tools(self, context: UnifiedContext) -> list[str]:
        """The names on the fixed list that this account may use.

        The dispatcher runs any name the model writes, so a tool left out of the
        schemas would still run; the turn's registry therefore holds only these.
        """
        own: tuple[BaseTool, ...] = (
            DraftAboutMeTool(),
            AcademicBookTocTool(),
            AcademicStatusTool(),
            CreateCourseTool(),
            AcademicEditFileTool(),
            ExportDocumentTool(self._files),
            FindPracticeMaterialTool(),
            ListCoursesTool(),
            ReadEarlierTurnTool(),
            ReadAboutMeTool(self._about_me_state),
            ReadPointLearningRecordTool(),
            ReadStudentRecordsTool(),
            DeleteLearningTraitTool(),
            DeleteRecordEvidenceTool(),
            ReadSentFileTool(self._files),
            OfferAboutMeDraftTool(self._about_me_state),
            AcademicWriteFileTool(),
            ReviseOutlineTool(),
            ReviseLearningObjectiveTool(),
            UndoOutlineTool(),
            WriteOutlineTool(),
        )
        tools = {tool.name: tool for tool in own}
        for name in ACADEMIC_TOOLS - tools.keys():
            tool = self.registry.get(name)
            if tool is not None:
                tools[name] = tool
        if not self._web_search_allowed:
            tools.pop("web_search", None)
        if not self._files.has_text:
            tools.pop("read_sent_file")
        allowed = ACADEMIC_TOOLS
        if context.allowed_builtin_tools is not None:
            allowed &= set(context.allowed_builtin_tools)
        names = sorted(tools.keys() & allowed)
        self._mount([tools[name] for name in names])
        return names

    def _mount(self, tools: list[BaseTool]) -> None:
        self._mounted = AcademicToolRegistry()
        for tool in tools:
            self._mounted.register(tool)
        self._tool_view = ProviderToolView.empty(self._mounted)

    async def _exec_allowed(self, context: UnifiedContext) -> bool:
        """It runs no code, so nothing has to ask the sandbox or the account."""
        return False

    async def _dispatch_tool_calls(self, **kwargs: Any) -> DispatchOutcome:
        self._mounted.begin_round()
        return await super()._dispatch_tool_calls(**kwargs)

    # ---- confirmed writes ------------------------------------------------

    async def _await_user_reply_and_resolve(
        self, *, context: UnifiedContext, stream: StreamBus, dispatch: DispatchOutcome
    ) -> bool:
        asked = ((dispatch.pause_payload or {}).get("ask_user") or {}).get("questions") or [{}]
        card = self._mounted.card(str(asked[0].get("id") or ""))
        replies = self._replies
        if card is None or replies is None:
            return await super()._await_user_reply_and_resolve(
                context=context, stream=stream, dispatch=dispatch
            )
        replies.card_id = card.card_id
        try:
            resumed = await super()._await_user_reply_and_resolve(
                context=context, stream=stream, dispatch=dispatch
            )
        finally:
            replies.card_id = ""
        reply = replies.last
        if not resumed or reply is None:
            return resumed
        said = words(reply) or "(skipped)"

        def record(outcome: str) -> None:
            for message in dispatch.tool_messages:
                if message.get("tool_call_id") == dispatch.pause_tool_call_id:
                    message["content"] = f"{outcome}\nThe student's answer to the card: {said}"

        approved = card.approved(reply)
        if approved:
            # Stands in the record if the turn ends during the write, which goes on by itself.
            record(_OUTCOME_UNKNOWN)
        result = await self._mounted.settle(card.card_id, approved=approved)
        record(result.content)
        if result.metadata.get("course"):
            try:
                await self._enter_course(context, stream, result.metadata["course"])
            except Exception:
                logger.warning("the new course was not announced to the page", exc_info=True)
        return True

    async def _enter_course(
        self, context: UnifiedContext, stream: StreamBus, course: dict[str, Any]
    ) -> None:
        """Let the rest of the turn and the open page know the conversation's new course."""
        from deeptutor.learning.service import course_session_metadata

        context.metadata["mastery_path_id"] = course["path_id"]
        await stream.emit(
            StreamEvent(
                type=StreamEventType.SESSION_META,
                source=self.event_source,
                metadata={"tm_course": course_session_metadata(course)},
            )
        )

    def _active_loop_capabilities(self, context: UnifiedContext) -> tuple[Any, ...]:
        """None: each of them brings its own tools or prompt."""
        return ()

    @staticmethod
    def _selected_kbs(context: UnifiedContext) -> list[str]:
        """None: attached libraries are neither searched up front nor listed."""
        return []

    def _augment_tool_kwargs(
        self, tool_name: str, args: dict[str, Any], context: UnifiedContext
    ) -> dict[str, Any]:
        kwargs = super()._augment_tool_kwargs(tool_name, args, context)
        if tool_name == "find_practice_material":
            kwargs["_turn_id"] = context.runtime.turn_id
        if tool_name in {"academic_status", "find_practice_material"}:
            kwargs["_session_id"] = context.session_id
            kwargs["_course_path_id"] = str(context.metadata.get("mastery_path_id") or "")
        if tool_name in CONFIRMED_TOOLS:
            kwargs["_session_id"] = context.session_id
            kwargs["_turn_id"] = context.runtime.turn_id
            kwargs["_language"] = self.language
        if tool_name in {"draft_about_me", "offer_about_me_draft", "read_about_me"}:
            kwargs["_session_id"] = context.session_id
            kwargs["_language"] = self.language
        workspace = context.runtime.workspace
        if tool_name == EXPORT_TOOL:
            kwargs["_session_id"] = context.session_id
            kwargs["_turn_id"] = context.runtime.turn_id
            if workspace is not None:
                kwargs["_workspace_id"] = workspace.workspace_id
                kwargs["_output_dir"] = workspace.output_dir
                kwargs["_logical_output_dir"] = workspace.logical_output_dir
        if tool_name in _FILE_TOOLS and workspace is not None:
            # Paths are relative to the workspace, as in the workspace tools, so a written
            # file can be presented by the same path. Only this turn's folder is writable.
            kwargs["_workspace_dir"] = workspace.root
            kwargs["_allowed_dir"] = workspace.output_dir
            path = str(kwargs.get("path") or "")
            parts = PurePosixPath(path).parts
            if parts and not Path(path).is_absolute() and parts[0] != "outputs":
                kwargs["path"] = (PurePosixPath(workspace.logical_output_dir) / path).as_posix()
        return kwargs

    def _workspace_system_note(self, context: UnifiedContext) -> str:
        from deeptutor.agents._shared.workspace_prompt import workspace_system_note

        return workspace_system_note(context, language=self.language, allow_exec=False)


__all__ = ["MAX_ROUNDS", "AcademicLoopPipeline", "AcademicPromptAssembler"]
