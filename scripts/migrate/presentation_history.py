# MIT-licensed project file (not derived from DeepTutor sources).
# Copyright (c) 2026 Gradus contributors
"""One-shot in-place migration of tm_mastery history to tm.presentation.v2.

Release: stop app -> dry-run -> --apply -> dry-run (zero changes) -> start app.

    python -m scripts.migrate.presentation_history [--database PATH] [--apply]

Default: convert in a private WAL-aware snapshot without writing to the data
tree. Apply: verified 0600 backup per database, BEGIN IMMEDIATE, full-message
and tutor-prefix hash checks, independent database transactions. Local notices,
events and other fields remain verbatim. Diagnostics never include body text.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from deeptutor.runtime.home import get_runtime_data_root
from scripts.migrate.double_backslash import discover_databases, read_snapshot

_SELECTION = """
    m.role = 'assistant' AND m.capability = 'tm_mastery'
    AND EXISTS (
        SELECT 1 FROM turns AS t JOIN turn_events AS e ON e.turn_id = t.id
        WHERE t.assistant_message_id = m.id
          AND e.type = 'content' AND e.source = 'tm_mastery'
    )
    AND NOT EXISTS (
        SELECT 1 FROM turns AS t JOIN turn_events AS e ON e.turn_id = t.id
        WHERE t.assistant_message_id = m.id
          AND e.type = 'content' AND e.source = 'handoff'
    )
