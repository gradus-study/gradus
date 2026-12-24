"""Visual block projection and asset publication for tm_blocks indexes."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import logging
import os
from pathlib import Path
from typing import Any

from deeptutor.services.rag.source_visuals import FigureLabelParser, FigureReference
from deeptutor.services.rag.visual_assets import (
    StoredImage,
    VisualAssetCandidate,
    VisualAssetStore,
    _image_bytes,
)
from deeptutor.services.rag.webp_images import WebpEncoder

from .caption_binding import (
    CAPTION_BIND_SOURCE,
    FrontMatterDecision,
    bind_page,
    front_matter_boundary,
    is_front_matter_page,
    is_weak_candidate,
)
from .models import TmBlock, TmBlocksDocument, TmPage

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TmVisualBlock:
    """One visual block ready for asset publication and index insertion."""

    source_path: Path
    document_key: str
    source_hash: str
    parser_signature: str
    parser_engine: str
    file_name: str
    block_id: str
    block_order: int
    kind: str
    page_index: int
    caption: str
    page_context: str
    bbox: tuple[float, float, float, float] | None
    image_path: Path | None
    table_html: str
    references: tuple[FigureReference, ...]
    # Additive fields; the OCR ``caption`` above is never overwritten.
    bound_caption: str = ""
    caption_source: str = ""
    bind_side: str = ""
    bind_gap: float | None = None
    bind_panel: bool = False
    bind_caption_block_id: str = ""
    front_matter: bool = False
    weak_candidate: bool = False

    @property
    def figure_label(self) -> str | None:
        return self.references[0].display if self.references else None


# A longer adjacent footnote is body text, not a caption.
CAPTION_FALLBACK_MAX_CHARS = 300


class TmVisualBlockAssembler:
    """Extract publishable visual blocks without requiring readable chunk text."""

    VISUAL_KINDS = frozenset({"image", "chart", "table"})

    def __init__(self, asset_dir: Path | None = None) -> None:
        self.asset_dir = Path(asset_dir) if asset_dir is not None else None

    def _image_path(self, block: TmBlock) -> Path | None:
        value = str(block.image_path or "").strip()
        if not value or self.asset_dir is None:
            return None
        if self.asset_dir.is_symlink():
            logger.warning(
                "Skipping tm_blocks visual asset under symlinked asset directory: %s",
                block.block_id,
            )
            return None
        root = Path(os.path.abspath(self.asset_dir))
        relative = Path(value)
        if relative.is_absolute():
            candidate = Path(os.path.abspath(relative))
        else:
            if relative.parts and relative.parts[0] == "images":
                relative = Path(*relative.parts[1:])
            candidate = Path(os.path.abspath(root / relative))
        if candidate != root and root not in candidate.parents:
            logger.warning(
                "Skipping tm_blocks visual asset escaping asset directory: %s",
                block.block_id,
            )
            return None
        try:
            current = root
            for part in candidate.relative_to(root).parts:
                current /= part
                if current.is_symlink():
                    logger.warning(
                        "Skipping tm_blocks visual asset with symlink component: %s",
                        block.block_id,
                    )
                    return None
            return candidate.resolve()
        except (OSError, ValueError):
            return None

    @staticmethod
    def _page_context(blocks: list[TmBlock], current: TmBlock) -> str:
        current_index = next(
            (
                index
                for index, block in enumerate(blocks)
                if block is current
            ),
            0,
        )
        ordered = sorted(
            (
                (index, block)
                for index, block in enumerate(blocks)
                if block is not current
                and block.kind != "furniture"
                and block.kind not in {"image", "chart", "table"}
            ),
            key=lambda item: (
                abs(item[0] - current_index),
                0 if item[0] < current_index else 1,
                item[0],
            ),
        )
        pieces: list[str] = []
        length = 0
        for _index, block in ordered:
            value = " ".join(block.readable_text().split())
            if not value:
                continue
            remaining = 500 - length - (1 if pieces else 0)
            if remaining <= 0:
                break
            pieces.append(value[:remaining])
            length += len(pieces[-1]) + (1 if len(pieces) > 1 else 0)
            if len(pieces[-1]) < len(value):
                break
        return " ".join(pieces)

    @staticmethod
    def adjacent_footnote_caption(blocks: Any, index: int, block: TmBlock) -> str:
        """Caption fallback for an image or chart block with no caption.

        Some OCR engines report a figure caption as a ``page_footnote`` block with
        ``source_kind == "vision_footnote"`` right after the image. Only that
        immediately following block on the same page is used; a caption that is
        already present is never replaced and non-adjacent blocks never match.
        The text must be at most ``CAPTION_FALLBACK_MAX_CHARS`` (300) characters.
        (No ``caption_source`` field: the visual index schema has no column for it.)
        """
        if block.kind not in ("image", "chart") or index + 1 >= len(blocks):
            return ""
        following = blocks[index + 1]
        if following.kind != "page_footnote" or following.source_kind != "vision_footnote":
            return ""
        text = " ".join(following.readable_text().split())
        return text if len(text) <= CAPTION_FALLBACK_MAX_CHARS else ""

    def build(
        self,
        document: TmBlocksDocument,
        page: TmPage,
        *,
        source_path: Path,
        document_key: str,
        front_matter: FrontMatterDecision | None = None,
    ) -> tuple[TmVisualBlock, ...]:
        """``front_matter`` is the document's boundary decision (explicit, no global
        cache); computed here when the caller does not pass it."""
        values: list[TmVisualBlock] = []
        parser = FigureLabelParser()
        bindings = self._bindings(page)
        decision = (
            front_matter
            if front_matter is not None
            else front_matter_boundary(document.pages)
        )
        in_front = is_front_matter_page(page.page_index, decision)
        for block_order, block in enumerate(page.blocks):
            if block.kind not in self.VISUAL_KINDS or not str(block.image_path or "").strip():
                continue
            caption = " ".join(
                value.strip() for value in block.caption if str(value).strip()
            )
            if not caption:
                caption = self.adjacent_footnote_caption(page.blocks, block_order, block)
            binding = bindings.get(block.block_id)
            references = tuple(parser.references(caption))
            if binding is not None and not references:
                references = tuple(parser.references(binding.caption))
            values.append(
                TmVisualBlock(
                    source_path=Path(source_path),
                    document_key=document_key,
                    source_hash=document.source.source_hash,
                    parser_signature=document.source.parser_signature,
                    parser_engine=document.source.engine,
                    # the KB document being indexed names the book, not the (shared) tm_blocks stamp
                    file_name=Path(source_path).name,
                    block_id=block.block_id,
                    block_order=block_order,
                    kind=block.kind,
                    page_index=page.page_index,
                    caption=caption,
                    page_context=self._page_context(page.blocks, block),
                    bbox=block.bbox,
                    image_path=self._image_path(block),
                    table_html=str(block.table_html or ""),
                    references=references,
                    bound_caption=binding.caption if binding else "",
                    caption_source=CAPTION_BIND_SOURCE if binding else "",
                    bind_side=binding.side if binding else "",
                    bind_gap=binding.gap if binding else None,
                    bind_panel=binding.panel if binding else False,
                    bind_caption_block_id=(
                        binding.caption_block_id if binding else ""
                    ),
                    # A visual with its own or a bound label is never front matter
                    front_matter=in_front and not references,
                    weak_candidate=is_weak_candidate(
                        caption=caption or (binding.caption if binding else ""),
                        figure_label=(
                            references[0].display if references else None
                        ),
                        referenced=False,
                    ),
                )
            )
        return tuple(values)

    def _bindings(self, page: TmPage) -> dict[str, Any]:
        sizes: dict[str, int] = {}
        unavailable: set[str] = set()
        for block in page.blocks:
            if block.kind not in self.VISUAL_KINDS:
                continue
            path = self._image_path(block)
            try:
                sizes[block.block_id] = path.stat().st_size  # type: ignore[union-attr]
            except (OSError, AttributeError):
                if str(block.image_path or "").strip():
                    unavailable.add(block.block_id)  # Missing file, not indexed
        return {
            binding.target_block_id: binding
            for binding in bind_page(
                page.blocks, image_sizes=sizes, unavailable=unavailable
            )
        }


class TmVisualAssetCandidateFactory:
    """Validate one visual block and convert it into a deterministic asset."""

    def candidate(
        self,
        block: TmVisualBlock,
        *,
        kb_dir: Path,
    ) -> VisualAssetCandidate | None:
        path = block.image_path
        if path is None or path.is_symlink() or not path.is_file():
            logger.warning(
                "Skipping tm_blocks visual asset with missing image: %s %s",
                block.document_key,
                block.block_id,
            )
            return None
        try:
            loaded = _image_bytes(path)
        except OSError:
            loaded = None
        if loaded is None:
            logger.warning(
                "Skipping tm_blocks visual asset with invalid image: %s %s",
                block.document_key,
                block.block_id,
            )
            return None
        source_image, source_mime = loaded
        if source_mime == "image/webp":
            image, mime = source_image, source_mime
            lossless = WebpEncoder.lossless(image)
        else:
            image, mime, lossless = self._as_webp(source_image, source_mime, block.kind)
        # The id must survive encoder upgrades: hash the ingest bytes, not the
        # WebP bytes.  ``image_sha256`` stays the stored-byte integrity digest.
        input_hash = sha256(source_image).hexdigest()
        image_hash = sha256(image).hexdigest()
        locator = f"tm_blocks:{block.block_id}"
        asset_id = sha256(
            "\0".join(
                (
                    block.document_key,
                    block.source_hash,
                    block.parser_signature,
                    locator,
                    input_hash,
                )
            ).encode("utf-8")
        ).hexdigest()
        managed = False
        try:
            managed = block.source_path.resolve().is_relative_to(
                (Path(kb_dir) / "raw").resolve()
            )
        except (OSError, ValueError):
            managed = False
        record = {
            "asset_id": asset_id,
            "source_document_id": block.source_hash,
            "source_path": block.document_key,
            "managed_source": managed,
            "parser_engine": block.parser_engine,
            "parser_signature": block.parser_signature,
            "source_hash": block.source_hash,
            "source_locator": locator,
            "page_index": block.page_index,
            "page_number": block.page_index + 1,
            "bbox": list(block.bbox) if block.bbox is not None else None,
            "bbox_space": "pdf_pt",
            "caption": block.caption,
            "context": block.page_context,
            # Ingest-byte identity: survives encoder upgrades and reindexing.
            "input_sha256": input_hash,
            "image_sha256": image_hash,
            "mime_type": mime,
            "size": len(image),
            "kind": block.kind,
            "block_id": block.block_id,
            "block_order": block.block_order,
            "file_name": block.file_name,
            "figure_labels": [ref.label for ref in block.references],
            "figure_reference_keys": [
                f"{ref.kind}:{ref.label}" for ref in block.references
            ],
            "figure_references": [
                {
                    "kind": ref.kind,
                    "label": ref.label,
                    "display": ref.display,
                    "continued": ref.continued,
                }
                for ref in block.references
            ],
            "figure_label": block.figure_label,
            "table_html": block.table_html,
            "bound_caption": block.bound_caption,
            "caption_source": block.caption_source,
            "bind_side": block.bind_side,
            "bind_gap": block.bind_gap,
            "bind_panel": block.bind_panel,
            "bind_caption_block_id": block.bind_caption_block_id,
            "front_matter": block.front_matter,
            "weak_candidate": block.weak_candidate,
        }
        if mime == "image/webp":
            record.update(
                {
                    "webp_encoder": WebpEncoder.encoder_info(),
                    "webp_lossless": lossless,
                    "webp_rule": "passthrough"
                    if lossless is None
                    else WebpEncoder.rule_name(lossless),
                }
            )
        return VisualAssetCandidate(
            path=path,
            record=record,
            data=image,
            input_sha256=input_hash,
        )

    @staticmethod
    def _as_webp(image: bytes, mime: str, kind: str) -> tuple[bytes, str, bool | None]:
        """Encode a non-WebP visual block, keeping the source if WebP cannot fit."""
        stored, stored_mime, lossless = StoredImage.normalize(image, mime, kind)
        if stored_mime == mime:
            logger.warning(
                "Could not store visual block as WebP; keeping the ingest bytes"
            )
        return stored, stored_mime, lossless


class TmVisualAssetPublisher:
    """Publish valid tm_blocks assets and project index rows."""

    def __init__(self, kb_dir: Path) -> None:
        self.kb_dir = Path(kb_dir)
        self.store = VisualAssetStore(self.kb_dir)
        self.factory = TmVisualAssetCandidateFactory()

    def publish(self, blocks: list[TmVisualBlock]) -> list[dict[str, Any]]:
        candidates = [
            candidate
            for block in blocks
            if (
                candidate := self.factory.candidate(
                    block,
                    kb_dir=self.kb_dir,
                )
            )
            is not None
        ]
        if not candidates:
            return []
        self.store.publish(candidates)
        return [dict(candidate.record) for candidate in candidates]


__all__ = [
    "TmVisualAssetCandidateFactory",
    "TmVisualAssetPublisher",
    "TmVisualBlock",
    "TmVisualBlockAssembler",
]
