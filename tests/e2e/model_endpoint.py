"""A model that answers from a script, for browser tests.

It speaks the two OpenAI formats the backend and the tutor use, so both run unchanged against it. A question
names its scenario, and the answer is made from that name, so a test knows every word that must appear:

    "case:tides"        streams "Opening of tides. Middle of tides. Ending of tides."
    "case:tides:hold"   stops after the opening until POST /release/tides
    "case:tides:ask"    first calls ask_user, then starts the answer with "You chose REPLY." and the student's reply
    "case:tides:error"  returns an upstream provider error

Holding makes "while the answer is still being written" a state the test controls instead of a race.
GET /calls lists scenarios in order: "calls" for each answer asked for, "written" for each one written to its
end, and "planned" for each request of the tutor's planner.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
import threading

TUTOR = Path(__file__).resolve().parents[2] / "tutor"
sys.path[:0] = [str(TUTOR / "tests/stubs"), str(TUTOR / "plugin")]
import dialogue_tool_protocol
from local_teaching_backend import _judge_answers

SCENARIO = re.compile(r"case:([a-z0-9-]+)(:hold|:ask|:error)?")
# How the backend passes on the answer to one question of ask_user.
REPLY = re.compile(r"-> (.*)")
TITLE_REQUEST = "Generate a title for this conversation"
HOLD_LIMIT_SECONDS = 120


class Endpoint(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int]) -> None:
        super().__init__(address, Handler)
        self.calls: list[str] = []
        self.written: list[str] = []
        self.planned: list[str] = []
        self._released: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def released(self, name: str) -> threading.Event:
        with self._lock:
            return self._released.setdefault(name, threading.Event())


class Handler(BaseHTTPRequestHandler):
    server: Endpoint

    def log_message(self, format: str, *args: object) -> None:
        return None

    def do_GET(self) -> None:
        server = self.server
        self._json({"calls": server.calls, "written": server.written, "planned": server.planned})

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        if self.path.startswith("/release/"):
            self.server.released(self.path.removeprefix("/release/")).set()
            self._json({})
            return
        body = json.loads(raw or b"{}")
        if self.path.endswith("/decisions"):
            self._json({"answers": _judge_answers(body.get("questions") or {})})
        elif dialogue_tool_protocol.is_planner(body):
            self.server.planned.append(self._scenario(body.get("input"))[0])
            self._stream(dialogue_tool_protocol.planning_events(body))
        elif self.path.endswith("/embeddings"):
            texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
            # Enough for a library to be built; no test searches one.
            vector = [1.0] + [0.0] * 7
            self._json({"data": [{"index": i, "embedding": vector} for i in range(len(texts))]})
        elif self.path.endswith("/chat/completions"):
            self._answer(body, body.get("messages"), self._chat_event)
        elif self.path.endswith("/responses"):
            self._answer(body, body.get("input"), self._response_event)
        else:
            self.send_error(404)

    @staticmethod
    def _scenario(messages: object) -> tuple[str, str]:
        # The last one: earlier questions of the conversation are sent along.
        found = SCENARIO.findall(json.dumps(messages))
        return found[-1] if found else ("nothing", "")

    def _answer(self, body: dict, messages: object, event) -> None:
        name, option = self._scenario(messages)
        if not body.get("stream"):
            # Side jobs. They never wait.
            self._json(event(f"About {name}", whole=True))
            return
        if TITLE_REQUEST in json.dumps(messages):
            self._stream([event(f"About {name}"), event("", last=True)])
            return
        if option == ":error":
            self.server.calls.append(name)
            self._error()
            return
        opening = f"Opening of {name}. "
        if option == ":ask":
            if messages[-1].get("role") != "tool":
                self._stream([self._question(name), event("", last=True)])
                return
            reply = REPLY.search(messages[-1]["content"])
            opening = f"You chose {reply[1] if reply else 'nothing'}. {opening}"
        self.server.calls.append(name)
        self._start_stream()
        for word in opening.split(" "):
            self._send(event(word + " " if word else ""))
        if option == ":hold":
            released = self.server.released(name)
            # The empty pieces find out that the caller hung up.
            for _ in range(HOLD_LIMIT_SECONDS * 5):
                if released.wait(0.2):
                    break
                self._send(event(""))
        for word in f"Middle of {name}. Ending of {name}.".split(" "):
            self._send(event(word + " "))
        self._send(event("", last=True))
        self.wfile.write(b"data: [DONE]\n\n")
        self.server.written.append(name)

    @staticmethod
    def _question(name: str) -> dict:
        options = [{"label": f"The {part} of {name}"} for part in ("start", "end")]
        arguments = {"questions": [{"prompt": "Which part?", "options": options}]}
        function = {"name": "ask_user", "arguments": json.dumps(arguments)}
        call = {"index": 0, "id": "call_question", "type": "function", "function": function}
        delta = {"role": "assistant", "tool_calls": [call]}
        return {"choices": [{"index": 0, "delta": delta, "finish_reason": "tool_calls"}]}

    @staticmethod
    def _chat_event(text: str, *, whole: bool = False, last: bool = False) -> dict:
        message = {"role": "assistant", "content": text}
        reason = "stop" if whole or last else None
        choice = {"index": 0, "message" if whole else "delta": message, "finish_reason": reason}
        return {
            "id": "scripted",
            "object": "chat.completion" if whole else "chat.completion.chunk",
            "created": 0,
            "model": "scripted",
            "choices": [choice],
        }

    @staticmethod
    def _response_event(text: str, *, whole: bool = False, last: bool = False) -> dict:
        if whole:
            content = [{"type": "output_text", "text": text}]
            return {"status": "completed", "output": [{"type": "message", "content": content}]}
        if last:
            return {"type": "response.completed", "response": {"status": "completed", "output": []}}
        return {"type": "response.output_text.delta", "delta": text}

    def _start_stream(self) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()

    def _send(self, event: dict) -> None:
        self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
        self.wfile.flush()

    def _stream(self, events: list[dict]) -> None:
        self._start_stream()
        for event in events:
            self._send(event)

    def _json(self, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self) -> None:
        data = json.dumps(
            {
                "error": {
                    "message": "Scripted provider failure.",
                    "type": "server_error",
                    "code": "server_error",
                }
            }
        ).encode()
        self.send_response(503)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle(self) -> None:
        # A stopped turn closes its request; that is expected here.
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError):
            pass


if __name__ == "__main__":
    Endpoint(("127.0.0.1", int(sys.argv[1]))).serve_forever()
