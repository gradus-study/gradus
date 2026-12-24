"""Linear repair of over-escaped math delimiters in stored assistant text.

The tutor has its own copy in tutor/plugin/tm/services/math_delimiters.py.
Code, comments, existing math bodies and LaTeX environments are protected;
uncertain pairs stay verbatim. The count includes unmatched double delimiters,
never environment row breaks. Inline code state resets at blank lines.
"""

from __future__ import annotations

import re

_HTML_CODE_TAG = re.compile(r"<(/?)(pre|code)(?=[\s/>])", re.IGNORECASE)


def container_content_start(line: str) -> int:
    cursor = 0
    while cursor < len(line):
        while cursor < len(line) and line[cursor] in " \t":
            cursor += 1
        start = cursor
        if line[cursor : cursor + 1] == ">":
            cursor += 1
            continue
        if line[cursor : cursor + 1] in ("-", "+", "*"):
            cursor += 1
        else:
            while cursor < len(line) and "0" <= line[cursor] <= "9":
                cursor += 1
            if not 1 <= cursor - start <= 9 or line[cursor : cursor + 1] not in (".", ")"):
                return start
            cursor += 1
        if line[cursor : cursor + 1] not in (" ", "\t"):
            return start
    return cursor


def html_code_tag(text: str, position: int) -> tuple[str, bool, int, bool] | None:
    match = _HTML_CODE_TAG.match(text, position)
    if match is None:
        return None
    cursor = match.end()
    quote = ""
    while cursor < len(text):
        char = text[cursor]
        if quote:
            if char == quote:
                quote = ""
        elif char in ("'", '"'):
            quote = char
        elif char == ">":
            return match[2].lower(), bool(match[1]), cursor + 1, text[cursor - 1] == "/"
        cursor += 1
    return match[2].lower(), bool(match[1]), cursor, False


def normalize_double_delimiters(text: str) -> tuple[str, int]:
    """Repair matched pairs in linear time without guessing missing boundaries."""
    edits: list[tuple[int, int, str]] = []
    environments: list[str] = []
    opening: tuple[int, int, bool] | None = None
    math_close = ""
    invalid = False
    ticks = 0
    fence = ""
    fence_size = 0
    comment = False
    html: list[str] = []
    html_tag_end = 0
    paragraph_start = True
    indented = False
    count = offset = 0
    for line in text.splitlines(keepends=True):
        indent = 0
        while indent < min(4, len(line)) and line[indent] == " ":
            indent += 1
        if not fence and not line.strip(" \t\r\n"):
            # Inline code cannot span paragraphs; indented blocks can span blank lines.
            ticks = 0
            paragraph_start = True
            offset += len(line)
            continue
        if not fence and not comment and not html and offset >= html_tag_end:
            has_code_indent = indent == 4 or line[indent : indent + 1] == "\t"
            if has_code_indent and (paragraph_start or indented):
                indented = True
                offset += len(line)
                continue
            indented = False
        start = container_content_start(line)
        if (
            not comment
            and not html
            and offset >= html_tag_end
            and line[start : start + 1] in ("`", "~")
        ):
            end = start
            while end < len(line) and line[end] == line[start]:
                end += 1
            size = end - start
            if fence:
                if line[start] == fence and size >= fence_size and not line[end:].strip():
                    fence = ""
                    paragraph_start = True
                offset += len(line)
                continue
            if size >= 3 and (line[start] == "~" or "`" not in line[end:]):
                fence, fence_size = line[start], size
                ticks = 0
                offset += len(line)
                continue
        if fence:
            offset += len(line)
            continue
        paragraph_start = False
        i = min(len(line), max(0, html_tag_end - offset))
        while i < len(line):
            if comment:
                end = line.find("-->", i)
                if end < 0:
                    break
                comment, i = False, end + 3
                continue
            char = line[i]
            if char == "<" and (html or not ticks):
                tag = html_code_tag(text, offset + i)
                if tag is not None:
                    name, closing, html_tag_end, self_closing = tag
                    if closing:
                        if html and html[-1] == name:
                            html.pop()
                    elif not self_closing:
                        html.append(name)
                    i = min(len(line), html_tag_end - offset)
                    continue
            if html:
                i += 1
                continue
            if char == "`":
                end = i + 1
                while end < len(line) and line[end] == "`":
                    end += 1
                size = end - i
                ticks = 0 if ticks == size else ticks or size
                i = end
                continue
            if ticks:
                i += 1
                continue
            if line.startswith("<!--", i):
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
                            "A" <= line[name_end] <= "Z"
                            or "a" <= line[name_end] <= "z"
                            or line[name_end] == "*"
                        ):
                            name_end += 1
                        if name_end > name_start and line[name_end : name_end + 1] == "}":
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
                delimiter = line[end : end + 1]
                if (
                    not environments
                    and math_close not in ("$", "$$")
                    and size in (1, 2)
                    and delimiter in ("(", ")", "[", "]")
                ):
                    count += int(size == 2)
                    if not math_close:
                        if delimiter in ("(", "["):
                            math_close = ")" if delimiter == "(" else "]"
                            opening = (offset + i, offset + end + 1, size == 2)
                            invalid = False
                    elif delimiter == math_close:
                        if opening is not None and not invalid and (opening[2] or size == 2):
                            # Quoted mentions follow the same rules as single-backslash text.
                            start, stop, _ = opening
                            left = r"\(" if delimiter == ")" else r"\["
                            edits.extend(
                                (
                                    (start, stop, left),
                                    (offset + i, offset + end + 1, "\\" + delimiter),
                                )
                            )
                        math_close, opening = "", None
                    else:
                        invalid = True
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
                if not math_close:
                    math_close = token
                elif token == math_close:
                    math_close = ""
                elif opening is not None:
                    invalid = True
                i = end
                continue
            i += 1
        offset += len(line)
    pieces: list[str] = []
    cursor = 0
    for start, end, canonical in edits:
        pieces.extend((text[cursor:start], canonical))
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces), count
