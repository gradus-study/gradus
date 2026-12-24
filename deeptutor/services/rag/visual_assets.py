# Modified by the Gradus project, 2026.
"""Verified, parser-independent source images owned by a knowledge base.

The manifest is deliberately outside any vector index.  Retrieval engines may
index ``asset_id`` as metadata, but only this store resolves it to image bytes.
The caller must first resolve the KB through the normal access guard.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Iterator, Mapping
import warnings

from deeptutor.services.parsing.types import ParsedDocument
from deeptutor.services.rag.visual_asset_index import (
    VisualAssetIndex,
    VisualAssetIndexCache,
    VisualAssetManifest,
    VisualAssetMemoryIndex,
    VisualAssetRead,
    VisualAssetRecordsView,
    VisualAssetResolver,
    VisualAssetStatus,
)
from deeptutor.services.rag.webp_images import WebpEncoder

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_MODEL_IMAGES = 2
MAX_IMAGE_PIXELS = 30_000_000
logger = logging.getLogger(__name__)
_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_MARKDOWN_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_REFERENCED_ASSET_BLOCK_TYPES = frozenset({"image", "chart", "table"})
_MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


def _image_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data.startswith((b"GIF87a", b"GIF89a")):
        mime = "image/gif"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        return None
    # Check that the bytes actually decode as an image, rather than trusting
    # an extension or a short magic prefix supplied by a parser.
    try:
        from PIL import Image

        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    return None
                image.verify()
    except Exception:  # malformed or oversized images must not abort document indexing
        return None
    return mime


def _image_bytes(path: Path) -> tuple[bytes, str] | None:
    if path.is_symlink() or not path.is_file():
        return None
    size = path.stat().st_size
    if not 0 < size <= MAX_IMAGE_BYTES:
        return None
    data = path.read_bytes()
    if len(data) > MAX_IMAGE_BYTES:
        return None
    mime = _image_mime(data)
    return (data, mime) if mime is not None else None


class StoredImage:
    """Storage policy for parser images (WebP where possible)."""

    #: A Pillow built without libwebp raises ``KeyError("WEBP")`` on every save.
    #: The warning is worth printing once, not once per parsed image.
    _webp_unavailable_logged = False

    @classmethod
    def _warn_missing_webp(cls) -> None:
        if cls._webp_unavailable_logged:
            return
        cls._webp_unavailable_logged = True
        logger.warning(
            "Pillow cannot encode WebP (libwebp is missing); stored crops fall back to PNG."
        )

    @classmethod
    def _png_fallback(cls, image: bytes, mime: str) -> tuple[bytes, str, bool | None]:
        """Keep a PNG copy when WebP encoding is unavailable."""
        if mime == "image/png":
            return image, mime, None
        try:
            from PIL import Image

            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(BytesIO(image)) as opened:
                    opened.load()
                    prepared = cls._upright_first_frame(opened)
                buffer = BytesIO()
                prepared.save(buffer, format="PNG")
                data = buffer.getvalue()
            if 0 < len(data) <= MAX_IMAGE_BYTES:
                return data, "image/png", None
        except (OSError, ValueError):
            pass
        # The ingest bytes are still a valid image; never drop a figure because
        # the fallback could not re-encode it.
        return image, mime, None

    @staticmethod
    def _upright_first_frame(opened: Any) -> Any:
        """The one frame a reader crop shows, with the EXIF orientation applied.

        A crop is a still picture: an animated GIF (or any other multi-frame
        source decoded here) is stored as its first frame, which is the frame
        ``Image.open`` already points at.  ``ImageOps.exif_transpose`` returns a
        copy, so it stays usable after the decoded source is closed; a malformed
        EXIF block must not abort ingestion, so it degrades to the untouched
        frame.
        """
        from PIL import ImageOps

        try:
            return ImageOps.exif_transpose(opened)
        except (OSError, SyntaxError, ValueError):
            return opened.copy()

    @classmethod
    def normalize(cls, image: bytes, mime: str, kind: str) -> tuple[bytes, str, bool | None]:
        """Store parser images as WebP, preserving already-encoded bytes.

        Returns ``(bytes, mime, lossless)``.  ``lossless`` is ``None`` when the
        image was already WebP and its bitstream could not be classified, or
        when encoding had to fall back to the ingest bytes to stay inside the
        byte budget.
        """
        if mime == "image/webp":
            return image, mime, WebpEncoder.lossless(image)
        try:
            from PIL import Image

            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(BytesIO(image)) as opened:
                    opened.load()
                    prepared = cls._upright_first_frame(opened)
                data, lossless = WebpEncoder.encode(prepared, kind)
        except KeyError:
            # Pillow without libwebp: ``save(format="WEBP")`` raises KeyError
            # instead of OSError, and ingestion must not abort.
            cls._warn_missing_webp()
            return cls._png_fallback(image, mime)
        except (OSError, ValueError):
            return image, mime, None
        if len(data) > MAX_IMAGE_BYTES:
            # The rule could not fit the model byte budget; keep the ingest
            # bytes so a valid figure is never dropped for a size regression.
            return image, mime, None
        return data, "image/webp", lossless

    @staticmethod
    def manifest_fields(mime: str, lossless: bool | None) -> dict[str, Any]:
        """Manifest provenance for one stored crop."""
        if mime != "image/webp":
            return {}
        return {
            "webp_encoder": WebpEncoder.encoder_info(),
            "webp_lossless": lossless,
            "webp_rule": ("passthrough" if lossless is None else WebpEncoder.rule_name(lossless)),
        }


def source_key_for(kb_dir: Path, source: Path) -> str:
    try:
        return source.resolve().relative_to((kb_dir / "raw").resolve()).as_posix()
    except ValueError:
        # Direct SDK callers can index paths outside raw/. Never persist the
        # host path in an asset manifest or expose it through citations.
        return source.name


def _sha256_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _managed_source(kb_dir: Path, source: Path) -> bool:
    return source.resolve().is_relative_to((kb_dir / "raw").resolve())


def _visual_assets_referenced_blocks_only() -> bool:
    from deeptutor.services.config.runtime_settings import load_document_parsing_settings

    try:
        settings = load_document_parsing_settings()
    except Exception as exc:
        logger.warning(
            "Cannot read visual asset filtering settings; using referenced blocks only: %s",
            exc,
        )
        return True
    return bool(settings.get("visual_assets_referenced_blocks_only", True))


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return " ".join(filter(None, (_text(item) for item in value))).strip()
    return ""


BlockIndex = dict[str, tuple[int, dict[str, Any]]]


def _index_blocks(
    blocks: list[dict[str, Any]] | None,
) -> tuple[BlockIndex, set[str]]:
    """Resolve each block image path once and collect visual block references."""
    indexed: BlockIndex = {}
    referenced: set[str] = set()
    for index, block in enumerate(blocks or []):
        if not isinstance(block, dict):
            continue
        raw = str(block.get("img_path") or block.get("path") or "")
        if not raw:
            continue
        asset_key = str(Path(raw).resolve())
        indexed.setdefault(asset_key, (index, block))
        if str(block.get("type") or "").strip().lower() in _REFERENCED_ASSET_BLOCK_TYPES:
            referenced.add(asset_key)
    return indexed, referenced


def _block_details(
    blocks: list[dict[str, Any]] | None, block_index: BlockIndex, asset_key: str
) -> tuple[str, str, int | None, int | None, list[float] | None, str]:
    if not blocks:
        return "", "", None, None, None, ""
    matched = block_index.get(asset_key)
    if matched is None:
        return "", "", None, None, None, ""
    index, block = matched
    caption = _text(
        block.get("caption")
        or block.get("image_caption")
        or block.get("chart_caption")
        or block.get("table_caption")
        or block.get("captions")
    )
    context = _text(block.get("text") or block.get("content"))
    if not context:
        neighbors = blocks[max(0, index - 1) : index] + blocks[index + 1 : index + 2]
        context = " ".join(
            _text(item.get("text") or item.get("content"))
            for item in neighbors
            if isinstance(item, dict)
        ).strip()
    has_page_index = block.get("page_idx") is not None
    page_raw = block.get("page_idx") if has_page_index else block.get("page")
    try:
        page_value = int(page_raw) if page_raw is not None else None
    except (ValueError, TypeError):
        page_value = None
    page_index = page_value if has_page_index else None
    page_number = (
        (page_value + 1 if has_page_index else page_value) if page_value is not None else None
    )
    raw_bbox = block.get("bbox")
    try:
        bbox = (
            [float(value) for value in raw_bbox[:4]]
            if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) >= 4
            else None
        )
    except (ValueError, TypeError):
        bbox = None
    return caption[:500], context[:500], page_index, page_number, bbox, f"blocks.json#/{index}"


class _PageRects:
    """Rotated, cropbox-based PDF page sizes in points, cached per source."""

    def __init__(self, source: Path) -> None:
        self._source = source
        self._opened = False
        self._sizes: list[tuple[float, float]] = []
        self._doc_sizes: dict[int, tuple[float, float] | None] = {}

    def size(self, page_index: int | None) -> tuple[float, float] | None:
        if page_index is None or page_index < 0:
            return None
        if page_index in self._doc_sizes:
            return self._doc_sizes[page_index]
        result: tuple[float, float] | None = None
        try:
            from deeptutor.utils import pdf_backend

            if not self._opened:
                self._opened = True
                self._sizes = pdf_backend.page_sizes(self._source)
            if page_index < len(self._sizes):
                result = self._sizes[page_index]
        except Exception:  # noqa: BLE001 - not a PDF, encrypted or broken: the bbox keeps its parser unit
            result = None
        self._doc_sizes[page_index] = result
        return result


def _bbox_with_space(
    engine: Any,
    bbox: list[float] | None,
    page_index: int | None,
    rects: _PageRects,
) -> tuple[list[float] | None, str | None]:
    """The visual's bbox and its unit.

    MinerU boxes are norm1000 of the page; they become PDF points (``pdf_pt``, the unit of the tm_blocks
    path) when the source is an openable PDF with a valid page, otherwise they stay ``norm1000``. The unit
    of any other engine's box is unknown: ``None`` and ``None``."""
    if bbox is None or str(engine or "").strip().lower() != "mineru":
        return None, None
    if not all(math.isfinite(value) for value in bbox[:4]):
        return None, None  # NaN / inf: no usable box
    size = rects.size(page_index)
    if size is None:
        return bbox, "norm1000"
    width, height = size
    x0, y0, x1, y1 = bbox[:4]
    scaled = [x0 * width / 1000.0, y0 * height / 1000.0, x1 * width / 1000.0, y1 * height / 1000.0]
    scaled = [
        min(max(scaled[0], 0.0), width),
        min(max(scaled[1], 0.0), height),
        min(max(scaled[2], 0.0), width),
        min(max(scaled[3], 0.0), height),
    ]
    return [round(value, 3) for value in scaled], "pdf_pt"


