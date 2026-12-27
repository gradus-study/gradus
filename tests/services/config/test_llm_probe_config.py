# Modified by the Gradus project, 2026.
"""Tests for LLM diagnostic probe max_tokens configuration via agents.yaml."""

from __future__ import annotations

from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import textwrap
import threading
from typing import Any

import httpx
import pytest
import yaml

from deeptutor.services.config import loader as loader_module
from deeptutor.services.config.loader import get_agent_params

# ---------------------------------------------------------------------------
# get_agent_params("llm_probe") — reads diagnostics.llm_probe from agents.yaml
# ---------------------------------------------------------------------------


def _write_agents_yaml(tmp_path: Path, content: dict[str, Any]) -> Path:
    settings_dir = tmp_path / "data" / "user" / "settings"
    settings_dir.mkdir(parents=True, exist_ok=True)
    agents_file = settings_dir / "agents.yaml"
    agents_file.write_text(yaml.dump(content), encoding="utf-8")
    return tmp_path


class TestGetAgentParamsLlmProbe:
    """Verify get_agent_params correctly resolves ``diagnostics.llm_probe``."""

    def test_reads_configured_max_tokens(self, tmp_path: Path, monkeypatch):
        project_root = _write_agents_yaml(
            tmp_path,
            {
                "diagnostics": {"llm_probe": {"max_tokens": 2048}},
            },
        )
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        params = get_agent_params("llm_probe")
        assert params["max_tokens"] == 2048

    def test_uses_the_seeded_probe_defaults_when_the_section_is_absent(
        self, tmp_path: Path, monkeypatch
    ):
        """A stale agents.yaml still gets the probe's own defaults.

        `get_agent_params` falls back to `DEFAULT_AGENTS_SETTINGS` before the
        generic 0.5/4096, so seeding `diagnostics.llm_probe` is what actually
        sets this — the module-level constant in `test_runner` is unreachable,
        since this function always returns both keys.
        """
        from deeptutor.services.setup.init import DEFAULT_AGENTS_SETTINGS

        project_root = _write_agents_yaml(
            tmp_path,
            {
                "capabilities": {"solve": {"temperature": 0.3}},
            },
        )
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        params = get_agent_params("llm_probe")
        seeded = DEFAULT_AGENTS_SETTINGS["diagnostics"]["llm_probe"]
        assert params["max_tokens"] == seeded["max_tokens"] == 4096
        # A diagnostic wants a reproducible answer, not a creative one.
        assert params["temperature"] == seeded["temperature"] == 0.1

    def test_uses_default_when_max_tokens_key_absent(self, tmp_path: Path, monkeypatch):
        project_root = _write_agents_yaml(
            tmp_path,
            {
                "diagnostics": {"llm_probe": {"temperature": 0.1}},
            },
        )
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        params = get_agent_params("llm_probe")
        assert params["max_tokens"] == 4096
        assert params["temperature"] == 0.1

    def test_custom_value_overrides_default(self, tmp_path: Path, monkeypatch):
        project_root = _write_agents_yaml(
            tmp_path,
            {
                "diagnostics": {"llm_probe": {"max_tokens": 512, "temperature": 0.2}},
            },
        )
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
        params = get_agent_params("llm_probe")
        assert params["max_tokens"] == 512
        assert params["temperature"] == 0.2


# ---------------------------------------------------------------------------
# _test_llm integration: verify probe picks up max_tokens from agents.yaml
# ---------------------------------------------------------------------------


@pytest.fixture()
def _patch_project_root(tmp_path: Path, monkeypatch):
    """Create a minimal agents.yaml and point PROJECT_ROOT at tmp_path."""
    project_root = _write_agents_yaml(
        tmp_path,
        {
            "diagnostics": {"llm_probe": {"max_tokens": 768}},
        },
    )
    monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)
    return project_root


