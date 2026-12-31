# MIT-licensed project file (not derived from DeepTutor sources).
"""The tool that hands a text over as a Word or PDF file.

The model names the text and never copies it: a copy costs a long answer in tokens and drifts
from the original.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
import logging
from pathlib import Path, PurePosixPath
import re
import shutil
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from deeptutor.capabilities.academic.export.naming import shortened
from deeptutor.capabilities.academic.sent_files import SentFiles
from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.runtime.isolated_worker import (
    IsolatedWorkerBusy,
    IsolatedWorkerError,
    IsolatedWorkerTimeout,
    run_in_isolated_process,
)
from deeptutor.services.office_preview import (
    MAX_OFFICE_BYTES,
    OfficePreviewBusy,
    OfficePreviewConversionFailed,
    OfficePreviewError,
    OfficePreviewTimeout,
    render_office_pdf,
)
from deeptutor.services.path_service import get_path_service
from deeptutor.services.session.ports import SessionMessage, session_reader
from deeptutor.services.session.workspace_runtime import get_content_workspace_service
from deeptutor.utils.filenames import safe_filename

logger = logging.getLogger(__name__)

NAME = "export_document"
MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})
_TEXT_SUFFIXES = MARKDOWN_SUFFIXES | {".txt"}
#: Notes of this size with lists, tables and formulas take about 14 seconds. Tens of thousands of
#: very short paragraphs can still run out of time.
MAX_TEXT_BYTES = 300 * 1024
#: With the pictures written into it.
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_PICTURES = 60
MAX_PICTURE_BYTES = 40 * 1024 * 1024
#: Fetching pictures, building the document, and waiting for a free process.
PICTURE_SECONDS = 30.0
BUILD_SECONDS = 60.0
WAIT_SECONDS = 60.0
#: Columns, of which a Chinese character takes two.
_NAME_COLUMNS = 100
_OPENING_CHARS = 60
_LISTED = 5
_DOCUMENT = "deeptutor.capabilities.academic.export.document"

_EMBEDDED_PICTURE = re.compile(r"data:image/[\w.+-]+;base64,[A-Za-z0-9+/=]+")
_KB_PICTURE = re.compile(r"/knowledge-bases/([^/]+)/(?:visual-assets/([^/]+)|source-page)$")

#: Opens a picture named relative to the text; None when there is none.
OpenPicture = Callable[[str], Awaitable[bytes | None]]


class ExportRefused(Exception):
    """The request cannot be met; the text tells the model why and what to do instead."""


@dataclass(frozen=True, slots=True)
class Text:
    """The text to export and what is known about where it comes from."""

    content: str
    described: str
    open_picture: OpenPicture
    #: The name of the file it came from, without its ending.
    name: str = ""
    markdown: bool = True
    #: An answer of teaching, which marks citations and figures its own way.
    marked: bool = False


async def _no_picture(_source: str) -> bytes | None:
    return None


def _refuse_too_long(content: str) -> None:
    if len(_EMBEDDED_PICTURE.sub("", content).encode()) > MAX_TEXT_BYTES:
        raise ExportRefused(
            f"The text is too long for one document; at most {MAX_TEXT_BYTES // 1024} KB, about "
            "100,000 Chinese characters, can be exported at once. Nothing was written."
        )


def _decoded(data: bytes) -> str:
    if len(data) > MAX_FILE_BYTES:
        raise ExportRefused(
            f"The file is too large; at most {MAX_TEXT_BYTES // 1024} KB of text, and "
            f"{MAX_FILE_BYTES // 1024 // 1024} MB with the pictures written into it, can be "
            "exported at once. Nothing was written."
        )
    encodings = ("utf-16",) if data[:2] in {b"\xff\xfe", b"\xfe\xff"} else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ExportRefused("The file is not readable as text.")


def _suffix_of_text(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix not in _TEXT_SUFFIXES:
        raise ExportRefused(
            "Only Markdown and plain text (.md, .txt) can be exported. For any other file, write "
            "what the student needs as Markdown with write_file and export that."
        )
    return suffix


async def _branch(turn_id: str, session_id: str) -> Sequence[SessionMessage]:
    """The messages up to the one this turn answers; other versions of the conversation are not it."""
    reader = session_reader()
    leaf = next(
        (
            row["id"]
            for row in reversed(await reader.get_messages(session_id))
            if row["role"] == "user" and (row.get("metadata") or {}).get("turn_id") == turn_id
        ),
        None,
    )
    if leaf is None:
        # An answer that is written again belongs to an earlier message, named when the turn starts.
        for event in await reader.get_turn_events(turn_id):
            leaf = (event.get("metadata") or {}).get("regenerated_from_message_id")
            if event.get("type") == "session" and leaf is not None:
                break
    if leaf is None:
        raise ExportRefused("The conversation could not be read this time.")
    return await reader.get_messages_for_context(session_id, leaf_message_id=leaf)


def _opening(content: str) -> str:
    words = re.sub(r"[#*`>$|\\]+", "", content)
    return " ".join(words.split())[:_OPENING_CHARS]


async def _answer(back: Any, turn_id: str, session_id: str) -> Text:
    try:
        number = int(back)
    except (TypeError, ValueError):
        raise ExportRefused("answer must be a whole number, counted from 1.") from None
    answers = [
        row
        for row in await _branch(turn_id, session_id)
        if row["role"] == "assistant" and row["content"].strip()
    ]
    if not 1 <= number <= len(answers):
        there = f"1 to {len(answers)}" if answers else "none"
        raise ExportRefused(f"No such answer in this conversation; there is {there}.")
    row = answers[-number]
    marked = (
        row.get("capability") == "tm_mastery"
        and (row.get("metadata") or {}).get("answered_by") != "academic"
    )
    described = f"answer {number}, which begins “{_opening(row['content'])}”"
    return Text(row["content"], described, _no_picture, marked=marked)


async def _sent_file(files: SentFiles, file_id: str) -> Text:
    filename, original = await asyncio.to_thread(files.original_of, file_id)
    if not filename:
        raise ExportRefused("No sent file has this id. Use one listed.")
    suffix = _suffix_of_text(filename)
    if original is None:
        raise ExportRefused("The file is no longer available; the student can send it again.")
    data = await asyncio.to_thread(_read_limited, original, MAX_FILE_BYTES)

    async def picture(source: str) -> bytes | None:
        path = await asyncio.to_thread(files.picture_named, PurePosixPath(source).name)
        return await asyncio.to_thread(_read_limited, path, MAX_PICTURE_BYTES) if path else None

    return Text(
        _decoded(data),
        f"the file “{filename}”",
        picture,
        name=Path(filename).stem,
        markdown=suffix in MARKDOWN_SUFFIXES,
    )


def _read_limited(path: Path, limit: int) -> bytes:
    """One byte past ``limit`` at most, which is enough to see that it is too much."""
    with path.open("rb") as handle:
        return handle.read(limit + 1)


async def _workspace_file(path: str, workspace_id: str, output_dir: str) -> Text:
    service = get_content_workspace_service()

    def locate(relative: str) -> Path | None:
        try:
            return service.readable_file(service.binding_by_id(workspace_id), relative)
        except (ValueError, OSError, RuntimeError):
            return None

    suffix = _suffix_of_text(path)
    shown = path
    found = await asyncio.to_thread(locate, path)
    if found is None:
        # As write_file does: a bare name means the folder of this turn.
        shown = (PurePosixPath(output_dir) / path).as_posix()
        found = await asyncio.to_thread(locate, shown)
    if found is None:
        raise ExportRefused(f"No such file in the workspace: {path}")
    data = await asyncio.to_thread(_read_limited, found, MAX_FILE_BYTES)

    async def picture(source: str) -> bytes | None:
        beside = (PurePosixPath(shown).parent / source).as_posix()
        for relative in (beside, source):
            if image := await asyncio.to_thread(locate, relative):
                return await asyncio.to_thread(_read_limited, image, MAX_PICTURE_BYTES)
        return None

    return Text(
        _decoded(data),
        f"the file {shown}",
        picture,
        name=Path(path).stem,
        markdown=suffix in MARKDOWN_SUFFIXES,
    )


async def _picture(source: str, text: Text) -> bytes | None:
    """The bytes of one picture. Nothing is fetched from the internet: a text can name any address."""
    if source.startswith("data:"):
        head, _, data = source.partition(",")
        try:
            return base64.b64decode(data) if head.endswith(";base64") else None
        except (binascii.Error, ValueError):
            return None
    try:
        parts = urlsplit(source)
    except ValueError:
        return None
    if parts.scheme or parts.netloc:
        return None
    if match := _KB_PICTURE.search(parts.path):
        return await asyncio.to_thread(_source_picture, match[1], match[2], parse_qs(parts.query))
    return await text.open_picture(unquote(parts.path))


def _source_picture(library: str, asset: str | None, query: dict[str, list[str]]) -> bytes | None:
    """A figure of a book. Evidence checks that this student may see it and that it is unchanged."""
    from deeptutor.evidence.catalog import SourceUnavailable, visual_source

    def one(key: str) -> str | None:
        return next(iter(query.get(key) or ()), None)

    try:
        if asset:
            return visual_source(unquote(library), asset_id=unquote(asset)).image
        region = one("region")
        return visual_source(
            unquote(library),
            source_path=one("source_path"),
            page=int(one("page") or 0),
            region=[float(value) for value in region.split(",")] if region else None,
            source_hash=one("source_hash"),
        ).image
    except (SourceUnavailable, ValueError):
        return None


async def _pictures(text: Text) -> dict[str, bytes]:
    """Whatever arrives in time; the document names the pictures that are not there."""
    if not re.search(r"!\[|::figure|<img\b", text.content, re.IGNORECASE):
        return {}
    sources: list[str] = await run_in_isolated_process(
        f"{_DOCUMENT}:pictures_in",
        text.content,
        kwargs={"answer": text.marked},
        timeout=BUILD_SECONDS,
        wait=WAIT_SECONDS,
    )
    found: dict[str, bytes] = {}
    left = MAX_PICTURE_BYTES
    try:
        async with asyncio.timeout(PICTURE_SECONDS):
            for source in sources[:MAX_PICTURES]:
                try:
                    data = await _picture(source, text)
                except Exception as exc:  # noqa: BLE001 - one picture never costs the document
                    logger.warning("Picture could not be read: %s", type(exc).__name__)
                    continue
                if data and len(data) <= left:
                    found[source] = data
                    left -= len(data)
    except TimeoutError:
        logger.warning("Pictures took too long; %s of %s read", len(found), len(sources))
    return found


def draws_formulas() -> bool:
    """Whether LibreOffice here has its equation part; without it formulas vanish from a PDF."""
    office = shutil.which("soffice")
    return bool(office) and Path(office).resolve().with_name("libsmlo.so").is_file()


def _file_name(title: str) -> str:
    name = shortened(safe_filename(" ".join(title.split())), _NAME_COLUMNS).strip(" .")
    # File systems count bytes.
    while len(name.encode()) > 200:
        name = name[:-1]
    return name or "document"


def _save(folder: Path, name: str, suffix: str, data: bytes) -> str:
    """Write under a free name: an earlier export may already be in the student's hands."""
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(1, 1000):
        target = folder / f"{name}{f' ({number})' if number > 1 else ''}{suffix}"
        try:
            with target.open("xb") as handle:
                try:
                    handle.write(data)
                except OSError:
                    target.unlink(missing_ok=True)
                    raise
        except FileExistsError:
            continue
        return target.name
    raise ExportRefused("There are too many files with this name.")


