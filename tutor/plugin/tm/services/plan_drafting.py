# MIT-licensed project file (not derived from DeepTutor sources).
"""One turn's plan while the planner outlines, fills and submits it.

A plan is refused for four reasons only: a point that is not filled, a claim that fails, a citation of
something that does not exist, and a form that cannot be used. A submission is also held back once when a
point keeps ``notes`` written before its gist, what it follows from, or the gist of a point it rests on was
changed in the same reply: until then the planner has not been told. An outline or notes that are not in
English are sent back too, in one reply of a turn: the writer copies such notes instead of writing from them.
They stay in the draft meanwhile, so that they are there when nothing better comes. A planner that does not get past these is
stopped here, and the last draft without a problem is taken, or else the last of usable form, because the
student is waiting for an answer.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple, Union

from .dialogue_focus import FIELD as FOCUS_FIELD
from .note_language import is_english
from .plan_claims import ClaimRunner
from .teaching_plan import (NONE_MARK, SUBMIT_FIELD, Given, Problem, TurnPlan, citation_problems, fill_plan, format_problems,
                            plan_listing, read_plan, salvage)

OUTLINE = "write_outline"
FILL = "fill_plan"
SUBMIT = "submit_plan"
TOOL_NAMES = (OUTLINE, FILL, SUBMIT)
_ACTIONS = {OUTLINE: "outline", FILL: "fill", SUBMIT: "submit"}
#: ``write_outline`` and ``fill_plan`` calls of one turn together, those that changed something in part included.
#: Until all of an outline is filled, a call after which less is left to fill does not count, so filling point by
#: point is never cut short. Nor does one that changed nothing because it could not be read or done; a reply of
#: these is ``unread``.
MAX_REVISIONS = 6
#: Seconds a turn may go on improving a draft it could already use.
REVISION_SECONDS = 60.0
#: With less than this left of them another model call is not started.
LEAST_CALL_SECONDS = 5.0

_OWN_LANGUAGE = "Quoted words of the student and terms may stay in their language."
_LOGGED_ID = re.compile(r"[a-z]?\d{1,3}|shape|point_closed|handoff|handoff_request|turn_focus")


class PlanDrafting:
    """The current draft, those that could be taken instead, and what became of every call.

    Attributes:
        revisions: one entry per call for the turn record. It holds ids, counts, times and kinds of
            result, never what an item or a claim says. ``with_outline`` counts the points of a plan that was
            filled in the reply that outlined it, ``dependents`` those a submission was held back for, or
            would have been with more time, those whose own gist or ``from`` changed included. ``with_fill``
            marks a submission that came as the ``submit`` of a ``fill_plan`` call. ``not_english`` counts the
            gists of an outline or the notes of a filling that are not in English, ``sent_back`` those the
            planner was told to write again.
    """

    def __init__(self, claims: ClaimRunner, *, has_course: bool = False) -> None:
        self._claims = claims
        self._has_course = has_course
        self._plan: Optional[TurnPlan] = None
        self._focus: Any = None
        self._claim_problems: List[Problem] = []
        # What a planner that starts again leaves for the case that nothing else comes.
        self._last_resort: Optional[Tuple[TurnPlan, Any]] = None
        self._usable: Optional[Tuple[TurnPlan, Any]] = None
        self._sound: Optional[Tuple[TurnPlan, Any]] = None
        self._usable_since: Optional[float] = None
        self._refused: Optional[TurnPlan] = None
        self._same_again = False
        # The ids and fields this reply failed to change and has not changed since, "" for one that is not known.
        self._missed: Set[str] = set()
        self._listed = False
        self._outlined_now = False
        # What the last call of this reply was told, when that call filled and submitted.
        self._submitted_with_fill = ""
        self._filled_now: Set[str] = set()
        # The plan when this reply began; ``None`` too once the reply has written a new outline.
        self._before_reply: Optional[TurnPlan] = None
        self._outdated: Set[str] = set()
        # The ids sent back for their language: in this reply, and all whose notes were not written again since.
        self._sent_back_now: Set[str] = set()
        self._to_rewrite: Set[str] = set()
        self._may_send_back, self._has_sent_back = True, False
        self._left_before: Optional[int] = None
        self._stalled = False
        self._changes = self._lost = 0
        self._drafts = 0
        self._was_filled = False
        self._written = 0
        self.revisions: List[Dict[str, Any]] = []

    # ── what the loop asks ──

    def begin_reply(self) -> None:
        """A new model reply starts: what a failed change held back may now be submitted."""
        self._missed = set()
        self._listed = self._outlined_now = self._stalled = False
        self._changes = self._lost = 0
        self._submitted_with_fill = ""
        self._may_send_back = not self._has_sent_back
        self._filled_now, self._outdated, self._sent_back_now = set(), set(), set()
        self._before_reply = self._plan
        self._left_before = self._to_fill() if self._plan is not None else None

    def has_draft(self) -> bool:
        """Whether there is an outline or a draft to fill, change or submit."""
        return self._plan is not None

    def stalled(self) -> bool:
        """Whether this reply submitted a plan that was there before it, not filled, and filled none of it."""
        return self._stalled

    def unread(self) -> bool:
        """Whether this reply meant to change the plan and nothing of it could be read or done."""
        return bool(self._lost) and self._lost == self._changes

    def usable(self) -> bool:
        """Whether some draft was filled and had a usable form."""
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
        used of the current one, with the gist of a point that was never filled. A draft of a reply whose
        changes were not all made is none of the first two until it is submitted: nobody meant it to read like that.
        """
        if self._sound or self._usable:
            return self._sound or self._usable
        whole = salvage(self._plan) if self._plan is not None else None
        return (whole, self._focus) if whole is not None else self._last_resort

    def forget(self) -> None:
        """Start again from nothing; the draft so far stays only for :meth:`best`."""
        self._last_resort = self.best()
        self._usable = self._sound or self._usable
        self._sound = self._usable_since = self._plan = self._refused = None

    # ── the calls ──

    async def handle(self, name: str, args: Union[Mapping[str, Any], str], given: Given,
                     deadline: Optional[float], *, may_wait: bool = True) -> Tuple[str, bool]:
        """Carry out one call.

        Args:
            args: the parsed arguments, or what to tell the model when they could not be read.
            given: what the planner had been given when it wrote this reply.
            deadline: the monotonic time by which claims have to be finished.
            may_wait: whether there is time for another reply, so that a submission can be held back.

        Returns:
            What to tell the model, and whether the plan is submitted.
        """
        if name == SUBMIT:
            # The same submission twice in one reply is one.
            return (self._submitted_with_fill, False) if self._submitted_with_fill else self._hand_in(given, may_wait)
        started = time.monotonic()
        entry: Dict[str, Any] = {"action": _ACTIONS[name]}
        self._submitted_with_fill = ""
        left = self._to_fill()
        self._drafts += 1
        self._changes += 1
        rewritten = self._to_rewrite
        text = await self._change(name, args, given, deadline, entry, may_wait and not self.over())
        if entry["outcome"] == "unreadable" or entry.get("left_out") and not entry["items"]:
            self._lost += 1
        elif entry.get("sent_back") or self._to_rewrite < rewritten:
            pass  # neither what is sent back for its language nor the notes that come instead use up a change
        # Each other call that is not counted leaves less to fill, so their number is limited as well.
        elif name != FILL or self._was_filled or not self._to_fill() < left:
            self._written += 1
        if self._plan is not None and self._plan.said() and not self._plan.unfilled:
            self._was_filled = True
        entry["seconds"] = round(time.monotonic() - started, 3)
        self.revisions.append(entry)
        if name != FILL or self._plan is None or not _submits(args):
            return text, False
        answer, submitted = self._hand_in(given, may_wait, with_fill=True)
        self._submitted_with_fill = answer
        return f"{text}\n{answer}", submitted

    def _hand_in(self, given: Given, may_wait: bool, **logged: bool) -> Tuple[str, bool]:
        started = time.monotonic()
        entry: Dict[str, Any] = {"action": _ACTIONS[SUBMIT], **logged}
        text, submitted = self._submit(given, entry, may_wait and not self.over())
        entry["seconds"] = round(time.monotonic() - started, 3)
        self.revisions.append(entry)
        return text, submitted

    def _to_fill(self) -> int:
        return len(self._plan.unfilled) if self._plan is not None else 0

    async def _change(self, name: str, args: Union[Mapping[str, Any], str], given: Given,
                      deadline: Optional[float], entry: Dict[str, Any], may_wait: bool) -> str:
        before, left_out, missed = self._plan, (), ()
        if name == FILL and before is None:
            return self._unread(entry, f"There is no plan to fill: its outline is missing. Write it with {OUTLINE}.")
        if isinstance(args, str):
            return self._unread(entry, f"Nothing was changed. {args}")
        if name == FILL:
            focus = args.get(FOCUS_FIELD) if self._has_course else None
            filled = fill_plan(before, args, may_be_empty=focus is not None or _submits(args))
            plan, changed, left_out = filled.plan, filled.changed, filled.refused
            missed = filled.refused_ids
            if focus is not None:
                self._focus, changed = focus, (*changed, FOCUS_FIELD)
            self._filled_now.update(filled.filled)
            written = {item.id: item.notes for item in plan.items if item.id in filled.filled}
            if filled.filled and self._outlined_now:
                entry["with_outline"] = len(plan.points)
        else:
            plan = read_plan(args)
            if not isinstance(plan, TurnPlan):
                return self._unread(entry, "Nothing was written. "
                                    + " ".join(f"{p.where}: {p.message}." for p in plan))
            self._focus = args.get(FOCUS_FIELD) if self._has_course else None
            known = {item.id: item for item in before.items} if before else {}
            changed = tuple(item.id for item in plan.items if known.get(item.id) != item)
            self._outlined_now, self._before_reply = True, None
            # The outline stands for all of the plan: what failed before it no longer matters, and it is to be filled.
            self._missed, self._was_filled = set(), False
            self._to_rewrite, self._sent_back_now = set(), set()
            written = {item.id: item.gist for item in plan.items}
            if any(item.notes for item in plan.items):
                entry["with_outline"] = len(plan.points)
        self._plan = plan
        sent_back = self._send_back(plan, written, entry, may_wait)
        self._missed = self._missed - set(changed) | set(missed)
        results = await self._run_claims(plan, deadline)
        reminders = self._remind(plan)
        problems = self._problems(given)
        if not format_problems(plan) and not self._missed:
            self._usable = (plan, self._focus)
            if not problems:
                self._sound = self._usable
            if self._usable_since is None:
                self._usable_since = time.monotonic()
        found = [p for p in problems if p.code != "not_filled"]
        unfilled = plan.unfilled if plan.handoff == NONE_MARK else ()
        entry.update(outcome="changed", items=[_logged(id_) for id_ in changed], left_out=len(left_out),
                     unfilled=len(unfilled), problems=dict(Counter(p.code for p in found)))
        self._listed = True
        if sent_back and name == OUTLINE:
            return (f"Sent back: the gist of {', '.join(sent_back)} is not in English. Write the outline again, every "
                    f"gist in English, before you fill it. {_OWN_LANGUAGE}")
        head = "Outline." if unfilled and not any(item.notes for item in plan.items) else f"Draft {self._drafts}."
        if unfilled:
            head += f" To fill: {', '.join(unfilled)}."
        if found:
            head += f" Cannot be submitted yet: {_places(found)}."
        elif not unfilled and not reminders and not self._sent_back_now:
            head += " No problem found."
        if sent_back:
            reminders = [f"Sent back: the notes of {', '.join(sent_back)} are not in English. Fill these again, with "
                         f"notes in English; the rest stands. {_OWN_LANGUAGE}", *reminders]
        lines = [head, *reminders, *(f"Not done, {reason}." for reason in left_out)]
        lines += [f"PROBLEM: {p.message}" for p in found if p.where == "points"]
        return "\n".join([*lines, plan_listing(plan, results, problems)])

    def _send_back(self, plan: TurnPlan, written: Mapping[str, str], entry: Dict[str, Any],
                   may_wait: bool) -> List[str]:
        """The ids whose words the planner is to write again because they are not in English."""
        found = [id_ for id_, text in written.items() if not is_english(text)] if plan.handoff == NONE_MARK else []
        # Notes in English also settle a gist of the same point: the writer does not read that one.
        self._to_rewrite = self._to_rewrite - set(written)
        self._sent_back_now = self._sent_back_now - set(written)
        if found:
            entry["not_english"] = len(found)
        if not found or not may_wait or not self._may_send_back:
            return []
        entry["sent_back"] = len(found)
        self._has_sent_back = True
        self._sent_back_now = self._sent_back_now | set(found)
        if entry["action"] == _ACTIONS[FILL]:
            self._to_rewrite = self._to_rewrite | set(found)
        return found

    def _remind(self, plan: TurnPlan) -> List[str]:
        """What to say of the points whose ``notes`` are older than a change this reply made under it."""
        before = {item.id: item for item in self._before_reply.items} if self._before_reply else {}
        if plan.handoff != NONE_MARK:
            before = {}  # nothing of it reaches the student
        old_words = {item.id for item in plan.items if item.notes} - self._filled_now
        changed = [item.id for item in plan.items if item.id in before and before[item.id].gist != item.gist]
        own = [item.id for item in plan.items if item.id in old_words and item.id in before and (
            item.id in changed or set(before[item.id].rests_on) != set(item.rests_on))]
        resting: Dict[str, str] = {}
        for source in changed:
            for id_, through in plan.resting_on(source).items():
                if id_ in old_words and (not through or id_ not in resting):
                    resting[id_] = through
        self._outdated = {*own, *resting}
        lines = []
        if own:
            lines.append(f"The gist or from of {', '.join(own)} changed and the notes did not. The writer reads "
                         "only the notes: write them again where they no longer fit.")
        if resting:
            named = ", ".join(f"{item.id} (through {resting[item.id]})" if resting[item.id] else item.id
                              for item in plan.items if item.id in resting)
            lines.append(f"The gist of {', '.join(changed)} changed. Already filled and resting on it: {named}. "
                         "See whether they still hold.")
        return lines

    def _unread(self, entry: Dict[str, Any], message: str) -> str:
        self._missed.add("")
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

    def _submit(self, given: Given, entry: Dict[str, Any], may_wait: bool) -> Tuple[str, bool]:
        entry["outcome"] = "refused"
        if self._plan is None:
            return f"Not submitted: there is no plan yet. Write its outline with {OUTLINE}.", False
        unfilled = self._plan.handoff == NONE_MARK and bool(self._plan.unfilled)
        self._stalled = (unfilled and self._left_before is not None and not self._filled_now
                         and self._to_fill() >= self._left_before)
        if self._missed:
            return "Not submitted: a change before it in this reply was not made, or not all of it.", False
        problems = self._problems(given)
        if problems:
            entry["problems"] = dict(Counter(p.code for p in problems))
            if not unfilled:
                self._same_again = self._refused == self._plan
                self._refused = self._plan
            return self._refusal(problems), False
        sent_back = [item.id for item in self._plan.items if item.id in self._sent_back_now]
        if sent_back and may_wait:
            entry["outcome"] = "held"
            return f"Not submitted yet: write again in English what was sent back ({', '.join(sent_back)}).", False
        if self._outdated:
            entry["dependents"] = len(self._outdated)
            if may_wait:
                entry["outcome"] = "held"
                named = ", ".join(item.id for item in self._plan.items if item.id in self._outdated)
                return ("Not submitted yet. Filled before a change this reply made to them or to what they rest on: "
                        f"{named}. Fill again what no longer holds; when all of it does, call {SUBMIT} again."), False
        entry["outcome"] = "submitted"
        self._sound = (self._plan, self._focus)
        return "Submitted.", True

    def _refusal(self, problems: List[Problem]) -> str:
        unfilled = [p.where for p in problems if p.code == "not_filled"]
        found = [p for p in problems if p.code != "not_filled"]
        parts = [f"Not submitted. Not filled: {', '.join(unfilled)}. Fill them now with {FILL}, the notes, basis "
                 f"and run of each, with {SUBMIT_FIELD} true."] if unfilled else []
        if found and self._listed:
            parts.append(f"Not submitted: {_places(found)}, as shown with the draft.")
        elif found:
            parts.append("Not submitted. " + " ".join(f"{p.where}: {p.message}." for p in found))
        return " ".join(parts)


def _submits(args: Union[Mapping[str, Any], str]) -> bool:
    return isinstance(args, Mapping) and args.get(SUBMIT_FIELD) in (True, "true")


def _logged(id_: str) -> str:
    return id_ if _LOGGED_ID.fullmatch(id_) else "(other)"


def _places(problems: List[Problem]) -> str:
    return ", ".join(dict.fromkeys(problem.where for problem in problems))


__all__ = ["FILL", "LEAST_CALL_SECONDS", "MAX_REVISIONS", "OUTLINE", "REVISION_SECONDS", "SUBMIT", "TOOL_NAMES",
           "PlanDrafting"]
