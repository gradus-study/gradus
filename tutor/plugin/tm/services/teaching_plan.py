# MIT-licensed project file (not derived from DeepTutor sources).
"""The plan of one teaching turn: its points, what code checks in it, and how a draft is edited.

A point (要点) says what to explain, what that rests on and how it can be verified. Code checks only
what it can know: the form, the claims in ``check.run``, and whether a cited number exists. It reads
no meaning from the words of ``say``, ``basis`` or ``check.judge``. How to teach is the planner's.
"""

from __future__ import annotations

import dataclasses
import json
import re
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Literal, Mapping, Optional, Sequence, Tuple, Union

NONE_MARK = "none"
ACADEMIC_AFFAIRS = "academic_affairs"
HANDOFFS = (NONE_MARK, ACADEMIC_AFFAIRS)
#: The lists an item can be in; ``question`` holds one item or none.
LISTS = ("student", "points", "question")
MAX_CLAIMS_PER_ITEM = 4
OPERATORS = ("=", ">", ">=", "<", "<=")
_MAX_SIDE_CHARS = 4096
_MAX_VARIABLES = 12

_END_MARKS = " \t\r\n.,;:!?。，、；：！？"
_QUOTES = "`'\"‘’“”"


def _claim_schema(described: bool) -> Dict[str, Any]:
    ranges: Dict[str, Any] = {"type": "object", "maxProperties": _MAX_VARIABLES}
    if described:
        ranges["description"] = "The range of every variable, written as for check_calculation; {} when there is none."
    side = {"type": "string", "minLength": 1, "maxLength": _MAX_SIDE_CHARS}
    return {"type": "object", "additionalProperties": False, "required": ["lhs", "op", "rhs", "vars"],
            "properties": {"lhs": side, "op": {"type": "string", "enum": list(OPERATORS)}, "rhs": side,
                           "vars": ranges}}


def item_cells(described: bool = False) -> Dict[str, Any]:
    """The schema of an item's cells; the meaning of each is spelled out where ``described``."""
    def text(words: str) -> Dict[str, Any]:
        return {"type": "string", **({"description": words} if described else {})}

    return {
        "say": {**text(
            "This part of the reply's content in note form; the writer reads nothing else of the point. "
            "[N] where the student sees source N cited; (new: its meaning in a few words) after a term or "
            "symbol new to the student; [fig-1] to show that figure from <figures>, with what to find in it."),
            "minLength": 1},
        "basis": text(
            "What it rests on, in a few words: \"made up\" for an example or numbers of your own; [material 2] "
            "for source 2 of this turn; [point 3] or [student s1] for an item of this plan; [wiki D1] for a page "
            "you opened or were given."),
        "check": {
            "type": "object", "additionalProperties": False, "required": ["run", "judge"],
            "properties": {
                "run": {"type": "array", "maxItems": MAX_CLAIMS_PER_ITEM, "items": _claim_schema(described),
                        **({"description": "What in the point can be calculated, as claims the program runs, "
                                           "each lhs op rhs written as for check_calculation; [] when nothing "
                                           "can be."} if described else {})},
                "judge": text("What the rest is judged by, in a short phrase: a definition, a theorem and its "
                              "conditions, a passage, the points it follows from, what the student says next. "
                              "Not the say again, and not \"correct\", which judges nothing. Not empty when run "
                              "is []."),
            }},
    }


def item_schema(described: bool = False) -> Dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": ["id", "say", "basis", "check"],
            "properties": {"id": {"type": "string"}, **item_cells(described)}}


#: What there is none of is ``null``, never a word for it: code would have to recognise the word.
_TEXT_OR_NULL: Dict[str, Any] = {"type": ["string", "null"]}

