"""In-process wait queue with one-minute batching.

A batch is opened by its first file; files enqueued while ``now < opened_at +
window_s`` join it, later files open a new batch.  ``tick()`` dispatches every
batch whose window has closed to the runner, oldest first.

Batches have a kind and go in this order:

- a collected batch that has been due for ``OVERDUE_S``, unless the last batch was a collected one:
  so these take turns with the files somebody just sent;
- ``immediate``: files of at most ``small_max_pages`` pages that somebody just sent. They are not
  worth collecting and are due at once;
- collected files (no kind), oldest first;
- ``rebuild``: scans found by an index rebuild, for which nobody is waiting. Small ones get a batch
  each (``rebuild_one``), so that a file sent meanwhile waits for one of them at most.

Files that are put back after a crash or a stop wait a full window, those of a rebuild in a batch
of the same kind and all others in a collected one.

State lives in ``<state_dir>/queue.json``.  The queue is safe for several
worker processes sharing one ``state_dir``: every mutation runs under an
exclusive ``fcntl`` lock on ``queue.lock``, reloads ``queue.json`` first and
saves with an atomic replace.  A running batch holds ``run-<batch_id>.lock``
for the duration of the run; a row that is ``ocr_running`` while nobody holds
its batch lock belongs to a dead process and is recovered (back to ``queued``
with a back-off, or ``failed_or_manual`` after ``MAX_ATTEMPTS`` dispatches).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import threading
from typing import Any, Callable, Iterable, Iterator, Protocol
import uuid

from deeptutor.services.rag.upload_refs import UploadRefs

from .split import page_count
from .translations import CANCELLED, DEFERRED_PREFIX, EXCLUDED_PREFIX

logger = logging.getLogger(__name__)

BATCH_WINDOW_S: float = 60.0
OVERDUE_S: float = 600.0
STATES: tuple[str, ...] = ("queued", "ocr_running", "ingested", "failed_or_manual", "excluded")
#: states whose staged PDF is no longer needed (``excluded`` is terminal, never ingested)
_DONE_STATES = ("ingested", "excluded")
MAX_ATTEMPTS = 2

SCHEMA = "ocr_queue"
#: 2: rows carry ``upload_refs`` (v1 rows carried ``owui_refs``).  Code that only knows v1 refuses a v2
#: file loudly instead of loading rows without their refs; this code still reads v1.
VERSION = 2
READABLE_VERSIONS = (1, 2)


@dataclass
class QueuedFile:
    file_id: str
    kb_name: str
    sha256: str
    name: str
    state: str
    batch_id: str | None
    enqueued_at: float
    updated_at: float
    error: str | None = None
    upload_refs: list[dict] = field(default_factory=list)
    staged_path: str = ""
    # Extra (non-frozen) fields.
    attempts: int = 0
    dispatched_at: float | None = None
    previous_errors: list[dict] = field(default_factory=list)
    base_dir: str | None = None
    owner: str | None = None
    kb_ref: str | None = None
    # Owner role/username (ingest runs in the uploader's scope), replacement link
    # ("replace file"), and gaps of an ingested file (ingested with has_gaps).
    owner_role: str | None = None
    owner_username: str | None = None
    replaces: str | None = None
    replaces_name: str | None = None
    has_gaps: bool = False
    gap_pages: list[int] = field(default_factory=list)
    #: the KB was deleted while this row was running: it must not ingest and is dropped after the run
    cancelled: bool = False
    #: ``ingested`` as a duplicate of this raw name of the target KB (refs only)
    duplicate_of: str | None = None
    #: the file was already below ``raw/`` when it was queued; deleting it there ends the work
    in_library: bool = False
    #: queued again while it ran; if that run ends as cancelled, the file goes back to the queue
    sent_again: bool = False


_FIELD_NAMES = {f.name for f in fields(QueuedFile)}


#: staged copies younger than this are never removed by cleanup (an enqueue may be using them)
STAGED_MIN_AGE_S = 600.0


class ReplacementConflict(ValueError):
    """A replacement upload whose content already has a row in the same KB."""


class BatchInterrupted(Exception):
    """The runner stopped a batch for a server shutdown.

    ``results`` holds the files finished before the stop; every other row of the batch goes
    back to ``queued`` without spending an attempt."""

    def __init__(self, message: str = "interrupted", *, results: dict[str, str | None] | None = None) -> None:
        super().__init__(message)
        self.results = dict(results or {})


class _Clock(Protocol):
    def now(self) -> float: ...


class _Runner(Protocol):
    def run_batch(self, files: list[QueuedFile]) -> dict[str, str | None]: ...


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _file_id(kb_name: str, sha256: str) -> str:
    return hashlib.sha256(f"{kb_name}\0{sha256}".encode()).hexdigest()[:20]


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


def _load(path: Path) -> tuple[list[QueuedFile], list[dict[str, Any]], int]:
    """Rows, batches and the next batch number of a queue file; strict, never repaired."""
    if not path.is_file():
        return [], [], 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema") != SCHEMA or data.get("version") not in READABLE_VERSIONS:
            raise ValueError("unexpected schema/version")
        rows = []
        for row in data["files"]:
            fields_ = {k: v for k, v in row.items() if k in _FIELD_NAMES}
            if UploadRefs.KEY in row or UploadRefs.LEGACY_KEY in row:  # rows saved before the rename
                fields_[UploadRefs.KEY] = UploadRefs.read(row, where=f"queue row {row.get('file_id')}")
            rows.append(QueuedFile(**fields_))
        batches = [dict(b) for b in data["batches"]]
        seq = int(data.get("next_batch_seq", len(batches)))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise RuntimeError(f"ocr queue file {path} is unreadable: {exc}") from exc
    return rows, batches, seq


class SavedQueue:
    """The rows on disk, for a caller that must not recover or change anything."""

    def __init__(self, state_dir: Path) -> None:
        self._path = Path(state_dir) / "queue.json"

    def list_files(self, kb_name: str | None = None) -> list[QueuedFile]:
        return [row for row in _load(self._path)[0] if kb_name is None or row.kb_name == kb_name]


class IncrementalQueue:
    def __init__(
        self,
        state_dir: Path,
        *,
        clock: _Clock,
        runner: _Runner,
        window_s: float = BATCH_WINDOW_S,
        small_max_pages: int = 0,
    ) -> None:
        self._dir = Path(state_dir)
        self._clock = clock
        self._runner = runner
        self._window = float(window_s)
        self._small_max_pages = small_max_pages
        self._tlock = threading.RLock()
        self._depth = 0
        self._lock_fd: int | None = None
        self._files: dict[str, QueuedFile] = {}
        self._batches: list[dict[str, Any]] = []
        self._seq = 0
        self._ran_collected = False
        self._dir.mkdir(parents=True, exist_ok=True)
        with self._txn():
            if self._recover_locked():
                self._save()

    @property
    def state_dir(self) -> Path:
        return self._dir

    # ------------------------------------------------------------------ locking

    @property
    def _queue_path(self) -> Path:
        return self._dir / "queue.json"

    @contextmanager
    def _txn(self) -> Iterator[None]:
        """Exclusive cross-process + cross-thread transaction; reloads state on entry."""
        with self._tlock:
            if self._depth == 0:
                fd = os.open(self._dir / "queue.lock", os.O_RDWR | os.O_CREAT, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    self._lock_fd = fd
                    self._reload()
                    if self._normalize():
                        self._save()
                except BaseException:
                    self._lock_fd = None
                    os.close(fd)
                    raise
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
                if self._depth == 0:
                    fd = self._lock_fd
                    self._lock_fd = None
                    if fd is not None:
                        try:
                            fcntl.flock(fd, fcntl.LOCK_UN)
                        finally:
                            os.close(fd)

    def _read(self) -> None:
        """Refresh from disk for read-only callers (the file is replaced atomically)."""
        if self._depth == 0:
            self._reload()

    # ------------------------------------------------------------------ persistence

    def _reload(self) -> None:
        rows, batches, seq = _load(self._queue_path)
        self._files = {row.file_id: row for row in rows}
        self._batches = batches
        self._seq = seq

    def _normalize(self) -> bool:
        """Rebuild a batch for queued rows whose batch is missing or already dispatched."""
        changed = False
        by_id = {b["batch_id"]: b for b in self._batches}
        rebuilt: dict[str, str] = {}
        for row in self._files.values():
            if row.state != "queued":
                continue
            batch = by_id.get(row.batch_id or "")
            if batch is not None and not batch["dispatched"]:
                continue
            key = row.batch_id or ""
            if key not in rebuilt:
                self._seq += 1
                new = {
                    "batch_id": f"batch-{self._seq:06d}",
                    "opened_at": row.enqueued_at,
                    "dispatched": False,
                }
                self._batches.append(new)
                rebuilt[key] = new["batch_id"]
            row.batch_id = rebuilt[key]
            changed = True
        return changed

    def _payload(
        self,
        files: dict[str, QueuedFile] | None = None,
        batches: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        files = self._files if files is None else files
        batches = self._batches if batches is None else batches
        return {
            "schema": SCHEMA,
            "version": VERSION,
            "next_batch_seq": self._seq,
            "batches": batches,
            "files": [asdict(r) for r in files.values()],
        }

    def _save(
        self,
        files: dict[str, QueuedFile] | None = None,
        batches: list[dict[str, Any]] | None = None,
    ) -> None:
        payload = self._payload(files, batches)
        tmp = self._dir / f"queue.json.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            with tmp.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=1)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self._queue_path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        _fsync_dir(self._dir)

    def _prune_batches(self) -> None:
        live = {r.batch_id for r in self._files.values() if r.state in ("queued", "ocr_running")}
        self._batches = [b for b in self._batches if b["batch_id"] in live]

    # ------------------------------------------------------------------ batching

    def _is_small(self, pdf: Path) -> bool:
        """Whether the file skips the collecting wait. Reads the file."""
        if self._small_max_pages <= 0:
            return False
        try:
            return page_count(pdf) <= self._small_max_pages
        except Exception as exc:  # noqa: BLE001 - the runner reports a file nobody can open
            logger.warning("pages of a queued PDF could not be counted: %s", type(exc).__name__)
            return False

    def _due_at(self, batch: dict[str, Any]) -> float:
        return batch["opened_at"] + (0.0 if batch.get("kind") == "immediate" else self._window)

    def _rank(self, batch: dict[str, Any], now: float) -> int:
        kind = batch.get("kind")
        if kind is None:
            overdue = now - self._due_at(batch) >= OVERDUE_S
            return 0 if overdue and not self._ran_collected else 2
        return 1 if kind == "immediate" else 3

    def _new_batch(self, now: float, kind: str | None = None) -> str:
        self._seq += 1
        batch = {"batch_id": f"batch-{self._seq:06d}", "opened_at": now, "dispatched": False}
        if kind is not None:
            batch["kind"] = kind
        self._batches.append(batch)
        return batch["batch_id"]

    def _assign_batch(self, now: float, *, small: bool, rebuild: bool = False) -> str:
        if rebuild:
            kind = "rebuild_one" if small else "rebuild"
        else:
            kind = "immediate" if small else None
        open_batches = [b for b in self._batches if not b["dispatched"] and b.get("kind") == kind]
        if open_batches and kind != "rebuild_one":
            latest = max(open_batches, key=lambda b: b["opened_at"])
            if kind == "immediate" or now < latest["opened_at"] + self._window:
                return latest["batch_id"]
        return self._new_batch(now, kind)

    def _put_back(self, row: QueuedFile, now: float, batches: dict[str | None, str]) -> None:
        """Queue a file again whose run was cut off; ``batches`` are the ones made for this run."""
        kind = next((b.get("kind") for b in self._batches if b["batch_id"] == row.batch_id), None)
        if kind not in ("rebuild", "rebuild_one") or row.sent_again:
            kind = None
        key = row.batch_id if kind else None
        if key not in batches:
            batches[key] = self._new_batch(now, kind)
        row.state, row.batch_id, row.sent_again = "queued", batches[key], False

    def _waits_for_rebuild(self, row: QueuedFile) -> bool:
        kinds = {b["batch_id"]: b.get("kind") for b in self._batches}
        return row.state == "queued" and str(kinds.get(row.batch_id)).startswith("rebuild")

    def next_due_at(self) -> float | None:
        """Time at which the oldest undispatched batch becomes due, or ``None``."""
        with self._tlock:
            self._read()
            times = [self._due_at(b) for b in self._batches if not b["dispatched"]]
            return min(times) if times else None

    # ------------------------------------------------------------------ run locks

    def _run_lock_path(self, batch_id: str) -> Path:
        return self._dir / f"run-{batch_id}.lock"

    def _try_run_lock(self, batch_id: str) -> int | None:
        fd = os.open(self._run_lock_path(batch_id), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return None
        return fd

    def _release_run_lock(self, batch_id: str, fd: int | None, *, remove: bool) -> None:
        if fd is None:
            return
        try:
            if remove:
                try:
                    self._run_lock_path(batch_id).unlink()
                except OSError:
                    pass
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    # ------------------------------------------------------------------ recovery

    def _recover_locked(self) -> bool:
        """Recover rows left ``ocr_running`` by a dead process (caller holds the txn)."""
        now = self._clock.now()
        orphans: list[QueuedFile] = []
        probed: dict[str, bool] = {}
        for row in self._files.values():
            if row.state != "ocr_running":
                continue
            key = row.batch_id or ""
            if key not in probed:
                fd = self._try_run_lock(key) if key else None
                probed[key] = fd is not None or not key
                if fd is not None:
                    self._release_run_lock(key, fd, remove=True)
            if probed[key]:
                orphans.append(row)
        if not orphans:
            return False
        recovery: dict[str | None, str] = {}
        dropped: set[str] = set()
        for row in orphans:
            row.updated_at = now
            if row.cancelled and not row.sent_again:
                # its KB was deleted during the run that died: never re-run, never failed_or_manual
                del self._files[row.file_id]
                dropped.add(row.sha256)
                continue
            if row.attempts >= MAX_ATTEMPTS:
                reason = (
                    f"recovery: dispatched {row.attempts} times without a result "
                    "(crash or restart); not retried automatically"
                )
                row.state, row.error = "failed_or_manual", reason
            else:
                # Back-off: recovered rows wait a full window, so a crash loop cannot
                # re-dispatch instantly.
                self._put_back(row, now, recovery)
            row.cancelled = row.sent_again = False
        self._prune_batches()
        if dropped:
            self._drop_staged(dropped)  # refcount and age rules as usual
        return True

    def recover(self) -> bool:
        """Public recovery pass (the leader ticker calls it periodically)."""
        with self._txn():
            changed = self._recover_locked()
            if changed:
                self._save()
            return changed

    # ------------------------------------------------------------------ public API

    def _ensure_staged(self, source: Path, sha: str) -> Path:
        staged = self._dir / "staged" / f"{sha}.pdf"
        if staged.is_file() and _sha256_of(staged) == sha:
            return staged
        staged.parent.mkdir(parents=True, exist_ok=True)
        part = staged.with_name(f"{staged.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.part")
        try:
            with source.open("rb") as src, part.open("wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
                dst.flush()
                os.fsync(dst.fileno())
            os.replace(part, staged)
        except BaseException:
            try:
                part.unlink()
            except OSError:
                pass
            raise
        _fsync_dir(staged.parent)
        return staged

    def enqueue(
        self,
        kb_name: str,
        source: Path,
        *,
        name: str | None = None,
        upload_ref: dict | None = None,
        base_dir: str | None = None,
        owner: str | None = None,
        kb_ref: str | None = None,
        owner_role: str | None = None,
        owner_username: str | None = None,
        replaces: str | None = None,
        replaces_name: str | None = None,
    ) -> QueuedFile:
        return self.enqueue_many(
            kb_name,
            [(Path(source), name, upload_ref)],
            base_dir=base_dir,
            owner=owner,
            kb_ref=kb_ref,
            owner_role=owner_role,
            owner_username=owner_username,
            replaces=replaces,
            replaces_name=replaces_name,
        )[0]

    def enqueue_many(
        self,
        kb_name: str,
        items: list[tuple],
        *,
        base_dir: str | None = None,
        owner: str | None = None,
        kb_ref: str | None = None,
        owner_role: str | None = None,
        owner_username: str | None = None,
        replaces: str | None = None,
        replaces_name: str | None = None,
        in_library: bool = False,
        rebuild: bool = False,
    ) -> list[QueuedFile]:
        """Enqueue several files all-or-nothing.

        Every file is hashed and staged first (outside the queue lock); the records are then
        added in one transaction with one save.  A failure before that save enqueues nothing
        (staged copies left behind are content-addressed and removed by :meth:`cleanup_strays`).

        An item may be ``(path, name, upload_ref)`` or the same tuple with a fourth,
        already-computed ``sha256``; callers that just hashed the file pass it so the
        queue does not read it again.

        ``rebuild``: an index rebuild found the files, so everything somebody sent goes first.
        """
        prepared: list[tuple[Path, str, str, Path, str | None, dict | None, bool]] = []
        for item in items:
            source, name, upload_ref = item[:3]
            source = Path(source)
            sha = str(item[3]) if len(item) > 3 else _sha256_of(source)
            staged = self._ensure_staged(source, sha)
            prepared.append(
                (source, sha, _file_id(kb_name, sha), staged, name, upload_ref, self._is_small(staged))
            )
        out: list[QueuedFile] = []
        with self._txn():
            now = self._clock.now()
            changed = False
            if replaces is not None:
                taken = [fid for _s, _h, fid, _p, _n, _r, _q in prepared if fid in self._files]
                if taken:
                    raise ReplacementConflict(
                        "this content is already in the knowledge base's OCR queue; a replacement must differ"
                    )
            for source, sha, fid, staged, name, upload_ref, small in prepared:
                # A cleanup between staging and this transaction may have removed the copy
                if not (staged.is_file() and _sha256_of(staged) == sha):
                    staged = self._ensure_staged(source, sha)
                existing = self._files.get(fid)
                if existing is not None:
                    touched = False
                    if upload_ref is not None and not any(
                        r.get("file_id") == upload_ref.get("file_id") for r in existing.upload_refs
                    ):
                        existing.upload_refs.append(dict(upload_ref))
                        touched = True
                    if existing.state == "failed_or_manual":
                        # Re-upload of a failed file re-queues it; the history is kept.
                        existing.previous_errors.append(
                            {"error": existing.error, "attempts": existing.attempts, "at": now}
                        )
                        existing.state, existing.error, existing.attempts = "queued", None, 0
                        existing.dispatched_at = None
                        existing.batch_id = self._assign_batch(now, small=small, rebuild=rebuild)
                        existing.staged_path = str(staged)
                        touched = True
                    if not rebuild and self._waits_for_rebuild(existing):
                        existing.batch_id = self._assign_batch(now, small=small)
                        self._prune_batches()
                        touched = True
                    if in_library and existing.state == "queued" and not existing.in_library:
                        existing.in_library = touched = True
                    if in_library and existing.state == "ocr_running":
                        # The run keeps its snapshot; its paid result serves the next one.
                        existing.sent_again = existing.in_library = touched = True
                        existing.name = name or existing.name
                    if touched:
                        existing.updated_at = now
                        changed = True
                    out.append(existing)
                    continue
                row = QueuedFile(
                    file_id=fid,
                    kb_name=kb_name,
                    sha256=sha,
                    name=name or source.name,
                    state="queued",
                    batch_id=self._assign_batch(now, small=small, rebuild=rebuild),
                    enqueued_at=now,
                    updated_at=now,
                    error=None,
                    upload_refs=[dict(upload_ref)] if upload_ref is not None else [],
                    staged_path=str(staged),
                    base_dir=base_dir,
                    owner=owner,
                    kb_ref=kb_ref,
                    owner_role=owner_role,
                    owner_username=owner_username,
                    replaces=replaces,
                    replaces_name=replaces_name,
                    in_library=in_library,
                )
                self._files[fid] = row
                out.append(row)
                changed = True
            if changed:
                self._save()
            return [self._copy(r) for r in out]

    def status(self, file_id: str) -> QueuedFile:
        with self._tlock:
            self._read()
            return self._copy(self._files[file_id])

    def list_files(self, kb_name: str | None = None) -> list[QueuedFile]:
        with self._tlock:
            self._read()
            return [
                self._copy(r) for r in self._files.values() if kb_name is None or r.kb_name == kb_name
            ]

    def preview_file_id(self, kb_name: str, sha256: str) -> str:
        """The id :meth:`enqueue` would give this content in ``kb_name``."""
        return _file_id(kb_name, sha256)

    def retry(self, file_id: str) -> QueuedFile:
        small = self._is_small(Path(self.status(file_id).staged_path))
        with self._txn():
            row = self._files[file_id]
            if row.state != "failed_or_manual":
                raise ValueError(f"only failed_or_manual files can be retried (state: {row.state})")
            now = self._clock.now()
            row.previous_errors.append({"error": row.error, "attempts": row.attempts, "at": now})
            row.state, row.error, row.attempts = "queued", None, 0
            row.dispatched_at = None
            row.batch_id = self._assign_batch(now, small=small)
            row.updated_at = now
            self._save()
            return self._copy(row)

    def discard(self, file_id: str) -> QueuedFile:
        """Forget a ``failed_or_manual`` row and the staged copy no other row needs.

        Only a failed row can be discarded: a queued or running row has work
        in flight, and ``ingested`` / ``excluded`` are terminal.  The staged
        copy is content-addressed, so it stays while another row still needs
        that sha256; this explicit delete skips the usual age guard.
        """
        with self._txn():
            row = self._files[file_id]
            if row.state != "failed_or_manual":
                raise ValueError(
                    f"only failed_or_manual files can be deleted (state: {row.state})"
                )
            removed = self._copy(row)
            del self._files[file_id]
            self._prune_batches()
            self._save()
            self._drop_staged({row.sha256}, force=True)
            return removed

    # ------------------------------------------------------------------ dispatch

    def tick(self, *, stop: Callable[[], bool] | None = None) -> list[str]:
        """Dispatch every due batch (see the module for the order); return the dispatched batch ids.

        ``stop`` (server shutdown) is checked before each batch: no new batch starts once it
        is set; a running batch is interrupted by the runner (:class:`BatchInterrupted`)."""
        dispatched: list[str] = []
        while True:
            if stop is not None and stop():
                return dispatched
            job = self._dispatch_next()
            if job is None:
                return dispatched
            batch_id, snapshot, run_fd = job
            dispatched.append(batch_id)
            finished = False
            try:
                if snapshot:
                    self._run(batch_id, snapshot)
                finished = True
            finally:
                # A crash (BaseException) leaves the rows ocr_running on disk; the released
                # run lock marks them as orphans for the next recovery pass.
                self._release_run_lock(batch_id, run_fd, remove=finished)

    def _dispatch_next(self) -> tuple[str, list[QueuedFile], int | None] | None:
        with self._txn():
            if self._recover_locked():
                self._save()
            now = self._clock.now()
            due = [
                b
                for b in self._batches
                if not b["dispatched"] and now >= self._due_at(b)
            ]
            if not due:
                return None
            batch = min(due, key=lambda b: (self._rank(b, now), b["opened_at"]))
            batch_id = batch["batch_id"]
            run_fd = self._try_run_lock(batch_id)
            if run_fd is None:
                logger.warning("ocr batch %s is already running elsewhere; skipping", batch_id)
                return None
            # Build the new state, persist it, only then swap it in.
            new_files = {fid: self._copy(r) for fid, r in self._files.items()}
            new_batches = [dict(b) for b in self._batches]
            for b in new_batches:
                if b["batch_id"] == batch_id:
                    b["dispatched"] = True
            running = [
                r for r in new_files.values() if r.batch_id == batch_id and r.state == "queued"
            ]
            for row in running:
                row.state = "ocr_running"
                row.updated_at = now
                row.attempts += 1
                row.dispatched_at = now
            try:
                self._save(new_files, new_batches)
            except OSError:
                logger.exception("could not persist dispatch of %s; rows stay queued", batch_id)
                self._release_run_lock(batch_id, run_fd, remove=True)
                return None
            self._files, self._batches = new_files, new_batches
            self._ran_collected = batch.get("kind") is None
            return batch_id, [self._copy(r) for r in running], run_fd

    def _run(self, batch_id: str, snapshot: list[QueuedFile]) -> None:
        interrupted = False
        details: dict[str, dict] = {}
        try:
            results = self._runner.run_batch(snapshot)
            batch_error: str | None = None
        except BatchInterrupted as exc:
            results, batch_error, interrupted = exc.results, None, True
        except Exception as exc:  # BaseException (crash) is deliberately not caught
            results = {}
            batch_error = f"batch_failed: {type(exc).__name__}: {exc}"
        pop = getattr(self._runner, "pop_details", None)
        if callable(pop):
            try:
                details = dict(pop() or {})
            except Exception:
                logger.exception("runner details unavailable")
        with self._txn():
            now = self._clock.now()
            recovery: dict[str | None, str] = {}
            for item in snapshot:
                row = self._files.get(item.file_id)
                if row is None or row.state != "ocr_running" or row.batch_id != batch_id:
                    continue
                row.updated_at = now
                gone = row.in_library and results.get(item.file_id) == CANCELLED
                if row.cancelled or gone:
                    if not row.sent_again:
                        del self._files[item.file_id]
                        continue
                    self._put_back(row, now, recovery)
                    row.attempts, row.dispatched_at = 0, None
                    row.cancelled = row.sent_again = False
                    continue
                if interrupted and item.file_id not in results:
                    # Shutdown: back to queued without spending the attempt; wait a full window.
                    self._put_back(row, now, recovery)
                    row.attempts = max(0, row.attempts - 1)
                    row.dispatched_at = None
                    continue
                row.sent_again = False
                if batch_error is not None:
                    outcome: str | None = batch_error
                elif item.file_id in results:
                    outcome = results[item.file_id]
                else:
                    outcome = "runner returned no result for this file"
                if outcome is not None and str(outcome).startswith(DEFERRED_PREFIX):
                    # The original was in this batch and was not ingested: back to queued
                    # without spending the attempt; the next batch decides again.
                    self._put_back(row, now, recovery)
                    row.attempts = max(0, row.attempts - 1)
                    row.dispatched_at = None
                    continue
                if outcome is None:
                    row.state, row.error = "ingested", None
                    extra = details.get(item.file_id) or {}
                    row.has_gaps = bool(extra.get("has_gaps"))
                    row.gap_pages = [int(p) for p in extra.get("gap_pages") or []]
                    duplicate = extra.get("duplicate_of")
                    row.duplicate_of = str(duplicate) if duplicate else None
                elif str(outcome).startswith(EXCLUDED_PREFIX):
                    # terminal; the reason (stock string) goes in ``error``
                    row.state, row.error = "excluded", str(outcome)[len(EXCLUDED_PREFIX):]
                    row.has_gaps, row.gap_pages = False, []
                    row.duplicate_of = None
                else:
                    row.state, row.error = "failed_or_manual", str(outcome)
                    row.duplicate_of = None
            self._prune_batches()
            self._save()
            self._drop_staged({item.sha256 for item in snapshot})

    # ------------------------------------------------------------------ KB deletion

    def forget(self, file_ids: Iterable[str]) -> list[str]:
        """Drop the rows of deleted documents, so the same file can be uploaded again.

        A row with work left goes only if its file was in the library before; a running one is
        cancelled, and dropped when the run ends. Returns the dropped ids."""
        wanted = set(file_ids)
        if not wanted:
            return []
        with self._txn():
            named = [r for r in self._files.values() if r.file_id in wanted]
            running = [r for r in named if r.in_library and r.state == "ocr_running"]
            for row in running:
                row.cancelled, row.sent_again = True, False
            rows = [
                r
                for r in named
                if r not in running and (r.in_library or r.state in _DONE_STATES)
            ]
            for row in rows:
                del self._files[row.file_id]
            if rows or running:
                self._prune_batches()
                self._save()
                self._drop_staged({row.sha256 for row in rows})
            return [row.file_id for row in rows]

    def drop_kb(self, kb_name: str) -> int:
        """Forget a deleted KB's rows.  ``ocr_running`` rows are only marked ``cancelled``: the
        runner skips their ingest and the row is dropped when the run ends.  Staged copies follow
        the usual refcount and age rules.  Returns the number of rows removed or marked."""
        with self._txn():
            count = 0
            shas: set[str] = set()
            for fid, row in list(self._files.items()):
                if row.kb_name != kb_name:
                    continue
                count += 1
                shas.add(row.sha256)
                if row.state == "ocr_running":
                    row.cancelled, row.sent_again = True, False
                else:
                    del self._files[fid]
            if count:
                self._prune_batches()
                self._save()
                self._drop_staged(shas)
            return count

    def is_cancelled(self, file_id: str) -> bool:
        with self._tlock:
            self._read()
            row = self._files.get(file_id)
            return row is None or row.cancelled

    # ------------------------------------------------------------------ cleanup

    def _staged_dir(self) -> Path:
        return self._dir / "staged"

    def _drop_staged(self, shas: set[str], *, force: bool = False) -> None:
        """Remove staged copies no row still needs (all rows of that sha are ``ingested``).

        Called inside the transaction.  Ingest hardlinks raw files, so the KB copy stays.
        ``force`` skips the young-copy guard for an explicit delete of a failed row."""
        staged_dir = self._staged_dir()
        now = self._clock.now()
        for sha in shas:
            rows = [r for r in self._files.values() if r.sha256 == sha]
            if any(r.state not in _DONE_STATES for r in rows):
                continue
            target = staged_dir / f"{sha}.pdf"
            try:
                if not force and now - target.stat().st_mtime < STAGED_MIN_AGE_S:
                    continue  # just staged (maybe by an enqueue in flight); the hourly cleanup removes it later
                target.unlink()
            except OSError:
                pass

    def cleanup_strays(self, *, max_age_s: float = 3600.0) -> list[str]:
        """Remove leftovers older than ``max_age_s`` (queue clock): ``queue.json.*.tmp``,
        ``staged/*.part``, ``incoming/up-*`` and staged PDFs no row needs.  Returns the names.

        ``queue.json`` itself is never repaired here: loading is strict, and an unreadable or
        foreign-schema file stops the queue with an error instead of being replaced."""
        removed: list[str] = []
        with self._txn():
            now = self._clock.now()

            def old(path: Path) -> bool:
                try:
                    return now - path.stat().st_mtime >= max_age_s
                except OSError:
                    return False

            for tmp in self._dir.glob("queue.json.*.tmp"):
                if old(tmp):
                    tmp.unlink(missing_ok=True)
                    removed.append(tmp.name)
            staged_dir = self._staged_dir()
            needed = {r.sha256 for r in self._files.values() if r.state not in _DONE_STATES}
            if staged_dir.is_dir():
                for path in staged_dir.iterdir():
                    if path.name.endswith(".part") and old(path):
                        path.unlink(missing_ok=True)
                        removed.append(path.name)
                    elif (
                        path.suffix == ".pdf" and path.stem not in needed and old(path)
                        and now - path.stat().st_mtime >= STAGED_MIN_AGE_S
                    ):
                        path.unlink(missing_ok=True)
                        removed.append(path.name)
            incoming = self._dir / "incoming"
            if incoming.is_dir():
                for path in incoming.iterdir():
                    if path.name.startswith("up-") and old(path):
                        shutil.rmtree(path, ignore_errors=True)
                        removed.append(path.name)
        return removed

    @staticmethod
    def _copy(row: QueuedFile) -> QueuedFile:
        return replace(
            row,
            upload_refs=[dict(r) for r in row.upload_refs],
            previous_errors=[dict(r) for r in row.previous_errors],
            gap_pages=list(row.gap_pages),
        )
