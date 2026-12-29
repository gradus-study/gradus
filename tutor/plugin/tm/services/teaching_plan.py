# MIT-licensed project file (not derived from DeepTutor sources).
"""The plan of one teaching turn: its outline, its points, what code checks in it, and how it is changed.

A plan begins as an outline: for every point (要点) the gist, a sentence the student can say for themselves once
they have read it, and the items it follows from. Then each point is filled with notes
(笔记) for the writer, one thing to a line, and each line says what it rests on and which claims the
program can run. Code checks only what it can know: the form, the labels of a basis, the claims, and whether a
cited number exists. It reads no meaning from the words. How to teach is the planner's.
"""

from __future__ import annotations

import dataclasses
import json
import re
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Literal,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)

NONE_MARK = "none"
ACADEMIC_AFFAIRS = "academic_affairs"
HANDOFFS = (NONE_MARK, ACADEMIC_AFFAIRS)
#: The lists an item can be in; ``question`` holds one item or none.
LISTS = ("student", "points", "question")
MAX_CLAIMS_PER_ITEM = 8
#: Lines of notes of one item; far more than a point one step from what the student knows needs.
MAX_LINES_PER_ITEM = 20
OPERATORS = ("=", ">", ">=", "<", "<=")
_MAX_SIDE_CHARS = 4096
_MAX_VARIABLES = 12

_END_MARKS = " \t\r\n.,;:!?。，、；：！？"
_QUOTES = "`'\"‘’“”"

#: What a line may rest on that has no number to look up.
MADE_UP = "made up"
OWN_KNOWLEDGE = "own knowledge"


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


def _outline_item(gist: str, rests_on: str = "The ids of the earlier items it follows from or rests on, those about "
                                             "the student included; [] when there is none.") -> Dict[str, Any]:
    properties = {"id": {"type": "string"}, "gist": {**_text_schema(gist), "minLength": 1},
                  "from": {"type": "array", "items": {"type": "string"}, "description": rests_on}}
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}


_LINE_CELLS: Dict[str, Any] = {
    "note": _text_schema(
        "One line in English, a sentence or a phrase, that holds one thing: a fact or a condition, one step of a "
        "derivation, a formula or a definition, a set of numbers, an example, or a why. Because and so are part of it "
        "where the line follows from another. A table is one line, and only where setting things side by side is the "
        "teaching. Facts and method only: how to word, open or close the reply is the writer's. The student's own "
        "words and terms stay in their language. [N] where the student sees source N cited; (new: its meaning in a "
        "few words) after a term or symbol new to the student; [fig-1] to show that figure from <figures>, with what "
        "to find in it."),
    "basis": _text_schema(
        "What this line rests on, only as these labels, one or more: [material 2] for source 2 of this turn; "
        "[wiki D1] for a page you opened or were given; [line 1] for an earlier line of the same notes it is worked "
        f"out from, [point 1] for another point; {MADE_UP} for an example or numbers of your own; the student's own "
        f"words, quoted; {OWN_KNOWLEDGE} for what you know and looked up nowhere. The writer does not read it."),
    "run": {"type": "array", "maxItems": MAX_CLAIMS_PER_ITEM, "items": _claim_schema(),
            "description": "One claim for every result in this line that you worked out yourself (a simplification, "
                           "an expansion, an integral, a number), each lhs op rhs written as for "
                           "check_calculation; the program checks them. Small-integer arithmetic needs none. "
                           f"At most {MAX_CLAIMS_PER_ITEM} in all the lines of an item together, those the rest "
                           "depends on first. [] when code cannot check the line."},
}

