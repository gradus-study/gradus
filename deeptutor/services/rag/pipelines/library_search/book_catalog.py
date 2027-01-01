"""Book section catalogs and persisted reader tables of contents."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Any
import unicodedata

from deeptutor.services.file_io import atomic_write_json
from deeptutor.services.rag.doc_weights import doc_multipliers
from deeptutor.services.rag.kb_paths import resolve_kb_dir
from deeptutor.services.rag.library_search_readers import (
    read_document_inventory,
    read_document_passages,
)
from deeptutor.services.rag.pipelines.library_search.parse_signatures import (
    read_parse_signatures,
)
from deeptutor.services.rag.source_pages import parse_artifacts_dir
from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry

logger = logging.getLogger(__name__)

# Heuristic version of the catalog rules (TOC detection, chapter heads).
# Bump it whenever those heuristics change so cached catalogs are rebuilt.
_CATALOG_RULE_VERSION = 18
_CATALOG_VERSION = 3
_CATALOG_FILENAME = "p1b11d_tree_catalog.json"
# A reader's complete table of contents is one file per document, named by a
# hash of the document key so a key is never joined to a path.
_DOCUMENT_CATALOG_VERSION = 2
_DOCUMENT_CATALOG_PREFIX = "p1b11d_document_catalog_"
_MAX_SECTIONS = 80
# A reader's table of contents may need thousands of entries; this is only a
# last-resort bound on a malformed/exploding catalog, not a sampling cap.
_MAX_DOCUMENT_SECTIONS = 2000
_MAX_TOC_RUN = 40
_TOC_START_WINDOW = 40
_CHAPTER_HEAD_BLOCKS = 3
_CHAPTER_HEADING_BLOCKS = 6
# A chapter name printed under a bare ``CHAPTER`` / ``第X章`` marker. Section
# titles are rejected separately, so the bound only keeps prose out.
_CHAPTER_NAME_MAX_CHARS = 80
_CHAPTER_DUPLICATE_MIN_PAGE_GAP = 20
# Running headers read as chapter openers show up as one chapter per
# consecutive page in a long book. Short handouts legitimately open a
# chapter on every page, so the gate only applies past this length.
_ONE_CHAPTER_PER_PAGE_MIN_PAGES = 60
# Words a scan that dropped spaces can safely be split at. Only the tail of a
# run is matched, and a token that is itself a known word is never cut, so
# ordinary titles pass through unchanged. The list is deliberately small and
# made of distinctive words: there is no dictionary to arbitrate an ambiguous
# run, and a wrong split is worse than a glued one.
_TITLE_GLUE_WORDS = frozenset(
    {
        "access",
        "adaptation",
        "allocation",
        "analysis",
        "antenna",
        "antennas",
        "application",
        "applications",
        "architecture",
        "automation",
        "autoconfiguration",
        "backhaul",
        "beam",
        "broadcast",
        "cap",
        "call",
        "channel",
        "channels",
        "charging",
        "characteristics",
        "coexistence",
        "communication",
        "communications",
        "concepts",
        "configuration",
        "connectivity",
        "containers",
        "control",
        "core",
        "data",
        "datalink",
        "decoding",
        "deployment",
        "detection",
        "device",
        "devices",
        "diversity",
        "driven",
        "elementary",
        "encoding",
        "equalization",
        "estimation",
        "evaluation",
        "evolution",
        "example",
        "extension",
        "extensions",
        "feedback",
        "first",
        "flows",
        "framework",
        "further",
        "function",
        "functions",
        "fundamentals",
        "handling",
        "implementation",
        "inetd",
        "industries",
        "information",
        "integration",
        "interference",
        "interface",
        "interfaces",
        "interworking",
        "interoperability",
        "introduction",
        "layer",
        "layers",
        "key",
        "management",
        "measurement",
        "measurements",
        "microservices",
        "mobility",
        "model",
        "models",
        "modulation",
        "monitoring",
        "multicast",
        "network",
        "networks",
        "new",
        "operation",
        "operations",
        "options",
        "optimization",
        "outlook",
        "overview",
        "packet",
        "packets",
        "performance",
        "positioning",
        "poll",
        "power",
        "principles",
        "procedures",
        "processing",
        "protocol",
        "protocols",
        "radio",
        "reception",
        "redcap",
        "requirements",
        "resource",
        "resources",
        "retransmission",
        "scheduling",
        "scenarios",
        "search",
        "select",
        "selected",
        "security",
        "service",
        "services",
        "server",
        "session",
        "sessions",
        "signaling",
        "slicing",
        "small",
        "spectrum",
        "standardization",
        "step",
        "structure",
        "super",
        "support",
        "synchronization",
        "system",
        "systems",
        "technologies",
        "technology",
        "terminal",
        "terminals",
        "timing",
        "toward",
        "transport",
        "transmission",
        "uplink",
        "unlicensed",
        "vertical",
        "virtualization",
        "waveform",
        "waveforms",
    }
)
# Connectors may only be peeled when the remaining prefix ends in one of the
# words above; that keeps ``thousand`` / ``command`` in one piece.
_TITLE_GLUE_CONNECTORS = frozenset({"and", "for", "in", "of", "on", "the", "to"})
# Stems that look like a left-hand word only because they sit before a
# catalog word. ``Infra`` + ``structure`` is one word, not two, and so are
# ``Tele`` + ``communication`` and ``Multi`` + ``processing``.
_TITLE_GLUE_BARE_PREFIXES = frozenset(
    {"infra", "tele", "super", "micro", "sub", "inter", "multi", "non"}
)
# Longest first, so ``retransmission`` is tried before ``transmission``.
_TITLE_GLUE_SUFFIXES = tuple(
    sorted(_TITLE_GLUE_WORDS | _TITLE_GLUE_CONNECTORS, key=len, reverse=True)
)
# A wrapped display title continues only after a dangling connector or
# punctuation, or when the next block is itself a short title fragment.
_TITLE_CONNECTOR_TAIL = re.compile(r"(?:\b(?:and|of|the|for|to|with|in|on)|[,:&—-]|[与和及])\s*$")
_TITLE_SENTENCE_END = re.compile(r"[.!?;。！？；]\s*$")


@dataclass(frozen=True, slots=True)
class TreeSection:
    title: str
    start_page: int
    end_page: int
    locator_kind: str = "page"
    level: int = 2


@dataclass(frozen=True, slots=True)
class TreeDocument:
    document_key: str
    source_digest: str
    file_name: str
    min_page: int
    max_page: int
    sections: tuple[TreeSection, ...]
    parse_state: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class DocumentSectionCatalog:
    """Every catalog section of one document, and whether it was cut short.

    ``truncated`` is true when the uncapped page map was unavailable and the
    capped tree catalog stood in for it, or when the hard entry bound clipped
    the list.
    """

    document: TreeDocument
    sections: tuple[dict[str, Any], ...]
    truncated: bool = False


class TreeCatalogBuilder:
    """Build and cache a heading/section catalog without touching the index."""

    # The reader waits for the uncapped catalog in the request path; it has no deadline
    # of its own, so it keeps the same order of magnitude as one request.
    # The web client's deadline is ``ReaderBookCatalogApi.REQUEST_TIMEOUT_MS``
    # in web/lib/reader/existing-api.ts; it must stay above this bound.
    BUILD_TIMEOUT_SECONDS = 60.0
    # Reading ``source_pages.json`` is best effort; a slow disk must not fail an
    # otherwise complete catalog response.
    PAGE_COUNT_TIMEOUT_SECONDS = 5.0

    # The rich per-document structure (headings, TOC pages, chapter heads) by
    # ``(digest, path, size, mtime_ns)`` so a rewritten parse cache is re-read.
    _heading_cache: dict[tuple[str, str, int, int], dict[str, Any]] = {}
    _STRUCTURAL = (
        re.compile(r"^第[一二三四五六七八九十百零〇\d]+[章节](?![0-9A-Za-z])"),
        re.compile(r"^chapter\s+\d+\b", re.IGNORECASE),
        re.compile(r"^§\s*\d+"),
        re.compile(r"^\d+\.\d+\b"),
        re.compile(r"^\d+[A-Z]\b"),
    )
    _CHAPTER_MARKER = re.compile(r"^第[一二三四五六七八九十百零〇两\d]+章(?![0-9A-Za-z])")
    _CHAPTER_EN_MARKER = re.compile(r"^chapter\s+\d+(?![0-9])", re.IGNORECASE)
    # A text-block title with sentence punctuation anywhere in the name part
    # is prose that merely starts with a chapter marker. A colon right after
    # the marker is stripped first, so ``CHAPTER 1: Introduction`` stays.
    _TITLE_BODY_PUNCT = re.compile(r"[，。；：！？,.!?;:]")
    # Marker followed by one of these reads as a sentence continuation
    # (``第3章介绍了…`` / ``第3章 中…``), not as a title.
    _TITLE_VERB_PREFIXES = (
        "介绍",
        "讨论",
        "给出",
        "说明",
        "阐述",
        "中",
        "里",
        "的",
    )
    _SECTION_MARKER = re.compile(r"^第[一二三四五六七八九十百零〇两\d]+节(?![0-9A-Za-z])")
    _SECTION_EN_MARKER = re.compile(r"^section\s+\d+", re.IGNORECASE)
    # The printed number of a chapter/section title, in either script. Used to
    # compare titles independent of the number: ``Chapter 2 Alpha`` and
    # ``第二章 Alpha`` are the same repeated heading, not two distinct ones.
    _CHAPTER_NUMBER_PREFIX = re.compile(
        r"^(?:"
        r"(?:chapter|chap\.?|part|section)\s+(?:\d{1,3}|[IVXLCDM]{1,7})\b"
        r"|第\s*[一二三四五六七八九十百零〇两\d]+\s*[章节]"
        r")\s*[•·:：–—\-]?\s*",
        re.IGNORECASE,
    )
    # One TOC title line: ``目录`` / ``目錄`` / ``Contents`` / ``Table of
    # Contents`` / ``Brief Contents`` / ``Contents at a Glance``, optionally
    # with a printed page number on either side (``vi Contents``).
    _TOC_LINE = re.compile(
        r"^(?:(?:brief|detailed|table\s+of)\s+)?contents$"
        r"|^contents\s+at\s+a\s+glance$"
        r"|^目\s*[录錄]$"
        r"|^(?:目\s*[录錄]|table\s+of\s+contents|contents)"
        r"(?:[\s:：|·、,，\-]*(?:目\s*[录錄]|contents))?$"
        r"|^list\s+of\s+(?:figures|tables|illustrations|plates)$",
        re.IGNORECASE,
    )
    # Leading/trailing printed page folio around a TOC title. Roman numerals
    # are common in front matter; a bare digit is a page too.
    _TOC_TITLE_FOLIO = re.compile(
        r"^[ivxlcdm\d]{1,7}\s+|[\s.·:：-]+[ivxlcdm\d]{1,7}$",
        re.IGNORECASE,
    )
    _TOC_LEADER = re.compile(r"(?:\.{3,}|…{2,}|·{3,}|_{3,})\s*\d{1,4}\s*$")
    _TRAILING_PAGE = re.compile(r"\d{1,4}\s*$")
    # A roman folio only counts after whitespace or leader dots: a word made
    # entirely of roman letters (``Mix``, ``Civil``) is not a page number.
    _TOC_ROMAN_PAGE = re.compile(
        r"(?:\.{2,}|…{2,}|·{2,}|_{2,}|[ \t])([ivxlcdm]{1,15})\s*$",
        re.IGNORECASE,
    )
    # Canonical roman numerals up to 3999; a mixed-case or misspelled run
    # (``Mix``, ``Dim``, ``iix``) never is one.
    _ROMAN_NUMERAL = re.compile(r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
    # Chinese contents pages often put the printed folio before the title
    # (``81 第二节 蛋白质的分类``) because the OCR reads the two columns in
    # reading order; a folio-leading row is as good as a trailing one.
    _TOC_LEADING_PAGE = re.compile(r"^\d{1,4}\s+[A-Za-z\u4e00-\u9fff]")
    # A numbered contents entry: ``3``, ``2.4``, ``1-1``, ``3A``, ``一、``,
    # ``（一）``, ``Chapter 4``, ``Part II``.
    _TOC_ENTRY_PREFIX = re.compile(
        r"^\s*(?:\*\*)?(?:"
        r"\d{1,3}(?:[.\-–—]\d{1,3})*"
        r"|[一二三四五六七八九十百零〇两]+[、.)）]"
        r"|[（(][一二三四五六七八九十百零〇两\d]+[)）]"
        r"|(?:part|appendix|unit)\s+"
        r")\s*\S",
        re.IGNORECASE,
    )
    _NOISE = re.compile(
        r"图书在版编目|版权所有|isbn|copyright|^目\s*[录錄]$|^contents$",
        re.IGNORECASE,
    )
    _PAGE_ONLY = re.compile(r"^[ivxlcdm\d\s.、-]+$", re.IGNORECASE)
    _BARE_PAGE_NUMBER = re.compile(r"^\d{1,4}$")
    # Back matter that starts a new numbering namespace: an index, answers,
    # notes or bibliography near the end of the book. A chapter marker on
    # these pages belongs to the index/answers, not to the body.
    _BACK_MATTER_TITLE = re.compile(
        r"^(?:"
        r"index(?:\s+of\s+[a-z ]+)?"
        r"|general\s+index|subject\s+index|author\s+index"
        r"|索\s*引"
        r"|solutions?\s+to\s+(?:selected\s+)?exercises"
        r"|answers?\s+to\s+(?:the\s+|selected\s+|odd-numbered\s+|even-numbered\s+)?"
        r"[a-z][a-z ]{0,30}"
        r")$",
        re.IGNORECASE,
    )
    # ``Notes`` / ``References`` / ``Bibliography`` are also ordinary chapter
    # and section headings, so they only announce back matter in the final
    # pages of the book.
    _BACK_MATTER_TAIL_TITLE = re.compile(
        r"^(?:notes|endnotes|bibliography|references|glossary|[a-z]\s+bibliography"
        r"|further\s+reading|suggested\s+reading"
        r"|参\s*考\s*文\s*献|参\s*考\s*书\s*目)$",
        re.IGNORECASE,
    )
    # ``References`` / ``Bibliography`` are also ordinary chapter titles and
    # section headings, so they need the chapter-split check below.
    _REFERENCES_TITLE = re.compile(
        r"^(?:references|bibliography|参\s*考\s*文\s*献|参\s*考\s*书\s*目)$",
        re.IGNORECASE,
    )
    # A ``Figure 2.1`` / ``Table 3-1`` / ``图 2-1`` list row. A list of
    # figures or tables has numbered rows just like a contents page, and its
    # continuation pages carry no chapter/section numbering.
    _FIGURE_TABLE_ENTRY = re.compile(
        r"^\s*(?:\*\*)?(?:"
        r"(?:figures?|fig\.?|tables?|tab\.?)\s*\d+(?:\s*[.\-–—]\s*\d+)*\b"
        r"|(?:图|表)\s*\d+(?:\s*[.\-–—]\s*\d+)*"
        r")\s*\S",
        re.IGNORECASE,
    )
    # A figure/table/box/example label. OCR sometimes puts one right under a
    # running chapter number, and it must not become the chapter title.
    _LABEL_HEADING = re.compile(
        r"^(?:框|表|图|例|习题|思考题|练习|案例|注)\s*\d"
        r"|^(?:quiz|example|figure|table|box|exhibit|activity|problem|note)s?\s*\d"
        r"|^[a-z]\d+(?:-\d+)+"
        r"|^\d{1,2}\.\s"
        r"|^[（(][一二三四五六七八九十\d]+[)）]",
        re.IGNORECASE,
    )
    # A source-file name printed in a code listing header, not a chapter name.
    _SOURCE_FILE_NAME = re.compile(
        r"[\w./-]+\.(?:c|h|cc|cpp|cxx|hpp|py|sh|js|ts|java|rs)"
        r"(?:\s+\d{1,4})?$",
        re.IGNORECASE,
    )

    @staticmethod
    def _resource_doc_weights(resource: Any) -> dict[str, float]:
        """Tag weights of the resource's KB, so every lane is weighted alike."""
        try:
            base = Path(resource.base_dir)
            kb_root = base.parent if base.name == resource.name else base
            return doc_multipliers(
                resolve_kb_dir(kb_root, resource.name), kb_base_dir=kb_root, kb_name=resource.name
            )
        except (AttributeError, TypeError):
            return {}

    @classmethod
    def _paths(cls, resource: Any, *, immutable: bool = False) -> tuple[Path, Path, Path]:
        base = Path(resource.base_dir)
        kb_root = base.parent if base.name == resource.name else base
        kb_dir = resolve_kb_dir(kb_root, resource.name)
        del immutable
        return kb_root, kb_dir / ".library_search_service", kb_root.parent / "parse_cache"

    @classmethod
    def _parse_storage_dir(cls, kb_dir: Path, *, immutable: bool = False) -> Path:
        """Return the fixed backend parse-artefact directory."""
        del immutable
        return parse_artifacts_dir(kb_dir)

    @classmethod
    def _kb_dir(cls, resource: Any) -> Path | None:
        """The library root that owns ``raw/`` for one resource."""
        try:
            base = Path(resource.base_dir)
        except (AttributeError, TypeError):
            return None
        name = str(getattr(resource, "name", "") or "")
        if not name:
            return None
        kb_root = base.parent if base.name == name else base
        return resolve_kb_dir(kb_root, name)

    @classmethod
    def _attach_parse_signatures(
        cls,
        raw_documents: Sequence[dict[str, Any]],
        parse_records: Mapping[str, Mapping[str, str]],
    ) -> None:
        """Copy the index's parse-cache identity onto the raw documents.

        ``_chunk_catalog`` reads the FTS chunks only; the engine and parser
        signature that selected the tm_blocks cache live in
        ``parse_signatures.json``. ``_pdf_sections`` needs both to read the
        same cache the index was built from, so every caller that derives a
        page map must attach them. A record from a previous source version is
        ignored: its cache no longer describes this document.
        """
        for raw_document in raw_documents:
            record = parse_records.get(str(raw_document["document_key"]))
            if record and record.get("source_digest") == raw_document["source_digest"]:
                raw_document["engine"] = record.get("engine") or None
                raw_document["parser_signature"] = record.get("parser_signature") or None

    @classmethod
    def _chunk_catalog(
        cls,
        kb_dir: Path,
        *,
        immutable: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        del immutable
        kb_dir = Path(kb_dir)
        inventory = read_document_inventory(kb_dir)
        documents: dict[tuple[str, str], dict[str, Any]] = {}
        chunks: list[dict[str, Any]] = []
        row_id = 0
        for entry in inventory:
            document_key = str(entry["document_key"])
            for version in entry["versions"]:
                source_digest = str(version["source_digest"])
                for row in read_document_passages(
                    kb_dir, document_key, source_digest=source_digest
                ):
                    row_id += 1
                    key = (document_key, source_digest)
                    document = documents.setdefault(
                        key,
                        {
                            "document_key": document_key,
                            "source_digest": source_digest,
                            "file_name": str(row["file_name"]),
                            "min_page": 2**63 - 1,
                            "max_page": -1,
                        },
                    )
                    page_index = row["page_index"]
                    if type(page_index) is int:
                        document["min_page"] = min(int(document["min_page"]), page_index)
                        document["max_page"] = max(int(document["max_page"]), page_index)
                    chunks.append(
                        {
                            "id": row_id,
                            "document_key": document_key,
                            "source_digest": source_digest,
                            "file_name": str(row["file_name"]),
                            "page_index": page_index,
                            "page": row["page"],
                            "section": row["section"],
                            "locator_kind": str(row["locator_kind"]),
                            "content": str(row["content"] or ""),
                        }
                    )
        for document in documents.values():
            if int(document["max_page"]) < 0:
                # No chunk carried an integer page (section-located books): the
                # sentinels would leave min above max, so report page 0 alone.
                document["min_page"] = 0
                document["max_page"] = 0
        return list(documents.values()), chunks

    @staticmethod
    def _normalize_heading(value: Any) -> str:
        normalized = unicodedata.normalize(
            "NFKC",
            str(value or "").replace("\ufffd", " "),
        )
        return " ".join(normalized.split())[:160]

    @staticmethod
    def _empty_structure(document_key: str) -> dict[str, Any]:
        return {
            "file_name": document_key,
            "headings": [],
            "toc_pages": (),
            "chapters": [],
        }

    @classmethod
    def _toc_lines(cls, blocks: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
        """Content lines of a page as ``(text, kind)``.

        A table contributes one line per ``<tr>``, with the cells joined, so a
        two-column contents table reads as ``第一节 肾脏 136``. That keeps a
        table-only contents page indistinguishable from the same rows OCR
        returned as text; the numeric page cell alone is page furniture.
        """
        lines: list[tuple[str, str]] = []
        for block in blocks:
            kind = str(block.get("kind") or "")
            if kind == "table":
                table_html = str(block.get("table_html") or "")
                rows = re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.IGNORECASE | re.DOTALL)
                if rows:
                    for row in rows:
                        cells = re.findall(
                            r"<t[dh][^>]*>(.*?)</t[dh]>",
                            row,
                            re.IGNORECASE | re.DOTALL,
                        )
                        text = " ".join(
                            " ".join(re.sub(r"<[^>]+>", " ", cell).split()) for cell in cells
                        ).strip()
                        if text:
                            lines.append((text, "table"))
                    continue
                for line in str(block.get("text") or "").splitlines():
                    if line.strip():
                        lines.append((line.strip(), "table"))
                continue
            if kind not in {"text", "heading", "furniture"}:
                continue
            raw = str(block.get("raw", block.get("text")) or "")
            for line in raw.splitlines():
                if line.strip():
                    lines.append((line.strip(), kind))
        return lines

    @classmethod
    def _is_roman_folio(cls, token: str) -> bool:
        """Whether a trailing token is a canonical roman page number.

        ``Mix`` / ``Dim`` / ``Civil`` are spelled only with roman letters but
        are ordinary words. A folio keeps one case and the canonical spelling
        (``iv`` / ``XIV``), so a word never qualifies.
        """
        if not token or token.islower() == token.isupper():
            return False
        return bool(cls._ROMAN_NUMERAL.fullmatch(token.upper()))

    @classmethod
    def _is_toc_row(cls, value: str) -> bool:
        """A contents row: a title followed by a printed page number."""
        if len(value) > 160:
            return False
        match = cls._TRAILING_PAGE.search(value)
        if match is None:
            roman = cls._TOC_ROMAN_PAGE.search(value)
            if roman is None or not cls._is_roman_folio(roman.group(1)):
                return False
            match = roman
        if match.start() == 0:
            return False
        prefix = value[: match.start()]
        return bool(re.search(r"[A-Za-z\u4e00-\u9fff]", prefix))

    @classmethod
    def _is_toc_leading_row(cls, value: str) -> bool:
        """A contents row whose printed page number comes first."""
        return bool(cls._TOC_LEADING_PAGE.match(value))

    @classmethod
    def _is_toc_entry(cls, value: str) -> bool:
        """A contents row with chapter/section numbering or a figure/table label."""
        return bool(
            cls._is_chapter_text(value)
            or cls._is_section_text(value)
            or cls._TOC_ENTRY_PREFIX.match(value)
            or cls._is_figure_table_entry(value)
        )

    @classmethod
    def _is_figure_table_entry(cls, value: str) -> bool:
        """A ``Figure 2.1`` / ``Table 3-1`` / ``图 2-1`` list row."""
        return bool(cls._FIGURE_TABLE_ENTRY.match(str(value or "")))

    @classmethod
    def _block_is_prose_paragraph(cls, block: Mapping[str, Any]) -> bool:
        """Whether one text block reads as prose, not a blank-separated TOC.

        A blank line between long lines looks like a paragraph break, but a
        contents page can also arrive as one block whose rows are separated by
        blank lines. Row-shaped lines never make the block prose.
        """
        raw = str(block.get("raw", block.get("text")) or "")
        if not re.search(r"\n[ \t]*\n", raw):
            return False
        return any(
            len(line.strip()) > 40
            and not (
                cls._is_toc_row(line.strip())
                or cls._is_toc_entry(line.strip())
                or cls._TOC_LEADER.search(line.strip())
            )
            for line in raw.splitlines()
            if line.strip()
        )

    @classmethod
    def _toc_metrics(cls, blocks: Sequence[Mapping[str, Any]]) -> dict[str, int]:
        """Counts that tell a contents page from prose and exercise pages."""
        lines = cls._toc_lines(blocks)
        content = [
            (text, kind)
            for text, kind in lines
            if not cls._PAGE_ONLY.fullmatch(text) and any(character.isalpha() for character in text)
        ]
        leaders = sum(1 for text, _kind in content if cls._TOC_LEADER.search(text))
        rows = sum(
            1 for text, _kind in content if cls._is_toc_row(text) or cls._is_toc_leading_row(text)
        )
        entries = sum(1 for text, _kind in content if cls._is_toc_entry(text))
        tables = sum(1 for block in blocks if block.get("kind") == "table")
        # A contents page can arrive as one long line that concatenates
        # several rows (``2.4 TCP 35 2.5 SCTP 36``); it starts with a numbered
        # entry and is not body prose.
        prose = any(
            kind in {"text", "heading"}
            and len(text) > 80
            and not (
                cls._is_toc_row(text) or cls._is_toc_entry(text) or cls._TOC_LEADER.search(text)
            )
            for text, kind in content
        ) or any(
            cls._block_is_prose_paragraph(block) for block in blocks if block.get("kind") == "text"
        )
        return {
            "lines": len(content),
            "leaders": leaders,
            "rows": rows,
            "entries": entries,
            "tables": tables,
            "prose": 1 if prose else 0,
        }

    @classmethod
    def _toc_like_page(cls, blocks: Sequence[Mapping[str, Any]]) -> bool:
        """Whether a page continues a table of contents.

        Shapes that qualify:

        * leader pages: at least a third of the content lines end in dot
          leaders plus a page number;
        * row pages: most content lines carry a trailing printed page number,
          and at least one of them is a numbered chapter/section entry. This
          is the common real-book shape: OCR drops the leader dots and keeps
          ``Chapter 3 Linear Maps 51`` as a heading, or turns the rows into a
          two-column table;
        * table/short-text pages: a contents table whose rows mix a title with
          a page number, with no body prose.

        Body pages full of prose, chapter opening pages carrying study goals,
        and exercise pages (many short lines without page numbers) stay out.
        """
        stats = cls._toc_metrics(blocks)
        lines = stats["lines"]
        if lines < 2:
            return False
        leaders = stats["leaders"]
        if leaders >= 2 and leaders * 3 >= lines:
            return True
        rows = stats["rows"]
        entries = stats["entries"]
        if rows >= 2 and rows * 2 >= lines and entries >= 1 and not stats["prose"]:
            return True
        if rows >= 3 and entries >= 2 and not stats["prose"]:
            return True
        return (
            stats["tables"] >= 1
            and rows >= 2
            and rows * 2 >= lines
            and entries >= 1
            and not stats["prose"]
        )

    @classmethod
    def _toc_title_line(cls, value: str) -> bool:
        """Whether a line is a contents title, with or without a folio."""
        text = " ".join(str(value or "").split()).strip(" .·:：-—")
        if not text:
            return False
        text = cls._TOC_TITLE_FOLIO.sub(" ", text).strip(" .·:：-—")
        return bool(cls._TOC_LINE.fullmatch(text))

    @classmethod
    def _toc_start_page(cls, blocks: Sequence[Mapping[str, Any]]) -> bool:
        """Whether the head of a page announces the table of contents.

        Scans the first lines of the first blocks (a whole page can arrive as
        one multi-line ``text`` block), so ``目录`` / ``目錄`` / ``Contents`` /
        ``Table of Contents`` / ``vi Contents`` all qualify.
        """
        lines = [
            line.strip()
            for block in list(blocks)[:8]
            if block.get("kind") in {"text", "heading", "furniture"}
            for line in str(block.get("raw", block.get("text")) or "").splitlines()
            if line.strip()
        ]
        return any(cls._toc_title_line(line) for line in lines[:12])

    @classmethod
    def _toc_quiet_page(cls, blocks: Sequence[Mapping[str, Any]]) -> bool:
        """A page between contents pages that OCR read as images only."""
        lines = cls._toc_lines(blocks)
        if not lines:
            return True
        if all(
            cls._PAGE_ONLY.fullmatch(text) or not any(character.isalpha() for character in text)
            for text, _kind in lines
        ):
            return True
        if all(len(text.strip()) <= 1 for text, _kind in lines):
            return True
        return all(
            re.fullmatch(r"this\s+page\s+intentionally\s+left\s+blank", text, re.IGNORECASE)
            for text, _kind in lines
        )

    @classmethod
    def _back_matter_title(cls, value: str, *, tail: bool = False) -> bool:
        """Whether a line announces an index/answers/notes section.

        ``tail`` admits the soft titles (``Notes``, ``References``) that are
        ordinary headings inside the body and only mean back matter at the
        very end of the book.
        """
        text = " ".join(str(value or "").split()).strip(" .·:：-—")
        text = re.sub(r"\s+[ivxlcdm\d]{1,5}$", "", text, flags=re.IGNORECASE)
        text = re.sub(r"^\d{1,5}\s+", "", text)
        if cls._BACK_MATTER_TITLE.fullmatch(text):
            return True
        return bool(tail and cls._BACK_MATTER_TAIL_TITLE.fullmatch(text))

    @classmethod
    def _is_references_title(cls, value: str) -> bool:
        """Whether a line is a references/bibliography heading."""
        text = " ".join(str(value or "").split()).strip(" .·:：-—")
        text = re.sub(r"\s+[ivxlcdm\d]{1,5}$", "", text, flags=re.IGNORECASE)
        text = re.sub(r"^\d{1,5}\s+", "", text)
        text = cls._title_without_marker(text)
        return bool(cls._REFERENCES_TITLE.fullmatch(text.strip(" .·:：-—")))

    @classmethod
    def _chapter_opener_ordinal(cls, blocks: Sequence[Mapping[str, Any]]) -> int | None:
        """Chapter number of a page that opens a chapter, in either layout.

        The number sits either in the ``Chapter N`` line or in a separate
        block right after the word ``CHAPTER`` (``CHAPTER`` / ``18`` /
        ``CMOS Processing Technology``). Page-head lines go through the same
        ``_is_chapter_start`` predicate as ``_chapter_heads``.
        """
        head = list(blocks[:_CHAPTER_HEADING_BLOCKS])
        for position, block in enumerate(head):
            text = " ".join(str(block.get("text") or "").split())
            if cls._is_chapter_start(block, position):
                ordinal = cls._chapter_ordinal(text)
                if ordinal is not None:
                    return ordinal
            if text.casefold() not in {"chapter", "chap.", "chap"}:
                continue
            for following in head[position + 1 :]:
                value = " ".join(str(following.get("text") or "").split())
                if re.fullmatch(r"\d{1,3}", value):
                    return int(value)
                if any(character.isalpha() for character in value):
                    break
        return None

    @classmethod
    def _is_chapter_start(
        cls,
        block: Mapping[str, Any],
        position: int,
    ) -> bool:
        """Whether a page-head block can open a chapter.

        Shared by ``_chapter_heads`` and the back-matter veto so the two
        cannot drift. Headings and furniture keep their existing position
        windows. A plain ``text`` block only counts at the top of the page,
        and the whole line has to be a bare ``Chapter N`` or a chapter marker
        followed by a heading-shaped title (``Chapter 1 Introduction`` /
        ``第一章 绪论``); a body sentence that merely mentions ``Chapter 3``
        ends with sentence punctuation and is rejected here.
        """
        kind = str(block.get("kind") or "")
        text = " ".join(str(block.get("text") or "").split())
        if not text:
            return False
        if kind == "heading":
            return position < _CHAPTER_HEADING_BLOCKS
        if kind == "furniture":
            return position < _CHAPTER_HEAD_BLOCKS
        if kind != "text" or position >= 2:
            return False
        if cls._CHAPTER_EN_MARKER.fullmatch(text) is not None or text.casefold() == "chapter":
            return True
        marker = cls._CHAPTER_MARKER.match(text) or cls._CHAPTER_EN_MARKER.match(text)
        if marker is None:
            return False
        rest = text[marker.end() :].lstrip(" |、:：·.,，—-")
        if (
            not rest
            or _TITLE_SENTENCE_END.search(text)
            or cls._TITLE_BODY_PUNCT.search(rest)
            or rest.startswith(cls._TITLE_VERB_PREFIXES)
            # A title continues in title case; ``Chapter 3 explains ...`` is
            # prose. CJK has no case, so this only catches Latin sentences.
            or rest[:1].islower()
        ):
            return False
        if cls._is_exercise_title(rest) or "<img" in rest.casefold() or cls._is_label_heading(rest):
            return False
        title = cls._unglue_heading(
            cls._strip_chapter_page_number(cls._normalize_heading(f"{text[: marker.end()]} {rest}"))
        )
        return 2 <= len(title) <= 120

    @classmethod
    def _chapter_start_ordinal(
        cls,
        blocks: Sequence[Mapping[str, Any]],
        page_index: int,
        page_numbers: Mapping[int, int] | None,
        following_blocks: Sequence[Mapping[str, Any]] = (),
    ) -> int | None:
        """Chapter number of a page that starts a chapter, by every detector.

        The back-matter veto has to see the same evidence as
        ``_chapter_heads``: a ``Chapter N`` / ``第X章`` head, a split
        ``CHAPTER`` + numeral opener, a bare numeral followed by a title, a
        page-top text opener, or an image-numbered opener confirmed by the
        next page's running header.
        """
        ordinal = cls._chapter_opener_ordinal(blocks)
        if ordinal is not None:
            return ordinal
        numeric = cls._chapter_opener_from_number(blocks, page_index, page_numbers)
        if numeric is not None:
            ordinal = cls._chapter_ordinal(numeric[0])
            if ordinal is not None:
                return ordinal
        for position, block in enumerate(blocks):
            if not cls._is_chapter_start(block, position):
                continue
            text = " ".join(str(block.get("text") or "").split())
            ordinal = cls._chapter_ordinal(text)
            if ordinal is None:
                opener = cls._split_chapter_opener(
                    blocks,
                    position,
                    page_index=page_index,
                    page_numbers=page_numbers,
                )
                if opener is not None:
                    ordinal = cls._chapter_ordinal(opener[0])
            if ordinal is not None:
                return ordinal
        image = cls._image_number_chapter(blocks, following_blocks)
        if image is not None:
            return cls._chapter_ordinal(image[0])
        return None

    @classmethod
    def _back_matter_start(cls, pages: Sequence[Mapping[str, Any]]) -> int | None:
        """First back-matter page, or ``None``.

        Only the last 30% of the document counts, and the soft titles
        (``Notes``, ``References``, ``Glossary``) only in the last 10%, so a
        body section titled ``Notes`` cannot truncate the catalog. The title
        has to be a page-head line, or the join of two wrapped display lines
        (``SOLUTIONS TO`` / ``SELECTED EXERCISES``); a running header repeating
        it later simply matches the same start page, and the earliest page
        wins. A candidate is rejected when a chapter with a *higher* number
        still follows it: a misbound PDF can put the index before the last
        chapter, and that chapter belongs to the catalog. A chapter-number
        heading *inside* the back matter (``NOTES`` groups them per chapter)
        repeats an already-seen number and is ignored. A ``References`` /
        ``Bibliography`` heading on a page that also opens a new chapter is
        that chapter's own section, not the start of back matter.
        """
        ordered = sorted(pages, key=lambda page: int(page["page_index"]))
        if not ordered:
            return None
        first = int(ordered[0]["page_index"])
        last = int(ordered[-1]["page_index"])
        threshold = first + max(0, int((last - first) * 0.7))
        tail_threshold = first + max(0, int((last - first) * 0.9))
        candidates: list[int] = []
        ceilings: dict[int, int | None] = {}
        highest_ordinal: int | None = None
        page_numbers = cls._running_page_numbers(pages)
        for page in ordered:
            index = int(page["page_index"])
            blocks = list(page.get("blocks") or ())
            head_markers: list[int] = []
            for block in blocks[:3]:
                line = " ".join(str(block.get("text") or "").split())
                if cls._is_chapter_text(line):
                    ordinal = cls._chapter_ordinal(line)
                    if ordinal is not None:
                        head_markers.append(ordinal)
            if index < threshold:
                for ordinal in head_markers:
                    highest_ordinal = (
                        ordinal if highest_ordinal is None else max(highest_ordinal, ordinal)
                    )
                continue
            # Only the true page head counts. Several textbooks stamp a
            # ``NOTES`` watermark into the page furniture halfway down, and a
            # title scan over the first blocks would read that as back matter.
            head = [
                block
                for position, block in enumerate(blocks[:4])
                if block.get("kind") in {"text", "heading"}
                or (block.get("kind") == "furniture" and position < 2)
            ]
            lines = [
                line.strip()
                for block in head
                for line in str(block.get("raw", block.get("text")) or "").splitlines()
                if line.strip()
            ]
            tail = index >= tail_threshold
            title_position: int | None = None
            matched_line = ""
            for position, line in enumerate(lines[:4]):
                if cls._back_matter_title(line, tail=tail):
                    title_position = position
                    matched_line = line
                    break
            if title_position is None:
                for position in range(min(3, max(0, len(lines) - 1))):
                    wrapped = f"{lines[position]} {lines[position + 1]}"
                    if cls._back_matter_title(wrapped, tail=tail):
                        title_position = position
                        matched_line = wrapped
                        break
            # ``Chapter 12 References`` is a real chapter, not back matter:
            # a chapter marker in the page head outranks a soft running title.
            # A hard title (``Index``, ``Answers to ...``) may itself list
            # chapter names, so there only a marker *before* it outranks it.
            if title_position is not None:
                hard = cls._back_matter_title(matched_line, tail=False)
                if any(cls._is_chapter_text(line) for line in lines[:title_position]):
                    title_position = None
                elif not hard and any(
                    cls._is_chapter_text(
                        " ".join(str(block.get("raw", block.get("text")) or "").split())
                    )
                    and cls._back_matter_title(
                        cls._title_without_marker(
                            " ".join(str(block.get("raw", block.get("text")) or "").split())
                        ),
                        tail=True,
                    )
                    for block in head
                ):
                    # ``Chapter 12`` and ``References`` printed as one
                    # wrapped display title: the soft word names the chapter's
                    # own reference list, not the book's back matter.
                    title_position = None
            if title_position is not None and cls._is_references_title(matched_line):
                # ``References`` / ``Bibliography`` also names chapter and
                # section headings. A new chapter number on the same page
                # outranks the soft title: the page still opens a chapter.
                # Markers that only repeat a chapter seen earlier (a
                # bibliography grouped by chapter) are not new openers.
                if any(
                    highest_ordinal is None or ordinal > highest_ordinal for ordinal in head_markers
                ):
                    title_position = None
            if title_position is not None:
                candidates.append(index)
                ceilings[index] = highest_ordinal
            for ordinal in head_markers:
                highest_ordinal = (
                    ordinal if highest_ordinal is None else max(highest_ordinal, ordinal)
                )
        for candidate in candidates:
            vetoed = False
            for page_position, page in enumerate(ordered):
                if int(page["page_index"]) <= candidate:
                    continue
                blocks = list(page.get("blocks") or ())
                # A page whose running furniture still announces the index /
                # notes / answers is inside that back matter, whatever chapter
                # headings it repeats.
                if any(
                    block.get("kind") == "furniture"
                    and cls._back_matter_title(block.get("text") or "", tail=True)
                    for block in blocks
                ):
                    continue
                following_blocks = (
                    list(ordered[page_position + 1].get("blocks") or ())
                    if page_position + 1 < len(ordered)
                    else []
                )
                ordinal = cls._chapter_start_ordinal(
                    blocks,
                    int(page["page_index"]),
                    page_numbers,
                    following_blocks,
                )
                if ordinal is not None and (
                    ceilings[candidate] is None or ordinal > ceilings[candidate]
                ):
                    vetoed = True
                if vetoed:
                    break
            if vetoed:
                continue
            return candidate
        return None

    @classmethod
    def _toc_page_indexes(cls, pages: Sequence[Mapping[str, Any]]) -> set[int]:
        """Pages of the table of contents: a ``目录`` page plus its continuations.

        Start pages are only looked for near the front of the document, so a
        later page that merely repeats the word does not swallow body pages.
        A contents page without a recognised title still starts a run when it
        is unambiguously made of numbered rows with trailing page numbers.
        Consecutive image-only pages between rows are bridged up to the run
        limit, and only when contents rows follow them.
        """
        ordered = sorted(pages, key=lambda page: int(page["page_index"]))
        if not ordered:
            return set()
        first_page = int(ordered[0]["page_index"])
        toc: set[int] = set()
        for position, page in enumerate(ordered):
            index = int(page["page_index"])
            if index > first_page + _TOC_START_WINDOW:
                break
            blocks = page.get("blocks") or ()
            stats = cls._toc_metrics(blocks)
            strong_start = (
                stats["rows"] >= 4
                and stats["rows"] * 2 >= stats["lines"]
                and stats["entries"] >= 2
                and not stats["prose"]
            )
            next_like = (
                position + 1 < len(ordered)
                and int(ordered[position + 1]["page_index"]) == index + 1
                and cls._toc_like_page(ordered[position + 1].get("blocks") or ())
            )
            if not (cls._toc_start_page(blocks) or (strong_start and next_like)):
                continue
            previous = index
            toc.add(previous)
            bridged: list[int] = []
            for following in ordered[position + 1 :]:
                next_index = int(following["page_index"])
                if next_index != previous + 1 or len(toc) + len(bridged) >= _MAX_TOC_RUN:
                    break
                following_blocks = following.get("blocks") or ()
                if cls._toc_like_page(following_blocks):
                    toc.update(bridged)
                    bridged = []
                    toc.add(next_index)
                    previous = next_index
                    continue
                if cls._toc_quiet_page(following_blocks):
                    bridged.append(next_index)
                    previous = next_index
                    continue
                break
        return toc

    @classmethod
    def _is_chapter_text(cls, text: str) -> bool:
        return bool(cls._CHAPTER_MARKER.match(text) or cls._CHAPTER_EN_MARKER.match(text))

    @classmethod
    def _chapter_marker_key(cls, text: str) -> str | None:
        """Dedupe key of a chapter title: ``chapter 2`` for either script.

        Markers are keyed by their printed ordinal, so ``第三章``, ``第3章``,
        ``Chapter 3`` and a numeric opener all name one chapter even when the
        book prints only one script on the opener and the other in a header.
        """
        marker = cls._CHAPTER_MARKER.match(text)
        if marker is not None:
            ordinal = cls._chapter_ordinal(marker.group(0))
            if ordinal is not None:
                return f"chapter {ordinal}"
            return " ".join(marker.group(0).split()).casefold()
        marker = cls._CHAPTER_EN_MARKER.match(text)
        if marker is None:
            return None
        ordinal = cls._chapter_ordinal(marker.group(0))
        if ordinal is not None:
            return f"chapter {ordinal}"
        return " ".join(marker.group(0).split()).casefold()

    @classmethod
    def _dedupe_page_marker_key(
        cls,
        key: str,
        title: str,
        seen: dict[int, str],
        aliases: dict[str, str],
    ) -> str:
        """Fold bilingual markers for one chapter on a page into one key.

        A chapter opener that prints ``第一章 信号`` and ``Chapter 1 Signals``
        contributes two marker strings but one chapter number. The first key
        on the page keeps the marker's script; later keys with the same number
        join its evidence instead of becoming a second chapter. The alias is
        remembered for the whole document so a later-running English header
        also joins the bilingual opener's page.
        """
        key = cls._resolve_marker_alias(key, aliases)
        ordinal = cls._chapter_ordinal(title)
        if ordinal is None:
            return key
        existing = seen.get(ordinal)
        if existing is None:
            seen[ordinal] = key
            return key
        existing = cls._resolve_marker_alias(existing, aliases)
        if existing != key:
            aliases[key] = existing
            seen[ordinal] = existing
        return existing

    @staticmethod
    def _resolve_marker_alias(key: str, aliases: Mapping[str, str]) -> str:
        """Follow a bilingual marker alias to its canonical key."""
        visited: set[str] = set()
        while key in aliases and key not in visited:
            visited.add(key)
            key = aliases[key]
        return key

    @classmethod
    def _strip_trailing_number(
        cls,
        text: str,
        *,
        kind: str = "",
        page_index: int | None = None,
        page_numbers: Mapping[int, int] | None = None,
    ) -> str:
        """Drop a trailing number only when it is the running page number.

        ``Release 15`` names a release, so the digit stays; the folio after a
        running header (``Release 51`` printed on page 50) goes. The check is
        the same one the header detection uses: a numeral that equals or
        tracks the page index is the page, anything else is part of the name.
        """
        match = re.search(r"\s+(\d{1,4})$", text)
        if match is None:
            return text
        if not cls._is_running_page_number(match.group(1), kind, page_index, page_numbers):
            return text
        trimmed = text[: match.start()].rstrip()
        return trimmed or text

    @classmethod
    def _is_glue_left_unit(cls, prefix: str, *, depth: int = 0) -> bool:
        """Whether the part left of a split stands as words on its own.

        A suffix from the catalog vocabulary is only evidence of a dropped
        space when the text before it is itself a word, or a chain of words
        (``uplink`` + ``power`` + ``and``). A bare stem such as ``infra`` or
        ``multi`` is not a word: ``Infrastructure`` and ``Multiprocessing``
        are real words and must stay whole.
        """
        value = prefix.casefold()
        if not value or depth > 6 or value in _TITLE_GLUE_BARE_PREFIXES:
            return False
        if value in _TITLE_GLUE_WORDS or value in _TITLE_GLUE_CONNECTORS:
            return True
        if any(character.isdigit() for character in value):
            return True
        # ``Radio-interface`` is two words with a hyphen; only its last
        # segment has to be known.
        segment = value.rsplit("/", 1)[-1].rsplit("-", 1)[-1]
        if segment != value and (segment in _TITLE_GLUE_WORDS or segment in _TITLE_GLUE_CONNECTORS):
            return True
        for word in _TITLE_GLUE_SUFFIXES:
            if value.endswith(word) and len(value) > len(word):
                if cls._is_glue_left_unit(value[: -len(word)], depth=depth + 1):
                    return True
        return False

    @classmethod
    def _unglue_word(cls, word: str) -> str:
        """Re-split one token where the scan dropped its spaces.
        Only a few kinds of join are cut: an acronym followed by lowercase
        (``LTEoverview``), a known tail word (``Architectureoverview``), and a
        lowercase run followed by a trailing acronym when the run is long
        (``Non-terrestrialNR``) or ends in a known word (``...inTDD``). A
        token that is itself a known word, a prefix that would end on a
        hyphen, and a run with no known boundary are all left untouched -- a
        glued title is less harmful than a wrong split. A short run before an
        acronym is a name and stays whole (``FreeRTOS``, ``macOS``, ``iOS``);
        a digit is only spaced (``word2``), never split. A one-letter
        fragment of a broken line (``Elementar`` + ``yTCP``) is joined back in
        ``_unglue_heading``. A known suffix only cuts when the text before it
        is a known word or a chain of words; a bare stem such as ``Infra`` or
        ``Multi`` never does, so real compounds like ``Infrastructure`` stay
        whole.
        """
        if not word or word.casefold() in _TITLE_GLUE_WORDS:
            return word
        # ``word2`` needs a space; ``IPv6`` / ``ICMPv4`` do not, so the letter
        # must not be the tail of an acronym.
        expanded = re.sub(r"(?<![A-Z])([a-z])(\d)", r"\1 \2", word)
        pieces: list[str] = []
        for chunk in expanded.split():
            current = chunk
            parts: list[str] = []
            for _ in range(7):
                if current.casefold() in _TITLE_GLUE_WORDS:
                    break
                match = re.search(r"(?<![/-])([a-z])([A-Z][a-z]{2,})(?![A-Za-z])", current)
                if match is not None:
                    if match.group(2).casefold() not in _TITLE_GLUE_WORDS:
                        match = None
                else:
                    match = re.search(r"(?<![/-])([a-z])([A-Z]{2,})$", current)
                    if match is not None:
                        prefix = current[: match.start(1) + 1]
                        acronym = match.group(2)
                        lowered_prefix = prefix.casefold()
                        long_run = len(prefix) >= 8
                        word_tail = len(acronym) >= 3 and any(
                            lowered_prefix.endswith(word) for word in _TITLE_GLUE_WORDS
                        )
                        if lowered_prefix in _TITLE_GLUE_WORDS or not (long_run or word_tail):
                            match = None
                tail_recursive = False
                if match is None:
                    match = re.search(r"^([A-Z]{2,})([a-z]{3,})$", current)
                    # ``NRinunlicensedspectrum``: unglue the tail after the
                    # acronym too, instead of leaving it as one glued word.
                    tail_recursive = match is not None
                if match is not None:
                    rest = current[match.end(1) :]
                    parts.insert(0, cls._unglue_word(rest) if tail_recursive else rest)
                    current = current[: match.end(1)]
                    continue
                lowered = current.casefold()
                peeled = None
                for suffix in _TITLE_GLUE_SUFFIXES:
                    prefix = lowered[: -len(suffix)]
                    if not lowered.endswith(suffix) or len(prefix) < 2:
                        continue
                    if not cls._is_glue_left_unit(prefix):
                        # ``Re`` + ``search`` and ``Infra`` + ``structure``
                        # are one word each; ``Key`` + ``concepts`` and
                        # ``in`` + ``unlicensed`` are two.
                        continue
                    if current[: -len(suffix)].endswith(("-", "/")):
                        continue
                    if suffix in _TITLE_GLUE_CONNECTORS:
                        stripped = prefix
                        if not any(stripped.endswith(word) for word in _TITLE_GLUE_WORDS):
                            for connector in _TITLE_GLUE_CONNECTORS:
                                if stripped.endswith(connector) and len(stripped) > len(connector):
                                    stripped = stripped[: -len(connector)]
                                    break
                        if not any(stripped.endswith(other) for other in _TITLE_GLUE_WORDS):
                            # ``INTO`` is not ``IN TO``: a connector can only
                            # be peeled off after a real word, even when
                            # another connector (``...and the``) sits between.
                            continue
                    peeled = suffix
                    break
                if peeled is None:
                    break
                parts.insert(0, current[-len(peeled) :])
                current = current[: -len(peeled)]
            if parts:
                parts.insert(0, current)
                pieces.append(" ".join(parts))
            else:
                pieces.append(chunk)
        return " ".join(pieces)

    @classmethod
    def _unglue_heading(cls, text: str) -> str:
        """Re-split the glued words of a heading token by token."""
        if not text:
            return text
        merged: list[str] = []
        for token in text.split():
            fragments = cls._unglue_word(token).split(" ")
            # OCR reads a word across a line as two blocks: ``Transpor`` +
            # ``tLayer``, or ``Elementar`` + ``yTCP``. Rejoin when the
            # stitched prefix is a known word. A one-letter fragment before
            # a trailing acronym is the broken line, not a name: ``mRNA`` and
            # ``iOS`` arrive as one token and keep their letter.
            if merged and fragments and merged[-1][-1:].islower():
                head = fragments[0]
                line_break = re.fullmatch(r"([a-z])([A-Z]{2,})", head)
                if line_break is not None:
                    joined = f"{merged[-1]}{line_break.group(1)}"
                    tail = joined.casefold().rsplit("/", 1)[-1].rsplit("-", 1)[-1]
                    if joined.casefold() in _TITLE_GLUE_WORDS or tail in _TITLE_GLUE_WORDS:
                        merged[-1] = joined
                        fragments = [line_break.group(2), *fragments[1:]]
                elif head.islower():
                    joined = f"{merged[-1]}{head}"
                    tail = joined.casefold().rsplit("/", 1)[-1].rsplit("-", 1)[-1]
                    if joined.casefold() in _TITLE_GLUE_WORDS or tail in _TITLE_GLUE_WORDS:
                        merged[-1] = joined
                        fragments = fragments[1:]
            merged.extend(fragments)
        return " ".join(merged)

    @classmethod
    def _strip_chapter_page_number(
        cls,
        title: str,
        *,
        kind: str = "",
        page_index: int | None = None,
        page_numbers: Mapping[int, int] | None = None,
    ) -> str:
        """Drop the page number a running header prints after the chapter name.

        Only a numeral confirmed as the page number is removed; a title that
        ends in a release or version number keeps it. Without page context no
        number can be confirmed, so the title is returned whole.
        """
        marker = cls._CHAPTER_MARKER.match(title) or cls._CHAPTER_EN_MARKER.match(title)
        if marker is None:
            return title
        rest = title[marker.end() :]
        match = re.search(r"\s+(\d{1,4})$", rest)
        if match is None or not cls._is_running_page_number(
            match.group(1), kind, page_index, page_numbers
        ):
            return title
        trimmed = rest[: match.start()].rstrip()
        return f"{title[: marker.end()]}{trimmed}".strip()

    @classmethod
    def _is_section_text(cls, text: str) -> bool:
        return bool(
            cls._SECTION_MARKER.match(text)
            or cls._SECTION_EN_MARKER.match(text)
            or cls._STRUCTURAL[3].match(text)
            or cls._STRUCTURAL[4].match(text)
        )

    @classmethod
    def _join_title_continuation(
        cls,
        blocks: Sequence[Mapping[str, Any]],
        offset: int,
        title: str,
    ) -> str:
        """Append the short second block of a wrapped display title.

        ``Education, Research and`` / ``Training`` is one title, not a title
        plus prose. Only a block that continues a dangling connector, comma,
        colon or dash is joined, and only when it is short and not itself a
        section/figure label.
        """
        joined = title
        for following in blocks[offset + 1 : offset + 3]:
            following_text = " ".join(str(following.get("text") or "").split())
            following_kind = str(following.get("kind") or "")
            if (
                not following_text
                or following_kind not in {"text", "heading", "furniture"}
                or len(following_text) > 32
                or "<img" in following_text.casefold()
                or cls._is_label_heading(following_text)
                or cls._is_exercise_title(following_text)
                or cls._is_chapter_text(following_text)
                or cls._is_section_text(following_text)
            ):
                break
            if not (
                _TITLE_CONNECTOR_TAIL.search(joined) or cls._title_shaped_fragment(following_text)
            ):
                break
            if len(joined) + len(following_text) + 1 > _CHAPTER_NAME_MAX_CHARS:
                break
            if joined.endswith("-"):
                joined = f"{joined}{following_text}"
            else:
                joined = f"{joined} {following_text}"
        return joined

    @classmethod
    def _title_shaped_fragment(cls, value: str) -> bool:
        """A short, capitalized continuation with no sentence ending.

        An unpunctuated CJK block after a chapter name is usually a panel
        heading (``学习要求``), so CJK titles only continue after a dangling
        connector (``与``/``和``/``及``) or punctuation.
        """
        text = value.strip()
        if not text or _TITLE_SENTENCE_END.search(text):
            return False
        return text[0].isupper()

    @classmethod
    def _chapter_name_after(
        cls,
        blocks: Sequence[Mapping[str, Any]],
        position: int,
        *,
        page_index: int | None = None,
        page_numbers: Mapping[int, int] | None = None,
    ) -> str | None:
        """Name block immediately following a bare ``第X章`` marker.

        Only ``furniture``/``heading`` blocks count: a short ``text`` block
        after the marker is page prose (``例 2.1``, ``解：``), not a title.
        A ``CHAPTER CONTENTS`` / ``CHAPTER OBJECTIVES`` panel right below the
        marker is skipped, and an image block (the chapter-number art) is
        stepped over. Scanning stops after a couple of blocks: further down the
        page is body prose, not the chapter name.
        """
        for offset, block in enumerate(blocks[position + 1 : position + 5], start=position + 1):
            text = str(block.get("text") or "").strip()
            if not text:
                continue
            kind = str(block.get("kind") or "")
            if cls._is_panel_title(text):
                continue
            if kind == "text":
                return None
            if kind not in {"furniture", "heading"}:
                return None
            if "<img" in text.casefold():
                continue
            if cls._is_label_heading(text) or cls._is_exercise_title(text):
                return None
            if cls._SOURCE_FILE_NAME.fullmatch(text):
                return None
            if not 1 <= len(text) <= _CHAPTER_NAME_MAX_CHARS:
                return None
            if cls._is_section_text(text):
                # A numbered section line follows the chapter name; it is not
                # the name, so step over it and keep looking.
                continue
            if (
                cls._PAGE_ONLY.fullmatch(text)
                or cls._is_chapter_text(text)
                or cls._TOC_LEADER.search(text)
                or not any(character.isalnum() for character in text)
            ):
                return None
            joined = cls._join_title_continuation(blocks, offset, text)
            return cls._unglue_heading(
                cls._strip_trailing_number(
                    joined,
                    kind=kind,
                    page_index=page_index,
                    page_numbers=page_numbers,
                )
            )
        return None

    @classmethod
    def _is_label_heading(cls, value: str) -> bool:
        """A figure/table/box/example label, never a chapter title."""
        text = " ".join(str(value or "").split())
        return bool(cls._LABEL_HEADING.match(text))

    @classmethod
    def _is_panel_title(cls, value: str) -> bool:
        """A chapter-opening panel heading, not the chapter name."""
        text = " ".join(str(value or "").split()).casefold()
        return bool(
            re.fullmatch(
                r"chapter\s+(?:contents|objectives|outline|overview|summary"
                r"|problems|exercises)"
                r"|learning\s+objectives|key\s+terms"
                r"|review\s+questions|study\s+questions",
                text,
            )
        )

    @staticmethod
    def _is_image_block(block: Mapping[str, Any]) -> bool:
        """Whether OCR recorded this block as an image or inline ``<img>``."""
        text = str(block.get("text") or "").casefold()
        return block.get("kind") == "image" or "<img" in text

    @classmethod
    def _split_chapter_opener(
        cls,
        blocks: Sequence[Mapping[str, Any]],
        position: int,
        *,
        page_index: int | None = None,
        page_numbers: Mapping[int, int] | None = None,
    ) -> tuple[str, str, str] | None:
        """An English ``CHAPTER`` opener whose number and title are separate blocks.

        A two-column OCR often yields furniture ``CHAPTER``, a heading with the
        chapter name, and a text block with the number. Either block order
        occurs: the numeral may follow the name, or a left column may put the
        numeral first. A numeral ahead of the name only counts when OCR marks
        that block as furniture or a heading; a plain text block there is the
        running page number below a page-top ``CHAPTER`` header. A four-digit
        value is a year, not a chapter number. The single-block marker regex
        cannot see this opener, which would drop the first chapter and make
        later running headers start every chapter one page late.

        OCR also marks a running page number as ``furniture``, so a bare
        numeral beside ``CHAPTER`` can belong to the page rather than the
        chapter. ``page_numbers`` maps each page to its detected printed page
        number; a candidate that equals it is the page number, on either side
        of the name, and never becomes a chapter number. The exception is a
        chapter opener whose printed page happens to equal its number: the
        numbered first section (``1.1``) on the same page proves the numeral
        belongs to the chapter.
        """
        text = str(blocks[position].get("text") or "").strip()
        if text.casefold() != "chapter":
            return None
        name = ""
        number = ""
        image_near = any(
            cls._is_image_block(block) for block in blocks[position + 1 : position + 4]
        )
        skipping_panel = False
        examined = 0
        name_offset: int | None = None
        for offset, block in enumerate(blocks[position + 1 : position + 41], start=position + 1):
            examined += 1
            if not skipping_panel and examined > 3:
                break
            value = " ".join(str(block.get("text") or "").split())
            if not value:
                continue
            kind = str(block.get("kind") or "")
            if cls._is_panel_title(value):
                skipping_panel = True
                continue
            if not number and value.isdigit() and 1 <= len(value) <= 3:
                if cls._is_running_page_number(
                    value, kind, page_index, page_numbers
                ) and not cls._has_chapter_section(value, blocks):
                    continue
                # A designed numeral often arrives as an image block followed
                # by the same digit as text; that text digit is the chapter
                # number, not the page number the guard knows about.
                image_number = kind == "text" and any(
                    cls._is_image_block(block) for block in blocks[position + 1 : position + 3]
                )
                if kind == "text":
                    printed = (
                        None
                        if page_numbers is None or page_index is None
                        else page_numbers.get(page_index)
                    )
                    if printed is not None and int(value) == printed:
                        continue
                    if name or image_number:
                        number = value
                        continue
                    continue
                if name or kind in {"furniture", "heading"} or image_number:
                    number = value
                    continue
                # A leading text number is a page number, not a chapter number.
                continue
            if (
                not name
                and kind in {"furniture", "heading"}
                and len(value) <= 110
                and any(character.isalpha() for character in value)
                and "<img" not in value.casefold()
                and not cls._is_label_heading(value)
                and not cls._is_section_text(value)
                and not cls._SOURCE_FILE_NAME.fullmatch(value)
            ):
                name = cls._unglue_heading(value)
                name_offset = offset
        if not name:
            return None
        if name_offset is not None:
            name = cls._unglue_heading(cls._join_title_continuation(blocks, name_offset, name))
        if not number:
            # The chapter number itself is only an image. The panel and the
            # title below it are still a chapter boundary, so the chapter is
            # kept with a page-anchored key and its title.
            if image_near and page_index is not None:
                return (
                    f"chapter @{page_index}",
                    cls._unglue_heading(name),
                    name.casefold(),
                )
            return None
        title = cls._strip_chapter_page_number(f"{text} {number} {name}")
        return f"chapter {number}", title, name.casefold()

    @classmethod
    def _has_chapter_section(
        cls,
        number: str,
        blocks: Sequence[Mapping[str, Any]],
    ) -> bool:
        """Whether the page numbers a section as ``<chapter>.1``.

        A chapter opening page whose printed page number equals the chapter
        number (chapter 1 starting on page 1) otherwise looks like a running
        page number. Its first numbered section is chapter-level evidence that
        a mid-chapter running header does not have.
        """
        pattern = re.compile(rf"^{re.escape(number)}\.1(?![0-9])")
        return any(
            block.get("kind") == "heading" and pattern.match(str(block.get("text") or "").strip())
            for block in blocks
        )

    @classmethod
    def _is_exercise_title(cls, value: str) -> bool:
        """Whether a chapter-name tail is only an exercise heading.

        ``Exercises`` / ``Problems 3.4`` / ``习题`` name a section at the end
        of every chapter, so a running header that reads
        ``Chapter 2 Exercises`` is not a chapter opener. A real chapter can
        still be named after them -- ``第一章 习题参考答案`` is an answer key --
        so the match has to be the whole tail.
        """
        text = " ".join(str(value or "").split()).casefold()
        return bool(
            re.fullmatch(
                r"(?:exercises?|problems?|questions?)(?:\s*\d+(?:\.\d+)*)?"
                r"|(?:习题|练习|思考题)\s*\d*",
                text,
            )
        )

    @staticmethod
    def _chapter_name_key(value: str) -> str:
        """Duplicate-comparison key: case and OCR word spacing ignored."""
        return "".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())

    @staticmethod
    def _chinese_ordinal(value: str) -> int | None:
        """``二十一`` -> 21 for a ``第X章`` marker; ``None`` when unreadable."""
        digits = {
            "零": 0,
            "〇": 0,
            "一": 1,
            "二": 2,
            "两": 2,
            "三": 3,
            "四": 4,
            "五": 5,
            "六": 6,
            "七": 7,
            "八": 8,
            "九": 9,
        }
        units = {"十": 10, "百": 100}
        total = 0
        current = 0
        for character in value:
            if character.isdigit():
                current = int(character)
            elif character in digits:
                current = digits[character]
            elif character in units:
                total += (current or 1) * units[character]
                current = 0
            else:
                return None
        return total + current

    @classmethod
    def _chapter_ordinal(cls, title: str) -> int | None:
        """The printed chapter number of a catalog title, when it has one."""
        marker = cls._CHAPTER_EN_MARKER.match(title)
        if marker is not None:
            digits = re.search(r"\d+", marker.group(0))
            return int(digits.group(0)) if digits is not None else None
        marker = cls._CHAPTER_MARKER.match(title)
        if marker is None:
            return None
        value = marker.group(0)[1:-1]
        return int(value) if value.isdigit() else cls._chinese_ordinal(value)

    @classmethod
    def _chapter_run_is_noise(cls, titles: Sequence[str]) -> bool:
        """Whether a dense run of chapter heads reads as catalog debris.

        Anthologies legitimately open one titled poem or story per page, so a
        long run is only suspicious when the names themselves are debris:
        bare numbers, repeated running headers, or ordinals that do not
        increase while the pages do.
        """
        if not titles:
            return True
        keys = [cls._chapter_name_key(cls._title_without_chapter_number(title)) for title in titles]
        if len(set(keys)) * 2 < len(keys):
            return True
        numbers_only = sum(1 for key in keys if not key or key.isdigit())
        if numbers_only * 2 >= len(keys):
            return True
        ordinals = [cls._chapter_ordinal(title) for title in titles]
        pairs = [
            (before, after)
            for before, after in zip(ordinals, ordinals[1:])
            if before is not None and after is not None
        ]
        if len(pairs) >= 4:
            flat = sum(1 for before, after in pairs if after <= before)
            if flat * 2 > len(pairs):
                return True
        return False

    @classmethod
    def _longest_page_run(cls, chapters: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        """The longest run of chapter heads on consecutive pages."""
        ordered = sorted(chapters, key=lambda item: int(item["start_page"]))
        if not ordered:
            return []
        run = [ordered[0]]
        longest = list(run)
        for previous, current in zip(ordered, ordered[1:]):
            if int(current["start_page"]) - int(previous["start_page"]) <= 1:
                run.append(current)
            else:
                run = [current]
            if len(run) > len(longest):
                longest = list(run)
        return longest

    @classmethod
    def _is_clean_anthology_run(cls, chapters: Sequence[Mapping[str, Any]]) -> bool:
        """Whether most chapters open one per consecutive page under own names.

        An anthology or poetry collection legitimately starts a new, distinctly
        titled piece on each page. That shape is not the running-header debris
        the density rule hunts, so a clean consecutive run is exempt.
        """
        if len(chapters) < 5:
            return False
        longest = cls._longest_page_run(chapters)
        if len(longest) * 10 < len(chapters) * 8:
            return False
        if cls._chapter_run_is_noise([str(item.get("title") or "") for item in longest]):
            return False
        ordered = sorted(longest, key=lambda item: int(item["start_page"]))
        steps = list(zip(ordered, ordered[1:]))
        tracking = 0
        comparable = 0
        for previous, current in steps:
            before = cls._chapter_ordinal(str(previous.get("title") or ""))
            after = cls._chapter_ordinal(str(current.get("title") or ""))
            if before is None or after is None:
                continue
            comparable += 1
            page_step = int(current["start_page"]) - int(previous["start_page"])
            if page_step > 0 and after - before == page_step:
                tracking += 1
        # A run whose chapter numbers advance exactly with its pages is the
        # running folio read as a chapter opener, not an anthology.
        if comparable >= 4 and tracking * 2 > comparable:
            return False
        return True

    @classmethod
    def _catalog_is_trustworthy(
        cls,
        document: Mapping[str, Any],
        sections: Sequence[Mapping[str, Any]],
    ) -> bool:
        """Whether a chapter list is a catalog rather than catalogue debris.

        Only the chapter nodes matter; a section-only list is not judged. The
        gate rejects the shapes real books show:

        * a contents row that kept its dot leaders and printed page number;
        * five noise-shaped chapters on five consecutive pages in a book
          longer than 60 pages (running headers read as chapter openers; a
          short handout or a titled anthology legitimately opens one piece
          on every page);
        * more than half of the chapter numbers decreasing while the pages
          increase (a wrong page map, not a book in parts -- part-wise
          renumbering restarts a handful of times, not on most boundaries);
        * most chapter titles repeating (one running header per page);
        * more chapters than one per two pages over a long book, unless the
          chapters are one distinctly titled piece per consecutive page.

        A rejected catalog is returned as an empty one, which the reader shows
        as no source rather than as a wrong table of contents.
        """
        return cls._catalog_rejection_reason(document, sections) is None

    @classmethod
    def _catalog_rejection_reason(
        cls,
        document: Mapping[str, Any],
        sections: Sequence[Mapping[str, Any]],
    ) -> tuple[str, dict[str, int]] | None:
        """The rule that rejects a chapter list, with counts but no titles.

        Rule evaluation behind ``_catalog_is_trustworthy``; see its docstring
        for why each shape is debris. The caller logs the rule name and counts
        when it clears the catalog, so book text never reaches the log.
        """
        chapters = [
            item
            for item in sections
            if int(item.get("level") or 2) == 1 and item.get("start_page") is not None
        ]
        if len(chapters) < 2:
            return None
        titles = [str(item.get("title") or "") for item in chapters]
        counts = {"chapters": len(chapters)}
        leaders = sum(1 for title in titles if cls._TOC_LEADER.search(title))
        if leaders:
            return "toc_leaders", {**counts, "leaders": leaders}
        min_page = int(document.get("min_page", 0))
        max_page = int(document.get("max_page", min_page))
        pages = sorted(int(item["start_page"]) for item in chapters)
        # A ten-page handout opens a chapter on each of five consecutive
        # pages; only a long book lets this shape prove running headers.
        # Anthologies also open one titled piece per page, so the run has to
        # look like noise before it can clear the catalog.
        if max_page - min_page + 1 > _ONE_CHAPTER_PER_PAGE_MIN_PAGES:
            longest_run = cls._longest_page_run(chapters)
            if len(longest_run) >= 5 and cls._chapter_run_is_noise(
                [str(item.get("title") or "") for item in longest_run]
            ):
                return "chapter_per_page", {**counts, "run": len(longest_run)}
        ordinals = [cls._chapter_ordinal(title) for title in titles]
        pairs = [
            (before, after)
            for before, after in zip(ordinals, ordinals[1:])
            if before is not None and after is not None
        ]
        if len(pairs) >= 4:
            decreasing = sum(1 for before, after in pairs if after < before)
            if decreasing * 2 > len(pairs):
                return "decreasing_numbers", {
                    **counts,
                    "pairs": len(pairs),
                    "decreasing": decreasing,
                }
        keys = [cls._chapter_name_key(cls._title_without_chapter_number(title)) for title in titles]
        if len(set(keys)) * 2 < len(keys):
            return "repeated_titles", {**counts, "distinct": len(set(keys))}
        span = pages[-1] - pages[0] + 1
        span = max(span, max_page - min_page + 1)
        if span >= 40 and len(pages) * 2 > span and not cls._is_clean_anthology_run(chapters):
            return "chapters_too_dense", {**counts, "span": span}
        return None

    @classmethod
    def _chapter_opener_from_number(
        cls,
        blocks: Sequence[Mapping[str, Any]],
        page_index: int,
        page_numbers: Mapping[int, int] | None,
    ) -> tuple[str, str, str, bool] | None:
        """A chapter opener whose number OCR left as a bare text block.

        Two shapes occur in real books:

        * ``3`` / ``SYSTEM PROGRAMMING CONCEPTS`` -- the number is a text or
          furniture block and the title is the next heading;
        * ``1`` / ``CHAPTER`` / ``1 The Breadth and Depth of DSP`` -- the word
          ``CHAPTER`` and the title also arrive as text blocks.

        Both are weak on their own, so the number must be the first or second
        top block, must not be the printed page number, and must not be
        followed by a ``CHAPTER N`` running header (that layout is page
        number / running title / chapter marker).

        The last element says whether the page also prints the chapter's first
        section (``2.1 Environments``). That turns a bare numeral into strong
        evidence; without it the numeral is only a fallback.

        Two more layouts are rejected. A numeral *under* a page header
        (``Microelectronic Circuits`` above ``26``) is the printed page, not
        the chapter; and a figure plate happens to start with a numeral and a
        fragment heading but has no opening prose. So the numeral must not
        follow a title-shaped header, and the page must carry body text right
        after the title. A designed opener that stacks page number and chapter
        number (``31`` / ``2`` / ``The Internet Address Architecture``) keeps
        the second numeral.
        """
        listed = list(blocks[:6])
        positions = [0, 1]
        if (
            len(listed) > 1
            and re.fullmatch(r"\d{1,4}", str(listed[0].get("text") or "").strip())
            and re.fullmatch(r"\d{1,3}", str(listed[1].get("text") or "").strip())
        ):
            # Stacked numerals: the first is the printed page.
            positions = [1]
        for position in positions:
            if position >= len(listed):
                continue
            block = listed[position]
            kind = str(block.get("kind") or "")
            if kind not in {"text", "heading", "furniture"}:
                continue
            if position:
                previous = str(listed[position - 1].get("text") or "").strip()
                previous_kind = str(listed[position - 1].get("kind") or "")
                if (
                    previous_kind in {"text", "furniture", "heading"}
                    and any(character.isalpha() for character in previous)
                    and len(previous) <= 80
                    and cls._CHAPTER_EN_MARKER.fullmatch(previous) is None
                    and not cls._has_chapter_section(str(block.get("text") or "").strip(), blocks)
                ):
                    # A numeral under a page header is the printed folio
                    # (``Microelectronic Circuits`` above ``26``). The
                    # printed first section (``2.1 Environments``) proves
                    # otherwise.
                    continue
            number = str(block.get("text") or "").strip()
            if not re.fullmatch(r"\d{1,3}", number) or int(number) > 99:
                continue
            number_is_page = cls._is_running_page_number(number, kind, page_index, page_numbers)
            if number_is_page and not cls._has_chapter_section(number, blocks):
                # A chapter 1 opening on printed page 1 is indistinguishable
                # from a page number until the title is seen; a heading title
                # (``1`` / ``HISTORY AND STANDARDS``) or the ``CHAPTER`` word
                # is that evidence. A furniture page number keeps the guard.
                if kind == "furniture":
                    continue
            following = listed[position + 1 : position + 4]
            if any(
                cls._CHAPTER_EN_MARKER.match(str(item.get("text") or "").strip())
                for item in following
            ):
                continue
            # ``2.1 Introduction`` under the numeral is proof that this page
            # opens chapter 2, so the title may itself be plain text.
            numbered_section = cls._has_chapter_section(number, blocks)
            saw_chapter_word = False
            title_parts: list[str] = []
            title_offset: int | None = None
            for inner, item in enumerate(listed[position + 1 : position + 6], start=position + 1):
                value = " ".join(str(item.get("text") or "").split())
                if not value:
                    continue
                if cls._is_panel_title(value):
                    continue
                item_kind = str(item.get("kind") or "")
                if value.casefold() == "chapter":
                    saw_chapter_word = True
                    continue
                if value.isdigit():
                    if title_parts:
                        break
                    continue
                if (
                    item_kind not in {"text", "heading", "furniture"}
                    or not any(character.isalpha() for character in value)
                    or cls._PAGE_ONLY.fullmatch(value)
                    or cls._is_chapter_text(value)
                    or cls._is_section_text(value)
                    or "<img" in value.casefold()
                    or cls._is_label_heading(value)
                ):
                    if title_parts:
                        break
                    continue
                if re.match(r"^\d{1,2}\.\d", value):
                    # A numbered section ends the chapter title.
                    break
                if item_kind != "heading" and not saw_chapter_word and not numbered_section:
                    return None
                if number_is_page and item_kind != "heading":
                    return None
                if len(value) > 120:
                    return None
                title_parts.append(value)
                title_offset = inner
                if item_kind == "heading":
                    break
            if not title_parts:
                continue
            title = re.sub(rf"^{re.escape(number)}\s+", "", " ".join(title_parts)).strip()
            if title_offset is not None:
                title = cls._join_title_continuation(listed, title_offset, title)
            if saw_chapter_word:
                # ``35`` / ``CHAPTER`` / ``3 ADC and DAC``: the first
                # number is the printed page, the second the chapter.
                leading = re.match(r"^(\d{1,3})\s+(\S.*)$", title)
                if leading is not None:
                    number = leading.group(1)
                    title = leading.group(2).strip()
            if number_is_page and kind == "text" and not (saw_chapter_word or numbered_section):
                # A text numeral that matches the printed folio is the page
                # number, even when the heading below it is title-shaped.
                continue
            title = cls._unglue_heading(title)
            if not title or cls._is_exercise_title(title):
                continue
            if not any(
                str(item.get("kind") or "") == "text"
                and len(" ".join(str(item.get("text") or "").split())) > 40
                for item in listed[position + 1 : position + 6]
            ):
                # A chapter page opens with running prose. A plate of figure
                # labels that starts with a numeral does not.
                continue
            return (
                f"chapter {number}",
                f"Chapter {number} {title}",
                title.casefold(),
                numbered_section,
            )
        return None

    @classmethod
    def _is_running_page_number(
        cls,
        value: str,
        kind: str,
        page_index: int | None,
        page_numbers: Mapping[int, int] | None,
    ) -> bool:
        """Whether a bare numeral is the printed page number of its page.

        The document-wide map is preferred because it carries the front-matter
        offset and also covers a folio OCR left as a plain ``text`` block;
        without enough pages to model pagination, a ``furniture``/``heading``
        numeral within one of the physical page number is treated as a page
        number too. A ``text`` numeral outside the map stays available for the
        bare-number opener shape below.
        """
        if page_index is None:
            return False
        numeral = int(value)
        printed = page_numbers.get(page_index) if page_numbers else None
        if printed is not None:
            return numeral == printed
        if kind not in {"furniture", "heading"}:
            return False
        return abs(numeral - (page_index + 1)) <= 1

    @classmethod
    def _running_page_numbers(
        cls,
        pages: Sequence[Mapping[str, Any]],
    ) -> dict[int, int]:
        """Printed page numbers OCR leaves as bare top/bottom numerals.

        A single bare numeral is ambiguous: a designed chapter numeral can be
        furniture or plain text too. Only a value that keeps the same offset
        from its page index across many pages (the front-matter offset) proves
        pagination. The map is then read by ``_split_chapter_opener`` and
        ``_chapter_opener_from_number`` to keep running page numbers out of
        the chapter list.
        """
        candidates: list[tuple[int, list[int]]] = []
        for page in pages:
            index = int(page["page_index"])
            blocks = list(page.get("blocks") or ())
            values: list[int] = []
            for position, block in enumerate(blocks):
                if block.get("kind") not in {"furniture", "heading", "text"}:
                    continue
                text = str(block.get("text") or "").strip()
                if not cls._BARE_PAGE_NUMBER.fullmatch(text):
                    continue
                if (
                    position < _CHAPTER_HEAD_BLOCKS
                    or position >= len(blocks) - _CHAPTER_HEAD_BLOCKS
                ):
                    values.append(int(text))
            if values:
                candidates.append((index, values))
        if len(candidates) < 2:
            return {}
        offsets = Counter(value - index for index, values in candidates for value in values)
        offset, votes = offsets.most_common(1)[0]
        # Running page numbers appear on most body pages; a handful of
        # coincidental numerals (chapter openers, list items) must not model
        # pagination on their own.
        if votes < max(5, len(pages) // 10):
            return {}
        return {index: index + offset for index, values in candidates if index + offset in values}

    @classmethod
    def _image_number_chapter(
        cls,
        blocks: Sequence[Mapping[str, Any]],
        following_blocks: Sequence[Mapping[str, Any]],
    ) -> tuple[str, str, str] | None:
        """A chapter whose number survives only as art, confirmed by its header.

        Some designs set ``CHAPTER`` and the numeral as one image above the
        title; others print the title alone as a display line. Nothing on the
        opening page says which chapter it is, but every later page carries it
        in the running header (``130 System V Message Queues Chapter 6``). So
        the page head must be the title (behind the number art at most), the
        page must open with prose, and the *next* page's running header must
        repeat that title right before ``Chapter N``.
        """
        title = ""
        for position, block in enumerate(list(blocks[:3])):
            kind = str(block.get("kind") or "")
            if kind == "image":
                continue
            if kind in {"heading", "furniture"} or (kind == "text" and position < 2):
                title = " ".join(str(block.get("text") or "").split())
                break
            if kind not in {"text"}:
                return None
            return None
        if not title or len(title) > 60:
            return None
        if re.search(r"(?:chapter|chap\.?)\s*\d{1,3}\s*$", title, re.IGNORECASE):
            # A running header, not a title.
            return None
        if not title or cls._is_chapter_text(title) or cls._is_section_text(title):
            return None
        if cls._is_label_heading(title) or cls._is_exercise_title(title):
            return None
        if not any(
            str(block.get("kind") or "") == "text"
            and len(" ".join(str(block.get("text") or "").split())) > 40
            for block in blocks[:6]
        ):
            return None
        for block in list(following_blocks[:4]):
            header = " ".join(str(block.get("text") or "").split())
            marker = re.search(r"(?:chapter|chap\.?)\s*(\d{1,3})\s*$", header, re.IGNORECASE)
            if marker is None:
                continue
            prefix = re.sub(r"^\d{1,4}\s+", "", header[: marker.start()]).strip()
            if not prefix or cls._chapter_name_key(prefix) != cls._chapter_name_key(title):
                continue
            name = title.casefold()
            return (
                f"chapter {marker.group(1)}",
                cls._unglue_heading(f"Chapter {marker.group(1)} {title}"),
                name,
            )
        return None

    @classmethod
    def _chapter_heads(
        cls,
        pages: Sequence[Mapping[str, Any]],
        toc_pages: set[int],
        back_matter: int | None = None,
    ) -> list[dict[str, Any]]:
        """Body chapter start pages outside the table of contents.

        Evidence comes from a page-top block: a heading carrying a full
        ``第X章 名称`` / ``Chapter N Name`` title, a bare marker followed by a
        ``furniture``/``heading`` name block, or a bare marker alone. A marker
        repeats as a running header on every page of its chapter and carries
        an increasing page number, so the dedupe key is the marker itself
        (``第一章`` / ``chapter 2``) and not the full title. The earliest page
        wins, and the strongest evidence on it supplies the title. Markers are
        keyed by their ordinal, so the same chapter number in another script
        does not split into two chapters.

        English ``Chapter N`` nodes keep their first body page only. A Chinese
        ``第X章`` that reappears far away under a different title is a real
        chapter of another part and stays; the same marker with the same name
        keeps its first page.
        """
        evidence: dict[str, list[dict[str, Any]]] = {}
        page_numbers = cls._running_page_numbers(pages)
        marker_aliases: dict[str, str] = {}
        ordered_pages = sorted(pages, key=lambda item: int(item["page_index"]))
        for order, page in enumerate(ordered_pages):
            index = int(page["page_index"])
            if index in toc_pages:
                continue
            if back_matter is not None and index >= back_matter:
                continue
            blocks = list(page.get("blocks") or ())
            page_marker_keys: dict[int, str] = {}
            # A page whose head lists several chapters is a front-matter
            # "changes in this edition" or part-opener list, not a chapter
            # opener. The real openers carry their own page and are read
            # later; keeping the list page would date every chapter to the
            # front matter.
            top_markers: set[int] = set()
            for top_position, top_block in enumerate(blocks[:_CHAPTER_HEADING_BLOCKS]):
                top_text = " ".join(str(top_block.get("text") or "").split())
                if not top_text:
                    continue
                if top_block.get("kind") not in {"heading", "furniture"}:
                    # A front-matter ``Contents at a glance`` list is plain
                    # text: several ``Chapter N`` lines stacked at the page
                    # top. Only a block that is nothing but the marker counts;
                    # body prose may start with ``第1章`` as a cross reference.
                    if top_block.get("kind") != "text" or not cls._is_chapter_start(
                        top_block, top_position
                    ):
                        continue
                # Count the chapter number, not the marker spelling: a
                # bilingual opener prints ``第一章`` and ``Chapter 1`` for the
                # same chapter, and must not look like a two-chapter list.
                top_ordinal = cls._chapter_ordinal(top_text)
                if top_ordinal is not None:
                    top_markers.add(top_ordinal)
            if len(top_markers) >= 2:
                continue
            image_opener = cls._image_number_chapter(
                blocks,
                (ordered_pages[order + 1].get("blocks") or ())
                if order + 1 < len(ordered_pages)
                else (),
            )
            if image_opener is not None:
                key, title, name = image_opener
                key = cls._dedupe_page_marker_key(key, title, page_marker_keys, marker_aliases)
                evidence.setdefault(key, []).append(
                    {
                        "page_index": index,
                        "marker": key,
                        "title": title,
                        "name": name,
                        "tier": 0,
                        "numeric": False,
                        "blind": key.startswith("chapter @"),
                    }
                )
                continue
            numeric_opener = cls._chapter_opener_from_number(blocks, index, page_numbers)
            if numeric_opener is not None:
                key, title, name, confirmed = numeric_opener
                key = cls._dedupe_page_marker_key(key, title, page_marker_keys, marker_aliases)
                evidence.setdefault(key, []).append(
                    {
                        "page_index": index,
                        "marker": key,
                        "title": title,
                        "name": name,
                        "tier": 0,
                        "numeric": True,
                        "confirmed": confirmed,
                        "blind": False,
                    }
                )
                continue
            for position, block in enumerate(blocks):
                text = str(block.get("text") or "").strip()
                if not text:
                    continue
                kind = str(block.get("kind") or "")
                # A designed ``CHAPTER 1`` line sometimes reaches OCR as a
                # plain text block. Only the page-top copy counts, and the
                # line has to be the whole opener: a text block inside the
                # body that merely starts with the words is prose.
                if not cls._is_chapter_start(block, position):
                    continue
                marker = cls._CHAPTER_MARKER.match(text) or cls._CHAPTER_EN_MARKER.match(text)
                if marker is None:
                    opener = cls._split_chapter_opener(
                        blocks,
                        position,
                        page_index=index,
                        page_numbers=page_numbers,
                    )
                    if opener is None:
                        continue
                    key, title, name = opener
                    tier = 0 if kind == "heading" else 1
                else:
                    key = cls._chapter_marker_key(text)
                    if key is None:
                        continue
                    rest = text[marker.end() :].lstrip(" |、:：·.,，—-")
                    if rest:
                        if (
                            cls._is_exercise_title(rest)
                            or "<img" in rest.casefold()
                            or cls._is_label_heading(rest)
                        ):
                            continue
                        title = cls._unglue_heading(
                            cls._strip_chapter_page_number(
                                cls._normalize_heading(f"{text[: marker.end()]} {rest}"),
                                kind=kind,
                                page_index=index,
                                page_numbers=page_numbers,
                            )
                        )
                        name = title[marker.end() :].strip().casefold()
                        tier = 0 if kind == "heading" else 1
                    else:
                        name = cls._chapter_name_after(
                            blocks,
                            position,
                            page_index=index,
                            page_numbers=page_numbers,
                        )
                        title = f"{text} {name}".strip() if name else text
                        title = cls._strip_chapter_page_number(
                            title,
                            kind=kind,
                            page_index=index,
                            page_numbers=page_numbers,
                        )
                        name = name.casefold() if name else ""
                        tier = 1 if name else 2
                if not 2 <= len(title) <= 120:
                    continue
                key = cls._dedupe_page_marker_key(key, title, page_marker_keys, marker_aliases)
                evidence.setdefault(key, []).append(
                    {
                        "page_index": index,
                        "marker": key,
                        "title": title,
                        "name": name,
                        "tier": tier,
                        "numeric": False,
                        "blind": key.startswith("chapter @"),
                    }
                )
        primaries: dict[str, dict[str, Any]] = {}
        for key, items in evidence.items():
            # A bare number in front of a heading is a guess unless the page
            # also prints the chapter's first section (``2.1 Environments``).
            # A guess only counts when the chapter has no other evidence at
            # all: a feature box can open a page with ``Chapter 7 二、…`` while
            # the real chapter marker sits later in the book.
            candidates = [
                item for item in items if not item.get("numeric") or item.get("confirmed")
            ] or items
            first_page = min(item["page_index"] for item in candidates)
            primaries[key] = min(
                (item for item in candidates if item["page_index"] == first_page),
                key=lambda item: (item["tier"], item["title"].casefold()),
            )
        ordered_primaries = sorted(primaries.values(), key=lambda item: item["page_index"])
        structural: list[tuple[str, int]] = [
            (item["marker"], item["page_index"]) for item in ordered_primaries
        ]
        heads: list[dict[str, Any]] = []
        kept_names_global: set[str] = {
            cls._chapter_name_key(item["name"]) for item in ordered_primaries if item["name"]
        }
        for item in ordered_primaries:
            heads.append(
                {
                    "page_index": item["page_index"],
                    "title": item["title"],
                    "blind": bool(item.get("blind")),
                }
            )
            if not cls._CHAPTER_MARKER.match(str(item["title"])) or not item["name"]:
                continue
            previous_page = item["page_index"]
            kept_names = {cls._chapter_name_key(item["name"])}
            for candidate in sorted(
                evidence[item["marker"]], key=lambda entry: entry["page_index"]
            ):
                if candidate["page_index"] <= previous_page:
                    continue
                candidate_name = cls._chapter_name_key(candidate["name"])
                if not candidate_name or candidate_name in kept_names:
                    continue
                if candidate_name in kept_names_global:
                    continue
                if candidate["page_index"] - previous_page < _CHAPTER_DUPLICATE_MIN_PAGE_GAP:
                    continue
                # Another chapter has to start in between: that is what a new
                # part looks like. A summary heading late in the same chapter
                # has no such marker in between and stays out.
                if not any(
                    marker != item["marker"] and previous_page < page < candidate["page_index"]
                    for marker, page in structural
                ):
                    continue
                heads.append(
                    {
                        "page_index": candidate["page_index"],
                        "title": candidate["title"],
                        "blind": bool(candidate.get("blind")),
                    }
                )
                structural.append((candidate["marker"], candidate["page_index"]))
                kept_names.add(candidate_name)
                previous_page = candidate["page_index"]
        heads.sort(key=lambda item: item["page_index"])
        heads = cls._drop_duplicate_heads(heads)
        heads = cls._drop_out_of_order_bare_heads(heads)
        return cls._number_blind_chapters(heads)

    @staticmethod
    def _title_without_marker(title: str) -> str:
        """The name part of an English ``Chapter N`` title."""
        match = re.match(r"^(?:chapter|chap\.?)\s*\d{1,3}\b[\s•·:–—-]*", title, re.IGNORECASE)
        return title[match.end() :] if match is not None else title

    @classmethod
    def _title_without_chapter_number(cls, title: str) -> str:
        """The name part of a numbered title, English or Chinese."""
        text = " ".join(str(title or "").split())
        return cls._CHAPTER_NUMBER_PREFIX.sub("", text, count=1).strip() or text

    @staticmethod
    def _append_unique_title(base: str, extra: str) -> str:
        """Append ``extra`` to ``base`` without repeating its leading words.

        A numbered running header may repeat a truncated name (``Chapter 9
        Alpha Analysis``) before the fuller part title (``Alpha Analysis
        Extended``). Joining the two must not print ``Alpha Analysis`` twice.
        """
        base_text = " ".join(str(base or "").split())
        extra_text = " ".join(str(extra or "").split())
        if not extra_text or extra_text.casefold() in base_text.casefold():
            return base_text
        folded_base = base_text.casefold()
        folded_extra = extra_text.casefold()
        overlap = 0
        for size in range(min(len(base_text), len(extra_text)), 0, -1):
            if folded_base.endswith(folded_extra[:size]):
                overlap = size
                break
        raw_remainder = extra_text[overlap:]
        remainder = raw_remainder.strip()
        if not remainder:
            return base_text
        if overlap and base_text[-1:].isalnum() and raw_remainder[:1].isalnum():
            # A mid-word overlap only happens when one name is truncated
            # (``No`` + ``Noise``); join the pieces into one word.
            return f"{base_text}{remainder}"
        return f"{base_text} {remainder}"

    @classmethod
    def _drop_duplicate_heads(cls, heads: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Merge a title-only opener with the same chapter's numbered header.

        When OCR leaves the chapter number as art, the opener is recorded with
        its title but no ordinal, and the next page's running header repeats
        the title right before ``Chapter N``. If the two names match (one may
        be truncated by the running header), keep one node: the longer name
        plus the ordinal the other node carries.
        """
        kept: list[dict[str, Any]] = []
        for item in heads:
            if not kept:
                kept.append(dict(item))
                continue
            previous = kept[-1]
            gap = int(item["page_index"]) - int(previous["page_index"])
            old_key = cls._chapter_name_key(cls._title_without_marker(previous["title"]))
            new_key = cls._chapter_name_key(cls._title_without_marker(item["title"]))
            if 0 < gap <= 3 and old_key and new_key:
                short, long = sorted((old_key, new_key), key=len)
                same = old_key == new_key or (len(short) >= 12 and long.startswith(short))
                old_ordinal = cls._chapter_ordinal(previous["title"])
                new_ordinal = cls._chapter_ordinal(item["title"])
                if same and not (
                    old_ordinal is not None
                    and new_ordinal is not None
                    and old_ordinal != new_ordinal
                ):
                    if previous.get("blind") and new_ordinal is not None:
                        # The image-numbered opener is the real chapter page;
                        # take the ordinal and the long name from both nodes.
                        merged = dict(previous)
                        merged["title"] = f"Chapter {new_ordinal} {previous['title']}"
                        merged["blind"] = False
                    elif new_ordinal is not None:
                        # A numbered running header outranks a preceding
                        # part-title page that repeats the chapter name.
                        merged = dict(item)
                        if len(old_key) > len(new_key):
                            merged["title"] = cls._append_unique_title(
                                merged["title"],
                                cls._title_without_marker(previous["title"]),
                            )
                    else:
                        merged = dict(previous if len(old_key) >= len(new_key) else item)
                    kept[-1] = merged
                    continue
            kept.append(dict(item))
        return kept

    @classmethod
    def _drop_out_of_order_bare_heads(cls, heads: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop a bare ``Chapter N`` that breaks the printed chapter sequence.

        A running header printed above a page of the previous chapter can read
        as an opener. When the node carries no title of its own and a later
        chapter with a lower number already exists, the number is a scan error.
        Named chapters are never dropped this way: a course reader may print
        its chapters out of order on purpose.
        """
        bare = re.compile(
            r"(?:chapter|chap\.?)\s*\d{1,3}|第\s*[一二三四五六七八九十百零〇两\d]+\s*章",
            re.IGNORECASE,
        )
        values = [dict(item) for item in heads]
        ordinals = [cls._chapter_ordinal(item["title"]) for item in values]
        kept: list[dict[str, Any]] = []
        for position, item in enumerate(values):
            ordinal = ordinals[position]
            if (
                ordinal is not None
                and bare.fullmatch(item["title"].strip())
                and any(later is not None and later < ordinal for later in ordinals[position + 1 :])
            ):
                continue
            kept.append(item)
        return kept

    @classmethod
    def _number_blind_chapters(cls, heads: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Give image-only chapter openers the number their neighbours imply.

        A chapter whose number survives only as an image has a title and a
        page but no ordinal. When the numbered chapters on both sides leave
        exactly one number per blind chapter between them, that number is not
        a guess. An ambiguous run keeps the plain title.
        """
        values = [dict(item) for item in heads]
        ordinals = [
            None if item.get("blind") else cls._chapter_ordinal(str(item.get("title")))
            for item in values
        ]
        position = 0
        while position < len(values):
            if not values[position].get("blind"):
                position += 1
                continue
            end = position
            while end < len(values) and values[end].get("blind"):
                end += 1
            previous = next(
                (
                    ordinals[index]
                    for index in range(position - 1, -1, -1)
                    if ordinals[index] is not None
                ),
                None,
            )
            following = next(
                (
                    ordinals[index]
                    for index in range(end, len(values))
                    if ordinals[index] is not None
                ),
                None,
            )
            count = end - position
            if previous is not None and following is not None and following - previous - 1 == count:
                for offset in range(count):
                    number = previous + 1 + offset
                    item = values[position + offset]
                    item["title"] = f"Chapter {number} {item['title']}"
            position = end
        return values

    @classmethod
    def _cached_structure(
        cls,
        cache_root: Path,
        document_key: str,
        source_digest: str,
        engine: str | None = None,
        parser_signature: str | None = None,
    ) -> dict[str, Any]:
        """Headings, TOC pages and chapter heads of a cached parse artifact."""
        path = OcrAdapterRegistry.find_cached(cache_root, source_digest, engine, parser_signature)
        if path is None:
            return cls._empty_structure(document_key)
        try:
            stat = path.stat()
        except OSError:
            return cls._empty_structure(document_key)
        key = (source_digest, str(path), stat.st_size, stat.st_mtime_ns)
        cached = cls._heading_cache.get(key)
        if cached is not None:
            return cached
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls._empty_structure(document_key)
        source_name = (
            str((payload.get("source") or {}).get("file_name") or document_key)
            if isinstance(payload, dict)
            else document_key
        )
        raw_pages = payload.get("pages") if isinstance(payload, dict) else None
        headings: list[dict[str, Any]] = []
        pages: list[dict[str, Any]] = []
        for page in raw_pages or []:
            if not isinstance(page, dict) or type(page.get("page_index")) is not int:
                continue
            blocks: list[dict[str, Any]] = []
            for block in page.get("blocks") or []:
                if not isinstance(block, dict):
                    continue
                text = cls._normalize_heading(block.get("text"))
                kind = str(block.get("kind") or "")
                blocks.append(
                    {
                        "kind": kind,
                        "text": text,
                        "raw": str(block.get("text") or "") if kind == "text" else text,
                        # OCR keeps TOC table rows only in ``table_html``; the
                        # cell text is what tells a contents page from a
                        # data table.
                        "table_html": (
                            str(block.get("table_html") or "") if kind == "table" else ""
                        ),
                    }
                )
                if kind == "heading" and text:
                    headings.append(
                        {
                            "page_index": int(page["page_index"]),
                            "title": text,
                            "heading_level": block.get("heading_level"),
                            "file_name": source_name,
                        }
                    )
            pages.append({"page_index": int(page["page_index"]), "blocks": blocks})
        toc_pages = cls._toc_page_indexes(pages)
        back_matter = cls._back_matter_start(pages)
        structure = {
            "file_name": source_name,
            "headings": headings,
            "toc_pages": tuple(sorted(toc_pages)),
            "back_matter": back_matter,
            "chapters": cls._chapter_heads(pages, toc_pages, back_matter),
        }
        cls._heading_cache[key] = structure
        return structure

    @classmethod
    def _cached_headings(
        cls,
        cache_root: Path,
        document_key: str,
        source_digest: str,
        engine: str | None = None,
        parser_signature: str | None = None,
    ) -> list[dict[str, Any]]:
        return list(
            cls._cached_structure(
                cache_root, document_key, source_digest, engine, parser_signature
            )["headings"]
        )

    @classmethod
    def _cached_layout(
        cls,
        cache_root: Path,
        document_key: str,
        source_digest: str,
        engine: str | None = None,
        parser_signature: str | None = None,
    ) -> dict[str, Any]:
        structure = cls._cached_structure(
            cache_root, document_key, source_digest, engine, parser_signature
        )
        return {
            "toc_pages": set(structure.get("toc_pages") or ()),
            "back_matter": structure.get("back_matter"),
            "chapters": list(structure.get("chapters") or ()),
        }

    @classmethod
    def _parse_state(
        cls,
        cache_root: Path,
        document: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Cheap fingerprint of the parse cache the catalog was built from.

        Name + size + mtime of the cache file found for the document; an absent
        file is recorded as an empty name. Comparing it tells a stale catalog
        (built before the headings were imported) from a stable one.
        """
        try:
            path = OcrAdapterRegistry.find_cached(
                cache_root,
                str(document["source_digest"]),
                document.get("engine"),
                document.get("parser_signature"),
            )
        except OSError:
            path = None
        if path is None:
            return {"file": "", "size": 0, "mtime_ns": 0}
        try:
            stat = path.stat()
        except OSError:
            return {"file": "", "size": 0, "mtime_ns": 0}
        return {
            "file": path.name,
            "size": int(stat.st_size),
            "mtime_ns": int(stat.st_mtime_ns),
        }

    @classmethod
    def _document_catalog_path(cls, storage_dir: Path, document_key: str) -> Path:
        """The per-document TOC file; the key itself never touches the path."""
        hashed = hashlib.sha256(str(document_key).encode("utf-8")).hexdigest()
        return Path(storage_dir) / f"{_DOCUMENT_CATALOG_PREFIX}{hashed}.json"

    @classmethod
    def _document_row(cls, kb_dir: Path, document_key: str) -> dict[str, Any] | None:
        """Return the current source digest for one indexed document.

        The inventory is sufficient for freshness checks; passage metadata is
        read only when the catalog itself is built.
        """
        kb_dir = Path(kb_dir)
        entries = [
            item
            for item in read_document_inventory(kb_dir)
            if str(item["document_key"]) == str(document_key)
        ]
        if not entries:
            return None
        version = entries[0]["versions"][0]
        return {
            "source_digest": str(version["source_digest"]),
        }

    @classmethod
    def document_catalog_state(
        cls,
        resource: Any,
        document_key: str,
        paths: tuple[Path, Path, Path] | None = None,
        *,
        markdown: bool,
        inventory_row: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Every freshness input of one document's persisted TOC, or ``None``.

        ``None`` means the document is not indexed (or its library cannot be
        read), so there is nothing to serve from a file. Callers treat a read
        failure as a cache miss rather than as a route failure. ``paths`` lets
        a caller that already resolved the library pass its ``_paths`` tuple in
        instead of resolving the service storage twice.
        """
        kb_root, _storage_dir, cache_root = paths or cls._paths(resource)
        kb_dir = cls._kb_dir(resource) or Path(kb_root)
        row = inventory_row or cls._document_row(kb_dir, document_key)
        if row is None:
            return None
        record = read_parse_signatures(cls._parse_storage_dir(kb_dir)).get(str(document_key)) or {}
        parser_signature = ""
        engine = None
        if record.get("source_digest") == row["source_digest"]:
            engine = record.get("engine") or None
            parser_signature = str(record.get("parser_signature") or "")
        parse_state = (
            None
            if markdown
            else cls._parse_state(
                cache_root,
                {
                    "source_digest": row["source_digest"],
                    "engine": engine,
                    "parser_signature": parser_signature or None,
                },
            )
        )
        return {
            "document_key": str(document_key),
            "source_digest": row["source_digest"],
            "markdown": markdown,
            "parser_signature": parser_signature,
            "parse_state": parse_state,
        }

    @classmethod
    def _decode_document_sections(
        cls,
        raw_sections: Any,
    ) -> tuple[dict[str, Any], ...] | None:
        """Validate the persisted reader sections, ``None`` when malformed."""
        if not isinstance(raw_sections, list) or len(raw_sections) > _MAX_DOCUMENT_SECTIONS:
            return None
        sections: list[dict[str, Any]] = []
        for item in raw_sections:
            if not isinstance(item, Mapping):
                return None
            title = item.get("title")
            level = item.get("level")
            start_page = item.get("start_page")
            end_page = item.get("end_page")
            locator_kind = item.get("locator_kind")
            if (
                not isinstance(title, str)
                or not title.strip()
                or type(level) is not int
                or level not in {1, 2}
                or not isinstance(locator_kind, str)
                or not locator_kind
            ):
                return None
            if start_page is None and end_page is None and locator_kind == "section":
                pass
            elif (
                type(start_page) is not int
                or type(end_page) is not int
                or start_page < 0
                or end_page < start_page
            ):
                return None
            section = {
                "title": title,
                "start_page": start_page,
                "end_page": end_page,
                "locator_kind": locator_kind,
                "level": level,
            }
            if isinstance(item.get("source"), str) and item.get("source"):
                section["source"] = str(item["source"])
            sections.append(section)
        return tuple(sections)

    @classmethod
    def _decode_catalog_document(
        cls,
        raw_document: Any,
        state: Mapping[str, Any],
    ) -> TreeDocument | None:
        """Validate the sampled tree document stored beside the reader sections."""
        if not isinstance(raw_document, Mapping):
            return None
        file_name = raw_document.get("file_name")
        min_page = raw_document.get("min_page")
        max_page = raw_document.get("max_page")
        raw_sections = raw_document.get("sections")
        if (
            not isinstance(file_name, str)
            or not file_name
            or not cls._page_range_is_valid(min_page, max_page)
            or not isinstance(raw_sections, list)
        ):
            return None
        sections: list[TreeSection] = []
        for item in raw_sections:
            if not isinstance(item, Mapping):
                return None
            title = item.get("title")
            start_page = item.get("start_page")
            end_page = item.get("end_page")
            locator_kind = item.get("locator_kind", "page")
            level = item.get("level", 2)
            if not cls._section_is_valid(
                title,
                start_page,
                end_page,
                locator_kind,
                level,
                min_page=min_page,
                max_page=max_page,
            ):
                return None
            sections.append(
                TreeSection(
                    title=title,
                    start_page=start_page,
                    end_page=end_page,
                    locator_kind=locator_kind,
                    level=level,
                )
            )
        return TreeDocument(
            document_key=str(state["document_key"]),
            source_digest=str(state["source_digest"]),
            file_name=file_name,
            min_page=min_page,
            max_page=max_page,
            sections=tuple(sections),
            parse_state=state.get("parse_state"),
        )

    @classmethod
    def _load_document_catalog(
        cls,
        storage_dir: Path,
        state: Mapping[str, Any],
    ) -> DocumentSectionCatalog | None:
        """The persisted TOC when every freshness input still matches."""
        path = cls._document_catalog_path(storage_dir, str(state["document_key"]))
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, Mapping):
            return None
        if (
            payload.get("format") != _DOCUMENT_CATALOG_VERSION
            or payload.get("catalog_version") != _CATALOG_VERSION
            or payload.get("rule_version") != _CATALOG_RULE_VERSION
            or payload.get("document_key") != state["document_key"]
            or payload.get("source_digest") != state["source_digest"]
            or payload.get("markdown") is not state["markdown"]
            or str(payload.get("parser_signature") or "") != state["parser_signature"]
            or payload.get("parse_state") != state["parse_state"]
        ):
            return None
        sections = cls._decode_document_sections(payload.get("sections"))
        document = cls._decode_catalog_document(payload.get("document"), state)
        truncated = payload.get("truncated")
        if sections is None or document is None or not isinstance(truncated, bool):
            return None
        return DocumentSectionCatalog(document, sections, truncated)

    @classmethod
    def cached_document_sections(
        cls,
        resource: Any,
        document_key: str,
    ) -> DocumentSectionCatalog | None:
        """Read the persisted complete TOC first, ``None`` on a miss.

        Stale, unreadable or malformed files are misses: the caller rebuilds
        and overwrites them. This path only reads one document's index row,
        the parse signatures and one small JSON file, so the reader route can
        answer without a worker thread.
        """
        try:
            paths = cls._paths(resource)
            path = cls._document_catalog_path(paths[1], document_key)
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            if not isinstance(payload, Mapping):
                return None
            kb_dir = cls._kb_dir(resource) or Path(paths[0])
            row = cls._document_row(kb_dir, document_key)
            if row is None or payload.get("source_digest") != row["source_digest"]:
                return None
            markdown = payload.get("markdown")
            if not isinstance(markdown, bool):
                return None
            state = cls.document_catalog_state(
                resource,
                document_key,
                paths,
                markdown=markdown,
                inventory_row=row,
            )
            if state is None:
                return None
            return cls._load_document_catalog(paths[1], state)
        except Exception:  # noqa: BLE001 - a cache read never fails a reader
            logger.debug("book catalog cache read failed for %r", document_key, exc_info=True)
            return None

    @classmethod
    def forget_document_catalog(cls, resource: Any, document_key: str) -> None:
        """Drop one document's persisted reader TOC, best effort.

        Deleting a book must not leave its chapter list servable from disk.
        The file is keyed by a hash of ``document_key`` so the key itself is
        never joined to a path. A missing library or version is not an error:
        there is no file to remove.
        """
        try:
            _kb_root, storage_dir, _cache_root = cls._paths(resource)
            cls._document_catalog_path(storage_dir, document_key).unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - deletion must not fail on cache cleanup
            logger.debug("book catalog cache delete failed for %r", document_key, exc_info=True)

    @classmethod
    def _store_document_catalog(
        cls,
        resource: Any,
        catalog: DocumentSectionCatalog,
    ) -> None:
        """Persist one built TOC atomically; a write failure is not an error."""
        try:
            paths = cls._paths(resource)
            # The build path records no parse-cache fingerprint exactly for
            # section-located (markdown) documents, so this mirrors its choice.
            markdown = catalog.document.parse_state is None
            state = cls.document_catalog_state(
                resource,
                catalog.document.document_key,
                paths,
                markdown=markdown,
            )
            if (
                state is None
                or state["source_digest"] != catalog.document.source_digest
                or state["parse_state"] != catalog.document.parse_state
            ):
                # The index or parse cache changed while this build ran; the
                # result describes the previous inputs and must not be
                # persisted under the new fingerprint.
                return
            payload = {
                "format": _DOCUMENT_CATALOG_VERSION,
                "catalog_version": _CATALOG_VERSION,
                "rule_version": _CATALOG_RULE_VERSION,
                "document_key": state["document_key"],
                "source_digest": state["source_digest"],
                "markdown": state["markdown"],
                "parser_signature": state["parser_signature"],
                "parse_state": state["parse_state"],
                "truncated": bool(catalog.truncated),
                "document": {
                    "file_name": catalog.document.file_name,
                    "min_page": int(catalog.document.min_page),
                    "max_page": int(catalog.document.max_page),
                    "sections": [
                        {
                            "title": section.title,
                            "start_page": int(section.start_page),
                            "end_page": int(section.end_page),
                            "locator_kind": section.locator_kind,
                            "level": int(section.level),
                        }
                        for section in catalog.document.sections
                    ],
                },
                "sections": [dict(section) for section in catalog.sections],
            }
            if (
                cls._decode_document_sections(payload["sections"]) is None
                or cls._decode_catalog_document(payload["document"], state) is None
            ):
                # Never persist what the reader would reject on the next call.
                logger.debug(
                    "book catalog cache skipped an unreadable catalog for %r",
                    catalog.document.document_key,
                )
                return
            atomic_write_json(
                cls._document_catalog_path(paths[1], catalog.document.document_key),
                payload,
            )
        except Exception:  # noqa: BLE001 - pre-building is best effort
            logger.debug(
                "book catalog cache write failed for %r",
                catalog.document.document_key,
                exc_info=True,
            )

    @classmethod
    def document_keys(cls, resource: Any) -> list[str]:
        """Every document key of one library, for the low-priority sweep."""
        try:
            kb_dir = cls._kb_dir(resource)
            return (
                []
                if kb_dir is None
                else [str(row["document_key"]) for row in read_document_inventory(kb_dir)]
            )
        except Exception:  # noqa: BLE001 - one unreadable library must not stop a sweep
            logger.debug("book catalog document listing failed", exc_info=True)
            return []

    @classmethod
    def _clean_headings(cls, headings: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        page_sets: dict[str, set[int]] = {}
        for item in headings:
            page_sets.setdefault(str(item["title"]).casefold(), set()).add(int(item["page_index"]))
        cleaned: list[dict[str, Any]] = []
        seen: set[tuple[int, str]] = set()
        for item in headings:
            title = str(item["title"]).strip()
            page = int(item["page_index"])
            folded = title.casefold()
            if (
                len(title) < 2
                or len(title) > 120
                or cls._PAGE_ONLY.fullmatch(title)
                or not any(character.isalnum() for character in title)
                or cls._NOISE.search(title)
                or "<img" in folded
                or re.search(r"(?:\.{4,}|…{2,})\s*\d*\s*$", title)
            ):
                continue
            structural = any(pattern.search(title) for pattern in cls._STRUCTURAL)
            if len(page_sets.get(folded, ())) > 2 and not structural:
                continue
            key = (page, folded)
            if key in seen:
                continue
            seen.add(key)
            cleaned.append({**item, "title": title, "structural": structural})
        return cleaned

    @staticmethod
    def _cap(items: Sequence[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        values = list(items)
        if len(values) <= limit:
            return values
        if limit <= 1:
            return values[:limit]
        indexes = {round(index * (len(values) - 1) / (limit - 1)) for index in range(limit)}
        return [values[index] for index in sorted(indexes)]

    @classmethod
    def _sample_sections(
        cls,
        items: Sequence[dict[str, Any]],
        limit: int | None,
    ) -> list[dict[str, Any]]:
        """Sample sections to at most ``limit`` entries.

        Chapter nodes (``level`` 1) reserve at most a third of the slots, so a
        book with many chapters still exposes section nodes; the rest of the
        slots go to sections. Both groups sample evenly with ``_cap``, and the
        result never exceeds ``limit``. ``None`` keeps every entry.
        """
        values = list(items)
        if limit is None:
            return values
        limit = max(0, int(limit))
        if len(values) <= limit:
            return values
        if limit == 0:
            return []
        chapters = [item for item in values if int(item.get("level") or 2) == 1]
        others = [item for item in values if int(item.get("level") or 2) != 1]
        chapter_quota = min(len(chapters), max(1, limit // 3))
        kept = {id(item) for item in cls._cap(chapters, chapter_quota)}
        kept.update(id(item) for item in cls._cap(others, limit - len(kept)))
        return [item for item in values if id(item) in kept][:limit]

    # A bookmark tree is a catalog when it names several rows, every target
    # page exists, and the targets mostly advance through the book. A single
    # title entry or a reversed/broken tree falls back to inference.
    _OUTLINE_MIN_ENTRIES = 3
    _OUTLINE_MAX_INVERSION_RATIO = 0.10

    @staticmethod
    def _alnum_key(value: Any) -> str:
        """Case- and punctuation-blind key for title-page line variants."""
        normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
        return "".join(character for character in normalized if character.isalnum())

    @classmethod
    def _outline_entries(
        cls,
        kb_dir: Path,
        document: Mapping[str, Any],
    ) -> tuple[int, list[dict[str, Any]]] | None:
        """Read a PDF outline through the renderer's symlink-safe resolver.

        ``source_file`` is the same path check the source-page renderer uses:
        the document key must be a relative path under ``raw/`` and no part of
        the chain may be a symlink. Unreadable files and missing PDF support are a
        cache miss, never a catalog failure.
        """
        from deeptutor.knowledge.document_registry import document_registry
        from deeptutor.services.rag.source_visuals import source_file

        raw_key = str(document.get("document_key") or "")
        metadata_file = Path(kb_dir) / "metadata.json"
        if metadata_file.is_file():
            entry = document_registry(metadata_file).get(raw_key)
            if entry is not None and entry.get("path"):
                raw_key = str(entry["path"])
        try:
            source = source_file(Path(kb_dir), raw_key)
        except (OSError, ValueError):
            return None
        if source.suffix.casefold() != ".pdf":
            return None
        try:
            from deeptutor.utils import pdf_backend

            page_count = pdf_backend.page_count(source)
            raw = pdf_backend.outline(source)
        except Exception:  # noqa: BLE001 - a broken outline is a cache miss
            return None
        entries: list[dict[str, Any]] = []
        for row in raw or ():
            if not isinstance(row, (list, tuple)) or len(row) < 3:
                continue
            try:
                level = int(row[0])
                page = int(row[2])
            except (TypeError, ValueError):
                continue
            # Only whitespace is stripped: outline titles are printed titles,
            # so the OCR-oriented regex filters must not rewrite them.
            title = str(row[1] or "").strip()
            if not title or level < 1:
                continue
            entries.append(
                {
                    "level": 1 if level == 1 else 2,
                    "title": title,
                    "page": page,
                }
            )
        return page_count, entries

    @classmethod
    def _plausible_outline(
        cls,
        entries: Sequence[Mapping[str, Any]],
        page_count: int,
    ) -> bool:
        """Whether an embedded outline can serve as the whole catalog."""
        if page_count <= 0 or len(entries) < cls._OUTLINE_MIN_ENTRIES:
            return False
        pages = [int(entry.get("page") or 0) for entry in entries]
        if any(page < 1 or page > page_count for page in pages):
            return False
        inversions = sum(1 for previous, current in zip(pages, pages[1:]) if previous > current)
        if inversions > max(1, int(len(entries) * cls._OUTLINE_MAX_INVERSION_RATIO)):
            return False
        return len({cls._alnum_key(entry.get("title")) for entry in entries}) >= 2

    @classmethod
    def _pdf_outline_sections(
        cls,
        document: Mapping[str, Any],
        kb_dir: Path,
        limit: int | None = _MAX_SECTIONS,
    ) -> list[dict[str, Any]] | None:
        """Catalog sections from the PDF's own bookmarks, ``None`` on a miss.

        The outline's depth maps to the reader's two levels (level 1 chapters,
        every deeper level a section). Pages stay in the source's 1-based
        numbering in the outline and become 0-based ranges here. Each node
        ends before the next node at its own level or above, so chapter and
        section ranges overlap exactly as the inference path's do.
        """
        loaded = cls._outline_entries(Path(kb_dir), document)
        if loaded is None:
            return None
        page_count, entries = loaded
        if not cls._plausible_outline(entries, page_count):
            return None
        min_page = max(0, int(document.get("min_page", 0)))
        max_page = max(min_page, int(document.get("max_page", page_count - 1)))
        body_end = min(max_page, page_count - 1)

        def clamp(page: int) -> int:
            return min(max(min_page, page), body_end)

        sections: list[dict[str, Any]] = []
        for index, entry in enumerate(entries):
            start = clamp(int(entry["page"]) - 1)
            end = body_end
            for later in entries[index + 1 :]:
                if int(later["level"]) <= int(entry["level"]):
                    end = max(start, clamp(int(later["page"]) - 2))
                    break
            sections.append(
                {
                    "title": str(entry["title"]),
                    "start_page": start,
                    "end_page": max(start, end),
                    "locator_kind": "page",
                    "level": int(entry["level"]),
                    "source": "pdf_outline",
                }
            )
        if limit is not None:
            sections = cls._sample_sections(sections, limit)
        sections.sort(
            key=lambda item: (
                int(item["start_page"]),
                int(item.get("level") or 2),
                str(item["title"]).casefold(),
            )
        )
        return sections

    @classmethod
    def _drop_title_page_entries(
        cls,
        chosen: Sequence[dict[str, Any]],
        chapter_heads: Sequence[Mapping[str, Any]],
        document: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        """Drop a leading run of cover-title lines before the first chapter.

        A cover prints the same title more than once, sometimes split into
        title/subtitle blocks and sometimes with the word spacing dropped.
        Only the run at the very start of the body is considered. A run of two
        or more lines that are whitespace-folded variants of one another is
        cover matter; a lone line is dropped only when it is a variant of the
        document title. The run stops at the first line that does not match,
        so a real preface or foreword survives.
        """
        if not chapter_heads:
            return list(chosen)
        body_start = min(int(item["page_index"]) for item in chapter_heads)
        leading = [item for item in chosen if int(item["page_index"]) < body_start]
        if not leading:
            return list(chosen)
        file_name = str(document.get("file_name") or document.get("document_key") or "")
        title_key = cls._alnum_key(Path(file_name).stem)
        variants: list[dict[str, Any]] = []
        group_key = ""
        for item in leading:
            key = cls._alnum_key(item.get("title"))
            if len(key) < 4:
                break
            if group_key and not (group_key.startswith(key) or key.startswith(group_key)):
                break
            variants.append(item)
            if len(key) > len(group_key):
                group_key = key
        if len(variants) >= 2:
            dropped = {id(item) for item in variants}
            return [item for item in chosen if id(item) not in dropped]
        if not variants or len(title_key) < 4:
            return list(chosen)
        first_key = cls._alnum_key(variants[0].get("title"))
        if not (title_key.startswith(first_key) or first_key.startswith(title_key)):
            return list(chosen)
        return [item for item in chosen if id(item) is not id(variants[0])]

    @classmethod
    def _pdf_sections(
        cls,
        document: dict[str, Any],
        cache_root: Path,
        limit: int | None = _MAX_SECTIONS,
        *,
        kb_dir: Path | None = None,
    ) -> list[dict[str, Any]]:
        """Catalog sections for one PDF.

        A plausible embedded outline wins outright; the printed-TOC and
        heading-inference path below is the fallback. ``kb_dir`` is the
        library root, needed only to reach the PDF through ``raw/``.

        Table-of-contents pages contribute no sections. A book with at least
        two body chapter heads gets nested ``level=1`` chapter nodes (chapter
        start page through the page before the next chapter), while headings
        stay ``level=2`` section nodes; both ranges overlap on purpose.

        ``limit`` samples at most that many sections for the tree catalog;
        chapter nodes reserve at most a third of those slots. ``None`` keeps
        every section (search-view titles).
        """
        if kb_dir is not None:
            outline = cls._pdf_outline_sections(document, Path(kb_dir), limit)
            if outline is not None:
                return outline
        headings = cls._clean_headings(
            cls._cached_headings(
                cache_root,
                str(document["document_key"]),
                str(document["source_digest"]),
                document.get("engine"),
                document.get("parser_signature"),
            )
        )
        layout = cls._cached_layout(
            cache_root,
            str(document["document_key"]),
            str(document["source_digest"]),
            document.get("engine"),
            document.get("parser_signature"),
        )
        toc_pages = {int(page) for page in layout["toc_pages"]}
        back_matter = layout.get("back_matter")
        back_matter = None if back_matter is None else int(back_matter)
        headings = [item for item in headings if int(item["page_index"]) not in toc_pages]
        if back_matter is not None:
            headings = [item for item in headings if int(item["page_index"]) < back_matter]
        chapter_heads = [
            item
            for item in layout["chapters"]
            if int(item["page_index"]) not in toc_pages
            and (back_matter is None or int(item["page_index"]) < back_matter)
        ]
        chapter_mode = len(chapter_heads) >= 2
        if chapter_mode:
            # Drop a chapter-style heading only where a chapter node was really
            # recorded for the same marker: a book whose chapter headings all
            # sit below the head window keeps them as level-2 nodes.
            chapter_pages: dict[str, int] = {}
            chapter_name_starts: list[tuple[int, str]] = []
            for item in chapter_heads:
                key = cls._chapter_marker_key(str(item["title"]))
                page = int(item["page_index"])
                if key is not None:
                    chapter_pages[key] = min(chapter_pages.get(key, page), page)
                name_key = cls._chapter_name_key(
                    cls._title_without_chapter_number(str(item["title"]))
                )
                if name_key:
                    chapter_name_starts.append((page, name_key))
            chapter_name_starts.sort()
            kept_headings: list[dict[str, Any]] = []
            for item in headings:
                key = cls._chapter_marker_key(str(item["title"]))
                page = int(item["page_index"])
                if key is not None and key in chapter_pages and page >= chapter_pages[key]:
                    continue
                # The chapter's own display title and every running header that
                # repeats it are the parent node, never one of its sections.
                # Compare without case or word spacing: OCR can drop spaces
                # or return the header on another page.
                parent_key = ""
                for start, name_key in chapter_name_starts:
                    if start > page:
                        break
                    parent_key = name_key
                if (
                    parent_key
                    and cls._chapter_name_key(cls._title_without_chapter_number(str(item["title"])))
                    == parent_key
                ):
                    continue
                kept_headings.append(item)
            headings = kept_headings
        structural = [item for item in headings if item.get("structural")]
        chosen = structural if len(structural) >= 3 else headings
        chosen = cls._drop_title_page_entries(chosen, chapter_heads, document)
        # Keep the parse order inside a page: the first heading on a page is
        # the section that starts there. Sorting by title would promote a
        # bullet or figure label (``256-QAM``) over the real page heading.
        chosen = sorted(chosen, key=lambda item: int(item["page_index"]))
        unique_pages: list[dict[str, Any]] = []
        seen_pages: set[int] = set()
        for item in chosen:
            page = int(item["page_index"])
            if page in seen_pages:
                continue
            seen_pages.add(page)
            unique_pages.append(item)
        chosen = unique_pages
        sections: list[dict[str, Any]] = []
        min_page = max(0, int(document.get("min_page", 0)))
        max_page = max(min_page, int(document.get("max_page", min_page)))
        body_end = max_page
        if back_matter is not None:
            body_end = max(min_page, min(max_page, back_matter - 1))
        for index, item in enumerate(chosen):
            start = min(max(min_page, int(item["page_index"])), max_page)
            if index + 1 < len(chosen):
                end = min(
                    body_end,
                    max(start, int(chosen[index + 1]["page_index"]) - 1),
                )
            else:
                end = body_end
            sections.append(
                {
                    "title": str(item["title"])[:120],
                    "start_page": start,
                    "end_page": max(start, end),
                    "locator_kind": "page",
                    "level": 2,
                }
            )
        if chapter_mode:
            chapters = sorted(chapter_heads, key=lambda item: int(item["page_index"]))
            for index, item in enumerate(chapters):
                start = min(max(min_page, int(item["page_index"])), max_page)
                if index + 1 < len(chapters):
                    end = min(
                        body_end,
                        max(start, int(chapters[index + 1]["page_index"]) - 1),
                    )
                else:
                    end = body_end
                sections.append(
                    {
                        "title": str(item["title"])[:120],
                        "start_page": start,
                        "end_page": max(start, end),
                        "locator_kind": "page",
                        "level": 1,
                    }
                )
        if limit is not None:
            sections = cls._sample_sections(sections, limit)
        sections.sort(
            key=lambda item: (
                int(item["start_page"]),
                int(item.get("level") or 2),
                str(item["title"]).casefold(),
            )
        )
        return sections

    @classmethod
    def _markdown_sections(
        cls,
        document: dict[str, Any],
        chunks: Sequence[dict[str, Any]],
        limit: int | None = _MAX_SECTIONS,
    ) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for chunk in chunks:
            section = str(chunk.get("section") or "").strip()
            page = chunk.get("page_index")
            if not section or type(page) is not int:
                continue
            item = grouped.setdefault(
                section,
                {"title": section[:120], "start_page": int(page), "end_page": int(page)},
            )
            item["start_page"] = min(int(item["start_page"]), int(page))
            item["end_page"] = max(int(item["end_page"]), int(page))
        values = [{**item, "locator_kind": "section", "level": 2} for item in grouped.values()]
        return values if limit is None else cls._cap(values, limit)

    @classmethod
    def page_map_sections(
        cls,
        document: dict[str, Any],
        chunks: Sequence[dict[str, Any]],
        cache_root: Path | None = None,
    ) -> list[dict[str, Any]]:
        """Every catalog section, never sampled by ``_cap``.

        Same grouping as ``_markdown_sections`` / ``_pdf_sections``; used to put
        section titles into search views. The tree catalog keeps its cap.
        Markdown branch: any chunk with a section title (and a section locator,
        when the locator is given). PDF branch: parse-cache headings, only when
        ``cache_root`` is given.
        """
        markdown = any(
            str(chunk.get("section") or "").strip()
            and str(chunk.get("locator_kind") or "section") == "section"
            for chunk in chunks
        )
        if markdown:
            return cls._markdown_sections(document, chunks, limit=None)
        if cache_root is None:
            return []
        return cls._pdf_sections(document, Path(cache_root), limit=None)

    @staticmethod
    def _page_range_is_valid(min_page: Any, max_page: Any) -> bool:
        """The document page range both the writer and the readers require."""
        return type(min_page) is int and type(max_page) is int and 0 <= min_page <= max_page

    @staticmethod
    def _section_is_valid(
        title: Any,
        start_page: Any,
        end_page: Any,
        locator_kind: Any,
        level: Any,
        *,
        min_page: int,
        max_page: int,
    ) -> bool:
        """One persisted section inside a document range (reader invariant)."""
        return (
            isinstance(title, str)
            and bool(title.strip())
            and type(start_page) is int
            and type(end_page) is int
            and min_page <= start_page <= end_page <= max_page
            and isinstance(locator_kind, str)
            and bool(locator_kind)
            and type(level) is int
            and level in {1, 2}
        )

    @classmethod
    def _repaired_document(
        cls,
        raw_document: Mapping[str, Any],
        sections: Sequence[Mapping[str, Any]],
        *,
        parse_state: dict[str, Any] | None,
    ) -> TreeDocument:
        """A ``TreeDocument`` that always satisfies the reader invariant.

        The page range is made ``0 <= min <= max``; each section is clamped
        into it and dropped when nothing of it remains or its title or
        locator is empty; a document left without sections gets the
        whole-book section. ``_deserialize`` and ``_decode_catalog_document``
        check the same rules through ``_section_is_valid``.
        """
        min_page = max(0, int(raw_document.get("min_page", 0)))
        max_page = max(min_page, int(raw_document.get("max_page", min_page)))
        file_name = str(raw_document["file_name"])
        repaired: list[TreeSection] = []
        for item in sections:
            try:
                start_page = max(min_page, int(item["start_page"]))
                end_page = min(max_page, int(item["end_page"]))
                level = int(item.get("level") or 2)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            title = str(item.get("title") or "")
            locator_kind = str(item.get("locator_kind") or "page")
            if level not in {1, 2}:
                level = 2
            if not cls._section_is_valid(
                title,
                start_page,
                end_page,
                locator_kind,
                level,
                min_page=min_page,
                max_page=max_page,
            ):
                continue
            repaired.append(
                TreeSection(
                    title=title,
                    start_page=start_page,
                    end_page=end_page,
                    locator_kind=locator_kind,
                    level=level,
                )
            )
        if not repaired:
            repaired.append(TreeSection(file_name, min_page, max_page, "page", 2))
        return TreeDocument(
            document_key=str(raw_document["document_key"]),
            source_digest=str(raw_document["source_digest"]),
            file_name=file_name,
            min_page=min_page,
            max_page=max_page,
            sections=tuple(repaired),
            parse_state=parse_state,
        )

    @staticmethod
    def _serialize(documents: Sequence[TreeDocument]) -> dict[str, Any]:
        return {
            "catalog_version": _CATALOG_VERSION,
            "rule_version": _CATALOG_RULE_VERSION,
            "documents": [
                {
                    "document_key": document.document_key,
                    "source_digest": document.source_digest,
                    "file_name": document.file_name,
                    "min_page": document.min_page,
                    "max_page": document.max_page,
                    "parse_state": (
                        dict(document.parse_state) if document.parse_state is not None else None
                    ),
                    "sections": [
                        {
                            "title": section.title,
                            "start_page": section.start_page,
                            "end_page": section.end_page,
                            "locator_kind": section.locator_kind,
                            "level": section.level,
                        }
                        for section in document.sections
                    ],
                }
                for document in documents
            ],
        }

    @staticmethod
    def _deserialize(payload: Mapping[str, Any]) -> list[TreeDocument]:
        """The valid documents of a persisted catalog.

        A malformed document is skipped, not fatal: ``build`` then regenerates
        only the documents that are missing from the result.
        """
        if not isinstance(payload, Mapping):
            raise ValueError("catalog payload must be an object")
        raw_documents = payload.get("documents")
        if not isinstance(raw_documents, list):
            raise ValueError("catalog documents must be a list")
        documents: list[TreeDocument] = []
        for raw in raw_documents:
            document = TreeCatalogBuilder._deserialize_document(raw)
            if document is not None:
                documents.append(document)
        return documents

    @staticmethod
    def _deserialize_document(raw: Any) -> TreeDocument | None:
        """One persisted document, ``None`` when it breaks the invariant."""
        if not isinstance(raw, Mapping):
            return None
        document_key = raw.get("document_key")
        source_digest = raw.get("source_digest")
        file_name = raw.get("file_name")
        min_page = raw.get("min_page")
        max_page = raw.get("max_page")
        raw_state = raw.get("parse_state")
        raw_sections = raw.get("sections")
        if (
            not isinstance(document_key, str)
            or not document_key
            or not isinstance(source_digest, str)
            or not source_digest
            or not isinstance(file_name, str)
            or not file_name
            or not TreeCatalogBuilder._page_range_is_valid(min_page, max_page)
            or not isinstance(raw_sections, list)
            or not raw_sections
        ):
            return None
        parse_state: dict[str, Any] | None = None
        if isinstance(raw_state, Mapping) and all(
            key in raw_state for key in ("file", "size", "mtime_ns")
        ):
            state_file = raw_state.get("file")
            state_size = raw_state.get("size")
            state_mtime = raw_state.get("mtime_ns")
            if (
                isinstance(state_file, str)
                and type(state_size) is int
                and state_size >= 0
                and type(state_mtime) is int
                and state_mtime >= 0
            ):
                parse_state = {
                    "file": state_file,
                    "size": state_size,
                    "mtime_ns": state_mtime,
                }
        sections: list[TreeSection] = []
        for section in raw_sections:
            if not isinstance(section, Mapping):
                return None
            title = section.get("title")
            start_page = section.get("start_page")
            end_page = section.get("end_page")
            locator_kind = section.get("locator_kind", "page")
            level = section.get("level", 2)
            if not TreeCatalogBuilder._section_is_valid(
                title,
                start_page,
                end_page,
                locator_kind,
                level,
                min_page=min_page,
                max_page=max_page,
            ):
                return None
            sections.append(
                TreeSection(
                    title=title,
                    start_page=start_page,
                    end_page=end_page,
                    locator_kind=locator_kind,
                    level=level,
                )
            )
        return TreeDocument(
            document_key=document_key,
            source_digest=source_digest,
            file_name=file_name,
            min_page=min_page,
            max_page=max_page,
            sections=tuple(sections),
            parse_state=parse_state,
        )

    @staticmethod
    def _current_documents(
        raw_documents: Sequence[dict[str, Any]],
        parse_records: Mapping[str, Mapping[str, str]],
    ) -> list[dict[str, Any]]:
        """One entry per document key: the digest the index's parse record names.

        Re-ingesting a document can leave the superseded version's chunks next
        to the current ones under the same key. The parse record is the version
        the index last built from, so a key resolves to that digest; without a
        record the first entry stands. Catalogue readers and read-only page
        lookups must resolve a key the same way or they can report different
        books for it.
        """
        chosen: dict[str, dict[str, Any]] = {}
        for document in raw_documents:
            key = str(document["document_key"])
            current = str((parse_records.get(key) or {}).get("source_digest") or "")
            if key not in chosen or (current and str(document["source_digest"]) == current):
                chosen[key] = document
        return list(chosen.values())

    @classmethod
    def build(cls, resource: Any) -> tuple[list[TreeDocument], Path]:
        kb_root, storage_dir, cache_root = cls._paths(resource)
        kb_dir = cls._kb_dir(resource)
        document_dir = kb_dir or kb_root
        raw_documents, chunks = cls._chunk_catalog(document_dir)
        parse_records = read_parse_signatures(cls._parse_storage_dir(document_dir))
        cls._attach_parse_signatures(raw_documents, parse_records)
        raw_documents = cls._current_documents(raw_documents, parse_records)
        signatures = {
            str(item["document_key"]): str(item["source_digest"]) for item in raw_documents
        }
        parser_signatures = {
            str(item["document_key"]): str(item["parser_signature"])
            for item in raw_documents
            if item.get("parser_signature")
        }
        by_document: dict[str, list[dict[str, Any]]] = {}
        for chunk in chunks:
            by_document.setdefault(str(chunk["document_key"]), []).append(chunk)
        markdown_documents = {
            str(item["document_key"]): any(
                str(chunk.get("locator_kind")) == "section"
                and str(chunk.get("section") or "").strip()
                for chunk in by_document.get(str(item["document_key"]), [])
            )
            for item in raw_documents
        }
        parse_states = {
            str(item["document_key"]): (
                None
                if markdown_documents[str(item["document_key"])]
                else cls._parse_state(cache_root, item)
            )
            for item in raw_documents
        }
        cache_path = storage_dir / _CATALOG_FILENAME
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = None
        reusable: dict[str, TreeDocument] = {}
        cache_metadata_matches = False
        try:
            cache_metadata_matches = (
                isinstance(cached, Mapping)
                and cached.get("catalog_version") == _CATALOG_VERSION
                and cached.get("rule_version") == _CATALOG_RULE_VERSION
                and (cached.get("parser_signatures") or {}) == parser_signatures
            )
            if cache_metadata_matches:
                # A catalog built while the parse cache had no headings is
                # stale once the headings arrive; unchanged states are reused.
                # One invalid or stale document only costs its own rebuild.
                reusable = {
                    document.document_key: document
                    for document in cls._deserialize(cached)
                    if document.source_digest == signatures.get(document.document_key)
                    and document.parse_state == parse_states.get(document.document_key)
                }
        except (
            AttributeError,
            KeyError,
            OverflowError,
            TypeError,
            ValueError,
        ):
            reusable = {}
        if cache_metadata_matches and set(reusable) == set(signatures):
            return list(reusable.values()), storage_dir

        documents: list[TreeDocument] = []
        for raw_document in sorted(raw_documents, key=lambda item: str(item["file_name"])):
            document_key = str(raw_document["document_key"])
            if document_key in reusable:
                documents.append(reusable[document_key])
                continue
            document_chunks = by_document.get(document_key, [])
            markdown = markdown_documents[document_key]
            if markdown:
                sections = cls._markdown_sections(raw_document, document_chunks)
            elif kb_dir is None:
                sections = cls._pdf_sections(raw_document, cache_root)
            else:
                sections = cls._pdf_sections(raw_document, cache_root, kb_dir=kb_dir)
            documents.append(
                cls._repaired_document(
                    raw_document,
                    sections,
                    parse_state=parse_states.get(document_key),
                )
            )
        try:
            payload = cls._serialize(documents)
            payload["parser_signatures"] = parser_signatures
            atomic_write_json(cache_path, payload)
        except OSError:
            pass
        return documents, storage_dir

    @classmethod
    def _is_whole_book_fallback(cls, document: TreeDocument) -> bool:
        """Whether ``build`` synthesized the single whole-document section.

        The engine falls back to one page-range section titled like the file
        when no heading survives. A genuine one-section book can carry that
        same title, so the range, locator and level must line up as well.
        """
        if len(document.sections) != 1:
            return False
        section = document.sections[0]
        return (
            section.locator_kind == "page"
            and section.level == 2
            and section.start_page == document.min_page
            and section.end_page == document.max_page
            and section.title == document.file_name
        )

    @classmethod
    def _bounded_sections(
        cls,
        values: Sequence[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], bool]:
        """Apply the hard entry bound, not the ``_MAX_SECTIONS`` tree sample."""
        bounded = list(values)
        if len(bounded) > _MAX_DOCUMENT_SECTIONS:
            return bounded[:_MAX_DOCUMENT_SECTIONS], True
        return bounded, False

    @classmethod
    def document_page_count(
        cls,
        resource: Any,
        document_key: str,
        source_digest: str,
        *,
        immutable: bool = False,
    ) -> int | None:
        """Physical page count recorded by the index, when it is available.

        ``source_pages.json`` writes one entry per physical page and each entry
        carries the owning document's ``page_count``, so the largest matching
        value is the real count even when trailing pages hold no searchable
        chunk. Any read failure is ``None`` and the caller falls back.
        ``immutable`` keeps a read-only diagnostic from creating WAL sidecars;
        live readers keep the default.
        """
        from deeptutor.services.rag.source_pages import CATALOG_FILENAME

        try:
            paths = cls._paths(resource, immutable=True) if immutable else cls._paths(resource)
            _kb_root, storage_dir, _cache_root = paths
            parse_storage = cls._parse_storage_dir(
                cls._kb_dir(resource) or _kb_root, immutable=immutable
            )
            payload = json.loads((parse_storage / CATALOG_FILENAME).read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return None
        pages = payload.get("pages") if isinstance(payload, Mapping) else None
        if not isinstance(pages, list):
            return None
        counts = [
            int(page["page_count"])
            for page in pages
            if isinstance(page, Mapping)
            and page.get("document_key") == document_key
            and page.get("source_digest") == source_digest
            and type(page.get("page_count")) is int
            and int(page["page_count"]) > 0
        ]
        return max(counts) if counts else None

    @classmethod
    def indexed_page_count(
        cls,
        resource: Any,
        document_key: str,
        source_digest: str = "",
        *,
        immutable: bool = False,
    ) -> int | None:
        """Last indexed page plus one, read without building or caching the catalog.

        :meth:`document_sections` goes through :meth:`build`, which refreshes
        the on-disk tree catalog as a side effect. A read-only caller (the
        page-count backfill's dry run) must not trigger that write, so this
        derives the same last-page fallback from a read-only query of the
        chunks table and treats Markdown like :meth:`document_sections` does.
        Only chunks carrying *source_digest* count: a superseded version's
        chunks must not supply the count, and without a named digest (or with
        no matching chunk) the answer is ``None``. Markdown documents are
        section-located and have no physical page; an unindexed key is
        ``None``. ``immutable`` keeps the read from creating WAL sidecars.
        """
        if not source_digest:
            return None
        paths = cls._paths(resource, immutable=True) if immutable else cls._paths(resource)
        _kb_root, _storage_dir, _cache_root = paths
        kb_dir = cls._kb_dir(resource) or _kb_root
        raw_documents, chunks = (
            cls._chunk_catalog(kb_dir, immutable=True) if immutable else cls._chunk_catalog(kb_dir)
        )
        parse_records = read_parse_signatures(cls._parse_storage_dir(kb_dir, immutable=immutable))
        cls._attach_parse_signatures(raw_documents, parse_records)
        document = next(
            (
                item
                for item in raw_documents
                if str(item["document_key"]) == document_key
                and str(item["source_digest"]) == source_digest
            ),
            None,
        )
        if document is None:
            return None
        markdown = any(
            str(chunk["document_key"]) == document_key
            and str(chunk.get("locator_kind")) == "section"
            and str(chunk.get("section") or "").strip()
            for chunk in chunks
        )
        if markdown:
            return None
        # ``build`` clamps a page-less document's range at zero; mirror it so a
        # dry run and the catalogue agree on the fallback.
        return max(0, int(document.get("max_page", 0))) + 1

    @classmethod
    def document_sections(
        cls,
        resource: Any,
        document_key: str,
    ) -> DocumentSectionCatalog | None:
        """Every catalog section of one indexed document, persisted per document.

        A successful build writes the complete list to the library storage
        dir; the next reader can answer through
        :meth:`cached_document_sections` without rebuilding it. ``None`` means
        the document is not indexed.
        """
        catalog = cls._document_sections_uncached(resource, document_key)
        if catalog is not None:
            cls._store_document_catalog(resource, catalog)
        return catalog

    @classmethod
    def _document_sections_uncached(
        cls,
        resource: Any,
        document_key: str,
    ) -> DocumentSectionCatalog | None:
        """Every catalog section of one indexed document, or ``None`` when absent.

        ``build`` returns the cached tree catalog, where a book keeps at most
        ``_MAX_SECTIONS`` sampled entries. A reader's table of contents needs
        the complete list, so this re-reads the same chunks and parse cache
        with ``page_map_sections`` (no cap) instead of building a second
        catalog. ``document_key`` is only compared against indexed keys; it is
        never joined to a path.

        The engine's whole-book fallback is not a catalog and comes back as an
        empty list. Markdown documents are section-located, so their entries
        carry ``None`` pages; such a document keeps its section titles even
        when ``build`` fell back to the whole book. When the uncapped page map
        cannot be rebuilt, the sampled ``document.sections`` stand in and the
        result is flagged ``truncated``.
        """
        documents, _storage_dir = cls.build(resource)
        kb_root = cls._kb_dir(resource)
        if kb_root is None:
            return None
        document = next(
            (item for item in documents if item.document_key == document_key),
            None,
        )
        if document is None:
            # The catalog already proves absence; do not re-read every chunk
            # of the library for a document that is not indexed.
            return None
        raw_documents, chunks = cls._chunk_catalog(kb_root)
        parse_records = read_parse_signatures(cls._parse_storage_dir(kb_root))
        cls._attach_parse_signatures(raw_documents, parse_records)
        current = {
            str(item["document_key"]): str(item["source_digest"])
            for item in cls._current_documents(raw_documents, parse_records)
        }
        if current.get(document_key) != document.source_digest:
            # A catalog cached before a re-ingest can still list the superseded
            # digest; resolve the key like :meth:`build` does.
            document = next(
                (
                    item
                    for item in documents
                    if item.document_key == document_key
                    and item.source_digest == current.get(document_key)
                ),
                document,
            )
        document_chunks = [chunk for chunk in chunks if str(chunk["document_key"]) == document_key]
        raw_document = next(
            (
                item
                for item in raw_documents
                if str(item["document_key"]) == document_key
                and str(item["source_digest"]) == document.source_digest
            ),
            None,
        )
        _kb_root, _storage_dir, cache_root = cls._paths(resource)
        kb_dir = cls._kb_dir(resource)
        markdown = any(
            str(chunk.get("locator_kind")) == "section" and str(chunk.get("section") or "").strip()
            for chunk in document_chunks
        )
        if markdown:
            values = cls.page_map_sections(
                raw_document if raw_document is not None else {},
                document_chunks,
                cache_root,
            )
            if not values:
                seen: set[str] = set()
                for chunk in document_chunks:
                    title = str(chunk.get("section") or "").strip()[:120]
                    if not title or title in seen:
                        continue
                    seen.add(title)
                    values.append(
                        {
                            "title": title,
                            "start_page": None,
                            "end_page": None,
                            "locator_kind": "section",
                            "level": 2,
                        }
                    )
            if values:
                # A section locator has no real page in the source document.
                bounded, truncated = cls._bounded_sections(
                    [
                        {
                            "title": str(item["title"]),
                            "start_page": None,
                            "end_page": None,
                            "locator_kind": "section",
                            "level": 2,
                        }
                        for item in values
                    ]
                )
                return DocumentSectionCatalog(document, tuple(bounded), truncated)
        if cls._is_whole_book_fallback(document):
            return DocumentSectionCatalog(document, ())
        outline = (
            cls._pdf_outline_sections(raw_document, kb_dir, limit=None)
            if raw_document is not None and kb_dir is not None
            else None
        )
        values = (
            outline
            if outline is not None
            else (
                cls.page_map_sections(raw_document, document_chunks, cache_root)
                if raw_document is not None
                else []
            )
        )
        truncated = False
        if not values:
            # The uncapped page map could not be rebuilt (parse cache gone, or
            # an index that predates it). The 80-entry tree sample is still a
            # valid answer, but it is partial, and the response says so.
            values = [
                {
                    "title": section.title,
                    "start_page": section.start_page,
                    "end_page": section.end_page,
                    "locator_kind": section.locator_kind,
                    "level": section.level,
                }
                for section in document.sections
            ]
            truncated = True
        from_outline = any(str(value.get("source") or "") == "pdf_outline" for value in values)
        rejection = (
            None if from_outline else cls._catalog_rejection_reason(raw_document or {}, values)
        )
        if rejection is not None:
            # A wrong table of contents is worse than none.
            # The reader treats an empty section list as "no source".
            rule, counts = rejection
            logger.warning(
                "book catalog rejected rule=%s %s",
                rule,
                " ".join(f"{name}={count}" for name, count in counts.items()),
            )
            return DocumentSectionCatalog(document, ())
        bounded, capped = cls._bounded_sections(values)
        return DocumentSectionCatalog(document, tuple(bounded), truncated or capped)


__all__ = ["DocumentSectionCatalog", "TreeCatalogBuilder", "TreeDocument", "TreeSection"]
