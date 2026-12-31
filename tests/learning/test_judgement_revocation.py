"""Late model output cannot restore revoked learning sources."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.learning_ingest import LearningIngestBuffer
from deeptutor.learning.session_cleanup import AcademicSessionCleanup
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.services.session.events import SessionEvent
from tests.acceptance.course_identity.harness import _block_external_sockets
from tests.learning.test_condition_turns import learning_turn as learning_turn
from tests.learning.test_condition_turns import wait_for_conditions
from tests.learning.test_judgement_turns import output, rows
from tests.learning.test_no_course import unbound as unbound
from tests.learning.test_objective_conditions import CONDITIONS, PASS
from tests.learning.test_objective_conditions import configured as configured


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["delete_turn", "delete_session", "regenerate"])
async def test_paused_unbound_judgement_cannot_restore_revoked_evidence_or_claims(unbound, action):
    env = unbound
    entered, release = asyncio.Event(), asyncio.Event()

    async def paused(point_id):
        entered.set()
        await release.wait()
        result = output("请讲遍历列表求最大值。")
        result["points"][0]["kp_id"] = point_id
        result["self_reports"] = [
            {"kp_id": point_id, "index": None, "quote": "请讲遍历列表求最大值。"}
        ]
        return result

    env.judge_responses.append(paused)
    first = await env.send()
    draining = asyncio.create_task(env.drain())
    try:
        async with asyncio.timeout(15):
            await entered.wait()
        if action == "delete_session":
            env.chat.deletions.registry.subscribe(
                SessionEvent.deleted,
                AcademicSessionCleanup(env.store.scope, lambda: env.store),
                subscriber_id="academic",
            )
            env.chat.deletions.set_consumer_enabled(subscriber_id="academic", enabled=True)
            assert await env.application.delete_session(env.session["id"])
        elif action == "delete_turn":
            messages = await env.chat.get_messages(env.session["id"])
            result = await env.chat.delete_turn_by_message(env.session["id"], messages[0]["id"])
            assert result["deleted"]
        else:
            env.script({"conditions": CONDITIONS}, PASS)
            _, replacement = await env.application.regenerate_last_turn(env.session["id"])
            task = env.runtime._executions[replacement["id"]].task
            async with asyncio.timeout(15):
                events = [
                    event
                    async for event in env.application.subscribe_turn(
                        replacement["id"], after_seq=0
                    )
                ]
                await task
            assert any(event["type"] == "done" for event in events)
    finally:
        release.set()
        async with asyncio.timeout(15):
            await draining
    for table in (
        "condition_records",
        "student_condition_self_reports",
        "condition_misconceptions",
        "off_course_learning_records",
        "student_off_course_turns",
        "mastery_judgement_queue",
        "mastery_judgement_runs",
    ):
        assert all(row["turn_id"] != first["id"] for row in rows(env.store, table)), table
    if action == "regenerate":
        assert [
            (row["turn_id"], row["success"]) for row in rows(env.store, "mastery_judgement_runs")
        ] == [(replacement["id"], 1)]
    else:
        assert rows(env.store, "condition_mastery_states") == []


@pytest.mark.asyncio
async def test_post_commit_scheduling_query_failure_does_not_reclassify_ingest(
    unbound, monkeypatch
):
    env = unbound
    first = await env.send()

    def unavailable(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic pending path read failure")

    monkeypatch.setattr(TeachingRepository, "pending_learning_paths", unavailable)
    buffer = LearningIngestBuffer.for_request(env.payloads[0], {}, "")
    buffer.accept(
        {
            "schema": "tm.learning_event.v6",
            "session_id": env.session["id"],
            "turn_id": first["id"],
            "course_id": None,
            "seq": 0,
            "event_type": "turn_focus",
            "kp_id": None,
            "payload": {"points": [], "navigation": "none"},
        }
    )
    await buffer.flush("done")
    assert [
        (row["ingest_status"], row["ingest_error"]) for row in rows(env.store, "tm_turn_records")
    ] == [("ok", "")]
    assert len(rows(env.store, "tm_events")) == 1
    assert [row["status"] for row in rows(env.store, "student_off_course_turns")] == ["pending"]


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked_source", ["earlier", "current"])
@pytest.mark.parametrize("verdict", ["not_met", "no_evidence"])
async def test_late_revision_checks_both_the_earlier_source_and_current_judgement(
    learning_turn, monkeypatch, revoked_source, verdict
):
    _block_external_sockets(monkeypatch)

    async def no_traits(*_args):
        return '{"new_traits":[],"counterexamples":[],"confirmed_alternatives":[]}'

    monkeypatch.setattr("deeptutor.learning.trait_summary.TraitSummarizer._call_model", no_traits)
    store, course, send, (script, _) = learning_turn
    script({"conditions": CONDITIONS}, PASS)
    send.responses.append(output("首轮步骤"))
    first = await send("首轮步骤")
    await wait_for_conditions()
    original = rows(store, "condition_records")
    other = await send.chat.create_session(title="编的后续对话")
    CourseStore(store).resolve(other["id"], course.course_id)
    loop = asyncio.get_running_loop()
    entered = loop.create_future()
    release = None

    async def paused(_):
        nonlocal release
        release = asyncio.get_running_loop().create_future()
        loop.call_soon_threadsafe(entered.set_result, None)
        await release
        revised = output("后续比较")
        revised["points"][0]["criteria"][0].update(
            {
                "session_id": send.session["id"],
                "turn_id": first["id"],
                "verdict": "not_met",
                "independent": None,
                "quote": "首轮步骤",
            }
        )
        if verdict == "no_evidence":
            revised["points"][0]["criteria"][0].update(
                {
                    "verdict": "no_evidence",
                    "quote": None,
                    "evidence": None,
                    "next_check": None,
                }
            )
        return revised

    send.responses.extend(
        [
            {"_read": {"session_id": send.session["id"], "turn_id": first["id"]}},
            paused,
        ]
    )
    second = await send("后续比较", session_id=other["id"])
    try:
        async with asyncio.timeout(15):
            await entered
        target = send.session["id"] if revoked_source == "earlier" else other["id"]
        messages = await send.chat.get_messages(target)
        result = await send.chat.delete_turn_by_message(target, messages[0]["id"])
        assert result["deleted"]
    finally:
        if release is not None:
            release.get_loop().call_soon_threadsafe(release.set_result, None)
        await wait_for_conditions()
    records = rows(store, "condition_records")
    if revoked_source == "earlier":
        assert all(row["turn_id"] != first["id"] for row in records)
    else:
        assert records == original
        assert all(row["turn_id"] != second["id"] for row in records)
