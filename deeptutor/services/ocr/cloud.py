# MIT-licensed project file (not derived from DeepTutor sources).
"""Cloud engine calls that survive a restart: no file is sent to the same engine twice.

Attachments (``provider.py``) and the library queue (``ocr_incremental/runner.py``) both use it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import copy
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import time
from typing import Any
import uuid

from deeptutor.services.ocr_incremental.cloud_types import CloudError, CloudResult
from deeptutor.services.ocr_incremental.engines import CloudEngine, SubstituteEngine
from deeptutor.services.ocr_incremental.spend import SpendLedger
from deeptutor.services.ocr_incremental.split import page_count

from .retention import ENGINE_CALLS_TABLE, open_file

logger = logging.getLogger(__name__)

#: Name of the own service in an engine chain; every other engine is a cloud engine.
OWN_SERVICE = "ovisocr3"


class CloudCalls:
    """What the engines did for one piece of work, ``key``, stored in ``database``.

    The engine of :meth:`recorded` returns the stored answer of a call that ended, and waits for the
    job of a call that was cut off instead of sending the file again.
    """

    def __init__(self, database: Path, key: str, ledger: SpendLedger | None = None) -> None:
        self.database, self.key, self.ledger = database, key, ledger
        with self._open() as db:
            db.execute(ENGINE_CALLS_TABLE)

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        with open_file(self.database) as db:
            yield db

    def recorded(self, engine: Any) -> Any:
        """A copy of a cloud engine that keeps its calls here; any other engine as it is."""
        if isinstance(engine, SubstituteEngine):
            outer = copy.copy(engine)
            outer.inner = self.recorded(engine.inner)
            return outer
        if not isinstance(engine, CloudEngine):
            return engine
        clone = copy.copy(engine)
        clone.transport = _RecordedTransport(self, engine.transport, engine.ledger or self.ledger)
        clone.ledger = None  # The transport writes the spend record, before the call.
        return clone

    def load(self, engine: str, digest: str) -> sqlite3.Row | None:
        with self._open() as db:
            return db.execute(
                "SELECT job_id, entry_id, result FROM engine_calls "
                "WHERE key=? AND engine=? AND input=?",
                (self.key, engine, digest),
            ).fetchone()

    def begin(self, engine: str, digest: str) -> str:
        entry_id = f"{self.key}:{engine}:{uuid.uuid4().hex[:8]}"
        with self._open() as db:
            db.execute(
                "INSERT OR REPLACE INTO engine_calls VALUES (?, ?, ?, NULL, ?, NULL, ?)",
                (self.key, engine, digest, entry_id, time.time()),
            )
        return entry_id

    def update(self, engine: str, digest: str, column: str, value: str) -> None:
        """Keep a job id or a result. A failure costs a second call after a restart, nothing now."""
        try:
            with self._open() as db:
                db.execute(
                    f"UPDATE engine_calls SET {column}=? WHERE key=? AND engine=? AND input=?",  # noqa: S608
                    (value, self.key, engine, digest),
                )
        except sqlite3.Error as exc:
            logger.warning("%s of %s could not be stored: %s", column, engine, type(exc).__name__)

    def entry_ids(self) -> list[str]:
        """The spend records of all cloud calls."""
        with self._open() as db:
            rows = db.execute(
                "SELECT entry_id FROM engine_calls WHERE key=? AND entry_id IS NOT NULL "
                "ORDER BY created_at",
                (self.key,),
            )
            return [row[0] for row in rows]

    def remember_own(self, pages: list[int]) -> None:
        """Which pages the own service was asked for; its charge is asked for with the same file."""
        with self._open() as db:
            db.execute(
                "INSERT OR REPLACE INTO engine_calls VALUES (?, ?, '', NULL, NULL, ?, ?)",
                (self.key, OWN_SERVICE, json.dumps(pages), time.time()),
            )

    def own_pages(self) -> list[int] | None:
        row = self.load(OWN_SERVICE, "")
        return json.loads(row["result"]) if row else None

    def forget(self) -> None:
        """The work is done; doing it again is a new decision and may pay again."""
        with self._open() as db:
            db.execute("DELETE FROM engine_calls WHERE key=?", (self.key,))


def forget_old_calls(database: Path, before: float) -> None:
    """Drop the calls of interrupted work that nobody took up again."""
    if database.is_file():
        with open_file(database) as db:
            db.execute(ENGINE_CALLS_TABLE)
            db.execute("DELETE FROM engine_calls WHERE created_at<?", (before,))


class _RecordedTransport:
    def __init__(self, calls: CloudCalls, inner: Any, ledger: SpendLedger | None) -> None:
        self.calls, self.inner, self.ledger = calls, inner, ledger

    def convert(self, pdf_path: Path, *, token: str, engine: str) -> CloudResult:
        calls = self.calls
        with Path(pdf_path).open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        row = calls.load(engine, digest)
        if row and row["result"]:
            stored = json.loads(row["result"])
            pages = stored["pages"]
            return CloudResult(
                stored["status"], pages and [tuple(page) for page in pages], stored["error"]
            )
        job_id = row["job_id"] if row else None
        entry_id = row["entry_id"] if job_id else calls.begin(engine, digest)
        # The vendors report no price, so the amount stays unknown.
        spent = {
            "engine": engine,
            "run_id": None,
            "pages": page_count(pdf_path),
            "estimate_usd": None,
            "actual_usd": None,
        }
        if self.ledger is not None:
            self.ledger.upsert(entry_id, {**spent, "status": "submitted"})
        resumable = {}
        if getattr(self.inner, "resumable", False):
            resumable = {
                "resume": job_id,
                "on_job_id": lambda job: calls.update(engine, digest, "job_id", job),
            }
        try:
            result = self.inner.convert(pdf_path, token=token, engine=engine, **resumable)
        except Exception as exc:  # noqa: BLE001 - as the engine would take it, but recorded
            result = CloudResult("error", None, CloudError.describe(exc))
        error = CloudError.sanitize(result.error) if result.error else None
        if self.ledger is not None:
            try:
                self.ledger.upsert(entry_id, {"status": str(result.status), "error": error})
            except Exception:
                # The text was read, and the row from before the call still names it.
                logger.exception("could not complete the spend record of %s", engine)
        stop = getattr(self.inner, "stop", None)
        stopped = stop is not None and stop()
        # Refused keys cost nothing and may be replaced; after a stop the job still runs.
        if result.status == "ok" or not (stopped or result.status == "auth_failed"):
            answer = {"status": result.status, "pages": result.pages, "error": error}
            calls.update(engine, digest, "result", json.dumps(answer))
        return CloudResult(result.status, result.pages, error)
