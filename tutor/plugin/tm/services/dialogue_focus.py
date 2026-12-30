"""The dialogue turn's 本轮焦点: the planner declares it with the plan, code turns it into the event.

The planner knows which point it is planning for, so it fills one more plan field, offered only when
the turn has course points (a ready mastery snapshot). The declaration is a plan, not a delivery: it
becomes an event only for a reply that reached the student, and a reply that may have been cut off
covers its points at most partially. A bad declaration costs the turn its event, never a model call.
"""

from __future__ import annotations

from collections.abc import Mapping
import dataclasses
import json
import re
from typing import Any

from .academic_contracts import MAX_FOCUS_POINTS
from .dialogue_memory import strip_archive_ids
from .sp_messages import XmlText
from .turn_focus_reporting import focus_candidates, focus_event

FIELD = "turn_focus"
ASSET = "dialogue/planner/runtime/course_points"
_SENTENCES = {"learner_said": 120, "taught": 200}
_STATES = {"not_started": "not started", "in_progress": "partly explained", "explained": "explained",
           "explained_qa_only": "only questions about it answered"}
_ITEM = {
    "relation": ("teach", "qa"),
    "coverage": ("partial", "complete"),
}
#: ``skip`` is ours alone: it reaches academic affairs as ``next``, on a record that says so.
_NAVIGATION = ("stay", "next", "skip", "back")
#: Academic affairs refuses an event whose sentences hold markup (its ``_focus_valid``).
_MARKUP = re.compile(r"\*\*+|__+")
#: ``x**2`` and ``x ** 2``, unlike the marks around bold text.
_POWER = re.compile(r"(?<=[A-Za-z0-9)\]])\*\*(?=[A-Za-z0-9(+-])|(?<=\s)\*\*(?=\s)")


class FocusRejected(ValueError):
    """The declaration cannot be used; the message is a fixed code, safe to log."""


