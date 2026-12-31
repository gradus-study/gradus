# Modified by the Gradus project, 2026.
from __future__ import annotations

from pathlib import Path

import pytest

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


def test_assert_not_connected_kb_blocks_connected_writes() -> None:
    from fastapi import HTTPException

    guard = knowledge_router_module._assert_not_connected_kb
    with pytest.raises(HTTPException) as excinfo:
        guard("kb", {"type": "linked"})
    assert excinfo.value.status_code == 409
    # An ordinary KB is writable — the guard is a no-op.
    guard("kb", {"path": "kb", "status": "ready"})
