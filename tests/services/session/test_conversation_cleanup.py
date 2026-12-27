"""One shared cleanup behind every chat-deletion entry point; turns abandon their cards."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.learning.storage import LearningStore
from deeptutor.services.session import get_session_store
from deeptutor.services.session.attachments import (
    get_attachment_store,
    resolve_attachment_original,
)
from deeptutor.services.session.conversation_cleanup import ConversationCleanup
from tests._support.lessons import Course, Pages

pytestmark = pytest.mark.asyncio


@pytest.fixture
def pages(explicit_account):
    return Pages(explicit_account.id)


async def conversation_with_records(session_id: str) -> None:
    """A conversation with a file, and with a scratch path that only it can see."""
    await get_session_store().create_session(session_id=session_id)
    await get_attachment_store().put(
        session_id=session_id, attachment_id="doc", filename="notes.txt", data=b"notes"
    )
    LearningStore().bind_session(f"scratch-{session_id}", session_id, owns_path=True)


async def through_the_application(session_id: str, _pages: Pages) -> bool:
    from deeptutor.app.container import ApplicationContainer

    return await ApplicationContainer.build().turns.delete_session(session_id)


async def through_the_sidebar(session_id: str, pages: Pages) -> bool:
    return (await pages.ok("DELETE", f"/sessions/{session_id}"))["deleted"]


async def through_the_recycle_bin(session_id: str, pages: Pages) -> bool:
    assert await get_session_store().soft_delete_session(session_id)
    return (await pages.ok("DELETE", f"/sessions/{session_id}/purge"))["purged"]


@pytest.mark.parametrize(
    "delete", [through_the_application, through_the_sidebar, through_the_recycle_bin]
)
async def test_every_way_to_delete_runs_the_full_cleanup(pages, delete):
    for session_id in ("deleted", "other"):
        await conversation_with_records(session_id)

    assert await delete("deleted", pages) is True

    assert await get_session_store().get_session("deleted") is None
    assert resolve_attachment_original("deleted", "doc", "notes.txt") is None
    assert not LearningStore().exists("scratch-deleted")
    assert resolve_attachment_original("other", "doc", "notes.txt").read_bytes() == b"notes"
    assert LearningStore().exists("scratch-other")


async def test_abandoning_cards_of_turns_ignores_missing_turn_ids(pages):
    courses = {}
    # A missing id is not the text "None" either.
    turn_ids = {"one": "t1", "two": "t2", "other-turn": "t3", "no-turn": "", "text": "None"}
    for card, turn_id in turn_ids.items():
        # A course has one open card at a time.
        courses[card] = await Course.create(pages, card, ["point"])
        courses[card].pose("s4", turn_id, card, "point")

    assert await ConversationCleanup.abandon_turn_cards("s4", [None]) == []
    assert [course.questions() for course in courses.values()] == [
        {card: "registered"} for card in courses
    ]
    abandoned = await ConversationCleanup.abandon_turn_cards("s4", [None, "", "t1", "t2"])
    assert sorted(abandoned) == ["one", "two"]
    assert [course.questions() for course in courses.values()] == [
        {"one": "abandoned"},
        {"two": "abandoned"},
        {"other-turn": "registered"},
        {"no-turn": "registered"},
        {"text": "registered"},
    ]


async def test_deleting_one_message_abandons_the_card_its_turn_posed(pages):
    store = get_session_store()
    await store.create_session(session_id="s5")
    courses, messages = {}, {}
    for card in ("deleted", "kept"):
        turn = await store.create_turn("s5")
        await get_attachment_store().put(
            session_id="s5", attachment_id=card, filename="notes.txt", data=b"notes"
        )
        messages[card] = await store.add_message(
            "s5",
            "user",
            card,
            attachments=[{"id": card, "filename": "notes.txt"}],
            metadata={"turn_id": turn["id"]},
        )
        courses[card] = await Course.create(pages, card, ["point"])
        courses[card].pose("s5", turn["id"], card, "point")
        await store.update_turn_status(turn["id"], "completed")

    await pages.ok("DELETE", f"/sessions/s5/messages/{messages['deleted']}")

    assert [row["content"] for row in await store.get_messages("s5")] == ["kept"]
    assert courses["deleted"].questions() == {"deleted": "abandoned"}
    assert courses["kept"].questions() == {"kept": "registered"}
    assert resolve_attachment_original("s5", "deleted", "notes.txt") is None
    assert resolve_attachment_original("s5", "kept", "notes.txt").read_bytes() == b"notes"