#: The cell that fills an item of the outline.
_NOTES: Dict[str, Any] = {
    "type": "array", "maxItems": MAX_LINES_PER_ITEM,
    "description": "The notes the writer, another model, writes the reply from, one thing to a line, in the order "
                   "of the argument. Every step of a derivation, every formula, number and example is there, "
                   "because the writer works nothing out and reads only the notes of a point, not its gist. "
                   "Leave out what another point's notes have already, your checking and your notes to yourself. "
                   "Of the closing question: what it must find out, not its wording. For example, of why 1, 4, 9, 16 "
                   "go up by 3, 5, 7: {\"note\": \"n×n square of tiles → (n+1)×(n+1): add n on the right, n on top, 1 in "
                   "the corner\", \"basis\": \"made up\", \"run\": []}, {\"note\": \"so (n+1)² − n² = 2n + 1\", "
                   "\"basis\": \"[line 1]\", \"run\": [{\"lhs\": \"(n+1)**2 - n**2\", \"op\": \"=\", \"rhs\": "
                   "\"2*n + 1\", \"vars\": {\"n\": \"intpos\"}}]}, {\"note\": \"n = 3: 9 + 7 = 16\", \"basis\": "
                   "\"[line 2]\", \"run\": []}.",
    "items": {"type": "object", "additionalProperties": False, "required": list(_LINE_CELLS),
              "properties": {
                  **_LINE_CELLS,
                  "line": {"type": "integer", "minimum": 1,
                           "description": "Only to change single lines of notes that are there already: the number of "
                                          "the line as listed, or the next number for a new last line. What is left "
                                          "out of such a line stays as it was, but a new note without run takes "
                                          "the old claims away. The other lines stay. Without line the notes given replace all of the item's."}}},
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
            "What the student can say for themselves after reading this point and could not before, as one definite "
            "statement in English that is true or false, one step from what they know: not \"boiling point and "
            "pressure\" but \"water boils at a lower temperature on a mountain because the air presses less on it, and "
            "its vapour reaches that lower pressure sooner as it heats\". English is the language its notes are filled "
            "in, whatever the language of the student and the sources (their terms may stay quoted). No calculation and "
            "no citation; those come when it is filled. It is for you and for later turns; the writer does not read it."),
                   "description": "The reply's content in the order it is taught."},
        "question": {"anyOf": [{"type": "null"}, _outline_item(
            "One sentence in English: what the question must find out. It is written before the points: decide first "
            "whether this turn leaves a step to the student, and which; the points then go only as far as what that "
            "step uses.",
            "The ids of the points it rests on, as they will be numbered below, or of items about the student; [] "
            "when there is none.")],
                     "description": "The closing question, or null, as in most turns. For a student whose own "
                                    "first steps of a derivation are right and who asks how it goes on, it is by "
                                    "default the one small step that gives the conclusion: its gist names the "
                                    "step, never the result."},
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
                '{"id": "1", "notes": [{"note": "...", "basis": "...", "run": []}]}')
#: How the notes of an item are written.
_LINES_FORM = 'notes is a list of lines, {"note": "...", "basis": "...", "run": []} each'

