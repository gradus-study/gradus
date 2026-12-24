# MIT-licensed project file (not derived from DeepTutor sources).
"""Put a file into a conversation as a sent message does, without a turn."""

from __future__ import annotations

from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

from deeptutor.services.session import attachments

_directory = TemporaryDirectory(prefix="attachments-")
_names = count()


def stored(data: bytes) -> str:
    """The path of a file with this content, for a record that the extractor reads."""
    path = Path(_directory.name) / str(next(_names))
    path.write_bytes(data)
    return str(path)


async def accept_attachment(
    *, session_id: str, attachment_id: str, filename: str, data: bytes, mime_type: str = ""
) -> str:
    url = await attachments.get_attachment_store().put(
        session_id=session_id,
        attachment_id=attachment_id,
        filename=filename,
        data=data,
        mime_type=mime_type,
    )
    if not attachments.attachment_is_image(filename, mime_type):
        original = attachments.resolve_attachment_original(session_id, attachment_id, filename)
        await attachments.queue_attachment_parse(
            session_id, attachment_id, filename, mime_type, original
        )
    return url
