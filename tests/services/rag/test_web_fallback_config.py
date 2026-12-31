"""Web fallback threshold defaults and validated overrides."""

import pytest

from deeptutor.services.rag.pipelines.library_search.web_fallback_config import WebFallbackConfig


@pytest.mark.parametrize(
    "raw,expected",
    [(None, 0.5), ("0", 0.0), ("1", 1.0), ("0.7", 0.7), ("invalid", 0.5), ("1.1", 0.5)],
)
def test_web_threshold_keeps_its_default_and_validated_override(monkeypatch, raw, expected):
    name = "DEEPTUTOR_KB_HYBRID_WEB_THRESHOLD"
    monkeypatch.delenv(name, raising=False)
    if raw is not None:
        monkeypatch.setenv(name, raw)
    assert WebFallbackConfig.from_env().web_threshold == expected
