# MIT-licensed project file (not derived from DeepTutor sources).
"""Bibliographic record (``bib``) of an incrementally ingested document.

The ``book_meta`` modules extract candidates, look identifiers up, merge and publish; this
module only wires them into the incremental ingest.  No LLM, deterministic, free endpoints only.

- Ingest time (:func:`write_bib`, ``allow_network=False``; the ingest step never uses the
  network): candidates are extracted from the document's front/back pages (read from the KB's
  persistent ``raw/`` file) and OCR pages, the lookup cache is read-only, and the *offline* merge
  (CIP > PDF/OCR title > cleaned file name) is written to the KB's ``doc_meta.json`` at
  once.  The record is ``pending`` only while an Open Library / Crossref upgrade is outstanding
  (the identifier has neither a ``hit`` nor a ``miss`` in the cache); the document is then listed
  in the :class:`PendingBibIndex` together with its extracted candidates, so a retry never needs
  the PDF again.
- Retry (:func:`retry_pending`, called from the service's own timer task, about every 60 s): the
  only place that reaches the network.  Only the pending index is enumerated, at most
  ``max_per_round`` due entries (oldest ``next_attempt_at`` first) within a wall-time budget, and
  it stops between entries when asked to.  A failed round (network error, open breaker) costs one
  attempt and backs off (``BACKOFF_S``); after ``MAX_ATTEMPTS`` the offline record becomes final
  with the review reason ``lookup_unavailable``.  A breaker tripped by *other* entries of the same
  round (this entry made no request) reschedules without costing an attempt.
- Only ISBN-13 and DOI strings are ever sent, through the lookup clients (generic User-Agent, no
  e-mail, rate limit and circuit breaker).  Notes are never looked up.
- A final bib (no ``status``, or any status but ``pending``) is never touched, except for a
  replacement document, which keeps only its user-overridden fields.  A pending bib with user
  fields is completed with those fields unchanged.
- Labels follow the stock merge: user fields and an optional overrides file go through
  ``apply_overrides_checked`` and the new label is disambiguated against the KB's existing bibs.
- Nothing here raises into the ingest chain: the ingest step is wrapped by ``ingest_document``.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import fcntl
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Iterator

from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.services.rag import book_meta as bm
from deeptutor.services.rag.book_meta_lookup import (
    CACHED_STATUSES,
    BreakerOpen,
    LookupCache,
    canonical_isbn,
    resolve_doi,
    resolve_isbn_chain,
    valid_doi,
)
from deeptutor.services.rag.book_meta_merge import (
    ALL_KEYS,
    apply_overrides_checked,
    disambiguate_labels,
    merge_document,
    records_for,
)
from deeptutor.services.rag.book_meta_publish import build_bib, doc_meta_lock
from deeptutor.services.rag.doc_meta_page_count import DocMetaPageCount
from deeptutor.services.rag.doc_weights import kb_config_entry
from deeptutor.services.rag.upload_refs import UploadRefs

from .ingest import DOC_META_FILENAME, IngestJob, safe_raw_name
from .merge import atomic_write_json

logger = logging.getLogger(__name__)

STATUS_PENDING = "pending"
STATUS_FINAL = "final"
MAX_ATTEMPTS = 5
MAX_PER_ROUND = 20
BACKOFF_S = (60, 300, 1800, 7200, 43200)
INDEX_FILE = "bib_pending.json"
FRONT_PAGES = 25
BACK_PAGES = 8
ERR_NETWORK = "network_error"
ERR_BREAKER = "breaker_open"
REVIEW_UNAVAILABLE = "lookup_unavailable"
UPLOAD = "upload"  # the batch runner's generic source_kind
_GENERIC_KINDS = ("", UPLOAD)
_PENDING_KEYS = ("status", "attempts", "next_attempt_at", "last_error", "sha256", "review")
_ANY: Any = object()  # wildcard for PendingBibIndex.remove


class BadEntry(ValueError):
    """A pending-index entry that cannot be trusted or rebuilt: it is dropped, not retried."""


# ------------------------------------------------------------------------------ settings


@dataclass(frozen=True)
class BibSettings:
    """``bib`` section of ``ocr_incremental.json``."""

    enabled: bool = True
    lookup_cache: Path | None = None
    max_attempts: int = MAX_ATTEMPTS
    backoff_s: tuple = BACKOFF_S
    #: due entries processed per retry round (oldest ``next_attempt_at`` first)
    max_per_round: int = MAX_PER_ROUND
    #: optional merge overrides JSON ``{sha256 or source_path: {field: value}}``
    overrides: Path | None = None

    @classmethod
    def from_dict(cls, data: dict | None) -> "BibSettings":
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ValueError("bib settings must be an object")
        attempts = data.get("max_attempts", MAX_ATTEMPTS)
        if isinstance(attempts, bool) or not isinstance(attempts, int) or not 1 <= attempts <= 10:
            raise ValueError("bib max_attempts must be an integer from 1 to 10")
        backoff = data.get("backoff_s", BACKOFF_S)
        if (
            not isinstance(backoff, (list, tuple))
            or not backoff
            or any(isinstance(x, bool) or not isinstance(x, (int, float)) or x < 0 for x in backoff)
        ):
            raise ValueError("bib backoff_s must be a non-empty list of seconds")
        per_round = data.get("max_per_round", MAX_PER_ROUND)
        if isinstance(per_round, bool) or not isinstance(per_round, int) or per_round < 1:
            raise ValueError("bib max_per_round must be a positive integer")
        cache = data.get("lookup_cache")
        overrides = data.get("overrides")
        return cls(
            max_per_round=per_round,
            enabled=bool(data.get("enabled", True)),
            lookup_cache=Path(cache) if cache else None,
            max_attempts=attempts,
            backoff_s=tuple(backoff),
            overrides=Path(overrides) if overrides else None,
        )


@dataclass
class BibLookup:
    """Lookup cache and the (optional) network clients.

    ``cache_for(job)`` (production) picks the workspace's cache; ``scope(job)`` is a context
    manager that runs the work as the record's owner; ``validate(job)`` (retry only) raises
    :class:`BadEntry` for an entry that does not belong where it claims.  Without clients nothing
    is requested.
    """

    cache: LookupCache | None
    ol: Any = None
    cr: Any = None
    cache_for: Callable[[IngestJob], LookupCache | None] | None = None
    scope: Callable[[IngestJob], Any] | None = None
    validate: Callable[[IngestJob], None] | None = None


def _scope(lookup: BibLookup, job: IngestJob):
    return lookup.scope(job) if lookup.scope is not None else nullcontext()


def _cache(lookup: BibLookup, job: IngestJob) -> LookupCache | None:
    if lookup.cache_for is None:
        return lookup.cache
    try:
        return lookup.cache_for(job)
    except Exception:  # noqa: BLE001 - an unusable cache means "unknown", never a failed ingest
        logger.warning("bib lookup cache unavailable for %s/%s", job.kb_id, job.raw_name)
        return None


# ------------------------------------------------------------------------------ pending index


def _same(entry: dict, raw_name: str, kb_key: Any, kb_base: Any, kb_id: Any) -> bool:
    return (
        entry.get("raw_name") == raw_name
        and (kb_key is _ANY or entry.get("kb_key") == kb_key)
        and (kb_base is _ANY or entry.get("kb_base") == kb_base)
        and (kb_id is _ANY or entry.get("kb_id") == kb_id)
    )


def _wellformed(entry: dict) -> bool:
    return all(
        isinstance(entry.get(k), str) and entry.get(k) for k in ("raw_name", "kb_base", "kb_id")
    )


class PendingBibIndex:
    """``<state_dir>/bib_pending.json``: the documents whose network upgrade is outstanding.

    Same pattern as ``queue.json``: an exclusive ``flock`` on a sibling lock file, reload before
    every mutation, atomic replace (file mode 0600).  An entry is identified by ``(kb_key,
    kb_base, kb_id, raw_name)`` (``kb_key`` is the workspace key: bare name, or
    ``u/<id>/<hash>/<name>``).  Malformed entries are dropped on read.  An unreadable file is
    renamed to ``<name>.bad-<timestamp>`` once (logged), and the index starts empty: the bib was
    already written offline, so nothing is lost.
    """

    SCHEMA = "ocr_bib_pending"
    VERSION = 1

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._tlock = threading.Lock()

    def _quarantine(self, why: str) -> None:
        target = self.path.with_name(f"{self.path.name}.bad-{int(time.time())}")
        try:
            os.replace(self.path, target)
            logger.warning(
                "bib pending index %s is unreadable (%s); moved to %s", self.path, why, target.name
            )
        except OSError:
            pass  # another reader already moved it

    def _read(self) -> list[dict]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("schema") != self.SCHEMA or data.get("version") != self.VERSION:
                raise ValueError("unexpected schema/version")
            return [dict(e) for e in data["entries"] if isinstance(e, dict) and _wellformed(e)]
        except OSError:
            return []
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            self._quarantine(str(exc))
            return []

    def _save(self, entries: list[dict]) -> None:
        payload = {"schema": self.SCHEMA, "version": self.VERSION, "entries": entries}
        atomic_write_json(self.path, payload, indent=2)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @contextmanager
    def _txn(self) -> Iterator[None]:
        with self._tlock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

    def entries(self) -> list[dict]:
        """Every entry, in insertion order (reloaded from disk on each call)."""
        return self._read()

    def add(self, entry: dict) -> None:
        raw_name = entry["raw_name"]
        with self._txn():
            items = self._read()
            key = (entry.get("kb_key"), entry.get("kb_base"), entry.get("kb_id"))
            for i, old in enumerate(items):
                if _same(old, raw_name, *key):
                    items[i] = dict(entry)
                    break
            else:
                items.append(dict(entry))
            self._save(items)

    def remove(
        self, raw_name: str, *, kb_key: Any = _ANY, kb_base: Any = _ANY, kb_id: Any = _ANY
    ) -> int:
        """Drop the entries of ``raw_name`` (narrowed by the given keys); returns how many."""
        if not any(_same(e, raw_name, kb_key, kb_base, kb_id) for e in self._read()):
            return 0  # nothing to do: no lock, no write
        with self._txn():
            items = self._read()
            keep = [e for e in items if not _same(e, raw_name, kb_key, kb_base, kb_id)]
            if len(keep) != len(items):
                self._save(keep)
            return len(items) - len(keep)


def _entry_from_job(job: IngestJob) -> dict:
    return {
        "raw_name": job.raw_name,
        "kb_base": str(job.kb_base),
        "kb_id": job.kb_id,
        "kb_key": job.kb_key,
        "sha256": job.sha256,
        "ocr_pages_path": str(job.ocr_pages_path),
        "source_pdf": str(job.source_pdf),
        "tags": list(job.tags),
        "discipline": job.discipline,
        "source_kind": job.source_kind,
        "upload_refs": [dict(r) for r in job.upload_refs if isinstance(r, dict)],
        "owner_username": job.owner_username,
        "owner": job.owner,
    }


def _job_from_entry(entry: dict) -> IngestJob:
    """Rebuild the job of an index entry; ``BadEntry`` when it is malformed or implausible."""
    try:
        raw_name = safe_raw_name(entry["raw_name"])
        kb_id = str(entry["kb_id"])
        kb_base = Path(str(entry["kb_base"]))
    except (KeyError, ValueError, TypeError) as exc:
        raise BadEntry(f"malformed pending entry: {exc}") from exc
    if not kb_base.is_absolute() or "/" in kb_id or kb_id in ("", ".", ".."):
        raise BadEntry("implausible kb_base or kb_id")
    key = entry.get("kb_key")
    owner = str(entry.get("owner") or "") or None
    role = None
    if isinstance(key, str) and key.startswith("u/"):
        parts = key.split("/", 3)
        if len(parts) != 4 or not parts[1] or ".." in parts[1]:
            raise BadEntry("malformed workspace key")
        if owner is not None and owner != parts[1]:
            raise BadEntry("conflicting pending job owner")
        owner = parts[1]
    from deeptutor.access.account import Unauthenticated, resolve_user

    try:
        user = resolve_user(owner or "")
    except Unauthenticated as exc:
        raise BadEntry("missing or unknown pending job owner") from exc
    owner, role = user.id, user.role
    return IngestJob(
        kb_id=kb_id,
        kb_base=kb_base,
        raw_name=raw_name,
        sha256=str(entry.get("sha256") or ""),
        source_pdf=Path(str(entry.get("source_pdf") or "")),
        ocr_pages_path=Path(str(entry.get("ocr_pages_path") or "")),
        tags=list(entry.get("tags") or []),
        discipline=str(entry.get("discipline") or ""),
        source_kind=str(entry.get("source_kind") or ""),
        upload_refs=UploadRefs.read(entry, where=f"bib pending entry {raw_name!r}"),
        owner=owner,
        owner_role=role,
        owner_username=entry.get("owner_username")
        if isinstance(entry.get("owner_username"), str)
        else None,
        kb_key=key if isinstance(key, str) else None,
    )


def _index_remove(
    index: PendingBibIndex | None, job: IngestJob, raw_name: str | None = None
) -> None:
    if index is None:
        return
    try:
        index.remove(
            raw_name or job.raw_name, kb_key=job.kb_key, kb_base=str(job.kb_base), kb_id=job.kb_id
        )
    except Exception:  # noqa: BLE001 - index trouble never fails the bib or the ingest
        logger.warning("bib pending index: could not drop %s/%s", job.kb_id, job.raw_name)


def _index_add(index: PendingBibIndex | None, entry: dict) -> None:
    if index is None:
        return
    try:
        index.add(entry)
    except Exception:  # noqa: BLE001
        logger.warning(
            "bib pending index: could not list %s/%s", entry.get("kb_id"), entry.get("raw_name")
        )


def _drop_verified(
    index: PendingBibIndex | None, job: IngestJob, still: Callable[[Any], bool]
) -> None:
    """Drop the job's index entry under ``doc_meta_lock``, once ``still(current bib)`` holds there."""
    if index is None:
        return
    if not job.kb_dir.is_dir():  # the KB is gone: nothing to lock
        _index_remove(index, job)
        return
    try:
        with doc_meta_lock(job.kb_base):
            document_id = document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)
            entry = _read_meta(job.kb_dir / DOC_META_FILENAME).get(document_id)
            current = entry.get("bib") if isinstance(entry, dict) else None
            exists = isinstance(entry, dict)
            if not exists or still(current):
                _index_remove(index, job)
    except Exception:  # noqa: BLE001
        logger.warning("bib pending index: could not verify %s/%s", job.kb_id, job.raw_name)


