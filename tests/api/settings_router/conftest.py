# MIT-licensed project file (not derived from DeepTutor sources).
"""The settings routes as the server mounts them, for accounts that sign in with a real token."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.module_routes import mount_module_routes
from deeptutor.api.router_loader import RouterLoader
from deeptutor.services.auth import create_token
from deeptutor.services.embedding.client import get_embedding_client, reset_embedding_client
from deeptutor.services.llm.client import get_llm_client, reset_llm_client
from deeptutor.services.llm.config import clear_llm_config_cache
from deeptutor.services.llm.factory import complete
from tests.multi_user.conftest import as_user as as_user


def _forget_model_clients() -> None:
    clear_llm_config_cache()
    reset_llm_client()
    reset_embedding_client()


@pytest.fixture(scope="session")
def routes() -> FastAPI:
    """All product routes with the sign-in rules of the module manifests; they hold no state."""
    app = FastAPI()
    mount_module_routes(app, RouterLoader(app, lazy=True))
    return app


@pytest.fixture
def site(routes, mu_isolated_root) -> Iterator[FastAPI]:
    """The server on empty data of its own."""
    _forget_model_clients()
    yield routes
    _forget_model_clients()


@pytest.fixture
def visitor(site) -> TestClient:
    """A browser that has not signed in."""
    return TestClient(site)


@pytest.fixture
def sign_in(site, make_user) -> Callable[..., TestClient]:
    def client(uid: str, role: str = "user") -> TestClient:
        user = make_user(uid, role=role)
        headers = {"Authorization": f"Bearer {create_token(user.username, role, user.id)}"}
        return TestClient(site, headers=headers)

    return client


@pytest.fixture
def admin(sign_in) -> TestClient:
    return sign_in("boss", role="admin")


@pytest.fixture
def student(sign_in) -> TestClient:
    return sign_in("alice")


@pytest.fixture
def admin_settings(mu_isolated_root) -> Path:
    """Where the server keeps the settings of administrators and of the deployment."""
    folder = mu_isolated_root / "data" / "user" / "settings"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@pytest.fixture
def interface_file(mu_isolated_root) -> Path:
    """The saved interface preferences of the student ``alice``."""
    folder = mu_isolated_root / "data" / "users" / "alice" / "user" / "settings"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "interface.json"


def _service(name: str, model: dict[str, Any], base_url: str, api_key: str) -> dict[str, Any]:
    profile = {
        "id": f"{name}-profile",
        "name": f"First {name} provider",
        "binding": "openai",
        "base_url": base_url,
        "api_key": api_key,
        "models": [{"id": f"{name}-model", "name": model["model"], **model}],
    }
    return {
        "active_profile_id": profile["id"],
        "active_model_id": f"{name}-model",
        "profiles": [profile],
    }


@pytest.fixture
def make_catalog() -> Callable[[str], dict[str, Any]]:
    """Two services whose model names, addresses and keys all contain ``tag``."""

    def build(tag: str) -> dict[str, Any]:
        return {
            "version": 1,
            "services": {
                "llm": _service(
                    "llm",
                    {"model": f"chat-{tag}"},
                    f"http://{tag}-llm.example/v1",
                    f"{tag}-llm-key",
                ),
                "embedding": _service(
                    "embedding",
                    {"model": f"vectors-{tag}", "dimension": "3"},
                    f"http://{tag}-vectors.example/v1/embeddings",
                    f"{tag}-vectors-key",
                ),
            },
        }

    return build


@pytest.fixture
def catalog_file(admin_settings, make_catalog, casdoor_models) -> Path:
    """The stored model catalog, which starts as ``make_catalog("old")``."""
    casdoor_models(deepcopy(make_catalog("old")))
    return admin_settings / "model_catalog.json"


class ProviderNetwork(ThreadingHTTPServer):
    """An HTTP proxy that answers for every model provider and keeps each request."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Provider)
        self.requests: list[dict[str, Any]] = []
        self.models: list[str] = []
        self.status = 200


class _Provider(BaseHTTPRequestHandler):
    server: ProviderNetwork

    def _answer(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}")
        self.server.requests.append(
            {
                "url": self.path,
                "authorization": self.headers.get("Authorization"),
                "x-api-key": self.headers.get("x-api-key"),
                "model": body.get("model"),
            }
        )
        if self.path.endswith("/models"):
            reply: dict[str, Any] = {"data": [{"id": name} for name in self.server.models]}
        elif self.path.endswith("/embeddings"):
            reply = {"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]}
        else:
            message = {"role": "assistant", "content": "ok"}
            reply = {"choices": [{"index": 0, "message": message, "finish_reason": "stop"}]}
        content = json.dumps(reply).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    do_GET = do_POST = _answer

    def log_message(self, *args: Any) -> None:
        """Keep the test output free of access logs."""


@pytest.fixture
def provider_network(monkeypatch) -> Iterator[ProviderNetwork]:
    """Every ``http://`` request of the product's own clients arrives here instead of the network."""
    network = ProviderNetwork()
    threading.Thread(target=network.serve_forever, kwargs={"poll_interval": 0.01}).start()
    for name in ("no_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    for name in ("http_proxy", "HTTP_PROXY"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{network.server_port}")
    yield network
    network.shutdown()
    network.server_close()


@pytest.fixture
def ask_models(as_user, provider_network) -> Callable[[], list[tuple[str, str, str]]]:
    """Use both shared clients and the current configuration once; returns what was sent."""

    async def ask() -> None:
        await complete("Say ok.")
        await get_llm_client().complete("Say ok.")
        await get_embedding_client().embed(["ok"])

    def send() -> list[tuple[str, str, str]]:
        provider_network.requests.clear()
        with as_user("boss", role="admin"):
            asyncio.run(ask())
        return [
            (request["url"], request["authorization"], request["model"])
            for request in provider_network.requests
        ]

    return send
