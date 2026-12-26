"""Side chats opened next to a conversation: what they read and where they are filed."""

from __future__ import annotations

import pytest

from deeptutor.services.session.model_history import SOURCE_MESSAGE_METADATA_KEY
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from tests.services.session.runtime_test_helpers import new_store, read_turn, scripted_runtime

pytestmark = pytest.mark.usefixtures("turns_offline")


class _SideChat:
    """A side chat whose tutor records the context of every turn."""

    def __init__(self, store: SQLiteSessionStore) -> None:
        self.store = store
        self.contexts: list = []
        self.runtime = scripted_runtime(store, self._answer)

    async def _answer(self, context, stream) -> None:
        self.contexts.append(context)
        await stream.content("Because it returns twice.", source="chat")

    async def ask(
        self, content: str, about: dict, *, thread: str | None = None, language: str = "en"
    ) -> str:
        """Ask one question about ``about`` and wait for its answer; the thread's id."""
        session, turn = await self.runtime.start_turn(
            {
                "type": "start_turn",
                "session_id": thread,
                "capability": "chat",
                "content": content,
                "tools": [],
                "knowledge_bases": [],
                "attachments": [],
                "language": language,
                "config": {"selection_tutor_context": about},
            }
        )
        await read_turn(self.runtime, turn["id"])
        return session["id"]

    async def preferences(self, thread: str) -> dict:
        session = await self.store.get_session(thread)
        assert session is not None
        return session["preferences"]

    async def answer_source(self, thread: str) -> dict:
        """The message the newest answer of the thread names as its source."""
        return (await self.store.get_messages(thread))[-1]["metadata"][SOURCE_MESSAGE_METADATA_KEY]


@pytest.mark.asyncio
@pytest.mark.filterwarnings("ignore:Runtime turn options in config:DeprecationWarning")
async def test_the_tutor_reads_the_stored_message_not_the_clients_copy(tmp_path) -> None:
    """Selected text must survive public config validation into turn execution."""
    store = new_store(tmp_path / "selection-tutor.db")
    chat = _SideChat(store)
    parent = (await store.ensure_session(None))["id"]
    source_text = "系统会把代码和静态数据加载进内存。"
    source = await store.add_message(parent, "assistant", source_text)

    await chat.ask(
        "内存不会爆炸吗？",
        {
            "selected_text": "把代码和静态数据加载进内存",
            "parent_session_id": parent,
            "source_message_id": source,
            "source_message_text": "untrusted client fallback",
        },
        language="zh",
    )

    context = chat.contexts[0]
    resolved = context.metadata["side_chat_context"]
    assert resolved["selected_text"] == "把代码和静态数据加载进内存"
    assert resolved["source_message_text"] == source_text
    assert source_text in context.sidebar_context
    assert "untrusted client fallback" not in context.sidebar_context


class _ParentStillWritten(SQLiteSessionStore):
    """The parent conversation gets one more message right after the side chat is admitted."""

    parent = ""

    async def create_turn(self, *args, **kwargs):
        turn = await super().create_turn(*args, **kwargs)
        await self.add_message(self.parent, "assistant", "Written after admission.")
        return turn


@pytest.mark.asyncio
@pytest.mark.filterwarnings("ignore:Runtime turn options in config:DeprecationWarning")
async def test_side_chat_starts_from_the_parent_alone(tmp_path) -> None:
    store = new_store(tmp_path / "side-chat.db")
    chat = _SideChat(store)
    parent = (await store.ensure_session(None))["id"]
    await store.add_message(parent, "user", "Explain fork()")
    leaf = await store.add_message(parent, "assistant", "It returns twice.")

    thread = await chat.ask(
        "Why twice?",
        {"scope": "conversation", "parent_session_id": parent, "source_message_id": leaf},
    )

    preferences = await chat.preferences(thread)
    assert preferences["parent_session_id"] == parent
    assert preferences["session_kind"] == "selection_tutor"
    assert preferences["tutor_scope"] == "conversation"
    # The branch tip is a reading bound, not the message this thread was
    # opened from; without an explicit quote there is nothing to attribute.
    assert "tutor_source_message_id" not in preferences
    assert "Tutor:\nIt returns twice." in chat.contexts[0].sidebar_context


