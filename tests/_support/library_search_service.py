"""Backend integration fixtures for a real, separately installed search service."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import threading
import time
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]


def deterministic_embedding(text: str) -> list[float]:
    raw = hashlib.shake_256(text.encode()).digest(1024)
    return [(value - 127.5) / 128 for value in raw]


def overlap_score(query: str, text: str) -> float:
    def tokens(value: str) -> set[str]:
        return set(re.findall(r"[a-z]+|[\u4e00-\u9fff]", value.casefold()))

    wanted = tokens(query)
    return round(len(wanted & tokens(text)) / max(1, len(wanted)), 6)


class ModelServer:
    """An offline HTTP model boundary with per-test replies and a request log."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.failure = ""
        self.embedding: Callable[[str], list[float]] = deterministic_embedding
        self.score: Callable[[str, str], float] = overlap_score
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                kind = self.path.rsplit("/", 1)[-1]
                owner.requests.append({"kind": kind, "body": body})
                if kind == owner.failure:
                    status, result = 503, {"error": "synthetic unavailable"}
                elif kind == "embeddings":
                    status, result = (
                        200,
                        {
                            "data": [
                                {"index": index, "embedding": owner.embedding(text)}
                                for index, text in enumerate(body["input"])
                            ]
                        },
                    )
                elif kind == "rerank":
                    status, result = (
                        200,
                        {
                            "results": [
                                {
                                    "index": index,
                                    "relevance_score": owner.score(body["query"], text),
                                }
                                for index, text in enumerate(body["documents"])
                            ]
                        },
                    )
                else:
                    status, result = 404, {"error": "unexpected model operation"}
                encoded = json.dumps(result).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, *_args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def reset(self) -> None:
        self.requests.clear()
        self.failure = ""
        self.embedding = deterministic_embedding
        self.score = overlap_score


