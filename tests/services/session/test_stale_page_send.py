# MIT-licensed project file (not derived from DeepTutor sources).
"""A conversation open in two pages: only an explicit edit or regenerate discards turns.

Every send is parsed as the browser command and admitted by the application
service, the same two steps ``/ws`` takes.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
import uuid

from fastapi import FastAPI
import httpx
from pydantic import TypeAdapter
import pytest
import pytest_asyncio

from deeptutor.api.contracts.turn_protocol import PROTOCOL_VERSION, ClientCommand
from deeptutor.api.routers import sessions
from deeptutor.app.service import TurnApplicationService
from deeptutor.core.stream import StreamEventType
from deeptutor.learning.models import KnowledgePoint, LearningModule
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.runtime.coordination import MemoryCoordinator
from deeptutor.services.session.protocol import ConversationChanged
from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes
from tests.acceptance.learning_data.conftest import course_env as course_env
from tests.acceptance.learning_data.harness import bound_turn
from tests.learning.test_point_learning_record import point, request

pytestmark = pytest.mark.asyncio

_COMMANDS = TypeAdapter(ClientCommand)
TAUGHT = "taught"
UNTAUGHT = "untaught"


class Conversation:
    """Four taught turns, each with one knowledge point fully explained."""

    def __init__(self, env: Any, bound: dict[str, Any]) -> None:
        self.env = env
        self.sid = bound["session_id"]
        self.course_id = bound["course_id"]
        # One coordinator, as in production: it is how the service knows a turn is alive.
        coordinator = MemoryCoordinator()
        env.turns.runtime.coordinator = coordinator
        self.service = TurnApplicationService(
            SimpleNamespace(get=lambda: env.turns.store),
            SimpleNamespace(get=lambda _store: env.turns.runtime),
            coordinator,
        )
        self.store = LearningStore()
        self.app = self.store._application

    def command(self, content: str, **fields: Any) -> dict[str, Any]:
        if "edited_message_id" in fields:
            # Unless a test says otherwise, the page has seen every message.
            fields.setdefault("newest_seen_message_id", 10**9)
        wire = {
            **self.env.turns.payload(self.sid, content, **fields),
            "type": "start_turn",
            "protocol_version": PROTOCOL_VERSION,
        }
        payload = _COMMANDS.validate_python(wire).to_payload()
        return {k: v for k, v in payload.items() if k not in {"type", "protocol_version"}}

    async def start(self, content: str, **fields: Any) -> str:
        _, turn = await self.service.start_turn(self.command(content, **fields))
        return turn["id"]

    async def send(self, content: str, **fields: Any) -> str:
        turn_id = await self.start(content, **fields)
        await self.env.turns.drain(turn_id)
        return turn_id

    async def messages(self) -> list[dict[str, Any]]:
        return await self.env.turns.store.get_messages(self.sid)

    async def row(self, turn_id: str) -> dict[str, Any]:
        """The user message a turn saved."""
        return next(
            m
            for m in await self.messages()
            if m["role"] == "user" and m["metadata"].get("turn_id") == turn_id
        )

    def done(self, turn_id: str) -> dict[str, Any]:
        events = self.env.turns.events_for(turn_id)
        return next(e.metadata for e in events if e.type == StreamEventType.DONE)

    def states(self) -> list[str]:
        ids = [f"kp-{i}" for i in range(4)]
        found = LearningService(self.store).read_point_learning_states(self.course_id, ids)
        return [found[kp].state for kp in ids]


async def _provider_down() -> None:
    raise RuntimeError("provider down")


@pytest_asyncio.fixture
async def talk(course_env, monkeypatch) -> Conversation:
    store = course_env.turns.store

    class History:
        """The harness's builder returns no history; this one reads the branch it was given."""

        async def build(self, *, session_id, leaf_message_id=None, **_kwargs):
            rows = await store.get_messages_for_context(session_id, leaf_message_id=leaf_message_id)
            return SimpleNamespace(
                conversation_history=[{"role": m["role"], "content": m["content"]} for m in rows],
                conversation_summary="",
                context_text="",
                token_count=0,
                budget=0,
            )

    monkeypatch.setattr(
        "deeptutor.services.session.turns.context_assembler.TurnContextAssembler"
        "._create_context_builder",
        lambda self, *, tutoring=False: History(),
    )
    bound = await bound_turn(course_env)
    talk = Conversation(course_env, bound)
    path = talk.app.load(bound["path_id"])
    path.modules = [
        LearningModule(
            id="m",
            name="M",
            order=1,
            knowledge_points=[
                KnowledgePoint(id=f"kp-{i}", name=str(i), type="concept", module_id="m")
                for i in range(4)
            ],
        )
    ]
    path.current_module_id = "m"
    talk.app.save(path)
    turns = [bound["turn_id"]]
    for i in range(1, 4):
        turns.append((await course_env.turns.send(talk.sid, f"继续{i}")).turn_id)
    world = (talk.app, talk.app.get_course(talk.course_id), LearningService(talk.store))
    for i, turn_id in enumerate(turns):
        facts = [point(f"kp-{i}", coverage="complete")]
        talk.app._ingest_once(request(world, facts, turn=turn_id, session=talk.sid, admit=False))
    assert talk.states() == [TAUGHT] * 4
    return talk


