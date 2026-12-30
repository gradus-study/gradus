# MIT-licensed project file (not derived from DeepTutor sources).
"""Publish merged bibliographic records into each KB's ``doc_meta.json``.

``build_bib`` turns a merged document into the compact ``bib`` record, ``match_documents``
joins merged documents to ``(kb, document_key)`` doc_meta entries, and ``publish`` writes the ``bib``
key (backup once, atomic, idempotent, never creating entries). Offline: no network, no LLM.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import copy
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from typing import Any
import unicodedata

from .upload_refs import UploadRefs

BIB_KEYS = (
    "display_label",
    "kind",
    "language",
    "discipline",
    "title",
    "subtitle",
    "authors",
    "authors_et_al",
    "translators",
    "edition",
    "edition_num",
    "publisher",
    "publish_place",
    "publish_place_display",
    "year",
    "isbn",
    "doi",
    "container_title",
    "container_short",
    "volume",
    "issue",
    "pages",
    "article_number",
    "type",
)
_FIELD_KEYS = tuple(k for k in BIB_KEYS if k not in ("display_label", "kind", "discipline"))
BACKUP_NAME = "doc_meta.json.bak-book-meta"
DOC_META_NAME = "doc_meta.json"
LOCK_NAME = ".doc_meta.lock"
NO_AUTHOR_KINDS = ("manual", "other", "note")  # file creators, not authors
WIRE_MAX_AUTHORS = 3


@contextmanager
def doc_meta_lock(kb_root: str | Path) -> Iterator[None]:
    """Advisory exclusive lock shared by bibliographic record writers."""
    root = Path(kb_root)
    root.mkdir(parents=True, exist_ok=True)
    with open(root / LOCK_NAME, "a+") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def wire_bib(bib: dict[str, Any]) -> dict[str, Any]:
    """The record sent over the wire: no ``sources``, at most 3 authors (``authors_et_al`` when more),
    translators kept, no authors for manuals, other documents and notes."""
    out = {k: copy.deepcopy(v) for k, v in bib.items() if k != "sources"}
    if out.get("kind") in NO_AUTHOR_KINDS:
        out.pop("authors", None)
        out.pop("authors_et_al", None)
    authors = out.get("authors")
    if isinstance(authors, list) and len(authors) > WIRE_MAX_AUTHORS:
        out["authors"] = authors[:WIRE_MAX_AUTHORS]
        out["authors_et_al"] = True
    return out


_VOLUME_TITLE_KINDS = ("book", "manual", "other")


class _EmbeddedVolumeTitle:
    """Split a volume marker out of a book's main title (GB/T 7714—2015 §7.2.3 example 5).

    A multi-volume monograph is cited as ``题名: 第N卷 分卷名``; the volume is a
    bibliographic item of its own.  When the marker is already inside ``title`` (and,
    after an older publish, also in ``volume``), the title loses the marker and its
    delimiter, a trailing part name moves to an empty ``subtitle``, and the volume
    stays in ``volume``.  An edition statement stays in the title unless ``edition``
    already carries it.

    Volume recognition is the merge module's: its ``_record_volumes`` and
    ``_cand_volume`` decide what a marker is, and its existing ``_VOL_RES`` patterns
    locate the span to remove.  Subject fascicles (``线性代数分册``) and standards
    (``IEEE 802.11 Part 11``) are not volumes; a ``Part N`` already in the subtitle
    is never inspected.

    The split is deliberately conservative: a wrong split corrupts a real title, while
    a missed split only leaves the volume marker in the title.  A marker is only
    accepted at a boundary (start/end of the title, or separated from a word run by
    whitespace, punctuation or a bracket) and everything left after it must be empty
    or clearly a subtitle/part name introduced by a delimiter, a bracket, or — for
    CJK markers only — whitespace.  The leftmost usable marker governs: an ambiguous
    or measured-range marker blocks the split instead of letting a later ``Part N``
    be misread.  ``第N卷`` inside a word run (``中国中篇小说选`` is not even a marker,
    ``微积分第2卷习题`` is) is never touched, and an English marker is never read out
    of the middle of a prose title.
    """

    _BRACKETS = {"(": ")", "（": "）", "[": "]", "【": "】", "《": "》"}
    _EDGES = " \t\r\n:：,，、;；·•|—-–。．"
    _ABBREVIATIONS = frozenset(
        {
            "al",
            "cf",
            "ch",
            "co",
            "corp",
            "dept",
            "dr",
            "ed",
            "etc",
            "fig",
            "figs",
            "inc",
            "jr",
            "ltd",
            "mr",
            "mrs",
            "ms",
            "no",
            "nos",
            "p",
            "pp",
            "rev",
            "sec",
            "st",
            "suppl",
            "trans",
            "univ",
            "vol",
            "vs",
        }
    )
    _STANDARD_BODIES = {
        "api",
        "as",
        "asme",
        "astm",
        "bs",
        "csa",
        "din",
        "en",
        "gb",
        "ieee",
        "iec",
        "iso",
        "itu",
        "ietf",
        "jis",
        "nf",
        "nfpa",
        "nzs",
        "sac",
        "ul",
        "ansi",
    }
    _VOLUME_RANGE = re.compile(r"\s*(?:&|and|of|与|和|、|,|，|-|–|/)\s*\d", re.IGNORECASE)
    _TAIL_START = ",，;；、·•|:：—–-"

    def apply(self, cells: dict[str, dict[str, Any]]) -> None:
        """Rewrite the local field cells in place; a title without a marker is untouched."""
        from deeptutor.services.rag.book_meta_merge import _HALF, _cand_volume

        title = self._text(self._value(cells, "title"))
        if not title:
            return
        volume = _cand_volume(self._value(cells, "volume"))
        text, offsets = self._normalized(title)
        marker = self._find_marker(text, volume)
        if marker is None:
            return
        left_n, right_n, found = marker
        left, right = self._original_span(offsets, left_n, right_n, len(title))

        title_cell = cells.get("title") or {}
        subtitle = self._text(self._value(cells, "subtitle"))
        edition = self._text(self._value(cells, "edition"))
        bracketed = self._bracket_title(title, text, offsets, left_n, right_n, left, right)
        if bracketed is None:
            head = self._rtrim(title[:left])
            tail = self._ltrim(title[right:])
        else:
            head, tail = bracketed
        kept_edition = ""
        if edition:
            head = self._rtrim(self._strip_edition(head, edition))
            tail = self._ltrim(self._strip_edition(tail, edition))
        else:
            tail, kept_edition = self._edition_at_end(tail)

        if tail:
            if not subtitle:
                subtitle = tail
            elif not self._covered(tail, subtitle):
                head = f"{head} {tail}".strip()
        if kept_edition:
            head = f"{head} {kept_edition}".strip()
        head = self._clean_brackets(head)
        subtitle = self._clean_brackets(subtitle)
        if not head:
            return

        cells["title"] = self._cell(title_cell, head)
        if subtitle:
            subtitle_cell = cells.get("subtitle")
            if not self._value(cells, "subtitle"):
                subtitle_cell = title_cell
            cells["subtitle"] = self._cell(
                subtitle_cell if isinstance(subtitle_cell, dict) else {}, subtitle
            )
        if volume is None or found in _HALF:
            cells["volume"] = self._cell(title_cell, found)

    def _find_marker(self, text: str, volume: str | None) -> tuple[int, int, str] | None:
        from deeptutor.services.rag.book_meta_merge import _HALF, _cand_volume, _record_volumes

        for start, end, match, half in self._candidates(text):
            if match is not None:
                if self._is_standard_part(text, match):
                    continue
                if not self._delimited(text, start, end):
                    continue
                if self._VOLUME_RANGE.match(text, end) or not self._tail_allowed(text, start, end):
                    return None
                found = _cand_volume(match.group(1))
                if not found or found not in _record_volumes(match.group(0)):
                    continue
                if volume is not None and found != volume:
                    return None
                return start, end, found
            if not self._delimited(text, start, end):
                continue
            if half is None:
                continue
            normalized = _HALF[half]
            if normalized not in _record_volumes(text[start:end]):
                continue
            if (volume is not None and normalized != volume) or not self._tail_allowed(
                text, start, end
            ):
                return None
            return start, end, half
        return None

    def _candidates(self, text: str) -> list[tuple[int, int, Any, str | None]]:
        """Every volume-like span, left to right; the first usable marker governs the split."""
        from deeptutor.services.rag.book_meta_merge import _HALF, _VOL_RES

        found: list[tuple[int, int, Any, str | None]] = [
            (match.start(), match.end(), match, None)
            for rx in _VOL_RES
            for match in rx.finditer(text)
        ]
        for index, char in enumerate(text[:-1]):
            if char in _HALF and text[index + 1] in "册卷":
                found.append((index, index + 2, None, char))
        found.sort(key=lambda item: (item[0], item[1]))
        return found

    def _tail_allowed(self, text: str, start: int, end: int) -> bool:
        """False when text after the marker cannot be read as an empty tail or a part name.

        A bracketed marker is unambiguous: whatever follows the closing bracket is
        the part name (``虚构引论(第3卷)基本结构``).  Otherwise the tail must start
        with punctuation that introduces a subtitle or a part (``:``, ``—``, ``,``,
        ``·`` ...), a bracket (``Calculus, Volume 2 (2nd ed., revised)``), or, for a
        CJK marker only, whitespace followed by a CJK part name (``第3卷 基本结构``).
        """
        rest = text[end:]
        if self._noise(rest):
            return True
        if self._enclosing_bracket(text, start, end) is not None:
            return True
        stripped = rest.lstrip()
        first = stripped[0]
        if first in self._TAIL_START or first in self._BRACKETS:
            return True
        return bool(
            text[end].isspace()
            and "\u3400" <= text[start] <= "\u9fff"
            and "\u3400" <= first <= "\u9fff"
        )

    def _delimited(self, text: str, start: int, end: int) -> bool:
        """True at a title edge or when one side is whitespace, punctuation or a bracket.

        Only a run of word characters on *both* sides (``代数第2卷习题``) is rejected;
        ``高等数学上册`` ends the title and is read.  A marker that starts the title
        (``上册 数学``) passes this check, but ``apply`` then finds an empty head and
        leaves the title untouched.
        """
        before = start == 0 or self._is_boundary_char(text[start - 1])
        after = end == len(text) or self._is_boundary_char(text[end])
        return before or after

    @staticmethod
    def _is_boundary_char(char: str) -> bool:
        return char.isspace() or unicodedata.category(char).startswith(("P", "Z"))

    def _bracket_title(
        self,
        title: str,
        text: str,
        offsets: list[int],
        left_n: int,
        right_n: int,
        left: int,
        right: int,
    ) -> tuple[str, str] | None:
        """``(title, tail)`` after removing a marker inside brackets, or ``None`` when it is outside."""
        pair = self._enclosing_bracket(text, left_n, right_n)
        if pair is None:
            return None
        open_n, close_n = pair
        open_o, close_o = offsets[open_n], offsets[close_n]
        inner = self._join(self._rtrim(title[open_o + 1 : left]), self._ltrim(title[right:close_o]))
        if self._noise(inner):
            return self._rtrim(title[:open_o]), self._ltrim(title[close_o + 1 :])
        return f"{title[: open_o + 1]}{inner}{title[close_o]}", self._ltrim(title[close_o + 1 :])

    def _enclosing_bracket(self, text: str, start: int, end: int) -> tuple[int, int] | None:
        best: tuple[int, int] | None = None
        for index in range(start):
            if text[index] not in self._BRACKETS:
                continue
            close = self._matching_close(text, index)
            if close is not None and close >= end and (best is None or index > best[0]):
                best = (index, close)
        return best

    def _matching_close(self, text: str, start: int) -> int | None:
        opening = text[start]
        closing = self._BRACKETS[opening]
        depth = 0
        for index in range(start, len(text)):
            if text[index] == opening:
                depth += 1
            elif text[index] == closing:
                depth -= 1
                if depth == 0:
                    return index
        return None

    def _is_standard_part(self, text: str, match: Any) -> bool:
        """``Part 2`` in ``ISO/IEC 9899:2018 Part 2`` names a standard, not a volume."""
        if not match.group(0).lstrip().casefold().startswith("part"):
            return False
        prefix = (
            text[: match.start()]
            .rstrip()
            .replace("(", " ")
            .replace("（", " ")
            .replace(")", " ")
            .replace("）", " ")
        )
        for token in prefix.split()[-3:]:
            core = token.strip(".,;:()[]{}").casefold()
            parts = [part.strip(".") for part in core.split("/") if part.strip(".")]
            if any(part in self._STANDARD_BODIES for part in parts):
                return True
            dotted = [part for part in core.split(".") if part]
            if len(dotted) >= 2 and dotted[0][:1].isdigit() and dotted[1][:1].isdigit():
                return True
        return self._starts_with_standard_code(text)

    def _starts_with_standard_code(self, text: str) -> bool:
        """``BS 7671 Part 2``: an all-caps body plus a code number names a standard."""
        tokens = text.lstrip().split()
        if len(tokens) < 2:
            return False
        acronym = tokens[0].strip(".,;:()[]{}")
        body = acronym.split("/")
        if not all(len(part) >= 2 and part.isalpha() and part.isupper() for part in body):
            return False
        code = tokens[1].strip(".,;:()[]{}")
        return any(char.isdigit() for char in code) and all(
            char.isalnum() or char in ".:-" for char in code
        )

    def _bounds(self, text: str, start: int, end: int) -> tuple[int, int]:
        """Widen a marker to enclosing brackets, so ``(第3卷)`` leaves no empty pair."""
        left = start
        while left > 0 and text[left - 1].isspace():
            left -= 1
        if left > 0 and text[left - 1] in self._BRACKETS:
            closing = self._BRACKETS[text[left - 1]]
            right = end
            while right < len(text) and text[right].isspace():
                right += 1
            if right < len(text) and text[right] == closing:
                return left - 1, right + 1
        return start, end

    def _edition_spans(self, text: str, expected: int | None = None) -> list[tuple[int, int]]:
        from deeptutor.services.rag.book_meta_merge import _ED_RES, parse_edition

        spans: list[tuple[int, int]] = []
        for rx in _ED_RES:
            for match in rx.finditer(text):
                number = parse_edition(match.group(0))
                if number is None or (expected is not None and number != expected):
                    continue
                spans.append(self._bounds(text, match.start(), match.end()))
        return self._merge_spans(spans)

    def _strip_edition(self, text: str, edition: str) -> str:
        from deeptutor.services.rag.book_meta_merge import parse_edition

        expected = parse_edition(edition)
        if expected is None:
            return text
        normalized, offsets = self._normalized(text)
        spans = self._edition_spans(normalized, expected)
        if not spans:
            return text
        spans = self._merge_spans(
            [self._original_span(offsets, start, end, len(text)) for start, end in spans]
        )
        pieces: list[str] = []
        pos = 0
        for start, end in spans:
            pieces.extend((text[pos:start], " "))
            pos = end
        pieces.append(text[pos:])
        return " ".join("".join(pieces).split())

    def _edition_at_end(self, text: str) -> tuple[str, str]:
        """``(part name, edition text)`` when ``edition`` is empty and the title carries it."""
        normalized, offsets = self._normalized(text)
        spans = self._edition_spans(normalized)
        if not spans:
            return text, ""
        for span in reversed(spans):
            start, end = self._original_span(offsets, *span, len(text))
            if self._ltrim(text[end:]):
                continue
            return self._rtrim(text[:start]), text[start:end].strip()
        return text, ""

    @staticmethod
    def _normalized(text: str) -> tuple[str, list[int]]:
        """NFKC text for matching, plus each normalized character's original index."""
        pieces: list[str] = []
        offsets: list[int] = []
        for index, char in enumerate(text):
            part = unicodedata.normalize("NFKC", char)
            pieces.append(part)
            offsets.extend([index] * len(part))
        return "".join(pieces), offsets

    @staticmethod
    def _original_span(offsets: list[int], start: int, end: int, length: int) -> tuple[int, int]:
        if not offsets or start >= len(offsets):
            return length, length
        last = min(max(end - 1, start), len(offsets) - 1)
        return offsets[start], offsets[last] + 1

    @staticmethod
    def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
        merged: list[tuple[int, int]] = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged

    def _rtrim(self, text: str) -> str:
        text = text.rstrip(self._EDGES)
        while text.endswith(".") and not self._abbreviation_at_end(text):
            text = text[:-1].rstrip(self._EDGES)
        return text

    def _ltrim(self, text: str) -> str:
        text = text.lstrip(self._EDGES)
        while text.startswith("."):
            if len(text) > 1 and not text[1].isspace():
                break
            text = text[1:].lstrip(self._EDGES)
        if text and all(char in self._EDGES or char == "." for char in text):
            return ""
        return text.strip()

    def _abbreviation_at_end(self, text: str) -> bool:
        """A trailing period belongs to an abbreviation (``U.S.``, ``2nd ed.``), not the boundary."""
        token = text[:-1].rsplit(None, 1)[-1] if text[:-1].strip() else ""
        if token.casefold() in self._ABBREVIATIONS:
            return True
        parts = token.split(".")
        return len(parts) > 1 and all(len(part) == 1 and part.isalpha() for part in parts)

    @staticmethod
    def _join(left: str, right: str) -> str:
        return f"{left} {right}".strip() if left and right else left or right

    def _noise(self, text: str) -> bool:
        return not text or all(char in self._EDGES or char == "." for char in text)

    def _clean_brackets(self, text: str) -> str:
        """Drop empty bracket pairs and unmatched brackets so neither field is left unbalanced."""
        changed = True
        while changed:
            changed = False
            for opening, closing in self._BRACKETS.items():
                index = text.find(opening)
                while index >= 0:
                    close = self._matching_close(text, index)
                    if close is not None and self._noise(text[index + 1 : close]):
                        text = self._join(self._rtrim(text[:index]), self._ltrim(text[close + 1 :]))
                        changed = True
                        break
                    index = text.find(opening, index + 1)
        stack: list[tuple[str, int]] = []
        unmatched: set[int] = set()
        for index, char in enumerate(text):
            if char in self._BRACKETS:
                stack.append((char, index))
            elif char in self._BRACKETS.values():
                if stack and self._BRACKETS[stack[-1][0]] == char:
                    stack.pop()
                else:
                    unmatched.add(index)
        unmatched.update(index for _, index in stack)
        if unmatched:
            text = "".join(char for index, char in enumerate(text) if index not in unmatched)
        return text.strip()

    @staticmethod
    def _covered(text: str, other: str) -> bool:
        left, right = text.casefold(), other.casefold()
        return left in right or right in left

    @staticmethod
    def _value(cells: dict[str, dict[str, Any]], key: str) -> Any:
        cell = cells.get(key)
        return cell.get("value") if isinstance(cell, dict) else cell

    @staticmethod
    def _text(value: Any) -> str:
        return str(value).strip() if value is not None else ""

    @staticmethod
    def _cell(source: dict[str, Any], value: Any) -> dict[str, Any]:
        cell = {"value": value}
        for key in ("source", "confidence"):
            if source.get(key):
                cell[key] = source[key]
        return cell


