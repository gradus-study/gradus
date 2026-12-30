# Modified by the Gradus project, 2026.
"""Evidence-owned originals keyed by document id, with separate parse products."""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import re
import shutil
from urllib.parse import quote, unquote
from uuid import uuid4

from deeptutor.services.rag.attachment_catalog import (
    catalog,
    catalog_root,
    conversation_library_references,
    delete_conversation_library,
    owned_document,
    register_original,
    resolve_attachment_original,
)
from deeptutor.utils.filenames import safe_filename

NOTEBOOK_OWNER_PREFIX = "question-notebook-"
_PARSE_PRODUCT = re.compile(r"parsed-[0-9a-f]{64}")


def _attachment_root() -> Path:
    """Return the evidence-owned root for conversation originals."""
    return catalog_root() / "originals"


def attachment_url_ids(url: str) -> tuple[str, str] | None:
    """Return the conversation and document ids in a public attachment URL."""
    match = re.search(r"/files/attachments/([^/?#]+)/([^/?#]+)/[^/?#]+(?:[?#]|$)", url or "")
    return (unquote(match[1]), unquote(match[2])) if match else None


def _coerce_filename(filename: str) -> str:
    return safe_filename(os.path.basename(filename or "")) or "file"


class LocalDiskAttachmentStore:
    """Store originals outside workspaces; permissions come from the evidence catalog."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root if root is not None else _attachment_root()

    @property
    def root(self) -> Path:
        return self._root

    def _target(self, attachment_id: str, filename: str) -> Path:
        if not attachment_id or _coerce_filename(attachment_id) != attachment_id:
            raise ValueError("Invalid document id")
        target = self._root / attachment_id / _coerce_filename(filename)
        if target.is_symlink() or target.parent.is_symlink():
            raise ValueError("Symbolic attachment paths are not allowed")
        return target

    @staticmethod
    def _public_url(session_id: str, attachment_id: str, filename: str) -> str:
        from deeptutor.services.workspace.context import workspace_url

        parts = (session_id, attachment_id, _coerce_filename(filename))
        return workspace_url("/files/attachments/" + "/".join(quote(p, safe="") for p in parts))

    def place(self, *, session_id: str, attachment_id: str, filename: str) -> tuple[Path, str]:
        """Return a stable destination; claim_uploads registers ownership before exposure."""
        return self._target(attachment_id, filename), self._public_url(
            session_id, attachment_id, filename
        )

    async def put(
        self,
        *,
        session_id: str,
        attachment_id: str,
        filename: str,
        data: bytes,
        mime_type: str = "",
    ) -> str:
        """Persist an original and its owner, or a product of an existing parse."""
        target, url = self.place(
            session_id=session_id, attachment_id=attachment_id, filename=filename
        )

        def persist() -> None:
            product = _PARSE_PRODUCT.match(filename)
            if product:
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(target.name + ".tmp")
                try:
                    temporary.write_bytes(data)
                    os.replace(temporary, target)
                finally:
                    temporary.unlink(missing_ok=True)
                return
            with catalog() as db:
                existing = owned_document(session_id, attachment_id)
                if existing:
                    raise ValueError("Document id already exists")
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(target.name + ".tmp")
                try:
                    temporary.write_bytes(data)
                    os.replace(temporary, target)
                finally:
                    temporary.unlink(missing_ok=True)
                if product is None:
                    try:
                        register_original(
                            db,
                            session_id,
                            attachment_id,
                            filename,
                            mime_type,
                            len(data),
                            hashlib.sha256(data).hexdigest(),
                            target,
                        )
                    except BaseException:
                        target.unlink(missing_ok=True)
                        raise

        await asyncio.to_thread(persist)
        return url

    async def put_file(
        self,
        *,
        session_id: str,
        filename: str,
        original: Path,
        mime_type: str = "",
    ) -> tuple[str, str]:
        """Copy a file into the conversation library and return its reference."""
        attachment_id = uuid4().hex
        target, url = self.place(
            session_id=session_id, attachment_id=attachment_id, filename=filename
        )

        def persist() -> None:
            with catalog() as db:
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(target.name + ".tmp")
                try:
                    shutil.copyfile(original, temporary)
                    os.replace(temporary, target)
                    register_original(
                        db,
                        session_id,
                        attachment_id,
                        _coerce_filename(filename),
                        mime_type,
                        target.stat().st_size,
                        hashlib.sha256(target.read_bytes()).hexdigest(),
                        target,
                    )
                except BaseException:
                    temporary.unlink(missing_ok=True)
                    target.unlink(missing_ok=True)
                    raise

        await asyncio.to_thread(persist)
        return attachment_id, url

    def find(self, *, session_id: str, attachment_id: str) -> tuple[str, str] | None:
        row = owned_document(session_id, attachment_id)
        if row is None or not Path(row["original_path"]).is_file():
            return None
        filename = row["filename"]
        return filename, self._public_url(session_id, attachment_id, filename)

    def resolve_path(self, *, session_id: str, attachment_id: str, filename: str) -> Path | None:
        if _PARSE_PRODUCT.match(filename):
            path = self._target(attachment_id, filename)
            return path if path.is_file() else None
        return resolve_attachment_original(session_id, attachment_id, filename)

    async def delete_attachment(self, session_id: str, attachment_id: str) -> None:
        """Remove parse products; originals have the conversation library's lifetime."""
        await self.delete_parse_products(session_id, attachment_id)

    async def delete_parse_products(
        self,
        session_id: str,
        attachment_id: str,
        *,
        original_filename: str = "",
        request_id: str | None = None,
    ) -> None:
        del session_id, original_filename
        prefix = "parsed-"
        if request_id:
            prefix += hashlib.sha256(request_id.encode()).hexdigest()
        directory = self._target(attachment_id, "file").parent

        def remove() -> None:
            if directory.is_dir():
                for entry in directory.iterdir():
                    if entry.name.startswith(prefix) and _PARSE_PRODUCT.match(entry.name):
                        entry.unlink(missing_ok=True)

        await asyncio.to_thread(remove)

    def delete_session_sync(self, session_id: str) -> None:
        delete_conversation_library(session_id)

    async def delete_session(self, session_id: str) -> None:
        await asyncio.to_thread(self.delete_session_sync, session_id)

    def session_references(self, *, after: str, limit: int) -> tuple[str, ...]:
        return conversation_library_references(after, limit)


AttachmentStore = LocalDiskAttachmentStore
_stores: dict[Path, LocalDiskAttachmentStore] = {}


def get_attachment_store() -> LocalDiskAttachmentStore:
    """Return storage for the signed-in account; no workspace or legacy fallback."""
    root = _attachment_root()
    if root not in _stores:
        _stores[root] = LocalDiskAttachmentStore(root)
    return _stores[root]