def _not_pending(bib: Any) -> bool:
    return not (isinstance(bib, dict) and bib.get("status") == STATUS_PENDING)


# ------------------------------------------------------------------------------ classification


#: ``source_kind`` of an upload without one, by the ``purpose`` its KB declares in ``kb_config.json``
_SOURCE_KIND_BY_PURPOSE = {
    "textbook": "textbook",
    "exam_prep": "textbook",
    "manual": "manual",
    "literature": "literature",
    "contest": "contest",
    "curriculum": "curriculum",
}


def _kb_default_source_kind(job: IngestJob) -> str | None:
    """The ``source_kind`` the KB's ``purpose`` implies, or None when it declares no known one."""
    purpose = kb_config_entry(Path(job.kb_base), job.kb_id).get("purpose")
    return _SOURCE_KIND_BY_PURPOSE.get(purpose) if isinstance(purpose, str) else None


def _plan_doc(plan_path: Path | None, job: IngestJob) -> dict | None:
    if plan_path is None or not Path(plan_path).is_file():
        return None
    try:
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        docs = ((plan.get("kbs") or {}).get(job.kb_id) or {}).get("documents") or []
    except (OSError, ValueError, AttributeError):
        return None
    names = {job.raw_name}
    if job.replaces:
        names.add(safe_raw_name(job.replaces))
    for doc in docs:
        if isinstance(doc, dict) and (
            doc.get("raw_name") in names or (job.sha256 and doc.get("sha256") == job.sha256)
        ):
            return doc
    return None