def build_bib(merged_doc: dict[str, Any], prior: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compact bibliographic record of one merged document (None values omitted).

    For books, manuals and other documents, a volume marker embedded in the main title
    (``第2卷``, ``Vol. 2``, ``上册``) is split into ``volume`` (GB/T 7714—2015 §7.2.3
    example 5); the title keeps the common title and a trailing part name moves to an
    empty ``subtitle``.

    ``page_count`` is the file's own measured length (candidate extraction), carried beside the bibliographic
    fields: the question-source editor bounds its page ranges by it. Documents whose length was never measured
    simply have no such key. When a whole bib is rebuilt from *prior* (a re-publish or a replacement),
    ``page_count`` and ``has_text_layer`` the new record lacks are carried over from it. The digest of the
    source file those measurements describe is not a bibliographic field: it lives on the ``doc_meta`` entry
    itself, beside ``bib``, so rebuilding the bib cannot drop it.
    """
    fields = merged_doc.get("fields") if isinstance(merged_doc.get("fields"), dict) else {}
    cells = {
        key: (fields[key] if isinstance(fields.get(key), dict) else {"value": fields.get(key)})
        for key in _FIELD_KEYS
    }
    if merged_doc.get("kind") in _VOLUME_TITLE_KINDS:
        _EmbeddedVolumeTitle().apply(cells)
    bib: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for key in _FIELD_KEYS:
        cell = cells[key]
        value = cell.get("value")
        if value is None or value == "" or value == []:
            continue
        if key in ("authors", "authors_et_al") and merged_doc.get("kind") in NO_AUTHOR_KINDS:
            continue
        if key == "authors":
            if not isinstance(value, list):
                continue
            value = [
                {"name": a} if isinstance(a, str) else a
                for a in value
                if isinstance(a, (str, dict))
            ]
            if not value:
                continue
        bib[key] = value
        if cell.get("source"):
            sources[key] = cell["source"]
    if "language" not in bib and merged_doc.get("language"):
        bib["language"] = merged_doc["language"]
    for key, src in (
        ("display_label", merged_doc.get("display_label")),
        ("kind", merged_doc.get("kind")),
        ("discipline", merged_doc.get("discipline")),
    ):
        if src not in (None, ""):
            bib[key] = src
    out = {k: bib[k] for k in BIB_KEYS if k in bib}
    count = merged_doc.get("page_count")
    if count is None:
        # Merged documents written before the count travelled at the top level keep it in their summary.
        candidates = merged_doc.get("candidates")
        count = candidates.get("page_count") if isinstance(candidates, dict) else None
    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
        out["page_count"] = count
    if sources:
        out["sources"] = sources
    from .doc_meta_page_count import DocMetaPageCount

    return DocMetaPageCount.carry_measurements(out, prior)


class Matches(dict):
    """``{(kb, document_key): merged_doc}`` plus ``multi_match``: keys that several documents claimed."""

    multi_match: int = 0


def _file_ids(entry: dict[str, Any]) -> set[str]:
    return {str(r.get("file_id")) for r in UploadRefs.read(entry) if r.get("file_id")}


def _filenames(entry: dict[str, Any]) -> set[str]:
    names = {str(entry.get("path") or "")} - {""}
    names |= {str(r.get("filename")) for r in UploadRefs.read(entry) if r.get("filename")}
    return {os.path.basename(name) for name in names}


def match_documents(
    book_meta_docs: list[dict[str, Any]],
    plan_docs: list[dict[str, Any]],
    doc_meta: dict[str, dict[str, dict[str, Any]]],
) -> tuple[Matches, list[dict[str, Any]]]:
    """Join merged documents to doc_meta entries.

    Order: sha256 (then source_path) -> kb_plan entry -> ``upload_refs`` file ids -> doc_meta entries of
    the same kb sharing a file id; failing that, an exact (case-sensitive) file-name match. Several
    documents claiming one key: the one whose sha256 equals the plan entry's wins, else the first by
    source_path (counted in ``multi_match``); with no sha256 match every claimant is unmatched
    (``ambiguous_source``). Several same-named entries: ``ambiguous_filename``.
    """
    by_sha: dict[str, list[dict[str, Any]]] = {}
    by_path: dict[str, list[dict[str, Any]]] = {}
    for p in plan_docs:
        if p.get("sha256"):
            by_sha.setdefault(str(p["sha256"]), []).append(p)
        if p.get("source_path"):
            by_path.setdefault(str(p["source_path"]), []).append(p)
    claims: dict[tuple[str, str], list[tuple[dict[str, Any], str | None]]] = {}
    unmatched: list[dict[str, Any]] = []

    def unm(doc: dict[str, Any], reason: str) -> None:
        unmatched.append(
            {
                "kb": doc.get("kb"),
                "source_path": doc.get("source_path"),
                "sha256": doc.get("sha256"),
                "reason": reason,
            }
        )

    for doc in book_meta_docs:
        plans = (
            by_sha.get(str(doc.get("sha256") or ""))
            or by_path.get(str(doc.get("source_path") or ""))
            or []
        )
        found = False
        for p in plans:
            kb = p.get("kb")
            ids = _file_ids(p)
            for key, entry in (doc_meta.get(kb) or {}).items():
                if ids and ids & _file_ids(entry):
                    claims.setdefault((kb, key), []).append((doc, p.get("sha256")))
                    found = True
        if found:
            continue
        base = os.path.basename(str(doc.get("source_path") or ""))
        reason = "no_doc_meta_entry" if plans else "no_plan_entry"
        if base:
            kbs = [doc["kb"]] if doc.get("kb") in doc_meta else list(doc_meta)
            hits = [
                (kb, key)
                for kb in kbs
                for key, entry in doc_meta[kb].items()
                if base in _filenames(entry)
            ]
            if len(hits) == 1:
                claims.setdefault(hits[0], []).append((doc, None))
                continue
            if len(hits) > 1:
                reason = "ambiguous_filename"
        unm(doc, reason)

    matches = Matches()
    for k, lst in claims.items():
        if len(lst) > 1:
            exact = [d for d, sha in lst if sha and d.get("sha256") == sha]
            if not exact:  # no sha256 evidence: never pick one of several claimants
                for d, _ in lst:
                    unm(d, "ambiguous_source")
                continue
            matches.multi_match += 1
            matches[k] = sorted(exact, key=lambda d: str(d.get("source_path")))[0]
        else:
            matches[k] = lst[0][0]
    return matches, unmatched


def _dump(data: Any) -> str:
    # Stable formatting keeps repeated publications free of unrelated changes.
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _fsync_dir(path: Path) -> None:
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path: Path, text: str) -> None:
    mode = stat.S_IMODE(os.stat(path).st_mode)
    fd, tmp = tempfile.mkstemp(prefix=".doc_meta.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _backup_once(path: Path) -> None:
    bak = path.with_name(BACKUP_NAME)
    if bak.exists():
        return
    fd, tmp = tempfile.mkstemp(prefix=".doc_meta.bak.", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    try:
        shutil.copyfile(path, tmp)
        shutil.copymode(path, tmp)
        os.replace(tmp, bak)
        _fsync_dir(path.parent)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def publish(
    kb_root: str | Path, matches: dict[tuple[str, str], dict[str, Any]], *, dry_run: bool = False
) -> dict[str, Any]:
    """Write ``bib`` into the matched doc_meta entries; returns the counts.

    Other keys and entries are untouched, entries are never created, the original file is backed up
    once (``doc_meta.json.bak-book-meta``, atomically, never overwritten) and the new file replaces
    it atomically (original mode kept, fsync of file and directory). The write holds the shared
    ``.doc_meta.lock``. ``dry_run`` writes nothing. A merged record whose ``sha256`` differs from
    the source digest the entry records describes another version of the file and is skipped
    (``stale_source``). Report: matched, written, unchanged, missing_entries, missing_files,
    multi_match, stale_source (plus ``would_write`` in a dry run).
    """
    root = Path(kb_root)
    report: dict[str, Any] = {
        "matched": len(matches),
        "written": 0,
        "unchanged": 0,
        "would_write": 0,
        "missing_entries": 0,
        "missing_files": 0,
        "multi_match": int(getattr(matches, "multi_match", 0)),
        "stale_source": 0,
    }
    by_kb: dict[str, dict[str, dict[str, Any]]] = {}
    for (kb, key), doc in matches.items():
        by_kb.setdefault(kb, {})[key] = doc
    if dry_run or not root.is_dir():
        report_only = True
    else:
        report_only = False
    lock = doc_meta_lock(root) if not report_only else _null_lock()
    with lock:
        for kb, items in by_kb.items():
            path = root / kb / DOC_META_NAME
            try:
                data = json.loads(path.read_bytes().decode("utf-8"))
            except (OSError, ValueError):
                report["missing_files"] += len(items)
                continue
            changed = 0
            for key, doc in items.items():
                entry = data.get(key) if isinstance(data, dict) else None
                if not isinstance(entry, dict):
                    report["missing_entries"] += 1
                    continue
                from .doc_meta_page_count import DocMetaPageCount

                if DocMetaPageCount.digest_changed(entry, str(doc.get("sha256") or "")):
                    # The entry now describes another version of the file than
                    # this merged record (doc_meta_page_count I5): its title and
                    # length would be the wrong file's.
                    report["stale_source"] += 1
                    continue
                # A digest an older bib carried moves to the entry before the
                # rebuild replaces that bib; re-publishing never invents one.
                migrated = DocMetaPageCount.migrate_digest(entry)
                bib = build_bib(doc, entry.get("bib"))
                if entry.get("bib") == bib:
                    if migrated:
                        changed += 1
                    else:
                        report["unchanged"] += 1
                    continue
                entry["bib"] = bib
                changed += 1
            if not changed:
                continue
            if dry_run:
                report["would_write"] += changed
                continue
            _backup_once(path)
            _atomic_write(path, _dump(data))
            report["written"] += changed
    return report


@contextmanager
def _null_lock() -> Iterator[None]:
    yield