FILL_SCHEMA: Dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {
        "items": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["id"],
            "properties": {
                "id": {"type": "string"},
                "notes": _NOTES,
                "gist": {"type": "string", "description": "Only to change the item's sentence in the outline."},
                "basis": {"type": "string",
                          "description": "Only of an item about the student; that of a point is in its lines."},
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

#: What an entry of ``fill_plan`` and a line of its notes may have.
_ITEM_FIELDS = tuple(FILL_SCHEMA["properties"]["items"]["items"]["properties"])
_LINE_FIELDS = tuple(_NOTES["items"]["properties"])


#: The order in which a planner has to write these fields, because each is decided by those before it: who the
#: student is, whether a step is left to them and which, then the points; of a line, what it says before what it
#: rests on. A model writes the fields in the order of the schema it gets, and what lies between it and us may
#: sort that by name, so the names it sees sort in this order too.
_WRITING_ORDER = (("student", "question", "points"), ("note", "basis", "run"))
#: Each of these fields with the name the planner is given for it.
NAMES_TO_WRITE = {name: f"{letter}_{name}" for names in _WRITING_ORDER for letter, name in zip("abc", names)}
#: The names a planner may write, each with the one the plan has for it. The plain names are read as well.
NAMES_WRITTEN = {written: name for name, written in NAMES_TO_WRITE.items()}


def schema_to_write(schema: Mapping[str, Any]) -> Dict[str, Any]:
    """``OUTLINE_SCHEMA`` or ``FILL_SCHEMA``, alone or with more fields, as the planner is given it.

    Only its names and their order differ; :data:`NAMES_WRITTEN` leads back.
    """
    schema = json.loads(json.dumps(schema))
    if "student" in schema["properties"]:
        return _in_writing_order(schema, _WRITING_ORDER[0])
    notes = schema["properties"]["items"]["items"]["properties"]["notes"]
    notes["items"] = _in_writing_order(notes["items"], _WRITING_ORDER[1])
    for name in _WRITING_ORDER[1]:  # the example shows lines as they are written
        notes["description"] = notes["description"].replace(f'"{name}":', f'"{NAMES_TO_WRITE[name]}":')
    return schema


def _in_writing_order(schema: Dict[str, Any], first: Sequence[str]) -> Dict[str, Any]:
    fields = schema["properties"]
    names = [*first, *(name for name in fields if name not in first)]
    return {**schema, "properties": {NAMES_TO_WRITE.get(name, name): fields[name] for name in names},
            "required": [NAMES_TO_WRITE.get(name, name) for name in names if name in schema["required"]]}


@dataclasses.dataclass(frozen=True)
class NoteLine:
    """One line of notes: one thing the writer is to say, for the planner also what it rests on.

    Attributes:
        run: the claims as the planner wrote them, readable or not; empty when code cannot check the line.
    """

    note: str
    basis: str = ""
    run: Tuple[Any, ...] = ()


@dataclasses.dataclass(frozen=True)
class PlanItem:
    """One point, one assumption about the student, or the closing question.

    An assumption is whole with its gist; a point and the question also need their ``notes``.

    Attributes:
        gist: the item's sentence in the outline; of a point, what the student can say after reading it.
        rests_on: ids of the items it follows from.
        basis: what an assumption about the student rests on; that of a point is in its lines.
        stand_in: ``notes`` is only the gist, because time ran out before the item was filled.
    """

    id: str
    notes: Tuple[NoteLine, ...] = ()
    gist: str = ""
    rests_on: Tuple[str, ...] = ()
    basis: str = ""
    stand_in: bool = False

    @property
    def text(self) -> str:
        """The words of the notes, line by line."""
        return "\n".join(line.note for line in self.notes if line.note)

    @property
    def bases(self) -> Tuple[str, ...]:
        return (self.basis, *(line.basis for line in self.notes))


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
        return "\n".join(item.text for item in (*self.points, *((self.question,) if self.question else ())))

    def stored_points(self) -> Dict[str, Any]:
        """``student``, ``points`` and ``question`` in the form of ``tm.turn_points.v2``.

        An item that was never worked out has no notes there.
        """
        def filled(item: PlanItem) -> Dict[str, Any]:
            notes = () if item.stand_in else item.notes
            return {"id": item.id, "gist": item.gist, "from": list(item.rests_on),
                    "notes": [{"note": line.note, "basis": line.basis} for line in notes if line.note]}

        return {"student": [{"id": item.id, "gist": item.gist, "basis": item.basis} for item in self.student],
                "points": [filled(item) for item in self.points],
                "question": filled(self.question) if self.question else None}

    def with_text(self, change: Callable[[str], str]) -> "TurnPlan":
        """The plan with ``change`` applied to its words; ids and claims stay as they are."""
        def item(old: PlanItem) -> PlanItem:
            lines = tuple(dataclasses.replace(line, note=change(line.note), basis=change(line.basis))
                          for line in old.notes)
            return dataclasses.replace(old, notes=lines, basis=change(old.basis), gist=change(old.gist))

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


# ── problems ──────────────────────────────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class Problem:
    """A reason to refuse a plan.

    Attributes:
        where: an item id or a field name.
        message: for the model.
        line: the number of the line of notes it is about; 0 when it is about no single line.
    """

    code: Literal["not_an_object", "wrong_type", "empty", "not_filled", "repeated_id", "wrong_label",
                  "missing_citation", "claim_fails"]
    where: str
    message: str
    line: int = 0

    @property
    def place(self) -> str:
        return f"{self.where} line {self.line}" if self.line else self.where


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
    problems += [Problem("not_filled", id_, f"it is not filled: {_LINES_FORM}; or delete it") for id_ in plan.unfilled]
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


_KINDS = "material|point|student|wiki|line"
#: A label with a number in a note, whole.
CITATION = re.compile(rf"\[({_KINDS})s?(?:[\s:：#]+|(?=[A-Za-z]?\d))([^\[\]\n]{{1,80}})\]", re.I)
_RANGE = r"[-‐‑–—~～至到]|\b(?:to|through)\b"
_IS_RANGE = re.compile(_RANGE, re.I)
#: ``[material 2]–[material 4]``, which cites source 3 as well.
_CITED_TO = re.compile(rf"\[({_KINDS})s?\s*(\w+)\]\s*(?:{_RANGE})\s*\[(?:\1s?\s*)?(\w+)\]", re.I)
_CITED = re.compile(rf"\[({_KINDS})s?(?:[\s:：#-]+|(?=[A-Za-z]?\d))", re.I)
#: The planner names its points and what it assumes of the student as it likes.
_NAME = r"[A-Za-z]*[-_]?\d+(?:[._]\d+)*[A-Za-z]?"
#: The next number of a citation, with what joins it to the one before. At any other word the citation ends.
_NEXT_CITED = {kind: re.compile(rf"((?:[\s,，、;；&+/和或与及]|\b(?:and|or|plus)\b|{_RANGE}|\b{kind}s?(?![A-Za-z]))*)"
                                rf"({number})(?![A-Za-z\d_]|\.\d)", re.I)
               for kind, number in (("material", r"\d+"), ("line", r"\d+"), ("wiki", _NAME), ("point", _NAME), ("student", _NAME))}
_PREFIX_NUMBER = re.compile(r"(\D*)(\d+)")
#: A wider span is no range of sources, lines or points.
_MAX_RANGE = 50
_QUOTATION = r"\"[^\"]+\"|“[^“”]+”|「[^「」]+」|『[^『』]+』|‘[^‘’]+’|(?<!\w)'(?:[^'\n]|(?<=\w)'(?=\w))+'(?!\w)"
_QUOTED = re.compile(_QUOTATION)
_QUOTED_OR_BRACKET = re.compile(_QUOTATION + r"|\[[^\[\]\n]*")
_NUMBERED_SOURCE = re.compile(r"\bsources?(?=[\s:：#-]*\d)", re.I)
_SOURCE_IN_NOTE = re.compile(_QUOTATION + r"|\[(?:source|material)s?[\s:：#]*(\d[\d\s,，、–-]*)\]", re.I)
#: The other labels: what a line rests on that has no number, and the student's words.
_OTHER_LABEL = re.compile(rf"\b(?:{MADE_UP}|{OWN_KNOWLEDGE})\b".replace(" ", r"[\s-]+")
                          + "|" + _QUOTATION, re.I)
_LABELS_FORM = (f"write its basis as labels: [material 2], [wiki D1], [line 1], [point 1], {MADE_UP}, "
                f"{OWN_KNOWLEDGE}, or the student's words in quotation marks")
_CITATION_FORM = "a citation in its basis cannot be read: write its kind and number alone, [material 2] or [material 2, 5]"


def _label_problem(basis: str) -> str:
    """Why the basis of a line cannot be told from its labels, or nothing."""
    read = _read_citations(basis)
    if any(numbered and not numbers for _kind, numbers, numbered in read):
        return _CITATION_FORM
    return "" if any(numbers for _kind, numbers, _numbered in read) or _OTHER_LABEL.search(basis) else _LABELS_FORM


def citations(basis: str) -> List[Tuple[str, str]]:
    """The citations in a basis as ``(kind, number)``. Quoted words and other brackets, "[point estimate]", are text."""
    return [(kind, number) for kind, numbers, _numbered in _read_citations(basis) for number in numbers]


def _read_citations(basis: str) -> List[Tuple[str, List[str], bool]]:
    """Each bracket that begins like a citation: its kind, the numbers read, and whether a digit follows the kind."""
    text = _CITED_TO.sub(r"[\1 \2-\3]", _QUOTED.sub(" ", basis))
    return [(match[1].lower(), _cited_numbers(match[1].lower(), text, match.end()), text[match.end():match.end() + 1].isdigit())
            for match in _CITED.finditer(text)]


def _cited_numbers(kind: str, text: str, place: int) -> List[str]:
    """The numbers or ids from ``place`` on. What follows them, such as a page or a theorem, is not read."""
    found: List[str] = []
    while match := _NEXT_CITED[kind].match(text, place):
        first = _PREFIX_NUMBER.fullmatch(found[-1]) if found and _IS_RANGE.search(match[1]) else None
        last = _PREFIX_NUMBER.fullmatch(match[2])
        if first and last and last[1] in ("", first[1]) and int(first[2]) < int(last[2]) <= int(first[2]) + _MAX_RANGE:
            found += [f"{first[1]}{number}" for number in range(int(first[2]) + 1, int(last[2]) + 1)]
        else:
            found.append(match[2])
        place = match.end()
    return found


def cited_materials(plan: TurnPlan) -> Tuple[int, ...]:
    """The source numbers the plan's bases cite, in order."""
    return tuple(dict.fromkeys(int(number) for item in plan.items for basis in item.bases
                               for kind, number in citations(basis) if kind == "material" and number.isdecimal()))


def citation_problems(plan: TurnPlan, given: Given) -> List[Problem]:
    """Lines that are empty or whose basis has no label or an unreadable one, and citations of something that is not there.

    A turn that is handed over is not checked.
    """
    if plan.handoff != NONE_MARK:
        return []
    ids = {item.id for item in plan.items}
    points, students = {item.id for item in plan.points}, {item.id for item in plan.student}
    reasons = {"material": "is not a source you were given this turn",
               "wiki": "is not a page you opened or were given this turn: open it first, or take the citation out",
               "point": "is not another point of this plan: cite one the plan has, or take the citation out",
               "student": "is not an item about the student in this plan: cite one the plan has, or take the citation out",
               "line": "is not an earlier line of the same notes: cite one before this line"}
    problems = []
    for item in plan.items:
        problems += [Problem("missing_citation", item.id,
                             f"from: {id_} is " + ("the item itself: take it out" if id_ == item.id else
                                                   "not in this plan: name an id the plan has, or take it out"))
                     for id_ in item.rests_on if id_ not in ids or id_ == item.id]
        for line, basis in enumerate(item.bases):  # 0 is the basis of the item itself
            if line and not item.notes[line - 1].note:
                problems.append(Problem("empty", item.id, "it has no note: write it, or write all the notes again "
                                                          "without this line", line))
                continue
            if line and not item.stand_in and (wrong := _label_problem(basis)):
                problems.append(Problem("wrong_label", item.id, wrong, line))
            for kind, number in dict.fromkeys(citations(basis)):
                there = {"material": number.isdecimal() and int(number) in given.materials,
                         "wiki": number.upper() in given.wiki,
                         "line": number.isdecimal() and 0 < int(number) < line,
                         "point": number in points and number != item.id,
                         "student": number in students}[kind]
                if not there:
                    problems.append(Problem("missing_citation", item.id, f"[{kind} {number}] {reasons[kind]}", line))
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


def _basis(value: Any) -> str:
    """The basis, with a source called material in its labels: planners also name it after its ``<source>`` tag."""
    return _QUOTED_OR_BRACKET.sub(lambda match: _NUMBERED_SOURCE.sub("material", match[0]) if match[0][0] == "[" else match[0],
                                  _text(value))


def _note(value: Any) -> str:
    """The note, in which a source is cited by its number alone, as the writer knows it."""
    return _SOURCE_IN_NOTE.sub(lambda match: f"[{match[1]}]" if match[1] else match[0], _text(value))


def _item(raw: Any, default_id: str) -> PlanItem:
    if isinstance(raw, str):
        # One sentence is what the outline asks for; whether the point is worked out in it, nobody said.
        return PlanItem(default_id, gist=raw.strip())
    if not isinstance(raw, Mapping):
        return PlanItem(default_id)
    return PlanItem(_id(raw.get("id")) or default_id, _lines(raw.get("notes")), _text(raw.get("gist")),
                    _ids(raw.get("from")))


def _assumption(raw: Any, default_id: str) -> PlanItem:
    """An item about the student. Its sentence is the gist, wherever the model put it."""
    item = _item(raw, default_id)
    basis = _basis(raw.get("basis")) if isinstance(raw, Mapping) else ""
    return PlanItem(item.id, gist=item.gist or item.text, basis=basis)


def _rows(notes: Any) -> List[Any]:
    """The lines as the model wrote them, also where a single one does not stand in a list."""
    return notes if isinstance(notes, list) else [notes] if notes else []


def _lines(notes: Any) -> Tuple[NoteLine, ...]:
    """The lines, or none when none of them says anything. One written as plain text has no basis, which is then asked for.

    An empty line between others stays: without it ``[line 3]`` would name another line.
    """
    lines = [NoteLine(_note(row.get("note")), _basis(row.get("basis")), _claims(row.get("run")))
             if isinstance(row, Mapping) else NoteLine(_note(row)) for row in _rows(notes)]
    while lines and lines[-1] == NoteLine(""):
        lines.pop()
    return tuple(lines) if any(line.note for line in lines) else ()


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
    is marked, because nothing of it was worked out. Items without words go and a repeated
    id gets the next free number; nothing is made up.
    """
    taken = {item.id for item in plan.items}
    used = set()

    def kept(items: Iterable[PlanItem], spoken: bool = True) -> Tuple[PlanItem, ...]:
        result = []
        for item in items:
            if spoken and not item.notes:
                item = dataclasses.replace(item, notes=(NoteLine(item.gist),) if item.gist else (), stand_in=True)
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
        filled: the ids whose notes were given, whole or some lines of them.
        refused: for the model, each entry that was left out, and why.
        refused_ids: the ids and fields these were meant for, "" where that is not known.
        unchecked: the lines whose claims went with their old words, because none came with the new ones.
    """

    plan: TurnPlan
    changed: Tuple[str, ...]
    filled: Tuple[str, ...]
    refused: Tuple[str, ...]
    refused_ids: Tuple[str, ...] = ()
    unchecked: Tuple[str, ...] = ()


class _EntryRefused(ValueError):
    """An entry that names something the plan does not have; the message is for the model."""


def fill_plan(plan: TurnPlan, raw: Any, *, may_be_empty: bool = False, used: Iterable[str] = ()) -> Filled:
    """Apply the entries in order. One that cannot be applied is left out and the others stand.

    Ids never change, so what other items follow from keeps its meaning.

    Args:
        may_be_empty: the call changes something outside the plan, so it need not change the plan.
        used: ids that earlier drafts had; a new item that comes without an id gets none of them.
    """
    args = raw if isinstance(raw, Mapping) else {}
    lists: Dict[str, List[PlanItem]] = {
        "student": list(plan.student), "points": list(plan.points),
        "question": [plan.question] if plan.question else []}
    changed: List[str] = []
    refused: List[str] = []
    missed: List[str] = []
    filled: List[str] = []
    without_run: List[Tuple[str, int]] = []
    used = {*used, *(item.id for item in plan.items)}
    entries = _entries(args)
    if entries is None:
        refused.append(ENTRIES_FORM)
        missed.append("")
    for place, entry in enumerate(entries or (), 1):
        try:
            id_ = _apply(lists, entry, used)
        except _EntryRefused as exc:
            refused.append(f"entry {place}: {exc}")
            missed.append(_id(entry.get("id")) if isinstance(entry, Mapping) else "")
        else:
            changed.append(id_)
            used.add(id_)
            without_run += [(id_, int(_id(row["line"]))) for row in _rows(entry.get("notes"))
                            if isinstance(row, Mapping) and row.get("line") is not None and row.get("run") is None]
            filled += [id_] if _lines(entry.get("notes")) else []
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
    claimed, claims = (dict(((item.id, number), line.run) for item in one.items for number, line in enumerate(item.notes, 1))
                       for one in (plan, after))
    unchecked = tuple(f"{id_} line {number}" for id_, number in dict.fromkeys(without_run)
                      if claimed.get((id_, number)) and not claims.get((id_, number)))
    return Filled(after, tuple(dict.fromkeys([*changed, *fields])), tuple(dict.fromkeys(filled)), tuple(refused),
                  tuple(missed), unchecked)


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


def _apply(lists: Dict[str, List[PlanItem]], edit: Any, used: Iterable[str]) -> str:
    if not isinstance(edit, Mapping):
        raise _EntryRefused("must be an object with an id")
    action, id_ = edit.get("action") or "set", _id(edit.get("id"))
    _refuse_unknown_fields(edit, id_ or "(no id)")
    if action == "add":
        return _add(lists, edit, id_, used)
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


def _refuse_unknown_fields(edit: Mapping[str, Any], id_: str) -> None:
    """Refuse an entry with a field that an item or a line of its notes does not have.

    Left out unread, it would change the plan in a way nobody wrote: a ``line`` beside the notes would
    make them replace all the item's. A field that is ``null`` is one not given.
    """
    unknown = [name for name, value in edit.items() if value is not None and name not in _ITEM_FIELDS]
    if "line" in unknown:
        raise _EntryRefused(f"{id_} has line beside its notes: give line in each line of notes to change these "
                            "lines, or in none to write all the notes again")
    if unknown:
        raise _EntryRefused(f"{id_} has {', '.join(unknown)}, which an item does not have"
                            + ("; note, basis and run stand in a line of its notes" if set(unknown) & set(_LINE_FIELDS)
                               else "") + f". An item has only {', '.join(_ITEM_FIELDS)}")
    for row in _rows(edit.get("notes")):
        unknown = [name for name, value in row.items() if value is not None and name not in _LINE_FIELDS] \
            if isinstance(row, Mapping) else []
        if unknown:
            raise _EntryRefused(f"{id_} has {', '.join(unknown)} in a line of its notes, which a line does not have. "
                                f"A line has only {', '.join(_LINE_FIELDS)}")


def _with_cells(item: PlanItem, edit: Mapping[str, Any], *, assumption: bool) -> PlanItem:
    # Some models fill every field with ``null``: that is a cell not given.
    given = {name: value for name, value in edit.items() if value is not None}
    names = ("gist", "basis") if assumption else ("gist",)
    cells: Dict[str, Any] = {name: (_basis if name == "basis" else _text)(given[name]) for name in names if name in given}
    if "from" in given:
        cells["rests_on"] = _ids(given["from"])
    if "notes" in given:
        if not assumption:
            cells["notes"] = _changed_lines(item, _rows(given["notes"]))
        elif _lines(given["notes"]):
            cells.setdefault("gist", "\n".join(line.note for line in _lines(given["notes"])))
    if not cells:
        raise _EntryRefused(f"{item.id} is given nothing to fill or change"
                            + ("; the basis of a point stands in a line of its notes" if "basis" in given else ""))
    return dataclasses.replace(item, **cells)


def _changed_lines(item: PlanItem, rows: List[Any]) -> Tuple[NoteLine, ...]:
    """The lines given, or those of the item with the numbered ones changed.

    New words that come without claims lose the old ones, which were about something else.
    """
    numbers = [row.get("line") if isinstance(row, Mapping) else None for row in rows]
    if all(number is None for number in numbers):
        return _lines(rows)
    if None in numbers:
        raise _EntryRefused(f"{item.id} has notes with line and notes without: give line in all of them to change "
                            "these lines, or in none to write all the notes again")
    lines = list(item.notes)
    for number, row in zip(numbers, rows):
        place = int(text) if (text := _id(number)).isdecimal() else 0
        if not 0 < place <= len(lines) + 1:
            raise _EntryRefused(f"{item.id} has {len(lines)} lines: line {_id(number) or '(none)'} is not one of them")
        old = lines[place - 1] if place <= len(lines) else NoteLine("")
        note = _note(row.get("note")) or old.note
        new = NoteLine(note, old.basis if row.get("basis") is None else _basis(row["basis"]),
                       _claims(row["run"]) if row.get("run") is not None else old.run if note == old.note else ())
        if not new.note:
            raise _EntryRefused(f"{item.id} line {place} is new and has no note")
        lines[place - 1:place] = [new]
    return tuple(lines)


def _add(lists: Dict[str, List[PlanItem]], edit: Mapping[str, Any], id_: str, used: Iterable[str]) -> str:
    name = edit.get("list") or "points"
    if name not in LISTS:
        raise _EntryRefused(f"list must be one of {', '.join(LISTS)}")
    taken = {item.id for items in lists.values() for item in items}
    if id_ in taken:
        raise _EntryRefused(f"{id_} is in use; give the new item another id")
    if name == "question" and lists[name]:
        raise _EntryRefused(f"there is a question already ({lists[name][0].id}); set or delete it")
    new = (_assumption if name == "student" else _item)(
        edit, _free_id(used, {"points": "", "student": "s", "question": "q"}[name]))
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
    """The whole plan once: each item's gist and what it follows from, and the lines that have been filled under it.

    Args:
        results: by item id, one line for each of its claims, those of all its notes in order.
        problems: those that belong to an item stand under it or under its line; a failed claim has its line
            already, and the caller says what is not filled.
    """
    lines: List[str] = []
    place = {item.id: number for number, item in enumerate(plan.items)}

    def named(id_: str, line: int, indent: str) -> List[str]:
        return [f"{indent}PROBLEM: {problem.message}" for problem in dict.fromkeys(problems)
                if (problem.where, problem.line) == (id_, line) and problem.code not in ("claim_fails", "not_filled")]

    for title, items in (("student", plan.student), ("points", plan.points),
                         ("question", (plan.question,) if plan.question else ())):
        if not items:
            continue
        lines.append(f"{title}:")
        for item in items:
            rests_on = f"  <- {', '.join(item.rests_on)}" if item.rests_on else ""
            lines.append(f"{item.id}. {item.gist}{rests_on}")
            lines += [f"   basis: {item.basis}"] if item.basis else []
            outcomes = iter(results.get(item.id, ()))
            for number, line in enumerate(item.notes, 1):
                basis = f"  (basis: {line.basis})" if line.basis else ""
                lines.append(f"   line {number}: {_indented(line.note)}{basis}")
                for n, claim in enumerate(line.run, 1):
                    outcome = next(outcomes, "")
                    lines.append(f"      run {n}: {_claim_line(claim)}" + (f" -> {outcome}" if outcome else ""))
                lines += [f"      note: [point {id_}] does not come before it" for kind, id_ in dict.fromkeys(citations(line.basis))
                          if kind == "point" and place.get(id_, -1) > place[item.id]]
                lines += named(item.id, number, "      ")
            later = [id_ for id_ in item.rests_on if place.get(id_, -1) >= place[item.id]]
            if later:
                lines.append(f"   note: from names {', '.join(later)}, which does not come before it")
            lines += named(item.id, 0, "   ")
    shown = {"shape": plan.shape, "point_closed": plan.point_closed,
             "handoff": plan.handoff if plan.handoff != NONE_MARK else None, "handoff_request": plan.handoff_request}
    lines += [f"{name}: {text}" for name, text in shown.items() if text]
    return "\n".join(lines)


def _indented(note: str) -> str:
    """A note of several rows, a table, so that none of them looks like another line of the listing."""
    return note.replace("\n", "\n      ")


__all__ = [
    "ACADEMIC_AFFAIRS", "CITATION", "ENTRIES_FORM", "FILL_SCHEMA", "Filled", "Given", "HANDOFFS", "LISTS", "MADE_UP",
    "MAX_CLAIMS_PER_ITEM", "MAX_LINES_PER_ITEM", "NAMES_TO_WRITE", "NAMES_WRITTEN", "NONE_MARK", "NoteLine", "OUTLINE_SCHEMA", "OWN_KNOWLEDGE", "PlanItem",
    "Problem", "SUBMIT_FIELD", "TurnPlan", "citation_problems", "citations", "cited_materials", "fill_plan",
    "format_problems", "handoff_named", "plan_listing", "read_plan", "salvage", "schema_to_write",
]