def derive_classification(job: IngestJob, plan_path: Path | None = None) -> None:
    """Replace the runner's generic ``source_kind`` / empty tags and discipline.

    Order: the existing doc_meta entry (also the replaced document's), the ``kb_plan`` entry, the
    KB's declared ``purpose``.  An explicit value is never changed; a KB without a known purpose
    keeps the generic ``upload`` (the bib then treats the PDF as a book).
    """
    if job.source_kind not in _GENERIC_KINDS and job.tags and job.discipline:
        return
    meta = _read_meta(job.kb_dir / DOC_META_FILENAME)
    sources: list[dict] = []
    for name in (job.raw_name, safe_raw_name(job.replaces) if job.replaces else None):
        if not name:
            continue
        try:
            document_id = document_id_for_path(job.kb_dir / "metadata.json", name)
        except KeyError:
            continue
        entry = meta.get(document_id)
        if isinstance(entry, dict):
            sources.append(entry)
    plan_doc = _plan_doc(plan_path, job)
    if plan_doc is not None:
        sources.append(plan_doc)
    if job.source_kind in _GENERIC_KINDS:
        picked = next(
            (
                str(s["source_kind"])
                for s in sources
                if s.get("source_kind") not in (None, *_GENERIC_KINDS)
            ),
            None,
        )
        job.source_kind = picked or _kb_default_source_kind(job) or job.source_kind
    if not job.tags:
        job.tags = list(
            next((s["tags"] for s in sources if isinstance(s.get("tags"), list) and s["tags"]), [])
        )
    if not job.discipline:
        job.discipline = str(
            next((s["discipline"] for s in sources if s.get("discipline")), "") or ""
        )


