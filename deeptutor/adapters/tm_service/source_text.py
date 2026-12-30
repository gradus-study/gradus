"""Read authorized documents by stable id, independent of their library kind."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from pathlib import Path
import re
from typing import Any

from deeptutor.services.rag import (
    SourceMaterialNotFound,
    UnreadableImage,
    attachment_page_texts,
    attachment_parse,
    check_photo,
    on_picture_thread,
    pdf_page_jpeg,
    pdf_page_visuals,
    photo_jpeg,
    read_source_text,
    source_text_image,
)
from deeptutor.utils.file_types import FileTypeRouter

from .retrieval_grant import GrantError, RetrievalGrantVerifier
from .retrieval_scope import InternalUserScope, ScopeError
from .retrieval_service import RetrievalHttpError
from .source_documents import SourceDocument, resolve_document
from .source_text_v3_contract import SHORT_MATERIAL_MAX_PAGES, SourceTextRequest, SourceTextResponse

logger = logging.getLogger(__name__)
_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
Respond = Callable[..., dict[str, Any]]
#: All page images of one answer; complete text must not wait longer for them.
PAGE_IMAGES_TIMEOUT_S = 10.0


class TmSourceTextService:
    """Verify the opaque grant before resolving a document in its readable scope."""

    def __init__(self, verifier: RetrievalGrantVerifier) -> None:
        self._verifier = verifier

    async def handle(self, request: SourceTextRequest) -> dict[str, Any]:
        try:
            grant = self._verifier.verify(request.grant)
            self._verifier.authorize(
                grant,
                user_id=request.user_id,
                workspace=grant.workspace,
                turn_id=request.turn_id,
                kb_names=[],
            )
        except GrantError as exc:
            raise RetrievalHttpError(403, exc.code, exc.message) from None
        try:
            with InternalUserScope(grant.user_id, grant.workspace):
                document = await asyncio.to_thread(
                    resolve_document, grant, request.material.document_id
                )
                if document is None:
                    return self._response("refused", "not_readable")
                return await SourceTextReader(request, document, self._response).read()
        except ScopeError:
            return self._response("refused", "not_readable")
        except SourceMaterialNotFound:
            return self._response("refused", "not_readable")
        except (OSError, ValueError):
            return self._response("unavailable", "dependency_unavailable")

    @staticmethod
    def _response(outcome: str, reason: str, **fields: Any) -> dict[str, Any]:
        payload = dict(
            schema_version="dt.source_text.v3", outcome=outcome, reason_code=reason, notes=[]
        )
        payload.update(fields)
        return SourceTextResponse.model_validate(payload).model_dump(
            mode="json", exclude_unset=True
        )


class SourceTextReader:
    """One request, inside the signed user and workspace scope; ``respond`` builds the wire reply."""

    def __init__(
        self, request: SourceTextRequest, document: SourceDocument, respond: Respond
    ) -> None:
        self._request = request
        self._material = document
        self._respond = respond

    async def read(self) -> dict[str, Any]:
        material = self._material
        original = material.original
        if original is None:
            logger.warning("Attachment original is missing")
            return self._respond("unavailable", "dependency_unavailable")
        if material.resource is not None:
            return await asyncio.to_thread(self._published)
        if material.mime_type.startswith("image/") or FileTypeRouter.mime_type_for(
            material.title
        ).startswith("image/"):
            return await self._photo(original, material.title)
        return await self._file(original, material.title, material.mime_type)

    def _published(self) -> dict[str, Any]:
        material, request = self._material, self._request
        result = read_source_text(material.resource, material.document_key)
        if result is None:
            return self._respond("unavailable", "dependency_unavailable")
        document, texts = result
        count = document.page_count or len(document.pages)
        if count > SHORT_MATERIAL_MAX_PAGES and request.range.kind == "all":
            return self._too_long(count)
        if document.locator_kind != "page" or count < 1:
            return self._respond("unavailable", "dependency_unavailable")
        pages = [
            dict(
                page_index=p.page_index,
                page=str(p.metadata.get("page_label") or p.page_index + 1),
                text=p.writer_slice(0, len(p.text)),
            )
            for p in sorted(texts, key=lambda p: p.page_index)
        ]
        if len(pages) != count or {p["page_index"] for p in pages} != set(range(count)):
            return self._respond("unavailable", "dependency_unavailable")
        if request.range.kind == "section":
            selected = {}
            active = False
            level = matches = 0
            for page in document.pages:
                for block in page.blocks:
                    if block.kind == "heading":
                        if (
                            block.readable_text().strip().lstrip("#").strip()
                            == request.range.heading
                        ):
                            matches += 1
                            active = True
                            level = block.heading_level or 1
                        elif active and (block.heading_level or 1) <= level:
                            active = False
                    if active and block.kind != "furniture":
                        selected.setdefault(page.page_index, []).append(block.block_id)
            if matches != 1:
                raise RetrievalHttpError(
                    400, "bad_request", "Section heading is missing or ambiguous"
                )
            pages = []
            for text in texts:
                spans = [
                    (start, end)
                    for block_id, start, end in text.block_spans
                    if block_id in selected.get(text.page_index, [])
                ]
                if spans:
                    pages.append(
                        dict(
                            page_index=text.page_index,
                            page=str(text.metadata.get("page_label") or text.page_index + 1),
                            text=text.writer_slice(
                                min(s[0] for s in spans), max(s[1] for s in spans)
                            ),
                        )
                    )
            extra = {"section_heading": request.range.heading}
        else:
            pages, extra = self._select(pages)
        notes = []
        omitted = 0
        if request.include_page_images:
            figure_pages = {
                p.page_index
                for p in document.pages
                if any(b.kind in {"image", "chart", "table"} for b in p.blocks)
            }
            candidates = [p for p in pages if p["page_index"] in figure_pages]
            omitted = max(0, len(candidates) - request.max_page_images)
            for page in candidates[: request.max_page_images]:
                try:
                    page["image"] = source_text_image(
                        material.resource,
                        material.document_key,
                        document.source.source_hash,
                        page["page_index"],
                        request.image_max_side,
                        request.image_rotation,
                    )
                except (OSError, ValueError):
                    notes.append(
                        "A requested page image is unavailable; complete text is returned."
                    )
        return self._returned(material.title, count, pages, omitted=omitted, notes=notes, **extra)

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
            material.document_id,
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
        if parse.page_count > SHORT_MATERIAL_MAX_PAGES and request.range.kind == "all":
            return self._too_long(parse.page_count)
        texts = await asyncio.to_thread(
            attachment_page_texts, material.session_id, material.document_id, parse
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
                "source_type": self._material.source_type,
                "title": title,
                "document_id": self._material.document_id,
                "page_count": page_count,
            },
            pages=pages,
            images_omitted=omitted,
            **extra,
        )

    def _too_long(self, page_count: int) -> dict[str, Any]:
        return self._respond(
            "refused",
            "too_long",
            page_count=page_count,
            notes=["资料超过 20 页，不能整份读取；请改为按页范围或按节读取。"],
        )
