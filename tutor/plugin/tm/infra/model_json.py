"""Reads the JSON object a model wrote, also when its LaTeX has single backslashes.

:func:`read_arguments` reads the arguments of a tool call and says where they cannot be read, so that the
model can put that place right instead of guessing.
"""

from __future__ import annotations

import dataclasses
import json
import re
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple

_FENCE = re.compile(r"^```[A-Za-z0-9_-]*\s*\n?(.*?)\n?```\s*$", re.S)
# What matters inside a JSON string: an escape, a backslash that is none, the end of the string, a math mark.
_TOKEN = re.compile(r'\\\\(?P<bracket>[()\[\]])|\\\\\$|\\(?:[\\"/]|u[0-9A-Fa-f]{4})|\\(?P<letter>[bfnrt])|(?P<lone>\\)'
                    r'(?:\$|(?P<single>[()\[\]]))?|(?P<quote>")|(?P<math>\$\$?)')
_WORD = re.compile(r"[A-Za-z]*")
#: LaTeX commands whose first letter also makes a JSON escape. ``\b`` and ``\f`` need no list: nobody writes a
#: backspace or a form feed before a letter.
_COMMANDS = {
    "n": frozenset("""nabla natural ncong ne nearrow neg neq newcommand newline nexists ngeq ngeqslant ngtr ni nleftarrow
        nleftrightarrow nleq nleqslant nless nmid nobreak nolimits nonumber normalsize not notag notin nparallel nprec
        npreceq nrightarrow nshortmid nshortparallel nsim nsubseteq nsucc nsucceq nsupseteq ntriangleleft
        ntrianglelefteq ntriangleright ntrianglerighteq nu nvdash nwarrow nLeftarrow nLeftrightarrow nRightarrow
        nVDash nVdash nvDash""".split()),
    "r": frozenset("""raisebox rangle rbrace rbrack rceil ref relax restriction rfloor rgroup rho right rightarrow
        rightarrowtail rightharpoondown rightharpoonup rightleftarrows rightleftharpoons rightrightarrows
        rightsquigarrow risingdotseq rm rtimes rule rvert rVert""".split()),
    "t": frozenset("""tag tan tanh tau tbinom text textbf textcolor textit textnormal textrm textsf textstyle textsuperscript
        textsubscript texttt tfrac therefore theta thickapprox thicksim thinspace tilde times to top triangle
        triangledown triangleleft trianglelefteq triangleq triangleright trianglerighteq twoheadleftarrow
        twoheadrightarrow""".split()),
}
#: Those that also read as a line break and then a word or a letter, as in ``\ni = 1`` or ``\ne.g.``. They are
#: taken for commands only within math or where a string begins, which is no place for a line break.
_ALSO_WORDS = frozenset(("ne", "neg", "nexists", "ni", "nless", "nmid", "nparallel", "nsim", "nu"))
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


def read_arguments(raw: str, schema: Optional[Mapping[str, Any]] = None) -> Arguments:
    """The arguments of a tool call, as :func:`parse_json_object` reads them, and in two more cases.

    An object that holds only ``arguments`` stands for what is in it: some models wrap a call once more.
    Brackets missing at the very end are added when ``schema``, the JSON schema of the arguments, is given and
    every field then stands where it belongs. Otherwise one may be missing further up, and what follows would
    be read as part of something else. Any other mistake could be put right in more than one way, so it is left
    to the model.
    """
    read = _read(raw, schema)
    if read.value is not None and set(read.value) == {"arguments"}:
        inner = read.value["arguments"]
        if isinstance(inner, dict):
            return Arguments(inner)
        if isinstance(inner, str):
            return _read(inner, schema)
    return read


def _read(raw: str, schema: Optional[Mapping[str, Any]]) -> Arguments:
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
    if schema is not None and left_open and not in_string and body[-1] in "}]":
        closing = "".join(_CLOSING[mark] for mark in reversed(left_open))
        value = parse_json_object(body + closing)
        if value is not None:
            whole = value["arguments"] if set(value) == {"arguments"} else value
            name = next(_misplaced(whole, schema, _names(schema)), None)
            if name is not None:
                return Arguments(None, _where_it_slipped(body, closing, name))
            if set(schema.get("required") or ()) <= set(whole):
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


