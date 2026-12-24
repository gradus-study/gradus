"""HTTP Modal config loading in ``ocr_incremental.json`` (no subprocess python/repo fields needed).

Synthetic settings files only; no subprocess, no network."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json

from deeptutor.services.ocr_incremental import config as cfg


def _write(tmp_path, modal):
    path = tmp_path / "ocr_incremental.json"
    path.write_text(json.dumps({"version": 1, "modal": modal}), encoding="utf-8")
    return path


def test_modal_config_allows_http_only_without_python_or_repo(tmp_path):
    settings = cfg.load_settings(_write(tmp_path, {"max_usd": 0.75}))
    assert settings is not None and settings.modal is not None
    assert settings.modal.max_usd == 0.75
    assert settings.modal.service_url is None


def test_modal_config_parses_optional_service_url(tmp_path):
    settings = cfg.load_settings(_write(tmp_path, {"url": "https://ocr.example.com/"}))
    assert settings is not None and settings.modal is not None
    assert settings.modal.service_url == "https://ocr.example.com/"


def test_modal_config_ignores_legacy_python_fields(tmp_path):
    settings = cfg.load_settings(
        _write(tmp_path, {"python": "/py", "ocr_serving_repo": "/repo", "pythonpath": ["/extra"]})
    )
    assert settings is not None and settings.modal is not None
    assert settings.modal.max_pages_per_call == 60
