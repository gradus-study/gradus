# Modified by the Gradus project, 2026.
"""Document text extraction for chat attachments.

Bytes-in, text-out. Used by the chat turn runtime to inline the text of
user-dropped files into the ``effective_user_message`` sent to the LLM.

Three format families:
  * **Binary Office** (.pdf / .docx / .xlsx / .pptx) — parsed with PDFium /
    python-docx / openpyxl / python-pptx.
  * **EPUB** (.epub) — ZIP of XHTML documents; text is pulled in the OPF
    spine reading order using only the standard library.
  * **Text-like** (plain text, Markdown, source code, JSON, XML, CSV, …) —
    the extension set is imported from ``FileTypeRouter.TEXT_EXTENSIONS`` so
    the chat composer accepts every format the knowledge-base pipeline
    already ingests. Decoded with the same multi-encoding fallback chain.

Design mirrors ``nanobot/nanobot/utils/document.py`` but accepts attachment
bytes directly.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from hashlib import file_digest
from html.parser import HTMLParser
import io
import logging
from pathlib import Path, PurePosixPath
import posixpath
import re
from typing import Any
from urllib.parse import unquote
import zipfile

from deeptutor.utils import pdf_backend
from deeptutor.utils.document_images import (
    EmbeddedImage,
    build_marker,
    extract_docx_rich,
    extract_pdf_images,
    extract_pptx_rich,
    image_index_from_name,
    ordered_pptx_slide_members,
    render_docx_text,
)
from deeptutor.utils.file_types import FileTypeRouter

logger = logging.getLogger(__name__)

# Optional parser libraries are resolved on first use.  The public-ish module
# names remain overrideable because downstream deployments and tests use
# ``None`` to force the pure-OOXML fallback.
_NOT_LOADED = object()
PdfReader: Any = _NOT_LOADED
_PypdfNotDecryptedError: Any = _NOT_LOADED
DocxDocument: Any = _NOT_LOADED
load_workbook: Any = _NOT_LOADED
PptxPresentation: Any = _NOT_LOADED


_OFFICE_EXTENSIONS: frozenset[str] = frozenset(FileTypeRouter.PARSER_EXTENSIONS)
# Text-like formats are sourced from the KB file router so chat and KB stay
# in sync. Adding a new code / config extension in one place propagates here.
TEXT_LIKE_EXTENSIONS: frozenset[str] = frozenset(FileTypeRouter.TEXT_EXTENSIONS)
SUPPORTED_DOC_EXTENSIONS: frozenset[str] = _OFFICE_EXTENSIONS | TEXT_LIKE_EXTENSIONS

# Built-in defaults, kept as module constants for callers that pass explicit
# budgets (the KB text_only engine, tests). The chat turn path resolves the
# effective values from system.json via ``_current_limits()`` on every call,
# so the /settings/attachments page applies without a restart.
MAX_DOC_BYTES = 80 * 1024 * 1024
MAX_TOTAL_DOC_BYTES = 100 * 1024 * 1024
MAX_EXTRACTED_CHARS_PER_DOC = 200_000
MAX_EXTRACTED_CHARS_TOTAL = 150_000

# A chat PDF past this many pages is not read at all: the text and image
# passes are pure CPU work and a textbook-sized file once pinned the server.
# OCR of chat attachments uses this limit too; KB indexing keeps its own policy.
MAX_CHAT_PDF_PAGES = 150
# Hard wall-clock cap for one turn's attachment extraction, queueing for a
# worker slot included. Keep the 90 s deadline independent of upload size:
# larger scans must not tie up a worker slot (shared with KB indexing) for
# the 10 minutes upstream allows.
CHAT_EXTRACTION_TIMEOUT_SECONDS = 90.0

# Embedded images harvested from document attachments are emitted as extra
# image-type records and injected into the LLM request. Per-document caps live
# in ``document_images``; these bound what one chat turn may carry in total so
# a deck of image-heavy slides cannot balloon the request payload without end.
MAX_EMBEDDED_IMAGES_PER_TURN = 16
MAX_EMBEDDED_IMAGE_BYTES_PER_TURN = 12 * 1024 * 1024


def _current_limits() -> tuple[int, int, int, int]:
    """(max_file_bytes, max_total_bytes, max_chars_per_doc, max_chars_total).

    Falls back to the module defaults when the settings layer is unavailable
    (e.g. unit tests running without a data directory).
    """
    try:
        from deeptutor.services.config.runtime_settings import get_chat_attachment_limits

        limits = get_chat_attachment_limits()
        return (
            limits.max_file_bytes,
            limits.max_total_bytes,
            limits.max_chars_per_doc,
            limits.max_chars_total,
        )
    except Exception:  # pragma: no cover - defensive fallback
        return (
            MAX_DOC_BYTES,
            MAX_TOTAL_DOC_BYTES,
            MAX_EXTRACTED_CHARS_PER_DOC,
            MAX_EXTRACTED_CHARS_TOTAL,
        )


_PDF_MAGIC = b"%PDF-"
_OOXML_MAGIC = b"PK\x03\x04"

_EPUB_CONTENT_EXTENSIONS: frozenset[str] = frozenset({".xhtml", ".html", ".htm"})
#: Where an EPUB declares its package document, relative to the book root.
_EPUB_CONTAINER_PATH = "META-INF/container.xml"
_EPUB_MAX_MEMBERS = 4096
_EPUB_MAX_MEMBER_BYTES = 20 * 1024 * 1024
_EPUB_MAX_TOTAL_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
_EPUB_MAX_COMPRESSION_RATIO = 200.0

# Word, Excel and PowerPoint files are checked before anything is unpacked. Course files measured
# for this stay far below: at most 3,000 parts, 3 MB in one text part and 4 MB of text in all.
# Pictures and videos are already compressed, so an accepted 200 MB upload fits the total.
_OFFICE_MAX_MEMBERS = 10_000
_OFFICE_MAX_TEXT_MEMBER_BYTES = 40 * 1024 * 1024
#: Sheets are read row by row: 60 MB (170,000 rows of 9 columns) needs 194 MB of memory, while
#: 60 MB of slide text or of very short paragraphs does not fit the reading process.
_OFFICE_MAX_SHEET_BYTES = 60 * 1024 * 1024
_OFFICE_MAX_TEXT_BYTES = 100 * 1024 * 1024
_OFFICE_MAX_TOTAL_BYTES = 300 * 1024 * 1024
#: Real text parts shrink 5 to 30 times. Small parts are exempt: they are harmless at any ratio.
_OFFICE_MAX_TEXT_RATIO = 200.0
_OFFICE_RATIO_MIN_BYTES = 1024 * 1024
_OFFICE_MEDIA_EXTENSIONS: frozenset[str] = frozenset(
    ".avi .bmp .emf .fntdata .gif .jpeg .jpg .m4a .m4v .mov .mp3 .mp4 .odttf .png .svg .tif .tiff"
    " .wav .wdp .webp .wma .wmf .wmv .aac .asf .glb .mkv .mpeg .mpg .webm".split()
)
_EPUB_BLOCK_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "div",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "blockquote",
        "tr",
        "table",
        "section",
        "article",
        "header",
        "footer",
        "aside",
        "figure",
        "figcaption",
        "dd",
        "dt",
        "dl",
        "hr",
    }
)


class DocumentExtractionError(Exception):
    """Base class for extraction failures. ``str(exc)`` is user-friendly."""

    def __init__(self, message: str, filename: str = "") -> None:
        super().__init__(message)
        self.filename = filename


class UnsupportedDocumentError(DocumentExtractionError):
    pass


class CorruptDocumentError(DocumentExtractionError):
    pass


class EmptyDocumentError(DocumentExtractionError):
    pass


class DocumentTooLargeError(DocumentExtractionError):
    pass


class DocumentTimeoutError(DocumentExtractionError):
    pass


class DocumentReaderBusyError(DocumentTimeoutError):
    """Other files used up the time; nothing is known about this one."""


class DocumentReaderStoppedError(DocumentExtractionError):
    """The reading process was killed or never started; the file itself may be fine."""


@dataclass(frozen=True, slots=True)
class EpubSpineUnit:
    """One EPUB spine document in package reading order.

    ``href`` is the normalised archive-member path. Keeping the source address
    next to its extracted text lets a faithful browser rendition and the
    server's numeric locator space refer to the same chapter.
    """

    href: str
    text: str
    title: str = ""


@dataclass(frozen=True, slots=True)
class EpubOutlineItem:
    """One EPUB navigation entry resolved to a spine locator."""

    locator: int
    title: str
    level: int = 1
    source_href: str = ""
    source_anchor: str = ""


def is_document_extension(filename: str) -> bool:
    return _ext(filename) in SUPPORTED_DOC_EXTENSIONS


def _ext(filename: str) -> str:
    return PurePosixPath(filename or "").suffix.lower()


def _truncate(text: str, max_length: int) -> str:
    if len(text) <= max_length:
        return text
    return text[:max_length] + f"... (truncated, {len(text)} chars total)"


def _check_magic(ext: str, data: bytes, filename: str) -> None:
    """Validate file header to catch extension spoofing.

    Only binary formats have well-known magic prefixes. Text-like extensions
    (code, markup, config, …) are decoded directly; a mislabeled binary blob
    either decodes as garbage or fails at decode time, which is fine.
    """
    if ext == ".pdf":
        if not data.startswith(_PDF_MAGIC):
            raise CorruptDocumentError(
                f"{filename} does not look like a PDF (bad header)", filename=filename
            )
    elif ext in {".docx", ".xlsx", ".pptx"}:
        if not data.startswith(_OOXML_MAGIC):
            raise CorruptDocumentError(
                f"{filename} does not look like a valid Office file (bad header)",
                filename=filename,
            )
    elif ext == ".epub":
        if not data.startswith(_OOXML_MAGIC):
            raise CorruptDocumentError(
                f"{filename} does not look like a valid EPUB (bad header)",
                filename=filename,
            )


def extract_text_from_bytes(
    filename: str,
    data: bytes,
    *,
    max_bytes: int | None = MAX_DOC_BYTES,
    max_chars: int | None = MAX_EXTRACTED_CHARS_PER_DOC,
) -> str:
    """Extract text from a single document's raw bytes.

    Raises a ``DocumentExtractionError`` subclass on failure. Successful
    output is truncated to ``max_chars`` with a notice when ``max_chars`` is
    not ``None``. ``max_bytes`` is configurable so the KB indexer can reuse
    the same parsers with its larger upload policy while chat keeps the
    stricter per-turn limit.
    """
    text, _ = _extract_document(filename, data, max_bytes=max_bytes, max_chars=max_chars)
    return text


def _pypdf_source(source: bytes | Path) -> io.BytesIO | Path:
    return io.BytesIO(source) if isinstance(source, bytes) else source


def _pdf_page_count(source: bytes | Path) -> int | None:
    """Page count from the PDF page tree, without reading page content."""
    try:
        return pdf_backend.page_count(source)
    except Exception:
        pass
    try:
        from pypdf import PdfReader as reader_type

        return len(reader_type(_pypdf_source(source)).pages)
    except Exception:
        return None


def _extract_document(
    filename: str,
    source: bytes | Path,
    *,
    max_bytes: int | None,
    max_chars: int | None,
    max_pdf_pages: int | None = None,
) -> tuple[str, tuple[EmbeddedImage, ...] | None]:
    data = _load_checked(filename, source, max_bytes)
    ext = _ext(filename)
    try:
        if ext == ".pdf":
            text, images = _read_pdf(filename, source, max_pdf_pages)
        else:
            text, images = _parse_document(ext, filename, data), None
    except MemoryError as exc:
        raise _needs_too_much_memory(filename) from exc

    if not text.strip():
        raise EmptyDocumentError(f"{filename}: no extractable text", filename=filename)
    return (_truncate(text, max_chars) if max_chars is not None else text), images


def _load_checked(filename: str, source: bytes | Path, max_bytes: int | None) -> bytes:
    """The content after the checks every format passes; for a PDF on disk only its first bytes."""
    size = source.stat().st_size if isinstance(source, Path) else len(source)
    if not size:
        raise EmptyDocumentError(f"{filename} is empty", filename=filename)
    if max_bytes is not None and size > max_bytes:
        raise DocumentTooLargeError(
            f"{filename} exceeds the {max_bytes // (1024 * 1024)} MB per-file limit",
            filename=filename,
        )

    ext = _ext(filename)
    if ext not in SUPPORTED_DOC_EXTENSIONS:
        raise UnsupportedDocumentError(
            f"{filename} has unsupported extension '{ext}'", filename=filename
        )

    if isinstance(source, bytes):
        data = source
    elif ext == ".pdf":
        # The PDF process opens the file itself; a scanned book must not be copied into this one.
        with source.open("rb") as stream:
            data = stream.read(len(_PDF_MAGIC))
    else:
        source = data = source.read_bytes()
    _check_magic(ext, data, filename)
    if ext in {".docx", ".xlsx", ".pptx"}:
        check_office_archive(data, filename)
    return data


def _needs_too_much_memory(filename: str) -> DocumentTooLargeError:
    return DocumentTooLargeError(
        f"{filename} needs too much memory to read; split it into smaller files",
        filename=filename,
    )


def _read_pdf(
    filename: str, source: bytes | Path, max_pages: int | None
) -> tuple[str, tuple[EmbeddedImage, ...] | None]:
    if max_pages is not None:
        pages = _pdf_page_count(source)
        if pages is not None and pages > max_pages:
            raise DocumentTooLargeError(
                f"{filename} has {pages} pages, over the {max_pages}-page limit",
                filename=filename,
            )
    return _extract_pdf(source, filename)


def _parse_document(ext: str, filename: str, data: bytes) -> str:
    if ext == ".docx":
        text = _extract_docx(data, filename)
    elif ext == ".xlsx":
        text = _extract_xlsx(data, filename)
    elif ext == ".pptx":
        text = _extract_pptx(data, filename)
    elif ext == ".epub":
        text = _extract_epub(data, filename)
    elif ext in TEXT_LIKE_EXTENSIONS:
        text = _extract_text_like(data, filename)
    else:  # pragma: no cover - guarded above
        raise UnsupportedDocumentError(f"{filename}: unreachable", filename=filename)
    return text


def extract_native_pages(
    filename: str, source: bytes | Path, *, max_bytes: int
) -> list[str] | None:
    """Text by page, for the attachment parser; None for a PDF whose text cannot be read here.

    PDF routing inspects the actual text, so no page or image markers are added.
    """
    if _ext(filename) == ".pptx":
        return _native_slides(filename, source, max_bytes=max_bytes)
    if _ext(filename) != ".pdf":
        # Non-paginated local formats form one logical page, as in the legacy extractor.
        return [_extract_document(filename, source, max_bytes=max_bytes, max_chars=None)[0]]
    try:
        return list(pdf_backend.page_texts(source))
    except Exception:
        # Match the local extractor's pypdf fallback when PDFium cannot read the file.
        from pypdf import PdfReader as reader_type

        try:
            return [page.extract_text() or "" for page in reader_type(_pypdf_source(source)).pages]
        except MemoryError as exc:
            raise DocumentTooLargeError(
                f"{filename} needs too much memory to read; split it into smaller files",
                filename=filename,
            ) from exc
        except Exception:
            return None


def _native_slides(filename: str, source: bytes | Path, *, max_bytes: int) -> list[str]:
    """One text per slide of the file, so that a position here is the slide's own number.

    A slide without text, such as a blank one or a drawing, stays in its place as "".
    """
    data = _load_checked(filename, source, max_bytes)
    try:
        slides, note = _pptx_slides(data, filename)
    except MemoryError as exc:
        raise _needs_too_much_memory(filename) from exc
    with_text = [index for index, slide in enumerate(slides) if slide]
    if not with_text:
        raise EmptyDocumentError(f"{filename}: no extractable text", filename=filename)
    if note:
        slides[with_text[-1]] += f"\n\n{note}"
    return slides


def extract_text_from_path(
    file_path: str | Path,
    *,
    filename_hint: str | None = None,
    max_bytes: int | None = MAX_DOC_BYTES,
    max_chars: int | None = MAX_EXTRACTED_CHARS_PER_DOC,
) -> str:
    """Extract text from a path, optionally using a logical filename.

    Immutable workspace snapshots use content hashes as their physical names.
    ``filename_hint`` preserves the original extension so format routing never
    depends on that private storage detail.
    """
    path = Path(file_path)
    return _extract_document(
        filename_hint or path.name, path, max_bytes=max_bytes, max_chars=max_chars
    )[0]


async def extract_text_from_path_isolated(
    file_path: str | Path,
    *,
    filename_hint: str | None = None,
    max_bytes: int | None = MAX_DOC_BYTES,
    max_chars: int | None = MAX_EXTRACTED_CHARS_PER_DOC,
    timeout: float = 120.0,
) -> str:
    """Extract in a short-lived spawn process and preserve public errors."""

    path = Path(file_path)
    return await _extract_isolated(
        "deeptutor.runtime.worker_tasks:extract_document_text",
        str(path),
        filename=filename_hint or path.name,
        timeout=timeout,
        kwargs={
            "filename_hint": filename_hint,
            "max_bytes": max_bytes,
            "max_chars": max_chars,
        },
    )


def needs_isolation(filename: str) -> bool:
    """Whether reading the file runs a parser; plain text is only decoded."""
    return _ext(filename) in _OFFICE_EXTENSIONS


async def extract_text_from_bytes_isolated(
    filename: str,
    data: bytes,
    *,
    max_bytes: int | None = MAX_DOC_BYTES,
    max_chars: int | None = MAX_EXTRACTED_CHARS_PER_DOC,
    timeout: float = 120.0,
) -> str:
    """:func:`extract_text_from_bytes` that never parses inside the calling process."""
    limits = {"max_bytes": max_bytes, "max_chars": max_chars}
    if not needs_isolation(filename):
        return await asyncio.to_thread(extract_text_from_bytes, filename, data, **limits)
    return await _extract_isolated(
        "deeptutor.utils.document_extractor:extract_text_from_bytes",
        filename,
        data,
        filename=filename,
        timeout=timeout,
        kwargs=limits,
    )


async def extract_native_pages_isolated(
    filename: str,
    source: bytes | Path,
    *,
    max_bytes: int,
    timeout: float,
    wait: float | None = None,
) -> list[str] | None:
    """:func:`extract_native_pages` that never parses inside the calling process.

    ``wait`` limits queueing and reading together, ``timeout`` the reading alone.
    """
    if not needs_isolation(filename):
        return await asyncio.to_thread(extract_native_pages, filename, source, max_bytes=max_bytes)
    return await _extract_isolated(
        "deeptutor.utils.document_extractor:extract_native_pages",
        filename,
        source,
        filename=filename,
        timeout=timeout,
        kwargs={"max_bytes": max_bytes},
        wait=wait,
    )


async def _extract_isolated(
    callable_path: str,
    *args: Any,
    filename: str,
    timeout: float,
    kwargs: dict[str, Any],
    wait: float | None = None,
) -> Any:
    """Restore document errors. A stopped or crashed worker fails; nothing is retried here."""
    from deeptutor.runtime.isolated_worker import (
        IsolatedWorkerBusy,
        IsolatedWorkerCrashed,
        IsolatedWorkerError,
        IsolatedWorkerTimeout,
        run_in_isolated_process,
    )

    try:
        return await run_in_isolated_process(
            callable_path, *args, timeout=timeout, kwargs=kwargs, wait=wait
        )
    except IsolatedWorkerBusy as exc:
        raise DocumentReaderBusyError(
            f"{filename}: too many files are being read; try again later", filename=filename
        ) from exc
    except IsolatedWorkerTimeout as exc:
        raise DocumentTimeoutError(
            f"{filename}: reading took longer than {timeout:g} seconds", filename=filename
        ) from exc
    except IsolatedWorkerCrashed as exc:
        logger.warning("Document worker stopped without a result: %s", exc)
        raise DocumentReaderStoppedError(
            f"{filename}: the reader stopped before it finished; try again", filename=filename
        ) from exc
    except OSError as exc:
        logger.warning("Document worker could not start: %s", exc)
        raise DocumentReaderStoppedError(
            f"{filename}: the reader could not start; try again", filename=filename
        ) from exc
    except IsolatedWorkerError as exc:
        error_types: dict[str, type[DocumentExtractionError]] = {
            cls.__name__: cls
            for cls in (
                DocumentExtractionError,
                UnsupportedDocumentError,
                CorruptDocumentError,
                EmptyDocumentError,
                DocumentTooLargeError,
            )
        }
        error_type = error_types.get(exc.remote_type)
        if error_type is not None:
            raise error_type(
                str(exc), filename=str(exc.remote_attrs.get("filename") or filename)
            ) from exc
        if exc.remote_module == "builtins" and exc.remote_type in {
            "OSError",
            "FileNotFoundError",
            "PermissionError",
        }:
            raise OSError(str(exc)) from exc
        raise


def _extract_pdf(
    source: bytes | Path, filename: str
) -> tuple[str, tuple[EmbeddedImage, ...] | None]:
    global PdfReader, _PypdfNotDecryptedError
    try:
        pages = [
            f"--- Page {number} ---\n{text}"
            for number, text in enumerate(pdf_backend.page_texts(source), 1)
        ]
        pdf_images = extract_pdf_images(source)
        if pdf_images.collection.images:
            for page_number, indices in pdf_images.page_map:
                pages[page_number - 1] += "\n" + "\n".join(
                    build_marker(pdf_images.collection.images[index]) for index in indices
                )
            note = pdf_images.collection.summary_note()
            if note:
                pages.append(note)
        return "\n\n".join(pages), pdf_images.collection.images
    except MemoryError:
        raise
    except pdf_backend.EncryptedPDFError as exc:
        raise CorruptDocumentError(
            f"{filename} is encrypted and cannot be read", filename=filename
        ) from exc
    except Exception as exc:
        logger.warning("PDFium failed on %s: %s — falling back to pypdf", filename, exc)

    if PdfReader is _NOT_LOADED:
        try:
            from pypdf import PdfReader as reader_type
            from pypdf.errors import FileNotDecryptedError

            PdfReader = reader_type
            _PypdfNotDecryptedError = FileNotDecryptedError
        except ImportError:  # pragma: no cover
            PdfReader = None
            _PypdfNotDecryptedError = Exception

    if PdfReader is None:
        raise CorruptDocumentError(
            f"{filename}: no PDF reader available (install pypdfium2 or pypdf)",
            filename=filename,
        )
    try:
        reader = PdfReader(_pypdf_source(source))
        if getattr(reader, "is_encrypted", False):
            raise CorruptDocumentError(
                f"{filename} is encrypted and cannot be read", filename=filename
            )
        pages = [
            f"--- Page {i} ---\n{page.extract_text() or ''}"
            for i, page in enumerate(reader.pages, 1)
        ]
        return "\n\n".join(pages), None
    except (CorruptDocumentError, MemoryError):
        raise
    except _PypdfNotDecryptedError as exc:
        raise CorruptDocumentError(
            f"{filename} is encrypted and cannot be read", filename=filename
        ) from exc
    except Exception as exc:
        raise CorruptDocumentError(
            f"{filename}: failed to read PDF ({exc})", filename=filename
        ) from exc


def _extract_docx(data: bytes, filename: str) -> str:
    """Body text with inline ``[图片 N: name]`` markers where images sit.

    The rich OOXML walk is primary: it sees table text that ``doc.paragraphs``
    misses, and it is the only variant that knows where the pictures are. The
    python-docx / raw-OOXML paths remain as fallbacks for documents the safe
    XML parser refuses.
    """
    try:
        rich = extract_docx_rich(data)
    except MemoryError:
        raise
    except Exception as exc:
        rich = None
        logger.info("docx rich extraction failed on %s; falling back: %s", filename, exc)

    if rich is not None:
        text = "\n\n".join(rich.paragraphs)
        note = rich.collection.summary_note()
        if note:
            text = f"{text}\n\n{note}" if text else note
        if text.strip():
            return text

    global DocxDocument
    if DocxDocument is _NOT_LOADED:
        try:
            from docx import Document as document_type

            DocxDocument = document_type
        except ImportError:  # pragma: no cover
            DocxDocument = None

    primary_error: Exception | None = None
    primary_text = ""
    if DocxDocument is not None:
        try:
            doc = DocxDocument(io.BytesIO(data))
            paragraphs = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
            primary_text = "\n\n".join(paragraphs)
        except MemoryError:
            raise
        except Exception as exc:
            primary_error = exc
            logger.info("python-docx failed on %s; falling back to raw OOXML: %s", filename, exc)

    fallback = _extract_docx_ooxml(data, filename)
    # The raw OOXML path shares the namespace-aware renderer used by rich
    # extraction, so it preserves native math and table content that
    # python-docx's ``Paragraph.text`` can silently flatten or omit. Prefer it
    # whenever it succeeds; length is not a correctness signal for equations.
    if fallback.strip():
        return fallback
    if primary_text.strip():
        return primary_text

    if DocxDocument is None:
        raise CorruptDocumentError(
            f"{filename}: python-docx not installed and OOXML fallback found no text",
            filename=filename,
        )
    if primary_error is not None:
        raise CorruptDocumentError(
            f"{filename}: failed to open DOCX ({primary_error})", filename=filename
        ) from primary_error
    return ""


def _extract_xlsx(data: bytes, filename: str) -> str:
    global load_workbook
    if load_workbook is _NOT_LOADED:
        try:
            from openpyxl import load_workbook as workbook_loader

            load_workbook = workbook_loader
        except ImportError:  # pragma: no cover
            load_workbook = None

    if load_workbook is None:
        return _extract_xlsx_ooxml(data, filename)
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except MemoryError:
        raise
    except Exception as exc:
        logger.info("openpyxl failed on %s; falling back to raw OOXML: %s", filename, exc)
        fallback = _extract_xlsx_ooxml(data, filename)
        if fallback.strip():
            return fallback
        raise CorruptDocumentError(
            f"{filename}: failed to open XLSX ({exc})", filename=filename
        ) from exc
    try:
        sheets: list[str] = []
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows: list[str] = []
            for row in ws.iter_rows(values_only=True):
                row_text = "\t".join(str(cell) if cell is not None else "" for cell in row)
                if row_text.strip():
                    rows.append(row_text)
            if rows:
                sheets.append(f"--- Sheet: {sheet_name} ---\n" + "\n".join(rows))
        return "\n\n".join(sheets)
    except MemoryError:
        raise
    except Exception as exc:  # Rows are parsed only now, so a damaged sheet shows up here.
        raise CorruptDocumentError(
            f"{filename}: failed to read XLSX ({exc})", filename=filename
        ) from exc
    finally:
        wb.close()


def _extract_pptx(data: bytes, filename: str) -> str:
    """The slides that have text, each under its own number."""
    slides, note = _pptx_slides(data, filename)
    parts = [f"--- Slide {index} ---\n{slide}" for index, slide in enumerate(slides, 1) if slide]
    return "\n\n".join([*parts, note] if note else parts)


def _pptx_slides(data: bytes, filename: str) -> tuple[list[str], str]:
    """Text of every slide in order, "" where there is none, and a note on skipped pictures.

    Slide text comes with image markers; the legacy text-only paths follow if that fails.
    """
    try:
        rich = extract_pptx_rich(data)
    except MemoryError:
        raise
    except Exception as exc:
        rich = None
        logger.info("pptx rich extraction failed on %s; falling back: %s", filename, exc)

    if rich is not None and any(slide.strip() for slide in rich.slides):
        return [slide.rstrip() for slide in rich.slides], rich.collection.summary_note()

    global PptxPresentation
    if PptxPresentation is _NOT_LOADED:
        try:
            from pptx import Presentation as presentation_type

            PptxPresentation = presentation_type
        except ImportError:  # pragma: no cover
            PptxPresentation = None

    if PptxPresentation is None:
        return _pptx_slides_ooxml(data, filename), ""
    try:
        prs = PptxPresentation(io.BytesIO(data))
    except MemoryError:
        raise
    except Exception as exc:
        logger.info("python-pptx failed on %s; falling back to raw OOXML: %s", filename, exc)
        fallback = _pptx_slides_ooxml(data, filename)
        if any(fallback):
            return fallback, ""
        raise CorruptDocumentError(
            f"{filename}: failed to open PPTX ({exc})", filename=filename
        ) from exc
    slides: list[str] = []
    for slide in prs.slides:
        slide_text: list[str] = []
        for shape in slide.shapes:
            _collect_pptx_shape_text(shape, slide_text)
        slides.append("\n".join(slide_text).rstrip())
    return slides, ""


def _extract_text_like(data: bytes, filename: str) -> str:
    """Decode a plain-text / code / config / markup file.

    Uses the same encoding fallback chain as the KB pipeline
    (``FileTypeRouter.decode_bytes``) so a GBK-encoded Python file or a
    UTF-8-BOM Markdown works the same way in both places.
    """
    try:
        return FileTypeRouter.decode_bytes(data)
    except Exception as exc:  # pragma: no cover - decode_bytes never raises
        raise CorruptDocumentError(
            f"{filename}: failed to decode text ({exc})", filename=filename
        ) from exc


def _epub_parse_member(zf: zipfile.ZipFile, member: str, filename: str) -> Any | None:
    """Parse one XML/XHTML member, returning ``None`` when unreadable.

    Real-world EPUBs occasionally ship sloppy XHTML (undeclared entities,
    stray tags); a single bad chapter must not sink the whole book, so parse
    failures are logged and skipped instead of raising.
    """
    try:
        return _parse_xml_member(zf, member, filename)
    except CorruptDocumentError as exc:
        logger.warning("EPUB %s: skipping unparseable member %s (%s)", filename, member, exc)
        return None


class _EpubHTMLTextParser(HTMLParser):
    """Best-effort text renderer for EPUB chapters that are not valid XML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        tag = tag.lower()
        if tag in {"script", "style"}:
            self._ignored_depth += 1
        elif not self._ignored_depth and tag == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style"} and self._ignored_depth:
            self._ignored_depth -= 1
        elif not self._ignored_depth and tag in _EPUB_BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            self.parts.append(data)


