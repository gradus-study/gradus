"""Linear repair of over-escaped math delimiters in model-generated text.

Matched pairs involving a double backslash become single-backslash delimiters.
Presentation can serialize confirmed pairs as dollars using the same scanner.
Code, comments, existing math bodies and LaTeX environments are protected;
uncertain pairs stay verbatim. The returned count includes unmatched double
delimiters, never row breaks.
Inline code requires a matching backtick run in its paragraph. Currency dollars
stay literal, and inline math state resets at blank lines. Nested pairs stay
verbatim through the outer close; fenced and indented code stays opaque.

``delimiter_stats`` is a diagnostic count for logs; it never edits text.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable

#: List item markers at a line start (several when items nest on one line). The content
#: column after them is the container indent that fences and indented code are measured
#: from (CommonMark list items); tests stay offline, so no Markdown parser is used here.
_LIST_MARKERS = re.compile(r" *(?:(?:[-+*]|\d{1,9}[.)])[ \t]+)+")

_STAT_KEYS = {
    ("(", 1): "paren_open", (")", 1): "paren_close",
    ("(", 2): "paren_open_dbl", (")", 2): "paren_close_dbl",
    ("[", 1): "bracket_open", ("]", 1): "bracket_close",
    ("[", 2): "bracket_open_dbl", ("]", 2): "bracket_close_dbl",
}


def _as_text(value: object) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:  # noqa: BLE001 - a diagnostic must accept any value
        return ""


def delimiter_stats(text: object) -> dict[str, int | str]:
    """Count math delimiters in one linear pass; logs carry these counts, never the text.

    A backslash run of one or two before a paren or bracket counts as a single or double
    delimiter; longer runs are not counted. A matrix row break followed by a paren
    also counts as a double opener, which is acceptable noise for a diagnostic. Dollars
    count only when unescaped. ``orphan_close`` counts closers of either backslash width
    with no opener earlier in the same blank-line-delimited paragraph.
    """
    text = _as_text(text)
    stats: dict[str, int | str] = {
        "chars": len(text),
        # surrogatepass: a lone surrogate from a model must not make the count raise.
        "sha1": hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()[:10],
        **dict.fromkeys(_STAT_KEYS.values(), 0),
        "dollar": 0, "dollar_dbl": 0, "orphan_close": 0,
    }
    depth = 0
    for line in text.splitlines():
        if not line.strip():
            depth = 0
            continue
        i = 0
        while i < len(line):
            char = line[i]
            if char == "\\":
                end = i + 1
                while end < len(line) and line[end] == "\\":
                    end += 1
                key = _STAT_KEYS.get((line[end:end + 1], end - i))
                if key is not None:
                    stats[key] += 1
                    if line[end] in "([":
                        depth += 1
                    elif depth:
                        depth -= 1
                    else:
                        stats["orphan_close"] += 1
                    end += 1
                elif (end - i) % 2 and line[end:end + 1] == "$":
                    end += 1
                i = end
            elif char == "$":
                end = i + 1
                while end < len(line) and line[end] == "$":
                    end += 1
                stats["dollar_dbl" if end - i == 2 else "dollar"] += int(end - i <= 2)
                i = end
            else:
                i += 1
    return stats


def log_delimiter_stats(log: Callable[..., object], code: str, text: object,
                        **fields: object) -> None:
    """Log ``delimiter_stats`` through ``log``; any failure is swallowed so a turn never aborts.

    A failure is reported once as ``writer_math_log_error`` with the exception type only.
    """
    try:
        log("info", code, **fields, **delimiter_stats(text))
    except Exception as exc:  # noqa: BLE001 - logging must never change or abort the turn
        try:
            log("warning", "writer_math_log_error", failed=code, error=type(exc).__name__)
        except Exception:  # noqa: BLE001, S110 - nothing further to report to
            pass


def _paragraph_closers(lines: list[str]) -> list[tuple[dict[int, int], int, int, int]]:
    """Index possible inline closers once, rather than searching per opener."""
    # Lines of one blank-delimited block share a single summary: the last run of
    # each backtick size, the last lone dollar that can close math and the last double
    # dollar and single-backslash bracket closer outside code spans. Callers
    # only ask for closers after their own position, so block-wide maxima answer
    # them, and sharing the summary keeps the index linear.
    summaries: list[list] = []
    summary: list = [{}, -1, -1, -1]
    offset = 0
    for line in lines:
        if not line.strip(" \t\r\n"):
            summary = [{}, -1, -1, -1]
        summaries.append(summary)
        i = 0
        while i < len(line):
            if line[i] == "`":
                end = i + 1
                while end < len(line) and line[end] == "`":
                    end += 1
                # Backslashes cannot escape a code span's closing run.
                summary[0][end - i] = offset + i
                i = end
            else:
                i += 1
        offset += len(line)
    # Second pass: follow code spans with the same rule as the main scanner (a
    # run opens only when a later run of its size closes it), so a dollar inside
    # code cannot serve as a prose closer.
    ticks = offset = 0
    for line, summary in zip(lines, summaries):
        if not line.strip(" \t\r\n"):
            ticks = 0
            offset += len(line)
            continue
        last_ticks = summary[0]
        i = 0
        while i < len(line):
            char = line[i]
            if char == "`":
                end = i + 1
                while end < len(line) and line[end] == "`":
                    end += 1
                size = end - i
                if ticks == size:
                    ticks = 0
                elif not ticks and last_ticks.get(size, -1) > offset + i:
                    ticks = size
                i = end
            elif ticks:
                i += 1
            elif char == "$":
                end = i + 1
                while end < len(line) and line[end] == "$":
                    end += 1
                # Pandoc's rule: a closing dollar follows a non-space and is not followed
                # by a digit, so "$20 and $30" has no closer while "$2+x$" does.
                if (end == i + 1 and i and not line[i - 1].isspace()
                        and not line[end:end + 1].isdigit()):
                    summary[1] = offset + i
                elif end == i + 2:
                    summary[2] = offset + i
                i = end
            elif char == "\\":
                end = i + 1
                while end < len(line) and line[end] == "\\":
                    end += 1
                if end == i + 1 and line[end:end + 1] == "]":
                    summary[3] = offset + i
                if (end - i) % 2 and line[end:end + 1] in ("$", "`"):
                    end += 1
                i = end
            else:
                i += 1
        offset += len(line)
    return [(ticks, dollar, double_dollar, bracket)
            for ticks, dollar, double_dollar, bracket in summaries]


def normalize_double_delimiters(text: str, *, dollars: bool = False) -> tuple[str, int]:
    """Repair matched pairs in linear time without guessing missing boundaries."""
    out, count, _unpaired = _scan(text, dollars=dollars)
    return out, count


def repair_display_mismatches(text: str) -> tuple[str, int]:
    """Use the opener's width for the two unambiguous display-math mismatches.

    The shared scanner skips code, comments and environments; only a direct close with no
    nested or invalid boundary is changed, since guessing a formula boundary can damage prose.
    A mixed closer is uncertain if either possible display closer follows in the same
    paragraph: a later matching closer may belong to the original opener.
    """
    _out, _count, _unpaired, spans = _scan(
        text, dollars=False, repair_display_mismatches=True, return_mismatches=True)
    edits: list[tuple[int, int, str]] = []
    for start, close_start, close_end in spans:
        replacement = "$$" if text[start:start + 2] == "$$" else r"\]"
        edits.append((close_start, close_end, replacement))
    if not edits:
        return text, 0
    pieces: list[str] = []
    cursor = 0
    for start, end, replacement in edits:
        pieces.extend((text[cursor:start], replacement))
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces), len(edits)


def open_math_delimiters(text: str) -> list[tuple[int, int]]:
    """Return unclosed math openers, using the scanner's currency and code rules."""
    dollar_openers: list[tuple[int, int]] = []
    unpaired = _scan(text, dollars=False, dollar_openers=dollar_openers)[2]
    return sorted([(start, end) for start, end in dollar_openers
                   if text[start:end] in ("$", "$$")] + [
        (start, end) for start, end in unpaired if text[end - 1] in "(["])