# ------------------------------------------------------------------------------ candidates


def _read_pdf(path: Path) -> tuple[list[str] | None, dict]:
    """Index-aligned page texts (front/back pages only) and PDF metadata; empty when unreadable."""
    path = Path(path)
    if path.suffix.lower() != ".pdf" or not path.is_file():
        return None, {}
    try:
        from deeptutor.utils import pdf_backend

        meta = pdf_backend.metadata(path)
        count = pdf_backend.page_count(path)
        pages = [""] * count
        front, back = bm._page_ranges(count, FRONT_PAGES, BACK_PAGES)
        selected = front + back
        texts = pdf_backend.tolerant_page_texts(path, selected)
        for i, text in zip(selected, texts, strict=True):
            pages[i] = text
        return pages, meta
    except Exception:  # noqa: BLE001
        return None, {}


def _load_ocr(path: Path) -> list[list[dict]] | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, list):
        return None
    return [(p.get("elements") or []) if isinstance(p, dict) else [] for p in pages]


def _extract(job: IngestJob, kind: str, sub: str | None) -> dict:
    doc: dict[str, Any] = {
        "source_path": job.raw_name,
        "kb": job.kb_id,
        "kind": kind,
        "subkind": sub,
        "source_kind": job.source_kind,
        "discipline": job.discipline,
        "sha256": job.sha256,
        "raw_name": job.raw_name,
    }
    text_pages: list[str] | None = None
    meta: dict = {}
    ocr_pages = None
    if kind != "note":
        text_pages, meta = _read_pdf(
            job.raw_path
        )  # the KB's persistent copy, never the staged file
        ocr_pages = _load_ocr(job.ocr_pages_path)
    doc.update(
        bm.extract_candidates(
            kind=kind,
            raw_name=job.raw_name,
            text_pages=text_pages,
            ocr_pages=ocr_pages,
            pdf_meta=meta,
            front=FRONT_PAGES,
            back=BACK_PAGES,
        )
    )
    return doc


def _candidates(job: IngestJob) -> dict:
    """Offline candidates of one document (as ``scripts/book_meta_extract.process_doc``).

    The runner's generic ``upload`` source_kind is classified by the KB's ``purpose``; without a
    known purpose it counts as a book, and a book with a DOI but no ISBN is re-read as a paper.
    """
    generic = job.source_kind in _GENERIC_KINDS
    kb_kind = _kb_default_source_kind(job) if generic else None
    kind, sub = bm.classify_document_detail(
        {
            "tags": list(job.tags or []),
            "source_kind": (kb_kind or "textbook") if generic else job.source_kind,
            "raw_name": job.raw_name,
        }
    )
    doc = _extract(job, kind, sub)
    if (
        generic
        and kb_kind is None
        and kind == "book"
        and not doc.get("isbn_primary")
        and doc.get("doi_primary")
    ):
        doc = _extract(job, "paper", None)
    return doc


