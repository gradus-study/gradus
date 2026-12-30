# MIT-licensed project file (not derived from DeepTutor sources).
"""Admin API tests for per-library vector index status and manual rebuild."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import httpx
import pytest

from deeptutor.api.routers.auth import require_auth
from deeptutor.core.errors import AccessError
from deeptutor.knowledge.document_registry import ensure_library_label
from tests._knowledge_router_import import import_knowledge_router
from tests._support.auth import signed_session_token

_SERVICE_URL = "http://library-search.test"
_SERVICE_TOKEN = "test-service-token"
_REAL_ASYNC_CLIENT = httpx.AsyncClient
_CONTRACT_VERSIONS = {
    "search": "lib.search.v2",
    "rerank": "lib.rerank.v1",
    "add_document": "lib.add_document.v1",
    "remove_document": "lib.remove_document.v1",
    "move_document": "lib.move_document.v1",
    "rebuild": "lib.rebuild.v1",
    "status": "lib.status.v2",
    "read": "lib.read.v1",
    "error": "lib.error.v1",
}


def _install_mock_transport(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    def build_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", build_client)


@pytest.fixture
def vector_api(make_user, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LIBRARY_SEARCH_SERVICE_URL", _SERVICE_URL)
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", _SERVICE_TOKEN)

    knowledge = import_knowledge_router()
    users = {
        "owner": make_user("owner", role="user"),
        "admin": make_user("admin", role="admin"),
        "outsider": make_user("outsider", role="user"),
    }

    app = FastAPI()
    app.include_router(knowledge.router, prefix="/api", dependencies=[Depends(require_auth)])

    @app.exception_handler(AccessError)
    async def denied(_request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    client = TestClient(app)

    def call(user: str, method: str, path: str, **kwargs: Any):
        token = signed_session_token(users[user].id)
        return client.request(
            method,
            "/api/knowledge-bases" + path,
            headers={"Authorization": f"Bearer {token}"},
            **kwargs,
        )

    created = call("owner", "POST", "", data={"name": "textbook", "rag_provider": "library_search"})
    assert created.status_code == 200, created.text
    kb_dir: Path = users["owner"].scope.root / "knowledge_bases" / "textbook"
    label = ensure_library_label(kb_dir / "metadata.json")

    yield call, "/account:owner:kb:textbook", kb_dir, label
    client.close()


def _status_body(
    label: str,
    *,
    vector_state: str,
    reason_code: str,
    last_updated_at: str | None = "2026-12-29T12:00:00Z",
    clipped_ratio: float | None = 0.02,
    operation_id: str | None = None,
    document_count: int = 5,
    vector_documents_disabled: int = 1,
    vector_documents_complete: int = 4,
    vector_documents_backfilling: int = 0,
) -> dict[str, Any]:
    return {
        "schema_version": "lib.status.v2",
        "contract_versions": _CONTRACT_VERSIONS,
        "service_state": "loading" if vector_state == "loading" else "ready",
        "libraries": [
            {
                "library_id": label,
                "vector_state": vector_state,
                "reason_code": reason_code,
                "last_updated_at": last_updated_at,
                "clipped_ratio": clipped_ratio,
                "operation_id": operation_id,
                "fulltext_available": True,
                "fulltext_version": "v1",
                "fulltext_schema_version": 1,
                "document_count": document_count,
                "vector_documents_disabled": vector_documents_disabled,
                "vector_documents_complete": vector_documents_complete,
                "vector_documents_backfilling": vector_documents_backfilling,
            }
        ],
    }


@pytest.mark.parametrize(
    ("vector_state", "reason_code", "operation_id", "clipped_ratio", "complete", "backfilling"),
    [
        ("ready", "none", None, 0.01, 4, 0),
        ("missing", "vector_index_missing", None, None, 0, 0),
        ("backfilling", "none", "op-123", 0.03, 2, 2),
        ("corrupt", "vector_index_corrupt", None, None, 0, 0),
        ("model_mismatch", "vector_model_mismatch", None, None, 0, 0),
        ("error", "vector_backfill_failed", "op-err", None, 1, 0),
        ("loading", "service_loading", None, None, 0, 0),
        ("disabled", "none", None, None, 0, 0),
    ],
)
def test_get_vector_status_returns_all_fields(
    vector_api,
    monkeypatch: pytest.MonkeyPatch,
    vector_state: str,
    reason_code: str,
    operation_id: str | None,
    clipped_ratio: float | None,
    complete: int,
    backfilling: int,
):
    call, ref, _kb_dir, label = vector_api
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/lib/status"
        captured.append(json.loads(request.content))
        return httpx.Response(
            200,
            json=_status_body(
                label,
                vector_state=vector_state,
                reason_code=reason_code,
                operation_id=operation_id,
                clipped_ratio=clipped_ratio,
                vector_documents_complete=complete,
                vector_documents_backfilling=backfilling,
            ),
        )

    _install_mock_transport(monkeypatch, handler)
    response = call("owner", "GET", f"{ref}/vector-status")

    assert response.status_code == 200, response.text
    assert captured == [{"schema_version": "lib.status.v2", "library_ids": [label]}]
    assert response.json() == {
        "vector_state": vector_state,
        "reason_code": reason_code,
        "last_updated_at": "2026-12-29T12:00:00Z",
        "clipped_ratio": clipped_ratio,
        "operation_id": operation_id,
        "document_count": 5,
        "vector_documents_disabled": 1,
        "vector_documents_complete": complete,
        "vector_documents_backfilling": backfilling,
    }


def test_get_vector_status_handles_errors_and_permissions(
    vector_api, monkeypatch: pytest.MonkeyPatch
):
    call, ref, kb_dir, _label = vector_api

    assert call("outsider", "GET", f"{ref}/vector-status").status_code in {403, 404}

    def not_found(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"error": {"code": "library_not_found", "message": "Library does not exist."}},
        )

    _install_mock_transport(monkeypatch, not_found)
    assert call("owner", "GET", f"{ref}/vector-status").status_code == 404

    def unavailable(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    _install_mock_transport(monkeypatch, unavailable)
    assert call("owner", "GET", f"{ref}/vector-status").status_code == 503

    (kb_dir / "metadata.json").unlink()
    assert call("owner", "GET", f"{ref}/vector-status").status_code == 404


@pytest.mark.parametrize("state", ["queued", "running"])
def test_post_vector_rebuild_admin_succeeds(
    vector_api, monkeypatch: pytest.MonkeyPatch, state: str
):
    call, ref, _kb_dir, label = vector_api
    captured: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            (
                request.url.path,
                request.headers.get("authorization", ""),
                json.loads(request.content),
            )
        )
        return httpx.Response(
            202,
            json={
                "schema_version": "lib.rebuild.v1",
                "library_id": label,
                "operation_id": "op-rebuild-1",
                "state": state,
            },
        )

    _install_mock_transport(monkeypatch, handler)
    response = call("admin", "POST", f"{ref}/vector-rebuild")

    assert response.status_code == 200, response.text
    assert response.json() == {"operation_id": "op-rebuild-1", "state": state}
    assert captured == [
        (
            "/internal/lib/rebuild",
            f"Bearer {_SERVICE_TOKEN}",
            {"schema_version": "lib.rebuild.v1", "library_id": label},
        )
    ]


def test_post_vector_rebuild_rejects_non_admin(vector_api):
    call, ref, _kb_dir, _label = vector_api
    assert call("owner", "POST", f"{ref}/vector-rebuild").status_code == 403
    assert call("outsider", "POST", f"{ref}/vector-rebuild").status_code == 403


def test_post_vector_rebuild_error_mapping(vector_api, monkeypatch: pytest.MonkeyPatch):
    call, ref, kb_dir, _label = vector_api

    def not_found(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"error": {"code": "library_not_found", "message": "Library does not exist."}},
        )

    _install_mock_transport(monkeypatch, not_found)
    assert call("admin", "POST", f"{ref}/vector-rebuild").status_code == 404

    def unavailable(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    _install_mock_transport(monkeypatch, unavailable)
    assert call("admin", "POST", f"{ref}/vector-rebuild").status_code == 503

    def timeout(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    _install_mock_transport(monkeypatch, timeout)
    assert call("admin", "POST", f"{ref}/vector-rebuild").status_code == 503

    def bad_error_body(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="not json")

    _install_mock_transport(monkeypatch, bad_error_body)
    assert call("admin", "POST", f"{ref}/vector-rebuild").status_code == 503

    def invalid_response(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"operation_id": "op-1", "state": "unknown"})

    _install_mock_transport(monkeypatch, invalid_response)
    assert call("admin", "POST", f"{ref}/vector-rebuild").status_code == 503

    (kb_dir / "metadata.json").unlink()
    assert call("admin", "POST", f"{ref}/vector-rebuild").status_code == 404
