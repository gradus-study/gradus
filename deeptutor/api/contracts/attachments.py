# MIT-licensed project file (not derived from DeepTutor sources).
"""Uploading files over HTTP and naming them in a message.

The upload models are served by ``/files/uploads``. ``TurnAttachment`` is an item of
``StartTurnCommand.attachments`` since browser protocol 8.0.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from deeptutor.core.turn_request import (
    QUOTE_MAX_CHARS,
    NewAttachment,
    QuotedPassage,
    SentAttachment,
    TurnAttachment,
    UploadId,
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UploadedFile(_Strict):
    """A file that was uploaded and is not in a message yet."""

    upload_id: UploadId
    filename: str = Field(
        min_length=1, description="The name as stored; it may differ from the sent one."
    )
    mime_type: str
    size_bytes: int = Field(ge=1)
    expires_at: float = Field(description="Unix time after which an unsent file is deleted.")


__all__ = [
    "QUOTE_MAX_CHARS",
    "NewAttachment",
    "QuotedPassage",
    "SentAttachment",
    "TurnAttachment",
    "UploadId",
    "UploadedFile",
]