def _epub_render_text(element: Any, parts: list[str]) -> None:
    """Append the text of one XHTML element and its subtree to ``parts``.

    Element text is emitted before its children and each child's tail after
    it, preserving the document's word spacing. Block-level tags contribute a
    paragraph break; ``script``/``style`` subtrees are dropped entirely.
    """
    tag = _local_name(element.tag) if isinstance(element.tag, str) else ""
    if tag in {"head", "script", "style"}:
        return
    if element.text:
        parts.append(element.text)
    if tag == "br":
        parts.append("\n")
    for child in element:
        _epub_render_text(child, parts)
        if child.tail:
            parts.append(child.tail)
    if tag in _EPUB_BLOCK_TAGS:
        parts.append("\n\n")


def _epub_xhtml_text(root: Any) -> str:
    """Render one XHTML document as plain text with paragraph breaks.

    Keeps the source whitespace of text nodes (XHTML carries its own word
    spacing) and collapses each line afterwards, so ``<b>world</b>.`` stays
    ``world.`` instead of gaining a stray space.
    """
    parts: list[str] = []
    _epub_render_text(root, parts)
    return _normalize_epub_text(parts)


def _normalize_epub_text(parts: Iterable[str]) -> str:
    raw = "".join(parts)
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw.split("\n")]
    return "\n".join(line for line in lines if line)


