"""Ownership and stable original locations for conversation materials."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
from typing import Iterator, Protocol
from uuid import uuid4

from deeptutor.access.account import current_principal
from deeptutor.knowledge.metadata import MetadataReadError, read_library_metadata
from deeptutor.multi_user.paths import get_account_path_service
from deeptutor.services.file_io import atomic_write_json, shared_path_lock
from deeptutor.services.rag.unsent_uploads import UnsentUpload, UnsentUploads
from deeptutor.services.workspace.context import current_workspace_id


def _run_async(factory):
    """Run a service call from sync cleanup, including when called in an event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(factory())
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(lambda: asyncio.run(factory())).result()


class DeletionScope(Protocol):
    """The identity supplied by the conversation notification publisher."""

    user_id: str
    workspace_id: str


class DeletedConversation(DeletionScope, Protocol):
    session_id: str


def catalog_root() -> Path:
    """Account-owned evidence storage, independent of the selected workspace."""
    from urllib.parse import quote

    return (
        get_account_path_service().workspace_root
        / "evidence"
        / f"account-{quote(current_principal().user_id, safe='')}"
    )


@contextmanager
def catalog() -> Iterator[sqlite3.Connection]:
    """Serialize ownership changes, including their original-file operations."""
    root = catalog_root()
    root.mkdir(parents=True, exist_ok=True)
    with shared_path_lock(root / "catalog"):
        db = sqlite3.connect(root / "attachments.sqlite")
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS libraries (
                    library_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                    session_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    access_list TEXT NOT NULL,
                    UNIQUE(owner_id, session_id, workspace_id))""")
                db.execute("""CREATE TABLE IF NOT EXISTS documents (
                    document_id TEXT PRIMARY KEY, library_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    workspace_id TEXT NOT NULL, filename TEXT NOT NULL,
                    mime_type TEXT NOT NULL, size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL, vector_enabled INTEGER NOT NULL CHECK(vector_enabled=0),
                    original_path TEXT NOT NULL, saved_reference TEXT)""")
                db.execute("""CREATE TABLE IF NOT EXISTS deleted_conversations (
                    owner_id TEXT, session_id TEXT, workspace_id TEXT,
                    PRIMARY KEY(owner_id, session_id, workspace_id))""")
                db.execute("""CREATE TABLE IF NOT EXISTS move_intents (
                    document_id TEXT PRIMARY KEY, source_label TEXT, target_label TEXT,
                    snapshot TEXT NOT NULL)""")
                recover_moves(db)
                yield db
        finally:
            db.close()


def begin_move(
    db: sqlite3.Connection,
    document_id: str,
    source: str,
    target: str,
    original: Path,
    destination: Path,
    metadata_file: Path,
    metadata: dict,
    indexed: bool,
) -> None:
    """Persist the compensation data before touching the service or original."""
    material = destination.relative_to(metadata_file.parent / "raw").as_posix()
    maps = {
        "library_search_documents": material,
        "adders": material,
        "attachment_saves": document_id,
        "document_settings": document_id,
    }
    db.execute(
        "INSERT INTO move_intents VALUES (?, ?, ?, ?)",
        (
            document_id,
            source,
            target,
            json.dumps(
                {
                    "original": str(original),
                    "destination": str(destination),
                    "metadata_file": str(metadata_file),
                    "material": material,
                    "indexed": indexed,
                    "entries": {key: metadata.get(key, {}).get(item) for key, item in maps.items()},
                    "present": [key for key in (*maps, "unfinished_files") if key in metadata],
                }
            ),
        ),
    )
    db.commit()


def recover_moves(db: sqlite3.Connection) -> None:
    """Roll interrupted moves back before exposing the catalog; failures remain retryable."""
    from deeptutor.services.rag.library_search_client import from_env

    for document_id, source, target, snapshot in db.execute(
        "SELECT * FROM move_intents"
    ).fetchall():
        saved = json.loads(snapshot)
        if saved["indexed"]:
            client = from_env()
            if _run_async(lambda: client.contains_document(target, document_id)):
                _run_async(
                    lambda: client.move_document(
                        {
                            "schema_version": "lib.move_document.v1",
                            "document_key": document_id,
                            "source_library_id": target,
                            "target_library_id": source,
                        }
                    )
                )
        original, destination = Path(saved["original"]), Path(saved["destination"])
        if destination.exists() and not original.exists():
            original.parent.mkdir(parents=True, exist_ok=True)
            os.rename(destination, original)
        metadata_file = Path(saved["metadata_file"])
        with shared_path_lock(metadata_file):
            metadata = read_library_metadata(metadata_file)
            for key, item in {
                "library_search_documents": saved["material"],
                "adders": saved["material"],
                "attachment_saves": document_id,
                "document_settings": document_id,
            }.items():
                mapping = metadata.get(key, {})
                prior = saved["entries"][key]
                if prior is None:
                    mapping.pop(item, None)
                else:
                    mapping[item] = prior
                if mapping or key in saved["present"]:
                    metadata[key] = mapping
                else:
                    metadata.pop(key, None)
            if "unfinished_files" in metadata:
                metadata["unfinished_files"] = [
                    name for name in metadata["unfinished_files"] if name != saved["material"]
                ]
                if not metadata["unfinished_files"] and "unfinished_files" not in saved["present"]:
                    metadata.pop("unfinished_files")
            atomic_write_json(metadata_file, metadata)
        db.execute("DELETE FROM move_intents WHERE document_id=?", (document_id,))
        db.commit()


def register_original(
    db: sqlite3.Connection,
    session_id: str,
    document_id: str,
    filename: str,
    mime_type: str,
    size_bytes: int,
    sha256: str,
    path: Path,
) -> None:
    """Attach one original inside the caller's catalog transaction."""
    owner, workspace = current_principal().user_id, current_workspace_id()
    if db.execute(
        "SELECT 1 FROM deleted_conversations WHERE owner_id=? AND session_id=? AND workspace_id=?",
        (owner, session_id, workspace),
    ).fetchone():
        raise FileNotFoundError("Attachment not found")
    row = db.execute(
        "SELECT library_id FROM libraries WHERE owner_id=? AND session_id=? AND workspace_id=?",
        (owner, session_id, workspace),
    ).fetchone()
    label = row[0] if row else str(uuid4())
    if row is None:
        db.execute(
            "INSERT INTO libraries VALUES (?, ?, ?, ?, ?)",
            (label, owner, session_id, workspace, json.dumps([owner])),
        )
    db.execute(
        "INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL)",
        (
            document_id,
            label,
            owner,
            session_id,
            workspace,
            filename,
            mime_type,
            size_bytes,
            sha256,
            str(path),
        ),
    )


