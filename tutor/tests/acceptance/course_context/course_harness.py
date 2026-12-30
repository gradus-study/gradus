"""Harness for the course-context acceptance tests: loopback model and JEV stub, lesson.db fixture and spy, service runner, wire builders."""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import threading
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugin"
for _p in (str(ROOT), str(PLUGIN), str(ROOT / "tests" / "stubs")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import dialogue_tool_protocol  # noqa: E402

TOKEN = "p302-gate-service-token-not-a-secret"
MODEL_KEY = "p302-gate-model-key-not-a-secret"
JEV_KEY = "p302-gate-jev-key-not-a-secret"

UID = "u1"  # the lesson.db fixture holds a plan for this user
CID_LINEAR = "crs-p302-linear"  # a course_id as DeepTutor would issue it (opaque string)
LESSON_COURSE = "数学"  # a course name used in tm_params
# Markers of the stale lesson course in model requests. Each occurs in no static prompt under
# plugin/runtime/prompts or plugin/runtime/lib (grep). On a bound lesson-course turn, the contract and digest
# markers are reached; the status-form markers are kept as cover for other
# course positions. The bare word 数学 is not used (static prompts contain it), and 二次函数 is not used
# (FakeRetrieval returns it on every turn).
STALE_COURSE_MARKERS = (
    '"course": "数学"',  # 【teaching_contract】 JSON course field
    "课程=数学",  # course status-line form
    "当前课程：数学",  # retrieval state form
    "课程：数学",  # course colon form
    "数学 / 二次函数",  # 【student_digest】 mastery line (lesson.db derived)
)


def request_text(requests: List[Dict[str, Any]]) -> str:
    """Decoded text of every model request: all string leaves joined by newlines (escaping-free for markers)."""
    parts: List[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, str):
            parts.append(node)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(requests)
    return "\n".join(parts)


DEFAULT_TEXT = "请讲解数学中的二次函数并示范"  # contains the lesson course name
UNBOUND_TEXT = "请讲解三角形内角和并示范"  # no course name and no lesson topic name (a topic hit binds the course)
PRACTICE_TEXT = "给我出几道练习题"  # explicit practice request pattern

BASE_VALVES: Dict[str, Any] = {
    "enable_retrieval": True,
    "enable_kev_discipline": True,
    "debug": True,
    "status_feedback": True,
}

_TS = re.compile(r"(?<!\d)\d{10,}(?!\d)")

# The registry and JEV client read the keys from these environment names (see Rig.config).
os.environ["P302_MODEL_KEY"] = MODEL_KEY
os.environ["P302_JEV_KEY"] = JEV_KEY


# ----------------------------------------------------------------- socket guard


def guard_sockets(monkeypatch: Any) -> List[Any]:
    """Refuse every connect that leaves loopback. Returns the list of refused attempts."""
    attempts: List[Any] = []
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def _check(address: Any) -> None:
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in ("127.0.0.1", "localhost", "::1"):
            attempts.append(address)
            raise OSError("network blocked by this gate")

    def connect(self: socket.socket, address: Any) -> None:
        _check(address)
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        _check(address)
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    return attempts


# ----------------------------------------------------------------- stub model + JEV


class StubBackend:
    """Loopback model + JEV server. Records every request (path, body, authorization)."""

    def __init__(self, *, discipline: str = "cs") -> None:
        self.discipline = discipline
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
                except Exception:  # noqa: BLE001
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
                    self._json(200, {"answers": backend._judge(body.get("questions") or {})})
                    return
                if self.path.endswith("/chat/completions"):
                    text = dialogue_tool_protocol.model_reply(body.get("messages") or [])
                    if body.get("stream"):
                        self._sse([{"choices": [{"delta": {"content": text}, "index": 0}]}])
                    else:
                        self._json(
                            200, {"choices": [{"message": {"role": "assistant", "content": text}}]}
                        )
                    return
                if self.path.endswith("/responses"):
                    if body.get("tools"):
                        self._sse(dialogue_tool_protocol.planning_events(body))
                        return
                    text = dialogue_tool_protocol.model_reply(body.get("input") or [])
                    if body.get("stream"):
                        self._sse(
                            [
                                {"type": "response.output_text.delta", "delta": text},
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
                                        "content": [{"type": "output_text", "text": text}],
                                    }
                                ],
                            },
                        )
                    return
                self._json(404, {"error": "not found"})

            def _json(self, status: int, payload: Dict[str, Any]) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _sse(self, events: List[Dict[str, Any]]) -> None:
                data = "".join(
                    "data: " + json.dumps(e, ensure_ascii=False) + "\n\n" for e in events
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

    def start(self) -> "StubBackend":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def model_requests(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                dict(i)
                for i in self.requests
                if i["path"].endswith(("/responses", "/chat/completions"))
            ]

    def judge_requests(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(i) for i in self.requests if i["path"] == "/decisions"]

    def planner_requests(self) -> List[Dict[str, Any]]:
        """The first call of each planning session; the calls that carry tool results continue one."""
        return [
            r
            for r in self.model_requests()
            if dialogue_tool_protocol.is_planner(r["body"])
            and not any(
                item.get("type") == "function_call_output" for item in r["body"].get("input", [])
            )
        ]

    def writer_requests(self) -> List[Dict[str, Any]]:
        return [
            r
            for r in self.model_requests()
            if dialogue_tool_protocol.WRITER_MARK in json.dumps(r["body"], ensure_ascii=False)
        ]

    def discipline_questions(self) -> List[Dict[str, Any]]:
        """JEV requests that ask the discipline question."""
        return [
            r for r in self.judge_requests() if "discipline" in (r["body"].get("questions") or {})
        ]

    def _judge(self, questions: Dict[str, Any]) -> Dict[str, Any]:
        answers: Dict[str, Any] = {}
        for key, q in questions.items():
            kind = (q or {}).get("type")
            if key == "course":
                # the JEV course question asks which lesson course the turn belongs to; "none" = not bound (no blind bind)
                answers[key] = {"choice": "none", "confidence": 1.0}
            elif key == "discipline":
                answers[key] = {"choice": self.discipline, "confidence": 1.0}
            elif kind == "choice":
                criteria = list(((q or {}).get("criteria") or {}).keys())
                answers[key] = {"choice": criteria[0] if criteria else "none", "confidence": 1.0}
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


# ----------------------------------------------------------------- deeptutor wire builders


def course_block(status: str, **fields: Any) -> Dict[str, Any]:
    """metadata.deeptutor.course (schema deeptutor.course.v1)."""
    block: Dict[str, Any] = {
        "schema": "deeptutor.course.v1",
        "status": status,
        "course_id": "",
        "canonical_name": "",
        "discipline": "",
        "discipline_sub": "",
        "aliases": [],
        "path_id": "",
        "path_status": "",
        "kind": "",
        "books": [],
        "binding_id": "",
        "binding_source": "",
        "confirmed": False,
    }
    if status == "bound":
        block.update(
            {
                "course_id": CID_LINEAR,
                "canonical_name": "线性代数",
                "discipline": "math",
                "path_id": "path-linear-1",
                "path_status": "final",
                "kind": "single_book",
                "books": ["book-linear"],
                "binding_id": "bind-linear-1",
                "binding_source": "user_pick",
                "confirmed": True,
            }
        )
    block.update(fields)
    return block


def mastery_snapshot() -> Dict[str, Any]:
    """metadata.deeptutor.mastery_snapshot (schema deeptutor.mastery_snapshot.v4, ready): one current point."""
    return {
        "schema": "deeptutor.mastery_snapshot.v4",
        "path_id": "path-p302",
        "status": "ready",
        "module_id": "m1",
        "module_title": "第一章",
        "current": {
            "kp_id": "kp-linear-1",
            "name": "线性代数基本概念",
            "learning_objective": None,
            "explanation_state": "in_progress",
            "mastery": {"status": "unassessed"},
            "conditions": [],
            "recent_turns": [],
        },
        "prerequisites": [],
        "previous": None,
        "review_due": [],
        "last_attempt": None,
    }


def deeptutor_block(
    course: Optional[Dict[str, Any]] = None,
    *,
    snapshot: bool = False,
    superseded: str = "",
    workspace: str = "ws-p302",
) -> Dict[str, Any]:
    """metadata.deeptutor. A missing course argument means the block carries no course key at all."""
    block: Dict[str, Any] = {"workspace_id": workspace, "superseded_turn_id": superseded}
    if course is not None:
        block["course"] = course
        block["course_id"] = course.get("course_id", "") if course.get("status") == "bound" else ""
    if snapshot:
        block["mastery_snapshot"] = mastery_snapshot()
    return block


def turn_body(
    *,
    session_id: str = "p302-session",
    turn_id: str = "turn-1",
    content: str = DEFAULT_TEXT,
    tm_params: Any = "absent",
    deeptutor: Any = "absent",
    extra_metadata: Optional[Dict[str, Any]] = None,
    user_id: str = UID,
) -> Dict[str, Any]:
    metadata: Dict[str, Any] = {}
    if tm_params != "absent":
        metadata["tm_params"] = tm_params
    else:
        metadata["tm_params"] = {"course": LESSON_COURSE}
    if deeptutor != "absent":
        metadata["deeptutor"] = deeptutor
    if extra_metadata:
        metadata.update(extra_metadata)
    return {
        "schema_version": "tm.turn_request.v10",
        "handoff_allowed": False,
        "attachments": [],
        "earlier_turns": [],
        "style_card": {"description": "", "example": ""},
        "session_id": session_id,
        "turn_id": turn_id,
        "user": {"id": user_id, "role": "user"},
        "messages": [{"role": "user", "content": content}],
        "metadata": metadata,
        "knowledge_bases": ["kb-math"],
    }


def parse_ndjson(raw: str) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def status_lines(events: List[Dict[str, Any]]) -> List[str]:
    return [str(e["data"].get("description", "")) for e in events if e.get("type") == "status"]


def content_text(events: List[Dict[str, Any]]) -> str:
    return "".join(str(e["data"].get("content", "")) for e in events if e.get("type") == "content")


def event_types(events: List[Dict[str, Any]]) -> List[str]:
    return [e.get("type", "") for e in events]


def course_line(events: List[Dict[str, Any]]) -> str:
    """The existing status line that names the course (teaching_pipe.py course line)."""
    for line in status_lines(events):
        if line.startswith("② 课程="):
            return line
    return ""


def discipline_line(events: List[Dict[str, Any]]) -> str:
    """The existing status line that names the discipline and its source."""
    for line in status_lines(events):
        if line.startswith("① 选科 →"):
            return line
    return ""


# Timing fields vary under load: wall-clock durations and per-source ms timings
# in the retrieval status line, and "（0.0s）" durations on the done lines. Masked, not compared.
_TIMING_MS = re.compile(r"t=\d+ms")
_TIMING_SOURCES = re.compile(r"grep=\d+\|语义=\d+\|web=\d+")
_TIMING_SECONDS = re.compile(r"（\d+\.\d+s）")


def norm(text: str) -> str:
    out = _TS.sub("<TS>", " ".join(str(text).split()))
    out = _TIMING_MS.sub("t=<MS>", out)
    out = _TIMING_SOURCES.sub("<TIMINGS>", out)
    return _TIMING_SECONDS.sub("（<S>）", out)


# ----------------------------------------------------------------- rig (service side)


def build_pipe_valves(
    config: Any, valves_path: Path, extra: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Same valve assembly as service/tm_service/app.py turns() (kept frozen here)."""
    valves = dict(json.loads(valves_path.read_text(encoding="utf-8")))
    valves.update(
        {
            "runtime_dir": str(config.runtime_dir),
            "model_registry_path": str(config.model_registry_path),
            "registry_json": config.build_registry_json(),
            "gomodel_api_key": "",
            "openrouter_api_key": "",
            "systemone_api_key": "",
        }
    )
    valves.update(extra or {})
    return valves


class Rig:
    """One isolated service: runtime copy, valves.json, stub backend."""

    def __init__(
        self, root: Path, *, backend: StubBackend, valves: Optional[Dict[str, Any]] = None
    ) -> None:
        self.root = root
        self.backend = backend
        self.runtime = root / "runtime"
        shutil.copytree(PLUGIN / "runtime", self.runtime)
        self.valves_path = root / "valves.json"
        merged = dict(BASE_VALVES)
        merged.update(valves or {})
        self.valves_path.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")

    def config(self) -> Any:
        from service.tm_service.config import ServiceConfig

        return ServiceConfig(
            token=TOKEN,
            runtime_dir=self.runtime,
            valves_path=self.valves_path,
            model_registry_path=self.runtime / "model_registry.json",
            model_base_url=self.backend.base_url + "/v1",
            model_api_key_env="P302_MODEL_KEY",
            jev_url=self.backend.jev_url,
            jev_api_key_env="P302_JEV_KEY",
            jev_model="stub/jev",
            secret_environ={"P302_MODEL_KEY": MODEL_KEY, "P302_JEV_KEY": JEV_KEY},
        )

    def retrieval(self) -> Any:
        from fake_retrieval import FakeRetrieval

        return FakeRetrieval(
            bridge_user_id=UID,
            query_result=[
                {
                    "content": "定义：二次函数是 f(x)=ax^2+bx+c，a≠0。顶点与对称轴可由配方得到。",
                    "source": "kb|math|quadratic",
                },
                {
                    "content": "示例：f(x)=x^2+1 的顶点是 (0,1)，最小值为 1。",
                    "source": "kb|math|example",
                },
                {
                    "content": "图象：二次项系数决定开口方向，平方项非负。",
                    "source": "kb|math|graph",
                },
                {
                    "content": "练习：写出一个开口向下的二次函数并说明顶点。",
                    "source": "kb|math|practice",
                },
            ],
        )

    def app(self) -> Any:
        from service.tm_service.app import create_app

        return create_app(self.config(), retrieval=self.retrieval())


class ServiceClient:
    """Context manager: one TestClient over the service app; turn() posts one NDJSON turn."""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        self._client: Any = None

    def __enter__(self) -> "ServiceClient":
        from fastapi.testclient import TestClient

        self._client = TestClient(self.rig.app())
        self._client.__enter__()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._client.__exit__(*exc)

    def turn_raw(self, **kwargs: Any) -> Any:
        return self._client.post(
            "/v1/turns", json=turn_body(**kwargs), headers={"Authorization": f"Bearer {TOKEN}"}
        )

    def turn(self, **kwargs: Any) -> List[Dict[str, Any]]:
        response = self.turn_raw(**kwargs)
        assert response.status_code == 200, response.text
        return parse_ndjson(response.text)


def service_pipe(rig: Rig, *, extra_valves: Optional[Dict[str, Any]] = None) -> Any:
    """A Pipe built the way the service builds it (ServiceHost), for direct method probes."""
    from service.tm_service.host import ServiceHost
    import teaching_pipe

    host = ServiceHost(
        user_id=UID,
        retrieval=rig.retrieval(),
        knowledge_bases=["kb-math"],
    )
    valves = build_pipe_valves(rig.config(), rig.valves_path, extra_valves)
    return teaching_pipe.Pipe(host=host, valves=valves, cancel_event=asyncio.Event())


def read_runtime_text(rig: Rig) -> str:
    """Every text file under the rig root except the lesson.db (journal and log files)."""
    chunks = []
    for p in rig.root.rglob("*"):
        if not p.is_file() or p.suffix in {".db", ".sqlite", ".sqlite3"}:
            continue
        try:
            chunks.append(p.read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            continue
    return "\n".join(chunks)