@dataclasses.dataclass(frozen=True)
class CoursePoints:
    """The snapshot points one turn may report, under turn-local labels."""

    rows: Mapping[str, Mapping[str, Any]]
    current_id: str | None = None
    recent: tuple[Mapping[str, Any], ...] = ()

    @classmethod
    def from_view(cls, view: Any) -> CoursePoints | None:
        """``None`` without a ready snapshot: the planner is then asked nothing."""
        candidates = focus_candidates(view)
        if not candidates:
            return None
        states = {point["id"]: point.get("explanation_state") for point in view.points()}
        current = view.current() or {}
        return cls(
            rows={label: {**row, "state": states.get(row["id"])} for label, row in candidates.items()},
            current_id=current.get("kp_id"),
            recent=tuple(current.get("recent_turns") or ()))

    def prompt(self, prompts: Any) -> str:
        lines = []
        for label, row in self.rows.items():
            line = f"{label}{' (current point)' if row['current'] else ''}: {_data(row['name'])}"
            if row["objective"]:
                line += f" | objective: {_data(row['objective'])}"
            if row["state"]:
                line += f" | {_STATES[row['state']]}"
            lines.append(line)
            if row["current"]:
                lines += [
                    f"  condition {_data(condition['condition_id'])}: {_data(condition['text'])}"
                    for condition in row.get("conditions", ())
                ]
                lines += [f"  explained before ({turn['coverage']}): {_data(turn['taught'])}"
                          for turn in self.recent]
        return prompts.render(ASSET, points="\n".join(lines)).strip()

    def schema(self) -> dict[str, Any]:
        """The plan field; what each part means is in :data:`ASSET`."""
        item = {"label": {"type": "string", "enum": list(self.rows)},
                **{name: {"type": "string", "enum": list(values)} for name, values in _ITEM.items()},
                **{name: {"type": "string", "maxLength": limit} for name, limit in _SENTENCES.items()}}
        return {"type": "object", "additionalProperties": False, "required": ["points", "navigation"],
                "properties": {
                    "points": {"type": "array", "maxItems": MAX_FOCUS_POINTS, "items": {
                        "type": "object", "additionalProperties": False,
                        "required": list(item), "properties": item}},
                    "navigation": {"type": "string", "enum": list(_NAVIGATION)}}}

    def event(self, declared: Any, *, english: bool, cut_off: bool = False) -> dict[str, Any]:
        """The ``turn_focus`` event data for a delivered turn.

        Raises:
            FocusRejected: the declaration is missing or invalid; the turn then reports nothing.
        """
        points, navigation = self._read(declared)
        if cut_off:
            points = [{**point, "coverage": "partial"} for point in points]
        points, action = self._place(points, navigation, english)
        data = focus_event(points, action, candidate_ids=frozenset(r["id"] for r in self.rows.values()))
        if data is None:
            raise FocusRejected("invalid_event")
        return data

    def _read(self, declared: Any) -> tuple[list[dict[str, Any]], str]:
        if declared is None:
            raise FocusRejected("missing")
        if not isinstance(declared, Mapping) or not isinstance(declared.get("points"), list):
            raise FocusRejected("wrong_shape")
        if declared.get("navigation") not in _NAVIGATION:
            raise FocusRejected("unknown_navigation")
        if len(declared["points"]) > MAX_FOCUS_POINTS:
            raise FocusRejected("too_many_points")
        points: list[dict[str, Any]] = []
        for item in declared["points"]:
            if not isinstance(item, Mapping):
                raise FocusRejected("wrong_shape")
            label = item.get("label")
            if not isinstance(label, str) or label not in self.rows:
                raise FocusRejected("unknown_label")
            if any(item.get(name) not in values for name, values in _ITEM.items()):
                raise FocusRejected("unknown_value")
            if any(point["kp_id"] == self.rows[label]["id"] for point in points):
                raise FocusRejected("duplicate_point")
            points.append({"kp_id": self.rows[label]["id"], **{name: item[name] for name in _ITEM},
                           **{name: _sentence(item.get(name), limit)
                              for name, limit in _SENTENCES.items()}})
        return points, declared["navigation"]

    def _place(self, points: list[dict[str, Any]], navigation: str,
               english: bool) -> tuple[list[dict[str, Any]], str]:
        """One 主讲 point at most, and the navigation academic affairs applies to it.

        The cursor follows the first 主讲 point: ``next`` goes to the point after it, a jump to the
        point itself, and ``complete`` past it. So an earlier point is 主讲 only when the student went
        back to it, and ``next`` is reported on the current point, which it leaves. A turn that
        teaches the current point is not leaving it, whatever the student called it; and only an
        explicit ``skip`` leaves a point nobody has explained: right after a point is finished, the
        snapshot's current point already is the student's "next one".
        """
        current = next((p for p in points if p["kp_id"] == self.current_id), None)
        main, action = None, "continue"
        earlier = next((p for p in points if p is not current and p["relation"] == "teach"), None)
        if navigation == "back" and earlier is not None:
            main, action = earlier, "return"
        elif current is not None and current["relation"] == "teach":
            main = current
        elif navigation == "skip" and self.current_id is not None:
            main, action = self._skipped(english), "next"
        elif navigation == "next" and self._current_started():
            main, action = current or self._left(english), "next"
        others = [{**p, "relation": "qa"} for p in points
                  if main is None or p["kp_id"] != main["kp_id"]]
        placed = [{**main, "relation": "teach"}, *others] if main else others
        return placed[:MAX_FOCUS_POINTS], action if placed else "none"

    def _current_started(self) -> bool:
        return any(row["current"] and row["state"] not in (None, "not_started")
                   for row in self.rows.values())

    def _skipped(self, english: bool) -> dict[str, Any]:
        """The current point, passed over at the student's word."""
        return {"kp_id": self.current_id, "relation": "teach", "coverage": "partial",
                "learner_said": "Asked to skip this point." if english else "要求跳过这个知识点。",
                "taught": ("Skipped this point at the student's request." if english
                           else "按学生的要求跳过了这个知识点。")}

    def _left(self, english: bool) -> dict[str, Any]:
        """The current point on a turn that only moves on from it: navigation needs a 主讲 point."""
        return {"kp_id": self.current_id, "relation": "teach", "coverage": "partial",
                "learner_said": "Asked to move on to the next point." if english else "请求进入下一个知识点。",
                "taught": ("Left this point at the student's request." if english
                           else "按学生的要求离开这个知识点，没有继续讲。")}


def _data(value: Any) -> str:
    return XmlText.text(" ".join(str(value or "").split()))


def _sentence(value: Any, limit: int) -> str:
    """One line of plain text within the wire limit; academic affairs drops the event otherwise."""
    text = strip_archive_ids(value) if isinstance(value, str) else ""
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
    text = _POWER.sub("^", text.replace("`", ""))
    while _MARKUP.search(text):  # removing one mark can join two halves of another
        text = _MARKUP.sub("", text)
    text = text.replace("<", "＜").replace(">", "＞").replace("](", "] (").strip()
    if not text:
        raise FocusRejected("empty_sentence")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def plan_schema(base: Mapping[str, Any], course: CoursePoints | None, *, required: bool = True) -> dict[str, Any]:
    """``base``, with the :data:`FIELD` field when the turn has course points."""
    schema = json.loads(json.dumps(base))
    if course is not None:
        schema["properties"][FIELD] = course.schema()
        if required:
            schema["required"].append(FIELD)
    return schema


__all__ = ["ASSET", "FIELD", "CoursePoints", "FocusRejected", "plan_schema"]
