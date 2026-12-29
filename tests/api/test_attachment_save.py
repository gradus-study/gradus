import errno

import pytest

from deeptutor.access.casdoor_client import Denied
from deeptutor.access.entry import Busy
from deeptutor.api.routers import attachments
from deeptutor.core.errors import AccessError
from deeptutor.services.rag.library_copies import SavedMaterial
from deeptutor.services.session.attachments import resolve_attachment_original


@pytest.fixture(autouse=True)
def _open_conversation(monkeypatch):
    monkeypatch.setattr(attachments, "attachments_open", lambda owner: owner == "session")


@pytest.mark.asyncio
async def test_save_attachment_route_names_the_library_and_the_material(monkeypatch):
    async def save(session_id, attachment_id, target_kb, *, ports, resolve_original, **_kwargs):
        assert (session_id, attachment_id, target_kb) == ("session", "attachment", "target")
        return SavedMaterial("account:u:kb:target", "conversation/material.txt")

    monkeypatch.setattr("deeptutor.services.rag.save_for_student", save)

    result = await attachments.save_attachment(
        "session",
        "attachment",
        attachments.AttachmentSaveRequest(target_kb="target"),
    )

    assert (result.kb_id, result.material_id) == (
        "account:u:kb:target",
        "conversation/material.txt",
    )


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
        (AccessError(503, "busy"), 503),
        (Busy("no answer"), 503),
        (Denied("rpc_error"), 503),
    ],
)
async def test_save_error_mapping(monkeypatch, failure, status):
    from fastapi import HTTPException

    async def save(*args, **kwargs):
        raise failure

    monkeypatch.setattr("deeptutor.services.rag.save_for_student", save)
    # The application answers an ``AccessError`` itself, with ``Retry-After`` on a 503.
    with pytest.raises((HTTPException, AccessError)) as caught:
        await attachments.save_attachment("session", "attachment")
    assert caught.value.status_code == status


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["configuration", "malformed_response"])
async def test_a_failure_that_a_retry_would_repeat_is_not_called_busy(monkeypatch, category):
    async def save(*args, **kwargs):
        raise Denied(category)

    monkeypatch.setattr("deeptutor.services.rag.save_for_student", save)
    with pytest.raises(Denied):
        await attachments.save_attachment("session", "attachment")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,status",
    [
        (PermissionError(errno.EACCES, "Permission denied", "/srv/data/x"), 500),
        (FileNotFoundError(errno.ENOENT, "No such file or directory", "/srv/data/x"), 404),
        (OSError(errno.EIO, "Input/output error", "/srv/data/x"), 500),
    ],
)
async def test_a_system_error_does_not_reach_the_student(monkeypatch, failure, status):
    from fastapi import HTTPException

    async def save(*args, **kwargs):
        raise failure

    monkeypatch.setattr("deeptutor.services.rag.save_for_student", save)
    with pytest.raises(HTTPException) as caught:
        await attachments.save_attachment("session", "attachment")
    assert caught.value.status_code == status
    assert failure.strerror not in caught.value.detail and "/srv" not in caught.value.detail
