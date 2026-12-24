"""Shared JEV settings and grading must work without importing evidence internals."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from deeptutor.services.jev.config import DEFAULT_JEV_MODEL, JevConfig
from deeptutor.services.rag.pipelines.cheap_first.config import CheapFirstConfig


def test_shared_model_default_is_jev_116():
    assert DEFAULT_JEV_MODEL == "typesafe/jev-1.16"
    assert JevConfig().jev_model == DEFAULT_JEV_MODEL
    assert JevConfig.from_env({}).jev_model == DEFAULT_JEV_MODEL
    assert CheapFirstConfig.from_env({}).jev_model == DEFAULT_JEV_MODEL


@pytest.mark.parametrize("timeout", ["", "invalid", "nan", "inf", "0", "-1", "2.5"])
def test_retrieval_uses_shared_jev_settings_and_reads_credentials_at_request_time(timeout):
    environ = {
        "DEEPTUTOR_CHEAP_FIRST_JEV_URL": " https://jev.example.invalid/decisions ",
        "DEEPTUTOR_CHEAP_FIRST_JEV_MODEL": " custom/model ",
        "DEEPTUTOR_CHEAP_FIRST_JEV_API_KEY_ENV": " TEST_JEV_KEY ",
        "DEEPTUTOR_CHEAP_FIRST_JUDGE_TIMEOUT_SECONDS": timeout,
    }
    shared = JevConfig.from_env(environ)
    retrieval = CheapFirstConfig.from_env(environ)
    for config in (shared, retrieval):
        assert config.jev_url == "https://jev.example.invalid/decisions"
        assert config.jev_model == "custom/model"
        assert config.judge_timeout_seconds == (2.5 if timeout == "2.5" else 10.0)
        assert not config.is_configured(environ)
    environ["TEST_JEV_KEY"] = "first"
    for config in (shared, retrieval):
        assert config.is_configured(environ)
        assert config.jev_api_key(environ) == "first"
    environ["TEST_JEV_KEY"] = "rotated"
    for config in (shared, retrieval):
        assert config.jev_api_key(environ) == "rotated"


@pytest.mark.parametrize("url", ["relative", "ftp://example.test", "https://user:key@example.test"])
def test_both_callers_reject_invalid_jev_endpoints(url):
    for config in (JevConfig, CheapFirstConfig):
        with pytest.raises(ValueError, match="DEEPTUTOR_CHEAP_FIRST_JEV_URL"):
            config.from_env({"DEEPTUTOR_CHEAP_FIRST_JEV_URL": url})


def test_grading_does_not_import_evidence_or_validate_retrieval_only_settings():
    repo_root = Path(__file__).resolve().parents[2]
    script = textwrap.dedent(
        """
        import asyncio
        import os
        import sys

        sys.modules["deeptutor.services.rag"] = None
        os.environ.update({
            "DEEPTUTOR_CHEAP_FIRST_JEV_URL": "https://jev.example.invalid/decisions",
            "DEEPTUTOR_CHEAP_FIRST_JEV_API_KEY_ENV": "TEST_JEV_KEY",
            "TEST_JEV_KEY": "synthetic-key",
            "DEEPTUTOR_CHEAP_FIRST_TYPE_SCHEME": "invalid-retrieval-setting",
        })
        from deeptutor.learning import fill_blank_jev
        from deeptutor.services.jev.client import JevClient
        from deeptutor.services.jev.prompt_pack import JevPrompts

        assert fill_blank_jev.default_client() is not None
        assert fill_blank_jev.JevPrompts.state_limit() == JevPrompts.state_budget(4000)
        async def capture(body):
            assert body["state"].startswith(JevPrompts.state_notice() + "\\n")
            return {"answers": {}}
        assert asyncio.run(fill_blank_jev.call(capture, {"state": "answer"})) == {"answers": {}}
        print("ok")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo_root,
        env={**os.environ, "PYTHONPATH": str(repo_root)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
