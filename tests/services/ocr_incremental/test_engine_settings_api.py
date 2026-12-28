"""Engine order + write-only OCR key endpoints."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import stat
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI

from deeptutor.api.routers import ocr_credentials as cred_router
from deeptutor.api.routers import ocr_engines as engines_router
from deeptutor.services.ocr_incremental import service
from deeptutor.services.ocr_incremental.credentials import (
    STATES,
    CredentialRegistry,
    OcrSecretStore,
)
from deeptutor.services.ocr_incremental.engines import CloudResult, mineru_engine

SENTINEL = "SENTINEL-OCR-KEY-196-DO-NOT-PRINT"
SECRET_URL = "/ocr-credentials/MINERU_API_KEY/secret"


class Clock:
    def now(self) -> float:
        return 1_800_000_000.0


class _AsgiClient:
    """In-process HTTP client over ``httpx.ASGITransport`` (no TestClient portal thread)."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    def request(self, method: str, url: str, **kwargs):
        async def send():
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.request(method, url, **kwargs)

        return asyncio.run(send())

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)

    def put(self, url: str, **kwargs):
        return self.request("PUT", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)


@pytest.fixture(autouse=True)
def _inline_threads(monkeypatch: pytest.MonkeyPatch):
    """Run ``asyncio.to_thread`` inline; these route tests hold no blocking work."""

    async def to_thread(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", to_thread)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reset_ocr_service):
    engines_file = tmp_path / "ocr_engines.json"
    credentials_file = tmp_path / "ocr_credentials.json"
    secrets_file = tmp_path / "ocr_secrets.json"
    incremental_file = tmp_path / "ocr_incremental.json"
    monkeypatch.setenv("DEEPTUTOR_OCR_ENGINES_FILE", str(engines_file))
    monkeypatch.setenv("DEEPTUTOR_OCR_CREDENTIALS_FILE", str(credentials_file))
    monkeypatch.setenv("DEEPTUTOR_OCR_SECRETS_FILE", str(secrets_file))
    monkeypatch.setenv("DEEPTUTOR_OCR_INCREMENTAL_FILE", str(incremental_file))
    monkeypatch.delenv("MINERU_API_KEY", raising=False)
    monkeypatch.delenv("PADDLE_OCR_TOKEN", raising=False)
    registry = CredentialRegistry(credentials_file, clock=Clock())
    monkeypatch.setattr(
        cred_router.OcrCredentialsRouter, "get_credential_registry", staticmethod(lambda: registry)
    )
    monkeypatch.setattr(service, "get_credential_registry", lambda: registry)
    reset_ocr_service()
    app = FastAPI()
    app.include_router(cred_router.router)
    app.include_router(engines_router.router)
    yield SimpleNamespace(
        client=_AsgiClient(app),
        registry=registry,
        tmp=tmp_path,
        engines_file=engines_file,
        secrets_file=secrets_file,
        incremental_file=incremental_file,
    )
    reset_ocr_service()


def _as_non_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "deeptutor.multi_user.context.get_current_user",
        lambda: SimpleNamespace(is_admin=False),
    )


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("get", "/ocr-engines", None),
        ("put", "/ocr-engines", {"ocr_chain": ["manual"]}),
        ("get", "/ocr-credentials", None),
        ("put", SECRET_URL, {"value": SENTINEL}),
        ("put", "/ocr-credentials/MINERU_API_KEY/expiry", {"expiry": "2030-01-01"}),
        ("post", "/ocr-credentials/MINERU_API_KEY/replaced", None),
    ],
)
def test_every_new_endpoint_is_admin_only(env, monkeypatch, method, path, payload):
    _as_non_admin(monkeypatch)
    kwargs = {"json": payload} if payload is not None else {}
    response = getattr(env.client, method)(path, **kwargs)
    assert response.status_code == 403
    assert not env.engines_file.exists() and not env.secrets_file.exists()


