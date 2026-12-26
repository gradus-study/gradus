"""Shared acceptance of on-disk uploads; adapters supply task dispatch and OCR scope."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from contextlib import nullcontext
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Callable

from deeptutor.access.account import get_current_user
from deeptutor.knowledge.textless import record_textless_files
from deeptutor.services.file_io import atomic_write_json, shared_path_lock
from deeptutor.utils.file_types import FileTypeRouter


def record_material_adders(kb_dir: Path, paths: list[str], account_id: str) -> None:
    metadata_file = kb_dir / "metadata.json"
    with shared_path_lock(metadata_file):
        metadata = json.loads(metadata_file.read_text()) if metadata_file.exists() else {}
        for path in paths:
            metadata.setdefault("adders", {}).setdefault(str(path), account_id)
        atomic_write_json(metadata_file, metadata)


async def recognize_textless(
    scope, kb_dir: Path, names: Iterable[str], *, uploaded: bool = True
) -> None:
    """Queue the PDFs among files just read without finding text for recognition.

    A scan that is queued, was recognized or failed before is not started twice; only a new
    upload or a rebuild tries a failed one again. ``uploaded``: the current user sent the files.
    """
    from deeptutor.services.ocr_incremental.intake import has_pdf_magic

    raw = kb_dir / "raw"
    pdfs = sorted(
        name for name in names if name.lower().endswith(".pdf") and has_pdf_magic(raw / name)
    )
    if not pdfs:
        return
    try:
        await commit_pdf_uploads(
            scope, [(raw / name, name, None) for name in pdfs], in_library=True, uploaded=uploaded
        )
    except Exception:
        # Without the record the files count as not read, so that sending them again tries again.
        await asyncio.to_thread(record_textless_files, kb_dir, read=pdfs, textless=())
        raise


async def commit_pdf_uploads(
    scope, items: list[tuple], *, in_library: bool = False, uploaded: bool = True
) -> list[dict]:
    """Use the same durable OCR intake for uploads and saved attachments.

    ``in_library``: the files are below ``raw/`` already, under the names given.
    ``uploaded``: the current user sent them, and is recorded as the one who may change them. Files
    found by a rebuild let the ones that somebody sent go first.
    """
    from deeptutor.services.ocr_incremental import service
    from deeptutor.services.ocr_incremental.intake import accept_pdf_uploads
    from deeptutor.services.ocr_incremental.visibility import OcrRecordView

    user = get_current_user()
    accepted = await asyncio.to_thread(
        accept_pdf_uploads,
        service.get_queue(),
        scope.key,
        items,
        base_dir=scope.base_dir,
        owner=scope.owner,
        kb_ref=scope.name,
        owner_role=getattr(user, "role", None),
        owner_username=getattr(user, "username", None),
        in_library=in_library,
        rebuild=not uploaded,
    )
    if accepted and uploaded:
        from deeptutor.access.knowledge import current_kb_base_dir

        await asyncio.to_thread(
            record_material_adders,
            Path(scope.base_dir or current_kb_base_dir()) / scope.name,
            [
                row.name
                for row in accepted
                if row.state not in {"ingested", "excluded"}
                and not getattr(row, "duplicate_of", None)
            ],
            user.id,
        )
    service.ensure_ticker()
    view = OcrRecordView.for_scope(scope)
    out = []
    for row in accepted:
        item = view.queue_record(row)
        item["upload_status"] = (
            "already_ingested"
            if row.state == "ingested"
            else "excluded"
            if row.state == "excluded"
            else "queued"
        )
        out.append(item)
    return out


@dataclass
class UploadSubmission:
    """Keep HTTP/task adapters outside the service while sharing acceptance policy."""

    assert_provider_ready: Callable
    freeze_indexing: Callable
    dispatch: Callable
    queue_scope: Callable

    def prepare(self, manager, name, provider, image_analysis=None):
        from deeptutor.services.embedding.config import embedding_config_scope
        from deeptutor.services.rag.embedding_binding import binding_status

        entry = manager.config["knowledge_bases"][name]
        state, config = binding_status(entry)
        if state in {"missing", "changed", "unconfigured"}:
            raise ValueError(
                "The bound embedding model is unavailable or changed. Check the model settings "
                "or select a model to re-index this knowledge base."
            )
        with embedding_config_scope(config) if config else nullcontext():
            self.assert_provider_ready(provider)
            return self.freeze_indexing(name, manager.base_dir, provider, image_analysis)

    @staticmethod
    def allowed_extensions() -> set[str]:
        return (
            set()
            if FileTypeRouter.active_parser_accepts_any_format()
            else FileTypeRouter.get_supported_extensions()
        )

    def submit(self, manager, name, paths, provider, snapshot) -> str:
        return self.dispatch(manager, name, paths, provider, snapshot)

    async def submit_saved(self, manager, reference: str, name: str, path: Path) -> Any:
        from deeptutor.services.rag.factory import DEFAULT_PROVIDER, normalize_provider_name

        entry = manager.config["knowledge_bases"][name]
        provider = normalize_provider_name(entry.get("rag_provider") or DEFAULT_PROVIDER)
        allowed = self.allowed_extensions()
        if allowed and path.suffix.lower() not in allowed:
            raise ValueError(f"Unsupported file extension: {path.suffix}")
        snapshot = await asyncio.to_thread(self.prepare, manager, name, provider)
        if path.suffix.lower() == ".pdf" and entry.get("ocr_mode") == "modal_batch":
            from deeptutor.services.rag.opening_index import files_added

            scope = await asyncio.to_thread(self.queue_scope, reference)
            kb_dir = manager.get_knowledge_base_path(name)
            material_id = path.relative_to(kb_dir / "raw").as_posix()
            files_added(kb_dir, [path])  # It is there to read while the queue works.
            # enqueue_many requeues failed rows and retains their attempt history.
            return await commit_pdf_uploads(scope, [(path, material_id, None)], in_library=True)
        return self.submit(manager, name, [str(path)], provider, snapshot)
