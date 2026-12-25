"""Running a plan's claims: what is reused, what is left out, and how long it may take."""

import asyncio
import concurrent.futures
import json
import pathlib
import threading
import time

import pytest
from plans import claim

from tm.services import plan_claims as pc
from tm.services.calculation.types import Evidence, Result
from tm.services.dialogue_planner import PLANNER_BUDGET_RESERVE_SECONDS, CalculationChecker

SAMPLE = pathlib.Path(__file__).parents[1] / "fixtures/teaching_plans/laplace-sigma.json"


class Engine:
    """Stands in for ``verify``; ``seconds`` is how long each claim takes."""

    def __init__(self, seconds=0.0, verdicts=None):
        self.seconds, self.verdicts = seconds, verdicts or {}
        self.seen, self.timeouts, self.most, self._now, self._lock = [], [], 0, 0, threading.Lock()

    def __call__(self, problem, *, timeout_seconds, symbolic_budget_seconds):
        left = json.dumps(problem)
        with self._lock:
            self.seen.append(left)
            self.timeouts.append(timeout_seconds)
            self._now += 1
            self.most = max(self.most, self._now)
        time.sleep(min(self.seconds, timeout_seconds))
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
    engine = Engine(0.05)

    async def together():
        runners = [pc.ClaimRunner(verify_fn=engine) for _ in range(3)]
        await asyncio.gather(*(runner.run(sums(3, 10 * n)) for n, runner in enumerate(runners)))

    asyncio.run(together())
    assert len(engine.seen) == 9 and engine.most == pc.CHECKS_AT_ONCE


@pytest.mark.parametrize("through", ["limit", "deadline"])
def test_what_does_not_run_in_time_is_not_run_and_can_run_later(monkeypatch, through):
    engine = Engine(0.35)
    runner = pc.ClaimRunner(verify_fn=engine)
    if through == "limit":
        monkeypatch.setattr(pc, "CLAIM_SECONDS", 0.7)
    started = time.monotonic()
    results = run(runner, sums(6), **({"deadline": started + 0.7} if through == "deadline" else {}))
    assert time.monotonic() - started < 1.5
    assert "not run" in verdicts(results) and "fails" not in verdicts(results)
    monkeypatch.undo()
    engine.seconds = 0
    assert set(verdicts(run(runner, sums(6)))) <= {"holds", "cannot tell"}


def test_a_check_the_planner_asked_for_waits_for_the_same_slots():
    engine = Engine(0.05)

    async def together():
        checkers = [CalculationChecker(verify_fn=engine) for _ in range(3)]
        await asyncio.gather(
            pc.ClaimRunner(verify_fn=engine).run(sums(4)),
            *(checker.invoke(json.dumps(claim("x", "x", x="real"))) for checker in checkers))

    asyncio.run(together())
    assert len(engine.seen) == 7 and engine.most == pc.CHECKS_AT_ONCE


def test_a_check_that_gets_no_slot_in_time_never_starts():
    engine = Engine(0.4)

    async def crowded():
        claims = asyncio.create_task(pc.ClaimRunner(verify_fn=engine).run(sums(pc.CHECKS_AT_ONCE)))
        await asyncio.sleep(0.05)
        deadline = time.monotonic() + PLANNER_BUDGET_RESERVE_SECONDS + 0.1
        result = await CalculationChecker(verify_fn=engine).invoke(json.dumps(claim("x", "x", x="real")), deadline=deadline)
        await claims
        return result

    assert asyncio.run(crowded())["verdict"] == "cannot tell"
    assert len(engine.seen) == pc.CHECKS_AT_ONCE


@pytest.mark.parametrize("seconds, runs", [(1.0, 2), (pc.CLAIM_SECONDS, 1)])
def test_a_claim_cut_short_runs_again_and_one_that_had_its_full_time_does_not(seconds, runs):
    seen = []

    def slow(problem, **_limits):
        seen.append(problem)
        return Result("无法判断", [Evidence("sympy", "无法判断", "timeout")])

    runner = pc.ClaimRunner(verify_fn=slow)
    for _ in range(2):
        (result,) = run(runner, sums(1), deadline=time.monotonic() + seconds)
        assert result.verdict == "cannot tell"
    assert len(seen) == runs


def test_a_result_that_came_too_late_is_not_kept():
    seconds = [0.6, 0]

    def late(_problem, **_limits):
        time.sleep(seconds.pop(0))
        return Result("成立", [])

    runner = pc.ClaimRunner(verify_fn=late)
    (result,) = run(runner, sums(1), deadline=time.monotonic() + 0.4)
    assert str(result) == "cannot tell (it took too long)"
    assert verdicts(run(runner, sums(1))) == ["holds"]


def test_no_time_left_starts_nothing():
    engine = Engine()
    results = run(pc.ClaimRunner(verify_fn=engine), sums(2), deadline=time.monotonic() - 1)
    assert verdicts(results) == ["not run"] * 2 and engine.seen == []


def test_a_cancelled_turn_starts_no_further_claim():
    engine = Engine(0.2)

    async def cancelled():
        task = asyncio.create_task(pc.ClaimRunner(verify_fn=engine).run(sums(8)))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.4)

    asyncio.run(cancelled())
    assert len(engine.seen) <= pc.CHECKS_AT_ONCE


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
