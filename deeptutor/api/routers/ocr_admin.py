"""Administrator gate shared by the OCR settings routers.

Both routers are mounted admin-only by the knowledge module manifest; this check keeps the
guarantee when a router is mounted elsewhere.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from fastapi import HTTPException
from pydantic import BaseModel


class OcrApiError(BaseModel):
    """Body of every error response of the OCR admin routes: a human-readable ``detail``."""

    detail: str


class OcrErrorResponses:
    """OpenAPI ``responses`` entries shared by the OCR admin routers.

    Every application error of these routers is ``HTTPException(detail=<str>)``; declaring the
    shared :class:`OcrApiError` keeps the contract from advertising FastAPI's
    ``HTTPValidationError`` (a list-valued ``detail``) for errors the routes raise themselves.
    """

    DESCRIPTIONS = {
        403: "Administrator access is required",
        404: "Unknown credential name",
        409: "The engine settings file could not be read or replaced",
        413: "The request body is too large",
        422: "The request is invalid",
        500: "The OCR settings could not be read or written",
    }

    @classmethod
    def of(cls, *statuses: int) -> dict[int, dict]:
        return {
            status: {"model": OcrApiError, "description": cls.DESCRIPTIONS[status]}
            for status in statuses
        }


class OcrAdminGate:
    """403 unless the caller is an administrator."""

    @staticmethod
    def require() -> None:
        from deeptutor.access.account import get_current_user

        if not get_current_user().is_admin:
            raise HTTPException(status_code=403, detail="Administrator access required")