def _listed(items: Sequence[str]) -> str:
    shown = "; ".join(" ".join(item.split())[:80] for item in items[:_LISTED])
    return shown + (f"; and {len(items) - _LISTED} more" if len(items) > _LISTED else "")


def _contents(built: dict[str, Any], *, pdf: bool) -> str:
    """What the file holds, counted in the file, so that nobody has to guess it from the source."""
    tables, formulas = (
        ("table(s) with lines", "typeset formula(s)")
        if pdf
        else ("real Word table(s)", "formula(s) as Word equations, which can be edited")
    )
    held = [
        f"{built[kind]} {words}"
        for kind, words in (
            ("tables", tables),
            ("formulas", formulas),
            ("pictures", "picture(s)"),
        )
        if built[kind]
    ]
    return f"The file has {', '.join(held)}." if held else "The file has text only."


def _differences(built: dict[str, Any], *, formulas_drawn: bool) -> list[str]:
    """What the student should hear about, in words the model can pass on."""
    found = []
    if formulas := built["formulas_as_source"]:
        if formulas_drawn:
            found.append(
                f"{len(formulas)} formula(s) could not be drawn and stand there as LaTeX source: "
                f"{_listed(formulas)}"
            )
        else:
            found.append(
                f"formulas cannot be drawn in a PDF here, so {len(formulas)} stand there as LaTeX "
                "source; the Word file has them as real equations, and Word can save it as a PDF"
            )
    if pictures := built["missing_pictures"]:
        found.append(
            f"{len(pictures)} picture(s) could not be put in; a note marks the place: "
            f"{_listed(pictures)}"
        )
    if interactive := built["interactive"]:
        found.append(
            f"{len(interactive)} interactive picture(s) work only in Gradus; the file has their "
            f"titles: {_listed(interactive)}"
        )
    if diagrams := built["diagrams_as_source"]:
        found.append(f"{diagrams} diagram(s) written as code stand there as code")
    if tables := built["tables_as_text"]:
        found.append(
            f"{tables} table(s) could not be laid out as tables in Word and stand there as text"
        )
    if fields := built["header_fields"]:
        found.append(
            f"the fields at the head of the file are not in the document: {_listed(fields)}"
        )
    if lost := built["lost_characters"]:
        found.append(
            f"part of the text is missing from the file, about {lost} characters; the student should "
            "compare it with the original"
        )
    return found


