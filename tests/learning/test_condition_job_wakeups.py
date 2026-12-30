"""Concurrent path arrivals retain their wakeups across independent worker pools."""

from __future__ import annotations

import asyncio
import threading

import pytest

from deeptutor.learning.condition_jobs import ConditionJobs
from deeptutor.learning.trait_summary_jobs import TraitSummaryJobs
from tests.learning.test_judgement_turns import output, rows
from tests.learning.test_no_course import unbound as unbound
from tests.learning.test_objective_conditions import configured as configured
from tests.learning.test_trait_summary_turns import summary_turns as summary_turns


@pytest.mark.asyncio
@pytest.mark.parametrize("separate_pool", [False, True])
async def test_hidden_path_wake_drains_recognition_after_a_judgement_only_submission(
    unbound, monkeypatch, separate_pool
):
    env = unbound
    submitted = []
    monkeypatch.setattr(
        ConditionJobs.shared(),
        "submit",
        lambda root, key, work, **kwargs: submitted.append((root, key, work, kwargs)),
    )

    def path_job():
        return next(item for item in reversed(submitted) if not item[1].startswith("trait:"))

    async def fail(_point_id):
        raise RuntimeError("synthetic first judgement failure")

    env.judge_responses.extend([fail, fail])
    first = await env.send()
    await path_job()[2]()
    assert [row["status"] for row in rows(env.store, "student_off_course_turns")] == ["done"]
    assert [row["status"] for row in rows(env.store, "mastery_judgement_queue")] == ["pending"]
    env.store._application.schedule_turn_learning_jobs(first["id"])
    root, key, judgement_only, kwargs = path_job()
    pool = ConditionJobs()
    other_pool = ConditionJobs() if separate_pool else pool
    entered, release = threading.Event(), threading.Event()

    async def paused(point_id):
        entered.set()
        assert release.wait(15)
        result = output("请讲遍历列表求最大值。")
        result["points"][0]["kp_id"] = point_id
        return result

    env.judge_responses.append(paused)
    try:
        pool.submit(root, key, judgement_only, **kwargs)
        assert await asyncio.to_thread(entered.wait, 15)
        second = await env.send()
        root_b, key_b, recognition, kwargs_b = path_job()
        assert key_b == key and recognition is not judgement_only
        other_pool.submit(root_b, key_b, recognition, **kwargs_b)
        env.store._application.schedule_turn_learning_jobs(first["id"])
        root_c, key_c, judgement_again, kwargs_c = path_job()
        assert judgement_again is not recognition and key_c == key
        other_pool.submit(root_c, key_c, judgement_again, **kwargs_c)
    finally:
        release.set()
        for current in {pool, other_pool}:
            with current._lock:
                pending = tuple(current._pending)
            await asyncio.gather(*(asyncio.wrap_future(future) for future in pending))
            current._pool.shutdown(wait=True)
    assert {
        row["turn_id"]: row["status"] for row in rows(env.store, "student_off_course_turns")
    } == {first["id"]: "done", second["id"]: "done"}
    assert {row["turn_id"] for row in rows(env.store, "off_course_learning_records")} == {
        first["id"],
        second["id"],
    }
    assert [row["status"] for row in rows(env.store, "mastery_judgement_queue")] == ["judged"] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("separate_pool", [False, True])
async def test_busy_path_serializes_instead_of_dropping_concurrent_wakeup(tmp_path, separate_pool):
    first_pool = ConditionJobs()
    second_pool = ConditionJobs() if separate_pool else first_pool
    entered = threading.Event()
    release = threading.Event()
    effects = []

    async def first():
        if effects:
            effects.append("second")
            return
        effects.append("first")
        entered.set()
        assert release.wait(10), "test did not release the path worker"

    try:
        first_pool.submit(tmp_path, "student:path", first, coalesce=True)
        assert await asyncio.to_thread(entered.wait, 10)
        for _ in range(20):
            second_pool.submit(tmp_path, "student:path", first, coalesce=True)
        other_done = threading.Event()

        async def unrelated():
            other_done.set()

        second_pool.submit(tmp_path, "student:other-path", unrelated)
        assert await asyncio.to_thread(other_done.wait, 10)
        release.set()
        for pool in {first_pool, second_pool}:
            with pool._lock:
                pending = tuple(pool._pending)
            await asyncio.gather(*(asyncio.wrap_future(future) for future in pending))
        assert effects == ["first", "second"]
    finally:
        release.set()
        for pool in {first_pool, second_pool}:
            pool._pool.shutdown(wait=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("separate_pool", [False, True])
async def test_busy_trait_lock_does_not_replay_an_old_conversation_closure(
    summary_turns, monkeypatch, separate_pool
):
    from functools import partial

    world = summary_turns
    pool = ConditionJobs()
    other_pool = ConditionJobs() if separate_pool else pool
    entered = threading.Event()
    release = threading.Event()
    batches = []

    async def summarize(batch):
        batches.append(batch.session_id)
        entered.set()
        assert release.wait(10)
        return True

    monkeypatch.setattr(
        "deeptutor.learning.trait_summary_jobs.TraitSummaryJobs",
        partial(TraitSummaryJobs, summarize=summarize),
    )
    for _ in range(10):
        world.send("session-a")
    root, key, closure_a, kwargs_a = next(
        item for item in reversed(world.scheduled) if item[1].startswith("trait:")
    )
    try:
        assert not kwargs_a.get("coalesce", False)
        pool.submit(root, key, closure_a, **kwargs_a)
        assert await asyncio.to_thread(entered.wait, 10)
        world.send("session-b")
        root_b, key_b, closure_b, kwargs_b = next(
            item for item in reversed(world.scheduled) if item[1].startswith("trait:")
        )
        assert closure_a is not closure_b and key == key_b
        assert not kwargs_b.get("coalesce", False)
        other_pool.submit(root_b, key_b, closure_b, **kwargs_b)
    finally:
        release.set()
        for current in {pool, other_pool}:
            with current._lock:
                pending = tuple(current._pending)
            await asyncio.gather(*(asyncio.wrap_future(future) for future in pending))
            current._pool.shutdown(wait=True)
    assert batches == ["session-a"]
    assert [
        (row["session_id"], row["status"])
        for row in world.rows()
        if row["session_id"] == "session-b"
    ] == [("session-b", "pending")]
