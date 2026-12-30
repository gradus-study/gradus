# MIT-licensed project file (not derived from DeepTutor sources).
"""Pictures, files and quoted passages of a message, from the page to the model."""

from __future__ import annotations

import base64
from contextlib import closing
import sqlite3

import pytest

from deeptutor.services.path_service import get_path_service
from deeptutor.services.rag.attachment_store import get_attachment_store
from tests._support.chat import RecordingTutor
from tests.uploads import upload

pytestmark = pytest.mark.asyncio

PICTURE = "data:image/png;base64," + base64.b64encode(b"picture").decode()


def _pictures(request) -> list[str]:
    """The pictures of a model request, wherever in the conversation they are."""
    parts = [
        part
        for message in request["messages"]
        if isinstance(message.get("content"), list)
        for part in message["content"]
    ]
    return [part["image_url"]["url"] for part in parts if part["type"] == "image_url"]


async def test_the_model_still_sees_a_picture_of_an_earlier_message(chat) -> None:
    """The learner would otherwise be asked to send the picture again."""
    picture = upload("shot", "shot.png", "image/png", b"picture")
    first = await chat.ask("What is in this picture?", attachments=[picture])
    second = await chat.ask("And the top left corner?", session_id=first.session_id)

    assert [_pictures(request) for request in chat.model.requests] == [[PICTURE], [PICTURE]]
    # The picture is a file of the first message only.
    questions = (await chat.store.get_messages(second.session_id))[::2]
    assert [[file["id"] for file in q["attachments"]] for q in questions] == [
        [picture["upload_id"]],
        [],
    ]


@pytest.mark.parametrize("sent_again", [False, True])
async def test_a_tutor_is_given_a_picture_once_whether_or_not_it_is_sent_again(
    open_chat, sent_again
) -> None:
    tutor = RecordingTutor()
    chat = open_chat(tutor=tutor)
    picture = upload("shot", "shot.png", "image/png", b"picture")
    first = await chat.ask("Look", attachments=[picture])

    again = [{"type": "sent", "id": picture["upload_id"]}] if sent_again else []
    await chat.ask("Look again", session_id=first.session_id, attachments=again)

    [shown], [shown_again] = [context.attachments for context in tutor.contexts]
    assert f"/{first.session_id}/{picture['upload_id']}/shot.png" in shown.url
    assert shown_again.url == shown.url
    if not sent_again:
        assert shown_again.base64 == ""


async def test_a_quote_is_put_before_the_question_and_kept_with_it(chat) -> None:
    quote = "fork() returns twice:\nonce in each process."
    turn = await chat.ask("Why twice?", attachments=[{"type": "quote", "text": quote}])

    message = chat.model.requests[-1]["messages"][-1]["content"]
    assert "> fork() returns twice:\n> once in each process.\n" in message
    assert message.index("once in each process.") < message.index("\nWhy twice?")
    # A passage is not a document to be read out.
    assert "[Attached Documents]" not in chat.model.prompt
    question = (await chat.saved(turn.session_id))["messages"][0]
    assert question["content"] == "Why twice?"
    [kept] = question["attachments"]
    assert (kept["type"], kept["extracted_text"]) == ("quote", quote)


@pytest.mark.parametrize("mime_type", ["text/plain", "image/png"])
async def test_an_uploaded_file_is_kept_and_only_a_document_is_parsed(chat, mime_type) -> None:
    file = upload("notes", "notes.txt", mime_type, b"attachment body")
    turn = await chat.ask("Read this", attachments=[file])

    [attachment] = (await chat.store.get_messages(turn.session_id))[0]["attachments"]
    original = get_attachment_store().resolve_path(
        session_id=turn.session_id, attachment_id=attachment["id"], filename="notes.txt"
    )
    assert original is not None
    assert original.read_bytes() == b"attachment body"
    parses = get_path_service().get_parse_cache_root() / "chat_attachments.sqlite"
    if mime_type == "image/png":
        assert "parse_state" not in attachment
        assert not parses.exists()
        return
    with closing(sqlite3.connect(parses)) as database:
        rows = database.execute("SELECT session_id, attachment_id, state FROM attachment_parses")
        assert rows.fetchall() == [(turn.session_id, attachment["id"], "parsed")]
