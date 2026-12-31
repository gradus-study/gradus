# MIT-licensed project file (not derived from DeepTutor sources).
"""From uploaded files to the files of a conversation, on real turns."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.access.account import account_context
from deeptutor.app.service import TurnApplicationService
from deeptutor.services.rag import attachment_parse_status
from deeptutor.services.rag.unsent_uploads import UnsentUploads
from deeptutor.services.session import message_files
from deeptutor.services.session.message_files import AttachmentsTooLarge, AttachmentUnavailable
from deeptutor.services.session.protocol import ActiveTurnConflict
from tests.services.session.test_tm_turn_attachments import (  # noqa: F401 - fixtures
    Lesson,
    ages,
    env,
    lesson,
    real_history,
    sent,
)
from tests.uploads import as_sent, name_of, upload, upload_id


def unsent(name: str) -> bool:
    return UnsentUploads.of_account().get(upload_id(name)) is not None


def photo(name: str) -> dict[str, Any]:
    return as_sent(sent(f"{name}.png"))


async def start(lesson: Lesson, *files: dict[str, Any], **extra: Any) -> dict[str, Any]:  # noqa: F811
    """One turn from its wire form to its end."""
    payload = lesson.turns.payload(extra.pop("session_id", lesson.sid), "看图", **extra)
    payload["attachments"] = list(files)
    session, turn = await lesson.turns.runtime.start_turn(payload)
    lesson.sid = session["id"]
    await lesson.turns.drain(turn["id"])
    return turn


async def turn_count(lesson: Lesson) -> int:  # noqa: F811
    def count() -> int:
        with lesson.turns.store._connect() as db:
            return db.execute("SELECT COUNT(*) FROM turns").fetchone()[0]

    return await asyncio.to_thread(count)


@pytest.mark.asyncio
async def test_a_file_moves_from_the_uploads_into_the_conversation(lesson: Lesson) -> None:  # noqa: F811
    await start(lesson, photo("photo"), {"type": "quote", "text": " 这一段 "})
    assert not unsent("photo")
    quote, picture = (await lesson.messages())[0]["attachments"]
    assert (picture["type"], name_of(picture["id"])) == ("image", "photo")
    assert picture["url"].split("?")[0].endswith(f"/{lesson.sid}/{upload_id('photo')}/photo.png")
    assert lesson.files.resolve_path(
        session_id=lesson.sid, attachment_id=picture["id"], filename="photo.png"
    )
    assert (quote["type"], quote["extracted_text"]) == ("quote", "这一段")


@pytest.mark.asyncio
async def test_a_regenerated_answer_still_sees_the_quoted_passage(
    lesson: Lesson,  # noqa: F811
    real_history: None,  # noqa: F811
) -> None:
    turn = await start(lesson, {"type": "quote", "text": "这一段"})
    _session, again = await lesson.turns.runtime.regenerate_last_turn(lesson.sid)
    await lesson.turns.drain(again["id"])
    for turn_id in (turn["id"], again["id"]):
        assert "这一段" in lesson.body(turn_id)["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_used_starts_nothing(lesson: Lesson) -> None:  # noqa: F811
    await start(lesson, photo("used"))
    turns, messages = await turn_count(lesson), await lesson.messages()
    with account_context((await other_account()).id):
        foreign = upload("foreign", "f.png", "image/png", b"x")
    used = {"type": "upload", "upload_id": upload_id("used")}
    unknown = {"type": "upload", "upload_id": "0" * 32}
    elsewhere = {"type": "sent", "id": "elsewhere"}
    with pytest.raises(AttachmentUnavailable) as refused:
        await start(lesson, photo("good"), used, unknown, foreign, elsewhere)
    assert refused.value.items == [used, unknown, foreign, elsewhere]
    assert unsent("good")
    assert await turn_count(lesson) == turns
    assert await lesson.messages() == messages


async def other_account() -> Any:
    from deeptutor.multi_user import identity

    def add() -> None:
        users = identity.load_users()
        users["other"] = {
            "id": "other",
            "hash": "unused",
            "role": "user",
            "created_at": identity.utc_now(),
            "disabled": False,
            "avatar": "",
        }
        identity._write_users(users)

    await asyncio.to_thread(add)
    return SimpleNamespace(id="other")


@pytest.mark.asyncio
async def test_the_new_files_of_a_message_have_a_common_limit(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    size = len(b"12345")
    files = [upload(name, f"{name}.txt", "text/plain", b"12345") for name in ("one", "two")]
    monkeypatch.setattr(message_files, "MAX_MESSAGE_BYTES", 2 * size - 1)
    with pytest.raises(AttachmentsTooLarge):
        await start(lesson, *files)
    assert unsent("one") and unsent("two")
    monkeypatch.setattr(message_files, "MAX_MESSAGE_BYTES", 2 * size)
    await start(lesson, *files)


@pytest.mark.parametrize("when", ["before admission", "after admission"])
@pytest.mark.asyncio
async def test_a_message_refused_for_another_reason_keeps_its_files(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    async def busy(*_args: Any, **_kwargs: Any) -> None:
        raise ActiveTurnConflict("busy")

    file = photo("photo")
    where = {
        "before admission": (lesson.turns.store, "create_turn"),
        "after admission": (lesson.turns.runtime, "_course_context"),
    }
    with monkeypatch.context() as patch:
        patch.setattr(*where[when], busy)
        if lesson.turns.runtime.coordinator is not None:
            patch.setattr(
                lesson.turns.store,
                "begin_turn",
                busy if when == "before admission" else lesson.turns.store.begin_turn,
            )
        with pytest.raises(ActiveTurnConflict):
            await start(lesson, file)
    assert unsent("photo")
    await start(lesson, file)
    assert not unsent("photo")


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_given_back_does_not_block_the_conversation(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fails(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("stopped")

    def broken(*_args: Any) -> None:
        raise OSError("the lock could not be taken")

    await start(lesson)
    file = photo("photo")
    with monkeypatch.context() as patch:
        patch.setattr(lesson.turns.runtime, "_course_context", fails)
        patch.setattr(UnsentUploads, "give_back", broken)
        with pytest.raises(RuntimeError, match="stopped"):
            await start(lesson, file)
    turn = await start(lesson, file)
    assert ages(lesson.checked(turn["id"])) == [("photo", 0)]


@pytest.mark.asyncio
async def test_two_messages_cannot_have_the_same_file(lesson: Lesson) -> None:  # noqa: F811
    file = photo("photo")
    results = await asyncio.gather(
        *(start(lesson, file, session_id=None) for _ in range(2)), return_exceptions=True
    )
    [refused] = [r for r in results if isinstance(r, BaseException)]
    assert isinstance(refused, AttachmentUnavailable)
    assert refused.items == [file]
    assert await turn_count(lesson) == 1  # The refused one left no turn.


@pytest.mark.asyncio
async def test_an_edit_may_name_the_upload_of_the_message_it_replaces(
    lesson: Lesson,  # noqa: F811
) -> None:
    """The page lost its connection and does not know that the message was saved."""
    file = photo("photo")
    await start(lesson, file)
    question = (await lesson.messages())[0]
    turn = await start(lesson, file, edited_message_id=question["id"], newest_seen_message_id=10**9)
    assert ages(lesson.body(turn["id"])) == [("photo", 0)]


@pytest.mark.asyncio
async def test_a_file_of_a_turn_that_saved_no_message_can_be_sent_again(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stops(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("stopped")

    file = photo("photo")
    with monkeypatch.context() as patch:
        patch.setattr(lesson.turns.runtime, "_read_new_files", stops)
        await start(lesson, file)
    assert not unsent("photo")
    assert [m for m in await lesson.messages() if m["role"] == "user"] == []
    turn = await start(lesson, file)
    assert ages(lesson.body(turn["id"])) == [("photo", 0)]


def submissions(lesson: Lesson) -> TurnApplicationService:  # noqa: F811
    """What the page talks to; it keeps the submission IDs."""
    runtime = lesson.turns.runtime
    return TurnApplicationService(
        SimpleNamespace(get=lambda: lesson.turns.store),
        SimpleNamespace(get=lambda _store: runtime),
        runtime.coordinator,
    )


@pytest.mark.asyncio
async def test_the_same_submission_yields_the_same_turn(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = submissions(lesson)
    payload = lesson.turns.payload(None, "看图")
    payload["attachments"] = [photo("photo")]
    session, turn = await service.start_turn(payload)
    await lesson.turns.drain(turn["id"])
    assert (await service.start_turn(payload))[1]["id"] == turn["id"]

    # A failed turn runs again on the saved message, whose files are used up as uploads.
    await asyncio.to_thread(mark_failed, lesson, turn["id"])
    _session, again = await service.start_turn(payload)
    assert again["id"] != turn["id"]
    await lesson.turns.drain(again["id"])
    assert ages(lesson.body(again["id"])) == [("photo", 0)]
    lesson.sid = session["id"]
    assert len([m for m in await lesson.messages() if m["role"] == "user"]) == 1


def mark_failed(lesson: Lesson, turn_id: str) -> None:  # noqa: F811
    with lesson.turns.store._connect() as db:
        db.execute("UPDATE turns SET status='failed' WHERE id=?", (turn_id,))


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["predecessor", "other-message", "other-session"])
async def test_recovered_edit_reuses_only_its_verified_predecessors_upload(
    lesson: Lesson, owner: str,  # noqa: F811
) -> None:
    service = submissions(lesson)
    file = photo("recovery-file")
    payload = lesson.turns.payload(None, "A", client_submission_id="A")
    payload["attachments"] = [file] if owner == "predecessor" else []
    session, original = await service.start_turn(payload)
    await lesson.turns.drain(original["id"])
    lesson.sid = session["id"]
    if owner != "predecessor":
        elsewhere = lesson.turns.payload(
            None if owner == "other-session" else lesson.sid, "other", client_submission_id="X",
        )
        elsewhere["attachments"] = [file]
        _, turn = await service.start_turn(elsewhere)
        await lesson.turns.drain(turn["id"])
    before = await lesson.messages()
    recovery = lesson.turns.payload(lesson.sid, "B", client_submission_id="C")
    recovery.update(attachments=[file], edited_message_id=before[0]["id"])
    if owner != "predecessor":
        with pytest.raises(AttachmentUnavailable) as refused:
            await service.replace_submission(
                "B", recovery, start=True, intent="retry", predecessor_id="A",
            )
        assert refused.value.items == [file]
        assert await lesson.messages() == before
        return
    receipt = await service.replace_submission(
        "B", recovery, start=True, intent="retry", predecessor_id="A",
    )
    await lesson.turns.drain(receipt["turn"]["id"])
    after = await lesson.messages()
    assert after[:len(before)] == before
    assert [name_of(item["id"]) for item in after[-2]["attachments"]] == ["recovery-file"]
    assert ages(lesson.body(receipt["turn"]["id"])) == [("recovery-file", 0)]
    replay = await service.replace_submission(
        "B", recovery, start=True, intent="retry", predecessor_id="A",
    )
    assert replay["status"] == "adopted"
    assert replay["turn"]["id"] == receipt["turn"]["id"]
    assert await lesson.messages() == after


async def edit_that_stops(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    file: dict[str, Any],
    cancel: bool = False,
) -> dict[str, Any]:
    """Edit the first question; the turn ends in ``where``, after the new question was saved."""
    reached = asyncio.Event()

    async def stops(*_args: Any, **_kwargs: Any) -> None:
        reached.set()
        if cancel:
            await asyncio.Event().wait()
        raise RuntimeError("stopped")

    question = (await lesson.messages())[0]
    payload = lesson.turns.payload(
        lesson.sid,
        "换个问法",
        edited_message_id=question["id"],
        newest_seen_message_id=10**9,
        client_submission_id="edit-1",
    )
    payload["attachments"] = [file]
    runtime = lesson.turns.runtime
    with monkeypatch.context() as patch:
        patch.setattr(runtime, where, stops)
        if where == "_course_context":
            with pytest.raises(RuntimeError, match="stopped"):
                await submissions(lesson).start_turn(payload)
            return payload
        _session, turn = await submissions(lesson).start_turn(payload)
        await asyncio.wait_for(reached.wait(), 10)
        if cancel:
            assert await runtime.cancel_turn(turn["id"])
        await lesson.turns.drain(turn["id"])
    return payload


@pytest.mark.parametrize("where", ["_read_new_files", "_course_context"])
@pytest.mark.asyncio
async def test_an_interrupted_edit_keeps_its_files_when_it_is_sent_again(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    await start(lesson)
    payload = await edit_that_stops(lesson, monkeypatch, where, photo("photo"))
    [saved] = [m for m in await lesson.messages() if m["content"] == "换个问法"]
    assert [name_of(item["id"]) for item in saved["attachments"]] == ["photo"]
    _session, turn = await submissions(lesson).start_turn(payload)
    await lesson.turns.drain(turn["id"])
    assert ages(lesson.checked(turn["id"])) == [("photo", 0)]


@pytest.mark.asyncio
async def test_a_stopped_edit_keeps_its_files_when_it_is_answered_again(
    lesson: Lesson,  # noqa: F811
    real_history: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await start(lesson)
    document = as_sent(sent("notes.txt", mime_type="text/plain"))
    await edit_that_stops(lesson, monkeypatch, "_read_new_files", document, cancel=True)
    _session, turn = await lesson.turns.runtime.regenerate_last_turn(lesson.sid)
    await lesson.turns.drain(turn["id"])
    assert ages(lesson.checked(turn["id"])) == [("notes", 0)]
    # It was never read in the stopped turn.
    assert attachment_parse_status(lesson.sid, upload_id("notes")) is not None


def test_a_record_of_an_older_version_gets_what_it_lacks() -> None:
    from deeptutor.services.session.message_files import saved_records

    url = "/files/attachments/s1/old-id/a.png"
    records = saved_records({"attachments": [{"filename": "a.pdf"}, {"url": url}, None]})
    assert records == [
        {"type": "file", "id": "", "url": "", "filename": "a.pdf", "mime_type": ""},
        {"type": "file", "id": "old-id", "url": url, "filename": "", "mime_type": ""},
    ]


@pytest.mark.asyncio
async def test_an_old_record_without_an_id_does_not_stop_a_regeneration(
    lesson: Lesson,  # noqa: F811
    real_history: None,  # noqa: F811
) -> None:
    await start(lesson)

    def damage() -> None:
        with lesson.turns.store._connect() as db:
            db.execute(
                "UPDATE messages SET attachments_json=? WHERE role='user'",
                ('[{"type": "file", "filename": "a.pdf"}]',),
            )

    await asyncio.to_thread(damage)
    _session, turn = await lesson.turns.runtime.regenerate_last_turn(lesson.sid)
    await lesson.turns.drain(turn["id"])
    assert (await lesson.turns.store.get_turn(turn["id"]))["status"] == "completed"
