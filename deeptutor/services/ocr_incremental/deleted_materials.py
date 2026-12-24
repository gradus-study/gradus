# MIT-licensed project file (not derived from DeepTutor sources).
"""Remove the OCR records of materials that are no longer in any library.

A queue row and its review entry belong to one document of one library. An OCR result
(``work/<sha16>/``) belongs to a content and may serve several libraries, so it stays while any of
them holds that content or any unfinished row still needs it. Every decision is made from the
current state, so an interrupted run is simply repeated.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil

from deeptutor.services.rag.student_storage import StorageUnreadable, is_directory

from .adopt import _sha_lock
from .kb_hashes import kb_content_hashes, stream_sha256
from .queue import IncrementalQueue, QueuedFile, SavedQueue
from .review import ReviewStore

#: Looking for a content in every library is slow; an answer "still used" holds this long.
_STILL_USED_S = 24 * 3600.0


@dataclass(slots=True)
class DeletedMaterials:
    """Records without a document; ``results`` are directories below ``work/``."""

    rows: list[QueuedFile] = field(default_factory=list)
    results: list[Path] = field(default_factory=list)
    #: Why a part could not be searched. ``rows`` is then still right but may be incomplete, and
    #: ``results`` is empty.
    unreadable: OSError | None = None


def contents_in(kb_dir: Path, wanted: set[str]) -> set[str]:
    """Which of the ``wanted`` sha256 values the library holds, in any folder. Reads files.

    Raises OSError if a part of the library cannot be read and might hold one of them.
    """
    raw = kb_dir / "raw"
    if not is_directory(raw):
        return set()
    os.listdir(raw)  # Raises if unreadable; the readers below would report an empty library.
    recorded = kb_content_hashes(kb_dir)
    found = wanted & set(recorded.values())
    if found != wanted:
        # Files in folders, or placed but not indexed yet, have no record.
        for path in _files_below(raw):
            if path.relative_to(raw).as_posix() not in recorded:
                found |= wanted & {stream_sha256(path)}
    return found


def _files_below(directory: Path) -> Iterator[Path]:
    for name in sorted(os.listdir(directory)):
        path = directory / name
        if not is_directory(path):
            if path.is_file():
                yield path
        elif path.is_symlink():
            # It may lead to another disk or in a circle; neither is searched.
            raise StorageUnreadable("it contains a link to a folder")
        else:
            yield from _files_below(path)


def _unsearched(place: str, exc: OSError) -> StorageUnreadable:
    """Names no path: it may hold names the student chose."""
    reason = str(exc) if isinstance(exc, StorageUnreadable) else type(exc).__name__
    return StorageUnreadable(f"A library of {place} cannot be searched: {reason}")


def _is_in_use(root: Path) -> bool:
    """Whether ``root`` holds libraries, or their register; an empty mount point does not."""
    if not is_directory(root):
        return False
    return (root / "kb_config.json").is_file() or any(
        not name.startswith(".") and name != "lost+found" and is_directory(root / name)
        for name in os.listdir(root)
    )


class DeletedMaterialCleanup:
    """Finds and removes such records.

    ``libraries`` lists every library directory there is, with words for whose it is.
    """

    def __init__(
        self,
        queue: IncrementalQueue | SavedQueue,
        review: ReviewStore,
        work_root: Path,
        libraries: Callable[[], Mapping[Path, str]],
        now: Callable[[], float],
    ) -> None:
        self._queue, self._review, self._libraries = queue, review, libraries
        self._work_root, self._now = work_root, now
        self._used_at: dict[str, float] = {}

    def find(self, kb_name: str | None = None) -> DeletedMaterials:
        """Without ``kb_name``, the records of all libraries and results without any row.

        Changes nothing. A library that cannot be read is never taken for empty.
        """
        try:
            # Listed before anything is read, to notice a library that moves meanwhile.
            libraries: Mapping[Path, str] | OSError = self._libraries()
        except OSError as exc:
            libraries = exc
        rows, unreadable = self._rows_without_document(
            kb_name, {} if isinstance(libraries, OSError) else libraries
        )
        if unreadable and isinstance(libraries, OSError):
            unreadable = libraries  # It says whose storage it is.
        gone = {row.file_id for row in rows}
        needed = {
            row.sha256[:16]
            for row in self._queue.list_files()
            if row.file_id not in gone and row.state != "excluded"
        }
        dropped = {row.sha256[:16] for row in rows}
        books: dict[str, Path] = {}
        if self._work_root.is_dir():
            for book in self._work_root.iterdir():
                if book.name.startswith(".") or not book.is_dir() or book.name in needed:
                    continue
                sha = self._content_of(book)
                if sha and (book.name in dropped or (kb_name is None and self._is_ours(book))):
                    books[sha] = book
        try:
            results = self._without_library(books, libraries, deleted_now=kb_name is not None)
        except OSError as exc:
            return DeletedMaterials(rows, [], unreadable or exc)
        return DeletedMaterials(rows, [] if unreadable else results, unreadable)

    def run(self, kb_name: str | None = None) -> list[str]:
        """Remove what :meth:`find` returns; the names of the removed records.

        Raises afterwards if something could not be searched, so that it is reported.
        """
        found = self.find(kb_name)
        # The results first: a row left behind by a crash leads the next run to its result.
        removed = []
        gone = {row.file_id for row in found.rows}
        for book in found.results:
            with _sha_lock(self._work_root, book.name, wait=False) as owned:
                # In use right now, or uploaded again since the search, perhaps finished already.
                # The hourly cleanup looks at it again.
                if not owned or any(
                    row.sha256[:16] == book.name
                    and row.file_id not in gone
                    and row.state != "excluded"
                    for row in self._queue.list_files()
                ):
                    continue
                # Renamed first, so that no reader finds half a result.
                trash = self._work_root / ".work" / f"deleted-{book.name}"
                trash.parent.mkdir(parents=True, exist_ok=True)
                shutil.rmtree(trash, ignore_errors=True)
                os.replace(book, trash)
            shutil.rmtree(trash, ignore_errors=True)
            removed.append(f"work/{book.name}")
        for row in found.rows:
            self._review.drop_file(row.kb_name, row.file_id)
        removed += self._queue.forget(row.file_id for row in found.rows)
        if found.unreadable:
            raise found.unreadable
        return removed

    def _rows_without_document(
        self, kb_name: str | None, libraries: Mapping[Path, str]
    ) -> tuple[list[QueuedFile], OSError | None]:
        by_library: dict[Path, list[QueuedFile]] = {}
        for row in self._queue.list_files(kb_name):
            if (row.state == "ingested" or row.in_library) and row.base_dir:
                kb_dir = Path(row.base_dir) / (row.kb_ref or row.kb_name)
                by_library.setdefault(kb_dir, []).append(row)
        gone: list[QueuedFile] = []
        unreadable = None
        for kb_dir, rows in by_library.items():
            try:
                if not _is_in_use(kb_dir.parent):
                    continue  # An unmounted disk is not a deletion.
                if is_directory(kb_dir) and not is_directory(kb_dir / "raw"):
                    continue  # Neither is a library whose files are away.
                held = contents_in(kb_dir, {row.sha256 for row in rows})
            except OSError as exc:
                unreadable = unreadable or _unsearched(libraries.get(kb_dir, "an account"), exc)
                continue
            for row in rows:
                # A near duplicate was not stored; it stands for the document it repeats.
                original = kb_dir / "raw" / row.duplicate_of if row.duplicate_of else None
                if row.sha256 not in held and not (original and original.is_file()):
                    gone.append(row)
        return gone, unreadable

    def _content_of(self, book: Path) -> str | None:
        sha = self._meta(book).get("sha256")
        return sha if isinstance(sha, str) and sha.startswith(book.name) else None

    def _is_ours(self, book: Path) -> bool:
        """False for a result an administrator supplied; its source has no library yet."""
        sources = self._meta(book).get("adopted_from") or []
        scratch = (self._work_root / ".work").resolve()
        return all(Path(source).resolve().is_relative_to(scratch) for source in sources)

    @staticmethod
    def _meta(book: Path) -> dict:
        try:
            meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return meta if isinstance(meta, dict) else {}

    def _without_library(
        self, books: dict[str, Path], libraries: Mapping[Path, str] | OSError, *, deleted_now: bool
    ) -> list[Path]:
        now = self._now()
        self._used_at = {
            sha: at
            for sha, at in self._used_at.items()
            if now - at < _STILL_USED_S and sha in books
        }
        wanted = set(books) if deleted_now else books.keys() - self._used_at.keys()
        if not wanted:
            return []
        if isinstance(libraries, OSError):
            raise libraries
        if not libraries and not deleted_now:
            return []  # No library at all is more likely a wrong path than a deletion.
        for kb_dir, place in libraries.items():
            try:
                used = contents_in(kb_dir, wanted)
            except OSError as exc:
                raise _unsearched(place, exc) from None
            self._used_at.update(dict.fromkeys(used, now))
            wanted -= used
        if wanted and self._libraries().keys() != libraries.keys():
            # A moved library may have escaped the search; the next run looks again.
            raise StorageUnreadable("The libraries changed during the search")
        return [books[sha] for sha in sorted(wanted)]
