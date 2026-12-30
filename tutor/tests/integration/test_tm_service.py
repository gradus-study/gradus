"""End-to-end tests for the standalone tm-service."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import threading
from types import SimpleNamespace
from typing import Any, AsyncIterator
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
STUBS = ROOT / "tests" / "stubs"
import sys

if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))
if str(STUBS) not in sys.path:
    sys.path.insert(0, str(STUBS))

from dialogue_tool_protocol import WRITER_MARK  # noqa: E402
from fake_retrieval import FakeRetrieval  # noqa: E402
from local_teaching_backend import LocalTeachingBackend  # noqa: E402

from service.tm_service.app import create_app  # noqa: E402
from service.tm_service.config import ServiceConfig  # noqa: E402

TOKEN = "test-service-token-not-a-real-secret"
MODEL_KEY = "test-model-key-not-a-real-secret"
JEV_KEY = "test-jev-key-not-a-real-secret"


class _CancelRetryServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.request_count = 0
        self.first_seen = threading.Event()
        self.release_first = threading.Event()
        self._lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _CancelRetryHandler)

    def record_request(self) -> int:
        with self._lock:
            self.request_count += 1
            self.first_seen.set()
            return self.request_count


class _CancelRetryHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length", "0"))
        self.rfile.read(length)
        count = self.server.record_request()
        if count == 1:
            self.server.release_first.wait()
            self.send_response(503)
            self.end_headers()
            return
        payload = json.dumps({"answers": {"q1": {"noul": 0.75}}}).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:
        return


class TmServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.backend = LocalTeachingBackend().start()
        cls._env_backup = {}
        for name, value in (
            ("TM_MODEL_TEST_KEY", MODEL_KEY),
            ("TM_JEV_TEST_KEY", JEV_KEY),
        ):
            cls._env_backup[name] = os.environ.get(name)
            os.environ[name] = value

    @classmethod
    def tearDownClass(cls) -> None:
        cls.backend.stop()
        for name, original in cls._env_backup.items():
            if original is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = original

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.runtime = self.root / "runtime"
        shutil.copytree(PLUGIN / "runtime", self.runtime)
        self.valves = self.root / "valves.json"
        self.valves.write_text(
            json.dumps(
                {
                    "enable_retrieval": True,
                    "enable_kev_discipline": True,
                    "debug": True,
                    "status_feedback": True,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        with self.backend._lock:
            self.backend.requests.clear()
        self.backend.model_error = False
        self.backend.model_error_echo_auth = False
        self.backend.echoed_model_errors = 0

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _config(self, token: str = TOKEN) -> ServiceConfig:
        return ServiceConfig(
            token=token,
            runtime_dir=self.runtime,
            valves_path=self.valves,
            model_registry_path=self.runtime / "model_registry.json",
            model_base_url=self.backend.base_url + "/v1",
            model_api_key_env="TM_MODEL_TEST_KEY",
            jev_url=self.backend.jev_url,
            jev_api_key_env="TM_JEV_TEST_KEY",
            jev_model="stub/jev",
            secret_environ={
                "TM_MODEL_TEST_KEY": MODEL_KEY,
                "TM_JEV_TEST_KEY": JEV_KEY,
            },
        )

    def _retrieval(self) -> FakeRetrieval:
        return FakeRetrieval(
            bridge_user_id="u1",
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

    def _request(
        self,
        *,
        session_id: str = "session-1",
        turn_id: str = "turn-1",
        content: str = "请讲解数学中的二次函数并示范",
        deeptutor: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "tm_params": {"course": "数学"},
        }
        if deeptutor is not None:
            metadata["deeptutor"] = deeptutor
        return {
            "schema_version": "tm.turn_request.v10",
            "handoff_allowed": False,
            "attachments": [],
            "earlier_turns": [],
            "style_card": {"description": "", "example": ""},
            "session_id": session_id,
            "turn_id": turn_id,
            "user": {
                "id": "u1",
                "role": "user",
            },
            "messages": [{"role": "user", "content": content}],
            "metadata": metadata,
            "knowledge_bases": ["kb-math"],
        }

    @staticmethod
    def _bound_course_block() -> dict[str, Any]:
        """metadata.deeptutor with a bound course (schema deeptutor.course.v1)."""
        return {
            "course_id": "crs-tm-service-math",
            "workspace_id": "ws-tm-service",
            "superseded_turn_id": "",
            "course": {
                "schema": "deeptutor.course.v1",
                "status": "bound",
                "course_id": "crs-tm-service-math",
                "canonical_name": "高等数学",
                "discipline": "math",
                "discipline_sub": "",
                "aliases": [],
                "path_id": "",
                "path_status": "",
                "kind": "",
                "books": [],
                "binding_id": "bind-tm-service",
                "binding_source": "user_pick",
                "confirmed": True,
            },
        }

    @staticmethod
    def _parse_ndjson(raw: str) -> list[dict[str, Any]]:
        lines = [line for line in raw.splitlines() if line.strip()]
        return [json.loads(line) for line in lines]

    def test_missing_or_bad_token_returns_401(self) -> None:
        app = create_app(self._config(), retrieval=self._retrieval())
        with TestClient(app) as client:
            self.assertEqual(client.get("/healthz").status_code, 200)
            missing = client.post("/v1/turns", json=self._request())
            wrong = client.post(
                "/v1/turns",
                json=self._request(),
                headers={"Authorization": "Bearer wrong"},
            )
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(wrong.status_code, 401)

    def test_non_ascii_authorization_header_returns_401(self) -> None:
        app = create_app(self._config(), retrieval=self._retrieval())

        async def post() -> httpx.Response:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.post(
                    "/v1/turns",
                    json=self._request(),
                    headers={"Authorization": "Bearer \xe9".encode("latin-1")},
                )

        response = asyncio.run(post())
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "Unauthorized"})

    def test_non_ascii_service_token_authenticates_exact_match(self) -> None:
        token = "tök-123"
        app = create_app(self._config(token=token), retrieval=self._retrieval())

        async def post() -> tuple[httpx.Response, httpx.Response]:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                accepted = await client.post(
                    "/v1/turns",
                    content=b"{not-json",
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {token}".encode("latin-1"),
                    },
                )
                rejected = await client.post(
                    "/v1/turns",
                    json=self._request(),
                    headers={"Authorization": "Bearer tök-124".encode("latin-1")},
                )
            return accepted, rejected

        accepted, rejected = asyncio.run(post())
        self.assertEqual(accepted.status_code, 422)
        self.assertEqual(rejected.status_code, 401)
        self.assertEqual(rejected.json(), {"detail": "Unauthorized"})

    def test_auth_precedes_body_validation(self) -> None:
        app = create_app(self._config(), retrieval=self._retrieval())
        malformed_bodies = (b"", b"{not-json", b"{}")
        with TestClient(app) as client:
            for body in malformed_bodies:
                missing = client.post(
                    "/v1/turns",
                    content=body,
                    headers={"Content-Type": "application/json"},
                )
                wrong = client.post(
                    "/v1/turns",
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer wrong",
                    },
                )
                self.assertEqual(
                    missing.status_code,
                    401,
                    f"body={body!r} missing token must be 401",
                )
                self.assertEqual(
                    wrong.status_code,
                    401,
                    f"body={body!r} wrong token must be 401",
                )
            authorized_bad_body = client.post(
                "/v1/turns",
                content=b"{not-json",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {TOKEN}",
                },
            )
        self.assertEqual(authorized_bad_body.status_code, 422)

    def test_missing_token_refuses_startup(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "TM_SERVICE_TOKEN"):
            ServiceConfig.from_env({"TM_SERVICE_TOKEN": ""})
        with patch.dict(os.environ, {"TM_SERVICE_TOKEN": ""}, clear=False):
            with self.assertRaisesRegex(RuntimeError, "TM_SERVICE_TOKEN"):
                create_app()
        with self.assertRaisesRegex(RuntimeError, "TM_SERVICE_TOKEN"):
            ServiceConfig.from_env({"TM_SERVICE_TOKEN": "   "})
        with self.assertRaisesRegex(RuntimeError, "TM_SERVICE_TOKEN"):
            create_app(self._config(token=""))
        with self.assertRaisesRegex(RuntimeError, "TM_SERVICE_TOKEN"):
            create_app(self._config(token="   "))

    def test_full_turn_streams_ordered_events_and_calls_real_pipe(self) -> None:
        retrieval = self._retrieval()
        app = create_app(self._config(), retrieval=retrieval)
        with TestClient(app) as client:
            response = client.post(
                "/v1/turns",
                json=self._request(deeptutor=self._bound_course_block()),
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("application/x-ndjson"))
        events = self._parse_ndjson(response.text)
        types = [event["type"] for event in events]
        self.assertGreater(types.count("status"), 0)
        self.assertGreater(types.count("content"), 0)
        self.assertEqual(types[-1], "done")
        self.assertEqual(types.count("done"), 1)
        self.assertNotIn("error", types)
        self.assertTrue(
            "二次函数"
            in "".join(event["data"]["content"] for event in events if event["type"] == "content")
        )

        # The course comes from metadata.deeptutor.course; tm_params.course is ignored.
        statuses = [
            str(event["data"].get("description", ""))
            for event in events
            if event["type"] == "status"
        ]
        self.assertTrue(any(line.startswith("② 课程=高等数学") for line in statuses), statuses)
        self.assertTrue(
            any(line.startswith("① 选科 → math（DeepTutor") for line in statuses),
            statuses,
        )

        self.assertTrue(retrieval.queries, "the configured bridge must receive a search")
        self.assertEqual(retrieval.queries[0]["top_k"], 10)
        model_requests = self.backend.model_requests()
        # The planner's search, its plan, then the writer.
        self.assertEqual(
            [bool(req["body"].get("tools")) for req in model_requests], [True, True, False]
        )
        self.assertIn(WRITER_MARK, json.dumps(model_requests[-1]["body"], ensure_ascii=False))
        self.assertTrue(
            all(req["authorization"] == f"Bearer {MODEL_KEY}" for req in model_requests)
        )
        self.assertNotIn(TOKEN, response.text)
        self.assertNotIn(MODEL_KEY, response.text)
        self.assertNotIn(JEV_KEY, response.text)
        # The course names the discipline, so the judge has nothing to decide.
        self.assertEqual(self.backend.judge_requests(), [])
        for path in self.root.rglob("*"):
            if not path.is_file() or path.suffix in {".db", ".sqlite", ".sqlite3"}:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            self.assertNotIn(TOKEN, text, str(path))
            self.assertNotIn(MODEL_KEY, text, str(path))
            self.assertNotIn(JEV_KEY, text, str(path))

    def test_two_concurrent_turns_do_not_mix_state(self) -> None:
        import teaching_pipe

        app = create_app(self._config(), retrieval=self._retrieval())
        original_pipe = teaching_pipe.Pipe
        created: list[Any] = []
        barrier = threading.Barrier(2)

        def tracking_pipe(*args: Any, **kwargs: Any) -> Any:
            pipe = original_pipe(*args, **kwargs)
            created.append(pipe)
            # Both requests must be inside Pipe construction before either
            # proceeds, proving the two turns actually overlap rather than
            # merely producing two distinct objects sequentially.
            barrier.wait(timeout=5)
            return pipe

        def call(index: int) -> tuple[str, list[dict[str, Any]]]:
            with TestClient(app) as client:
                response = client.post(
                    "/v1/turns",
                    json=self._request(
                        session_id=f"session-{index}",
                        turn_id=f"turn-{index}",
                        content=f"请讲解数学中的二次函数，这是第 {index} 轮",
                    ),
                    headers={"Authorization": f"Bearer {TOKEN}"},
                )
            return f"session-{index}", self._parse_ndjson(response.text)

        with patch.object(teaching_pipe, "Pipe", side_effect=tracking_pipe):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(call, (1, 2)))

        for session_id, events in results:
            self.assertEqual(events[-1]["type"], "done")
            self.assertEqual(events[-1]["data"]["session_id"], session_id)
            self.assertEqual([event["type"] for event in events].count("done"), 1)
            self.assertNotIn(
                "session-3" if session_id == "session-1" else "session-1",
                json.dumps(events, ensure_ascii=False),
            )
        self.assertEqual(len(created), 2)
        self.assertIsNot(created[0], created[1])
        self.assertIsNot(created[0]._bundle_meta, created[1]._bundle_meta)

    def test_model_500_returns_error_then_done(self) -> None:
        self.backend.model_error = True
        app = create_app(self._config(), retrieval=self._retrieval())
        with TestClient(app) as client:
            response = client.post(
                "/v1/turns",
                json=self._request(),
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
            health = client.get("/healthz")
        events = self._parse_ndjson(response.text)
        types = [event["type"] for event in events]
        self.assertIn("error", types)
        self.assertEqual(types[-2:], ["error", "done"])
        self.assertEqual(types.count("done"), 1)
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(health.status_code, 200)

    def test_model_500_echoing_key_is_redacted_everywhere(self) -> None:
        self.backend.model_error = True
        self.backend.model_error_echo_auth = True
        app = create_app(self._config(), retrieval=self._retrieval())
        with self.assertLogs(level="DEBUG") as captured:
            with TestClient(app) as client:
                response = client.post(
                    "/v1/turns",
                    json=self._request(),
                    headers={"Authorization": f"Bearer {TOKEN}"},
                )
        self.assertEqual(response.status_code, 200)
        events = self._parse_ndjson(response.text)
        self.assertEqual(events[-2]["type"], "error")
        self.assertEqual(events[-1]["type"], "done")
        self.assertGreater(
            self.backend.echoed_model_errors,
            0,
            "adversarial stub did not echo the credential",
        )
        self.assertNotIn(MODEL_KEY, response.text)
        self.assertNotIn(JEV_KEY, response.text)
        self.assertNotIn(TOKEN, response.text)
        self.assertNotIn(MODEL_KEY, "\n".join(captured.output))
        self.assertNotIn(JEV_KEY, "\n".join(captured.output))
        self.assertNotIn(TOKEN, "\n".join(captured.output))

        # Response, events and every runtime/audit artifact are checked as
        # bytes so SQLite and non-UTF8 journals are covered too.
        for path in self.root.rglob("*"):
            if not path.is_file():
                continue
            payload = path.read_bytes()
            self.assertNotIn(MODEL_KEY.encode(), payload, str(path))
            self.assertNotIn(JEV_KEY.encode(), payload, str(path))
            self.assertNotIn(TOKEN.encode(), payload, str(path))

    def test_invalid_tm_params_returns_ndjson_error_then_done(self) -> None:
        app = create_app(self._config(), retrieval=self._retrieval())
        with TestClient(app) as client:
            for value in ("not-a-mapping", ["not", "a", "mapping"], 42):
                request = self._request()
                request["metadata"]["tm_params"] = value
                response = client.post(
                    "/v1/turns",
                    json=request,
                    headers={"Authorization": f"Bearer {TOKEN}"},
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.headers["content-type"].startswith("application/x-ndjson"))
                events = self._parse_ndjson(response.text)
                self.assertEqual([event["type"] for event in events], ["error", "done"])
                self.assertEqual(events[0]["data"]["code"], "invalid_tm_params")
                self.assertNotIn("Internal Server Error", response.text)

    def test_retired_valve_keys_reject_startup(self) -> None:
        valves = json.loads(self.valves.read_text(encoding="utf-8"))
        for key in ("explanation_mode", "planner_timeout_seconds"):
            self.valves.write_text(
                json.dumps({**valves, key: "private-value"}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, key) as error:
                create_app(self._config(), retrieval=self._retrieval())
            self.assertNotIn("private-value", str(error.exception))

    def test_unknown_request_keys_and_previous_version_are_rejected(self) -> None:
        app = create_app(self._config(), retrieval=self._retrieval())
        with TestClient(app) as client:
            for location in (
                ("unknown_root",),
                ("metadata", "unknown_metadata"),
                ("metadata", "mastery_tier"),
                ("metadata", "explanation_prefs"),
                ("metadata", "about_me"),
                ("user", "email"),
                ("schema_version",),
            ):
                body = self._request()
                target = body[location[0]] if len(location) == 2 else body
                target[location[-1]] = (
                    "tm.turn_request.v7" if location == ("schema_version",) else "private-value"
                )
                response = client.post(
                    "/v1/turns", json=body, headers={"Authorization": f"Bearer {TOKEN}"}
                )
                self.assertEqual(response.status_code, 422)
                detail = response.json()["detail"]
                self.assertEqual(detail[0]["loc"], ["body", *location])
                self.assertEqual(
                    detail[0]["type"],
                    "literal_error" if location == ("schema_version",) else "extra_forbidden",
                )
                self.assertNotIn("private-value", response.text)

    def test_null_tm_params_is_treated_as_empty(self) -> None:
        app = create_app(self._config(), retrieval=self._retrieval())
        request = self._request()
        request["metadata"]["tm_params"] = None
        with TestClient(app) as client:
            response = client.post(
                "/v1/turns",
                json=request,
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
        self.assertEqual(response.status_code, 200)
        events = self._parse_ndjson(response.text)
        types = [event["type"] for event in events]
        self.assertEqual(types[-1], "done")
        self.assertNotIn("error", types)
        self.assertGreater(types.count("content"), 0)
        # Without a course the judge picks the discipline, with its own key.
        self.assertEqual(
            [req["authorization"] for req in self.backend.judge_requests()], [f"Bearer {JEV_KEY}"]
        )

    def test_pipe_receives_host_at_construction(self) -> None:
        from service.tm_service.host import ServiceHost
        import teaching_pipe

        host = ServiceHost(
            user_id="u1",
        )
        pipe = teaching_pipe.Pipe(
            host=host,
            valves={
                "runtime_dir": str(self.runtime),
                "model_registry_path": str(self.runtime / "model_registry.json"),
            },
        )
        self.assertIs(pipe._host, host)

    # ── Service mode fails closed when required components are missing ──────────────
    def test_service_course_source_failure_makes_pipe_init_raise(self) -> None:
        from service.tm_service.host import ServiceHost
        import teaching_pipe
        import tm

        host = ServiceHost(
            user_id="u1",
        )

        def boom(owner: Any) -> Any:
            raise RuntimeError("cannot build")

        valves = {
            "runtime_dir": str(self.runtime),
            "model_registry_path": str(self.runtime / "model_registry.json"),
        }
        with (
            patch.object(tm.services, "ServiceCourseSource", boom),
            self.assertRaises(RuntimeError) as caught,
        ):
            teaching_pipe.Pipe(host=host, valves=valves)
        self.assertIn("ServiceCourseSource", str(caught.exception))

    def test_teaching_manifold_log_filter_redacts_injected_secrets(self) -> None:
        create_app(self._config(), retrieval=self._retrieval())
        with self.assertLogs("teaching_manifold", level="WARNING") as captured:
            logging.getLogger("teaching_manifold").warning(
                "[flow] synthetic upstream echo: %s", MODEL_KEY
            )
        with self.assertLogs("tm_service", level="WARNING") as service_captured:
            logging.getLogger("tm_service").warning("%s", f"service echo {JEV_KEY}")
        rendered = "\n".join(captured.output)
        self.assertNotIn(MODEL_KEY, rendered)
        service_rendered = "\n".join(service_captured.output)
        self.assertNotIn(JEV_KEY, service_rendered)

    def test_configuration_keeps_secret_env_names_not_values(self) -> None:
        config = self._config()
        self.assertEqual(config.model_api_key_env, "TM_MODEL_TEST_KEY")
        self.assertEqual(config.jev_api_key_env, "TM_JEV_TEST_KEY")
        self.assertNotIn(MODEL_KEY, repr(config))
        self.assertNotIn(JEV_KEY, repr(config))
        with patch.dict(
            os.environ,
            {
                "TM_MODEL_TEST_KEY": "ambient-wrong-model-key",
                "TM_JEV_TEST_KEY": "ambient-wrong-jev-key",
            },
            clear=False,
        ):
            values = config.secret_values()
        self.assertIn(MODEL_KEY, values)
        self.assertIn(JEV_KEY, values)
        self.assertNotIn("ambient-wrong-model-key", values)
        self.assertNotIn("ambient-wrong-jev-key", values)


class TmServiceDisconnectTests(unittest.IsolatedAsyncioTestCase):
    """Disconnect teardown must not take down the service's ASGI task group."""

    def _config(self) -> ServiceConfig:
        return ServiceConfig(
            token=TOKEN,
            runtime_dir=PLUGIN / "runtime",
            valves_path=ROOT / "service" / "tm_service" / "valves.json",
            model_registry_path=PLUGIN / "runtime" / "model_registry.json",
            model_base_url="http://127.0.0.1:9/v1",
            model_api_key_env="TM_DISCONNECT_TEST_MODEL_KEY",
            jev_url="http://127.0.0.1:9/decisions",
            jev_api_key_env="TM_DISCONNECT_TEST_JEV_KEY",
            jev_model="stub/jev",
        )

    @staticmethod
    def _request(*, session_id: str = "session-1", turn_id: str = "turn-1") -> dict[str, Any]:
        return {
            "schema_version": "tm.turn_request.v10",
            "handoff_allowed": False,
            "attachments": [],
            "earlier_turns": [],
            "style_card": {"description": "", "example": ""},
            "session_id": session_id,
            "turn_id": turn_id,
            "user": {"id": "u1", "role": "user"},
            "messages": [{"role": "user", "content": "请讲解一个合成示例"}],
            "metadata": {
                "tm_params": {"course": "数学"},
            },
            "knowledge_bases": ["kb-math"],
        }

    @staticmethod
    def _parse_ndjson(raw: str) -> list[dict[str, Any]]:
        return [json.loads(line) for line in raw.splitlines() if line.strip()]

    async def test_disconnect_pipe_teardown_base_exception_keeps_service_healthy(self) -> None:
        """A BaseException during teardown must not poison the ASGI task group.

        The client disconnects after the first chunk while the fake pipe still owns a
        background task. Teardown cancels the producer; the pipe's cleanup then raises a
        ``BaseExceptionGroup`` of non-``Exception`` members. The service must swallow that
        as a turn failure and keep serving a second request.
        """
        import teaching_pipe

        class TeardownSignal(BaseException):
            pass

        class ExplodingPipe:
            def __init__(self) -> None:
                self.teardown_started = threading.Event()

            async def pipe(self, *args: Any, **kwargs: Any) -> AsyncIterator[str]:
                background = asyncio.create_task(asyncio.Event().wait())
                try:
                    yield "第一段"
                    await background
                finally:
                    self.teardown_started.set()
                    background.cancel()
                    try:
                        await background
                    except asyncio.CancelledError:
                        pass
                    raise BaseExceptionGroup(
                        "synthetic pipe teardown",
                        [TeardownSignal("synthetic teardown failure")],
                    )

        class HealthyPipe:
            async def pipe(self, *args: Any, **kwargs: Any) -> AsyncIterator[str]:
                yield "第二段"

        exploding = ExplodingPipe()
        created: list[Any] = []

        def make_pipe(*args: Any, **kwargs: Any) -> Any:
            created.append((args, kwargs))
            return exploding if len(created) == 1 else HealthyPipe()

        async def drive_disconnect() -> list[dict[str, Any]]:
            sent: list[dict[str, Any]] = []
            disconnected = asyncio.Event()
            request_sent = False

            async def receive() -> dict[str, Any]:
                nonlocal request_sent
                if not request_sent:
                    request_sent = True
                    return {
                        "type": "http.request",
                        "body": json.dumps(self._request()).encode("utf-8"),
                        "more_body": False,
                    }
                await disconnected.wait()
                return {"type": "http.disconnect"}

            async def send(message: dict[str, Any]) -> None:
                sent.append(message)
                if message["type"] == "http.response.body" and message.get("body"):
                    # Client stops reading as soon as the first NDJSON line arrives.
                    disconnected.set()

            scope = {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/v1/turns",
                "raw_path": b"/v1/turns",
                "query_string": b"",
                "headers": [
                    (b"authorization", f"Bearer {TOKEN}".encode("utf-8")),
                    (b"content-type", b"application/json"),
                ],
                "client": ("127.0.0.1", 10000),
                "server": ("testserver", 80),
                "root_path": "",
                "state": {},
            }

            async with asyncio.timeout(5):
                async with asyncio.TaskGroup() as task_group:
                    task_group.create_task(app(scope, receive, send))
            return sent

        app = create_app(self._config())
        with patch.object(teaching_pipe, "Pipe", side_effect=make_pipe):
            sent = await drive_disconnect()
            self.assertTrue(exploding.teardown_started.is_set())
            self.assertTrue(
                any(message.get("body") for message in sent),
                "the first response chunk must reach the disconnecting client",
            )

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                health = await client.get("/healthz")
                self.assertEqual(health.status_code, 200)

                second = await client.post(
                    "/v1/turns",
                    json=self._request(session_id="session-2", turn_id="turn-2"),
                    headers={"Authorization": f"Bearer {TOKEN}"},
                )

        self.assertEqual(len(created), 2)
        events = self._parse_ndjson(second.text)
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["data"]["turn_id"], "turn-2")
        self.assertIn("第二段", second.text)


