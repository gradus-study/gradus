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


class _FakeInitializer:
    def __init__(self, kb_name: str, base_dir: str, **_kwargs) -> None:
        self.kb_name = kb_name
        self.base_dir = base_dir
        self.kb_dir = Path(base_dir) / kb_name
        self.raw_dir = self.kb_dir / "raw"
        self.progress_tracker = _kwargs.get("progress_tracker")

    def create_directory_structure(self) -> None:
        self.raw_dir.mkdir(parents=True, exist_ok=True)

    def _register_to_config(self) -> None:
        pass


def _upload_payload() -> list[tuple[str, tuple[str, bytes, str]]]:
    return [("files", ("demo.txt", b"hello", "text/plain"))]


def _invalid_upload_payload() -> list[tuple[str, tuple[str, bytes, str]]]:
    return [("files", ("archive.unsupported", b"binary", "application/octet-stream"))]


def _uppercase_upload_payload() -> list[tuple[str, tuple[str, bytes, str]]]:
    return [("files", ("报告.PDF", b"%PDF-1.4\n", "application/pdf"))]


def _write_ready_cheap_first_version(kb_dir: Path) -> None:
    version_dir = kb_dir / "version-1"
    version_dir.mkdir(parents=True, exist_ok=True)
    (version_dir / "docstore.json").write_text("{}", encoding="utf-8")
    (version_dir / "index_store.json").write_text("{}", encoding="utf-8")
    (version_dir / "meta.json").write_text(
        json.dumps({"provider": "cheap_first", "signature": "sig", "version": "version-1"}),
        encoding="utf-8",
    )
    seed_ready_fts(version_dir)


class _ImaListStub:
    def __init__(self, *, result: dict | None = None, error: Exception | None = None) -> None:
        self.result = result or {
            "knowledge_bases": [],
            "next_cursor": "",
            "is_end": True,
        }
        self.error = error
        self.call: tuple[str, str, int] | None = None

    async def search_knowledge_bases(
        self, query: str = "", *, cursor: str = "", limit: int = 20
    ) -> dict:
        self.call = (query, cursor, limit)
        if self.error is not None:
            raise self.error
        return self.result


class _ProbeResult:
    def __init__(self) -> None:
        self.ok = True
        self.error = None
        self.description = "notes"

    def to_dict(self) -> dict:
        return {"ok": True, "error": None, "description": self.description}


def _capture_probe(monkeypatch) -> list[tuple[str, str, str]]:
    """Record the credentials the router probes with, without any network."""
    import deeptutor.services.rag.pipelines.ima.probe as probe_module

    calls: list[tuple[str, str, str]] = []

    async def fake_probe(client_id: str, api_key: str, knowledge_base_id: str, **_kwargs):
        calls.append((client_id, api_key, knowledge_base_id))
        return _ProbeResult()

    monkeypatch.setattr(probe_module, "probe_knowledge_base", fake_probe)
    return calls


def _ready_kb_manager(tmp_path: Path, name: str = "kb"):
    manager = knowledge_router_module.current_kb_manager()
    _store_entry(
        manager,
        name,
        {
            "path": name,
            "rag_provider": "cheap_first",
            "needs_reindex": False,
            "status": "ready",
        },
    )
    (manager.base_dir / name / "raw").mkdir(parents=True, exist_ok=True)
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
        json.dumps({"knowledge_bases": {"demo": {"path": "demo", "rag_provider": "cheap_first"}}}),
        encoding="utf-8",
    )
    (root / "demo").mkdir()
    return catalog


def _patch_server_probe(monkeypatch, *, ok: bool, error: str | None = None) -> None:
    """Stub the LightRAG server probe so router tests need no live server."""
    from deeptutor.services.rag.pipelines.lightrag_server import probe as probe_module

    async def _fake_probe(server_url: str, api_key: str = "", **_kwargs):
        result = probe_module.ServerProbe(base_url=server_url.rstrip("/"))
        result.ok = ok
        result.reachable = ok
        result.auth_required = bool(api_key)
        result.auth_ok = ok
        result.error = error
        return result

    monkeypatch.setattr(probe_module, "probe_server", _fake_probe)


def _patch_weknora_probe(monkeypatch, *, ok: bool, error: str | None = None) -> None:
    from deeptutor.services.rag.pipelines.weknora import probe as probe_module

    async def _fake_probe(server_url: str, api_key: str, knowledge_base_id: str, **_kwargs):
        result = probe_module.WeKnoraProbe(
            base_url=server_url.rstrip("/"),
            knowledge_base_id=knowledge_base_id,
        )
        result.ok = ok
        result.reachable = ok
        result.credentials_ok = ok
        result.knowledge_base_found = ok
        result.knowledge_base_name = "Research" if ok else None
        result.error = error
        return result

    monkeypatch.setattr(probe_module, "probe_weknora", _fake_probe)


def _write_upload_task_kb(tmp_path: Path) -> Path:
    base_dir = knowledge_router_module.current_kb_base_dir()
    kb_dir = base_dir / "kb"
    (kb_dir / "raw").mkdir(parents=True)
    _write_ready_cheap_first_version(kb_dir)
    (base_dir / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "kb": {
                        "path": "kb",
                        "rag_provider": "cheap_first",
                        "status": "ready",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return base_dir