class SearchService:
    """Own one process and import pre-built libraries before its startup preload.

    ``seed`` runs the migration command with the service interpreter. Call it from
    ``pytest_library_search_seed``; the running service preloads vectors only once.
    ``libraries`` maps fresh opaque labels to their legacy version directories.
    """

    def __init__(self, root: Path, python: str, models: ModelServer) -> None:
        self.root, self.python, self.models = root, python, models
        self.token = "synthetic-search-test-token"
        self.libraries: dict[str, Path] = {}
        self._labels = count(1)
        self.process: subprocess.Popen | None = None
        self.url = ""
        self.startup_model_requests: list[dict[str, Any]] = []
        self.stderr_path = root / "service.stderr"
        self.environment = {
            **os.environ,
            "LIBRARY_SEARCH_DATA_DIR": str(root / "stores"),
            "LIBRARY_SEARCH_TOKEN": self.token,
            "LIBRARY_SEARCH_EMBED_URL": models.url + "/embeddings",
            "LIBRARY_SEARCH_RERANK_URL": models.url + "/rerank",
            "LIBRARY_SEARCH_EMBED_MODEL": "synthetic",
            "LIBRARY_SEARCH_RERANK_MODEL": "synthetic",
            "LIBRARY_SEARCH_API_KEY_ENV": "",
            "LIBRARY_SEARCH_ATTEMPTS": "1",
            "LIBRARY_SEARCH_TIMEOUT": "2",
            "LIBRARY_SEARCH_BM25_B": "0.3",
            "TMPDIR": str(root),
            "PYTHON_GIL": "1",
        }

    def fresh_label(self) -> str:
        return f"test-{next(self._labels)}"

    def seed(self, version: Path, *, label: str | None = None) -> str:
        """Import a synthetic legacy export; fail with captured diagnostics on error."""
        if self.process is not None:
            raise RuntimeError(
                "Seed libraries before service startup using pytest_library_search_seed"
            )
        label = label or self.fresh_label()
        completed = subprocess.run(
            [
                self.python,
                "scripts/migrate/import_library_vectors.py",
                "--version-dir",
                str(version),
                "--store-root",
                self.environment["LIBRARY_SEARCH_DATA_DIR"],
                "--library-id",
                label,
            ],
            cwd=ROOT,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if completed.returncode:
            pytest.fail(f"Library import failed:\n{completed.stdout}\n{completed.stderr}")
        self.libraries[label] = version
        return label

    def start(self) -> None:
        with socket.socket() as port:
            port.bind(("127.0.0.1", 0))
            number = port.getsockname()[1]
        self.url = f"http://127.0.0.1:{number}"
        with self.stderr_path.open("w", encoding="utf-8") as stderr:
            self.process = subprocess.Popen(
                [
                    self.python,
                    "-m",
                    "uvicorn",
                    "library_search_service.app:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(number),
                ],
                cwd=ROOT,
                env=self.environment,
                stdout=stderr,
                stderr=stderr,
            )
        deadline = time.monotonic() + 20  # noqa: TID251 -- Bound a real subprocess's startup.
        with httpx.Client(trust_env=False, timeout=0.5) as client:
            while self.process.poll() is None:
                if time.monotonic() >= deadline:  # noqa: TID251 -- Observe the startup deadline.
                    break
                try:
                    health = client.get(self.url + "/healthz")
                    if health.status_code == 200 and health.json() == {"status": "ok"}:
                        status = client.post(
                            self.url + "/internal/lib/status",
                            headers={"Authorization": f"Bearer {self.token}"},
                            json={"schema_version": "lib.status.v1", "library_ids": []},
                        )
                        if status.status_code == 200 and status.json()["service_state"] == "ready":
                            self.startup_model_requests = list(self.models.requests)
                            return
                except httpx.TransportError:
                    pass
                threading.Event().wait(0.02)
        pytest.fail(
            f"Search service did not become healthy at {self.url} "
            f"(exit={self.process.poll()}):\n{self.stderr_path.read_text(encoding='utf-8')}"
        )

    def close(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)


class SeedHooks:
    @pytest.hookspec
    def pytest_library_search_seed(self, service: SearchService) -> None:
        """Import synthetic libraries before the session service starts."""


def pytest_addhooks(pluginmanager) -> None:
    pluginmanager.add_hookspecs(SeedHooks)


@pytest.fixture(scope="session")
def library_search_service(request) -> Iterator[SearchService]:
    """Start CPython 3.14 once per pytest worker; never silently skip missing setup."""
    python = os.environ.get("LIBRARY_SEARCH_TEST_PYTHON", "")
    if not python:
        pytest.fail(
            "Set LIBRARY_SEARCH_TEST_PYTHON to a CPython 3.14 interpreter installed "
            "with requirements/library-search-service.txt."
        )
    try:
        probe = subprocess.run(
            [python, "-c", "import sys; print(sys.implementation.name, *sys.version_info[:2])"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.fail(f"Cannot run LIBRARY_SEARCH_TEST_PYTHON: {exc}")
    if probe.returncode or probe.stdout.strip() != "cpython 3 14":
        pytest.fail(
            f"LIBRARY_SEARCH_TEST_PYTHON must run CPython 3.14:\n{probe.stdout}{probe.stderr}"
        )
    cache = Path.home() / ".cache" / ROOT.name
    cache.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="service-", dir=cache)))
        models = ModelServer()
        models.start()
        stack.callback(models.close)
        service = SearchService(root, python, models)
        stack.callback(service.close)
        request.config.hook.pytest_library_search_seed(service=service)
        service.start()
        yield service


@pytest.fixture
def library_search(library_search_service, monkeypatch) -> Iterator[SearchService]:
    """Point backend clients at the process and reset model controls for each test."""
    service = library_search_service
    service.models.reset()
    monkeypatch.setenv("LIBRARY_SEARCH_SERVICE_URL", service.url)
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", service.token)
    yield service
    service.models.reset()
