"""OCR engine order settings.

``GET /ocr-engines`` reports the configured chain and, per engine, whether it can run with
the current configuration (credential state only; never a key).  ``PUT /ocr-engines``
validates and stores the chain in ``<settings_dir>/ocr_engines.json``, preserving every
other key in that file; a file that cannot be read is refused (409) instead of replaced.
The change takes effect for the next dispatched OCR batch; a batch already running keeps the
engine list it started with.  The module manifest mounts this router admin-only.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from deeptutor.api.routers.ocr_admin import OcrAdminGate, OcrErrorResponses

logger = logging.getLogger(__name__)

RUNNER_NOT_INSTALLED_DETAIL = (
    "The engine chain was saved, but the incremental OCR runner is still not installed: "
    "{reason}. Fix the OCR configuration and restart the server, or save the chain again "
    "after the configuration is fixed."
)


class OcrChainUpdate(BaseModel):
    """The complete OCR chain; ``manual`` (when present) must be last."""

    ocr_chain: list[str]


class OcrEnginesRouter:
    """``GET``/``PUT /ocr-engines`` as bound methods."""

    def __init__(self) -> None:
        self.router = APIRouter()
        add = self.router.add_api_route
        add(
            "/ocr-engines",
            self.get_ocr_engines,
            methods=["GET"],
            responses=OcrErrorResponses.of(403, 422, 500),
        )
        add(
            "/ocr-engines",
            self.update_ocr_engines,
            methods=["PUT"],
            responses=OcrErrorResponses.of(403, 409, 422, 500),
        )

    async def get_ocr_engines(self):
        """Configured chain and each engine's availability; no secret is read out."""
        OcrAdminGate.require()
        from deeptutor.services.ocr_incremental.config import EngineCatalog

        return await asyncio.to_thread(EngineCatalog.snapshot)

    async def update_ocr_engines(self, body: OcrChainUpdate):
        """Store ``ocr_chain`` for the next dispatched batch (a running batch is not affected).

        An engine this deployment cannot build at all (``ovisocr3`` without the ``modal``
        section) is refused with 422: the runner would fail to build the list.  A missing,
        expired or replaced key is a credential state and may be fixed after the chain is
        stored, so it is accepted.  When start-up installed no runner (the settings were
        missing or invalid), the runner is built again from the just-stored chain; if that
        still fails the settings are saved and the response says a restart or a configuration
        fix is needed.
        """
        OcrAdminGate.require()
        from deeptutor.services.ocr_incremental import service
        from deeptutor.services.ocr_incremental.config import EngineCatalog
        from deeptutor.services.rag.tm_blocks.engine_config import OcrEngineSettings

        try:
            if not body.ocr_chain:
                raise ValueError("ocr_chain must name at least one engine")
            OcrEngineSettings.validate_chain(body.ocr_chain)
            problems = EngineCatalog.structural_reasons(body.ocr_chain)
            if problems:
                raise ValueError(
                    "ocr_chain names engines this deployment cannot build: "
                    + "; ".join(f"{name} ({reason})" for name, reason in problems.items())
                )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        try:
            await asyncio.to_thread(OcrEngineSettings.save_ocr_chain, body.ocr_chain)
        except RuntimeError as exc:  # an unreadable file is never replaced blindly
            raise HTTPException(status_code=409, detail=str(exc)) from None

        runner_installed = not isinstance(service.get_batch_runner(), service.UnconfiguredRunner)
        if not runner_installed:
            try:
                runner_installed = await asyncio.to_thread(service.install_default_runner)
            except Exception:  # noqa: BLE001 - the chain is saved; report the runner state
                logger.exception("ocr_engines: installing the runner after a chain update failed")
                runner_installed = False

        snapshot = await asyncio.to_thread(EngineCatalog.snapshot)
        snapshot["runner_installed"] = runner_installed
        if not runner_installed:
            reason = getattr(service.get_batch_runner(), "reason", "") or "no runner was built"
            snapshot["message"] = RUNNER_NOT_INSTALLED_DETAIL.format(reason=reason)
        return snapshot


router = OcrEnginesRouter().router
