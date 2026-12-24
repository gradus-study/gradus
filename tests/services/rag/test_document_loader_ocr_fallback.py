"""Behavioral tests for the configured scanned-PDF OCR fallback."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest


def _install_sequential_parse_service(
    monkeypatch: pytest.MonkeyPatch,
    outcomes: list[object],
) -> list[tuple[str, str | None]]:
    import deeptutor.services.parsing as parsing

    calls: list[tuple[str, str | None]] = []

    class _SequentialStubService:
        def parse(self, source_path, engine=None, **_kwargs):  # noqa: ANN001
            calls.append((Path(source_path).name, engine))
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    monkeypatch.setattr(parsing, "get_parse_service", lambda: _SequentialStubService())
    return calls


def _default_parsing_settings() -> dict:
    from deeptutor.services.config.runtime_settings import DEFAULT_DOCUMENT_PARSING_SETTINGS

    return deepcopy(DEFAULT_DOCUMENT_PARSING_SETTINGS)


def _failure_for(run, source: Path) -> dict:
    return run.data["documents"][run.source_key(source)]


def test_auto_ocr_fallback_default_save_load_and_legacy_missing_key(tmp_path: Path) -> None:
    from deeptutor.services.config.runtime_settings import RuntimeSettingsService

    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    assert (
        service.load_document_parsing(include_process_overrides=False)["auto_ocr_fallback"] is False
    )

    saving = service.save_document_parsing({"auto_ocr_fallback": True})
    assert saving["auto_ocr_fallback"] is True
    reloaded = RuntimeSettingsService(tmp_path / "settings", process_env={})
    assert (
        reloaded.load_document_parsing(include_process_overrides=False)["auto_ocr_fallback"] is True
    )

    legacy_dir = tmp_path / "legacy-settings"
    legacy_dir.mkdir()
    (legacy_dir / "document_parsing.json").write_text(
        json.dumps({"version": 2, "engine": "mineru", "engines": {}}),
        encoding="utf-8",
    )
    legacy = RuntimeSettingsService(legacy_dir, process_env={})
    assert (
        legacy.load_document_parsing(include_process_overrides=False)["auto_ocr_fallback"] is False
    )
