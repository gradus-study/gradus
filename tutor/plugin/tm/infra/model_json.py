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
#: Nothing but white space, written out or as an escape.
_BLANK = re.compile(r"(?:\s|\\[nrt])*")
#: The next math mark of the same string.
_NEXT_MATH = re.compile(r'(?:[^"$\\]|\\.)*(\$\$?)', re.S)
#: LaTeX commands whose first letter also makes a JSON escape. ``\b``, ``\f`` and ``\r`` need no list: nobody
#: writes a backspace, a form feed or a lone carriage return before a letter. Nor do the names with ``\text``.
_COMMANDS = {
    "n": frozenset("""nabla natural ncong ne nearrow neg neq newcommand newline nexists ngeq ngeqslant ngtr ni nleftarrow
        nleftrightarrow nleq nleqslant nless nmid nobreak nolimits nonumber normalsize not notag notin nparallel nprec
        npreceq nrightarrow nshortmid nshortparallel nsim nsubseteq nsucc nsucceq nsupseteq ntriangleleft
        ntrianglelefteq ntriangleright ntrianglerighteq nu nvdash nwarrow nLeftarrow nLeftrightarrow nRightarrow
        nVDash nVdash nvDash""".split()),
    "t": frozenset("""tag tan tanh tau tbinom tfrac therefore theta thickapprox thicksim thinspace tilde times to top triangle
        triangledown triangleleft trianglelefteq triangleq triangleright trianglerighteq twoheadleftarrow
        twoheadrightarrow""".split()),
}
#: Those that also read as a line break and then a word or a letter, as in ``\ni = 1`` or ``\ne.g.``. When all
#: other commands of the arguments have their backslash doubled, these are line breaks. Otherwise they are taken
#: for commands within math, but not where a displayed formula begins, and where a string begins, which is no
#: place for a line break.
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


def read_arguments(raw: str, schema: Optional[Mapping[str, Any]] = None,
                   aliases: Mapping[str, str] = {}) -> Arguments:
    """The arguments of a tool call, as :func:`parse_json_object` reads them, and in two more cases.

    An object that holds only ``arguments`` stands for what is in it: some models wrap a call once more.
    Brackets missing at the very end are added when ``schema``, the JSON schema of the arguments, is given and
    every field then stands where it belongs. Otherwise one may be missing further up, and what follows would
    be read as part of something else. Any other mistake could be put right in more than one way, so it is left
    to the model.

    Args:
        aliases: names some fields may also have, each with the name ``schema`` and the value returned have for it.
    """
    read = _read(raw, schema, aliases)
    if read.value is not None and set(read.value) == {"arguments"}:
        inner = read.value["arguments"]
        if isinstance(inner, dict):
            read = Arguments(inner)
        elif isinstance(inner, str):
            read = _read(inner, schema, aliases)
    if read.value is None or not aliases:
        return read
    return Arguments(_renamed(read.value, schema or {}, aliases))


def _renamed(value: Any, schema: Mapping[str, Any], aliases: Mapping[str, str]) -> Any:
    """``value`` with the names ``schema`` has. Names that are the model's own, as of the variables of a claim, stay."""
    if isinstance(value, list):
        return [_renamed(row, schema.get("items") or {}, aliases) for row in value]
    if not isinstance(value, dict):
        return value
    known = _object_schema(schema)
    if known is not None and not known.get("properties"):
        return value
    fields = (known or {}).get("properties") or {}
    renamed: Dict[str, Any] = {}
    for written, cell in value.items():
        name = written if written in fields else aliases.get(written, written)
        if name not in renamed or renamed[name] in (None, "", [], {}):
            renamed[name] = _renamed(cell, fields.get(name) or {}, aliases)
    return renamed


def _read(raw: str, schema: Optional[Mapping[str, Any]], aliases: Mapping[str, str]) -> Arguments:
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
        if value is not None and isinstance(value.get("arguments", {}), dict):
            whole = value["arguments"] if set(value) == {"arguments"} else value
            name = next(_misplaced(whole, schema, _names(schema), aliases), None)
            if name is not None:
                return Arguments(None, _where_it_slipped(body, closing, name))
            if set(schema.get("required") or ()) <= set(whole) | {aliases.get(name, name) for name in whole}:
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


def _misplaced(value: Any, schema: Mapping[str, Any], names: "set[str]", aliases: Mapping[str, str]) -> Iterator[str]:
    """The fields of ``value`` that ``schema`` does not have in their place, in order.

    Where any field is allowed, as for the variables of a claim, it is one that belongs elsewhere (``names``).
    """
    if isinstance(value, list):
        for row in value:
            yield from _misplaced(row, schema.get("items") or {}, names, aliases)
    elif isinstance(value, dict):
        known = _object_schema(schema)
        fields = (known or {}).get("properties")
        for written, cell in value.items():
            name = written if written in (fields or ()) else aliases.get(written, written)
            if known is None or (name in names if fields is None else name not in fields):
                yield written
            else:
                yield from _misplaced(cell, (fields or {}).get(name) or {}, names, aliases)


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
    tokens = list(_TOKEN.finditer(body))
    careful = _doubles_backslashes(body, tokens)
    parts: List[str] = []
    doubled: List[int] = []
    # ``math`` is the mark that opened the formula we are in; ``shown_begins`` is where it begins, if displayed.
    done, string_begins, shown_begins, math = 0, -1, -1, ""
    for token in tokens:
        bracket = token["bracket"] or token["single"]
        if token["quote"]:
            string_begins, math = token.end(), ""
        elif token["math"]:
            if math:
                math = ""
            elif _opens_math(body, token):
                math = token["math"]
                shown_begins = token.end() if math == "$$" else -1
        elif bracket:
            math = bracket if bracket in "([" else ""
            shown_begins = token.end() if bracket == "[" else -1
        if token["lone"] or token["letter"] and _is_command(
                token["letter"], _WORD.match(body, token.end()).group(), not careful and (
                    token.start() == string_begins
                    or bool(math) and (shown_begins < 0 or not _BLANK.fullmatch(body, shown_begins, token.start())))):
            parts += body[done:token.start()], "\\"
            doubled.append(token.start())
            done = token.start()
    return "".join([*parts, body[done:]]), doubled


def _doubles_backslashes(body: str, tokens: List["re.Match[str]"]) -> bool:
    """Whether some command in ``body`` has its backslash doubled and none that is surely one has it single."""
    some = False
    for token in tokens:
        if token["lone"] or token["letter"] and _is_command(
                token["letter"], _WORD.match(body, token.end()).group(), False):
            return False
        some = some or token.group() == "\\\\" and bool(_WORD.match(body, token.end()).group())
    return some


def _opens_math(body: str, mark: "re.Match[str]") -> bool:
    """Whether a ``$`` begins a formula, by the rule of Markdown: a price does not."""
    end = _NEXT_MATH.match(body, mark.end())
    if end is None or end[1] != mark["math"]:
        return False
    return mark["math"] == "$$" or not (body[mark.end()].isspace() or body[end.start(1) - 1].isspace()
                                        or body[end.end():end.end() + 1].isdigit())


def _is_command(letter: str, rest: str, sure: bool) -> bool:
    """Whether a backslash, ``letter`` and ``rest`` are LaTeX and not an escape before the word ``rest``.

    ``sure`` settles it for a name that also reads as a line break and a word.
    """
    name = letter + rest
    if letter not in _COMMANDS or name.startswith("text"):
        return bool(rest)
    return name in _COMMANDS[letter] and (sure or name not in _ALSO_WORDS)


def _loads(body: str) -> Optional[Dict[str, Any]]:
    try:
        value = json.loads(body)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
