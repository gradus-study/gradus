import pytest

from deeptutor.api.routers import attachments
from deeptutor.core.errors import AccessError
from deeptutor.services.session.attachments import resolve_attachment_original


@pytest.fixture(autouse=True)
def _open_conversation(monkeypatch):
    monkeypatch.setattr(attachments, "attachments_open", lambda owner: owner == "session")


@pytest.mark.asyncio
async def test_save_attachment_route_returns_material_id(monkeypatch):
    async def save(session_id, attachment_id, target_kb, *, submission, resolve_original):
        assert (session_id, attachment_id, target_kb) == ("session", "attachment", "target")
        return "conversation/material.txt"

    monkeypatch.setattr("deeptutor.services.rag.save_attachment_to_library", save)

    result = await attachments.save_attachment(
        "session",
        "attachment",
        attachments.AttachmentSaveRequest(target_kb="target"),
    )

    assert result.material_id == "conversation/material.txt"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,status",
    [
        (PermissionError("owner"), 403),
        (FileNotFoundError("missing"), 404),
        (ValueError("conflict"), 409),
        (AccessError(403, "denied"), 403),
        (AccessError(404, "missing"), 404),
        (AccessError(409, "conflict"), 409),
    ],
)
async def test_save_error_mapping(monkeypatch, failure, status):
    from fastapi import HTTPException

    async def save(*args, **kwargs):
        raise failure

    monkeypatch.setattr("deeptutor.services.rag.save_attachment_to_library", save)
    with pytest.raises(HTTPException) as caught:
        await attachments.save_attachment("session", "attachment")
    assert caught.value.status_code == status
