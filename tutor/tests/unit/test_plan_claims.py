"""Running a plan's claims: what is reused, what is left out, and how long it may take."""

import asyncio
import concurrent.futures
import json
import pathlib
import threading
from unittest.mock import patch

from plans import claim
import pytest
from virtual_time import ManualClock

from tm.services import plan_claims as pc
from tm.services.calculation.types import Evidence, Result
from tm.services.dialogue_planner import PLANNER_BUDGET_RESERVE_SECONDS, CalculationChecker

SAMPLE = pathlib.Path(__file__).parents[1] / "fixtures/teaching_plans/laplace-sigma.json"


class Engine:
    """An engine whose first workers rendezvous when concurrency is under test."""

    def __init__(self, together=False, verdicts=None):
        self.together, self.verdicts = together, verdicts or {}
        self.seen, self.timeouts, self.most, self._now, self._lock = [], [], 0, 0, threading.Lock()
        self.ready = threading.Event()

    def __call__(self, problem, *, timeout_seconds, symbolic_budget_seconds):
        left = json.dumps(problem)
        with self._lock:
            self.seen.append(left)
            self.timeouts.append(timeout_seconds)
            self._now += 1
            self.most = max(self.most, self._now)
            if self._now == pc.CHECKS_AT_ONCE:
                self.ready.set()
        if self.together:
            assert self.ready.wait(5), "the shared calculation slots did not fill"
        with self._lock:
            self._now -= 1
        verdict = next((v for part, v in self.verdicts.items() if part in left), "成立")
        return Result(verdict, [Evidence("engine", verdict, "counterexample x=1")])


def run(runner, claims, **kwargs):
    return asyncio.run(runner.run(claims, **kwargs))


def sums(count, start=1):
    return [claim(f"x+{n}", f"{n}+x", x="real") for n in range(start, start + count)]


def verdicts(results):
    return [result.verdict for result in results]


def test_only_a_changed_claim_runs_again():
    engine = Engine()
    runner = pc.ClaimRunner(verify_fn=engine)
    claims = sums(3)
    run(runner, claims)
    claims[1] = claim("x", "x", x="real")
    assert verdicts(run(runner, claims)) == ["holds"] * 3 and len(engine.seen) == 4
    assert [(row["claims"], row["started"]) for row in runner.runs] == [(3, 3), (3, 1)]


def test_a_failed_claim_carries_its_counterexample():
    runner = pc.ClaimRunner(verify_fn=Engine(verdicts={"x+2": "不成立", "x+3": "无法判断"}))
    results = run(runner, sums(3))
    assert verdicts(results) == ["holds", "fails", "cannot tell"]
    assert str(results[1]) == "fails (counterexample x=1)"
    assert "x+2" not in json.dumps(runner.runs) and runner.runs[0]["results"]["fails"] == 1


def test_a_claim_that_cannot_be_read_is_told_and_does_not_run():
    engine = Engine()
    results = run(pc.ClaimRunner(verify_fn=engine), [{"lhs": "x"}, "x = x", *sums(1)])
    assert verdicts(results) == ["not read", "not read", "holds"] and len(engine.seen) == 1


def test_a_plan_runs_no_more_than_its_share_of_claims():
    engine = Engine()
    results = run(pc.ClaimRunner(verify_fn=engine), sums(pc.MAX_CLAIMS_PER_PLAN + 2))
    assert verdicts(results)[-3:] == ["holds", "not run", "not run"]
    assert len(engine.seen) == pc.MAX_CLAIMS_PER_PLAN


def test_plans_checked_at_the_same_time_share_the_slots():
    engine = Engine(together=True)

    async def together():
        runners = [pc.ClaimRunner(verify_fn=engine) for _ in range(3)]
        await asyncio.gather(*(runner.run(sums(3, 10 * n)) for n, runner in enumerate(runners)))

    asyncio.run(together())
    assert len(engine.seen) == 9 and engine.most == pc.CHECKS_AT_ONCE


@pytest.mark.parametrize("through", ["limit", "deadline"])
def test_what_does_not_run_in_time_is_not_run_and_can_run_later(monkeypatch, through):
    clock = ManualClock().install(monkeypatch, pc)
    # Both slots read the time before either check moves it, and neither returns before both
    # have, so the clock stands at exactly 0.7 whichever thread the pool runs first.
    started_together = threading.Barrier(pc.CHECKS_AT_ONCE, timeout=5)
    finished_together = threading.Barrier(pc.CHECKS_AT_ONCE, timeout=5)

    def engine(*_args, **_kwargs):
        started_together.wait()
        clock.advance(0.35)
        finished_together.wait()
        return Result("成立", [])

    runner = pc.ClaimRunner(verify_fn=engine)
    monkeypatch.setattr(pc, "CLAIM_SECONDS", 0.7 if through == "limit" else 8.0)
    started = clock.monotonic()
    results = run(runner, sums(6), **({"deadline": started + 0.7} if through == "deadline" else {}))
    assert clock.monotonic() - started == pytest.approx(0.7)
    assert "not run" in verdicts(results) and "fails" not in verdicts(results)
    monkeypatch.setattr(pc, "CLAIM_SECONDS", 8.0)
    assert set(verdicts(run(runner, sums(6)))) <= {"holds", "cannot tell"}