def _scan(text: str, *, dollars: bool,
          dollar_openers: list[tuple[int, int]] | None = None,
          repair_display_mismatches: bool = False,
          return_mismatches: bool = False,
          ) -> tuple:
    edits: list[tuple[int, int, str]] = []
    mismatches: list[tuple[int, int, int]] = []
    unpaired: list[tuple[int, int]] = []
    environments: list[str] = []
    opening: tuple[int, int, bool] | None = None
    math_close = ""
    dollar_opening: tuple[int, int] | None = None
    nested: list[str] = []
    invalid = False
    ticks = 0
    fence = ""
    fence_size = fence_base = list_indent = 0
    blank_before = False
    comment = False
    paragraph_start = True
    indented = False
    count = offset = 0
    lines = text.splitlines(keepends=True)
    for line, (last_ticks, last_dollar, last_double_dollar, last_bracket_close) in zip(
            lines, _paragraph_closers(lines)):
        lead = len(line) - len(line.lstrip(" "))
        if not fence and not line.strip(" \t\r\n"):
            blank_before = True
            # Inline code cannot span paragraphs; indented blocks can span blank lines.
            ticks = 0
            if math_close in (")", "$", "$$"):
                if math_close == ")" and opening is not None:
                    unpaired.append(opening[:2])
                if dollar_openers is not None and dollar_opening is not None:
                    dollar_openers.append(dollar_opening)
                dollar_opening = None
                math_close, opening = "", None
                nested.clear()
            paragraph_start = True
            offset += len(line)
            continue
        if fence:
            if line.strip(" \t\r\n") and lead < fence_base:
                # Less indented text ends the list item, and the item's code block with it.
                fence, list_indent = "", 0
                paragraph_start = True
            else:
                end = lead
                while end < len(line) and line[end] == fence:
                    end += 1
                # A closer is indented at most three spaces past the container, not the opener.
                if (lead - fence_base <= 3 and end - lead >= fence_size
                        and not line[end:].strip(" \t\r\n")):
                    fence = ""
                    paragraph_start = True
                offset += len(line)
                continue
        markers = None if comment else _LIST_MARKERS.match(line)
        if markers is not None and lead > list_indent + 3:
            markers = None          # too deep for a new item: indented content or code
        if markers is not None:
            list_indent = markers.end()
        elif lead < list_indent and blank_before:
            list_indent = 0
        blank_before = False
        base = list_indent if lead >= list_indent else 0
        if not comment and markers is None:
            has_code_indent = lead - base >= 4 or line[lead:lead + 1] == "\t"
            if has_code_indent and (paragraph_start or indented):
                if opening is not None:
                    invalid = True
                indented = True
                offset += len(line)
                continue
            indented = False
        elif markers is not None:
            indented = False
        start = list_indent if markers is not None else lead
        if (not comment and (markers is not None or lead - base <= 3)
                and line[start:start + 3] in ("```", "~~~")):
            end = start
            while end < len(line) and line[end] == line[start]:
                end += 1
            if line[start] == "~" or "`" not in line[end:]:
                if opening is not None:
                    invalid = True
                fence, fence_size = line[start], end - start
                fence_base = list_indent if markers is not None or lead >= list_indent else 0
                ticks = 0
                offset += len(line)
                continue
        paragraph_start = False
        i = 0
        while i < len(line):
            if comment:
                end = line.find("-->", i)
                if end < 0:
                    break
                comment, i = False, end + 3
                continue
            char = line[i]
            # Presentation masks code and directive metadata before calling us.
            if dollars and char == "\x02" and opening is not None:
                invalid = True
            if char == "`":
                end = i + 1
                while end < len(line) and line[end] == "`":
                    end += 1
                size = end - i
                if ticks == size:
                    ticks = 0
                elif not ticks and last_ticks.get(size, -1) > offset + i:
                    ticks = size
                    if opening is not None:
                        invalid = True
                i = end
                continue
            if ticks:
                i += 1
                continue
            if line.startswith("<!--", i):
                if opening is not None:
                    invalid = True
                comment, i = True, i + 4
                continue
            if char == "\\":
                end = i + 1
                while end < len(line) and line[end] == "\\":
                    end += 1
                size = end - i
                if size == 1:
                    for command in ("begin{", "end{"):
                        if not line.startswith(command, end):
                            continue
                        name_start = name_end = end + len(command)
                        while name_end < len(line) and (
                            "A" <= line[name_end] <= "Z" or "a" <= line[name_end] <= "z"
                            or line[name_end] == "*"
                        ):
                            name_end += 1
                        if name_end > name_start and line[name_end:name_end + 1] == "}":
                            name = line[name_start:name_end]
                            if command == "begin{":
                                environments.append(name)
                            elif environments and environments[-1] == name:
                                environments.pop()
                            end = name_end + 1
                        break
                    if end > i + size:
                        i = end
                        continue
                delimiter = line[end:end + 1]
                if (repair_display_mismatches and math_close == "$$"
                        and delimiter == "]" and size == 1 and opening is not None
                        and last_double_dollar <= offset + i
                        and not nested and not invalid):
                    mismatches.append((opening[0], offset + i, offset + end + 1))
                    math_close, opening = "", None
                    dollar_opening = None
                    i = end + 1
                    continue
                if (not environments and math_close not in ("$", "$$")
                        and size in (1, 2) and delimiter in ("(", ")", "[", "]")):
                    count += int(size == 2)
                    if not math_close:
                        if delimiter in ("(", "["):
                            math_close = ")" if delimiter == "(" else "]"
                            opening = (offset + i, offset + end + 1, size == 2)
                            invalid = False
                            nested.clear()
                        else:
                            unpaired.append((offset + i, offset + end + 1))
                    elif delimiter in ("(", "["):
                        nested.append(")" if delimiter == "(" else "]")
                        invalid = True
                    elif nested and delimiter == nested[-1]:
                        nested.pop()
                    elif not nested and delimiter == math_close:
                        if opening is not None and not invalid and (dollars or opening[2] or size == 2):
                            # Quoted mentions follow the same rules as single-backslash text.
                            start, stop, _ = opening
                            left = r"\(" if delimiter == ")" else r"\["
                            close_start, close_end = offset + i, offset + end + 1
                            if dollars:
                                # Consume both complete slash runs; matching a suffix of a
                                # doubled closer would leave a backslash escaping the dollar.
                                body = text[stop:close_start].strip()
                                if delimiter == ")":
                                    left = " " if text[start - 1:start] == "$" else ""
                                    right = " " if text[close_end:close_end + 1] == "$" else ""
                                    value = left + "$" + body + "$" + right
                                else:
                                    value = "\n\n$$\n" + body + "\n$$\n\n"
                                edits.append((start, close_end, value))
                            else:
                                edits.extend(((start, stop, left),
                                              (close_start, close_end, "\\" + delimiter)))
                        math_close, opening = "", None
                    else:
                        invalid = True
                        unpaired.append((offset + i, offset + end + 1))
                    end += 1
                elif delimiter in ("$", "`") and size % 2:
                    end += 1
                i = end
                continue
            if char == "$" and not environments:
                end = i + 1
                while end < len(line) and line[end] == "$":
                    end += 1
                token = line[i:end]
                if (repair_display_mismatches and math_close == "]" and token == "$$"
                        and last_double_dollar <= offset + i
                        and last_bracket_close <= offset + i
                        and opening is not None and not nested and not invalid):
                    mismatches.append((opening[0], offset + i, offset + end))
                    math_close, opening = "", None
                    dollar_opening = None
                elif not math_close:
                    following = line[end:end + 1]
                    # Keep pairing unchanged: a literal orphan dollar must not mask a
                    # later backslash formula. Report only explicit mathematical starts
                    # without entering dollar state when no Pandoc closer exists.
                    if (token == "$" and last_dollar <= offset + i
                            and dollar_openers is not None
                            and re.match(r"(?:\\[A-Za-z]+|[<>=]|[A-Za-z][_^=<>+*/-])", line[end:])):
                        dollar_openers.append((offset + i, offset + end))
                    if token != "$" or (
                        following and not following.isspace() and last_dollar > offset + i
                    ):
                        math_close = token
                        dollar_opening = (offset + i, offset + end)
                        if token == "$$":
                            opening = (offset + i, offset + end, True)
                elif token == math_close and (token != "$" or (
                        i and not line[i - 1].isspace() and not line[end:end + 1].isdigit())):
                    # The same closer rule as the index: "$20; then $2+x$" closes at the last $.
                    math_close = ""
                    dollar_opening = None
                    opening = None
                elif token == math_close:
                    pass
                elif opening is not None:
                    invalid = True
                i = end
                continue
            i += 1
        offset += len(line)
    if math_close in (")", "]") and opening is not None:
        unpaired.append(opening[:2])
    if dollar_openers is not None and dollar_opening is not None:
        dollar_openers.append(dollar_opening)
    pieces: list[str] = []
    cursor = 0
    for start, end, canonical in edits:
        if (dollars and pieces and pieces[-1].endswith("$")
                and start == cursor and canonical.startswith("$")):
            pieces.append(" ")
        pieces.extend((text[cursor:start], canonical))
        cursor = end
    pieces.append(text[cursor:])
    result = "".join(pieces), count, sorted(unpaired)
    if return_mismatches:
        return result + (mismatches,)  # type: ignore[return-value]
    return result
