"""Which square brackets of a dialogue text cite a source, and which are mathematics.

The writer cites with ``[N]`` or ``[N, M]`` (``dialogue/writer/core``), which is also how an
interval, a list or a permutation looks. What tells them apart is whether the numbers were given
this turn, whether the plan cites them, and whether the bracket stands where a citation can.
"""

from __future__ import annotations

import dataclasses
import re
import unicodedata
from typing import Collection, FrozenSet, Iterator, List, Tuple

#: A run of ``[N]`` / ``[N, M]``, adjacent ones included (``[1][2]``).
_RUN = re.compile(r"(?<![\]\\])(?:\[\d+(?:\s*[,，]\s*\d+)*\])+")
#: A run right after one of these is indexing (``x[0]``, ``A[1][2]``), unless a measured value ends there.
_GLUED = re.compile(r"[A-Za-z0-9_]")
_BRACKET = re.compile(r"\[(\d+(?:\s*[,，]\s*\d+)*)\]")
#: The same in every way a model writes several numbers, ranges included.
_ANY_NUMBERS = re.compile(r"(?<!\\)\[\s*(\d+(?:\s*[,，、;；–—~～-]\s*\d+)*)\s*\]")
#: Spans whose brackets are not citations: code and math.
_PROTECTED = re.compile(r"```.*?```|`[^`\n]*`|\$\$.*?\$\$|(?<!\\)\$[^$\n]*\$|\\\(.*?\\\)"
                        r"|\\\[.*?\\\]", re.S)
#: List bullets and emphasis: nothing has been said yet after them.
_LINE_MARKUP = " \t*_>+-•"
#: What a bracket right after these holds is a set of numbers, whatever else suggests a citation.
_IS_A_SET = re.compile(r"(?:[∈∉∪∩⊂⊆]|(?<!置信)区间|(?:区间|定义域|值域|取值范围)[\s*_]*(?:是|为)"
                       r"|\b(?:intervals?|domain|range)[\s*_]+is)[\s*_]*$", re.I)
#: The same without "is": also how a cited clause ends ("这就是定义域 [1, 2]"), so the plan decides.
_NAMES_A_SET = re.compile(r"(?:定义域|值域|取值范围|\bintervals?)[\s*_]*$", re.I)

#: Units of more than one letter; no name of an array looks like these after a number.
_UNIT = (r"(?:[kmcdnpfhMGTuµμ]?(?:mol|[Oo]sm|[Ee]q|Pa|Hz|eV|cal|bar|Da|Gy|Sv|Bq|Wh|lx|lm|dB|rad|bp)"
         r"|[kmcdnpfhMGTuµμ][gLlmsAVWNJKMFHTCU]|mcg|[kKMGT]i?B|CFU|cfu|IU|r/min|min|mmHg|cmH2O|atm|rpm|bpm|ppm|ppb|° ?[CF]"
         r"|1\.73 ?m(?:\^?2|²)|(?:second|minute|hour|day|week|month|year)s?)")
_POWER = r"(?:\^?\{?[-−]?\d+\}?|[⁻⁰¹²³⁴-⁹]+)"
#: One-letter units are also what variables are called.
_LETTER = r"[gLlmshdABVWNJKCTFHMU]"
_ANY_UNIT = rf"(?:{_UNIT}|{_LETTER}){_POWER}?"
_BARE_NUMBER = r"(?<![A-Za-z0-9_.^])\d+(?:[.,]\d+)*"
#: A number in the prose, or the end of a formula that holds it.
_VALUE = rf"(?:{_BARE_NUMBER}(?:\^{_POWER}|[⁻⁰¹²³⁴-⁹]+)?|(?<!\\)\$|\\\))"
#: "8～16 mmol/L", "9.8 m/s^2", "16 次/min", "4×10^9/L" right before a bracket.
_MEASURED = re.compile(rf"{_VALUE}[ \u00a0\u202f]?(?:(?:[次个拍滴]?/)?{_UNIT}{_POWER}?(?:[/·⋅* ]{_ANY_UNIT})*"
                       rf"|{_LETTER}{_POWER}?(?:[/·⋅]{_ANY_UNIT})+)$"
                       rf"|(?:\d\^{_POWER}|[⁰¹²³⁴-⁹]|\$)/{_ANY_UNIT}$")
#: "2 A", "5 g", "7.45": a value as well, but "2 A[1]" may be twice an entry of ``A``, and is
#: in a term after another one ("A[1] + 2 A[2]").
_MAYBE_MEASURED = re.compile(rf"(?<!\][-+*×−])(?<!\] [-+*×−] )(?:{_VALUE}[ \u00a0\u202f]?{_LETTER}|{_BARE_NUMBER})$")


@dataclasses.dataclass(frozen=True)
class CitationMark:
    """One bracket that cites: its place in the text and the numbers in it."""

    start: int
    end: int
    ids: Tuple[int, ...]


