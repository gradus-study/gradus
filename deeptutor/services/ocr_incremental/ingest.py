"""Ingest chain for one OCR'd document.

Order: ``import_cache`` -> ``assemble`` (server-side gate, validate only) -> ``add_documents``
(KB ``parse_policy`` ``cache_only``: a cache miss fails, never a live parse) ->
``write_doc_meta`` (only once the document is in ``raw/``) -> ``write_manifest``.
A step that raises stops the chain; the exception propagates unchanged.

Raw files are add/delete only: :func:`place_raw_file` hardlinks a new file (copy
across file systems) and never writes over an existing one.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
from typing import Callable
import uuid

from deeptutor.services.rag.upload_refs import UploadRefs

from .dedupe import merge_refs
from .merge import atomic_write_json

logger = logging.getLogger(__name__)

#: both spellings of the refs field: neither is copied from a replaced entry (refs are merged instead)
_REFS_KEYS = (UploadRefs.KEY, UploadRefs.LEGACY_KEY)

DOC_META_FILENAME = "doc_meta.json"


class JobCancelled(RuntimeError):
    """The file's knowledge base was deleted while it was being ingested."""


@dataclass
class IngestJob:
    kb_id: str
    kb_base: Path
    raw_name: str
    sha256: str
    source_pdf: Path
    ocr_pages_path: Path
    tags: list
    discipline: str
    source_kind: str
    upload_refs: list
    # Extra (not part of the frozen surface).
    file_id: str | None = None
    gap_pages: tuple[int, ...] = ()
    owner: str | None = None
    owner_role: str | None = None
    owner_username: str | None = None
    #: raw name of the document this one replaces in the same KB ("replace file")
    replaces: str | None = None
    #: sha256 of the replaced document (its content must still be that, or nothing is removed)
    replaces_sha256: str | None = None
    #: the queue key of the record (bare name = admin account-level KB; ``u/...`` = user/workspace)
    kb_key: str | None = None
    #: set by the import step: the parse cache already held a different entry (it is kept)
    foreign_cache: bool = False
    #: ``True`` once the file's KB was deleted (checked right before a raw file is placed)
    cancel_check: Callable[[], bool] | None = None
    #: the file was already below ``raw/`` when it was queued
    in_library: bool = False
    #: decision on the translation tag: True (``译本`` present), False (absent), None (no decision)
    translation_tag: bool | None = None
    #: the model's free-text fine label (``discipline`` is then the main discipline); "" = none
    fine_discipline: str = ""

    def ensure_live(self) -> None:
        """Raise :class:`JobCancelled` if the KB was deleted (or its directory is gone)."""
        if self.cancel_check is not None and self.cancel_check():
            raise JobCancelled("the knowledge base was deleted")
        if not self.kb_dir.is_dir():
            raise JobCancelled(f"the knowledge base directory {self.kb_id} is gone")

    #: re-index an existing document after a page retry (only that document)
    reindex: bool = False
    upstream: dict | None = None
    #: filled by the import step: the parse-cache entry directory
    entry_dir: Path | None = None
    notes: list = field(default_factory=list)

    @property
    def kb_dir(self) -> Path:
        return Path(self.kb_base) / self.kb_id

    @property
    def has_gaps(self) -> bool:
        return bool(self.gap_pages)

    @property
    def raw_path(self) -> Path:
        return self.kb_dir / "raw" / self.raw_name


Step = Callable[[IngestJob], None]


@dataclass
class StepSet:
    import_cache: Step
    assemble: Step
    add_documents: Step
    write_doc_meta: Step
    write_manifest: Step
    #: optional: bibliographic record after the manifest; its failure never fails ingest
    write_bib: Step | None = None


STEP_ORDER = ("import_cache", "assemble", "add_documents", "write_doc_meta", "write_manifest")


def ingest_document(job: IngestJob, steps: StepSet) -> None:
    for name in STEP_ORDER:
        getattr(steps, name)(job)
    write_bib = getattr(steps, "write_bib", None)
    if write_bib is not None:
        try:
            write_bib(job)
        except Exception as exc:  # noqa: BLE001 - the bib is best effort; the document is ingested
            logger.warning(
                "bib step of %s/%s failed: %s: %s", job.kb_id, job.raw_name, type(exc).__name__, exc
            )


