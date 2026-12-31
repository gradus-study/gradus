"""Local, model-free NDJSON HTTP stub for the tm-service wire contract."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import select
import socket
import threading
from typing import Any

SYNTHETIC_TOKEN = "test-token-not-a-real-secret"


@dataclass
class StubRequest:
    """One request observed by the stub, including partial-stream status."""

    method: str = ""
    path: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    raw_body: bytes = b""
    body: dict[str, Any] = field(default_factory=dict)
    mode: str = "ok"
    body_received: bool = False
    response_status: int = 0
    sent_event_types: list[str] = field(default_factory=list)
    done_sent: bool = False
    client_disconnected: bool = False
    completed: bool = False


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return None

    def do_POST(self) -> None:  # noqa: N802
        stub: TmServiceStub = self.server.stub  # type: ignore[attr-defined]
        record = StubRequest(
            method=self.command,
            path=self.path,
            headers={str(key).lower(): str(value) for key, value in self.headers.items()},
        )
        stub._register(record)
        try:
            length_text = self.headers.get("Content-Length", "0")
            try:
                length = max(0, int(length_text))
            except ValueError:
                length = 0
            record.raw_body = self.rfile.read(length) if length else b""
            record.body_received = True
            try:
                parsed = json.loads(record.raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                parsed = {}
            record.body = parsed if isinstance(parsed, dict) else {}
            tm_params = (
                record.body.get("metadata", {}).get("tm_params", {})
                if isinstance(record.body.get("metadata"), dict)
                else {}
            )
            if not isinstance(tm_params, dict):
                tm_params = {}
            with stub._lock:
                tm_params = {**tm_params, **stub.response_options}
                stub.response_options = {}
            record.mode = str(tm_params.get("stub_mode") or "ok")
            stub._dispatch(self, record, tm_params)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            record.client_disconnected = True
        finally:
            record.completed = True

    def do_GET(self) -> None:  # noqa: N802
        self.send_error(405)


class TmServiceStub:
    """Threaded localhost server whose behavior is selected by ``tm_params``."""

    def __init__(self) -> None:
        self.response_options: dict[str, Any] = {}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._server.stub = self  # type: ignore[attr-defined]
        self.requests: list[StubRequest] = []
        self._lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="tm-service-test-stub",
            daemon=True,
        )
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def respond(self, mode: str = "ok", **options: Any) -> None:
        """Choose the next fake response without adding fields to a real turn request."""
        with self._lock:
            self.response_options = {"stub_mode": mode, **options}

    @property
    def request_count(self) -> int:
        with self._lock:
            return len(self.requests)

    def _register(self, record: StubRequest) -> None:
        with self._lock:
            self.requests.append(record)

    def snapshot(self) -> list[StubRequest]:
        with self._lock:
            return list(self.requests)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)

    def __enter__(self) -> "TmServiceStub":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ---- response helpers -------------------------------------------------

    def _dispatch(
        self,
        handler: _Handler,
        record: StubRequest,
        tm_params: dict[str, Any],
    ) -> None:
        mode = record.mode
        if mode in {"auth", "http401"}:
            self._plain_status(handler, record, 401, f"unauthorized {SYNTHETIC_TOKEN}")
            return
        if mode == "http403":
            self._plain_status(handler, record, 403, f"forbidden {SYNTHETIC_TOKEN}")
            return
        if mode == "http500":
            self._plain_status(handler, record, 500, f"upstream exploded {SYNTHETIC_TOKEN}")
            return
        if mode == "http500_large":
            self._plain_status(
                handler,
                record,
                500,
                "X" * 20_000 + SYNTHETIC_TOKEN + "Y" * 20_000,
            )
            return
        if mode == "http400":
            self._plain_status(handler, record, 400, "synthetic bad request")
            return
        if mode == "redirect":
            self._plain_status(
                handler, record, 302, "redirected", headers={"Location": "/elsewhere"}
            )
            return

        self._stream_headers(handler, record)
        session_id = str(record.body.get("session_id") or "")
        turn_id = str(record.body.get("turn_id") or "")
        if mode == "malformed":
            self._write_chunk(handler, b"this-is-not-json\n")
            self._finish(handler)
            return

        if mode == "empty":
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "truncated":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "partial"})
            self._finish(handler)
            return

        if mode == "practice_request":
            self._write_chunk(
                handler,
                json.dumps(
                    {
                        "type": "practice_request",
                        "data": {"question_type": "choice", "requirements": "synthetic"},
                    }
                ).encode("utf-8")
                + b"\n",
            )
            self._finish(handler)
            return

        if mode in {"unknown_type", "unknown_token_type"}:
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            unknown_type = (
                _bearer_token(record) or SYNTHETIC_TOKEN
                if mode == "unknown_token_type"
                else "mystery"
            )
            self._write_chunk(
                handler,
                json.dumps({"type": unknown_type, "data": {}}).encode("utf-8") + b"\n",
            )
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "id_mismatch":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "mismatch"})
            self._emit(
                handler,
                record,
                "done",
                {"session_id": session_id, "turn_id": "different-turn"},
            )
            self._finish(handler)
            return

        if mode == "oversize":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "x" * 4096})
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode in {"slow", "slow_drip"}:
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "first"})
            # Keep the response open until the client-side timeout closes it.
            # select() yields to the kernel and reports the peer close without
            # adding a wall-clock delay to the test.
            while True:
                readable, _, _ = select.select([handler.connection], [], [], 0.1)
                if readable and self._peer_closed(handler):
                    record.client_disconnected = True
                    return

        if mode == "upstream_error":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "partial"})
            self._emit(
                handler,
                record,
                "error",
                {"code": "pipeline_error", "message": "synthetic upstream failure"},
            )
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "error_bad_code":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "partial"})
            self._emit(
                handler,
                record,
                "error",
                {"code": "BAD CODE!", "message": "synthetic upstream failure"},
            )
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "error_then_extra":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "partial"})
            self._emit(
                handler,
                record,
                "error",
                {"code": "pipeline_error", "message": "synthetic upstream failure"},
            )
            self._emit(handler, record, "content", {"content": "unexpected extra"})
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode.startswith("error_code="):
            code, _, message = mode.removeprefix("error_code=").partition("|")
            self._emit(handler, record, "error", {"code": code, "message": message})
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "error_own_notice":
            self._emit(
                handler,
                record,
                "error",
                {
                    "code": "pipeline_error",
                    "message": "\n\n[管道异常] 这一轮没能规划好讲解，请稍后再问一次。",
                },
            )
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "error_token_echo":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "partial"})
            self._emit(
                handler,
                record,
                "error",
                {"code": "pipeline_error", "message": f"echoed {SYNTHETIC_TOKEN}"},
            )
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "error_code_token":
            token = _bearer_token(record) or SYNTHETIC_TOKEN
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "partial"})
            self._emit(
                handler,
                record,
                "error",
                {"code": token, "message": "server failure"},
            )
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "content_token":
            token = _bearer_token(record) or SYNTHETIC_TOKEN
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": f"before {token} after"})
            self._emit(handler, record, "content", {"content": " beta"})
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "session_content":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            for offset in (1, 2):
                self._emit(
                    handler,
                    record,
                    "content",
                    {"content": f"chunk-{session_id}-{offset}"},
                )
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "status_token":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": f"status {SYNTHETIC_TOKEN}", "done": True},
            )
            self._emit(handler, record, "content", {"content": "ok"})
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "content_token_split":
            token = _bearer_token(record) or SYNTHETIC_TOKEN
            text = f"before:{token}{token}:after"
            boundaries = (1, 3, 7, 11)
            start = 0
            for end in (*boundaries, len(text)):
                if start >= len(text):
                    break
                self._emit(
                    handler,
                    record,
                    "content",
                    {"content": text[start:end]},
                )
                start = end
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "events_after_done":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "visible"})
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._emit(handler, record, "content", {"content": "hidden-after-done"})
            self._emit(
                handler,
                record,
                "status",
                {"stage": "output", "description": "hidden status", "done": False},
            )
            self._finish(handler)
            return

        if mode in {"sources", "sources_bad", "sources_twice"}:
            # The rows behind the answer's [n] (synthetic), sent after the content and before done.
            rows = [
                {
                    "n": 1,
                    "type": "rag",
                    "title": "Synthetic Calculus",
                    "kb_name": "kb-a",
                    "document_id": "doc-synthetic-a",
                    "page": 12,
                    "chunk_id": "chunk-0001",
                    "chunk_ids": ["chunk-0001", "chunk-0002"],
                },
                {"n": 2, "type": "web", "title": "", "url": "https://example.com/a"},
            ]
            if isinstance(tm_params.get("stub_sources"), list):
                rows = tm_params["stub_sources"]
            if mode == "sources_bad":
                rows = [
                    {"n": True, "type": "rag"},
                    {"n": 3, "type": "book"},
                    "row",
                    rows[0],
                    dict(rows[0]),
                ]
            self._emit(handler, record, "content", {"content": "cited [1] and [2]"})
            self._emit(handler, record, "sources", {"sources": rows})
            if mode == "sources_twice":
                self._emit(handler, record, "sources", {"sources": [dict(rows[0], page=99)]})
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "points":
            # The points of the turn, sent after the content and before done.
            self._emit(handler, record, "content", {"content": "explained"})
            for data in tm_params["stub_points"]:
                self._emit(handler, record, "turn_points", data)
            if tm_params.get("stub_fails"):
                self._emit(
                    handler, record, "error", {"code": "pipeline_error", "message": "failed"}
                )
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "bad_content_type":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "must not parse"})
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        if mode == "ndjson_charset":
            self._emit(
                handler,
                record,
                "status",
                {"stage": "planning", "description": "starting", "done": False},
            )
            self._emit(handler, record, "content", {"content": "charset accepted"})
            self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
            self._finish(handler)
            return

        # Default/normal and interleave modes.
        self._emit(
            handler,
            record,
            "status",
            {"stage": "planning", "description": "starting", "done": False},
        )
        self._emit(handler, record, "content", {"content": "alpha"})
        self._emit(handler, record, "content", {"content": " beta"})
        self._emit(handler, record, "done", {"session_id": session_id, "turn_id": turn_id})
        self._finish(handler)

    def _plain_status(
        self,
        handler: _Handler,
        record: StubRequest,
        status: int,
        body: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        data = body.encode("utf-8")
        record.response_status = status
        handler.send_response(status)
        handler.send_header("Content-Type", "text/plain; charset=utf-8")
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Connection", "close")
        for key, value in (headers or {}).items():
            handler.send_header(key, value)
        handler.end_headers()
        handler.wfile.write(data)
        handler.wfile.flush()
        handler.close_connection = True

    def _stream_headers(self, handler: _Handler, record: StubRequest) -> None:
        record.response_status = 200
        handler.send_response(200)
        content_type = (
            "text/plain; charset=utf-8"
            if record.mode == "bad_content_type"
            else (
                "application/x-ndjson; charset=utf-8"
                if record.mode == "ndjson_charset"
                else "application/x-ndjson"
            )
        )
        handler.send_header("Content-Type", content_type)
        handler.send_header("Transfer-Encoding", "chunked")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True

    def _emit(
        self,
        handler: _Handler,
        record: StubRequest,
        event_type: str,
        data: dict[str, Any],
    ) -> None:
        line = json.dumps({"type": event_type, "data": data}, ensure_ascii=False).encode("utf-8")
        self._write_chunk(handler, line + b"\n")
        record.sent_event_types.append(event_type)
        if event_type == "done":
            record.done_sent = True

    def _write_chunk(self, handler: _Handler, data: bytes) -> None:
        handler.wfile.write(f"{len(data):X}\r\n".encode("ascii"))
        handler.wfile.write(data)
        handler.wfile.write(b"\r\n")
        handler.wfile.flush()

    def _finish(self, handler: _Handler) -> None:
        handler.wfile.write(b"0\r\n\r\n")
        handler.wfile.flush()

    def _peer_closed(self, handler: _Handler) -> bool:
        try:
            ready, _, _ = select.select([handler.connection], [], [], 0)
            if not ready:
                return False
            return handler.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True


def _bearer_token(record: StubRequest) -> str:
    authorization = record.headers.get("authorization", "")
    prefix = "Bearer "
    return authorization[len(prefix) :] if authorization.startswith(prefix) else ""


def _float_param(params: dict[str, Any], key: str, default: float) -> float:
    try:
        value = float(params.get(key, default))
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


__all__ = ["SYNTHETIC_TOKEN", "StubRequest", "TmServiceStub"]