def _markdown_details(markdown: str, asset: Path) -> tuple[str, str, str]:
    for match in _MARKDOWN_IMAGE_RE.finditer(markdown):
        if Path(match.group(2).split("?", 1)[0]).name != asset.name:
            continue
        excerpt = markdown[max(0, match.start() - 250) : min(len(markdown), match.end() + 250)]
        excerpt = _MARKDOWN_IMAGE_RE.sub(" ", excerpt)
        return (
            match.group(1).strip()[:500],
            " ".join(excerpt.split())[:500],
            f"markdown:{match.start()}",
        )
    return "", "", ""


@dataclass(frozen=True)
class VisualAssetCandidate:
    path: Path
    record: dict[str, Any]
    #: Encoded bytes when ingest changed the format (for example PNG -> WebP).
    #: ``None`` keeps the legacy publish path that re-reads ``path``.
    data: bytes | None = None
    #: Digest of the ingest file when the candidate was collected; publish
    #: re-checks it so an already-encoded candidate still rejects a stale input.
    input_sha256: str = ""


def collect_visual_assets(
    parsed: ParsedDocument, source: Path, kb_dir: Path
) -> list[VisualAssetCandidate]:
    """Normalize extracted PDF/EPUB images with provenance and byte identity."""
    asset_dir = parsed.asset_dir
    if asset_dir is None or asset_dir.is_symlink() or not asset_dir.is_dir():
        return []
    source_key = source_key_for(kb_dir, source)
    source_hash = _sha256_file(source)
    managed_source = _managed_source(kb_dir, source)
    block_index, referenced_assets = _index_blocks(parsed.blocks)
    # Structured parsers can emit formula crops and other image files that no
    # visual block owns. With block metadata available, keep only assets
    # referenced by an image, chart, or table block. Parsers without block
    # metadata retain their markdown/parser-emitted behavior.
    referenced_blocks_only = parsed.blocks is not None and _visual_assets_referenced_blocks_only()
    candidates: list[VisualAssetCandidate] = []
    rects = _PageRects(source)
    for path in sorted(asset_dir.iterdir()):
        asset_key = str(path.resolve())
        block_match = block_index.get(asset_key)
        if referenced_blocks_only and asset_key not in referenced_assets:
            continue
        try:
            loaded = _image_bytes(path)
        except OSError:
            logger.warning(
                "Unable to read parser asset %s; coverage report will record it", path.name
            )
            continue
        if loaded is None:
            continue
        source_image, source_mime = loaded
        block = block_match[1] if block_match is not None else None
        kind = str(block.get("type") or "image") if block is not None else "image"
        image, mime, lossless = StoredImage.normalize(source_image, source_mime, kind)
        # The id is a reference key, not an integrity check: derive it from the
        # ingest bytes so a Pillow/libwebp upgrade cannot rename existing assets.
        input_hash = sha256(source_image).hexdigest()
        image_hash = sha256(image).hexdigest()
        caption, context, page_index, page_number, bbox, locator = _block_details(
            parsed.blocks, block_index, asset_key
        )
        bbox, bbox_space = _bbox_with_space(parsed.engine, bbox, page_index, rects)
        md_caption, md_context, md_locator = _markdown_details(parsed.markdown, path)
        caption = caption or md_caption
        context = context or md_context
        locator = locator or md_locator or f"asset:{path.name}"
        asset_id = sha256(
            f"{source_key}\0{source_hash}\0{parsed.parser_signature}\0{locator}\0{input_hash}".encode()
        ).hexdigest()
        record = {
            "asset_id": asset_id,
            "source_document_id": source_hash,
            "source_path": source_key,
            "managed_source": managed_source,
            "parser_engine": parsed.engine,
            "parser_signature": parsed.parser_signature,
            "source_hash": parsed.source_hash,
            "source_locator": locator,
            "page_index": page_index,
            "page_number": page_number,
            "bbox": bbox,
            "bbox_space": bbox_space,
            "caption": caption,
            "context": context,
            # Ingest-byte identity: the question's pixels survived re-encoding
            # if this digest still matches, whatever Pillow/libwebp produce.
            "input_sha256": input_hash,
            "image_sha256": image_hash,
            "mime_type": mime,
            "size": len(image),
        }
        record.update(StoredImage.manifest_fields(mime, lossless))
        from deeptutor.services.rag.source_visuals import figure_labels

        record["figure_labels"] = figure_labels(caption)
        if block is not None:
            record.update(
                {
                    "kind": kind,
                    "section": _text(block.get("section") or block.get("section_title")),
                    "group_id": str(block.get("group_id") or block.get("figure_id") or ""),
                    "table_html": _text(block.get("table_body") or block.get("table_html")),
                    "notes": _text(block.get("notes") or block.get("table_footnote")),
                }
            )
        candidates.append(
            VisualAssetCandidate(
                path=path,
                record=record,
                data=image,
                input_sha256=input_hash,
            )
        )
    return candidates