def test_ocr_admin_error_responses_use_one_shared_string_detail_model():
    from deeptutor.api.contracts.export import render_contracts

    schema = json.loads(render_contracts()["openapi.json"])
    body = schema["components"]["schemas"]["OcrApiError"]
    assert body["properties"] == {"detail": {"title": "Detail", "type": "string"}}

    expected = {
        ("/api/ocr-engines", "get"): {403, 422, 500},
        ("/api/ocr-engines", "put"): {403, 409, 422, 500},
        ("/api/ocr-credentials", "get"): {403, 422, 500},
        ("/api/ocr-credentials/{name}/expiry", "put"): {403, 404, 422, 500},
        ("/api/ocr-credentials/{name}/replaced", "post"): {403, 404, 422, 500},
        ("/api/ocr-credentials/{name}/secret", "put"): {403, 404, 413, 422, 500},
    }
    for (path, method), statuses in expected.items():
        responses = schema["paths"][path][method]["responses"]
        assert "HTTPValidationError" not in json.dumps(responses)
        for status in statuses:
            reference = responses[str(status)]["content"]["application/json"]["schema"]["$ref"]
            assert reference == "#/components/schemas/OcrApiError"


def test_engine_chain_round_trip_preserves_every_other_key(env):
    env.engines_file.write_text(
        json.dumps(
            {
                "cache_preference": ["paddlevl", "mineru"],
                "substitutes": {"mineru-vlm": {"on": ["auth_failed"], "use": "paddleocr-vl-1.6"}},
                "ocr_chain": ["mineru-vlm", "manual"],
                "operator_note": {"keep": True},
            }
        ),
        encoding="utf-8",
    )
    new_chain = ["paddleocr-vl-1.6", "mineru-vlm", "manual"]
    response = env.client.put("/ocr-engines", json={"ocr_chain": new_chain})
    assert response.status_code == 200, response.text
    assert response.json()["ocr_chain"] == new_chain
    stored = json.loads(env.engines_file.read_text(encoding="utf-8"))
    assert stored["ocr_chain"] == new_chain
    assert stored["cache_preference"] == ["paddlevl", "mineru"]
    assert stored["substitutes"] == {
        "mineru-vlm": {"on": ["auth_failed"], "use": "paddleocr-vl-1.6"}
    }
    assert stored["operator_note"] == {"keep": True}
    assert stat.S_IMODE(env.engines_file.stat().st_mode) == 0o600
    assert env.client.get("/ocr-engines").json()["ocr_chain"] == new_chain


@pytest.mark.parametrize("content", ["{not json", '["manual"]'])
def test_a_corrupt_engine_file_is_refused_and_left_untouched(env, content):
    env.engines_file.write_text(content, encoding="utf-8")
    before = env.engines_file.read_bytes()

    response = env.client.put("/ocr-engines", json={"ocr_chain": ["manual"]})

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert "administrator" in detail.lower()
    assert str(env.engines_file) in detail
    assert env.engines_file.read_bytes() == before


@pytest.mark.parametrize(
    "chain",
    [
        [],
        ["bogus-engine"],
        ["manual", "mineru-vlm"],
        ["mineru-vlm", "mineru-vlm", "manual"],
    ],
)
def test_engine_chain_validation_errors_write_nothing(env, chain):
    response = env.client.put("/ocr-engines", json={"ocr_chain": chain})
    assert response.status_code == 422, response.text
    assert not env.engines_file.exists()


def test_engine_chain_body_must_be_a_list(env):
    response = env.client.put("/ocr-engines", json={"ocr_chain": "manual"})
    assert response.status_code == 422
    assert not env.engines_file.exists()


def test_a_chain_this_deployment_cannot_build_is_refused(env):
    env.incremental_file.write_text(json.dumps({"version": 1}), encoding="utf-8")

    response = env.client.put("/ocr-engines", json={"ocr_chain": ["ovisocr3", "manual"]})

    assert response.status_code == 422, response.text
    assert "modal" in response.json()["detail"]
    assert "ovisocr3" in response.json()["detail"]
    assert not env.engines_file.exists()


