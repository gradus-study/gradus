"""Academic affairs creates a course and writes its first outline, each after a confirmation card.

Real session store, turn executor, reply queue, orchestrator, agent loop, tools and learning
database; the model is scripted, and the turns of teaching go to the localhost tm-service stub.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import copy
import json
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.capabilities.academic.confirm import ConfirmFirst
from deeptutor.capabilities.academic.pipeline import AcademicLoopPipeline
from deeptutor.capabilities.academic.reading import AcademicToolRegistry
from deeptutor.capabilities.academic.records import CourseRecords
from deeptutor.core.tool_protocol import ToolResult
from deeptutor.learning.course_binding import CourseBindingService
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from tests.acceptance.course_identity.harness import rows
from tests.agents.chat.test_agent_loop import _ScriptedChatClient
from tests.capabilities.test_academic_agent import _call, _model, _say  # noqa: F401 - a fixture
from tests.services.session.test_academic_turn_history import (  # noqa: F401 - fixtures
    Conversation,
    env,
    lesson,
    real_history,
    talk,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("real_history")]

YES = "建这门课"
NO = "先不建"
USE = "用这份大纲"


def _point(name: str, ref: str, *needs: str) -> dict[str, Any]:
    return {
        "name": name,
        "learning_objective": f"能用自己的话说明{name}并算出一个例子",
        "client_ref": ref,
        "prerequisite_refs": list(needs),
        "type": "concept",
        "kind": "concept",
        "weight": "normal",
    }


SECTIONS = [
    {
        "name": "矩阵",
        "objective": "能做矩阵运算",
        "knowledge_points": [_point("矩阵乘法", "a"), _point("逆矩阵", "b", "a")],
    },
    {
        "name": "特征值",
        "objective": "能求特征值",
        "knowledge_points": [_point("特征方程", "c", "b")],
    },
]


class Script(_ScriptedChatClient):
    """A step may be a function of the results so far, for ids that only a result names."""

    def __init__(self, *steps: Any) -> None:
        super().__init__(list(steps))
        create = self.chat.completions.create

        async def scripted(**kwargs: Any) -> Any:
            if self._script and callable(self._script[0]):
                self._script[0] = self._script[0](kwargs["messages"])
            return await create(**kwargs)

        self.chat.completions.create = scripted

    def result(self, call_id: str) -> str:
        return next(
            m["content"] for m in self.calls[-1]["messages"] if m.get("tool_call_id") == call_id
        )


def create(name: str = "线性代数", call_id: str = "create") -> list[Any]:
    return [
        _call("list_courses", f"list-{call_id}"),
        _call("create_course", call_id, name=name, discipline="math"),
    ]


def outline(course_id: str | None = None, sections: Any = SECTIONS, n: str = "") -> list[Any]:
    """Read the course (by default the one of this conversation), then write its outline."""

    def write(messages: list[dict[str, Any]]) -> list[Any]:
        read = next(m["content"] for m in messages if m.get("tool_call_id") == f"read{n}")
        facts, _ = json.JSONDecoder().raw_decode(read)
        target = facts["courses"][0]["course_id"]
        return _call("write_outline", f"write{n}", course_id=target, sections=sections)

    wanted = {"course_ids": [course_id]} if course_id else {}
    return [_call("academic_status", f"read{n}", **wanted), write]


class Desk:
    """One conversation, seen the way the page sees it."""

    def __init__(self, talk: Conversation, env: Any) -> None:  # noqa: F811
        self.talk, self.env, self.turn = talk, env, ""

    async def ask(self, *steps: Any) -> Script:
        client = Script(*steps)
        self.turn = await self.talk.start(client, "帮我建一门课")
        return client

    async def cards(self, count: int = 1, *, replies_drained: bool = False) -> list[dict[str, Any]]:
        """The cards of this turn, once ``count`` are out and it waits for the student."""
        async with asyncio.timeout(10):
            while True:
                shown = [
                    event.metadata["tool_metadata"]["ask_user"]
                    for event in self.talk.turns.events_for(self.turn)
                    if (event.metadata.get("tool_metadata") or {}).get("ask_user")
                ]
                status = await self.talk.status(self.turn)
                runtime = self.talk.turns.runtime
                # A durable waiting row may still describe the previous reply.
                drained = not replies_drained or (runtime._reply_queues[self.turn].empty())
                if len(shown) >= count and status == "waiting_input" and drained:
                    return shown
                assert status in {"running", "waiting_input"}, status
                await asyncio.sleep(0)

    async def answer(self, card: dict[str, Any], text: str) -> bool:
        [question] = card["questions"]
        return await self.talk.turns.runtime.submit_user_reply(
            self.turn, text=text, answers=[{"questionId": question["id"], "text": text}]
        )

    async def end(self) -> None:
        async with asyncio.timeout(10):
            await self.talk.turns.drain(self.turn)
        assert await self.talk.status(self.turn) == "completed"

    def courses(self) -> list[dict[str, Any]]:
        if not self.env.db_path.exists():
            return []
        return rows(self.env.db_path, "SELECT * FROM tm_courses ORDER BY created_at")

    def everything(self) -> dict[str, list[dict[str, Any]]]:
        """All that a course or an outline is made of."""
        tables = "tm_courses", "tm_course_aliases", "mastery_paths", "tm_session_courses"
        return {name: rows(self.env.db_path, f"SELECT * FROM {name}") for name in tables}

    def points(self) -> list[str]:
        [course] = self.courses()
        progress = LearningStore().load(course["path_id"])
        return [kp.name for module in progress.modules for kp in module.knowledge_points]


@pytest.fixture
def desk(talk: Conversation, env: Any, monkeypatch: pytest.MonkeyPatch) -> Desk:  # noqa: F811
    monkeypatch.setattr(CourseBindingService, "session_store_provider", lambda: env.turns.store)
    monkeypatch.setattr(
        "deeptutor.services.settings.interface_settings.get_turn_response_language", lambda: "zh"
    )
    # The course harness moves only the database that LearningStore() opens.
    monkeypatch.setattr(CourseRecords, "_existing", staticmethod(LearningService))
    return Desk(talk, env)


# ---- creating a course ------------------------------------------------------


async def test_the_course_exists_only_after_the_student_confirmed(desk: Desk) -> None:
    client = await desk.ask(*create(), _say("建好了。"))
    [card] = await desk.cards()
    [question] = card["questions"]
    assert "线性代数" in question["prompt"] and "数学" in question["prompt"]
    assert [option["label"] for option in question["options"]] == [YES, NO]
    before = desk.everything()
    assert not before["tm_courses"]

    assert await desk.answer(card, YES)
    await desk.end()
    [course] = desk.courses()
    assert (course["canonical_name"], course["discipline"]) == ("线性代数", "math")
    assert course["course_id"] in client.result("create")

    # The conversation belongs to it from now on, and the open page is told.
    sid = desk.talk.lesson.sid
    assert (await desk.env.binding(sid))["course_id"] == course["course_id"]
    session = await desk.talk.turns.store.get_session(sid)
    assert session["preferences"]["mastery_path_id"] == course["path_id"]
    told = [
        e.metadata["tm_course"]
        for e in desk.talk.turns.events_for(desk.turn)
        if "tm_course" in e.metadata
    ]
    assert told[-1]["course_id"] == course["course_id"] and told[-1]["status"] == "bound"
    await desk.talk.lesson.ask("什么是特征值？")


@pytest.mark.parametrize("reply", [NO, "", "名字改成高等代数", f"{YES}吧"])
async def test_any_other_answer_writes_nothing_and_reaches_the_model(
    desk: Desk, reply: str
) -> None:
    client = await desk.ask(*create(), _say("好的。"))
    [card] = await desk.cards()
    before = desk.everything()
    await desk.answer(card, reply)
    await desk.end()
    assert desk.everything() == before
    assert "Nothing was written" in client.result("create")
    assert reply in client.result("create")


async def test_words_typed_in_the_message_box_are_not_the_button(desk: Desk) -> None:
    client = await desk.ask(*create(), _say("好的。"))
    await desk.cards()
    before = desk.everything()
    await desk.talk.turns.runtime.submit_user_reply(desk.turn, text=YES)
    await desk.end()
    assert desk.everything() == before
    assert YES in client.result("create")
    # They may have agreed in words, so it is not told that they refused.
    assert "button" in client.result("create")
    assert "did not agree" not in client.result("create")


async def test_a_second_click_neither_writes_again_nor_answers_the_next_card(desk: Desk) -> None:
    client = await desk.ask(*create(), *outline(), _say("都好了。"))
    [first] = await desk.cards()
    for _click in range(3):
        await desk.answer(first, YES)
    _, second = await desk.cards(2)
    assert len(desk.courses()) == 1 and desk.points() == []
    assert len(await desk.cards(2, replies_drained=True)) == 2
    await desk.answer(second, USE)
    await desk.end()
    assert desk.points() == ["矩阵乘法", "逆矩阵", "特征方程"]
    assert len(client.calls) == 5


async def test_the_card_can_be_confirmed_after_the_page_reconnected(desk: Desk) -> None:
    await desk.ask(*create(), _say("建好了。"))
    await desk.cards()
    runtime = desk.talk.turns.runtime

    async def look() -> dict[str, Any]:
        from tests.services.session.runtime_test_helpers import turn_application_service

        service = turn_application_service(runtime)
        async for event in service.subscribe_turn(desk.turn, after_seq=0):
            card = ((event.get("metadata") or {}).get("tool_metadata") or {}).get("ask_user")
            if card:
                return card
        raise AssertionError("no card")

    first = await look()  # The page goes away here.
    again = await look()
    assert again == first and not desk.courses()
    await desk.answer(again, YES)
    await desk.end()
    assert len(desk.courses()) == 1


async def test_a_stopped_turn_writes_nothing_and_takes_no_late_click(desk: Desk) -> None:
    await desk.ask(*create(), _say("建好了。"))
    [card] = await desk.cards()
    before = desk.everything()
    assert await desk.talk.turns.runtime.cancel_turn(desk.turn)
    async with asyncio.timeout(10):
        while await desk.talk.status(desk.turn) != "cancelled":
            await asyncio.sleep(0)
    assert not await desk.answer(card, YES)
    assert desk.everything() == before


async def test_two_conversations_creating_the_same_course_get_one(desk: Desk, env: Any) -> None:  # noqa: F811
    here = desk
    clients = [await here.ask(*create(), _say("好。"))]
    other_lesson = copy.copy(here.talk.lesson)
    other_lesson.sid = None
    there = Desk(Conversation(other_lesson, here.talk.monkeypatch), env)
    clients.append(await there.ask(*create(name="《线性 代数》"), _say("好。")))
    [mine], [theirs] = await here.cards(), await there.cards()
    await asyncio.gather(here.answer(mine, YES), there.answer(theirs, YES))
    await asyncio.gather(here.end(), there.end())
    [course] = here.courses()
    results = sorted("Nothing was written" in client.result("create") for client in clients)
    assert results == [False, True]
    assert all(course["course_id"] in client.result("create") for client in clients)


async def test_a_course_the_student_has_is_named_without_a_card(desk: Desk, env: Any) -> None:  # noqa: F811
    course = await env.create_course("线性代数", "math")
    client = await desk.ask(*create(name="线性代数"), _say("已经有了。"))
    await desk.end()
    assert course["course_id"] in client.result("create")
    assert len(desk.courses()) == 1


async def test_a_conversation_of_another_course_stays_there(desk: Desk, env: Any) -> None:  # noqa: F811
    old = await env.create_course("概率论", "math")
    await desk.talk.lesson.ask("概率论 条件概率")
    sid = desk.talk.lesson.sid
    if (await env.binding(sid))["state"] != "bound":
        CourseStore().resolve(sid, old["course_id"])
    await desk.ask(*create(), _say("建好了。"))
    [card] = await desk.cards()
    assert "概率论" in card["questions"][0]["prompt"]
    await desk.answer(card, YES)
    await desk.end()
    assert len(desk.courses()) == 2
    assert (await env.binding(sid))["course_id"] == old["course_id"]


@pytest.mark.parametrize("here", [True, False])
async def test_the_outline_result_says_whether_the_conversation_is_of_that_course(
    desk: Desk,
    env: Any,  # noqa: F811
    here: bool,
) -> None:
    old = await env.create_course("概率论", "math")
    course = await env.create_course("线性代数", "math")
    await desk.talk.lesson.ask("你好")
    CourseStore().resolve(desk.talk.lesson.sid, (course if here else old)["course_id"])
    client = await desk.ask(*outline(course["course_id"]), _say("大纲好了。"))
    [card] = await desk.cards()
    await desk.answer(card, USE)
    await desk.end()
    said = client.result("write")
    facts, _ = json.JSONDecoder().raw_decode(said[said.index("{") :])
    assert facts == {
        "course_id": course["course_id"],
        "name": "线性代数",
        "this_conversation_belongs_to_it": here,
    }


async def test_a_course_id_that_creating_does_not_take_is_ignored(desk: Desk) -> None:
    listing, _ = create()
    call = _call("create_course", "create", name="线性代数", discipline="math", course_id="made-up")
    client = await desk.ask(listing, call, _say("建好了。"))
    [card] = await desk.cards()
    await desk.answer(card, YES)
    await desk.end()
    assert "Written" in client.result("create")
    assert len(desk.courses()) == 1


async def test_creating_needs_a_look_at_the_courses_in_an_earlier_round(desk: Desk) -> None:
    call = _call("create_course", "early", name="线性代数", discipline="math")
    client = await desk.ask(call, _say("好。"))
    await desk.end()
    assert "list_courses" in client.result("early")
    assert not desk.courses()


@pytest.mark.parametrize(
    "arguments",
    [
        {"name": "《》", "discipline": "math"},
        {"name": "x" * 81, "discipline": "math"},
        {"name": "占星", "discipline": "astrology"},
    ],
)
async def test_a_course_that_cannot_be_created_gets_no_card(
    desk: Desk, arguments: dict[str, str]
) -> None:
    client = await desk.ask(
        _call("list_courses"), _call("create_course", "create", **arguments), _say("不行。")
    )
    await desk.end()
    assert "Nothing was written" in client.result("create")
    assert not desk.courses()


# ---- the first outline -------------------------------------------------------


async def test_the_first_outline_is_written_whole_and_is_the_confirmed_one(
    desk: Desk,
    env: Any,  # noqa: F811
) -> None:
    course = await env.create_course("线性代数", "math")
    client = await desk.ask(*outline(course["course_id"]), _say("大纲好了。"))
    [card] = await desk.cards()
    [question] = card["questions"]
    for name in ("线性代数", "矩阵", "矩阵乘法", "逆矩阵", "特征值", "特征方程"):
        assert name in question["prompt"]
    before = desk.everything()
    assert desk.points() == []
    await desk.answer(card, USE)
    await desk.end()
    assert desk.everything() != before
    assert desk.points() == ["矩阵乘法", "逆矩阵", "特征方程"]
    [row] = desk.courses()
    assert row["path_status"] == "final"
    progress = LearningStore().load(row["path_id"])
    [[a, b], [c]] = [module.knowledge_points for module in progress.modules]
    assert (b.prerequisite_ids, c.prerequisite_ids) == ([a.id], [b.id])
    from deeptutor.learning.course_draft import CourseDraft

    [version] = CourseDraft.list_versions(LearningStore(), row["path_id"])
    assert version["author"] == "ai"
    assert "written" in client.result("write").lower()


async def test_an_outline_changed_behind_the_card_is_not_overwritten(
    desk: Desk,
    env: Any,  # noqa: F811
) -> None:
    course = await env.create_course("线性代数", "math")
    client = await desk.ask(*outline(course["course_id"]), _say("我再看看。"))
    [card] = await desk.cards()
    with LearningStore().transaction(course["path_id"]) as tx:
        tx.progress.name = "Changed on another page"
        tx.touch()
    before = desk.everything()
    await desk.answer(card, USE)
    await desk.end()
    assert desk.everything() == before
    assert "changed" in client.result("write") and "academic_status" in client.result("write")


async def test_a_refused_outline_can_be_changed_and_shown_again(desk: Desk, env: Any) -> None:  # noqa: F811
    course = await env.create_course("线性代数", "math")
    shorter = SECTIONS[:1]
    retry = _call("write_outline", "again", course_id=course["course_id"], sections=shorter)
    client = await desk.ask(*outline(course["course_id"]), retry, _say("好了。"))
    [first] = await desk.cards()
    await desk.answer(first, "不要特征值")
    _, second = await desk.cards(2)
    assert "不要特征值" in client.result("write")
    assert "特征方程" not in second["questions"][0]["prompt"]
    await desk.answer(second, USE)
    await desk.end()
    assert desk.points() == ["矩阵乘法", "逆矩阵"]


async def test_a_course_with_an_outline_does_not_get_a_first_one(desk: Desk, env: Any) -> None:  # noqa: F811
    course = await env.create_course("线性代数", "math")
    client = await desk.ask(
        *outline(course["course_id"]), *outline(course["course_id"], SECTIONS[:1], "2"), _say("好")
    )
    [card] = await desk.cards()
    await desk.answer(card, USE)
    await desk.end()
    assert "already has an outline" in client.result("write2")
    assert len(desk.points()) == 3


@pytest.mark.parametrize(
    ("sections", "said"),
    [
        ([], "knowledge point"),
        ([{**SECTIONS[0], "knowledge_points": [_point("甲概念", "a", "nowhere")]}], "nowhere"),
        (
            [
                {
                    **SECTIONS[0],
                    "knowledge_points": [_point("甲概念", "a", "b"), _point("乙概念", "b", "a")],
                }
            ],
            "ycl",
        ),
        ([{**s, "name": f"第{n}章"} for n in range(21) for s in SECTIONS[1:]], "20"),
    ],
    ids=["empty", "unknown prerequisite", "circle", "too many sections"],
)
async def test_an_outline_that_cannot_be_saved_gets_no_card(
    desk: Desk,
    env: Any,
    sections: Any,
    said: str,  # noqa: F811
) -> None:
    course = await env.create_course("线性代数", "math")
    client = await desk.ask(*outline(course["course_id"], sections), _say("不行。"))
    await desk.end()
    assert said in client.result("write")
    assert "mastery_" not in client.result("write")
    assert desk.points() == []


async def test_only_one_card_is_out_at_a_time(desk: Desk) -> None:
    listing, first = create()
    both = copy.deepcopy(first)
    second = create("概率论", "second")[1]
    both[0].choices[0].delta.tool_calls += second[0].choices[0].delta.tool_calls
    both[0].choices[0].delta.tool_calls[1].index = 1
    client = await desk.ask(listing, both, _say("好。"))
    [card] = await desk.cards()
    await desk.answer(card, YES)
    await desk.end()
    assert [course["canonical_name"] for course in desk.courses()] == ["线性代数"]
    assert "one confirmation card at a time" in client.result("second")


async def test_a_long_outline_leaves_room_for_the_conversation(desk: Desk, env: Any) -> None:  # noqa: F811
    course = await env.create_course("线性代数", "math")
    long = [
        {
            "name": f"第{n}章",
            "objective": "能做这一章的题",
            "knowledge_points": [_point(f"概念{n}之{k}", f"p{n}{k}") for k in "甲乙丙丁戊"],
        }
        for n in range(12)
    ]
    await desk.ask(*outline(course["course_id"], long), _say("好了。"))
    [card] = await desk.cards()
    await desk.answer(card, USE)
    await desk.end()
    kept = json.dumps(await desk.talk.record(), ensure_ascii=False)
    assert "概念11之戊" in kept and "能用自己的话说明" not in kept


# ---- another account ---------------------------------------------------------


async def test_another_account_cannot_answer_the_card(desk: Desk, tmp_path: Any) -> None:
    from types import SimpleNamespace

    from deeptutor.app.service import TurnApplicationService
    from deeptutor.runtime.coordination import MemoryCoordinator
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    await desk.ask(*create(), _say("建好了。"))
    [card] = await desk.cards()
    before = desk.everything()
    theirs = SQLiteSessionStore(tmp_path / "other-account.db")
    application = TurnApplicationService(
        SimpleNamespace(get=lambda: theirs),
        SimpleNamespace(get=lambda _store: desk.talk.turns.runtime),
        MemoryCoordinator(),
    )
    answers = [{"questionId": card["questions"][0]["id"], "text": YES}]
    assert not await application.submit_user_reply(desk.turn, answers=answers)
    assert await desk.talk.status(desk.turn) == "waiting_input"
    assert desk.everything() == before
    await desk.answer(card, NO)
    await desk.end()


async def test_a_save_that_broke_off_is_told_as_unknown(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    again = _call("create_course", "again", name="线性代数", discipline="math")
    client = await desk.ask(*create(), again, _say("我查一下。"))
    [card] = await desk.cards()
    before = desk.everything()

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk /secret/path is full")

    monkeypatch.setattr(CourseStore, "create_course", broken)
    await desk.answer(card, YES)
    await desk.end()
    assert desk.everything() == before
    said = client.result("create")
    assert "Nothing was written" not in said and "list_courses" in said
    assert "/secret/path" not in said
    # The list it read before that says nothing about the course now.
    assert "Call list_courses first" in client.result("again")


async def test_an_outline_that_cannot_be_confirmed_leaves_neither_points_nor_a_version(
    desk: Desk,
    env: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from deeptutor.learning.application import LearningApplication
    from deeptutor.learning.course_draft import CourseDraft

    course = await env.create_course("线性代数", "math")
    client = await desk.ask(*outline(course["course_id"]), _say("我查一下。"))
    [card] = await desk.cards()
    before = desk.everything()
    reached = []

    def broken(_self: Any, course_id: str) -> None:
        reached.append(desk.points())
        raise OSError("disk is full")

    monkeypatch.setattr(LearningApplication, "confirm_path", broken)
    await desk.answer(card, USE)
    await desk.end()
    assert reached
    assert desk.everything() == before
    assert CourseDraft.list_versions(LearningStore(), course["path_id"]) == []
    assert "academic_status" in client.result("write")


# ---- a turn that breaks off after the click ----------------------------------


class HeldWrite:
    """The course is created only once the test lets it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.reached, self.release = threading.Event(), threading.Event()
        real = CourseStore.create_course

        def held(store: Any, **kwargs: Any) -> Any:
            self.reached.set()
            assert self.release.wait(10)
            return real(store, **kwargs)

        monkeypatch.setattr(CourseStore, "create_course", held)