def owned_document(session_id: str, document_id: str) -> dict | None:
    """Return an owned reference; missing and foreign references are indistinguishable."""
    with catalog() as db:
        row = db.execute(
            "SELECT d.* FROM documents d WHERE d.document_id=? AND d.owner_id=? "
            "AND d.session_id=? AND d.workspace_id=? "
            "AND (d.saved_reference IS NOT NULL OR EXISTS ("
            "SELECT 1 FROM libraries l WHERE l.library_id=d.library_id "
            "AND l.owner_id=d.owner_id AND l.session_id=d.session_id "
            "AND l.workspace_id=d.workspace_id AND l.access_list=?))",
            (
                document_id,
                current_principal().user_id,
                session_id,
                current_workspace_id(),
                json.dumps([current_principal().user_id]),
            ),
        ).fetchone()
        return dict(row) if row else None


def saved_document(document_id: str) -> dict | None:
    """Return the evidence-owned saved reference for an id, if one exists."""
    with catalog() as db:
        row = db.execute(
            "SELECT * FROM documents WHERE document_id=? AND saved_reference IS NOT NULL",
            (document_id,),
        ).fetchone()
        return dict(row) if row else None


def conversation_documents(session_id: str) -> list[dict]:
    """List this conversation's owned documents, including ones moved to 我的资料 (own materials).

    The evidence catalog, not message history, records membership. Saved documents whose
    originals have since been deleted no longer belong to the searchable conversation.
    """
    with catalog() as db:
        ids = db.execute(
            "SELECT document_id FROM documents WHERE owner_id=? AND session_id=? "
            "AND workspace_id=? ORDER BY rowid DESC",
            (current_principal().user_id, session_id, current_workspace_id()),
        ).fetchall()
        return [
            row
            for (document_id,) in ids
            if (row := owned_document(session_id, document_id))
            and (
                not row["saved_reference"]
                or resolve_attachment_original(session_id, document_id, row["filename"]) is not None
            )
        ]


def claim_uploads(
    uploads: UnsentUploads,
    session_id: str,
    placed: list[tuple[UnsentUpload, Path]],
) -> list[str]:
    """Claim a message's uploads together under the evidence catalog lock, without service IO."""
    with catalog() as db:
        gone = uploads.claim({upload.upload_id: path for upload, path in placed})
        if gone:
            return gone
        try:
            for upload, path in placed:
                register_original(
                    db,
                    session_id,
                    upload.upload_id,
                    upload.filename,
                    upload.mime_type,
                    upload.size_bytes,
                    upload.sha256,
                    path,
                )
            db.commit()
        except BaseException:
            uploads.give_back(placed)
            raise
    return []