"""
REASON_CODES = frozenset(
    {
        "unsupported_node",
        "invalid_input",
        "parse_error",
        "limit_exceeded",
        "internal_error",
        "boundary_unrecoverable",
        "other",
    }
)


def label_text(value: object) -> str:
    text = str(value or "").replace("\n", " ").replace("\r", " ")
    # LaTeX commands inside label math must retain their original backslashes.
    return "".join(
        part if i % 2 else re.sub(r"([\\`*_[\]<>])", r"\\\1", part)
        for i, part in enumerate(re.split(r"(\$(?:\\.|[^$\n])+\$)", text))
    )


def attributes(**values: object) -> str:
    return (
        "{"
        + " ".join(
            f'{name}="{html.escape(str(value), quote=True)}"'
            for name, value in values.items()
            if value is not None and value != ""
        )
        + "}"
    )


def directive(name: str, text: object, *, level: int = 1, **values: object) -> str:
    return (
        ":" * level + name + "[" + label_text(text) + "]" + (attributes(**values) if values else "")
    )


class ConversionError(ValueError):
    """A body-free conversion failure."""


def answer_english(language: str = "", text: str = "") -> bool:
    if str(language or "").strip():
        return str(language).strip().lower().startswith("en")
    prose = "\n".join(line for line in text.splitlines() if not line.startswith(("::", "|", "![")))
    return not re.search(r"[\u3400-\u9fff]", prose) and bool(re.search(r"[A-Za-z]", prose))


def localize_locator(text: str, english: bool) -> str:
    if english:
        text = re.sub(r"第\s*(\d+(?:\s*[-–]\s*\d+)?)\s*页", r"p. \1", text)
        text = re.sub(r"(?:原书|附|示意)?图\s*(\d[\w.\-–]*)", r"Figure \1", text)
        text = re.sub(r"(?:原书|续)?表\s*(\d[\w.\-–]*)", r"Table \1", text)
        text = re.sub(r"第\s*(\d+)\s*章", r"Chapter \1", text)
    return text


_ELEMENTS = frozenset(
    """
    H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni
    Cu Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I
    Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt
    Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr
    Rf Db Sg Bh Hs Mt Ds Rg Cn Nh Fl Mc Lv Ts Og
    """.split()
)
_CHEMICAL_CANDIDATE = re.compile(r"(?<!\w)(?:[A-Z][a-z]?\d*)+(?!\w)", re.ASCII)
_COMMON_ABBREVIATIONS = frozenset({"HeLa", "NaN", "PoC", "CoW", "PoS", "PoW"})
_COMMON_CHEMICAL_FORMULAS = frozenset({"NaCl", "NaOH", "HCl", "KCl", "CaO", "CuO", "FeO"})


def _has_unwrapped_chemical_formula(text: str) -> bool:
    text = re.sub(r"\x02P\d+\x03", "", text)
    for match in _CHEMICAL_CANDIDATE.finditer(text):
        value = match[0]
        if value in _COMMON_ABBREVIATIONS or re.fullmatch(r"[IVXLCDM]+", value):
            continue
        tokens = re.findall(r"[A-Z][a-z]?\d*", value)
        # Symbol-only combinations are ambiguous; only known compounds qualify.
        has_subscript = any(char.isdigit() for char in value)
        if (has_subscript or value in _COMMON_CHEMICAL_FORMULAS) and all(
            token.rstrip("0123456789") in _ELEMENTS for token in tokens
        ):
            return True
    return False


def _protected(text: str) -> tuple[str, list[str]]:
    """Mask code before math, using exact matching fence lengths."""
    saved: list[str] = []

    def mask(value: str) -> str:
        # Identical math in image alt text and its caption must compare equally.
        if value in saved:
            return f"\x02P{saved.index(value)}\x03"
        saved.append(value)
        return f"\x02P{len(saved) - 1}\x03"

    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        opening = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", lines[i])
        if not opening:
            out.append(lines[i])
            i += 1
            continue
        fence, language = opening.groups()
        if not re.fullmatch(r"[\w+-]+", language.strip()):
            raise ConversionError("unsupported_node")
        if language.strip().lower() in {"mermaid", "dot", "graphviz"}:
            raise ConversionError("unsupported_node")
        end = i + 1
        while end < len(lines) and not re.fullmatch(
            r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*",
            lines[end],
        ):
            end += 1
        if end == len(lines):
            raise ConversionError("parse_error")
        out.append(mask("\n".join(lines[i : end + 1])))
        i = end + 1
    text = "\n".join(out)
    text = re.sub(
        r"(?<![\\`])(`+)(?!`)((?:(?!\n\s*\n).)*?)(?<!`)\1(?!`)",
        lambda m: mask(m[0]),
        text,
        flags=re.S,
    )
    text = re.sub(
        r"(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$|"
        r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|"
        r"(?<!\\)\\\([\s\S]*?(?<!\\)\\\)|"
        r"(?<![\\$])\$(?!\$)(?:\\.|[^$\\\n])+(?<!\\)\$",
        lambda m: mask(m[0]),
        text,
    )
    if re.search(r"(?<!\\)(?:\$|\\[\[\]()])|`", text):
        raise ConversionError("parse_error")
    return text, saved


def _restore(text: str, saved: list[str]) -> str:
    for index in range(len(saved) - 1, -1, -1):
        text = text.replace(f"\x02P{index}\x03", saved[index])
    return text


def _mask_directives(text: str, saved: list[str]) -> str:
    node = re.compile(
        r"(?P<colons>:{1,3})(?P<name>[A-Za-z][\w-]*)"
        r"\[(?P<label>(?:\\.|[^\]\\\n])*)\]"
        r'(?P<attrs>\{(?:[a-z]+=(?:"[^"\n]*"|[\w.-]+)(?: |(?=\})))+\})?'
    )
    levels = {
        "cite": 1,
        "eqref": 1,
        "exercise": 1,
        "figure": 2,
        "ref": 2,
        "viz": 2,
        "references": 3,
        "table": 3,
        "code": 3,
    }
    required = {
        "exercise": {"id"},
        "figure": {"n", "label", "src"},
        "table": {"n", "label"},
        "viz": {"handle", "status"},
    }
    allowed = {
        "cite": {"loc"},
        "eqref": {"n"},
        "exercise": {"id"},
        "figure": {"n", "label", "src", "source", "note"},
        "table": {"n", "label", "source", "note"},
        "code": {"n", "label", "source", "note"},
        "ref": {"n", "kind"},
        "references": set(),
        "viz": {"handle", "status"},
    }
    stack: list[str] = []
    out = []
    for line in text.split("\n"):
        if line == ":::":
            if not stack:
                raise ConversionError("parse_error")
            stack.pop()
            saved.append(line)
            out.append(f"\x02P{len(saved) - 1}\x03")
            continue

        def hide(match: re.Match) -> str:
            name = match["name"]
            if name not in levels:
                raise ConversionError("unsupported_node")
            if len(match["colons"]) != levels[name]:
                raise ConversionError("parse_error")
            pairs = re.findall(r'([a-z]+)=("[^"]*"|[\w.-]+)', match["attrs"] or "")
            attrs = {key: html.unescape(value.strip('"')) for key, value in pairs}
            if (
                len(attrs) != len(pairs)
                or not attrs.keys() <= allowed[name]
                or line[match.end() :].startswith("{")
            ):
                raise ConversionError("parse_error")
            if not required.get(name, set()) <= attrs.keys():
                raise ConversionError("parse_error")
            if any(not value for value in attrs.values()):
                raise ConversionError("parse_error")
            if any(
                not re.fullmatch(r"[1-9]\d*", attrs[key]) for key in ("n", "source") if key in attrs
            ):
                raise ConversionError("parse_error")
            if name == "viz" and attrs["status"] not in {"pending", "ready", "failed"}:
                raise ConversionError("parse_error")
            if name == "ref" and attrs.get("kind", "exercise_bank") != "exercise_bank":
                raise ConversionError("parse_error")
            if name == "eqref" and "n" in attrs:
                tags = [
                    n
                    for value in saved
                    if value.startswith(("$$", r"\["))
                    for n in re.findall(r"\\tag\{(\d+)\}", value)
                ]
                if tags.count(attrs["n"]) != 1:
                    raise ConversionError("parse_error")
            if name == "cite" and not re.fullmatch(r"[1-9]\d*(?:,[1-9]\d*)*", match["label"]):
                raise ConversionError("parse_error")
            if name == "ref" and (stack != ["references"] or not ({"n", "kind"} & attrs.keys())):
                raise ConversionError("parse_error")
            if levels[name] > 1 and match[0] != line:
                raise ConversionError("parse_error")
            if levels[name] == 3:
                if stack:
                    raise ConversionError("parse_error")
                stack.append(name)
            saved.append(match[0])
            return f"\x02P{len(saved) - 1}\x03"

        replaced = node.sub(hide, line)
        if re.search(r":{1,}[A-Za-z][\w-]*[\[{]|^:::", replaced):
            raise ConversionError("parse_error")
        out.append(replaced)
    if stack:
        raise ConversionError("parse_error")
    return "\n".join(out)


_CITATION = re.compile(
    r"\[([1-9]\d*(?:\s*[,，]\s*[1-9]\d*)*)"
    r"(?:\s*[,，]\s*"
    r"((?:第\s*\d+(?:\s*[-–]\s*\d+)?\s*页|"
    r"pp?\.\s*\d+(?:\s*[-–]\s*\d+)?|§\s*[\d.]+|"
    r"(?:图|表)\s*[\d][\w.-]*|"
    r"(?:Figure|Fig\.|Table|Chapter)\s+[\d][\w.-]*|"
    r"第\s*\d+\s*章)))?\]"
)


def _citation_matches(text: str) -> list[re.Match]:
    matches = list(_CITATION.finditer(text))
    recognized = {match.span() for match in matches}
    if any(
        match.span() not in recognized
        for match in re.finditer(r"\[[1-9]\d*(?:\s*[,，][^\]\n]+)?\]", text)
    ):
        raise ConversionError("parse_error")
    if any(match[2] and len(match[2]) > 20 for match in matches):
        raise ConversionError("unsupported_node")
    return matches


def _note_attributes(note: str) -> dict:
    sources = {
        number for match in _citation_matches(note) for number in re.findall(r"[1-9]\d*", match[1])
    }
    if len(sources) > 1:
        raise ConversionError("unsupported_node")
    return {"source": next(iter(sources), None), "note": note}


_SOURCE_MARKERS = (
    r"资料来源|来源|出处|改写自|Source|Adapted from|Reprinted from|Reproduced from|From"
)


def _caption_note(caption: str) -> tuple[str, dict]:
    # A trailing parenthesis is metadata only with a source marker or citation.
    # Unmarked standalone paragraphs remain body text (_note is stricter).
    match = re.fullmatch(r"(.+?)\s+(\([^()\n]+\))\s*", caption)
    if not match:
        return caption, {}
    if not re.match(r"\((?:" + _SOURCE_MARKERS + r")\b", match[2], re.I) and not re.search(
        r"\[[1-9]\d*", match[2]
    ):
        return caption, {}
    return match[1], _note_attributes(match[2])


def _note(lines: list[str], start: int) -> tuple[int, dict]:
    if start == len(lines) or not re.match(
        r"^[（(]?(?:" + _SOURCE_MARKERS + r")\s*[:：]",
        lines[start],
        re.I,
    ):
        return start, {}
    return start + 1, _note_attributes(lines[start])


def _blocks(text: str, english: bool, saved: list[str], notes: list[str]) -> str:
    lines = text.split("\n")
    out = []
    i = 0
    existing_table = False
    while i < len(lines):
        line = lines[i]
        token = re.fullmatch(r"\x02P(\d+)\x03", line)
        if token:
            original = saved[int(token[1])]
            if original.startswith(":::table["):
                existing_table = True
            elif original == ":::":
                existing_table = False
        if existing_table:
            out.append(line)
            i += 1
            continue
        refs = re.fullmatch(r"#{1,6}\s*(参考与引用|参考文献|References)\s*", line, re.I)
        if refs:
            entries = []
            numbers = set()
            for entry in lines[i + 1 :]:
                if not entry.strip():
                    continue
                item = re.fullmatch(r"\[([1-9]\d*|q:\d+)\]\s+(.+)", entry)
                if not item or item[1] in numbers:
                    raise ConversionError("parse_error")
                numbers.add(item[1])
                attrs = {"kind": "exercise_bank"} if item[1].startswith("q:") else {"n": item[1]}
                entries.append(directive("ref", item[2], level=2, **attrs))
            if not entries:
                raise ConversionError("parse_error")
            out.extend([directive("references", refs[1], level=3), *entries, ":::"])
            break
        image = re.fullmatch(r"!\[(图|Figure)\s*(\d+)\s+(.+)\]\(([^()\s]+)\)", line, re.I)
        table = re.fullmatch(r"(表|Table)\s*(\d+)\s+(.+)", line, re.I)
        table_start = i + 1
        while table_start < len(lines) and not lines[table_start].strip():
            table_start += 1
        is_table = table and table_start < len(lines) and lines[table_start].startswith("|")
        if image or is_table:
            match = image or table
            n, caption = match[2], match[3]
            caption, note = _caption_note(caption)
            label = ("Figure" if image else "Table") if english else ("图" if image else "表")
            attrs = {"n": n, "label": f"{label} {n}"}
            end = i + 1
            if image:
                candidate = end
                while candidate < len(lines) and not lines[candidate].strip():
                    candidate += 1
                if candidate < len(lines) and re.match(
                    r"^(?:图|Figure)\s*\d+", lines[candidate], re.I
                ):
                    duplicate = re.fullmatch(
                        r"(?:图|Figure)\s*(\d+)\s+(.+)", lines[candidate], re.I
                    )
                    duplicate_caption, duplicate_note = (
                        _caption_note(duplicate[2]) if duplicate else ("", {})
                    )
                    if (
                        duplicate
                        and duplicate[1] == n
                        and " ".join(duplicate_caption.split()) == " ".join(caption.split())
                    ):
                        if note and duplicate_note and note != duplicate_note:
                            raise ConversionError("unsupported_node")
                        note = note or duplicate_note
                        end = candidate + 1
                    elif duplicate_note or not re.search(r"[。！？.!?]\s*$", lines[candidate]):
                        raise ConversionError("unsupported_node")
                attrs["src"] = match[4]
                end, following_note = _note(lines, end)
                if note and following_note:
                    raise ConversionError("unsupported_node")
                note = note or following_note
                out.append(directive("figure", caption, level=2, **attrs, **note))
            else:
                body = []
                end = table_start
                while end < len(lines) and lines[end].startswith("|"):
                    body.append(lines[end])
                    end += 1
                if len(body) < 2:
                    raise ConversionError("parse_error")
                width = len(re.split(r"(?<!\\)\|", body[0]))
                if any(len(re.split(r"(?<!\\)\|", row)) != width for row in body):
                    raise ConversionError("parse_error")
                if not re.fullmatch(r"\|(?:\s*:?-{3,}:?\s*\|)+", body[1]):
                    raise ConversionError("parse_error")
                end, following_note = _note(lines, end)
                if note and following_note:
                    raise ConversionError("unsupported_node")
                note = note or following_note
                out.extend([directive("table", caption, level=3, **attrs, **note), *body, ":::"])
            if note:
                notes.append(note["note"])
            i = end
            continue
        if re.match(r"^\s*\|", line):
            raise ConversionError("unsupported_node")
        out.append(line)
        i += 1
    return "\n".join(out)


def _reference_numbers(saved: list[str]) -> set[str]:
    numbers = set()
    for value in saved:
        if not value.startswith("::ref["):
            continue
        match = re.search(r'\bn=(?:"([1-9]\d*)"|([1-9]\d*))', value)
        if match:
            numbers.add(match[1] or match[2])
    return numbers


def _convert_with_site(text: str, language: str) -> tuple[str, str | None, str, str]:
    """Return a body-free failure location alongside the conversion result."""
    try:
        if (
            not isinstance(text, str)
            or not isinstance(language, str)
            or "\x02" in text
            or "\x03" in text
        ):
            raise ConversionError("invalid_input")
        masked, saved = _protected(text)
        tags = [
            n
            for value in saved
            if value.startswith(("$$", r"\["))
            for n in re.findall(r"\\tag\{(\d+)\}", value)
        ]
        masked = _mask_directives(masked, saved)
        english = answer_english(language, text)
        notes: list[str] = []
        masked = _blocks(masked, english, saved, notes)
        masked = _mask_directives(masked, saved)
        # Asset URLs, captions and reference labels have now been consumed.
        # Reject only unsupported structures remaining in the body.
        if re.search(
            r"<[!/?A-Za-z]|!\[|\[[^\]\n]+\]\(|https?://|\[\^|~~|\[TOC\]|"
            r"^\s*[-*] \[[ xX]\]|(?:习题\s*\d|Exercise\s+\d)",
            masked,
            re.M,
        ) or _has_unwrapped_chemical_formula(masked):
            raise ConversionError("unsupported_node")
        ref_numbers = _reference_numbers(saved)
        for note in notes:
            for match in _citation_matches(note):
                numbers = set(re.findall(r"[1-9]\d*", match[1]))
                if not ref_numbers:
                    raise ConversionError("unsupported_node")
                if not numbers <= ref_numbers:
                    raise ConversionError("parse_error")
        levels = sorted({len(m[1]) for m in re.finditer(r"^(#{1,6})\s*\S", masked, re.M)})
        if len(levels) > 2:
            raise ConversionError("unsupported_node")
        if levels:
            mapping = (
                {level: level for level in levels}
                if max(levels) <= 2
                else {level: index + 1 for index, level in enumerate(levels)}
            )
            masked = re.sub(
                r"^(#{1,6})\s*(\S.*)$",
                lambda m: "#" * mapping[len(m[1])] + " " + m[2],
                masked,
                flags=re.M,
            )

        # Check ambiguity across the entire message before converting any citation.
        # Plain text cannot distinguish word[n] from an unquoted array index.
        citation_matches = _citation_matches(masked)
        for match in citation_matches:
            if (
                not match[2]
                and re.fullmatch(r"[1-9]\d*", match[1])
                and re.search(r"[A-Za-z_][A-Za-z0-9_]*$", masked[: match.start()])
            ):
                raise ConversionError("parse_error")

        def cite(match: re.Match) -> str:
            label, loc = match[1], match[2]
            if loc and len(loc) > 20:
                raise ConversionError("unsupported_node")
            numbers = set(re.findall(r"[1-9]\d*", label))
            if not ref_numbers:
                raise ConversionError("unsupported_node")
            if not numbers <= ref_numbers:
                raise ConversionError("parse_error")
            label = re.sub(r"\s*[,，]\s*", ",", label)
            loc = localize_locator(loc, english) if loc else loc
            return directive("cite", label, **({"loc": loc} if loc else {}))

        masked = _CITATION.sub(cite, masked)

        def eqref(match: re.Match) -> str:
            number = re.search(r"\d+", match[0])
            n = number[0] if number else None
            if n and tags.count(n) != 1:
                raise ConversionError("parse_error")
            return directive("eqref", match[0], **({"n": n} if n else {}))

        masked = re.sub(
            r"(?<![\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af])式\s*[（(]\d+[）)]|"
            r"(?<![A-Za-z])Eq\.\s*[（(]\d+[）)]|"
            r"(?<![A-Za-z0-9_])(?<!以)上式(?!子)",
            eqref,
            masked,
        )
        masked = _mask_directives(masked, saved)
        if re.search(r"\[[1-9]\d*(?:\s*[,，][^\]\n]+)?\]", masked):
            raise ConversionError("parse_error")
        if "![" in masked:
            raise ConversionError("unsupported_node")
        result = _restore(masked, saved)
        return (
            ("unchanged", None, "other", "")
            if result == text
            else ("converted", result, "other", "")
        )
    except ConversionError as exc:
        trace = exc.__traceback__
        while trace.tb_next:
            trace = trace.tb_next
        site = f"{trace.tb_frame.f_code.co_name}:{trace.tb_lineno}"
        return "failed", None, str(exc), site


def convert(text: str, language: str) -> tuple[str, str | None, str]:
    """Convert unambiguous legacy structures atomically and deterministically."""
    status, new, reason, _ = _convert_with_site(text, language)
    return status, new, reason


@dataclass
class Counts:
    converted: int = 0
    unchanged: int = 0
    failed: int = 0
    skipped: int = 0
    hash_mismatches: int = 0
    missing_or_ineligible: int = 0
    messages_that_would_change: int = 0
    messages_updated: int = 0


@dataclass
class Converted:
    id: int
    session_id: str
    sha256: str
    content: str = field(repr=False)
    full_sha256: str
    tutor_content_length: int


def content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def store_paths(database: Path | None) -> list[Path]:
    if database is None:
        return discover_databases(get_runtime_data_root())
    if not database.is_file():
        raise ValueError("Database does not exist")
    return [database.resolve()]


def tutor_boundary(
    conn: sqlite3.Connection, message_id: int, content: str
) -> tuple[int | None, str]:
    turns = conn.execute(
        "SELECT id FROM turns WHERE assistant_message_id=?", (message_id,)
    ).fetchall()
    if len(turns) != 1:
        return None, "boundary_unrecoverable"
    prefix, suffix = [], []
    sequences = set()
    suffix_started = False
    for seq, source, text, raw in conn.execute(
        """SELECT seq, source, content, metadata_json FROM turn_events
           WHERE turn_id=? AND type='content' ORDER BY seq""",
        (turns[0][0],),
    ):
        try:
            metadata = json.loads(raw) if raw else {}
        except (ValueError, TypeError):
            return None, "boundary_unrecoverable"
        if not isinstance(metadata, dict) or not isinstance(text, str) or seq in sequences:
            return None, "boundary_unrecoverable"
        sequences.add(seq)
        notice = metadata.get("replan_required") is True or metadata.get("tm_event") is not None
        if notice:
            suffix_started = True
            suffix.append(text)
        elif source == "tm_mastery" and not suffix_started:
            prefix.append(text)
        else:
            return None, "boundary_unrecoverable"
    original, tail = "".join(prefix), "".join(suffix)
    if not original:
        return None, "boundary_unrecoverable" if original + tail != content else "no_tutor_content"
    if original + tail == content:
        return len(original), ""
    if not suffix:
        # Every content event is the tutor's and no local notice followed, so the stored
        # message is tutor content as a whole even where storage normalised its bytes.
        return len(content), ""
    # Immutable events retain the old answer. Accept only an exact deterministic
    # migration replay, including every byte of the original local notices.
    status, converted, _ = convert(original, "")
    if status == "converted" and converted + tail == content:
        return len(converted), ""
    return None, "boundary_unrecoverable"


def plan_migration(paths: list[Path], counts: Counts) -> tuple[dict, dict]:
    plans = {}
    samples = {status: [] for status in ("converted", "unchanged", "failed", "skipped")}
    for path in paths:
        with read_snapshot(path) as conn:
            for message_id, session_id, content in conn.execute(
                f"SELECT m.id, m.session_id, m.content FROM messages AS m "
                f"WHERE {_SELECTION} ORDER BY m.id"
            ):
                site = ""
                boundary, reason = tutor_boundary(conn, message_id, content)
                if boundary is None:
                    status, new = "skipped", None
                elif os.environ.get("PRESENTATION_HISTORY_DEBUG") == "1":
                    status, new, reason, site = _convert_with_site(content[:boundary], "")
                else:
                    status, new, reason = convert(content[:boundary], "")
                setattr(counts, status, getattr(counts, status) + 1)
                if len(samples[status]) < 20:
                    samples[status].append(
                        (message_id, reason if reason in REASON_CODES else "other", site)
                    )
                if status == "converted":
                    plans.setdefault(path, []).append(
                        Converted(
                            message_id,
                            session_id,
                            content_sha256(content[:boundary]),
                            new,
                            content_sha256(content),
                            boundary,
                        )
                    )
                    counts.messages_that_would_change += 1
    return plans, samples


def backup_database(path: Path) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup = path.with_name(f"{path.name}.presentation-history-{timestamp}.bak")
    descriptor = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        with read_snapshot(path) as source, closing(sqlite3.connect(backup)) as target:
            source.backup(target)
            if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Backup verification failed")
    except BaseException:
        backup.unlink(missing_ok=True)
        raise
    return backup


def replacement_content(conn: sqlite3.Connection, row: Converted, content: str) -> str | None:
    if content_sha256(content) != row.full_sha256:
        return None
    boundary, _ = tutor_boundary(conn, row.id, content)
    if boundary is None or boundary != row.tutor_content_length:
        return None
    if content_sha256(content[:boundary]) != row.sha256:
        return None
    return row.content + content[boundary:]


def apply_migration(plans: dict[Path, list[Converted]], counts: Counts) -> None:
    for path, replacements in plans.items():
        updated = mismatches = ineligible = 0
        try:
            backup_database(path)
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                for row in replacements:
                    current = conn.execute(
                        f"""SELECT content FROM messages AS m
                            WHERE m.id=? AND m.session_id=? AND {_SELECTION}""",
                        (row.id, row.session_id),
                    ).fetchone()
                    if current is None:
                        ineligible += 1
                        continue
                    replacement = replacement_content(conn, row, current[0])
                    if replacement is None:
                        mismatches += 1
                        continue
                    conn.execute(
                        "UPDATE messages SET content=? WHERE id=? AND session_id=?",
                        (replacement, row.id, row.session_id),
                    )
                    updated += 1
        except (Exception, KeyboardInterrupt):
            print(f"store_result: {path} status: failed")
            raise
        counts.messages_updated += updated
        counts.hash_mismatches += mismatches
        counts.missing_or_ineligible += ineligible
        counts.messages_that_would_change -= mismatches + ineligible
        print(
            f"store_result: {path} messages_updated: {updated} "
            f"hash_mismatches: {mismatches} missing_or_ineligible: {ineligible} status: applied"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="limit migration to one existing store")
    parser.add_argument("--apply", action="store_true", help="back up and apply converted content")
    args = parser.parse_args(argv)
    try:
        paths = store_paths(args.database)
        counts = Counts()
        plans, samples = plan_migration(paths, counts)
        if args.apply:
            apply_migration(plans, counts)
        print(f"databases_scanned: {len(paths)}")
        for name, count in vars(counts).items():
            print(f"{name}: {count}")
        for status, rows in samples.items():
            for message_id, reason, site in rows:
                debug = f" debug_site: {site}" if status == "failed" and site else ""
                print(f"{status}_id: {message_id} reason_code: {reason}{debug}")
    except (Exception, KeyboardInterrupt):
        print("migration_errors: 1", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
