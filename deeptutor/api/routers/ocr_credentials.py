"""OCR credential expiry status and the write-only key endpoint.

Names, expiry dates, days left, state, the last auth failure and where the key comes from
(``settings`` / ``env`` / ``missing``); a key value is accepted only by
``PUT /ocr-credentials/{name}/secret`` and is never returned, echoed in a validation error or
logged.  The module manifest mounts this router admin-only.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from datetime import date
import json
import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from deeptutor.api.routers.ocr_admin import OcrAdminGate, OcrErrorResponses

logger = logging.getLogger(__name__)

SECRET_VALUE_MAX_CHARS = 4096
SECRET_BODY_MAX_BYTES = 16_384
STORAGE_ERROR_DETAIL = (
    "The OCR settings could not be read or written. An administrator must check the settings "
    "directory before retrying."
)
REGISTRY_NOT_UPDATED_DETAIL = (
    "The key was saved, but the credential status could not be updated. The OCR engines use "
    "the stored key; retry the status update."
)


class ExpiryBody(BaseModel):
    """Schema of the expiry body: a date, or ``null`` to clear the date."""

    expiry: date | None


class OcrCredentialSecretBody(BaseModel):
    """Schema of the secret body only.  The route parses the raw request itself: FastAPI's
    validation error would otherwise echo the submitted value under ``input``."""

    value: str


class OcrCredentialsRouter:
    """``/ocr-credentials`` handlers as bound methods on their own router."""

    def __init__(self) -> None:
        self.router = APIRouter()
        add = self.router.add_api_route
        add(
            "/ocr-credentials",
            self.list_ocr_credentials,
            methods=["GET"],
            responses=OcrErrorResponses.of(403, 422, 500),
        )
        add(
            "/ocr-credentials/{name}/expiry",
            self.set_ocr_credential_expiry,
            methods=["PUT"],
            responses=OcrErrorResponses.of(403, 404, 422, 500),
        )
        add(
            "/ocr-credentials/{name}/replaced",
            self.mark_ocr_credential_replaced,
            methods=["POST"],
            responses=OcrErrorResponses.of(403, 404, 422, 500),
        )
        add(
            "/ocr-credentials/{name}/secret",
            self.set_ocr_credential_secret,
            methods=["PUT"],
            responses=OcrErrorResponses.of(403, 404, 413, 422, 500),
            openapi_extra={
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {"schema": OcrCredentialSecretBody.model_json_schema()}
                    },
                }
            },
        )

    # ---------------------------------------------------------------- helpers

    @staticmethod
    def get_credential_registry():
        """The registry singleton; the service is imported lazily to keep this router light."""
        from deeptutor.services.ocr_incremental import service

        return service.get_credential_registry()

    @staticmethod
    def _known(name: str) -> str:
        from deeptutor.services.ocr_incremental.credentials import ALLOWED_NAMES

        if name not in ALLOWED_NAMES:
            raise HTTPException(status_code=404, detail="Unknown credential name")
        return name

    @staticmethod
    def _storage_error(operation: str, exc: BaseException) -> HTTPException:
        """A fixed 500: exception text from the store may quote the secrets file's bytes."""
        logger.warning("ocr_credentials: %s failed with %s", operation, type(exc).__name__)
        return HTTPException(status_code=500, detail=STORAGE_ERROR_DETAIL)

    # ----------------------------------------------------------------- routes

    async def list_ocr_credentials(self):
        """Status row per credential plus where its key comes from; never the key."""
        OcrAdminGate.require()
        from deeptutor.services.ocr_incremental.credentials import OcrSecretStore

        registry = self.get_credential_registry()
        store = OcrSecretStore.default()
        try:
            rows = await asyncio.to_thread(registry.status_all)
            sources = await asyncio.to_thread(store.sources)
        except Exception as exc:  # noqa: BLE001 - the detail must never carry the exception text
            raise self._storage_error("reading the credentials", exc) from None
        return {
            "credentials": [{**row, "source": sources.get(row["name"], "missing")} for row in rows]
        }

    async def set_ocr_credential_expiry(self, name: str, body: ExpiryBody):
        """Set the expiry date of a credential; ``expiry: null`` clears it (never a key)."""
        OcrAdminGate.require()
        known = self._known(name)
        registry = self.get_credential_registry()
        try:
            return await asyncio.to_thread(registry.set_expiry, known, body.expiry)
        except Exception as exc:  # noqa: BLE001
            raise self._storage_error("setting the credential expiry", exc) from None

    async def mark_ocr_credential_replaced(self, name: str):
        """The key behind ``name`` was replaced in the environment: clear ``needs_replacement``."""
        OcrAdminGate.require()
        known = self._known(name)
        registry = self.get_credential_registry()
        try:
            return await asyncio.to_thread(registry.mark_replaced, known)
        except Exception as exc:  # noqa: BLE001
            raise self._storage_error("marking the credential replaced", exc) from None

    async def set_ocr_credential_secret(self, name: str, request: Request):
        """Store the key behind ``name`` (``""`` clears it and falls back to the environment).

        The value is written to the server-side settings store with the protection the provider
        keys already use.  It is never returned, echoed or logged; the response is the credential
        status row plus ``source`` and ``registry_updated``.  Whenever the key in effect changes
        (a stored key replaces the environment value, or clearing falls back to it) the registry
        resets ``needs_replacement`` and the expiry, so the status describes the current key.
        Resubmitting the value already in effect leaves an expiry and ``needs_replacement``
        untouched.
        A registry failure after the write is reported in that response instead of failing it:
        the row then carries ``state: "unknown"`` (the key was written, the registry was not
        updated), ``registry_updated: false`` and a ``message``.
        """
        OcrAdminGate.require()
        known = self._known(name)
        invalid = "body must be a JSON object with a string 'value'"
        declared = request.headers.get("content-length")
        if declared is not None:
            try:
                too_large = int(declared) > SECRET_BODY_MAX_BYTES
            except ValueError:
                raise HTTPException(status_code=422, detail=invalid) from None
            if too_large:
                raise HTTPException(status_code=413, detail="body is too large")
        raw = await request.body()
        if len(raw) > SECRET_BODY_MAX_BYTES:
            raise HTTPException(status_code=413, detail="body is too large")
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            raise HTTPException(status_code=422, detail=invalid) from None
        if not isinstance(payload, dict) or not isinstance(payload.get("value"), str):
            raise HTTPException(status_code=422, detail=invalid)
        value = payload["value"].strip()
        if len(value) > SECRET_VALUE_MAX_CHARS:
            raise HTTPException(
                status_code=422, detail=f"value must be at most {SECRET_VALUE_MAX_CHARS} characters"
            )
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
            raise HTTPException(status_code=422, detail="value must not contain control characters")
        from deeptutor.services.ocr_incremental.credentials import OcrSecretStore

        store = OcrSecretStore.default()
        before_source = await asyncio.to_thread(store.source, known)
        before_value = await asyncio.to_thread(store.resolve, known)
        try:
            await asyncio.to_thread(store.set, known, value)
        except Exception as exc:  # noqa: BLE001 - an unreadable store is never replaced blindly
            raise self._storage_error("writing the credential store", exc) from None
        after_source = await asyncio.to_thread(store.source, known)
        after_value = await asyncio.to_thread(store.resolve, known)
        registry = self.get_credential_registry()
        try:
            if before_source != after_source or before_value != after_value:
                row = await asyncio.to_thread(registry.mark_replaced, known, clear_expiry=True)
            else:
                row = await asyncio.to_thread(registry.status, known)
        except Exception as exc:  # noqa: BLE001 - the key is already stored; report, do not fail
            logger.warning(
                "ocr_credentials: the registry update after a key write failed with %s",
                type(exc).__name__,
            )
            return {
                "name": known,
                "expiry": None,
                "days_left": None,
                "state": "unknown",  # STATES: the key was written, the registry was not updated
                "last_auth_failure": None,
                "source": after_source,
                "registry_updated": False,
                "message": REGISTRY_NOT_UPDATED_DETAIL,
            }
        return {**row, "source": after_source, "registry_updated": True}


router = OcrCredentialsRouter().router
