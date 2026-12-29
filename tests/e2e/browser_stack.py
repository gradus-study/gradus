"""Run a command while the whole app is up: web pages, backend, tutor, sign-in, and a scripted model.

    python scripts/dev_setup.py                                 # Casdoor and .env.local
    python tests/e2e/browser_stack.py --logs DIR -- COMMAND     # returns the command's exit code

Everything is the real program except the model (see model_endpoint.py). Only for data made by dev_setup.py: the
model settings of that data directory are replaced. Passwords reach the command through the environment, never
through its arguments or a log.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.dev_setup import read_env

START_SECONDS = 120


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def write_model_settings(home: Path, model_url: str) -> None:
    """Point the backend's own model, the one for side jobs and the one for search vectors at *model_url*."""
    profile = {
        "id": "scripted",
        "name": "Scripted",
        "binding": "custom",
        "base_url": model_url,
        "api_key": "not-a-real-key",
        "wire_api": "chat",
        "api_format": "chat",
        "models": [{"id": "scripted", "name": "Scripted model", "model": "scripted"}],
    }
    service = {
        "active_profile_id": "scripted",
        "active_model_id": "scripted",
        "profiles": [profile],
    }
    vectors = {"id": "scripted", "name": "Scripted", "model": "scripted", "dimension": "8"}
    embedding = {**service, "profiles": [{**profile, "models": [vectors]}]}
    services = {"llm": service, "task": service, "embedding": embedding}
    catalog = {"version": 1, "connections": [], "services": services}
    path = home / "data/user/settings/model_catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(catalog), encoding="utf-8")


