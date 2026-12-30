"""Local OpenAI-compatible and JEV stubs for the tm-service integration test."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any, Dict, List

import dialogue_tool_protocol


def _judge_answers(questions: Dict[str, Any]) -> Dict[str, Any]:
    answers: Dict[str, Any] = {}
    for key, q in questions.items():
        kind = (q or {}).get("type")
        if key == "discipline":
            answers[key] = {"choice": "math", "confidence": 1.0}
        elif kind == "choice":
            criteria = list(((q or {}).get("criteria") or {}).keys())
            answers[key] = {
                "choice": criteria[0] if criteria else "none",
                "confidence": 1.0,
            }
        elif kind == "score":
            answers[key] = {
                "score": 3.0,
                "confidence": 1.0,
                "probabilities": {"0": 0.0, "1": 0.0, "2": 0.0, "3": 1.0},
            }
        elif kind == "boolean":
            answers[key] = {"choice": "true", "confidence": 1.0}
        else:
            answers[key] = {"noul": 1.0, "confidence": 1.0}
    return answers


def _model_reply(messages: List[Dict[str, Any]]) -> str:
    return dialogue_tool_protocol.model_reply(messages)


class LocalTeachingBackend:
    """HTTP server with `/responses`, `/chat/completions`, and `/decisions`."""

    def __init__(self) -> None:
        self.model_error = False
        self.model_error_echo_auth = False
        self.echoed_model_errors = 0
        self.model_response = None
        self.requests: List[Dict[str, Any]] = []
        self._lock = threading.Lock()
        backend = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return None

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length", "0") or "0")
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    body = {}
                with backend._lock:
                    backend.requests.append(
                        {
                            "path": self.path,
                            "body": body,
                            "authorization": self.headers.get("authorization", ""),
                        }
                    )
                if self.path == "/decisions":
                    payload = {"answers": _judge_answers(body.get("questions") or {})}
                    self._json(200, payload)
                    return
                if self.path not in ("/responses", "/v1/responses",
                                     "/chat/completions", "/v1/chat/completions"):
                    self._json(404, {"error": "not found"})
                    return
                if backend.model_response is not None:
                    response = backend.model_response(body)
                    if response is not None:
                        self._json(*response)
                        return
                if backend.model_error:
                    message = "stub model failure"
                    if backend.model_error_echo_auth:
                        # Adversarial upstream: echo the inbound credential in
                        # the error body, as some gateways do.
                        with backend._lock:
                            backend.echoed_model_errors += 1
                        message = (
                            "upstream rejected request with "
                            f"Authorization: {self.headers.get('authorization', '')}"
                        )
                    self._json(500, {"error": {"message": message}})
                    return
                if self.path.endswith("/chat/completions"):
                    text = _model_reply(body.get("messages") or [])
                    if body.get("stream"):
                        self._sse(
                            [
                                {
                                    "choices": [
                                        {"delta": {"content": text}, "index": 0}
                                    ]
                                }
                            ]
                        )
                    else:
                        self._json(
                            200,
                            {
                                "choices": [
                                    {"message": {"role": "assistant", "content": text}}
                                ]
                            },
                        )
                    return
                if body.get("tools"):
                    self._sse(dialogue_tool_protocol.planning_events(body))
                    return
                text = _model_reply(body.get("input") or [])
                if body.get("stream"):
                    self._sse(
                        [
                            {
                                "type": "response.output_text.delta",
                                "delta": text,
                            },
                            {"type": "response.completed"},
                        ]
                    )
                else:
                    self._json(
                        200,
                        {
                            "status": "completed",
                            "output": [
                                {
                                    "type": "message",
                                    "content": [
                                        {"type": "output_text", "text": text}
                                    ],
                                }
                            ],
                        },
                    )

            def _json(self, status: int, payload: Dict[str, Any]) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _sse(self, events: List[Dict[str, Any]]) -> None:
                data = "".join(
                    "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                    for event in events
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}"

    @property
    def jev_url(self) -> str:
        return self.base_url + "/decisions"

    def start(self) -> "LocalTeachingBackend":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def model_requests(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                dict(item)
                for item in self.requests
                if item["path"].endswith("/responses")
                or item["path"].endswith("/chat/completions")
            ]

    def judge_requests(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                dict(item)
                for item in self.requests
                if item["path"] == "/decisions"
            ]
