# Modified by the Gradus project, 2026.
"""API surface tests for /api/capabilities/registered."""

from __future__ import annotations

import pytest

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except Exception:  # pragma: no cover
    FastAPI = None
    TestClient = None

pytestmark = pytest.mark.skipif(
    FastAPI is None or TestClient is None, reason="fastapi not installed"
)


@pytest.fixture
def client() -> TestClient:
    from deeptutor.api.routers import capabilities

    app = FastAPI()
    app.include_router(capabilities.router, prefix="/api/capabilities")
    return TestClient(app)


def test_registered_lists_the_builtin_capabilities(client) -> None:
    """The backend-owned descriptors are sorted and complete."""
    from deeptutor.runtime.bootstrap.builtin_capabilities import BUILTIN_CAPABILITY_CLASSES

    body = client.get("/api/capabilities/registered").json()
    descriptors = body["capabilities"]
    names = [item["id"] for item in descriptors]

    assert names == sorted(names)
    assert set(BUILTIN_CAPABILITY_CLASSES) <= set(names)
    assert "mastery_path" in names
    assert all(
        set(item) == {"id", "kind", "available", "manifest", "config_schema"}
        for item in descriptors
    )
    assert all(item["available"] is True for item in descriptors)


def test_plugin_capabilities_are_reported(client, monkeypatch) -> None:
    """A registered plugin capability is visible, which is what un-gates a page."""
    from deeptutor.runtime.registry import capability_registry as registry_module

    registry = registry_module.get_capability_registry()
    original = registry.get_manifests
    monkeypatch.setattr(
        registry,
        "get_manifests",
        lambda: [
            *original(),
            {
                "name": "example_capability",
                "kind": "turn",
                "description": "Example capability",
                "request_schema": {"type": "object"},
            },
        ],
    )

    descriptors = client.get("/api/capabilities/registered").json()["capabilities"]
    names = [item["id"] for item in descriptors]

    assert "example_capability" in names
    descriptor = next(item for item in descriptors if item["id"] == "example_capability")
    assert descriptor["config_schema"] == {"type": "object"}
