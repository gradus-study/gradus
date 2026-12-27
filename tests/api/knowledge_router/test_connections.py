# Modified by the Gradus project, 2026.
from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.services.rag.pipelines.ima.client import (
    ImaAPIError,
    ImaAuthError,
    ImaRateLimitError,
)
from tests._knowledge_router_import import import_knowledge_router
from tests.account_fixtures import auth_headers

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


import httpx

from tests.api.knowledge_router.support import (
    _build_app,
    _install_http_transport,
)


def test_list_ima_returns_normalized_page(monkeypatch) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("search_knowledge_base"):
            return httpx.Response(
                200,
                json={
                    "retcode": 0,
                    "data": {
                        "info_list": [{"id": "kb-1", "name": "My Library"}],
                        "next_cursor": "cursor-2",
                        "is_end": False,
                    },
                },
            )
        return httpx.Response(
            200, json={"retcode": 0, "data": {"infos": {"kb-1": {"description": "notes"}}}}
        )

    _install_http_transport(monkeypatch, httpx.MockTransport(respond))
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/list-ima",
            json={
                "client_id": " private-client ",
                "api_key": " private-key ",
                "cursor": " cursor-1 ",
                "limit": 20,
            },
        )

    assert response.status_code == 200
    assert len(requests) == 2
    assert requests[0].url.path.endswith("search_knowledge_base")
    assert requests[0].headers["ima-openapi-clientid"] == "private-client"
    assert requests[0].headers["ima-openapi-apikey"] == "private-key"
    assert requests[0].read() == b'{"query":"","cursor":"cursor-1","limit":20}'
    assert response.json() == {
        "knowledge_bases": [{"id": "kb-1", "name": "My Library", "description": "notes"}],
        "next_cursor": "cursor-2",
        "is_end": False,
    }
    assert "private-client" not in response.text
    assert "private-key" not in response.text


def test_list_ima_returns_an_empty_final_page(monkeypatch) -> None:
    _install_http_transport(
        monkeypatch,
        httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={"retcode": 0, "data": {"info_list": [], "next_cursor": "", "is_end": True}},
            )
        ),
    )

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/list-ima",
            json={"client_id": "cid", "api_key": "key"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "knowledge_bases": [],
        "next_cursor": "",
        "is_end": True,
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"client_id": "", "api_key": "key"},
        {"client_id": "cid", "api_key": ""},
        {"client_id": "   ", "api_key": "key"},
        {"client_id": "cid", "api_key": "   "},
    ],
)
def test_list_ima_rejects_missing_credentials(payload: dict) -> None:
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/list-ima", json=payload)

    assert response.status_code == 400
    assert "required" in response.json()["detail"]


@pytest.mark.parametrize("limit", [0, 51])
def test_list_ima_validates_official_page_limit(limit: int) -> None:
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/list-ima",
            json={"client_id": "cid", "api_key": "key", "limit": limit},
        )

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("error", "expected_status", "expected_detail"),
    [
        (ImaAuthError("private-key rejected"), 401, "IMA rejected the supplied credentials."),
        (ImaRateLimitError("private-key throttled"), 429, "IMA rate limit reached."),
        (ImaAPIError("private-key appeared upstream"), 502, "IMA returned an invalid response."),
        (RuntimeError("private-key transport failure"), 502, "Could not reach Tencent IMA."),
    ],
)
def test_list_ima_maps_upstream_errors_without_leaking_credentials(
    monkeypatch,
    error: Exception,
    expected_status: int,
    expected_detail: str,
) -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        if isinstance(error, ImaAuthError):
            return httpx.Response(200, json={"retcode": 20004, "errmsg": str(error)})
        if isinstance(error, ImaRateLimitError):
            return httpx.Response(200, json={"retcode": 20002, "errmsg": str(error)})
        if isinstance(error, ImaAPIError):
            return httpx.Response(200, json={"retcode": 100003, "errmsg": str(error)})
        raise httpx.ConnectError("private-key transport failure")

    _install_http_transport(monkeypatch, httpx.MockTransport(respond))

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/list-ima",
            json={"client_id": "private-client", "api_key": "private-key"},
        )

    assert response.status_code == expected_status
    assert expected_detail in response.json()["detail"]
    assert "private-client" not in response.text
    assert "private-key" not in response.text


def test_list_ima_falls_back_to_the_account_credentials(monkeypatch, ima_account) -> None:
    ima_account.save_ima({"client_id": "account-client", "api_key": "account-key"})

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["ima-openapi-clientid"] == "account-client"
        assert request.headers["ima-openapi-apikey"] == "account-key"
        if request.url.path.endswith("search_knowledge_base"):
            return httpx.Response(200, json={"retcode": 0, "data": {"info_list": []}})
        raise AssertionError("details request is unnecessary for an empty page")

    _install_http_transport(monkeypatch, httpx.MockTransport(respond))
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/list-ima", json={})

    assert response.status_code == 200