class TmServiceCancellationTests(unittest.IsolatedAsyncioTestCase):
    def _http_client(self, pipe_class):
        import teaching_pipe

        if not hasattr(TmServiceTests, "backend"):
            TmServiceTests.setUpClass()
        owner = TmServiceTests()
        owner.backend = TmServiceTests.backend
        owner.setUp()
        self.addCleanup(owner.tearDown)
        pipe_patch = patch.object(teaching_pipe, "Pipe", pipe_class)
        pipe_patch.start()
        self.addCleanup(pipe_patch.stop)
        app = create_app(config=owner._config(), retrieval=owner._retrieval())
        return TestClient(app), owner

    def _stream_request(self, client, owner):
        return client.stream(
            "POST",
            "/v1/turns",
            json=owner._request(),
            headers={"Authorization": f"Bearer {TOKEN}"},
        )

    async def test_empty_pipe_emits_empty_response_error_then_done(self) -> None:
        class EmptyPipe:
            def __init__(self, **_kwargs):
                pass

            async def pipe(self, *args: Any, **kwargs: Any) -> AsyncIterator[str]:
                if False:
                    yield ""

        client, owner = self._http_client(EmptyPipe)
        response = client.post(
            "/v1/turns", json=owner._request(), headers={"Authorization": f"Bearer {TOKEN}"}
        )
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([event["type"] for event in events], ["error", "done"])
        self.assertEqual(events[0]["data"]["code"], "empty_response")

    async def test_aclose_is_bounded_when_pipe_floods_full_queue(self) -> None:
        instances = []

        class FloodPipe:
            def __init__(self, *, cancel_event, **_kwargs):
                self.cancel_event = cancel_event
                instances.append(self)

            async def pipe(self, *args: Any, **kwargs: Any) -> AsyncIterator[str]:
                for index in range(1000):
                    yield f"chunk-{index}"

        client, owner = self._http_client(FloodPipe)
        with self._stream_request(client, owner) as response:
            first = json.loads(next(response.iter_lines()))
            self.assertEqual(first["data"]["content"], "chunk-0")
        self.assertTrue(instances[0].cancel_event.is_set())

    async def test_cancelling_stream_closes_pipe_and_stops_further_calls(self) -> None:
        closed = threading.Event()
        calls: list[str] = []
        instances = []

        class SlowPipe:
            def __init__(self, *, cancel_event, **_kwargs):
                self.cancel_event = cancel_event
                instances.append(self)

            async def pipe(self, *args: Any, **kwargs: Any) -> AsyncIterator[str]:
                calls.append("started")
                yield "first"
                try:
                    await asyncio.Event().wait()
                finally:
                    closed.set()
                    calls.append("closed")
                yield "must-not-run"

        client, owner = self._http_client(SlowPipe)
        with self._stream_request(client, owner) as response:
            first = json.loads(next(response.iter_lines()))
            self.assertEqual(first["type"], "content")
        self.assertTrue(await asyncio.to_thread(closed.wait, 2))
        self.assertTrue(instances[0].cancel_event.is_set())
        self.assertEqual(calls, ["started", "closed"])

    async def test_aclose_stops_real_sync_judge_retry_on_loopback(self) -> None:
        from tm.infra.judge import JevClient

        instances = []
        judge_done = threading.Event()
        judge_log: list[str] = []

        class _Collect(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                judge_log.append(record.getMessage())

        collector = _Collect(level=logging.DEBUG)
        judge_logger = logging.getLogger("teaching_manifold")
        judge_logger.addHandler(collector)
        previous_level = judge_logger.level
        judge_logger.setLevel(logging.DEBUG)
        self.addCleanup(judge_logger.setLevel, previous_level)
        self.addCleanup(judge_logger.removeHandler, collector)
        server = _CancelRetryServer()
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:

            class JudgePipe:
                def __init__(self, *, cancel_event, **_kwargs):
                    self.cancel_event = cancel_event
                    self.done = threading.Event()
                    instances.append(self)
                    self.judge = JevClient(
                        {"timeout": 1.0},
                        SimpleNamespace(
                            systemone_provider="jev",
                            systemone_endpoint=f"http://127.0.0.1:{server.server_port}/judge",
                            systemone_model="typesafe/jev-1.13",
                            systemone_api_key="loopback-synthetic-key",
                            systemone_timeout=1.0,
                            openrouter_api_key="",
                        ),
                    )

                async def pipe(self, *args: Any, **kwargs: Any) -> AsyncIterator[str]:
                    def score():
                        try:
                            return self.judge.score(
                                "state",
                                {"q1": {"type": "noul", "instructions": "test"}},
                                1.0,
                                self.cancel_event,
                            )
                        finally:
                            # Cancelling to_thread does not stop its synchronous worker.
                            judge_done.set()

                    yield "started"
                    try:
                        result = await asyncio.to_thread(score)
                    finally:
                        self.done.set()
                    yield json.dumps(result) if result else "none"

            client, owner = self._http_client(JudgePipe)
            # Keep the portal alive while the cancelled pipe's worker finishes.
            with client:
                try:
                    with self._stream_request(client, owner) as response:
                        first = json.loads(next(response.iter_lines()))
                        self.assertEqual(first["data"]["content"], "started")
                        self.assertTrue(
                            await asyncio.to_thread(server.first_seen.wait, 30),
                            f"Timed out waiting for server.first_seen; "
                            f"loopback request count: {server.request_count}; judge log: {judge_log}",
                        )
                        self.assertEqual(server.request_count, 1)
                    self.assertTrue(instances[0].cancel_event.is_set())
                finally:
                    server.release_first.set()
                self.assertTrue(
                    await asyncio.to_thread(judge_done.wait, 30),
                    f"Timed out waiting for judge_done; "
                    f"loopback request count: {server.request_count}; judge log: {judge_log}",
                )
                self.assertTrue(
                    await asyncio.to_thread(instances[0].done.wait, 30),
                    f"Timed out waiting for instances[0].done; "
                    f"loopback request count: {server.request_count}; judge log: {judge_log}",
                )
                self.assertEqual(server.request_count, 1)
        finally:
            server.release_first.set()
            server.shutdown()
            server.server_close()
            server_thread.join()


if __name__ == "__main__":
    unittest.main(verbosity=2)