def safe_raw_name(name: str) -> str:
    """A relative POSIX path inside ``raw/``; traversal and absolute paths are refused."""
    text = str(name or "").replace("\\", "/").strip()
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts) or text.startswith("/"):
        raise ValueError(f"invalid raw name: {name!r}")
    return "/".join(parts)


def place_raw_file(src: Path, dst: Path) -> str:
    """Hardlink ``src`` to the new file ``dst`` (``"hardlink"``); copy on any link error (``"copy"``).

    ``dst`` must not exist (``FileExistsError``); an existing raw file is never written.
    """
    src, dst = Path(src), Path(dst)
    if os.path.lexists(dst):
        raise FileExistsError(f"raw file already exists: {dst.name}")
    _make_parents(dst)
    _reclaim_temps(dst)
    try:
        os.link(src, dst)  # link(2) never replaces an existing name
        return "hardlink"
    except FileExistsError:
        raise
    except OSError:
        # EXDEV (another file system) is the expected case; any other link error copies too.
        pass
    # Copy to a temp name in the same directory, fsync, then give it the final name.  A crash
    # leaves only a ``.ocr-tmp`` file, which this function reclaims next time (it is ours).
    name_key = hashlib.sha256(os.fsencode(dst.name)).hexdigest()[:16]
    tmp = dst.with_name(f".ocr-{name_key}.{os.getpid()}.{uuid.uuid4().hex[:8]}{TEMP_SUFFIX}")
    try:
        shutil.copy2(src, tmp)
        with open(tmp, "rb") as handle:
            os.fsync(handle.fileno())
        if os.path.lexists(dst):
            raise FileExistsError(f"raw file already exists: {dst.name}")
        try:
            os.link(tmp, dst)  # never replaces an existing name
        except FileExistsError:
            raise
        except OSError:
            if os.path.lexists(dst):
                raise FileExistsError(f"raw file already exists: {dst.name}") from None
            os.rename(tmp, dst)  # no hard links on this file system; dst was checked just now
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    _fsync_dir(dst.parent)
    return "copy"


TEMP_SUFFIX = ".ocr-tmp"


def _make_parents(dst: Path) -> None:
    """Create the missing directories of ``dst`` one level at a time (``parents=False``), but
    never a knowledge-base directory: a missing parent of a ``raw`` directory means the KB was
    deleted, and placing a file must not recreate it."""
    missing: list[Path] = []
    parent = dst.parent
    while not parent.exists():
        missing.append(parent)
        if parent.parent == parent:
            break
        parent = parent.parent
    raw_dirs = [p for p in (dst.parent, *dst.parent.parents) if p.name == "raw"]
    for directory in missing:
        if any(directory in raw.parents for raw in raw_dirs):
            raise JobCancelled(f"knowledge base directory {directory.name} is gone; not recreated")
    for directory in reversed(missing):
        directory.mkdir(exist_ok=True)


