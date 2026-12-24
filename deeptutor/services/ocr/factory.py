# MIT-licensed project file (not derived from DeepTutor sources).
"""Application wiring; the engine chain is the one of the library queue."""

from collections.abc import Collection, Iterable
import json
import logging
import os
from pathlib import Path
from typing import Any

from deeptutor.services.path_service import PathService, get_path_service

from .billing import LedgerAccounting, ServerBudget
from .interface import OcrError, OcrFailure, OcrService
from .provider import SqliteOcrService
from .retention import (
    StoredTask,
    compact,
    discard_billing_contexts,
    discard_tasks,
    stored_tasks,
)

logger = logging.getLogger(__name__)


def _settings() -> dict:
    from deeptutor.services.config.runtime_settings import _global_settings_dir

    settings_dir = _global_settings_dir()
    target = Path(
        os.environ.get("DEEPTUTOR_OCR_INCREMENTAL_FILE") or (settings_dir / "ocr_incremental.json")
    )
    return json.loads(target.read_text()) if target.is_file() else {}


def _task_root(paths: PathService | None = None) -> Path:
    return (paths or get_path_service()).get_user_root() / "ocr"


def list_ocr_tasks(
    *, billing_context: str | None = None, paths: PathService | None = None
) -> list[StoredTask]:
    """OCR tasks stored under ``paths``, or for the current student. Reads only; blocks."""
    return stored_tasks(_task_root(paths), billing_context)


def discard_ocr_tasks(keys: Iterable[str]) -> int:
    """Delete these tasks of the current student; see :func:`retention.discard_tasks`."""
    return discard_tasks(_task_root(), keys)


def discard_ocr_scopes(billing_contexts: Collection[str]) -> int:
    """Delete every attempt under these billing contexts. Safe to repeat; blocks on the disk."""
    return discard_billing_contexts(_task_root(), billing_contexts)


def compact_ocr_storage() -> None:
    """Return the space of deleted tasks to the disk. Blocks on the disk."""
    compact(_task_root())


def _engine_route(pages: int) -> list[Any]:
    """The engines for this many pages; empty when only the own service is set up."""
    from deeptutor.services.ocr_incremental import service
    from deeptutor.services.ocr_incremental.config import build_engines, load_settings
    from deeptutor.services.ocr_incremental.engines import load_incremental_chain, route_by_size

    try:
        settings = load_settings()
        if settings is None:
            return []
        engines = build_engines(
            load_incremental_chain(),
            settings,
            ledger=None,  # The attachment's own spend record has one row per call.
            credentials=service.get_credential_registry(),
            stop=None,
        )
    except ValueError as exc:
        logger.warning("OCR engine chain unusable, only the own service is asked: %s", exc)
        return []
    return route_by_size(engines, pages, settings.small_file_max_pages)


def get_ocr_service() -> OcrService:
    from deeptutor.services.config.runtime_settings import get_chat_attachment_limits
    from deeptutor.services.ocr_incremental.cloud_http import OvisHttpTransport

    settings = _settings()
    limits = settings.get("modal") or {}
    root = _task_root()
    budget = ServerBudget(float(limits.get("max_usd", 0)), float(limits.get("max_usd_worst", 0)))
    url, token = os.environ.get("GRADUS_OCR_URL", ""), os.environ.get("GRADUS_OCR_TOKEN", "")

    class ConfiguredBudget:
        def check(self, billing_context: str) -> None:
            if not url or not token:
                raise OcrError(
                    OcrFailure("dependency_unavailable", "OCR service is not configured.", True)
                )
            budget.check(billing_context)

    from deeptutor.access.account import get_current_user_or_none

    user = get_current_user_or_none()
    return SqliteOcrService(
        root,
        owner=user.id if user else None,
        accounting=LedgerAccounting(root / "spend.json"),
        budget=ConfiguredBudget(),
        transport=OvisHttpTransport(base_url=url),
        token=token,
        max_usd=budget.max_usd,
        max_usd_worst=budget.max_usd_worst,
        max_bytes=get_chat_attachment_limits().max_file_bytes,
        timeout_s=int(limits.get("timeout_s", 1500)),
        route=_engine_route,
    )
