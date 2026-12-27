# Modified by the Gradus project, 2026.
from __future__ import annotations

import pytest

from deeptutor.services.config.runtime_settings import RuntimeSettingsService
from tests._knowledge_router_import import import_knowledge_router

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


@pytest.fixture(autouse=True)
def _isolated_knowledge_account(explicit_account):
    """Use the stored account and its real, isolated workspace."""
    yield explicit_account


@pytest.fixture
def ima_account() -> RuntimeSettingsService:
    """Use the real account scoped settings service in the isolated test home."""
    from deeptutor.services.config import get_runtime_settings_service

    return get_runtime_settings_service()
