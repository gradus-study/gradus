"""Paths, contract helpers and the scripted bridge endpoint of the retrieval contract gate.

Kept out of ``conftest.py`` so the test module never has to ``from conftest import ...``: the gate
has to stay collectable next to ``tests/conftest.py`` without a module-name clash.
"""

from __future__ import annotations

from contextlib import contextmanager
import importlib
import json
import sys
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

import httpx

ROOT = Path(__file__).resolve().parents[2]
for _path in (
    ROOT,
    ROOT / "plugin",
    ROOT / "tests" / "support",
    ROOT / "tests" / "integration",
    ROOT / "tests" / "stubs",
):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

CONTRACTS = ROOT.parent / "contracts"
SEARCH_SCHEMA = CONTRACTS / "dt.retrieval_search.v5.json"
FIGURES_SCHEMA = CONTRACTS / "dt.retrieval_figures.v4.json"
ERROR_SCHEMA = CONTRACTS / "dt.error.v1.json"
UNSUPPORTED_EXAMPLE = CONTRACTS / "examples" / "dt.error.v1" / "envelope.400_unsupported_schema_version.json"

LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost", "testserver"})


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def definition(path: Path, role: str) -> dict[str, Any]:
    document = load(path)
    return document["$defs"][document["x-roles"][role]]


def errors(path: Path, role: str, instance: Any) -> list[str]:
    from jsonschema import Draft202012Validator

    document = load(path)
    root = {key: value for key, value in document.items() if key != "x-roles"}
    root["$ref"] = f"#/$defs/{document['x-roles'][role]}"
    Draft202012Validator.check_schema(root)
    return [error.message for error in Draft202012Validator(root).iter_errors(instance)]


def example(schema: str, name: str) -> dict[str, Any]:
    return load(CONTRACTS / "examples" / schema / name)


def bridge_module() -> Any:
    return importlib.import_module("service.tm_service.bridge")


def client() -> Any:
    """The real bridge client over a scripted endpoint."""
    from service.tm_service.bridge import BridgeSettings, DeepTutorBridgeClient

    settings = BridgeSettings("http://dt.test", "synthetic-token-0123456789", timeout_seconds=1.0)
    return DeepTutorBridgeClient(settings, "grant-1", "ws", "u1", "turn-1", ["kb-a"])


@contextmanager
def scripted(status: int, payload: Any) -> Iterator[Any]:
    """Replace the bridge's HTTP transport; every request body is recorded on ``endpoint.requests``."""

    class Endpoint:
        def __init__(self) -> None:
            self.status = status
            self.payload = payload
            self.requests: list[tuple[str, dict[str, Any]]] = []

    endpoint = Endpoint()

    def handler(request: httpx.Request) -> httpx.Response:
        endpoint.requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(endpoint.status, json=endpoint.payload)

    real = httpx.AsyncClient
    patch = mock.patch.object(
        bridge_module().httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs),
    )
    patch.start()
    try:
        yield endpoint
    finally:
        patch.stop()


def run(coro: Any) -> Any:
    import asyncio

    return asyncio.run(coro)


# The tm-service harness (local stub model backend + loopback retrieval server) is reused from the
# integration tests so the gate drives the real pipe and the real NDJSON stream. Imported here so
# the path setup above runs first; ``conftest.py`` re-exports the two fixtures.
from test_tm_bridge import (  # noqa: F401,E402  (fixtures + helpers)
    _bridge_factory,
    _events,
    _turn_body,
    _LoopbackRetrieval,
    model_backend,
    service_files,
)
from test_tm_service import TOKEN  # noqa: F401,E402
