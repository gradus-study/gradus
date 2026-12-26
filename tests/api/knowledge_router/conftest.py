# Modified by the Gradus project, 2026.
from __future__ import annotations

from pathlib import Path

import pytest

import deeptutor.services.config as config_module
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
def ima_account(tmp_path: Path, monkeypatch) -> RuntimeSettingsService:
    """Account-level IMA settings backed by a throwaway directory."""
    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    monkeypatch.setattr(config_module, "get_runtime_settings_service", lambda: service)
    return service