def test_a_successful_chain_update_installs_a_runner_missing_at_startup(env, monkeypatch):
    from deeptutor.services.ocr_incremental.runner import IncrementalBatchRunner

    env.incremental_file.write_text(json.dumps({"version": 1}), encoding="utf-8")
    monkeypatch.setattr(service, "default_state_dir", lambda: env.tmp / "state")
    assert service.install_default_runner() is False
    assert isinstance(service.get_batch_runner(), service.UnconfiguredRunner)

    response = env.client.put("/ocr-engines", json={"ocr_chain": ["manual"]})

    assert response.status_code == 200, response.text
    assert response.json()["runner_installed"] is True
    assert isinstance(service.get_batch_runner(), IncrementalBatchRunner)


def test_a_chain_update_that_still_cannot_build_reports_the_runner_missing(env, monkeypatch):
    monkeypatch.setattr(service, "default_state_dir", lambda: env.tmp / "state")

    response = env.client.put("/ocr-engines", json={"ocr_chain": ["manual"]})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["runner_installed"] is False
    assert "restart" in body["message"].lower()
    assert isinstance(service.get_batch_runner(), service.UnconfiguredRunner)
    assert json.loads(env.engines_file.read_text(encoding="utf-8"))["ocr_chain"] == ["manual"]


def test_a_missing_or_expired_key_does_not_block_the_chain(env, monkeypatch):
    env.incremental_file.write_text(
        json.dumps(
            {
                "version": 1,
                "modal": {"python": "/opt/venv/bin/python", "ocr_serving_repo": "/opt/ocr"},
            }
        ),
        encoding="utf-8",
    )
    no_key = env.client.put("/ocr-engines", json={"ocr_chain": ["mineru-vlm", "manual"]})
    assert no_key.status_code == 200, no_key.text

    monkeypatch.setenv("MINERU_API_KEY", "env-key")
    env.registry.set_expiry("MINERU_API_KEY", "2020-01-01")
    expired = env.client.put(
        "/ocr-engines", json={"ocr_chain": ["ovisocr3", "mineru-vlm", "manual"]}
    )
    assert expired.status_code == 200, expired.text
    assert expired.json()["ocr_chain"] == ["ovisocr3", "mineru-vlm", "manual"]


def test_get_reports_the_chain_that_actually_runs(env):
    env.engines_file.write_text(
        json.dumps({"ocr_chain": ["mineru-vlm", "manual"]}), encoding="utf-8"
    )

    body = env.client.get("/ocr-engines").json()

    assert body["ocr_chain"] == ["mineru-vlm", "manual"]
    assert body["effective_chain"] == ["mineru-vlm", "paddleocr-vl-1.6", "manual"]


def test_effective_chain_does_not_repeat_a_configured_substitute(env):
    env.engines_file.write_text(
        json.dumps({"ocr_chain": ["mineru-vlm", "paddleocr-vl-1.6", "manual"]}), encoding="utf-8"
    )

    assert env.client.get("/ocr-engines").json()["effective_chain"] == [
        "mineru-vlm",
        "paddleocr-vl-1.6",
        "manual",
    ]


