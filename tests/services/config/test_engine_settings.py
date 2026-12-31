# Modified by the Gradus project, 2026.
"""Engine settings stored in RuntimeSettingsService, and the engine preflight."""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.services.config.runtime_settings import RuntimeSettingsService
from deeptutor.services.rag.preflight import engine_preflight


def test_preflight_shape_for_all_engines() -> None:
    for provider in ("library_search",):
        report = engine_preflight(provider)
        assert set(report) == {"ok", "checks"}
        assert isinstance(report["ok"], bool)
        assert report["checks"], f"{provider} should report at least one check"
        for check in report["checks"]:
            assert set(check) == {"key", "label", "ok", "detail", "optional"}
        # Overall ok ignores optional checks.
        required_ok = all(c["ok"] for c in report["checks"] if not c["optional"])
        assert report["ok"] == required_ok


def test_preflight_unknown_provider_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown RAG provider"):
        engine_preflight("does-not-exist")


def test_preflight_rejects_provider_returned_by_a_changed_resolver(monkeypatch) -> None:
    import deeptutor.services.rag.preflight as preflight

    monkeypatch.setattr(preflight, "resolve_provider_name", lambda _provider: "retired")
    with pytest.raises(ValueError, match="Unknown RAG provider: legacy-alias"):
        preflight.engine_preflight("legacy-alias")