class TestLlmProbeUsesAgentsYaml:
    """End-to-end: ConfigTestRunner._test_llm reads max_tokens from agents.yaml."""

    @pytest.fixture
    def llm_probe_http(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.endswith("/models"):
                    payload = {"data": [{"id": "gpt-4o-mini", "context_window": 128000}]}
                    self._respond(payload)
                    return
                self.send_error(404)

            def do_POST(self):
                length = int(self.headers.get("content-length", "0"))
                body = self.rfile.read(length)
                requests.append(
                    httpx.Request(
                        "POST",
                        f"http://127.0.0.1:{server.server_port}{self.path}",
                        content=body,
                        headers=dict(self.headers),
                    )
                )
                if self.path.endswith("/responses"):
                    payload = {
                        "id": "response-1",
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": "OK response"}],
                            }
                        ],
                    }
                else:
                    payload = {"choices": [{"message": {"content": "OK chat completion"}}]}
                self._respond(payload)

            def _respond(self, payload):
                content = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            def log_message(self, *_args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        catalog = {
            "version": 1,
            "services": {
                "llm": {
                    "active_profile_id": "llm-p",
                    "active_model_id": "llm-m",
                    "profiles": [
                        {
                            "id": "llm-p",
                            "name": "Synthetic LLM",
                            "binding": "openai",
                            "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                            "api_key": "synthetic-llm-key",
                            "api_format": "chat_completions",
                            "models": [
                                {
                                    "id": "llm-m",
                                    "name": "Synthetic GPT",
                                    "model": "gpt-4o-mini",
                                }
                            ],
                        }
                    ],
                }
            },
        }
        yield catalog, requests
        server.shutdown()
        thread.join()
        server.server_close()

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("_patch_project_root")
    async def test_probe_passes_configured_max_tokens(self, llm_probe_http):
        from deeptutor.services.config.test_runner import ConfigTestRunner, TestRun

        catalog, requests = llm_probe_http
        runner = ConfigTestRunner()
        run = TestRun(id="test-llm-probe", service="llm")
        await runner._test_llm(run, catalog=catalog)

        [request] = requests
        body = json.loads(request.content)
        assert request.url.path.endswith("/chat/completions")
        assert body.get("max_tokens", body.get("max_completion_tokens")) == 768
        assert body["messages"][0]["content"] == "This is a connection test. Respond briefly."
        assert any(
            "Basic LLM completion succeeded" in str(event.get("message", ""))
            for event in run.events
        )

    @pytest.mark.asyncio
    async def test_probe_defaults_when_no_diagnostics_section(
        self, tmp_path, monkeypatch, llm_probe_http
    ):
        """When diagnostics section is absent, falls back to get_agent_params default (4096)."""
        project_root = _write_agents_yaml(tmp_path, {"capabilities": {}})
        monkeypatch.setattr(loader_module, "PROJECT_ROOT", project_root)

        from deeptutor.services.config.test_runner import ConfigTestRunner, TestRun

        catalog, requests = llm_probe_http
        runner = ConfigTestRunner()
        run = TestRun(id="test-llm-probe-default", service="llm")
        await runner._test_llm(run, catalog=catalog)

        [request] = requests
        body = json.loads(request.content)
        assert body.get("max_tokens", body.get("max_completion_tokens")) == 4096

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("_patch_project_root")
    async def test_probe_passes_runtime_api_version_and_reasoning_effort(self, llm_probe_http):
        from deeptutor.services.config.test_runner import ConfigTestRunner, TestRun

        catalog, requests = llm_probe_http
        profile = catalog["services"]["llm"]["profiles"][0]
        profile["api_version"] = "2026-05-01"
        profile["api_format"] = "responses"
        profile["models"][0]["reasoning_effort"] = "high"
        runner = ConfigTestRunner()
        run = TestRun(id="test-llm-probe-runtime-fields", service="llm")
        await runner._test_llm(run, catalog=catalog)

        [request] = requests
        body = json.loads(request.content)
        # An API version selects the Azure-style path.
        assert request.url.path == "/v1/openai/v1/responses"
        assert body["reasoning"] == {"effort": "high"}
        assert body["max_output_tokens"] == 768
        assert any("Basic LLM completion succeeded" in event["message"] for event in run.events)

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("_patch_project_root")
    async def test_probe_reports_detected_context_window_without_persisting_catalog(
        self, llm_probe_http
    ):
        from deeptutor.services.config.model_catalog import get_model_catalog_service
        from deeptutor.services.config.test_runner import ConfigTestRunner, TestRun

        catalog, _ = llm_probe_http
        service = get_model_catalog_service()
        service.save(catalog)

        runner = ConfigTestRunner()
        run = TestRun(id="test-llm-context-window", service="llm")
        await runner._test_llm(run, catalog=catalog)

        saved = service.load()
        saved_model = saved["services"]["llm"]["profiles"][0]["models"][0]
        assert "context_window" not in saved_model
        assert "context_window_source" not in saved_model
        assert "context_window_detected_at" not in saved_model
        context_event = next(event for event in run.events if event["type"] == "context_window")
        assert context_event["context_window"] == 128000
        assert context_event["source"] == "metadata"
        assert datetime.fromisoformat(context_event["detected_at"]).tzinfo is not None
        assert not any(event["type"] == "catalog" for event in run.events)