def test_list_ima_does_not_complete_half_a_supplied_pair(monkeypatch, ima_account) -> None:
    # Mixing one account's Client ID with another's key would fail at IMA with
    # a confusing verdict; ask for the missing half instead.
    ima_account.save_ima({"client_id": "account-client", "api_key": "account-key"})

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post("/api/knowledge-bases/list-ima", json={"client_id": "other"})

    assert response.status_code == 400
    assert "required" in response.json()["detail"]


def test_ima_config_reports_state_without_echoing_the_key(ima_account) -> None:
    with TestClient(_build_app(), headers=auth_headers()) as client:
        assert client.get("/api/knowledge-bases/rag-pipelines/ima/config").json() == {
            "client_id": "",
            "api_key_set": False,
            "configured": False,
        }

        response = client.put(
            "/api/knowledge-bases/rag-pipelines/ima/config",
            json={"client_id": " account-client ", "api_key": " private-key "},
        )

    assert response.status_code == 200
    assert response.json() == {
        "client_id": "account-client",
        "api_key_set": True,
        "configured": True,
    }
    assert "private-key" not in response.text
    assert ima_account.load_ima(include_process_overrides=False)["api_key"] == "private-key"


def test_ima_config_keeps_the_stored_key_when_omitted(ima_account) -> None:
    ima_account.save_ima({"client_id": "account-client", "api_key": "private-key"})

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.put(
            "/api/knowledge-bases/rag-pipelines/ima/config",
            json={"client_id": "renamed-client"},
        )

    assert response.status_code == 200
    assert response.json()["api_key_set"] is True
    stored = ima_account.load_ima(include_process_overrides=False)
    assert stored == {"version": 1, "client_id": "renamed-client", "api_key": "private-key"}


def test_ima_config_clears_the_key_on_an_empty_string(ima_account) -> None:
    ima_account.save_ima({"client_id": "account-client", "api_key": "private-key"})

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.put(
            "/api/knowledge-bases/rag-pipelines/ima/config",
            json={"api_key": ""},
        )

    assert response.json() == {
        "client_id": "account-client",
        "api_key_set": False,
        "configured": False,
    }


def test_ordinary_account_cannot_change_ima_configuration(make_user) -> None:
    from deeptutor.api.routers.auth import require_auth

    app = _build_app()
    user = make_user("ordinary-ima-config", role="user")

    async def authenticated():
        return user

    app.dependency_overrides[require_auth] = authenticated
    with TestClient(app) as client:
        response = client.put(
            "/api/knowledge-bases/rag-pipelines/ima/config",
            json={"client_id": "forbidden", "api_key": "forbidden"},
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "Admin access required"


def test_connect_ima_uses_the_account_pair_without_copying_it(
    monkeypatch, tmp_path: Path, ima_account
) -> None:
    ima_account.save_ima({"client_id": "account-client", "api_key": "account-key"})
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "retcode": 0,
                "data": {"infos": {"kb-1": {"name": "Research", "description": "synthetic"}}},
            },
        )

    _install_http_transport(monkeypatch, httpx.MockTransport(respond))
    manager = knowledge_router_module.current_kb_manager()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/connect-ima",
            json={"name": "IMA", "knowledge_base_id": "kb-1"},
        )

    assert response.status_code == 200
    # Probed with the account credentials …
    assert len(requests) == 1
    assert requests[0].headers["ima-openapi-clientid"] == "account-client"
    assert requests[0].headers["ima-openapi-apikey"] == "account-key"
    assert requests[0].read() == b'{"ids":["kb-1"]}'
    # … but the KB keeps only the pointer, so rotating the key keeps it working.
    entry = manager.config["knowledge_bases"]["IMA"]
    assert entry["knowledge_base_id"] == "kb-1"
    assert "client_id" not in entry and "api_key" not in entry


def test_connect_ima_pins_supplied_credentials_to_the_kb(
    monkeypatch, tmp_path: Path, ima_account
) -> None:
    ima_account.save_ima({"client_id": "account-client", "api_key": "account-key"})
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "retcode": 0,
                "data": {"infos": {"kb-2": {"name": "Research", "description": "synthetic"}}},
            },
        )

    _install_http_transport(monkeypatch, httpx.MockTransport(respond))
    manager = knowledge_router_module.current_kb_manager()

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/connect-ima",
            json={
                "name": "Other",
                "client_id": "other-client",
                "api_key": "other-key",
                "knowledge_base_id": "kb-2",
            },
        )

    assert response.status_code == 200
    assert requests[0].headers["ima-openapi-clientid"] == "other-client"
    assert requests[0].headers["ima-openapi-apikey"] == "other-key"
    assert requests[0].read() == b'{"ids":["kb-2"]}'
    entry = manager.config["knowledge_bases"]["Other"]
    assert entry["client_id"] == "other-client"
    assert entry["api_key"] == "other-key"