PLAN_SCHEMA: Dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["student", "points", "question", "shape", "point_closed", "handoff"],
    "properties": {
        "student": {"type": "array", "items": item_schema(),
                    "description": (
                        "What this plan rests on about the student, one item each: what they said or showed, and "
                        "what you take for granted but cannot see (that they have met a theorem, read a symbol as "
                        "their course does), marked as a guess. say: it, and how it decides where the reply starts "
                        "and how it explains; basis: where it comes from; check.judge: what in their next message "
                        "would show it wrong. Points that rest on one cite it.")},
        "points": {"type": "array", "items": item_schema(described=True),
                   "description": "The reply's content in the order it is taught."},
        "question": {"anyOf": [{"type": "null"}, item_schema()],
                     "description": "The closing question, or null. say: what it must find out, not its wording; "
                                    "check.judge: how each likely answer changes the next turn."},
        "shape": {**_TEXT_OR_NULL, "description": "What the student asked about the reply's length or format, "
                                                  "passed on to the writer; null when they asked nothing about it."},
        "point_closed": {**_TEXT_OR_NULL, "description": "The student's own words, quoted, when they have just "
                                                         "stated correctly what was being taught; else null."},
        "handoff": {"type": "string", "enum": list(HANDOFFS),
                    "description": "academic_affairs when the turn is academic affairs' work (<handoff>), else none."},
        "handoff_request": {**_TEXT_OR_NULL, "description": "With academic_affairs: what the student wants, in a "
                                                            "sentence or two, with \"this\" or \"that table\" "
                                                            "spelled out."},
    },
}

#: Fields of the plan outside its items, which an edit may replace.
_TEXT_FIELDS = ("shape", "point_closed", "handoff_request")

EDIT_SCHEMA: Dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["edits"],
    "properties": {
        "edits": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["action", "id"],
            "properties": {
                "action": {"type": "string", "enum": ["set", "add", "delete", "move"]},
                "id": {"type": "string"},
                **item_cells(),
                "list": {"type": "string", "enum": list(LISTS),
                         "description": "For add: where the item belongs; points when left out."},
                "after": {"type": "string",
                          "description": "For add and move: the id it goes after, \"\" for the first place; "
                                         "the end when left out."},
            }}},
        "shape": _TEXT_OR_NULL,
        "point_closed": _TEXT_OR_NULL,
        "handoff": {"type": "string", "enum": list(HANDOFFS)},
        "handoff_request": _TEXT_OR_NULL,
    },
}
# An edit may change half of a check, so neither half is required there.
del EDIT_SCHEMA["properties"]["edits"]["items"]["properties"]["check"]["required"]


@dataclasses.dataclass(frozen=True)
class PlanItem:
    """One point, one assumption about the student, or the closing question.

    Attributes:
        run: the claims as the planner wrote them, readable or not.
        judge: how what cannot be calculated can be judged.
    """

    id: str
    say: str
    basis: str = ""
    run: Tuple[Any, ...] = ()
    judge: str = ""

    def as_dict(self) -> Dict[str, Any]:
        """The item as it is stored; without claims that are unreadable, over the limit or not valid JSON."""
        return {"id": self.id, "say": self.say, "basis": self.basis,
                "check": {"run": [dict(claim) for claim in self.run
                                  if _well_formed(claim) and _is_json(claim)][:MAX_CLAIMS_PER_ITEM],
                          "judge": self.judge}}