class ExportDocumentTool(BaseTool):
    """Reaches only this turn's branch, the files sent on it, and the student's workspace."""

    def __init__(self, files: SentFiles) -> None:
        self._files = files

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=NAME,
            description=(
                "Turn a text that already exists into a real Word (.docx) or PDF file: headings, "
                "lists, tables, formulas and pictures are kept. Name the text with exactly one of "
                "`file_id`, `answer` or `path`; it is taken over word for word, so do not write it "
                "out again. Returns the path for workspace_present and says what could not be kept; "
                "when it does, tell the student in one sentence, so they know what the file lacks."
            ),
            parameters=[
                ToolParameter(
                    name="file_id",
                    type="string",
                    required=False,
                    description="A .md or .txt file from the list of sent files, by its `id`.",
                ),
                ToolParameter(
                    name="answer",
                    type="integer",
                    required=False,
                    description=(
                        "An earlier answer in this conversation, counted back from the student's "
                        "current message: 1 is the last answer before it, 2 the one before that. "
                        "The result repeats how it begins; check that it is the one meant."
                    ),
                ),
                ToolParameter(
                    name="path",
                    type="string",
                    required=False,
                    description="A .md or .txt file in the workspace, such as one just written.",
                ),
                ToolParameter(
                    name="format",
                    type="string",
                    required=False,
                    enum=["docx", "pdf"],
                    description="docx unless the student asked for a PDF.",
                ),
                ToolParameter(
                    name="title",
                    type="string",
                    required=False,
                    description=(
                        "A short title in the student's language, which also names the file. Give "
                        "one when the text has no heading, as many answers in a conversation; "
                        "otherwise leave it out, and the title of the text is used."
                    ),
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        try:
            return await self._export(kwargs)
        except ExportRefused as exc:
            return ToolResult(content=str(exc), success=False)
        except (IsolatedWorkerBusy, OfficePreviewBusy):
            reason = "Too many files are being worked on right now; the student can ask again soon."
        except IsolatedWorkerTimeout:
            reason = (
                "The text took too long to convert. It can be exported in several files, each with "
                "a part of the text, such as one chapter; tell the student so and offer it."
            )
        except (IsolatedWorkerError, OfficePreviewError, OSError) as exc:
            logger.warning("Export failed: %s", type(exc).__name__, exc_info=True)
            reason = "The file could not be made this time."
        return ToolResult(content=f"{reason} Nothing was written.", success=False)

    async def _export(self, kwargs: dict[str, Any]) -> ToolResult:
        file_id, path = (str(kwargs.get(key) or "").strip() for key in ("file_id", "path"))
        answer = kwargs.get("answer")
        # Some models fill in every parameter; 0 and "" name nothing.
        if sum((bool(file_id), bool(path), bool(answer))) != 1:
            raise ExportRefused("Name the text with exactly one of file_id, answer or path.")
        wanted = str(kwargs.get("format") or "docx").strip().lower().lstrip(".")
        if wanted not in {"docx", "pdf"}:
            raise ExportRefused("format is docx or pdf.")
        folder = str(kwargs.get("_output_dir") or "")
        logical = str(kwargs.get("_logical_output_dir") or "outputs")
        if not folder:
            raise ExportRefused("There is no workspace in this conversation to put a file into.")
        if file_id:
            text = await _sent_file(self._files, file_id)
        elif path:
            text = await _workspace_file(path, str(kwargs.get("_workspace_id") or ""), logical)
        else:
            text = await _answer(
                answer, str(kwargs.get("_turn_id") or ""), str(kwargs.get("_session_id") or "")
            )
        if not text.content.strip():
            raise ExportRefused("The text is empty.")
        _refuse_too_long(text.content)

        title = " ".join(str(kwargs.get("title") or "").split())
        pdf = wanted == "pdf"
        formulas = "word" if not pdf else "pdf" if draws_formulas() else "source"
        built = await run_in_isolated_process(
            f"{_DOCUMENT}:build",
            text.content,
            await _pictures(text),
            kwargs={
                "markdown": text.markdown,
                "answer": text.marked,
                "formulas": formulas,
                "title": re.sub(r"\.(?:docx|pdf)$", "", title, flags=re.IGNORECASE),
                "name": text.name,
            },
            timeout=BUILD_SECONDS,
            wait=WAIT_SECONDS,
        )
        data = built["data"]
        if len(data) > MAX_OFFICE_BYTES:
            raise ExportRefused("The document would be too large; export it in smaller parts.")
        if pdf:
            cache = get_path_service().get_parse_cache_root() / "office_preview"
            try:
                data = await render_office_pdf(data, "export.docx", cache, wait=WAIT_SECONDS)
            except (OfficePreviewConversionFailed, OfficePreviewTimeout) as exc:
                # Hundreds of formulas need more memory than one conversion may take.
                raise ExportRefused(
                    "The PDF could not be made; a long text with very many formulas can be too "
                    "much. Export it as docx instead, and tell the student that Word can save it "
                    "as a PDF."
                ) from exc
        name = _file_name(built["title"])
        filename = await asyncio.to_thread(_save, Path(folder), name, f".{wanted}", data)
        result = [f"Made {(PurePosixPath(logical) / filename).as_posix()} from {text.described}."]
        result.append(_contents(built, pdf=pdf))
        if found := _differences(built, formulas_drawn=formulas != "source"):
            result.append("Tell the student: " + ". ".join(found) + ".")
        else:
            result.append(
                "Everything in the text was taken over and nothing was left as markup, so there is "
                "nothing to warn the student about."
            )
        result.append(
            "Say about the file only what stands here; the source, with tables in HTML or formulas in "
            "LaTeX, does not show how the file looks."
        )
        result.append("The student gets it only through workspace_present.")
        return ToolResult(content="\n".join(result))


__all__ = ["NAME", "ExportDocumentTool"]
