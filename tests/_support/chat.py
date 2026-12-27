# MIT-licensed project file (not derived from DeepTutor sources).
"""A signed-in learner's conversations through /ws, with only the model providers replaced."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from deeptutor.core.context import UnifiedContext
from deeptutor.runtime.coordination.memory import MemoryCoordinator
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from tests._support.model_server import ModelServer
from tests._support.turn_pages import Frame, Page, PageServer
from tests.services.session.runtime_test_helpers import scripted_runtime

DEFAULT_MODEL = {"profile_id": "p-default", "model_id": "m-default"}
OTHER_MODEL = {"profile_id": "p-alt", "model_id": "m-alt"}


def model_catalog() -> dict[str, Any]:
    """Two models the site offers; the first is used when a page names none."""
    default = {
        "id": "p-default",
        "name": "Default",
        "binding": "openai",
        "base_url": "https://api.openai.com/v1",
        "api_key": "sk-test",
        "models": [{"id": "m-default", "name": "Default", "model": "gpt-4o-mini"}],
    }
    other = {
        "id": "p-alt",
        "name": "Alt",
        "binding": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "sk-alt",
        "models": [{"id": "m-alt", "name": "Alt Model", "model": "anthropic/claude-sonnet-4"}],
    }
    llm = {
        "active_profile_id": "p-default",
        "active_model_id": "m-default",
        "profiles": [default, other],
    }
    return {"version": 1, "services": {"llm": llm}}


@dataclass
class Turn:
    """A finished turn as the page saw it."""

    id: str
    session_id: str
    #: Everything the page received from the request to ``done``.
    frames: list[Frame]

    @property
    def ending(self) -> dict[str, Any]:
        return self.frames[-1]["metadata"]

    @property
    def question_id(self) -> int:
        return self.ending["user_message_id"]

    @property
    def answer_id(self) -> int:
        return self.ending["assistant_message_id"]


def _again(turn: Turn, overrides: dict[str, Any]) -> dict[str, Any]:
    # The page names the question when no answer was saved.
    shown = turn.ending.get("assistant_message_id") or turn.question_id
    return {
        "session_id": turn.session_id,
        "message_id": shown,
        "newest_seen_message_id": shown,
        "overrides": overrides,
    }


class RecordingTutor:
    """Answers "ok" and keeps what the turn handed over to it."""

    def __init__(self) -> None:
        self.contexts: list[UnifiedContext] = []

    async def __call__(self, context: UnifiedContext, stream: Any) -> None:
        self.contexts.append(context)
        await stream.content("ok", source="chat")


class Chat(PageServer):
    """The product's chat, or a scripted tutor in its place, and one page using it."""

    def __init__(
        self,
        store: SQLiteSessionStore,
        token: str,
        model: ModelServer,
        titles: ModelServer,
        tutor: Callable[[UnifiedContext, Any], Awaitable[None]] | None,
        capability: str = "chat",
    ) -> None:
        coordinator = MemoryCoordinator()
        options: dict[str, Any] = {"coordinator": coordinator, "owner_id": "worker"}
        runtime = (
            scripted_runtime(store, tutor, capability=capability, **options)
            if tutor
            else TurnRuntimeManager(store, **options)
        )
        super().__init__(store, runtime, coordinator, token)
        self.model = model
        self.titles = titles

    @property
    def page(self) -> Page:
        return self.pages[0] if self.pages else self.open_page()

    async def _reply(self, command: str, **fields: Any) -> list[Frame]:
        page = self.page
        start = len(page.frames)
        page.send(command, **fields)
        end = await page.until(lambda frame: frame["type"] in {"done", "protocol_error"}, start)
        return page.frames[start : page.frames.index(end, start) + 1]

    async def _turn(self, command: str, **fields: Any) -> Turn:
        frames = await self._reply(command, **fields)
        end = frames[-1]
        assert end["type"] == "done", end
        assert [f for f in frames if f["type"] == "error"] == []
        assert end["metadata"]["status"] == "completed"
        return Turn(end["turn_id"], end["session_id"], frames)

    async def ask(self, content: str = "Why?", **fields: Any) -> Turn:
        """Send a message and read its answer to the end."""
        return await self._turn(
            "start_turn", **{"content": content, "tools": [], "language": "en", **fields}
        )

    async def regenerate(self, turn: Turn, **overrides: Any) -> Turn:
        return await self._turn("regenerate", **_again(turn, overrides))

    async def regenerate_refusal(self, turn: Turn, **overrides: Any) -> Frame:
        """The refusal a page gets in place of a new answer."""
        # The title of the old answer can still arrive before the refusal.
        refusal = (await self._reply("regenerate", **_again(turn, overrides)))[-1]
        assert refusal["type"] == "protocol_error", refusal
        return refusal

    async def refusal(self, content: str = "Why?", **fields: Any) -> Frame:
        """The refusal a page gets in place of a turn."""
        [refusal] = await self._reply("start_turn", content=content, **fields)
        return refusal

    async def saved(self, session_id: str) -> dict[str, Any]:
        """The conversation as a page loads it."""
        saved = await self.store.get_session_with_messages(session_id)
        assert saved is not None
        return saved

    async def snapshot(self, turn: Turn) -> dict[str, Any]:
        """The request that is kept with the question of a turn."""
        rows = (await self.saved(turn.session_id))["messages"]
        [question] = [row for row in rows if row["id"] == turn.question_id]
        return question["metadata"]["request_snapshot"]