def wait_until_up(name: str, url: str, process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + START_SECONDS  # noqa: TID251 -- cross-process startup has no injectable clock
    while time.monotonic() < deadline:  # noqa: TID251 -- cross-process startup has no injectable clock
        if process.poll() is not None:
            raise SystemExit(f"{name} stopped while starting, exit code {process.returncode}")
        try:
            with urllib.request.urlopen(url, timeout=3):
                return
        except urllib.error.HTTPError as error:
            if error.code < 500:
                return
        except OSError:
            pass
        time.sleep(0.3)  # noqa: TID251 -- cross-process startup has no event or injectable readiness clock
    raise SystemExit(f"{name} did not answer within {START_SECONDS} seconds")


def stop(process: subprocess.Popen[bytes]) -> None:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


class ControlServer(ThreadingHTTPServer):
    """Lets a test restart the backend: POST /restart-backend answers once it is up again."""

    daemon_threads = True

    def __init__(self, restart_backend: Callable[[], None]) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                if self.path != "/restart-backend":
                    self.send_error(404)
                    return
                restart_backend()
                self.send_response(204)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return None

        super().__init__(("127.0.0.1", 0), Handler)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--logs", type=Path, required=True, help="directory for one log per program"
    )
    parser.add_argument("--node", default="node", help="how to run node, split at spaces")
    parser.add_argument("command", nargs="+")
    options = parser.parse_args()
    options.logs.mkdir(parents=True, exist_ok=True)

    settings = read_env(ROOT / ".env.local")
    if not settings:
        raise SystemExit("Run scripts/dev_setup.py first.")
    api = f"http://127.0.0.1:{settings['BACKEND_PORT']}"
    web = f"http://localhost:{settings['FRONTEND_PORT']}"
    model_port, tutor_port, lss_port = free_port(), free_port(), free_port()
    model = f"http://127.0.0.1:{model_port}"
    lss_data_dir = Path(settings["DEEPTUTOR_HOME"]) / "data" / "library_search_service"
    lss_data_dir.mkdir(parents=True, exist_ok=True)
    lss_token = secrets.token_urlsafe(24)
    lss_url = f"http://127.0.0.1:{lss_port}"
    write_model_settings(Path(settings["DEEPTUTOR_HOME"]), model + "/v1")

    environment = {
        **os.environ,
        **settings,
        "PYTHONPATH": str(ROOT),
        "NO_PROXY": "127.0.0.1,localhost",
        # Anything that still tries to leave this machine fails at once.
        "HTTP_PROXY": "http://127.0.0.1:9",
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "TM_SERVICE_TOKEN": secrets.token_urlsafe(24),
        "TM_RETRIEVAL_TOKEN": secrets.token_urlsafe(24),
        "TM_RETRIEVAL_SECRET": secrets.token_urlsafe(24),
        "TM_SERVICE_URL": f"http://127.0.0.1:{tutor_port}",
        "TM_RETRIEVAL_URL": api,
        "TM_HOST": "127.0.0.1",
        "TM_PORT": str(tutor_port),
        "TM_MODEL_BASE_URL": model + "/v1",
        "TM_JEV_URL": model + "/decisions",
        "LIBRARY_SEARCH_SERVICE_URL": lss_url,
        "LIBRARY_SEARCH_TOKEN": lss_token,
        "LIBRARY_SEARCH_DATA_DIR": str(lss_data_dir),
        "LIBRARY_SEARCH_EMBED_URL": model + "/v1/embeddings",
        "LIBRARY_SEARCH_RERANK_URL": model + "/v1/rerank",
        "LIBRARY_SEARCH_EMBED_MODEL": "scripted",
        "LIBRARY_SEARCH_RERANK_MODEL": "scripted",
        "LIBRARY_SEARCH_API_KEY_ENV": "",
        "PYTHON_GIL": "1",
        "GOMODEL_API_KEY": "not-a-real-key",
        "OPENROUTER_API_KEY": "not-a-real-key",
        "DEEPTUTOR_API_BASE_URL": api,
        "PORT": settings["FRONTEND_PORT"],
        "HOSTNAME": "127.0.0.1",
    }
    programs = {
        "model": (
            [sys.executable, "tests/e2e/model_endpoint.py", str(model_port)],
            model + "/calls",
        ),
        "library_search": (
            [
                os.environ.get("LIBRARY_SEARCH_TEST_PYTHON", sys.executable),
                "-m",
                "uvicorn",
                "library_search_service.app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(lss_port),
            ],
            lss_url + "/healthz",
        ),
        "tutor": (["sh", "tutor/service/start.sh"], f"http://127.0.0.1:{tutor_port}/healthz"),
        "backend": ([sys.executable, "-m", "deeptutor.api.run_server"], api + "/health"),
        "web": ([*options.node.split(), "web/.next/standalone/server.js"], web + "/login"),
    }
    # A cancelled job ends this process with SIGTERM, and the programs must not outlive it.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    running: dict[str, subprocess.Popen[bytes]] = {}

    def start(name: str) -> None:
        with (options.logs / f"{name}.log").open("ab") as log:
            running[name] = subprocess.Popen(
                programs[name][0], cwd=ROOT, env=environment, stdout=log, stderr=subprocess.STDOUT
            )

    def restart_backend() -> None:
        stop(running["backend"])
        start("backend")
        wait_until_up("backend", programs["backend"][1], running["backend"])

    control = ControlServer(restart_backend)
    threading.Thread(target=control.serve_forever, daemon=True).start()
    try:
        for name in programs:
            (options.logs / f"{name}.log").unlink(missing_ok=True)
            start(name)
        for name, (_, url) in programs.items():
            wait_until_up(name, url, running[name])
        print("The app is up.", flush=True)
        test_environment = {
            **os.environ,
            "WEB_BASE_URL": web,
            "E2E_MODEL_URL": model,
            "E2E_CONTROL_URL": f"http://127.0.0.1:{control.server_port}",
            "E2E_USERNAME": settings["GRADUS_DEV_USERNAME"],
            "E2E_PASSWORD": settings["GRADUS_DEV_PASSWORD"],
        }
        code = subprocess.run(options.command, env=test_environment, check=False).returncode
        for name, process in running.items():
            if process.poll() is not None:
                print(f"{name} stopped during the run, exit code {process.returncode}")
                code = code or 1
        return code
    finally:
        for process in running.values():
            process.terminate()
        for process in running.values():
            stop(process)


if __name__ == "__main__":
    raise SystemExit(main())
