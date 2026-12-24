"""Read contexts.yml and the glossaries it points to.

Standard library only: a small block-YAML reader covers the subset used by
contexts.yml and the tutor glossary.
"""

from __future__ import annotations

import re

_KEY = re.compile(r'^([^\s\[\{"\'#-][^:]*?|-[^\s:][^:]*?):(?:\s+(.*)|)$')


def _strip_comment(line: str) -> str:
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'" and (i == 0 or line[i - 1] in " :[{,"):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
    return line.rstrip()


def _split_flow(s: str) -> list[str]:
    parts, depth, quote, cur = [], 0, None, []
    for ch in s:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _scalar(s: str):
    s = s.strip()
    if s.startswith("[") and s.endswith("]"):
        return [_scalar(p) for p in _split_flow(s[1:-1])]
    if s.startswith("{") and s.endswith("}"):
        out = {}
        for p in _split_flow(s[1:-1]):
            k, _, v = p.partition(":")
            out[k.strip()] = _scalar(v)
        return out
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1].replace('\\"', '"') if s[0] == '"' else s[1:-1].replace("''", "'")
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if s in ("true", "false"):
        return s == "true"
    if s in ("null", "~", ""):
        return None
    return s


def _is_seq(text: str) -> bool:
    return text == "-" or text.startswith("- ")


def _parse_block(lines, i, indent):
    if _is_seq(lines[i][1]):
        return _parse_seq(lines, i, indent)
    return _parse_map(lines, i, indent)


def _parse_seq(lines, i, indent):
    out = []
    while i < len(lines) and lines[i][0] == indent and _is_seq(lines[i][1]):
        raw = lines[i][1][1:]
        rest = raw.strip()
        if not rest:
            i += 1
            val, i = _parse_block(lines, i, lines[i][0])
        elif _KEY.match(rest) and not rest.startswith(("[", "{")):
            col = indent + 1 + (len(raw) - len(raw.lstrip()))
            lines[i] = (col, rest)
            val, i = _parse_map(lines, i, col)
        else:
            val, i = _scalar(rest), i + 1
        out.append(val)
    return out, i


def _parse_map(lines, i, indent):
    out = {}
    while i < len(lines) and lines[i][0] == indent and not _is_seq(lines[i][1]):
        m = _KEY.match(lines[i][1])
        if not m:
            raise ValueError(f"cannot parse YAML line: {lines[i][1]!r}")
        key, rest = m.group(1).strip(), m.group(2)
        i += 1
        if rest is None or rest == "":
            if i < len(lines) and (
                lines[i][0] > indent or (lines[i][0] == indent and _is_seq(lines[i][1]))
            ):
                val, i = _parse_block(lines, i, lines[i][0])
            else:
                val = None
        else:
            val = _scalar(rest)
        out[key] = val
    return out, i


def load_yaml(text: str):
    lines = []
    for raw in text.splitlines():
        s = _strip_comment(raw)
        if s.strip():
            lines.append((len(s) - len(s.lstrip(" ")), s.strip()))
    if not lines:
        return None
    val, i = _parse_block(lines, 0, lines[0][0])
    if i != len(lines):
        raise ValueError(f"unparsed YAML from line: {lines[i][1]!r}")
    return val


def md_table(text: str, section: str) -> list[dict]:
    """Rows of every table under ``section`` (until the next heading of the same or higher level)."""
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.strip().startswith(section))
    except StopIteration:
        raise ValueError(f"section {section!r} not found")
    level = len(section) - len(section.lstrip("#"))
    rows, header = [], None
    for line in lines[start + 1 :]:
        s = line.strip()
        if s.startswith("#") and len(s) - len(s.lstrip("#")) <= level:
            break
        if not s.startswith("|"):
            header = None  # a blank line or prose ends one table; the next table in the section has its own header
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if header is None:
            header = cells
        elif all(re.fullmatch(r":?-+:?", c) for c in cells):
            continue
        else:
            rows.append(dict(zip(header, cells)))
    return rows


def clean(s: str) -> str:
    return re.sub(r"\*\*|`", "", s or "").strip()


def load_terms(ctx: dict, places) -> list[dict]:
    """Return the words of one context, read from its own glossary."""
    g = ctx.get("glossary")
    if not g:
        return []
    text = places.text(g["place"], g["path"])
    if g["format"] == "glossary-yml":
        return [
            {"term": t["term"], "definition": t.get("definition", "")}
            for t in load_yaml(text)["terms"]
        ]
    if g["format"] != "md-table":
        raise ValueError(f"unknown glossary format {g['format']}")
    cols, terms = g["columns"], []
    for row in md_table(text, g["section"]):
        t = {key: clean(row.get(cols[key], "")) for key in cols}
        if t.get("note") == "—":
            t["note"] = ""
        terms.append(t)
    return terms