def test_probe_lightrag_server_endpoint_reports_verdict(monkeypatch) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/auth-status"
        return httpx.Response(200, json={"auth_configured": False, "core_version": "1.0"})

    _install_http_transport(monkeypatch, httpx.MockTransport(respond))
    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/probe-lightrag-server",
            json={"server_url": "http://localhost:9621", "api_key": "k"},
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["base_url"] == "http://localhost:9621"


def test_connect_lightrag_server_registers_pointer(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth-status":
            return httpx.Response(200, json={"auth_configured": True, "core_version": "1.0"})
        assert request.url.path == "/documents/pipeline_status"
        assert request.headers["X-API-Key"] == "secret"
        return httpx.Response(200, json={"status": "ok"})

    _install_http_transport(monkeypatch, httpx.MockTransport(respond))

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/connect-lightrag-server",
            json={
                "name": "remote-kb",
                "server_url": "http://localhost:9621/",
                "api_key": "secret",
                "search_mode": "MIX",
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["rag_provider"] == "lightrag-server"
    entry = manager.config["knowledge_bases"]["remote-kb"]
    assert entry["type"] == "lightrag_server"
    assert entry["server_url"] == "http://localhost:9621"
    assert entry["search_mode"] == "mix"  # normalized + validated


def test_connect_lightrag_server_rejects_unreachable(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()

    def unreachable(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("synthetic offline endpoint")

    _install_http_transport(monkeypatch, httpx.MockTransport(unreachable))

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/connect-lightrag-server",
            json={"name": "bad", "server_url": "http://nope:9621"},
        )

    assert response.status_code == 400
    assert "LightRAG" in response.json()["detail"]
    assert "bad" not in manager.config["knowledge_bases"]


def test_weknora_probe_and_connect_endpoints(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/knowledge-bases"
        assert request.headers["X-API-Key"] == "secret"
        return httpx.Response(200, json={"data": [{"id": "kb-1", "name": "Research"}]})

    _install_http_transport(monkeypatch, httpx.MockTransport(respond))

    with TestClient(_build_app(), headers=auth_headers()) as client:
        probe = client.post(
            "/api/knowledge-bases/probe-weknora",
            json={
                "server_url": "http://localhost:8080/",
                "api_key": "secret",
                "knowledge_base_id": "kb-1",
            },
        )
        connected = client.post(
            "/api/knowledge-bases/connect-weknora",
            json={
                "name": "weknora-kb",
                "server_url": "http://localhost:8080/",
                "api_key": "secret",
                "knowledge_base_id": "kb-1",
            },
        )

    assert probe.status_code == 200
    assert probe.json()["ok"] is True
    assert probe.json()["knowledge_base_name"] == "Research"
    assert connected.status_code == 200
    body = connected.json()
    assert body["rag_provider"] == "weknora"
    entry = manager.config["knowledge_bases"]["weknora-kb"]
    assert entry["server_url"] == "http://localhost:8080"
    assert entry["knowledge_base_id"] == "kb-1"


def test_weknora_connection_routes_are_admin_gated() -> None:
    from deeptutor.api.routers.auth import require_admin

    routes = {
        route.path: route
        for route in knowledge_router_module.router.routes
        if route.path in {"/knowledge-bases/probe-weknora", "/knowledge-bases/connect-weknora"}
    }
    assert set(routes) == {
        "/knowledge-bases/probe-weknora",
        "/knowledge-bases/connect-weknora",
    }
    for route in routes.values():
        assert any(dependency.call is require_admin for dependency in route.dependant.dependencies)


def test_connect_weknora_rejects_failed_probe(monkeypatch, tmp_path: Path) -> None:
    manager = knowledge_router_module.current_kb_manager()

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "different", "name": "Other"}]})

    _install_http_transport(monkeypatch, httpx.MockTransport(respond))

    with TestClient(_build_app(), headers=auth_headers()) as client:
        response = client.post(
            "/api/knowledge-bases/connect-weknora",
            json={
                "name": "bad",
                "server_url": "http://localhost:8080",
                "api_key": "secret",
                "knowledge_base_id": "missing",
            },
        )

    assert response.status_code == 400
    assert "WeKnora" in response.json()["detail"] or "Knowledge base" in response.json()["detail"]
    assert "bad" not in manager.config["knowledge_bases"]


def test_assert_not_connected_kb_blocks_connected_writes() -> None:
    from fastapi import HTTPException

    guard = knowledge_router_module._assert_not_connected_kb
    for kind in ("linked", "obsidian", "lightrag_server", "weknora"):
        with pytest.raises(HTTPException) as excinfo:
            guard("kb", {"type": kind})
        assert excinfo.value.status_code == 409
    # An ordinary KB is writable — the guard is a no-op.
    guard("kb", {"path": "kb", "status": "ready"})
