"""Reads the JSON object a model wrote, also when its LaTeX has single backslashes.

:func:`read_arguments` reads the arguments of a tool call and says where they cannot be read, so that the
model can put that place right instead of guessing.
"""

from __future__ import annotations

import dataclasses
import json
import re
from typing import Any, Dict, List, Optional, Tuple

_FENCE = re.compile(r"^```[A-Za-z0-9_-]*\s*\n?(.*?)\n?```\s*$", re.S)
_MISREAD = re.compile(r"[\t\n\r\x08\x0c](?=[A-Za-z])|[\x08\x0c]")
_KEPT_ESCAPE = re.compile(r'\\(?:\\|"|/|u[0-9A-Fa-f]{4}|[bfnrt](?![A-Za-z]))|\\')
#: Characters shown on each side of the place where arguments cannot be read.
_SHOWN = 60
_CLOSING = {"{": "}", "[": "]"}


@dataclasses.dataclass(frozen=True)
class Arguments:
    """What a tool call sent: ``value``, or ``None`` and the ``problem`` to tell the model.

    ``problem`` quotes the arguments, so it must not be logged.
    """

    value: Optional[Dict[str, Any]]
    problem: str = ""


def read_arguments(raw: str) -> Arguments:
    """The arguments of a tool call, as :func:`parse_json_object` reads them, and in two more cases.

    An object that holds only ``arguments`` stands for what is in it: some models wrap a call once more.
    Brackets missing at the very end are added, as nothing else can stand there. Any other mistake could be
    put right in more than one way, so it is left to the model.
    """
    read = _read(raw)
    if read.value is not None and set(read.value) == {"arguments"}:
        inner = read.value["arguments"]
        if isinstance(inner, dict):
            return Arguments(inner)
        if isinstance(inner, str):
            return _read(inner)
    return read


def _read(raw: str) -> Arguments:
    value = parse_json_object(raw)
    if value is not None:
        return Arguments(value)
    body = (raw or "").strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1).strip()
    start = body.find("{")
    if start < 0:
        return Arguments(None, "The arguments must be one JSON object, and there is none.")
    body = body[start:]
    left_open, in_string = _left_open(body)
    if left_open and not in_string and body[-1] in "}]":
        value = parse_json_object(body + "".join(_CLOSING[mark] for mark in reversed(left_open)))
        if value is not None and _alike(value):
            return Arguments(value)
    return Arguments(None, _where_it_breaks(body))


def _left_open(text: str) -> Tuple[List[str], bool]:
    """The brackets still open at the end of ``text``, and whether it ends inside a string."""
    marks: List[str] = []
    in_string = escaped = False
    for character in text:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
        elif character == '"':
            in_string = True
        elif character in "{[":
            marks.append(character)
        elif character in "}]" and marks and _CLOSING[marks[-1]] == character:
            marks.pop()
    return marks, in_string


def _alike(value: Any) -> bool:
    """Whether the objects in each list at the end of ``value`` share a field with the first.

    When they do not, a bracket was left out further up, and the last ones slipped into the wrong list.
    """
    while value and isinstance(value, (dict, list)):
        if isinstance(value, list):
            rows = [row for row in value if isinstance(row, dict)]
            if any(not set(row) & set(rows[0]) for row in rows[1:]):
                return False
            value = value[-1]
        else:
            value = list(value.values())[-1]
    return True


def _where_it_breaks(body: str) -> str:
    try:
        json.loads(body)
        return "The arguments must be one JSON object."
    except json.JSONDecodeError as exc:
        error = exc
    at = error.pos
    if error.msg.startswith("Invalid \\"):
        # Single backslashes are read as they are meant; what cannot be read is something else.
        try:
            json.loads(_KEPT_ESCAPE.sub(_double_lone, body))
        except json.JSONDecodeError as exc:
            error, at = exc, exc.pos
            for match in _KEPT_ESCAPE.finditer(body):
                if match.start() >= at:
                    break
                at -= match.group(0) == "\\"
    left_open, _in_string = _left_open(body[:at])
    before, rest = body[:at].rstrip(), body[at:].lstrip()
    if not rest:
        closing = "".join(_CLOSING[mark] for mark in reversed(left_open))
        reason = f"They end too early; still open there, to be closed in this order: {closing}"
    elif error.msg.startswith("Expecting ',' delimiter") and left_open:
        reason = f"Expected there: , or {_CLOSING[left_open[-1]]}"
        if before.endswith('"') and rest[0] not in "]})":
            reason += '. If the quotation mark before it belongs to the text, write it \\"'
    else:
        reason = error.msg.removesuffix(" at").removesuffix(" starting")
    shown = ("…" if at > _SHOWN else "") + body[max(0, at - _SHOWN):at] + ">>>" + body[at:at + _SHOWN]
    shown += "…" if len(body) > at + _SHOWN else ""
    return ("The arguments are not valid JSON. They can be read up to the place marked >>> here, "
            f"character {at + 1}:\n{shown}\n{reason}.")


def parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    """Tolerate fenced JSON and model-written single-backslash LaTeX, not old plan fields."""
    body = (text or "").strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1).strip()
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        return None
    body = body[start:end + 1]
    parsed = _loads(body)
    if parsed is None or _has_misread(parsed):
        repaired = _loads(_KEPT_ESCAPE.sub(_double_lone, body))
        if repaired is not None:
            parsed = repaired
    return parsed


def _has_misread(value: Any) -> bool:
    if isinstance(value, str):
        return bool(_MISREAD.search(value))
    if isinstance(value, dict):
        return any(_has_misread(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_misread(item) for item in value)
    return False


def _double_lone(match: "re.Match[str]") -> str:
    return "\\\\" if match.group(0) == "\\" else match.group(0)


def _loads(body: str) -> Optional[Dict[str, Any]]:
    try:
        value = json.loads(body)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
