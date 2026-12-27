# Modified by the Gradus project, 2026.
"""Engine settings stored in RuntimeSettingsService, and the engine preflight."""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.services.config.runtime_settings import RuntimeSettingsService
from deeptutor.services.rag.preflight import engine_preflight


def test_lightrag_server_defaults_round_trip_without_exposing_shape_drift(
    tmp_path: Path,
) -> None:
    svc = RuntimeSettingsService(tmp_path, process_env={})
    assert svc.load_lightrag_server() == {
        "version": 1,
        "server_url": "",
        "api_key": "",
    }

    saved = svc.save_lightrag_server(
        {"server_url": " http://localhost:9621/ ", "api_key": " secret "}
    )
    assert saved == {
        "version": 1,
        "server_url": "http://localhost:9621",
        "api_key": "secret",
    }
    assert (tmp_path / "lightrag_server.json").exists()


def test_preflight_shape_for_all_engines() -> None:
    for provider in ("library_search", "lightrag-server", "ima"):
        report = engine_preflight(provider)
        assert set(report) == {"ok", "checks"}
        assert isinstance(report["ok"], bool)
        assert report["checks"], f"{provider} should report at least one check"
        for check in report["checks"]:
            assert set(check) == {"key", "label", "ok", "detail", "optional"}
        # Overall ok ignores optional checks.
        required_ok = all(c["ok"] for c in report["checks"] if not c["optional"])
        assert report["ok"] == required_ok


def test_preflight_unknown_provider_falls_back_to_default() -> None:
    # Unknown providers normalize to the default (library_search) engine.
    report = engine_preflight("does-not-exist")
    assert report == engine_preflight("library_search")