@dataclasses.dataclass(frozen=True)
class TurnPlan:
    """What the planner hands in. The writer reads only :meth:`said`, ``shape`` and ``point_closed``.

    ``handoff_request`` is optional: a tutoring turn has none, and a handoff without one is still a handoff.
    """

    student: Tuple[PlanItem, ...] = ()
    points: Tuple[PlanItem, ...] = ()
    question: Optional[PlanItem] = None
    shape: Optional[str] = None
    point_closed: Optional[str] = None
    handoff: str = NONE_MARK
    handoff_request: Optional[str] = None

    @property
    def asks_question(self) -> bool:
        return self.question is not None

    @property
    def items(self) -> Tuple[PlanItem, ...]:
        """Every item, in the order it is shown."""
        return (*self.student, *self.points, *((self.question,) if self.question else ()))

    def said(self) -> str:
        """What the student is to be told and asked, in order."""
        return "\n".join(item.say for item in (*self.points, *((self.question,) if self.question else ())))

    def stored_points(self) -> Dict[str, Any]:
        """``student``, ``points`` and ``question`` in the form of ``tm.turn_points.v1``."""
        return {"student": [item.as_dict() for item in self.student],
                "points": [item.as_dict() for item in self.points],
                "question": self.question.as_dict() if self.question else None}

    def with_text(self, change: Callable[[str], str]) -> "TurnPlan":
        """The plan with ``change`` applied to its words; ids and claims stay as they are."""
        def item(old: PlanItem) -> PlanItem:
            return dataclasses.replace(old, say=change(old.say), basis=change(old.basis), judge=change(old.judge))

        return dataclasses.replace(
            self, student=tuple(map(item, self.student)), points=tuple(map(item, self.points)),
            question=item(self.question) if self.question else None,
            **{name: change(text) for name in _TEXT_FIELDS if (text := getattr(self, name))})


def _well_formed(claim: Any) -> bool:
    return (isinstance(claim, Mapping) and set(claim) == {"lhs", "op", "rhs", "vars"}
            and all(isinstance(claim[side], str) and 0 < len(claim[side]) <= _MAX_SIDE_CHARS
                    for side in ("lhs", "rhs"))
            and claim["op"] in OPERATORS and isinstance(claim["vars"], Mapping)
            and len(claim["vars"]) <= _MAX_VARIABLES)


def _is_json(claim: Any) -> bool:
    """Whether strict JSON can hold it: Python's reader lets a bare ``Infinity`` or half a character in."""
    try:
        json.dumps(claim, ensure_ascii=False, allow_nan=False).encode()
    except ValueError:
        return False
    return True


# ── problems ──────────────────────────────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class Problem:
    """A reason to refuse a plan. ``where`` is an item id or a field name; ``message`` is for the model."""

    code: Literal["not_an_object", "wrong_type", "empty", "empty_say", "empty_check", "repeated_id",
                  "missing_citation", "claim_fails"]
    where: str
    message: str


def format_problems(plan: TurnPlan) -> List[Problem]:
    """What makes the plan unusable as written; a turn that is handed over needs no points."""
    if plan.handoff != NONE_MARK:
        return []
    problems = []
    if not plan.points and plan.question is None:
        problems.append(Problem("empty", "points", "there is nothing to teach or ask: write the points, or a question"))
    seen = set()
    for item in plan.items:
        if not item.say:
            problems.append(Problem("empty_say", item.id, "say is empty: write what this item holds, or delete it"))
        if not item.run and not item.judge:
            problems.append(Problem("empty_check", item.id,
                                    "check is empty: give claims in run, or say in judge what it is judged by"))
        if item.id in seen:
            problems.append(Problem("repeated_id", item.id,
                                    "this id is used twice: write the plan again with a different id for each item"))
        seen.add(item.id)
    return problems


@dataclasses.dataclass(frozen=True)
class Given:
    """What the planner has really been given this turn, and so may cite."""

    materials: FrozenSet[int] = frozenset()
    wiki: FrozenSet[str] = frozenset()


#: A citation in a basis. One whose "number" has no digit, "[point estimate]", is text.
CITATION = re.compile(r"\[(material|point|student|wiki)\s+([^\[\]\n]{1,80})\]", re.I)


def citations(basis: str) -> List[Tuple[str, str]]:
    """The citations in a basis as ``(kind, number)``. Other bracketed words, "[point estimate]", are text."""
    found = []
    for match in CITATION.finditer(basis):
        numbers = [part.strip() for part in re.split(r"[,，、]", match.group(2))]
        if all(re.search(r"\d", number) for number in numbers):
            found += [(match.group(1).lower(), number) for number in numbers]
    return found