def _epub_chapter_text(zf: zipfile.ZipFile, member: str, filename: str) -> str:
    """Render a chapter as XHTML, falling back to tolerant HTML parsing."""
    try:
        root = _parse_xml_member(zf, member, filename)
    except CorruptDocumentError as exc:
        try:
            raw = zf.read(member)
            parser = _EpubHTMLTextParser()
            parser.feed(FileTypeRouter.decode_bytes(raw))
            parser.close()
        except Exception:
            logger.warning("EPUB %s: skipping unparseable member %s", filename, member)
            return ""
        text = _normalize_epub_text(parser.parts)
        if text:
            logger.info("EPUB %s: used tolerant HTML parser for %s (%s)", filename, member, exc)
        return text
    return _epub_xhtml_text(root) if root is not None else ""


def _epub_html_members(names: list[str]) -> list[str]:
    """Archive members that look like XHTML content, in archive order."""
    return [name for name in names if _ext(name) in _EPUB_CONTENT_EXTENSIONS]


def _epub_is_packaging_residue(name: str) -> bool:
    """Whether an archive member is packaging leftovers, not book content.

    macOS writes a ``__MACOSX/`` tree of AppleDouble resource forks (``._x``)
    alongside the real files. They carry the content file's extension while
    holding binary metadata, so a fallback that matches on extension alone
    reads them as chapters.
    """
    return any(part == "__MACOSX" or part.startswith(".") for part in name.split("/") if part)


