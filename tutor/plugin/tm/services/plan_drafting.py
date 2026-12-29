# MIT-licensed project file (not derived from DeepTutor sources).
"""One turn's plan while the planner outlines, fills and submits it.

A plan is refused for four reasons only: a point that is not filled, a claim that fails, a basis that is not
made of its labels or cites something that does not exist, and a form that cannot be used. A submission is also held back once when a
point keeps ``notes`` written before its gist, what it follows from, or the gist of a point it rests on was
changed in the same reply: until then the planner has not been told. An outline or notes that are not in
English are sent back too, each in one reply of a turn: the writer copies such notes instead of writing from them.
They stay in the draft meanwhile, so that they are there when nothing better comes. A planner that does not get past these is
stopped here, and the last draft without a problem is taken, or else the last of usable form, because the
student is waiting for an answer.
"""

from __future__ import annotations

from collections import Counter
import dataclasses
import re
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

from .dialogue_focus import FIELD as FOCUS_FIELD
from .note_language import is_english
from .plan_claims import ClaimRunner
from .teaching_plan import (
    NONE_MARK,
    SUBMIT_FIELD,
    Given,
    PlanItem,
    Problem,
    TurnPlan,
    citation_problems,
    fill_plan,
    format_problems,
    plan_listing,
    read_plan,
    salvage,
)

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
#: ``("gist" or "notes", item id)``.
_Words = Tuple[str, str]
_LOGGED_ID = re.compile(r"[a-z]?\d{1,3}|shape|point_closed|handoff|handoff_request|turn_focus")


