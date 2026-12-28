# MIT-licensed project file (not derived from DeepTutor sources).
"""Attachments of a test message, uploaded first as the page does.

Tests name files by short readable names; ``upload_id`` gives the ID such a file has.
"""

from __future__ import annotations

import base64
from dataclasses import asdict
import hashlib
import time
from typing import Any

from deeptutor.services.file_io import atomic_write_json
from deeptutor.services.session.unsent_uploads import UnsentUpload, UnsentUploads


def upload_id(name: str) -> str:
    encoded = name.encode().hex()
    assert len(encoded) <= 32, "use a name of at most 16 characters"
    return encoded.ljust(32, "0")


def name_of(attachment_id: str) -> str:
    return bytes.fromhex(attachment_id).rstrip(b"\0").decode()


def upload(name: str, filename: str, mime_type: str, data: bytes) -> dict[str, Any]:
    """Leave an unsent file of the current account and return how a message names it."""
    uploads = UnsentUploads.of_account()
    found = UnsentUpload(
        upload_id=upload_id(name),
        filename=filename,
        mime_type=mime_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        # UnsentUploads checks expiry against its own time.time(); the record has to be on that clock.
        expires_at=time.time() + 3600,  # noqa: TID251 -- must match the clock unsent_uploads compares with
    )
    uploads._directory.mkdir(parents=True, exist_ok=True)
    (uploads._directory / found.upload_id).write_bytes(data)
    atomic_write_json(uploads._record(found.upload_id), asdict(found))
    return {"type": "upload", "upload_id": found.upload_id}


def as_sent(record: dict[str, Any]) -> dict[str, Any]:
    """The wire form of a record: a passage, a new file with its bytes, or a file sent before."""
    if record["type"] == "quote":
        return {"type": "quote", "text": record["text"]}
    if record.get("base64"):
        data = base64.b64decode(record["base64"])
        return upload(record["id"], record["filename"], record["mime_type"], data)
    return {"type": "sent", "id": record["id"]}