async def test_send_from_an_unrefreshed_page_keeps_every_taught_point(talk: Conversation):
    before = await talk.messages()
    # The other page still ends at the first answer.
    turn_id = await talk.send("我在另一台设备上接着问", parent_message_id=before[1]["id"])

    assert talk.states() == [TAUGHT] * 4
    after = await talk.messages()
    assert [m["id"] for m in after[: len(before)]] == [m["id"] for m in before]
    assert (await talk.row(turn_id))["parent_message_id"] == before[-1]["id"]
    # The page compares this with the parent it named and reloads the middle turns.
    assert talk.done(turn_id)["parent_message_id"] == before[-1]["id"]
    path = await talk.env.turns.store.get_messages_for_context(talk.sid, after[-1]["id"])
    assert [m["id"] for m in path] == [m["id"] for m in after]


async def test_edit_discards_the_replaced_turn_and_everything_after_it(talk: Conversation):
    before = await talk.messages()
    turn_id = await talk.send(
        "改一下第二问", parent_message_id=before[1]["id"], edited_message_id=before[2]["id"]
    )

    assert talk.states() == [TAUGHT, UNTAUGHT, UNTAUGHT, UNTAUGHT]
    assert (await talk.row(turn_id))["parent_message_id"] == before[1]["id"]


async def test_edit_takes_its_parent_from_the_replaced_message(talk: Conversation):
    before = await talk.messages()
    turn_id = await talk.send(
        "改一下第三问", parent_message_id=before[-1]["id"], edited_message_id=before[4]["id"]
    )

    assert (await talk.row(turn_id))["parent_message_id"] == before[3]["id"]
    assert talk.states() == [TAUGHT, TAUGHT, UNTAUGHT, UNTAUGHT]


async def test_retry_of_the_last_turn_discards_only_that_turn(talk: Conversation):
    before = await talk.messages()
    turn_id = await talk.send(
        before[6]["content"],
        parent_message_id=before[6]["parent_message_id"],
        edited_message_id=before[6]["id"],
    )

    assert talk.states() == [TAUGHT, TAUGHT, TAUGHT, UNTAUGHT]
    assert (await talk.row(turn_id))["parent_message_id"] == before[5]["id"]


async def test_regenerate_discards_only_the_last_turn(talk: Conversation):
    before = await talk.messages()
    _, turn = await talk.service.regenerate_last_turn(talk.sid)
    await talk.env.turns.drain(turn["id"])

    assert talk.states() == [TAUGHT, TAUGHT, TAUGHT, UNTAUGHT]
    users = [m["id"] for m in await talk.messages() if m["role"] == "user"]
    assert users == [m["id"] for m in before if m["role"] == "user"]


async def test_send_from_an_older_version_stays_in_that_version(talk: Conversation):
    before = await talk.messages()
    await talk.send("改写第四问", edited_message_id=before[6]["id"])
    states = talk.states()
    count = len(await talk.messages())

    # The learner switches back to the first version, whose tip has no later turns.
    turn_id = await talk.send("在旧版本里继续", parent_message_id=before[7]["id"])

    assert (await talk.row(turn_id))["parent_message_id"] == before[7]["id"]
    assert talk.states() == states
    assert len(await talk.messages()) == count + 2