class PlanDrafting:
    """The current draft, those that could be taken instead, and what became of every call.

    Attributes:
        revisions: one entry per call for the turn record. It holds ids, counts, times and kinds of
            result, never what an item or a claim says. ``with_outline`` counts the points of a plan that was
            filled in the reply that outlined it, ``dependents`` those a submission was held back for, or
            would have been with more time, those whose own gist or ``from`` changed included. ``with_fill``
            marks a submission that came as the ``submit`` of a ``fill_plan`` call. ``not_english`` counts the
            gists and notes written in the call that are not in English, ``sent_back`` those the
            planner was told to write again. ``lines`` counts the lines of notes the plan then had.
    """

    def __init__(self, claims: ClaimRunner, *, may_hand_off: bool, has_course: bool = False) -> None:
        self._claims = claims
        self._has_course = has_course
        self._may_hand_off = may_hand_off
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
        # The lines, "1 line 2", that this reply gave new words and no claims for those that went with the old ones.
        self._unchecked: Set[str] = set()
        # What was sent back for its language, by kind and id: in this reply, and all that still reads as it did.
        self._sent_back_now: Dict[_Words, Tuple[str, ...]] = {}
        self._to_rewrite: Dict[_Words, Tuple[str, ...]] = {}
        # The ids whose gist this reply put into English after it was sent back.
        self._translated: Set[str] = set()
        # The kinds sent back so far, and those sent back before this reply.
        self._sent_back_kinds: Set[str] = set()
        self._not_again: Set[str] = set()
        self._fills_ahead, self._whole = 0, False
        self._left_before: Optional[int] = None
        self._stalled = False
        self._changes = self._lost = 0
        self._drafts = 0
        # Every id this turn has had, so that a new item does not get the one of an item that was deleted.
        self._used_ids: Set[str] = set()
        self._was_filled = False
        self._written = 0
        self.revisions: List[Dict[str, Any]] = []

    # ── what the loop asks ──

    def begin_reply(self, calls: Sequence[str] = (), *, whole: bool = False) -> None:
        """A new model reply starts: what a failed change held back may now be submitted.

        Args:
            calls: the tools it calls, in order.
            whole: whether the planner writes the whole plan again each time, because it has no tools.
        """
        self._fills_ahead, self._whole = list(calls).count(FILL), whole
        self._missed = set()
        self._listed = self._outlined_now = self._stalled = False
        self._changes = self._lost = 0
        self._submitted_with_fill = ""
        self._not_again = set(self._sent_back_kinds)
        self._filled_now, self._outdated, self._sent_back_now = set(), set(), {}
        self._translated, self._unchecked = set(), set()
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
        self._fills_ahead -= name == FILL
        to_rewrite = len(self._to_rewrite)
        text = await self._change(name, args, given, deadline, entry, may_wait and not self.over())
        if entry["outcome"] == "unreadable" or entry.get("left_out") and not entry["items"]:
            self._lost += 1
        elif entry.get("sent_back") or name == FILL and len(self._to_rewrite) < to_rewrite:
            pass  # neither what is sent back for its language nor the words that come instead use up a change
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
        before, left_out, missed, unchecked = self._plan, (), (), ()
        if name == FILL and before is None:
            return self._unread(entry, f"There is no plan to fill: its outline is missing. Write it with {OUTLINE}.")
        if isinstance(args, str):
            return self._unread(entry, f"Nothing was changed. {args}")
        if name == FILL:
            focus = args.get(FOCUS_FIELD) if self._has_course else None
            filled = fill_plan(before, args, may_be_empty=focus is not None or _submits(args),
                               used=self._used_ids)
            plan, changed, left_out = filled.plan, filled.changed, filled.refused
            missed, unchecked = filled.refused_ids, filled.unchecked
            if focus is not None:
                self._focus, changed = focus, (*changed, FOCUS_FIELD)
            self._filled_now.update(filled.filled)
            known = {item.id: item.gist for item in before.student}
            # The writer does not read the gist of a point.
            written = {**{("gist", item.id): (item.gist,) for item in plan.student if known.get(item.id) != item.gist},
                       **{("notes", item.id): _words_of(item) for item in plan.items if item.id in filled.filled}}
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
            self._missed, self._was_filled, self._unchecked = set(), False, set()
            self._to_rewrite, self._sent_back_now = {}, {}
            # The gist of a point matters only while its notes are still to be written after it.
            open_ = [item for item in plan.items[len(plan.student):] if not item.notes and self._fills_ahead <= 0]
            written = {**{("gist", item.id): (item.gist,) for item in (*plan.student, *open_)},
                       **{("notes", item.id): _words_of(item) for item in plan.items if item.notes}}
            if any(item.notes for item in plan.items):
                entry["with_outline"] = len(plan.points)
        if not self._may_hand_off and (plan.handoff != NONE_MARK or plan.handoff_request is not None):
            plan = dataclasses.replace(plan, handoff=NONE_MARK, handoff_request=None)
            left_out = (*left_out, "handoff: this turn is taught here, so handoff stays none")
            entry["handoff_refused"] = True
        self._plan = plan
        self._used_ids |= {*changed, *(item.id for item in plan.items)}
        sent_back = self._send_back(plan, written, entry, may_wait)
        self._missed = self._missed - set(changed) | set(missed)
        results = await self._run_claims(plan, deadline)
        reminders = self._remind(plan)
        self._unchecked = {f"{item.id} line {number}" for item in plan.items for number, line in enumerate(item.notes, 1)
                           if line.note and not line.run} & {*self._unchecked, *unchecked}
        if unchecked:
            reminders.append(f"The claims of {', '.join(unchecked)} were about its old words and are gone. To have the "
                             "new ones checked, give run for that line again.")
        problems = self._problems(given)
        if not format_problems(plan) and not self._missed:
            self._usable = (plan, self._focus)
            # Neither the writer nor the student sees how a basis is written.
            if all(problem.code == "wrong_label" for problem in problems):
                self._sound = self._usable
            if self._usable_since is None:
                self._usable_since = time.monotonic()
        found = [p for p in problems if p.code != "not_filled"]
        unfilled = plan.unfilled if plan.handoff == NONE_MARK else ()
        entry.update(outcome="changed", items=[_logged(id_) for id_ in changed], left_out=len(left_out),
                     unfilled=len(unfilled), problems=dict(Counter(p.code for p in found)))
        self._listed = True
        nothing_filled = self._fills_ahead <= 0 and not any(item.notes for item in plan.items)
        if name == OUTLINE and nothing_filled and 2 * len(sent_back) > len(plan.items):
            return (f"Sent back: the gist of {_ids(sent_back, 'gist')} is not in English. Write the outline again with "
                    f"every gist in English. {_OWN_LANGUAGE}")
        head = "Outline." if unfilled and not any(item.notes for item in plan.items) else f"Draft {self._drafts}."
        entry["lines"] = sum(len(item.notes) for item in plan.items)
        if unfilled:
            head += f" To fill, in English: {', '.join(unfilled)}."
        if found:
            head += f" Cannot be submitted yet: {_places(found)}."
        elif not unfilled and not reminders and not self._sent_back_now:
            head += " No problem found."
        if sent_back:
            reminders = [*self._ask_again(sent_back), *reminders]
        lines = [head, *reminders, *(f"Not done, {reason}." for reason in left_out)]
        lines += [f"PROBLEM: {p.message}" for p in found if p.where == "points"]
        return "\n".join([*lines, plan_listing(plan, results, problems)])

    def _send_back(self, plan: TurnPlan, written: Mapping[_Words, Tuple[str, ...]], entry: Dict[str, Any],
                   may_wait: bool) -> List[_Words]:
        """Which of the ``written`` words the planner is to write again because they are not in English."""
        items = {item.id: item for item in plan.items}
        students = {item.id for item in plan.student}

        def as_it_was(words: _Words, text: Tuple[str, ...]) -> bool:
            kind, id_ = words
            item = items.get(id_)
            if item is None or kind == "gist" and item.notes and id_ not in students:
                return False
            return text == ((item.gist,) if kind == "gist" else _words_of(item))

        self._translated |= {id_ for (kind, id_), text in self._to_rewrite.items()
                             if kind == "gist" and id_ in items and (items[id_].gist,) != text and is_english(items[id_].gist)}
        self._to_rewrite = {words: text for words, text in self._to_rewrite.items() if as_it_was(words, text)}
        self._sent_back_now = {words: text for words, text in self._sent_back_now.items() if as_it_was(words, text)}
        found = [words for words, text in written.items() if not is_english(*text)] if plan.handoff == NONE_MARK else []
        if found:
            entry["not_english"] = len(found)
        found = [words for words in found if may_wait and words[0] not in self._not_again]
        if found:
            entry["sent_back"] = len(found)
        for words in found:
            self._sent_back_kinds.add(words[0])
            self._sent_back_now[words] = self._to_rewrite[words] = written[words]
        return found

    def _ask_again(self, sent_back: Sequence[_Words]) -> List[str]:
        """What to say of single gists and notes that are not in English."""
        how = {"gist": "is not in English. " + ("Write it" if self._whole else f"Change it with {FILL}, written"),
               "notes": "are not in English. " + ("Write them" if self._whole else f"Fill them again with {FILL}, written")}
        rest = "" if self._whole else "; the rest stands"
        return [f"Sent back: the {kind} of {ids} {how[kind]} in English{rest}. {_OWN_LANGUAGE}"
                for kind in how if (ids := _ids(sent_back, kind))]

    def _remind(self, plan: TurnPlan) -> List[str]:
        """What to say of the points whose ``notes`` are older than a change this reply made under it."""
        before = {item.id: item for item in self._before_reply.items} if self._before_reply else {}
        if plan.handoff != NONE_MARK:
            before = {}  # nothing of it reaches the student
        old_words = {item.id for item in plan.items if item.notes} - self._filled_now
        # The same sentence in English changes nothing for the points that rest on it.
        changed = [item.id for item in plan.items if item.id in before and before[item.id].gist != item.gist
                   and item.id not in self._translated]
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
        claims = [(item.id, line, number, claim) for item in plan.items for line, row in enumerate(item.notes, 1)
                  for number, claim in enumerate(row.run, 1)]
        outcomes = await self._claims.run([claim for *_place, claim in claims], deadline=deadline)
        results: Dict[str, List[str]] = {}
        for (id_, line, number, _claim), outcome in zip(claims, outcomes):
            results.setdefault(id_, []).append(str(outcome))
            if outcome.verdict == "fails":
                self._claim_problems.append(Problem("claim_fails", id_, f"run {number} {outcome}", line))
        return results

    def _problems(self, given: Given) -> List[Problem]:
        """Every reason to refuse the draft, in the order of its items and their lines."""
        order = {item.id: place for place, item in enumerate(self._plan.items)}
        return sorted([*format_problems(self._plan), *citation_problems(self._plan, given), *self._claim_problems],
                      key=lambda problem: (order.get(problem.where, -1), problem.line))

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
        kept = {id_ for _kind, id_ in self._sent_back_now}
        sent_back = [item.id for item in self._plan.items if item.id in kept]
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
        if self._unchecked and self._plan.handoff == NONE_MARK:
            entry["unchecked"] = len(self._unchecked)
            if may_wait:
                entry["outcome"] = "held"
                return ("Not submitted yet. New words without the claims of the old ones: "
                        f"{', '.join(sorted(self._unchecked))}. Give run for what can be checked; when nothing is left "
                        f"to check, call {SUBMIT} again."), False
        entry["outcome"] = "submitted"
        self._sound = (self._plan, self._focus)
        return "Submitted.", True

    def _refusal(self, problems: List[Problem]) -> str:
        unfilled = [p.where for p in problems if p.code == "not_filled"]
        found = [p for p in problems if p.code != "not_filled"]
        parts = [f"Not submitted. Not filled: {', '.join(unfilled)}. Fill them now with {FILL}, the notes "
                 f"of each, with {SUBMIT_FIELD} true."] if unfilled else []
        if found and self._listed:
            parts.append(f"Not submitted: {_places(found)}, as shown with the draft.")
        elif found:
            parts.append("Not submitted. " + " ".join(f"{p.place}: {p.message}." for p in found))
        return " ".join(parts)


def _submits(args: Union[Mapping[str, Any], str]) -> bool:
    return isinstance(args, Mapping) and args.get(SUBMIT_FIELD) in (True, "true")


def _words_of(item: PlanItem) -> Tuple[str, ...]:
    return tuple(line.note for line in item.notes)


def _logged(id_: str) -> str:
    return id_ if _LOGGED_ID.fullmatch(id_) else "(other)"


def _ids(words: Sequence[_Words], kind: str) -> str:
    return ", ".join(id_ for kind_, id_ in words if kind_ == kind)


def _places(problems: List[Problem]) -> str:
    return ", ".join(dict.fromkeys(problem.place for problem in problems))


__all__ = ["FILL", "LEAST_CALL_SECONDS", "MAX_REVISIONS", "OUTLINE", "REVISION_SECONDS", "SUBMIT", "TOOL_NAMES",
           "PlanDrafting"]
