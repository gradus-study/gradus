# MIT-licensed project file (not derived from DeepTutor sources).
"""Writes that wait for the student: the tool shows a card, the student's click does the write.

What is to be written stays in the memory of the turn. The model cannot reach it once the card is
out, and it is gone with the turn: a stopped turn or a restarted service has written nothing.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
import uuid

from deeptutor.core.tool_protocol import ToolResult
from deeptutor.tools.ask_user import AskUserOption, AskUserPayload, AskUserQuestion

Reply = dict[str, Any]


async def _nothing() -> ToolResult:
    raise RuntimeError("a card without a write")


@dataclass
class ConfirmFirst(ToolResult):
    """The card of one write. ``write`` runs at most once, after the student chose ``yes``."""

    write: Callable[[], Awaitable[ToolResult]] = field(default=_nothing, repr=False)
    card_id: str = ""
    yes: str = ""

    @classmethod
    def ask(
        cls,
        prompt: str,
        *,
        header: str,
        yes: str,
        no: str,
        write: Callable[[], Awaitable[ToolResult]],
        card_id_prefix: str = "confirm-",
    ) -> ConfirmFirst:
        """Put ``prompt`` to the student, who may also answer in their own words."""
        card_id = f"{card_id_prefix}{uuid.uuid4().hex[:12]}"
        question = AskUserQuestion(
            id=card_id,
            header=header,
            prompt=prompt,
            options=(AskUserOption(yes), AskUserOption(no)),
        )
        card = AskUserPayload(questions=(question,)).to_dict()
        return cls(
            content="Nothing is written yet. The student sees the confirmation card.",
            metadata={"ask_user": card},
            pause_for_user=card,
            write=write,
            card_id=card_id,
            yes=yes,
        )

    def approved(self, reply: Reply) -> bool:
        """Only the button of this very card counts, not the same words typed elsewhere."""
        return any(
            _question(answer) == self.card_id and str(answer.get("text") or "").strip() == self.yes
            for answer in _answers(reply)
        )


class Replies:
    """The student's replies in one turn, without repeated clicks on a card already answered.

    The turn queues every reply it is sent, so a second click would otherwise answer the next card.
    """

    def __init__(self, waiter: Callable[[], Awaitable[Reply | None]]) -> None:
        self._waiter = waiter
        self._answered: set[str] = set()
        #: The confirmation card that is out, or an empty string.
        self.card_id = ""
        self.last: Reply | None = None

    async def __call__(self) -> Reply | None:
        while True:
            self.last = reply = await self._waiter()
            if reply is None or not self._is_late(reply):
                break
        if self.card_id:
            self._answered.add(self.card_id)
        return reply

    def _is_late(self, reply: Reply) -> bool:
        named = {_question(answer) for answer in _answers(reply)}
        if not named:
            return False  # Typed in the message box.
        if self.card_id:
            return self.card_id not in named
        return named <= self._answered


def words(reply: Reply | None) -> str:
    """What the student chose or wrote."""
    reply = reply or {}
    said = [str(answer.get("text") or "").strip() for answer in _answers(reply)]
    return "\n".join(filter(None, said)) or str(reply.get("text") or "").strip()


def _answers(reply: Reply) -> list[dict[str, Any]]:
    return [answer for answer in reply.get("answers") or [] if isinstance(answer, dict)]


def _question(answer: dict[str, Any]) -> str:
    return str(answer.get("questionId") or answer.get("id") or "").strip()


__all__ = ["ConfirmFirst", "Replies", "words"]
