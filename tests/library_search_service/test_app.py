"""Behavioral tests for the library search HTTP application."""

from __future__ import annotations

import asyncio
from pathlib import Path
import runpy
import sys
from threading import Event, Lock
import time

import httpx
import pytest
import pytest_asyncio

from library_search_service import export_contracts
from library_search_service.app import app
from library_search_service.config import Settings
from library_search_service.contracts import ErrorEnvelope, StatusResponse
from library_search_service.storage.index_manager import VectorIndexManager

pytestmark = [pytest.mark.no_account, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "synthetic-service-token")
    monkeypatch.setenv("LIBRARY_SEARCH_WORKER_THREADS", "2")
    monkeypatch.setenv("LIBRARY_SEARCH_OMP_THREADS", "1")
    monkeypatch.setenv("LIBRARY_SEARCH_DATA_DIR", str(tmp_path))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://service.test") as value:
            yield value


async def test_health_is_public_and_status_requires_bearer(client: httpx.AsyncClient) -> None:
    health = await client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    for headers in ({}, {"Authorization": "Bearer wrong-token"}):
        response = await client.post("/internal/lib/status", json={}, headers=headers)
        assert response.status_code == 401
        assert ErrorEnvelope.model_validate(response.json()).error.code == "unauthorized"


async def test_status_with_token_returns_valid_contract(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/internal/lib/status",
        json={"schema_version": "lib.status.v1", "library_ids": []},
        headers={"Authorization": "Bearer synthetic-service-token"},
    )
    assert response.status_code == 200
    payload = StatusResponse.model_validate(response.json())
    assert payload.service_state == "ready"
    assert payload.libraries == []
    assert payload.contract_versions["status"] == "lib.status.v1"


async def test_status_reports_loading_until_startup_preload_finishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "synthetic-service-token")
    monkeypatch.setenv("LIBRARY_SEARCH_DATA_DIR", str(tmp_path))
    entered = Event()
    release = Event()
    finished = Event()
    load_all = VectorIndexManager.load_all

    def blocked_load(manager) -> None:
        entered.set()
        release.wait(timeout=2)
        load_all(manager)
        finished.set()

    monkeypatch.setattr(
        "library_search_service.storage.index_manager.VectorIndexManager.load_all",
        blocked_load,
    )
    async with app.router.lifespan_context(app):
        assert await asyncio.to_thread(entered.wait, 1)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://service.test") as value:
            headers = {"Authorization": "Bearer synthetic-service-token"}
            loading = await value.post(
                "/internal/lib/status",
                json={"schema_version": "lib.status.v1", "library_ids": []},
                headers=headers,
            )
            assert StatusResponse.model_validate(loading.json()).service_state == "loading"
            release.set()
            assert await asyncio.to_thread(finished.wait, 1)
            ready = await value.post(
                "/internal/lib/status",
                json={"schema_version": "lib.status.v1", "library_ids": []},
                headers=headers,
            )
            assert StatusResponse.model_validate(ready.json()).service_state == "ready"


async def test_invalid_status_payload_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/internal/lib/status",
        json={"schema_version": "lib.status.v0"},
        headers={"Authorization": "Bearer synthetic-service-token"},
    )
    assert response.status_code == 400
    assert ErrorEnvelope.model_validate(response.json()).error.code == "unsupported_schema_version"


async def test_search_and_rerank_require_bearer_and_validate_contract(
    client: httpx.AsyncClient,
) -> None:
    for path, payload in (
        ("/internal/lib/search", {"schema_version": "lib.search.v0"}),
        ("/internal/lib/rerank", {"schema_version": "lib.rerank.v0"}),
    ):
        unauthorized = await client.post(path, json=payload)
        assert unauthorized.status_code == 401
        assert ErrorEnvelope.model_validate(unauthorized.json()).error.code == "unauthorized"
        invalid = await client.post(
            path, json=payload, headers={"Authorization": "Bearer synthetic-service-token"}
        )
        assert invalid.status_code == 400
        assert (
            ErrorEnvelope.model_validate(invalid.json()).error.code == "unsupported_schema_version"
        )


@pytest.mark.parametrize(
    ("environment", "message"),
    [
        ({}, "LIBRARY_SEARCH_TOKEN must be configured"),
        (
            {"LIBRARY_SEARCH_TOKEN": "synthetic", "LIBRARY_SEARCH_WORKER_THREADS": "0"},
            "LIBRARY_SEARCH_WORKER_THREADS must be a positive integer",
        ),
        (
            {"LIBRARY_SEARCH_TOKEN": "synthetic", "LIBRARY_SEARCH_OMP_THREADS": "invalid"},
            "LIBRARY_SEARCH_OMP_THREADS must be a positive integer",
        ),
    ],
)
async def test_startup_rejects_missing_or_invalid_operator_config(
    monkeypatch: pytest.MonkeyPatch, environment: dict[str, str], message: str
) -> None:
    for key in (
        "LIBRARY_SEARCH_TOKEN",
        "LIBRARY_SEARCH_WORKER_THREADS",
        "LIBRARY_SEARCH_OMP_THREADS",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match=message):
        async with app.router.lifespan_context(app):
            pass


async def test_blocking_work_does_not_block_health_and_pool_is_bounded(
    client: httpx.AsyncClient,
) -> None:
    runner = app.state.runner
    release = Event()
    lock = Lock()
    active = 0
    maximum = 0

    def blocking_work() -> None:
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        release.wait(timeout=2)
        with lock:
            active -= 1

    tasks = [asyncio.create_task(runner.run_blocking(blocking_work)) for _ in range(4)]
    await asyncio.sleep(0.05)
    started = time.monotonic()
    health = await client.get("/healthz")
    elapsed = time.monotonic() - started
    release.set()
    await asyncio.gather(*tasks)

    assert health.status_code == 200
    assert elapsed < 0.5
    assert maximum == 2


async def test_runner_returns_blocking_result(client: httpx.AsyncClient) -> None:
    assert await app.state.runner.run_blocking(lambda left, right: left + right, 4, 5) == 9


def test_settings_defaults_are_operator_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "synthetic")
    monkeypatch.delenv("LIBRARY_SEARCH_WORKER_THREADS", raising=False)
    monkeypatch.delenv("LIBRARY_SEARCH_OMP_THREADS", raising=False)
    assert Settings.from_environment().worker_threads == 4
    assert Settings.from_environment().omp_threads == 1


def test_settings_reject_non_integer_pool_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "synthetic")
    monkeypatch.setenv("LIBRARY_SEARCH_WORKER_THREADS", "many")
    with pytest.raises(
        ValueError, match="LIBRARY_SEARCH_WORKER_THREADS must be a positive integer"
    ):
        Settings.from_environment()


def test_worker_exception_reaches_caller(client: httpx.AsyncClient) -> None:
    def fail() -> None:
        raise LookupError("synthetic failure")

    async def run() -> None:
        with pytest.raises(LookupError, match="synthetic failure"):
            await app.state.runner.run_blocking(fail)

    asyncio.run(run())


def test_generated_contracts_match_the_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["export_contracts.py", "--check"])
    with pytest.raises(SystemExit) as exit_code:
        runpy.run_path(str(Path(export_contracts.__file__)), run_name="__main__")
    assert exit_code.value.code == 0
