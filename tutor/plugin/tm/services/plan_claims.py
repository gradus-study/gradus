# MIT-licensed project file (not derived from DeepTutor sources).
"""Runs the claims written in a teaching plan on the calculation service.

Claims run on their own while a draft is being written, so they have limits the planner does not
see: how many of one plan and how long together. How many run at once is one limit for the whole
process, shared with the checks the planner asks for itself.
"""

from __future__ import annotations

import asyncio
from collections import Counter
import concurrent.futures
import dataclasses
import json
import time
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple

from .calculation import InvalidProblem, problem_from_claim, verify
from .calculation.types import Result

#: Claims of one plan that are run; the rest are listed as not run. One takes 0.2 to 0.4 s of the time below.
MAX_CLAIMS_PER_PLAN = 20
#: Seconds for all claims of one draft together.
CLAIM_SECONDS = 8.0
#: Calculations running at once in this process, for all turns, claims and ``check_calculation``
#: together: each one starts two engine processes.
CHECKS_AT_ONCE = 2
_ENGINE_SECONDS = 5.0
#: What a claim leaves of the time for starting and stopping its processes.
_MARGIN_SECONDS = 0.3
_MAX_DETAIL_CHARS = 200
#: Operations that can use up an engine's whole time.
_SLOW = ("integrate(", "summ(", "limit(")

# A thread cannot be interrupted, so a slot is held until its engines stop, also when the turn is
# cancelled. Each is started with no more time than its draft has left, which bounds that.
CHECK_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=CHECKS_AT_ONCE, thread_name_prefix="calculation")
#: The evidence of an engine that ran out of time.
_TIMED_OUT = ("timeout", "symbolic_budget_exhausted")

Verdict = Literal["holds", "fails", "cannot tell", "not read", "not run"]
_VERDICTS: Dict[str, Verdict] = {"成立": "holds", "不成立": "fails", "无法判断": "cannot tell"}


@dataclasses.dataclass(frozen=True)
class ClaimResult:
    """What became of one claim.

    Attributes:
        detail: for the model; it can quote the claim, so it is never logged.
        final: whether running the claim again would say the same; not so when it had too little time.
    """

    verdict: Verdict
    detail: str = ""
    final: bool = True

    def __str__(self) -> str:
        return f"{self.verdict} ({self.detail})" if self.detail else self.verdict


NOT_RUN_LIMIT = ClaimResult("not run", f"only {MAX_CLAIMS_PER_PLAN} claims of a plan are run")
NOT_RUN_TIME = ClaimResult("not run", "no time left for it", final=False)
TOO_LONG = ClaimResult("cannot tell", "it took too long", final=False)
SWITCHED_OFF = ClaimResult("not run", "calculation is unavailable")


class ClaimRunner:
    """The claims of one turn's drafts. A claim with a final result is not run again.

    Attributes:
        runs: one entry for each draft that had claims, with counts and times only.
    """

    def __init__(self, *, verify_fn: Callable[..., Result] = verify, enabled: bool = True) -> None:
        self._verify = verify_fn
        self._enabled = enabled
        self._known: Dict[str, ClaimResult] = {}
        self.runs: List[Dict[str, Any]] = []

    async def run(self, claims: Sequence[Any], *, deadline: Optional[float] = None) -> List[ClaimResult]:
        """The result of each claim, in order.

        Args:
            deadline: the :func:`time.monotonic` time by which the results are needed at the latest.
        """
        if not claims:
            return []
        if not self._enabled:
            return [SWITCHED_OFF] * len(claims)
        started = time.monotonic()
        stop = started + CLAIM_SECONDS
        if deadline is not None:
            stop = min(stop, deadline)
        read = [self._read(claim) for claim in claims]
        waiting: Dict[str, Any] = {}
        for claim in read[:MAX_CLAIMS_PER_PLAN]:
            if not isinstance(claim, ClaimResult) and claim[0] not in self._known:
                waiting[claim[0]] = claim[1]
        fresh, submitted = await self._run(waiting, stop) if waiting else ({}, 0)
        self._known.update({key: result for key, result in fresh.items() if result.final})
        results = [claim if isinstance(claim, ClaimResult)
                   else self._known.get(claim[0]) or fresh.get(claim[0]) or NOT_RUN_LIMIT for claim in read]
        self.runs.append({"claims": len(claims), "started": submitted,
                          "seconds": round(time.monotonic() - started, 3),
                          "results": dict(Counter(result.verdict for result in results))})
        return results

    @staticmethod
    def _read(claim: Any) -> "ClaimResult | Tuple[str, Any]":
        try:
            problem, _rewritten = problem_from_claim(claim)
        except InvalidProblem as exc:
            return ClaimResult("not read", getattr(exc, "advice", "") or "write lhs, op, rhs and vars")
        return json.dumps(problem, sort_keys=True), problem

    async def _run(
        self, problems: Dict[str, Any], stop: float
    ) -> Tuple[Dict[str, ClaimResult], int]:
        # The pool takes them in this order; the short ones first, so that a slow one does not keep them waiting.
        ordered = sorted(problems.items(), key=lambda item: any(name in item[0] for name in _SLOW))
        futures = {}
        for key, problem in ordered:
            if stop <= time.monotonic():
                break
            futures[key] = CHECK_POOL.submit(self._check, problem, stop)
        if not futures:
            return {key: NOT_RUN_TIME for key in problems}, 0
        try:
            await asyncio.wait([asyncio.wrap_future(future) for future in futures.values()],
                               timeout=max(0.0, stop - time.monotonic()))
        finally:
            unstarted = {key for key, future in futures.items() if future.cancel()}
        return {
            key: NOT_RUN_TIME if key not in futures or key in unstarted
            else futures[key].result() if futures[key].done() else TOO_LONG
            for key in problems
        }, len(futures)

    def _check(self, problem: Any, stop: float) -> ClaimResult:
        """In a worker thread; it returns by ``stop`` or shortly after."""
        seconds = stop - time.monotonic() - _MARGIN_SECONDS
        if seconds <= 0:
            return NOT_RUN_TIME
        try:
            result = self._verify(problem, timeout_seconds=min(_ENGINE_SECONDS, seconds),
                                  symbolic_budget_seconds=min(CLAIM_SECONDS, seconds))
        except InvalidProblem as exc:
            return ClaimResult("not read", getattr(exc, "advice", "") or "write lhs, op, rhs and vars")
        except (ValueError, OSError, RuntimeError):
            return ClaimResult("cannot tell", "the calculation failed")
        verdict = _VERDICTS[result.verdict]
        if (verdict == "cannot tell" and seconds < _ENGINE_SECONDS
                and any(item.detail in _TIMED_OUT for item in result.evidence)):
            return TOO_LONG
        if verdict != "fails":
            return ClaimResult(verdict)
        against = [item.detail for item in result.evidence if item.verdict == result.verdict]
        # The numerical evidence names a point where the sides differ; that says most about the slip.
        against.sort(key=lambda detail: not ("counterexample" in detail or "difference" in detail))
        return ClaimResult(verdict, against[0][:_MAX_DETAIL_CHARS] if against else "")


__all__ = ["CHECKS_AT_ONCE", "CHECK_POOL", "CLAIM_SECONDS", "ClaimResult", "ClaimRunner", "MAX_CLAIMS_PER_PLAN"]