def test_a_check_the_planner_asked_for_waits_for_the_same_slots():
    engine = Engine(together=True)

    async def together():
        checkers = [CalculationChecker(verify_fn=engine) for _ in range(3)]
        await asyncio.gather(
            pc.ClaimRunner(verify_fn=engine).run(sums(4)),
            *(checker.invoke(json.dumps(claim("x", "x", x="real"))) for checker in checkers))

    asyncio.run(together())
    assert len(engine.seen) == 7 and engine.most == pc.CHECKS_AT_ONCE


def test_a_check_that_gets_no_slot_in_time_never_starts(monkeypatch):
    import tm.services.dialogue_planner as dp

    clock = ManualClock().install(monkeypatch, pc, dp)
    entered = threading.Barrier(pc.CHECKS_AT_ONCE + 1)
    release = threading.Event()
    seen = []

    def engine(problem, **_limits):
        seen.append(problem)
        entered.wait(timeout=5)
        assert release.wait(5)
        return Result("成立", [])

    async def crowded():
        with patch.object(asyncio.get_running_loop(), "time", clock.monotonic):
            claims = asyncio.create_task(pc.ClaimRunner(verify_fn=engine).run(sums(pc.CHECKS_AT_ONCE)))
            await asyncio.to_thread(entered.wait, 5)
            deadline = clock.monotonic() + PLANNER_BUDGET_RESERVE_SECONDS + 0.1
            checker = asyncio.create_task(CalculationChecker(verify_fn=engine).invoke(
                json.dumps(claim("x", "x", x="real")), deadline=deadline))
            # Let the checker submit its work and register its timeout before moving the clock.
            await asyncio.sleep(0)
            clock.advance(0.2)
            try:
                return await checker
            finally:
                release.set()
                await claims

    assert asyncio.run(crowded())["verdict"] == "cannot tell"
    assert len(seen) == pc.CHECKS_AT_ONCE


@pytest.mark.parametrize("seconds, runs", [(1.0, 2), (pc.CLAIM_SECONDS, 1)])
def test_a_claim_cut_short_runs_again_and_one_that_had_its_full_time_does_not(monkeypatch, seconds, runs):
    clock = ManualClock().install(monkeypatch, pc)
    seen = []

    def slow(problem, **_limits):
        seen.append(problem)
        return Result("无法判断", [Evidence("sympy", "无法判断", "timeout")])

    runner = pc.ClaimRunner(verify_fn=slow)
    for _ in range(2):
        (result,) = run(runner, sums(1), deadline=clock.monotonic() + seconds)
        assert result.verdict == "cannot tell"
    assert len(seen) == runs


def test_a_result_that_came_too_late_is_not_kept(monkeypatch):
    clock = ManualClock().install(monkeypatch, pc)
    entered, release = threading.Event(), threading.Event()

    def late(_problem, **_limits):
        entered.set()
        assert release.wait(5)
        return Result("成立", [])

    runner = pc.ClaimRunner(verify_fn=late)
    async def expires():
        with patch.object(asyncio.get_running_loop(), "time", clock.monotonic):
            task = asyncio.create_task(runner.run(sums(1), deadline=clock.monotonic() + 0.4))
            await asyncio.to_thread(entered.wait, 5)
            clock.advance(0.6)
            try:
                return await task
            finally:
                release.set()

    (result,) = asyncio.run(expires())
    assert str(result) == "cannot tell (it took too long)"
    assert verdicts(run(runner, sums(1))) == ["holds"]


@pytest.mark.parametrize("deadline_offset", [-1.0, 0.0], ids=["expired", "at-deadline"])
def test_no_time_left_starts_nothing(monkeypatch, deadline_offset):
    clock = ManualClock().install(monkeypatch, pc)
    engine = Engine()
    runner = pc.ClaimRunner(verify_fn=engine)
    # A submitted worker need not finish before a zero-time wait returns.
    pending = concurrent.futures.Future()
    pending.set_running_or_notify_cancel()
    with patch.object(pc.CHECK_POOL, "submit", return_value=pending) as submit:
        try:
            results = run(runner, sums(2), deadline=clock.monotonic() + deadline_offset)
        finally:
            pending.set_result(pc.NOT_RUN_TIME)
        assert [str(result) for result in results] == ["not run (no time left for it)"] * 2
        assert all(not result.final for result in results)
        submit.assert_not_called()
    assert engine.seen == []
    assert runner.runs[0]["started"] == 0
    assert runner.runs[0]["results"] == {"not run": 2}
    assert verdicts(run(runner, sums(2))) == ["holds"] * 2
    assert len(engine.seen) == 2
    assert runner.runs[1]["started"] == 2


