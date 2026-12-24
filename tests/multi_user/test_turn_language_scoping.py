"""Admission resolves the student's language before handing a turn to a worker."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from fastapi import Depends, FastAPI, WebSocketDisconnect
import httpx
import pytest

from deeptutor.api.routers import auth, sessions, unified_ws
from deeptutor.app.container import RuntimeRegistry, StoreProvider
from deeptutor.app.service import TurnApplicationService
from deeptutor.multi_user.paths import user_context
from deeptutor.runtime.coordination import MemoryCoordinator
from deeptutor.services.auth import TokenPayload
from deeptutor.services.path_service import get_path_service
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from deeptutor.services.settings import interface_settings


@pytest.fixture
def turn_admission(monkeypatch, make_user):
    catalog = {
        "services": {
            "llm": {
                "profiles": [
                    {
                        "id": "test-profile",
                        "binding": "openai",
                        "api_key": "synthetic-key",
                        "models": [{"id": "test-model", "model": "test-model"}],
                    }
                ]
            }
        }
    }
    monkeypatch.setattr("deeptutor.multi_user.model_access.admin_catalog", lambda: catalog)
    import json

    from deeptutor.multi_user import paths
    from tests.casdoor_fake import save_grant

    # Casdoor model availability reads the admin catalog file, not the patched loader.
    settings = paths.ADMIN_WORKSPACE_ROOT / "user" / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    (settings / "model_catalog.json").write_text(json.dumps(catalog), encoding="utf-8")

    for user_id in ("student-zh", "student-en", "transport-student"):
        save_grant(
            user_id,
            {"models": {"llm": [{"profile_id": "test-profile", "model_ids": ["test-model"]}]}},
        )
    monkeypatch.setattr(
        "deeptutor.services.config.get_model_catalog_service",
        lambda: SimpleNamespace(load=lambda: catalog),
    )
    coordinator = MemoryCoordinator()
    registry = RuntimeRegistry(coordinator, "language-worker")
    application = TurnApplicationService(StoreProvider(), registry, coordinator)
    captured = []
    tasks = []
    release_workers = asyncio.Event()

    async def capture(runtime, execution):
        await release_workers.wait()
        captured.append((get_path_service().workspace_root, execution.payload["language"]))
        await runtime.store.transition_turn(execution.turn_id, "completed")

    monkeypatch.setattr(TurnRuntimeManager, "_run_turn", capture)
    monkeypatch.setattr(sessions, "_turn_application_service", lambda: application)
    monkeypatch.setattr(
        auth, "decode_token", lambda uid: TokenPayload(user_id=uid, username=uid, role="user")
    )

    # Admission remains real; retain each task so tests can join after leaving
    # the authenticated request, including when another user has since logged in.
    original_start = application.start_turn

    async def start(payload):
        session, turn = await original_start(payload)
        tasks.append(application._resolve()[1]._executions[turn["id"]].task)
        return session, turn

    monkeypatch.setattr(application, "start_turn", start)
    return SimpleNamespace(
        application=application,
        registry=registry,
        coordinator=coordinator,
        captured=captured,
        tasks=tasks,
        release_workers=release_workers,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["submit", "regenerate", "resend"])
@pytest.mark.parametrize("capability", ["chat", "mastery_path", "tm_mastery"])
async def test_two_students_keep_their_language_after_admission(
    turn_admission, make_user, action, capability
):
    admission = turn_admission
    expected = []
    for uid, language in [("student-zh", "zh"), ("student-en", "en")]:
        with user_context(make_user(uid)):
            interface_settings.replace_ui_settings({"response_language": language})
            store, runtime = admission.application._resolve()
            session = await store.ensure_session(None)
            await store.update_session_preferences(session["id"], {"capability": capability})
            if action == "submit":
                _, turn = await admission.application.start_turn(
                    {
                        "session_id": session["id"],
                        "content": "Make a study plan",
                        "language": "en" if language == "zh" else "zh",
                        "capability": capability,
                        "auto_route": False,
                    }
                )
            else:
                await store.add_message(
                    session["id"],
                    "user",
                    "Make a study plan",
                    metadata={"request_snapshot": {"language": "fr"}},
                )
                _, turn = await admission.application.regenerate_last_turn(
                    session["id"],
                    overrides={
                        "language": "fr",
                        "auto_route": False,
                        "replay_snapshot": action == "resend",
                    },
                )
                admission.tasks.append(runtime._executions[turn["id"]].task)
            expected.append((get_path_service().workspace_root, language))
            # A settings change after admission must not change this turn.
            interface_settings.replace_ui_settings({"response_language": "ja"})
    admission.release_workers.set()
    await asyncio.gather(*admission.tasks)
    assert sorted(admission.captured) == sorted(expected)
    await admission.registry.close(drain_timeout_seconds=0)
    await admission.coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["http", "websocket"])
@pytest.mark.parametrize(
    ("saved", "header", "expected"),
    [
        ("zh", "en-US", "zh"),
        ("en", "zh-CN", "en"),
        (None, "zh-TW, en;q=0.8", "zh"),
        (None, "ja-JP", "ja"),
        (None, "ko-KR, ja;q=0.8", "ja"),
        (None, "es-ES", "en"),
        (None, None, "en"),
    ],
)
async def test_authenticated_transport_resolves_saved_or_admission_language(
    turn_admission, make_user, transport, saved, header, expected
):
    admission = turn_admission
    user = make_user("transport-student")
    with user_context(user):
        if saved:
            interface_settings.replace_ui_settings({"response_language": saved})
        settings_file = interface_settings._interface_settings_file()
    headers = {"Authorization": f"Bearer {user.id}"}
    if header:
        headers["Accept-Language"] = header
    payload = {"content": "请帮我制定学习计划", "language": "fr", "auto_route": False}
    try:
        if transport == "http":
            from deeptutor.api.main import request_language_context

            app = FastAPI()
            app.middleware("http")(request_language_context)
            app.include_router(
                sessions.router, prefix="/api/sessions", dependencies=[Depends(auth.require_auth)]
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/sessions/submission-replacement",
                    headers=headers,
                    json={
                        "original_submission_id": "original",
                        "request": {**payload, "client_submission_id": "replacement"},
                    },
                )
            assert response.status_code == 200, response.text
        else:

            class Socket:
                app = SimpleNamespace(
                    state=SimpleNamespace(
                        application_container=SimpleNamespace(turns=admission.application)
                    )
                )
                query_params = {}
                cookies = {}

                def __init__(self):
                    self.headers = {key.lower(): value for key, value in headers.items()}
                    self.sent = False

                async def accept(self):
                    pass

                async def send_text(self, _text):
                    pass

                async def receive_text(self):
                    if self.sent:
                        raise WebSocketDisconnect()
                    self.sent = True
                    return json.dumps({**payload, "type": "start_turn", "protocol_version": "8.0"})

            locale_token = interface_settings.set_request_accept_language(None)
            try:
                await unified_ws.unified_websocket(Socket())
            finally:
                interface_settings.reset_request_accept_language(locale_token)
        admission.release_workers.set()
        await asyncio.gather(*admission.tasks)
        assert admission.captured == [(user.scope.root, expected)]
        assert settings_file.exists() is (saved is not None)
    finally:
        await admission.registry.close(drain_timeout_seconds=0)
        await admission.coordinator.close()