def _epub_open_package(
    zf: zipfile.ZipFile,
    filename: str,
) -> tuple[list[str], str, Any | None]:
    """Locate an EPUB's package document: content members, OPF path, OPF root.

    The standard chain is ``META-INF/container.xml`` -> ``rootfile`` -> OPF.
    Finder's "Compress" wraps the selection in a folder, which puts that whole
    chain one level down; looking only at the archive root made every such
    book fall back to extension matching, losing spine order and picking up
    ``__MACOSX`` resource forks as chapters (#1447). Resolving the wrapper
    here keeps both readers of the package — spine and navigation — agreeing
    on where the book is.
    """
    names = [name for name in zf.namelist() if not _epub_is_packaging_residue(name)]
    container = next((name for name in names if name.endswith(_EPUB_CONTAINER_PATH)), "")
    if not container:
        return names, "", None
    prefix = container[: -len(_EPUB_CONTAINER_PATH)]

    container_root = _epub_parse_member(zf, container, filename)
    if container_root is None:
        return names, "", None

    rootfile = ""
    for node in container_root.iter():
        if _local_name(node.tag) == "rootfile":
            rootfile = node.get("full-path") or ""
            break
    opf_path = f"{prefix}{rootfile}" if rootfile else ""
    if not opf_path or opf_path not in set(names):
        return names, "", None

    return names, opf_path, _epub_parse_member(zf, opf_path, filename)