# ------------------------------------------------------------------------------ lookups


def _isbn_chain(cand: dict) -> list[str]:
    raws = [
        cand.get("isbn_primary"),
        *[a.get("isbn") for a in (cand.get("isbn_alternates") or []) if isinstance(a, dict)],
    ]
    chain: list[str] = []
    for raw in raws:
        key = canonical_isbn(str(raw)) if raw else None
        if key and key not in chain:
            chain.append(key)
    return chain


def _doi_of(cand: dict) -> str | None:
    if cand.get("kind") != "paper" or not cand.get("doi_primary"):
        return None
    doi = str(cand["doi_primary"]).strip().lower()
    return doi if valid_doi(doi) else None


def _cached_status(cache: LookupCache | None, kind: str, key: str) -> str | None:
    if cache is None:
        return None
    try:
        rec = cache.get(kind, key)
    except Exception:  # noqa: BLE001
        return None
    return rec.get("status") if rec else None


def _outstanding(cand: dict, cache: LookupCache | None) -> bool:
    """A network upgrade is still missing: a planned identifier has neither a hit nor a miss."""
    if cand.get("kind") == "note":
        return False
    if cand.get("kind") == "paper":
        doi = _doi_of(cand)
        return bool(doi) and _cached_status(cache, "doi", doi) not in CACHED_STATUSES
    for key in _isbn_chain(cand):  # the chain stops at the first hit, as resolve_isbn_chain does
        status = _cached_status(cache, "isbn", key)
        if status == "hit":
            return False
        if status in ("miss", "invalid"):
            continue
        return True
    return False


def _resolve_network(cand: dict, lookup: BibLookup, cache: LookupCache | None) -> str | None:
    """Resolve the planned identifiers through the cache and the clients.

    ``None`` when done (every identifier now has a hit, a miss or is invalid); otherwise the
    reason, ``network_error`` or ``breaker_open``.  Never raises.
    """
    try:
        if cand.get("kind") == "paper":
            if _doi_of(cand) is None:
                return None
            if cache is None or lookup.cr is None:
                return ERR_NETWORK
            status = resolve_doi(cand, cache, lookup.cr).get("status")
        else:
            if not _isbn_chain(cand):
                return None
            if cache is None or lookup.ol is None:
                return ERR_NETWORK
            status = resolve_isbn_chain(cand, cache, lookup.ol).get("status")
    except BreakerOpen:
        return ERR_BREAKER
    except Exception:  # noqa: BLE001 - LookupFailed and anything unexpected: a failed attempt
        return ERR_NETWORK
    if status == "skipped":
        return ERR_BREAKER
    if status in ("error", "unknown"):
        return ERR_NETWORK
    return None


# ------------------------------------------------------------------------------ merge


