"""Loopback regressions for synchronous JevClient retry cancellation."""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))

from tm.infra.judge import JevClient

SYNTHETIC_KEY = "loopback-synthetic-key"


class _RetryServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.request_count = 0
        self.first_seen = threading.Event()
        self._lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _RetryHandler)

    def next_response(self) -> tuple[int, bytes]:
        with self._lock:
            self.request_count += 1
            count = self.request_count
            self.first_seen.set()
        if count == 1:
            return 503, b""
        payload = {"answers": {"q1": {"noul": 0.75}}}
        return 200, json.dumps(payload).encode("utf-8")


class _RetryHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        self.rfile.read(length)
        status, payload = self.server.next_response()
        self.send_response(status)
        if payload:
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def log_message(self, *args: object) -> None:
        return


class JudgeCancelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = _RetryServer()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        endpoint = f"http://127.0.0.1:{self.server.server_port}/judge"
        self.valves = SimpleNamespace(
            systemone_provider="jev",
            systemone_endpoint=endpoint,
            systemone_model="typesafe/jev-1.13",
            systemone_api_key=SYNTHETIC_KEY,
            systemone_timeout=1.0,
            openrouter_api_key="",
        )
        self.client = JevClient({"timeout": 1.0}, self.valves)
        self.questions = {"q1": {"type": "noul", "instructions": "test"}}

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_callback_cancellation_stops_retry_after_first_503(self) -> None:
        cancelled = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                self.client.score,
                "state",
                self.questions,
                1.0,
                cancelled.is_set,
            )
            self.assertTrue(self.server.first_seen.wait(timeout=2))
            cancelled.set()
            self.assertIsNone(future.result(timeout=2))

        # The first 503 normally retries after 6 seconds.  Wait through that
        # complete retry window and prove cancellation did not launch a retry.
        time.sleep(6.4)
        self.assertEqual(self.server.request_count, 1)

    def test_pre_cancelled_callback_skips_initial_request(self) -> None:
        cancelled = threading.Event()
        cancelled.set()
        self.assertIsNone(
            self.client.score("state", self.questions, 1.0, cancelled.is_set)
        )
        self.assertEqual(self.server.request_count, 0)

    def test_non_cancelled_503_then_200_retries_once_and_succeeds(self) -> None:
        result = self.client.score("state", self.questions, 1.0)
        self.assertEqual(result, {"answers": {"q1": {"noul": 0.75}}})
        self.assertEqual(self.server.request_count, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
