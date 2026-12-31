# MIT-licensed project file (not derived from DeepTutor sources).
"""Where each account stopped reading in each book.

The records only bring a student back to a page. They say nothing about what the
student has learned, so explanation and academic affairs do not get them.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
import sqlite3
import time

from deeptutor.services.kb_catalog.books import BookCatalog, BookItem, CatalogRequest, OcrQueue

# Device clocks are often a few seconds fast. Two quick page turns that arrive in
# the wrong order can only be told apart if such times are kept as they are.
_CLOCK_SKEW_SECONDS = 60

# Opening a book waits for its position, and works without one.
_READ_TIMEOUT_SECONDS = 1


@dataclass(frozen=True, slots=True)
class ReadingPosition:
    """A physical page, counted from 1, and when the student turned to it (Unix seconds)."""

    page: int
    read_at: float


@dataclass(frozen=True, slots=True)
class RecentBook:
    item: BookItem
    position: ReadingPosition


class ReadingPositions:
    """The reading positions of one account.

    Call it in the account's own context. Only :meth:`recent` checks access; before
    :meth:`save`, the caller checks that the account can open the book.
    """

    def __init__(self, *, user_id: str, is_admin: bool) -> None:
        self.user_id = user_id
        self.is_admin = is_admin

    def recent(self, limit: int) -> list[RecentBook]:
        """The books read last, newest first, that the account can open now.

        Records of other books are kept: a book or the right to read it can come back.

        Raises:
            AccessError: 503 when it is undecided what the account may read.
        """
        with _database(timeout=_READ_TIMEOUT_SECONDS) as db:
            rows = db.execute(
                """SELECT kb_id, document_id, page, read_at, size, sha256 FROM reading_positions
                   WHERE user_id = ? ORDER BY read_at DESC""",
                (self.user_id,),
            ).fetchall()
        if not rows:
            return []
        lasting = {kb_id: self._lasting_id(kb_id) for kb_id in {row[0] for row in rows}}
        catalog = BookCatalog(
            is_admin=self.is_admin, user_id=self.user_id, request=CatalogRequest()
        )
        names = {kb_id.rsplit(":kb:", 1)[-1] for kb_id in lasting.values()}
        libraries = {
            self._lasting_id(library.kb_id): library for library in catalog.visible_libraries(names)
        }
        queue = OcrQueue.snapshot_all()
        books: list[RecentBook] = []
        seen: set[tuple[str, str]] = set()
        for kb_id, document_id, page, read_at, *file in rows:
            if len(books) == limit:
                break
            book = (lasting[kb_id], document_id)
            library = libraries.get(book[0])
            if library is None or book in seen:
                continue
            _, item = catalog.document(library, document_id, queue.get(library.queue_key, []))
            if item is not None and item.document_key and _is_file_of(item, *file):
                seen.add(book)
                books.append(RecentBook(item, ReadingPosition(page, read_at)))
        return books

    def of(self, item: BookItem) -> ReadingPosition | None:
        """The position in one book, or ``None`` when there is no record."""
        with _database(timeout=_READ_TIMEOUT_SECONDS) as db:
            rows = db.execute(
                """SELECT kb_id, page, read_at, size, sha256 FROM reading_positions
                   WHERE user_id = ? AND document_id = ? ORDER BY read_at DESC""",
                (self.user_id, item.document_id),
            ).fetchall()
        wanted = self._lasting_id(item.kb_id)
        for kb_id, page, read_at, *file in rows:
            if self._lasting_id(kb_id) == wanted and _is_file_of(item, *file):
                return ReadingPosition(page, read_at)
        return None

    def save(self, item: BookItem, *, page: int, read_at: float) -> ReadingPosition:
        """Record a page unless a later reading is known; returns the position that holds."""
        now = time.time()
        if read_at > now + _CLOCK_SKEW_SECONDS:
            read_at = now
        if not item.document_id:
            raise ValueError("A reading position requires a registered document id.")
        book = (self.user_id, self._lasting_id(item.kb_id), item.document_id)
        with _database() as db:
            db.execute("BEGIN IMMEDIATE")
            known = db.execute(
                """SELECT read_at, size, sha256 FROM reading_positions
                   WHERE user_id = ? AND kb_id = ? AND document_id = ?""",
                book,
            ).fetchone()
            if known is None or read_at > known[0] or not _is_file_of(item, *known[1:]):
                db.execute(
                    "INSERT OR REPLACE INTO reading_positions VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (*book, page, read_at, item.size, item.sha256),
                )
        return self.of(item) or ReadingPosition(page, read_at)

    def clear(self, kb_id: str, document_id: str) -> None:
        """Forget one book, whether or not the account can still open it."""
        wanted = self._lasting_id(kb_id)
        with _database() as db:
            stored = db.execute(
                "SELECT kb_id FROM reading_positions WHERE user_id = ? AND document_id = ?",
                (self.user_id, document_id),
            ).fetchall()
            db.executemany(
                """DELETE FROM reading_positions
                   WHERE user_id = ? AND kb_id = ? AND document_id = ?""",
                [
                    (self.user_id, row[0], document_id)
                    for row in stored
                    if self._lasting_id(row[0]) == wanted
                ],
            )

    def _lasting_id(self, kb_id: str) -> str:
        """One id for a library, from every workspace and after it was moved.

        The catalogue names the account's own libraries in several ways, depending on
        the workspace and on whether that workspace limits its libraries.
        """
        from deeptutor.multi_user.models import LOCAL_ADMIN_ID
        from deeptutor.services.workspace.context import current_workspace_id
        from deeptutor.services.workspace.knowledge import canonical_kb_id, qualified_kb_id

        owner = f"account:{LOCAL_ADMIN_ID if self.is_admin else self.user_id}:"
        if kb_id.startswith("user:kb:"):
            kb_id = qualified_kb_id(kb_id.removeprefix("user:kb:"), current_workspace_id())
        elif self.is_admin and kb_id.startswith("admin:kb:"):
            kb_id = qualified_kb_id(kb_id.removeprefix("admin:kb:"))
        elif kb_id.startswith(owner + "workspace:"):
            kb_id = kb_id.removeprefix(owner)
        elif kb_id.startswith(owner + "kb:"):
            kb_id = qualified_kb_id(kb_id.removeprefix(owner + "kb:"))
        return canonical_kb_id(kb_id)


def _is_file_of(item: BookItem, size: int, sha256: str) -> bool:
    """Whether a record was made in the file the book has now, not in another of its name.

    A file has no digest until it is processed, so the size decides as well.
    """
    return size == item.size and (not sha256 or not item.sha256 or sha256 == item.sha256)


def forget_account(user_id: str, _occurred_at: str) -> None:
    """Delete a deleted account's positions."""
    with _database() as db:
        db.execute("DELETE FROM reading_positions WHERE user_id = ?", (user_id,))


@contextmanager
def _database(*, timeout: float = 15) -> Iterator[sqlite3.Connection]:
    """One transaction on the store of all accounts.

    Administrators share one storage directory, so the records are told apart by
    account id here instead of lying in each account's directory.
    """
    from deeptutor.multi_user import paths
    from deeptutor.utils.secret_files import ensure_private_directory, ensure_private_file

    path = paths.SYSTEM_ROOT / "reading" / "positions.sqlite3"
    ensure_private_directory(path.parent)
    with closing(sqlite3.connect(path, timeout=timeout)) as db, db:
        ensure_private_file(path)
        db.execute(
            """CREATE TABLE IF NOT EXISTS reading_positions (
                   user_id TEXT NOT NULL,
                   kb_id TEXT NOT NULL,
                   document_id TEXT NOT NULL,
                   page INTEGER NOT NULL,
                   read_at REAL NOT NULL,
                   size INTEGER NOT NULL,
                   sha256 TEXT NOT NULL,
                   PRIMARY KEY (user_id, kb_id, document_id)
               )"""
        )
        yield db