def citation_marks(text: str, given: Collection[int], *, plan: str = "",
                   student: str = "") -> List[CitationMark]:
    """The brackets of ``text`` that cite a source, in order, forged ones included.

    A single number is a citation. Several numbers are one when one of them was ``given`` and
    they stand after a statement, at the end of its clause, in rising order; a number nobody was
    given then belongs to the citation as well. Everything else is content, and so are several
    numbers that are said to be a set ("定义域是 [1, 5]", "x ∈ [1, 5]"). Right after the bare word
    for a set they are content unless the plan cites all of them.

    A bracket glued to a letter or a digit is indexing, except after a number with its unit
    ("0.5 mg[4]"). After a one-letter unit or a bare number it cites only at the end of a clause,
    when the source was given and the plan cites it.

    Args:
        text: the writer's reply.
        given: the source ids whose text the writer saw; ids start at 1.
        plan: the plan's notes. Ids they cite also count out of order or inside a clause; what
            they write inside math is content.
        student: the student's latest message; its brackets are content.
    """
    given = frozenset(given)
    # The plan has no other text to confirm it: there a given source is enough.
    planned = frozenset(number for start, end, ids in _brackets(plan, values=given)
                        if _cites(plan, start, end, ids, given, frozenset(), ()) for number in ids)
    prose = {start for start, _end, _ids in _brackets(plan)}
    content = {ids for _start, _end, ids in _brackets(student, math=True)}
    content |= {ids for start, _end, ids in _brackets(plan, math=True) if start not in prose}
    return [CitationMark(start, end, ids)
            for start, end, ids in _brackets(text, values=given & planned)
            if _cites(text, start, end, ids, given, planned, content)]


@dataclasses.dataclass(frozen=True)
class NumberBracket:
    """One bracket of whole numbers outside math and code.

    Attributes:
        numbers: what stands between the brackets, as written.
        indexes: whether it belongs to the name or number it is glued to.
    """

    start: int
    end: int
    ids: Tuple[int, ...]
    numbers: str
    indexes: bool


def number_brackets(text: str, given: Collection[int]) -> List[NumberBracket]:
    """Every bracket of ``text`` that a reader could take for a citation, wherever it stands.

    :func:`citation_marks` decides what the student is shown as one; this leaves out only what cannot be
    one: a bracket with a 0 in it, and several numbers that are said to be a set.
    """
    values, found = frozenset(given), []
    protected = [span.span() for span in _PROTECTED.finditer(text)]
    for match in _ANY_NUMBERS.finditer(text):
        start, end = match.span()
        ids = tuple(int(number) for number in re.findall(r"\d+", match[1]))
        if (0 in ids or any(first < end and start < last for first, last in protected)
                or len(ids) > 1 and _IS_A_SET.search(text[max(0, start - 40):start])):
            continue
        indexes = (found[-1].indexes if found and found[-1].end == start
                   else _indexes(text, start, match[0], values))
        found.append(NumberBracket(start, end, ids, match[1], indexes))
    return found


def _cites(text: str, start: int, end: int, ids: Tuple[int, ...], given: FrozenSet[int],
           planned: FrozenSet[int], content: Collection[Tuple[int, ...]]) -> bool:
    if 0 in ids:
        return False
    if len(ids) == 1:
        return ids[0] in given or ids not in content
    before = text[max(0, start - 40):start]
    if not given.intersection(ids):
        return _MEASURED.search(before) is not None
    if _IS_A_SET.search(before):
        return False
    if _NAMES_A_SET.search(before) and not planned.issuperset(ids):
        return False
    rising = all(first < second for first, second in zip(ids, ids[1:]))
    ending = _after_statement(text, start) and _closes_clause(text, end)
    if planned.issuperset(ids):
        return ending or (rising and ids not in content)
    return rising and ending and ids not in content


def _indexes(text: str, start: int, run: str, values: FrozenSet[int]) -> bool:
    """Whether the run of brackets at ``start`` belongs to the name or number it is glued to.

    ``values`` are the sources that may stand after what only might be a measured value.
    """
    if not start or not _GLUED.match(text[start - 1]):
        return False
    before = text[max(0, start - 60):start]
    if _MEASURED.search(before):
        return False
    return (values.isdisjoint(int(number) for number in re.findall(r"\d+", run))
            or not _MAYBE_MEASURED.search(before) or not _closes_clause(text, start + len(run)))


def _brackets(text: str, *, math: bool = False, values: FrozenSet[int] = frozenset(),
              ) -> Iterator[Tuple[int, int, Tuple[int, ...]]]:
    """``(start, end, numbers)`` of every bracket of whole numbers, by default outside math."""
    def within(offset: int, part: str) -> Iterator[Tuple[int, int, Tuple[int, ...]]]:
        for run in _RUN.finditer(part):
            base = offset + run.start()
            if _indexes(text, base, run.group(0), values):
                continue
            for match in _BRACKET.finditer(run.group(0)):
                yield (base + match.start(), base + match.end(),
                       tuple(int(n) for n in re.split(r"\s*[,，]\s*", match.group(1))))

    if math:
        yield from within(0, text)
        return
    cursor = 0
    for span in _PROTECTED.finditer(text):
        yield from within(cursor, text[cursor:span.start()])
        cursor = span.end()
    yield from within(cursor, text[cursor:])


def _after_statement(text: str, start: int) -> bool:
    """Something was stated on this line that the mark can support: not "结果是：[1, 2]"."""
    before = text[text.rfind("\n", 0, start) + 1:start].strip(_LINE_MARKUP)
    if not before:
        return False
    return before[-1] not in "：:=，,、|" and unicodedata.category(before[-1]) not in ("Ps", "Pi")


def _closes_clause(text: str, end: int) -> bool:
    after = text[end:].split("\n", 1)[0].lstrip(" \t")
    if not after:
        return True
    return after[0] == "|" or unicodedata.category(after[0]) in ("Po", "Pe", "Pf") or (
        _BRACKET.match(after) is not None)


__all__ = ["CitationMark", "NumberBracket", "citation_marks", "number_brackets"]