def _reclaim_temps(dst: Path) -> None:
    """Remove this pipeline's leftover copy temps for exactly ``dst``:
    hash-keyed temps and legacy ``.<name>.<pid>.<8 hex>.ocr-tmp`` files."""
    import re

    name_key = hashlib.sha256(os.fsencode(dst.name)).hexdigest()[:16]
    patterns = (
        re.compile(r"\.ocr-" + name_key + r"\.[0-9]+\.[0-9a-f]{8}" + re.escape(TEMP_SUFFIX)),
        re.compile(r"\." + re.escape(dst.name) + r"\.[0-9]+\.[0-9a-f]{8}" + re.escape(TEMP_SUFFIX)),
    )
    try:
        for leftover in dst.parent.iterdir():
            if any(pattern.fullmatch(leftover.name) for pattern in patterns):
                leftover.unlink(missing_ok=True)
    except OSError:
        pass


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _read_doc_meta(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_doc_meta(job: IngestJob) -> None:
    """Merge the document-id entry in ``kb_dir/doc_meta.json`` under ``doc_meta_lock``.

    A new entry gets ``{tags, source_kind, discipline, upload_refs}``.  An existing entry (a
    duplicate upload, a re-index) is merged: its keys (``tags``, ``discipline``, ``bib``, ...)
    are kept and only the refs are added.  A replacement carries the replaced document's entry
    over (its refs too) and removes the old key, but of the old ``bib`` only the user-set fields.
    ``ocr_gap_pages`` follows the current gaps.  The measured page facts and their digest follow
    ``DocMetaPageCount.apply`` (see the invariants in ``doc_meta_page_count``).
    """
    if not job.raw_path.is_file():
        raise ValueError(
            f"{job.raw_name} is not in {job.kb_id}/raw; doc_meta is written only after the document"
        )
    from deeptutor.knowledge.document_registry import (
        document_id_for_path,
        register_library_document,
    )
    from deeptutor.services.rag.book_meta_publish import doc_meta_lock
    from deeptutor.services.rag.doc_meta_page_count import DocMetaPageCount

    # The PDF inspection is slow file work; measure before taking the
    # directory-wide lock so other KBs' writers are not held behind it.
    facts = DocMetaPageCount.pdf_facts(job.raw_path)

    path = job.kb_dir / DOC_META_FILENAME
    _, document_id = register_library_document(job.kb_dir / "metadata.json", job.raw_name)
    old_document_id = (
        document_id_for_path(job.kb_dir / "metadata.json", safe_raw_name(job.replaces))
        if job.replaces and safe_raw_name(job.replaces) != job.raw_name
        else None
    )
    with doc_meta_lock(job.kb_base):
        meta = _read_doc_meta(path)
        current = meta.get(document_id) if isinstance(meta.get(document_id), dict) else None
        old_key = old_document_id
        replaced = None
        if old_key and old_key != document_id and isinstance(meta.get(old_key), dict):
            replaced = meta[old_key]
        entry = dict(current or {})
        for key, value in (replaced or {}).items():  # the replaced doc fills what the entry lacks
            if key in ("bib", "sha256") or key in _REFS_KEYS:
                # The bib follows the reduction path below; a digest names
                # the file that was measured, never the replaced file.
                continue
            if key not in entry or entry[key] in (None, "", [], {}):
                entry[key] = value
        entry.setdefault("tags", list(job.tags))
        entry.setdefault("source_kind", job.source_kind)
        if not entry.get("discipline"):
            entry["discipline"] = job.discipline  # A retry also fills a label that was left empty
        if job.fine_discipline and not entry.get("fine_discipline"):
            entry["fine_discipline"] = job.fine_discipline
        refs = merge_refs(
            UploadRefs.read(current, where=f"doc_meta[{job.raw_name!r}]"),
            UploadRefs.read(replaced, where=f"doc_meta[{old_key!r}]"),
        )
        UploadRefs.write(entry, merge_refs(refs, list(job.upload_refs)))
        if job.replaces and job.translation_tag is not None:
            # The translation decision owns the tag on a replacement (the carried-over tags may hold a stale one)
            from .translations import TRANSLATION_TAG

            tags = [t for t in (entry.get("tags") or []) if t != TRANSLATION_TAG]
            entry["tags"] = [*tags, TRANSLATION_TAG] if job.translation_tag else tags
        if job.has_gaps:
            entry["ocr_gap_pages"] = sorted(int(p) for p in job.gap_pages)
        else:
            entry.pop("ocr_gap_pages", None)
        own = isinstance(current, dict) and DocMetaPageCount.source_digest_of(current) == job.sha256
        if job.replaces and not own:
            # The carried bib describes the replaced file (doc_meta_page_count
            # I4): only its user-set fields survive. Its title, authors,
            # ``status`` and measurements go now, not in the bib step, so a bib
            # step that fails, is disabled or never runs cannot leave them on
            # the new file. The entry then describes this file alone. (An
            # entry already recorded for this very content keeps its bib.)
            entry.pop("sha256", None)
            old_bib = entry.get("bib")
            if old_bib is None and replaced is not None:
                old_bib = replaced.get("bib")
            kept = DocMetaPageCount.retained_on_new_source(old_bib)
            if kept:
                entry["bib"] = kept
            else:
                entry.pop("bib", None)
            entry["sha256"] = job.sha256
        # The catalogue reads this when the OCR work entry is absent.
        # Record the length at the entry's first write as well, so a
        # disabled or failed bib step cannot leave a new book without one.
        DocMetaPageCount.apply(
            entry,
            facts.page_count,
            text_layer=facts.has_text_layer,
            source_digest=job.sha256,
        )
        meta[document_id] = entry
        if old_key and old_key != document_id:
            meta.pop(old_key, None)
        atomic_write_json(path, meta, indent=2)
