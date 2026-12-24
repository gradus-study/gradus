"""Spend ledger for ``ocr_serving`` invocations.

One entry per invocation: ``run_id``, ``pages``, ``estimate_usd``, ``actual_usd`` (the
``ocr_serving`` run summary keys), ``status`` and the UTC ``day``.  The ledger only records; there
is no daily or monthly limit.  The per-invocation guards stay in ``ocr_serving``
(``--max-usd``, ``--max-usd-worst``).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import threading
from typing import Any, Iterator, Protocol
import uuid

SCHEMA = "ocr_spend"
VERSION = 1


class _Clock(Protocol):
    def now(self) -> float: ...


class SpendLedger:
    def __init__(self, path: Path, *, clock: _Clock) -> None:
        self._path = Path(path)
        self._clock = clock
        self._tlock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._tlock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._path.with_name(self._path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

    def _load(self) -> list[dict[str, Any]]:
        if not self._path.is_file():
            return []
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if data.get("schema") != SCHEMA or data.get("version") != VERSION:
                raise ValueError("unexpected schema/version")
            entries = data["entries"]
            if not isinstance(entries, list):
                raise ValueError("entries must be a list")
        except (OSError, ValueError, KeyError, AttributeError) as exc:
            raise RuntimeError(f"spend ledger {self._path} is unreadable: {exc}") from exc
        return [dict(e) for e in entries if isinstance(e, dict)]

    def record(self, entry: dict) -> None:
        row = dict(entry)
        stamp = datetime.fromtimestamp(float(self._clock.now()), tz=timezone.utc)
        row["day"] = stamp.date().isoformat()
        row.setdefault("recorded_at", stamp.replace(microsecond=0).isoformat().replace("+00:00", "Z"))
        with self._locked():
            entries = self._load()
            entries.append(row)
            self._write(entries)

    def upsert(self, entry_id: str, fields: dict, *, drop: tuple[str, ...] = ()) -> None:
        """Merge ``fields`` into the entry ``entry_id`` (and remove the keys in ``drop``), or
        append it as a new entry when there is none: one row per invocation that is written
        before the call starts and completed when it ends."""
        with self._locked():
            entries = self._load()
            for row in entries:
                if row.get("entry_id") == entry_id:
                    row.update(fields)
                    for key in drop:
                        row.pop(key, None)
                    break
            else:
                row = {"entry_id": entry_id, **fields}
                stamp = datetime.fromtimestamp(float(self._clock.now()), tz=timezone.utc)
                row["day"] = stamp.date().isoformat()
                row.setdefault(
                    "recorded_at", stamp.replace(microsecond=0).isoformat().replace("+00:00", "Z")
                )
                for key in drop:
                    row.pop(key, None)
                entries.append(row)
            self._write(entries)

    def resolve(self, entry_id: str, reason: str) -> bool:
        """Drop ``reason`` from the ``reconcile`` reasons of the entry ``entry_id``; when none is
        left, ``needs_reconcile`` goes too.  Returns whether an entry changed."""
        with self._locked():
            entries = self._load()
            changed = False
            for row in entries:
                reasons = row.get("reconcile")
                if row.get("entry_id") != entry_id or not isinstance(reasons, list):
                    continue
                if reason not in reasons:
                    continue
                left = [r for r in reasons if r != reason]
                if left:
                    row["reconcile"] = left
                else:
                    row.pop("reconcile", None)
                    row.pop("needs_reconcile", None)
                changed = True
            if changed:
                self._write(entries)
            return changed

    def _write(self, entries: list[dict]) -> None:
        payload = {"schema": SCHEMA, "version": VERSION, "entries": entries}
        tmp = self._path.with_name(f".{self._path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=1)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self._path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def entries(self) -> list[dict]:
        with self._locked():
            return self._load()
