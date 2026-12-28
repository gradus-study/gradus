"""Retrieval-bridge data conversion, formatting, and error propagation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
import inspect
import math
import re
import time
from typing import Any
from urllib.parse import quote, urlsplit

from ..host.ports import BridgeError, BridgeFatalError
from .retrieval_types import IntentSpec

DEGRADED_NOTE = "检索降级 → KB 最佳候选（未过质量门，证据弱）"
# The web fallback ran but no result passed, so the KB candidates may be stale for a
# time-sensitive question. Distinct from DEGRADED_NOTE so the writer must not pass them off as current.
WEB_UNVERIFIED_NOTE = (
    "已尝试联网检索，但没有找到可靠来源；所给材料可能已过时，时效性问题不能当作最新结论。"
    "回答须明确说明没有找到最新信息，不得把材料中出现的最新年份当作当前或最新答案"
)


_LOCAL_PICTURE = re.compile(r"!\[([^\]\n]*)\]\((?!https?://|data:)[^()\s]*\)")


class TopKPolicy:
    """The fixed bridge request size required by the endpoint contract."""

    DEFAULT = 10
    MIN = 8
    MAX = 12

    @classmethod
    def clamp(cls, n: int) -> int:
        return max(cls.MIN, min(int(n), cls.MAX))


@dataclass(frozen=True)
class BridgeSource:
    """One validated retrieval source from DeepTutor."""

    title: str
    locator_kind: str
    page: int | str | None
    section: str | None
    chunk_type: str | None
    score: float | None
    chunk_id: str
    block_ids: tuple[str, ...]
    text: str
    page_index: int | None = None
    document_key: str | None = None
    chunk_types: tuple[str, ...] = ()
    source_identity: str | None = None
    material_role: str | None = None
    url: str | None = None
    #: Opens this source for the student: names its library in a citation or an image address. It is
    #: never searched by, and a web page or a file of the conversation has none.
    library_ref: str | None = None
    #: Passages this row was merged from (a question and its answer); each of them was given with it.
    member_ids: tuple[str, ...] = ()
    # Member chunk ids of a window source (wire field ``window_of``).
    # A window has no chunk row of its own; ``dt.retrieval_figures.v4`` asks for its members instead.
    window_of: tuple[str, ...] = ()
    # Readable title and compact bibliographic record from the retrieval service.
    book_title: str = ""
    bib: dict | None = field(default=None, compare=False, hash=False)
    # No book fitted the learner's course, so this best-available source is kept
    # and marked. ``source_discipline`` names the book's main and free-text fine discipline.
    discipline_fallback: bool | None = None
    source_discipline: dict[str, str] | None = None

    @property
    def identity(self) -> tuple[str | None, str | None, str]:
        """What makes two rows the same material, across the searches of a turn.

        A web page is known by its url: two extracts of one page are not two materials. Files of one
        name in two libraries are two materials.
        """
        return self.library_ref, self.document_key, (self.url or self.chunk_id if self.is_web else self.chunk_id)

    @property
    def is_web(self) -> bool:
        return self.source_identity == "web"

    @property
    def given_ids(self) -> tuple[str, ...]:
        """The chunk ids a later search has to leave out so that this passage does not come back."""
        return self.chunk_id, *self.member_ids

    @staticmethod
    def _page_index(value: Any) -> int | None:
        if value is None or value == "" or isinstance(value, bool):
            return None
        if type(value) is int:
            return value
        try:
            text = str(value).strip()
            parsed = int(text)
        except (TypeError, ValueError):
            return None
        if re.fullmatch(r"[+-]?\d+", text):
            return parsed
        return None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> BridgeSource | None:
        """Convert a wire row, dropping rows without stable identity or text."""
        if not isinstance(row, Mapping):
            return None
        chunk_id = str(row.get("chunk_id") or "").strip()
        # A recognized page names its pictures by files that exist only where it was recognized. The
        # writer copied such an address, and the student saw an empty place.
        text = _LOCAL_PICTURE.sub(r"\1", str(row.get("text") or "")).strip()
        if not chunk_id or not text:
            return None
        page = row.get("page")
        section = row.get("section")
        section_text = str(section).strip() if section not in (None, "") else None
        if page in (None, ""):
            page = None
        locator_kind = str(row.get("locator_kind") or "").strip()
        if not locator_kind:
            locator_kind = "page" if page is not None else "section"
        title = str(
            row.get("title")
            or row.get("book")
            or row.get("book_name")
            or "未命名"
        ).strip()
        chunk_type = row.get("chunk_type")
        chunk_type_text = str(chunk_type).strip() if chunk_type else None
        raw_chunk_types = row.get("chunk_types")
        if isinstance(raw_chunk_types, str):
            raw_chunk_types = [raw_chunk_types]
        if not isinstance(raw_chunk_types, (list, tuple)):
            raw_chunk_types = ()
        chunk_types = tuple(
            dict.fromkeys(
                label
                for value in raw_chunk_types
                if (label := str(value).strip())
            )
        )
        if chunk_type_text is None and chunk_types:
            chunk_type_text = chunk_types[0]
        document_key = str(
            row.get("document_key") or row.get("source") or ""
        ).strip()
        url = str(row.get("url") or "").strip() or None
        if row.get("source_identity") != "web":
            url = None
        elif not url:
            return None
        else:
            if (
                len(url) > 2000
                or not url.lower().startswith(("http://", "https://"))
            ):
                return None
            try:
                parsed_url = urlsplit(url)
            except ValueError:
                return None
            if (
                parsed_url.username is not None
                or parsed_url.password is not None
            ):
                return None
            if not BridgeSourceFormatter._web_text(
                text, BridgeSourceFormatter._WEB_SUMMARY_LIMIT
            ):
                return None
        score = cls._score(row)
        raw_book_title = row.get("book_title")
        raw_bib = row.get("bib")
        block_ids = row.get("block_ids") or ()
        if not isinstance(block_ids, (list, tuple)):
            block_ids = ()
        raw_window = row.get("window_of") or ()
        if isinstance(raw_window, str):
            raw_window = [raw_window]
        if not isinstance(raw_window, (list, tuple)):
            raw_window = ()
        window_of = tuple(
            dict.fromkeys(
                member
                for value in raw_window
                if (member := str(value).strip())
            )
        )
        raw_discipline = row.get("source_discipline")
        source_discipline = None
        if isinstance(raw_discipline, Mapping):
            cleaned = {
                str(key): str(value).strip()
                for key, value in raw_discipline.items()
                if isinstance(key, str) and isinstance(value, str) and value.strip()
            }
            source_discipline = cleaned or None
        return cls(
            title=title or "未命名",
            locator_kind=locator_kind,
            page=page,
            section=section_text,
            chunk_type=chunk_type_text,
            score=score,
            chunk_id=chunk_id,
            block_ids=tuple(str(value) for value in block_ids),
            text=text,
            page_index=cls._page_index(row.get("page_index")),
            document_key=document_key or None,
            chunk_types=chunk_types,
            source_identity=row.get("source_identity"),
            material_role=row.get("material_role"),
            url=url,
            library_ref=str(row.get("library_ref") or "").strip() or None,
            window_of=window_of,
            member_ids=cls._member_ids(row.get("members")),
            book_title=raw_book_title.strip() if isinstance(raw_book_title, str) else "",
            bib=cls._clean_bib(raw_bib),
            discipline_fallback=(
                row["discipline_fallback"] if isinstance(row.get("discipline_fallback"), bool) else None
            ),
            source_discipline=source_discipline,
        )

    @staticmethod
    def _member_ids(members: Any) -> tuple[str, ...]:
        if not isinstance(members, (list, tuple)):
            return ()
        return tuple(dict.fromkeys(
            chunk_id for member in members if isinstance(member, Mapping)
            if (chunk_id := str(member.get("chunk_id") or "").strip())))

    _BIB_STR_KEYS = (
        "display_label", "kind", "language", "discipline", "title", "subtitle", "edition", "publisher", "publish_place",
        "isbn", "doi", "container", "container_title", "container_short", "volume", "issue", "pages", "article_number",
        "type", "number", "standard_number", "arxiv_id", "eprint", "url",
    )

    @classmethod
    def _clean_bib(cls, raw: Any) -> dict | None:
        """A bib dict keeping only known keys with sane types (others dropped); None when nothing is left."""
        if not isinstance(raw, dict):
            return None
        out: dict[str, Any] = {}
        for key in cls._BIB_STR_KEYS:
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                out[key] = value.strip()
            elif isinstance(value, (int, float)) and not isinstance(value, bool) and key in ("volume", "issue", "pages"):
                out[key] = str(value)
        for key in ("edition_num", "year"):
            value = raw.get(key)
            if isinstance(value, bool):
                continue
            if isinstance(value, int):
                out[key] = value
            elif isinstance(value, str) and re.fullmatch(r"\d{1,4}", value.strip()):
                out[key] = int(value.strip())
        authors = raw.get("authors")
        if isinstance(authors, list):
            clean = []
            for a in authors:
                if isinstance(a, str) and a.strip():
                    clean.append({"name": a.strip()})
                elif isinstance(a, dict):
                    item = {k: v.strip() for k, v in a.items() if k in ("family", "given", "name") and isinstance(v, str) and v.strip()}
                    if a.get("org") is True and "name" in item:
                        item["org"] = True
                    if item:
                        clean.append(item)
            if clean:
                out["authors"] = clean
        translators = raw.get("translators")
        if isinstance(translators, list):
            names = [t.strip() for t in translators if isinstance(t, str) and t.strip()]
            if names:
                out["translators"] = names
        if raw.get("authors_et_al") is True:
            out["authors_et_al"] = True
        return out or None

    @staticmethod
    def _score(row: Mapping[str, Any]) -> float | None:
        value = row.get("score")
        if (
            isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and 0 <= value <= 1
        ):
            return float(value)
        return None


@dataclass(frozen=True)
class BridgeFigure:
    """A picture of a page of a book that a search returned next to its passages.

    ``label`` is the number printed in the book; ``library_ref`` and ``asset_id`` address the image.
    """

    asset_id: str
    library_ref: str
    label: str = ""
    caption: str = ""
    page: int | str | None = None
    document_key: str | None = None
    source_identity: str | None = None
    book_title: str = ""
    bib: dict | None = field(default=None, compare=False, hash=False)

    @classmethod
    def from_row(cls, row: Any) -> BridgeFigure | None:
        """Convert a wire row; ``None`` for one that has no address to show it by."""
        if not isinstance(row, Mapping):
            return None

        def text(*names: str) -> str:
            return next((value.strip() for name in names
                         if isinstance(value := row.get(name), str) and value.strip()), "")

        asset_id, library_ref = text("asset_id"), text("library_ref")
        if not asset_id or not library_ref:
            return None
        page = row.get("page")
        # The search names a figure's number and document unlike the figure endpoint does.
        return cls(asset_id=asset_id, library_ref=library_ref, label=text("figure_label", "label"),
                   caption=text("caption"),
                   page=page if isinstance(page, (int, str)) and not isinstance(page, bool) else None,
                   document_key=text("document_key", "source_document_key") or None,
                   source_identity=text("source_identity") or None, book_title=text("book_title"),
                   bib=BridgeSource._clean_bib(row.get("bib")))


class BridgeSourceFormatter:
    """Render endpoint sources in the source-discipline wire format."""

    _NEWLINE = re.compile(r"[\r\n]+")
    _WEB_TITLE_LIMIT = 120
    _WEB_SUMMARY_LIMIT = 800

    @classmethod
    def _safe(cls, value: Any) -> str:
        text = cls._NEWLINE.sub(
            " ",
            str(value if value is not None else ""),
        )
        return text.replace("]", ")").replace(";", ",").strip()

    @classmethod
    def _web_text(cls, value: Any, limit: int) -> str:
        chars: list[str] = []
        for char in str(value if value is not None else ""):
            codepoint = ord(char)
            if (
                codepoint < 0x20
                or 0x7F <= codepoint <= 0x9F
                or 0x202A <= codepoint <= 0x202E
                or 0x2066 <= codepoint <= 0x2069
                or codepoint
                in {
                    0x200B,
                    0x200C,
                    0x200D,
                    0x2060,
                    0xFEFF,
                }
                or char in "\u2028\u2029"
            ):
                chars.append(" ")
            else:
                chars.append(char)
        text = " ".join("".join(chars).split())
        text = text.replace("[", "［").replace("]", "］")
        if len(text) > limit:
            text = text[:limit] + "…"
        return text

    @classmethod
    def _web_url(cls, value: Any) -> str:
        return quote(
            str(value if value is not None else ""),
            safe="/:?#@!$&'()*+,;=-._~%",
        )

    @classmethod
    def format(cls, source: BridgeSource) -> str:
        if source.is_web:
            url = cls._web_url(source.url)
            title = cls._web_text(
                source.title, cls._WEB_TITLE_LIMIT
            ) or "未命名"
            summary = cls._web_text(
                source.text, cls._WEB_SUMMARY_LIMIT
            )
            return f"[来源: web|{url}] {title} — {summary}"
        title = cls._safe(source.title) or "未命名"
        if source.locator_kind == "section" and source.section:
            locator = f"§{cls._safe(source.section)}"
        elif source.page not in (None, ""):
            locator = f"p.{cls._safe(source.page)}"
        elif source.section:
            locator = f"§{cls._safe(source.section)}"
        else:
            locator = "§未判"
        chunk_type = cls._safe(source.chunk_type) or "未判"
        score = "-" if source.score is None else f"{source.score:.2f}"
        return (
            f"[来源: {title}, {locator}; {chunk_type}; {score}; "
            f"{cls._safe(source.chunk_id)}] {source.text}"
        )


@dataclass
class BridgeOutcome:
    """Normalized result consumed by the teaching pipeline."""

    sources: list[str] = field(default_factory=list)
    items: list[BridgeSource] = field(default_factory=list)
    note: str = ""
    error_code: str | None = None
    warnings: list[str] = field(default_factory=list)
    requested_top_k: int = TopKPolicy.DEFAULT
    returned_count: int = 0
    dropped_count: int = 0
    fallback_final: str = "none"
    outcome: str | None = None
    reason_code: str | None = None
    notes: list[str] = field(default_factory=list)
    request_outcomes: list[tuple[str, str]] = field(default_factory=list)
    unavailable: bool = False
    figures: list[BridgeFigure] = field(default_factory=list)

    @property
    def no_more(self) -> bool:
        """All that matched had been given before, so asking for this kind again brings nothing."""
        return not self.items and self.reason_code == "no_more_sources"


#: What the planner reads when a search looked at no file of the conversation, and why where that is known.
ALL_GIVEN_WHOLE = "The files sent in this conversation are not searched: each is short enough to be given to you whole."
NO_FILE_SEARCHED = "None of the files sent in this conversation was searched."
SHARED_MATERIALS_UNREADABLE = (
    "Shared materials could not be read right now; the student's own materials were still searched."
)

#: Notes that change what a planner may conclude from a search, and the sentence it reads for each.
#: One sentence stands for one limit, so it has to stay true when searches are merged. Every other
#: note is a diagnostic and is not passed on.
_SEARCH_LIMITS = tuple((re.compile(pattern), text) for pattern, text in (
    (r"部分检索不可用:",
     "Part of the search did not finish; there may still be a match."),
    (r"Student files: none in this conversation is long enough to be searched\.",
     ALL_GIVEN_WHOLE),
    (r"Student files searched: no matching passage\.",
     "The student's files were searched; no passage matched."),
    (r"Student files partly searched:",
     "Only part of the student's files was searched; the rest may still hold a match."),
    (r"Student files not read yet: (\d{1,4})\.",
     "Files of the student not searched, because they are still being read: {}."),
    (r"Student files unreadable: (\d{1,4})\.",
     "Files of the student that could not be read, so they were not searched: {}."),
    (r"Student files with pages that could not be read: (\d{1,5}) pages\.",
     "Pages of the student's long files that could not be read, so they were not searched: {}."),
    (r"Student files left out: (\d{1,5}) matching passages\.",
     "Passages of the student's files that matched but are not in this result: {}."),
    (r"Student files in another language searched by shared words only: (\d{1,5}) passages\.",
     "Passages of the student's files in another language than this request, so only names, symbols "
     "and numbers could match them: {}. Ask again with the key terms in their language."),
    (r"Student's own materials in another language searched by shared words only: (\d{1,6}) passages\.",
     "Passages of the student's own material in another language than this request, so only names, symbols "
     "and numbers could match them: {}. Ask again with the key terms in their language."),
    (r"Student's own materials (?:not searched yet|in a format that cannot be searched): \d+ files?\.",
     "Some of the student's own material has not been read in, so it was not searched."),
    (r"Student's own materials not searched: \d+ libraries (?:without a clear owner|over the limit of \d+)\.",
     "Some of the student's own material was not searched, and asking again this turn will not reach it."),
    (r"Textbook routing completed without a selected knowledge base\.",
     "No reference books were searched."),
    (r"shared_libraries_unreadable",
     SHARED_MATERIALS_UNREADABLE),
    # A web search that ran and found nothing usable is an ordinary miss, not a limit.
    (r"Web supplement failed: (?:deadline|web_search_failed|judge_unavailable|engines_degraded);",
     "A web search did not finish."),
))


#: Notes after which searching again brings nothing new: all was searched, or the rest cannot be
#: searched during this turn. Every other limit means a match may still turn up.
_COMPLETE_SEARCH = re.compile(
    r"Student files: none in this conversation is long enough to be searched\."
    r"|Student files searched: no matching passage\."
    r"|Student's own materials (?:not searched|in a format)")


def search_incomplete(notes: Any) -> bool:
    """Whether a limit of the search leaves room for a match that it did not return."""
    return any(pattern.match(str(note)) and not _COMPLETE_SEARCH.match(str(note))
               for note in notes or () for pattern, _text in _SEARCH_LIMITS)


def search_limits(notes: Any) -> list[str]:
    """What the search could not look at, or looked at in vain, in fixed words for the planner."""
    found: dict[str, str] = {}
    for note in notes or ():
        for pattern, text in _SEARCH_LIMITS:
            match = pattern.match(str(note))
            if match:
                found.setdefault(text, text.format(*match.groups()))
    if ALL_GIVEN_WHOLE in found and any(re.match(r"Student files (?:not read yet|unreadable):", str(note))
                                        for note in notes):
        # A file that was not read was not given either.
        found[ALL_GIVEN_WHOLE] = NO_FILE_SEARCHED
    if SHARED_MATERIALS_UNREADABLE in found:
        found.pop("No reference books were searched.", None)
    return list(found.values())


class BridgeRetrievalFlow:
    """Issue one intent-aware search and expose explicit failures."""

    #: Goes into the retrieval note of the turn record when a search kept no source.
    NO_ALIGNED_SOURCE_NOTE = "教材里没有找到对口的来源"

    def __init__(
        self,
        port: Any,
        top_k_policy: type[TopKPolicy] | TopKPolicy,
        emit: Callable[[str], Awaitable[None]],
        log: Callable[..., Any],
        *,
        deadline: float | None = None,
    ) -> None:
        self._port = port
        self._top_k_policy = top_k_policy
        self._emit = emit
        self._log = log
        self.last_outcome: BridgeOutcome | None = None
        # Formatted source string -> its BridgeSource, for every
        # successful search of this turn.  Source numbering
        # takes plain strings; this lets it attach chunk ids to the bundle.
        self.items_by_source: dict[str, BridgeSource] = {}
        self.deadline = deadline
        self.discipline_scope: tuple[Any, ...] = ()
        self.discipline_scope_reason = "no_runner_up"
        self.default_discipline: Any = None
        self.used_disciplines: list[str] = []

    def _port_takes(self, name: str) -> bool:
        """Whether the port's ``search`` accepts ``name`` (older hosts and test doubles do not)."""
        try:
            params = inspect.signature(self._port.search).parameters.values()
        except (TypeError, ValueError):
            return False
        return any(p.name == name or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)

    async def _search(self, **kwargs: Any) -> Mapping[str, Any]:
        scope = kwargs.get("scope") or {}
        books = scope.get("document_keys") or scope.get("prefer_document_keys")
        # What the student sent is searched as it is, whatever subject it belongs to.
        candidates = (self.discipline_scope if kwargs.get("material_kind") == "reference"
                      and not books and self._port_takes("discipline") else ())
        if len(candidates) < 2:
            return await self._search_one(**kwargs)
        results = await asyncio.gather(*(
            self._search_one(**{**kwargs, "discipline": candidate})
            for candidate in candidates
        ), return_exceptions=True)
        responses = []
        for result in results:
            if isinstance(result, (asyncio.CancelledError, BridgeFatalError)):
                raise result
            if isinstance(result, Exception):
                code = self._bridge_error_code(result)
                if code is None:
                    self._log("warning", "bridge_unexpected_error", error=type(result).__name__)
                    code = "bridge_protocol"
                responses.append({
                    "sources": [], "outcome": "unavailable", "reason_code": code, "notes": [],
                })
            else:
                responses.append(result)
        # The wire score range is not a cross-request calibration guarantee.
        # Consume each ranked stream alternately; a duplicate contributes no row.
        streams = [iter(r.get("sources", []) if r.get("outcome") != "unavailable" else [])
                   for r in responses]
        rows = []
        seen = set()
        limit = kwargs["top_k"]
        while streams and len(rows) < limit:
            remaining = []
            for stream in streams:
                for row in stream:
                    item = BridgeSource.from_row(row) if isinstance(row, Mapping) else None
                    if item is None:
                        continue
                    key = item.identity
                    if key in seen:
                        remaining.append(stream)
                        break
                    seen.add(key)
                    rows.append(row)
                    remaining.append(stream)
                    break
                if len(rows) == limit:
                    break
            streams = remaining
        material = [r for r in responses if r.get("sources") and r.get("outcome") != "unavailable"]
        # As with multiple retrieval requests, an outage explains an empty
        # aggregate whenever any search could not complete.
        unavailable = [r for r in responses if r.get("outcome") == "unavailable"]
        lead = max(
            material or unavailable or responses,
            # One discipline without a match does not hide that the other has nothing left.
            key=lambda r: (r.get("outcome") == "results", r.get("outcome") == "weak",
                           r.get("reason_code") == "no_more_sources"),
        )
        notes = list(dict.fromkeys(n for r in responses for n in r.get("notes", [])))
        for response in responses:
            if rows and response is not lead:
                status = response.get("outcome")
                if status == "unavailable":
                    notes.append("部分检索不可用:" + str(response.get("reason_code") or "unknown"))
                elif status in {"weak", "no_results"}:
                    notes.append(f"部分检索{status}:{response.get('reason_code') or 'unknown'}")
        figures = [figure for r in responses for figure in r.get("figures") or ()]
        return {**lead, "sources": rows, "notes": notes, "requested_top_k": limit,
                "returned_count": len(rows), "figures": figures}

    async def _search_one(self, **kwargs: Any) -> Mapping[str, Any]:
        # An explicitly supplied deadline belongs to the whole turn. Without one, bound
        # retries for this request only so a later search gets a fresh budget.
        request_deadline = time.monotonic() + float(
            getattr(getattr(self._port, "settings", None), "timeout_seconds", 150.0)
        )
        attempts = 0
        response: Mapping[str, Any] = {}
        error_code = "bridge_error"
        try:
            while True:
                deadline = self.deadline if self.deadline is not None else request_deadline
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if response.get("outcome") == "unavailable":
                        return response
                    raise BridgeError("bridge_timeout")
                try:
                    attempts += 1
                    discipline = (kwargs.get("discipline", self.default_discipline)
                                  if kwargs.get("material_kind") == "reference" else None)
                    wire = getattr(discipline, "to_wire", lambda: discipline)()
                    main = wire.get("main") if isinstance(wire, Mapping) else None
                    if main and main not in self.used_disciplines:
                        self.used_disciplines.append(main)
                    response = await asyncio.wait_for(self._port.search(**kwargs), remaining)
                except TimeoutError:
                    raise BridgeError("bridge_timeout") from None
                if (
                    attempts == 1 and response.get("outcome") == "unavailable"
                    and response.get("reason_code") in {
                        "search_timeout", "search_failed", "dependency_unavailable",
                    }
                    and time.monotonic() < (
                        self.deadline if self.deadline is not None else request_deadline
                    )
                ):
                    continue
                if "scope" in kwargs:
                    self._log("info", "bridge_scope", scope_applied=response.get("scope_applied"))
                return response
        except BridgeError as exc:
            error_code = exc.code
            if (
                not isinstance(exc, BridgeFatalError) and attempts > 1
                and response.get("outcome") == "unavailable"
            ):
                # A failed retry cannot turn the observed KB outage into a completed empty search.
                return response
            if isinstance(exc, BridgeFatalError):
                # Do not let the first unavailable response hide the fatal retry error in the log.
                response = {}
            raise
        finally:
            self._log(
                "info", "retrieval_search_outcome", outcome=response.get("outcome", "transport_error"),
                reason_code=response.get("reason_code", error_code), retried=attempts > 1,
            )

    def item_for(self, source: str) -> BridgeSource | None:
        """Return the BridgeSource behind one formatted source string."""
        return self.items_by_source.get(source)

    @staticmethod
    def _bridge_error_code(exc: Exception) -> str | None:
        if not isinstance(exc, BridgeError):
            return None
        code = getattr(exc, "code", None)
        return code if isinstance(code, str) and code else None

    async def retrieve(
        self, *, query: str, types: list[str] | None = None
    ) -> BridgeOutcome:
        spec = IntentSpec(self.REQUEST_FORMING_INTENT_ID, tuple(types or ()), "")
        warnings = []
        try:
            response = await self._search(
                query=str(query or "")[:800],
                material_kind="reference",
                intent={
                    "intent_id": spec.intent_id,
                    "intent_text": spec.intent_text,
                    "required_types": list(spec.required_types),
                },
                top_k=self._top_k_policy.DEFAULT,
            )
        except BridgeFatalError:
            # Contract incompatibility: no "KB 无命中" degradation; the turn ends with error(code).
            raise
        except Exception as exc:  # noqa: BLE001
            code = self._bridge_error_code(exc)
            if code is not None:
                outcome = await self._failure(code, spec, warnings)
                self.last_outcome = outcome
                return outcome
            self._log(
                "warning",
                "bridge_unexpected_error",
                error=type(exc).__name__,
            )
            outcome = await self._failure("bridge_protocol", spec, warnings)
            self.last_outcome = outcome
            return outcome
        outcome = await self._success(response, spec, warnings)
        self.last_outcome = outcome
        return outcome

    #: The wire's intent id of every search a turn asks for. The app only checks ``[a-z0-9_]+``,
    #: <= 64 characters.
    REQUEST_FORMING_INTENT_ID = "request_forming"

    async def retrieve_requests(
        self, requests: Sequence[Any], *, given_ids: Sequence[str] = (),
        given_assets: Sequence[str] = ()
    ) -> BridgeOutcome:
        """One ``dt.retrieval_search.v5`` search per formed request, in parallel, merged by ``chunk_id``.

        ``requests`` are ``RetrievalRequest``-shaped (``content`` and ``criteria``): ``content`` is the
        query, ``content_types`` become ``intent.required_types``, and the optional wire fields are
        mapped without a contract change: ``discipline`` -> ``discipline``; ``preferred_books`` ->
        ``prefer_document_keys``; ``restricted_books`` -> also ``prefer_document_keys`` (never a hard scope yet; course ``books`` are
        document keys, the same id space the app filters on). A field the port does not accept is not sent.
        A request for what the student sent (``material_kind``) carries no criteria: they describe
        references only.
        ``given_ids`` are the chunk ids of what the turn already has; they are left out of the answer.
        ``given_assets`` are the figures it already has, left out in the same way; only a search for
        a reference returns any.
        No requests means no search and an empty outcome.
        A contract-incompatibility error propagates; any other failure of one search is
        recorded in the note and the others still count; only when every search fails is the
        outcome a failure. Same order in, same order out (first request's items first).
        """
        held: dict[str, Any] = {}
        if given_ids:
            held["exclude_chunk_ids"] = tuple(dict.fromkeys(given_ids))
        pairs = [(str(r.content or "")[:800],
                  tuple(dict.fromkeys(r.criteria.content_types)) if r.material_kind == "reference" else (),
                  {"material_kind": r.material_kind, **self._wire_extras(r), **held,
                   **({"exclude_asset_ids": tuple(given_assets)}
                      if given_assets and r.material_kind == "reference" else {})})
                 for r in requests]
        if not pairs:
            # No search ran, so there is no failure to note.
            return BridgeOutcome(note="本轮不需要检索", fallback_final="none")

        async def one(query: str, types: tuple[str, ...], extras: dict[str, Any]) -> Mapping[str, Any]:
            return await self._search(
                query=query,
                intent={
                    "intent_id": self.REQUEST_FORMING_INTENT_ID,
                    "intent_text": "",
                    "required_types": list(types),
                },
                top_k=self._top_k_policy.DEFAULT,
                **extras,
            )

        results = await asyncio.gather(*(one(q, t, x) for q, t, x in pairs), return_exceptions=True)
        for result in results:
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, BridgeFatalError):
                raise result
        outcomes: list[BridgeOutcome] = []
        failures: list[BridgeOutcome] = []
        for (_, types, _x), result in zip(pairs, results):
            one_spec = IntentSpec(self.REQUEST_FORMING_INTENT_ID, types, "")
            if isinstance(result, BaseException):
                code = self._bridge_error_code(result) if isinstance(result, Exception) else None
                if code is None:
                    self._log("warning", "bridge_unexpected_error", error=type(result).__name__)
                    code = "bridge_protocol"
                failures.append(await self._failure(code, one_spec, []))
            else:
                outcomes.append(await self._success(result, one_spec, []))
        if not outcomes:
            self.last_outcome = failures[0]
            return self.last_outcome
        self.last_outcome = self._merge_outcomes(outcomes, failures)
        return self.last_outcome

    def _wire_extras(self, request: Any) -> dict[str, Any]:
        """The optional per-request wire fields the port accepts (see :meth:`retrieve_requests`)."""
        extras: dict[str, Any] = {}
        if request.material_kind != "reference":
            return extras
        criteria = request.criteria
        if criteria.discipline is not None and self._port_takes("discipline"):
            extras["discipline"] = criteria.discipline
        if self._port_takes("scope"):
            # Book preferences weight retrieval; they do not impose an answer filter.
            prefer = list(dict.fromkeys([*criteria.restricted_books, *criteria.preferred_books]))[:50]
            if prefer:
                extras["scope"] = {"prefer_document_keys": prefer}
        return extras

    def _merge_outcomes(
        self, outcomes: list[BridgeOutcome], failures: list[BridgeOutcome]
    ) -> BridgeOutcome:
        if len(outcomes) == 1 and not failures:
            return outcomes[0]
        all_outcomes = [*outcomes, *failures]
        seen: set[tuple[str | None, str | None, str]] = set()
        items: list[BridgeSource] = []
        sources: list[str] = []
        for outcome in outcomes:
            for item, source in zip(outcome.items, outcome.sources):
                key = item.identity
                if key in seen:
                    continue
                seen.add(key)
                items.append(item)
                sources.append(source)
        warnings: list[str] = []
        for outcome in outcomes:
            warnings.extend(w for w in outcome.warnings if w not in warnings)
        notes: list[str] = []
        for outcome in outcomes:
            if outcome.note and outcome.note not in notes:
                notes.append(outcome.note)
        for failed in failures:
            notes.append(f"部分检索失败 retrieval_error:{failed.error_code}")
        with_items = [o for o in all_outcomes if o.items]
        if with_items:
            # All merged metadata comes from the same best material-bearing outcome.
            lead = max(
                with_items,
                key=lambda o: (
                    o.outcome == "results",
                    o.outcome == "weak",
                    str(o.reason_code or ""),
                    str(o.fallback_final or ""),
                ),
            )
        else:
            # A completed empty search remains a no-aligned-source result. If any
            # request was unavailable, that outage is the aggregate explanation.
            unavailable = [o for o in all_outcomes if o.unavailable]
            lead = max(
                unavailable or all_outcomes,
                key=lambda o: (
                    o.outcome == "weak",
                    o.no_more,
                    str(o.reason_code or ""),
                    str(o.error_code or ""),
                ),
            )
        if items:
            for outcome in outcomes:
                if (
                    outcome is not lead
                    and outcome.outcome in {"weak", "no_results"}
                    and outcome.reason_code
                ):
                    notes.append(f"部分检索{outcome.outcome}:{outcome.reason_code}")
        aggregate_unavailable = not items and any(o.unavailable for o in all_outcomes)
        return BridgeOutcome(
            sources=sources, items=items, note=" | ".join(notes),
            error_code=lead.error_code if aggregate_unavailable else None,
            warnings=warnings,
            requested_top_k=lead.requested_top_k,
            returned_count=sum(o.returned_count for o in all_outcomes),
            dropped_count=sum(o.dropped_count for o in all_outcomes),
            fallback_final=lead.fallback_final,
            outcome=lead.outcome,
            reason_code=lead.reason_code,
            notes=list(dict.fromkeys(n for o in all_outcomes for n in o.notes)),
            request_outcomes=[r for o in all_outcomes for r in o.request_outcomes],
            unavailable=aggregate_unavailable,
            figures=_distinct_figures(f for o in outcomes for f in o.figures),
        )

    @staticmethod
    def _append_note(note: str, addition: str) -> str:
        return " | ".join(part for part in (note, addition) if part)

    async def _failure(
        self, code: str, spec: IntentSpec, warnings: list[str]
    ) -> BridgeOutcome:
        self._log("warning", "retrieval_bridge_failed", error_code=code, where="first", sources=0)
        await self._emit(f"retrieval_error:{code}")
        return BridgeOutcome(
            note=(
                f"检索桥接失败 retrieval_error:{code} → KB 无命中 "
                "→ 凭自身知识讲解并注明"
            ),
            error_code=code,
            warnings=list(warnings),
            returned_count=0,
            fallback_final="none",
            outcome="unavailable",
            reason_code=code,
            request_outcomes=[("unavailable", code)],
            unavailable=True,
        )

    async def _success(
        self,
        response: Mapping[str, Any],
        spec: IntentSpec,
        warnings: list[str],
    ) -> BridgeOutcome:
        outcome = response["outcome"]
        reason_code = response["reason_code"]
        notes = list(response["notes"])

        rows = [] if outcome == "unavailable" else response.get("sources")
        rows = rows if isinstance(rows, list) else []
        items: list[BridgeSource] = []
        for row in rows:
            source = BridgeSource.from_row(row) if isinstance(row, Mapping) else None
            if source is not None:
                items.append(source)
        sources = [BridgeSourceFormatter.format(item) for item in items]
        for item, source in zip(items, sources, strict=True):
            self.items_by_source.setdefault(source, item)
        fallback_final = ("kb_degraded" if outcome == "weak" and items
                          else self._source_origin(items))
        web_unverified = any(n.startswith("Web supplement failed:") for n in notes)
        requested_top_k = self._int_or_default(
            response.get("requested_top_k"), self._top_k_policy.DEFAULT
        )
        returned_count = self._int_or_default(
            response.get("returned_count"), len(rows)
        )
        note = self._note(
            len(items), spec, requested_top_k, warnings
        )
        if not sources and outcome != "unavailable":
            note = self._append_note(note, self.NO_ALIGNED_SOURCE_NOTE)
        if fallback_final == "web":
            note = self._append_note(note, "④ 检索回退 → 网络")
        elif fallback_final == "none" and outcome != "unavailable":
            note = self._append_note(
                note, "KB 无命中 → 网络无合格来源 → 凭自身知识讲解并注明"
            )
        elif fallback_final == "kb_degraded" and items:
            note = self._append_note(
                note, DEGRADED_NOTE
            )
            if web_unverified:
                note = self._append_note(note, WEB_UNVERIFIED_NOTE)
        elif not items and outcome != "unavailable":
            note += " → KB 无命中 → 凭自身知识讲解并注明"
        return BridgeOutcome(
            sources=sources,
            items=items,
            note=note,
            warnings=warnings,
            requested_top_k=requested_top_k,
            returned_count=returned_count,
            dropped_count=max(0, len(rows) - len(items)),
            fallback_final=fallback_final,
            outcome=outcome, reason_code=reason_code, notes=notes,
            request_outcomes=[(outcome, reason_code)],
            unavailable=outcome == "unavailable",
            error_code=reason_code if outcome == "unavailable" else None,
            figures=[] if outcome == "unavailable" else _distinct_figures(
                BridgeFigure.from_row(row) for row in response.get("figures") or ()),
        )

    @staticmethod
    def _source_origin(
        items: list[BridgeSource],
    ) -> str:
        if any(item.is_web for item in items):
            return "web"
        return "kb" if items else "none"

    @staticmethod
    def _int_or_default(value: Any, default: int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _note(
        count: int,
        spec: IntentSpec,
        requested_top_k: int,
        warnings: list[str],
    ) -> str:
        types = ",".join(spec.required_types) or "不限"
        parts = [
            f"桥接检索 {count} 段",
            f"intent={spec.intent_id}",
            f"types={types}",
            f"requested_top_k={requested_top_k}",
        ]
        if warnings:
            parts.append("warnings=" + ",".join(warnings))
        return " | ".join(parts)


def _distinct_figures(figures: Iterable[BridgeFigure | None]) -> list[BridgeFigure]:
    """One entry per image, the first one; rows without an address are left out."""
    found: dict[str, BridgeFigure] = {}
    for figure in figures:
        if figure is not None:
            found.setdefault(figure.asset_id, figure)
    return list(found.values())


def record_search_state(contract: Any, outcome: "BridgeOutcome") -> None:
    """Keep for the planner what the search could not look at, whether it has anything more, and its figures."""
    if not isinstance(contract, dict):
        return
    limits = search_limits(getattr(outcome, "notes", None))
    if limits:
        contract["_retrieval_limits"] = limits
    else:
        contract.pop("_retrieval_limits", None)
    if getattr(outcome, "no_more", False) is True:
        contract["_no_more_sources"] = (
            "so_far" if search_incomplete(getattr(outcome, "notes", None)) else "for_the_turn")
    else:
        contract.pop("_no_more_sources", None)
    contract["_retrieval_figures"] = tuple(getattr(outcome, "figures", None) or ())


__all__ = [
    "DEGRADED_NOTE",
    "WEB_UNVERIFIED_NOTE",
    "BridgeFigure",
    "BridgeOutcome",
    "BridgeRetrievalFlow",
    "BridgeSource",
    "BridgeSourceFormatter",
    "TopKPolicy",
]