def _epub_content_files(zf: zipfile.ZipFile, filename: str) -> list[str]:
    """Resolve the XHTML content documents of an EPUB in reading order.

    Falls back to every HTML/XHTML member in archive order when package
    metadata is missing or unusable.
    """
    names, opf_path, opf_root = _epub_open_package(zf, filename)
    name_set = set(names)
    if opf_root is None:
        return _epub_html_members(names)

    manifest: dict[str, str] = {}
    spine_ids: list[str] = []
    for node in opf_root.iter():
        name = _local_name(node.tag)
        if name == "item":
            item_id = node.get("id")
            href = node.get("href")
            if item_id and href:
                manifest[item_id] = href
        elif name == "itemref":
            idref = node.get("idref")
            if idref:
                spine_ids.append(idref)

    opf_dir = posixpath.dirname(opf_path)
    ordered: list[str] = []
    seen: set[str] = set()
    for idref in spine_ids:
        href = manifest.get(idref)
        if not href:
            continue
        member = posixpath.normpath(posixpath.join(opf_dir, unquote(href.split("#", 1)[0])))
        if member in name_set and member not in seen:
            ordered.append(member)
            seen.add(member)
    return ordered or _epub_html_members(names)


def _epub_element_text(node: Any) -> str:
    return re.sub(r"\s+", " ", "".join(node.itertext())).strip()


def _epub_package_navigation(
    zf: zipfile.ZipFile,
    filename: str,
    spine_members: list[str],
) -> list[EpubOutlineItem]:
    """Read EPUB3 nav or EPUB2 NCX entries and map them to spine locators."""
    _, opf_path, opf_root = _epub_open_package(zf, filename)
    if opf_root is None:
        return []

    opf_dir = posixpath.dirname(opf_path)
    nav_member = ""
    ncx_member = ""
    spine_toc = ""
    manifest: dict[str, tuple[str, str]] = {}
    for node in opf_root.iter():
        name = _local_name(node.tag)
        if name == "item":
            item_id = str(node.get("id") or "")
            href = str(node.get("href") or "")
            properties = str(node.get("properties") or "")
            media_type = str(node.get("media-type") or "")
            if item_id and href:
                manifest[item_id] = (href, media_type)
                if "nav" in properties.split():
                    nav_member = posixpath.normpath(
                        posixpath.join(opf_dir, unquote(href.split("#", 1)[0]))
                    )
        elif name == "spine":
            spine_toc = str(node.get("toc") or "")

    if spine_toc in manifest:
        href, media_type = manifest[spine_toc]
        if media_type == "application/x-dtbncx+xml" or href.lower().endswith(".ncx"):
            ncx_member = posixpath.normpath(posixpath.join(opf_dir, unquote(href.split("#", 1)[0])))

    locator_by_member = {member: index for index, member in enumerate(spine_members, start=1)}

    def resolve_target(href: str, base_member: str) -> tuple[int, str, str]:
        raw_path, separator, raw_anchor = href.partition("#")
        path = unquote(raw_path)
        member = posixpath.normpath(posixpath.join(posixpath.dirname(base_member), path))
        return (
            locator_by_member.get(member, 0),
            member,
            unquote(raw_anchor) if separator else "",
        )

    rows: list[EpubOutlineItem] = []
    if nav_member:
        nav_root = _epub_parse_member(zf, nav_member, filename)
        if nav_root is not None:
            nav_nodes = [node for node in nav_root.iter() if _local_name(node.tag) == "nav"]
            toc_nav = next(
                (
                    node
                    for node in nav_nodes
                    if "toc"
                    in str(
                        node.get("{http://www.idpf.org/2007/ops}type")
                        or node.get("epub:type")
                        or ""
                    ).split()
                ),
                nav_nodes[0] if nav_nodes else None,
            )

            def walk_nav(node: Any, level: int) -> None:
                for child in node:
                    name = _local_name(child.tag)
                    if name == "li":
                        link = next(
                            (item for item in child if _local_name(item.tag) in {"a", "span"}),
                            None,
                        )
                        href = str(link.get("href") or "") if link is not None else ""
                        title = _epub_element_text(link) if link is not None else ""
                        locator, source_href, source_anchor = (
                            resolve_target(href, nav_member) if href else (0, "", "")
                        )
                        if locator and title:
                            rows.append(
                                EpubOutlineItem(
                                    locator,
                                    title,
                                    max(1, level),
                                    source_href,
                                    source_anchor,
                                )
                            )
                        for item in child:
                            if _local_name(item.tag) == "ol":
                                walk_nav(item, level + 1)
                    elif name == "ol":
                        walk_nav(child, level)

            if toc_nav is not None:
                walk_nav(toc_nav, 1)

    if not rows and ncx_member:
        ncx_root = _epub_parse_member(zf, ncx_member, filename)
        if ncx_root is not None:

            def walk_ncx(node: Any, level: int) -> None:
                for point in node:
                    if _local_name(point.tag) != "navPoint":
                        continue
                    label = next(
                        (item for item in point.iter() if _local_name(item.tag) == "navLabel"),
                        None,
                    )
                    content = next(
                        (item for item in point if _local_name(item.tag) == "content"),
                        None,
                    )
                    title = _epub_element_text(label) if label is not None else ""
                    href = str(content.get("src") or "") if content is not None else ""
                    locator, source_href, source_anchor = (
                        resolve_target(href, ncx_member) if href else (0, "", "")
                    )
                    if locator and title:
                        rows.append(
                            EpubOutlineItem(
                                locator,
                                title,
                                max(1, level),
                                source_href,
                                source_anchor,
                            )
                        )
                    walk_ncx(point, level + 1)

            nav_map = next(
                (node for node in ncx_root.iter() if _local_name(node.tag) == "navMap"),
                None,
            )
            if nav_map is not None:
                walk_ncx(nav_map, 1)
    return rows


