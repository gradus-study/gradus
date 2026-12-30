# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from tests._knowledge_router_import import import_knowledge_router
from tests.rag_fixtures import seed_ready_fts

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except Exception:  # pragma: no cover - optional dependency in lightweight envs
    FastAPI = None
    TestClient = None

pytestmark = pytest.mark.skipif(
    FastAPI is None or TestClient is None, reason="fastapi not installed"
)

if FastAPI is not None and TestClient is not None:
    knowledge_router_module = import_knowledge_router()
    router = knowledge_router_module.router
else:  # pragma: no cover - optional dependency in lightweight envs
    knowledge_router_module = None
    router = None


def _build_app() -> FastAPI:
    if FastAPI is None or router is None:  # pragma: no cover - guarded by pytestmark
        raise RuntimeError("fastapi is not installed")
    app = FastAPI()
    app.include_router(router, prefix="/api")
    from fastapi.responses import JSONResponse

    from deeptutor.core.errors import AccessError

    @app.exception_handler(AccessError)
    async def access_error(_request, exc):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    return app


def _store_entry(manager, name: str, entry: dict) -> None:
    """Seed an on-disk catalog record, including records from older releases."""
    from deeptutor.knowledge.kb_types import is_connected_kb

    if not is_connected_kb(entry):
        (manager.base_dir / name).mkdir(parents=True, exist_ok=True)
    manager.config.setdefault("knowledge_bases", {})[name] = entry
    manager._save_config()


def _upload_payload() -> list[tuple[str, tuple[str, bytes, str]]]:
    return [("files", ("demo.txt", b"hello", "text/plain"))]


def _invalid_upload_payload() -> list[tuple[str, tuple[str, bytes, str]]]:
    return [("files", ("archive.unsupported", b"binary", "application/octet-stream"))]


def _uppercase_upload_payload() -> list[tuple[str, tuple[str, bytes, str]]]:
    return [("files", ("报告.PDF", b"%PDF-1.4\n", "application/pdf"))]


def _write_ready_library_search_version(kb_dir: Path) -> None:
    version_dir = kb_dir / "version-1"
    version_dir.mkdir(parents=True, exist_ok=True)
    (version_dir / "docstore.json").write_text("{}", encoding="utf-8")
    (version_dir / "index_store.json").write_text("{}", encoding="utf-8")
    (version_dir / "meta.json").write_text(
        json.dumps({"provider": "library_search", "signature": "sig", "version": "version-1"}),
        encoding="utf-8",
    )
    seed_ready_fts(version_dir)


def _install_http_transport(monkeypatch, transport: httpx.AsyncBaseTransport) -> None:
    """Attach a deterministic transport at the HTTP client boundary."""
    original_client = httpx.AsyncClient

    def build_client(*args, **kwargs):
        kwargs["transport"] = transport
        return original_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", build_client)


def _ready_kb_manager(tmp_path: Path, name: str = "kb"):
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        name,
        {
            "path": name,
            "rag_provider": "library_search",
            "needs_reindex": False,
            "status": "ready",
        },
    )
    (manager.base_dir / name / "raw").mkdir(parents=True, exist_ok=True)
    (manager.base_dir / name / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_label": "00000000-0000-4000-8000-000000000027",
                "library_search_documents": {},
            }
        ),
        encoding="utf-8",
    )
    return manager


_RAW_FILE_BYTES = bytes(range(256)) * 16  # 4096 deterministic bytes


async def _get_with_asgi_client(app: "FastAPI", path: str, headers: dict | None = None):
    """Drive the app without ``TestClient``'s cross-thread loop portal."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, headers=headers or {})


def _config_library(monkeypatch, tmp_path: Path) -> Path:
    """A real one-library catalog behind the config route; returns its file."""

    root = knowledge_router_module.current_kb_base_dir()
    root.mkdir(parents=True, exist_ok=True)
    catalog = root / "kb_config.json"
    catalog.write_text(
        json.dumps(
            {"knowledge_bases": {"demo": {"path": "demo", "rag_provider": "library_search"}}}
        ),
        encoding="utf-8",
    )
    (root / "demo").mkdir()
    return catalog


def _write_upload_task_kb(tmp_path: Path) -> Path:
    base_dir = knowledge_router_module.current_kb_base_dir()
    kb_dir = base_dir / "kb"
    (kb_dir / "raw").mkdir(parents=True)
    _write_ready_library_search_version(kb_dir)
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "library_search",
                        "status": "ready",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return base_dir
