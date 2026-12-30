"""Answer source-text requests for chat attachments."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from pathlib import Path
import re
from typing import Any

from deeptutor.services.rag import (
    UnreadableImage,
    attachment_page_texts,
    attachment_parse,
    check_photo,
    library_copy_state,
    on_picture_thread,
    pdf_page_jpeg,
    pdf_page_visuals,
    photo_jpeg,
    resolve_attachment_original,
)
from deeptutor.services.session.attachments import (
    attachment_is_image,
)
from deeptutor.services.session.ports import session_reader
from deeptutor.utils.file_types import FileTypeRouter

from .retrieval_service import RetrievalHttpError
from .source_text_v2_contract import SHORT_MATERIAL_MAX_PAGES, SourceTextRequest

logger = logging.getLogger(__name__)
_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
Respond = Callable[..., dict[str, Any]]
#: All page images of one answer; complete text must not wait longer for them.
PAGE_IMAGES_TIMEOUT_S = 10.0


class AttachmentSourceReader:
    """One request, inside the signed user and workspace scope; ``respond`` builds the wire reply."""

    def __init__(self, request: SourceTextRequest, respond: Respond) -> None:
        self._request = request
        self._material = request.material
        self._respond = respond

    async def read(self) -> dict[str, Any]:
        found = await session_reader().get_turn_attachment(
            self._request.turn_id, self._material.attachment_id
        )
        # Unknown, foreign and off-branch attachments share one answer, as does a session that is
        # not the turn's own.
        if found is None or found["session_id"] != self._material.session_id:
            return self._respond("refused", "not_readable")
        if (
            await asyncio.to_thread(
                library_copy_state, self._material.session_id, self._material.attachment_id
            )
            == "deleted"
        ):
            return self._respond("refused", "not_readable")
        filename, mime_type = found["filename"], found["mime_type"]
        original = await asyncio.to_thread(
            resolve_attachment_original,
            self._material.session_id,
            self._material.attachment_id,
            filename,
        )
        if original is None:
            logger.warning("Attachment original is missing")
            return self._respond("unavailable", "dependency_unavailable")
        if attachment_is_image(filename, mime_type):
            return await self._photo(original, filename)
        return await self._file(original, filename, mime_type)

    async def _photo(self, original: Path, title: str) -> dict[str, Any]:
        request = self._request
        page: dict[str, Any] = {"page_index": 0, "page": "1", "text": None}
        try:
            if request.include_page_images:
                page["image"] = await on_picture_thread(
                    photo_jpeg, original, request.image_max_side, request.image_rotation
                )
            else:
                await asyncio.to_thread(check_photo, original)
        except UnreadableImage:
            return self._respond("not_ready", "parse_failed", parse_state="failed")
        pages, extra = self._select([page])
        return self._returned(title, 1, pages, omitted=int("image" not in page), **extra)

    async def _file(self, original: Path, title: str, mime_type: str) -> dict[str, Any]:
        request, material = self._request, self._material
        parse = await attachment_parse(
            material.session_id,
            material.attachment_id,
            filename=title,
            media_type=mime_type or FileTypeRouter.mime_type_for(title),
            original=original,
        )
        if parse.state is None:
            return self._respond("refused", "not_readable")
        if parse.state in {"pending", "parsing"}:
            return self._respond("not_ready", "parsing", parse_state=parse.state)
        failed = parse.state == "failed" and not (
            parse.over_limit and parse.page_count > SHORT_MATERIAL_MAX_PAGES
        )
        if failed or parse.page_count < 1:
            return self._respond("not_ready", "parse_failed", parse_state="failed")
        if parse.page_count > SHORT_MATERIAL_MAX_PAGES:
            return self._respond("refused", "too_long", page_count=parse.page_count)
        texts = await asyncio.to_thread(
            attachment_page_texts, material.session_id, material.attachment_id, parse
        )
        unread = set(parse.unread_pages)
        if any(text is None for index, text in enumerate(texts) if index not in unread):
            # Never pass a lost page off as an empty one.
            logger.warning("Attachment parse product is missing")
            return self._respond("unavailable", "dependency_unavailable")
        pages, extra = self._select(
            [
                {
                    "page_index": index,
                    "page": str(index + 1),
                    "text": (text or None) if index in unread else text,
                }
                for index, text in enumerate(texts)
            ]
        )
        notes: list[str] = []
        omitted = 0
        if missing := [page["page"] for page in pages if page["page_index"] in unread]:
            notes.append(
                f"These pages could not be read, so their text is missing or incomplete: "
                f"{', '.join(missing)}."
            )
        if request.include_page_images:
            if original.suffix.casefold() == ".pdf":
                omitted = await self._add_page_images(original, pages, notes)
            else:
                notes.append("Page images are available for PDF attachments only.")
        # The contract counts every page that arrives with neither text nor image.
        unseen = sum(page["text"] is None and "image" not in page for page in pages)
        omitted = max(omitted, unseen)
        return self._returned(title, parse.page_count, pages, omitted=omitted, notes=notes, **extra)

    async def _add_page_images(self, original: Path, pages: list[dict], notes: list[str]) -> int:
        """Add what can be rendered in time; return how many pictures the limit left out."""
        deadline = asyncio.get_running_loop().time() + PAGE_IMAGES_TIMEOUT_S
        try:
            async with asyncio.timeout_at(deadline):
                visuals = await pdf_page_visuals(original)
        except Exception as exc:  # noqa: BLE001 - complete text is still worth returning
            logger.warning("Attachment page images failed: %s", type(exc).__name__)
            notes.append("Page images are unavailable; complete text is returned.")
            return 0
        # A page without text can only be read as a picture, so those come first.
        candidates = sorted(
            (page for page in pages if page["text"] is None or visuals[page["page_index"]]),
            key=lambda page: page["text"] is not None,
        )
        wanted = candidates[: self._request.max_page_images]
        failed: list[str] = []
        for page in wanted:
            try:
                async with asyncio.timeout_at(deadline):
                    page["image"] = await pdf_page_jpeg(
                        original,
                        page["page_index"],
                        self._request.image_max_side,
                        self._request.image_rotation,
                    )
            except Exception as exc:  # noqa: BLE001 - one bad page must not cost the others
                logger.warning("Attachment page image failed: %s", type(exc).__name__)
                failed.append(page["page"])
        if failed:
            notes.append(
                f"Images of these pages are unavailable: {', '.join(failed)}. "
                "Their complete text is returned."
            )
        return len(candidates) - len(wanted)

    def _select(self, pages: list[dict]) -> tuple[list[dict], dict[str, Any]]:
        wanted = self._request.range
        if wanted.kind == "all":
            return pages, {}
        if wanted.kind == "pages":
            if wanted.page_end > len(pages):
                raise RetrievalHttpError(400, "bad_request", "Page range exceeds material")
            return pages[wanted.page_start : wanted.page_end], {}
        return self._section(pages, wanted.heading), {"section_heading": wanted.heading}

    @staticmethod
    def _section(pages: list[dict], heading: str) -> list[dict]:
        """Lines from the exact heading to the next peer or parent heading, as for library text."""
        kept: dict[int, list[str]] = {}
        matches = level = 0
        active = False
        for page in pages:
            for line in (page["text"] or "").splitlines():
                if found := _HEADING.match(line):
                    depth = len(found[1])
                    if found[2] == heading:
                        matches, level, active = matches + 1, depth, True
                    elif active and depth <= level:
                        active = False
                if active:
                    kept.setdefault(page["page_index"], []).append(line)
        if matches != 1:
            raise RetrievalHttpError(400, "bad_request", "Section heading is missing or ambiguous")
        return [
            {**page, "text": "\n".join(kept[page["page_index"]]).strip()}
            for page in pages
            if page["page_index"] in kept
        ]

    def _returned(
        self, title: str, page_count: int, pages: list[dict], *, omitted: int, **extra: Any
    ) -> dict[str, Any]:
        return self._respond(
            "ok",
            "returned",
            material={
                "kind": "attachment",
                "source_type": "chat_attachment",
                "title": title,
                "attachment_id": self._material.attachment_id,
                "page_count": page_count,
            },
            pages=pages,
            images_omitted=omitted,
            **extra,
        )
