"""Content dedupe inside one KB.

The same sha256 in one KB is one document: a second upload only adds its upload ref.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
from typing import Any

from deeptutor.services.rag.upload_refs import UploadRefs


def find_in_kb(documents: list[dict], sha256: str) -> dict | None:
    for doc in documents:
        if isinstance(doc, dict) and doc.get("sha256") == sha256:
            return doc
    return None


def register_duplicate(documents: list[dict], sha256: str, ref: dict) -> bool:
    """Append ``ref`` to the matching document's ``upload_refs`` unless its ``file_id`` is there."""
    doc = find_in_kb(documents, sha256)
    if doc is None:
        raise KeyError(f"no document with sha256 {sha256} in this KB")
    refs = UploadRefs.read(doc, where=f"document {doc.get('raw_name')!r}")
    file_id = ref.get("file_id")
    if any(r.get("file_id") == file_id for r in refs):
        UploadRefs.write(doc, refs)
        return False
    refs.append(dict(ref))
    UploadRefs.write(doc, refs)
    return True


def merge_refs(existing: list[dict], new: list[dict]) -> list[dict]:
    """``existing`` followed by the refs of ``new`` not already there (see ``UploadRefs.merge``)."""
    return UploadRefs.merge(existing, new)


@dataclass(frozen=True)
class UploadDuplicate:
    """One skipped upload and the book it duplicates."""

    filename: str
    book_id: str | None
    document_key: str | None
    title: str
    state: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "book_id": self.book_id,
            "document_key": self.document_key,
            "title": self.title,
            "state": self.state,
        }


class DuplicateRefMerger:
    """Merge refs into an existing book's ``doc_meta.json`` entry (runner Pass 0b(a))."""

    @staticmethod
    def merge_into_doc_meta(
        kb_dir: Path, kb_base: Path, raw_name: str, refs: list[dict]
    ) -> None:
        """Append ``refs`` to ``doc_meta.json[raw_name]["upload_refs"]`` (deduplicated by
        ``(file_id, filename)``); no other key and no other file is changed."""
        from deeptutor.services.rag.book_meta_publish import doc_meta_lock

        from .ingest import DOC_META_FILENAME

        new = [dict(r) for r in refs if isinstance(r, dict)]
        if not new or not Path(kb_dir).is_dir():
            return
        path = Path(kb_dir) / DOC_META_FILENAME
        with doc_meta_lock(kb_base):
            try:
                meta = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                meta = {}
            if not isinstance(meta, dict):
                raise ValueError("doc_meta.json does not hold an object")
            entry = meta.get(raw_name)
            entry = dict(entry) if isinstance(entry, dict) else {}
            current = UploadRefs.read(entry, where=f"doc_meta[{raw_name!r}]")
            seen = {(r.get("file_id"), r.get("filename")) for r in current}
            changed = False
            for ref in new:
                key = (ref.get("file_id"), ref.get("filename"))
                if key in seen:
                    continue
                current.append(ref)
                seen.add(key)
                changed = True
            if not changed:
                return
            UploadRefs.write(entry, current)
            meta[raw_name] = entry
            from .merge import atomic_write_json

            atomic_write_json(path, meta, indent=2)


class UploadDeduplicator:
    """Split upload items into those to enqueue and those the library already has.

    The comparison is scoped to one library's queue key and KB directory.  A book is
    an existing raw document (``kb_content_hashes``) or a row still in progress in this
    library's queue (``queued``/``ocr_running``).  ``failed_or_manual`` is deliberately
    left out: re-uploading that file is the existing retry path.
    """

    def __init__(
        self,
        queue: Any,
        kb_name: str,
        kb_dir: Path,
        *,
        existing_hashes: dict[str, str] | None = None,
    ) -> None:
        self.queue = queue
        self.kb_name = kb_name
        self.kb_dir = Path(kb_dir)
        self._existing_hashes = existing_hashes

    def split(
        self, items: list[tuple[Path, str, dict | None]]
    ) -> tuple[list[tuple[Path, str, dict | None, str]], list[UploadDuplicate]]:
        """Split items into ``(to_enqueue, skipped)``, carrying each kept item's
        sha256 so the queue does not hash the same file a second time."""
        existing = self._hashes_by_sha()
        queued = self._queued_by_sha()
        seen: dict[str, UploadDuplicate] = {}
        kept: list[tuple[Path, str, dict | None, str]] = []
        skipped: list[UploadDuplicate] = []

        for path, display_name, upload_ref in items:
            sha = self._sha256(Path(path))
            filename = Path(display_name).name
            earlier = seen.get(sha)
            if earlier is not None:
                skipped.append(replace(earlier, filename=filename))
                continue

            raw_name = existing.get(sha)
            if raw_name is not None:
                target = UploadDuplicate(
                    filename=filename,
                    book_id=None,
                    document_key=raw_name,
                    title=self._title(raw_name),
                    state="library",
                )
                seen[sha] = target
                skipped.append(target)
                continue

            row = queued.get(sha)
            if row is not None:
                target = UploadDuplicate(
                    filename=filename,
                    book_id=str(row.file_id),
                    document_key=None,
                    title=Path(str(row.name)).name,
                    state=str(row.state),
                )
                seen[sha] = target
                skipped.append(target)
                continue

            target = UploadDuplicate(
                filename=filename,
                book_id=self.queue.preview_file_id(self.kb_name, sha),
                document_key=None,
                title=filename,
                state="queued",
            )
            seen[sha] = target
            kept.append((path, display_name, upload_ref, sha))
        return kept, skipped

    def _hashes_by_sha(self) -> dict[str, str]:
        from .kb_hashes import kb_content_hashes

        hashes = self._existing_hashes
        if hashes is None:
            hashes = kb_content_hashes(self.kb_dir)
        by_sha: dict[str, str] = {}
        for raw_name in sorted(hashes):
            by_sha.setdefault(str(hashes[raw_name]), raw_name)
        return by_sha

    def _queued_by_sha(self) -> dict[str, Any]:
        by_sha: dict[str, Any] = {}
        for row in self.queue.list_files(self.kb_name):
            if str(row.state) not in ("queued", "ocr_running"):
                continue
            by_sha.setdefault(str(row.sha256), row)
        return by_sha

    def _title(self, raw_name: str) -> str:
        from deeptutor.services.kb_catalog.books import DocMetaStore

        entry = DocMetaStore.entries(self.kb_dir).get(raw_name) or {}
        bib = entry.get("bib") if isinstance(entry.get("bib"), dict) else {}
        return str(bib.get("display_label") or bib.get("title") or "").strip() or raw_name

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