def _load_overrides(settings: BibSettings) -> dict:
    if settings.overrides is None:
        return {}
    try:
        data = json.loads(Path(settings.overrides).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("bib overrides file %s is unreadable; ignored", settings.overrides)
        return {}
    return data if isinstance(data, dict) else {}


def _user_fields(prior: Any) -> dict[str, Any]:
    """The fields a user set in a prior bib (``sources`` value ``user``) with their values."""
    sources = prior.get("sources") if isinstance(prior, dict) else None
    if not isinstance(sources, dict):
        return {}
    return {k: prior[k] for k, s in sources.items() if s == "user" and k in prior}


def _override_value(key: str, value: Any, kind: str) -> Any:
    if key == "authors" and kind != "paper" and isinstance(value, list):
        return [a.get("name") if isinstance(a, dict) else a for a in value]
    return value


def _pseudo_doc(key: str, bib: dict) -> dict:
    return {
        "source_path": key,
        "display_label": str(bib.get("display_label") or ""),
        "fields": {k: {"value": bib.get(k)} for k in ("edition_num", "year", "volume")},
    }


def _merged_bib(
    cand: dict,
    cache: LookupCache | None,
    prior: Any,
    overrides: dict,
    siblings: list[dict],
) -> tuple[dict, list[str]]:
    """``build_bib`` of the merge with the cached records (read-only), as the stock merge does.

    The user fields of ``prior`` and the overrides file go through ``apply_overrides_checked``;
    the label is then disambiguated against the KB's other bibs (only the new label changes).
    """
    ol = cr = None
    if cache is not None:
        try:
            ol, cr = records_for(cand, None, cache)
        except Exception:  # noqa: BLE001
            ol = cr = None
    merged = merge_document(cand, ol_record=ol, cr_record=cr)
    ov: dict[str, Any] = {}
    for key in (merged.get("source_path"), merged.get("sha256")):
        if key and isinstance(overrides.get(key), dict):
            ov.update(overrides[key])
    user = _user_fields(prior)
    for key, value in user.items():
        if key in ALL_KEYS:
            ov[key] = _override_value(key, value, merged.get("kind") or "other")
    if ov:
        merged = apply_overrides_checked(
            [merged], {str(merged.get("sha256") or merged.get("source_path")): ov}
        )[0][0]
    labels = [
        _pseudo_doc(f"sibling-{i}", b) for i, b in enumerate(siblings) if b.get("display_label")
    ]
    if labels and merged.get("display_label"):
        mine = {
            "source_path": "new",
            "display_label": merged["display_label"],
            "fields": merged["fields"],
        }
        disambiguate_labels([*labels, mine])
        merged["display_label"] = mine["display_label"]
    bib = build_bib(merged, prior)
    carried = {k: v for k, v in user.items() if k not in bib}  # user fields the merge cannot hold
    if carried:
        bib.update(carried)
        bib["sources"] = {**bib.get("sources", {}), **{k: "user" for k in carried}}
    return bib, [str(x) for x in (merged.get("review") or [])]


def _is_kept(bib: Any) -> bool:
    """A bib that is never overwritten outside a replacement.

    Anything but a pending record counts, except an unfinished one: a bib that
    holds only measured facts was written by the ingest seed, the backfill or
    a replacement before any bib stage ran, so it must still be generated
    (``DocMetaPageCount.is_unfinished``). User-set fields are kept.
    """
    return (
        isinstance(bib, dict)
        and bool(bib)
        and bib.get("status") != STATUS_PENDING
        and not DocMetaPageCount.is_unfinished(bib)
    )


def _final(bib: dict, review: list[str]) -> dict:
    return {**bib, "status": STATUS_FINAL, "review": review}


def _pending(bib: dict, attempts: int, next_at: float, last_error: str | None, sha256: str) -> dict:
    return {
        **bib,
        "status": STATUS_PENDING,
        "attempts": attempts,
        "next_attempt_at": next_at,
        "last_error": last_error,
        "sha256": sha256,
    }


def _backoff(settings: BibSettings, attempts: int) -> float:
    return float(settings.backoff_s[min(max(attempts - 1, 0), len(settings.backoff_s) - 1)])


# ------------------------------------------------------------------------------ doc_meta I/O


def _read_meta(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _peek(job: IngestJob) -> tuple[bool, Any]:
    """``(entry exists, its bib)`` without the lock (a quick pre-check; the write re-checks)."""
    try:
        document_id = document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)
    except KeyError:
        return False, None
    entry = _read_meta(job.kb_dir / DOC_META_FILENAME).get(document_id)
    return isinstance(entry, dict), (entry or {}).get("bib") if isinstance(entry, dict) else None


def _update_bib(
    job: IngestJob,
    decide: Callable[[Any, list[dict]], tuple[str, dict | None]],
    after: Callable[[str], None] | None = None,
) -> str:
    """Under ``doc_meta_lock``: ``decide(current bib, the KB's other bibs) -> (result, new bib or
    None)``; only ``bib`` changes.  ``after(result)`` runs under the same lock once the write is
    done (index bookkeeping).  A missing KB directory is never created (``ValueError``)."""
    path = job.kb_dir / DOC_META_FILENAME
    if not job.kb_dir.is_dir():
        raise ValueError(f"knowledge base {job.kb_id} is gone; bib not written")
    document_id = document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)
    with doc_meta_lock(job.kb_base):
        meta = _read_meta(path)
        entry = meta.get(document_id)
        if not isinstance(entry, dict):
            raise ValueError(
                f"{job.raw_name} has no doc_meta entry in {job.kb_id}; bib is written only after it"
            )
        siblings = [
            e["bib"]
            for k, e in meta.items()
            if k != document_id and isinstance(e, dict) and isinstance(e.get("bib"), dict)
        ]
        result, bib = decide(entry.get("bib"), siblings)
        migrated = DocMetaPageCount.migrate_digest(entry)
        if bib is not None:
            entry["bib"] = bib
        if bib is not None or migrated:
            atomic_write_json(path, meta, indent=2)
        if after is not None:
            after(result)
    return result


def reset_replaced_bib(job: IngestJob) -> None:
    """A replacement whose bib step failed or is off: the old document's bib must not stay on the
    new entry.  Only user-overridden fields and the new document's own measurements survive; with
    none the ``bib`` key is removed.

    ``write_doc_meta`` already reduced the carried bib this way (``doc_meta_page_count`` I4), so a
    bib with a ``status`` here was written by the bib step for this very document and is kept.
    This reset is the guard for an entry that still holds something else."""
    if not job.replaces or not job.kb_dir.is_dir():
        return
    try:
        with doc_meta_lock(job.kb_base):
            path = job.kb_dir / DOC_META_FILENAME
            meta = _read_meta(path)
            document_id = document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)
            entry = meta.get(document_id)
            cur = entry.get("bib") if isinstance(entry, dict) else None
            if not isinstance(cur, dict) or "status" in cur:
                return  # no bib, or the bib step's own record of this document
            keep = DocMetaPageCount.retained_on_new_source(cur)
            DocMetaPageCount.migrate_digest(entry)
            if DocMetaPageCount.source_digest_of(entry) == job.sha256:
                DocMetaPageCount.carry_measurements(keep, cur)  # facts of this very file
            if keep == cur:
                return
            if keep:
                entry["bib"] = keep
            else:
                entry.pop("bib", None)
            atomic_write_json(path, meta, indent=2)
        logger.warning(
            "bib of replaced %s/%s reset (the bib step did not run)", job.kb_id, job.raw_name
        )
    except Exception:  # noqa: BLE001
        logger.exception("could not reset the replaced bib of %s/%s", job.kb_id, job.raw_name)