def extract_epub_spine(
    data: bytes,
    filename: str,
) -> tuple[tuple[EpubSpineUnit, ...], tuple[EpubOutlineItem, ...]]:
    """Return safe, source-addressed EPUB spine units and its nested outline."""
    _check_magic(".epub", data, filename)
    with _open_ooxml(data, filename) as zf:
        _validate_epub_archive(zf, filename)
        members = _epub_content_files(zf, filename)
        units: list[EpubSpineUnit] = []
        for member in members:
            text = _epub_chapter_text(zf, member, filename)
            heading = ""
            root = _epub_parse_member(zf, member, filename)
            if root is not None:
                heading_node = next(
                    (
                        node
                        for node in root.iter()
                        if _local_name(node.tag) in {"h1", "h2", "title"}
                        and _epub_element_text(node)
                    ),
                    None,
                )
                if heading_node is not None:
                    heading = _epub_element_text(heading_node)
            units.append(EpubSpineUnit(href=member, text=text, title=heading))
        outline = _epub_package_navigation(zf, filename, members)
    return tuple(units), tuple(outline)


def normalize_epub_archive(data: bytes, filename: str) -> bytes:
    """Return an EPUB archive that browser OCF readers can open directly.

    The text extractor understands Finder-style packages with a top-level
    directory and ``__MACOSX`` residue. Browser EPUB readers are stricter: they
    expect ``META-INF/container.xml`` at the archive root. Repack only those
    non-conforming archives so ordinary books keep their original bytes.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            _validate_epub_archive(zf, filename)
            infos = [info for info in zf.infolist() if not info.is_dir()]
            useful = [info for info in infos if not _epub_is_packaging_residue(info.filename)]
            has_residue = len(useful) != len(infos)
            container = next(
                (info.filename for info in useful if info.filename.endswith(_EPUB_CONTAINER_PATH)),
                "",
            )
            prefix = container[: -len(_EPUB_CONTAINER_PATH)] if container else ""
            if prefix and not all(info.filename.startswith(prefix) for info in useful):
                # A package document buried among unrelated root files is not
                # a wrapped book. Leave it for the extractor's fallback path.
                prefix = ""
            if not prefix and not has_residue:
                return data

            output = io.BytesIO()
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as normalized:
                mimetype_name = f"{prefix}mimetype"
                mimetype_info = next(
                    (info for info in useful if info.filename == mimetype_name), None
                )
                if mimetype_info is None:
                    normalized.writestr(
                        "mimetype",
                        b"application/epub+zip",
                        compress_type=zipfile.ZIP_STORED,
                    )
                else:
                    normalized.writestr(
                        "mimetype",
                        zf.read(mimetype_info),
                        compress_type=zipfile.ZIP_STORED,
                    )

                for info in useful:
                    name = info.filename[len(prefix) :] if prefix else info.filename
                    if not name or name == "mimetype":
                        continue
                    normalized.writestr(name, zf.read(info), compress_type=zipfile.ZIP_DEFLATED)
            return output.getvalue()
    except zipfile.BadZipFile as exc:
        raise CorruptDocumentError(
            f"{filename}: failed to open Office ZIP package ({exc})", filename=filename
        ) from exc
    except OSError as exc:
        raise CorruptDocumentError(
            f"{filename}: failed to normalize EPUB archive ({exc})", filename=filename
        ) from exc


def _extract_epub(data: bytes, filename: str) -> str:
    """Extract the reading text of an EPUB with only the standard library."""
    units, _ = extract_epub_spine(data, filename)
    return "\n\n".join(unit.text for unit in units if unit.text)


def _validate_epub_archive(zf: zipfile.ZipFile, filename: str) -> None:
    """Reject oversized or suspicious EPUB ZIPs before reading any member."""
    members = [info for info in zf.infolist() if not info.is_dir()]
    if len(members) > _EPUB_MAX_MEMBERS:
        raise DocumentTooLargeError(
            f"{filename}: EPUB has too many archive members ({len(members)})",
            filename=filename,
        )

    total = 0
    for info in members:
        if info.file_size > _EPUB_MAX_MEMBER_BYTES:
            raise DocumentTooLargeError(
                f"{filename}: EPUB member {info.filename} is too large",
                filename=filename,
            )
        total += info.file_size
        if total > _EPUB_MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise DocumentTooLargeError(
                f"{filename}: EPUB uncompressed contents are too large",
                filename=filename,
            )
        if info.compress_size and info.file_size / info.compress_size > _EPUB_MAX_COMPRESSION_RATIO:
            raise DocumentTooLargeError(
                f"{filename}: EPUB member {info.filename} has a suspicious compression ratio",
                filename=filename,
            )


def check_office_archive(data: bytes, filename: str) -> None:
    """Refuse an Office file that would unpack into far more than course material holds.

    Only the archive's directory is read. A directory with false sizes gets past this check; the
    memory limit of the reading process stops that file.
    """

    def refuse(reason: str) -> DocumentTooLargeError:
        return DocumentTooLargeError(
            f"{filename} {reason}; split it into smaller files", filename=filename
        )

    # zipfile builds an object per entry, so an oversized directory is refused before that.
    # Entries average about 100 bytes. The size stands in the end record, which only a comment of
    # up to 64 KB may follow. The format for archives over 4 GB puts a locator before that record
    # and keeps the real size elsewhere; no file accepted here needs it.
    tail = data[-(65_557 + 20) :]
    sizes = [
        int.from_bytes(tail[found.start() + 12 : found.start() + 16], "little")
        for found in re.finditer(rb"PK\x05\x06", tail)
    ]
    if b"PK\x06\x07" in tail or any(size > _OFFICE_MAX_MEMBERS * 300 for size in sizes):
        raise refuse("contains too many parts")
    with _open_ooxml(data, filename) as zf:
        members = [info for info in zf.infolist() if not info.is_dir()]
    if len(members) > _OFFICE_MAX_MEMBERS:
        raise refuse(f"contains too many parts ({len(members)})")
    if sum(info.file_size for info in members) > _OFFICE_MAX_TOTAL_BYTES:
        raise refuse(f"unpacks to more than {_OFFICE_MAX_TOTAL_BYTES // 1024**2} MB")
    # Anything that is not a known picture, sound or font counts as text to be parsed.
    text = [info for info in members if _ext(info.filename) not in _OFFICE_MEDIA_EXTENSIONS]
    for info in text:
        sheet = info.filename.startswith("xl/worksheets/")
        limit = _OFFICE_MAX_SHEET_BYTES if sheet else _OFFICE_MAX_TEXT_MEMBER_BYTES
        if info.file_size > limit:
            raise refuse(f"has a sheet or text part over {limit // 1024**2} MB")
    if sum(info.file_size for info in text) > _OFFICE_MAX_TEXT_BYTES:
        raise refuse(f"has more than {_OFFICE_MAX_TEXT_BYTES // 1024**2} MB of text and tables")
    if any(
        info.file_size > _OFFICE_RATIO_MIN_BYTES
        and info.file_size > info.compress_size * _OFFICE_MAX_TEXT_RATIO
        for info in text
    ):
        raise refuse("is packed in an unusual way")


def _open_ooxml(data: bytes, filename: str) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise CorruptDocumentError(
            f"{filename}: failed to open Office ZIP package ({exc})", filename=filename
        ) from exc


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_xml_member(zf: zipfile.ZipFile, member: str, filename: str) -> Any | None:
    try:
        raw = zf.read(member)
    except KeyError:
        return None
    from defusedxml import ElementTree as DefusedElementTree
    from defusedxml.common import DefusedXmlException

    try:
        return DefusedElementTree.fromstring(raw)
    except (DefusedElementTree.ParseError, DefusedXmlException) as exc:
        raise CorruptDocumentError(
            f"{filename}: failed to parse {member} ({exc})", filename=filename
        ) from exc


def _collect_ooxml_text(node: Any) -> str:
    parts: list[str] = []
    for child in node.iter():
        name = _local_name(child.tag)
        if name == "t" and child.text:
            parts.append(child.text)
        elif name == "tab":
            parts.append("\t")
        elif name in {"br", "cr"}:
            parts.append("\n")
    return "".join(parts).strip()


def _extract_paragraph_text(
    root: Any, *, renderer: Callable[[Any], str] = _collect_ooxml_text
) -> list[str]:
    paragraphs: list[str] = []
    for node in root.iter():
        if _local_name(node.tag) != "p":
            continue
        text = renderer(node).strip()
        if text:
            paragraphs.append(text)
    if paragraphs:
        return paragraphs
    text = renderer(root).strip()
    return [text] if text else []


def _extract_docx_ooxml(data: bytes, filename: str) -> str:
    with _open_ooxml(data, filename) as zf:
        names = zf.namelist()
        content_members = ["word/document.xml"]
        content_members.extend(
            sorted(
                name
                for name in names
                if re.match(r"word/(header|footer|footnotes|endnotes|comments)\d*\.xml$", name)
            )
        )

        chunks: list[str] = []
        for member in content_members:
            root = _parse_xml_member(zf, member, filename)
            if root is None:
                continue
            chunks.extend(_extract_paragraph_text(root, renderer=render_docx_text))
        return "\n\n".join(chunks)


def _xlsx_shared_strings(zf: zipfile.ZipFile, filename: str) -> list[str]:
    root = _parse_xml_member(zf, "xl/sharedStrings.xml", filename)
    if root is None:
        return []
    strings: list[str] = []
    for node in root:
        if _local_name(node.tag) != "si":
            continue
        strings.append(_collect_ooxml_text(node))
    return strings


def _xlsx_sheet_names(zf: zipfile.ZipFile, filename: str) -> dict[str, str]:
    root = _parse_xml_member(zf, "xl/workbook.xml", filename)
    if root is None:
        return {}
    out: dict[str, str] = {}
    index = 1
    for node in root.iter():
        if _local_name(node.tag) != "sheet":
            continue
        sheet_name = node.attrib.get("name") or f"sheet{index}"
        sheet_id = node.attrib.get("sheetId") or str(index)
        out[f"xl/worksheets/sheet{sheet_id}.xml"] = sheet_name
        index += 1
    return out


def _xlsx_cell_text(cell: Any, shared_strings: list[str]) -> str:
    cell_type = cell.attrib.get("t", "")
    if cell_type == "inlineStr":
        return _collect_ooxml_text(cell)

    value = ""
    for child in cell:
        if _local_name(child.tag) == "v":
            value = child.text or ""
            break

    if cell_type == "s":
        try:
            return shared_strings[int(value)]
        except (ValueError, IndexError):
            return value
    return value


def _extract_xlsx_ooxml(data: bytes, filename: str) -> str:
    with _open_ooxml(data, filename) as zf:
        shared_strings = _xlsx_shared_strings(zf, filename)
        sheet_names = _xlsx_sheet_names(zf, filename)
        sheet_members = sorted(
            (name for name in zf.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", name)),
            key=lambda name: [
                int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)
            ],
        )

        sheets: list[str] = []
        for index, member in enumerate(sheet_members, 1):
            root = _parse_xml_member(zf, member, filename)
            if root is None:
                continue
            rows: list[str] = []
            for row in root.iter():
                if _local_name(row.tag) != "row":
                    continue
                cells: list[str] = []
                for cell in row:
                    if _local_name(cell.tag) != "c":
                        continue
                    reference = re.fullmatch(r"([A-Za-z]{1,3})[1-9]\d*", cell.get("r", ""))
                    column = 0
                    if reference:
                        for letter in reference.group(1).upper():
                            column = column * 26 + ord(letter) - ord("A") + 1
                    text = _xlsx_cell_text(cell, shared_strings)
                    # XFD is the final Excel column. Invalid/missing references
                    # keep the legacy sequential fallback without huge padding.
                    if 1 <= column <= 16384:
                        cells.extend([""] * max(0, column - len(cells)))
                        cells[column - 1] = text
                    else:
                        cells.append(text)
                row_text = "\t".join(cells)
                if row_text.strip():
                    rows.append(row_text)
            if rows:
                sheet_name = sheet_names.get(member, f"sheet{index}")
                sheets.append(f"--- Sheet: {sheet_name} ---\n" + "\n".join(rows))
        return "\n\n".join(sheets)


def _pptx_slides_ooxml(data: bytes, filename: str) -> list[str]:
    with _open_ooxml(data, filename) as zf:
        slides: list[str] = []
        for member in ordered_pptx_slide_members(zf):
            root = _parse_xml_member(zf, member, filename)
            paragraphs = _extract_paragraph_text(root) if root is not None else []
            slides.append("\n".join(paragraphs).rstrip())
        return slides


def _collect_pptx_shape_text(shape, out: list[str]) -> None:
    """Recurse into groups + tables, same semantics as nanobot's version."""
    sub_shapes = getattr(shape, "shapes", None)
    if sub_shapes is not None:
        for sub in sub_shapes:
            _collect_pptx_shape_text(sub, out)
        return

    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            line = "\t".join(cell for cell in cells if cell)
            if line:
                out.append(line)
        return

    text = getattr(shape, "text", "")
    if text:
        out.append(text)


