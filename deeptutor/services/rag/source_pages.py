# Modified by the Gradus project, 2026.
"""Page-bound PDF evidence shared by indexing, tutoring and authorized previews."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from pydantic import BaseModel, ConfigDict, Field

SOURCE_SCHEMA_VERSION = 1
CATALOG_FILENAME = "source_pages.json"
PARSE_ARTIFACTS_DIRNAME = "parse_artifacts"
PARSE_ARTIFACTS_LOCK_NAME = ".parse_artifacts.lock"


def parse_artifacts_dir(library_dir: Path) -> Path:
    """Return the fixed directory for backend-owned parse artefacts."""
    return Path(library_dir) / PARSE_ARTIFACTS_DIRNAME


@contextmanager
def parse_artifacts_lock(storage_dir: Path) -> Iterator[None]:
    """Serialize read-modify-write updates to a library's parse artefacts."""
    root = Path(storage_dir)
    root.mkdir(parents=True, exist_ok=True)
    with open(root / PARSE_ARTIFACTS_LOCK_NAME, "a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class SourcePageError(ValueError):
    """A safe, user-facing source resolution failure."""


class SourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kb_ref: str
    document_key: str
    source_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_index: int = Field(ge=0)
    page_label: str = ""
    parser_signature: str = ""
    node_id: str = ""
    crop: tuple[float, float, float, float] | None = None


def source_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_source(ref: SourceRef) -> Path:
    from deeptutor.access.knowledge import resolve_kb_document_path
    from deeptutor.core.errors import AccessError

    try:
        path = resolve_kb_document_path(ref.kb_ref, ref.document_key)
    except AccessError as exc:
        if exc.status_code == 503:
            raise SourcePageError(
                "The selected PDF is temporarily unavailable. Please try again later."
            ) from exc
        raise SourcePageError("The selected PDF is unavailable or access was revoked.") from exc
    if path is None or path.suffix.lower() != ".pdf":
        raise SourcePageError("The selected PDF is unavailable or access was revoked.")
    if source_digest(path) != ref.source_digest:
        raise SourcePageError(
            "The source document has changed. Refresh its index before continuing."
        )
    return path


def render_source_page(ref: SourceRef) -> bytes:
    from deeptutor.access.knowledge import resolve_for_rag
    from deeptutor.core.errors import AccessError
    from deeptutor.services.rag.source_visuals import page_image

    # Authorize through the same source resolver as existing lesson snapshots.
    resolve_source(ref)
    try:
        resource = resolve_for_rag(ref.kb_ref)
    except AccessError as exc:
        if exc.status_code == 503:
            raise SourcePageError(
                "The selected PDF is temporarily unavailable. Please try again later."
            ) from exc
        raise SourcePageError("The selected PDF is unavailable or access was revoked.") from exc
    if resource is None:
        raise SourcePageError("The selected PDF is unavailable or access was revoked.")
    try:
        _, pixels = page_image(
            Path(resource.base_dir) / resource.name,
            ref.document_key,
            ref.page_index + 1,
            expected_hash=ref.source_digest,
            region=list(ref.crop) if ref.crop else None,
        )
        return pixels
    except (OSError, ValueError) as exc:
        raise SourcePageError(str(exc)) from exc


def preview_url(ref: SourceRef) -> str:
    query = {
        "source_path": ref.document_key,
        "source_hash": ref.source_digest,
        "page": str(ref.page_index + 1),
    }
    if ref.crop:
        query["region"] = ",".join(str(v) for v in ref.crop)
    return f"/api/knowledge-bases/{quote(ref.kb_ref, safe='')}/source-page?{urlencode(query)}"


def public_source(ref: SourceRef) -> dict[str, Any]:
    return {
        "type": "rag",
        "kb_name": ref.kb_ref,
        "title": f"{ref.document_key} · PDF page {ref.page_index + 1}",
        "source": ref.document_key,
        "page": ref.page_index + 1,
        "url": (
            f"/api/knowledge-bases/{quote(ref.kb_ref, safe='')}/files/"
            f"{quote(ref.document_key, safe='/')}#page={ref.page_index + 1}"
        ),
        "preview_url": preview_url(ref),
        "source_ref": ref.model_dump(),
    }


def _list_item_pieces(value: Any) -> list[str]:
    """Flatten MinerU ``list_items`` strings."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        pieces: list[str] = []
        for item in value:
            pieces.extend(_list_item_pieces(item))
        return pieces
    return []


def _block_text(block: dict[str, Any]) -> str:
    """Readable text used by the page audit script."""
    pieces = [str(block.get(k) or "") for k in ("text", "content", "table_body")]
    for name in ("image_caption", "table_caption", "table_footnote"):
        value = block.get(name) or []
        if isinstance(value, list):
            pieces.extend(str(v) for v in value)
        else:
            pieces.append(str(value))
    pieces.extend(_list_item_pieces(block.get("list_items")))
    return "\n".join(piece for piece in pieces if piece.strip())


def build_pdf_documents(path: Path, parsed: Any, kb_dir: Path) -> list[Any]:
    """Adapt parser output to tm_blocks, then derive physical page documents."""
    from deeptutor.services.rag.tm_blocks.adapters import AdapterSource
    from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry
    from deeptutor.services.rag.tm_blocks.page_text import PageTextBuilder

    resolved = path.resolve()
    raw = (kb_dir / "raw").resolve()
    if not resolved.is_relative_to(raw):
        return []
    relative = resolved.relative_to(raw).as_posix()
    digest = source_digest(path)
    source = AdapterSource(
        path=path,
        kb_dir=kb_dir,
        document_key=relative,
        source_digest=digest,
        parsed=parsed,
    )
    adapter = OcrAdapterRegistry.for_engine(getattr(parsed, "engine", None))
    document = adapter.convert(source)
    return PageTextBuilder(path, document_key=relative).build(document)


def page_catalog(storage_dir: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads((storage_dir / CATALOG_FILENAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    return payload.get("pages", [])


def persist_page_catalog(
    documents: list[Any], storage_dir: Path, *, replaced: set[str] | None = None
) -> None:
    pages = []
    for document in documents:
        meta = getattr(document, "metadata", {})
        if meta.get("source_schema_version") == SOURCE_SCHEMA_VERSION and "page_index" in meta:
            page = {k: v for k, v in meta.items() if k != "file_path"}
            pages.append(page)
    replaced_keys = {str(key) for key in (replaced or ())}
    if not pages and not replaced_keys:
        return
    target = storage_dir / CATALOG_FILENAME
    if target.exists():
        old = page_catalog(storage_dir)
        replaced_keys.update(str(p["document_key"]) for p in pages)
        pages = [p for p in old if p.get("document_key") not in replaced_keys] + pages
    temp = target.with_suffix(".tmp")
    temp.write_text(
        json.dumps({"schema_version": SOURCE_SCHEMA_VERSION, "pages": pages}, ensure_ascii=False),
        encoding="utf-8",
    )
    temp.replace(target)


def remove_page_catalog_documents(document_keys: set[str], storage_dir: Path) -> None:
    """Remove the selected documents' pages while preserving other entries."""
    target = Path(storage_dir) / CATALOG_FILENAME
    if not target.is_file():
        return
    old = page_catalog(Path(storage_dir))
    kept = [page for page in old if page.get("document_key") not in document_keys]
    if len(kept) == len(old):
        return
    temp = target.with_suffix(".tmp")
    temp.write_text(
        json.dumps({"schema_version": SOURCE_SCHEMA_VERSION, "pages": kept}, ensure_ascii=False),
        encoding="utf-8",
    )
    temp.replace(target)
