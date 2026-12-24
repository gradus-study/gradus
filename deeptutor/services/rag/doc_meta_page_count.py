# MIT-licensed project file (not derived from DeepTutor sources).
"""Measured page facts and their source digest in ``doc_meta.json``: the one lifecycle rule.

A ``doc_meta`` entry may hold two *measured facts* about its raw file inside
``bib``: ``page_count`` (the catalogue's length when no OCR work entry exists)
and ``has_text_layer`` (``true``/``false``, absent when
unknown and always absent for non-PDF formats). They come from one cheap,
OCR-free inspection (:meth:`DocMetaPageCount.pdf_facts`), from the index's
``source_pages.json``, or from a parse cache. Every writer — ingest
(``write_doc_meta``), the stock add path (``DocumentAdder``), ``build_kbs``,
the bib step, ``publish`` and the page-count backfill — goes through
:meth:`DocMetaPageCount.apply` (directly or via ``seed``/``write_missing``) or
keeps the facts with :meth:`DocMetaPageCount.carry_measurements`.

Invariants. I1-I6 each have an end-to-end test in
``tests/services/kb_catalog/test_doc_meta_invariants.py``; I7 and I8 are
covered in ``test_page_count_backfill.py`` (one write per KB, no sidecars,
the lock), ``tests/scripts/migrate/test_build_kbs.py`` (measuring before the
lock) and ``tests/services/ocr_incremental/test_replacement_doc_meta.py`` (transient
replacement copies):

I1  Facts carry their digest. The entry's top-level ``sha256`` names the file
    version the measured facts describe. Whoever records a measurement records
    the digest of the file it measured, beside ``bib`` so that no bib rebuild
    (bib step, ``publish``, replacement) can drop it. A legacy non-pending
    ``bib.sha256`` is moved out on the next write; a pending bib's own
    ``sha256`` is retry state and stays.
I2  A digest change replaces every fact. When the writer knows the current
    digest and the entry records another one, both facts are replaced by the
    new measurement; one the new measurement could not provide becomes absent
    (unknown -> absent, never the old file's value), and the digest becomes the
    current one. An entry without a digest (written before digests existed)
    keeps its facts only when the fresh measurement agrees and is otherwise
    treated the same way.
I3  The same digest only fills. With the same digest, or without a current
    digest, a fact is only written where it is absent or invalid; a stored
    valid fact is never overwritten.
I4  Bibliographic fields follow the file. A replacement (``write_doc_meta``
    with ``job.replaces``) and every proven digest change leave only the
    user-set fields of the old bib (``sources`` value ``user``, plus the
    ``display_label`` of a user title) — never the old file's title, authors,
    ``status`` or retry state — whether the bib step later runs, fails, is
    disabled or is not configured. A bib left with user-set fields is the
    user's record and is kept like any finished bib; a
    measurement-only one is *unfinished*
    (:meth:`DocMetaPageCount.is_unfinished`) and the bib step generates it.
I5  Publishing never crosses versions. ``publish`` skips a merged record whose
    ``sha256`` differs from the digest the entry records, never invents a
    digest, and keeps the measured facts a rebuilt bib does not hold.
I6  A dry run writes nothing (backfill and ``publish``): no ``doc_meta``, no
    backup, no lock file, no index side files.
I7  The backfill writes ``doc_meta`` at most once per KB (one lock, one backup,
    one atomic replace), reads indexes ``immutable`` and never builds catalog
    caches or creates ``-wal``/``-shm`` files. Its digest is the recorded one
    (index parse record, then ``file_hashes``); it hashes a raw file only when
    those two recorded digests conflict.
I8  Every write holds ``doc_meta_lock``, replaces the file atomically and keeps
    every other field and entry. PDFs are measured before the lock is taken.
    Transient replacement copies (dot-prefixed ``raw/`` segments) never get an
    entry.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Any

from .book_meta_publish import doc_meta_lock

DOC_META_NAME = "doc_meta.json"
BACKUP_PREFIX = "doc_meta.json.bak-page-count-"
SOURCE_PAGES_NAME = "source_pages.json"
TEXT_LAYER_SAMPLE_PAGES = 5
TEXT_LAYER_SCAN_BYTES_PER_PAGE = 16 * 1024
#: A scanned page is one page-sized image; a figure inset covers much less.
TEXT_LAYER_SCAN_IMAGE_COVERAGE = 0.8


@dataclass(frozen=True, slots=True)
class PdfFacts:
    """What one cheap, OCR-free inspection of a PDF can tell the catalogue."""

    page_count: int | None = None
    has_text_layer: bool | None = None


@dataclass(frozen=True, slots=True)
class PageCountWriteResult:
    """What one locked write changed."""

    written: int = 0
    already: int = 0
    missing: int = 0
    created: int = 0
    backup: Path | None = None
    text_layer_written: int = 0
    digest_recorded: int = 0
    bib_reset: int = 0


@dataclass(frozen=True, slots=True)
class FactsUpdate:
    """What :meth:`DocMetaPageCount.apply` changed on one entry."""

    page_count: bool = False
    text_layer: bool = False
    digest: bool = False
    bib_reset: bool = False
    #: The stored facts were proven (or found) to describe another version and
    #: were replaced by this measurement.
    replaced: bool = False

    @property
    def changed(self) -> bool:
        return self.page_count or self.text_layer or self.digest or self.bib_reset


class IndexPageCounts:
    """Per-document page counts recorded by a ready index's ``source_pages.json``.

    The same rule as :meth:`TreeCatalogBuilder.document_page_count`: one entry
    per physical page, each carrying the owning document's ``page_count``, so
    the largest matching value is the document's real length even when trailing
    pages hold no searchable chunk.
    """

    def __init__(
        self,
        by_key_digest: Mapping[tuple[str, str], int] | None = None,
        by_key: Mapping[str, int] | None = None,
    ) -> None:
        self._by_key_digest = dict(by_key_digest or {})
        self._by_key = dict(by_key or {})

    @classmethod
    def of(cls, storage_dir: str | Path | None) -> "IndexPageCounts":
        if storage_dir is None:
            return cls()
        try:
            payload = json.loads(
                (Path(storage_dir) / SOURCE_PAGES_NAME).read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return cls()
        pages = payload.get("pages") if isinstance(payload, dict) else None
        if not isinstance(pages, list):
            return cls()
        by_key_digest: dict[tuple[str, str], int] = {}
        by_key: dict[str, int] = {}
        for page in pages:
            if not isinstance(page, dict):
                continue
            key = page.get("document_key")
            count = page.get("page_count")
            if not isinstance(key, str) or not key:
                continue
            if type(count) is not int or count <= 0:
                continue
            by_key[key] = max(by_key.get(key, 0), count)
            digest = page.get("source_digest")
            if isinstance(digest, str) and digest:
                pair = (key, digest)
                by_key_digest[pair] = max(by_key_digest.get(pair, 0), count)
        return cls(by_key_digest, by_key)

    def for_document(self, document_key: str, source_digest: str = "") -> int | None:
        """The recorded count, matching the digest when one is known.

        Only a digest-matching entry proves a count for the current file. A
        digest mismatch means the recorded entry belongs to a different
        version; a missing current digest means no recorded entry can be tied
        to this version either. Both yield ``None`` so the caller falls
        through to the next source instead of letting the ``by_key`` maximum
        of every version win.
        """
        if source_digest:
            return self._by_key_digest.get((document_key, source_digest))
        return None

    @property
    def has_source_pages(self) -> bool:
        """Whether the index published any ``source_pages.json`` lengths at all."""
        return bool(self._by_key_digest or self._by_key)

    def as_dict(self) -> dict[str, int]:
        return dict(self._by_key)


class DocMetaPageCount:
    """Read and write the page-count field without disturbing the rest of ``doc_meta``."""

    #: The only bib fields a measurement record may hold: the measured facts
    #: (and, in records written before the digest moved beside ``bib``, the
    #: source digest). A bib made of just these (and no ``status``) was written
    #: by the ingest seed or the backfill before any bibliographic stage ran:
    #: it is not a finished bib.
    MEASUREMENT_FIELDS: frozenset[str] = frozenset({"page_count", "has_text_layer", "sha256"})

    @staticmethod
    def positive(value: Any) -> int | None:
        """A positive integer, rejecting booleans and every other type."""
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value if value > 0 else None

    @classmethod
    def page_count_of(cls, entry: Any) -> int | None:
        bib = entry.get("bib") if isinstance(entry, dict) else None
        return cls.positive(bib.get("page_count")) if isinstance(bib, dict) else None

    @classmethod
    def text_layer_of(cls, entry: Any) -> bool | None:
        """The recorded text-layer flag, or ``None`` when absent/invalid."""
        bib = entry.get("bib") if isinstance(entry, dict) else None
        value = bib.get("has_text_layer") if isinstance(bib, dict) else None
        return value if isinstance(value, bool) else None

    @classmethod
    def source_digest_of(cls, entry: Any) -> str:
        """The source digest a ``doc_meta`` entry records, or ``""`` when it records none.

        The digest lives beside ``bib`` on the entry, where a bib rebuild cannot
        drop it. A bib written by an older version may still carry it inside
        ``bib``; that legacy location is read as a fallback. Only a non-empty
        string counts.
        """
        if not isinstance(entry, dict):
            return ""
        for holder in (entry, entry.get("bib")):
            if isinstance(holder, dict):
                value = holder.get("sha256")
                if isinstance(value, str) and value:
                    return value
        return ""

    @classmethod
    def digest_changed(cls, entry: Any, source_digest: str | None) -> bool:
        """Whether *entry* records a different version than *source_digest*.

        Both digests must be known to prove a difference. A caller without the
        current digest, or an entry that records none, keeps the fill-missing
        rule instead of replacing a value on a guess.
        """
        if not source_digest:
            return False
        stored = cls.source_digest_of(entry)
        return bool(stored) and stored != source_digest

    @classmethod
    def is_measurement_only(cls, bib: Any) -> bool:
        """Whether *bib* records measurements and nothing bibliographic.

        Such a record has no ``status`` and holds only :attr:`MEASUREMENT_FIELDS`.
        """
        return (
            isinstance(bib, dict)
            and bool(bib)
            and "status" not in bib
            and set(bib) <= cls.MEASUREMENT_FIELDS
        )

    @classmethod
    def retained_on_new_source(cls, bib: Any) -> dict[str, Any]:
        """What of *bib* may stay on an entry whose file was replaced.

        Only the fields a user set (``sources`` value ``user``) survive, with
        the ``display_label`` of a user-set title; the old file's generated
        fields, its ``status`` and retry state, and its measured facts do not.
        """
        if not isinstance(bib, dict):
            return {}
        sources = bib.get("sources")
        if not isinstance(sources, dict):
            return {}
        user = {
            key: bib[key]
            for key, source in sources.items()
            if source == "user" and key in bib and key not in cls.MEASUREMENT_FIELDS
        }
        keep: dict[str, Any] = dict(user)
        if "title" in user and bib.get("display_label"):
            keep["display_label"] = bib["display_label"]
        if user:
            keep["sources"] = {key: "user" for key in user}
        return keep

    @classmethod
    def is_unfinished(cls, bib: Any) -> bool:
        """Whether *bib* still has to be generated by the bib step.

        A measurement-only bib was written by the ingest seed, the backfill or
        a replacement before any bib stage ran. A bib holding user-set fields
        is the user's own record and counts as finished.
        """
        return cls.is_measurement_only(bib)

    @classmethod
    def migrate_digest(cls, entry: dict[str, Any]) -> bool:
        """Move a legacy ``bib.sha256`` to the entry, beside ``bib``.

        Older measurement records kept the digest inside the bib, where a
        rebuild of the bibliographic record would drop it. A pending bib's
        digest is retry state, not a measurement record's, so it stays put.
        Returns whether *entry* changed.
        """
        bib = entry.get("bib")
        if not isinstance(bib, dict) or bib.get("status") == "pending":
            return False
        legacy = bib.pop("sha256", None)
        if not isinstance(legacy, str) or not legacy:
            return legacy is not None
        if not entry.get("sha256"):
            entry["sha256"] = legacy
        return True

    @classmethod
    def _supplied_matches(
        cls, bib: Mapping[str, Any], value: int | None, layer: bool | None
    ) -> bool:
        """Whether every measurement *bib* holds equals the one this call supplies.

        An absent field never contradicts, and neither does a field this call
        did not measure: an ingest path may know only the length while the
        text layer stays unknown. A supplied field still has to agree with the
        stored value before the stored facts can be tied to a digest.
        """
        stored_count = cls.positive(bib.get("page_count"))
        if value is not None and stored_count is not None and stored_count != value:
            return False
        stored_layer = bib.get("has_text_layer")
        if layer is not None and isinstance(stored_layer, bool) and stored_layer is not layer:
            return False
        return True

    @classmethod
    def carry_measurements(cls, bib: dict[str, Any], prior: Any) -> dict[str, Any]:
        """Fill *bib*'s missing measurement fields from *prior*, changing nothing else.

        Replacement and re-publish paths rebuild a whole bib; the measured
        length and text-layer flag must survive unless the new bib already
        holds a fresh value. The source digest is not copied: it describes the
        file the facts came from and stays beside ``bib`` on the entry.
        """
        if not isinstance(prior, dict):
            return bib
        if "page_count" not in bib:
            count = cls.positive(prior.get("page_count"))
            if count is not None:
                bib["page_count"] = count
        if "has_text_layer" not in bib:
            layer = prior.get("has_text_layer")
            if isinstance(layer, bool):
                bib["has_text_layer"] = layer
        return bib

    @staticmethod
    def _text_sample_positions(page_count: int) -> list[int]:
        """Up to five page indexes spread across the document, endpoints included."""
        sample = min(TEXT_LAYER_SAMPLE_PAGES, page_count)
        if sample <= 1:
            return [0]
        last = page_count - 1
        return sorted({round(index * last / (sample - 1)) for index in range(sample)})

    @classmethod
    def pdf_facts(cls, path: str | Path) -> PdfFacts:
        """Length and text-layer presence from one cheap, OCR-free PDF inspection.

        Up to :data:`TEXT_LAYER_SAMPLE_PAGES` pages spread across the document
        are asked for their embedded text. Any non-whitespace text means a text
        layer. "No text layer" needs positive scan evidence: every sampled page
        must be one page-sized image and the file must store at least
        :data:`TEXT_LAYER_SCAN_BYTES_PER_PAGE` per page. A sample of blank or
        figure-only pages in a big text PDF therefore stays unknown instead of
        being mislabelled and sent to OCR.
        A page whose text cannot be read still leaves the already measured
        length known; only the text-layer flag becomes unknown. Non-PDFs and
        unreadable files report both facts as unknown.
        """
        target = Path(path)
        if target.suffix.lower() != ".pdf" or not target.is_file():
            return PdfFacts()
        try:
            from deeptutor.utils import pdf_backend

            count = pdf_backend.page_count(target)
        except Exception:  # noqa: BLE001 - an unreadable PDF has no known facts
            return PdfFacts()
        if count <= 0:
            return PdfFacts()
        positions = cls._text_sample_positions(count)
        try:
            _, samples = pdf_backend.pdf_facts(target, positions)
            extracted = 0
            scan_like = True
            for text, coverage in samples:
                if text is None:
                    raise ValueError("PDF page text could not be read")
                if text.strip():
                    extracted += 1
                    scan_like = False
                else:
                    if (coverage or 0.0) < TEXT_LAYER_SCAN_IMAGE_COVERAGE:
                        scan_like = False
        except Exception:  # noqa: BLE001 - the length survives a text failure
            return PdfFacts(page_count=count)
        if extracted > 0:
            return PdfFacts(page_count=count, has_text_layer=True)
        if not scan_like:
            return PdfFacts(page_count=count)
        try:
            average_bytes = target.stat().st_size / count
        except OSError:
            average_bytes = 0
        layer = False if average_bytes >= TEXT_LAYER_SCAN_BYTES_PER_PAGE else None
        return PdfFacts(page_count=count, has_text_layer=layer)

    @classmethod
    def pdf_count(cls, path: str | Path) -> int | None:
        """The raw PDF's length through the shared PDF backend."""
        return cls.pdf_facts(path).page_count

    @classmethod
    def read(cls, kb_dir: str | Path) -> dict[str, Any]:
        """Parse a KB's ``doc_meta.json``; an absent file reads as empty, invalid JSON raises."""
        path = Path(kb_dir) / DOC_META_NAME
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError(f"{path} does not hold a JSON object")
        return data

    @staticmethod
    def _same(left: Any, right: Any) -> bool:
        """Equality that tells ``True`` from ``1`` (an invalid stored count)."""
        return type(left) is type(right) and left == right

    @classmethod
    def apply(
        cls,
        entry: dict[str, Any],
        count: Any,
        *,
        text_layer: bool | None = None,
        source_digest: str | None = None,
    ) -> FactsUpdate:
        """Apply one fresh measurement of *entry*'s file: the lifecycle rule (I1-I4).

        *count*/*text_layer* are what this writer measured (``None`` = unknown)
        and *source_digest* the digest of the file it measured (``None`` or
        ``""`` = unknown). A proven digest change, or a legacy entry whose
        facts contradict the measurement, replaces both facts (an unknown one
        goes absent) and records the digest; a proven change also reduces the
        bib to its user-set fields. Otherwise missing facts are filled and the
        digest is recorded once every stored fact agrees with the measurement.
        Nothing else on the entry changes. An empty bib is removed, and no bib
        is created for a measurement that holds nothing.
        """
        value = cls.positive(count)
        layer = text_layer if isinstance(text_layer, bool) else None
        supplied = value is not None or layer is not None
        moved = cls.migrate_digest(entry)
        recorded = cls.source_digest_of(entry)
        holder = entry.get("bib")
        bib: dict[str, Any] = holder if isinstance(holder, dict) else {}
        proven = bool(source_digest) and bool(recorded) and recorded != source_digest
        contradicted = (
            bool(source_digest)
            and not recorded
            and supplied
            and not cls._supplied_matches(bib, value, layer)
        )
        replaced = proven or contradicted
        others = {
            key: item for key, item in bib.items() if key not in ("page_count", "has_text_layer")
        }
        base = cls.retained_on_new_source(bib) if proven else others
        new_bib = dict(base)
        current = {
            "page_count": cls.positive(bib.get("page_count")),
            "has_text_layer": cls.text_layer_of(entry),
        }
        for field, fresh in (("page_count", value), ("has_text_layer", layer)):
            if replaced:
                if fresh is not None:
                    new_bib[field] = fresh
            elif current[field] is not None:
                new_bib[field] = bib[field]
            elif fresh is not None:
                new_bib[field] = fresh
            elif field in bib:
                new_bib[field] = bib[field]  # an invalid value nothing replaces stays as it was
        missing = object()
        page_changed = not cls._same(
            bib.get("page_count", missing), new_bib.get("page_count", missing)
        )
        layer_changed = not cls._same(
            bib.get("has_text_layer", missing), new_bib.get("has_text_layer", missing)
        )
        bib_reset = proven and base != others
        if page_changed or layer_changed or bib_reset:
            if new_bib:
                entry["bib"] = new_bib
            else:
                entry.pop("bib", None)
        digest = moved
        if source_digest and (replaced or (supplied and cls._supplied_matches(bib, value, layer))):
            digest = cls._store_digest(entry, source_digest) or digest
        return FactsUpdate(
            page_count=page_changed,
            text_layer=layer_changed,
            digest=digest,
            bib_reset=bib_reset,
            replaced=replaced,
        )

    @classmethod
    def seed_entry(
        cls,
        entry: dict[str, Any],
        count: Any,
        *,
        text_layer: bool | None = None,
        source_digest: str | None = None,
    ) -> bool:
        """:meth:`apply` for an in-memory entry; returns whether it changed."""
        return cls.apply(entry, count, text_layer=text_layer, source_digest=source_digest).changed

    @classmethod
    def seed(
        cls,
        meta: Mapping[str, Any],
        counts: Mapping[str, int],
        *,
        text_layers: Mapping[str, bool | None] | None = None,
        digests: Mapping[str, str] | None = None,
    ) -> int:
        """Apply measurements to entries that already exist in *meta*; returns the number changed.

        *digests* names each document's current source digest, so the facts
        (and bibliographic fields) left by another version of the same path
        are replaced rather than kept.
        """
        changed = 0
        layers = text_layers or {}
        sources = digests or {}
        for key in dict.fromkeys([*counts, *layers, *sources]):
            entry = meta.get(key)
            if not isinstance(entry, dict):
                continue
            if cls.seed_entry(
                entry,
                counts.get(key),
                text_layer=layers.get(key),
                source_digest=sources.get(key),
            ):
                changed += 1
        return changed

    @classmethod
    def record(
        cls,
        kb_dir: str | Path,
        document_key: str,
        count: Any,
        *,
        create_missing: bool = True,
        text_layer: bool | None = None,
        source_digest: str | None = None,
    ) -> PageCountWriteResult:
        return cls.write_missing(
            kb_dir,
            {document_key: count},
            create_missing=create_missing,
            text_layers=({document_key: text_layer} if isinstance(text_layer, bool) else None),
            digests={document_key: source_digest} if source_digest else None,
        )

    @classmethod
    def write_missing(
        cls,
        kb_dir: str | Path,
        counts: Mapping[str, Any],
        *,
        create_missing: bool = False,
        backup: bool = False,
        text_layers: Mapping[str, bool | None] | None = None,
        digests: Mapping[str, str] | None = None,
    ) -> PageCountWriteResult:
        """:meth:`apply` every measurement under ``doc_meta_lock`` in one atomic write.

        ``create_missing`` adds an entry holding only the measured facts for a
        raw document that has no ``doc_meta`` entry yet; the one-off backfill
        and the stock add path need that for the catalogue. ``text_layers`` and
        ``digests`` go into the same lock and atomic write, and therefore the
        same one backup (``backup``, only when something changes). Counts:
        ``written`` page counts set, cleared or re-confirmed under a new
        digest; ``already`` supplied counts that a valid stored one kept;
        ``missing`` supplied counts that were invalid or had no entry.
        """
        kb_dir = Path(kb_dir)
        path = kb_dir / DOC_META_NAME
        if not kb_dir.is_dir():
            return PageCountWriteResult(missing=len(counts))
        sources = digests or {}
        layers = text_layers or {}
        with doc_meta_lock(kb_dir.parent):
            data = cls.read(kb_dir)
            written = already = missing = created = 0
            text_layer_written = digest_recorded = bib_reset = 0
            dirty = False
            for key in dict.fromkeys([*counts, *layers, *sources]):
                value = cls.positive(counts.get(key))
                raw_layer = layers.get(key)
                layer = raw_layer if isinstance(raw_layer, bool) else None
                if key in counts and value is None:
                    missing += 1
                entry = data.get(key)
                if not isinstance(entry, dict):
                    if not create_missing or (value is None and layer is None):
                        if value is not None:
                            missing += 1
                        continue
                    entry = {}
                    data[key] = entry
                    created += 1
                    dirty = True
                before = cls.page_count_of(entry)
                update = cls.apply(entry, value, text_layer=layer, source_digest=sources.get(key))
                if update.page_count or (update.replaced and value is not None):
                    written += 1
                elif value is not None and before is not None:
                    already += 1
                text_layer_written += int(update.text_layer)
                digest_recorded += int(update.digest)
                bib_reset += int(update.bib_reset)
                dirty = dirty or update.changed
            backup_path: Path | None = None
            if dirty:
                if backup:
                    backup_path = cls._backup(path)
                cls._atomic_write(path, data)
        return PageCountWriteResult(
            written=written,
            already=already,
            missing=missing,
            created=created,
            backup=backup_path,
            text_layer_written=text_layer_written,
            digest_recorded=digest_recorded,
            bib_reset=bib_reset,
        )

    @classmethod
    def _store_digest(cls, entry: dict[str, Any], source_digest: str | None) -> bool:
        """Record the digest a measurement describes beside ``bib``.

        The next writer can then tell whether the stored facts still belong to
        the file at that path. A legacy ``bib.sha256`` is moved out first, so a
        later bib rebuild does not drop it. Nothing is written without a
        current digest.
        """
        if not source_digest:
            return False
        changed = cls.migrate_digest(entry)
        if entry.get("sha256") == source_digest:
            return changed
        entry["sha256"] = source_digest
        return True

    @classmethod
    def _backup(cls, path: Path) -> Path | None:
        """Timestamped copy beside *path*, never overwriting an earlier backup.

        A KB whose ``doc_meta.json`` does not exist yet has nothing to copy, so
        the first write creates the file without a backup.
        """
        if not path.is_file():
            return None
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        candidate = path.with_name(f"{BACKUP_PREFIX}{stamp}")
        suffix = 1
        while candidate.exists():
            candidate = path.with_name(f"{BACKUP_PREFIX}{stamp}-{suffix}")
            suffix += 1
        fd, temporary = tempfile.mkstemp(prefix=".doc_meta.bak.", dir=str(path.parent))
        os.close(fd)
        try:
            shutil.copyfile(path, temporary)
            shutil.copymode(path, temporary)
            os.replace(temporary, candidate)
            cls._fsync_dir(path.parent)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        return candidate

    @classmethod
    def _atomic_write(cls, path: Path, data: Mapping[str, Any]) -> None:
        """Same layout as the publishers: sorted keys, two spaces, trailing newline."""
        mode = stat.S_IMODE(os.stat(path).st_mode) if path.exists() else 0o644
        text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        fd, temporary = tempfile.mkstemp(prefix=".doc_meta.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, mode)
            os.replace(temporary, path)
            cls._fsync_dir(path.parent)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    @staticmethod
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


__all__ = [
    "BACKUP_PREFIX",
    "DOC_META_NAME",
    "DocMetaPageCount",
    "FactsUpdate",
    "IndexPageCounts",
    "PageCountWriteResult",
    "PdfFacts",
    "TEXT_LAYER_SAMPLE_PAGES",
    "TEXT_LAYER_SCAN_BYTES_PER_PAGE",
]
