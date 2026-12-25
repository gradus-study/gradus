# MIT-licensed project file (not derived from DeepTutor sources).
"""The points (要点) of earlier turns as the planner may use them, and those of this turn as they are reported.

Points say what the tutor meant to explain. They are not evidence that the student understood, and the student
never sees them.
"""
from __future__ import annotations

import dataclasses
from typing import Any, Mapping, Optional, Sequence, Tuple

EVENT_TYPE = "turn_points"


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


async def emit(emitter: Any, points: Optional[Mapping[str, Any]]) -> None:
    """Hand this turn's points to the service, which validates them and sends them before ``done``."""
    if emitter is not None and points is not None:
        await emitter({"type": EVENT_TYPE, "data": dict(points)})
