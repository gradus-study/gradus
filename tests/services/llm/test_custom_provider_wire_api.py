"""The product LLM client speaks the selected custom endpoint format."""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from typing import Any

import pytest

from deeptutor.services.llm.config import LLMConfig
from deeptutor.services.llm.factory import complete_with_config


@pytest.fixture
def local_upstream():
    requests: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(size))
            requests.append(
                {
                    "path": self.path,
                    "headers": dict(self.headers.items()),
                    "body": body,
                }
            )
            if self.path.endswith("/messages"):
                payload = {
                    "id": "msg_test",
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "answer"}],
                    "model": "test-model",
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                }
            elif self.path.endswith("/responses"):
                payload = {
                    "id": "resp_test",
                    "object": "response",
                    "status": "completed",
                    "output": [
                        {
                            "id": "msg_test",
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "answer"}],
                        }
                    ],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                }
            else:
                payload = {
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "answer"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                }
            encoded = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", requests
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize(
    ("api_format", "expected_path"),
    [
        ("openai_responses", "/v1/responses"),
        ("auto", "/v1/chat/completions"),
        ("anthropic", "/v1/messages"),
    ],
)
def test_custom_client_calls_the_selected_protocol(
    local_upstream, api_format: str, expected_path: str
) -> None:
    base_url, requests = local_upstream
    config = LLMConfig(
        model="test-model",
        api_key="synthetic-key",
        base_url=base_url,
        binding="custom",
        provider_name="custom",
        api_format=api_format,
    )
    answer = asyncio.run(
        complete_with_config(
            config,
            prompt="hello",
            max_retries=0,
            exponential_backoff=False,
        )
    )

    assert answer == "answer"
    assert requests[0]["path"] == expected_path
    assert requests[0]["body"]["model"] == "test-model"
    if api_format == "anthropic":
        headers = {key.lower(): value for key, value in requests[0]["headers"].items()}
        assert headers.get("authorization") == "Bearer synthetic-key"
        assert headers["anthropic-version"]
        assert requests[0]["body"]["max_tokens"] > 0
        assert requests[0]["body"]["messages"][0]["content"] == "hello"
