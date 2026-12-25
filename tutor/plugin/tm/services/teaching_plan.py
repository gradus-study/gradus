# MIT-licensed project file (not derived from DeepTutor sources).
"""The plan of one teaching turn: its outline, its points, what code checks in it, and how it is changed.

A plan begins as an outline: for every point (要点) one sentence, the gist, and the items it follows from.
Then each point is filled with notes for the writer, what they rest on and the claims the program
can run. Code checks only what it can know: the form, the claims, and whether a cited number exists. It
reads no meaning from the words. How to teach is the planner's.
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
MAX_CLAIMS_PER_ITEM = 8
#: Claims kept of one item in ``tm.turn_points.v1``, as its contract has it; no later turn reads them.
_MAX_STORED_CLAIMS = 4
OPERATORS = ("=", ">", ">=", "<", "<=")
_MAX_SIDE_CHARS = 4096
_MAX_VARIABLES = 12

_END_MARKS = " \t\r\n.,;:!?。，、；：！？"
_QUOTES = "`'\"‘’“”"

#: The basis that tells a later turn that a point was never worked out or checked.
STAND_IN_BASIS = "only the outline's sentence, not worked out"


def _claim_schema() -> Dict[str, Any]:
    ranges: Dict[str, Any] = {
        "type": "object", "maxProperties": _MAX_VARIABLES,
        "description": "The range of every variable, written as for check_calculation; {} when there is none. "
                       "The ends of an interval are numbers, and which of them belong to it is said by a string: "
                       '0 ≤ x < 1 is {"x": ["interval", 0, 1, "[)"]}.'}
    side = {"type": "string", "minLength": 1, "maxLength": _MAX_SIDE_CHARS}
    return {"type": "object", "additionalProperties": False, "required": ["lhs", "op", "rhs", "vars"],
            "properties": {"lhs": side, "op": {"type": "string", "enum": list(OPERATORS)}, "rhs": side,
                           "vars": ranges}}


def _text_schema(description: str) -> Dict[str, Any]:
    return {"type": "string", "description": description}


def _outline_item(gist: str) -> Dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": ["id", "gist", "from"],
            "properties": {"id": {"type": "string"}, "gist": {**_text_schema(gist), "minLength": 1},
                           "from": {"type": "array", "items": {"type": "string"},
                                    "description": "The ids of the earlier items it follows from or rests on, "
                                                   "those about the student included; [] when there is none."}}}


#: The cells that fill an item of the outline.
_FILLING: Dict[str, Any] = {
    "notes": _text_schema(
        "Notes in English for the writer, another model that writes the reply from them; not sentences for the "
        "student. Short phrases and arrows, with every step of a derivation, every formula, number and example in "
        "full, because the writer works nothing out; the student's own words and terms stay in their language. "
        "Leave out what another point's notes have already, your checking and your notes to yourself. For example: "
        "\"why 1, 4, 9, 16 go up by 3, 5, 7: n×n square of tiles → (n+1)×(n+1): add n on the right, n on top, 1 in "
        "the corner, so (n+1)² − n² = 2n + 1; n = 3: 9 + 7 = 16; the student's \"每次多加两块\" is true of the "
        "step, not of the total\". A table only where setting things side by side is the teaching. [N] where the "
        "student sees source N cited; (new: its meaning in a few words) after a term or symbol new to the student; "
        "[fig-1] to show that figure from <figures>, with what to find in it. Of the question: what it must find "
        "out, not its wording. Of a point the writer reads only the notes, not its gist."),
    "basis": _text_schema(
        "Only what can be looked up: [material 2] for source 2 of this turn; [wiki D1] for a page you opened or "
        "were given; \"made up\" for an example or numbers of your own; the student's own words, quoted. Else \"\"."),
    "run": {"type": "array", "maxItems": MAX_CLAIMS_PER_ITEM, "items": _claim_schema(),
            "description": "One claim for every result in the point that you worked out yourself (a simplification, "
                           "an expansion, an integral, a number), each lhs op rhs written as for "
                           "check_calculation; the program checks them. "
                           f"At most {MAX_CLAIMS_PER_ITEM}, those the rest depends on first. "
                           "[] only when the point has no such result."},
}


#: What there is none of is ``null``, never a word for it: code would have to recognise the word.
_TEXT_OR_NULL: Dict[str, Any] = {"type": ["string", "null"]}

OUTLINE_SCHEMA: Dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["student", "points", "question", "shape", "point_closed", "handoff"],
    "properties": {
        "student": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["id", "gist", "basis"],
            "properties": {"id": {"type": "string"},
                           "gist": {**_text_schema(
                               "One short sentence in English, which the writer reads too: what the student asks, "
                               "where they are stuck, or what they know or are taken to know, and where the "
                               "explanation starts because of it. English also when the student writes in another "
                               "language: the writer puts English into the reply language, and what reaches it in "
                               "that language already it copies; their own words and terms may stay quoted as they "
                               "wrote them."), "minLength": 1},
                           "basis": _text_schema("The student's own words, quoted, or \"guess\"; the writer does not read it.")}},
                    "description": (
                        "What this plan rests on about the student, one item each: what they ask, said or showed, and "
                        "what you take for granted but cannot see (that they have met a theorem, read a symbol as "
                        "their course does). Points that rest on one name it in from.")},
        "points": {"type": "array", "items": _outline_item(
            "One sentence in English, the language its notes are filled in, whatever the language of the student and "
            "the sources (their terms may stay quoted): what this point establishes or shows. No formula worked out, "
            "no calculation, no citation; those come when it is filled."),
                   "description": "The reply's content in the order it is taught."},
        "question": {"anyOf": [{"type": "null"}, _outline_item(
            "One sentence in English: what the question must find out.")],
                     "description": "The closing question, or null."},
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

#: Filling and submitting in one call: a model that sends one call in a reply would need another for the second.
SUBMIT_FIELD = "submit"
#: Fields of the plan outside its items, which an edit may replace.
_TEXT_FIELDS = ("shape", "point_closed", "handoff_request")
#: What a call that fills the plan may hold beside ``items``.
_OUTSIDE_ITEMS = (*_TEXT_FIELDS, "handoff", "turn_focus", "items", SUBMIT_FIELD)
#: Said of a filling that cannot be read.
ENTRIES_FORM = ('items: must be a list with one object for each item to fill, '
                '{"id": "1", "notes": "...", "basis": "...", "run": []}')

FILL_SCHEMA: Dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {
        "items": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["id"],
            "properties": {
                "id": {"type": "string"},
                **_FILLING,
                "gist": {"type": "string", "description": "Only to change the item's sentence in the outline."},
                "from": {"type": "array", "items": {"type": "string"},
                         "description": "Only to change what the item follows from."},
                "action": {"type": "string", "enum": ["set", "add", "delete", "move"],
                           "description": "set, which fills or changes the item, when left out."},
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
        SUBMIT_FIELD: {"type": "boolean",
                       "description": "true hands the plan in with this call, as submit_plan would; false when left "
                                      "out."},
    },
}


@dataclasses.dataclass(frozen=True)
class PlanItem:
    """One point, one assumption about the student, or the closing question.

    An assumption is whole with its gist; a point and the question also need their ``notes``.

    Attributes:
        run: the claims as the planner wrote them, readable or not.
        gist: the item's sentence in the outline.
        rests_on: ids of the items it follows from.
        stand_in: ``notes`` is only the gist, because time ran out before the item was filled.
    """

    id: str
    notes: str = ""
    basis: str = ""
    run: Tuple[Any, ...] = ()
    gist: str = ""
    rests_on: Tuple[str, ...] = ()
    stand_in: bool = False


@dataclasses.dataclass(frozen=True)
class TurnPlan:
    """What the planner hands in. The writer reads only :meth:`reading`, :meth:`said`, ``shape`` and ``point_closed``.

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

    @property
    def unfilled(self) -> Tuple[str, ...]:
        """The ids of the points, and of the question, that have no ``notes`` yet."""
        return tuple(item.id for item in self.items[len(self.student):] if not item.notes)

    def resting_on(self, changed: str) -> Dict[str, str]:
        """The items that follow from the ``changed`` one, directly or through others.

        Returns:
            By id, in the order of the plan: the item it goes through, empty when none.
        """
        found, reached = {changed: ""}, [changed]
        for source in reached:  # it grows while it is read
            for item in self.items:
                if source in item.rests_on and item.id not in found:
                    found[item.id] = "" if source == changed else source
                    reached.append(item.id)
        return {item.id: found[item.id] for item in self.items if item.id in found and item.id != changed}

    def reading(self) -> str:
        """What the student asks, where they are and where to start, for the writer to go by, not to pass on."""
        return "\n".join(item.gist for item in self.student)

    def said(self) -> str:
        """The notes on what the student is to be told and asked, in order."""
        return "\n".join(item.notes for item in (*self.points, *((self.question,) if self.question else ())))

    def stored_points(self) -> Dict[str, Any]:
        """``student``, ``points`` and ``question`` in the form of ``tm.turn_points.v1``.

        What an item follows from is put before its basis as citations. The gist of a point has no place there.
        """
        students = {item.id for item in self.student}

        def stored(item: PlanItem) -> Dict[str, Any]:
            cited = citations(item.basis)
            rests_on = [(("student" if id_ in students else "point"), id_) for id_ in item.rests_on]
            basis = [f"[{kind} {id_}]" for kind, id_ in rests_on if (kind, id_) not in cited]
            basis += [item.basis] if item.basis else []
            basis += [STAND_IN_BASIS] if item.stand_in else []
            # Without claims that are unreadable, over the limit or not valid JSON.
            run = [dict(claim) for claim in item.run if _well_formed(claim) and _is_json(claim)]
            return {"id": item.id, "say": item.notes or item.gist, "basis": " ".join(basis),
                    "check": {"run": run[:_MAX_STORED_CLAIMS], "judge": ""}}

        return {"student": [stored(item) for item in self.student],
                "points": [stored(item) for item in self.points],
                "question": stored(self.question) if self.question else None}

    def with_text(self, change: Callable[[str], str]) -> "TurnPlan":
        """The plan with ``change`` applied to its words; ids and claims stay as they are."""
        def item(old: PlanItem) -> PlanItem:
            return dataclasses.replace(old, notes=change(old.notes),
                                       basis=change(old.basis), gist=change(old.gist))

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

    code: Literal["not_an_object", "wrong_type", "empty", "not_filled", "repeated_id",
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
    for item in plan.student:
        if not item.gist:
            problems.append(Problem("empty", item.id, "gist is empty: write it, or delete the item"))
    problems += [Problem("not_filled", id_, "it is not filled: give its notes, or delete it") for id_ in plan.unfilled]
    for item in plan.items:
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
        problems += [Problem("missing_citation", item.id, f"from: {id_} is not in this plan: name an id the plan has, or take it out")
                     for id_ in item.rests_on if id_ not in ids]
        for kind, number in dict.fromkeys(citations(item.basis)):
            there = (number.isdecimal() and int(number) in given.materials if kind == "material"
                     else number.upper() in given.wiki if kind == "wiki" else number in ids)
            if not there:
                problems.append(Problem("missing_citation", item.id, f"[{kind} {number}] {reasons[kind]}"))
    return problems


# ── reading what the model wrote ──────────────────────────────────────────────────


def read_plan(raw: Any) -> Union[TurnPlan, List[Problem]]:
    """The outline the model wrote, or why it cannot be read as one. What it already filled is read too.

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
        read = _assumption if name == "student" else _item
        lists[name] = tuple(read(entry, f"{prefix}{place}") for place, entry in enumerate(value, 1))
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
        # One sentence is what the outline asks for; whether the point is worked out in it, nobody said.
        return PlanItem(default_id, gist=raw.strip())
    if not isinstance(raw, Mapping):
        return PlanItem(default_id, "")
    return PlanItem(_id(raw.get("id")) or default_id, _text(raw.get("notes")), _text(raw.get("basis")),
                    _claims(raw.get("run")), _text(raw.get("gist")), _ids(raw.get("from")))


def _assumption(raw: Any, default_id: str) -> PlanItem:
    """An item about the student. Its sentence is the gist, wherever the model put it."""
    item = _item(raw, default_id)
    return dataclasses.replace(item, gist=item.gist or item.notes, notes="", run=())


def _id(value: Any) -> str:
    return str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def _ids(value: Any) -> Tuple[str, ...]:
    values = re.split(r"[,，、]", value) if isinstance(value, str) else value if isinstance(value, list) else [value]
    return tuple(dict.fromkeys(filter(None, map(_id, values))))


def _claims(value: Any) -> Tuple[Any, ...]:
    return (value,) if isinstance(value, Mapping) else tuple(value) if isinstance(value, list) else ()


def handoff_named(value: Any) -> str:
    """The handoff a loosely written value names (``"`Academic affairs`."``); empty when it names none."""
    if not isinstance(value, str):
        return ""
    word = re.sub(r"[\s_-]+", "_", value.lower().strip(_END_MARKS + _QUOTES))
    return word if word in HANDOFFS else ""


def salvage(plan: TurnPlan) -> Optional[TurnPlan]:
    """An unfinished or badly formed plan as one the writer can use, or ``None`` when it says nothing.

    A point that was not filled has its gist for notes, so that no step is missing from the middle of an argument; it
    is marked, and its claims go, because nothing of it was worked out. Items without words go and a repeated
    id gets the next free number; nothing is made up.
    """
    taken = {item.id for item in plan.items}
    used = set()

    def kept(items: Iterable[PlanItem], spoken: bool = True) -> Tuple[PlanItem, ...]:
        result = []
        for item in items:
            if spoken and not item.notes:
                item = dataclasses.replace(item, notes=item.gist, run=(), stand_in=True)
            if not (item.notes or item.gist):
                continue
            if item.id in used:
                item = dataclasses.replace(item, id=_free_id(taken, ""))
                taken.add(item.id)
            used.add(item.id)
            result.append(item)
        return tuple(result)

    student, points = kept(plan.student, spoken=False), kept(plan.points)
    question = next(iter(kept((plan.question,) if plan.question else ())), None)
    whole = dataclasses.replace(plan, student=student, points=points, question=question)
    return whole if whole.handoff != NONE_MARK or points or question else None


def _free_id(taken: Iterable[str], prefix: str) -> str:
    numbers = [int(match.group(1)) for match in (re.fullmatch(re.escape(prefix) + r"(\d+)", id_) for id_ in taken)
               if match]
    return f"{prefix}{max(numbers, default=0) + 1}"


# ── filling and changing ───────────────────────────────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class Filled:
    """What a call to fill or change the plan came to.

    Attributes:
        changed: the ids and fields touched.
        filled: the ids whose ``notes`` were given.
        refused: for the model, each entry that was left out, and why.
        refused_ids: the ids and fields these were meant for, "" where that is not known.
    """

    plan: TurnPlan
    changed: Tuple[str, ...]
    filled: Tuple[str, ...]
    refused: Tuple[str, ...]
    refused_ids: Tuple[str, ...] = ()


class _EntryRefused(ValueError):
    """An entry that names something the plan does not have; the message is for the model."""


def fill_plan(plan: TurnPlan, raw: Any, *, may_be_empty: bool = False) -> Filled:
    """Apply the entries in order. One that cannot be applied is left out and the others stand.

    Ids never change, so what other items follow from keeps its meaning.

    Args:
        may_be_empty: the call changes something outside the plan, so it need not change the plan.
    """
    args = raw if isinstance(raw, Mapping) else {}
    lists: Dict[str, List[PlanItem]] = {
        "student": list(plan.student), "points": list(plan.points),
        "question": [plan.question] if plan.question else []}
    changed: List[str] = []
    refused: List[str] = []
    missed: List[str] = []
    filled: List[str] = []
    entries = _entries(args)
    if entries is None:
        refused.append(ENTRIES_FORM)
        missed.append("")
    for place, entry in enumerate(entries or (), 1):
        try:
            id_ = _apply(lists, entry)
        except _EntryRefused as exc:
            refused.append(f"entry {place}: {exc}")
            missed.append(_id(entry.get("id")) if isinstance(entry, Mapping) else "")
        else:
            changed.append(id_)
            filled += [id_] if _text(entry.get("notes")) else []
    fields = {name: _text(args[name]) or None for name in _TEXT_FIELDS if name in args}
    if args.get("handoff") is not None:
        fields["handoff"] = handoff_named(args["handoff"]) or plan.handoff
        if not handoff_named(args["handoff"]):
            refused.append("handoff: use none or academic_affairs")
            missed.append("handoff")
    if not changed and not refused and not fields and not may_be_empty:
        refused.append("items: nothing to change was given")
        missed.append("")
    after = dataclasses.replace(
        plan, student=tuple(lists["student"]), points=tuple(lists["points"]),
        question=next(iter(lists["question"]), None), **fields)
    return Filled(after, tuple(dict.fromkeys([*changed, *fields])), tuple(dict.fromkeys(filled)), tuple(refused),
                  tuple(missed))


def _entries(args: Mapping[str, Any]) -> Optional[List[Any]]:
    """The entries of a call, also where they do not stand in a list; ``None`` when it is unclear what they are."""
    value = args.get("items")
    if value is None:
        # Some models leave ``items`` out and write what belongs in it.
        value = {name: cell for name, cell in args.items() if name not in _OUTSIDE_ITEMS and cell is not None}
    if isinstance(value, list):
        return value
    if not isinstance(value, Mapping):
        return None
    if not value or "id" in value:
        return [value] if value else []
    found: List[Any] = []
    for name, cell in value.items():
        rows = cell if isinstance(cell, list) else [cell]
        if not all(isinstance(row, Mapping) for row in rows):
            return None
        if name in LISTS:  # filled in the shape of the outline
            if not all(_id(row.get("id")) for row in rows):
                return None
        elif isinstance(cell, list) or _id(cell.get("id")) not in ("", name):
            return None
        else:
            rows = [{**cell, "id": name}]
        found += rows
    return found


def _apply(lists: Dict[str, List[PlanItem]], edit: Any) -> str:
    if not isinstance(edit, Mapping):
        raise _EntryRefused("must be an object with an id")
    action, id_ = edit.get("action") or "set", _id(edit.get("id"))
    if action == "add":
        return _add(lists, edit, id_)
    where = [name for name in LISTS for item in lists[name] if item.id == id_]
    if not where:
        raise _EntryRefused(f"no item has the id {id_ or '(none)'}; a new one needs the action add")
    if len(where) > 1:
        raise _EntryRefused(f"{id_} is the id of {len(where)} items; write the plan again with different ids")
    items = lists[where[0]]
    index = next(i for i, item in enumerate(items) if item.id == id_)
    if action == "delete":
        del items[index]
    elif action == "move":
        if edit.get("after") == id_:
            raise _EntryRefused(f"{id_} cannot go after itself")
        target = _place([item for item in items if item.id != id_], edit)
        items.insert(target, items.pop(index))
    elif action == "set":
        items[index] = _with_cells(items[index], edit, assumption=where[0] == "student")
    else:
        raise _EntryRefused("action must be set, add, delete or move")
    return id_


def _with_cells(item: PlanItem, edit: Mapping[str, Any], *, assumption: bool) -> PlanItem:
    # Some models fill every field with ``null``: that is a cell not given.
    cells: Dict[str, Any] = {name: _text(edit[name]) for name in ("notes", "basis", "gist") if edit.get(name) is not None}
    if edit.get("run") is not None:
        cells["run"] = _claims(edit["run"])
    if edit.get("from") is not None:
        cells["rests_on"] = _ids(edit["from"])
    if assumption:
        cells.pop("run", None)
        notes = cells.pop("notes", "")
        if notes:
            cells.setdefault("gist", notes)
    if not cells:
        raise _EntryRefused(f"{item.id} is given nothing to fill or change")
    return dataclasses.replace(item, **cells)


def _add(lists: Dict[str, List[PlanItem]], edit: Mapping[str, Any], id_: str) -> str:
    name = edit.get("list") or "points"
    if name not in LISTS:
        raise _EntryRefused(f"list must be one of {', '.join(LISTS)}")
    taken = {item.id for items in lists.values() for item in items}
    if id_ in taken:
        raise _EntryRefused(f"{id_} is in use; give the new item another id")
    if name == "question" and lists[name]:
        raise _EntryRefused(f"there is a question already ({lists[name][0].id}); set or delete it")
    new = (_assumption if name == "student" else _item)(
        edit, _free_id(taken, {"points": "", "student": "s", "question": "q"}[name]))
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
    raise _EntryRefused(f"after names {after}, which is not in the same list")


# ── showing a draft to the model ──────────────────────────────────────────────────


def _claim_line(claim: Any) -> str:
    if not _well_formed(claim):
        return json.dumps(claim, ensure_ascii=False)
    ranges = ", ".join(f"{name}: {_range(value)}" for name, value in claim["vars"].items())
    return f"{claim['lhs']} {claim['op']} {claim['rhs']}" + (f"  ({ranges})" if ranges else "")


def _range(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def plan_listing(plan: TurnPlan, results: Mapping[str, Sequence[str]], problems: Sequence[Problem]) -> str:
    """The whole plan once: each item's gist and what it follows from, and what has been filled under it.

    Args:
        results: by item id, one line for each of its claims.
        problems: those that belong to an item stand under it; a failed claim has its line already, and
            the caller says what is not filled.
    """
    lines: List[str] = []
    place = {item.id: number for number, item in enumerate(plan.items)}
    for title, items in (("student", plan.student), ("points", plan.points),
                         ("question", (plan.question,) if plan.question else ())):
        if not items:
            continue
        lines.append(f"{title}:")
        for item in items:
            rests_on = f"  <- {', '.join(item.rests_on)}" if item.rests_on else ""
            lines.append(f"{item.id}. {item.gist}{rests_on}")
            lines += [f"   {name}: {text}" for name, text in (("notes", item.notes), ("basis", item.basis)) if text]
            outcomes = [*results.get(item.id, ()), *[""] * len(item.run)]
            lines += [f"   run {n}: {_claim_line(claim)} -> {outcome}" if outcome else
                      f"   run {n}: {_claim_line(claim)}"
                      for n, (claim, outcome) in enumerate(zip(item.run, outcomes), 1)]
            later = [id_ for id_ in item.rests_on if place.get(id_, -1) >= place[item.id]]
            if later:
                lines.append(f"   note: from names {', '.join(later)}, which does not come before it")
            lines += [f"   PROBLEM: {problem.message}" for problem in dict.fromkeys(problems)
                      if problem.where == item.id and problem.code not in ("claim_fails", "not_filled")]
    shown = {"shape": plan.shape, "point_closed": plan.point_closed,
             "handoff": plan.handoff if plan.handoff != NONE_MARK else None, "handoff_request": plan.handoff_request}
    lines += [f"{name}: {text}" for name, text in shown.items() if text]
    return "\n".join(lines)


__all__ = [
    "ACADEMIC_AFFAIRS", "CITATION", "ENTRIES_FORM", "FILL_SCHEMA", "Filled", "Given", "HANDOFFS", "LISTS", "MAX_CLAIMS_PER_ITEM",
    "NONE_MARK", "OUTLINE_SCHEMA", "PlanItem", "Problem", "STAND_IN_BASIS", "SUBMIT_FIELD", "TurnPlan", "citation_problems",
    "citations", "cited_materials", "fill_plan", "format_problems", "handoff_named", "plan_listing", "read_plan",
    "salvage",
]