def test_expired_deadline_reuses_cached_results_without_submitting_new_claims(monkeypatch):
    clock = ManualClock().install(monkeypatch, pc)
    engine = Engine()
    runner = pc.ClaimRunner(verify_fn=engine)
    assert verdicts(run(runner, sums(1))) == ["holds"]
    with patch.object(pc.CHECK_POOL, "submit", side_effect=AssertionError("expired submission")):
        results = run(runner, sums(2), deadline=clock.monotonic() - 1)
    assert [str(result) for result in results] == ["holds", "not run (no time left for it)"]
    assert len(engine.seen) == 1
    assert runner.runs[-1]["started"] == 0
    assert verdicts(run(runner, sums(2))) == ["holds"] * 2
    assert len(engine.seen) == 2
    assert [row["started"] for row in runner.runs] == [1, 0, 1]


def test_deadline_during_submission_leaves_remaining_claims_unsubmitted(monkeypatch):
    clock = ManualClock().install(monkeypatch, pc)
    engine = Engine()
    runner = pc.ClaimRunner(verify_fn=engine)

    def submit(check, problem, stop):
        future = concurrent.futures.Future()
        future.set_result(check(problem, stop))
        clock.advance(1.0)
        return future

    with patch.object(pc.CHECK_POOL, "submit", side_effect=submit) as submitted:
        results = run(runner, sums(3), deadline=clock.monotonic() + 1.0)
        assert submitted.call_count == 1
    assert [str(result) for result in results] == [
        "holds", "not run (no time left for it)", "not run (no time left for it)"
    ]
    assert [result.final for result in results] == [True, False, False]
    assert len(engine.seen) == 1
    assert runner.runs[0]["started"] == 1
    assert runner.runs[0]["results"] == {"holds": 1, "not run": 2}
    assert verdicts(run(runner, sums(3))) == ["holds"] * 3
    assert len(engine.seen) == 3
    assert [row["started"] for row in runner.runs] == [1, 2]


def test_a_cancelled_turn_starts_no_further_claim():
    entered = threading.Barrier(pc.CHECKS_AT_ONCE + 1)
    release = threading.Event()
    seen = []

    def engine(problem, **_limits):
        seen.append(problem)
        entered.wait(timeout=5)
        assert release.wait(5)
        return Result("成立", [])

    async def cancelled():
        task = asyncio.create_task(pc.ClaimRunner(verify_fn=engine).run(sums(8)))
        await asyncio.to_thread(entered.wait, 5)
        try:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
            # Joining a sentinel proves the pool has drained cancelled work.
            await asyncio.wrap_future(pc.CHECK_POOL.submit(lambda: None))

    asyncio.run(cancelled())
    assert len(seen) == pc.CHECKS_AT_ONCE


def test_an_engine_that_breaks_says_nothing_about_the_claim():
    def broken(*_args, **_kwargs):
        raise OSError("SYNTH")

    (result,) = run(pc.ClaimRunner(verify_fn=broken), sums(1))
    assert result.verdict == "cannot tell" and "SYNTH" not in str(result)


def test_with_calculation_switched_off_nothing_runs_and_nothing_fails():
    engine = Engine()
    assert verdicts(run(pc.ClaimRunner(verify_fn=engine, enabled=False), sums(2))) == ["not run"] * 2
    assert engine.seen == []


def test_the_worked_plans_claims_are_not_refuted_and_a_wrong_sign_is():
    points = json.loads(SAMPLE.read_text(encoding="utf-8"))["points"]
    claims = {point["id"]: [claim for line in point["notes"] for claim in line["run"]] for point in points}
    wrong = dict(claims["3"][0], rhs="exp(-s*t)*exp(I*w*t)")
    results = run(pc.ClaimRunner(), [claims["3"][0], claims["6"][0], wrong])
    # The integral has a complex exponent, which the engines often cannot decide; it must not be refuted.
    assert verdicts(results)[1] in ("holds", "cannot tell")
    assert verdicts(results)[::2] == ["holds", "fails"] and "counterexample" in results[2].detail


def test_claims_that_can_be_slow_wait_for_the_others(monkeypatch):
    # With one slot the order of the calls is the order of the claims.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(pc, "CHECK_POOL", pool)
        engine = Engine()
        slow = claim("integrate(x,x,0,1)", "1/2"), claim("summ(1/k**2,k,1,oo)", "pi**2/6")
        results = run(pc.ClaimRunner(verify_fn=engine), [*slow, claim("1+1", "2")])
    assert verdicts(results) == ["holds"] * 3
    assert ["1+1" in engine.seen[0], "integrate" in engine.seen[1], "summ" in engine.seen[2]] == [True] * 3