# ------------------------------------------------------------------------------ write_bib


def write_bib(
    job: IngestJob,
    *,
    lookup: BibLookup,
    clock: Any,
    allow_network: bool,
    index: PendingBibIndex | None = None,
    settings: BibSettings | None = None,
) -> str:
    """Write the document's ``bib``; returns ``disabled``, ``skipped_note``, ``kept_existing``,
    ``pending`` or ``final``.

    ``allow_network=False`` (the ingest step) reads the lookup cache only.  ``True`` also tries
    the outstanding lookups once (a failure leaves the record pending with one attempt).
    ``ValueError`` when the raw file or the doc_meta entry does not exist (nothing is written).
    Index trouble is logged and never fails the write.
    """
    settings = settings or BibSettings()
    if not settings.enabled:
        return "disabled"
    if not job.raw_path.is_file():
        raise ValueError(
            f"{job.raw_name} is not in {job.kb_id}/raw; bib is written only after the document"
        )
    replacement = bool(job.replaces)
    old_name = safe_raw_name(job.replaces) if replacement else None
    with _scope(lookup, job):
        exists, current = _peek(job)
        if not exists:
            raise ValueError(
                f"{job.raw_name} has no doc_meta entry in {job.kb_id}; bib is written only after it"
            )
        if not replacement and _is_kept(current):
            _drop_verified(index, job, _not_pending)
            return "kept_existing"
        cand = _candidates(job)
        cache = _cache(lookup, job)
        note = cand.get("kind") == "note"
        outstanding = False if note else _outstanding(cand, cache)
        error: str | None = None
        if outstanding and allow_network:
            error = _resolve_network(cand, lookup, cache)
            outstanding = error is not None
        now = float(clock.now())
        overrides = _load_overrides(settings)

        def decide(cur: Any, siblings: list[dict]) -> tuple[str, dict | None]:
            if not replacement and _is_kept(cur):
                return "kept_existing", None
            bib, review = _merged_bib(cand, cache, cur, overrides, siblings)
            if note:
                return "skipped_note", _final(bib, [])
            if not outstanding:
                return "final", _final(bib, review)
            attempts, next_at, last_error = 0, now, None
            if not replacement and isinstance(cur, dict) and cur.get("sha256") == job.sha256:
                # a duplicate upload over this very pending bib keeps its retry state
                attempts = int(cur.get("attempts") or 0)
                next_at, last_error = (
                    float(cur.get("next_attempt_at") or now),
                    cur.get("last_error"),
                )
            if error:
                attempts += 1
                next_at, last_error = now + _backoff(settings, attempts), error
            _index_add(
                index,
                {
                    **_entry_from_job(job),
                    "cand": cand,
                    "review": review,
                    "next_attempt_at": next_at,
                },
            )  # listed before the write: a pending bib is never unlisted
            return "pending", _pending(bib, attempts, next_at, last_error, job.sha256)

        def after(result: str) -> None:
            if result != STATUS_PENDING:
                _index_remove(index, job)
            if old_name and old_name != job.raw_name:  # the replaced document's entry is obsolete
                _index_remove(index, job, old_name)

        return _update_bib(job, decide, after)


def make_write_bib_step(
    lookup: BibLookup,
    *,
    clock: Any,
    index: PendingBibIndex | None = None,
    settings: BibSettings | None = None,
) -> Callable[[IngestJob], None]:
    """The ingest step: ``write_bib`` with ``allow_network=False`` (never the network).

    A replacement whose bib could not be written (error, or bib disabled) does not keep the old
    document's bib: it is reset to the user fields (``reset_replaced_bib``)."""

    def step(job: IngestJob) -> None:
        try:
            result = write_bib(
                job, lookup=lookup, clock=clock, allow_network=False, index=index, settings=settings
            )
        except BaseException:
            if job.replaces:
                reset_replaced_bib(job)
            raise
        if result == "disabled" and job.replaces:
            reset_replaced_bib(job)

    return step


# ------------------------------------------------------------------------------ retry