def test_engine_availability_reports_missing_key_and_modal(env, monkeypatch):
    rows = {row["name"]: row for row in env.client.get("/ocr-engines").json()["engines"]}
    assert set(rows) == {"ovisocr3", "mineru-vlm", "paddleocr-vl-1.6", "manual"}
    assert rows["manual"] == {
        "name": "manual",
        "available": True,
        "reason": None,
        "credential": None,
        "credential_state": None,
    }
    assert rows["ovisocr3"]["available"] is False
    assert "ocr_incremental.json" in (rows["ovisocr3"]["reason"] or "")
    assert rows["mineru-vlm"]["available"] is False
    assert rows["mineru-vlm"]["credential"] == "MINERU_API_KEY"
    assert rows["mineru-vlm"]["credential_state"] == "missing"
    assert "MINERU_API_KEY" in (rows["mineru-vlm"]["reason"] or "")
    assert rows["paddleocr-vl-1.6"]["credential"] == "PADDLE_OCR_TOKEN"
    assert rows["paddleocr-vl-1.6"]["credential_state"] == "missing"

    monkeypatch.setenv("MINERU_API_KEY", "env-key")
    with_key = {row["name"]: row for row in env.client.get("/ocr-engines").json()["engines"]}
    assert with_key["mineru-vlm"]["available"] is True

    env.registry.record_auth_failure("MINERU_API_KEY")
    need = {row["name"]: row for row in env.client.get("/ocr-engines").json()["engines"]}
    assert need["mineru-vlm"]["available"] is False
    assert need["mineru-vlm"]["credential_state"] == "needs_replacement"

    env.incremental_file.write_text(
        json.dumps(
            {"version": 1, "modal": {"python": "/opt/venv/bin/python", "ocr_serving_repo": "/opt/ocr_serving"}}
        ),
        encoding="utf-8",
    )
    modal = {row["name"]: row for row in env.client.get("/ocr-engines").json()["engines"]}
    assert modal["ovisocr3"]["available"] is True
    assert modal["ovisocr3"]["reason"] is None


def test_availability_matches_cloud_engine_blocking(env, monkeypatch):
    from deeptutor.services.ocr_incremental.engines import CloudEngine

    monkeypatch.setenv("MINERU_API_KEY", "env-key")
    engine = CloudEngine("mineru-vlm", "MINERU_API_KEY", object(), None, credentials=env.registry)

    def row() -> dict:
        rows = {item["name"]: item for item in env.client.get("/ocr-engines").json()["engines"]}
        return rows["mineru-vlm"]

    assert engine._blocked() is None and row()["available"] is True

    env.registry.set_expiry("MINERU_API_KEY", "2020-01-01")
    assert engine._blocked() is not None
    assert row()["available"] is False
    assert row()["credential_state"] == "expired"
    assert "expired" in row()["reason"]
    assert "MINERU_API_KEY" in row()["reason"]

    env.registry.set_expiry("MINERU_API_KEY", "2030-01-01")
    env.registry.record_auth_failure("MINERU_API_KEY")
    assert engine._blocked() is not None
    assert row()["available"] is False
    assert row()["credential_state"] == "needs_replacement"
    assert "replacement" in row()["reason"]


