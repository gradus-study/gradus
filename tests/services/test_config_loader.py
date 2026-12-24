# Modified by the Gradus project, 2026.
from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.services.config.loader import (
    load_config_with_main,
    resolve_config_path,
)


def test_resolve_config_path_returns_existing_config(tmp_path: Path) -> None:
    settings_dir = tmp_path / "data" / "user" / "settings"
    settings_dir.mkdir(parents=True)
    (settings_dir / "custom.yaml").write_text("system:\n  language: en\n", encoding="utf-8")

    resolved, used_alias = resolve_config_path("custom.yaml", tmp_path)

    assert resolved == settings_dir / "custom.yaml"
    assert used_alias is False


def test_load_config_with_main_loads_config_file(tmp_path: Path) -> None:
    """``load_config_with_main`` reads the requested config file and injects
    runtime paths. It no longer auto-merges main.yaml — callers that need
    layered defaults are expected to do that explicitly.
    """
    settings_dir = tmp_path / "data" / "user" / "settings"
    settings_dir.mkdir(parents=True)
    (settings_dir / "custom.yaml").write_text(
        "custom:\n  limit: 5\nlogging:\n  level: INFO\n",
        encoding="utf-8",
    )

    config = load_config_with_main("custom.yaml", tmp_path)

    assert config["custom"]["limit"] == 5
    assert config["logging"]["level"] == "INFO"


def test_load_config_with_main_raises_for_unknown_missing_config(tmp_path: Path) -> None:
    settings_dir = tmp_path / "data" / "user" / "settings"
    settings_dir.mkdir(parents=True)
    (settings_dir / "main.yaml").write_text("system:\n  language: en\n", encoding="utf-8")

    with pytest.raises(FileNotFoundError):
        load_config_with_main("nonexistent_module.yaml", tmp_path)


def test_legacy_memory_settings_in_main_yaml_still_load(tmp_path: Path) -> None:
    settings_dir = tmp_path / "data" / "user" / "settings"
    settings_dir.mkdir(parents=True)
    (settings_dir / "main.yaml").write_text(
        "memory:\n  update:\n    l2_budget: 37\n",
        encoding="utf-8",
    )

    config = load_config_with_main("main.yaml", tmp_path)

    assert config["memory"]["update"]["l2_budget"] == 37


def test_reason_tool_keeps_legacy_llm_settings_without_loop_knobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.services.config import capabilities_settings, loader

    (tmp_path / "agents.yaml").write_text(
        "capabilities:\n  solve:\n    temperature: 0.4\n    max_tokens: 9000\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(loader, "get_runtime_settings_dir", lambda *_: tmp_path)
    monkeypatch.setattr(capabilities_settings, "get_runtime_settings_dir", lambda *_: tmp_path)
    monkeypatch.setattr(
        capabilities_settings.ConfigManager,
        "load_config",
        lambda *_: {"capabilities": {"solve": {"max_rounds": 99, "max_replans": 99}}},
    )

    expected = {"temperature": 0.4, "max_tokens": 9000}
    assert loader.get_agent_params("solve") == expected
    assert capabilities_settings.capabilities_settings_dict()["solve"] == expected


def test_capabilities_settings_ignores_retired_co_writer_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.services.config import capabilities_settings

    (tmp_path / "agents.yaml").write_text(
        "capabilities:\n  co_writer:\n    temperature: 0.9\n    max_tokens: 1234\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        capabilities_settings, "_agents_yaml_path", lambda: tmp_path / "agents.yaml"
    )
    monkeypatch.setattr(
        capabilities_settings.ConfigManager,
        "load_config",
        lambda *_: {},
    )

    settings = capabilities_settings.capabilities_settings_dict()

    assert "co_writer" not in settings
    assert "question" not in settings
    assert "research" in settings


def test_old_question_settings_load_and_survive_save(tmp_path, monkeypatch) -> None:
    import yaml

    from deeptutor.services.config import capabilities_settings

    path = tmp_path / "agents.yaml"
    path.write_text(
        "capabilities:\n  deep_question:\n    temperature: 0.9\n  question:\n    max_tokens: 1234\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(capabilities_settings, "_agents_yaml_path", lambda: path)
    monkeypatch.setattr(capabilities_settings.ConfigManager, "load_config", lambda *_: {})
    settings = capabilities_settings.capabilities_settings_dict()
    assert "deep_question" not in settings
    assert "question" not in settings
    capabilities_settings.save_capabilities_settings({"solve": {"temperature": 0.4}})
    persisted = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert persisted["capabilities"]["deep_question"] == {"temperature": 0.9}
    assert persisted["capabilities"]["question"] == {"max_tokens": 1234}
