# MIT-licensed project file (not derived from DeepTutor sources).
"""One turn's plan while the planner writes, edits and submits it.

A draft is refused for three reasons only: a claim that fails, a citation of something that does not
exist, and a form that cannot be used. A planner that does not get past them is stopped here, and the
last draft without a problem is taken, or else the last of usable form, because the student is
waiting for an answer.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .dialogue_focus import FIELD as FOCUS_FIELD
from .plan_claims import ClaimRunner
from .teaching_plan import (NONE_MARK, Given, Problem, TurnPlan, citation_problems, edit_plan, format_problems,
                            plan_listing, read_plan, salvage)

WRITE = "write_plan"
EDIT = "edit_plan"
SUBMIT = "submit_plan"
TOOL_NAMES = (WRITE, EDIT, SUBMIT)
#: ``write_plan`` and ``edit_plan`` calls of one turn together, unusable ones included.
MAX_REVISIONS = 6
#: Seconds a turn may go on improving a draft it could already use.
REVISION_SECONDS = 60.0
#: With less than this left of them another model call is not started.
LEAST_CALL_SECONDS = 5.0

_LOGGED_ID = re.compile(r"[a-z]?\d{1,3}|shape|point_closed|handoff|handoff_request|turn_focus")


class PlanDrafting:
    """The current draft, those that could be taken instead, and what became of every call.

    Attributes:
        revisions: one entry per call for the turn record. It holds ids, counts, times and kinds of
            result, never what an item or a claim says.
    """

    def __init__(self, claims: ClaimRunner, *, has_course: bool = False) -> None:
        self._claims = claims
        self._has_course = has_course
        self._plan: Optional[TurnPlan] = None
        self._focus: Any = None
        self._claim_problems: List[Problem] = []
        self._usable: Optional[Tuple[TurnPlan, Any]] = None
        self._sound: Optional[Tuple[TurnPlan, Any]] = None
        self._usable_since: Optional[float] = None
        self._refused: Optional[TurnPlan] = None
        self._same_again = False
        self._change_failed = False
        self._listed = False
        self._written = 0
        self.revisions: List[Dict[str, Any]] = []

    # ── what the loop asks ──

    def begin_reply(self) -> None:
        """A new model reply starts: what a failed change held back may now be submitted."""
        self._change_failed = self._listed = False

    def has_draft(self) -> bool:
        """Whether there is a draft to edit or submit."""
        return self._plan is not None

    def usable(self) -> bool:
        """Whether some draft had a usable form."""
        return self._usable is not None

    def seconds_left(self) -> float:
        """Seconds left for improving the draft; unlimited until one is usable."""
        if self._usable_since is None:
            return float("inf")
        return self._usable_since + REVISION_SECONDS - time.monotonic()

    def over(self) -> str:
        """Why no further change is accepted; empty while the planner may go on."""
        if self._same_again:
            return "same_draft"
        if self._written >= MAX_REVISIONS:
            return "revision_limit"
        return "revision_time" if self.seconds_left() < LEAST_CALL_SECONDS else ""

    def best(self) -> Optional[Tuple[TurnPlan, Any]]:
        """The draft to take, with its course report.

        The submitted one or the last without a problem, else the last of usable form, else what can be
        used of the current one. A draft whose last edit was made only in part is none of the first two
        until it is submitted: nobody meant it to read like that.
        """
        if self._sound or self._usable:
            return self._sound or self._usable
        whole = salvage(self._plan) if self._plan is not None else None
        return (whole, self._focus) if whole is not None else None

    def forget(self) -> None:
        """Start again from nothing; the draft so far stays only for :meth:`best`."""
        self._usable = self.best()
        self._sound = self._usable_since = self._plan = self._refused = None

    # ── the calls ──

    async def handle(self, name: str, args: Optional[Mapping[str, Any]], given: Given,
                     deadline: Optional[float]) -> Tuple[str, bool]:
        """Carry out one call.

        Args:
            args: the parsed arguments, ``None`` when they were not a JSON object.
            given: what the planner had been given when it wrote this reply.
            deadline: the monotonic time by which claims have to be finished.

        Returns:
            What to tell the model, and whether the plan is submitted.
        """
        started = time.monotonic()
        entry: Dict[str, Any] = {"action": name.partition("_")[0]}
        if name == SUBMIT:
            text, submitted = self._submit(given, entry)
        else:
            self._written += 1
            text, submitted = await self._change(name, args, given, deadline, entry), False
        entry["seconds"] = round(time.monotonic() - started, 3)
        self.revisions.append(entry)
        return text, submitted

    async def _change(self, name: str, args: Optional[Mapping[str, Any]], given: Given,
                      deadline: Optional[float], entry: Dict[str, Any]) -> str:
        before, left_out = self._plan, ()
        if name == EDIT and before is None:
            return self._unread(entry, "There is no plan to edit. Write it with write_plan.")
        if args is None:
            return self._unread(entry, "Nothing was changed: the arguments must be one JSON object.")
        if name == EDIT:
            focus = args.get(FOCUS_FIELD) if self._has_course else None
            edited = edit_plan(before, args, may_be_empty=focus is not None)
            plan, changed, left_out = edited.plan, edited.changed, edited.refused
            if focus is not None:
                self._focus, changed = focus, (*changed, FOCUS_FIELD)
        else:
            plan = read_plan(args)
            if not isinstance(plan, TurnPlan):
                return self._unread(entry, "Nothing was written. "
                                    + " ".join(f"{p.where}: {p.message}." for p in plan))
            self._focus = args.get(FOCUS_FIELD) if self._has_course else None
            known = {item.id: item for item in before.items} if before else {}
            changed = tuple(item.id for item in plan.items if known.get(item.id) != item)
        self._plan = plan
        self._change_failed = bool(left_out)
        results = await self._run_claims(plan, deadline)
        problems = self._problems(given)
        if not format_problems(plan) and not left_out:
            self._usable = (plan, self._focus)
            if not problems:
                self._sound = self._usable
            if self._usable_since is None:
                self._usable_since = time.monotonic()
        entry.update(outcome="changed", items=[id_ if _LOGGED_ID.fullmatch(id_) else "(other)" for id_ in changed],
                     left_out=len(left_out), problems=dict(Counter(p.code for p in problems)))
        self._listed = True
        lines = [f"Draft {self._written}. " + (
            f"Cannot be submitted yet: {_places(problems)}." if problems else "No problem found.")]
        lines += [f"Not done, {reason}." for reason in left_out]
        lines += [f"PROBLEM: {p.message}" for p in problems if p.code == "empty"]
        return "\n".join([*lines, plan_listing(plan, results, problems)])

    def _unread(self, entry: Dict[str, Any], message: str) -> str:
        self._change_failed = True
        entry["outcome"] = "unreadable"
        return message

    async def _run_claims(self, plan: TurnPlan, deadline: Optional[float]) -> Dict[str, List[str]]:
        self._claim_problems = []
        if plan.handoff != NONE_MARK:
            return {}
        claims = [(item, number, claim) for item in plan.items for number, claim in enumerate(item.run, 1)]
        outcomes = await self._claims.run([claim for _item, _number, claim in claims], deadline=deadline)
        results: Dict[str, List[str]] = {}
        for (item, number, _claim), outcome in zip(claims, outcomes):
            results.setdefault(item.id, []).append(str(outcome))
            if outcome.verdict == "fails":
                self._claim_problems.append(Problem("claim_fails", item.id, f"run {number} {outcome}"))
        return results

    def _problems(self, given: Given) -> List[Problem]:
        """Every reason to refuse the draft, in the order of its items."""
        order = {item.id: place for place, item in enumerate(self._plan.items)}
        return sorted([*format_problems(self._plan), *citation_problems(self._plan, given), *self._claim_problems],
                      key=lambda problem: order.get(problem.where, -1))

    def _submit(self, given: Given, entry: Dict[str, Any]) -> Tuple[str, bool]:
        entry["outcome"] = "refused"
        if self._plan is None:
            return "Not submitted: there is no plan yet. Write it with write_plan.", False
        if self._change_failed:
            return "Not submitted: the change before it was not made, or not all of it.", False
        problems = self._problems(given)
        if not problems:
            entry["outcome"] = "submitted"
            self._sound = (self._plan, self._focus)
            return "Submitted.", True
        entry["problems"] = dict(Counter(p.code for p in problems))
        self._same_again = self._refused == self._plan
        self._refused = self._plan
        if self._listed:
            return f"Not submitted: {_places(problems)}, as shown with the draft.", False
        return "Not submitted. " + " ".join(f"{p.where}: {p.message}." for p in problems), False


def _places(problems: List[Problem]) -> str:
    return ", ".join(dict.fromkeys(problem.where for problem in problems))


__all__ = ["EDIT", "LEAST_CALL_SECONDS", "MAX_REVISIONS", "REVISION_SECONDS", "SUBMIT", "TOOL_NAMES", "WRITE",
           "PlanDrafting"]
