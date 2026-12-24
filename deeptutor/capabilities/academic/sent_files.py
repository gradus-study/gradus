# MIT-licensed project file (not derived from DeepTutor sources).
"""The files a student sent in this conversation, as the academic affairs agent reads them.

They are looked up by turn, so it makes no difference how the turn reached the agent. Parsing,
page text and pictures are those of evidence, which teaching reads as well. What a file says is
material: names and text are escaped, and the prompt says that they are not instructions.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import logging
from pathlib import Path
import re
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from deeptutor.capabilities.academic.stored_turn import BODY
from deeptutor.core.context import Attachment, UnifiedContext
from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.services.rag import (
    attachment_page_texts,
    attachment_parse,
    on_picture_thread,
    photo_jpeg,
)
from deeptutor.services.session.ports import ListedTurnAttachment, session_reader
from deeptutor.services.storage import get_attachment_store
from deeptutor.utils.file_types import FileTypeRouter

logger = logging.getLogger(__name__)

# The limits of a teaching turn (tutor/, dialogue_attachments).
MAX_FILES = 20
MAX_TEXT_TOKENS = 32_000
MAX_PICTURES = 4
PICTURE_SIDE = 1600
#: All files together. One that is being recognized is not waited for: that takes minutes.
LOAD_SECONDS = 15.0

#: Less room than this is not worth a piece of a file.
_MIN_TEXT_TOKENS = 500
#: Only this much of a page is counted per token of room, so that a huge file is never counted whole.
_CHARS_PER_TOKEN = 8
_PICTURE_LINK = re.compile(r"!\[[^\]]*\]\([^)\s]*\)")

CountTokens = Callable[[str], int]


class SentFilesUnavailable(Exception):
    """The list of files could not be read. Going on would tell the student that none was sent."""

    retryable = True


@dataclass(slots=True)
class SentFile:
    listed: ListedTurnAttachment
    #: What the agent is told about it, without the text.
    note: str = "could not be fetched this time; the student can ask again"
    readable: bool = False

    @property
    def id(self) -> str:
        return self.listed["attachment_id"]

    @property
    def original(self) -> Path | None:
        return get_attachment_store().resolve_path(
            session_id=self.listed["session_id"],
            attachment_id=self.id,
            filename=self.listed["filename"],
        )

    @property
    def mime_type(self) -> str:
        return self.listed["mime_type"] or FileTypeRouter.mime_type_for(self.listed["filename"])

    @property
    def is_picture(self) -> bool:
        # An SVG is drawing code, which the picture channel cannot open.
        return self.mime_type.startswith("image/") and not self.mime_type.startswith("image/svg")

    def row(self) -> str:
        ago = self.listed["turns_ago"]
        when = f"sent {ago} message(s) ago" if ago else "sent with this message"
        name = quoteattr(self.listed["filename"])
        return f"- id={quoteattr(self.id)} name={name}, {when}: {self.note}."


@dataclass(frozen=True, slots=True)
class Excerpt:
    """Consecutive text of a file. ``next`` is the page and offset that follow; None at the end."""

    text: str
    pages: str
    next: tuple[int, int] | None
    tokens: int


class SentFiles:
    def __init__(self, listed: Sequence[ListedTurnAttachment], count_tokens: CountTokens) -> None:
        self._files = [SentFile(item) for item in listed[:MAX_FILES]]
        self._left_out = max(0, len(listed) - MAX_FILES)
        self._count = count_tokens
        self._texts: list[str] = []
        self._embedded = 0
        self.pictures: list[Attachment] = []

    def __bool__(self) -> bool:
        return bool(self._files)

    @property
    def has_text(self) -> bool:
        """Whether there is anything to open with ``read_sent_file``, now or later in the turn."""
        return any(not file.is_picture for file in self._files)

    def original_of(self, file_id: str) -> tuple[str, Path | None]:
        """Name and stored original of a listed file; an unknown id has neither."""
        file = next((item for item in self._files if item.id == file_id), None)
        return (file.listed["filename"], file.original) if file else ("", None)

    def picture_named(self, name: str) -> Path | None:
        """The newest sent picture with this file name, for a text that refers to it."""
        found = (f for f in self._files if f.is_picture and f.listed["filename"] == name)
        file = next(found, None)
        return file.original if file else None

    @classmethod
    async def load(cls, context: UnifiedContext, count_tokens: CountTokens) -> SentFiles:
        turn_id = context.runtime.turn_id
        if not turn_id:
            return cls((), count_tokens)
        try:
            listed = await session_reader().list_turn_attachments(turn_id)
        except Exception as exc:
            raise SentFilesUnavailable(type(exc).__name__) from exc
        if listed is None:
            raise SentFilesUnavailable("The turn has no saved message of the student")
        files = cls(listed, count_tokens)
        await files._read(context)
        return files

    async def _read(self, context: UnifiedContext) -> None:
        documents = [file for file in self._files if not file.is_picture]
        states = {file.id: asyncio.create_task(self._state(file)) for file in documents}
        pictures = asyncio.create_task(self._add_pictures(context))
        tasks = [*states.values(), pictures]
        try:
            await asyncio.wait(tasks, timeout=LOAD_SECONDS)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        left = MAX_TEXT_TOKENS
        for file in documents:
            task = states[file.id]
            if task.cancelled() or task.exception() or (parse := task.result()) is None:
                continue
            try:
                left -= await asyncio.to_thread(self._show, file, parse, left)
            except Exception as exc:  # noqa: BLE001 - one file never costs the student the turn
                logger.warning("Sent file could not be read: %s", type(exc).__name__)

    async def _state(self, file: SentFile) -> Any:
        """The finished parse of a file, or None with the reason in its note."""
        try:
            original = await asyncio.to_thread(lambda: file.original)
            if original is None:
                file.note = "no longer available; the student can send it again"
                return None
            parse = await attachment_parse(
                file.listed["session_id"],
                file.id,
                filename=file.listed["filename"],
                media_type=file.mime_type,
                original=original,
            )
        except Exception as exc:  # noqa: BLE001 - one file never costs the student the turn
            logger.warning("Sent file could not be read: %s", type(exc).__name__)
            return None
        if parse.state is None:
            file.note = "no longer available; the student deleted it"
        elif parse.state in {"pending", "parsing"}:
            file.note = "NOT READ YET: Gradus is still reading it; the student can ask again soon"
        elif parse.over_limit:
            file.note = (
                f"{parse.page_count} pages, NOT READ: too long; the student can send the part "
                "that matters"
            )
        elif parse.state == "failed" or parse.page_count < 1:
            file.note = "NOT READ: no text could be read from it; the student can send another copy"
        else:
            return parse
        return None

    def _show(self, file: SentFile, parse: Any, budget: int) -> int:
        """Give the beginning of a file as far as the budget goes; return what it took."""
        file.readable = True
        excerpt = Excerpt("", "", (1, 0), 0)
        missing = set(parse.unread_pages)
        if budget >= _MIN_TEXT_TOKENS:
            texts = attachment_page_texts(file.listed["session_id"], file.id, parse)
            missing |= {index for index, text in enumerate(texts) if text is None}
            excerpt = self._excerpt(texts, missing, 1, 0, budget)
        total = f"{parse.page_count} page(s)"
        if excerpt.next is None:
            shown = "all of it is below"
        else:
            page, offset = excerpt.next
            shown = f"only {excerpt.pages} below" if excerpt.text else "its text is not below"
            shown += f"; go on with read_sent_file at page={page}, offset={offset}"
        file.note = f"{total}, {shown}"
        if missing:
            pages = ", ".join(str(index + 1) for index in sorted(missing))
            file.note += f". NOT READ, or only in part: page(s) {pages}"
        if excerpt.text:
            self._texts.append(
                f"<sent_file id={quoteattr(file.id)} name={quoteattr(file.listed['filename'])}>\n"
                f"{excerpt.text}\n</sent_file>"
            )
        return excerpt.tokens

    def _excerpt(
        self, texts: Sequence[str | None], missing: set[int], page: int, offset: int, budget: int
    ) -> Excerpt:
        parts: list[str] = []
        used, first, last = 0, page, page
        following: tuple[int, int] | None = None
        for index in range(page - 1, len(texts)):
            start = offset if index == page - 1 else 0
            rest = _PICTURE_LINK.sub("[picture]", texts[index] or "")[start:]
            room = budget - used
            taken = min(len(rest), room * _CHARS_PER_TOKEN)
            text = escape(rest[:taken])
            cost = self._count(text)
            if used and (cost > room or taken < len(rest)):
                following = (index + 1, start)
                break
            while cost > room and taken > 1:
                # One page is longer than the whole budget: its beginning is better than nothing.
                taken = max(1, min(taken - 1, int(taken * room / cost * 0.95)))
                text = escape(rest[:taken])
                cost = self._count(text)
            mark = " (not read, or only in part)" if index in missing else ""
            parts.append(f"[page {index + 1}{mark}]\n{text.strip()}")
            used, last = used + cost, index + 1
            if taken < len(rest):
                following = (index + 1, start + taken)
                break
        pages = f"page {first}" if first == last else f"pages {first}-{last}"
        if following and following[0] == last:
            pages = f"the first part of {pages}"  # Only a page that starts a piece is ever cut.
        return Excerpt("\n\n".join(parts), pages, following, used)

    # ---- pictures --------------------------------------------------------

    async def _add_pictures(self, context: UnifiedContext) -> None:
        """This turn's photos first, then earlier ones, then pictures inside this turn's files."""
        store = get_attachment_store()
        for file in self._files:
            if not file.is_picture:
                continue
            if len(self.pictures) == MAX_PICTURES:
                file.note = f"NOT SHOWN: at most {MAX_PICTURES} pictures are shown at a time; the student can send again the one that matters"
                continue
            original = await asyncio.to_thread(lambda file=file: file.original)
            if original is None:
                file.note = "no longer available; the student can send it again"
            elif await self._add_picture(original, file.listed["filename"]):
                file.note = f"shown as picture {len(self.pictures)}"
            else:
                file.note = "NOT SHOWN: it could not be opened; a JPG or a screenshot would work"
        known = {file.id for file in self._files}
        for item in context.attachments:
            if item.type != "image" or item.id in known or len(self.pictures) == MAX_PICTURES:
                continue
            path = await asyncio.to_thread(
                store.resolve_path,
                session_id=context.session_id,
                attachment_id=item.id,
                filename=item.filename,
            )
            if path is not None and await self._add_picture(path, item.filename):
                self._embedded += 1

    async def _add_picture(self, original: Path, filename: str) -> bool:
        try:
            jpeg = await on_picture_thread(photo_jpeg, original, PICTURE_SIDE)
        except Exception as exc:  # noqa: BLE001 - one picture never costs the student the turn
            logger.warning("Sent picture could not be opened: %s", type(exc).__name__)
            return False
        self.pictures.append(
            Attachment(
                type="image",
                base64=jpeg["data_base64"],
                filename=filename,
                mime_type=jpeg["media_type"],
            )
        )
        return True

    # ---- what the agent gets ---------------------------------------------

    def render(self, intro: str) -> str:
        """The list of files and the text that fits; empty when nothing was sent."""
        if not self._files:
            return ""
        rows = [file.row() for file in self._files]
        if self._left_out:
            rows.append(f"- {self._left_out} older file(s) are not listed.")
        if self._embedded:
            rows.append(
                f"- The last {self._embedded} picture(s) come from inside the files sent with "
                "this message."
            )
        return "\n\n".join([intro, "\n".join(rows), *self._texts])

    async def read(self, file_id: str, page: int, offset: int) -> ToolResult:
        file = next((item for item in self._files if item.id == file_id), None)
        if file is None or file.is_picture:
            return ToolResult(
                content="No file with text has this id. Use one listed.", success=False
            )
        # Asked again: a file that was still being read may be finished by now.
        parse = await self._state(file)
        if parse is None:
            return ToolResult(content=file.row(), success=False)
        if not 1 <= page <= parse.page_count or offset < 0:
            return ToolResult(
                content=f"The file has pages 1 to {parse.page_count}; offset is 0 or more.",
                success=False,
            )

        def excerpt() -> Excerpt:
            texts = attachment_page_texts(file.listed["session_id"], file.id, parse)
            missing = set(parse.unread_pages)
            missing |= {index for index, text in enumerate(texts) if text is None}
            return self._excerpt(texts, missing, page, offset, MAX_TEXT_TOKENS)

        found = await asyncio.to_thread(excerpt)
        more = (
            "This is the end of the file."
            if found.next is None
            else f"There is more: go on at page={found.next[0]}, offset={found.next[1]}."
        )
        name = quoteattr(file.listed["filename"])
        # The first line is what the conversation keeps of a long piece.
        return ToolResult(
            content=f"name={name}: {found.pages}, of {parse.page_count} page(s) in all. {more}"
            f"{BODY}id={quoteattr(file.id)} name={name}>\n{found.text}\n</sent_file>"
        )


class ReadSentFileTool(BaseTool):
    """Opens only files of this turn's branch, which is all that ``SentFiles`` holds."""

    def __init__(self, files: SentFiles) -> None:
        self._files = files

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="read_sent_file",
            description=(
                "Read on in a file the student sent in this conversation, from a page onwards. "
                "Returns as many pages as fit and says where to go on."
            ),
            parameters=[
                ToolParameter(
                    name="file_id", type="string", description="`id` from the list of sent files."
                ),
                ToolParameter(
                    name="page", type="integer", required=False, description="First page, from 1."
                ),
                ToolParameter(
                    name="offset",
                    type="integer",
                    required=False,
                    description="Where to start inside that page, as given for a long page.",
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        try:
            page, offset = int(kwargs.get("page") or 1), int(kwargs.get("offset") or 0)
        except (TypeError, ValueError):
            return ToolResult(content="page and offset must be whole numbers.", success=False)
        return await self._files.read(str(kwargs.get("file_id") or ""), page, offset)


__all__ = ["ReadSentFileTool", "SentFiles", "SentFilesUnavailable"]