def cited_materials(plan: TurnPlan) -> Tuple[int, ...]:
    """The source numbers the plan's bases cite, in order."""
    return tuple(dict.fromkeys(int(number) for item in plan.items for kind, number in citations(item.basis)
                               if kind == "material" and number.isdecimal()))


def citation_problems(plan: TurnPlan, given: Given) -> List[Problem]:
    """Citations of something that is not there. A turn that is handed over is not checked."""
    if plan.handoff != NONE_MARK:
        return []
    ids = {item.id for item in plan.items}
    reasons = {"material": "is not a source you were given this turn",
               "wiki": "is not a page you opened or were given this turn: open it first, or take the citation out",
               "point": "is not in this plan: cite an id the plan has, or take the citation out",
               "student": "is not in this plan: cite an id the plan has, or take the citation out"}
    problems = []
    for item in plan.items:
        for kind, number in dict.fromkeys(citations(item.basis)):
            there = (number.isdecimal() and int(number) in given.materials if kind == "material"
                     else number.upper() in given.wiki if kind == "wiki" else number in ids)
            if not there:
                problems.append(Problem("missing_citation", item.id, f"[{kind} {number}] {reasons[kind]}"))
    return problems


# ── reading what the model wrote ──────────────────────────────────────────────────


def read_plan(raw: Any) -> Union[TurnPlan, List[Problem]]:
    """The plan the model wrote, or why it cannot be read as one.

    What is missing is read as absent, and a field the plan does not have is dropped: neither is worth
    another call. :func:`format_problems` then says whether the plan can be used.
    """
    if not isinstance(raw, Mapping):
        return [Problem("not_an_object", "(root)", "write one JSON object with the plan")]
    lists: Dict[str, Tuple[PlanItem, ...]] = {}
    problems = []
    for name, prefix in (("student", "s"), ("points", "")):
        value = raw.get(name) or []
        if not isinstance(value, list):
            problems.append(Problem("wrong_type", name, "must be a list of items"))
            continue
        lists[name] = tuple(_item(entry, f"{prefix}{place}") for place, entry in enumerate(value, 1))
    asked = raw.get("question")
    question = None
    if asked:
        question = _item(asked, "q1")
    if problems:
        return problems
    return TurnPlan(**lists, question=question, handoff=handoff_named(raw.get("handoff")) or NONE_MARK,
                    **{name: _text(raw.get(name)) or None for name in _TEXT_FIELDS})


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _item(raw: Any, default_id: str) -> PlanItem:
    if isinstance(raw, str):
        return PlanItem(default_id, raw.strip())
    if not isinstance(raw, Mapping):
        return PlanItem(default_id, "")
    run, judge = _check(raw.get("check"))
    return PlanItem(_id(raw.get("id")) or default_id, _text(raw.get("say")), _text(raw.get("basis")),
                    run or (), judge or "")


def _id(value: Any) -> str:
    return str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def _check(raw: Any) -> Tuple[Optional[Tuple[Any, ...]], Optional[str]]:
    """``run`` and ``judge`` as given, ``None`` for the one that is not: some models fill every field with ``null``."""
    if isinstance(raw, str):
        return None, raw.strip()
    if not isinstance(raw, Mapping):
        return None, None
    run, judge = raw.get("run"), raw.get("judge")
    claims = (run,) if isinstance(run, Mapping) else tuple(run) if isinstance(run, list) else ()
    return claims if run is not None else None, _text(judge) if judge is not None else None


def handoff_named(value: Any) -> str:
    """The handoff a loosely written value names (``"`Academic affairs`."``); empty when it names none."""
    if not isinstance(value, str):
        return ""
    word = re.sub(r"[\s_-]+", "_", value.lower().strip(_END_MARKS + _QUOTES))
    return word if word in HANDOFFS else ""