class VisualAssetStore:
    """KB-scoped immutable image files plus an atomically replaced manifest.

    Reads go through a streaming slim index (``visual_asset_index``): the
    manifest is never decoded whole, so a first image request costs one bounded
    scan instead of several times the manifest size in transient memory.  The
    row / no-row caller inventory and the negative-cache state machine are
    documented in ``deeptutor/services/rag/README.md``.

    ``publish``, ``remove_source`` and ``move_source`` still rewrite the whole
    manifest; streaming those write paths is a later stage.
    """

    def __init__(self, kb_dir: Path):
        self.kb_dir = Path(kb_dir)
        self.root = self.kb_dir / "visual_assets"
        self.manifest_path = self.root / "manifest.json"
        self.manifest = VisualAssetManifest(self.kb_dir, self.root)
        self.index_cache = VisualAssetIndexCache.shared()

    def records(self) -> VisualAssetRecordsView:
        """Lazy mapping of the manifest records; nothing is materialised.

        Existing callers that compare, index or ``len()`` it keep working.
        ``dict(store.records().items())`` copies in one streaming pass;
        ``dict(store.records())`` still produces the former plain mapping but
        re-opens the manifest once per key, so prefer the ``items()`` form on
        a large KB.
        """
        usable = not (
            self.root.is_symlink() or not self.root.resolve().is_relative_to(self.kb_dir.resolve())
        )
        return VisualAssetRecordsView(self.manifest, self.index_cache, usable=usable)

    def iter_records(self) -> Iterator[dict[str, Any]]:
        """Stream every manifest record once (constant memory)."""
        if self.root.is_symlink() or not self.root.resolve().is_relative_to(self.kb_dir.resolve()):
            return
        for item in self.manifest.iter_records():
            yield item.record

    def manifest_record(self, asset_id: str) -> VisualAssetRead:
        """One asset's full manifest record, without reading its image bytes."""
        return VisualAssetResolver(self, self.index_cache).record(asset_id)

    def find(
        self,
        *,
        asset_id: str = "",
        source_path: str = "",
        label: str = "",
        kind: str = "",
        page: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream the records matching an exact selector, never a whole dict.

        An exact ``asset_id`` resolves through the slim index; the other
        selectors scan the manifest once.  An unreadable manifest raises
        ``OSError`` instead of looking like "no such figure".
        """
        if asset_id:
            located = self.manifest_record(asset_id)
            if located.status is VisualAssetStatus.OK and located.record is not None:
                if self._matches(
                    located.record, source_path=source_path, label=label, kind=kind, page=page
                ):
                    yield located.record
                return
            if located.status in {VisualAssetStatus.ABSENT, VisualAssetStatus.NOT_FOUND}:
                return
            raise OSError(located.reason or "Visual asset manifest is unreadable")
        for record in self.iter_records():
            if self._matches(record, source_path=source_path, label=label, kind=kind, page=page):
                yield record

    @staticmethod
    def _matches(
        record: dict[str, Any],
        *,
        source_path: str = "",
        label: str = "",
        kind: str = "",
        page: int | None = None,
    ) -> bool:
        from deeptutor.services.rag.source_visuals import figure_labels, figure_references

        if source_path and record.get("source_path") != source_path:
            return False
        caption = record.get("caption", "")
        if label:
            labels = record.get("figure_labels") or figure_labels(caption)
            if label not in labels:
                return False
        if kind and f"{kind}:{label}" not in figure_references(caption):
            return False
        return page is None or record.get("page_number") == page

    def _read_manifest(self) -> dict[str, dict[str, Any]]:
        # #1802: the corpus grows independently of the per-image request budget.
        # Never interpret a large or corrupt manifest as an empty store on a write.
        try:
            if self.root.is_symlink() or not self.root.resolve().is_relative_to(
                self.kb_dir.resolve()
            ):
                raise OSError("Visual asset directory escapes knowledge base")
            if self.manifest_path.is_symlink():
                raise OSError("Visual asset manifest must not be a symbolic link")
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise OSError(f"Cannot read visual asset manifest {self.manifest_path}: {exc}") from exc
        records = payload.get("assets") if isinstance(payload, dict) else None
        if not isinstance(records, dict) or any(not isinstance(v, dict) for v in records.values()):
            raise OSError(f"Invalid visual asset manifest {self.manifest_path}")
        return records

    def publish(
        self,
        candidates: list[VisualAssetCandidate],
        *,
        replace: bool = False,
        source_paths: set[str] | None = None,
        prune_missing: bool = False,
    ) -> None:
        if self.root.is_symlink() or not self.root.resolve().is_relative_to(self.kb_dir.resolve()):
            raise OSError("Visual asset directory escapes knowledge base")
        self.root.mkdir(parents=True, exist_ok=True)
        prior = self._read_manifest()
        incoming = {item.record["asset_id"]: item.record for item in candidates}
        if replace:
            remaining: dict[str, dict[str, Any]] = {}
        else:
            # Keep older index versions' asset IDs reachable when the same
            # source is re-parsed with a new parser or embedding signature.
            # Explicit raw-file deletion removes all IDs for that source.
            replaced_sources = source_paths or set()
            remaining = {
                key: value
                for key, value in prior.items()
                if value.get("source_path") not in replaced_sources
            }
            if prune_missing:
                remaining = {
                    key: value
                    for key, value in remaining.items()
                    if not value.get("managed_source")
                    or self._source_exists(value.get("source_path"))
                }
        updated = {**remaining, **incoming}
        manifest = json.dumps(
            {"version": 1, "assets": updated}, ensure_ascii=False, sort_keys=True
        ).encode()
        for candidate in candidates:
            record = candidate.record
            if candidate.data is not None:
                stored, mime = candidate.data, _image_mime(candidate.data)
                source = _image_bytes(candidate.path)
                if source is None or (
                    candidate.input_sha256
                    and sha256(source[0]).hexdigest() != candidate.input_sha256
                ):
                    raise OSError(f"Source image changed during indexing: {candidate.path.name}")
            else:
                loaded = _image_bytes(candidate.path)
                if loaded is None:
                    raise OSError(f"Source image changed during indexing: {candidate.path.name}")
                stored, mime = loaded
            if (
                mime is None
                or mime != record["mime_type"]
                or len(stored) != record.get("size")
                or sha256(stored).hexdigest() != record["image_sha256"]
            ):
                raise OSError(f"Source image changed during indexing: {candidate.path.name}")
            target = self._path(record["asset_id"], record["mime_type"])
            existing = _image_bytes(target)
            if existing is None or sha256(existing[0]).hexdigest() != record["image_sha256"]:
                self._atomic_write(target, stored)
        self._atomic_write(self.manifest_path, manifest)
        for old_id, old_record in prior.items():
            current = updated.get(old_id)
            if current is not None and str(current.get("mime_type") or "") == str(
                old_record.get("mime_type") or ""
            ):
                continue
            # The record was dropped, or its stored format changed (PNG -> WebP
            # on a reindex): remove every extension this ID may have used, not
            # just the one the old manifest happened to name.
            self._unlink_asset(old_id, keep_mime=str((current or {}).get("mime_type") or ""))

    def _scan_manifest(self) -> VisualAssetIndex:
        """Stream the current manifest into a slim index (the single scan seam)."""
        return VisualAssetMemoryIndex.build(self.manifest)

    def _slim_index(self) -> VisualAssetIndex:
        """Slim index of the current manifest version, built once per version."""
        if self.root.is_symlink() or not self.root.resolve().is_relative_to(self.kb_dir.resolve()):
            return VisualAssetMemoryIndex()
        result = self.index_cache.get(self.manifest, build=self._scan_manifest)
        return result.index if result.index is not None else VisualAssetMemoryIndex()

    def resolve(self, asset_id: str, *, row: Mapping[str, Any] | None = None) -> VisualAssetRead:
        """Typed read: ``OK`` or why the bytes cannot be served right now.

        Adapters map ``NOT_FOUND``/``ABSENT`` to 404, ``UNAVAILABLE``/``CORRUPT``
        to a retriable 503, and ``INVALID`` to a server error.
        """
        return VisualAssetResolver(self, self.index_cache).resolve(asset_id, row=row)

    def read(
        self, asset_id: str, *, row: Mapping[str, Any] | None = None
    ) -> tuple[dict[str, Any], bytes] | None:
        """Verified image bytes.

        ``row`` (a visual_blocks row: mime_type, size, image_sha256) lets callers that already
        hold it skip the manifest entirely; otherwise the slim index is used.  The bytes are
        always checked against size and sha256.  ``resolve`` exposes the reason for a miss.
        """
        result = self.resolve(asset_id, row=row)
        if not result.ok or result.record is None or result.data is None:
            return None
        return result.record, result.data

    def remove_source(self, source_relative_path: str) -> None:
        prior = self._read_manifest()
        updated = {
            key: value
            for key, value in prior.items()
            if value.get("source_path") != source_relative_path
        }
        if len(updated) == len(prior):
            return
        self._atomic_write(
            self.manifest_path,
            json.dumps(
                {"version": 1, "assets": updated}, ensure_ascii=False, sort_keys=True
            ).encode(),
        )
        for old_id in prior.keys() - updated.keys():
            self._unlink_asset(old_id)

    def move_source(self, old_relative_path: str, new_relative_path: str) -> None:
        prior = self._read_manifest()
        updated = {}
        changed = False
        for key, value in prior.items():
            source = value.get("source_path")
            if source == old_relative_path or (
                isinstance(source, str) and source.startswith(old_relative_path + "/")
            ):
                value = {
                    **value,
                    "source_path": new_relative_path + source[len(old_relative_path) :],
                }
                changed = True
            updated[key] = value
        if changed:
            self._atomic_write(
                self.manifest_path,
                json.dumps(
                    {"version": 1, "assets": updated}, ensure_ascii=False, sort_keys=True
                ).encode(),
            )

    def _path(self, asset_id: str, mime: str) -> Path:
        if not _ID_RE.fullmatch(asset_id) or mime not in _MIME_EXT:
            raise ValueError("Invalid visual asset record")
        return self.root / (asset_id + _MIME_EXT[mime])

    def _unlink_asset(self, asset_id: str, *, keep_mime: str = "") -> None:
        """Delete every stored extension for one asset ID.

        A record can name a format its file was never written under (a manifest
        edited by hand, a crashed publish, or an ID that moved from PNG to WebP),
        so removal scans the known extensions instead of trusting one mime.
        ``keep_mime`` protects the file the current record still points at.
        """
        if not _ID_RE.fullmatch(asset_id):
            return
        keep = _MIME_EXT.get(keep_mime)
        for extension in _MIME_EXT.values():
            if extension == keep:
                continue
            try:
                (self.root / (asset_id + extension)).unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove stale visual asset file %s%s", asset_id, extension)

    def _source_exists(self, relative_path: Any) -> bool:
        if not isinstance(relative_path, str):
            return False
        relative = Path(relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            return False
        raw = (self.kb_dir / "raw").resolve()
        source = (raw / relative).resolve()
        return source.is_relative_to(raw) and source.is_file()

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".visual-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
        finally:
            Path(temp_name).unlink(missing_ok=True)
