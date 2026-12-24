# Modified by the Gradus project, 2026.
"""Request-scoped delivery of generated output artifacts."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse

from deeptutor.access.account import get_current_user_or_none
from deeptutor.api.routers.auth import require_auth
from deeptutor.api.utils.http_headers import inline_file_headers
from deeptutor.multi_user.paths import get_current_path_service
from deeptutor.services.auth import TokenPayload
from deeptutor.services.path_service import PathService
from deeptutor.utils.file_types import FileTypeRouter

router = APIRouter()


def _request_path_service() -> PathService:
    """Resolve the workspace installed by ``require_auth`` without fallback.

    The general-purpose ``get_path_service()`` retains a compatibility fallback
    to the local admin workspace for non-request callers.  A download endpoint
    must fail closed instead: otherwise an authentication/context regression
    could expose an administrator artifact to an ordinary request.
    """
    user = get_current_user_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Output not found")
    return get_current_path_service()


def _resolve_output(path_service: PathService, relative_path: str) -> Path:
    output_path = path_service.resolve_public_output_path(relative_path)
    if output_path is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Output not found")
    return output_path


@router.get("/{output_path:path}", operation_id="read_output_get")
@router.head("/{output_path:path}", operation_id="read_output_head")
async def read_output(
    output_path: str,
    _auth: TokenPayload | None = Depends(require_auth),
) -> FileResponse:
    """Serve one allowlisted artifact from the authenticated user's reach."""
    path = _resolve_output(_request_path_service(), output_path)
    media_type = FileTypeRouter.mime_type_for(path.name)
    return FileResponse(
        path, media_type=media_type, headers=inline_file_headers(media_type, allow_scripts=True)
    )