def _embedded_images_for_document(filename: str, data: bytes) -> tuple[EmbeddedImage, ...]:
    """Best-effort embedded-image harvest for the chat attachment path.

    Re-parses the document after the text pass (the shared text API stays
    text-only for its many callers). Failures never fail the message — the
    text extraction result stands on its own.
    """
    ext = _ext(filename)
    try:
        if ext == ".docx":
            return extract_docx_rich(data).collection.images
        if ext == ".pptx":
            return extract_pptx_rich(data).collection.images
        if ext == ".pdf":
            return extract_pdf_images(data).collection.images
    except Exception:
        logger.info("embedded image extraction failed for %s", filename, exc_info=True)
    return ()


def _file_digest(path: Path) -> str:
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def _unreadable_batch(records: list[dict], reason: str) -> tuple[list[str], list[dict]]:
    """Per-document "could not be read" result for a batch that never ran."""
    doc_texts: list[str] = []
    failed: list[dict] = []
    for record in records:
        filename = str(record.get("filename") or "")
        if is_document_extension(filename) and record.pop("path", ""):
            doc_texts.append(f"[File: {filename} — could not be read: {reason}]")
            record = {
                **record,
                "base64": "",
                "extracted_chars": 0,
                "extraction_error": reason,
                "too_large": True,  # the configured parser must skip it too
            }
        failed.append(record)
    return doc_texts, failed


