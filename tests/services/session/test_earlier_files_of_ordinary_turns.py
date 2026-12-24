# MIT-licensed project file (not derived from DeepTutor sources).
"""Outside learning mode a turn reads earlier files only from its own branch.

Real session store, turn executor, attachment store and parser; the orchestrator records what the
model would be given.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from deeptutor.api.routers import sessions
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.services.rag import attachment_parse_status, refresh_attachment_parse
from tests._support.pdf_fixtures import PDFBuilder
from tests.services.session.test_tm_turn_attachments import (
    env as env,
)
from tests.services.session.test_tm_turn_attachments import (
    sent,
)
from tests.services.test_ocr_attachment_provider import FakeGradusOcr, provider
from tests.services.test_ocr_attachment_provider import pdf as blank_pdf
from tests.uploads import upload_id

pytestmark = pytest.mark.asyncio

#: One prompt lists the files of the chat, the other carries their text.
CONFIG = {"chat": {}, "deep_research": {"config": {"mode": "report", "depth": "quick"}}}
MODES = pytest.mark.parametrize("capability", list(CONFIG))


def paper(name: str) -> dict[str, Any]:
    """A readable one-page file whose text holds its own name."""
    builder = PDFBuilder()
    builder.add_page().text((72, 72), f"The {name} worksheet explains resonance in enough words")
    return sent(f"{name}.pdf", builder.to_bytes(), "application/pdf")


class Talk:
    def __init__(self, env: Any, capability: str) -> None:
        self.env, self.capability = env, capability
        self.sid: str | None = None

    async def send(self, text: str, files: Any = (), **extra: Any) -> Any:
        extra = {
            "capability": self.capability,
            "workspace_mode": "",
            **CONFIG[self.capability],
            **extra,
        }
        result = await self.env.turns.send(self.sid, text, attachments=list(files), **extra)
        self.sid = result.session_id
        return result

    async def prompt(self, text: str, files: Any = (), **extra: Any) -> str:
        """Everything about files that the model is given or can open."""
        result = await self.send(text, files, **extra)
        assert not [e.content for e in result.events if e.type.value == "error"]
        return shown(result.context)

    async def edit(self, message: dict[str, Any], text: str, files: Any = ()) -> str:
        return await self.prompt(
            text,
            files,
            parent_message_id=message["parent_message_id"],
            edited_message_id=message["id"],
            newest_seen_message_id=10**9,
        )

    async def questions(self) -> list[dict[str, Any]]:
        return [m for m in await self.messages() if m["role"] == "user"]

    async def messages(self) -> list[dict[str, Any]]:
        return await self.env.turns.store.get_messages(self.sid)


def shown(context: Any) -> str:
    sources = context.metadata.get("source_index") or {}
    pictures = [item.filename for item in context.attachments]
    return "\n".join([context.user_message, context.source_manifest, str(sources), str(pictures)])


@pytest.fixture
def talk(env: Any, capability: str, monkeypatch: pytest.MonkeyPatch) -> Talk:  # noqa: F811
    contexts = env.turns.contexts

    class Orchestrator:
        async def handle(self, context: Any) -> Any:
            contexts[context.runtime.turn_id] = context
            yield StreamEvent(type=StreamEventType.CONTENT, source="chat", content="已回答")
            yield StreamEvent(type=StreamEventType.DONE, source="chat")

    monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", Orchestrator)
    monkeypatch.setattr(sessions, "get_sqlite_session_store", lambda: env.turns.store)
    monkeypatch.setattr(sessions, "get_attachment_store", lambda: env.files)
    return Talk(env, capability)


@MODES
async def test_the_files_of_a_replaced_question_are_not_read(talk: Talk) -> None:
    await talk.prompt("第一问", [paper("kept")])
    await talk.prompt("第二问", [paper("old"), sent("oldpicture.png")])
    edited = await talk.edit((await talk.questions())[1], "改过的第二问", [paper("new")])
    assert "kept" in edited and "new" in edited
    assert "old" not in edited
    later = await talk.prompt("继续", parent_message_id=(await talk.messages())[-1]["id"])
    assert "kept" in later and "new" in later
    assert "old" not in later

    # Back on the first version its own file is read again, and the newer one is not.
    old_answer = (await talk.messages())[3]
    back = await talk.prompt("回到旧分支", parent_message_id=old_answer["id"])
    assert "kept" in back and "old" in back
    assert "new" not in back


@MODES
async def test_the_first_question_can_be_replaced_too(talk: Talk) -> None:
    await talk.prompt("第一问", [paper("old"), sent("oldpicture.png")])
    edited = await talk.edit((await talk.questions())[0], "改过的第一问", [paper("new")])
    assert "new" in edited
    assert "old" not in edited
    # A caller that names no parent continues the newest version.
    later = await talk.prompt("继续")
    assert "new" in later
    assert "old" not in later


@MODES
async def test_regenerating_reads_the_files_of_that_branch(talk: Talk) -> None:
    await talk.prompt("第一问", [paper("old")])
    await talk.edit((await talk.questions())[0], "改过的第一问", [paper("new")])
    _session, again = await talk.env.turns.runtime.regenerate_last_turn(
        talk.sid, overrides=CONFIG[talk.capability]
    )
    await talk.env.turns.drain(again["id"])
    prompt = shown(talk.env.turns.contexts[again["id"]])
    assert "new" in prompt
    assert "old" not in prompt


@MODES
async def test_a_message_deleted_during_recognition_leaves_nothing_behind(
    talk: Talk, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    transport = FakeGradusOcr()
    transport.gate.clear()
    ocr = provider(tmp_path / "ocr", transport)
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: ocr)
    monkeypatch.setenv("DEEPTUTOR_ATTACHMENT_PARSE_WAIT_S", "0.05")
    await talk.prompt("第一问")
    scan = sent("deletedscan.pdf", blank_pdf(1), "application/pdf")
    assert "仍在解析" in await talk.prompt("第二问", [scan])
    question = (await talk.questions())[1]
    await sessions.delete_turn_by_message(talk.sid, question["id"])
    during = await talk.prompt("继续")
    assert "deletedscan" not in during
    assert "仍在解析" not in during

    # The recognition ends after the deletion and its pages are stored all the same.
    transport.gate.set()
    async with asyncio.timeout(20):
        while (await refresh_attachment_parse(talk.sid, upload_id("deletedscan")))["state"] != "parsed":
            await asyncio.sleep(0.02)
    assert attachment_parse_status(talk.sid, upload_id("deletedscan"))["state"] == "parsed"
    after = await talk.prompt("再继续")
    assert "deletedscan" not in after
    assert "resonance" not in after


@MODES
async def test_an_unknown_branch_is_an_error_and_not_a_chat_without_files(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    await talk.prompt("第一问", [paper("kept")])
    messages = await talk.messages()

    async def gone(*_args: Any) -> int:
        return 10**6

    monkeypatch.setattr("deeptutor.services.session.turn_changes.newest_descendant", gone)
    result = await talk.send("继续", parent_message_id=messages[-1]["id"])
    assert [e for e in result.events if e.type.value == "error"]
    assert result.context is None