async def test_unrefreshed_page_in_an_older_version_follows_that_version_only(talk: Conversation):
    before = await talk.messages()
    await talk.send("改写第四问", edited_message_id=before[6]["id"])
    first = await talk.send("在旧版本里继续", parent_message_id=before[7]["id"])
    tip = talk.done(first)["assistant_message_id"]

    second = await talk.send("另一页还停在旧版本末尾", parent_message_id=before[7]["id"])

    assert (await talk.row(second))["parent_message_id"] == tip


async def test_send_while_the_other_page_is_generating_is_refused_and_can_be_resent(
    talk: Conversation,
):
    before = await talk.messages()
    talk.env.turns.gate = asyncio.Event()
    running = await talk.start("第一页正在生成", parent_message_id=before[-1]["id"])
    waiting = len(await talk.messages())
    ordinary = talk.command("第二页发送", parent_message_id=before[1]["id"])
    edit = talk.command("第二页编辑", edited_message_id=before[2]["id"])

    for payload in (ordinary, edit):
        with pytest.raises(RuntimeError, match="already has an active"):
            await talk.service.start_turn(payload)
    assert talk.states() == [TAUGHT] * 4
    contents = [m["content"] for m in await talk.messages()]
    assert "第二页发送" not in contents and "第二页编辑" not in contents
    assert len(contents) - waiting <= 1, "only the running turn may still be writing its question"

    talk.env.turns.gate.set()
    await talk.env.turns.drain(running)
    # The page keeps the refused message and resends the same request.
    _, turn = await talk.service.start_turn(ordinary)
    await talk.env.turns.drain(turn["id"])
    answer = talk.done(running)["assistant_message_id"]
    assert (await talk.row(turn["id"]))["parent_message_id"] == answer
    assert talk.states() == [TAUGHT] * 4


async def test_rewording_an_unsent_message_continues_after_the_newest_turn(talk: Conversation):
    before = await talk.messages()
    receipt = await talk.service.replace_submission(
        f"never-arrived-{uuid.uuid4().hex}",
        talk.command("没发出去的话，改了再发", parent_message_id=before[1]["id"]),
        start=True,
    )
    await talk.env.turns.drain(receipt["turn"]["id"])

    assert (await talk.row(receipt["turn"]["id"]))["parent_message_id"] == before[-1]["id"]
    assert talk.states() == [TAUGHT] * 4


async def test_rewording_a_message_that_did_arrive_replaces_it(talk: Conversation):
    before = await talk.messages()
    original = talk.command("页面以为没发出去", parent_message_id=before[-1]["id"])
    _, turn = await talk.service.start_turn(original)
    await talk.env.turns.drain(turn["id"])
    saved = await talk.row(turn["id"])

    receipt = await talk.service.replace_submission(
        original["client_submission_id"],
        talk.command("改了再发", parent_message_id=before[1]["id"]),
        start=True,
    )
    await talk.env.turns.drain(receipt["turn"]["id"])

    replaced = await talk.row(receipt["turn"]["id"])
    assert replaced["parent_message_id"] == saved["parent_message_id"] == before[-1]["id"]
    context = talk.env.turns.contexts[receipt["turn"]["id"]]
    assert context.metadata["tm_abandoned_refs"]["turn_ids"] == [turn["id"]]
    assert talk.states() == [TAUGHT] * 4


async def test_rewording_a_message_that_did_arrive_keeps_the_turns_sent_after_it(
    talk: Conversation,
):
    before = await talk.messages()
    original = talk.command("页面以为没发出去", parent_message_id=before[-1]["id"])
    _, turn = await talk.service.start_turn(original)
    await talk.env.turns.drain(turn["id"])
    later = await talk.send(
        "另一页接着问", parent_message_id=talk.done(turn["id"])["assistant_message_id"]
    )

    receipt = await talk.service.replace_submission(
        original["client_submission_id"],
        talk.command("改了再发", parent_message_id=before[-1]["id"]),
        start=True,
    )
    reworded = receipt["turn"]["id"]
    await talk.env.turns.drain(reworded)

    assert not talk.env.turns.contexts[reworded].metadata.get("tm_abandoned_refs")
    answer = talk.done(later)["assistant_message_id"]
    assert (await talk.row(reworded))["parent_message_id"] == answer
    assert talk.done(reworded)["parent_message_id"] == answer