def salvage(plan: TurnPlan) -> Optional[TurnPlan]:
    """A badly formed plan as one the writer can use, or ``None`` when it says nothing.

    Items without words go and a repeated id gets the next free number; nothing is made up.
    """
    taken = {item.id for item in plan.items}
    used = set()

    def kept(items: Iterable[PlanItem]) -> Tuple[PlanItem, ...]:
        result = []
        for item in items:
            if not item.say:
                continue
            if item.id in used:
                item = dataclasses.replace(item, id=_free_id(taken, ""))
                taken.add(item.id)
            used.add(item.id)
            result.append(item)
        return tuple(result)

    student, points = kept(plan.student), kept(plan.points)
    question = next(iter(kept((plan.question,) if plan.question else ())), None)
    whole = dataclasses.replace(plan, student=student, points=points, question=question)
    return whole if whole.handoff != NONE_MARK or points or question else None


def _free_id(taken: Iterable[str], prefix: str) -> str:
    numbers = [int(match.group(1)) for match in (re.fullmatch(re.escape(prefix) + r"(\d+)", id_) for id_ in taken)
               if match]
    return f"{prefix}{max(numbers, default=0) + 1}"


# ── editing ───────────────────────────────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class Edited:
    """``refused`` names, for the model, each edit that was left out; ``changed`` lists the ids touched."""

    plan: TurnPlan
    changed: Tuple[str, ...]
    refused: Tuple[str, ...]


class _EditRefused(ValueError):
    """An edit that names something the plan does not have; the message is for the model."""


def edit_plan(plan: TurnPlan, raw: Any, *, may_be_empty: bool = False) -> Edited:
    """Apply the edits in order. One that cannot be applied is left out and the others stand.

    Ids never change, so what other items cite keeps its meaning.

    Args:
        may_be_empty: the call changes something outside the plan, so it need not change the plan.
    """
    args = raw if isinstance(raw, Mapping) else {}
    lists: Dict[str, List[PlanItem]] = {
        "student": list(plan.student), "points": list(plan.points),
        "question": [plan.question] if plan.question else []}
    changed: List[str] = []
    refused: List[str] = []
    edits = args.get("edits")
    for place, edit in enumerate([edits] if isinstance(edits, Mapping) else edits
                                 if isinstance(edits, list) else [], 1):
        try:
            changed.append(_apply(lists, edit))
        except _EditRefused as exc:
            refused.append(f"edit {place}: {exc}")
    fields = {name: _text(args[name]) or None for name in _TEXT_FIELDS if name in args}
    if args.get("handoff") is not None:
        fields["handoff"] = handoff_named(args["handoff"]) or plan.handoff
        if not handoff_named(args["handoff"]):
            refused.append("handoff: use none or academic_affairs")
    if not changed and not refused and not fields and not may_be_empty:
        refused.append("edits: nothing to change was given")
    edited = dataclasses.replace(
        plan, student=tuple(lists["student"]), points=tuple(lists["points"]),
        question=next(iter(lists["question"]), None), **fields)
    return Edited(edited, tuple(dict.fromkeys([*changed, *fields])), tuple(refused))


def _apply(lists: Dict[str, List[PlanItem]], edit: Any) -> str:
    if not isinstance(edit, Mapping):
        raise _EditRefused("must be an object with action and id")
    action, id_ = edit.get("action"), _id(edit.get("id"))
    if action == "add":
        return _add(lists, edit, id_)
    where = [name for name in LISTS for item in lists[name] if item.id == id_]
    if not where:
        raise _EditRefused(f"no item has the id {id_ or '(none)'}")
    if len(where) > 1:
        raise _EditRefused(f"{id_} is the id of {len(where)} items; write the plan again with different ids")
    items = lists[where[0]]
    index = next(i for i, item in enumerate(items) if item.id == id_)
    if action == "delete":
        del items[index]
    elif action == "move":
        if edit.get("after") == id_:
            raise _EditRefused(f"{id_} cannot go after itself")
        target = _place([item for item in items if item.id != id_], edit)
        items.insert(target, items.pop(index))
    elif action == "set":
        items[index] = _with_cells(items[index], edit)
    else:
        raise _EditRefused("action must be set, add, delete or move")
    return id_