@pytest.mark.asyncio
@pytest.mark.filterwarnings("ignore:Runtime turn options in config:DeprecationWarning")
async def test_side_chat_reads_its_parent_when_the_turn_runs(tmp_path) -> None:
    """The transcript is resolved again when the turn runs, never queued with it."""
    store = new_store(tmp_path / "side-chat.db", _ParentStillWritten)
    chat = _SideChat(store)
    store.parent = (await store.ensure_session(None))["id"]
    await store.add_message(store.parent, "user", "Explain fork()")

    await chat.ask("Why twice?", {"scope": "conversation", "parent_session_id": store.parent})

    assert "Tutor:\nWritten after admission." in chat.contexts[0].sidebar_context


@pytest.mark.asyncio
@pytest.mark.filterwarnings("ignore:Runtime turn options in config:DeprecationWarning")
async def test_side_chat_records_the_quoted_message(tmp_path) -> None:
    """A quoted passage names the message it came from, even for a side chat
    about the whole conversation (the branch tip is a different id)."""
    store = new_store(tmp_path / "quoted-message.db")
    chat = _SideChat(store)
    parent = (await store.ensure_session(None))["id"]
    await store.add_message(parent, "user", "Explain fork()")
    quoted = await store.add_message(parent, "assistant", "It returns twice.")
    leaf = await store.add_message(parent, "user", "So why does the child skip it?")

    thread = await chat.ask(
        "Why twice?",
        {
            "scope": "conversation",
            "parent_session_id": parent,
            "source_message_id": leaf,
            "quoted_message_id": quoted,
        },
    )

    preferences = await chat.preferences(thread)
    assert preferences["tutor_source_message_id"] == quoted
    assert preferences["tutor_scope"] == "conversation"
    assert await chat.answer_source(thread) == {"message_id": quoted, "role": "assistant"}


@pytest.mark.asyncio
@pytest.mark.filterwarnings("ignore:Runtime turn options in config:DeprecationWarning")
@pytest.mark.parametrize("second_turn", ["omits the quote", "quotes another", "sends null"])
async def test_the_next_turn_keeps_moves_or_clears_the_quoted_message(
    tmp_path, second_turn: str
) -> None:
    """The client restates the quote each turn; a turn that does not must not
    erase the attribution an earlier one recorded."""
    store = new_store(tmp_path / "quoted.db")
    chat = _SideChat(store)
    parent = (await store.ensure_session(None))["id"]
    first = await store.add_message(parent, "assistant", "It returns twice.")
    second = await store.add_message(parent, "user", "And in the child?")
    leaf = await store.add_message(parent, "assistant", "It skips the parent path.")
    about = {"scope": "conversation", "parent_session_id": parent, "source_message_id": leaf}
    thread = await chat.ask("Why twice?", {**about, "quoted_message_id": first})
    assert (await chat.preferences(thread))["tutor_source_message_id"] == first

    restated = {
        "omits the quote": {},
        "quotes another": {"quoted_message_id": second},
        "sends null": {"quoted_message_id": None},
    }[second_turn]
    await chat.ask("Show me the child path.", {**about, **restated}, thread=thread)

    preferences = await chat.preferences(thread)
    expected = {"omits the quote": first, "quotes another": second, "sends null": ""}[second_turn]
    assert preferences["tutor_source_message_id"] == expected
    # A deliberate detach must not be undone by the legacy-thread backfill.
    assert preferences.get("tutor_source_backfill_attempted", False) is (
        second_turn == "sends null"
    )
    if second_turn == "quotes another":
        assert await chat.answer_source(thread) == {"message_id": second, "role": "user"}


@pytest.mark.asyncio
@pytest.mark.filterwarnings("ignore:Runtime turn options in config:DeprecationWarning")
async def test_a_quoted_message_outside_the_parent_is_treated_as_a_detach(tmp_path) -> None:
    store = new_store(tmp_path / "quoted-invalid.db")
    chat = _SideChat(store)
    parent = (await store.ensure_session(None))["id"]
    await store.add_message(parent, "assistant", "It returns twice.")

    thread = await chat.ask(
        "Why twice?",
        {"scope": "conversation", "parent_session_id": parent, "quoted_message_id": 999},
    )

    preferences = await chat.preferences(thread)
    assert preferences["tutor_source_message_id"] == ""
    assert preferences["tutor_source_backfill_attempted"] is True
