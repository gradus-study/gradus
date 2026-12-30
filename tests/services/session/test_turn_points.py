"""The points of a teaching answer: stored with it, sent with later turns, never shown.

Real session store, turn executor, history builder and capability; tm-service is a localhost stub that
sends the points it is told to and records the body it receives.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.adapters.tm_service.turn_points import MAX_BYTES
from deeptutor.learning.explanation_memory import (
    ExplanationArchive,
    MasteryContextBuilder,
)
from deeptutor.services.session.ports import TURN_POINTS_METADATA_KEY, adapt_session_store
from tests.services.session.test_tm_turn_attachments import (
    Lesson,
    env,  # noqa: F401
    lesson,  # noqa: F401
    real_history,  # noqa: F401
)

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("real_history")]


def points(name: str) -> dict[str, Any]:
    notes = [{"note": "By hand.", "basis": "own knowledge"}]
    return {
        "schema": "tm.turn_points.v2",
        "student": [],
        "points": [{"id": "1", "gist": f"points of {name}", "from": [], "notes": notes}],
        "question": None,
        "materials": [],
    }


async def taught(lesson: Lesson, text: str, **extra: Any) -> dict[str, Any]:  # noqa: F811
    """A question whose answer has points named after it."""
    config = {"stub_mode": "points", "stub_points": [points(text)]}
    return await lesson.ask(text, config=config, **extra)


def listed(body: dict[str, Any]) -> list[tuple[int, str]]:
    """How long ago, and whose points; each entry must name its own reply."""
    for item in body["earlier_turns"]:
        assert body["messages"][item["reply_index"]] == {
            "role": "assistant",
            "content": "explained",
        }
        asked = body["messages"][item["reply_index"] - 1]["content"]
        assert item["points"] == points(asked)
        assert item["student"] == ""
    return [
        (item["turns_ago"], item["points"]["points"][0]["gist"].removeprefix("points of "))
        for item in body["earlier_turns"]
    ]


async def answers(lesson: Lesson) -> list[dict[str, Any]]:  # noqa: F811
    return [m for m in await lesson.messages() if m["role"] == "assistant"]


async def test_points_are_kept_with_the_answer_and_sent_with_later_turns(lesson: Lesson) -> None:  # noqa: F811
    first = await taught(lesson, "Q1")
    assert first["earlier_turns"] == []
    await taught(lesson, "Q2")
    [one, two] = await answers(lesson)
    assert one["metadata"][TURN_POINTS_METADATA_KEY] == points("Q1")
    body = await lesson.ask("Q3")
    assert listed(body) == [(2, "Q1"), (1, "Q2")]
    assert [item["archive_id"] for item in body["earlier_turns"]] == [
        f"hs-tutor-{one['id']}",
        f"hs-tutor-{two['id']}",
    ]
    # The conversation itself is sent as before, and an answer without points is not listed.
    assert [m["content"] for m in body["messages"]] == ["Q1", "explained", "Q2", "explained", "Q3"]
    assert listed(await lesson.ask("Q4")) == [(3, "Q1"), (2, "Q2")]


async def test_the_points_of_a_deleted_turn_are_gone(lesson: Lesson) -> None:  # noqa: F811
    await taught(lesson, "Q1")
    await taught(lesson, "Q2")
    question = [m for m in await lesson.messages() if m["role"] == "user"][-1]
    assert await lesson.turns.store.delete_turn_by_message(lesson.sid, question["id"])
    assert "points of Q2" not in json.dumps(await lesson.messages())
    assert listed(await lesson.ask("Q3")) == [(1, "Q1")]


async def test_an_answer_written_again_does_not_see_the_replaced_points(lesson: Lesson) -> None:  # noqa: F811
    await taught(lesson, "Q1")
    await taught(lesson, "Q2")
    _session, turn = await lesson.turns.runtime.regenerate_last_turn(lesson.sid)
    await lesson.turns.drain(turn["id"])
    assert listed(lesson.checked(turn["id"])) == [(1, "Q1")]


async def test_an_edited_question_does_not_see_the_old_versions_points(lesson: Lesson) -> None:  # noqa: F811
    await taught(lesson, "Q1")
    await taught(lesson, "Q2")
    first_answer, old_question = (await lesson.messages())[1:3]
    edited = await taught(
        lesson,
        "Q2 edited",
        parent_message_id=first_answer["id"],
        edited_message_id=old_question["id"],
        newest_seen_message_id=10**9,
    )
    assert listed(edited) == [(1, "Q1")]


async def test_each_branch_sends_its_own_points(lesson: Lesson) -> None:  # noqa: F811
    await taught(lesson, "Q1")
    await taught(lesson, "Q2")
    first_answer, old_question, old_answer = (await lesson.messages())[1:4]
    await taught(
        lesson,
        "Q2 edited",
        parent_message_id=first_answer["id"],
        edited_message_id=old_question["id"],
        newest_seen_message_id=10**9,
    )
    new_answer = (await answers(lesson))[-1]
    back = await lesson.ask("old branch", parent_message_id=old_answer["id"])
    assert listed(back) == [(2, "Q1"), (1, "Q2")]
    forward = await lesson.ask("new branch", parent_message_id=new_answer["id"])
    assert listed(forward) == [(2, "Q1"), (1, "Q2 edited")]


async def test_a_failed_turn_keeps_no_points(lesson: Lesson) -> None:  # noqa: F811
    config = {"stub_mode": "points", "stub_points": [points("Q1")], "stub_fails": True}
    result = await lesson.turns.send(None, "Q1", config=config)
    assert [e for e in result.events if e.type.value == "error"]
    messages = await lesson.turns.store.get_messages(result.session_id)
    assert messages[-1]["role"] == "assistant"
    assert not [m for m in messages if TURN_POINTS_METADATA_KEY in m["metadata"]]


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"schema": "tm.other.v1"},
        {"schema": 1},
        {**points("Q1"), "extra": "字" * (MAX_BYTES // 3 + 1)},
    ],
)
async def test_unusable_points_are_dropped_and_the_answer_stays(
    lesson: Lesson,  # noqa: F811
    data: dict[str, Any],
) -> None:
    await lesson.ask("Q1", config={"stub_mode": "points", "stub_points": [data, points("Q1")]})
    [answer] = await answers(lesson)
    assert answer["content"] == "explained"
    assert TURN_POINTS_METADATA_KEY not in answer["metadata"]


async def test_the_live_events_of_a_turn_carry_no_points(lesson: Lesson) -> None:  # noqa: F811
    config = {"stub_mode": "points", "stub_points": [points("Q1")]}
    result = await lesson.turns.send(None, "Q1", config=config)
    stored = await lesson.turns.store.get_turn_events(result.turn_id)
    assert "points of" not in json.dumps([e.to_dict() for e in result.events] + list(stored))


async def test_only_the_tutors_history_reads_points_and_focus(lesson: Lesson) -> None:  # noqa: F811
    store = lesson.turns.store
    session = await store.create_session("Lesson")
    question = await store.add_message(session["id"], "user", "Q")
    focus = {"kp_id": "kp-1", "relation": "teach", "points": [{"summary": "what the student said"}]}
    private = {"tm_turn_focus": focus, TURN_POINTS_METADATA_KEY: points("Q")}
    await store.add_message(
        session["id"],
        "assistant",
        "A",
        capability="tm_mastery",
        metadata=dict(private),
        parent_message_id=question,
    )
    # The history builder reads the store itself, so the summary still gets the focus.
    rows = await store.get_messages_for_context(session["id"])
    assert rows[-1]["metadata"] == private
    assert ExplanationArchive.turn_focus_note(rows) == {"kp_id": "kp-1", "relation": "teach"}
    shown = await adapt_session_store(store).reader.get_messages(session["id"])
    assert shown[-1]["content"] == "A" and shown[-1]["metadata"] == {}


async def test_imported_messages_cannot_bring_points(lesson: Lesson) -> None:  # noqa: F811
    rows = [
        {"role": "user", "content": "Q"},
        {
            "role": "assistant",
            "content": "A",
            "metadata": {
                TURN_POINTS_METADATA_KEY: points("Q"),
                "tm_turn_focus": {"kp_id": "kp-1"},
                "model": "kept",
            },
        },
    ]
    store = lesson.turns.store
    await store.import_session("imported_x", "Old", 1.0, 1.0, {}, rows)
    assert (await store.get_messages("imported_x"))[1]["metadata"] == {"model": "kept"}


# ---- which turns are listed ---------------------------------------------------------------------


def branch(turns: int) -> list[dict[str, Any]]:
    """Message ids 1, 2, 3, …; each answer has the id of its question plus one."""
    rows: list[dict[str, Any]] = []
    for number in range(1, turns + 1):
        rows += [
            {"id": 2 * number - 1, "role": "user", "content": f"Q{number}", "metadata": {}},
            {
                "id": 2 * number,
                "role": "assistant",
                "content": f"A{number}",
                "capability": "tm_mastery",
                "metadata": {TURN_POINTS_METADATA_KEY: points(f"Q{number}")},
            },
        ]
    return rows


async def test_the_last_four_turns_are_listed_even_when_the_summary_has_them() -> None:
    found = ExplanationArchive.earlier_turn_points(branch(8), {16: 2}, summarized=14)
    assert [(i["turns_ago"], i["reply_index"], i["student"]) for i in found] == [
        (4, None, "Q5"),
        (3, None, "Q6"),
        (2, None, "Q7"),
        (1, 2, ""),
    ]


async def test_older_turns_outside_the_summary_are_not_lost() -> None:
    found = ExplanationArchive.earlier_turn_points(branch(8), {}, summarized=4)
    assert [item["turns_ago"] for item in found] == [6, 5, 4, 3, 2, 1]
    assert found[0]["student"] == "Q3"


async def test_turns_without_points_still_count() -> None:
    rows = branch(3)
    rows[3]["metadata"] = {}
    # A failed turn leaves a question on its own; academic affairs' answers have no points either.
    rows.append({"id": 7, "role": "user", "content": "Q4", "metadata": {}})
    assert [
        i["turns_ago"] for i in ExplanationArchive.earlier_turn_points(rows, {}, summarized=0)
    ] == [4, 2]


async def test_a_question_with_two_answers_is_listed_once() -> None:
    rows = branch(1)
    rows.append({**rows[1], "id": 3, "metadata": {TURN_POINTS_METADATA_KEY: points("later")}})
    [item] = ExplanationArchive.earlier_turn_points(rows, {}, summarized=0)
    assert item["points"] == points("later")


async def test_long_questions_are_cut() -> None:
    rows = branch(1)
    rows[0]["content"] = "长" * 5000
    [item] = ExplanationArchive.earlier_turn_points(rows, {}, summarized=2)
    assert len(item["student"]) == 4000 and item["student"].endswith("…")


async def test_an_exchange_too_long_to_send_still_gives_its_points(lesson: Lesson) -> None:  # noqa: F811
    config = {"stub_mode": "points", "stub_points": [points("Q1")]}
    await lesson.ask("word " * 9000, config=config)
    builder = MasteryContextBuilder(lesson.turns.store)
    result = await builder.build(
        session_id=lesson.sid,
        llm_config=SimpleNamespace(model="m", context_window=16000, max_tokens=1000),
    )
    assert result.conversation_history[-1]["content"].startswith("[Tutoring history retained")
    [item] = result.earlier_turns
    assert item["reply_index"] is None and len(item["student"]) == 4000


async def test_turns_whose_summary_is_not_sent_are_listed(
    lesson: Lesson,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fails(*_args: Any, **_kwargs: Any) -> None:
        raise ValueError("no summary this time")

    monkeypatch.setattr(MasteryContextBuilder, "_summarize", fails)
    for turn in range(1, 6):
        await taught(lesson, f"Q{turn}")
    first = (await answers(lesson))[0]
    assert await lesson.turns.store.update_summary(lesson.sid, "memo " * 6000, first["id"])
    await lesson.ask("word " * 9000, config={"stub_mode": "points", "stub_points": [points("Q6")]})
    result = await MasteryContextBuilder(lesson.turns.store).build(
        session_id=lesson.sid,
        llm_config=SimpleNamespace(model="m", context_window=16000, max_tokens=1000),
    )
    assert not result.conversation_summary
    assert [item["turns_ago"] for item in result.earlier_turns] == [6, 5, 4, 3, 2, 1]