async def _until(condition: Any) -> None:
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0)


async def _result_on_record(desk: Desk, call_id: str = "create") -> str:
    record = await desk.talk.record()
    return next(m["content"] for m in record if m.get("tool_call_id") == call_id)


@pytest.mark.parametrize("ended_by", ["stop", "time limit"])
async def test_a_turn_that_ended_during_the_write_says_to_look_first(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, ended_by: str
) -> None:
    from deeptutor.capabilities.academic import capability

    limits = []
    if ended_by == "time limit":

        def controlled_timeout(seconds):
            limit = asyncio.timeout(seconds)
            limits.append(limit)
            return limit

        monkeypatch.setattr(
            capability,
            "asyncio",
            SimpleNamespace(
                **{
                    **vars(asyncio),
                    "timeout": controlled_timeout,
                }
            ),
        )
    held = HeldWrite(monkeypatch)
    await desk.ask(*create(), _say("建好了。"))
    [card] = await desk.cards()
    await desk.answer(card, YES)
    await _until(held.reached.is_set)
    try:
        if ended_by == "stop":
            assert await desk.talk.turns.runtime.cancel_turn(desk.turn)
        else:
            limits[-1].reschedule(asyncio.get_running_loop().time())
        async with asyncio.timeout(10):
            while await desk.talk.status(desk.turn) not in {"cancelled", "failed"}:
                await asyncio.sleep(0)
    finally:
        held.release.set()
    said = await _result_on_record(desk)
    assert "unknown" in said and "list_courses" in said and "academic_status" in said
    # The write went on by itself, which is why the record must not deny it.
    await _until(desk.courses)


