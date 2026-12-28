# Modified by the Gradus project, 2026.
"""Saved quiz-answer images are sent to the judge as provider-readable data."""

import base64
from pathlib import Path

import pytest

from deeptutor.api.routers.quiz_judge import (
    _build_multimodal_user_content,
    _prepare_image_records,
)
from deeptutor.services.storage.attachment_store import LocalDiskAttachmentStore


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_saved_answer_image_is_materialized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    """Use the actual store's URL, including an encoded Unicode filename."""
    store = LocalDiskAttachmentStore(tmp_path / "attachments")
    image = b"test-only-image-bytes"
    filename = "answer 中文.png"
    url = await store.put(
        session_id="quiz-session",
        attachment_id="answer-1",
        filename=filename,
        data=image,
    )
    if legacy:
        url = url.replace("/files/attachments/", "/api/attachments/")
    monkeypatch.setattr("deeptutor.services.storage.get_attachment_store", lambda: store)
    monkeypatch.setattr("deeptutor.services.session.attachments.attachments_open", lambda _sid: True)
    records, missing = await _prepare_image_records(
        [{"url": url, "filename": filename, "mime_type": "image/png"}]
    )
    assert missing == []
    content = await _build_multimodal_user_content(
        text="Judge this answer",
        image_records=records,
    )
    assert content == [
        {"type": "text", "text": "Judge this answer"},
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64," + base64.b64encode(image).decode()},
        },
    ]


@pytest.mark.asyncio
async def test_incomplete_local_attachment_url_is_reported_as_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "deeptutor.services.storage.get_attachment_store",
        lambda: LocalDiskAttachmentStore(),
    )
    records, missing = await _prepare_image_records(
        [{"url": "/files/attachments/session/attachment", "filename": "diagram.png"}]
    )

    assert records == []
    assert missing == ["diagram.png"]


@pytest.mark.asyncio
async def test_local_attachment_with_unavailable_path_is_reported_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class MissingPathStore:
        def resolve_path(self, *, session_id: str, attachment_id: str, filename: str) -> Path:
            assert (session_id, attachment_id, filename) == (
                "session",
                "attachment",
                "diagram.png",
            )
            return tmp_path / "not-created.png"

    monkeypatch.setattr(
        "deeptutor.services.storage.get_attachment_store",
        lambda: MissingPathStore(),
    )
    monkeypatch.setattr(
        "deeptutor.services.session.attachments.attachments_open",
        lambda _session_id: True,
    )
    records, missing = await _prepare_image_records(
        [
            {
                "url": "/files/attachments/session/attachment/diagram.png",
                "filename": "diagram.png",
            }
        ]
    )

    assert records == []
    assert missing == ["diagram.png"]