def _object_schema(schema: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The part of ``schema`` that allows an object, if any does."""
    kinds = schema.get("type")
    if kinds == "object" or isinstance(kinds, list) and "object" in kinds:
        return schema
    return next(filter(None, map(_object_schema, schema.get("anyOf") or ())), None)


def _names(schema: Any) -> "set[str]":
    """Every field name ``schema`` knows, at any depth."""
    if isinstance(schema, list):
        return set().union(*map(_names, schema))
    if not isinstance(schema, Mapping):
        return set()
    return set(schema.get("properties") or ()).union(
        *map(_names, (schema.get("properties") or {}).values()),
        *(_names(schema.get(part)) for part in ("items", "anyOf", "additionalProperties")))


def _misplaced(value: Any, schema: Mapping[str, Any], names: "set[str]") -> Iterator[str]:
    """The fields of ``value`` that ``schema`` does not have in their place, in order.

    Where any field is allowed, as for the variables of a claim, it is one that belongs elsewhere (``names``).
    """
    if isinstance(value, list):
        for row in value:
            yield from _misplaced(row, schema.get("items") or {}, names)
    elif isinstance(value, dict):
        known = _object_schema(schema)
        fields = (known or {}).get("properties")
        for name, cell in value.items():
            if known is None or (name in names if fields is None else name not in fields):
                yield name
            else:
                yield from _misplaced(cell, (fields or {}).get(name) or {}, names)


def _where_it_slipped(body: str, closing: str, name: str) -> str:
    at = max(body.rfind(json.dumps(name)), 0)
    return (f"The arguments are not valid JSON: {closing} is missing. Closed at the end, the field marked >>> here, "
            f"character {at + 1}, would stand inside something it does not belong to, so look for the missing "
            f"bracket before it:\n{_shown(body, at)}")


def _shown(body: str, at: int) -> str:
    return (("…" if at > _SHOWN else "") + body[max(0, at - _SHOWN):at] + ">>>" + body[at:at + _SHOWN]
            + ("…" if len(body) > at + _SHOWN else ""))


def _where_it_breaks(body: str) -> str:
    try:
        json.loads(body)
        return "The arguments must be one JSON object."
    except json.JSONDecodeError as exc:
        error = exc
    at = error.pos
    if error.msg.startswith("Invalid \\"):
        # Single backslashes are read as they are meant; what cannot be read is something else.
        mended, doubled = _with_latex(body)
        try:
            json.loads(mended)
        except json.JSONDecodeError as exc:
            error, at = exc, exc.pos
            for place in doubled:
                at -= place < at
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
    return ("The arguments are not valid JSON. They can be read up to the place marked >>> here, "
            f"character {at + 1}:\n{_shown(body, at)}\n{reason}.")


def parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    """Tolerate fenced JSON and model-written single-backslash LaTeX, not old plan fields."""
    body = (text or "").strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1).strip()
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        return None
    return _loads(_with_latex(body[start:end + 1])[0])


def _with_latex(body: str) -> Tuple[str, List[int]]:
    """``body`` with the single backslashes of LaTeX doubled, and where in it they stand; all else is kept."""
    parts: List[str] = []
    doubled: List[int] = []
    done, begins, in_math = 0, -1, False
    for token in _TOKEN.finditer(body):
        if token["quote"]:
            begins, in_math = token.end(), False
        elif token["math"]:
            in_math = not in_math
        elif token["bracket"]:
            in_math = token["bracket"] in "(["
        if token["lone"] or token["letter"] and _is_command(
                token["letter"], _WORD.match(body, token.end()).group(), in_math or token.start() == begins):
            parts += body[done:token.start()], "\\"
            doubled.append(token.start())
            done = token.start()
            if token["single"]:
                in_math = token["single"] in "(["
    return "".join([*parts, body[done:]]), doubled


def _is_command(letter: str, rest: str, sure: bool) -> bool:
    """Whether a backslash, ``letter`` and ``rest`` are LaTeX and not an escape before the word ``rest``."""
    if letter not in _COMMANDS:
        return bool(rest)
    name = letter + rest
    return name in _COMMANDS[letter] and (sure or name not in _ALSO_WORDS)


def _loads(body: str) -> Optional[Dict[str, Any]]:
    try:
        value = json.loads(body)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