async def assert_continues_after(talk: Conversation, turn_id: str, newest: int) -> None:
    """The turn hangs below ``newest``, reports it, and the tutor sees what came before."""
    assert (await talk.row(turn_id))["parent_message_id"] == newest
    assert talk.done(turn_id)["parent_message_id"] == newest
    history = [m["content"] for m in talk.env.turns.contexts[turn_id].conversation_history]
    assert "继续1" in history
    rows = await talk.messages()
    path = await talk.env.turns.store.get_messages_for_context(talk.sid, rows[-1]["id"])
    assert path[0]["id"] == rows[0]["id"], "the new turn is reachable from the first message"


async def test_send_below_an_answer_regenerated_elsewhere_joins_the_new_answer(talk: Conversation):
    before = await talk.messages()
    _, turn = await talk.service.regenerate_last_turn(talk.sid)
    await talk.env.turns.drain(turn["id"])

    turn_id = await talk.send("旧页面接着问", parent_message_id=before[-1]["id"])

    await assert_continues_after(talk, turn_id, talk.done(turn["id"])["assistant_message_id"])


async def test_send_below_a_turn_deleted_elsewhere_joins_the_newest_one_left(talk: Conversation):
    before = await talk.messages()
    await talk.env.turns.store.delete_turn_by_message(talk.sid, before[-1]["id"])

    turn_id = await talk.send("旧页面接着问", parent_message_id=before[-1]["id"])

    await assert_continues_after(talk, turn_id, before[-3]["id"])


async def test_parent_from_another_conversation_is_treated_like_a_missing_one(talk: Conversation):
    before = await talk.messages()
    other = await talk.env.turns.send(None, "另一个对话")
    elsewhere = (await talk.env.turns.store.get_messages(other.session_id))[-1]["id"]

    first = await talk.send("父消息在别的对话里", parent_message_id=elsewhere)
    await assert_continues_after(talk, first, before[-1]["id"])
    second = await talk.send("父消息不存在", parent_message_id=10**6)
    await assert_continues_after(talk, second, talk.done(first)["assistant_message_id"])


async def test_send_does_not_follow_a_branch_the_page_cannot_show(talk: Conversation):
    before = await talk.messages()
    store = talk.env.turns.store
    # Stopped before its first word, and continued by an older release.
    asked = await store.add_message(
        session_id=talk.sid, role="user", content="停掉的一问", parent_message_id=before[-1]["id"]
    )
    empty = await store.add_message(
        session_id=talk.sid, role="assistant", content="", events=[], parent_message_id=asked
    )
    unseen = await store.add_message(
        session_id=talk.sid, role="user", content="挂在空回答下面", parent_message_id=empty
    )
    await store.add_message(
        session_id=talk.sid, role="assistant", content="看不到的回答", parent_message_id=unseen
    )

    turn_id = await talk.send("接着问", parent_message_id=before[-1]["id"])

    assert (await talk.row(turn_id))["parent_message_id"] == asked


async def test_regenerate_of_a_turn_that_is_no_longer_the_newest_changes_nothing(
    talk: Conversation,
):
    before = await talk.messages()
    # The other page still ends at the first turn: its answer, or its question if that failed.
    for stale in (before[1]["id"], before[0]["id"]):
        with pytest.raises(ConversationChanged):
            await talk.service.regenerate_last_turn(talk.sid, message_id=stale)

    assert await talk.messages() == before
    assert talk.states() == [TAUGHT] * 4


async def test_regenerate_of_an_answer_replaced_or_deleted_elsewhere_changes_nothing(
    talk: Conversation,
):
    before = await talk.messages()
    _, turn = await talk.service.regenerate_last_turn(talk.sid, message_id=before[-1]["id"])
    await talk.env.turns.drain(turn["id"])
    after = await talk.messages()

    with pytest.raises(ConversationChanged):
        await talk.service.regenerate_last_turn(talk.sid, message_id=before[-1]["id"])
    assert await talk.messages() == after


