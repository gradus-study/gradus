#!/usr/bin/env python3
"""Real-process smoke test for the tm_mastery browser/API path.

Topology (all loopback, no external model):

    local OpenAI/JEV stub (parent process)
              ^                       ^
              | model/JEV HTTP        |
    real tm-service uvicorn child     |
              ^                       |
              | POST /v1/turns NDJSON |
    real DeepTutor uvicorn child + tm_service adapter
              ^
              | WebSocket /ws
    this script (httpx + websockets)

The DeepTutor and tm-service children are independent uvicorn processes with a
temporary DEEPTUTOR_HOME and temporary tm-service runtime. Synthetic
tokens only. The script prints P1B09_E2E_PASS on success.

Topic cards and sources are covered by the unit tests; this smoke deliberately does not
assert either surface.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.parse import urlparse

import httpx

SYNTHETIC_TM_TOKEN = "test-tm-service-token-not-a-real-secret"
SYNTHETIC_MODEL_KEY = "test-model-key-not-a-real-secret"
SYNTHETIC_JEV_KEY = "test-jev-key-not-a-real-secret"
SYNTHETIC_DEEPTUTOR_KEY = "test-deeptutor-key-not-a-real-secret"
DETERMINISTIC_ANSWER = "二次函数的定义"
USER_INPUT = "请讲解数学中的二次函数并示范"
TOPIC_NAME = "二次函数"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _clean_child_env(*, home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    """A minimal environment: no inherited provider keys/proxies or .env data."""
    allowed = {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TMPDIR",
        "PYTHONPATH",
        "PYTHONUNBUFFERED",
        "VIRTUAL_ENV",
        "UV_PROJECT_ENVIRONMENT",
    }
    env = {key: value for key, value in os.environ.items() if key in allowed}
    for key in list(env):
        if any(marker in key.upper() for marker in ("API_KEY", "TOKEN", "SECRET")):
            env.pop(key, None)
    env.update(
        {
            "DEEPTUTOR_HOME": str(home),
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
            "PYTHONUNBUFFERED": "1",
        }
    )
    if extra:
        env.update({str(key): str(value) for key, value in extra.items()})
    return env


def _write_model_catalog(home: Path, model_base_url: str, deeptutor_root: Path) -> None:
    settings = home / "data" / "user" / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    profile = {
        "id": "p-stub",
        "name": "local stub",
        "binding": "openai",
        "base_url": model_base_url + "/v1",
        "api_key": SYNTHETIC_DEEPTUTOR_KEY,
        "wire_api": "chat",
        "api_format": "chat",
        "models": [{"id": "m-stub", "name": "Stub Model", "model": "stub-model"}],
    }
    service = {
        "active_profile_id": "p-stub",
        "active_model_id": "m-stub",
        "profiles": [profile],
    }
    catalog = {
        "version": 1,
        "connections": [],
        "services": {
            "llm": json.loads(json.dumps(service)),
            "task": json.loads(json.dumps(service)),
        },
    }
    (settings / "model_catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    # The source checkout marks every module installed. Enable only the modules
    # this smoke needs so mounting unrelated optional routes cannot require
    # optional production dependencies that are outside this task's scope.
    required_modules = {"core", "knowledge", "parsing", "mastery", "server"}
    manifest_dir = deeptutor_root / "deeptutor" / "modules" / "manifests"
    enabled = {
        path.stem: path.stem in required_modules
        for path in sorted(manifest_dir.glob("*.json"))
    }
    system_dir = home / "data" / "system"
    system_dir.mkdir(parents=True, exist_ok=True)
    (system_dir / "modules.json").write_text(
        json.dumps({"schema_version": 1, "enabled": enabled}, indent=2) + "\n",
        encoding="utf-8",
    )


def _prepare_tm_runtime(
    tm_root: Path,
    temp_root: Path,
    model_base_url: str,
    jev_url: str,
) -> dict[str, str]:
    runtime = temp_root / "tm-runtime"
    shutil.copytree(tm_root / "plugin" / "runtime", runtime)
    valves = json.loads((tm_root / "service" / "tm_service" / "valves.json").read_text("utf-8"))
    valves.update(
        {
            "enable_retrieval": False,
            "enable_web_fallback": False,
            "enable_inspiration_route": False,
            "enable_aux_models": False,
            "enable_tier1": False,
            "enable_polisher": False,
            "enable_l3_review": False,
            "enable_l4_review": False,
            "enable_viz_exec": False,
            "enable_figure_route": False,
            "enable_intent_classify": False,
            "inspire_pick_enabled": False,
            "status_feedback": True,
            "debug": True,
        }
    )
    valves_path = temp_root / "valves.json"
    valves_path.write_text(json.dumps(valves, ensure_ascii=False), encoding="utf-8")
    return {
        "TM_RUNTIME_DIR": str(runtime),
        "TM_VALVES_PATH": str(valves_path),
        "TM_MODEL_REGISTRY_PATH": str(runtime / "model_registry.json"),
        "TM_MODEL_BASE_URL": model_base_url + "/v1",
        "TM_JEV_URL": jev_url,
        "TM_SERVICE_TOKEN": SYNTHETIC_TM_TOKEN,
        "TM_MODEL_API_KEY_ENV": "TM_MODEL_TEST_KEY",
        "TM_JEV_API_KEY_ENV": "TM_JEV_TEST_KEY",
        "TM_MODEL_TEST_KEY": SYNTHETIC_MODEL_KEY,
        "TM_JEV_TEST_KEY": SYNTHETIC_JEV_KEY,
        "TM_JEV_MODEL": "stub/jev",
    }


def _tail(path: Path, limit: int = 80) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-limit:])


class _Child:
    def __init__(self, name: str, cmd: list[str], cwd: Path, env: dict[str, str], log: Path):
        self.name = name
        self.log = log
        self._handle = log.open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=self._handle,
            stderr=subprocess.STDOUT,
            text=True,
        )

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self._handle.close()


async def _wait_http(client: httpx.AsyncClient, url: str, *, timeout: float = 60.0) -> httpx.Response:
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        try:
            response = await client.get(url)
            if response.status_code < 500:
                return response
            last_error = f"HTTP {response.status_code}: {response.text[:200]}"
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
        await asyncio.sleep(0.25)
    raise RuntimeError(f"timed out waiting for {url}: {last_error}")


async def _create_topic(client: httpx.AsyncClient, base_url: str) -> tuple[str, dict[str, Any]]:
    body = {
        "name": TOPIC_NAME,
        "goal": "掌握二次函数的定义、图象与基本示范",
        "description": "local real-process smoke",
        "sources": [],
        "modules": [
            {
                "name": "二次函数基础",
                "objective": "理解二次函数的定义与图象",
                "knowledge_points": [
                    {
                        "client_ref": "kp-quadratic",
                        "name": "二次函数的定义",
                        "type": "concept",
                    }
                ],
            }
        ],
    }
    response = await client.post(f"{base_url}/api/mastery-paths/topics", json=body)
    if response.status_code != 200:
        raise RuntimeError(f"topic creation failed: HTTP {response.status_code}: {response.text[:2000]}")
    payload = response.json()
    path_id = str(payload.get("path_id") or payload.get("id") or "")
    if not path_id:
        raise RuntimeError(f"topic response has no path id: {payload}")
    return path_id, payload


async def _run_turn(
    ws_url: str,
    *,
    path_id: str,
    session_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    import websockets

    command = {
        "type": "start_turn",
        "protocol_version": "2.0",
        "content": USER_INPUT,
        "session_id": session_id,
        "capability": "tm_mastery",
        "tools": [],
        "knowledge_bases": [],
        "attachments": [],
        "language": "zh",
        "workspace_mode": "mastery_path",
        "mastery_path_id": path_id,
        "mastery_session_mode": "study",
        "mastery_path_lease_managed": False,
        "config": config or {},
    }
    frames: list[dict[str, Any]] = []
    async with websockets.connect(ws_url, open_timeout=30, close_timeout=5) as ws:
        await ws.send(json.dumps(command, ensure_ascii=False))
        deadline = asyncio.get_running_loop().time() + 180
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError("timed out waiting for terminal done frame")
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            try:
                frame = json.loads(raw)
            except json.JSONDecodeError:
                raise RuntimeError("WebSocket emitted a non-JSON frame")
            if not isinstance(frame, dict):
                raise RuntimeError("WebSocket frame was not an object")
            frames.append(frame)
            if frame.get("type") == "done":
                break
    resolved_session = ""
    for frame in frames:
        if frame.get("type") == "session":
            resolved_session = str((frame.get("metadata") or {}).get("session_id") or "")
        if frame.get("type") == "done":
            resolved_session = resolved_session or str((frame.get("metadata") or {}).get("session_id") or "")
    resolved_session = resolved_session or str(session_id or "")
    return frames, resolved_session


def _message_events(message: dict[str, Any]) -> list[dict[str, Any]]:
    events = message.get("events")
    return [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []


async def _fetch_turn_trace(
    client: httpx.AsyncClient,
    base_url: str,
    session_id: str,
    assistant_id: Any,
) -> list[dict[str, Any]]:
    response = await client.get(
        f"{base_url}/api/sessions/{session_id}/messages/{assistant_id}/events",
        params={"after_seq": 0, "limit": 1000},
    )
    if response.status_code != 200:
        return []
    payload = response.json()
    if isinstance(payload, dict):
        events = payload.get("events")
        return [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []
    return [event for event in payload if isinstance(event, dict)] if isinstance(payload, list) else []


async def _browser_smoke(
    *,
    web_root: Path,
    web_port: int,
    dt_base: str,
    path_id: str,
    artifacts: Path,
) -> None:
    node_modules = web_root / "node_modules"
    if not node_modules.is_dir():
        print("BROWSER_SKIP: web/node_modules is missing (run npm ci)")
        return
    playwright_bin = node_modules / ".bin" / "playwright"
    if not playwright_bin.exists():
        print("BROWSER_SKIP: Playwright executable is missing from web/node_modules")
        return

    (artifacts / "browser-home").mkdir(parents=True, exist_ok=True)
    env = _clean_child_env(
        home=artifacts / "browser-home",
        extra={
            "NEXT_PUBLIC_API_BASE": dt_base,
            "DEEPTUTOR_API_BASE_URL": dt_base,
            "NEXT_PUBLIC_WS_URL": dt_base.replace("http", "ws", 1),
            "WEB_BASE_URL": f"http://127.0.0.1:{web_port}",
            "TM_MASTERY_E2E_PATH_ID": path_id,
            "PW_SERIAL": "1",
            "CI": "1",
        },
    )
    web_log = artifacts / "web-dev.log"
    handle = web_log.open("w", encoding="utf-8")
    process = subprocess.Popen(
        ["npm", "run", "dev", "--", "--hostname", "127.0.0.1", "--port", str(web_port)],
        cwd=str(web_root),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=handle,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await _wait_http(client, f"http://127.0.0.1:{web_port}/", timeout=120)
        result = subprocess.run(
            [str(playwright_bin), "test", "--project=ui-audit", "tests/e2e/tm-mastery.audit.ts", "--reporter=line"],
            cwd=str(web_root),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=180,
        )
        output = (result.stdout or "") + "\n" + (result.stderr or "")
        (artifacts / "playwright.log").write_text(output, encoding="utf-8")
        if result.returncode == 0:
            print("BROWSER_PASS: Playwright tm_mastery page smoke passed")
            return
        missing_browser_markers = (
            "Executable doesn't exist",
            "browserType.launch: Executable",
            "Please run the following command to download new browsers",
            "Executable was not found",
        )
        if any(marker in output for marker in missing_browser_markers):
            print(f"BROWSER_SKIP: Playwright browser executable is missing: {output[-500:]}")
            return
        raise RuntimeError(f"Playwright browser smoke failed:\n{output[-4000:]}")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        handle.close()


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--deeptutor-root", required=True)
    parser.add_argument("--tm-service-root", required=True)
    parser.add_argument("--artifacts-dir", default="/tmp/tm-mastery-e2e")
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()

    deeptutor_root = Path(args.deeptutor_root).resolve()
    tm_root = Path(args.tm_service_root).resolve()
    artifacts_root = Path(args.artifacts_dir).resolve()
    artifacts_root.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="tm-mastery-", dir=artifacts_root))
    home = run_dir / "deeptutor-home"
    home.mkdir(parents=True)

    tm_process: _Child | None = None
    dt_process: _Child | None = None
    backend: Any = None
    try:
        sys.path.insert(0, str(tm_root / "tests" / "stubs"))
        from local_teaching_backend import LocalTeachingBackend

        backend = LocalTeachingBackend().start()
        _write_model_catalog(home, backend.base_url, deeptutor_root)
        tm_env = _prepare_tm_runtime(tm_root, run_dir, backend.base_url, backend.jev_url)
        tm_port = _free_port()
        dt_port = _free_port()
        tm_process = _Child(
            "tm-service",
            [sys.executable, "-m", "uvicorn", "service.tm_service.app:app", "--factory", "--host", "127.0.0.1", "--port", str(tm_port), "--log-level", "warning"],
            cwd=tm_root,
            env=_clean_child_env(home=home, extra=tm_env),
            log=run_dir / "tm-service.log",
        )
        dt_env = {
            "TM_SERVICE_URL": f"http://127.0.0.1:{tm_port}",
            "TM_SERVICE_TOKEN": SYNTHETIC_TM_TOKEN,
            "TM_SERVICE_CONNECT_TIMEOUT_SECONDS": "5",
            "TM_SERVICE_READ_TIMEOUT_SECONDS": "180",
            "TM_SERVICE_TURN_TIMEOUT_SECONDS": "300",
        }
        dt_process = _Child(
            "deeptutor",
            [sys.executable, "-m", "uvicorn", "deeptutor.api.main:app", "--host", "127.0.0.1", "--port", str(dt_port), "--log-level", "info"],
            cwd=deeptutor_root,
            env=_clean_child_env(home=home, extra=dt_env),
            log=run_dir / "deeptutor.log",
        )

        dt_base = f"http://127.0.0.1:{dt_port}"
        async with httpx.AsyncClient(timeout=20.0, trust_env=False, follow_redirects=False) as client:
            tm_health = await _wait_http(client, f"http://127.0.0.1:{tm_port}/healthz", timeout=60)
            if tm_health.status_code != 200:
                raise RuntimeError(f"tm-service health failed: {tm_health.status_code}")
            caps_response = await _wait_http(client, f"{dt_base}/api/capabilities/registered", timeout=120)
            if caps_response.status_code != 200:
                raise RuntimeError(f"capability catalog failed: HTTP {caps_response.status_code}")
            caps = {item.get("id") for item in caps_response.json().get("capabilities", [])}
            if not {"tm_mastery", "mastery_path"}.issubset(caps):
                raise RuntimeError(f"capability catalog missing mastery ids: {sorted(str(item) for item in caps)}")

            if urlparse(backend.base_url).hostname != "127.0.0.1":
                raise RuntimeError(f"model/JEV stub is not loopback: {backend.base_url}")
            if urlparse(dt_base).hostname != "127.0.0.1":
                raise RuntimeError(f"DeepTutor base is not loopback: {dt_base}")
            path_id, topic_payload = await _create_topic(client, dt_base)
            frames, session_id = await _run_turn(
                f"ws://127.0.0.1:{dt_port}/ws",
                path_id=path_id,
            )
            if not session_id:
                raise RuntimeError("WebSocket session frame did not provide a session_id")

            frame_types = [str(frame.get("type") or "") for frame in frames]
            if not frame_types or frame_types[0] != "session":
                raise RuntimeError(f"first WebSocket frame is not session: {frame_types}")
            if frame_types[-1] != "done":
                raise RuntimeError(f"last WebSocket frame is not done: {frame_types}")
            if "done" not in frame_types:
                raise RuntimeError(f"no terminal done in WebSocket frames: {frame_types}")
            if frame_types.count("done") != 1:
                raise RuntimeError(f"expected exactly one terminal done, got {frame_types.count('done')}")
            if "error" in frame_types:
                errors = [frame for frame in frames if frame.get("type") == "error"]
                raise RuntimeError(f"turn emitted error: {errors}")
            if "content" not in frame_types:
                raise RuntimeError(f"turn emitted no content: {frame_types}")
            if not any(str(frame.get("type")) == "progress" for frame in frames):
                raise RuntimeError(f"turn emitted no progress/status frame: {frame_types}")
            non_session_types = frame_types[1:]
            if not non_session_types or non_session_types[0] != "progress":
                raise RuntimeError(
                    f"first non-session WebSocket frame is not progress: {frame_types}"
                )
            first_content = frame_types.index("content")
            last_content = len(frame_types) - 1 - frame_types[::-1].index("content")
            if first_content >= frame_types.index("done"):
                raise RuntimeError(f"content was not emitted before done: {frame_types}")
            if last_content >= frame_types.index("done"):
                raise RuntimeError(f"content followed done: {frame_types}")
            content_sources = {
                str(frame.get("source") or "")
                for frame in frames
                if frame.get("type") == "content"
            }
            if content_sources != {"tm_mastery"}:
                raise RuntimeError(f"unexpected content sources: {sorted(content_sources)}")
            content_text = "".join(
                str(frame.get("content") or "")
                for frame in frames
                if frame.get("type") == "content"
            )
            if DETERMINISTIC_ANSWER not in content_text:
                raise RuntimeError(f"deterministic stub answer missing from stream: {content_text[:500]!r}")

            session_response = await client.get(f"{dt_base}/api/sessions/{session_id}")
            if session_response.status_code != 200:
                raise RuntimeError(f"session lookup failed: HTTP {session_response.status_code}")
            session = session_response.json()
            messages = [message for message in session.get("messages", []) if isinstance(message, dict)]
            user_messages = [message for message in messages if message.get("role") == "user"]
            assistant_messages = [message for message in messages if message.get("role") == "assistant"]
            if len(user_messages) != 1 or len(assistant_messages) != 1:
                raise RuntimeError(f"expected one user and one assistant message, got {len(user_messages)}/{len(assistant_messages)}")
            user_message = user_messages[0]
            assistant_message = assistant_messages[0]
            if user_message.get("content") != USER_INPUT:
                raise RuntimeError(f"stored user content mismatch: {user_message.get('content')!r}")
            if "[Workspace Context]" in str(user_message.get("content") or ""):
                raise RuntimeError("stored user message contains [Workspace Context]")
            if assistant_message.get("capability") != "tm_mastery":
                raise RuntimeError(f"assistant capability is {assistant_message.get('capability')!r}, expected tm_mastery")
            if DETERMINISTIC_ANSWER not in str(assistant_message.get("content") or ""):
                raise RuntimeError("assistant message is missing the deterministic stub answer")
            if content_text != str(assistant_message.get("content") or ""):
                raise RuntimeError(
                    "streamed content differs from persisted assistant content"
                )
            preferences = session.get("preferences") or {}
            if preferences.get("capability") != "tm_mastery":
                raise RuntimeError(f"stored session capability is {preferences.get('capability')!r}")
            if preferences.get("workspace_mode") != "mastery_path":
                raise RuntimeError(f"stored workspace_mode is {preferences.get('workspace_mode')!r}")
            if str(preferences.get("mastery_path_id") or "") != path_id:
                raise RuntimeError(f"stored mastery_path_id mismatch: {preferences.get('mastery_path_id')!r}")

            # Previews intentionally keep terminal/tool rows and may omit
            # content deltas. Check content provenance in the preview when it is
            # present, then verify the authoritative turn trace.
            preview_content_sources: set[str] = set()
            for message in messages:
                for event in _message_events(message):
                    if event.get("type") == "content":
                        preview_content_sources.add(str(event.get("source") or ""))
            full_trace = await _fetch_turn_trace(
                client,
                dt_base,
                session_id,
                assistant_message.get("id"),
            )
            trace_content_sources = {
                str(event.get("source") or "")
                for event in full_trace
                if event.get("type") == "content"
            }
            if preview_content_sources and preview_content_sources != {"tm_mastery"}:
                raise RuntimeError(f"preview content sources are not tm_mastery: {sorted(preview_content_sources)}")
            if trace_content_sources != {"tm_mastery"}:
                raise RuntimeError(f"turn trace content sources are not tm_mastery: {sorted(trace_content_sources)}")

            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                model_requests = backend.model_requests()
                judge_requests = backend.judge_requests()
                if model_requests and judge_requests:
                    break
                await asyncio.sleep(0.2)
            model_requests = backend.model_requests()
            judge_requests = backend.judge_requests()
            if not model_requests:
                raise RuntimeError("local model stub received no request")
            if not judge_requests:
                raise RuntimeError("local JEV stub received no request")
            for request in [*model_requests, *judge_requests]:
                if not str(request.get("path") or "").startswith("/"):
                    raise RuntimeError(f"unexpected stub request path: {request.get('path')!r}")
            model_blob = json.dumps([request.get("body") for request in model_requests], ensure_ascii=False)
            if "[Workspace Context]" in model_blob:
                raise RuntimeError("model request contains [Workspace Context]")
            if SYNTHETIC_TM_TOKEN in model_blob:
                raise RuntimeError("model request contains the tm-service token")

            # Use the real tm-service error path: its model upstream returns
            # HTTP 500, and the service emits error followed by done. No adapter
            # or model call is mocked on the DeepTutor side.
            backend.model_error = True
            error_frames, error_session_id = await _run_turn(
                f"ws://127.0.0.1:{dt_port}/ws",
                path_id=path_id,
            )
            backend.model_error = False
            error_frame_types = [
                str(frame.get("type") or "") for frame in error_frames
            ]
            if error_frame_types.count("error") != 1:
                raise RuntimeError(
                    f"expected exactly one error frame, got {error_frame_types}"
                )
            if error_frame_types.count("done") != 1:
                raise RuntimeError(
                    f"expected exactly one done frame in error turn, got {error_frame_types}"
                )
            error_index = error_frame_types.index("error")
            error_done_index = error_frame_types.index("done")
            if error_index >= error_done_index:
                raise RuntimeError(
                    f"error frame did not precede done: {error_frame_types}"
                )
            error_stream = json.dumps(error_frames, ensure_ascii=False)
            if SYNTHETIC_TM_TOKEN in error_stream:
                raise RuntimeError("tm-service token leaked into the error turn")
            if not error_session_id:
                raise RuntimeError("error turn did not provide a session_id")
            error_session_response = await client.get(
                f"{dt_base}/api/sessions/{error_session_id}"
            )
            if error_session_response.status_code != 200:
                raise RuntimeError(
                    "error session lookup failed: "
                    f"HTTP {error_session_response.status_code}"
                )
            error_session = error_session_response.json()
            error_messages = [
                message
                for message in error_session.get("messages", [])
                if isinstance(message, dict)
            ]
            error_assistants = [
                message
                for message in error_messages
                if message.get("role") == "assistant"
            ]
            if any(
                DETERMINISTIC_ANSWER in str(message.get("content") or "")
                for message in error_assistants
            ):
                raise RuntimeError(
                    "error turn persisted the successful assistant answer"
                )
            for message in error_assistants:
                if not str(message.get("content") or "").strip():
                    continue
                terminal_failures = [
                    event
                    for event in _message_events(message)
                    if event.get("type") == "done"
                    and (event.get("metadata") or {}).get("status") == "failed"
                ]
                if not terminal_failures:
                    raise RuntimeError(
                        "error turn persisted assistant pseudo-completion content"
                    )

            # The service token may enter neither streamed frames nor logs,
            # SQLite files, or artifacts.
            scan_blobs = [
                json.dumps(frames, ensure_ascii=False),
                json.dumps(session, ensure_ascii=False),
                json.dumps(topic_payload, ensure_ascii=False),
                json.dumps(error_frames, ensure_ascii=False),
                json.dumps(error_session, ensure_ascii=False),
            ]
            for path in run_dir.rglob("*"):
                if not path.is_file():
                    continue
                if path.suffix not in {".log", ".db", ".sqlite", ".sqlite3"}:
                    continue
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                scan_blobs.append(data.decode("utf-8", errors="replace"))
            for blob in scan_blobs:
                for secret in (SYNTHETIC_TM_TOKEN, SYNTHETIC_MODEL_KEY, SYNTHETIC_JEV_KEY, SYNTHETIC_DEEPTUTOR_KEY):
                    if secret in blob:
                        raise RuntimeError("a synthetic secret leaked into an event, DB, log, or artifact")

            summary = {
                "path_id": path_id,
                "session_id": session_id,
                "frame_types": frame_types,
                "content_sources": sorted(content_sources),
                "preview_content_sources": sorted(preview_content_sources),
                "trace_content_sources": sorted(trace_content_sources),
                "model_requests": len(model_requests),
                "jev_requests": len(judge_requests),
                "assistant_capability": assistant_message.get("capability"),
                "error_session_id": error_session_id,
                "error_frame_types": error_frame_types,
                "error_assistant_messages": len(error_assistants),
                "preferences": {
                    "capability": preferences.get("capability"),
                    "workspace_mode": preferences.get("workspace_mode"),
                    "mastery_path_id": preferences.get("mastery_path_id"),
                },
            }
            summary_path = artifacts_root / "tm-mastery-e2e-summary.json"
            summary_path.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print(json.dumps(summary, ensure_ascii=False))

            if args.browser:
                await _browser_smoke(
                    web_root=deeptutor_root / "web",
                    web_port=_free_port(),
                    dt_base=dt_base,
                    path_id=path_id,
                    artifacts=run_dir,
                )

            print("P1B09_E2E_PASS")
            return 0
    except Exception as exc:  # noqa: BLE001
        print(f"P1B09_E2E_FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        for process in (tm_process, dt_process):
            if process is not None:
                print(f"--- {process.name} log tail ---", file=sys.stderr)
                print(_tail(process.log), file=sys.stderr)
        if backend is not None:
            print("--- model stub requests ---", file=sys.stderr)
            for request in backend.requests[-10:]:
                print(json.dumps(request, ensure_ascii=False)[:2000], file=sys.stderr)
        return 1
    finally:
        if dt_process is not None:
            dt_process.stop()
        if tm_process is not None:
            tm_process.stop()
        if backend is not None:
            backend.stop()
        shutil.rmtree(run_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
