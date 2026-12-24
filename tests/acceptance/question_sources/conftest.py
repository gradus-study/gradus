"""Fixtures for the question-source admin API gates: a mounted router on a temporary bank, no sockets.

``admin_api`` builds the router around a store in ``tmp_path`` and lets a test choose who is calling
(``role``: ``admin`` or ``user``) with authentication switched on, so the real ``require_admin`` runs.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import socket
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from tests.acceptance.question_bank.harness import new_store, seed_bank


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("question-source gates run offline")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


@pytest.fixture
def admin_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_user
) -> Callable[..., TestClient]:
    from deeptutor.api.routers import auth, question_bank
    from deeptutor.services.auth import TokenPayload

    store = new_store(tmp_path)
    monkeypatch.setattr(question_bank, "_store", lambda: store)

    def make(role: str = "admin", *, seeded: bool = False) -> TestClient:
        user = make_user(f"synth-{role}", role=role)
        if seeded:
            seed_bank(store)
        app = FastAPI()
        app.include_router(question_bank.router, prefix="/api/question-bank")

        async def fake_auth():
            payload = TokenPayload(username=user.username, role=role, user_id=user.id)
            token = auth._install_current_user(payload)
            try:
                yield payload
            finally:
                auth.reset_current_user(token)

        app.dependency_overrides[auth.require_auth] = fake_auth
        client = TestClient(app)
        client.store = store  # type: ignore[attr-defined]
        return client

    return make