async def test_regenerate_replaces_the_answer_of_the_version_it_names(talk: Conversation):
    before = await talk.messages()
    await talk.send("改写第四问", edited_message_id=before[6]["id"])
    newer = (await talk.messages())[-2:]

    # The learner went back to the first version of the fourth question.
    _, turn = await talk.service.regenerate_last_turn(talk.sid, message_id=before[7]["id"])
    await talk.env.turns.drain(turn["id"])

    rows = {m["id"]: m for m in await talk.messages()}
    assert before[7]["id"] not in rows
    assert all(m["id"] in rows for m in newer), "the other version keeps its turn"
    answer = talk.done(turn["id"])["assistant_message_id"]
    assert rows[answer]["parent_message_id"] == before[6]["id"]
    context = talk.env.turns.contexts[turn["id"]]
    assert context.user_message == before[6]["content"]
    assert "改写第四问" not in [m["content"] for m in context.conversation_history]


@pytest.mark.parametrize("ending", ["cancelled", "failed"])
async def test_a_turn_that_did_not_finish_reports_what_it_saved(talk: Conversation, ending: str):
    before = await talk.messages()
    if ending == "cancelled":
        talk.env.turns.gate = asyncio.Event()
        turn_id = await talk.start("会被停掉", parent_message_id=before[1]["id"])
        async with asyncio.timeout(30):
            while turn_id not in talk.env.turns.contexts:
                await asyncio.sleep(0.01)
        assert await talk.service.cancel_turn_and_wait(turn_id)
        talk.env.turns.gate = None
    else:
        talk.env.turns.gate = SimpleNamespace(wait=_provider_down)
        turn_id = await talk.send("会失败", parent_message_id=before[1]["id"])
        talk.env.turns.gate = None

    done = talk.done(turn_id)
    assert done["status"] == ending
    assert done["user_message_id"] == (await talk.row(turn_id))["id"]
    assert done["parent_message_id"] == before[-1]["id"]
    answers = [m["id"] for m in (await talk.messages())[len(before) :] if m["role"] == "assistant"]
    assert done.get("assistant_message_id") == (answers[0] if answers else None)


async def test_message_queued_during_a_turn_continues_after_it(talk: Conversation):
    before = await talk.messages()
    # This page missed the last three turns, and queued a message during its own send.
    first = await talk.send("第一条", parent_message_id=before[1]["id"])
    queued = await talk.send(
        "排队的下一条", parent_message_id=talk.done(first)["assistant_message_id"]
    )

    assert (await talk.row(queued))["parent_message_id"] == talk.done(first)["assistant_message_id"]
    assert talk.states() == [TAUGHT] * 4


@pytest.mark.parametrize("target", ["missing", "answer", "elsewhere"])
async def test_edit_of_anything_but_a_question_here_is_refused(talk: Conversation, target: str):
    before = await talk.messages()
    other = await talk.env.turns.send(None, "另一个对话")
    elsewhere = (await talk.env.turns.store.get_messages(other.session_id))[0]["id"]
    edited = {"missing": 10**6, "answer": before[1]["id"], "elsewhere": elsewhere}[target]

    with pytest.raises(RuntimeError, match="no longer in this conversation"):
        await talk.send("改写", edited_message_id=edited)
    assert await talk.messages() == before
    assert talk.states() == [TAUGHT] * 4


@pytest.mark.parametrize("edited", ["last seen turn", "middle turn"])
async def test_edit_from_a_page_that_missed_turns_changes_nothing_until_it_has_seen_them(
    talk: Conversation, edited: str
):
    before = await talk.messages()
    # The page was loaded after the third turn.
    seen = before[5]["id"]
    target = before[4 if edited == "last seen turn" else 2]
    command = talk.command("改写", edited_message_id=target["id"], newest_seen_message_id=seen)

    with pytest.raises(ConversationChanged):
        await talk.service.start_turn(command)
    assert await talk.messages() == before
    assert talk.states() == [TAUGHT] * 4

    # The page has read the conversation again and resends the same message.
    command["newest_seen_message_id"] = before[-1]["id"]
    _, turn = await talk.service.start_turn(command)
    await talk.env.turns.drain(turn["id"])
    assert (await talk.row(turn["id"]))["parent_message_id"] == target["parent_message_id"]
    kept = before.index(target) // 2
    assert talk.states() == [TAUGHT] * kept + [UNTAUGHT] * (4 - kept)