def retry_pending(
    index: PendingBibIndex,
    *,
    lookup: BibLookup,
    clock: Any,
    settings: BibSettings | None = None,
    max_entries: int | None = None,
    stop: Callable[[], bool] | None = None,
    budget_s: float | None = None,
) -> list[str]:
    """One retry round over the pending index (and nothing else); one result per entry, in index
    order: ``final``, ``pending``, ``not_due`` or ``kept_existing``.  Never raises on network trouble.

    At most ``max_entries`` (default ``settings.max_per_round``) due entries are tried, the oldest
    ``next_attempt_at`` first so nothing starves; the rest report ``not_due``.  ``stop()`` and the
    wall-time ``budget_s`` are checked between entries: past either, the remaining entries are not
    tried.  Entries that are malformed or do not belong where they claim are dropped."""
    settings = settings or BibSettings()
    if not settings.enabled:
        return []
    cap = settings.max_per_round if max_entries is None else int(max_entries)
    entries = index.entries()
    now = float(clock.now())
    due: list[tuple[float, int]] = []
    for i, entry in enumerate(entries):
        next_at = entry.get("next_attempt_at")
        if next_at is None:  # an entry from before the field: the bib decides later
            due.append((0.0, i))
        elif now >= float(next_at):
            due.append((float(next_at), i))
    chosen = {i for _, i in sorted(due)[: max(cap, 0)]}
    open_at_start = {
        "ol": bool(getattr(lookup.ol, "breaker_open", False)),
        "cr": bool(getattr(lookup.cr, "breaker_open", False)),
    }
    started = time.monotonic()
    results: list[str] = []
    for i, entry in enumerate(entries):
        skip = i not in chosen
        if not skip and (
            (stop is not None and stop())
            or (budget_s is not None and time.monotonic() - started > budget_s)
        ):
            skip = True
        try:
            results.append(_retry_one(entry, index, lookup, clock, settings, skip, open_at_start))
        except BadEntry as exc:
            logger.warning("bib pending entry %s dropped: %s", entry.get("raw_name"), exc)
            index.remove(
                str(entry.get("raw_name")),
                kb_key=entry.get("kb_key"),
                kb_base=entry.get("kb_base"),
                kb_id=entry.get("kb_id"),
            )
            results.append("kept_existing")
        except Exception:  # noqa: BLE001 - one bad entry must not stop the round
            logger.exception("bib retry of %s/%s failed", entry.get("kb_id"), entry.get("raw_name"))
            results.append(STATUS_PENDING)
    return results


def _retry_one(
    entry: dict,
    index: PendingBibIndex,
    lookup: BibLookup,
    clock: Any,
    settings: BibSettings,
    skip: bool,
    open_at_start: dict[str, bool],
) -> str:
    job = _job_from_entry(entry)
    if skip:
        return "not_due"  # not due (by the index entry), over the round's cap/budget, or stopping
    with _scope(lookup, job):
        if lookup.validate is not None:
            lookup.validate(job)
        exists, current = _peek(job)
        if not exists or _not_pending(current):
            _drop_verified(index, job, _not_pending)  # deleted or finalized elsewhere
            return "kept_existing"
        now = float(clock.now())
        if now < float(current.get("next_attempt_at") or 0):
            return "not_due"
        if current.get("sha256") and current["sha256"] != job.sha256:
            _drop_verified(
                index, job, lambda b: isinstance(b, dict) and b.get("sha256") != job.sha256
            )
            return "kept_existing"  # another document's pending bib
        cand = (
            entry.get("cand")
            if isinstance(entry.get("cand"), dict) and entry["cand"].get("kind")
            else None
        )
        if cand is None:
            cand = _candidates(
                job
            )  # an entry without stored candidates: read the persistent raw file
        cache = _cache(lookup, job)
        error = _resolve_network(cand, lookup, cache)
        attempts = int(current.get("attempts") or 0)
        service = "cr" if cand.get("kind") == "paper" else "ol"
        uncounted = (
            error == ERR_BREAKER and not open_at_start[service]
        )  # tripped by other entries this round
        if error is not None and not uncounted:
            attempts += 1
        exhausted = error is not None and not uncounted and attempts >= settings.max_attempts
        overrides = _load_overrides(settings)
        base_review = [str(x) for x in (entry.get("review") or [])]

        def decide(cur: Any, siblings: list[dict]) -> tuple[str, dict | None]:
            if _not_pending(cur) or (cur.get("sha256") and cur["sha256"] != job.sha256):
                return "kept_existing", None
            if error is not None and not exhausted:
                next_at = now + _backoff(settings, attempts)
                patched = {
                    **cur,
                    "attempts": attempts,
                    "last_error": error,
                    "next_attempt_at": next_at,
                }
                _index_add(index, {**entry, "next_attempt_at": next_at})
                return STATUS_PENDING, patched
            if exhausted:  # patch the current bib; never re-merge from degraded data
                kept = {k: v for k, v in cur.items() if k not in _PENDING_KEYS}
                return STATUS_FINAL, _final(kept, [*base_review, REVIEW_UNAVAILABLE])
            bib, review = _merged_bib(cand, cache, cur, overrides, siblings)
            return STATUS_FINAL, _final(bib, review)

        def after(result: str) -> None:
            if result != STATUS_PENDING:
                _index_remove(index, job)

        return _update_bib(job, decide, after)


__all__ = [
    "BACKOFF_S",
    "BadEntry",
    "BibLookup",
    "BibSettings",
    "MAX_ATTEMPTS",
    "PendingBibIndex",
    "STATUS_FINAL",
    "STATUS_PENDING",
    "derive_classification",
    "make_write_bib_step",
    "reset_replaced_bib",
    "retry_pending",
    "write_bib",
]