def return_uploads(
    uploads: UnsentUploads,
    claimed: Iterable[tuple[UnsentUpload, Path]],
) -> None:
    """Undo a refused message's ownership claim under the same lock."""
    with catalog() as db:
        for upload, path in claimed:
            uploads.give_back([(upload, path)])
            if uploads.get(upload.upload_id) is not None:
                db.execute(
                    "DELETE FROM documents WHERE document_id=? AND owner_id=?",
                    (upload.upload_id, current_principal().user_id),
                )


def resolve_attachment_original(
    session_id: str,
    attachment_id: str,
    filename: str,
) -> Path | None:
    """Resolve an owned original, including one moved into a durable library."""
    with catalog():
        row = owned_document(session_id, attachment_id)
        if row is None or filename != row["filename"]:
            return None
        path = Path(row["original_path"])
        if row["saved_reference"]:
            path = _saved_path(path, document_id=attachment_id)
        return path if path and path.is_file() and not path.is_symlink() else None


def _saved_path(recorded: Path, *, document_id: str) -> Path | None:
    """Follow a saved document by its id; a deleted one must not open a later file of its name."""
    from deeptutor.knowledge.document_registry import document_path_for_id

    raw = next(
        (
            p
            for p in reversed(recorded.parents)
            if p.name == "raw" and (p.parent / "metadata.json").is_file()
        ),
        None,
    )
    if raw is None:
        return None
    try:
        return raw / document_path_for_id(raw.parent / "metadata.json", document_id)
    except KeyError:
        return None
    except MetadataReadError:
        # Damaged library records must not hide the student's own file.
        return recorded


def require_conversation_library(db: sqlite3.Connection, label: str) -> None:
    """Reject service deletion unless this account catalog owns a conversation label."""
    row = db.execute(
        "SELECT 1 FROM libraries WHERE library_id=? AND owner_id=? AND workspace_id=? "
        "AND session_id IS NOT NULL AND session_id!=''",
        (label, current_principal().user_id, current_workspace_id()),
    ).fetchone()
    if row is None:
        raise ValueError("not a conversation attachment library")


def conversation_library(session_id: str, library_id: str | None = None) -> str | None:
    """Resolve this account's current conversation label; reject a foreign supplied label."""
    with catalog() as db:
        row = db.execute(
            "SELECT library_id FROM libraries WHERE owner_id=? AND session_id=? "
            "AND workspace_id=? AND access_list=?",
            (
                current_principal().user_id,
                session_id,
                current_workspace_id(),
                json.dumps([current_principal().user_id]),
            ),
        ).fetchone()
    label = row[0] if row else None
    if library_id is not None and library_id != label:
        raise ValueError("not this conversation attachment library")
    return label


def delete_conversation_library(session_id: str) -> None:
    """Delete remote labels before originals and rows; failures leave a retryable catalog."""
    from deeptutor.services.rag.library_search_client import from_env

    owner, workspace = current_principal().user_id, current_workspace_id()
    with catalog() as db:
        labels = db.execute(
            "SELECT library_id FROM libraries WHERE owner_id=? AND session_id=? AND workspace_id=?",
            (owner, session_id, workspace),
        ).fetchall()
        for (label,) in labels:
            require_conversation_library(db, label)
            _run_async(
                lambda: from_env().delete_library(
                    {
                        "schema_version": "lib.delete_library.v1",
                        "library_id": label,
                    }
                )
            )
            for row in db.execute(
                "SELECT original_path FROM documents WHERE library_id=? AND saved_reference IS NULL",
                (label,),
            ):
                original = Path(row[0])
                original.unlink(missing_ok=True)
                if original.parent.is_dir():
                    for product in original.parent.iterdir():
                        product.unlink(missing_ok=True)
                    original.parent.rmdir()
            db.execute(
                "DELETE FROM documents WHERE library_id=? AND saved_reference IS NULL", (label,)
            )
            db.execute("DELETE FROM libraries WHERE library_id=?", (label,))
        db.execute(
            "INSERT OR IGNORE INTO deleted_conversations VALUES (?, ?, ?)",
            (owner, session_id, workspace),
        )


def conversation_library_references(after: str, limit: int) -> tuple[str, ...]:
    """Return a bounded page for the existing conversation deletion reconciler."""
    with catalog() as db:
        return tuple(
            row[0]
            for row in db.execute(
                "SELECT session_id FROM libraries WHERE owner_id=? AND workspace_id=? "
                "AND session_id>? AND session_id NOT LIKE ? ORDER BY session_id LIMIT ?",
                (
                    current_principal().user_id,
                    current_workspace_id(),
                    after,
                    "question-notebook-%",
                    limit,
                ),
            )
        )