async def extract_chat_documents(
    records: list[dict],
    *,
    timeout: float = CHAT_EXTRACTION_TIMEOUT_SECONDS,
    retain_native_pdf_markdown: bool = True,
) -> tuple[list[str], list[dict]]:
    """Parse documents in an isolated process, off the API event loop.

    ``retain_native_pdf_markdown`` must be False when the records will not go
    through ``parse_chat_pdf_attachments``, the only consumer that pops the
    retained Markdown; otherwise it is persisted with the records.

    A timeout, a worker crash or a failure to start the worker degrades to a
    per-document "could not be read" result so the turn still proceeds.
    """
    if not any(
        needs_isolation(str(record.get("filename") or "")) and record.get("path")
        for record in records
    ):
        return await asyncio.to_thread(
            extract_documents_from_records, records, limits=_current_limits()
        )

    from deeptutor.runtime.isolated_worker import (
        IsolatedWorkerBusy,
        IsolatedWorkerCrashed,
        IsolatedWorkerError,
        IsolatedWorkerTimeout,
        run_in_isolated_process,
    )

    # Keep the full batch together so quotas and embedded image ordering match
    # the in-process extraction. Resolve the policy in the caller's workspace.
    # Time spent queueing for a worker slot (shared with KB indexing) counts
    # toward the deadline.
    try:
        return await run_in_isolated_process(
            "deeptutor.utils.document_extractor:extract_documents_from_records",
            records,
            timeout=timeout,
            wait=timeout,
            kwargs={
                "limits": _current_limits(),
                "retain_native_pdf_markdown": retain_native_pdf_markdown,
                "max_pdf_pages": MAX_CHAT_PDF_PAGES,
            },
        )
    except IsolatedWorkerBusy:
        reason = "many files are being read right now; the student can send it again later"
        logger.warning("Chat attachment extraction waited %gs for a free reader", timeout)
    except (IsolatedWorkerTimeout, TimeoutError):
        reason = f"reading took longer than {timeout:g} seconds"
        logger.warning("Chat attachment extraction timed out after %gs", timeout)
    except IsolatedWorkerCrashed as exc:
        reason = "the reader stopped before it finished; the student can send it again"
        logger.warning("Chat attachment extraction worker stopped: %s", exc)
    except IsolatedWorkerError as exc:
        reason = "the reader failed on this file"
        logger.warning("Chat attachment extraction worker failed: %s", exc)
    except Exception as exc:  # worker could not start, request not picklable, ...
        reason = "the reader could not be started"
        logger.warning("Chat attachment extraction could not run: %s", exc, exc_info=True)
    return _unreadable_batch(records, reason)


def extract_documents_from_records(
    records: Iterable[dict],
    *,
    limits: tuple[int, int, int, int] | None = None,
    retain_native_pdf_markdown: bool = False,
    max_pdf_pages: int | None = None,
) -> tuple[list[str], list[dict]]:
    """Process a list of attachment records from the WS payload.

    Parameters
    ----------
    records:
        Attachment records of the turn (``{"type", "url", "filename", "mime_type"}``);
        ``path`` names the file of each document to read and is removed.
    limits:
        Optional caller-resolved per-file and total byte and text quotas,
        in the same order as ``_current_limits()``.
    retain_native_pdf_markdown:
        Include the complete native Markdown and source digest for the chat
        parser to consume before saving attachment records.
    max_pdf_pages:
        Refuse PDFs with more pages before any page is read; the record is
        flagged ``too_large`` so the configured parser skips it too.

    Returns
    -------
    (doc_texts, updated_records)
        ``doc_texts`` is a list of strings formatted as
        ``"[File: <name>]\\n<text>"`` (one per processed or skipped doc).
        ``updated_records`` is the input list with an ``extracted_chars`` field added, and the extracted plain text
        stored under ``extracted_text`` so the chat UI can preview office
        documents without re-running the parser. Image / non-document
        records are returned unchanged.

        Documents with embedded pictures additionally emit image-type
        records (one per extracted picture, base64-filled, ``embedded``
        flag set) immediately after the document's own record; callers
        persist them so the multimodal pipeline forwards the pictures to
        vision-capable models and the UI previews them inline.
    """
    doc_texts: list[str] = []
    updated: list[dict] = []
    max_file_bytes, max_total_bytes, max_chars_per_doc, max_chars_total = (
        limits if limits is not None else _current_limits()
    )
    total_bytes = 0
    total_chars = 0
    over_quota = False
    embedded_images = 0
    embedded_image_bytes = 0

    for raw in records:
        record = dict(raw)
        filename = str(record.get("filename") or "")
        if not is_document_extension(filename):
            updated.append(record)
            continue

        path = record.pop("path", "")
        if not path:
            updated.append(record)
            continue
        source = Path(path)

        if over_quota:
            doc_texts.append(f"[File: {filename} — skipped: total attachment quota exceeded]")
            record["base64"] = ""
            record["extracted_chars"] = 0
            updated.append(record)
            continue

        try:
            size = source.stat().st_size
        except OSError:
            doc_texts.append(f"[File: {filename} — could not be read: the file is gone]")
            record["base64"] = ""
            record["extracted_chars"] = 0
            updated.append(record)
            continue

        if total_bytes + size > max_total_bytes:
            over_quota = True
            doc_texts.append(f"[File: {filename} — skipped: total attachment quota exceeded]")
            record["base64"] = ""
            record["extracted_chars"] = 0
            updated.append(record)
            continue

        total_bytes += size
        retain_markdown = retain_native_pdf_markdown and _ext(filename) == ".pdf"

        try:
            text, images = _extract_document(
                filename,
                # Pictures of a PDF are only found in its bytes.
                source.read_bytes() if size <= max_file_bytes else source,
                max_bytes=max_file_bytes,
                max_chars=None if retain_markdown else max_chars_per_doc,
                max_pdf_pages=max_pdf_pages,
            )
        except DocumentExtractionError as exc:
            logger.info("Document extraction failed for %s: %s", filename, exc)
            doc_texts.append(f"[File: {filename} — could not be read: {exc}]")
            record["base64"] = ""
            record["extracted_chars"] = 0
            if isinstance(exc, DocumentTooLargeError):
                record["extraction_error"] = str(exc)
                record["too_large"] = True
            updated.append(record)
            continue

        remaining_budget = max_chars_total - total_chars
        if remaining_budget <= 0:
            doc_texts.append(f"[File: {filename} — skipped: total extracted-text quota exceeded]")
            record["base64"] = ""
            record["extracted_chars"] = 0
            updated.append(record)
            continue

        if retain_markdown:
            if len(text) <= max_chars_per_doc:
                # Capture parser output before chat truncation and image notices.
                record["_native_pdf_markdown"] = (_file_digest(source), text)
            else:
                text = _truncate(text, max_chars_per_doc)

        if len(text) > remaining_budget:
            text = (
                text[:remaining_budget]
                + f"... (truncated, {len(text)} chars total; turn quota hit)"
            )

        # Harvest embedded pictures and emit them as image-type records right
        # after the document, so vision models see what the text refers to and
        # the UI previews them like any pasted screenshot.
        doc_id = str(record.get("id") or "")
        stem = filename[: -len(_ext(filename))] or filename
        # The PDF text pass already harvested the pictures for its page markers.
        if images is None:
            images = _embedded_images_for_document(filename, source.read_bytes())
        emitted: list[EmbeddedImage] = []
        for image in images:
            if embedded_images >= MAX_EMBEDDED_IMAGES_PER_TURN:
                break
            if embedded_image_bytes + len(image.data) > MAX_EMBEDDED_IMAGE_BYTES_PER_TURN:
                break
            ext = f".{image.name.rsplit('.', 1)[-1]}" if "." in image.name else ".png"
            embedded_images += 1
            embedded_image_bytes += len(image.data)
            emitted.append(image)
            updated.append(
                {
                    "type": "image",
                    "url": "",
                    "base64": base64.b64encode(image.data).decode("ascii"),
                    "filename": f"{stem}-图{image_index_from_name(image.name)}{ext}",
                    "mime_type": image.mime_type,
                    "id": f"{doc_id}-e{image_index_from_name(image.name):02d}" if doc_id else "",
                    "embedded": True,
                }
            )
        if images and len(emitted) < len(images):
            text += f"\n[本文件还有 {len(images) - len(emitted)} 张图片因数量/大小上限未随消息提供]"
        if emitted:
            text += (
                f"\n[本文件内嵌 {len(emitted)} 张图片，已作为图片附件随本条消息提供，"
                "编号与本文件文本中的 [图片 N] 标记对应]"
            )

        total_chars += len(text)
        doc_texts.append(f"[File: {filename}]\n{text}")
        record["base64"] = ""
        record["extracted_chars"] = len(text)
        record["extracted_text"] = text
        updated.append(record)

    return doc_texts, updated
