"""Authorized source-text application service."""

import asyncio
from typing import Any

from deeptutor.access.knowledge import resolve_kb
from deeptutor.core.errors import AccessError
from deeptutor.services.rag import SourceMaterialNotFound, read_source_text, source_text_image

from .retrieval_grant import GrantError, RetrievalGrant, RetrievalGrantVerifier
from .retrieval_scope import InternalUserScope, ScopeError
from .retrieval_service import RetrievalHttpError
from .source_attachment import AttachmentSourceReader
from .source_text_v2_contract import SHORT_MATERIAL_MAX_PAGES, SourceTextRequest, SourceTextResponse


class TmSourceTextService:
    def __init__(self, verifier: RetrievalGrantVerifier) -> None:
        self._verifier = verifier

    async def handle(self, request: SourceTextRequest) -> dict[str, Any]:
        grant = self._authorized(request)
        if request.material.kind == "library":
            return await asyncio.to_thread(self._library, request, grant)
        try:
            with InternalUserScope(grant.user_id, grant.workspace):
                return await AttachmentSourceReader(request, self._response).read()
        except ScopeError:
            return self._response("refused", "not_readable")

    def _authorized(self, request: SourceTextRequest) -> RetrievalGrant:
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
        return grant

    def _library(self, request: SourceTextRequest, grant: RetrievalGrant) -> dict[str, Any]:
        material = request.material
        if material.kb_name not in grant.kb_names:
            return self._response("refused", "not_readable")
        try:
            with InternalUserScope(request.user_id, grant.workspace):
                try:
                    resource = resolve_kb(material.kb_name)
                except AccessError as exc:
                    if exc.status_code >= 500:
                        return self._response("unavailable", "dependency_unavailable")
                    return self._response("refused", "not_readable")
                result = read_source_text(resource, material.document_key)
        except ScopeError:
            return self._response("refused", "not_readable")
        except SourceMaterialNotFound:
            return self._response("refused", "not_readable")
        except (OSError, ValueError):
            return self._response("unavailable", "dependency_unavailable")
        if result is None:
            return self._response("unavailable", "dependency_unavailable")
        document, texts = result
        count = document.page_count or len(document.pages)
        if count > SHORT_MATERIAL_MAX_PAGES:
            return self._response("refused", "too_long", page_count=count)
        if document.locator_kind != "page" or count < 1:
            return self._response("unavailable", "dependency_unavailable")
        pages = [
            dict(
                page_index=p.page_index,
                page=str(p.metadata.get("page_label") or p.page_index + 1),
                text=p.writer_slice(0, len(p.text)),
            )
            for p in sorted(texts, key=lambda p: p.page_index)
        ]
        if len(pages) != count or {p["page_index"] for p in pages} != set(range(count)):
            return self._response("unavailable", "dependency_unavailable")
        extra = {}
        if request.range.kind == "pages":
            if request.range.page_end > count:
                raise RetrievalHttpError(400, "bad_request", "Page range exceeds material")
            pages = pages[request.range.page_start : request.range.page_end]
        elif request.range.kind == "section":
            # Match exact published headings; stop at the next peer or parent heading.
            selected = {}
            active = False
            level = 0
            matches = 0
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
            section_pages = []
            for text in texts:
                ids = selected.get(text.page_index, [])
                spans = [
                    (start, end) for block_id, start, end in text.block_spans if block_id in ids
                ]
                if spans:
                    section_pages.append(
                        dict(
                            page_index=text.page_index,
                            page=str(text.metadata.get("page_label") or text.page_index + 1),
                            text=text.writer_slice(
                                min(s[0] for s in spans), max(s[1] for s in spans)
                            ),
                        )
                    )
            pages = sorted(section_pages, key=lambda p: p["page_index"])
            extra["section_heading"] = request.range.heading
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
                        resource,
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
        return self._response(
            "ok",
            "returned",
            material={
                "kind": "library",
                "source_type": "textbook" if resource.source == "admin" else "my_materials",
                "title": document.source.file_name,
                "document_key": material.document_key,
                "page_count": count,
            },
            pages=pages,
            images_omitted=omitted,
            notes=notes,
            **extra,
        )

    @staticmethod
    def _response(outcome: str, reason: str, **fields: Any) -> dict[str, Any]:
        payload = dict(
            schema_version="dt.source_text.v2", outcome=outcome, reason_code=reason, notes=[]
        )
        payload.update(fields)
        return SourceTextResponse.model_validate(payload).model_dump(
            mode="json", exclude_unset=True
        )
