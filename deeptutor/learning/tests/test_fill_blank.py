"""Own tests for the math fill-in-the-blank deterministic check; complements the frozen gates."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import os
import threading
import time
from types import SimpleNamespace

import pytest

from deeptutor.learning import fill_blank as fb
from deeptutor.learning import semantic_assessment as sa
from deeptutor.learning.models import PendingQuestion


def blank(expected, accepted=(), prompt="f(x)=____"):
    return PendingQuestion(
        question_id="q1",
        knowledge_point_id="kp1",
        module_id="m",
        prompt=prompt,
        question_type="short",
        expected_answer=expected,
        accepted_answers=list(accepted),
    )


@pytest.mark.parametrize(
    "standard,answer",
    [("x^2", "x²"), ("1/2", "½"), ("(x+1)^2", "x^2+2*x+1"), ("2x", "x*2"), ("\\frac{1}{2}", "0.5")],
)
def test_equivalent_forms_are_correct(standard, answer):
    assert fb.decide([standard], answer).verdict == "correct"


def test_only_pure_rational_literals_are_incorrect():
    assert fb.decide(["3"], "4").verdict == "incorrect"
    assert fb.decide(["x"], "y").verdict is None


def test_any_accepted_answer_matches():
    assert fb.decide(["x", "2"], "2.0").verdict == "correct"


def test_single_item_path_exact_with_reason():
    verdict, reason = sa.exact_with_reason(blank("x^2"), "x")
    assert verdict is None and reason == "not_equal_nonliteral"
    verdict, reason = sa.exact_with_reason(blank("x^2"), "x²")
    assert verdict.result == "correct" and reason is None


def test_item_fallback_reason_hides_not_fill_blank():
    assert sa.item_fallback_reason("not_fill_blank") is None
    assert sa.item_fallback_reason(None) is None
    assert sa.item_fallback_reason("timeout") == "timeout"


@pytest.mark.wall_clock
def test_batch_path_runs_concurrently_and_off_the_loop():
    slow = "(x+y+z+1)^60*(x+y+z+2)^60*(x+y+z+3)^60"
    slow_answer = "(x+y+z+1)^60*(x+y+z+2)^60*(x+y+z+4)^60"

    async def main():
        ticks = 0
        stop = False

        async def ticker():
            nonlocal ticks
            while not stop:
                await asyncio.sleep(0)
                ticks += 1

        task = asyncio.create_task(ticker())
        start = time.monotonic()  # noqa: TID251 -- this test verifies the real worker timeout budget.
        a, b = await asyncio.gather(
            sa.exact_with_reason_async(blank(slow), slow_answer),
            sa.exact_with_reason_async(blank("x^2"), "x"),
        )
        elapsed = time.monotonic() - start  # noqa: TID251 -- this test verifies the real worker timeout budget.
        stop = True
        await task
        return a, b, ticks, elapsed

    (slow_result, quick_result, ticks, elapsed) = asyncio.run(main())
    assert slow_result == (None, "timeout")
    assert quick_result == (None, "not_equal_nonliteral")
    assert ticks >= 20  # the loop kept running during the ~2 s wait
    assert elapsed < fb.TIMEOUT_S + 1.5


def test_unexpected_decide_error_falls_back(monkeypatch):
    def boom(standards, answer):
        raise RuntimeError("boom")

    monkeypatch.setattr(fb, "decide", boom)
    assert sa.exact_with_reason(blank("x^2"), "x") == (None, "timeout")


def test_text_blank_is_text_answer():
    assert sa.exact_with_reason(blank("一致连续", prompt="____ 性质"), "一致连续") == (
        None,
        "text_answer",
    )


# --- misjudged-correct inputs, form requirement, resource limits -------------------------

MISJUDGED = [
    # (standards, answer, expected reason)
    (["2\\frac{1}{2}"], "1", "ambiguous_juxtaposition"),
    (["5/2"], "2\\frac12", "ambiguous_juxtaposition"),
    (["5/2"], "5 ½", "ambiguous_juxtaposition"),
    (["5"], "1·5", "ambiguous_juxtaposition"),
    (["1"], "0^0", "domain_dependent"),
    (["1"], "x^0", "domain_dependent"),
    (["1"], "x/x", "domain_dependent"),
    (["x+1"], "(x^2-1)/(x-1)", "domain_dependent"),
    (["x"], "sqrt(x)^2", "domain_dependent"),
    (["-x"], "sqrt(-x)*sqrt(-x)", "domain_dependent"),
    (["-1"], "sqrt(-1)^2", "domain_dependent"),
    (["x"], "exp(log(x,exp(1)))", "log_no_base"),
    (["8x"], "2^3x", "ambiguous_juxtaposition"),
    (["x/2"], "x^1/2", "ambiguous_juxtaposition"),
    (["sqrt(2)*x"], "√2x", "ambiguous_juxtaposition"),
    (["sqrt(2)*x"], "\\sqrt2x", "ambiguous_juxtaposition"),
    (["3"], "log(8,2)", "log_no_base"),
    (["f*x"], "f(x)", "ambiguous_juxtaposition"),
    (["12"], "1₂", "normalize_unsupported"),
    (["1"], "①", "normalize_unsupported"),
    (["1/3"], "0.33", "numeric_only"),
    (["0.5"], "0.25", "numeric_only"),
]


@pytest.mark.parametrize("standards,answer,reason", MISJUDGED)
def test_misjudged_correct_inputs_defer(standards, answer, reason):
    decision = fb.decide(standards, answer)
    assert (decision.verdict, decision.reason) == (None, reason)


def test_integer_and_fraction_literals_still_judged_incorrect():
    assert fb.decide(["1/3"], "1/2").verdict == "incorrect"
    assert fb.decide(["3"], "4").verdict == "incorrect"


@pytest.mark.parametrize(
    "prompt,expected",
    [("展开 (x+1)^2 = ____", True), ("Factor x^2-1 = ____", True), ("f(x)=____", False)],
)
def test_requires_form(prompt, expected):
    assert fb.requires_form(prompt) is expected


def test_form_required_same_form_only():
    assert fb.decide(["x^2+2x+1"], "(x+1)^2", require_form=True).reason == "form_required"
    assert fb.decide(["x^2+2x+1"], "2x+x^2+1", require_form=True).verdict == "correct"
    assert fb.decide(["x^2+2x+1"], "(x+1)^2").verdict == "correct"
    question = blank("x^2+2x+1", prompt="展开 (x+1)^2 = ____")
    assert sa.exact_with_reason(question, "(x+1)^2") == (None, "form_required")


def test_memory_limit_stops_runaway_child():
    assert fb._run_bounded(lambda: len(bytearray(3 * 1024**3))) is None


def test_worker_start_failure_leaks_no_fd(monkeypatch):
    def boom(*args, **kwargs):
        raise OSError(11, "EAGAIN")

    fb._shutdown_pool()  # idle workers would hide the failure
    before = len(os.listdir("/proc/self/fd"))
    monkeypatch.setattr(fb, "_Worker", boom)
    assert fb.decide(["x+1"], "1+x").reason == "timeout"
    monkeypatch.undo()
    assert len(os.listdir("/proc/self/fd")) == before


def test_high_fd_numbers_work():
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(4096, hard), hard))
    held = [os.open("/dev/null", os.O_RDONLY) for _ in range(1100)]
    try:
        assert fb.decide(["x+1"], "1+x").verdict == "correct"
    finally:
        for fd in held:
            os.close(fd)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


@pytest.mark.parametrize("overrun", [0.0, 0.01])
def test_queue_wait_is_bounded_and_reports_busy(monkeypatch, overrun):
    monkeypatch.setattr(fb, "POOL_SIZE", 1)
    monkeypatch.setattr(fb, "QUEUE_WAIT_S", 0.3)
    assert fb._acquire_slot()
    try:
        clock = SimpleNamespace(now=0.0)

        def wait(timeout):
            clock.now += timeout + overrun

        with monkeypatch.context() as patch:
            patch.setattr(fb, "time", SimpleNamespace(monotonic=lambda: clock.now))
            patch.setattr(fb._POOL, "wait", wait)
            decision = fb.decide(["x+1"], "1+x")
        assert (decision.verdict, decision.reason) == (None, "busy")
        assert clock.now == 0.3 + overrun
    finally:
        fb._release_slot()
    assert fb.decide(["x+1"], "1+x").verdict == "correct"


def test_queue_wait_does_not_count_against_compute_budget(monkeypatch):
    """A caller that waits for the slot still gets the full computation budget afterwards."""
    monkeypatch.setattr(fb, "POOL_SIZE", 1)
    monkeypatch.setattr(fb, "QUEUE_WAIT_S", 5.0)
    assert fb._acquire_slot()
    releaser = threading.Timer(1.0, fb._release_slot)
    releaser.start()
    try:
        assert fb.decide(["x+1"], "1+x").verdict == "correct"
    finally:
        releaser.join()


def test_pool_recovers_after_timeout_kill():
    assert fb.decide(["(x+y+z+1)^60*(x+y+z+2)^60*(x+y+z+3)^60"], "(x+y+z+1)^60*(x+y+z+2)^60*(x+y+z+4)^60").reason == "timeout"
    assert fb.decide(["x+1"], "1+x").verdict == "correct"


def test_patched_seam_uses_legacy_fork(monkeypatch):
    monkeypatch.setattr(fb, "_path_b_parse", lambda text: __import__("sympy").Integer(7))
    assert fb._hooks_patched() is True
    assert fb.decide(["x+1"], "x+1").reason == "path_disagree"


def test_worker_uses_pristine_code_when_not_patched():
    assert fb._hooks_patched() is False


def test_fallback_reasons_cover_every_routing_code():
    assert len(fb.FALLBACK_REASONS) == 20
    assert {"jev_vetoed", "busy"} <= fb.FALLBACK_REASONS


def test_judge_instruction_only_mentions_reason_when_present(monkeypatch):
    seen = []

    async def fake(config, instruction, payload, sources=None, native_images=None):
        seen.append(instruction)
        return {"verdicts": [{"question_id": "q1", "result": "correct", "confidence": 1, "feedback": "ok"}]}

    monkeypatch.setattr(sa, "_request", fake)
    base = {**sa.question_contract(blank("x")), "answer": "x", "source_evidence": {}}
    asyncio.run(sa.judge_answers(None, [base]))
    asyncio.run(sa.judge_answers(None, [{**base, "fallback_reason": "timeout"}]))
    assert "fallback_reason" not in seen[0]
    assert "fallback_reason" in seen[1]


@pytest.mark.parametrize(
    "answer", ["+-2", "-+2", "+ -2", "--2", "++2", "−-2", "±2", "∓2", "\\pm 2", "\\mp2"]
)
def test_plus_minus_and_double_signs_defer(answer):
    decision = fb.decide(["-2"], answer)
    assert (decision.verdict, decision.reason) == (None, "ambiguous_juxtaposition")
    assert fb.decide([answer], "-2").verdict is None


def test_single_signs_and_signed_exponents_still_work():
    assert fb.decide(["-2"], "-2").verdict == "correct"
    assert fb.decide(["2*-3"], "-6").verdict == "correct"
    assert fb.decide(["1/x"], "x^(-1)").verdict == "correct"
