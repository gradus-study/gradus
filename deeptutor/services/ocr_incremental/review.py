"""Pages no engine could read: the review store.

A file with such pages is ingested anyway (page count unchanged, the page is an empty
``manual`` record); its gap pages are listed here.  Actions per page:

- ``accept_empty`` -> ``accepted_empty`` (terminal: an image page, nothing to read)
- ``retry``        -> ``retry_queued`` (re-OCR'd by ``IncrementalBatchRunner.run_retries``;
  success -> ``resolved``, failure -> back to ``needs_review``)
- ``replace``      -> ``awaiting_replacement`` (a replacement upload resolves the file)

The store holds names, paths, page numbers and states only; never a secret.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import threading
from typing import Any, Iterator, Protocol, Sequence
import uuid

PAGE_STATES = ("needs_review", "retry_queued", "awaiting_replacement", "accepted_empty", "resolved")
PENDING_STATES = ("needs_review", "retry_queued", "awaiting_replacement")
ACTIONS = {"accept_empty": "accepted_empty", "retry": "retry_queued", "replace": "awaiting_replacement"}

SCHEMA = "ocr_review"
VERSION = 1


class ReviewStateError(Exception):
    """The page is not in a state that allows the requested change."""


class _Clock(Protocol):
    def now(self) -> float: ...


def _key(kb_name: str, file_id: str) -> str:
    return f"{kb_name}\x00{file_id}"


class ReviewStore:
    def __init__(self, path: Path, *, clock: _Clock) -> None:
        self._path = Path(path)
        self._clock = clock
        self._tlock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path

    # ------------------------------------------------------------------ storage

    @contextmanager
    def _locked(self, write: bool) -> Iterator[dict[str, Any]]:
        with self._tlock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._path.with_name(self._path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                data = self._load()
                yield data
                if write:
                    self._save(data)
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

    def _load(self) -> dict[str, Any]:
        if not self._path.is_file():
            return {"schema": SCHEMA, "version": VERSION, "files": {}}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if data.get("schema") != SCHEMA or data.get("version") != VERSION:
                raise ValueError("unexpected schema/version")
            if not isinstance(data.get("files"), dict):
                raise ValueError("files must be an object")
        except (OSError, ValueError, AttributeError) as exc:
            raise RuntimeError(f"review store {self._path} is unreadable: {exc}") from exc
        return data

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self._path.with_name(f".{self._path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=1, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self._path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------ writes

    def add_gaps(
        self,
        kb_name: str,
        file_id: str,
        sha256: str,
        name: str,
        source_pdf: str,
        pages: Sequence[int],
        *,
        meta: dict | None = None,
    ) -> None:
        """Register gap pages as ``needs_review`` (idempotent; an accepted page stays accepted)."""
        now = float(self._clock.now())
        with self._locked(write=True) as data:
            entry = data["files"].setdefault(
                _key(kb_name, file_id),
                {"kb_name": kb_name, "file_id": file_id, "pages": {}, "created_at": now},
            )
            entry.update({"sha256": sha256, "name": name, "source_pdf": str(source_pdf), "updated_at": now})
            if meta:
                entry["meta"] = {k: v for k, v in dict(meta).items() if isinstance(k, str)}
            for page in pages:
                row = entry["pages"].get(str(int(page)))
                if row is None or row.get("state") == "resolved":
                    entry["pages"][str(int(page))] = {"state": "needs_review", "updated_at": now}

    def act(self, kb_name: str, file_id: str, page: int, action: str, *, identity: str | None = None) -> dict:
        if action not in ACTIONS:
            raise ValueError(f"unknown action {action!r}; expected one of {', '.join(ACTIONS)}")
        with self._locked(write=True) as data:
            entry = data["files"].get(_key(kb_name, file_id))
            if entry is not None and not self._same_kb(entry, identity):
                raise KeyError(f"no review entry for file {file_id}")
            row = self._page(data, kb_name, file_id, page)
            if row["state"] != "needs_review":
                raise ReviewStateError(f"page {page} is {row['state']}, not needs_review")
            row["state"] = ACTIONS[action]
            row["updated_at"] = float(self._clock.now())
            row.pop("error", None)
            return {"page": int(page), "state": row["state"]}

    def resolve(self, kb_name: str, file_id: str, page: int, *, ok: bool, error: str | None = None) -> None:
        with self._locked(write=True) as data:
            row = self._page(data, kb_name, file_id, page)
            if row["state"] != "retry_queued":
                raise ReviewStateError(f"page {page} is {row['state']}, not retry_queued")
            row["state"] = "resolved" if ok else "needs_review"
            row["updated_at"] = float(self._clock.now())
            if ok or not error:
                row.pop("error", None)
            else:
                row["error"] = str(error)[:500]

    def fail_retry(self, kb_name: str, file_id: str, error: str) -> int:
        """Every ``retry_queued`` page of the file goes back to ``needs_review`` with ``error``."""
        with self._locked(write=True) as data:
            entry = data["files"].get(_key(kb_name, file_id))
            if entry is None:
                return 0
            count = 0
            for row in entry["pages"].values():
                if row.get("state") == "retry_queued":
                    row.update({"state": "needs_review", "error": str(error)[:500],
                                "updated_at": float(self._clock.now())})
                    count += 1
            return count

    def drop_kb(self, kb_name: str) -> int:
        """Forget every entry of a deleted KB."""
        with self._locked(write=True) as data:
            keys = [k for k, e in data["files"].items() if e.get("kb_name") == kb_name]
            for key in keys:
                del data["files"][key]
            return len(keys)

    def drop_file(self, kb_name: str, file_id: str) -> None:
        """Forget the entry of a deleted document."""
        if self._path.is_file():
            with self._locked(write=True) as data:
                data["files"].pop(_key(kb_name, file_id), None)

    def note_replacement_excluded(
        self, kb_name: str, file_id: str, reason: str, *, replaced_by: str | None = None
    ) -> bool:
        """A replacement upload of ``file_id`` was excluded: the old document stays and its
        entry keeps its page states (still ``awaiting_replacement``); ``replacement_error`` says why."""
        with self._locked(write=True) as data:
            entry = data["files"].get(_key(kb_name, file_id))
            if entry is None:
                return False
            entry["replacement_error"] = str(reason)[:500]
            if replaced_by:
                entry["replacement_error_file_id"] = replaced_by
            entry["replacement_error_at"] = float(self._clock.now())
            return True

    def resolve_replaced(self, kb_name: str, file_id: str, *, replaced_by: str | None = None) -> int:
        """A replacement file was ingested: every open page of ``file_id`` becomes ``resolved``."""
        with self._locked(write=True) as data:
            entry = data["files"].get(_key(kb_name, file_id))
            if entry is None:
                return 0
            now = float(self._clock.now())
            count = 0
            for row in entry["pages"].values():
                if row.get("state") in PENDING_STATES:
                    row["state"] = "resolved"
                    row["updated_at"] = now
                    count += 1
            if replaced_by:
                entry["replaced_by"] = replaced_by
            for key in ("replacement_error", "replacement_error_file_id", "replacement_error_at"):
                entry.pop(key, None)
            return count

    # ------------------------------------------------------------------ reads

    @staticmethod
    def _page(data: dict[str, Any], kb_name: str, file_id: str, page: int) -> dict[str, Any]:
        entry = data["files"].get(_key(kb_name, file_id))
        if entry is None:
            raise KeyError(f"no review entry for file {file_id}")
        try:
            row = entry["pages"][str(int(page))]
        except (KeyError, TypeError, ValueError):
            raise KeyError(f"file {file_id} has no gap page {page}") from None
        return row

    @staticmethod
    def _pages(entry: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for p, row in sorted(entry["pages"].items(), key=lambda item: int(item[0])):
            item = {"page": int(p), "state": row["state"]}
            if row.get("error"):
                item["error"] = row["error"]  # only when a retry or re-index failed
            out.append(item)
        return out

    @staticmethod
    def _same_kb(entry: dict[str, Any], identity: str | None) -> bool:
        """``identity`` (the KB's creation stamp) guards against a deleted and recreated KB of the
        same name: an entry recorded for another identity is not shown or acted on."""
        stored = (entry.get("meta") or {}).get("kb_identity")
        return identity is None or stored in (None, "") or stored == identity

    def files(self, kb_name: str, *, identity: str | None = None) -> list[dict]:
        with self._locked(write=False) as data:
            rows = [
                {
                    "file_id": entry["file_id"],
                    "name": entry.get("name"),
                    "sha256": entry.get("sha256"),
                    "pages": self._pages(entry),
                    # only present after an excluded replacement, so other rows are unchanged
                    **({"replacement_error": entry["replacement_error"]} if entry.get("replacement_error") else {}),
                }
                for entry in data["files"].values()
                if entry.get("kb_name") == kb_name
                and self._same_kb(entry, identity)
                and any(r.get("state") in PENDING_STATES for r in entry["pages"].values())
            ]
        return sorted(rows, key=lambda r: r["file_id"])

    def entry(self, kb_name: str, file_id: str, *, identity: str | None = None) -> dict | None:
        with self._locked(write=False) as data:
            entry = data["files"].get(_key(kb_name, file_id))
            if entry is None or not self._same_kb(entry, identity):
                return None
            return json.loads(json.dumps(entry))

    def pending_retries(self, kb_name: str | None = None) -> list[dict]:
        with self._locked(write=False) as data:
            out = []
            for entry in data["files"].values():
                if kb_name is not None and entry.get("kb_name") != kb_name:
                    continue
                pages = sorted(int(p) for p, r in entry["pages"].items() if r.get("state") == "retry_queued")
                if not pages:
                    continue
                out.append(
                    {
                        "kb_name": entry["kb_name"],
                        "file_id": entry["file_id"],
                        "sha256": entry.get("sha256"),
                        "name": entry.get("name"),
                        "source_pdf": entry.get("source_pdf"),
                        "pages": pages,
                    }
                )
        return sorted(out, key=lambda r: (r["kb_name"], r["file_id"]))
