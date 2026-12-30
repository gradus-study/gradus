# MIT-licensed project file (not derived from DeepTutor sources).
"""One-off backfill of ``bib.page_count`` and ``bib.has_text_layer`` for local books.

A library bulk-built before the ingest paths published ``bib.page_count`` has
no length in the catalogue even though every document was parsed. This service
finds the length from the strongest available record:

1. the parse cache artifact the index used (``OcrAdapterRegistry.find_cached``,
   or the parsing cache manifest beside it);
2. the index's recorded per-page ``page_count`` (the same rule as
   :meth:`TreeCatalogBuilder.document_page_count`), then the last indexed page
   plus one when an old index has no ``source_pages.json``;
3. the raw PDF itself through the shared PDF backend.

The higher-priority value wins. A difference larger than one page between
sources is reported. The write is delegated to :class:`DocMetaPageCount`, so it
takes ``doc_meta_lock``, backs the file up once, is atomic, and never changes
another field. ``dry_run`` computes the whole report and writes nothing.

The same pass records whether each PDF carries a text layer as
``bib.has_text_layer``. Non-PDF documents keep that key absent. Every written
measurement also carries the source digest it describes, so a later
document replacement can replace both facts when the file content changes. The
lifecycle rules (dry run, one write per KB, read-only index access, digest
handling) are the invariants in :mod:`deeptutor.services.rag.doc_meta_page_count`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from deeptutor.knowledge.document_registry import document_registry
from deeptutor.knowledge.manifest import iter_kb_documents
from deeptutor.services.rag.doc_meta_page_count import (
    DocMetaPageCount,
    IndexPageCounts,
    PageCountWriteResult,
)

SOURCE_PARSE_CACHE = "parse_cache"
SOURCE_INDEX = "index"
SOURCE_PDF = "pdf"
SOURCE_ORDER: tuple[str, ...] = (SOURCE_PARSE_CACHE, SOURCE_INDEX, SOURCE_PDF)


@dataclass(frozen=True, slots=True)
class PageCountCandidates:
    """Positive page counts measured for one document, by source."""

    parse_cache: int | None = None
    index: int | None = None
    pdf: int | None = None

    def values(self) -> dict[str, int]:
        return {
            name: value
            for name, value in (
                (SOURCE_PARSE_CACHE, self.parse_cache),
                (SOURCE_INDEX, self.index),
                (SOURCE_PDF, self.pdf),
            )
            if DocMetaPageCount.positive(value) is not None
        }

    def chosen(self) -> tuple[str, int] | None:
        for name in SOURCE_ORDER:
            value = DocMetaPageCount.positive(getattr(self, name))
            if value is not None:
                return name, value
        return None

    def disagreement(self) -> dict[str, Any] | None:
        values = self.values()
        if len(values) < 2:
            return None
        if max(values.values()) - min(values.values()) <= 1:
            return None
        return values


@dataclass(frozen=True, slots=True)
class BackfillDocument:
    """One raw document and what each source could prove about its length."""

    document_key: str
    previous: int | None
    candidates: PageCountCandidates
    source_digest: str = ""
    recorded_text_layer: bool | None = None
    measured_text_layer: bool | None = None

    @property
    def chosen(self) -> tuple[str, int] | None:
        return None if self.previous is not None else self.candidates.chosen()

    @property
    def pending(self) -> bool:
        return self.previous is None

    @property
    def text_layer_update(self) -> bool | None:
        """The text-layer value this run should write, or ``None`` when nothing changes."""
        if self.recorded_text_layer is not None:
            return None
        return self.measured_text_layer


@dataclass
class PageCountBackfillReport:
    """The complete, serialisable outcome of one KB's backfill."""

    kb_name: str
    kb_dir: Path
    dry_run: bool
    documents: list[BackfillDocument] = field(default_factory=list)
    writer: PageCountWriteResult | None = None

    @property
    def total(self) -> int:
        return len(self.documents)

    @property
    def already(self) -> int:
        return sum(1 for item in self.documents if item.previous is not None)

    @property
    def pending(self) -> list[BackfillDocument]:
        return [item for item in self.documents if item.pending]

    @property
    def fillable(self) -> list[BackfillDocument]:
        return [item for item in self.pending if item.chosen is not None]

    @property
    def missing(self) -> list[str]:
        return [item.document_key for item in self.pending if item.chosen is None]

    @property
    def written(self) -> int:
        return self.writer.written if self.writer is not None else 0

    @property
    def would_write(self) -> int:
        return len(self.fillable) if self.dry_run else self.written

    @property
    def text_layer_pending(self) -> int:
        return sum(1 for item in self.documents if item.text_layer_update is not None)

    @property
    def text_layer_written(self) -> int:
        return self.writer.text_layer_written if self.writer is not None else 0

    @property
    def backup(self) -> Path | None:
        return self.writer.backup if self.writer is not None else None

    @property
    def available_counts(self) -> dict[str, int]:
        """How many pending documents each source could measure."""
        counts = {name: 0 for name in SOURCE_ORDER}
        for item in self.pending:
            for name in item.candidates.values():
                counts[name] += 1
        return counts

    @property
    def source_counts(self) -> dict[str, int]:
        """Which source supplied the value the backfill used."""
        counts = {name: 0 for name in SOURCE_ORDER}
        for item in self.fillable:
            chosen = item.chosen
            if chosen is not None:
                counts[chosen[0]] += 1
        return counts

    @property
    def disagreements(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in self.pending:
            values = item.candidates.disagreement()
            if values is None:
                continue
            chosen = item.candidates.chosen()
            rows.append(
                {
                    "document_key": item.document_key,
                    "values": values,
                    "chosen_source": chosen[0] if chosen else None,
                    "chosen_count": chosen[1] if chosen else None,
                    "spread": max(values.values()) - min(values.values()),
                }
            )
        return rows

    def as_dict(self) -> dict[str, Any]:
        return {
            "kb_name": self.kb_name,
            "kb_dir": str(self.kb_dir),
            "dry_run": self.dry_run,
            "total": self.total,
            "already": self.already,
            "pending": len(self.pending),
            "written": self.written,
            "would_write": self.would_write,
            "text_layer_pending": self.text_layer_pending,
            "text_layer_written": self.text_layer_written,
            "created_entries": self.writer.created if self.writer is not None else 0,
            # Entries whose file changed since its bib was generated keep only
            # the user-set bib fields (doc_meta_page_count I4).
            "bib_reset": self.writer.bib_reset if self.writer is not None else 0,
            "backup": str(self.backup) if self.backup is not None else None,
            "available_counts": self.available_counts,
            "source_counts": self.source_counts,
            "missing": self.missing,
            "disagreements": self.disagreements,
        }


class PageCountBackfill:
    """Resolve and publish ``bib.page_count`` for one local knowledge base."""

    @classmethod
    def default_cache_root(cls, kb_dir: str | Path) -> Path:
        """``<workspace>/parse_cache``, beside the ``knowledge_bases`` directory.

        Production keeps ``knowledge_bases`` and ``parse_cache`` as siblings
        under the workspace root; a KB directory is one level below the former.
        """
        return Path(kb_dir).parent.parent / "parse_cache"

    @classmethod
    def run(
        cls,
        kb_dir: str | Path,
        *,
        cache_root: str | Path | None = None,
        dry_run: bool = False,
    ) -> PageCountBackfillReport:
        kb_dir = Path(kb_dir)
        raw_dir = kb_dir / "raw"
        report = PageCountBackfillReport(kb_name=kb_dir.name, kb_dir=kb_dir, dry_run=dry_run)
        meta = DocMetaPageCount.read(kb_dir)
        storage_dir, signatures = cls._index_signatures(kb_dir, immutable=True)
        index_counts = IndexPageCounts.of(kb_dir)
        recorded_hashes = cls._recorded_hashes(kb_dir)
        cache = Path(cache_root) if cache_root is not None else cls.default_cache_root(kb_dir)
        resource = SimpleNamespace(name=kb_dir.name, base_dir=kb_dir)

        for raw_path in iter_kb_documents(raw_dir):
            key = raw_path.relative_to(raw_dir).as_posix()
            from deeptutor.knowledge.document_registry import document_id_for_path

            document_id = document_id_for_path(kb_dir / "metadata.json", key)
            entry = meta.get(document_id)
            previous = DocMetaPageCount.page_count_of(entry)
            recorded_layer = DocMetaPageCount.text_layer_of(entry)
            record = signatures.get(key) or {}
            digest = cls._settled_digest(
                raw_path,
                entry,
                str(record.get("source_digest") or recorded_hashes.get(key) or ""),
            )
            stale = DocMetaPageCount.digest_changed(entry, digest)
            if previous is not None and recorded_layer is not None and not stale:
                report.documents.append(
                    BackfillDocument(
                        document_key=key,
                        previous=previous,
                        candidates=PageCountCandidates(),
                        source_digest=digest,
                        recorded_text_layer=recorded_layer,
                    )
                )
                continue
            if stale:
                # The stored facts describe another version of this path; both
                # must be measured again, so this document is treated as pending.
                previous = None
                recorded_layer = None
            engine = str(record.get("engine") or "") or None
            signature = str(record.get("parser_signature") or "") or None
            facts = DocMetaPageCount.pdf_facts(raw_path)
            candidates = (
                PageCountCandidates()
                if previous is not None
                else PageCountCandidates(
                    parse_cache=cls._parse_cache_count(cache, digest, engine, signature),
                    index=cls._index_count(index_counts, resource, key, digest),
                    pdf=facts.page_count,
                )
            )
            report.documents.append(
                BackfillDocument(
                    document_key=key,
                    previous=previous,
                    candidates=candidates,
                    source_digest=digest,
                    recorded_text_layer=recorded_layer,
                    measured_text_layer=facts.has_text_layer,
                )
            )

        if not dry_run:
            updates = {
                document_id_for_path(kb_dir / "metadata.json", item.document_key): item.chosen[1]
                for item in report.fillable
                if item.chosen is not None
            }
            text_layers = {
                document_id_for_path(
                    kb_dir / "metadata.json", item.document_key
                ): item.text_layer_update
                for item in report.documents
                if item.text_layer_update is not None
            }
            report.writer = DocMetaPageCount.write_missing(
                kb_dir,
                updates,
                create_missing=True,
                backup=True,
                text_layers=text_layers,
                digests={
                    document_id_for_path(
                        kb_dir / "metadata.json", item.document_key
                    ): item.source_digest
                    for item in report.documents
                    if item.source_digest
                },
            )
        return report

    # ------------------------------------------------------------------ sources

    @classmethod
    def _parse_cache_count(
        cls,
        cache_root: Path,
        source_digest: str,
        engine: str | None,
        parser_signature: str | None,
    ) -> int | None:
        """Length recorded by the cached parse artifact of the indexed source."""
        if not source_digest:
            return None
        from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry

        try:
            path = OcrAdapterRegistry.find_cached(
                cache_root, source_digest, engine, parser_signature
            )
        except OSError:
            path = None
        if path is not None:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = None
            if isinstance(payload, dict):
                count = DocMetaPageCount.positive(payload.get("page_count"))
                if count is not None:
                    return count
                pages = payload.get("pages")
                if isinstance(pages, list) and pages:
                    return len(pages)
        return cls._parsing_cache_manifest_count(cache_root, source_digest, parser_signature)

    @classmethod
    def _parsing_cache_manifest_count(
        cls, cache_root: Path, source_digest: str, parser_signature: str | None
    ) -> int | None:
        """The parser cache entry's own manifest, when no tm_blocks artifact exists."""
        if not parser_signature:
            return None
        from deeptutor.services.parsing.cache import MANIFEST_FILENAME, lookup

        entries: list[Path] = []
        for key in dict.fromkeys((source_digest[:16], source_digest)):
            try:
                entry = lookup(cache_root, key, parser_signature)
            except OSError:
                entry = None
            if entry is not None:
                entries.append(Path(entry))
        for entry in entries:
            try:
                manifest = json.loads((entry / MANIFEST_FILENAME).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(manifest, dict):
                continue
            recorded = manifest.get("page_count")
            if isinstance(recorded, int) and not isinstance(recorded, bool) and recorded > 0:
                return recorded
        return None

    @classmethod
    def _index_count(
        cls,
        index_counts: IndexPageCounts,
        resource: Any,
        document_key: str,
        source_digest: str,
    ) -> int | None:
        """The index's page count, else its last indexed page plus one.

        The backfill only ever reads the index, in either mode, so both probes
        use the immutable path and the last-page fallback reads the chunks
        directly instead of going through
        :meth:`TreeCatalogBuilder.document_sections`, whose ``build`` refreshes
        the on-disk tree catalog of an old index and can create WAL sidecars.
        The fallback only counts chunks of ``source_digest``: the parse record
        can name another version than the chunks hold, and without a matching
        chunk the last page describes the superseded book, so no index
        candidate is returned.
        """
        from deeptutor.knowledge.document_registry import document_id_for_path
        from deeptutor.services.rag.pipelines.library_search.book_catalog import (
            TreeCatalogBuilder,
        )

        try:
            stored_document_id = document_id_for_path(
                Path(resource.base_dir) / "metadata.json", document_key
            )
            count = index_counts.for_document(stored_document_id, source_digest)
            if count is not None:
                return count
            count = TreeCatalogBuilder.document_page_count(
                resource, stored_document_id, source_digest, immutable=True
            )
        except Exception:  # noqa: BLE001 - the next source still applies
            count = None
        if count is not None:
            return count
        if index_counts.has_source_pages:
            # The index did publish lengths, but none for this document/digest:
            # its catalog pages belong to another version too, so the
            # last-indexed-page fallback would only repeat the stale count.
            return None
        if not source_digest:
            # No current digest means no chunk can be proven to describe this
            # version of the book, so the last-page fallback is not evidence.
            return None
        try:
            stored_document_id = document_id_for_path(
                Path(resource.base_dir) / "metadata.json", document_key
            )
            return TreeCatalogBuilder.indexed_page_count(
                resource, stored_document_id, source_digest, immutable=True
            )
        except Exception:  # noqa: BLE001 - an unreadable index has no fallback
            return None

    # ------------------------------------------------------------------ helpers

    @classmethod
    def _settled_digest(cls, raw_path: Path, entry: Any, recorded: str) -> str:
        """The digest this run attributes to *raw_path*'s current bytes.

        The recorded digest (index parse record, then ``file_hashes``) is used
        as is, without reading the file. Only when the ``doc_meta`` entry
        records a different one — the case that replaces the stored facts and
        generated bib fields (``doc_meta_page_count`` I2, I4) — the two
        records conflict and the raw bytes decide: one of them is older than
        the file. Candidates keyed by a digest that is not the file's then
        simply find nothing.
        """
        stored = DocMetaPageCount.source_digest_of(entry)
        if not recorded or not stored or recorded == stored:
            return recorded
        from deeptutor.knowledge.staging import content_hash

        try:
            return content_hash(raw_path)
        except OSError:
            return ""

    @classmethod
    def _index_signatures(
        cls, kb_dir: Path, *, immutable: bool = False
    ) -> tuple[Path | None, dict[str, dict[str, str]]]:
        """The fixed parse-artifact directory and its document signatures."""
        try:
            from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
                read_parse_signatures,
            )
            from deeptutor.services.rag.source_pages import parse_artifacts_dir

            del immutable
            storage_dir = parse_artifacts_dir(kb_dir)
            records = read_parse_signatures(storage_dir)
        except Exception:  # noqa: BLE001 - sources b and c still work
            return None, {}
        if not records:
            return storage_dir, {}
        paths = {
            document_id: str(entry.get("path"))
            for document_id, entry in document_registry(kb_dir / "metadata.json").items()
            if isinstance(entry.get("path"), str)
        }
        unknown_ids = records.keys() - paths.keys()
        if unknown_ids:
            raise KeyError(f"Parse artefacts reference unknown documents: {sorted(unknown_ids)}")
        return storage_dir, {paths[document_id]: value for document_id, value in records.items()}

    @classmethod
    def _recorded_hashes(cls, kb_dir: Path) -> dict[str, str]:
        """``raw key -> sha256`` from records only, never hashing bytes."""
        from deeptutor.services.kb_catalog.books import RecordedHashes

        try:
            return RecordedHashes.of(kb_dir)
        except Exception:  # noqa: BLE001 - the PDF remains measurable
            return {}


__all__ = [
    "BackfillDocument",
    "PageCountBackfill",
    "PageCountBackfillReport",
    "PageCountCandidates",
    "SOURCE_INDEX",
    "SOURCE_ORDER",
    "SOURCE_PARSE_CACHE",
    "SOURCE_PDF",
]