async def test_edit_is_refused_when_another_page_has_already_retried_that_turn(talk: Conversation):
    before = await talk.messages()
    last = before[6]["id"]
    seen = before[7]["id"]
    await talk.send("别处重试", edited_message_id=last, newest_seen_message_id=seen)
    after = await talk.messages()

    with pytest.raises(ConversationChanged):
        await talk.send("这里也重试", edited_message_id=last, newest_seen_message_id=seen)
    assert await talk.messages() == after


async def test_edit_in_an_older_version_is_accepted_when_every_version_was_seen(talk: Conversation):
    before = await talk.messages()
    await talk.send("改写第四问", edited_message_id=before[6]["id"])
    newest = (await talk.messages())[-1]["id"]

    turn_id = await talk.send(
        "在旧版本里改第四问", edited_message_id=before[6]["id"], newest_seen_message_id=newest
    )
    assert (await talk.row(turn_id))["parent_message_id"] == before[5]["id"]


@pytest.mark.parametrize("failure", ["void delivery", "provider"])
async def test_the_only_page_can_resend_an_edit_that_failed(
    talk: Conversation, monkeypatch: pytest.MonkeyPatch, failure: str
):
    before = await talk.messages()
    edit = talk.command(
        "改写第三问",
        edited_message_id=before[4]["id"],
        newest_seen_message_id=before[-1]["id"],
    )
    if failure == "provider":
        talk.env.turns.gate = SimpleNamespace(wait=_provider_down)
        _, turn = await talk.service.start_turn(edit)
        await talk.env.turns.drain(turn["id"])
        talk.env.turns.gate = None
    else:
        hooks = compose_turn_changes(talk.env.turns.store).hooks

        def unavailable(_event: Any) -> None:
            raise RuntimeError("academic unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(hooks, "void_turn", unavailable)
            with pytest.raises(RuntimeError, match="academic unavailable"):
                await talk.service.start_turn(edit)

    # Even when the replaced question is deleted elsewhere in the meantime.
    await talk.env.turns.store.delete_turn_by_message(talk.sid, before[4]["id"])
    _, turn = await talk.service.start_turn(edit)
    await talk.env.turns.drain(turn["id"])

    questions = [m["content"] for m in await talk.messages() if m["role"] == "user"]
    assert questions.count("改写第三问") == 1
    assert talk.done(turn["id"])["status"] == "completed"
    assert talk.states() == [TAUGHT, TAUGHT, UNTAUGHT, UNTAUGHT]


async def test_resending_a_failed_edit_keeps_what_was_asked_below_it_elsewhere(talk: Conversation):
    before = await talk.messages()
    edit = talk.command(
        "改写第三问",
        edited_message_id=before[4]["id"],
        newest_seen_message_id=before[-1]["id"],
    )
    talk.env.turns.gate = SimpleNamespace(wait=_provider_down)
    _, turn = await talk.service.start_turn(edit)
    await talk.env.turns.drain(turn["id"])
    talk.env.turns.gate = None
    edited = await talk.row(turn["id"])
    await talk.send("在别处接着问", parent_message_id=edited["id"])
    after = await talk.messages()

    with pytest.raises(ConversationChanged):
        await talk.service.start_turn(edit)

    assert await talk.messages() == after


async def test_an_edit_sent_twice_by_a_reconnecting_page_runs_once(talk: Conversation):
    before = await talk.messages()
    edit = talk.command(
        "改写第三问",
        edited_message_id=before[4]["id"],
        newest_seen_message_id=before[-1]["id"],
    )
    talk.env.turns.gate = asyncio.Event()
    _, turn = await talk.service.start_turn(edit)
    _, while_running = await talk.service.start_turn(edit)
    talk.env.turns.gate.set()
    await talk.env.turns.drain(turn["id"])
    after = await talk.messages()
    _, when_done = await talk.service.start_turn(edit)

    assert while_running["id"] == when_done["id"] == turn["id"]
    assert await talk.messages() == after


async def test_regenerate_of_a_question_refuses_to_replace_an_answer_the_page_never_saw(
    talk: Conversation,
):
    before = await talk.messages()
    question, answer = before[6]["id"], before[7]["id"]

    with pytest.raises(ConversationChanged):
        await talk.service.regenerate_last_turn(
            talk.sid, message_id=question, newest_seen_message_id=question
        )
    assert await talk.messages() == before
    assert talk.states() == [TAUGHT] * 4

    # The page knows this answer is the one it stopped.
    _, turn = await talk.service.regenerate_last_turn(
        talk.sid, message_id=question, newest_seen_message_id=answer
    )
    await talk.env.turns.drain(turn["id"])
    assert talk.done(turn["id"])["status"] == "completed"


async def test_regenerate_of_a_question_with_only_an_empty_answer_is_accepted(talk: Conversation):
    before = await talk.messages()
    store = talk.env.turns.store
    asked = await store.add_message(
        session_id=talk.sid, role="user", content="停掉的一问", parent_message_id=before[-1]["id"]
    )
    empty = await store.add_message(
        session_id=talk.sid, role="assistant", content="", events=[], parent_message_id=asked
    )

    _, turn = await talk.service.regenerate_last_turn(
        talk.sid, message_id=asked, newest_seen_message_id=asked
    )
    await talk.env.turns.drain(turn["id"])
    assert empty not in [m["id"] for m in await talk.messages()]


async def test_rewording_an_unsent_edit_is_refused_until_the_page_has_caught_up(
    talk: Conversation, monkeypatch: pytest.MonkeyPatch
):
    before = await talk.messages()
    reworded = talk.command(
        "改写第三问，再改",
        edited_message_id=before[4]["id"],
        newest_seen_message_id=before[5]["id"],
    )
    monkeypatch.setattr(sessions, "_turn_application_service", lambda: talk.service)
    app = FastAPI()
    app.include_router(sessions.router, prefix="/api/sessions")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as page:
        refused = await page.post(
            "/api/sessions/submission-replacement",
            json={
                "original_submission_id": f"never-arrived-{uuid.uuid4().hex}",
                "request": reworded,
            },
        )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "conversation_changed"
    assert await talk.messages() == before
    assert talk.states() == [TAUGHT] * 4

    # The page keeps the new wording as an unsent message of its own and sends that.
    reworded["newest_seen_message_id"] = before[-1]["id"]
    _, turn = await talk.service.start_turn(reworded)
    await talk.env.turns.drain(turn["id"])
    assert (await talk.row(turn["id"]))["parent_message_id"] == before[3]["id"]


async def test_an_unsent_edit_of_a_deleted_message_can_be_sent_as_a_new_message(
    talk: Conversation,
):
    before = await talk.messages()
    edit = talk.command("改写第四问", edited_message_id=before[6]["id"])
    await talk.env.turns.store.delete_turn_by_message(talk.sid, before[6]["id"])
    with pytest.raises(ConversationChanged):
        await talk.service.start_turn(edit)

    receipt = await talk.service.replace_submission(
        edit["client_submission_id"],
        talk.command("改写第四问", parent_message_id=before[5]["id"]),
        start=True,
    )
    await talk.env.turns.drain(receipt["turn"]["id"])
    assert (await talk.row(receipt["turn"]["id"]))["parent_message_id"] == before[5]["id"]
    assert talk.states() == [TAUGHT, TAUGHT, TAUGHT, UNTAUGHT]


@pytest.mark.parametrize("retried_elsewhere", [True, False])
async def test_rewording_an_arrived_message_keeps_a_retry_made_elsewhere(
    talk: Conversation, retried_elsewhere: bool
):
    before = await talk.messages()
    original = talk.command("页面以为没发出去", parent_message_id=before[-1]["id"])
    _, turn = await talk.service.start_turn(original)
    await talk.env.turns.drain(turn["id"])
    saved = await talk.row(turn["id"])
    if retried_elsewhere:
        await talk.send("别处重试这一轮", edited_message_id=saved["id"])

    receipt = await talk.service.replace_submission(
        original["client_submission_id"],
        talk.command(
            "改了再发",
            parent_message_id=before[-1]["id"],
            newest_seen_message_id=before[-1]["id"],
        ),
        start=True,
    )
    reworded = receipt["turn"]["id"]
    await talk.env.turns.drain(reworded)

    abandoned = talk.env.turns.contexts[reworded].metadata.get("tm_abandoned_refs") or {}
    assert abandoned.get("turn_ids", []) == ([] if retried_elsewhere else [turn["id"]])
