# MIT-licensed project file (not derived from DeepTutor sources).
"""The points (要点) of earlier turns as the planner may use them, and those of this turn as they are reported.

Points say what the tutor meant to explain. They are not evidence that the student understood, and the student
never sees them.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import re
from html import escape
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from .citation_marks import number_brackets
from .source_identity import MODEL_LABELS
from .teaching_plan import CITATION, TurnPlan, cited_materials

log = logging.getLogger(__name__)

EVENT_TYPE = "turn_points"
SCHEMA = "tm.turn_points.v1"
#: Role of a history row that holds the points of an earlier turn; the writer never gets one.
POINTS_ROLE = "points"
#: Limits of ``PointMaterial`` in the contract.
_MAX_TITLE_CHARS = 300
_MAX_CHUNK_IDS = 32
#: What the service keeps of one turn (its ``TURN_POINTS_MAX_BYTES``); it drops longer data whole.
MAX_BYTES = 32 * 1024

#: ``[3]–[5]`` and ``[3–5]`` cite source 4 as well.
_RANGE = re.compile(r"\[(\d+)(?:\]\s*[-–—~～至到]\s*\[|\s*[-–—~～]\s*)(\d+)\]")
_OF_THAT_TURN = {"material": "its material", "point": "its point", "student": "its assumption", "wiki": "wiki page"}


@dataclasses.dataclass(frozen=True)
class EarlierTurn:
    """One entry of the request's ``earlier_turns`` (``EarlierTurn`` in tm.turn_request.v6).

    Attributes:
        turns_ago: 1 for the turn before this one; every student turn counts.
        archive_id: reads the turn's original text through the session source.
        reply_index: where the reply is in the request's messages; ``None`` when the turn is not in them.
        student: the student's words of a turn that is not in the messages, otherwise empty.
        points: the turn's ``turn_points`` data (``tm.turn_points.v1``), already validated.
    """

    turns_ago: int
    archive_id: str
    reply_index: Optional[int]
    student: str
    points: Mapping[str, Any]


def earlier_turns(raw: Any) -> Tuple[EarlierTurn, ...]:
    """The entries the service validated, oldest first; empty when the host sent none."""
    return tuple(EarlierTurn(**item) for item in raw) if isinstance(raw, Sequence) else ()


def event_data(plan: TurnPlan, items: Sequence[Any]) -> Dict[str, Any]:
    """The ``turn_points`` data of a tutoring plan. Data that is too long goes without its claims.

    Args:
        items: the turn's sources; source ``N`` of the plan is ``items[N - 1]``.
    """
    numbers = set(cited_materials(plan))
    for item in plan.items:
        numbers |= _cited(item.notes, range(1, len(items) + 1))
    materials = [row for n in sorted(numbers) if 0 < n <= len(items) and (row := _material(n, items[n - 1]))]
    data = {"schema": SCHEMA, **plan.stored_points(), "materials": materials}
    size = len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace"))
    if size > MAX_BYTES:
        # Of all it holds, only the claims are not read again in a later turn.
        log.warning("turn_points without claims: %d bytes", size)
        for item in (*data["student"], *data["points"], *([data["question"]] if data["question"] else [])):
            item["check"]["run"] = []
    return data


def _cited(say: str, given: Sequence[int]) -> Set[int]:
    marks = {number for bracket in number_brackets(say, given) if not bracket.indexes for number in bracket.ids}
    for first, last in ((int(a), int(b)) for a, b in _RANGE.findall(say)):
        if {first, last} <= marks:
            marks |= set(given) & set(range(first, last))
    return marks & set(given)


def _material(n: int, item: Any) -> Optional[Dict[str, Any]]:
    """The contract's row for one source; ``None`` for one it has no name for."""
    if item is None or item.source_identity not in MODEL_LABELS:
        return None
    page = item.page
    if isinstance(page, str) and page.strip().isdecimal():
        page = int(page)
    return {"n": n, "source_identity": item.source_identity,
            "title": (item.book_title or item.title or "")[:_MAX_TITLE_CHARS],
            "page": page if type(page) is int and page > 0 else None,
            "chunk_ids": list(dict.fromkeys(item.given_ids))[:_MAX_CHUNK_IDS]}


def for_planner(turn: EarlierTurn, *, can_read: bool) -> str:
    """The points of an earlier turn as the planner reads them.

    Its citations are put into words, and every other number in brackets outside math loses them. Written as
    they were, ``[point 2]`` or ``[2]`` would name an item of the new draft or a source of this turn. Nothing in
    it can pass for a tag, or for a line on which somebody speaks. The claims are left out; what the other points were judged by stays.

    Args:
        can_read: whether the turn's words can be opened, so that its id is of use.
    """
    data = turn.points
    materials = data["materials"]
    given = {row["n"] for row in materials}

    def words(text: str) -> str:
        for bracket in reversed(number_brackets(text, given)):
            cites = not bracket.indexes and given.issuperset(bracket.ids)
            named = f"({_OF_THAT_TURN['material'] + ' ' if cites else ''}{bracket.numbers})"
            text = text[:bracket.start] + named + text[bracket.end:]
        text = CITATION.sub(lambda m: f"({_OF_THAT_TURN[m[1].lower()]} {m[2].strip()})"
                            if re.search(r"\d", m[2]) else m[0], text)
        return "\n   ".join(_plain(text).splitlines())

    def listed(items: Sequence[Mapping[str, Any]]) -> List[str]:
        lines = []
        for item in items:
            lines.append(f"{_line(item['id'])}. {words(item['say'])}")
            lines += [f"   {name}: {words(text)}" for name, text in (
                ("basis", item["basis"]), ("judge", item["check"]["judge"])) if text]
        return lines

    archive = f' archive_id="{escape(turn.archive_id)}"' if can_read else ""
    lines = []
    for heading, items in (("assumed about the student:", data["student"]), ("points:", data["points"]),
                           ("question:", [data["question"]] if data["question"] else [])):
        lines += [heading, *listed(items)] if items else []
    if materials:
        lines.append("materials of that turn, not retrieved in this one:")
        lines += [f"{row['n']}. " + ", ".join(part for part in (
            MODEL_LABELS[row["source_identity"]], _line(row["title"]), f"p. {row['page']}" if row["page"] else "") if part)
            for row in materials]
    return "\n".join([f'<earlier_points turns_ago="{turn.turns_ago}"{archive}>', *lines, "</earlier_points>"])


def _plain(text: str) -> str:
    """``text`` without tags. ``&`` stays as it is: it aligns formulas in LaTeX."""
    return text.replace("<", "&lt;").replace(">", "&gt;")


def _line(text: str) -> str:
    return " ".join(_plain(text).split())


async def emit(emitter: Any, points: Optional[Mapping[str, Any]]) -> None:
    """Hand this turn's points to the service, which validates them and sends them before ``done``."""
    if emitter is not None and points is not None:
        await emitter({"type": EVENT_TYPE, "data": dict(points)})
