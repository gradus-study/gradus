# Modified by the Gradus project, 2026.
"""Tests for chat capability per-stage token configuration via agents.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
import pytest

from deeptutor.services.config import loader as loader_module
from deeptutor.services.config.loader import (
    DEFAULT_CHAT_PARAMS,
    get_chat_params,
)


def _write_agents_yaml(tmp_path: Path, content: dict[str, Any]) -> Path:
    settings_dir = tmp_path / "data" / "user" / "settings"
    settings_dir.mkdir(parents=True, exist_ok=True)
    agents_file = settings_dir / "agents.yaml"
    agents_file.write_text(yaml.dump(content), encoding="utf-8")
    return tmp_path


class TestGetChatParams:
    """Verify get_chat_params() correctly resolves capabilities.chat."""

    def test_returns_defaults_when_file_missing(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", tmp_path)
        params = get_chat_params()
        assert params == DEFAULT_CHAT_PARAMS

    def test_returns_defaults_when_chat_section_absent(self, tmp_path: Path, monkeypatch):
        project_root = _write_agents_yaml(
            tmp_path,
            {
                "capabilities": {"solve": {"temperature": 0.3}},
            },
        )
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        params = get_chat_params()
        assert params["temperature"] == DEFAULT_CHAT_PARAMS["temperature"]
        assert params["max_rounds"] == DEFAULT_CHAT_PARAMS["max_rounds"]
        assert params["exploring"]["max_tokens"] == 1600
        assert params["responding"]["max_tokens"] == 8000

    def test_overrides_specific_stage_only(self, tmp_path: Path, monkeypatch):
        project_root = _write_agents_yaml(
            tmp_path,
            {
                "capabilities": {
                    "chat": {
                        "responding": {"max_tokens": 12000},
                    },
                },
            },
        )
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        params = get_chat_params()
        assert params["responding"]["max_tokens"] == 12000
        assert params["temperature"] == 0.2
        assert params["exploring"]["max_tokens"] == 1600

    def test_overrides_temperature(self, tmp_path: Path, monkeypatch):
        project_root = _write_agents_yaml(
            tmp_path,
            {
                "capabilities": {"chat": {"temperature": 0.7}},
            },
        )
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        params = get_chat_params()
        assert params["temperature"] == 0.7
        assert params["responding"]["max_tokens"] == 8000

    def test_full_chat_block_round_trip(self, tmp_path: Path, monkeypatch):
        project_root = _write_agents_yaml(
            tmp_path,
            {
                "capabilities": {
                    "chat": {
                        "temperature": 0.4,
                        "max_rounds": 12,
                        "exploring": {"max_tokens": 2400},
                        "responding": {"max_tokens": 16000},
                    },
                },
            },
        )
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        params = get_chat_params()
        assert params["temperature"] == 0.4
        assert params["max_rounds"] == 12
        assert params["exploring"]["max_tokens"] == 2400
        assert params["responding"]["max_tokens"] == 16000

    def test_legacy_targeting_era_keys_filtered(self, tmp_path: Path, monkeypatch):
        """agents.yaml written by the targeting-era schema must not leak
        stale knobs into the merged params (they are no longer read)."""
        project_root = _write_agents_yaml(
            tmp_path,
            {
                "capabilities": {
                    "chat": {
                        "max_iterations": 16,
                        "max_explore_rounds": 3,
                        "max_act_rounds": 7,
                        "max_tool_steps": 6,
                        "targeting": {"max_tokens": 128},
                        "explore": {"max_tokens": 2000},
                        "act": {"max_tokens": 3000},
                        "responding": {"max_tokens": 9000},
                    },
                },
            },
        )
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        params = get_chat_params()
        assert params["responding"]["max_tokens"] == 9000
        for stale in (
            "max_iterations",
            "max_explore_rounds",
            "max_act_rounds",
            "max_tool_steps",
            "targeting",
            "explore",
            "act",
        ):
            assert stale not in params

    def test_unknown_stage_keys_ignored_without_crashing(self, tmp_path: Path, monkeypatch):
        """Forward-compat: extra keys in agents.yaml shouldn't break loading.

        The chat pipeline reads ``exploring`` / ``responding``. Other
        stage-shaped keys a user might have lying around from older
        templates (e.g. ``answer_now``, ``thinking``) are tolerated,
        not rejected.
        """
        project_root = _write_agents_yaml(
            tmp_path,
            {
                "capabilities": {
                    "chat": {
                        "responding": {"max_tokens": 9000},
                        "answer_now": {"max_tokens": 3000},
                        "thinking": {"max_tokens": 3000},
                        "acting": {"max_tokens": 3000},
                    },
                },
            },
        )
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        params = get_chat_params()
        assert params["responding"]["max_tokens"] == 9000
        assert "answer_now" not in params

    @pytest.mark.parametrize(
        ("responding", "expected"),
        [
            (None, 8000),
            ({"max_tokens": 5000}, 5000),
            ({"max_tokens": "5000"}, 5000),
            ({"max_tokens": "not-a-number"}, 8000),
            (12345, 8000),
        ],
    )
    def test_file_settings_reach_the_public_chat_token_budget(
        self, tmp_path: Path, monkeypatch, responding, expected
    ):
        from deeptutor.agents.loop.pipeline import AgenticLoopPipeline

        chat = {} if responding is None else {"responding": responding}
        project_root = _write_agents_yaml(tmp_path, {"capabilities": {"chat": chat}})
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        pipeline = AgenticLoopPipeline(language="en")
        assert pipeline.respond_max_tokens == expected