def test_secret_is_write_only_and_clears_needs_replacement(env):
    env.registry.record_auth_failure("MINERU_API_KEY")
    assert env.registry.status("MINERU_API_KEY")["state"] == "needs_replacement"
    response = env.client.put(SECRET_URL, json={"value": SENTINEL})
    assert response.status_code == 200, response.text
    assert SENTINEL not in response.text
    body = response.json()
    assert set(body) == {
        "name",
        "expiry",
        "days_left",
        "state",
        "last_auth_failure",
        "source",
        "registry_updated",
    }
    assert body["name"] == "MINERU_API_KEY"
    assert body["state"] == "ok"
    assert body["source"] == "settings"
    assert body["registry_updated"] is True

    listing = env.client.get("/ocr-credentials")
    assert SENTINEL not in listing.text
    row = {item["name"]: item for item in listing.json()["credentials"]}["MINERU_API_KEY"]
    assert row["source"] == "settings" and SENTINEL not in json.dumps(row)

    stored = json.loads(env.secrets_file.read_text(encoding="utf-8"))
    assert stored["credentials"]["MINERU_API_KEY"] == SENTINEL
    assert stat.S_IMODE(env.secrets_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(env.secrets_file.parent.stat().st_mode) == 0o700

    # A second key is added without dropping the first.
    other = env.client.put("/ocr-credentials/PADDLE_OCR_TOKEN/secret", json={"value": "paddle-key"})
    assert other.status_code == 200 and other.json()["source"] == "settings"
    stored = json.loads(env.secrets_file.read_text(encoding="utf-8"))
    assert stored["credentials"] == {
        "MINERU_API_KEY": SENTINEL,
        "PADDLE_OCR_TOKEN": "paddle-key",
    }


def test_a_new_secret_clears_the_old_expiry_and_needs_replacement(env, monkeypatch):
    monkeypatch.setenv("MINERU_API_KEY", "old-env-key")
    env.registry.set_expiry("MINERU_API_KEY", "2020-01-01")
    env.registry.record_auth_failure("MINERU_API_KEY")
    assert env.registry.status("MINERU_API_KEY")["state"] == "needs_replacement"

    response = env.client.put(SECRET_URL, json={"value": SENTINEL})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["expiry"] is None and body["days_left"] is None
    assert body["state"] == "ok" and body["source"] == "settings"
    assert env.registry.status("MINERU_API_KEY")["expiry"] is None
    rows = {item["name"]: item for item in env.client.get("/ocr-engines").json()["engines"]}
    assert rows["mineru-vlm"]["available"] is True
    assert rows["mineru-vlm"]["credential_state"] == "ok"


def test_clearing_a_stored_key_resets_the_state_of_the_env_key(env, monkeypatch):
    monkeypatch.setenv("MINERU_API_KEY", "env-key")
    assert env.client.put(SECRET_URL, json={"value": "stored-key"}).status_code == 200
    env.registry.record_auth_failure("MINERU_API_KEY")
    blocked = {row["name"]: row for row in env.client.get("/ocr-engines").json()["engines"]}
    assert blocked["mineru-vlm"]["credential_state"] == "needs_replacement"
    assert blocked["mineru-vlm"]["available"] is False

    cleared = env.client.put(SECRET_URL, json={"value": ""})

    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["source"] == "env"
    assert cleared.json()["state"] == "ok"
    assert env.registry.status("MINERU_API_KEY")["state"] == "ok"
    available = {row["name"]: row for row in env.client.get("/ocr-engines").json()["engines"]}
    assert available["mineru-vlm"]["available"] is True
    assert available["mineru-vlm"]["credential_state"] == "ok"


def test_clearing_a_stored_key_does_not_carry_its_expiry_to_the_env_key(env, monkeypatch):
    monkeypatch.setenv("MINERU_API_KEY", "env-key")
    assert env.client.put(SECRET_URL, json={"value": "stored-key"}).status_code == 200
    env.registry.set_expiry("MINERU_API_KEY", "2020-01-01")
    expired = {row["name"]: row for row in env.client.get("/ocr-engines").json()["engines"]}
    assert expired["mineru-vlm"]["credential_state"] == "expired"

    cleared = env.client.put(SECRET_URL, json={"value": ""})

    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["expiry"] is None and cleared.json()["days_left"] is None
    available = {row["name"]: row for row in env.client.get("/ocr-engines").json()["engines"]}
    assert available["mineru-vlm"]["available"] is True
    assert available["mineru-vlm"]["credential_state"] == "ok"


def test_resubmitting_the_same_secret_keeps_the_expiry_and_state(env):
    assert env.client.put(SECRET_URL, json={"value": SENTINEL}).status_code == 200
    env.registry.set_expiry("MINERU_API_KEY", "2030-01-01")
    env.registry.record_auth_failure("MINERU_API_KEY")

    response = env.client.put(SECRET_URL, json={"value": SENTINEL})

    assert response.status_code == 200, response.text
    assert response.json()["expiry"] == "2030-01-01"
    assert response.json()["state"] == "needs_replacement"
    status = env.registry.status("MINERU_API_KEY")
    assert status["expiry"] == "2030-01-01"
    assert status["state"] == "needs_replacement"


def test_a_changed_stored_secret_clears_the_expiry(env):
    assert env.client.put(SECRET_URL, json={"value": SENTINEL}).status_code == 200
    env.registry.set_expiry("MINERU_API_KEY", "2030-01-01")

    response = env.client.put(SECRET_URL, json={"value": SENTINEL + "-new"})

    assert response.status_code == 200, response.text
    assert response.json()["expiry"] is None
    assert env.registry.status("MINERU_API_KEY")["expiry"] is None


def test_clearing_a_key_that_was_never_stored_keeps_the_registry(env):
    env.registry.set_expiry("MINERU_API_KEY", "2030-01-01")

    cleared = env.client.put(SECRET_URL, json={"value": ""})

    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["source"] == "missing"
    assert env.registry.status("MINERU_API_KEY")["expiry"] == "2030-01-01"


def test_expiry_null_clears_the_date(env):
    env.registry.set_expiry("MINERU_API_KEY", "2030-01-01")

    response = env.client.put("/ocr-credentials/MINERU_API_KEY/expiry", json={"expiry": None})

    assert response.status_code == 200, response.text
    assert response.json()["expiry"] is None and response.json()["days_left"] is None
    assert env.registry.status("MINERU_API_KEY")["expiry"] is None
    assert env.client.put("/ocr-credentials/MINERU_API_KEY/expiry", json={}).status_code == 422


def test_a_registry_failure_after_the_key_write_still_answers_200(env, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("ocr_secrets.json holds " + SENTINEL)

    monkeypatch.setattr(env.registry, "mark_replaced", broken)
    caplog.set_level(logging.WARNING)

    response = env.client.put(SECRET_URL, json={"value": SENTINEL})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["registry_updated"] is False
    # The key is in effect but the registry was not updated: a state of its own, in the enum.
    assert body["state"] == "unknown"
    assert body["state"] in STATES
    assert body["message"] == cred_router.REGISTRY_NOT_UPDATED_DETAIL
    assert body["source"] == "settings"
    assert SENTINEL not in response.text
    stored = json.loads(env.secrets_file.read_text(encoding="utf-8"))
    assert stored["credentials"]["MINERU_API_KEY"] == SENTINEL
    assert any("RuntimeError" in record.getMessage() for record in caplog.records)
    assert all(SENTINEL not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(
    "build",
    [
        lambda value: {"value": value + "x" * 5000},
        lambda value: {"value": {"nested": value}},
        lambda value: {"other": value},
        lambda value: {"value": 123, "leak": value},
    ],
)
def test_validation_errors_never_echo_the_value(env, caplog, build):
    caplog.set_level(logging.DEBUG)
    response = env.client.put(SECRET_URL, json=build(SENTINEL))
    assert response.status_code == 422, response.text
    assert SENTINEL not in response.text
    assert '"input"' not in response.text
    assert not env.secrets_file.exists()
    assert all(SENTINEL not in record.getMessage() for record in caplog.records)
    assert all(SENTINEL not in str(getattr(record, "args", "")) for record in caplog.records)


def test_malformed_json_never_echoes_the_value(env, caplog):
    caplog.set_level(logging.DEBUG)
    response = env.client.put(
        SECRET_URL,
        content=f'{{"value": "{SENTINEL}"'.encode(),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422, response.text
    assert SENTINEL not in response.text
    assert all(SENTINEL not in record.getMessage() for record in caplog.records)


def test_an_oversized_body_is_refused(env):
    response = env.client.put(SECRET_URL, content=b"x" * (cred_router.SECRET_BODY_MAX_BYTES + 1))

    assert response.status_code == 413, response.text
    assert not env.secrets_file.exists()


def test_an_oversized_content_length_is_refused_before_the_body(env):
    response = env.client.put(SECRET_URL, headers={"content-length": "20000"})

    assert response.status_code == 413, response.text
    assert not env.secrets_file.exists()


def test_a_value_longer_than_the_limit_is_refused(env):
    response = env.client.put(
        SECRET_URL, json={"value": "k" * (cred_router.SECRET_VALUE_MAX_CHARS + 1)}
    )

    assert response.status_code == 422, response.text
    assert not env.secrets_file.exists()


@pytest.mark.parametrize("value", ["abc\ndef", "abc\x00def", "a\rb", "abc\x7fdef", "a\tb"])
def test_a_value_with_control_characters_is_refused(env, value):
    response = env.client.put(SECRET_URL, json={"value": value})

    assert response.status_code == 422, response.text
    assert not env.secrets_file.exists()


def test_an_unknown_name_is_404_on_the_secret_route(env):
    response = env.client.put("/ocr-credentials/OPENAI_API_KEY/secret", json={"value": SENTINEL})

    assert response.status_code == 404, response.text
    assert SENTINEL not in response.text
    assert not env.secrets_file.exists()


def test_a_corrupt_secret_store_refuses_the_write_and_is_left_intact(env):
    env.secrets_file.write_text("{not json " + SENTINEL, encoding="utf-8")
    before = env.secrets_file.read_bytes()

    response = env.client.put(SECRET_URL, json={"value": SENTINEL})

    assert response.status_code == 500, response.text
    assert response.json()["detail"] == cred_router.STORAGE_ERROR_DETAIL
    assert SENTINEL not in response.text
    assert str(env.secrets_file) not in response.text
    assert env.secrets_file.read_bytes() == before


def test_settings_first_then_environment_and_clearing_falls_back(env, monkeypatch):
    store = OcrSecretStore(env.secrets_file)
    monkeypatch.setenv("MINERU_API_KEY", "env-value")
    assert store.resolve("MINERU_API_KEY") == "env-value"
    assert store.source("MINERU_API_KEY") == "env"

    assert env.client.put(SECRET_URL, json={"value": "settings-value"}).json()["source"] == "settings"
    assert store.resolve("MINERU_API_KEY") == "settings-value"
    assert store.source("MINERU_API_KEY") == "settings"

    cleared = env.client.put(SECRET_URL, json={"value": ""})
    assert cleared.status_code == 200 and cleared.json()["source"] == "env"
    assert store.resolve("MINERU_API_KEY") == "env-value"
    assert json.loads(env.secrets_file.read_text(encoding="utf-8"))["credentials"] == {}

    monkeypatch.delenv("MINERU_API_KEY")
    missing = env.client.get("/ocr-credentials").json()["credentials"][0]
    assert missing["source"] == "missing"
    assert store.resolve("MINERU_API_KEY") == ""


class _FakeTransport:
    def __init__(self) -> None:
        self.tokens: list[str] = []

    def convert(self, pdf_path: Path, *, token: str, engine: str) -> CloudResult:
        self.tokens.append(token)
        record = {
            "page_index": 0,
            "source": "ocr",
            "engine": engine,
            "elements": [],
            "vendor_raw": "raw/vendor/p0000.json",
        }
        return CloudResult(status="ok", pages=[(0, record, {"engine": engine})], error=None)


def _pdf(path: Path) -> Path:
    from tests._support.pdf_fixtures import PDFBuilder

    builder = PDFBuilder()
    builder.add_page().text((72, 770), "SYNTH page")
    builder.write(path)
    return path


def test_the_engine_uses_the_settings_store_before_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("MINERU_API_KEY", "env-value")
    store = OcrSecretStore(tmp_path / "ocr_secrets.json")
    store.set("MINERU_API_KEY", "settings-value")
    transport = _FakeTransport()
    pdf = _pdf(tmp_path / "a.pdf")
    result = mineru_engine(transport).run(pdf, [0], tmp_path / "out")
    assert result.status == "ok"
    assert transport.tokens == ["settings-value"]

    store.set("MINERU_API_KEY", "")
    result = mineru_engine(transport).run(pdf, [0], tmp_path / "out2")
    assert result.status == "ok"
    assert transport.tokens == ["settings-value", "env-value"]


def test_the_store_prefers_settings_then_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPTUTOR_OCR_SECRETS_FILE", str(tmp_path / "ocr_secrets.json"))
    monkeypatch.setenv("PADDLE_OCR_TOKEN", "env-token")
    store = OcrSecretStore.default()
    assert store.source("PADDLE_OCR_TOKEN") == "env"
    assert store.resolve("PADDLE_OCR_TOKEN") == "env-token"
    store.set("PADDLE_OCR_TOKEN", "stored-token")
    assert store.source("PADDLE_OCR_TOKEN") == "settings"
    assert store.resolve("PADDLE_OCR_TOKEN") == "stored-token"
    assert stat.S_IMODE((tmp_path / "ocr_secrets.json").stat().st_mode) == 0o600
    store.set("PADDLE_OCR_TOKEN", "")
    assert store.resolve("PADDLE_OCR_TOKEN") == "env-token"
    monkeypatch.delenv("PADDLE_OCR_TOKEN")
    assert store.source("PADDLE_OCR_TOKEN") == "missing"


def test_resolve_strips_the_environment_value(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPTUTOR_OCR_SECRETS_FILE", str(tmp_path / "ocr_secrets.json"))
    monkeypatch.setenv("MINERU_API_KEY", "  env-key\n")

    assert OcrSecretStore.default().resolve("MINERU_API_KEY") == "env-key"


def test_an_overridden_store_folder_is_never_chmodded(monkeypatch, tmp_path):
    folder = tmp_path / "operator-folder"
    folder.mkdir()
    folder.chmod(0o755)
    monkeypatch.setenv("DEEPTUTOR_OCR_SECRETS_FILE", str(folder / "ocr_secrets.json"))

    OcrSecretStore.default().set("MINERU_API_KEY", "value")

    assert stat.S_IMODE(folder.stat().st_mode) == 0o755
    assert stat.S_IMODE((folder / "ocr_secrets.json").stat().st_mode) == 0o600


def test_the_settings_folder_stays_private(monkeypatch, tmp_path):
    from deeptutor.services.config import runtime_settings

    settings_dir = tmp_path / "settings"
    settings_dir.mkdir()
    settings_dir.chmod(0o755)
    monkeypatch.delenv("DEEPTUTOR_OCR_SECRETS_FILE", raising=False)
    monkeypatch.setattr(runtime_settings, "_global_settings_dir", lambda: settings_dir)
    store = OcrSecretStore.default()
    assert store._path.parent == settings_dir

    store.set("MINERU_API_KEY", "value")

    assert stat.S_IMODE(settings_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((settings_dir / "ocr_secrets.json").stat().st_mode) == 0o600


def test_a_new_chain_is_read_when_the_next_batch_starts(tmp_path):
    from deeptutor.services.ocr_incremental.runner import IncrementalBatchRunner

    seen: dict[str, list[object]] = {}

    def reloaded():
        return [object(), object()]

    runner = IncrementalBatchRunner(
        [object()],
        kb_base=tmp_path,
        work_root=tmp_path / "work",
        steps=object(),
        engines_reload=reloaded,
    )

    def record(files):
        seen["engines"] = list(runner.engines)
        return {}

    runner._run_batch = record
    runner.run_batch([])
    assert seen["engines"] == runner.engines
    assert len(runner.engines) == 2


def test_a_broken_new_chain_keeps_the_previous_engines(tmp_path):
    from deeptutor.services.ocr_incremental.runner import IncrementalBatchRunner

    def broken():
        raise ValueError("bad chain")

    first = object()
    runner = IncrementalBatchRunner(
        [first],
        kb_base=tmp_path,
        work_root=tmp_path / "work",
        steps=object(),
        engines_reload=broken,
    )
    runner._run_batch = lambda files: {}
    runner.run_batch([])
    assert runner.engines == [first]