def _with_cells(item: PlanItem, edit: Mapping[str, Any]) -> PlanItem:
    cells: Dict[str, Any] = {name: _text(edit[name]) for name in ("say", "basis") if edit.get(name) is not None}
    run, judge = _check(edit.get("check"))
    cells.update({name: value for name, value in (("run", run), ("judge", judge)) if value is not None})
    if not cells:
        raise _EditRefused(f"set {item.id} gives no say, basis or check")
    return dataclasses.replace(item, **cells)


def _add(lists: Dict[str, List[PlanItem]], edit: Mapping[str, Any], id_: str) -> str:
    name = edit.get("list") or "points"
    if name not in LISTS:
        raise _EditRefused(f"list must be one of {', '.join(LISTS)}")
    taken = {item.id for items in lists.values() for item in items}
    if id_ in taken:
        raise _EditRefused(f"{id_} is in use; give the new item another id")
    if name == "question" and lists[name]:
        raise _EditRefused(f"there is a question already ({lists[name][0].id}); set or delete it")
    new = _item(edit, _free_id(taken, {"points": "", "student": "s", "question": "q"}[name]))
    lists[name].insert(_place(lists[name], edit), new)
    return new.id


def _place(items: Sequence[PlanItem], edit: Mapping[str, Any]) -> int:
    if edit.get("after") is None:
        return len(items)
    after = _id(edit["after"])
    if not after:
        return 0
    for index, item in enumerate(items):
        if item.id == after:
            return index + 1
    raise _EditRefused(f"after names {after}, which is not in the same list")


# ── showing a draft to the model ──────────────────────────────────────────────────


def _claim_line(claim: Any) -> str:
    if not _well_formed(claim):
        return json.dumps(claim, ensure_ascii=False)
    ranges = ", ".join(f"{name}: {_range(value)}" for name, value in claim["vars"].items())
    return f"{claim['lhs']} {claim['op']} {claim['rhs']}" + (f"  ({ranges})" if ranges else "")


def _range(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def plan_listing(plan: TurnPlan, results: Mapping[str, Sequence[str]], problems: Sequence[Problem]) -> str:
    """The whole draft once, each item under its id, with the result of each check beside it.

    Args:
        results: by item id, one line for each of its claims.
        problems: those that belong to an item stand under it; a failed claim has its line already.
    """
    lines: List[str] = []
    for title, items in (("student", plan.student), ("points", plan.points),
                         ("question", (plan.question,) if plan.question else ())):
        if not items:
            continue
        lines.append(f"{title}:")
        for item in items:
            lines.append(f"{item.id}. {item.say}")
            if item.basis:
                lines.append(f"   basis: {item.basis}")
            outcomes = [*results.get(item.id, ()), *[""] * len(item.run)]
            lines += [f"   run {n}: {_claim_line(claim)} -> {outcome}" if outcome else
                      f"   run {n}: {_claim_line(claim)}"
                      for n, (claim, outcome) in enumerate(zip(item.run, outcomes), 1)]
            if item.judge:
                lines.append(f"   judge: {item.judge}")
            lines += [f"   PROBLEM: {problem.message}" for problem in dict.fromkeys(problems)
                      if problem.where == item.id and problem.code != "claim_fails"]
    shown = {"shape": plan.shape, "point_closed": plan.point_closed,
             "handoff": plan.handoff if plan.handoff != NONE_MARK else None, "handoff_request": plan.handoff_request}
    lines += [f"{name}: {text}" for name, text in shown.items() if text]
    return "\n".join(lines)


__all__ = [
    "ACADEMIC_AFFAIRS", "CITATION", "EDIT_SCHEMA", "Edited", "Given", "HANDOFFS", "LISTS", "MAX_CLAIMS_PER_ITEM", "NONE_MARK",
    "PLAN_SCHEMA", "PlanItem", "Problem", "TurnPlan", "citation_problems", "citations", "cited_materials",
    "edit_plan", "format_problems", "handoff_named", "plan_listing", "read_plan", "salvage",
]