async def test_a_turn_stopped_right_after_the_write_says_what_was_written(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    entering = asyncio.Event()

    async def hang(*_args: Any) -> None:
        entering.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(AcademicLoopPipeline, "_enter_course", hang)
    await desk.ask(*create(), _say("建好了。"))
    [card] = await desk.cards()
    await desk.answer(card, YES)
    async with asyncio.timeout(10):
        await entering.wait()
    assert await desk.talk.turns.runtime.cancel_turn(desk.turn)
    async with asyncio.timeout(10):
        while await desk.talk.status(desk.turn) != "cancelled":
            await asyncio.sleep(0)
    [course] = desk.courses()
    said = await _result_on_record(desk)
    assert "Written" in said and course["course_id"] in said


async def test_a_page_that_cannot_be_told_does_not_fail_the_turn(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_args: Any) -> None:
        raise RuntimeError("the page is gone")

    monkeypatch.setattr(AcademicLoopPipeline, "_enter_course", broken)
    client = await desk.ask(*create(), _say("建好了。"))
    [card] = await desk.cards()
    await desk.answer(card, YES)
    await desk.end()
    [course] = desk.courses()
    for said in (client.result("create"), await _result_on_record(desk)):
        assert "Written" in said and course["course_id"] in said


# ---- clicks on cards that are done -------------------------------------------


@pytest.mark.parametrize("first_answer", [YES, NO])
async def test_a_late_click_does_not_answer_an_ordinary_question(
    desk: Desk, first_answer: str
) -> None:
    question = {"id": "q", "prompt": "你想学到什么程度？", "options": ["考试", "了解"]}
    client = await desk.ask(*create(), _call("ask_user", "ask", questions=[question]), _say("好。"))
    [first] = await desk.cards()
    await desk.answer(first, first_answer)
    _, second = await desk.cards(2)
    before = desk.everything()
    for _click in range(2):
        await desk.answer(first, YES)
    assert len(await desk.cards(2, replies_drained=True)) == 2
    await desk.answer(second, "考试")
    await desk.end()
    assert "考试" in client.result("ask") and YES not in client.result("ask")
    # A card that was refused cannot be agreed to later either.
    assert desk.everything() == before
    assert len(desk.courses()) == (first_answer == YES)


async def test_an_answered_card_is_gone() -> None:
    writes = []

    async def write() -> ToolResult:
        writes.append(1)
        return ToolResult(content="Written.")

    card = ConfirmFirst.ask("?", header="h", yes="y", no="n", write=write)
    registry = AcademicToolRegistry()
    registry._cards[card.card_id] = (card, "create_course", ("list_courses", ""))
    assert registry.card(card.card_id) is card
    await registry.settle(card.card_id, approved=True)
    assert registry.card(card.card_id) is None
    with pytest.raises(KeyError):
        await registry.settle(card.card_id, approved=True)
    assert writes == [1]


@pytest.mark.parametrize("fails", [False, True])
async def test_the_turn_gets_its_reply_queue_back(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    real = AcademicLoopPipeline.run
    waiters = []

    async def watched(self: Any, context: Any, stream: Any) -> Any:
        before = context.runtime.wait_for_user_reply
        try:
            return await real(self, context, stream)
        finally:
            waiters.append((before, context.runtime.wait_for_user_reply))

    monkeypatch.setattr(AcademicLoopPipeline, "run", watched)
    if fails:

        async def broken(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("model down")

        monkeypatch.setattr(AcademicLoopPipeline, "_dispatch_tool_calls", broken)
    await desk.ask(*create(), _say("好。"))
    if not fails:
        [card] = await desk.cards()
        await desk.answer(card, NO)
    await _until(lambda: waiters)
    [(before, after)] = waiters
    assert before is not None and after is before
