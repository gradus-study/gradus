"""``GET /visual-assets/{asset_id}`` maps read statuses to HTTP statuses.

Only a confirmed absence is 404.  A transient storage failure or a corrupt
manifest is 503 with ``Retry-After``, and bytes that fail verification are a
server error rather than "not found".
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import io
import json
from pathlib import Path
import threading

from fastapi import HTTPException
from PIL import Image
import pytest

from deeptutor.services.rag import visual_asset_index as index_module
from deeptutor.services.rag.visual_asset_index import (
    VisualAssetIndexCache,
    VisualAssetManifest,
)


def _png(color: tuple[int, int, int] = (3, 4, 5)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (12, 12), color).save(buffer, "PNG")
    return buffer.getvalue()


def _kb(tmp_path: Path, *, source_document_id: str = "", managed: bool = False):
    VisualAssetIndexCache.shared().clear()
    kb = tmp_path / "kb"
    raw = kb / "raw"
    raw.mkdir(parents=True)
    (raw / "book.pdf").write_bytes(b"%PDF-1.4 source")
    root = kb / "visual_assets"
    root.mkdir()
    data = _png()
    digest = hashlib.sha256(data).hexdigest()
    record = {
        "asset_id": digest,
        "mime_type": "image/png",
        "size": len(data),
        "image_sha256": digest,
        "source_path": "book.pdf",
        "source_document_id": source_document_id,
        "managed_source": managed,
        "caption": "",
        "figure_labels": [],
    }
    (root / f"{digest}.png").write_bytes(data)
    (root / "manifest.json").write_text(
        json.dumps({"version": 1, "assets": {digest: record}}, ensure_ascii=False),
        encoding="utf-8",
    )
    return kb, digest, data


def _knowledge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import deeptutor.services.config as config_module

    monkeypatch.setattr(config_module, "load_config_with_main", lambda *_args: {})
    module = importlib.import_module("deeptutor.api.routers.knowledge")
    kb = tmp_path / "kb"
    monkeypatch.setattr(module, "_resolve_kb_raw_dir", lambda _name: kb / "raw")
    return module


def _status(module, asset_id: str) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        asyncio.run(module.serve_kb_visual_asset("kb", asset_id))
    return caught.value


def test_ok_serves_private_verified_bytes(tmp_path: Path, monkeypatch) -> None:
    kb, digest, data = _kb(tmp_path)
    module = _knowledge(tmp_path, monkeypatch)
    response = asyncio.run(module.serve_kb_visual_asset("kb", digest))
    assert response.body == data
    assert response.media_type == "image/png"
    assert response.headers["cache-control"] == "private, no-store"


def test_resolution_runs_off_the_event_loop(tmp_path: Path, monkeypatch) -> None:
    """A cold index build must not block the ASGI loop."""
    kb, digest, _data = _kb(tmp_path)
    module = _knowledge(tmp_path, monkeypatch)
    real = module.VisualAssetStore.resolve
    seen: list[bool] = []

    def recording(self, asset_id, *, row=None):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(self, asset_id, row=row)

    monkeypatch.setattr(module.VisualAssetStore, "resolve", recording)
    response = asyncio.run(module.serve_kb_visual_asset("kb", digest))
    assert response.body
    assert seen == [False]


def test_image_stat_error_is_503_not_404(tmp_path: Path, monkeypatch) -> None:
    """``Path.is_file()`` used to turn an EIO into a confident "not found"."""
    kb, digest, _data = _kb(tmp_path)
    module = _knowledge(tmp_path, monkeypatch)
    image = kb / "visual_assets" / f"{digest}.png"
    real_lstat = index_module.os.lstat

    def flaky_lstat(path, *args, **kwargs):
        if Path(path) == image:
            raise OSError("Input/output error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(index_module.os, "lstat", flaky_lstat)
    error = _status(module, digest)
    assert error.status_code == 503
    assert error.headers["Retry-After"] == "1"


def test_unknown_asset_is_404(tmp_path: Path, monkeypatch) -> None:
    _kb(tmp_path)
    module = _knowledge(tmp_path, monkeypatch)
    assert _status(module, "0" * 64).status_code == 404
    assert _status(module, "not-an-asset-id").status_code == 404


def test_corrupt_manifest_is_503_with_retry_after(tmp_path: Path, monkeypatch) -> None:
    kb, digest, _data = _kb(tmp_path)
    (kb / "visual_assets" / "manifest.json").write_text("{not json", encoding="utf-8")
    module = _knowledge(tmp_path, monkeypatch)
    error = _status(module, digest)
    assert error.status_code == 503
    assert error.headers["Retry-After"] == "1"


def test_transient_storage_error_is_503_with_retry_after(tmp_path: Path, monkeypatch) -> None:
    kb, digest, _data = _kb(tmp_path)

    def failing(self):
        raise OSError("Input/output error")

    monkeypatch.setattr(VisualAssetManifest, "iter_records", failing)
    module = _knowledge(tmp_path, monkeypatch)
    error = _status(module, digest)
    assert error.status_code == 503
    assert error.headers["Retry-After"] == "1"


def test_failed_verification_is_500(tmp_path: Path, monkeypatch) -> None:
    kb, digest, _data = _kb(tmp_path)
    (kb / "visual_assets" / f"{digest}.png").write_bytes(_png((240, 0, 0)))
    module = _knowledge(tmp_path, monkeypatch)
    assert _status(module, digest).status_code == 500


def test_changed_source_is_still_409(tmp_path: Path, monkeypatch) -> None:
    kb, digest, _data = _kb(tmp_path, source_document_id="deadbeef" * 8, managed=True)
    module = _knowledge(tmp_path, monkeypatch)
    assert _status(module, digest).status_code == 409


def test_index_module_is_the_one_under_test(monkeypatch) -> None:
    """The route and this module must agree on the status enum."""
    import deeptutor.services.config as config_module

    monkeypatch.setattr(config_module, "load_config_with_main", lambda *_args: {})
    knowledge = importlib.import_module("deeptutor.api.routers.knowledge")
    assert knowledge.VisualAssetStatus is index_module.VisualAssetStatus
