# MIT-licensed project file (not derived from DeepTutor sources).
"""Student-confirmed drafting and reading of the account's 关于我."""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from deeptutor.access.account import get_current_user
from deeptutor.capabilities.academic.confirm import ConfirmFirst
from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.multi_user.about_me import AboutMe
from deeptutor.multi_user.identity import AboutMeReplaceResult
from deeptutor.services.auth import get_about_me, replace_about_me_if_unchanged
from deeptutor.services.i18n import t
from deeptutor.services.session.ports import session_reader

OFFER_CARD_PREFIX = "about-me-offer-"


class AboutMeTurnState:
    """Tracks offer cards emitted before this turn's events are persisted."""

    def __init__(self) -> None:
        self.offered = False


def _current_about_me() -> tuple[str, dict[str, str]]:
    user = get_current_user()
    return user.username, get_about_me(user.username) or {"address": "", "free_text": ""}


class ReadAboutMeTool(BaseTool):
    def __init__(self, state: AboutMeTurnState) -> None:
        self._state = state

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="read_about_me",
            description=(
                "Read the student's saved 关于我 verbatim. Return whether it is empty and whether "
                "an offer to help draft it has already appeared in this conversation."
            ),
            parameters=[],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        _, value = _current_about_me()
        offered = self._state.offered or await _offer_seen(str(kwargs.get("_session_id") or ""))
        return ToolResult(
            content=json.dumps(
                {
                    "about_me": value,
                    "empty": not any(value.values()),
                    "offered_in_this_conversation": offered,
                },
                ensure_ascii=False,
            )
        )


class OfferAboutMeDraftTool(BaseTool):
    def __init__(self, state: AboutMeTurnState) -> None:
        self._state = state

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="offer_about_me_draft",
            description=(
                "When read_about_me says the saved 关于我 is empty and no offer has appeared in "
                "this conversation, proactively ask once whether the student wants help drafting "
                "it. Accepting this offer does not save anything."
            ),
            parameters=[],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        session_id = str(kwargs.get("_session_id") or "")
        if self._state.offered or await _offer_seen(session_id):
            return ToolResult(
                content="The draft offer has already appeared in this conversation.",
                success=False,
            )
        self._state.offered = True
        language = str(kwargs.get("_language") or "")

        async def no_write() -> ToolResult:
            return ToolResult(content="The student may choose whether to continue.")

        return ConfirmFirst.ask(
            t("academic.about_me_offer_ask", language=language),
            header=t("academic.about_me_offer_header", language=language),
            yes=t("academic.about_me_offer_yes", language=language),
            no=t("academic.about_me_offer_no", language=language),
            write=no_write,
            card_id_prefix=OFFER_CARD_PREFIX,
        )


class DraftAboutMeTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="draft_about_me",
            description=(
                "Prepare a complete 关于我 draft with the student's preferred form of address and "
                "free text. The student sees the complete draft on a confirmation card. Save only "
                "when that card's save button is clicked; typed replies, edits, and declines never "
                "save. If the student asks for a change, call again with the revised full draft. "
                "A concurrent account edit prevents this draft from being saved."
            ),
            parameters=[
                ToolParameter(
                    name="address",
                    type="string",
                    description="The form of address the student wants; at most 40 characters.",
                ),
                ToolParameter(
                    name="free_text",
                    type="string",
                    description="The student's free-text personal context; at most 2000 characters.",
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        candidate = {"address": kwargs.get("address"), "free_text": kwargs.get("free_text")}
        try:
            draft = AboutMe.model_validate(candidate).model_dump()
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                for error in exc.errors(include_input=False)
            )
            return ToolResult(
                content=f"Nothing was saved. Invalid 关于我 draft: {details}", success=False
            )
        username, expected = _current_about_me()
        language = str(kwargs.get("_language") or "")
        body = t(
            "academic.about_me_draft_body",
            language=language,
            address=draft["address"] or t("academic.about_me_no_address", language=language),
            free_text=draft["free_text"] or t("academic.about_me_no_free_text", language=language),
        )

        async def write() -> ToolResult:
            result = replace_about_me_if_unchanged(username, expected, draft)
            if result is AboutMeReplaceResult.CHANGED:
                return ToolResult(
                    content=(
                        "Not saved because 关于我 was changed elsewhere while this card was "
                        "open. Read it again and prepare a new draft."
                    ),
                    success=False,
                )
            if result is AboutMeReplaceResult.ACCOUNT_MISSING:
                return ToolResult(
                    content="Not saved because the account no longer exists.", success=False
                )
            return ToolResult(content="Saved the confirmed 关于我 draft.")

        return ConfirmFirst.ask(
            body,
            header=t("academic.about_me_draft_header", language=language),
            yes=t("academic.about_me_save", language=language),
            no=t("academic.about_me_not_now", language=language),
            write=write,
        )


async def _offer_seen(session_id: str) -> bool:
    if not session_id:
        return False
    reader = session_reader()
    messages = await reader.get_messages(session_id)
    turn_ids = {
        str((message.get("metadata") or {}).get("turn_id") or "")
        for message in messages
        if message.get("role") == "assistant"
    }
    for turn_id in filter(None, turn_ids):
        events = await reader.get_turn_events(turn_id)
        for event in events:
            metadata = event.get("metadata") or {}
            tool_metadata = metadata.get("tool_metadata") or {}
            card = tool_metadata.get("ask_user") or metadata.get("ask_user") or {}
            questions = card.get("questions") or []
            if any(
                str(question.get("id") or "").startswith(OFFER_CARD_PREFIX)
                for question in questions
                if isinstance(question, dict)
            ):
                return True
    return False


__all__ = [
    "AboutMeTurnState",
    "DraftAboutMeTool",
    "OfferAboutMeDraftTool",
    "ReadAboutMeTool",
]
